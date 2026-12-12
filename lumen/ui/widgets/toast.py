"""Всплывающие уведомления в правом нижнем углу окна."""
from __future__ import annotations

from typing import Callable

import shiboken6
from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..icons import pixmap
from ..theme import palette, theme

_KIND_ICON = {"info": ("info", "info"), "success": ("check-circle", "success"), "error": ("x-circle", "danger"),
              "warning": ("alert", "warning")}


class Toast(QFrame):
    def __init__(self, host: QWidget, title: str, text: str, kind: str,
                 action: tuple[str, Callable[[], None]] | None, on_close: Callable[["Toast"], None]) -> None:
        super().__init__(host)
        self.setProperty("card", "true")
        self.setFixedWidth(360)
        self._on_close = on_close
        p = palette()
        icon_name, color_attr = _KIND_ICON.get(kind, _KIND_ICON["info"])
        color = getattr(p, color_attr)
        self.setStyleSheet(f"QFrame[card='true'] {{ border-left: 3px solid {color}; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 10, 12)
        lay.setSpacing(12)
        ic = QLabel()
        ic.setPixmap(pixmap(icon_name, color, 20))
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        t1 = QLabel(title)
        t1.setProperty("role", "h3")
        t1.setWordWrap(True)
        texts.addWidget(t1)
        if text:
            t2 = QLabel(text)
            t2.setProperty("role", "muted")
            t2.setWordWrap(True)
            texts.addWidget(t2)
        if action is not None:
            btn = QPushButton(action[0])
            btn.setProperty("variant", "ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda: (action[1](), self.close_toast()))
            row = QHBoxLayout()
            row.addWidget(btn)
            row.addStretch(1)
            texts.addLayout(row)
        lay.addLayout(texts, 1)
        close = QPushButton("✕")
        close.setProperty("variant", "ghost")
        close.setFixedSize(26, 26)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.close_toast)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self._closing = False

    def close_toast(self) -> None:
        if self._closing or not shiboken6.isValid(self):
            return
        self._closing = True
        if not theme().animations:
            self._finish()
            return
        anim = QPropertyAnimation(self._effect, b"opacity", self)
        anim.setDuration(200)
        anim.setStartValue(self._effect.opacity())
        anim.setEndValue(0.0)
        anim.finished.connect(self._finish)
        anim.start()

    def _finish(self) -> None:
        self._on_close(self)
        self.deleteLater()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self.close_toast()
        super().mouseReleaseEvent(event)


class ToastManager(QObject):
    MARGIN = 18
    GAP = 10

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self.host = host
        self.toasts: list[Toast] = []
        host.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.host and event.type() == QEvent.Type.Resize:
            self._layout(animate=False)
        return False

    def show(self, title: str, text: str = "", kind: str = "info", timeout: int = 5000,
             action: tuple[str, Callable[[], None]] | None = None) -> None:
        toast = Toast(self.host, title, text, kind, action, self._remove)
        toast.adjustSize()
        self.toasts.append(toast)
        while len(self.toasts) > 4:
            self.toasts[0].close_toast()
            self.toasts.pop(0)
        x = self.host.width() - toast.width() - self.MARGIN
        y = self.host.height() - toast.height() - self.MARGIN
        toast.move(x + (40 if theme().animations else 0), y)
        toast.show()
        toast.raise_()
        self._layout(animate=True)
        if timeout > 0:
            QTimer.singleShot(timeout, toast.close_toast)

    def _remove(self, toast: Toast) -> None:
        if toast in self.toasts:
            self.toasts.remove(toast)
        self._layout(animate=True)

    def _layout(self, animate: bool) -> None:
        y = self.host.height() - self.MARGIN
        for toast in reversed(self.toasts):
            if not shiboken6.isValid(toast):
                continue
            toast.adjustSize()
            y -= toast.height()
            target = QPoint(self.host.width() - toast.width() - self.MARGIN, y)
            if animate and theme().animations:
                anim = QPropertyAnimation(toast, b"pos", toast)
                anim.setDuration(240)
                anim.setEndValue(target)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                anim.start()
            else:
                toast.move(target)
            y -= self.GAP
