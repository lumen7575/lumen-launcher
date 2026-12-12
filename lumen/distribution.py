"""Настройки распространителя: файл distribution.json рядом с программой.

Тот, кто раздаёт лаунчер, один раз вписывает сюда свой Client ID Microsoft, ключ CurseForge и адрес
манифеста обновлений — и у всех игроков вход Microsoft, каталог CurseForge и автообновление работают
без ручной настройки. Значения, которые игрок задал сам в настройках, важнее этих.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)

FILE_NAME = "distribution.json"
KEYS = ("msa_client_id", "curseforge_api_key", "update_manifest_url")


def app_dir() -> Path:
    """Папка программы: рядом с LumenLauncher.exe или корень проекта при запуске из исходников."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def candidates() -> list[Path]:
    """Рядом с программой (Windows, Linux) или внутри пакета приложения (macOS: Contents/Resources)."""
    paths = [app_dir() / FILE_NAME]
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        paths.append(Path(bundle) / FILE_NAME)
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        paths.append(Path(sys.executable).resolve().parents[1] / "Resources" / FILE_NAME)
    return paths


def load() -> dict[str, str]:
    path = next((p for p in candidates() if p.is_file()), None)
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("Не удалось прочитать %s: %s", path, exc)
        return {}
    return {k: str(v).strip() for k, v in data.items() if k in KEYS and isinstance(v, str) and v.strip()}
