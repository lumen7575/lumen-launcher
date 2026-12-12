"""Запуск коротких фоновых задач (запросы к API и т.п.) без блокировки интерфейса.

Результат доставляется в главный поток. Если виджет-владелец уже удалён, колбэк не вызывается.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import shiboken6
from PySide6.QtCore import QObject, Signal, Slot

log = logging.getLogger(__name__)

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ui-async")


class _Dispatcher(QObject):
    deliver = Signal(object, object)

    def __init__(self) -> None:
        super().__init__()
        self.deliver.connect(self._run)

    @Slot(object, object)
    def _run(self, fn: Callable[[Any], None], value: Any) -> None:
        try:
            fn(value)
        except Exception:
            log.exception("Ошибка в обработчике фоновой задачи")


_dispatcher: _Dispatcher | None = None


def init_async() -> None:
    """Вызвать один раз в главном потоке после создания QApplication."""
    global _dispatcher
    _dispatcher = _Dispatcher()


class Handle:
    def __init__(self) -> None:
        self.cancelled = threading.Event()

    def cancel(self) -> None:
        self.cancelled.set()


def run_async(fn: Callable[..., Any], *args: Any, on_done: Callable[[Any], None] | None = None,
              on_error: Callable[[Exception], None] | None = None, owner: QObject | None = None) -> Handle:
    assert _dispatcher is not None, "init_async() не вызван"
    handle = Handle()

    def alive() -> bool:
        return not handle.cancelled.is_set() and (owner is None or shiboken6.isValid(owner))

    def deliver_done(value: Any) -> None:
        if alive() and on_done is not None:
            on_done(value)

    def deliver_error(exc: Any) -> None:
        if alive() and on_error is not None:
            on_error(exc)

    def job() -> None:
        try:
            result = fn(*args)
        except Exception as exc:  # передаём в UI
            from ..core.errors import LauncherError

            if isinstance(exc, (LauncherError, OSError)):
                log.info("Фоновая задача %s: %s", getattr(fn, "__name__", fn), exc)
            else:
                log.exception("Ошибка фоновой задачи %s", getattr(fn, "__name__", fn))
            if not handle.cancelled.is_set() and _dispatcher is not None:
                _dispatcher.deliver.emit(deliver_error, exc)
            return
        if not handle.cancelled.is_set() and _dispatcher is not None:
            _dispatcher.deliver.emit(deliver_done, result)

    _pool.submit(job)
    return handle
