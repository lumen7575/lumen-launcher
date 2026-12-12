"""Фоновые операции.

``TaskManager`` выполняет «операции» (установка версии, установка модов, запуск игры...) в пуле
потоков, держит очередь (ограничение одновременных операций), позволяет отменять, ставить на паузу
(если операция сейчас что-то скачивает) и повторять операции. Интерфейс подписывается на события
через ``add_listener`` (события приходят из фоновых потоков — UI сам перекладывает их в главный поток).
"""
from __future__ import annotations

import itertools
import logging
import subprocess
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from typing import Any, Callable

from ..i18n import t
from .errors import LauncherError, OperationCancelled
from .utils import CREATE_NO_WINDOW

log = logging.getLogger(__name__)


class OpState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def finished(self) -> bool:
        return self in (OpState.COMPLETED, OpState.FAILED, OpState.CANCELLED)


class Operation:
    _ids = itertools.count(1)

    def __init__(self, title: str, fn: Callable[["OperationContext"], Any], kind: str, key: str | None,
                 on_success: Callable[[Any], None] | None, on_error: Callable[["Operation"], None] | None,
                 silent: bool = False) -> None:
        self.id = next(self._ids)
        self.title = title
        self.fn = fn
        self.kind = kind
        self.key = key
        self.silent = silent
        self.state = OpState.QUEUED
        self.status = t("В очереди")
        self.progress: float | None = None
        self.error: str | None = None
        self.error_details: str | None = None
        self.exception: BaseException | None = None
        self.result: Any = None
        self.created = time.time()
        self.started: float | None = None
        self.finished: float | None = None
        self.on_success = on_success
        self.on_error = on_error
        self.batch = None  # текущий DownloadBatch
        self.process: subprocess.Popen | None = None
        self._cancel = threading.Event()
        self._done = threading.Event()

    # ---- состояние для интерфейса ----
    @property
    def is_finished(self) -> bool:
        return self.state.finished

    @property
    def cancel_requested(self) -> bool:
        return self._cancel.is_set()

    @property
    def can_pause(self) -> bool:
        batch = self.batch
        return self.state == OpState.RUNNING and batch is not None and not batch.is_finished

    @property
    def can_resume(self) -> bool:
        return self.state == OpState.PAUSED

    def stats(self) -> dict[str, Any]:
        """Сводка для отображения: прогресс, скорость, ETA, байты, файлы."""
        batch = self.batch
        data: dict[str, Any] = {"progress": self.progress, "speed": 0.0, "eta": None,
                                "done_bytes": 0, "total_bytes": 0, "files_done": 0, "files_total": 0}
        if batch is not None and not batch.is_finished:
            data.update(progress=batch.progress, speed=batch.speed, eta=batch.eta,
                        done_bytes=batch.done_bytes, total_bytes=batch.total_bytes,
                        files_done=batch.files_done, files_total=batch.files_total)
        return data

    def wait(self, timeout: float | None = None) -> Any:
        if not self._done.wait(timeout):
            raise TimeoutError(self.title)
        if self.state == OpState.FAILED:
            if isinstance(self.exception, LauncherError):
                raise self.exception
            raise LauncherError(self.error or t("Операция завершилась с ошибкой"), details=self.error_details)
        if self.state == OpState.CANCELLED:
            raise OperationCancelled()
        return self.result


class OperationContext:
    """То, что получает функция операции: статус, прогресс, загрузки, отмена."""

    def __init__(self, op: Operation, manager: "TaskManager") -> None:
        self.op = op
        self._manager = manager

    @property
    def cancelled(self) -> bool:
        return self.op._cancel.is_set()

    def check_cancelled(self) -> None:
        if self.op._cancel.is_set():
            raise OperationCancelled()

    def set_status(self, text: str) -> None:
        self.op.status = text
        self._manager._emit("changed", self.op)

    def set_progress(self, value: float | None) -> None:
        self.op.progress = None if value is None else max(0.0, min(1.0, float(value)))

    def download(self, files: list, title: str | None = None) -> Any:
        """Скачать файлы через DownloadManager, учитывая отмену и паузу операции."""
        self.check_cancelled()
        if not files:
            return None
        downloads = self._manager.downloads
        if downloads is None:
            raise LauncherError(t("Менеджер загрузок недоступен"))
        batch = downloads.submit(files, title or self.op.title)
        self.op.batch = batch
        self._manager._emit("changed", self.op)
        try:
            while not batch.wait(0.2):
                if self.op._cancel.is_set():
                    batch.cancel()
            batch.raise_for_state()
            return batch
        finally:
            self.op.batch = None
            if self.op.state == OpState.PAUSED:
                self.op.state = OpState.RUNNING
            self._manager._emit("changed", self.op)

    def run_process(self, cmd: list[str], *, cwd: str | None = None, timeout: float | None = None,
                    on_line: Callable[[str], None] | None = None) -> tuple[int, str]:
        """Запустить внешний процесс без окна, с поддержкой отмены. Возвращает (код, вывод)."""
        self.check_cancelled()
        proc = subprocess.Popen(
            cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        self.op.process = proc
        lines: list[str] = []
        started = time.monotonic()

        def reader() -> None:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip()
                lines.append(line)
                if len(lines) > 5000:
                    del lines[:1000]
                if on_line:
                    try:
                        on_line(line)
                    except Exception:  # pragma: no cover
                        pass

        th = threading.Thread(target=reader, daemon=True, name="proc-reader")
        th.start()
        try:
            while proc.poll() is None:
                if self.op._cancel.is_set():
                    proc.kill()
                    proc.wait(10)
                    raise OperationCancelled()
                if timeout and time.monotonic() - started > timeout:
                    proc.kill()
                    proc.wait(10)
                    raise LauncherError(t("Внешний процесс не завершился вовремя"))
                time.sleep(0.15)
            th.join(5)
            return proc.returncode, "\n".join(lines)
        finally:
            self.op.process = None


Listener = Callable[[str, Operation], None]


class TaskManager:
    def __init__(self, downloads: Any = None, max_concurrent: int = 3) -> None:
        self.downloads = downloads
        self.max_concurrent = max(1, max_concurrent)
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="op")
        self._ops: list[Operation] = []
        self._lock = threading.RLock()
        self._listeners: list[Listener] = []
        # dispatcher переносит колбэки on_success/on_error в главный поток (устанавливает UI)
        self.dispatcher: Callable[[Callable[[], None]], None] = lambda fn: fn()

    # ---- подписки ----
    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _emit(self, event: str, op: Operation) -> None:
        for fn in list(self._listeners):
            try:
                fn(event, op)
            except Exception:  # pragma: no cover
                log.exception("Ошибка обработчика событий задач")

    # ---- API ----
    @property
    def operations(self) -> list[Operation]:
        with self._lock:
            return list(self._ops)

    def find(self, key: str) -> Operation | None:
        with self._lock:
            for op in self._ops:
                if op.key == key and not op.is_finished:
                    return op
        return None

    def submit(self, title: str, fn: Callable[[OperationContext], Any], *, kind: str = "task",
               key: str | None = None, on_success: Callable[[Any], None] | None = None,
               on_error: Callable[[Operation], None] | None = None, silent: bool = False) -> Operation:
        with self._lock:
            if key:
                existing = self.find(key)
                if existing is not None:
                    return existing
            op = Operation(title, fn, kind, key, on_success, on_error, silent)
            self._ops.append(op)
        self._emit("added", op)
        self._schedule()
        return op

    def cancel(self, op: Operation) -> None:
        with self._lock:
            if op.is_finished:
                return
            op._cancel.set()
            if op.state == OpState.QUEUED:
                self._finish(op, OpState.CANCELLED, status=t("Отменено"))
                return
        if op.batch is not None:
            op.batch.cancel()
        if op.process is not None:
            try:
                op.process.kill()
            except OSError:
                pass
        op.status = t("Отмена…")
        self._emit("changed", op)

    def pause(self, op: Operation) -> bool:
        batch = op.batch
        if op.state != OpState.RUNNING or batch is None:
            return False
        batch.pause()
        op.state = OpState.PAUSED
        self._emit("changed", op)
        return True

    def resume(self, op: Operation) -> bool:
        if op.state != OpState.PAUSED:
            return False
        if op.batch is not None:
            op.batch.resume()
        op.state = OpState.RUNNING
        self._emit("changed", op)
        return True

    def retry(self, op: Operation) -> Operation:
        if not op.is_finished:
            return op
        self.remove(op)
        return self.submit(op.title, op.fn, kind=op.kind, key=op.key, on_success=op.on_success,
                           on_error=op.on_error, silent=op.silent)

    def remove(self, op: Operation) -> None:
        with self._lock:
            if op in self._ops and op.is_finished:
                self._ops.remove(op)
            else:
                return
        self._emit("removed", op)

    def clear_finished(self) -> None:
        with self._lock:
            done = [op for op in self._ops if op.is_finished]
            self._ops = [op for op in self._ops if not op.is_finished]
        for op in done:
            self._emit("removed", op)

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for op in self._ops if not op.is_finished and not op.silent)

    def shutdown(self) -> None:
        for op in self.operations:
            if not op.is_finished:
                self.cancel(op)
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ---- выполнение ----
    def _schedule(self) -> None:
        to_start: list[Operation] = []
        with self._lock:
            running = sum(1 for op in self._ops if op.state in (OpState.RUNNING, OpState.PAUSED))
            for op in self._ops:
                if running >= self.max_concurrent:
                    break
                if op.state == OpState.QUEUED and not op._cancel.is_set():
                    op.state = OpState.RUNNING
                    op.status = t("Подготовка…")
                    op.started = time.time()
                    running += 1
                    to_start.append(op)
        for op in to_start:
            self._emit("changed", op)
            self._executor.submit(self._run, op)

    def _run(self, op: Operation) -> None:
        ctx = OperationContext(op, self)
        try:
            ctx.check_cancelled()
            op.result = op.fn(ctx)
            ctx.check_cancelled()
            self._finish(op, OpState.COMPLETED, status=t("Готово"))
        except OperationCancelled:
            self._finish(op, OpState.CANCELLED, status=t("Отменено"))
        except LauncherError as exc:
            log.warning("Операция '%s' завершилась ошибкой: %s", op.title, exc)
            if exc.details:
                log.info("Подробности: %s", exc.details)
            op.error = str(exc)
            op.error_details = exc.details
            op.exception = exc
            self._finish(op, OpState.FAILED, status=t("Ошибка"))
        except Exception as exc:  # непредвиденная ошибка — полный стек в лог
            log.exception("Непредвиденная ошибка в операции '%s'", op.title)
            op.error = t("Непредвиденная ошибка: {error}", error=str(exc) or exc.__class__.__name__)
            op.error_details = traceback.format_exc()
            self._finish(op, OpState.FAILED, status=t("Ошибка"))
        finally:
            self._schedule()

    def _finish(self, op: Operation, state: OpState, status: str) -> None:
        op.state = state
        op.status = status
        op.finished = time.time()
        if state == OpState.COMPLETED:
            op.progress = 1.0
        op.batch = None
        op._done.set()
        self._emit("finished", op)
        callback: Callable[[], None] | None = None
        if state == OpState.COMPLETED and op.on_success is not None:
            cb_success = op.on_success
            callback = lambda: cb_success(op.result)  # noqa: E731
        elif state == OpState.FAILED and op.on_error is not None:
            cb_error = op.on_error
            callback = lambda: cb_error(op)  # noqa: E731
        if callback is not None:
            try:
                self.dispatcher(callback)
            except Exception:  # pragma: no cover
                log.exception("Ошибка колбэка операции")
