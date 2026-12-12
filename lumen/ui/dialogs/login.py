"""Вход через Microsoft по коду устройства: пользователь вводит код на microsoft.com/link."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget

from ...core.utils import open_url
from ...i18n import t
from ..async_utils import run_async
from ..theme import mono_font
from ..widgets.common import Card, Spinner, button, label
from .base import Dialog


class LoginDialog(Dialog):
    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(parent, t("Вход через Microsoft"),
                         t("Официальный вход: пароль вводится только на сайте Microsoft. Лаунчер получает лишь токен "
                           "доступа и хранит его зашифрованным средствами системы."), width=520)
        self.ctx = ctx
        self.services = ctx.services
        self.account = None
        self._cancel = threading.Event()
        self._auth = None
        self._code = None
        self.card = Card(padding=20, spacing=12)
        self.step = label(t("Получение кода…"), "muted")
        self.card.lay.addWidget(self.step)
        self.code_label = QLabel("")
        self.code_label.setFont(mono_font(26))
        self.code_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.card.lay.addWidget(self.code_label)
        row = QHBoxLayout()
        row.addStretch(1)
        self.copy_btn = button(t("Скопировать код"), "copy", None, self._copy)
        self.open_btn = button(t("Открыть страницу входа"), "external", "primary", self._open)
        self.copy_btn.setEnabled(False)
        self.open_btn.setEnabled(False)
        row.addWidget(self.copy_btn)
        row.addWidget(self.open_btn)
        row.addStretch(1)
        self.card.lay.addLayout(row)
        status_row = QHBoxLayout()
        self.spinner = Spinner(18)
        status_row.addWidget(self.spinner)
        self.status = label(t("Подключение к Microsoft…"), "muted", wrap=True)
        status_row.addWidget(self.status, 1)
        self.card.lay.addLayout(status_row)
        self.body.addWidget(self.card)
        self.retry_btn = self.add_button(t("Повторить"), None, self._start, "refresh")
        self.retry_btn.hide()
        self.add_button(t("Отмена"), None, self.reject)
        self._start()

    def _set_status(self, text: str, role: str) -> None:
        self.status.setText(text)
        self.status.setProperty("role", role)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _start(self) -> None:
        self.retry_btn.hide()
        self.spinner.show()
        self.step.setText(t("Получение кода…"))
        self.code_label.setVisible(False)
        self._set_status(t("Подключение к Microsoft…"), "muted")
        self.adjustSize()
        self._cancel = threading.Event()
        run_async(self.services.accounts.begin_login, on_done=self._got_code, on_error=self._failed, owner=self)

    def _got_code(self, result) -> None:
        self._auth, self._code = result
        self.code_label.setText(self._code.user_code)
        self.code_label.setVisible(True)
        self.step.setText(t("1. Откройте страницу входа  2. Введите код  3. Войдите в свой аккаунт Microsoft"))
        self.copy_btn.setEnabled(True)
        self.open_btn.setEnabled(True)
        self._set_status(t("Ожидание входа на странице Microsoft… (код уже скопирован)"), "muted")
        self.adjustSize()
        QApplication.clipboard().setText(self._code.user_code)
        cancel = self._cancel
        run_async(lambda: self.services.accounts.complete_login(self._auth, self._code, cancel),
                  on_done=self._done, on_error=self._failed, owner=self)

    def _done(self, account) -> None:
        self.account = account
        self.spinner.hide()
        lic = t("лицензия Minecraft найдена") if account.owns_game else t("лицензии нет — будет доступна демоверсия")
        self.ctx.toast(t("Вход выполнен: {name}", name=account.username), lic, "success")
        self.accept()

    def _failed(self, exc: Exception) -> None:
        if self._cancel.is_set():
            return
        self.spinner.hide()
        self.step.setText(t("Не удалось выполнить вход"))
        self.code_label.setVisible(bool(self._code))
        self._set_status(str(exc), "error")
        self.retry_btn.show()
        self.adjustSize()

    def _copy(self) -> None:
        if self._code:
            QApplication.clipboard().setText(self._code.user_code)
            self.ctx.toast(t("Код скопирован"), kind="success", timeout=2000)

    def _open(self) -> None:
        if self._code:
            open_url(self._code.verification_uri)

    def reject(self) -> None:
        self._cancel.set()
        super().reject()
