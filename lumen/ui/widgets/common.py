"""Базовые виджеты интерфейса: карточки, кнопки, переключатели, индикаторы, раскладки, анимации."""
from __future__ import annotations

import weakref
from typing import Any, Callable, Iterable

import shiboken6
from PySide6.QtCore import (QEasingCurve, QParallelAnimationGroup, QPoint, QPointF, QPropertyAnimation, QRect,
                            QRectF, QSize, Qt, QTimer, Property, Signal)
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QLayout, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
                               QToolButton, QVBoxLayout, QWidget, QWidgetItem)

from ..icons import icon, pixmap
from ..images import images, letter_avatar, rounded
from ..theme import app_font, palette, theme

# --------------------------------------------------------------------------- иконки под тему

_themed: list[tuple[weakref.ref, str, str, int]] = []


def _role_color(role: str) -> str:
    p = palette()
    return {"text": p.text, "muted": p.muted, "faint": p.faint, "on_accent": p.on_accent, "accent": p.accent,
            "danger": p.danger, "warning": p.warning, "success": p.success}.get(role, p.muted)


def themed_icon(widget: QAbstractButton, name: str, role: str = "text", size: int = 16) -> None:
    """Установить иконку кнопке и перекрашивать её при смене темы."""
    widget.setIcon(icon(name, _role_color(role), size))
    widget.setIconSize(QSize(size, size))
    for i, (ref, _n, _r, _s) in enumerate(_themed):
        if ref() is widget:
            _themed[i] = (ref, name, role, size)
            return
    _themed.append((weakref.ref(widget), name, role, size))


def refresh_themed_icons() -> None:
    alive = []
    for ref, name, role, size in _themed:
        widget = ref()
        if widget is None or not shiboken6.isValid(widget):
            continue
        widget.setIcon(icon(name, _role_color(role), size))
        alive.append((ref, name, role, size))
    _themed[:] = alive


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def set_role(widget: QWidget, role: str | None) -> QWidget:
    widget.setProperty("role", role)
    repolish(widget)
    return widget


def label(text: str = "", role: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    lbl = QLabel(text)
    if role:
        lbl.setProperty("role", role)
    lbl.setWordWrap(wrap)
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


def badge(text: str, kind: str = "badge") -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("role", kind)
    lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return lbl


def separator() -> QFrame:
    line = QFrame()
    line.setProperty("role", "separator")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


def button(text: str = "", icon_name: str | None = None, variant: str | None = None,
           on_click: Callable[[], Any] | None = None, tooltip: str | None = None) -> QPushButton:
    btn = QPushButton((" " + text) if (icon_name and text) else text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if variant:
        btn.setProperty("variant", variant)
    if icon_name:
        role = {"primary": "on_accent", "ghost": "muted", "danger": "danger"}.get(variant or "", "text")
        themed_icon(btn, icon_name, role)
    if on_click:
        btn.clicked.connect(lambda _=False: on_click())
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def icon_button(icon_name: str, tooltip: str = "", on_click: Callable[[], Any] | None = None,
                role: str = "muted", size: int = 16, variant: str = "ghost") -> QToolButton:
    btn = QToolButton()
    btn.setProperty("variant", variant)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setToolTip(tooltip)
    btn.setAutoRaise(True)
    themed_icon(btn, icon_name, role, size)
    btn.setFixedSize(size + 16, size + 16)
    if on_click:
        btn.clicked.connect(lambda _=False: on_click())
    return btn


def hbox(*widgets: QWidget | QLayout | int | None, spacing: int = 8, margins: tuple = (0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        _add(lay, w)
    return lay


def vbox(*widgets: QWidget | QLayout | int | None, spacing: int = 8, margins: tuple = (0, 0, 0, 0)) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        _add(lay, w)
    return lay


def _add(lay: QHBoxLayout | QVBoxLayout, w: Any) -> None:
    if w is None:
        lay.addStretch(1)
    elif isinstance(w, int):
        lay.addSpacing(w)
    elif isinstance(w, QLayout):
        lay.addLayout(w)
    else:
        lay.addWidget(w)


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


# --------------------------------------------------------------------------- карточки

class Card(QFrame):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None, *, hoverable: bool = False, flat: bool = False,
                 padding: int | tuple = 18, spacing: int = 10, horizontal: bool = False) -> None:
        super().__init__(parent)
        self.setProperty("card", "flat" if flat else "true")
        self._hoverable = hoverable
        if hoverable:
            self.setProperty("hoverable", "true")
            self.setAttribute(Qt.WidgetAttribute.WA_Hover)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lay: QHBoxLayout | QVBoxLayout = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        pad = (padding,) * 4 if isinstance(padding, int) else padding
        self.lay.setContentsMargins(*pad)
        self.lay.setSpacing(spacing)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._hoverable and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ScrollPage(QScrollArea):
    """Страница с вертикальной прокруткой и отступами."""

    def __init__(self, parent: QWidget | None = None, margins: tuple = (34, 28, 34, 34), spacing: int = 20) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("PageBody")
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(*margins)
        self.lay.setSpacing(spacing)
        self.setWidget(self.body)


def page_header(title: str, subtitle: str | None = None, actions: Iterable[QWidget] = ()) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    text = QVBoxLayout()
    text.setSpacing(2)
    text.addWidget(label(title, "title"))
    if subtitle:
        sub = label(subtitle, "muted")
        sub.setObjectName("subtitle")
        text.addWidget(sub)
    lay.addLayout(text)
    lay.addStretch(1)
    for a in actions:
        lay.addWidget(a, 0, Qt.AlignmentFlag.AlignBottom)
    return w


class EmptyState(QWidget):
    def __init__(self, icon_name: str, title: str, text: str = "", action: QWidget | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 40, 20, 40)
        lay.setSpacing(8)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_name = icon_name
        self._icon.setPixmap(pixmap(icon_name, palette().faint, 44, 1.6))
        lay.addWidget(self._icon)
        t1 = label(title, "h2")
        t1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t1)
        if text:
            t2 = label(text, "muted", wrap=True)
            t2.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t2.setMaximumWidth(460)
            lay.addWidget(t2, 0, Qt.AlignmentFlag.AlignHCenter)
        if action is not None:
            lay.addSpacing(8)
            lay.addWidget(action, 0, Qt.AlignmentFlag.AlignHCenter)


class Avatar(QLabel):
    """Скруглённая картинка по URL с буквенной заглушкой."""

    def __init__(self, size: int = 48, radius: float = 12, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self._radius = radius
        self.setFixedSize(size, size)
        self._url: str | None = None

    def set_image(self, url: str | None, fallback_text: str) -> None:
        dpr = self.devicePixelRatioF()
        self._url = url
        self.setPixmap(letter_avatar(fallback_text, self._size, self._radius, dpr))
        if url:
            images().request(url, lambda pm, u=url: self._apply(u, pm), owner=self)

    def set_pixmap(self, pm: QPixmap) -> None:
        self.setPixmap(rounded(pm, self._size, self._size, self._radius, self.devicePixelRatioF()))

    def _apply(self, url: str, pm: QPixmap) -> None:
        if url == self._url and not pm.isNull():
            self.set_pixmap(pm)


class ElidedLabel(QLabel):
    def __init__(self, text: str = "", role: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = text
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full if len(self._full) > 40 else "")
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        metrics = self.fontMetrics()
        super().setText(metrics.elidedText(self._full, Qt.TextElideMode.ElideRight, max(10, self.width())))


# --------------------------------------------------------------------------- ввод

class SearchField(QLineEdit):
    def __init__(self, placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self._action = self.addAction(icon("search", palette().faint, 16), QLineEdit.ActionPosition.LeadingPosition)
        theme().changed.connect(self._refresh)
        self.setMinimumHeight(36)

    def _refresh(self) -> None:
        if shiboken6.isValid(self):
            self._action.setIcon(icon("search", palette().faint, 16))


class Segmented(QFrame):
    """Сегментированный переключатель (вкладки-«таблетки»)."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], current: str | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, text in options:
            btn = QPushButton(text)
            btn.setProperty("variant", "seg")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
            self._group.addButton(btn)
            self._buttons[key] = btn
            lay.addWidget(btn)
        self.set_current(current or (options[0][0] if options else ""))

    def set_current(self, key: str) -> None:
        btn = self._buttons.get(key)
        if btn is not None:
            btn.setChecked(True)

    def current(self) -> str:
        for key, btn in self._buttons.items():
            if btn.isChecked():
                return key
        return ""

    def set_enabled(self, key: str, enabled: bool, tooltip: str = "") -> None:
        btn = self._buttons.get(key)
        if btn is not None:
            btn.setEnabled(enabled)
            btn.setToolTip(tooltip)


class ToggleSwitch(QAbstractButton):
    """Анимированный переключатель."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(40, 22)
        self._offset = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = value
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        if not theme().animations or not self.isVisible():
            self._set_offset(1.0 if checked else 0.0)
            return
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(40, 22)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        off = QColor(p.border_strong)
        on = QColor(p.accent)
        t = self._offset
        track = QColor(int(off.red() + (on.red() - off.red()) * t), int(off.green() + (on.green() - off.green()) * t),
                       int(off.blue() + (on.blue() - off.blue()) * t))
        if not self.isEnabled():
            track.setAlpha(110)
        rect = QRectF(0, 0, self.width(), self.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        d = rect.height() - 6
        x = 3 + t * (rect.width() - d - 6)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QRectF(x, 3, d, d))


# --------------------------------------------------------------------------- индикаторы

class Spinner(QWidget):
    def __init__(self, size: int = 20, parent: QWidget | None = None, width: float = 2.4) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._width = width
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event) -> None:  # noqa: N802
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        self._angle = (self._angle + 7) % 360
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(palette().accent), self._width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        m = self._width
        rect = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        painter.drawArc(rect, -self._angle * 16, 270 * 16)


class Skeleton(QWidget):
    """Плейсхолдер с «мерцанием», пока данные загружаются."""

    def __init__(self, height: int = 16, radius: float = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self._radius = radius
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event) -> None:  # noqa: N802
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.025) % 1.6
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        base = QColor(p.surface_alt)
        shine = QColor(p.border_strong)
        grad = QLinearGradient(QPointF(rect.width() * (self._phase - 0.6), 0),
                               QPointF(rect.width() * (self._phase), 0))
        grad.setColorAt(0, base)
        grad.setColorAt(0.5, shine)
        grad.setColorAt(1, base)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        painter.fillPath(path, grad)


# --------------------------------------------------------------------------- раскладки

class FlowLayout(QLayout):
    """Раскладка «плиткой» с переносом строк (карточки сборок, новости, категории)."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 14) -> None:
        super().__init__(parent)
        self._items: list[QWidgetItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        x, y = rect.x() + m.left(), rect.y() + m.top()
        right = rect.right() - m.right()
        line_height = 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > right + 1 and line_height > 0:
                x = rect.x() + m.left()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if not test:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()


class FadeStack(QStackedWidget):
    """Стек страниц с плавной сменой: старая страница растворяется, новая выезжает снизу."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._group: QParallelAnimationGroup | None = None
        self._overlay: QLabel | None = None

    def fade_to(self, widget: QWidget) -> None:
        index = self.indexOf(widget)
        if index < 0 or index == self.currentIndex():
            return
        if not theme().animations or not self.isVisible() or self.currentWidget() is None:
            self.setCurrentIndex(index)
            return
        self._finish()
        snapshot = self.currentWidget().grab()
        overlay = QLabel(self)
        overlay.setPixmap(snapshot)
        overlay.setGeometry(self.rect())
        overlay.show()
        overlay.raise_()
        self._overlay = overlay
        self.setCurrentIndex(index)
        overlay.raise_()
        effect = QGraphicsOpacityEffect(overlay)
        overlay.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b"opacity", self)
        fade.setDuration(180)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.setEasingCurve(QEasingCurve.Type.OutQuad)
        slide = QPropertyAnimation(widget, b"pos", self)
        slide.setDuration(260)
        slide.setStartValue(QPoint(0, 18))
        slide.setEndValue(QPoint(0, 0))
        slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        group = QParallelAnimationGroup(self)
        group.addAnimation(fade)
        group.addAnimation(slide)
        group.finished.connect(self._finish)
        self._group = group
        group.start()

    def _finish(self) -> None:
        if self._group is not None:
            self._group.stop()
            self._group = None
        if self._overlay is not None:
            self._overlay.deleteLater()
            self._overlay = None
        current = self.currentWidget()
        if current is not None:
            current.move(0, 0)


def fade_in(widget: QWidget, duration: int = 220) -> None:
    """Плавное появление виджета (эффект снимается после анимации)."""
    if not theme().animations:
        return
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def done() -> None:
        if shiboken6.isValid(widget):
            widget.setGraphicsEffect(None)

    anim.finished.connect(done)
    anim.start()


def bold_font(size: float = 10.5) -> QFont:
    return app_font(size, QFont.Weight.DemiBold)
