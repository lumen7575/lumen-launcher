"""Запуск на Qt 5 (PySide2) — сборка для Windows 7, где Qt 6 не работает.

Весь код лаунчера пишет `from PySide6.QtWidgets import …`. Если PySide6 нет, а PySide2 есть, install() регистрирует
модули PySide2 под именами PySide6 и выравнивает небольшие различия API (перенесённые классы, exec, статические
методы). В обычной сборке PySide6 установлен — и install() ничего не делает.
"""
from __future__ import annotations

import importlib.util
import os
import sys

ACTIVE = False  # True — работаем на PySide2 (Qt 5)


def install() -> bool:
    global ACTIVE
    if ACTIVE or "PySide6" in sys.modules:
        return ACTIVE
    if importlib.util.find_spec("PySide6") is not None or importlib.util.find_spec("PySide2") is None:
        return False
    import PySide2
    import shiboken2
    from PySide2 import QtCore, QtGui, QtNetwork, QtSvg, QtWidgets

    _patch(QtCore, QtGui, QtWidgets)
    sys.modules["PySide6"] = PySide2
    sys.modules["shiboken6"] = shiboken2
    for name, module in (("QtCore", QtCore), ("QtGui", QtGui), ("QtWidgets", QtWidgets),
                         ("QtNetwork", QtNetwork), ("QtSvg", QtSvg)):
        sys.modules[f"PySide6.{name}"] = module
        setattr(PySide2, name, module)
    # Qt 6 масштабирует интерфейс под DPI сам; в Qt 5 это включается до создания приложения
    QtCore.QCoreApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
    QtCore.QCoreApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    ACTIVE = True
    return True


def _patch(QtCore, QtGui, QtWidgets) -> None:  # noqa: N803 — имена модулей Qt
    # в Qt 6 эти классы переехали из QtWidgets в QtGui
    for name in ("QAction", "QActionGroup", "QShortcut", "QUndoCommand", "QUndoStack", "QFileSystemModel"):
        if not hasattr(QtGui, name) and hasattr(QtWidgets, name):
            setattr(QtGui, name, getattr(QtWidgets, name))
    # exec() вместо exec_()
    for cls in (QtCore.QCoreApplication, QtCore.QEventLoop, QtCore.QThread, QtWidgets.QDialog, QtWidgets.QMenu,
                QtGui.QDrag):
        if not hasattr(cls, "exec") and hasattr(cls, "exec_"):
            cls.exec = cls.exec_
    # в Qt 6 методы QFontDatabase статические
    db = QtGui.QFontDatabase
    for name in ("families", "addApplicationFont", "applicationFontFamilies", "systemFont", "hasFamily"):
        original = getattr(db, name, None)
        if original is None:
            continue
        if name == "hasFamily":
            setattr(db, name, staticmethod(lambda family: family in QtGui.QFontDatabase().families()))
        elif name in ("families",):
            setattr(db, name, staticmethod(lambda *a, _o=original: _o(QtGui.QFontDatabase(), *a)))
