"""Процесс запущенной игры: чтение логов, статистика, завершение, поиск отчёта о сбое."""
from __future__ import annotations

import locale
import os
import logging
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

from ..core.utils import CREATE_NO_WINDOW

log = logging.getLogger(__name__)



def _system_encoding() -> str:
    """Кодировка системы (cp1251, cp1252…), не зависит от UTF-8 Mode. locale.getencoding — с Python 3.11."""
    if hasattr(locale, "getencoding"):
        return locale.getencoding()
    if os.name == "nt":
        import ctypes

        return f"cp{ctypes.windll.kernel32.GetACP()}"
    return locale.getpreferredencoding(False)


_FALLBACK_ENCODING = _system_encoding() or "cp1251"


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(_FALLBACK_ENCODING, errors="replace")


class GameProcess:
    def __init__(self, cmd: list[str], cwd: Path, env: dict[str, str] | None, *, profile_id: str | None,
                 title: str, log_file: Path | None = None) -> None:
        self.cmd = cmd
        self.cwd = Path(cwd)
        self.profile_id = profile_id
        self.title = title
        self.started = time.time()
        self.ended: float | None = None
        self.exit_code: int | None = None
        self.crash_report: Path | None = None
        self.lines: deque[str] = deque(maxlen=20000)
        self.log_file = log_file
        self._line_listeners: list[Callable[[str], None]] = []
        self._exit_listeners: list[Callable[["GameProcess"], None]] = []
        self._lock = threading.Lock()
        self._stopping = False
        self.popen = subprocess.Popen(
            cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
        )
        self.pid = self.popen.pid
        self._psutil_proc = None
        self._reader = threading.Thread(target=self._read_loop, name=f"game-{self.pid}", daemon=True)
        self._reader.start()

    # ---- подписки ----
    def add_line_listener(self, fn: Callable[[str], None]) -> None:
        with self._lock:
            self._line_listeners.append(fn)

    def remove_line_listener(self, fn: Callable[[str], None]) -> None:
        with self._lock:
            if fn in self._line_listeners:
                self._line_listeners.remove(fn)

    def add_exit_listener(self, fn: Callable[["GameProcess"], None]) -> None:
        with self._lock:
            if self.exit_code is not None:
                call_now = True
            else:
                self._exit_listeners.append(fn)
                call_now = False
        if call_now:
            fn(self)

    # ---- состояние ----
    @property
    def running(self) -> bool:
        return self.exit_code is None

    @property
    def uptime(self) -> float:
        return (self.ended or time.time()) - self.started

    def stats(self) -> dict[str, float]:
        """Нагрузка процесса игры: CPU (% от одного ядра), память, потоки."""
        if not self.running:
            return {}
        try:
            import psutil

            if self._psutil_proc is None:
                self._psutil_proc = psutil.Process(self.pid)
                self._psutil_proc.cpu_percent(None)
            proc = self._psutil_proc
            with proc.oneshot():
                return {
                    "cpu": proc.cpu_percent(None) / max(1, psutil.cpu_count() or 1),
                    "rss": float(proc.memory_info().rss),
                    "threads": float(proc.num_threads()),
                    "uptime": self.uptime,
                }
        except Exception:
            return {"uptime": self.uptime}

    def stop(self) -> None:
        """Принудительно завершить игру."""
        self._stopping = True
        try:
            import psutil

            parent = psutil.Process(self.pid)
            for child in parent.children(recursive=True):
                child.kill()
            parent.kill()
        except Exception:
            try:
                self.popen.kill()
            except OSError:
                pass

    # ---- чтение вывода ----
    def _read_loop(self) -> None:
        fh = None
        try:
            if self.log_file is not None:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                fh = open(self.log_file, "w", encoding="utf-8", errors="replace")
            assert self.popen.stdout is not None
            for raw in iter(self.popen.stdout.readline, b""):
                line = _decode(raw).rstrip("\r\n")
                self.lines.append(line)
                if fh:
                    fh.write(line + "\n")
                    fh.flush()
                with self._lock:
                    listeners = list(self._line_listeners)
                for fn in listeners:
                    try:
                        fn(line)
                    except Exception:  # pragma: no cover
                        log.exception("Ошибка обработчика строк лога")
        except Exception:  # pragma: no cover
            log.exception("Ошибка чтения вывода игры")
        finally:
            if fh:
                fh.close()
            code = self.popen.wait()
            self.ended = time.time()
            if code != 0 and not self._stopping:
                self.crash_report = self._find_crash_report()
            with self._lock:
                self.exit_code = code
                listeners = list(self._exit_listeners)
                self._exit_listeners.clear()
            log.info("Игра (pid %s) завершилась с кодом %s за %.0f с", self.pid, code, self.uptime)
            for fn in listeners:
                try:
                    fn(self)
                except Exception:  # pragma: no cover
                    log.exception("Ошибка обработчика завершения игры")

    def _find_crash_report(self) -> Path | None:
        folder = self.cwd / "crash-reports"
        if not folder.is_dir():
            return None
        reports = [p for p in folder.glob("crash-*.txt") if p.stat().st_mtime >= self.started - 2]
        return max(reports, key=lambda p: p.stat().st_mtime) if reports else None
