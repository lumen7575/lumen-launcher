"""Импорт/экспорт сборок и резервные копии.

Форматы:
* собственный ``.zip`` (lumen-profile.json + папка game/) — полная копия сборки;
* ``.mrpack`` (Modrinth) — импорт и экспорт;
* ``.zip`` CurseForge (manifest.json) — импорт при наличии API-ключа CurseForge.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .. import VERSION
from ..core.errors import ProfileError
from ..core.safety import is_within, safe_extract_zip, safe_join, safe_relpath
from ..core.tasks import OperationContext
from ..downloads import FileSpec
from ..i18n import t
from .manager import ProfileManager
from .models import Profile, ProfileSettings

log = logging.getLogger(__name__)

MANIFEST_NAME = "lumen-profile.json"
EXCLUDE_DIRS = {"logs", "crash-reports", "screenshots"}
EXCLUDE_FILES = {".lumen-classpath.txt"}
MRPACK_ALLOWED_HOSTS = {"cdn.modrinth.com", "github.com", "raw.githubusercontent.com", "gitlab.com"}
MRPACK_LOADERS = {"fabric-loader": "fabric", "quilt-loader": "quilt", "forge": "forge", "neoforge": "neoforge"}


@dataclass
class ImportInfo:
    kind: str  # lumen | mrpack | curseforge
    name: str
    mc_version: str
    loader: str
    loader_version: str | None
    files: int


@dataclass
class BackupInfo:
    path: Path
    created: float
    size: int
    note: str


def _walk_game_dir(root: Path, include_saves: bool = True):
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS and (include_saves or d != "saves")]
        for name in filenames:
            if name in EXCLUDE_FILES or name.endswith((".part", ".tmp")):
                continue
            path = Path(dirpath) / name
            yield path, (rel_dir / name).as_posix()


class ProfileTransfer:
    def __init__(self, profiles: ProfileManager, mods: Any, http: Any) -> None:
        self.profiles = profiles
        self.mods = mods
        self.http = http
        self.paths = profiles.paths

    # ------------------------------------------------------------------ экспорт
    def export_zip(self, profile: Profile, dest: Path, ctx: OperationContext, include_saves: bool = True) -> Path:
        game_dir = self.profiles.game_dir(profile)
        rows = self.profiles.db.query("SELECT * FROM mods WHERE profile_id=?", (profile.id,))
        manifest = {
            "format": 1, "launcher": f"Lumen {VERSION}", "exported": time.time(),
            "profile": {"name": profile.name, "mc_version": profile.mc_version, "loader": profile.loader,
                        "loader_version": profile.loader_version, "settings": json.loads(profile.settings.to_json()),
                        "source": profile.source, "icon": profile.icon},
            "mods": [{k: row[k] for k in row.keys() if k not in ("id", "profile_id")} for row in rows],
        }
        files = list(_walk_game_dir(game_dir, include_saves))
        tmp = dest.with_name(dest.name + ".part")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
            for i, (path, rel) in enumerate(files):
                ctx.check_cancelled()
                ctx.set_progress(i / max(1, len(files)))
                zf.write(path, "game/" + rel)
        os.replace(tmp, dest)
        return dest

    def export_mrpack(self, profile: Profile, dest: Path, ctx: OperationContext) -> Path:
        """Экспорт в формат Modrinth: моды с Modrinth — ссылками, остальное — в overrides."""
        game_dir = self.profiles.game_dir(profile)
        installed = self.mods.all_installed(profile)
        modrinth = self.mods.providers.get("modrinth")
        by_sha1: dict[str, Any] = {}
        known = [m for m in installed if m.provider == "modrinth" and m.sha1 and m.enabled]
        if known and modrinth is not None:
            ctx.set_status(t("Получение ссылок Modrinth…"))
            found = modrinth.identify([m.sha1 for m in known])
            for mod in known:
                version = found.get(mod.sha1)
                if version is None:
                    continue
                for f in version.files:
                    if f.sha1 == mod.sha1 and f.url:
                        by_sha1[mod.sha1] = (mod, f)
        folders = {"mod": "mods", "resourcepack": "resourcepacks", "shader": "shaderpacks"}
        index_files = []
        linked_paths: set[str] = set()
        for sha1, (mod, f) in by_sha1.items():
            rel = f"{folders.get(mod.content_type, 'mods')}/{mod.file_name}"
            linked_paths.add(rel)
            index_files.append({"path": rel, "hashes": {"sha1": f.sha1, "sha512": f.sha512 or mod.sha512},
                                "env": {"client": "required", "server": "required"}, "downloads": [f.url],
                                "fileSize": f.size or mod.size or 0})
        deps = {"minecraft": profile.mc_version}
        loader_key = {v: k for k, v in MRPACK_LOADERS.items()}.get(profile.loader)
        if loader_key and profile.loader_version:
            deps[loader_key] = profile.loader_version
        index = {"formatVersion": 1, "game": "minecraft", "versionId": time.strftime("%Y.%m.%d"),
                 "name": profile.name, "summary": t("Экспортировано из Lumen Launcher"), "files": index_files,
                 "dependencies": deps}
        tmp = dest.with_name(dest.name + ".part")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("modrinth.index.json", json.dumps(index, ensure_ascii=False, indent=2))
            files = [(p, rel) for p, rel in _walk_game_dir(game_dir, include_saves=False)
                     if rel not in linked_paths and not rel.endswith(".disabled") and not rel.startswith("lumen-icon")]
            for i, (path, rel) in enumerate(files):
                ctx.check_cancelled()
                ctx.set_progress(i / max(1, len(files)))
                zf.write(path, "overrides/" + rel)
        os.replace(tmp, dest)
        return dest

    # ------------------------------------------------------------------ импорт
    def inspect(self, archive: Path) -> ImportInfo:
        try:
            with zipfile.ZipFile(archive) as zf:
                names = set(zf.namelist())
                if MANIFEST_NAME in names:
                    data = json.loads(zf.read(MANIFEST_NAME))
                    p = data.get("profile", {})
                    return ImportInfo("lumen", p.get("name", archive.stem), p.get("mc_version", ""),
                                      p.get("loader", "vanilla"), p.get("loader_version"), len(names))
                if "modrinth.index.json" in names:
                    data = json.loads(zf.read("modrinth.index.json"))
                    deps = data.get("dependencies", {})
                    loader, loader_version = "vanilla", None
                    for key, value in deps.items():
                        if key in MRPACK_LOADERS:
                            loader, loader_version = MRPACK_LOADERS[key], value
                    return ImportInfo("mrpack", data.get("name", archive.stem), deps.get("minecraft", ""), loader,
                                      loader_version, len(data.get("files", [])))
                if "manifest.json" in names:
                    data = json.loads(zf.read("manifest.json"))
                    if data.get("manifestType") == "minecraftModpack":
                        mc = data.get("minecraft", {})
                        loader, loader_version = "vanilla", None
                        primary = next((ml for ml in mc.get("modLoaders", []) if ml.get("primary")),
                                       (mc.get("modLoaders") or [{}])[0])
                        loader_id = primary.get("id", "")
                        for prefix in ("neoforge", "forge", "fabric", "quilt"):
                            if loader_id.startswith(prefix + "-"):
                                loader, loader_version = prefix, loader_id[len(prefix) + 1:]
                                break
                        return ImportInfo("curseforge", data.get("name", archive.stem), mc.get("version", ""),
                                          loader, loader_version, len(data.get("files", [])))
        except (zipfile.BadZipFile, ValueError, KeyError, OSError) as exc:
            raise ProfileError(t("Не удалось прочитать архив сборки: {error}", error=str(exc))) from exc
        raise ProfileError(t("Неизвестный формат архива. Поддерживаются .zip Lumen, .mrpack и .zip CurseForge."))

    def import_archive(self, archive: Path, ctx: OperationContext, name: str | None = None,
                       source: dict | None = None) -> Profile:
        info = self.inspect(archive)
        if not info.mc_version:
            raise ProfileError(t("В архиве не указана версия Minecraft"))
        profile = self.profiles.create(name or info.name, info.mc_version, info.loader, info.loader_version,
                                       source=source)
        try:
            if info.kind == "lumen":
                self._import_lumen(archive, profile, ctx)
            elif info.kind == "mrpack":
                self._import_mrpack(archive, profile, ctx)
            else:
                self._import_curseforge(archive, profile, ctx)
        except BaseException:
            log.warning("Импорт не удался, удаляю частично созданную сборку %s", profile.name)
            try:
                self.profiles.delete(profile.id, delete_files=True)
            except Exception:
                log.exception("Не удалось удалить незавершённую сборку")
            raise
        return self.profiles.require(profile.id)

    def _import_lumen(self, archive: Path, profile: Profile, ctx: OperationContext) -> None:
        game_dir = self.profiles.game_dir(profile)
        ctx.set_status(t("Распаковка сборки…"))
        safe_extract_zip(archive, game_dir, prefix="game")
        with zipfile.ZipFile(archive) as zf:
            data = json.loads(zf.read(MANIFEST_NAME))
        p = data.get("profile", {})
        profile.settings = ProfileSettings.from_json(json.dumps(p.get("settings", {})))
        if isinstance(p.get("icon"), str) and p["icon"].startswith("file:"):
            profile.icon = p["icon"]
        self.profiles.save(profile)
        columns = ("content_type", "file_name", "enabled", "provider", "project_id", "version_id", "title",
                   "version_number", "author", "icon_url", "description", "sha1", "sha512", "size", "game_versions",
                   "loaders", "dependencies", "meta", "reason", "installed_at")
        for mod in data.get("mods", []):
            values = [mod.get(c) for c in columns]
            if not values[1]:
                continue
            self.profiles.db.execute(
                f"INSERT OR IGNORE INTO mods(profile_id, {', '.join(columns)}) VALUES(?{', ?' * len(columns)})",
                [profile.id] + [v if v is not None else d for v, d in zip(values, [
                    "mod", "", 1, None, None, None, None, None, None, None, None, None, None, None, "[]", "[]", "[]",
                    "{}", "user", time.time()])])
        for content_type in ("mod", "resourcepack", "shader"):
            self.mods.sync(profile, content_type)

    def _import_mrpack(self, archive: Path, profile: Profile, ctx: OperationContext) -> None:
        game_dir = self.profiles.game_dir(profile)
        with zipfile.ZipFile(archive) as zf:
            index = json.loads(zf.read("modrinth.index.json"))
        specs = []
        for f in index.get("files", []):
            env = f.get("env") or {}
            if env.get("client") == "unsupported":
                continue
            rel = safe_relpath(f.get("path", ""))
            target = safe_join(game_dir, rel)
            urls = [u for u in f.get("downloads", []) if urlparse(u).hostname in MRPACK_ALLOWED_HOSTS
                    and u.startswith("https://")]
            if not urls:
                raise ProfileError(t("Файл {path} в модпаке ссылается на недоверенный источник", path=rel))
            hashes = f.get("hashes") or {}
            specs.append(FileSpec(urls, target, sha1=hashes.get("sha1"), sha512=hashes.get("sha512"),
                                  size=f.get("fileSize"), label=Path(rel).name))
        ctx.set_status(t("Загрузка файлов модпака ({n})…", n=len(specs)))
        ctx.download(specs, t("Модпак «{name}»", name=profile.name))
        ctx.set_status(t("Распаковка настроек модпака…"))
        for prefix in ("overrides", "client-overrides"):
            safe_extract_zip(archive, game_dir, prefix=prefix)
        self._finish_import(profile)

    def _import_curseforge(self, archive: Path, profile: Profile, ctx: OperationContext) -> None:
        cf = self.mods.providers.get("curseforge")
        if cf is None or not cf.available():
            raise ProfileError(t("Для импорта модпаков CurseForge нужен API-ключ CurseForge (Настройки → Моды)"))
        with zipfile.ZipFile(archive) as zf:
            manifest = json.loads(zf.read("manifest.json"))
        file_ids = [int(f["fileID"]) for f in manifest.get("files", []) if f.get("required", True)]
        ctx.set_status(t("Получение списка файлов CurseForge…"))
        data = cf._post("/mods/files", {"fileIds": file_ids}) if file_ids else {"data": []}
        game_dir = self.profiles.game_dir(profile)
        specs, blocked = [], []
        for f in data.get("data", []):
            version = cf._version(f)
            file = version.primary_file
            if file is None:
                continue
            if not file.url:
                blocked.append(file.filename)
                continue
            folder = "resourcepacks" if file.filename.lower().endswith(".zip") else "mods"
            specs.append(FileSpec(file.url, safe_join(game_dir, folder, file.filename), sha1=file.sha1,
                                  size=file.size, label=file.filename))
        ctx.download(specs, t("Модпак «{name}»", name=profile.name))
        overrides = manifest.get("overrides", "overrides")
        safe_extract_zip(archive, game_dir, prefix=overrides)
        self._finish_import(profile)
        if blocked:
            raise ProfileError(t("Сборка импортирована, но {n} файл(ов) автор запретил скачивать сторонним "
                                 "лаунчерам. Скачайте их вручную с CurseForge: {files}", n=len(blocked),
                                 files=", ".join(blocked[:8])))

    def _finish_import(self, profile: Profile) -> None:
        for content_type in ("mod", "resourcepack", "shader"):
            self.mods.sync(profile, content_type)
        try:
            self.mods.identify_local(profile, "mod")
        except Exception as exc:
            log.info("Не удалось определить моды: %s", exc)
        self.profiles.db.execute("UPDATE mods SET reason='user' WHERE profile_id=?", (profile.id,))

    # ------------------------------------------------------------------ резервные копии
    def backup_dir(self, profile: Profile) -> Path:
        return self.paths.profile_backups / profile.id

    def backup(self, profile: Profile, ctx: OperationContext, note: str = "") -> Path:
        folder = self.backup_dir(profile)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        target = folder / f"{stamp}.zip"
        n = 2
        while target.exists():  # несколько копий в одну секунду не должны перезаписывать друг друга
            target = folder / f"{stamp}-{n}.zip"
            n += 1
        game_dir = self.profiles.game_dir(profile)
        files = list(_walk_game_dir(game_dir))
        tmp = target.with_name(target.name + ".part")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as zf:
            zf.writestr("lumen-backup.json", json.dumps({"profile": profile.name, "created": time.time(),
                                                         "note": note}, ensure_ascii=False))
            for i, (path, rel) in enumerate(files):
                ctx.check_cancelled()
                ctx.set_progress(i / max(1, len(files)))
                zf.write(path, "game/" + rel)
        os.replace(tmp, target)
        return target

    def list_backups(self, profile: Profile) -> list[BackupInfo]:
        folder = self.backup_dir(profile)
        result = []
        if folder.is_dir():
            for path in sorted(folder.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
                note = ""
                try:
                    with zipfile.ZipFile(path) as zf:
                        note = json.loads(zf.read("lumen-backup.json")).get("note", "")
                except (KeyError, ValueError, zipfile.BadZipFile, OSError):
                    pass
                st = path.stat()
                result.append(BackupInfo(path, st.st_mtime, st.st_size, note))
        return result

    def restore_backup(self, profile: Profile, backup: Path, ctx: OperationContext) -> None:
        if not is_within(self.backup_dir(profile), backup):
            raise ProfileError(t("Резервная копия не относится к этой сборке"))
        ctx.set_status(t("Сохранение текущего состояния перед восстановлением…"))
        self.backup(profile, ctx, note=t("Автоматически перед восстановлением"))
        game_dir = self.profiles.game_dir(profile)
        stage = Path(tempfile.mkdtemp(prefix="restore-", dir=self.paths.temp))
        try:
            ctx.set_status(t("Распаковка резервной копии…"))
            safe_extract_zip(backup, stage, prefix="game")
            ctx.check_cancelled()
            for entry in list(game_dir.iterdir()):
                if entry.name in EXCLUDE_DIRS:
                    continue
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            for entry in stage.iterdir():
                shutil.move(str(entry), str(game_dir / entry.name))
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        for content_type in ("mod", "resourcepack", "shader"):
            self.mods.sync(profile, content_type)

    def delete_backup(self, profile: Profile, backup: Path) -> None:
        if is_within(self.backup_dir(profile), backup) and backup.exists():
            backup.unlink()
