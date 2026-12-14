"""Настройки: внешний вид, игра, Java, загрузки, папки, моды, аккаунты, обновления, о программе."""
from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QHeaderView, QLineEdit, QPlainTextEdit, QPushButton, QSlider,
                               QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ... import APP_NAME, VERSION
from ...core.errors import LauncherError
from ...core.utils import human_size, open_path, total_memory_mb
from ...i18n import LANGUAGES, t
from ...java.manager import COMPONENT_MAJOR, java_file_filter
from ...settings.settings import DEFAULT_JVM_ARGS
from .. import actions
from ..async_utils import run_async
from ..dialogs.base import confirm
from ..icons import logo_pixmap
from ..theme import ACCENT_NAMES, ACCENTS, THEME_NAMES, mono_font, theme
from ..widgets.common import Card, ScrollPage, Segmented, Spinner, ToggleSwitch, button, label
from ..widgets.sidebar import NavButton


def request_restart(ctx) -> None:
    if confirm(ctx.window, t("Перезапустить лаунчер?"), t("Изменения применятся после перезапуска."),
               t("Перезапустить")):
        app = QApplication.instance()
        app.setProperty("lumen_restart", True)
        ctx.window.close()


def nav_groups() -> list[tuple[str, list[tuple[str, str, str]]]]:
    """Разделы настроек в меню слева: (группа, [(ключ, иконка, название)])."""
    return [
        (t("Игра"), [("game", "sliders", t("Запуск игры")), ("java", "coffee", "Java"), ("mods", "package", t("Моды"))]),
        (t("Лаунчер"), [("appearance", "monitor", t("Внешний вид")), ("downloads", "download", t("Загрузки")),
                        ("folders", "folder", t("Папки")), ("accounts", "user", t("Вход через Microsoft")),
                        ("updates", "update", t("Обновления")), ("about", "info", t("О программе"))]),
    ]


class SettingsPage(QWidget):
    """Слева — меню разделов (всегда на месте), справа — только выбранный раздел со своей прокруткой."""

    def __init__(self, ctx) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.services = ctx.services
        self.s = ctx.services.settings
        self.sections: dict[str, ScrollPage] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(34, 28, 0, 0)
        root.setSpacing(20)
        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(label(t("Настройки"), "title"))
        head.addWidget(label(t("Изменения сохраняются сразу"), "muted"))
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(22)
        self.nav_panel = QWidget()
        self.nav_panel.setFixedWidth(214)
        nav = QVBoxLayout(self.nav_panel)
        nav.setContentsMargins(0, 0, 0, 34)
        nav.setSpacing(2)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: dict[str, NavButton] = {}
        for index, (caption, items) in enumerate(nav_groups()):
            if index:
                nav.addSpacing(16)
            cap = label(caption.upper(), "faint")
            cap.setContentsMargins(12, 0, 0, 4)
            nav.addWidget(cap)
            for key, icon_name, text in items:
                btn = NavButton(key, icon_name, text)
                btn.clicked.connect(lambda _=False, k=key: self.focus_section(k))
                self._nav_group.addButton(btn)
                self._nav_buttons[key] = btn
                nav.addWidget(btn)
        nav.addStretch(1)
        body.addWidget(self.nav_panel)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)

        self._game()
        self._java()
        self._mods()
        self._appearance()
        self._downloads()
        self._folders()
        self._accounts()
        self._updates()
        self._about()
        self.focus_section(nav_groups()[0][1][0][0])

    def _section(self, key: str, title: str, subtitle: str = "") -> Card:
        page = ScrollPage(margins=(0, 0, 34, 34), spacing=16)
        card = Card(padding=22, spacing=12)
        card.lay.addWidget(label(title, "h2"))
        if subtitle:
            card.lay.addWidget(label(subtitle, "faint", wrap=True))
        page.lay.addWidget(card)
        page.lay.addStretch(1)
        self.sections[key] = page
        self.stack.addWidget(page)
        return card

    def current_section(self) -> str:
        page = self.stack.currentWidget()
        return next((k for k, v in self.sections.items() if v is page), "")

    def focus_section(self, key: str) -> None:
        page = self.sections.get(key)
        if page is None:
            return
        self._nav_buttons[key].setChecked(True)
        self.stack.setCurrentWidget(page)
        page.verticalScrollBar().setValue(0)

    @staticmethod
    def _form() -> QFormLayout:
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return form

    # ------------------------------------------------------------------ вид
    def _appearance(self) -> None:
        card = self._section("appearance", t("Внешний вид"))
        form = self._form()
        self.theme_seg = Segmented([(k, t(v)) for k, v in THEME_NAMES.items()], self.s.get("theme"))
        self.theme_seg.changed.connect(self._set_theme)
        theme_row = QHBoxLayout()
        theme_row.addWidget(self.theme_seg)
        theme_row.addStretch(1)
        form.addRow(label(t("Тема"), "muted"), theme_row)
        swatches = QHBoxLayout()
        swatches.setSpacing(10)
        group = QButtonGroup(self)
        for key, (c1, c2) in ACCENTS.items():
            sw = QPushButton()
            sw.setProperty("variant", "swatch")
            sw.setCheckable(True)
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.setToolTip(t(ACCENT_NAMES[key]))
            sw.setStyleSheet(f"QPushButton {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {c1}, "
                             f"stop:1 {c2}); }}")
            sw.setChecked(key == self.s.get("accent"))
            sw.clicked.connect(lambda _=False, k=key: self._set_accent(k))
            group.addButton(sw)
            swatches.addWidget(sw)
        swatches.addStretch(1)
        form.addRow(label(t("Акцентный цвет"), "muted"), swatches)
        self.anim = ToggleSwitch(bool(self.s.get("animations")))
        self.anim.toggled.connect(self._set_animations)
        form.addRow(label(t("Анимации"), "muted"), self.anim)
        lang_row = QHBoxLayout()
        self.lang = QComboBox()
        for code, name in LANGUAGES.items():
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(self.s.get("language"))))
        self.lang.currentIndexChanged.connect(self._set_language)
        lang_row.addWidget(self.lang)
        lang_row.addStretch(1)
        form.addRow(label(t("Язык интерфейса"), "muted"), lang_row)
        card.lay.addLayout(form)

    def _set_theme(self, key: str) -> None:
        self.s.set("theme", key)
        theme().apply(key, self.s.get("accent"))

    def _set_accent(self, key: str) -> None:
        self.s.set("accent", key)
        theme().apply(self.s.get("theme"), key)

    def _set_animations(self, on: bool) -> None:
        self.s.set("animations", on)
        theme().animations = on

    def _set_language(self) -> None:
        self.s.set("language", self.lang.currentData())
        request_restart(self.ctx)

    # ------------------------------------------------------------------ игра
    def _game(self) -> None:
        card = self._section("game", t("Запуск игры"), t("Значения по умолчанию для всех сборок. Каждая сборка "
                                                           "может переопределить их в своих настройках."))
        form = self._form()
        mem_row = QHBoxLayout()
        total = total_memory_mb()
        self.mem = QSlider(Qt.Orientation.Horizontal)
        self.mem.setRange(2, max(4, total // 256))
        self.mem.setValue(int(self.s.get("memory_mb")) // 256)
        self.mem_label = label("", "h3")
        self.mem_label.setMinimumWidth(80)
        self.mem.valueChanged.connect(lambda v: self._mem_changed(v, save=True))
        mem_row.addWidget(self.mem, 1)
        mem_row.addWidget(self.mem_label)
        self._mem_changed(self.mem.value(), save=False)
        mem_col = QVBoxLayout()  # подсказка прямо под ползунком, без пустой строки формы
        mem_col.setSpacing(2)
        mem_col.addLayout(mem_row)
        mem_col.addWidget(label(t("Всего ОЗУ: {gb} ГБ. Рекомендуется 2–4 ГБ для ванильной игры и 4–8 ГБ для сборок "
                                  "с модами.", gb=round(total / 1024, 1)), "faint", wrap=True))
        form.addRow(label(t("Выделенная память"), "muted"), mem_col)
        self.jvm = QPlainTextEdit(self.s.get("jvm_args"))
        self.jvm.setFont(mono_font(9))
        self.jvm.setFixedHeight(96)
        self.jvm.textChanged.connect(lambda: self.s.set("jvm_args", self.jvm.toPlainText().strip()))
        jvm_box = QVBoxLayout()
        jvm_box.addWidget(self.jvm)
        reset = button(t("Рекомендуемые аргументы"), "rotate-ccw", "ghost", lambda: self.jvm.setPlainText(DEFAULT_JVM_ARGS))
        jvm_box.addWidget(reset, 0, Qt.AlignmentFlag.AlignLeft)
        form.addRow(label(t("Аргументы JVM"), "muted"), jvm_box)
        self.game_args = QLineEdit(self.s.get("game_args"))
        self.game_args.setPlaceholderText(t("Дополнительные аргументы игры (необязательно)"))
        self.game_args.editingFinished.connect(lambda: self.s.set("game_args", self.game_args.text().strip()))
        form.addRow(label(t("Аргументы игры"), "muted"), self.game_args)
        res = QHBoxLayout()
        self.custom_res = QCheckBox(t("Свой размер окна"))
        self.custom_res.setChecked(bool(self.s.get("custom_resolution")))
        self.custom_res.toggled.connect(lambda v: (self.s.set("custom_resolution", v), self._res_enabled()))
        self.w = QSpinBox()
        self.w.setRange(320, 7680)
        self.w.setValue(int(self.s.get("window_width")))
        self.w.valueChanged.connect(lambda v: self.s.set("window_width", v))
        self.h = QSpinBox()
        self.h.setRange(240, 4320)
        self.h.setValue(int(self.s.get("window_height")))
        self.h.valueChanged.connect(lambda v: self.s.set("window_height", v))
        res.addWidget(self.custom_res)
        res.addWidget(self.w)
        res.addWidget(label("×", "muted"))
        res.addWidget(self.h)
        res.addStretch(1)
        form.addRow(label(t("Разрешение"), "muted"), res)
        self._res_enabled()
        self.fullscreen = ToggleSwitch(bool(self.s.get("fullscreen")))
        self.fullscreen.toggled.connect(lambda v: self.s.set("fullscreen", v))
        form.addRow(label(t("Полноэкранный режим"), "muted"), self.fullscreen)
        self.after = QComboBox()
        for key, text in (("keep", t("Оставлять лаунчер открытым")), ("minimize", t("Сворачивать лаунчер")),
                          ("close", t("Закрывать лаунчер"))):
            self.after.addItem(text, key)
        self.after.setCurrentIndex(max(0, self.after.findData(self.s.get("after_launch"))))
        self.after.currentIndexChanged.connect(lambda _i: self.s.set("after_launch", self.after.currentData()))
        form.addRow(label(t("После запуска игры"), "muted"), self.after)
        card.lay.addLayout(form)

    def _mem_changed(self, value: int, save: bool = False) -> None:
        self.mem_label.setText(f"{value * 256 / 1024:.2f}".rstrip("0").rstrip(".") + " " + t("ГБ"))
        if save:
            self.s.set("memory_mb", value * 256)

    def _res_enabled(self) -> None:
        self.w.setEnabled(self.custom_res.isChecked())
        self.h.setEnabled(self.custom_res.isChecked())

    # ------------------------------------------------------------------ java
    def _java(self) -> None:
        card = self._section("java", "Java", t("По умолчанию лаунчер сам скачивает подходящую Java от Mojang для "
                                               "каждой версии игры (8, 16, 17, 21 или 25)."))
        form = self._form()
        self.java_default = QComboBox()
        self.java_default.setMinimumWidth(300)
        self.java_default.currentIndexChanged.connect(
            lambda _i: self.java_default.isEnabled() and self.s.set("java_path", self.java_default.currentData() or ""))
        form.addRow(label(t("Java по умолчанию"), "muted"), self.java_default)
        card.lay.addLayout(form)
        self.java_table = QTableWidget(0, 4)
        self.java_table.setHorizontalHeaderLabels([t("Версия"), t("Производитель"), t("Источник"), t("Путь")])
        self.java_table.verticalHeader().hide()
        self.java_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.java_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.java_table.setShowGrid(False)
        self.java_table.setWordWrap(False)  # путь без пробелов при переносе превращался в «C:...»
        self.java_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)  # видно и начало пути, и java.exe
        self.java_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for col in range(3):
            self.java_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self._fit_java_table()
        card.lay.addWidget(self.java_table)
        row = QHBoxLayout()
        self.java_spinner = Spinner(18)
        row.addWidget(self.java_spinner)
        row.addWidget(button(t("Найти заново"), "refresh", None, lambda: self._detect_java(True)))
        row.addWidget(button(t("Добавить вручную…"), "plus", None, self._add_java))
        row.addStretch(1)
        card.lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(label(t("Скачать Java от Mojang:"), "muted"))
        self.runtime_combo = QComboBox()
        self.runtime_combo.setMinimumWidth(200)
        row2.addWidget(self.runtime_combo)
        row2.addWidget(button(t("Установить"), "download", "primary", self._install_runtime))
        row2.addStretch(1)
        card.lay.addLayout(row2)
        self._detect_java(False)
        run_async(self.services.java.available_runtimes, on_done=self._fill_runtimes,
                  on_error=lambda e: self.runtime_combo.addItem(t("недоступно: {e}", e=str(e)[:40]), ""), owner=self)

    def _fill_runtimes(self, runtimes: dict[str, str]) -> None:
        self.runtime_combo.clear()
        seen = set()
        for component, version in sorted(runtimes.items(), key=lambda kv: COMPONENT_MAJOR.get(kv[0], 0)):
            major = COMPONENT_MAJOR.get(component)
            if major in seen or component.endswith("snapshot"):
                continue
            seen.add(major)
            self.runtime_combo.addItem(f"Java {major}  ({version})", component)

    def _detect_java(self, refresh: bool) -> None:
        self.java_spinner.show()

        def done(installs) -> None:
            self.java_spinner.hide()
            self.java_table.setRowCount(len(installs))
            sources = {"runtime": t("Mojang (лаунчер)"), "system": t("Система")}
            for i, j in enumerate(installs):
                self.java_table.setItem(i, 0, QTableWidgetItem(f"{j.version} ({j.arch}-bit)"))
                self.java_table.setItem(i, 1, QTableWidgetItem(j.vendor or "—"))
                self.java_table.setItem(i, 2, QTableWidgetItem(sources.get(j.source, j.source)))
                path_item = QTableWidgetItem(j.path)
                path_item.setToolTip(j.path)
                self.java_table.setItem(i, 3, path_item)
            self._fit_java_table()
            current = self.s.get("java_path")
            self.java_default.setEnabled(False)
            self.java_default.clear()
            self.java_default.addItem(t("Автоматически (рекомендуется)"), "")
            for j in installs:
                self.java_default.addItem(f"{j.label()} — {j.path}", j.path)
            if current and self.java_default.findData(current) < 0:
                self.java_default.addItem(current, current)
            self.java_default.setCurrentIndex(max(0, self.java_default.findData(current)))
            self.java_default.setEnabled(True)

        run_async(self.services.java.detect, refresh, on_done=done,
                  on_error=lambda e: (self.java_spinner.hide(), self.ctx.error(t("Поиск Java"), e)), owner=self)

    def _fit_java_table(self, max_rows: int = 10) -> None:
        """Высота таблицы — по числу найденных Java (до max_rows строк), без лишней прокрутки внутри раздела."""
        tbl = self.java_table
        rows = min(tbl.rowCount(), max_rows)
        row_h = tbl.verticalHeader().defaultSectionSize()
        height = tbl.horizontalHeader().sizeHint().height() + max(rows, 3) * row_h + 2 * tbl.frameWidth() + 2
        tbl.setFixedHeight(height)

    def _add_java(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, t("Выберите файл Java"), "", java_file_filter())
        if not path:
            return
        info = self.services.java.probe(path)
        if info is None:
            self.ctx.toast(t("Файл не запускается как Java"), kind="error")
            return
        self.s.set("java_path", info.path)
        self._detect_java(True)
        self.ctx.toast(t("Добавлена {java}", java=info.label()), kind="success")

    def _install_runtime(self) -> None:
        component = self.runtime_combo.currentData()
        if not component:
            return
        java = self.services.java
        self.ctx.run(t("Установка Java {n}", n=COMPONENT_MAJOR.get(component, "")),
                     lambda c: java.install_runtime(component, c), kind="java",
                     success=t("Java установлена"), on_success=lambda _p: self._detect_java(True))

    # ------------------------------------------------------------------ загрузки
    def _downloads(self) -> None:
        card = self._section("downloads", t("Загрузки"))
        form = self._form()
        threads = QSpinBox()
        threads.setRange(1, 32)
        threads.setValue(int(self.s.get("download_threads")))
        threads.valueChanged.connect(lambda v: self.s.set("download_threads", v))
        form.addRow(label(t("Параллельных загрузок (потоков)"), "muted"), threads)
        limit = QSpinBox()
        limit.setRange(0, 1_000_000)
        limit.setSingleStep(256)
        limit.setSuffix(t(" КБ/с"))
        limit.setSpecialValueText(t("без ограничения"))
        limit.setValue(int(self.s.get("download_speed_limit_kb")))
        limit.valueChanged.connect(lambda v: self.s.set("download_speed_limit_kb", v))
        form.addRow(label(t("Ограничение скорости"), "muted"), limit)
        retries = QSpinBox()
        retries.setRange(0, 10)
        retries.setValue(int(self.s.get("download_retries")))
        retries.valueChanged.connect(lambda v: self.s.set("download_retries", v))
        form.addRow(label(t("Повторов при ошибке"), "muted"), retries)
        card.lay.addLayout(form)

    # ------------------------------------------------------------------ папки
    def _folders(self) -> None:
        card = self._section("folders", t("Папки"), t("Смена папок применяется после перезапуска. Файлы не "
                                                      "переносятся автоматически."))
        paths = self.services.paths
        form = self._form()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)  # подпись над полем: путь + кнопки шире
        for key, title, current, default in (
                ("minecraft_dir", t("Папка игры (версии, библиотеки, ресурсы, Java)"), paths.minecraft,
                 paths.default_minecraft),
                ("instances_dir", t("Папка сборок"), paths.instances, paths.default_instances)):
            row = QHBoxLayout()
            edit = QLineEdit(str(current))
            edit.setReadOnly(True)
            row.addWidget(edit, 1)
            row.addWidget(button(t("Открыть"), "folder", None, lambda p=current: open_path(p)))
            row.addWidget(button(t("Изменить…"), "edit", None, lambda k=key, e=edit: self._choose_dir(k, e)))
            reset = button("", "rotate-ccw", "ghost", lambda k=key, e=edit, d=default: self._reset_dir(k, e, d))
            reset.setToolTip(t("По умолчанию"))
            row.addWidget(reset)
            form.addRow(label(title, "muted"), row)
        data_row = QHBoxLayout()
        data_edit = QLineEdit(str(paths.root))
        data_edit.setReadOnly(True)
        data_row.addWidget(data_edit, 1)
        data_row.addWidget(button(t("Открыть"), "folder", None, lambda: open_path(paths.root)))
        form.addRow(label(t("Данные лаунчера"), "muted"), data_row)
        card.lay.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(button(t("Очистить кэш изображений"), "trash", None, self._clear_cache))
        row.addWidget(button(t("Папка логов лаунчера"), "file", None, lambda: open_path(paths.logs)))
        row.addStretch(1)
        card.lay.addLayout(row)

    def _choose_dir(self, key: str, edit: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(self, t("Выберите папку"), edit.text())
        if path:
            self.s.set(key, path)
            edit.setText(path)
            self.ctx.toast(t("Папка изменена"), t("Применится после перезапуска"), "info", 8000,
                           (t("Перезапустить"), lambda: request_restart(self.ctx)))

    def _reset_dir(self, key: str, edit: QLineEdit, default: Path) -> None:
        self.s.set(key, "")
        edit.setText(str(default))
        self.ctx.toast(t("Будет использована папка по умолчанию после перезапуска"))

    def _clear_cache(self) -> None:
        folder = self.services.paths.images
        size = sum(f.stat().st_size for f in folder.glob("*") if f.is_file()) if folder.exists() else 0
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
        self.ctx.toast(t("Кэш очищен: {size}", size=human_size(size)), kind="success")

    # ------------------------------------------------------------------ моды
    def _mods(self) -> None:
        card = self._section("mods", t("Моды"), t("Modrinth работает без ключа. Для CurseForge нужен личный API-ключ "
                                                  "(console.curseforge.com)."))
        form = self._form()
        key_row = QHBoxLayout()
        self.cf_key = QLineEdit(self.s.get("curseforge_api_key"))
        self.cf_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.cf_key.setPlaceholderText(t("API-ключ CurseForge"))
        self.cf_key.editingFinished.connect(lambda: self.s.set("curseforge_api_key", self.cf_key.text().strip()))
        key_row.addWidget(self.cf_key, 1)
        show = button(t("Показать"), "eye", None)
        show.setCheckable(True)
        show.toggled.connect(lambda on: self.cf_key.setEchoMode(QLineEdit.EchoMode.Normal if on
                                                                 else QLineEdit.EchoMode.Password))
        key_row.addWidget(show)
        key_row.addWidget(button(t("Проверить"), "check", None, self._check_cf))
        form.addRow(label(t("CurseForge API"), "muted"), key_row)
        card.lay.addLayout(form)

    def _check_cf(self) -> None:
        self.s.set("curseforge_api_key", self.cf_key.text().strip())
        cf = self.services.providers["curseforge"]
        run_async(cf.categories, "mod", on_done=lambda cats: self.ctx.toast(t("Ключ CurseForge работает"),
                                                                            kind="success"),
                  on_error=lambda e: self.ctx.error(t("Ключ CurseForge не подошёл"), e), owner=self)

    # ------------------------------------------------------------------ аккаунты
    def _accounts(self) -> None:
        card = self._section("accounts", t("Вход через Microsoft"), t(
            "Client ID вашего приложения Azure для входа через Microsoft. Пароли лаунчер не получает: вход "
            "выполняется на сайте Microsoft, а токены хранятся зашифрованными средствами системы."))
        form = self._form()
        row = QHBoxLayout()
        self.client_id = QLineEdit(self.s.get("msa_client_id"))
        self.client_id.setPlaceholderText("00000000-0000-0000-0000-000000000000")
        self.client_id.editingFinished.connect(lambda: self.s.set("msa_client_id", self.client_id.text().strip()))
        row.addWidget(self.client_id, 1)
        row.addWidget(button(t("Инструкция"), "info", None, lambda: actions.show_help_client_id(self.window())))
        form.addRow(label("Client ID", "muted"), row)
        card.lay.addLayout(form)

    # ------------------------------------------------------------------ обновления
    def _updates(self) -> None:
        card = self._section("updates", t("Обновления лаунчера"), t(
            "Новая версия скачивается и ставится прямо из лаунчера. Сборки, миры, аккаунты и настройки "
            "сохраняются."))
        self.updates = self.ctx.updates
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(label(t("Установлена версия {v}", v=VERSION), "h3"))
        head.addStretch(1)
        self.update_spinner = Spinner(16)
        self.update_spinner.hide()
        head.addWidget(self.update_spinner)
        self.update_status = label("", "muted")
        head.addWidget(self.update_status)
        self.check_btn = button(t("Проверить сейчас"), "refresh", None, lambda: self.updates.check(manual=True))
        head.addWidget(self.check_btn)
        card.lay.addLayout(head)

        # блок новой версии: что нового и кнопка, которая сама скачивает и ставит обновление
        self.update_box = Card(padding=16, spacing=8)
        self.update_box.setProperty("card", "accent")
        self.update_title = label("", "h3")
        self.update_box.lay.addWidget(self.update_title)
        self.update_notes = label("", None, wrap=True, selectable=True)
        self.update_box.lay.addWidget(self.update_notes)
        self.update_hint = label("", "faint", wrap=True)
        self.update_box.lay.addWidget(self.update_hint)
        row = QHBoxLayout()
        self.update_btn = button(t("Скачать и установить"), "download", "primary", lambda: self.updates.start())
        row.addWidget(self.update_btn)
        row.addStretch(1)
        self.update_box.lay.addLayout(row)
        card.lay.addWidget(self.update_box)

        form = self._form()
        self.auto_update = ToggleSwitch(bool(self.s.get("check_updates_on_start")))
        self.auto_update.toggled.connect(lambda v: self.s.set("check_updates_on_start", v))
        form.addRow(label(t("Проверять при запуске"), "muted"), self.auto_update)
        self.update_url = QLineEdit(self.s.get("update_manifest_url"))
        self.update_url.setPlaceholderText("https://example.com/lumen/latest.json")
        self.update_url.editingFinished.connect(self._save_update_url)
        form.addRow(label(t("Канал обновлений"), "muted"), self.update_url)
        card.lay.addLayout(form)
        self.updates.changed.connect(self._refresh_updates)
        self._refresh_updates()

    def _save_update_url(self) -> None:
        url = self.update_url.text().strip()
        if url != (self.s.get("update_manifest_url") or ""):
            self.s.set("update_manifest_url", url)

    def _refresh_updates(self) -> None:
        flow = self.updates
        info = flow.info
        busy = flow.state in ("checking", "downloading")
        self.update_spinner.setVisible(busy)
        self.check_btn.setEnabled(flow.state not in ("checking", "downloading", "ready"))
        self.update_status.setText({
            "idle": "",
            "checking": t("Проверка…"),
            "latest": t("Это последняя версия"),
            "available": t("Есть новая версия"),
            "downloading": t("Скачивание…"),
            "ready": t("Обновление скачано"),
            "error": t("Ошибка: {e}", e=flow.error),
        }.get(flow.state, ""))
        self.update_status.setProperty("role", "error" if flow.state == "error" else "muted")
        self.update_status.style().unpolish(self.update_status)
        self.update_status.style().polish(self.update_status)
        show = flow.has_update and info is not None
        self.update_box.setVisible(show)
        if self._nav_buttons.get("updates") is not None:
            self._nav_buttons["updates"].set_badge("↑" if show else "")
        if not show:
            return
        self.update_title.setText(t("Доступна версия {v}", v=info.version))
        self.update_notes.setText(info.notes or t("Новая версия лаунчера"))
        if flow.state == "ready":
            hint = t("Обновление установится, как только лаунчер закроется, и он откроется снова.")
        elif info.in_app:
            hint = t("Лаунчер скачает обновление, закроется, установит его и откроется снова.")
        elif info.mode == "file":
            hint = t("Установщик скачается в папку «Загрузки» и откроется.")
        else:
            hint = t("Для вашей системы обновление скачивается со страницы релиза.")
        if info.size and flow.state != "ready":
            hint += " " + t("Размер: {size}.", size=human_size(info.size))
        self.update_hint.setText(hint)
        self.update_btn.setText(" " + flow.action_text())
        self.update_btn.setEnabled(flow.state != "downloading")

    # ------------------------------------------------------------------ о программе
    def _about(self) -> None:
        card = self._section("about", t("О программе"))
        row = QHBoxLayout()
        logo = label("")
        logo.setPixmap(logo_pixmap(56))
        row.addWidget(logo)
        texts = QVBoxLayout()
        from ... import qt5compat

        title = f"{APP_NAME} {VERSION}" + (" · " + t("сборка для Windows 7") if qt5compat.ACTIVE else "")
        texts.addWidget(label(title, "h2"))
        texts.addWidget(label(t("Лаунчер Minecraft: Java Edition. Не является официальным продуктом Mojang или "
                                "Microsoft."), "muted", wrap=True))
        row.addLayout(texts, 1)
        card.lay.addLayout(row)
        btns = QHBoxLayout()
        btns.addWidget(button(t("Резервная копия базы"), "database", None, self._backup_db))
        btns.addWidget(button(t("Лог лаунчера"), "file", None, lambda: open_path(self.services.log_file)))
        btns.addStretch(1)
        card.lay.addLayout(btns)

    def _backup_db(self) -> None:
        try:
            path = self.services.db.backup(self.services.paths.db_backups)
            self.ctx.toast(t("Резервная копия базы создана"), path.name, "success")
        except Exception as exc:
            self.ctx.error(t("Не удалось создать копию"), LauncherError(str(exc)))
