"""Добавление аккаунта: выбор способа (Microsoft, Ely.by, офлайн) и вход Ely.by."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QVBoxLayout, QWidget

from ...auth.elyby import REGISTER_URL, ElyTwoFactorRequired
from ...core.errors import AuthError
from ...core.utils import open_url
from ...i18n import t
from ..async_utils import run_async
from ..icons import pixmap
from ..theme import palette
from ..widgets.common import Card, Spinner, button, label
from .base import Dialog, ask_text

_CHOICES = [
    ("elyby", "user", "Ely.by", "Бесплатный аккаунт со своим скином. Работают серверы Ely.by и одиночная игра."),
    ("msa", "shield", "Microsoft", "Официальный аккаунт с купленной Minecraft: лицензионные серверы и скин."),
    ("offline", "feather", "Офлайн", "Только имя игрока, без входа. Одиночная игра и серверы без проверки лицензии."),
]


class _ChoiceCard(Card):
    def __init__(self, key: str, icon_name: str, title: str, text: str, note: str = "") -> None:
        super().__init__(hoverable=True, padding=(16, 14, 16, 14), spacing=14, horizontal=True)
        self.key = key
        ic = QLabel()
        ic.setFixedSize(40, 40)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setStyleSheet(f"background: {palette().surface_alt}; border-radius: 11px;")
        ic.setPixmap(pixmap(icon_name, palette().accent, 20))
        self.lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label(title, "h3"))
        texts.addWidget(label(t(text), "muted", wrap=True))
        if note:
            texts.addWidget(label(note, "warning", wrap=True))
        texts.addStretch(1)
        self.lay.addLayout(texts, 1)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        arrow = QLabel()
        arrow.setPixmap(pixmap("chevron-right", palette().faint, 18))
        self.lay.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)


class AddAccountDialog(Dialog):
    """Выбор способа входа. После exec() в ``choice`` — выбранный вариант или None."""

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(parent, t("Добавить аккаунт"), t("Выберите, как вы будете играть"), width=520)
        self.choice: str | None = None
        for key, icon_name, title, text in _CHOICES:
            note = ""
            if key == "msa" and not ctx.services.accounts.can_login():
                note = t("Нужен Client ID приложения Microsoft — укажите его в «Настройки → Аккаунты»")
            card = _ChoiceCard(key, icon_name, title, text, note)
            card.clicked.connect(lambda k=key: self._pick(k))
            self.body.addWidget(card)
        self.body.addStretch(1)
        self.add_button(t("Отмена"), None, self.reject)

    def _pick(self, key: str) -> None:
        self.choice = key
        self.accept()


class ElyLoginDialog(Dialog):
    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(parent, t("Вход через Ely.by"), t(
            "Логин и пароль отправляются только на сервер Ely.by. Лаунчер сохраняет лишь токен входа "
            "(в зашифрованном виде), пароль нигде не хранится."), width=480)
        self.ctx = ctx
        self.account = None
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        self.login = QLineEdit()
        self.login.setPlaceholderText(t("Ник или e-mail"))
        form.addRow(label(t("Логин"), "muted"), self.login)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(label(t("Пароль"), "muted"), self.password)
        self.totp_label = label(t("Код 2FA"), "muted")
        self.totp = QLineEdit()
        self.totp.setPlaceholderText(t("6 цифр из приложения-аутентификатора"))
        self.totp.setMaxLength(8)
        form.addRow(self.totp_label, self.totp)
        self.totp_label.hide()
        self.totp.hide()
        self.body.addLayout(form)
        status = QHBoxLayout()
        self.spinner = Spinner(16)
        self.spinner.hide()
        status.addWidget(self.spinner)
        self.status = label("", "muted", wrap=True)
        status.addWidget(self.status, 1)
        self.body.addLayout(status)
        register = button(t("Нет аккаунта? Зарегистрироваться на ely.by"), "external", "ghost",
                          lambda: open_url(REGISTER_URL))
        self.body.addWidget(register, 0, Qt.AlignmentFlag.AlignLeft)
        self.add_button(t("Отмена"), None, self.reject)
        self.ok = self.add_button(t("Войти"), "primary", self._submit, "login", default=True)
        for edit in (self.login, self.password, self.totp):
            edit.setMinimumHeight(38)
            edit.returnPressed.connect(self._submit)
        self.login.setFocus()

    def _set_status(self, text: str, role: str = "muted") -> None:
        self.status.setText(text)
        self.status.setProperty("role", role)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _submit(self) -> None:
        if not self.ok.isEnabled():
            return
        login, password = self.login.text().strip(), self.password.text()
        if not login or not password:
            self._set_status(t("Введите логин и пароль Ely.by"), "error")
            return
        totp = self.totp.text().strip() if self.totp.isVisible() else None
        self.ok.setEnabled(False)
        self.spinner.show()
        self._set_status(t("Вход…"))
        run_async(self.ctx.services.accounts.add_elyby, login, password, totp, on_done=self._done,
                  on_error=self._failed, owner=self)

    def _done(self, account) -> None:
        self.account = account
        self.password.clear()
        self.ctx.toast(t("Вход выполнен: {name}", name=account.username), t("Аккаунт Ely.by выбран для игры"),
                       "success")
        self.accept()

    def _failed(self, exc: Exception) -> None:
        self.spinner.hide()
        self.ok.setEnabled(True)
        if isinstance(exc, ElyTwoFactorRequired):
            self.totp_label.show()
            self.totp.show()
            self.totp.setFocus()
            self.adjustSize()
        self._set_status(str(exc), "warning" if isinstance(exc, ElyTwoFactorRequired) else "error")


def add_offline_account(ctx, parent: QWidget | None):
    name = ask_text(parent, t("Офлайн-аккаунт"), t(
        "Имя игрока: от 3 до 16 символов — латинские буквы, цифры и «_». Вход не нужен; скин Microsoft и игра "
        "на серверах с проверкой лицензии будут недоступны."), "", t("Добавить"))
    if not name:
        return None
    try:
        account = ctx.services.accounts.add_offline(name)
    except AuthError as exc:
        ctx.error(t("Не удалось добавить аккаунт"), exc)
        return None
    ctx.toast(t("Офлайн-аккаунт {name} добавлен и выбран", name=account.username), kind="success")
    return account


def add_account(ctx, parent: QWidget | None = None):
    """Весь сценарий добавления аккаунта. Возвращает добавленный аккаунт или None."""
    from .login import LoginDialog

    chooser = AddAccountDialog(ctx, parent)
    if not chooser.exec() or chooser.choice is None:
        return None
    if chooser.choice == "offline":
        return add_offline_account(ctx, parent)
    if chooser.choice == "elyby":
        dlg = ElyLoginDialog(ctx, parent)
        dlg.exec()
        return dlg.account
    if not ctx.services.accounts.can_login():
        ctx.toast(t("Для входа Microsoft нужен Client ID"), t("Укажите его в «Настройки → Аккаунты»"), "warning", 8000,
                  (t("Настройки"), lambda: ctx.go("settings", "accounts")))
        return None
    dlg = LoginDialog(ctx, parent)
    dlg.exec()
    return dlg.account
