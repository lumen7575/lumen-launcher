"""Lumen Launcher — современный лаунчер Minecraft: Java Edition."""

APP_NAME = "Lumen Launcher"
APP_ID = "LumenLauncher"
VERSION = "1.5.0"
USER_AGENT = f"LumenLauncher/{VERSION} (Windows; +minecraft-launcher)"

__all__ = ["APP_NAME", "APP_ID", "VERSION", "USER_AGENT"]

# сборка для Windows 7: Qt 5 (PySide2) под именами PySide6 — до первого импорта Qt где бы то ни было
from . import qt5compat as _qt5compat  # noqa: E402

_qt5compat.install()
