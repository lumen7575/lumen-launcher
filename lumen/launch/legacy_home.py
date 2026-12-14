"""Папка игры для Minecraft до 1.6.

Эти версии (и Forge для 1.5.2) не берут папку из --gameDir для своих данных: настройки, миры, логи, ресурсы и
библиотеки Forge они кладут в «системную» папку Minecraft — %APPDATA%\\.minecraft в Windows, ~/.minecraft в Linux,
~/Library/Application Support/minecraft в macOS. Так ведёт себя и официальный лаунчер. Чтобы каждая сборка жила в
своей папке и не трогала чужую .minecraft, для процесса игры подменяется «домашняя» папка: в ней лежит ссылка
на папку сборки с тем именем, которое ищет игра (в Windows — точка соединения, она не требует прав администратора).
"""
from __future__ import annotations

import hashlib
import logging
import os
import stat
import sys
from pathlib import Path
from typing import Any

from ..versions.installer import fml_libraries

log = logging.getLogger(__name__)


def needs_legacy_home(merged: dict[str, Any]) -> bool:
    return merged.get("assets") == "pre-1.6" or bool(fml_libraries(merged))


def _link_name(platform: str) -> Path:
    if platform == "darwin":
        return Path("Library") / "Application Support" / "minecraft"
    return Path(".minecraft")


def _is_junction(path: Path) -> bool:
    """Path.is_junction — с Python 3.12; в сборке для Windows 7 (3.8) — по тегу точки повторного анализа."""
    if hasattr(path, "is_junction"):
        return path.is_junction()
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT
    except (OSError, AttributeError):
        return False


def _is_link(path: Path) -> bool:
    return path.is_symlink() or _is_junction(path)


def _same_dir(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def link_dir(link: Path, target: Path) -> None:
    """Создать (или перенаправить) ссылку-каталог link → target."""
    if _is_link(link):
        if _same_dir(link, target):
            return
        _remove_link(link)  # удаляется только сама ссылка
    elif link.exists():
        raise OSError(f"{link} уже существует и это не ссылка")
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _remove_link(link: Path) -> None:
    if _is_junction(link):
        os.rmdir(link)
    else:
        link.unlink()


def cleanup_stale_homes(homes_root: Path) -> None:
    """Убрать ссылки на удалённые сборки. Удаляются только сами ссылки и опустевшие папки, не их содержимое."""
    if not homes_root.is_dir():
        return
    for home in homes_root.iterdir():
        for name in (Path(".minecraft"), _link_name("darwin")):
            link = home / name
            if _is_link(link) and not link.exists():  # exists() идёт по ссылке: цели больше нет
                try:
                    _remove_link(link)
                except OSError:
                    continue
        for folder in (home / "Library" / "Application Support", home / "Library", home):
            try:
                folder.rmdir()  # только пустые
            except OSError:
                pass


def prepare_legacy_home(homes_root: Path, game_dir: Path,
                        platform: str | None = None) -> tuple[dict[str, str], list[str]]:
    """Вернуть (переменные окружения, аргументы JVM), чтобы старая игра считала своей папкой game_dir.

    Если ссылку создать не удалось (например, папка сборки на сетевом диске), игра запустится как раньше —
    с данными в системной папке Minecraft; это записывается в журнал.
    """
    platform = platform or sys.platform
    game_dir = Path(game_dir).resolve()
    key = hashlib.sha1(os.path.normcase(str(game_dir)).encode("utf-8")).hexdigest()[:16]
    home = Path(homes_root) / key
    try:
        cleanup_stale_homes(Path(homes_root))
        link_dir(home / _link_name(platform), game_dir)
    except OSError as exc:
        log.warning("Не удалось подготовить папку игры для старой версии (%s): %s", game_dir, exc)
        return {}, []
    if platform.startswith("win"):
        return {"APPDATA": str(home)}, []  # getAppDir() в Windows смотрит на %APPDATA%
    return {}, [f"-Duser.home={home}"]
