"""Главное окно: боковая панель, страницы с плавными переходами, уведомления."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QMainWindow, QWidget

from .. import APP_NAME
from ..core.tasks import OpState, Operation
from ..i18n import t
from ..services import Services
from .account_menu import account_status, show_account_menu
from .bridge import QtBridge
from .context import UiContext
from .dialogs.base import confirm
from .icons import clear_cache, logo_pixmap
from .theme import palette, theme
from .widgets.common import FadeStack, refresh_themed_icons
from .widgets.sidebar import Sidebar
from .widgets.toast import ToastManager
from .winframe import style_window

log = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def __init__(self, services: Services) -> None:
        super().__init__()
        self.services = services
        from ..core.paths import data_mode

        suffix = {"dev": t(" — разработка"), "portable": t(" — портативный"), "env": ""}.get(data_mode(), "")
        self.setWindowTitle(APP_NAME + suffix)
        self.setWindowIcon(QIcon(logo_pixmap(64)))
        self.resize(1340, 860)
        self.setMinimumSize(1100, 700)
        central = QWidget()
        central.setObjectName("Central")
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.bridge = QtBridge(services)
        self.toasts = ToastManager(central)
        self.ctx = UiContext(services, self.bridge, self, self.toasts)
        self.sidebar = Sidebar(
            [("home", "home", t("Главная")), ("library", "layers", t("Сборки")),
             ("catalog", "compass", t("Каталог модов")), ("downloads", "download", t("Загрузки"))],
            [("accounts", "user", t("Аккаунты")), ("settings", "settings", t("Настройки"))])
        self.stack = FadeStack()
        lay.addWidget(self.sidebar)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.setAcceptDrops(True)

        from .update_flow import UpdateFlow

        # обновление лаунчера: одно состояние для уведомления, значка на «Настройках» и раздела «Обновления»
        self.ctx.updates = UpdateFlow(self.ctx)
        self.ctx.updates.changed.connect(
            lambda: self.sidebar.set_badge("settings", "↑" if self.ctx.updates.has_update else ""))

        from .pages.accounts import AccountsPage
        from .pages.catalog import CatalogPage
        from .pages.downloads import DownloadsPage
        from .pages.home import HomePage
        from .pages.library import LibraryPage
        from .pages.profile import ProfilePage
        from .pages.settings import SettingsPage

        self.pages: dict[str, QWidget] = {}
        for key, page in (("home", HomePage(self.ctx)), ("library", LibraryPage(self.ctx)),
                          ("catalog", CatalogPage(self.ctx)), ("downloads", DownloadsPage(self.ctx)),
                          ("accounts", AccountsPage(self.ctx)), ("settings", SettingsPage(self.ctx)),
                          ("profile", ProfilePage(self.ctx))):
            self.pages[key] = page
            self.stack.addWidget(page)

        self.sidebar.page_selected.connect(self.navigate)
        self.sidebar.account_clicked.connect(self._account_menu)
        self._install_shortcuts()
        self.bridge.navigate.connect(self.navigate)
        self.bridge.operation_event.connect(self._on_operation)
        self.bridge.accounts_changed.connect(self._refresh_account)
        self.bridge.game_event.connect(self._on_game)
        theme().changed.connect(self._on_theme)
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(400)
        self._progress_timer.timeout.connect(self._update_progress)
        self._progress_timer.start()
        self._refresh_account()
        self._styled = False
        geometry = services.settings.get("window_geometry")
        if geometry:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
            except Exception:
                pass
        self.navigate("home")

    # ------------------------------------------------------------------ навигация
    def navigate(self, page: str, payload: Any = None) -> None:
        widget = self.pages.get(page)
        if widget is None:
            return
        if page == "profile":
            if not payload:
                return
            widget.open(payload)  # type: ignore[attr-defined]
        elif page == "catalog" and payload:
            widget.set_target(payload)  # type: ignore[attr-defined]
        elif page == "settings" and payload:
            widget.focus_section(payload)  # type: ignore[attr-defined]
        self.stack.fade_to(widget)
        self.sidebar.set_current("library" if page == "profile" else page)

    # ------------------------------------------------------------------ события
    def _on_operation(self, event: str, op: Operation) -> None:
        if event == "finished" and op.state == OpState.FAILED and op.on_error is None and not op.silent:
            self.ctx.toast(t("Ошибка: {title}", title=op.title), op.error or "", "error", 9000,
                           (t("Загрузки"), lambda: self.navigate("downloads")))
        self._update_progress()

    def _update_progress(self) -> None:
        active = [op for op in self.services.tasks.operations if not op.is_finished and not op.silent]
        self.sidebar.set_badge("downloads", str(len(active)) if active else "")
        if not active:
            self.sidebar.set_progress(None, None)
            return
        op = next((o for o in active if o.batch is not None), active[0])
        stats = op.stats()
        progress = stats["progress"] if op.batch is not None else op.progress
        text = op.title if len(active) == 1 else t("{title} и ещё {n}", title=op.title, n=len(active) - 1)
        self.sidebar.set_progress(text, progress)

    def _on_game(self, event: str, process) -> None:
        if event == "exited" and process.exit_code not in (0, None) and process.crash_report is not None:
            self.ctx.toast(t("Игра завершилась с ошибкой"), t("Найден отчёт о сбое — откройте логи сборки"), "error",
                           12000, (t("Открыть"), lambda pid=process.profile_id: self.navigate("profile", pid)))
        elif event == "exited" and process.exit_code not in (0, None, 1) and process.uptime < 30:
            self.ctx.toast(t("Игра закрылась (код {code})", code=process.exit_code), t("Подробности — в логах сборки"),
                           "warning", 9000, (t("Логи"), lambda pid=process.profile_id: self.navigate("profile", pid)))

    def _refresh_account(self) -> None:
        account = self.services.accounts.active()
        if account is None:
            self.sidebar.set_account(None, t("Нажмите, чтобы войти"), None)
        else:
            self.sidebar.set_account(account.username, account_status(account) + " · " + t("сменить"),
                                     account.skin_url)

    # ------------------------------------------------------------------ перетаскивание файлов
    @staticmethod
    def _drop_files(event) -> list[Path]:
        if not event.mimeData().hasUrls():
            return []
        files = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        return [f for f in files if f.is_file() and f.suffix.lower() in (".mrpack", ".zip", ".jar")]

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._drop_files(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        files = self._drop_files(event)
        if not files:
            return
        event.acceptProposedAction()
        from . import actions

        jars = [f for f in files if f.suffix.lower() == ".jar"]
        packs = [f for f in files if f.suffix.lower() in (".mrpack", ".zip")]
        for pack in packs[:1]:  # сборки импортируются по одной, с подтверждением
            actions.import_archive(self.ctx, pack)
        if jars:
            profile = self.services.profiles.get(self.services.settings.get("last_profile_id"))
            if profile is None or not profile.is_modded:
                self.ctx.toast(t("Куда добавить моды?"), t("Откройте сборку с загрузчиком модов и перетащите файлы "
                                                           "на вкладку «Моды»"), "warning", 8000)
                return
            try:
                added = self.services.mods.add_local_files(profile, jars, "mod")
                self.ctx.toast(t("Моды добавлены в «{name}»", name=profile.name), ", ".join(added[:4]), "success",
                               action=(t("Открыть"), lambda: self.navigate("profile", profile.id)))
            except Exception as exc:  # noqa: BLE001 — показываем пользователю любую ошибку добавления
                self.ctx.error(t("Не удалось добавить файлы"), exc)

    def _account_menu(self) -> None:
        """Быстрое переключение аккаунтов прямо из боковой панели."""
        show_account_menu(self.ctx, self.sidebar.account_card, above=True)

    # ------------------------------------------------------------------ горячие клавиши
    def _install_shortcuts(self) -> None:
        pages = ["home", "library", "catalog", "downloads", "accounts", "settings"]
        for index, page in enumerate(pages, start=1):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index}"), self)
            shortcut.activated.connect(lambda p=page: self.navigate(p))
            button = self.sidebar.buttons.get(page)
            if button is not None:
                button.setToolTip(f"Ctrl+{index}")
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._focus_search)

    def _focus_search(self) -> None:
        """Ctrl+F — фокус в поле поиска текущей страницы."""
        page = self.stack.currentWidget()
        if page is None:
            return
        for edit in page.findChildren(QLineEdit):
            if edit.isVisible() and edit.isEnabled() and edit.placeholderText() and edit.isClearButtonEnabled():
                edit.setFocus()
                edit.selectAll()
                return

    def _on_theme(self) -> None:
        clear_cache()
        refresh_themed_icons()
        style_window(self, palette())
        self.setWindowIcon(QIcon(logo_pixmap(64)))
        self._refresh_account()

    # ------------------------------------------------------------------ окно
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._styled:
            self._styled = True
            style_window(self, palette())

    def closeEvent(self, event) -> None:  # noqa: N802
        active = [op for op in self.services.tasks.operations
                  if not op.is_finished and not op.silent and op.kind != "launch"]
        if active and not confirm(self, t("Выйти из лаунчера?"),
                                  t("Ещё выполняются задачи ({n}). Незавершённые загрузки продолжатся при следующем "
                                    "запуске.", n=len(active)), t("Выйти"), danger=True):
            event.ignore()
            return
        self.services.settings.set("window_geometry", bytes(self.saveGeometry().toBase64()).decode("ascii"))
        super().closeEvent(event)
