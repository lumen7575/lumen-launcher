"""Боковая панель навигации с анимированным индикатором, мини-прогрессом загрузок и карточкой аккаунта."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout,
                               QWidget)

from ... import APP_NAME
from ...i18n import t
from ..icons import logo_pixmap
from ..images import images, letter_avatar, skin_face
from ..theme import palette, theme
from .common import Card, label, themed_icon


class NavButton(QPushButton):
    def __init__(self, key: str, icon_name: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__("  " + text, parent)
        self.key = key
        self.icon_name = icon_name
        self.setProperty("variant", "nav")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 10, 0)
        lay.addStretch(1)
        self._badge = QLabel()
        self._badge.setProperty("role", "badge-accent")
        self._badge.setFixedHeight(20)
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.hide()
        lay.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.toggled.connect(self._update_icon)
        self._update_icon(False)

    def _update_icon(self, checked: bool) -> None:
        themed_icon(self, self.icon_name, "text" if checked else "muted", 18)

    def set_badge(self, text: str) -> None:
        self._badge.setText(text)
        self._badge.setVisible(bool(text))


class Sidebar(QFrame):
    page_selected = Signal(str)
    account_clicked = Signal()

    def __init__(self, items: list[tuple[str, str, str]], bottom: list[tuple[str, str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(232)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 18, 14, 16)
        lay.setSpacing(4)

        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 0)
        brand.setSpacing(10)
        self._logo = QLabel()
        self._logo.setPixmap(logo_pixmap(30))
        brand.addWidget(self._logo)
        name = label(APP_NAME.split()[0], "logo")
        brand.addWidget(name)
        brand.addStretch(1)
        lay.addLayout(brand)
        lay.addSpacing(18)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: dict[str, NavButton] = {}
        self._indicator = QFrame(self)
        self._indicator.setFixedSize(3, 20)
        self._indicator.setStyleSheet(f"background: {palette().accent}; border-radius: 1px;")
        self._indicator.hide()
        self._anim = QPropertyAnimation(self._indicator, b"geometry", self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        for key, icon_name, text in items:
            lay.addWidget(self._make(key, icon_name, text))
        lay.addStretch(1)

        self.progress_box = Card(flat=True, padding=(12, 10, 12, 10), spacing=6)
        self.progress_label = label("", "faint")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_box.lay.addWidget(self.progress_label)
        self.progress_box.lay.addWidget(self.progress_bar)
        self.progress_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self.progress_box.mouseReleaseEvent = lambda _e: self.page_selected.emit("downloads")  # type: ignore[assignment]
        self.progress_box.hide()
        lay.addWidget(self.progress_box)
        lay.addSpacing(6)

        self.account_card = Card(hoverable=True, padding=(10, 9, 10, 9), spacing=10, horizontal=True)
        self.account_card.clicked.connect(self.account_clicked.emit)
        self._avatar = QLabel()
        self._avatar.setFixedSize(34, 34)
        self.account_card.lay.addWidget(self._avatar)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self._account_name = label(t("Нет аккаунта"), "h3")
        self._account_status = label(t("Войти"), "faint")
        texts.addWidget(self._account_name)
        texts.addWidget(self._account_status)
        self.account_card.lay.addLayout(texts, 1)
        lay.addWidget(self.account_card)
        lay.addSpacing(6)
        for key, icon_name, text in bottom:
            lay.addWidget(self._make(key, icon_name, text))
        theme().changed.connect(self._on_theme)
        self.set_account(None, "", None)

    def _make(self, key: str, icon_name: str, text: str) -> NavButton:
        btn = NavButton(key, icon_name, text, self)
        btn.clicked.connect(lambda _=False, k=key: self.page_selected.emit(k))
        btn.toggled.connect(lambda checked, b=btn: checked and self._move_indicator(b))
        self._group.addButton(btn)
        self.buttons[key] = btn
        return btn

    def _on_theme(self) -> None:
        self._logo.setPixmap(logo_pixmap(30))
        self._indicator.setStyleSheet(f"background: {palette().accent}; border-radius: 1px;")

    def _move_indicator(self, btn: QPushButton) -> None:
        QTimer.singleShot(0, lambda: self._place_indicator(btn))

    def _place_indicator(self, btn: QPushButton) -> None:
        geo = btn.geometry()
        target = QRect(geo.left() - 8, geo.center().y() - 10, 3, 20)
        if not self._indicator.isVisible() or not theme().animations:
            self._indicator.setGeometry(target)
            self._indicator.show()
            self._indicator.raise_()
            return
        self._anim.stop()
        self._anim.setStartValue(self._indicator.geometry())
        self._anim.setEndValue(target)
        self._anim.start()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        checked = self._group.checkedButton()
        if checked is not None:
            self._place_indicator(checked)

    def set_current(self, key: str) -> None:
        btn = self.buttons.get(key)
        if btn is not None:
            btn.setChecked(True)
        else:
            checked = self._group.checkedButton()
            if checked is not None:
                self._group.setExclusive(False)
                checked.setChecked(False)
                self._group.setExclusive(True)
            self._indicator.hide()

    def set_badge(self, key: str, text: str) -> None:
        btn = self.buttons.get(key)
        if btn is not None:
            btn.set_badge(text)

    def set_progress(self, text: str | None, value: float | None) -> None:
        if text is None:
            self.progress_box.hide()
            return
        self.progress_label.setText(text)
        if value is None:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(int(value * 1000))
        self.progress_box.show()

    def set_account(self, name: str | None, status: str, skin_url: str | None) -> None:
        dpr = self.devicePixelRatioF()
        self._account_name.setText(name or t("Нет аккаунта"))
        self._account_status.setText(status or (t("Нажмите, чтобы войти") if not name else ""))
        self._avatar.setPixmap(letter_avatar(name or "?", 34, 9, dpr))
        if skin_url:
            def apply(pm: QPixmap) -> None:
                face = skin_face(pm, 34, dpr)
                if not face.isNull():
                    self._avatar.setPixmap(face)
            images().request(skin_url, apply, owner=self)
