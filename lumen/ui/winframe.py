"""Оформление рамки окна Windows 10/11: тёмный заголовок и цвет заголовка под тему (DWM)."""
from __future__ import annotations

import ctypes
import logging
import os

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from .theme import Palette

log = logging.getLogger(__name__)

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36


def _colorref(hex_color: str) -> int:
    c = QColor(hex_color)
    return c.red() | (c.green() << 8) | (c.blue() << 16)


def style_window(widget: QWidget, palette: Palette) -> None:
    if os.name != "nt":
        return
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi

        def set_attr(attr: int, value: int) -> None:
            v = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

        set_attr(DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if palette.dark else 0)
        set_attr(DWMWA_WINDOW_CORNER_PREFERENCE, 2)  # скруглённые углы (Windows 11)
        set_attr(DWMWA_CAPTION_COLOR, _colorref(palette.sidebar))
        set_attr(DWMWA_TEXT_COLOR, _colorref(palette.text))
        set_attr(DWMWA_BORDER_COLOR, _colorref(palette.border))
    except Exception as exc:  # старые версии Windows просто игнорируют атрибуты
        log.debug("DWM недоступен: %s", exc)
