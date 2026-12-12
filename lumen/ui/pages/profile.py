"""Страница сборки: шапка с запуском и вкладки (моды, ресурспаки, шейдеры, настройки, логи, копии)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMenu, QScrollArea, QTabWidget, QVBoxLayout, QWidget

from ...core.errors import LauncherError
from ...core.utils import human_duration, human_speed, open_path, open_url
from ...i18n import t
from ...mods.manager import CompatIssue, UpdateCandidate
from ...mods.models import InstalledMod
from ...profiles.models import Profile
from .. import actions
from ..async_utils import run_async
from ..icons import icon
from ..theme import palette
from ..widgets.common import (Avatar, Card, ElidedLabel, EmptyState, SearchField, Spinner, ToggleSwitch, badge, button,
                              clear_layout, icon_button, label)
from ..widgets.play_button import PlayButton
from ..widgets.profile_bits import HeroFrame, set_profile_icon
from .profile_tabs import BackupsTab, LogsTab, ProfileSettingsTab

_CONTENT_NAMES = {"mod": "моды", "resourcepack": "ресурспаки", "shader": "шейдеры"}


class ModRow(Card):
    def __init__(self, tab: "ContentTab", mod: InstalledMod, update: UpdateCandidate | None) -> None:
        super().__init__(padding=(14, 10, 10, 10), spacing=12, horizontal=True)
        self.tab = tab
        self.mod = mod
        self.toggle = ToggleSwitch(mod.enabled)
        self.toggle.setToolTip(t("Включить или отключить"))
        self.toggle.toggled.connect(self._toggled)
        self.lay.addWidget(self.toggle)
        av = Avatar(42, 10)
        av.set_image(mod.icon_url, mod.title)
        self.lay.addWidget(av)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(8)
        title = ElidedLabel(mod.title, "h3")
        top.addWidget(title, 1)
        texts.addLayout(top)
        sub = mod.version_number or mod.file_name
        if mod.author:
            sub += f" · {mod.author}"
        texts.addWidget(ElidedLabel(sub, "faint"))
        if mod.description:
            texts.addWidget(ElidedLabel(mod.description.splitlines()[0], "muted"))
        self.lay.addLayout(texts, 1)
        if mod.is_dependency:
            self.lay.addWidget(badge(t("Зависимость")))
        if not mod.provider:
            self.lay.addWidget(badge(t("Локальный файл")))
        if not mod.enabled:
            self.lay.addWidget(badge(t("Отключён"), "badge-warning"))
        if update is not None:
            upd = button(t("Обновить до {v}", v=update.version.version_number[:18]), "update", None,
                         lambda: tab.update_mods([update]))
            self.lay.addWidget(upd)
        if mod.provider and mod.project_id:
            self.lay.addWidget(icon_button("external", t("Страница мода"), self._open_page))
        self.lay.addWidget(icon_button("trash", t("Удалить"), lambda: tab.remove([mod]), role="danger"))
        if not mod.enabled:
            self.setStyleSheet("QLabel { color: %s; }" % palette().faint)

    def _toggled(self, checked: bool) -> None:
        try:
            self.tab.services.mods.set_enabled(self.tab.profile, self.mod, checked)
        except LauncherError as exc:
            self.tab.ctx.error(t("Не удалось изменить состояние"), exc)
        self.tab.reload()

    def _open_page(self) -> None:
        if self.mod.provider == "modrinth":
            open_url(f"https://modrinth.com/project/{self.mod.project_id}")
        else:
            self.tab.ctx.go("catalog", {"profile_id": self.tab.profile.id, "project": (self.mod.provider,
                                                                                         self.mod.project_id)})


class ContentTab(QWidget):
    def __init__(self, ctx, content_type: str) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        self.content_type = content_type
        self.profile: Profile | None = None
        self._mods: list[InstalledMod] = []
        self._updates: dict[int, UpdateCandidate] = {}
        self._identified: set[str] = set()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 6, 6)
        lay.setSpacing(10)
        bar = QHBoxLayout()
        self.search = SearchField(t("Поиск среди установленных…"))
        self.search.textChanged.connect(lambda _s: self._render())
        bar.addWidget(self.search, 1)
        self.spinner = Spinner(18)
        self.spinner.hide()
        bar.addWidget(self.spinner)
        self.add_btn = button(t("Каталог"), "compass", "primary", self._open_catalog)
        bar.addWidget(self.add_btn)
        bar.addWidget(button(t("Добавить файл"), "plus", None, self._add_file))
        self.check_btn = button(t("Обновления"), "refresh", None, self.check_updates)
        bar.addWidget(self.check_btn)
        self.update_all = button("", "update", None, lambda: self.update_mods(list(self._updates.values())))
        self.update_all.hide()
        bar.addWidget(self.update_all)
        if content_type == "mod":
            bar.addWidget(button(t("Совместимость"), "shield", None, self.check_compat))
        bar.addWidget(icon_button("folder", t("Открыть папку"), self._open_folder))
        lay.addLayout(bar)
        self.issues = Card(flat=True, padding=12, spacing=6)
        self.issues.hide()
        lay.addWidget(self.issues)
        self.summary = label("", "faint")
        lay.addWidget(self.summary)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        self.list_lay = QVBoxLayout(inner)
        self.list_lay.setContentsMargins(0, 0, 4, 0)
        self.list_lay.setSpacing(8)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)
        ctx.bridge.mods_changed.connect(lambda pid: self.profile and pid == self.profile.id and self.isVisible()
                                        and self.reload())
        self.setAcceptDrops(True)

    def load(self, profile: Profile) -> None:
        self.profile = profile
        self._updates.clear()
        self.update_all.hide()
        self.issues.hide()
        vanilla = profile.loader == "vanilla" and self.content_type == "mod"
        self.add_btn.setEnabled(not vanilla)
        self.reload()

    def reload(self) -> None:
        if self.profile is None:
            return
        profile = self.profile
        self.spinner.show()

        def done(mods: list[InstalledMod]) -> None:
            self.spinner.hide()
            self._mods = mods
            self._render()
            local = [m for m in mods if not m.provider]
            key = f"{profile.id}:{self.content_type}"
            if local and key not in self._identified:
                self._identified.add(key)
                run_async(self.services.mods.identify_local, profile, self.content_type,
                          on_done=lambda n: n and self.reload(), owner=self)

        def failed(exc: Exception) -> None:
            self.spinner.hide()
            self.ctx.error(t("Не удалось прочитать список"), exc)

        run_async(self.services.mods.installed, profile, self.content_type, on_done=done, on_error=failed, owner=self)

    def _render(self) -> None:
        clear_layout(self.list_lay)
        profile = self.profile
        if profile is None:
            return
        if profile.loader == "vanilla" and self.content_type == "mod":
            self.list_lay.addWidget(EmptyState("package", t("Моды недоступны"), t(
                "Это сборка без загрузчика модов. Создайте сборку с Fabric, Forge, NeoForge или Quilt — или смените "
                "загрузчик во вкладке «Настройки».")))
            self.summary.setText("")
            return
        query = self.search.text().strip().lower()
        mods = [m for m in self._mods if not query or query in m.title.lower() or query in m.file_name.lower()]
        enabled = sum(1 for m in self._mods if m.enabled)
        self.summary.setText(t("Всего: {n} · включено: {e}", n=len(self._mods), e=enabled) if self._mods else "")
        if not self._mods:
            name = t(_CONTENT_NAMES.get(self.content_type, ""))
            self.list_lay.addWidget(EmptyState("package", t("Здесь пока пусто"), t(
                "Найдите {what} в каталоге — зависимости установятся автоматически. Или просто перетащите "
                "файлы сюда.", what=name), button(t("Открыть каталог"), "compass", "primary", self._open_catalog)))
            return
        for mod in sorted(mods, key=lambda m: (not m.enabled, m.title.lower())):
            self.list_lay.addWidget(ModRow(self, mod, self._updates.get(mod.id)))
        self.list_lay.addStretch(1)

    # ---- действия ----
    def _open_catalog(self) -> None:
        if self.profile is not None:
            self.ctx.go("catalog", {"profile_id": self.profile.id, "type": self.content_type})

    def _add_file(self) -> None:
        if self.profile is None:
            return
        ext = "*.jar" if self.content_type == "mod" else "*.zip"
        files, _ = QFileDialog.getOpenFileNames(self, t("Добавить файлы"), str(Path.home() / "Downloads"),
                                                f"{ext}")
        if files:
            self.add_files([Path(f) for f in files])

    def add_files(self, files: list[Path]) -> None:
        if self.profile is None or not files:
            return
        try:
            added = self.services.mods.add_local_files(self.profile, files, self.content_type)
            self.ctx.toast(t("Добавлено файлов: {n}", n=len(added)), ", ".join(added[:4]), "success")
        except (LauncherError, OSError) as exc:
            self.ctx.error(t("Не удалось добавить файлы"), exc)
        self.reload()

    # ---- перетаскивание файлов в список ----
    def _dropped(self, event) -> list[Path]:
        ext = ".jar" if self.content_type == "mod" else ".zip"
        if not event.mimeData().hasUrls():
            return []
        files = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        return [f for f in files if f.suffix.lower() == ext and f.is_file()]

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self.profile is not None and self._dropped(event) and not (
                self.profile.loader == "vanilla" and self.content_type == "mod"):
            event.acceptProposedAction()
            self.summary.setText(t("Отпустите, чтобы добавить в «{name}»", name=self.profile.name))
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._render()

    def dropEvent(self, event) -> None:  # noqa: N802
        files = self._dropped(event)
        if files:
            event.acceptProposedAction()
            self.add_files(files)

    def _open_folder(self) -> None:
        if self.profile is not None:
            folder = self.services.profiles.content_dir(self.profile, self.content_type)
            folder.mkdir(parents=True, exist_ok=True)
            open_path(folder)

    def remove(self, mods: list[InstalledMod]) -> None:
        if self.profile is not None:
            self.ctx.remove_mods(self.profile, mods, on_done=self.reload)

    def check_updates(self) -> None:
        if self.profile is None:
            return
        profile = self.profile
        self.check_btn.setEnabled(False)
        self.spinner.show()

        def done(updates: list[UpdateCandidate]) -> None:
            self.check_btn.setEnabled(True)
            self.spinner.hide()
            self._updates = {u.installed.id: u for u in updates}
            self.update_all.setText(" " + t("Обновить все ({n})", n=len(updates)))
            self.update_all.setVisible(bool(updates))
            self.ctx.toast(t("Найдено обновлений: {n}", n=len(updates)) if updates else t("Всё актуально"),
                           kind="info" if updates else "success")
            self._render()

        def failed(exc: Exception) -> None:
            self.check_btn.setEnabled(True)
            self.spinner.hide()
            self.ctx.error(t("Не удалось проверить обновления"), exc)

        run_async(self.services.mods.check_updates, profile, self.content_type, on_done=done, on_error=failed,
                  owner=self)

    def update_mods(self, updates: list[UpdateCandidate]) -> None:
        if self.profile is None or not updates:
            return
        by_provider: dict[str, list[UpdateCandidate]] = {}
        for u in updates:
            by_provider.setdefault(u.installed.provider or "", []).append(u)
        for provider, items in by_provider.items():
            self.ctx.install_projects(self.profile, provider, [(u.installed.project_id or "", u.version.id)
                                                               for u in items], self.content_type,
                                      title=t("Обновление модов"), on_done=self._after_update)

    def _after_update(self) -> None:
        self._updates.clear()
        self.update_all.hide()
        self.reload()

    def check_compat(self) -> None:
        if self.profile is None:
            return
        profile = self.profile
        self.spinner.show()

        def job() -> list[CompatIssue]:
            self.services.mods.refresh_metadata(profile)
            return self.services.mods.check_compatibility(profile)

        def done(issues: list[CompatIssue]) -> None:
            self.spinner.hide()
            self._show_issues(issues)

        def failed(exc: Exception) -> None:
            self.spinner.hide()
            self.ctx.error(t("Не удалось проверить совместимость"), exc)

        run_async(job, on_done=done, on_error=failed, owner=self)

    def _show_issues(self, issues: list[CompatIssue]) -> None:
        clear_layout(self.issues.lay)
        p = palette()
        if not issues:
            self.issues.lay.addWidget(label(t("✓ Проблем совместимости не найдено"), "success"))
            self.issues.show()
            QTimer.singleShot(6000, lambda: self.issues.isVisible() and self.issues.hide())
            return
        head = QHBoxLayout()
        head.addWidget(label(t("Проблемы совместимости: {n}", n=len(issues)), "h3"), 1)
        head.addWidget(icon_button("x", t("Скрыть"), self.issues.hide))
        self.issues.lay.addLayout(head)
        for issue in issues[:30]:
            row = QHBoxLayout()
            row.setSpacing(8)
            ic = label("")
            ic.setPixmap(icon("x-circle" if issue.level == "error" else "alert",
                              p.danger if issue.level == "error" else p.warning, 16).pixmap(16, 16))
            row.addWidget(ic)
            row.addWidget(label(f"<b>{issue.title}</b>: {issue.message}", None, wrap=True), 1)
            if issue.fix:
                kind = issue.fix[0]
                text = {"install": t("Установить"), "enable": t("Включить"), "disable": t("Отключить")}[kind]
                row.addWidget(button(text, None, None, lambda f=issue.fix: self._apply_fix(f)))
            self.issues.lay.addLayout(row)
        self.issues.show()

    def _apply_fix(self, fix: tuple) -> None:
        if self.profile is None:
            return
        kind = fix[0]
        if kind == "install":
            self.ctx.install_projects(self.profile, fix[1] or "modrinth", [(fix[2], None)], "mod",
                                      on_done=lambda: (self.reload(), self.check_compat()))
            return
        mod = next((m for m in self._mods if m.id == fix[1]), None)
        if mod is not None:
            try:
                self.services.mods.set_enabled(self.profile, mod, kind == "enable")
            except LauncherError as exc:
                self.ctx.error(t("Не удалось изменить состояние"), exc)
            self.reload()
            self.check_compat()


class ProfilePage(QWidget):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.services = ctx.services
        self.profile: Profile | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(34, 22, 28, 18)
        lay.setSpacing(14)
        back = button(t("Все сборки"), "chevron-left", "ghost", lambda: ctx.go("library"))
        back_row = QHBoxLayout()
        back_row.addWidget(back)
        back_row.addStretch(1)
        lay.addLayout(back_row)

        self.header = HeroFrame()
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(22, 18, 22, 18)
        hl.setSpacing(18)
        self.avatar = Avatar(76, 18)
        self.avatar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.avatar.setToolTip(t("Сменить иконку"))
        self.avatar.mousePressEvent = lambda _e: self._icon_menu()  # type: ignore[assignment]
        hl.addWidget(self.avatar)
        info = QVBoxLayout()
        info.setSpacing(4)
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        self.name = ElidedLabel("", "h1")
        name_row.addWidget(self.name, 1)
        info.addLayout(name_row)
        self.summary = label("", "muted")
        info.addWidget(self.summary)
        self.badges = QHBoxLayout()
        self.badges.setSpacing(6)
        info.addLayout(self.badges)
        hl.addLayout(info, 1)
        right = QVBoxLayout()
        right.setSpacing(8)
        self.play = PlayButton()
        self.play.setMinimumSize(230, 60)
        self.play.clicked.connect(self._on_play)
        right.addWidget(self.play)
        tools = QHBoxLayout()
        tools.addStretch(1)
        tools.addWidget(icon_button("edit", t("Переименовать"), lambda: self.profile and actions.rename(ctx, self.profile)))
        tools.addWidget(icon_button("folder", t("Открыть папку"), lambda: self.profile and
                                    actions.open_folder(ctx, self.profile)))
        self.more = icon_button("more", t("Ещё"), lambda: self.profile and
                                actions.show_menu(ctx, self.profile, self.more, with_open=False))
        tools.addWidget(self.more)
        right.addLayout(tools)
        hl.addLayout(right)
        lay.addWidget(self.header)

        self.tabs = QTabWidget()
        self.content_tabs = {ct: ContentTab(ctx, ct) for ct in ("mod", "resourcepack", "shader")}
        self.tabs.addTab(self.content_tabs["mod"], t("Моды"))
        self.tabs.addTab(self.content_tabs["resourcepack"], t("Ресурспаки"))
        self.tabs.addTab(self.content_tabs["shader"], t("Шейдеры"))
        self.settings_tab = ProfileSettingsTab(ctx)
        self.tabs.addTab(self.settings_tab, t("Настройки"))
        self.logs_tab = LogsTab(ctx)
        self.tabs.addTab(self.logs_tab, t("Логи"))
        self.backups_tab = BackupsTab(ctx)
        self.tabs.addTab(self.backups_tab, t("Резервные копии"))
        self.tabs.currentChanged.connect(self._load_tab)
        lay.addWidget(self.tabs, 1)
        self._loaded: set[int] = set()
        ctx.bridge.profiles_changed.connect(self._on_profiles)
        ctx.bridge.mods_changed.connect(lambda pid: self.profile and pid == self.profile.id and self._fill_header())
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._update_play)
        self._timer.start()

    def open(self, profile_id: str) -> None:
        profile = self.services.profiles.get(profile_id)
        if profile is None:
            return
        same = self.profile is not None and self.profile.id == profile_id
        self.profile = profile
        self._fill_header()
        if not same:
            self._loaded.clear()
            if profile.is_modded:
                self.tabs.setCurrentIndex(0)
            else:
                self.tabs.setCurrentIndex(1)
        self._load_tab(self.tabs.currentIndex())

    def _load_tab(self, index: int) -> None:
        if self.profile is None or index < 0:
            return
        widget = self.tabs.widget(index)
        if index in self._loaded and widget is not self.logs_tab:
            return
        self._loaded.add(index)
        widget.load(self.profile)  # type: ignore[attr-defined]

    def _on_profiles(self, event: str, profile_id: str) -> None:
        if self.profile is None or profile_id != self.profile.id:
            return
        if event == "deleted":
            self.profile = None
            return
        updated = self.services.profiles.get(profile_id)
        if updated is not None:
            version_changed = (updated.mc_version, updated.loader) != (self.profile.mc_version, self.profile.loader)
            self.profile = updated
            self._fill_header()
            if version_changed:
                self._loaded.clear()
                self._load_tab(self.tabs.currentIndex())

    def _fill_header(self) -> None:
        profile = self.profile
        if profile is None:
            return
        set_profile_icon(self.avatar, profile, self.services)
        self.name.setText(profile.name)
        self.summary.setText(profile.summary)
        clear_layout(self.badges)
        if profile.is_modded:
            self.badges.addWidget(badge(t("Модов: {n}", n=self.services.profiles.mods_count(profile.id)),
                                        "badge-accent"))
        if profile.play_time >= 60:
            self.badges.addWidget(badge(t("В игре: {time}", time=human_duration(profile.play_time))))
        if profile.source and profile.source.get("provider"):
            self.badges.addWidget(badge(t("Модпак {provider}", provider=profile.source["provider"].capitalize())))
        self.badges.addStretch(1)
        self._update_play()

    def _play_op(self):
        if self.profile is None:
            return None
        return self.services.tasks.find(f"play:{self.profile.id}") or \
            self.services.tasks.find(f"install:{self.profile.id}")

    def _update_play(self) -> None:
        if self.profile is None or not self.isVisible():
            return
        op = self._play_op()
        if op is not None and not op.is_finished:
            stats = op.stats()
            status = op.status + (" · " + human_speed(stats["speed"]) if stats["speed"] else "")
            self.play.set_busy(status, stats["progress"] if op.batch is not None else None)
            return
        proc = self.services.running_game(self.profile.id)
        if proc is not None:
            self.play.set_running(t("Работает {time}", time=human_duration(proc.uptime)))
            return
        account = self.services.accounts.active()
        self.play.set_idle(status=account.username if account else t("Демо-режим"))

    def _on_play(self) -> None:
        if self.profile is None:
            return
        op = self._play_op()
        if op is not None and not op.is_finished:
            self.services.tasks.cancel(op)
        elif self.services.running_game(self.profile.id):
            self.ctx.stop_game(self.profile)
        else:
            self.ctx.play(self.profile)

    def _icon_menu(self) -> None:
        if self.profile is None:
            return
        menu = QMenu(self)
        pick = menu.addAction(icon("image", palette().muted), t("Выбрать изображение…"))
        reset = menu.addAction(icon("rotate-ccw", palette().muted), t("Сбросить иконку"))
        chosen = menu.exec(QCursor.pos())
        if chosen is pick:
            path, _ = QFileDialog.getOpenFileName(self, t("Иконка сборки"), "",
                                                  t("Изображения (*.png *.jpg *.jpeg *.webp *.gif)"))
            if path:
                try:
                    self.services.profiles.set_icon(self.profile.id, Path(path))
                except (LauncherError, OSError) as exc:
                    self.ctx.error(t("Не удалось установить иконку"), exc)
        elif chosen is reset:
            self.services.profiles.set_icon(self.profile.id, None)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._update_play()
