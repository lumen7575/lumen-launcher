"""Элементы, связанные со сборками: иконка сборки, карточка сборки, меню действий."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMenu, QVBoxLayout, QWidget

from ...core.utils import human_duration, relative_time
from ...i18n import t
from ...profiles.models import Profile
from ..icons import icon
from ..theme import palette
from .common import Avatar, ElidedLabel, badge, icon_button, label


def set_profile_icon(avatar: Avatar, profile: Profile, services) -> None:
    path = services.profiles.icon_path(profile)
    avatar.set_image(path.as_uri() if path else None, profile.name)


class HeroFrame(QFrame):
    """Карточка с мягким акцентным градиентом (главная страница, шапка сборки)."""

    def paintEvent(self, event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 18, 18)
        painter.fillPath(path, QColor(p.surface))
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        c1 = QColor(p.accent)
        c1.setAlpha(58 if p.dark else 40)
        c2 = QColor(p.accent2)
        c2.setAlpha(10)
        grad.setColorAt(0, c1)
        grad.setColorAt(0.55, c2)
        grad.setColorAt(1, QColor(0, 0, 0, 0))
        painter.fillPath(path, grad)
        # декоративные «кубики»
        painter.setClipPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        for i, (x, y, s, a) in enumerate(((0.80, -0.25, 0.55, 16), (0.92, 0.45, 0.35, 12), (0.68, 0.70, 0.22, 10))):
            color = QColor(p.accent if i % 2 == 0 else p.accent2)
            color.setAlpha(a)
            painter.setBrush(color)
            size = rect.height() * s * 2.2
            painter.save()
            painter.translate(rect.left() + rect.width() * x, rect.top() + rect.height() * y)
            painter.rotate(45)
            painter.drawRoundedRect(QRectF(-size / 2, -size / 2, size, size), size * 0.18, size * 0.18)
            painter.restore()
        painter.setClipping(False)
        border = QColor(p.border)
        painter.setPen(border)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        super().paintEvent(event)


def profile_menu(parent: QWidget, actions: list[tuple[str, str, Callable[[], None]] | None]) -> QMenu:
    menu = QMenu(parent)
    for action in actions:
        if action is None:
            menu.addSeparator()
            continue
        text, icon_name, fn = action
        color = palette().danger if icon_name == "trash" else palette().muted
        act = menu.addAction(icon(icon_name, color, 16), text)
        act.triggered.connect(lambda _=False, f=fn: f())
    return menu


class ProfileCard(QFrame):
    """Плитка сборки в библиотеке."""

    clicked = Signal()
    play_clicked = Signal()
    menu_requested = Signal(object)

    def __init__(self, profile: Profile, services, mods_count: int, running: bool,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.profile = profile
        self.setProperty("card", "true")
        self.setProperty("hoverable", "true")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(284, 156)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 12, 14)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(12)
        av = Avatar(52, 13)
        set_profile_icon(av, profile, services)
        top.addWidget(av)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        name = ElidedLabel(profile.name, "h3")
        texts.addWidget(name)
        texts.addWidget(ElidedLabel(f"{profile.mc_version} · {profile.loader_name}", "muted"))
        texts.addWidget(label(relative_time(profile.last_played) if profile.last_played else t("ещё не запускалась"),
                              "faint"))
        top.addLayout(texts, 1)
        more = icon_button("more", t("Действия"))
        more.clicked.connect(lambda: self.menu_requested.emit(more))
        top.addWidget(more, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(top)
        lay.addStretch(1)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        if profile.is_modded:
            bottom.addWidget(badge(t("Модов: {n}", n=mods_count)))
        if profile.play_time >= 60:
            bottom.addWidget(badge(human_duration(profile.play_time)))
        if running:
            bottom.addWidget(badge(t("Запущена"), "badge-accent"))
        bottom.addStretch(1)
        play = icon_button("play", t("Играть"), lambda: self.play_clicked.emit(), role="on_accent", size=14,
                           variant="primary")
        play.setStyleSheet("QToolButton { border-radius: 15px; }")
        play.setFixedSize(30, 30)
        bottom.addWidget(play)
        lay.addLayout(bottom)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.menu_requested.emit(None)
