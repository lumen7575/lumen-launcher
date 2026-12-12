"""Автообновление лаунчера.

Лаунчер читает JSON-манифест по адресу из настроек (например, файл в релизах GitHub):

    {"version": "1.1.0", "url": "https://.../LumenLauncher-1.1.0.zip",
     "sha256": "<hex>", "notes": "Что нового", "size": 12345678}

Архив скачивается, проверяется SHA-256 и после закрытия лаунчера распаковывается поверх папки
программы (через отдельный скрипт), затем лаунчер перезапускается.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .. import VERSION
from ..core.errors import LauncherError
from ..core.http import HttpClient
from ..core.paths import AppPaths
from ..core.tasks import OperationContext
from ..core.utils import CREATE_NO_WINDOW
from ..downloads import FileSpec
from ..i18n import t
from ..settings.settings import Settings

log = logging.getLogger(__name__)


def parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text or "")[:4]) or (0,)


@dataclass
class UpdateInfo:
    version: str
    url: str  # архив для обновления «на месте» (Windows); может быть пустым
    sha256: str
    notes: str
    size: int | None
    download_page: str = ""  # установщик/страница для ручной загрузки на этой системе


def platform_name() -> str:
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def app_dir() -> Path:
    from ..distribution import app_dir as _app_dir

    return _app_dir()


def _writable(folder: Path) -> bool:
    try:
        probe = folder / f".lumen-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


class Updater:
    def __init__(self, http: HttpClient, paths: AppPaths, settings: Settings) -> None:
        self.http = http
        self.paths = paths
        self.settings = settings

    @property
    def configured(self) -> bool:
        return bool((self.settings.get("update_manifest_url") or "").strip())

    def check(self) -> UpdateInfo | None:
        url = (self.settings.get("update_manifest_url") or "").strip()
        if not url:
            return None
        if not url.startswith("https://"):
            raise LauncherError(t("Адрес манифеста обновлений должен начинаться с https://"))
        data = self.http.get_json(url)
        version = str(data.get("version", ""))
        if not version or parse_version(version) <= parse_version(VERSION):
            return None
        page = str((data.get("downloads") or {}).get(platform_name(), ""))
        if page and not page.startswith("https://"):
            page = ""
        download = str(data.get("url", "")) if platform_name() == "windows" else ""
        sha256 = str(data.get("sha256", "")).lower()
        if download and (not download.startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", sha256)):
            raise LauncherError(t("Манифест обновления некорректен: нужны https-ссылка и SHA-256"))
        return UpdateInfo(version, download, sha256, str(data.get("notes", "")), data.get("size"), page)

    def can_install_in_place(self, info: UpdateInfo) -> bool:
        """Windows: архив распаковывается поверх папки программы — нужна запись в неё.

        На macOS/Linux программу обновляет установщик новой версии (dmg/deb), поэтому лаунчер открывает
        страницу загрузки, а не подменяет файлы сам.
        """
        return platform_name() == "windows" and bool(info.url) and _writable(app_dir())

    def download(self, info: UpdateInfo, ctx: OperationContext) -> Path:
        target = self.paths.temp / "update" / f"LumenLauncher-{info.version}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        ctx.download([FileSpec(info.url, target, size=info.size, label=target.name)],
                     t("Обновление лаунчера {version}", version=info.version))
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != info.sha256:
            target.unlink(missing_ok=True)
            raise LauncherError(t("Контрольная сумма обновления не совпадает — файл удалён"))
        return target

    def apply_on_exit(self, archive: Path) -> None:
        """Запустить скрипт, который дождётся выхода лаунчера, распакует архив и перезапустит его."""
        target = app_dir()
        script = self.paths.temp / "update" / "apply-update.ps1"
        if getattr(sys, "frozen", False):
            restart = f"Start-Process -FilePath '{sys.executable}'"
        else:
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            exe = pythonw if pythonw.exists() else Path(sys.executable)
            restart = f"Start-Process -FilePath '{exe}' -ArgumentList '\"{target / 'main.py'}\"'"
        script.write_text(
            "$ErrorActionPreference = 'Stop'\n"
            f"Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue\n"
            f"Expand-Archive -Force -LiteralPath '{archive}' -DestinationPath '{target}'\n"
            f"{restart}\n", encoding="utf-8-sig")
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                         creationflags=CREATE_NO_WINDOW)
        log.info("Обновление будет установлено после выхода: %s", archive)
