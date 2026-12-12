"""Меню быстрого переключения аккаунтов (боковая панель, главная страница)."""
from __future__ import annotations

from PySide6.QtCore import QPoint
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QMenu, QWidget

from ..i18n import t
from .dialogs.accounts import add_account
from .icons import icon
from .images import images, letter_avatar, skin_face
from .theme import palette


def account_status(account) -> str:
    """Короткая подпись аккаунта: «Ely.by», «Офлайн», «Лицензия Microsoft», «Демо — нет лицензии»."""
    if account.kind == "elyby":
        return "Ely.by"
    if account.kind == "offline":
        return t("Офлайн")
    return t("Лицензия Microsoft") if account.owns_game else t("Демо — нет лицензии")


def account_pixmap(account, size: int, dpr: float) -> QPixmap:
    """Лицо скина, если оно уже загружено, иначе буква на цветном фоне."""
    cached = images().cached(account.skin_url)
    if cached is not None:
        face = skin_face(cached, size, dpr)
        if not face.isNull():
            return face
    return letter_avatar(account.username, size, size * 0.25, dpr)


def show_account_menu(ctx, anchor: QWidget, above: bool = False) -> None:
    services = ctx.services
    menu = QMenu(anchor)
    accounts = services.accounts.list()
    dpr = anchor.devicePixelRatioF()
    for account in sorted(accounts, key=lambda a: a.username.lower()):
        act = menu.addAction(QIcon(account_pixmap(account, 20, dpr)),
                             f"{account.username}   ·   {account_status(account)}")
        act.setCheckable(True)
        act.setChecked(account.active)
        act.triggered.connect(lambda _=False, aid=account.id: services.accounts.set_active(aid))
    if accounts:
        menu.addSeparator()
    add = menu.addAction(icon("plus", palette().muted, 16), t("Добавить аккаунт…"))
    add.triggered.connect(lambda: add_account(ctx, ctx.window))
    manage = menu.addAction(icon("users", palette().muted, 16), t("Управление аккаунтами"))
    manage.triggered.connect(lambda: ctx.go("accounts"))
    if above:
        pos = anchor.mapToGlobal(anchor.rect().topLeft()) - QPoint(0, menu.sizeHint().height() + 6)
    else:
        pos = anchor.mapToGlobal(anchor.rect().bottomLeft()) + QPoint(0, 4)
    menu.exec(pos)
