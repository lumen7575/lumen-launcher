"""Каталоги лаунчера на диске."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .. import APP_ID
from ..distribution import app_dir

PORTABLE_MARKER = "portable.txt"
DEV_DATA_DIR = ".dev-data"


def data_mode() -> str:
    """Откуда берутся данные: env (LUMEN_DATA_DIR), portable, dev (запуск из исходников) или user."""
    if os.environ.get("LUMEN_DATA_DIR"):
        return "env"
    if (app_dir() / PORTABLE_MARKER).is_file():
        return "portable"
    if not getattr(sys, "frozen", False):
        return "dev"
    return "user"


def default_data_root() -> Path:
    """Корень данных.

    * LUMEN_DATA_DIR — явно заданная папка (тесты, особые случаи);
    * portable.txt рядом с программой — папка data рядом с программой (флешка);
    * запуск из исходников — .dev-data в проекте: разработка не трогает данные игрока;
    * установленная программа — папка данных пользователя в системе (user_data_root).
    """
    mode = data_mode()
    if mode == "env":
        return Path(os.environ["LUMEN_DATA_DIR"]).expanduser().resolve()
    if mode == "portable":
        return app_dir() / "data"
    if mode == "dev":
        return app_dir() / DEV_DATA_DIR
    return user_data_root()


def user_data_root(platform: str | None = None) -> Path:
    """Папка данных установленной программы.

    Windows: %APPDATA%\\LumenLauncher; macOS: ~/Library/Application Support/LumenLauncher;
    Linux и др.: $XDG_DATA_HOME/LumenLauncher (по умолчанию ~/.local/share/LumenLauncher).
    """
    platform = platform or sys.platform
    if platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    elif platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / APP_ID


class AppPaths:
    """Все пути лаунчера. Общие файлы игры и папку сборок можно переопределить настройками."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root else default_data_root()
        self.db_file = self.root / "lumen.db"
        self.logs = self.root / "logs"
        self.cache = self.root / "cache"
        self.images = self.cache / "images"
        self.mod_icons = self.cache / "mod-icons"
        self.backups = self.root / "backups"
        self.db_backups = self.backups / "database"
        self.profile_backups = self.backups / "profiles"
        self.temp = self.root / "temp"
        self.default_minecraft = self.root / "minecraft"
        self.default_instances = self.root / "instances"
        self.minecraft = self.default_minecraft
        self.instances = self.default_instances

    def apply_overrides(self, minecraft_dir: str | None = None, instances_dir: str | None = None) -> None:
        self.minecraft = Path(minecraft_dir) if minecraft_dir else self.default_minecraft
        self.instances = Path(instances_dir) if instances_dir else self.default_instances

    # --- общие файлы игры -------------------------------------------------
    @property
    def versions(self) -> Path:
        return self.minecraft / "versions"

    @property
    def libraries(self) -> Path:
        return self.minecraft / "libraries"

    @property
    def assets(self) -> Path:
        return self.minecraft / "assets"

    @property
    def runtime(self) -> Path:
        return self.minecraft / "runtime"

    @property
    def natives(self) -> Path:
        return self.minecraft / "natives"

    def instance_dir(self, folder: str) -> Path:
        return self.instances / folder

    def ensure(self) -> None:
        for p in (
            self.root, self.logs, self.cache, self.images, self.mod_icons, self.backups,
            self.db_backups, self.profile_backups, self.temp, self.minecraft, self.instances,
            self.versions, self.libraries, self.assets, self.runtime,
        ):
            p.mkdir(parents=True, exist_ok=True)
