"""Вкладки страницы сборки: настройки, логи (с живым выводом и статистикой), резервные копии."""
from __future__ import annotations

import gzip
import re
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit,
                               QPlainTextEdit, QSlider, QSpinBox, QVBoxLayout, QWidget)

from ...core.errors import LauncherError
from ...core.utils import format_date, human_duration, human_size, open_path, total_memory_mb
from ...i18n import t
from ...java.manager import java_file_filter
from ...profiles.models import Profile, ProfileSettings
from ..async_utils import run_async
from ..dialogs.base import confirm
from ..dialogs.new_profile import VersionPicker
from ..theme import mono_font, palette
from ..widgets.common import Card, EmptyState, ScrollPage, button, clear_layout, label


# --------------------------------------------------------------------------- настройки сборки

class ProfileSettingsTab(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__(margins=(0, 6, 6, 12), spacing=14)
        self.ctx = ctx
        self.services = ctx.services
        self.profile: Profile | None = None

        self.version_card = Card(padding=20, spacing=12)
        self.version_card.lay.addWidget(label(t("Версия и загрузчик"), "h2"))
        self.version_hint = label(t("Смена версии не трогает миры, но моды для другой версии могут не запуститься."),
                                  "faint", wrap=True)
        self.version_card.lay.addWidget(self.version_hint)
        self.picker_holder = QVBoxLayout()
        self.version_card.lay.addLayout(self.picker_holder)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button(t("Применить версию"), "check", None, self._apply_version))
        self.version_card.lay.addLayout(row)
        self.lay.addWidget(self.version_card)

        mem = Card(padding=20, spacing=10)
        mem.lay.addWidget(label(t("Память"), "h2"))
        self.mem_override = QCheckBox(t("Свой объём памяти для этой сборки"))
        mem.lay.addWidget(self.mem_override)
        mrow = QHBoxLayout()
        self.mem_slider = QSlider(Qt.Orientation.Horizontal)
        total = total_memory_mb()
        self.mem_slider.setRange(1, max(2, total // 256))
        self.mem_slider.setPageStep(4)
        self.mem_value = label("", "h3")
        self.mem_value.setMinimumWidth(80)
        mrow.addWidget(self.mem_slider, 1)
        mrow.addWidget(self.mem_value)
        mem.lay.addLayout(mrow)
        mem.lay.addWidget(label(t("Всего оперативной памяти: {gb} ГБ. Для модов обычно хватает 4–8 ГБ; слишком "
                                  "большое значение не ускоряет игру.", gb=round(total / 1024, 1)), "faint", wrap=True))
        self.mem_slider.valueChanged.connect(self._mem_label)
        self.mem_override.toggled.connect(self._sync_enabled)
        self.lay.addWidget(mem)

        java = Card(padding=20, spacing=10)
        java.lay.addWidget(label("Java", "h2"))
        jrow = QHBoxLayout()
        self.java_combo = QComboBox()
        self.java_combo.setMinimumWidth(420)
        jrow.addWidget(self.java_combo, 1)
        jrow.addWidget(button(t("Обзор…"), "folder", None, self._browse_java))
        java.lay.addLayout(jrow)
        self.java_hint = label("", "faint", wrap=True)
        java.lay.addWidget(self.java_hint)
        self.lay.addWidget(java)

        args = Card(padding=20, spacing=10)
        args.lay.addWidget(label(t("Аргументы запуска"), "h2"))
        self.args_override = QCheckBox(t("Свои аргументы для этой сборки"))
        args.lay.addWidget(self.args_override)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        self.jvm_args = QPlainTextEdit()
        self.jvm_args.setFixedHeight(64)
        self.jvm_args.setFont(mono_font(9))
        form.addRow(label(t("Аргументы JVM"), "muted"), self.jvm_args)
        self.game_args = QLineEdit()
        self.game_args.setPlaceholderText(t("Например: --quickPlaySingleplayer \"Мой мир\""))
        form.addRow(label(t("Аргументы игры"), "muted"), self.game_args)
        args.lay.addLayout(form)
        self.args_override.toggled.connect(self._sync_enabled)
        self.lay.addWidget(args)

        window = Card(padding=20, spacing=10)
        window.lay.addWidget(label(t("Окно игры"), "h2"))
        self.win_override = QCheckBox(t("Свои настройки окна для этой сборки"))
        window.lay.addWidget(self.win_override)
        wrow = QHBoxLayout()
        self.custom_res = QCheckBox(t("Размер окна"))
        self.width_spin = QSpinBox()
        self.width_spin.setRange(320, 7680)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(240, 4320)
        self.fullscreen = QCheckBox(t("Полноэкранный режим"))
        wrow.addWidget(self.custom_res)
        wrow.addWidget(self.width_spin)
        wrow.addWidget(label("×", "muted"))
        wrow.addWidget(self.height_spin)
        wrow.addSpacing(16)
        wrow.addWidget(self.fullscreen)
        wrow.addStretch(1)
        window.lay.addLayout(wrow)
        self.win_override.toggled.connect(self._sync_enabled)
        self.custom_res.toggled.connect(self._sync_enabled)
        self.lay.addWidget(window)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(button(t("Сбросить к общим"), "rotate-ccw", None, self._reset))
        bottom.addWidget(button(t("Сохранить"), "save", "primary", self._save))
        self.lay.addLayout(bottom)
        self.lay.addStretch(1)

    def _mem_label(self, value: int) -> None:
        self.mem_value.setText(f"{value * 256 / 1024:.2f}".rstrip("0").rstrip(".") + " " + t("ГБ"))

    def _sync_enabled(self) -> None:
        self.mem_slider.setEnabled(self.mem_override.isChecked())
        for w in (self.jvm_args, self.game_args):
            w.setEnabled(self.args_override.isChecked())
        on = self.win_override.isChecked()
        self.custom_res.setEnabled(on)
        self.fullscreen.setEnabled(on)
        self.width_spin.setEnabled(on and self.custom_res.isChecked())
        self.height_spin.setEnabled(on and self.custom_res.isChecked())

    def load(self, profile: Profile) -> None:
        self.profile = profile
        clear_layout(self.picker_holder)
        self.picker = VersionPicker(self.ctx, profile.mc_version, profile.loader, profile.loader_version)
        self.picker_holder.addWidget(self.picker)
        s = profile.settings
        g = self.services.settings
        self.mem_override.setChecked(s.memory_mb is not None)
        self.mem_slider.setValue(int((s.memory_mb or g.get("memory_mb")) // 256))
        self._mem_label(self.mem_slider.value())
        self.args_override.setChecked(s.jvm_args is not None or s.game_args is not None)
        self.jvm_args.setPlainText(s.jvm_args if s.jvm_args is not None else g.get("jvm_args"))
        self.game_args.setText(s.game_args if s.game_args is not None else g.get("game_args"))
        self.win_override.setChecked(any(v is not None for v in (s.custom_resolution, s.width, s.height,
                                                                 s.fullscreen)))
        self.custom_res.setChecked(bool(s.custom_resolution if s.custom_resolution is not None
                                        else g.get("custom_resolution")))
        self.width_spin.setValue(int(s.width or g.get("window_width")))
        self.height_spin.setValue(int(s.height or g.get("window_height")))
        self.fullscreen.setChecked(bool(s.fullscreen if s.fullscreen is not None else g.get("fullscreen")))
        self._sync_enabled()
        self._fill_java(s.java_path)

    def _fill_java(self, current: str | None) -> None:
        self.java_combo.clear()
        self.java_combo.addItem(t("Автоматически — подходящая Java от Mojang (рекомендуется)"), "")
        self.java_combo.setCurrentIndex(0)
        if current:
            self.java_combo.addItem(current, current)
            self.java_combo.setCurrentIndex(1)
        profile = self.profile
        required = None
        if profile and profile.version_id and self.services.installer.json_path(profile.version_id).exists():
            try:
                required = self.services.java.required_major(self.services.installer.merged_json(profile.version_id))
            except LauncherError:
                required = None
        self.java_hint.setText(t("Этой версии нужна Java {n}.", n=required) if required else
                               t("Требуемая версия Java определится после установки версии игры."))

        def done(installs) -> None:
            for inst in installs:
                if self.java_combo.findData(inst.path) < 0:
                    self.java_combo.addItem(f"{inst.label()}  —  {inst.path}", inst.path)
            if current:
                idx = self.java_combo.findData(current)
                if idx >= 0:
                    self.java_combo.setCurrentIndex(idx)

        run_async(self.services.java.detect, on_done=done, owner=self)

    def _browse_java(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, t("Выберите файл Java"), "", java_file_filter())
        if not path:
            return
        info = self.services.java.probe(path)
        if info is None:
            self.java_hint.setText(t("Этот файл не запускается как Java"))
            return
        self.java_combo.addItem(f"{info.label()}  —  {info.path}", info.path)
        self.java_combo.setCurrentIndex(self.java_combo.count() - 1)

    def _apply_version(self) -> None:
        if self.profile is None or not self.picker.is_valid():
            return
        mc, loader, lv = self.picker.value()
        p = self.profile
        if (mc, loader, lv) == (p.mc_version, p.loader, p.loader_version):
            self.ctx.toast(t("Версия не изменилась"))
            return
        if not confirm(self.window(), t("Сменить версию сборки?"), t(
                "Будет использоваться Minecraft {mc} и {loader}. Миры и настройки сохранятся, но моды для другой "
                "версии могут не работать — после смены проверьте совместимость на вкладке «Моды».",
                mc=mc, loader=loader if loader != "vanilla" else "Vanilla"), t("Сменить")):
            return
        try:
            self.profile = self.services.profiles.change_version(p.id, mc, loader, lv)
            self.ctx.toast(t("Версия сборки изменена"), kind="success")
        except LauncherError as exc:
            self.ctx.error(t("Не удалось сменить версию"), exc)

    def _collect(self) -> ProfileSettings:
        s = ProfileSettings()
        if self.mem_override.isChecked():
            s.memory_mb = self.mem_slider.value() * 256
        s.java_path = self.java_combo.currentData() or None
        if self.args_override.isChecked():
            s.jvm_args = self.jvm_args.toPlainText().strip()
            s.game_args = self.game_args.text().strip()
        if self.win_override.isChecked():
            s.custom_resolution = self.custom_res.isChecked()
            s.width = self.width_spin.value()
            s.height = self.height_spin.value()
            s.fullscreen = self.fullscreen.isChecked()
        return s

    def _save(self) -> None:
        if self.profile is None:
            return
        profile = self.services.profiles.require(self.profile.id)
        profile.settings = self._collect()
        self.services.profiles.save(profile)
        self.profile = profile
        self.ctx.toast(t("Настройки сборки сохранены"), kind="success")

    def _reset(self) -> None:
        if self.profile is None:
            return
        profile = self.services.profiles.require(self.profile.id)
        profile.settings = ProfileSettings()
        self.services.profiles.save(profile)
        self.load(profile)
        self.ctx.toast(t("Используются общие настройки"), kind="success")


# --------------------------------------------------------------------------- логи

class LogHighlighter(QSyntaxHighlighter):
    def __init__(self, document) -> None:
        super().__init__(document)
        p = palette()
        self.error = QTextCharFormat()
        self.error.setForeground(QColor(p.danger))
        self.warn = QTextCharFormat()
        self.warn.setForeground(QColor(p.warning))
        self.faint = QTextCharFormat()
        self.faint.setForeground(QColor(p.faint))

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        if "/ERROR]" in text or "/FATAL]" in text or "Exception" in text or text.startswith(("\tat ", "Caused by")):
            self.setFormat(0, len(text), self.error)
        elif "/WARN]" in text or "WARNING" in text:
            self.setFormat(0, len(text), self.warn)
        else:
            match = re.match(r"^\[[^\]]*\]\s*\[[^\]]*\]", text)
            if match:
                self.setFormat(0, match.end(), self.faint)


class LogsTab(QWidget):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        self.profile: Profile | None = None
        self._process = None
        self._lines: deque[str] = deque(maxlen=20000)
        self._pending: deque[str] = deque()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 6, 6)
        lay.setSpacing(10)
        self.stats_card = Card(padding=(16, 10, 10, 10), spacing=16, horizontal=True)
        self.stats_label = label("", "muted")
        self.stats_card.lay.addWidget(self.stats_label, 1)
        self.stop_btn = button(t("Остановить игру"), "stop", "danger", self._stop)
        self.stats_card.lay.addWidget(self.stop_btn)
        lay.addWidget(self.stats_card)
        bar = QHBoxLayout()
        self.source = QComboBox()
        self.source.setMinimumWidth(300)
        self.source.currentIndexChanged.connect(self._load_source)
        bar.addWidget(self.source)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(t("Фильтр…"))
        self.filter.textChanged.connect(lambda _s: self._render())
        bar.addWidget(self.filter, 1)
        self.errors_only = QCheckBox(t("Только ошибки"))
        self.errors_only.toggled.connect(lambda _c: self._render())
        bar.addWidget(self.errors_only)
        self.autoscroll = QCheckBox(t("Автопрокрутка"))
        self.autoscroll.setChecked(True)
        bar.addWidget(self.autoscroll)
        bar.addWidget(button(t("Копировать"), "copy", None, self._copy))
        bar.addWidget(button(t("Папка логов"), "folder", None, self._open_folder))
        lay.addLayout(bar)
        self.view = QPlainTextEdit()
        self.view.setProperty("role", "log")
        self.view.setReadOnly(True)
        self.view.setFont(mono_font(9))
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setMaximumBlockCount(20000)
        self._highlighter = LogHighlighter(self.view.document())
        lay.addWidget(self.view, 1)
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(150)
        self._flush_timer.timeout.connect(self._flush)
        self._flush_timer.start()
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._update_stats)
        self._stats_timer.start()
        ctx.bridge.game_event.connect(self._on_game)

    def load(self, profile: Profile) -> None:
        self.profile = profile
        game_dir = self.services.profiles.game_dir(profile)
        self.source.blockSignals(True)
        self.source.clear()
        self.source.addItem(t("Вывод игры (текущий или последний запуск)"), "live")
        files: list[Path] = []
        for pattern in ("logs/*.log", "logs/*.log.gz", "crash-reports/*.txt"):
            files.extend(game_dir.glob(pattern))
        files = [f for f in files if f.name != "lumen-launcher-output.log"]
        for f in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:40]:
            kind = t("Отчёт о сбое") if f.parent.name == "crash-reports" else t("Лог")
            self.source.addItem(f"{kind}: {f.name} ({format_date(f.stat().st_mtime, True)})", str(f))
        self.source.blockSignals(False)
        self.source.setCurrentIndex(0)
        self._load_source()
        self._update_stats()

    def show_crash(self, path: Path) -> None:
        idx = self.source.findData(str(path))
        if idx >= 0:
            self.source.setCurrentIndex(idx)

    def _detach(self) -> None:
        if self._process is not None:
            self._process.remove_line_listener(self._pending.append)
            self._process = None

    def _load_source(self) -> None:
        self._detach()
        self._lines.clear()
        self._pending.clear()
        data = self.source.currentData()
        if self.profile is None:
            return
        if data == "live":
            proc = self.services.running_game(self.profile.id) or self.services.games.get(self.profile.id)
            if proc is not None:
                self._lines.extend(proc.lines)
                if proc.running:
                    self._process = proc
                    proc.add_line_listener(self._pending.append)
            else:
                path = self.services.profiles.game_dir(self.profile) / "logs" / "lumen-launcher-output.log"
                self._lines.extend(self._read(path))
        elif data:
            self._lines.extend(self._read(Path(data)))
        self._render()

    @staticmethod
    def _read(path: Path) -> list[str]:
        try:
            if path.suffix == ".gz":
                with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
                    return fh.read().splitlines()[-20000:]
            return path.read_text(encoding="utf-8", errors="replace").splitlines()[-20000:]
        except OSError:
            return []

    def _match(self, line: str) -> bool:
        query = self.filter.text().strip().lower()
        if query and query not in line.lower():
            return False
        if self.errors_only.isChecked():
            return "/ERROR]" in line or "/FATAL]" in line or "Exception" in line or line.startswith(("\tat ", "Caused"))
        return True

    def _render(self) -> None:
        lines = [line for line in self._lines if self._match(line)]
        self.view.setPlainText("\n".join(lines) if lines else t("Лог пуст."))
        if self.autoscroll.isChecked():
            self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())

    def _flush(self) -> None:
        if not self._pending:
            return
        batch = []
        while self._pending:
            line = self._pending.popleft()
            self._lines.append(line)
            if self._match(line):
                batch.append(line)
        if batch:
            if self.view.toPlainText() == t("Лог пуст."):
                self.view.clear()
            self.view.appendPlainText("\n".join(batch))
            if self.autoscroll.isChecked():
                self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())

    def _on_game(self, event: str, process) -> None:
        if self.profile is None or process.profile_id != self.profile.id:
            return
        if event == "started" and self.source.currentData() == "live":
            self._load_source()
        elif event == "exited":
            self._detach()
            self._update_stats()
            if process.crash_report is not None:
                self.load(self.profile)
                self.show_crash(process.crash_report)

    def _update_stats(self) -> None:
        if self.profile is None or not self.isVisible():
            return
        proc = self.services.running_game(self.profile.id)
        self.stop_btn.setVisible(proc is not None)
        if proc is None:
            last = self.services.games.get(self.profile.id)
            if last is not None and last.exit_code is not None:
                self.stats_label.setText(t("Последний запуск: код выхода {code}, длительность {time}",
                                           code=last.exit_code, time=human_duration(last.uptime)))
            else:
                self.stats_label.setText(t("Игра не запущена"))
            return
        stats = proc.stats()
        parts = [f"PID {proc.pid}", t("работает {time}", time=human_duration(stats.get("uptime", proc.uptime)))]
        if "rss" in stats:
            parts.append(t("память {size}", size=human_size(stats["rss"])))
        if "cpu" in stats:
            parts.append(t("CPU {p}%", p=round(stats["cpu"], 1)))
        if "threads" in stats:
            parts.append(t("потоков {n}", n=int(stats["threads"])))
        self.stats_label.setText(" · ".join(parts) + "   " + t("(FPS показывает сама игра: F3)"))

    def _stop(self) -> None:
        if self.profile is not None:
            self.ctx.stop_game(self.profile)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.view.toPlainText())
        self.ctx.toast(t("Лог скопирован в буфер обмена"), kind="success")

    def _open_folder(self) -> None:
        if self.profile is not None:
            folder = self.services.profiles.game_dir(self.profile) / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            open_path(folder)


# --------------------------------------------------------------------------- резервные копии

class BackupsTab(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__(margins=(0, 6, 6, 12), spacing=12)
        self.ctx = ctx
        self.services = ctx.services
        self.profile: Profile | None = None
        head = QHBoxLayout()
        head.addWidget(label(t("Резервные копии сохраняют всю папку сборки: миры, моды, настройки."), "muted", wrap=True), 1)
        head.addWidget(button(t("Папка копий"), "folder", None, self._open_folder))
        head.addWidget(button(t("Создать копию"), "archive", "primary", self._create))
        self.lay.addLayout(head)
        self.list_lay = QVBoxLayout()
        self.list_lay.setSpacing(8)
        self.lay.addLayout(self.list_lay)
        self.lay.addStretch(1)
        ctx.bridge.operation_event.connect(lambda e, op: e == "finished" and op.kind == "backup" and self.profile
                                           and self.load(self.profile))

    def load(self, profile: Profile) -> None:
        self.profile = profile
        clear_layout(self.list_lay)
        backups = self.services.transfer.list_backups(profile)
        if not backups:
            self.list_lay.addWidget(EmptyState("archive", t("Копий пока нет"),
                                               t("Создайте копию перед крупными изменениями — например, обновлением "
                                                 "модов.")))
            return
        for b in backups:
            row = Card(padding=(16, 12, 12, 12), spacing=12, horizontal=True)
            texts = QVBoxLayout()
            texts.setSpacing(2)
            texts.addWidget(label(format_date(b.created, True), "h3"))
            texts.addWidget(label(f"{human_size(b.size)}" + (f" · {b.note}" if b.note else ""), "muted"))
            row.lay.addLayout(texts, 1)
            row.lay.addWidget(button(t("Восстановить"), "rotate-ccw", None, lambda path=b.path: self._restore(path)))
            row.lay.addWidget(button(t("Удалить"), "trash", "danger", lambda path=b.path: self._delete(path)))
            self.list_lay.addWidget(row)

    def _create(self) -> None:
        if self.profile is None:
            return
        profile = self.profile
        self.ctx.run(t("Резервная копия «{name}»", name=profile.name),
                     lambda c: self.services.transfer.backup(profile, c, note=t("Создана вручную")), kind="backup",
                     success=t("Резервная копия создана"))

    def _restore(self, path: Path) -> None:
        if self.profile is None:
            return
        if self.services.running_game(self.profile.id):
            self.ctx.toast(t("Сначала закройте игру"), kind="warning")
            return
        if not confirm(self.window(), t("Восстановить копию?"), t(
                "Текущее содержимое сборки будет заменено копией. Перед этим лаунчер автоматически сохранит ещё одну "
                "копию текущего состояния."), t("Восстановить"), danger=True):
            return
        profile = self.profile
        self.ctx.run(t("Восстановление «{name}»", name=profile.name),
                     lambda c: self.services.transfer.restore_backup(profile, path, c), kind="backup",
                     success=t("Сборка восстановлена из копии"))

    def _delete(self, path: Path) -> None:
        if self.profile is None:
            return
        if confirm(self.window(), t("Удалить копию?"), t("Файл резервной копии будет удалён безвозвратно."),
                   t("Удалить"), danger=True):
            self.services.transfer.delete_backup(self.profile, path)
            self.load(self.profile)

    def _open_folder(self) -> None:
        if self.profile is not None:
            folder = self.services.transfer.backup_dir(self.profile)
            folder.mkdir(parents=True, exist_ok=True)
            open_path(folder)
