"""Мелкие общие утилиты: атомарная запись, форматирование, UUID и т.п."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..i18n import get_language, t

# Флаг, чтобы дочерние консольные процессы (java -version и т.п.) не открывали окно.
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def atomic_write_bytes(path: Path | str, data: bytes) -> None:
    """Записать файл атомарно: во временный файл и затем os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_text(path: Path | str, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path | str, obj: Any, indent: int | None = 2) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent))


def read_json(path: Path | str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


# --- форматирование -----------------------------------------------------------

def human_size(num: float | int | None) -> str:
    if num is None:
        return "—"
    units = [t("Б"), t("КБ"), t("МБ"), t("ГБ"), t("ТБ")]
    value = float(num)
    for unit in units:
        if abs(value) < 1024 or unit == units[-1]:
            if unit == units[0]:
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}".replace(".", "," if get_language() == "ru" else ".")
        value /= 1024
    return f"{value:.1f}"


def human_speed(bps: float | None) -> str:
    if not bps:
        return "—"
    return t("{size}/с", size=human_size(bps))


def human_duration(seconds: float | int | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return t("{h} ч {m} мин", h=h, m=m)
    if m:
        return t("{m} мин {s} с", m=m, s=s)
    return t("{s} с", s=s)


def human_count(n: int | float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for div, suffix in ((1e9, t("млрд")), (1e6, t("млн")), (1e3, t("тыс."))):
        if n >= div:
            text = f"{n / div:.1f}".rstrip("0").rstrip(".")
            if get_language() == "ru":
                text = text.replace(".", ",")
            return f"{text} {suffix}"
    return str(int(n))


def shutdown_executor(executor) -> None:
    """ThreadPoolExecutor.shutdown(wait=False, cancel_futures=True); cancel_futures — с Python 3.9, а сборка для
    Windows 7 работает на 3.8: там ещё не начатые задачи снимаются с очереди вручную (как это делает 3.9)."""
    if sys.version_info >= (3, 9):
        executor.shutdown(wait=False, cancel_futures=True)
        return
    import queue

    work_queue = getattr(executor, "_work_queue", None)
    while work_queue is not None:
        try:
            item = work_queue.get_nowait()
        except queue.Empty:
            break
        if item is not None:
            item.future.cancel()
    executor.shutdown(wait=False)


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        value = value.strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        # доли секунды — ровно 6 цифр: fromisoformat в Python < 3.11 (сборка для Windows 7) иначе не разбирает
        value = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], value, count=1)
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def format_date(value: str | float | datetime | None, with_time: bool = False) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(value)
    elif isinstance(value, datetime):
        dt = value.astimezone() if value.tzinfo else value
    else:
        parsed = parse_iso(value)
        if parsed is None:
            return str(value)
        dt = parsed.astimezone()
    return dt.strftime("%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y")


def relative_time(ts: float | None) -> str:
    if not ts:
        return t("никогда")
    delta = time.time() - ts
    if delta < 60:
        return t("только что")
    if delta < 3600:
        return t("{n} мин назад", n=int(delta // 60))
    if delta < 86400:
        return t("{n} ч назад", n=int(delta // 3600))
    if delta < 86400 * 7:
        return t("{n} дн назад", n=int(delta // 86400))
    return format_date(ts)


# --- имена и идентификаторы ---------------------------------------------------

_SLUG_RE = re.compile(r"[^\w\-. ]+", re.UNICODE)


def slugify(name: str, fallback: str = "instance") -> str:
    """Имя папки из пользовательского названия (кириллица допустима)."""
    from .safety import sanitize_filename

    text = _SLUG_RE.sub("", name).strip().strip(".")
    text = re.sub(r"\s+", " ", text)
    return sanitize_filename(text or fallback, fallback=fallback)[:60]


def offline_uuid(name: str) -> str:
    """UUID как у Java UUID.nameUUIDFromBytes("OfflinePlayer:<name>")."""
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{name}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(digest)).hex


def new_id() -> str:
    return uuid.uuid4().hex


def split_args(text: str | None) -> list[str]:
    """Разбить строку аргументов (JVM/игры) с учётом двойных кавычек, без экранирования '\\'."""
    result: list[str] = []
    buf: list[str] = []
    quoted = False
    pending = False
    for ch in text or "":
        if ch == '"':
            quoted = not quoted
            pending = True
        elif ch.isspace() and not quoted:
            if pending:
                result.append("".join(buf))
                buf = []
                pending = False
        else:
            buf.append(ch)
            pending = True
    if pending:
        result.append("".join(buf))
    return result


# --- система ------------------------------------------------------------------

def open_path(path: Path | str) -> None:
    """Открыть папку или файл в проводнике."""
    path = Path(path)
    if os.name == "nt":
        os.startfile(str(path))  # noqa: S606 - путь формирует сам лаунчер
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def reveal_in_explorer(path: Path | str) -> None:
    path = Path(path)
    if os.name == "nt" and path.exists():
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif sys.platform == "darwin" and path.exists():
        subprocess.Popen(["open", "-R", str(path)])  # Finder с выделенным файлом
    else:
        open_path(path.parent if path.is_file() else path)


def open_url(url: str) -> None:
    if url.startswith(("https://", "http://")):
        webbrowser.open(url)


def total_memory_mb() -> int:
    try:
        import psutil

        return int(psutil.virtual_memory().total // (1024 * 1024))
    except Exception:
        return 8192


def recommended_memory_mb() -> int:
    total = total_memory_mb()
    value = min(6144, max(2048, total // 2))
    return int(value // 512 * 512)


def dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total
