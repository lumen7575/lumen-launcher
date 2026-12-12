"""Библиотека: сборки (плитки) и независимая установка версий Minecraft."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ...core.tasks import OperationContext
from ...core.utils import format_date
from ...i18n import count_label, t
from ...versions.manifest import type_label
from .. import actions
from ..async_utils import run_async
from ..dialogs.base import confirm
from ..dialogs.new_profile import NewProfileDialog
from ..widgets.common import (Card, EmptyState, FlowLayout, ScrollPage, SearchField, Segmented, Spinner, button,
                              clear_layout, label)
from ..widgets.profile_bits import ProfileCard


class VersionsPanel(QWidget):
    """Все версии из официального манифеста: установка, проверка и удаление независимо от сборок."""

    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        bar = QHBoxLayout()
        self.filter = Segmented([("installed", t("Установленные")), ("release", t("Релизы")),
                                 ("snapshot", t("Снапшоты")), ("old", "Alpha / Beta")], "installed")
        self.filter.changed.connect(lambda _k: self.refresh())
        bar.addWidget(self.filter)
        self.search = SearchField(t("Поиск версии…"))
        self.search.textChanged.connect(lambda _s: self.refresh())
        bar.addWidget(self.search, 1)
        self.spinner = Spinner(18)
        bar.addWidget(self.spinner)
        lay.addLayout(bar)
        actions_row = QHBoxLayout()
        self.selected_label = label(t("Выберите версию в списке"), "muted")
        actions_row.addWidget(self.selected_label, 1)
        self.install_btn = button(t("Установить"), "download", "primary", self._install)
        self.verify_btn = button(t("Проверить файлы"), "shield", None, self._verify)
        self.profile_btn = button(t("Создать сборку"), "plus", None, self._create_profile)
        self.delete_btn = button(t("Удалить"), "trash", "danger", self._delete)
        for b in (self.install_btn, self.verify_btn, self.profile_btn, self.delete_btn):
            actions_row.addWidget(b)
        lay.addLayout(actions_row)
        card = Card(padding=8)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([t("Версия"), t("Тип"), t("Дата выхода"), t("Статус")])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_select)
        self.table.setMinimumHeight(460)
        card.lay.addWidget(self.table)
        lay.addWidget(card, 1)
        self._manifest = []
        ctx.bridge.operation_event.connect(lambda e, op: e == "finished" and op.kind in ("install", "verify")
                                           and self.refresh())
        self._on_select()

    def load(self) -> None:
        self.spinner.show()

        def done(versions) -> None:
            self.spinner.hide()
            self._manifest = versions
            self.refresh()

        def failed(exc: Exception) -> None:
            self.spinner.hide()
            self.selected_label.setText(t("Список версий недоступен: {e}", e=str(exc)))
            self.refresh()

        run_async(self.services.manifest.load, on_done=done, on_error=failed, owner=self)

    def refresh(self) -> None:
        installed = {v["id"]: v for v in self.services.installer.installed_versions()}
        mode = self.filter.current()
        query = self.search.text().strip().lower()
        rows = []
        if mode == "installed":
            known = {v.id: v for v in self._manifest}
            for vid, data in installed.items():
                info = known.get(vid)
                kind = info.type if info else ("loader" if data.get("inherits") else data.get("type", ""))
                rows.append((vid, kind, info.release_time if info else data.get("release_time", ""), data))
        else:
            for v in self._manifest:
                if (mode == "release" and v.is_release) or (mode == "snapshot" and v.is_snapshot) or \
                        (mode == "old" and v.is_old):
                    rows.append((v.id, v.type, v.release_time, installed.get(v.id)))
        rows = [r for r in rows if not query or query in r[0].lower()]
        self.table.setRowCount(len(rows))
        for i, (vid, kind, released, inst) in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(vid))
            self.table.setItem(i, 1, QTableWidgetItem(t("Загрузчик") if kind == "loader" else type_label(kind)))
            self.table.setItem(i, 2, QTableWidgetItem(format_date(released) if released else "—"))
            status = "—"
            if inst:
                status = t("Установлена") if inst.get("complete") else t("Не завершена")
            self.table.setItem(i, 3, QTableWidgetItem(status))
        self._on_select()

    def _selected(self) -> str | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return item.text() if item else None

    def _on_select(self) -> None:
        vid = self._selected()
        installed = vid is not None and self.services.installer.json_path(vid).exists()
        known = vid is not None and any(v.id == vid for v in self._manifest)
        self.install_btn.setEnabled(bool(vid) and known)
        self.install_btn.setText(" " + (t("Переустановить") if installed else t("Установить")))
        self.verify_btn.setEnabled(installed)
        self.delete_btn.setEnabled(installed)
        self.profile_btn.setEnabled(known)
        self.selected_label.setText(t("Версия {id}", id=vid) if vid else t("Выберите версию в списке"))

    def _install(self) -> None:
        vid = self._selected()
        if not vid:
            return
        installer = self.services.installer
        self.ctx.run(t("Установка Minecraft {v}", v=vid), lambda c: installer.install(vid, c), kind="install",
                     key=f"version:{vid}", success=t("Minecraft {v} установлен", v=vid))

    def _verify(self) -> None:
        vid = self._selected()
        if not vid:
            return
        installer = self.services.installer

        def job(c: OperationContext) -> str:
            c.set_status(t("Проверка контрольных сумм…"))
            problems = installer.verify(vid, deep=True, limit=100000)
            if problems:
                installer.install(vid, c)
            return t("Исправлено файлов: {n}", n=len(problems)) if problems else t("Все файлы в порядке")

        self.ctx.run(t("Проверка {v}", v=vid), job, kind="verify", success=lambda m: m)

    def _delete(self) -> None:
        vid = self._selected()
        if not vid:
            return
        users = [p.name for p in self.services.profiles.list() if p.version_id == vid or
                 (p.loader == "vanilla" and p.mc_version == vid)]
        text = t("Будут удалены файлы версии {v} (общие библиотеки и ресурсы останутся).", v=vid)
        if users:
            text += "\n\n" + t("Её используют сборки: {names}. При запуске версия будет скачана снова.",
                               names=", ".join(users[:5]))
        if confirm(self.window(), t("Удалить версию {v}?", v=vid), text, t("Удалить"), danger=True):
            self.services.installer.delete_version(vid)
            self.ctx.toast(t("Версия {v} удалена", v=vid), kind="success")
            self.refresh()

    def _create_profile(self) -> None:
        vid = self._selected()
        dlg = NewProfileDialog(self.ctx, self.window(), mc_version=vid, loader="vanilla")
        if dlg.exec() and dlg.created:
            self.ctx.go("profile", dlg.created.id)


class LibraryPage(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        head = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label(t("Сборки"), "title"))
        self.count_label = label("", "muted")
        texts.addWidget(self.count_label)
        head.addLayout(texts, 1)
        self.view = Segmented([("profiles", t("Сборки")), ("versions", t("Версии игры"))], "profiles")
        self.view.changed.connect(self._switch)
        head.addWidget(self.view, 0, Qt.AlignmentFlag.AlignBottom)
        head.addSpacing(8)
        head.addWidget(button(t("Импорт"), "upload", None, lambda: actions.import_archive(ctx)), 0,
                       Qt.AlignmentFlag.AlignBottom)
        head.addWidget(button(t("Новая сборка"), "plus", "primary", self._new), 0, Qt.AlignmentFlag.AlignBottom)
        self.lay.addLayout(head)

        self.stack = QStackedWidget()
        profiles_view = QWidget()
        pv = QVBoxLayout(profiles_view)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(14)
        self.search = SearchField(t("Поиск по названию, версии или загрузчику…"))
        self.search.textChanged.connect(lambda _s: self.reload())
        pv.addWidget(self.search)
        self.grid_wrap = QWidget()
        self.grid = FlowLayout(self.grid_wrap, spacing=14)
        pv.addWidget(self.grid_wrap)
        self.empty = EmptyState("layers", t("Пока нет сборок"),
                                t("Сборка — это отдельная игровая папка со своей версией Minecraft, загрузчиком, модами "
                                  "и настройками. Создайте первую или импортируйте готовую (.mrpack, .zip)."),
                                button(t("Создать сборку"), "plus", "primary", self._new))
        pv.addWidget(self.empty)
        pv.addStretch(1)
        self.stack.addWidget(profiles_view)
        self.versions = VersionsPanel(ctx)
        self.stack.addWidget(self.versions)
        self.lay.addWidget(self.stack, 1)
        ctx.bridge.profiles_changed.connect(lambda *_: self.isVisible() and self.reload())
        ctx.bridge.game_event.connect(lambda *_: self.isVisible() and self.reload())
        ctx.bridge.mods_changed.connect(lambda *_: self.isVisible() and self.reload())
        self._versions_loaded = False
        self.reload()

    def _switch(self, key: str) -> None:
        self.stack.setCurrentIndex(0 if key == "profiles" else 1)
        if key == "versions" and not self._versions_loaded:
            self._versions_loaded = True
            self.versions.load()

    def reload(self) -> None:
        profiles = self.services.profiles.list()
        query = self.search.text().strip().lower()
        shown = [p for p in profiles if not query or query in p.name.lower() or query in p.mc_version.lower()
                 or query in p.loader_name.lower()]
        self.count_label.setText(count_label(len(profiles), "сборка", "сборки", "сборок", "profile", "profiles"))
        clear_layout(self.grid)
        for profile in shown:
            card = ProfileCard(profile, self.services, self.services.profiles.mods_count(profile.id),
                               self.services.running_game(profile.id) is not None)
            card.clicked.connect(lambda p=profile: self.ctx.go("profile", p.id))
            card.play_clicked.connect(lambda p=profile: self.ctx.play(p))
            card.menu_requested.connect(lambda anchor, p=profile: actions.show_menu(self.ctx, p, anchor))
            self.grid.addWidget(card)
        self.empty.setVisible(not profiles)
        self.search.setVisible(bool(profiles))
        self.grid_wrap.setVisible(bool(shown))

    def _new(self) -> None:
        dlg = NewProfileDialog(self.ctx, self.window())
        if dlg.exec() and dlg.created:
            self.reload()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.reload()
