"""Менеджер загрузок и задач: прогресс, скорость, оставшееся время, пауза, отмена, повтор, очередь."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QSpinBox, QVBoxLayout, QWidget

from ...core.tasks import OpState, Operation
from ...core.utils import human_duration, human_size, human_speed
from ...i18n import t
from ..dialogs.base import show_error
from ..icons import pixmap
from ..theme import palette
from ..widgets.common import Card, EmptyState, ScrollPage, button, icon_button, label

_KIND_ICON = {"install": "download", "launch": "play", "mods": "package", "modpack": "box", "java": "coffee",
              "import": "upload", "export": "upload", "backup": "archive", "verify": "shield", "update": "update"}


class OperationRow(Card):
    def __init__(self, ctx, op: Operation) -> None:
        super().__init__(padding=(16, 14, 12, 14), spacing=14, horizontal=True)
        self.ctx = ctx
        self.op = op
        self.icon = QLabel()
        self.icon.setFixedSize(36, 36)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon.setStyleSheet(f"background: {palette().surface_alt}; border-radius: 10px;")
        self.icon.setPixmap(pixmap(_KIND_ICON.get(op.kind, "activity"), palette().accent, 18))
        self.lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(6)
        top = QHBoxLayout()
        self.title = label(op.title, "h3")
        top.addWidget(self.title, 1)
        self.state_label = label("", "badge")
        top.addWidget(self.state_label)
        body.addLayout(top)
        self.status = label("", "muted", wrap=True)
        body.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        body.addWidget(self.bar)
        self.details = label("", "faint")
        body.addWidget(self.details)
        self.lay.addLayout(body, 1)
        btns = QHBoxLayout()
        btns.setSpacing(2)
        self.pause_btn = icon_button("pause", t("Пауза"), self._pause)
        self.resume_btn = icon_button("play", t("Продолжить"), self._resume, role="accent")
        self.retry_btn = icon_button("refresh", t("Повторить"), self._retry, role="accent")
        self.error_btn = icon_button("info", t("Подробности ошибки"), self._show_error, role="danger")
        self.cancel_btn = icon_button("x", t("Отменить"), self._cancel)
        self.remove_btn = icon_button("trash", t("Убрать из списка"), self._remove)
        for b in (self.pause_btn, self.resume_btn, self.retry_btn, self.error_btn, self.cancel_btn, self.remove_btn):
            btns.addWidget(b)
        self.lay.addLayout(btns)
        self.update_view()

    def update_view(self) -> None:
        op = self.op
        stats = op.stats()
        states = {OpState.QUEUED: (t("В очереди"), "badge"), OpState.RUNNING: (t("Выполняется"), "badge-accent"),
                  OpState.PAUSED: (t("Пауза"), "badge-warning"), OpState.COMPLETED: (t("Готово"), "badge"),
                  OpState.FAILED: (t("Ошибка"), "badge-danger"), OpState.CANCELLED: (t("Отменено"), "badge")}
        text, role = states[op.state]
        if self.state_label.text() != text:
            self.state_label.setText(text)
            self.state_label.setProperty("role", role)
            self.state_label.style().unpolish(self.state_label)
            self.state_label.style().polish(self.state_label)
        self.status.setText(op.error if op.state == OpState.FAILED and op.error else op.status)
        progress = stats["progress"] if op.batch is not None else op.progress
        if op.state == OpState.COMPLETED:
            progress = 1.0
        if op.state in (OpState.RUNNING, OpState.PAUSED) and progress is None:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int((progress or 0) * 1000))
        self.bar.setVisible(not op.is_finished or op.state == OpState.COMPLETED)
        parts = []
        if op.batch is not None:
            if progress is not None:
                parts.append(f"{int(progress * 100)}%")
            if stats["total_bytes"]:
                parts.append(f"{human_size(stats['done_bytes'])} / {human_size(stats['total_bytes'])}")
            if stats["speed"]:
                parts.append(human_speed(stats["speed"]))
            if stats["eta"] is not None and op.state == OpState.RUNNING:
                parts.append(t("осталось {time}", time=human_duration(stats["eta"])))
            parts.append(t("файлы {done}/{total}", done=stats["files_done"], total=stats["files_total"]))
        elif op.is_finished and op.finished and op.started:
            parts.append(t("за {time}", time=human_duration(op.finished - op.started)))
        self.details.setText(" · ".join(parts))
        self.pause_btn.setVisible(op.can_pause)
        self.resume_btn.setVisible(op.can_resume)
        self.cancel_btn.setVisible(not op.is_finished)
        self.retry_btn.setVisible(op.state in (OpState.FAILED, OpState.CANCELLED) and op.kind != "launch")
        self.error_btn.setVisible(op.state == OpState.FAILED)
        self.remove_btn.setVisible(op.is_finished)

    def _pause(self) -> None:
        self.ctx.services.tasks.pause(self.op)
        self.update_view()

    def _resume(self) -> None:
        self.ctx.services.tasks.resume(self.op)
        self.update_view()

    def _cancel(self) -> None:
        self.ctx.services.tasks.cancel(self.op)
        self.update_view()

    def _retry(self) -> None:
        self.ctx.services.tasks.retry(self.op)

    def _remove(self) -> None:
        self.ctx.services.tasks.remove(self.op)

    def _show_error(self) -> None:
        show_error(self.window(), self.op.title, self.op.error or "", self.op.error_details)


class DownloadsPage(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        head = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label(t("Загрузки и задачи"), "title"))
        self.summary = label("", "muted")
        texts.addWidget(self.summary)
        head.addLayout(texts, 1)
        head.addWidget(button(t("Очистить завершённые"), "trash", None, self.services.tasks.clear_finished), 0,
                       Qt.AlignmentFlag.AlignBottom)
        self.lay.addLayout(head)

        quick = Card(padding=(18, 12, 18, 12), spacing=16, horizontal=True)
        quick.lay.addWidget(label(t("Параллельных загрузок"), "muted"))
        self.threads = QSpinBox()
        self.threads.setRange(1, 32)
        self.threads.setValue(int(self.services.settings.get("download_threads")))
        self.threads.valueChanged.connect(lambda v: self.services.settings.set("download_threads", v))
        quick.lay.addWidget(self.threads)
        quick.lay.addSpacing(12)
        quick.lay.addWidget(label(t("Ограничение скорости, КБ/с (0 — без ограничения)"), "muted"))
        self.limit = QSpinBox()
        self.limit.setRange(0, 1_000_000)
        self.limit.setSingleStep(256)
        self.limit.setValue(int(self.services.settings.get("download_speed_limit_kb")))
        self.limit.valueChanged.connect(lambda v: self.services.settings.set("download_speed_limit_kb", v))
        quick.lay.addWidget(self.limit)
        quick.lay.addStretch(1)
        self.lay.addWidget(quick)

        self.list_wrap = QWidget()
        self.list_lay = QVBoxLayout(self.list_wrap)
        self.list_lay.setContentsMargins(0, 0, 0, 0)
        self.list_lay.setSpacing(10)
        self.lay.addWidget(self.list_wrap)
        self.empty = EmptyState("download", t("Нет загрузок"), t("Здесь появятся установки версий, модов, Java и "
                                                                "другие фоновые задачи."))
        self.lay.addWidget(self.empty)
        self.lay.addStretch(1)
        self.rows: dict[int, OperationRow] = {}
        ctx.bridge.operation_event.connect(self._on_event)
        self._timer = QTimer(self)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._sync()

    def _on_event(self, event: str, op: Operation) -> None:
        if op.silent:
            return
        if event == "added" and op.id not in self.rows:
            self._add(op)
        elif event == "removed":
            row = self.rows.pop(op.id, None)
            if row is not None:
                row.setParent(None)
                row.deleteLater()
        elif op.id in self.rows:
            self.rows[op.id].update_view()
        self._update_summary()

    def _add(self, op: Operation) -> None:
        row = OperationRow(self.ctx, op)
        self.rows[op.id] = row
        self.list_lay.insertWidget(0, row)

    def _sync(self) -> None:
        for op in self.services.tasks.operations:
            if not op.silent and op.id not in self.rows:
                self._add(op)
        self._update_summary()

    def _tick(self) -> None:
        if not self.isVisible():
            return
        for row in self.rows.values():
            if not row.op.is_finished or row.state_label.text() == t("Выполняется"):
                row.update_view()
        self._update_summary()

    def _update_summary(self) -> None:
        ops = [op for op in self.services.tasks.operations if not op.silent]
        active = [op for op in ops if not op.is_finished]
        speed = self.services.downloads.active_speed()
        parts = [t("Активных: {n}", n=len(active)), t("всего: {n}", n=len(ops))]
        if speed:
            parts.append(t("скорость {s}", s=human_speed(speed)))
        self.summary.setText(" · ".join(parts))
        self.empty.setVisible(not self.rows)
