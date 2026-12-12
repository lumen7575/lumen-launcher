"""Настройки лаунчера (хранятся в SQLite, значения — JSON)."""
from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable

from .. import distribution
from ..core.utils import recommended_memory_mb
from ..db.database import Database

log = logging.getLogger(__name__)

DEFAULT_JVM_ARGS = (
    "-XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=200 "
    "-XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC -XX:G1NewSizePercent=30 "
    "-XX:G1MaxNewSizePercent=40 -XX:G1HeapRegionSize=8M -XX:G1ReservePercent=20"
)


def _defaults() -> dict[str, Any]:
    return {
        # внешний вид
        "language": "ru",
        "theme": "dark",
        "accent": "emerald",
        "animations": True,
        # пути (пусто — по умолчанию внутри папки данных)
        "minecraft_dir": "",
        "instances_dir": "",
        # игра по умолчанию (профиль может переопределить)
        "memory_mb": recommended_memory_mb(),
        "min_memory_mb": 512,
        "jvm_args": DEFAULT_JVM_ARGS,
        "game_args": "",
        "java_path": "",
        "custom_resolution": False,
        "window_width": 1280,
        "window_height": 720,
        "fullscreen": False,
        "after_launch": "keep",  # keep | minimize | close
        # загрузки
        "download_threads": 8,
        "download_speed_limit_kb": 0,
        "download_retries": 3,
        # версии
        "show_snapshots": False,
        "show_old_versions": False,
        # моды
        "mod_provider": "modrinth",
        "curseforge_api_key": "",
        # авторизация
        "msa_client_id": "",
        # обновления лаунчера
        "update_manifest_url": "",
        "check_updates_on_start": True,
        # состояние
        "last_profile_id": "",
        "window_geometry": "",
    }


class Settings:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._defaults = _defaults()
        self._defaults.update(distribution.load())
        self._values: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._listeners: list[Callable[[str, Any], None]] = []
        self._load()

    def _load(self) -> None:
        for row in self._db.query("SELECT key, value FROM settings"):
            try:
                self._values[row["key"]] = json.loads(row["value"])
            except ValueError:
                log.warning("Повреждённое значение настройки %s — используется значение по умолчанию", row["key"])

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if key in self._values:
                value = self._values[key]
                # пустое значение ключа распространителя не должно перекрывать distribution.json
                if not (value == "" and key in distribution.KEYS):
                    return value
        if key in self._defaults:
            return self._defaults[key]
        return default

    def default(self, key: str) -> Any:
        return self._defaults.get(key)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if self._values.get(key, self._defaults.get(key)) == value and key in self._values:
                return
            self._values[key] = value
        self._db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        for fn in list(self._listeners):
            try:
                fn(key, value)
            except Exception:  # pragma: no cover
                log.exception("Ошибка обработчика настройки %s", key)

    def reset(self, key: str) -> None:
        with self._lock:
            self._values.pop(key, None)
        self._db.execute("DELETE FROM settings WHERE key=?", (key,))
        for fn in list(self._listeners):
            fn(key, self.get(key))

    def add_listener(self, fn: Callable[[str, Any], None]) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[str, Any], None]) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def as_dict(self) -> dict[str, Any]:
        data = dict(self._defaults)
        with self._lock:
            data.update(self._values)
        return data
