"""Аккаунты: Microsoft, Ely.by и офлайн; активный аккаунт, демо-режим и офлайн-режим."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout

from ...auth.accounts import KIND_NAMES
from ...i18n import t
from .. import actions
from ..dialogs.accounts import add_account
from ..dialogs.base import confirm
from ..dialogs.new_profile import NewProfileDialog
from ..images import images, letter_avatar, skin_face
from ..account_menu import account_status
from ..widgets.common import Card, EmptyState, ScrollPage, badge, button, clear_layout, label


class AccountRow(Card):
    def __init__(self, page: "AccountsPage", account) -> None:
        super().__init__(hoverable=not account.active, padding=(16, 14, 14, 14), spacing=14, horizontal=True)
        self.account = account
        face = QLabel()
        face.setFixedSize(48, 48)
        dpr = self.devicePixelRatioF()
        face.setPixmap(letter_avatar(account.username, 48, 11, dpr))
        if account.skin_url:
            def apply(pm: QPixmap) -> None:
                img = skin_face(pm, 48, dpr)
                if not img.isNull():
                    face.setPixmap(img)
            images().request(account.skin_url, apply, owner=face)
        self.lay.addWidget(face)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(account.username, "h3"))
        if account.active:
            top.addWidget(badge(t("Играете за него"), "badge-accent"))
        kind = "badge-warning" if account.kind == "offline" or (account.kind == "msa" and not account.owns_game) \
            else "badge"
        top.addWidget(badge(account_status(account), kind))
        top.addStretch(1)
        texts.addLayout(top)
        texts.addWidget(label(f"{t(KIND_NAMES.get(account.kind, account.kind))} · UUID {account.uuid}", "faint"))
        self.lay.addLayout(texts, 1)
        if not account.active:
            self.lay.addWidget(button(t("Выбрать"), "check", None,
                                      lambda: page.services.accounts.set_active(account.id)))
            self.clicked.connect(lambda: page.services.accounts.set_active(account.id))
        self.lay.addWidget(button(t("Удалить") if account.kind == "offline" else t("Выйти"), "logout", "danger",
                                  lambda: page.remove(account)))


class AccountsPage(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        head = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label(t("Аккаунты"), "title"))
        texts.addWidget(label(t("Microsoft, Ely.by или офлайн — нажмите на аккаунт, чтобы играть за него"), "muted"))
        head.addLayout(texts, 1)
        head.addWidget(button(t("Добавить аккаунт"), "plus", "primary", lambda: add_account(ctx, self.window())), 0,
                       Qt.AlignmentFlag.AlignBottom)
        self.lay.addLayout(head)

        self.list_lay = QVBoxLayout()
        self.list_lay.setSpacing(10)
        self.lay.addLayout(self.list_lay)

        modes = QHBoxLayout()
        modes.setSpacing(16)
        demo = Card(padding=20, spacing=8)
        demo.lay.addWidget(label(t("Демо-режим"), "h2"))
        demo.lay.addWidget(label(t(
            "Официальная демоверсия Minecraft: отдельный демо-мир на 5 игровых дней (около 100 минут), без сетевой "
            "игры. Используется автоматически, если на аккаунте нет лицензии."), "muted", wrap=True))
        demo_row = QHBoxLayout()
        demo_row.addWidget(button(t("Играть в демо"), "play", None, self._play_demo))
        demo_row.addStretch(1)
        demo.lay.addLayout(demo_row)
        demo.lay.addStretch(1)
        modes.addWidget(demo, 1)
        microsoft = Card(padding=20, spacing=8)
        microsoft.lay.addWidget(label(t("Вход через Microsoft"), "h2"))
        microsoft.lay.addWidget(label(t(
            "Для официального входа нужен Client ID вашего приложения Azure и одобрение Mojang. Если вы уже "
            "входили, игра запустится и без интернета — в офлайн-режиме."), "muted", wrap=True))
        ms_row = QHBoxLayout()
        ms_row.addWidget(button(t("Инструкция"), "info", None, lambda: actions.show_help_client_id(self.window())))
        ms_row.addWidget(button(t("Указать Client ID"), "settings", "ghost", lambda: ctx.go("settings", "accounts")))
        ms_row.addStretch(1)
        microsoft.lay.addLayout(ms_row)
        microsoft.lay.addStretch(1)
        modes.addWidget(microsoft, 1)
        self.lay.addLayout(modes)
        self.lay.addStretch(1)
        ctx.bridge.accounts_changed.connect(self.reload)
        self.reload()

    def reload(self) -> None:
        clear_layout(self.list_lay)
        accounts = self.services.accounts.list()
        if not accounts:
            self.list_lay.addWidget(EmptyState("user", t("Вы ещё не добавили аккаунт"), t(
                "Войдите через Ely.by или Microsoft, чтобы играть со своим скином, или добавьте офлайн-аккаунт — для "
                "него достаточно имени."), button(t("Добавить аккаунт"), "plus", "primary",
                                                    lambda: add_account(self.ctx, self.window()))))
            return
        for account in sorted(accounts, key=lambda a: (not a.active, a.username.lower())):
            self.list_lay.addWidget(AccountRow(self, account))

    def remove(self, account) -> None:
        text = (t("Аккаунт будет удалён из лаунчера. Сборки и миры останутся.") if account.kind == "offline"
                else t("Токены доступа будут удалены с этого компьютера. Сборки и миры останутся."))
        if confirm(self.window(), t("Удалить аккаунт {name}?", name=account.username), text, t("Удалить"),
                   danger=True):
            self.services.accounts.remove(account.id)
            self.ctx.toast(t("Аккаунт {name} удалён", name=account.username), kind="success")

    def _play_demo(self) -> None:
        profiles = self.services.profiles.list()
        last = self.services.profiles.get(self.services.settings.get("last_profile_id"))
        profile = last or (profiles[0] if profiles else None)
        if profile is None:
            dlg = NewProfileDialog(self.ctx, self.window(), loader="vanilla")
            if not dlg.exec() or dlg.created is None:
                return
            profile = dlg.created
        self.ctx.play(profile, demo=True)
