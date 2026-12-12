"""Большая кнопка «Играть» с плавным прогрессом, состояниями и мягким свечением."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Property
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QAbstractButton, QGraphicsDropShadowEffect, QWidget

from ...i18n import t
from ..icons import pixmap
from ..theme import app_font, palette, theme

IDLE, BUSY, RUNNING, DISABLED = "idle", "busy", "running", "disabled"


class PlayButton(QAbstractButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(240, 66)
        self._state = IDLE
        self._progress = 0.0
        self._target = 0.0
        self._indeterminate = False
        self._status = ""
        self._hover = 0.0
        self._stripe = 0.0
        self._title = t("ИГРАТЬ")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setOffset(0, 6)
        self._shadow.setBlurRadius(24)
        self._apply_shadow()
        self.setGraphicsEffect(self._shadow)
        self._hover_anim = QPropertyAnimation(self, b"hoverLevel", self)
        self._hover_anim.setDuration(180)
        self._progress_anim = QPropertyAnimation(self, b"progressValue", self)
        self._progress_anim.setDuration(350)
        self._progress_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        theme().changed.connect(self._apply_shadow)

    # ---- свойства анимации ----
    def _get_hover(self) -> float:
        return self._hover

    def _set_hover(self, v: float) -> None:
        self._hover = v
        self._apply_shadow()
        self.update()

    hoverLevel = Property(float, _get_hover, _set_hover)

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, v: float) -> None:
        self._progress = v
        self.update()

    progressValue = Property(float, _get_progress, _set_progress)

    def _apply_shadow(self) -> None:
        color = QColor(palette().accent)
        color.setAlpha(int(70 + 90 * self._hover) if self._state != DISABLED else 0)
        self._shadow.setColor(color)
        self._shadow.setBlurRadius(22 + 16 * self._hover)

    # ---- API ----
    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(270, 68)

    def set_idle(self, title: str | None = None, status: str = "") -> None:
        self._state = IDLE
        self._title = title or t("ИГРАТЬ")
        self._status = status
        self._timer.stop()
        self.setEnabled(True)
        self._apply_shadow()
        self.update()

    def set_disabled(self, title: str, status: str = "") -> None:
        self._state = DISABLED
        self._title = title
        self._status = status
        self._timer.stop()
        self.setEnabled(False)
        self._apply_shadow()
        self.update()

    def set_busy(self, status: str, progress: float | None) -> None:
        if self._state != BUSY:
            self._progress = 0.0
        self._state = BUSY
        self._status = status
        self.setEnabled(True)
        self._indeterminate = progress is None
        if progress is not None:
            target = max(0.0, min(1.0, progress))
            if abs(target - self._target) > 0.002:
                self._target = target
                if theme().animations:
                    self._progress_anim.stop()
                    self._progress_anim.setStartValue(self._progress)
                    self._progress_anim.setEndValue(target)
                    self._progress_anim.start()
                else:
                    self._progress = target
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def set_running(self, status: str = "") -> None:
        self._state = RUNNING
        self._status = status
        self._timer.stop()
        self.setEnabled(True)
        self.update()

    @property
    def state(self) -> str:
        return self._state

    # ---- события ----
    def enterEvent(self, event) -> None:  # noqa: N802
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, value: float) -> None:
        if not theme().animations:
            self._set_hover(value)
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(value)
        self._hover_anim.start()

    def _tick(self) -> None:
        self._stripe = (self._stripe + 0.012) % 1.0
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = 16.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        a1, a2 = QColor(p.accent), QColor(p.accent2)
        if self._hover > 0 and self._state in (IDLE, RUNNING):
            a1 = a1.lighter(100 + int(10 * self._hover))
            a2 = a2.lighter(100 + int(10 * self._hover))
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0, a1)
        grad.setColorAt(1, a2)

        text_color = QColor(p.on_accent)
        if self._state == DISABLED:
            painter.fillPath(path, QColor(p.surface_alt))
            text_color = QColor(p.faint)
        elif self._state == BUSY:
            painter.fillPath(path, QColor(p.surface_alt))
            painter.save()
            painter.setClipPath(path)
            if self._indeterminate:
                width = rect.width() * 0.35
                x = rect.left() - width + (rect.width() + width) * self._stripe
                painter.fillRect(QRectF(x, rect.top(), width, rect.height()), grad)
            else:
                painter.fillRect(QRectF(rect.left(), rect.top(), rect.width() * self._progress, rect.height()), grad)
            painter.restore()
            text_color = QColor(p.text)
        elif self._state == RUNNING:
            base = QColor(p.surface_alt)
            painter.fillPath(path, base)
            pen_color = QColor(p.accent)
            painter.setPen(pen_color)
            painter.drawPath(path)
            text_color = QColor(p.accent) if self._hover < 0.5 else QColor(p.danger)
        else:
            painter.fillPath(path, grad)

        # содержимое
        title = self._title
        icon_name = "play"
        if self._state == RUNNING:
            title = t("ОСТАНОВИТЬ") if self._hover >= 0.5 else t("ИГРА ЗАПУЩЕНА")
            icon_name = "stop" if self._hover >= 0.5 else "activity"
        elif self._state == BUSY:
            title = t("ОТМЕНИТЬ") if self._hover >= 0.5 else (
                f"{int(self._progress * 100)}%" if not self._indeterminate else t("ПОДГОТОВКА"))
            icon_name = "x" if self._hover >= 0.5 else "download"

        title_font = app_font(14.5, QFont.Weight.Bold, display=True)
        status_font = app_font(8.8, QFont.Weight.Medium)
        painter.setFont(title_font)
        fm = painter.fontMetrics()
        icon_size = 20
        gap = 10
        title_w = fm.horizontalAdvance(title)
        content_w = icon_size + gap + title_w
        has_status = bool(self._status)
        title_h = fm.height()
        total_h = title_h + (16 if has_status else 0)
        top = rect.center().y() - total_h / 2
        x = rect.center().x() - content_w / 2
        painter.drawPixmap(QPointF(x, top + (title_h - icon_size) / 2),
                           pixmap(icon_name, text_color.name(), icon_size, 2.4))
        painter.setPen(text_color)
        painter.drawText(QRectF(x + icon_size + gap, top, title_w + 4, title_h),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title)
        if has_status:
            painter.setFont(status_font)
            muted = QColor(text_color)
            muted.setAlpha(200)
            painter.setPen(muted)
            sfm = painter.fontMetrics()
            status = sfm.elidedText(self._status, Qt.TextElideMode.ElideRight, int(rect.width() - 28))
            painter.drawText(QRectF(rect.left() + 14, top + title_h - 1, rect.width() - 28, 18),
                             Qt.AlignmentFlag.AlignCenter, status)
