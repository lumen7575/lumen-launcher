"""Система профилей (сборок): у каждого профиля своя папка игры, моды, конфиги и настройки."""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..core.errors import ProfileError
from ..core.paths import AppPaths
from ..core.safety import is_within
from ..core.utils import new_id, slugify
from ..db.database import Database
from ..i18n import t
from ..settings.settings import Settings
from .models import LOADERS, Profile, ProfileSettings

log = logging.getLogger(__name__)

GAME_SUBDIRS = ("mods", "config", "resourcepacks", "shaderpacks", "saves")
ICON_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
_COPY_IGNORE = shutil.ignore_patterns("logs", "crash-reports", ".lumen-classpath.txt", "*.part")

Listener = Callable[[str, str], None]


class ProfileManager:
    def __init__(self, db: Database, paths: AppPaths, settings: Settings) -> None:
        self.db = db
        self.paths = paths
        self.settings = settings
        self._listeners: list[Listener] = []
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ события
    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _emit(self, event: str, profile_id: str) -> None:
        for fn in list(self._listeners):
            try:
                fn(event, profile_id)
            except Exception:  # pragma: no cover
                log.exception("Ошибка обработчика профилей")

    # ------------------------------------------------------------------ чтение
    def list(self) -> list[Profile]:
        rows = self.db.query("SELECT * FROM profiles ORDER BY COALESCE(last_played, 0) DESC, created_at DESC")
        return [Profile.from_row(r) for r in rows]

    def get(self, profile_id: str | None) -> Profile | None:
        if not profile_id:
            return None
        row = self.db.query_one("SELECT * FROM profiles WHERE id=?", (profile_id,))
        return Profile.from_row(row) if row else None

    def require(self, profile_id: str) -> Profile:
        profile = self.get(profile_id)
        if profile is None:
            raise ProfileError(t("Сборка не найдена"))
        return profile

    def recent(self, limit: int = 6) -> list[Profile]:
        rows = self.db.query("SELECT * FROM profiles WHERE last_played IS NOT NULL "
                             "ORDER BY last_played DESC LIMIT ?", (limit,))
        return [Profile.from_row(r) for r in rows]

    def game_dir(self, profile: Profile) -> Path:
        return self.paths.instance_dir(profile.folder)

    def content_dir(self, profile: Profile, content_type: str = "mod") -> Path:
        sub = {"mod": "mods", "resourcepack": "resourcepacks", "shader": "shaderpacks",
               "datapack": "datapacks"}.get(content_type, "mods")
        return self.game_dir(profile) / sub

    def icon_path(self, profile: Profile) -> Path | None:
        if profile.icon and profile.icon.startswith("file:"):
            path = self.game_dir(profile) / profile.icon[5:]
            return path if path.exists() else None
        return None

    def mods_count(self, profile_id: str) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM mods WHERE profile_id=? AND content_type='mod'",
                                  (profile_id,)) or 0)

    def effective(self, profile: Profile) -> dict[str, Any]:
        """Итоговые настройки запуска: значения профиля поверх глобальных."""
        s = profile.settings
        g = self.settings

        def pick(value: Any, key: str) -> Any:
            return value if value is not None else g.get(key)

        return {
            "memory_mb": int(pick(s.memory_mb, "memory_mb")),
            "min_memory_mb": int(g.get("min_memory_mb")),
            "java_path": pick(s.java_path, "java_path") or None,
            "jvm_args": pick(s.jvm_args, "jvm_args") or "",
            "game_args": pick(s.game_args, "game_args") or "",
            "custom_resolution": bool(pick(s.custom_resolution, "custom_resolution")),
            "width": int(pick(s.width, "window_width")),
            "height": int(pick(s.height, "window_height")),
            "fullscreen": bool(pick(s.fullscreen, "fullscreen")),
        }

    # ------------------------------------------------------------------ изменение
    def _unique_folder(self, name: str) -> str:
        base = slugify(name)
        existing = {r["folder"].lower() for r in self.db.query("SELECT folder FROM profiles")}
        candidate = base
        n = 2
        while candidate.lower() in existing or self.paths.instance_dir(candidate).exists():
            candidate = f"{base} ({n})"
            n += 1
        return candidate

    @staticmethod
    def _validate(name: str, mc_version: str, loader: str) -> str:
        name = (name or "").strip()
        if not name:
            raise ProfileError(t("Укажите название сборки"))
        if len(name) > 64:
            raise ProfileError(t("Название сборки слишком длинное (максимум 64 символа)"))
        if not mc_version:
            raise ProfileError(t("Не выбрана версия Minecraft"))
        if loader not in LOADERS:
            raise ProfileError(t("Неизвестный загрузчик модов: {loader}", loader=loader))
        return name

    def create(self, name: str, mc_version: str, loader: str = "vanilla", loader_version: str | None = None,
               *, icon: str | None = None, source: dict | None = None,
               settings: ProfileSettings | None = None) -> Profile:
        with self._lock:
            name = self._validate(name, mc_version, loader)
            folder = self._unique_folder(name)
            game_dir = self.paths.instance_dir(folder)
            for sub in GAME_SUBDIRS:
                (game_dir / sub).mkdir(parents=True, exist_ok=True)
            profile = Profile(id=new_id(), name=name, folder=folder, mc_version=mc_version, loader=loader,
                              loader_version=loader_version if loader != "vanilla" else None,
                              icon=icon, created_at=time.time(), settings=settings or ProfileSettings(),
                              source=source)
            self.db.execute(
                "INSERT INTO profiles(id, name, folder, mc_version, loader, loader_version, version_id, icon, "
                "created_at, last_played, play_time, settings, source, sort_order) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (profile.id, profile.name, profile.folder, profile.mc_version, profile.loader,
                 profile.loader_version, None, profile.icon, profile.created_at, None, 0.0,
                 profile.settings.to_json(), json.dumps(source) if source else None, 0),
            )
        log.info("Создана сборка %s (%s)", name, profile.summary)
        self._emit("created", profile.id)
        return profile

    def save(self, profile: Profile) -> None:
        self._validate(profile.name, profile.mc_version, profile.loader)
        self.db.execute(
            "UPDATE profiles SET name=?, mc_version=?, loader=?, loader_version=?, version_id=?, icon=?, "
            "last_played=?, play_time=?, settings=?, source=?, sort_order=? WHERE id=?",
            (profile.name.strip(), profile.mc_version, profile.loader,
             profile.loader_version if profile.loader != "vanilla" else None, profile.version_id, profile.icon,
             profile.last_played, profile.play_time, profile.settings.to_json(),
             json.dumps(profile.source) if profile.source else None, profile.sort_order, profile.id),
        )
        self._emit("updated", profile.id)

    def rename(self, profile_id: str, new_name: str) -> Profile:
        profile = self.require(profile_id)
        profile.name = self._validate(new_name, profile.mc_version, profile.loader)
        self.save(profile)
        return profile

    def change_version(self, profile_id: str, mc_version: str, loader: str, loader_version: str | None) -> Profile:
        profile = self.require(profile_id)
        self._validate(profile.name, mc_version, loader)
        profile.mc_version = mc_version
        profile.loader = loader
        profile.loader_version = loader_version if loader != "vanilla" else None
        profile.version_id = None  # будет определён/установлен при следующем запуске
        self.save(profile)
        return profile

    def set_installed_version(self, profile_id: str, version_id: str) -> None:
        self.db.execute("UPDATE profiles SET version_id=? WHERE id=?", (version_id, profile_id))
        self._emit("updated", profile_id)

    def set_icon(self, profile_id: str, image: Path | None) -> Profile:
        profile = self.require(profile_id)
        game_dir = self.game_dir(profile)
        for old in game_dir.glob("lumen-icon.*"):
            old.unlink(missing_ok=True)
        if image is None:
            profile.icon = None
        else:
            image = Path(image)
            if image.suffix.lower() not in ICON_EXTENSIONS:
                raise ProfileError(t("Поддерживаются изображения PNG, JPG, WEBP и GIF"))
            if image.stat().st_size > 5 * 1024 * 1024:
                raise ProfileError(t("Изображение слишком большое (максимум 5 МБ)"))
            target = game_dir / f"lumen-icon{image.suffix.lower()}"
            shutil.copyfile(image, target)
            profile.icon = f"file:{target.name}"
        self.save(profile)
        return profile

    def set_icon_bytes(self, profile_id: str, data: bytes, ext: str = ".png") -> None:
        profile = self.require(profile_id)
        target = self.game_dir(profile) / f"lumen-icon{ext}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        profile.icon = f"file:{target.name}"
        self.save(profile)

    def copy(self, profile_id: str, new_name: str) -> Profile:
        source = self.require(profile_id)
        new = self.create(new_name, source.mc_version, source.loader, source.loader_version, icon=source.icon,
                          source=source.source, settings=source.settings)
        src_dir, dst_dir = self.game_dir(source), self.game_dir(new)
        if src_dir.exists():
            shutil.copytree(src_dir, dst_dir, ignore=_COPY_IGNORE, dirs_exist_ok=True)
        with self.db.transaction() as conn:
            cols = ("content_type, file_name, enabled, provider, project_id, version_id, title, version_number, "
                    "author, icon_url, description, sha1, sha512, size, game_versions, loaders, dependencies, "
                    "meta, reason, installed_at")
            conn.execute(f"INSERT INTO mods(profile_id, {cols}) SELECT ?, {cols} FROM mods WHERE profile_id=?",
                         (new.id, source.id))
        new.version_id = source.version_id
        self.save(new)
        self._emit("updated", new.id)
        return new

    def delete(self, profile_id: str, *, delete_files: bool = True) -> None:
        profile = self.require(profile_id)
        game_dir = self.game_dir(profile)
        self.db.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
        if delete_files and game_dir.exists():
            if not is_within(self.paths.instances, game_dir) or game_dir == self.paths.instances:
                raise ProfileError(t("Папка сборки вне каталога сборок — удаление отменено"))
            try:
                from send2trash import send2trash

                send2trash(str(game_dir))
                log.info("Папка сборки %s перемещена в корзину", game_dir)
            except Exception:
                log.warning("Корзина недоступна, папка сборки удаляется безвозвратно: %s", game_dir)
                shutil.rmtree(game_dir, ignore_errors=True)
        if self.settings.get("last_profile_id") == profile_id:
            self.settings.set("last_profile_id", "")
        self._emit("deleted", profile_id)

    # ------------------------------------------------------------------ статистика
    def record_launch(self, profile_id: str) -> int:
        now = time.time()
        self.db.execute("UPDATE profiles SET last_played=? WHERE id=?", (now, profile_id))
        cur = self.db.execute("INSERT INTO play_sessions(profile_id, started) VALUES(?, ?)", (profile_id, now))
        self.settings.set("last_profile_id", profile_id)
        self._emit("updated", profile_id)
        return int(cur.lastrowid or 0)

    def record_exit(self, session_id: int, profile_id: str, seconds: float, exit_code: int | None) -> None:
        self.db.execute("UPDATE play_sessions SET ended=?, exit_code=? WHERE id=?",
                        (time.time(), exit_code, session_id))
        self.db.execute("UPDATE profiles SET play_time = play_time + ? WHERE id=?", (max(0.0, seconds), profile_id))
        self._emit("updated", profile_id)
