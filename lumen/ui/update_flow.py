"""Обновление лаунчера прямо из лаунчера: проверка, скачивание, установка и перезапуск.

Один объект на окно (ctx.updates): его используют уведомление при запуске, значок на «Настройках» и раздел
«Настройки → Обновления», поэтому состояние везде одинаковое.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from ..core.tasks import Operation, OperationContext
from ..core.utils import human_size, open_path, open_url
from ..i18n import t
from ..updater.updater import UpdateInfo
from .async_utils import run_async
from .dialogs.base import confirm, show_error

log = logging.getLogger(__name__)

# idle — ещё не проверяли; checking; latest — версия последняя; available — есть обновление;
# downloading; ready — скачано и поставится после закрытия лаунчера; error
STATES = ("idle", "checking", "latest", "available", "downloading", "ready", "error")


class UpdateFlow(QObject):
    changed = Signal()

    def __init__(self, ctx) -> None:
        super().__init__(ctx.window)
        self.ctx = ctx
        self.updater = ctx.services.updater
        self.info: UpdateInfo | None = None
        self.state = "idle"
        self.error = ""
        self.file: Path | None = None

    # ------------------------------------------------------------------ состояние
    def _set(self, state: str, error: str = "") -> None:
        self.state = state
        self.error = error
        self.changed.emit()

    @property
    def has_update(self) -> bool:
        return self.info is not None and self.state in ("available", "downloading", "ready")

    def action_text(self) -> str:
        """Подпись главной кнопки для текущего обновления."""
        if self.state == "ready":
            return t("Перезапустить и обновить")
        if self.state == "downloading":
            return t("Скачивается…")
        if self.info is None:
            return t("Обновить")
        if self.info.in_app:
            return t("Скачать и установить")
        if self.info.mode == "file":
            return t("Скачать установщик")
        return t("Открыть страницу загрузки")

    # ------------------------------------------------------------------ проверка
    def check(self, manual: bool = False) -> None:
        """manual=False — проверка при запуске: о новой версии сообщает уведомление с кнопкой «Обновить»."""
        if self.state in ("checking", "downloading", "ready"):
            return
        if not self.updater.configured:
            self._set("error", t("Не указан адрес канала обновлений"))
            return
        self._set("checking")

        def done(info: UpdateInfo | None) -> None:
            self.info = info
            if info is None:
                self._set("latest")
                return
            self._set("available")
            if not manual:
                self.ctx.toast(t("Доступно обновление {version}", version=info.version), info.notes[:200], "info",
                               20000, (t("Обновить"), self.start))

        def failed(exc: Exception) -> None:
            log.info("Проверка обновлений: %s", exc)
            self._set("error", str(exc))

        run_async(self.updater.check, on_done=done, on_error=failed, owner=self)

    # ------------------------------------------------------------------ установка
    def confirm_text(self, info: UpdateInfo) -> str:
        size = t(" ({size})", size=human_size(info.size)) if info.size else ""
        notes = info.notes.strip() + "\n\n" if info.notes.strip() else ""
        if info.in_app:
            return notes + t("Лаунчер скачает обновление{size}, закроется, установит его и откроется снова. Сборки, "
                             "миры, аккаунты и настройки сохранятся.", size=size)
        return notes + t("Установщик новой версии{size} скачается в папку «Загрузки» и откроется — останется "
                         "пройти его шаги. Сборки, миры и аккаунты сохранятся.", size=size)

    def start(self) -> None:
        """Главная кнопка: скачать и поставить обновление (или перезапустить, если уже скачано)."""
        info = self.info
        if info is None:
            return
        if self.state == "downloading":
            self.ctx.go("downloads")
            return
        if self.state == "ready":
            self.restart_now()
            return
        if info.mode == "page":
            open_url(info.download_page)
            return
        title = (t("Обновить лаунчер до {version}?", version=info.version) if info.in_app
                 else t("Скачать Lumen Launcher {version}?", version=info.version))
        if not confirm(self.ctx.window, title, self.confirm_text(info), self.action_text()):
            return
        self._set("downloading")

        def job(c: OperationContext) -> Path:
            return self.updater.download(info, c)

        def downloaded(path: Path) -> None:
            self.file = path
            if info.in_app:
                self.updater.apply_on_exit(info, path)
                self._set("ready")
                self.ctx.toast(t("Обновление {version} скачано", version=info.version),
                               t("Лаунчер закроется, установит его и откроется снова"), "success")
                self.restart_now()
            else:
                self._set("available")
                self.ctx.toast(t("Установщик скачан"), path.name, "success", 15000,
                               (t("Показать"), lambda: open_path(path.parent)))
                open_path(path)

        def failed(op: Operation) -> None:
            self._set("available")
            show_error(self.ctx.window, t("Не удалось скачать обновление"), op.error or t("Неизвестная ошибка"),
                       op.error_details)

        self.ctx.services.tasks.submit(t("Обновление лаунчера {version}", version=info.version), job,
                                       kind="update", key="launcher-update", on_success=downloaded, on_error=failed)

    def restart_now(self) -> None:
        """Закрыть окно: скрипт установки ждёт выхода лаунчера. Если выход отменили — поставится при закрытии."""
        self.ctx.window.close()
        if self.ctx.window.isVisible():
            self.ctx.toast(t("Обновление установится, когда вы закроете лаунчер"), kind="info")

    # ------------------------------------------------------------------ после перезапуска
    def report_previous(self) -> None:
        """Сказать, чем закончилась установка обновления, начатая в прошлый раз."""
        result = self.updater.pending_result()
        if result is None:
            return
        state, version, log_file = result
        if state == "ok":
            self.ctx.toast(t("Лаунчер обновлён до {version}", version=version), kind="success", timeout=8000)
        else:
            self.ctx.toast(t("Обновление {version} не установилось", version=version),
                           t("Подробности — в журнале обновления"), "error", 20000,
                           (t("Журнал"), lambda: open_path(Path(log_file).parent)))
