"""Темы оформления: палитры (тёмная/светлая), акцентные цвета и генерация QSS."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QApplication

ACCENTS: dict[str, tuple[str, str]] = {
    "emerald": ("#2BD47D", "#14B8A6"),
    "violet": ("#8B5CF6", "#D946EF"),
    "amber": ("#F59E0B", "#F97316"),
    "ocean": ("#3B82F6", "#06B6D4"),
    "ruby": ("#F43F5E", "#FB7185"),
}
ACCENT_NAMES = {"emerald": "Изумруд", "violet": "Аметист", "amber": "Янтарь", "ocean": "Океан", "ruby": "Рубин"}
THEME_NAMES = {"dark": "Тёмная", "light": "Светлая"}

# Windows → macOS → Linux: первый найденный в системе шрифт
FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", ".AppleSystemUIFont", "SF Pro Text", "Helvetica Neue",
                 "Inter", "Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans", "Arial"]
DISPLAY_FAMILIES = ["Segoe UI Variable Display", "Segoe UI Semibold", "Segoe UI", ".AppleSystemUIFont",
                    "SF Pro Display", "Helvetica Neue", "Inter", "Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans",
                    "Arial"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "SF Mono", "Menlo", "JetBrains Mono", "Ubuntu Mono",
                 "DejaVu Sans Mono", "Courier New"]


@dataclass(frozen=True)
class Palette:
    name: str
    dark: bool
    bg: str
    sidebar: str
    surface: str
    surface_hover: str
    surface_alt: str
    border: str
    border_strong: str
    text: str
    muted: str
    faint: str
    accent: str = "#2BD47D"
    accent2: str = "#14B8A6"
    accent_hover: str = "#3EE590"
    accent_pressed: str = "#22B86A"
    on_accent: str = "#06130B"
    danger: str = "#F0566A"
    warning: str = "#F5B83D"
    success: str = "#2BD47D"
    info: str = "#4DA3FF"

    def qcolor(self, attr: str, alpha: int | None = None) -> QColor:
        color = QColor(getattr(self, attr))
        if alpha is not None:
            color.setAlpha(alpha)
        return color


DARK = Palette(
    name="dark", dark=True, bg="#0E1014", sidebar="#0A0C0F", surface="#15181E", surface_hover="#1C2029",
    surface_alt="#1A1E26", border="#232833", border_strong="#323947", text="#E9ECF2", muted="#8A93A6",
    faint="#5C6577",
)
LIGHT = Palette(
    name="light", dark=False, bg="#F3F5F9", sidebar="#E9EDF3", surface="#FFFFFF", surface_hover="#F6F8FB",
    surface_alt="#EEF1F6", border="#DCE1EA", border_strong="#C6CDD9", text="#141821", muted="#5B6475",
    faint="#8A93A6", danger="#D93D52", warning="#C98A0B", info="#2C7FE0",
)


def _shift(hex_color: str, factor: float) -> str:
    c = QColor(hex_color)
    h, s, l, a = c.getHslF()
    l = max(0.0, min(1.0, l * factor))
    return QColor.fromHslF(h, s, l, a).name()


def _on_color(hex_color: str) -> str:
    c = QColor(hex_color)
    luminance = 0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF()
    return "#07120C" if luminance > 0.55 else "#FFFFFF"


def build_palette(theme: str, accent: str) -> Palette:
    base = LIGHT if theme == "light" else DARK
    a1, a2 = ACCENTS.get(accent, ACCENTS["emerald"])
    if not base.dark:
        a1, a2 = _shift(a1, 0.86), _shift(a2, 0.86)
    return replace(base, accent=a1, accent2=a2, accent_hover=_shift(a1, 1.12), accent_pressed=_shift(a1, 0.86),
                   on_accent=_on_color(a1), success=a1 if accent == "emerald" else base.success)


_ICON_CHEVRON = ('<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" '
                 'stroke="{c}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
                 '<polyline points="6 9 12 15 18 9"/></svg>')
_ICON_CHECK = ('<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" '
               'stroke="{c}" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round">'
               '<polyline points="20 6 9 17 4 12"/></svg>')
_ICON_UP = ('<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" '
            'stroke="{c}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
            '<polyline points="18 15 12 9 6 15"/></svg>')


def build_qss(p: Palette, asset_dir: Path) -> str:
    asset_dir.mkdir(parents=True, exist_ok=True)
    chevron = asset_dir / f"chevron-{p.name}.svg"
    chevron.write_text(_ICON_CHEVRON.format(c=p.muted), encoding="utf-8")
    up = asset_dir / f"up-{p.name}.svg"
    up.write_text(_ICON_UP.format(c=p.muted), encoding="utf-8")
    check = asset_dir / f"check-{p.on_accent.strip('#')}.svg"
    check.write_text(_ICON_CHECK.format(c=p.on_accent), encoding="utf-8")
    chevron_url, up_url, check_url = (x.as_posix() for x in (chevron, up, check))
    grad = f"qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {p.accent}, stop:1 {p.accent2})"
    grad_hover = f"qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {p.accent_hover}, stop:1 {p.accent2})"
    sel_bg = QColor(p.accent)
    sel_bg.setAlpha(60)
    sel = f"rgba({sel_bg.red()}, {sel_bg.green()}, {sel_bg.blue()}, 60)"
    return f"""
* {{ outline: 0; }}
QWidget {{ color: {p.text}; font-size: 10pt; }}
QMainWindow, QDialog {{ background: {p.bg}; }}
QWidget#Central, QWidget#Page, QWidget#PageBody, QStackedWidget {{ background: transparent; }}
QFrame#Sidebar {{ background: {p.sidebar}; border: none; border-right: 1px solid {p.border}; }}
QFrame[card="true"] {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 14px; }}
QFrame[card="true"][hoverable="true"]:hover {{ background: {p.surface_hover}; border-color: {p.border_strong}; }}
QFrame[card="flat"] {{ background: {p.surface_alt}; border: none; border-radius: 12px; }}
QFrame[card="accent"] {{ background: {sel}; border: 1px solid {p.accent}; border-radius: 12px; }}
QFrame[role="separator"] {{ background: {p.border}; border: none; max-height: 1px; min-height: 1px; }}
QLabel {{ background: transparent; }}
QLabel[role="title"] {{ font-size: 21pt; font-weight: 650; }}
QLabel[role="h1"] {{ font-size: 16pt; font-weight: 650; }}
QLabel[role="h2"] {{ font-size: 12.5pt; font-weight: 600; }}
QLabel[role="h3"] {{ font-size: 10.5pt; font-weight: 600; }}
QLabel[role="muted"] {{ color: {p.muted}; }}
QLabel[role="faint"] {{ color: {p.faint}; font-size: 9pt; }}
QLabel[role="error"] {{ color: {p.danger}; }}
QLabel[role="warning"] {{ color: {p.warning}; }}
QLabel[role="success"] {{ color: {p.success}; }}
QLabel[role="badge"] {{ background: {p.surface_alt}; color: {p.muted}; border-radius: 8px; padding: 2px 8px;
    font-size: 8.5pt; font-weight: 600; }}
QLabel[role="badge-accent"] {{ background: {sel}; color: {p.accent}; border-radius: 8px; padding: 2px 8px;
    font-size: 8.5pt; font-weight: 600; }}
QLabel[role="badge-warning"] {{ background: transparent; color: {p.warning}; border: 1px solid {p.warning};
    border-radius: 8px; padding: 1px 7px; font-size: 8.5pt; font-weight: 600; }}
QLabel[role="badge-danger"] {{ background: transparent; color: {p.danger}; border: 1px solid {p.danger};
    border-radius: 8px; padding: 1px 7px; font-size: 8.5pt; font-weight: 600; }}
QLabel[role="logo"] {{ font-size: 15pt; font-weight: 700; }}
QLabel a {{ color: {p.accent}; }}

QPushButton, QToolButton {{ background: {p.surface_alt}; color: {p.text}; border: 1px solid {p.border};
    border-radius: 10px; padding: 7px 14px; font-weight: 500; }}
QToolButton {{ padding: 4px; border-radius: 9px; }}
QPushButton:hover, QToolButton:hover {{ background: {p.surface_hover}; border-color: {p.border_strong}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {p.border}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {p.faint}; background: {p.surface_alt}; border-color: {p.border}; }}
QPushButton[variant="primary"], QToolButton[variant="primary"] {{ background: {grad}; color: {p.on_accent};
    border: none; font-weight: 650; }}
QPushButton[variant="primary"]:hover, QToolButton[variant="primary"]:hover {{ background: {grad_hover}; }}
QPushButton[variant="primary"]:pressed, QToolButton[variant="primary"]:pressed {{ background: {p.accent_pressed}; }}
QPushButton[variant="primary"]:disabled, QToolButton[variant="primary"]:disabled {{ background: {p.border};
    color: {p.faint}; }}
QPushButton[variant="ghost"], QToolButton[variant="ghost"] {{ background: transparent; border: none; color: {p.muted}; }}
QPushButton[variant="ghost"]:hover, QToolButton[variant="ghost"]:hover {{ background: {p.surface_hover}; color: {p.text}; }}
QPushButton[variant="danger"] {{ color: {p.danger}; }}
QPushButton[variant="danger"]:hover {{ border-color: {p.danger}; }}
QPushButton[variant="nav"] {{ text-align: left; padding: 9px 12px; border: none; background: transparent;
    color: {p.muted}; border-radius: 10px; font-weight: 550; }}
QPushButton[variant="nav"]:hover {{ background: {p.surface}; color: {p.text}; }}
QPushButton[variant="nav"]:checked {{ background: {p.surface}; color: {p.text}; }}
QPushButton[variant="seg"] {{ background: transparent; border: none; border-radius: 8px; padding: 6px 12px;
    color: {p.muted}; font-weight: 550; }}
QPushButton[variant="seg"]:hover {{ color: {p.text}; }}
QPushButton[variant="seg"]:checked {{ background: {p.surface}; color: {p.text}; }}
QPushButton[variant="chip"] {{ background: {p.surface_alt}; border: 1px solid {p.border}; border-radius: 13px;
    padding: 4px 11px; color: {p.muted}; font-size: 9pt; }}
QPushButton[variant="chip"]:hover {{ color: {p.text}; border-color: {p.border_strong}; }}
QPushButton[variant="chip"]:checked {{ background: {sel}; color: {p.accent}; border-color: {p.accent}; }}
QPushButton[variant="swatch"] {{ border-radius: 14px; min-width: 28px; max-width: 28px; min-height: 28px;
    max-height: 28px; padding: 0; border: 2px solid transparent; }}
QPushButton[variant="swatch"]:checked {{ border: 2px solid {p.text}; }}
QPushButton::menu-indicator {{ image: none; width: 0; }}
QFrame#Segmented {{ background: {p.surface_alt}; border: 1px solid {p.border}; border-radius: 10px; }}

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {p.surface_alt};
    border: 1px solid {p.border}; border-radius: 9px; padding: 6px 10px; color: {p.text};
    selection-background-color: {p.accent}; selection-color: {p.on_accent}; }}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover, QPlainTextEdit:hover {{ border-color: {p.border_strong}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {p.accent}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {p.faint}; }}
QLineEdit[role="search"] {{ padding-left: 34px; border-radius: 11px; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down {{ border: none; width: 26px; subcontrol-origin: padding; subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url({chevron_url}); width: 13px; height: 13px; }}
QComboBox QAbstractItemView {{ background: {p.surface}; border: 1px solid {p.border_strong}; border-radius: 8px;
    padding: 4px; selection-background-color: {p.surface_hover}; selection-color: {p.text}; outline: 0; }}
QComboBox QAbstractItemView::item {{ min-height: 26px; padding: 2px 8px; border-radius: 6px; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 18px; border: none; background: transparent; }}
QSpinBox::up-arrow {{ image: url({up_url}); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url({chevron_url}); width: 10px; height: 10px; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.border_strong}; border-radius: 3px; min-height: 36px; margin: 0 2px; }}
QScrollBar::handle:vertical:hover {{ background: {p.faint}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.border_strong}; border-radius: 3px; min-width: 36px; margin: 2px 0; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QTabWidget::pane {{ border: none; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; color: {p.muted}; padding: 8px 15px; margin-right: 4px; border-radius: 9px;
    font-weight: 550; }}
QTabBar::tab:hover {{ color: {p.text}; background: {p.surface_alt}; }}
QTabBar::tab:selected {{ color: {p.text}; background: {p.surface}; }}

QProgressBar {{ background: {p.surface_alt}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px;
    color: transparent; text-align: center; }}
QProgressBar::chunk {{ border-radius: 4px; background: {grad}; }}

QSlider::groove:horizontal {{ height: 6px; background: {p.surface_alt}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {grad}; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {p.text}; width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }}
QSlider::sub-page:horizontal:disabled {{ background: {p.border_strong}; }}
QSlider::handle:horizontal:disabled {{ background: {p.faint}; }}

QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {p.border_strong};
    background: {p.surface_alt}; }}
QCheckBox::indicator:hover {{ border-color: {p.accent}; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url({check_url}); }}
QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 8px; border: 1px solid {p.border_strong};
    background: {p.surface_alt}; }}
QRadioButton::indicator:checked {{ background: {p.accent}; border: 4px solid {p.surface_alt}; }}

QToolTip {{ background: {p.surface}; color: {p.text}; border: 1px solid {p.border_strong}; border-radius: 6px;
    padding: 5px 8px; }}
QMenu {{ background: {p.surface}; border: 1px solid {p.border_strong}; border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {p.surface_hover}; }}
QMenu::item:disabled {{ color: {p.faint}; }}
QMenu::separator {{ height: 1px; background: {p.border}; margin: 5px 6px; }}
QMenu::icon {{ padding-left: 8px; }}

QListWidget, QTreeWidget, QTableWidget, QListView, QTreeView, QTableView {{ background: transparent; border: none;
    alternate-background-color: {p.surface_alt}; }}
QListWidget::item, QTreeWidget::item, QTableWidget::item {{ padding: 5px; border-radius: 6px; }}
QListWidget::item:selected, QTreeWidget::item:selected, QTableWidget::item:selected {{ background: {sel};
    color: {p.text}; }}
QHeaderView::section {{ background: transparent; color: {p.muted}; border: none; border-bottom: 1px solid {p.border};
    padding: 6px 8px; font-weight: 600; }}
QTableCornerButton::section {{ background: transparent; border: none; }}
QHeaderView {{ background: transparent; border: none; }}
QPlainTextEdit[role="log"] {{ background: {p.sidebar}; border-radius: 12px; padding: 8px; }}
QTextBrowser {{ background: transparent; border: none; }}
QSplitter::handle {{ background: {p.border}; }}
QMessageBox {{ background: {p.bg}; }}
"""


class ThemeManager(QObject):
    changed = Signal()

    def __init__(self, asset_dir: Path) -> None:
        super().__init__()
        self.asset_dir = asset_dir
        self.palette = DARK
        self.animations = True

    def apply(self, theme: str, accent: str) -> None:
        self.palette = build_palette(theme, accent)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_qss(self.palette, self.asset_dir))
        self.changed.emit()


_manager: ThemeManager | None = None


def init_theme(asset_dir: Path) -> ThemeManager:
    global _manager
    _manager = ThemeManager(asset_dir)
    return _manager


def theme() -> ThemeManager:
    assert _manager is not None, "Тема не инициализирована"
    return _manager


def palette() -> Palette:
    return _manager.palette if _manager is not None else DARK


def app_font(size: float = 10.0, weight: QFont.Weight = QFont.Weight.Normal, display: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(DISPLAY_FAMILIES if display else FONT_FAMILIES)
    font.setPointSizeF(size)
    font.setWeight(weight)
    return font


def mono_font(size: float = 9.5) -> QFont:
    font = QFont()
    font.setFamilies(MONO_FAMILIES)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSizeF(size)
    return font
