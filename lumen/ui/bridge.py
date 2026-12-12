"""Мост между ядром (фоновые потоки, обычные колбэки) и интерфейсом (сигналы Qt в главном потоке)."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, Signal, Slot

from ..core.tasks import Operation
from ..launch.process import GameProcess
from ..services import Services


class QtBridge(QObject):
    operation_event = Signal(str, object)  # event, Operation
    game_event = Signal(str, object)  # 'started' | 'exited', GameProcess
    profiles_changed = Signal(str, str)  # event, profile_id
    mods_changed = Signal(str)  # profile_id
    accounts_changed = Signal()
    navigate = Signal(str, object)  # page, payload
    _invoke = Signal(object)

    def __init__(self, services: Services) -> None:
        super().__init__()
        self.services = services
        self._invoke.connect(self._run)
        services.tasks.dispatcher = self.call_in_main
        services.tasks.add_listener(self._on_task)
        services.add_game_listener(self._on_game)
        services.profiles.add_listener(self._on_profile)
        services.mods.add_listener(self._on_mods)
        services.accounts.add_listener(self._on_accounts)

    @Slot(object)
    def _run(self, fn: Callable[[], None]) -> None:
        fn()

    def call_in_main(self, fn: Callable[[], None]) -> None:
        """Выполнить функцию в главном потоке Qt (можно вызывать из любого потока)."""
        self._invoke.emit(fn)

    def _on_task(self, event: str, op: Operation) -> None:
        self.call_in_main(lambda: self.operation_event.emit(event, op))

    def _on_game(self, event: str, process: GameProcess) -> None:
        self.call_in_main(lambda: self.game_event.emit(event, process))

    def _on_profile(self, event: str, profile_id: str) -> None:
        self.call_in_main(lambda: self.profiles_changed.emit(event, profile_id))

    def _on_mods(self, profile_id: str) -> None:
        self.call_in_main(lambda: self.mods_changed.emit(profile_id))

    def _on_accounts(self) -> None:
        self.call_in_main(self.accounts_changed.emit)

    def go(self, page: str, payload: Any = None) -> None:
        self.navigate.emit(page, payload)
