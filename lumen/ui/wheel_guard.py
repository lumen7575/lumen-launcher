"""Колесо мыши над списком, счётчиком или ползунком прокручивает страницу, а не меняет значение.

Иначе при прокрутке настроек курсор «наезжает» на поле, и колесо незаметно меняет язык, память,
разрешение и т.п. Значения меняются только явно: кликом, перетаскиванием, клавиатурой. Открытый
выпадающий список колесом прокручивается как обычно (это отдельное окно, не сам QComboBox).
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PySide6.QtWidgets import (QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox,
                               QScrollBar, QWidget)

_GUARDED = (QComboBox, QAbstractSpinBox, QAbstractSlider)


def _guarded(obj: QObject) -> bool:
    return isinstance(obj, _GUARDED) and not isinstance(obj, QScrollBar)


def _scroll_area(widget: QWidget) -> QAbstractScrollArea | None:
    """Ближайшая прокручиваемая по вертикали область вокруг виджета."""
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QAbstractScrollArea):
            bar = parent.verticalScrollBar()
            if bar.maximum() > bar.minimum():
                return parent
        parent = parent.parentWidget()
    return None


class WheelGuard(QObject):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 — имя из Qt
        etype = event.type()
        if etype == QEvent.Type.Wheel and _guarded(obj):
            area = _scroll_area(obj)
            if area is not None:
                QCoreApplication.sendEvent(area.viewport(), event)
            return True  # значение поля колесом не меняется
        if etype == QEvent.Type.Polish and _guarded(obj):
            # колесо не должно и забирать фокус у страницы
            if obj.focusPolicy() == Qt.FocusPolicy.WheelFocus:
                obj.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return False


def install_wheel_guard(app: QApplication) -> WheelGuard:
    guard = WheelGuard(app)
    app.installEventFilter(guard)
    return guard
