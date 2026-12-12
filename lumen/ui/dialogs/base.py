"""Базовые диалоги в стиле лаунчера: подтверждение, сообщение об ошибке с подробностями, ввод текста."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
                               QWidget)

from ...core.errors import LauncherError
from ...i18n import t
from ..icons import pixmap
from ..theme import mono_font, palette
from ..widgets.common import button, label


class Dialog(QDialog):
    """Диалог с заголовком, подзаголовком, телом и рядом кнопок."""

    def __init__(self, parent: QWidget | None, title: str, subtitle: str = "", width: int = 520) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(width)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(24, 22, 24, 20)
        self.root.setSpacing(14)
        head = QVBoxLayout()
        head.setSpacing(3)
        self.title_label = label(title, "h1")
        self.title_label.setWordWrap(True)
        head.addWidget(self.title_label)
        self.subtitle_label = label(subtitle, "muted", wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        head.addWidget(self.subtitle_label)
        self.root.addLayout(head)
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        self.root.addLayout(self.body, 1)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(8)
        self.buttons.addStretch(1)
        self.root.addLayout(self.buttons)

    def add_button(self, text: str, variant: str | None = None, on_click=None, icon_name: str | None = None,
                   default: bool = False) -> QPushButton:
        btn = button(text, icon_name, variant, on_click)
        if default:
            btn.setDefault(True)
        self.buttons.addWidget(btn)
        return btn


class MessageDialog(Dialog):
    def __init__(self, parent: QWidget | None, title: str, text: str, kind: str = "info",
                 details: str | None = None, buttons: list[tuple[str, str | None, int]] | None = None) -> None:
        super().__init__(parent, title, width=480)
        p = palette()
        icon_name, color = {"info": ("info", p.info), "error": ("x-circle", p.danger),
                            "warning": ("alert", p.warning), "question": ("info", p.accent),
                            "success": ("check-circle", p.success)}.get(kind, ("info", p.info))
        row = QHBoxLayout()
        row.setSpacing(14)
        ic = QLabel()
        ic.setPixmap(pixmap(icon_name, color, 28))
        row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        msg = label(text, None, wrap=True, selectable=True)
        msg.setMinimumWidth(340)
        row.addWidget(msg, 1)
        self.body.addLayout(row)
        if details:
            self._details = QPlainTextEdit(details)
            self._details.setReadOnly(True)
            self._details.setFont(mono_font(8.5))
            self._details.setMinimumHeight(160)
            self._details.hide()
            toggle = button(t("Подробности"), "chevron-down", "ghost")
            toggle.clicked.connect(lambda: (self._details.setVisible(not self._details.isVisible()),
                                            self.adjustSize()))
            self.buttons.insertWidget(0, toggle)
            self.body.addWidget(self._details)
        for text_, variant, code in buttons or [(t("Понятно"), "primary", 1)]:
            self.add_button(text_, variant, lambda c=code: self.done(c), default=variant == "primary")


def confirm(parent: QWidget | None, title: str, text: str, ok_text: str | None = None, danger: bool = False,
            cancel_text: str | None = None) -> bool:
    dlg = MessageDialog(parent, title, text, "warning" if danger else "question", buttons=[
        (cancel_text or t("Отмена"), None, 0), (ok_text or t("Да"), "primary" if not danger else "danger", 1)])
    return dlg.exec() == 1


def show_error(parent: QWidget | None, title: str, error: BaseException | str, details: str | None = None) -> None:
    if isinstance(error, LauncherError):
        details = details or error.details
    MessageDialog(parent, title, str(error), "error", details=details).exec()


def show_info(parent: QWidget | None, title: str, text: str, kind: str = "info") -> None:
    MessageDialog(parent, title, text, kind).exec()


def ask_text(parent: QWidget | None, title: str, prompt: str, default: str = "", ok_text: str | None = None) -> str | None:
    dlg = Dialog(parent, title, prompt, width=440)
    edit = QLineEdit(default)
    edit.selectAll()
    dlg.body.addWidget(edit)
    dlg.add_button(t("Отмена"), None, dlg.reject)
    ok = dlg.add_button(ok_text or t("Сохранить"), "primary", dlg.accept, default=True)
    edit.textChanged.connect(lambda s: ok.setEnabled(bool(s.strip())))
    edit.returnPressed.connect(lambda: ok.isEnabled() and dlg.accept())
    if dlg.exec() == QDialog.DialogCode.Accepted:
        return edit.text().strip()
    return None
