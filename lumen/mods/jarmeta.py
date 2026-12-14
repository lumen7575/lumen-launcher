"""Чтение метаданных модов прямо из jar-файлов.

Поддерживаются fabric.mod.json, quilt.mod.json, META-INF/mods.toml, META-INF/neoforge.mods.toml и
mcmod.info (старый Forge), а также вложенные jar (Jar-in-Jar Fabric и JarJar Forge/NeoForge).
Используется для отображения локальных модов и для проверки зависимостей/конфликтов с учётом версий.
"""
from __future__ import annotations

import io
import json
import logging
import re
try:
    import tomllib
except ImportError:  # Python < 3.11 (сборка для Windows 7) — тот же модуль, отдельным пакетом
    import tomli as tomllib
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Идентификаторы, которые предоставляет сама игра/загрузчик — их отсутствие не ошибка
BUILTIN_IDS = {
    "minecraft", "java", "fabricloader", "fabric-loader", "quilt_loader", "quilt_base", "forge", "neoforge",
    "fml", "javafml", "lowcodefml", "mcp", "mixinextras", "mixin", "quilt_minecraft",
}


@dataclass
class JarMeta:
    loader: str = "unknown"
    ids: list[str] = field(default_factory=list)
    versions: dict[str, str] = field(default_factory=dict)  # id → версия (включая вложенные jar)
    name: str = ""
    version: str = ""
    description: str = ""
    authors: list[str] = field(default_factory=list)
    depends: dict[str, str] = field(default_factory=dict)
    breaks: dict[str, str] = field(default_factory=dict)
    icon: str | None = None
    mc_range: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JarMeta":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})

    def _merge_nested(self, nested: "JarMeta | None") -> None:
        if nested is None:
            return
        for mod_id in nested.ids:
            if mod_id not in self.ids:
                self.ids.append(mod_id)
            self.versions.setdefault(mod_id, nested.versions.get(mod_id, nested.version))


def _loads_json(data: bytes) -> Any:
    text = data.decode("utf-8", errors="replace").lstrip("﻿")
    try:
        return json.loads(text, strict=False)
    except ValueError:
        # некоторые моды кладут в json комментарии и висячие запятые
        text = re.sub(r"(?m)^\s*//.*$", "", text)
        text = re.sub(r",\s*([}\]])", r"\1", text)
        return json.loads(text, strict=False)


def _range_text(value: Any) -> str:
    if isinstance(value, list):
        return " || ".join(str(v) for v in value)
    return str(value) if value is not None else "*"


def _authors(value: Any) -> list[str]:
    result = []
    if isinstance(value, list):
        for a in value:
            if isinstance(a, str):
                result.append(a)
            elif isinstance(a, dict) and a.get("name"):
                result.append(str(a["name"]))
    elif isinstance(value, dict):
        result = [str(k) for k in value.keys()]
    elif isinstance(value, str):
        result = [p.strip() for p in value.split(",") if p.strip()]
    return result


def _manifest_version(zf: zipfile.ZipFile) -> str:
    try:
        text = zf.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace")
    except KeyError:
        return ""
    match = re.search(r"^Implementation-Version:\s*(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _parse_fabric(zf: zipfile.ZipFile, depth: int) -> JarMeta:
    data = _loads_json(zf.read("fabric.mod.json"))
    icon = data.get("icon")
    if isinstance(icon, dict) and icon:
        icon = icon[sorted(icon.keys(), key=lambda k: int(k) if str(k).isdigit() else 0)[-1]]
    depends = {k: _range_text(v) for k, v in (data.get("depends") or {}).items()}
    version = str(data.get("version", ""))
    ids = [data.get("id", "")] + [str(p) for p in data.get("provides", []) or []]
    meta = JarMeta(
        loader="fabric", ids=ids, versions={i: version for i in ids if i},
        name=data.get("name") or data.get("id", ""), version=version,
        description=data.get("description", "") or "", authors=_authors(data.get("authors")),
        depends=depends, breaks={k: _range_text(v) for k, v in (data.get("breaks") or {}).items()},
        icon=icon if isinstance(icon, str) else None, mc_range=depends.get("minecraft"),
    )
    if depth < 2:
        for jar in data.get("jars", []) or []:
            meta._merge_nested(_nested(zf, jar.get("file") if isinstance(jar, dict) else None, depth))
    return meta


def _parse_quilt(zf: zipfile.ZipFile, depth: int) -> JarMeta:
    data = _loads_json(zf.read("quilt.mod.json")).get("quilt_loader", {})
    metadata = data.get("metadata", {}) or {}
    depends: dict[str, str] = {}
    for dep in data.get("depends", []) or []:
        if isinstance(dep, str):
            depends[dep] = "*"
        elif isinstance(dep, dict) and dep.get("id") and not dep.get("optional"):
            depends[dep["id"]] = _range_text(dep.get("versions", "*"))
    breaks: dict[str, str] = {}
    for dep in data.get("breaks", []) or []:
        if isinstance(dep, str):
            breaks[dep] = "*"
        elif isinstance(dep, dict) and dep.get("id"):
            breaks[dep["id"]] = _range_text(dep.get("versions", "*"))
    version = str(data.get("version", ""))
    provides = [p if isinstance(p, str) else p.get("id", "") for p in data.get("provides", []) or []]
    ids = [data.get("id", "")] + provides
    icon = metadata.get("icon")
    if isinstance(icon, dict) and icon:
        icon = list(icon.values())[-1]
    meta = JarMeta(
        loader="quilt", ids=ids, versions={i: version for i in ids if i},
        name=metadata.get("name") or data.get("id", ""), version=version,
        description=metadata.get("description", "") or "", authors=_authors(metadata.get("contributors")),
        depends=depends, breaks=breaks, icon=icon if isinstance(icon, str) else None,
        mc_range=depends.get("minecraft"),
    )
    if depth < 2:
        for jar in data.get("jars", []) or []:
            meta._merge_nested(_nested(zf, jar if isinstance(jar, str) else None, depth))
    return meta


def _parse_mods_toml(zf: zipfile.ZipFile, entry: str, loader: str, depth: int) -> JarMeta:
    text = zf.read(entry).decode("utf-8", errors="replace")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        ids = re.findall(r'modId\s*=\s*"([^"]+)"', text)
        return JarMeta(loader=loader, ids=ids[:1], name=ids[0] if ids else "")
    mods = data.get("mods") or []
    manifest_version = None

    def resolve(version: Any) -> str:
        nonlocal manifest_version
        version = str(version or "")
        if "${" in version:
            if manifest_version is None:
                manifest_version = _manifest_version(zf)
            return manifest_version or version
        return version

    first = mods[0] if mods else {}
    depends: dict[str, str] = {}
    breaks: dict[str, str] = {}
    deps_section = data.get("dependencies") or {}
    for mod in mods:
        for dep in deps_section.get(mod.get("modId", ""), []) or []:
            dep_id = dep.get("modId")
            if not dep_id:
                continue
            kind = str(dep.get("type", "")).lower()
            mandatory = dep.get("mandatory")
            if kind == "incompatible":
                breaks[dep_id] = str(dep.get("versionRange", "*"))
            elif kind == "required" or (not kind and mandatory is True):
                depends[dep_id] = str(dep.get("versionRange", "*"))
    versions = {m.get("modId"): resolve(m.get("version")) for m in mods if m.get("modId")}
    meta = JarMeta(
        loader=loader, ids=list(versions.keys()), versions=versions,
        name=first.get("displayName") or first.get("modId", ""), version=resolve(first.get("version")),
        description=str(first.get("description", "")).strip(), authors=_authors(first.get("authors")),
        depends=depends, breaks=breaks, icon=first.get("logoFile") or data.get("logoFile"),
        mc_range=depends.get("minecraft"),
    )
    if depth < 2 and "META-INF/jarjar/metadata.json" in zf.namelist():
        try:
            jj = _loads_json(zf.read("META-INF/jarjar/metadata.json"))
            for jar in jj.get("jars", []) or []:
                meta._merge_nested(_nested(zf, jar.get("path"), depth))
        except (ValueError, KeyError):
            pass
    return meta


def _parse_mcmod(zf: zipfile.ZipFile) -> JarMeta:
    data = _loads_json(zf.read("mcmod.info"))
    entries = data.get("modList", []) if isinstance(data, dict) else data
    entries = [e for e in entries or [] if isinstance(e, dict)]
    first = entries[0] if entries else {}
    depends = {d.split("@")[0]: "*" for d in first.get("requiredMods", []) or [] if isinstance(d, str)}
    versions = {e.get("modid"): str(e.get("version", "")) for e in entries if e.get("modid")}
    return JarMeta(loader="forge", ids=list(versions.keys()), versions=versions, name=first.get("name", ""),
                   version=str(first.get("version", "")), description=first.get("description", ""),
                   authors=_authors(first.get("authorList")), depends=depends, icon=first.get("logoFile") or None)


def _nested(zf: zipfile.ZipFile, path: str | None, depth: int) -> JarMeta | None:
    if not path:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(zf.read(path))) as inner:
            return _read(inner, depth + 1)
    except (KeyError, zipfile.BadZipFile, ValueError, OSError):
        return None


def _read(zf: zipfile.ZipFile, depth: int = 0) -> JarMeta | None:
    names = set(zf.namelist())
    try:
        if "quilt.mod.json" in names:
            return _parse_quilt(zf, depth)
        if "fabric.mod.json" in names:
            return _parse_fabric(zf, depth)
        if "META-INF/neoforge.mods.toml" in names:
            return _parse_mods_toml(zf, "META-INF/neoforge.mods.toml", "neoforge", depth)
        if "META-INF/mods.toml" in names:
            return _parse_mods_toml(zf, "META-INF/mods.toml", "forge", depth)
        if "mcmod.info" in names:
            return _parse_mcmod(zf)
    except (ValueError, KeyError, AttributeError, TypeError) as exc:
        log.debug("Не удалось разобрать метаданные: %s", exc)
    return None


def read_jar_meta(path: Path | str) -> JarMeta | None:
    try:
        with zipfile.ZipFile(path) as zf:
            meta = _read(zf)
    except (zipfile.BadZipFile, OSError):
        return None
    if meta is not None:
        meta.ids = [i for i in dict.fromkeys(meta.ids) if i]
    return meta


def read_icon(path: Path | str, meta: JarMeta | None, max_size: int = 2 * 1024 * 1024) -> bytes | None:
    if meta is None or not meta.icon:
        return None
    try:
        with zipfile.ZipFile(path) as zf:
            name = meta.icon.lstrip("/")
            info = zf.getinfo(name)
            if info.file_size > max_size:
                return None
            return zf.read(info)
    except (KeyError, zipfile.BadZipFile, OSError):
        return None
