"""Колесо мыши над полями настроек прокручивает страницу и не меняет значения."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import (QApplication, QComboBox, QScrollArea, QSlider, QSpinBox, QVBoxLayout,  # noqa: E402
                               QWidget)

from lumen.ui.wheel_guard import WheelGuard  # noqa: E402


@pytest.fixture()
def app():
    app = QApplication.instance() or QApplication([])
    guard = WheelGuard(app)
    app.installEventFilter(guard)
    yield app
    app.removeEventFilter(guard)


def wheel(widget, dy=-120):
    event = QWheelEvent(QPointF(5, 5), QPointF(widget.mapToGlobal(QPoint(5, 5))), QPoint(0, 0), QPoint(0, dy),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)


def test_wheel_scrolls_page_instead_of_changing_values(app):
    area = QScrollArea()
    area.setWidgetResizable(True)
    body = QWidget()
    lay = QVBoxLayout(body)
    combo = QComboBox()
    combo.addItems(["Русский", "English", "Deutsch"])
    spin = QSpinBox()
    spin.setRange(0, 100)
    spin.setValue(50)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(50)
    for w in (combo, spin, slider):
        lay.addWidget(w)
    lay.addSpacing(3000)  # страница длиннее окна — есть что прокручивать
    area.setWidget(body)
    area.resize(400, 300)
    area.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    area.show()
    app.processEvents()
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0

    for w in (combo, spin, slider):
        before = bar.value()
        wheel(w)
        app.processEvents()
        assert bar.value() > before, f"{type(w).__name__}: страница не прокрутилась"
    assert combo.currentIndex() == 0
    assert spin.value() == 50
    assert slider.value() == 50
    # колесо не забирает фокус у страницы (в macOS у списков по умолчанию и так TabFocus)
    assert combo.focusPolicy() != Qt.FocusPolicy.WheelFocus
    assert spin.focusPolicy() != Qt.FocusPolicy.WheelFocus

    # сама полоса прокрутки колесом работает как раньше
    before = bar.value()
    wheel(bar)
    app.processEvents()
    assert bar.value() > before
    area.close()


def test_wheel_outside_scroll_area_changes_nothing(app):
    combo = QComboBox()
    combo.addItems(["a", "b", "c"])
    combo.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    combo.show()
    app.processEvents()
    wheel(combo)
    app.processEvents()
    assert combo.currentIndex() == 0
    combo.close()
