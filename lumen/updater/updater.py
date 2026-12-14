"""Автообновление лаунчера.

Лаунчер читает JSON-манифест по адресу из настроек (файл latest.json в релизах GitHub):

    {"version": "1.4.0", "notes": "Что нового",
     "url": ".../LumenLauncher-1.4.0-windows.zip", "sha256": "<hex>", "size": 123,   # для лаунчеров до 1.4
     "downloads": {"windows": ".../Setup.exe", "macos": "<страница>", "linux": "<страница>"},
     "files": {"windows-setup": {"url": "...", "sha256": "<hex>", "size": 123},
               "windows-zip": {...}, "macos-arm64": {...}, "macos-x86_64": {...},
               "linux-deb": {...}, "linux-tar": {...}}}

Как ставится обновление (UpdateInfo.mode):
  setup — Windows, программа установлена установщиком: скачивается новый Setup.exe; после выхода лаунчера он
          ставит новую версию в ту же папку (с окном прогресса, без вопросов), затем лаунчер запускается снова;
  zip   — Windows, портативная копия: архив распаковывается поверх папки программы, затем перезапуск;
  file  — macOS/Linux: установщик (dmg / deb / tar.gz) скачивается в папку «Загрузки» и открывается;
  page  — подходящего файла нет (или лаунчер запущен из исходников): открывается страница загрузки.
Каждый файл проверяется по SHA-256 из манифеста.
"""
from __future__ import annotations

import hashlib
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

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

MODES = ("setup", "zip", "file", "page")
PENDING_KEY = "update_pending"  # {"version", "mode", "log"} — чтобы после перезапуска сказать, чем всё кончилось
_SHA256 = re.compile(r"[0-9a-f]{64}")


def parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text or "")[:4]) or (0,)


def allowed_url(url: str) -> bool:
    """Только https; http — лишь для адресов этого компьютера (локальная проверка обновлений)."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    if parsed.scheme == "https" and parsed.netloc:
        return True
    return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")


@dataclass
class UpdateFile:
    url: str
    sha256: str
    size: int | None = None

    @property
    def name(self) -> str:
        return Path(urlparse(self.url).path).name or "LumenLauncher-update"


@dataclass
class UpdateInfo:
    version: str
    notes: str
    mode: str  # setup | zip | file | page
    file: UpdateFile | None = None
    download_page: str = ""

    # совместимость со старым кодом: архив для обновления «на месте»
    @property
    def url(self) -> str:
        return self.file.url if self.file and self.mode == "zip" else ""

    @property
    def size(self) -> int | None:
        return self.file.size if self.file else None

    @property
    def in_app(self) -> bool:
        """Лаунчер сам поставит обновление и перезапустится."""
        return self.mode in ("setup", "zip")


def platform_name() -> str:
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def machine() -> str:
    return platform.machine().lower()


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    from ..distribution import app_dir as _app_dir

    return _app_dir()


def installed_by_setup(folder: Path) -> bool:
    """Программа поставлена установщиком Inno Setup (рядом лежит его деинсталлятор)."""
    return any(folder.glob("unins*.exe"))


def _writable(folder: Path) -> bool:
    try:
        probe = folder / f".lumen-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def legacy_build() -> bool:
    """Это сборка для Windows 7 (Python 3.8 + Qt 5)."""
    from .. import qt5compat

    return qt5compat.ACTIVE


def windows_major() -> int:
    """6 — Windows 7/8/8.1, 10 — Windows 10 и 11."""
    getwindowsversion = getattr(sys, "getwindowsversion", None)
    return getwindowsversion().major if getwindowsversion else 0


def file_keys() -> list[str]:
    """Какие файлы из раздела files подходят этой системе — в порядке предпочтения."""
    name = platform_name()
    if name == "windows":
        # сборка для Windows 7 обновляется своей сборкой; на Windows 10/11 — переходит на обычную (AppId тот же)
        prefix = "windows7" if legacy_build() and windows_major() < 10 else "windows"
        kinds = ["setup", "zip"] if installed_by_setup(app_dir()) else ["zip", "setup"]
        return [f"{prefix}-{kind}" for kind in kinds]
    if name == "macos":
        return ["macos-arm64" if machine() in ("arm64", "aarch64") else "macos-x86_64"]
    # Linux: копия из .deb живёт в /opt/lumen-launcher — обновляем тоже пакетом; иначе архив
    return ["linux-deb", "linux-tar"] if app_dir().as_posix().startswith("/opt/") else ["linux-tar", "linux-deb"]


def _parse_file(raw) -> UpdateFile | None:
    if not isinstance(raw, dict):
        return None
    url, sha = str(raw.get("url", "")), str(raw.get("sha256", "")).lower()
    if not allowed_url(url) or not _SHA256.fullmatch(sha):
        return None
    size = raw.get("size")
    return UpdateFile(url, sha, int(size) if isinstance(size, (int, float)) and size > 0 else None)


def choose(data: dict) -> tuple[str, UpdateFile | None, str]:
    """Выбрать способ установки и файл для этой системы и этой копии лаунчера."""
    downloads = data.get("downloads") or {}
    page = str(downloads.get(platform_name(), "")) if isinstance(downloads, dict) else ""
    page = page if allowed_url(page) else ""
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    if platform_name() == "windows" and "windows-zip" not in files:  # манифесты до 1.4: только zip
        legacy = _parse_file({"url": data.get("url", ""), "sha256": data.get("sha256", ""), "size": data.get("size")})
        if legacy is not None:
            files = {**files, "windows-zip": {"url": legacy.url, "sha256": legacy.sha256, "size": legacy.size}}
    if not is_frozen():  # из исходников: не подменяем файлы проекта сборкой
        return "page", None, page
    folder = app_dir()
    for key in file_keys():
        found = _parse_file(files.get(key))
        if found is None:
            continue
        if key.endswith("-setup"):
            return "setup", found, page
        if key.endswith("-zip"):
            if _writable(folder):
                return "zip", found, page
            continue
        return "file", found, page
    return "page", None, page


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
        if not allowed_url(url):
            raise LauncherError(t("Адрес манифеста обновлений должен начинаться с https://"))
        data = self.http.get_json(url)
        if not isinstance(data, dict):
            raise LauncherError(t("Манифест обновления некорректен"))
        version = str(data.get("version", ""))
        if not version or parse_version(version) <= parse_version(VERSION):
            return None
        mode, file, page = choose(data)
        if mode == "page" and not page:
            raise LauncherError(t("Для вашей системы в манифесте обновления нет файла"))
        return UpdateInfo(version, str(data.get("notes", "") or ""), mode, file, page)

    def can_install_in_place(self, info: UpdateInfo) -> bool:
        return info.in_app

    # ------------------------------------------------------------------ загрузка
    def target_for(self, info: UpdateInfo) -> Path:
        assert info.file is not None
        if info.mode == "file":  # установщик для macOS/Linux — туда, где пользователь его найдёт
            downloads = Path.home() / "Downloads"
            folder = downloads if downloads.is_dir() else self.paths.temp / "update"
        else:
            folder = self.paths.temp / "update"
        return folder / info.file.name

    def download(self, info: UpdateInfo, ctx: OperationContext) -> Path:
        if info.file is None:
            raise LauncherError(t("Для этого обновления нечего скачивать"))
        target = self.target_for(info)
        target.parent.mkdir(parents=True, exist_ok=True)
        ctx.download([FileSpec(info.file.url, target, size=info.file.size, sha256=info.file.sha256,
                               label=target.name)], t("Обновление лаунчера {version}", version=info.version))
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != info.file.sha256:
            target.unlink(missing_ok=True)
            raise LauncherError(t("Контрольная сумма обновления не совпадает — файл удалён"))
        return target

    # ------------------------------------------------------------------ установка
    def script_text(self, info: UpdateInfo, package: Path, pid: int, log_file: Path) -> str:
        """PowerShell-скрипт: дождаться выхода лаунчера, поставить обновление, запустить лаунчер снова."""
        target = app_dir()
        exe = Path(sys.executable)
        if info.mode == "setup":
            scope = "/CURRENTUSER" if _writable(target) else "/ALLUSERS"  # для «всех пользователей» Windows спросит права
            install = (f"$p = Start-Process -FilePath {_ps(package)} -Wait -PassThru -ArgumentList "
                       f"'/SILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOCANCEL','{scope}',"
                       f"{_ps('/DIR=' + _q(target))},{_ps('/LOG=' + _q(log_file))}\n"
                       "if ($p.ExitCode -ne 0) { throw \"Setup exit code $($p.ExitCode)\" }\n")
        else:
            install = f"Expand-Archive -Force -LiteralPath {_ps(package)} -DestinationPath {_ps(target)}\n"
        return (
            f"Start-Transcript -Path {_ps(log_file.with_suffix('.script.log'))} -Force | Out-Null\n"
            f"Wait-Process -Id {int(pid)} -ErrorAction SilentlyContinue\n"
            "Start-Sleep -Milliseconds 500\n"
            "try {\n"
            f"  {install.rstrip().replace(chr(10), chr(10) + '  ')}\n"
            "  Write-Output 'update installed'\n"
            "} catch {\n"
            "  Write-Output \"update failed: $_\"\n"
            "}\n"
            f"Start-Process -FilePath {_ps(exe)}\n"
            "Stop-Transcript | Out-Null\n")

    def apply_on_exit(self, info: UpdateInfo, package: Path) -> Path:
        """Запустить скрипт, который после выхода лаунчера установит обновление и запустит лаунчер снова."""
        if platform_name() != "windows" or not info.in_app:
            raise LauncherError(t("Это обновление ставится установщиком вручную"))
        log_file = self.paths.logs / f"update-{info.version}.log"
        script = self.paths.temp / "update" / "apply-update.ps1"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(self.script_text(info, package, os.getpid(), log_file), encoding="utf-8-sig")
        flags = CREATE_NO_WINDOW | 0x00000200  # CREATE_NEW_PROCESS_GROUP: скрипт переживёт выход лаунчера
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                          "-WindowStyle", "Hidden", "-File", str(script)], creationflags=flags, close_fds=True)
        self.settings.set(PENDING_KEY, {"version": info.version, "mode": info.mode, "log": str(log_file)})
        log.info("Обновление %s (%s) будет установлено после выхода: %s", info.version, info.mode, package)
        return log_file

    def pending_result(self) -> tuple[str, str, str] | None:
        """После перезапуска: ("ok" | "failed", версия, путь к журналу) — и забыть об обновлении."""
        pending = self.settings.get(PENDING_KEY)
        if not isinstance(pending, dict) or not pending.get("version"):
            return None
        self.settings.set(PENDING_KEY, None)
        # установщик и скрипт уже отработали — не оставлять десятки мегабайт во временной папке
        shutil.rmtree(self.paths.temp / "update", ignore_errors=True)
        version = str(pending["version"])
        state = "ok" if parse_version(VERSION) >= parse_version(version) else "failed"
        return state, version, str(pending.get("log", ""))


def _q(path: Path | str) -> str:
    return f'"{path}"'


def _ps(value: Path | str) -> str:
    """Строка PowerShell в одинарных кавычках (апостроф удваивается)."""
    return "'" + str(value).replace("'", "''") + "'"
