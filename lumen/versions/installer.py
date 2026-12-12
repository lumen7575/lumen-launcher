"""Установка, проверка и ремонт версий Minecraft.

Скачивание идёт через собственный DownloadManager (параллельно, с проверкой SHA-1), а правила
библиотек и наследование json берутся из minecraft-launcher-lib — поэтому набор скачанных файлов
в точности совпадает с classpath, который строит ``minecraft_launcher_lib.command``.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from minecraft_launcher_lib._helper import inherit_json, parse_rule_list
from minecraft_launcher_lib.natives import get_natives

from ..core.errors import NetworkError, VersionError
from ..core.paths import AppPaths
from ..core.safety import ensure_safe_filename, is_within, safe_extract_zip
from ..core.tasks import OperationContext
from ..core.utils import atomic_write_json, read_json
from ..downloads import FileSpec
from ..i18n import t
from .manifest import VersionManifest

log = logging.getLogger(__name__)

RESOURCES_URL = "https://resources.download.minecraft.net"
DEFAULT_LIBRARY_URL = "https://libraries.minecraft.net/"
MARKER = ".lumen-installed"

# Forge для Minecraft 1.5.2 при старте проверяет файлы в <папка игры>/lib и качает недостающие с
# files.minecraftforge.net/fmllibs — этот адрес больше не работает. Точные копии файлов (та же SHA-1, которую
# проверяет сам Forge) хранят зеркала Prism Launcher и MultiMC.
FMLLIBS_MIRRORS = ("https://files.prismlauncher.org/fmllibs/", "https://files.multimc.org/fmllibs/")
FML_LIBRARIES: dict[str, list[tuple[str, str, int]]] = {
    "1.5.2": [("deobfuscation_data_1.5.2.zip", "446e55cd986582c70fcf12cb27bc00114c5adfd9", 201404)],
}

_version_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def version_lock(version_id: str) -> threading.Lock:
    """Одна и та же версия не устанавливается двумя потоками одновременно."""
    with _locks_guard:
        return _version_locks.setdefault(version_id, threading.Lock())


def maven_path(name: str) -> str:
    """'group:artifact:version[:classifier][@ext]' → путь в репозитории maven."""
    ext = "jar"
    if "@" in name:
        name, ext = name.split("@", 1)
    parts = name.split(":")
    if len(parts) < 3:
        raise VersionError(t("Некорректное имя библиотеки: {name}", name=name))
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = "".join(f"-{p}" for p in parts[3:])
    return f"{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}{classifier}.{ext}"


def fml_libraries(merged: dict[str, Any]) -> list[tuple[str, str, int]]:
    """Файлы, которые старый Forge (1.5.2) ждёт в папке lib игры; для остальных версий — пусто."""
    if not any(str(lib.get("name", "")).startswith("net.minecraftforge:minecraftforge:")
               for lib in merged.get("libraries", [])):
        return []
    match = re.match(r"\d+\.\d+(?:\.\d+)?", str(merged.get("inheritsFrom") or merged.get("id", "")))
    return FML_LIBRARIES.get(match.group(0), []) if match else []


class VersionInstaller:
    def __init__(self, paths: AppPaths, manifest: VersionManifest) -> None:
        self.paths = paths
        self.manifest = manifest

    # ------------------------------------------------------------------ пути
    def version_dir(self, version_id: str) -> Path:
        ensure_safe_filename(version_id)
        return self.paths.versions / version_id

    def json_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / f"{version_id}.json"

    def marker_path(self, version_id: str) -> Path:
        return self.version_dir(version_id) / MARKER

    def read_json(self, version_id: str) -> dict[str, Any]:
        path = self.json_path(version_id)
        data = read_json(path)
        if not isinstance(data, dict):
            raise VersionError(t("Файл версии {version} отсутствует или повреждён", version=version_id))
        return data

    def merged_json(self, version_id: str) -> dict[str, Any]:
        """Json версии с учётом inheritsFrom (как его видит minecraft-launcher-lib)."""
        data = copy.deepcopy(self.read_json(version_id))
        if "inheritsFrom" in data:
            parent = data["inheritsFrom"]
            if not self.json_path(parent).exists():
                raise VersionError(t("Не установлена базовая версия {version}", version=parent))
            data = inherit_json(data, str(self.paths.minecraft))
        return data

    def is_installed(self, version_id: str) -> bool:
        try:
            return self.marker_path(version_id).exists() and self.json_path(version_id).exists()
        except Exception:
            return False

    def mark_installed(self, version_id: str) -> None:
        atomic_write_json(self.marker_path(version_id), {"installed": time.time(), "launcher": "lumen"})

    def installed_versions(self) -> list[dict[str, Any]]:
        result = []
        root = self.paths.versions
        if not root.is_dir():
            return result
        for entry in sorted(root.iterdir()):
            if not entry.is_dir():
                continue
            data = read_json(entry / f"{entry.name}.json")
            if not isinstance(data, dict):
                continue
            result.append({
                "id": entry.name,
                "type": data.get("type", "release"),
                "inherits": data.get("inheritsFrom"),
                "complete": (entry / MARKER).exists(),
                "release_time": data.get("releaseTime", ""),
            })
        return result

    def delete_version(self, version_id: str) -> None:
        path = self.version_dir(version_id)
        if path.exists() and is_within(self.paths.versions, path):
            shutil.rmtree(path)
        native_dir = self.paths.natives / version_id
        if native_dir.exists() and is_within(self.paths.natives, native_dir):
            shutil.rmtree(native_dir, ignore_errors=True)

    # ------------------------------------------------------------------ установка
    def install(self, version_id: str, ctx: OperationContext) -> dict[str, Any]:
        """Установить или отремонтировать версию. Уже корректные файлы не скачиваются."""
        with version_lock(version_id):
            return self._install_locked(version_id, ctx)

    def _install_locked(self, version_id: str, ctx: OperationContext) -> dict[str, Any]:
        json_path = self.json_path(version_id)
        try:
            info = self.manifest.get(version_id)
        except NetworkError:
            info = None
        if info is not None:
            ctx.set_status(t("Загрузка описания версии {version}…", version=version_id))
            ctx.download([FileSpec(info.url, json_path, sha1=info.sha1, label=f"{version_id}.json")],
                         t("Версия {version}", version=version_id))
        elif not json_path.exists():
            raise VersionError(t("Версия {version} не найдена", version=version_id))

        raw = self.read_json(version_id)
        parent = raw.get("inheritsFrom")
        if parent and parent != version_id:
            self.install(parent, ctx)
        merged = self.merged_json(version_id)

        ctx.check_cancelled()
        if parent and parent != version_id:
            self._reuse_parent_client(merged, parent)
        ctx.set_status(t("Загрузка клиента и библиотек ({version})…", version=version_id))
        ctx.download(self.collect_files(merged), t("Minecraft {version}: библиотеки", version=version_id))

        index_id, index = self._load_asset_index(merged)
        if index is not None:
            ctx.set_status(t("Загрузка ресурсов игры ({version})…", version=version_id))
            ctx.download(self.asset_files(index), t("Minecraft {version}: ресурсы", version=version_id))
            if index.get("virtual") or index.get("map_to_resources"):
                ctx.set_status(t("Подготовка ресурсов старой версии…"))
                self._copy_assets(index, self.paths.assets / "virtual" / "legacy")
        self.mark_installed(version_id)
        ctx.set_status(t("Версия {version} установлена", version=version_id))
        return merged

    def _reuse_parent_client(self, merged: dict[str, Any], parent_id: str) -> None:
        """Версии загрузчиков (Fabric, Forge…) используют копию клиента базовой версии в своей папке.

        Вместо повторной загрузки ~40 МБ копируем уже скачанный клиент; его SHA-1 затем проверит менеджер загрузок.
        """
        client = merged.get("downloads", {}).get("client")
        if not client or "jar" in merged:
            return
        version_id = merged["id"]
        dest = self.version_dir(version_id) / f"{version_id}.jar"
        src = self.version_dir(parent_id) / f"{parent_id}.jar"
        if dest.exists() or not src.exists():
            return
        if client.get("size") and src.stat().st_size != client["size"]:
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".copy")
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)

    def collect_files(self, merged: dict[str, Any]) -> list[FileSpec]:
        files: dict[str, FileSpec] = {}
        mc = self.paths.minecraft

        def add(spec: FileSpec) -> None:
            key = os.path.normcase(str(spec.dest))
            if key not in files:
                files[key] = spec

        version_id = merged["id"]
        client = merged.get("downloads", {}).get("client")
        if client and "jar" not in merged:
            add(FileSpec(client["url"], self.version_dir(version_id) / f"{version_id}.jar",
                         sha1=client.get("sha1"), size=client.get("size"), label=f"{version_id}.jar"))

        for lib in merged.get("libraries", []):
            if "rules" in lib and not parse_rule_list(lib["rules"], {}):
                continue
            name = lib.get("name", "")
            downloads = lib.get("downloads")
            base = lib.get("url") or DEFAULT_LIBRARY_URL
            if not base.endswith("/"):
                base += "/"
            if downloads:
                artifact = downloads.get("artifact")
                if artifact and artifact.get("url"):
                    rel = artifact.get("path") or maven_path(name)
                    add(FileSpec(artifact["url"], mc / "libraries" / rel, sha1=artifact.get("sha1"),
                                 size=artifact.get("size"), label=Path(rel).name))
            elif name:
                rel = maven_path(name)
                # без явного адреса репозитория мы лишь предполагаем libraries.minecraft.net —
                # такие файлы (например, jar старого Forge из установщика) не считаем обязательными
                add(FileSpec(base + rel, mc / "libraries" / rel, sha1=lib.get("sha1"), size=lib.get("size"),
                             label=Path(rel).name, optional="url" not in lib))
            native = get_natives(lib)
            if native:
                classifiers = (downloads or {}).get("classifiers", {})
                entry = classifiers.get(native)
                if entry and entry.get("url"):
                    rel = entry.get("path") or maven_path(f"{name}:{native}")
                    add(FileSpec(entry["url"], mc / "libraries" / rel, sha1=entry.get("sha1"),
                                 size=entry.get("size"), label=Path(rel).name))
                elif name:
                    rel = maven_path(f"{name}:{native}")
                    add(FileSpec(base + rel, mc / "libraries" / rel, label=Path(rel).name, optional=True))

        asset_index = merged.get("assetIndex")
        if asset_index:
            index_id = merged.get("assets", asset_index.get("id"))
            add(FileSpec(asset_index["url"], self.paths.assets / "indexes" / f"{index_id}.json",
                         sha1=asset_index.get("sha1"), size=asset_index.get("size"), label=f"{index_id}.json"))
        logging_cfg = merged.get("logging", {}).get("client", {}).get("file")
        if logging_cfg and logging_cfg.get("url"):
            add(FileSpec(logging_cfg["url"], self.paths.assets / "log_configs" / logging_cfg["id"],
                         sha1=logging_cfg.get("sha1"), size=logging_cfg.get("size"), optional=True))
        for name, sha1, size in fml_libraries(merged):
            add(FileSpec([mirror + name for mirror in FMLLIBS_MIRRORS], self.fmllib_path(name), sha1=sha1,
                         size=size, label=name))
        return list(files.values())

    def fmllib_path(self, name: str) -> Path:
        return self.paths.libraries / "net" / "minecraftforge" / "fmllibs" / name

    def _load_asset_index(self, merged: dict[str, Any]) -> tuple[str | None, dict | None]:
        asset_index = merged.get("assetIndex")
        if not asset_index:
            return None, None
        index_id = merged.get("assets", asset_index.get("id"))
        data = read_json(self.paths.assets / "indexes" / f"{index_id}.json")
        if not isinstance(data, dict):
            raise VersionError(t("Индекс ресурсов {id} повреждён", id=index_id))
        return index_id, data

    def asset_files(self, index: dict[str, Any]) -> list[FileSpec]:
        seen: set[str] = set()
        files: list[FileSpec] = []
        for obj in index.get("objects", {}).values():
            h = obj.get("hash", "").lower()
            if len(h) != 40 or h in seen:
                continue
            seen.add(h)
            files.append(FileSpec(f"{RESOURCES_URL}/{h[:2]}/{h}", self.paths.assets / "objects" / h[:2] / h,
                                  sha1=h, size=obj.get("size"), label=h[:10]))
        return files

    def _copy_assets(self, index: dict[str, Any], target_root: Path) -> None:
        """Старые версии читают ресурсы по именам (virtual / map_to_resources)."""
        for name, obj in index.get("objects", {}).items():
            h = obj.get("hash", "").lower()
            src = self.paths.assets / "objects" / h[:2] / h
            try:
                dest = target_root.joinpath(*[p for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")])
            except Exception:
                continue
            if not is_within(target_root, dest):
                continue
            if dest.exists() and dest.stat().st_size == obj.get("size"):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)

    def prepare_legacy_resources(self, merged: dict[str, Any], game_dir: Path) -> None:
        """Версии до 1.6: ресурсы (map_to_resources) и файлы старого Forge (lib/) копируются в папку игры."""
        _id, index = self._load_asset_index(merged)
        if index and index.get("map_to_resources"):
            self._copy_assets(index, game_dir / "resources")
        for name, _sha1, size in fml_libraries(merged):
            source, target = self.fmllib_path(name), game_dir / "lib" / name
            if source.is_file() and not (target.is_file() and target.stat().st_size == size):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)

    # ------------------------------------------------------------------ проверка
    def verify(self, version_id: str, deep: bool = False, limit: int = 20) -> list[str]:
        """Проверить файлы версии перед запуском. Возвращает список проблем (пустой — всё в порядке)."""
        problems: list[str] = []
        if not self.json_path(version_id).exists():
            return [t("нет файла версии {version}", version=version_id)]
        try:
            merged = self.merged_json(version_id)
        except VersionError as exc:
            return [str(exc)]
        specs = self.collect_files(merged)
        for spec in specs:
            if spec.optional:
                continue
            if not _file_ok(spec, deep):
                problems.append(spec.name)
                if len(problems) >= limit:
                    return problems
        try:
            _id, index = self._load_asset_index(merged)
        except VersionError as exc:
            problems.append(str(exc))
            return problems
        if index is not None:
            for spec in self.asset_files(index):
                if not _file_ok(spec, deep):
                    problems.append(t("ресурс {name}", name=spec.name))
                    if len(problems) >= limit:
                        break
        # библиотеки без адреса (созданы установщиком загрузчика) — только проверка наличия
        for lib in merged.get("libraries", []):
            if "rules" in lib and not parse_rule_list(lib["rules"], {}):
                continue
            artifact = lib.get("downloads", {}).get("artifact")
            if artifact is not None and not artifact.get("url") and artifact.get("path"):
                if not (self.paths.libraries / artifact["path"]).exists():
                    problems.append(Path(artifact["path"]).name)
        return problems

    # ------------------------------------------------------------------ natives
    def extract_natives(self, version_id: str, merged: dict[str, Any] | None = None) -> Path:
        """Распаковать нативные библиотеки (LWJGL 2/3 до 1.19) в отдельную папку версии."""
        merged = merged or self.merged_json(version_id)
        target = self.paths.natives / version_id
        stamp = target / ".lumen-natives"
        libs = [lib for lib in merged.get("libraries", [])
                if get_natives(lib) and not ("rules" in lib and not parse_rule_list(lib["rules"], {}))]
        signature = json.dumps(sorted(lib.get("name", "") for lib in libs))
        if stamp.exists() and stamp.read_text(encoding="utf-8") == signature:
            return target
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        for lib in libs:
            native = get_natives(lib)
            entry = lib.get("downloads", {}).get("classifiers", {}).get(native)
            rel = entry.get("path") if entry and entry.get("path") else maven_path(f"{lib['name']}:{native}")
            jar = self.paths.libraries / rel
            if not jar.exists():
                log.warning("Нет нативной библиотеки %s", jar)
                continue
            excludes = tuple(lib.get("extract", {}).get("exclude", [])) + ("META-INF/",)
            safe_extract_zip(jar, target, exclude=lambda name, ex=excludes: name.startswith(ex))
        stamp.write_text(signature, encoding="utf-8")
        return target


def _file_ok(spec: FileSpec, deep: bool) -> bool:
    try:
        st = Path(spec.dest).stat()
    except OSError:
        return False
    if spec.size is not None and st.st_size != spec.size:
        return False
    if deep and spec.sha1:
        from ..core.hashing import hash_file

        try:
            return hash_file(spec.dest) == spec.sha1.lower()
        except OSError:
            return False
    return True
