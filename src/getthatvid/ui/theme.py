"""Light and dark themes (sweep_01.md M3.1).

Fusion style + a QPalette + one QSS stylesheet, all built from the same small
set of colour tokens, so a colour is defined once per theme. The theme setting
is System (follow Windows, live), Light or Dark. An explicit choice is also
passed to Qt's ``styleHints().setColorScheme`` so native parts (the Windows 11
title bar) match.

Widgets that need a special look set an ``objectName`` or a dynamic property
(``role="primary"``, ``muted="true"``) and the stylesheet handles it; no widget
hard-codes a colour.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

from getthatvid.config import Theme


@dataclass(frozen=True)
class Tokens:
    bg: str  # window background
    surface: str  # cards, panels, inputs
    surface_alt: str  # alternating rows, hover
    border: str
    text: str
    text_muted: str
    accent: str  # primary buttons, focus ring, progress
    accent_hover: str
    on_accent: str  # text on accent
    danger: str
    success: str
    warning: str
    selection: str  # selected rows (background)


LIGHT = Tokens(
    bg="#f4f5f7",
    surface="#ffffff",
    surface_alt="#eef0f3",
    border="#d5d9e0",
    text="#1b1f24",
    text_muted="#5b6370",
    accent="#0f6e66",
    accent_hover="#0b5852",
    on_accent="#ffffff",
    danger="#b42318",
    success="#1a7f37",
    warning="#9a6700",
    selection="#cfe9e6",
)

DARK = Tokens(
    bg="#16181c",
    surface="#1f2228",
    surface_alt="#272b32",
    border="#363b44",
    text="#e8eaed",
    text_muted="#9aa3ae",
    accent="#3cc7b8",
    accent_hover="#62d6c9",
    on_accent="#06201d",
    danger="#ff7b72",
    success="#56d364",
    warning="#e3b341",
    selection="#1d4a46",
)

_QSS = """
QWidget { color: @text; font-size: 10pt; }
QMainWindow, QDialog, #central { background: @bg; }
QToolTip { background: @surface; color: @text; border: 1px solid @border; padding: 4px 6px; }

QFrame#card {
    background: @surface; border: 1px solid @border; border-radius: 8px;
}
QLabel[muted="true"] { color: @text_muted; }
QLabel[role="error"] { color: @danger; }
QLabel[role="warning"] { color: @warning; }
QLabel#appTitle { font-size: 13pt; font-weight: 600; }
QLabel#emptyTitle { font-size: 12pt; font-weight: 600; }
QLabel#videoTitle { font-size: 12pt; font-weight: 600; }
QLabel#videoChannel { font-weight: 600; }
QLabel#thumbnail { background: @surface_alt; border-radius: 6px; }
QLabel#durationOverlay {
    background: rgba(0, 0, 0, 0.78); color: #ffffff; border-radius: 4px;
    padding: 1px 6px; font-size: 9pt; font-weight: 600;
}
QLabel[role="badge"] {
    border: 1px solid @border; border-radius: 4px; padding: 1px 7px;
    font-size: 8.5pt; font-weight: 600; color: @text_muted;
}
QLabel[role="badge"][tone="accent"] { color: @accent; border-color: @accent; }
QLabel[role="badge"][tone="live"] { color: @danger; border-color: @danger; }
QLabel[role="badge"][tone="warning"] { color: @warning; border-color: @warning; }

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: @surface; border: 1px solid @border; border-radius: 6px;
    padding: 6px 8px; selection-background-color: @accent; selection-color: @on_accent;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border: 1px solid @accent;
}
QLineEdit[invalid="true"] { border: 1px solid @danger; }
QLineEdit#urlBar { font-size: 11pt; padding: 8px 10px; }

QPushButton {
    background: @surface; border: 1px solid @border; border-radius: 6px;
    padding: 6px 14px; min-height: 18px;
}
QPushButton:hover { background: @surface_alt; }
QPushButton:pressed { background: @border; }
QPushButton:disabled { color: @text_muted; }
QPushButton:focus { border: 1px solid @accent; }
QPushButton[role="primary"] {
    background: @accent; color: @on_accent; border: 1px solid @accent; font-weight: 600;
}
QPushButton[role="primary"]:hover { background: @accent_hover; border-color: @accent_hover; }
QPushButton[role="primary"]:disabled {
    background: @surface_alt; color: @text_muted; border-color: @border;
}
QPushButton[role="choice"] { text-align: left; padding: 8px 12px; }
QPushButton[role="choice"]:checked {
    background: @selection; border: 1px solid @accent; font-weight: 600;
}
QLabel#optionsSection {
    color: @text_muted; font-size: 9pt; font-weight: 600; padding-top: 4px;
}
QLabel#planSummary { color: @text; }
QWidget#optionsFooter { border-top: 1px solid @border; }
QLabel#seekPreview { background: @surface_alt; border-radius: 6px; }
QFrame#linkToast {
    background: @surface; border: 1px solid @accent; border-radius: 8px;
}
QScrollArea#advancedScroll, QWidget#advancedBody, QScrollArea#simpleScroll,
QWidget#simpleBody { background: transparent; }
QListWidget { border: 1px solid @border; border-radius: 6px; }
QCheckBox, QRadioButton { spacing: 6px; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 22px; subcontrol-position: center right; }
QComboBox::down-arrow { image: url(@chevron); width: 10px; height: 10px; }
QComboBox QAbstractItemView {
    background: @surface; border: 1px solid @border; selection-background-color: @selection;
    selection-color: @text; outline: none;
}
QCheckBox::indicator, QRadioButton::indicator, QTreeView::indicator, QListView::indicator {
    width: 14px; height: 14px; border: 1px solid @text_muted; background: @surface;
}
QCheckBox::indicator, QTreeView::indicator, QListView::indicator { border-radius: 3px; }
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:checked, QTreeView::indicator:checked, QListView::indicator:checked {
    background: @accent; border-color: @accent; image: url(@check);
}
QRadioButton::indicator:checked {
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
        stop:0 @on_accent, stop:0.35 @on_accent, stop:0.45 @accent, stop:1 @accent);
    border-color: @accent;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: @accent; }
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { background: @surface_alt; }
QPushButton[role="segment"] { border-radius: 0; padding: 5px 14px; }
QPushButton[role="segment"]:checked {
    background: @accent; color: @on_accent; border-color: @accent;
}

QTabWidget::pane { border: 1px solid @border; border-radius: 8px; background: @surface; top: -1px; }
QTabBar::tab {
    background: transparent; color: @text_muted; padding: 7px 16px; border: none;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:selected { color: @text; border-bottom: 2px solid @accent; }
QTabBar::tab:hover:!selected { color: @text; }

QTableView, QTreeView, QListView {
    background: @surface; alternate-background-color: @surface_alt; border: none;
    selection-background-color: @selection; selection-color: @text;
}
QHeaderView::section {
    background: @surface; color: @text_muted; border: none;
    border-bottom: 1px solid @border; padding: 6px 8px;
}
QProgressBar {
    background: @surface_alt; border: none; border-radius: 4px; text-align: center;
    min-height: 8px; max-height: 8px;
}
QProgressBar::chunk { background: @accent; border-radius: 4px; }

QStatusBar { background: @bg; color: @text_muted; border-top: 1px solid @border; }
QStatusBar QLabel { color: @text_muted; padding: 0 6px; }
QSplitter::handle { background: transparent; }
QMenu { background: @surface; border: 1px solid @border; padding: 4px; }
QMenu::item { padding: 6px 20px; border-radius: 4px; }
QMenu::item:selected { background: @selection; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: @border; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
"""

_TOKEN_RE = re.compile(r"@([a-z_]+)")


ASSETS = Path(__file__).with_name("assets")


def stylesheet(tokens: Tokens) -> str:
    values = {f.name: getattr(tokens, f.name) for f in fields(tokens)}
    # The tick drawn on checked boxes, in the theme's on-accent colour.
    variant = "dark" if tokens is DARK else "light"
    values["check"] = (ASSETS / f"check-{variant}.svg").as_posix()
    values["chevron"] = (ASSETS / f"chevron-{variant}.svg").as_posix()
    return _TOKEN_RE.sub(lambda m: values[m.group(1)], _QSS)


def palette(tokens: Tokens) -> QPalette:
    p = QPalette()
    c = QColor
    role = QPalette.ColorRole
    for r, value in (
        (role.Window, tokens.bg),
        (role.WindowText, tokens.text),
        (role.Base, tokens.surface),
        (role.AlternateBase, tokens.surface_alt),
        (role.Text, tokens.text),
        (role.Button, tokens.surface),
        (role.ButtonText, tokens.text),
        (role.BrightText, tokens.danger),
        (role.Highlight, tokens.accent),
        (role.HighlightedText, tokens.on_accent),
        (role.Link, tokens.accent),
        (role.LinkVisited, tokens.accent_hover),
        (role.PlaceholderText, tokens.text_muted),
        (role.ToolTipBase, tokens.surface),
        (role.ToolTipText, tokens.text),
        (role.Mid, tokens.border),
        (role.Midlight, tokens.surface_alt),
        (role.Dark, tokens.border),
        (role.Shadow, "#000000"),
    ):
        p.setColor(r, c(value))
    disabled = QPalette.ColorGroup.Disabled
    for r in (role.WindowText, role.Text, role.ButtonText):
        p.setColor(disabled, r, c(tokens.text_muted))
    return p


def _contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two "#rrggbb" colours."""

    def lum(h: str) -> float:
        rgb = [int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class ThemeManager(QObject):
    """Applies the theme setting and follows Windows while it is "System"."""

    changed = Signal(bool)  # True when dark

    def __init__(self, app: QApplication, theme: Theme = Theme.SYSTEM) -> None:
        super().__init__(app)
        self._app = app
        self._theme = theme
        self.is_dark = False
        app.setStyle("Fusion")
        app.styleHints().colorSchemeChanged.connect(self._system_changed)
        self.apply(theme)

    @property
    def theme(self) -> Theme:
        return self._theme

    @property
    def tokens(self) -> Tokens:
        return DARK if self.is_dark else LIGHT

    def system_is_dark(self) -> bool:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark

    def apply(self, theme: Theme) -> None:
        self._theme = Theme(theme)
        hints = self._app.styleHints()
        if self._theme is Theme.SYSTEM:
            hints.unsetColorScheme()
            dark = self.system_is_dark()
        else:
            dark = self._theme is Theme.DARK
            hints.setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
        self._paint(dark)

    def _system_changed(self, scheme: Qt.ColorScheme) -> None:
        if self._theme is Theme.SYSTEM:
            self._paint(scheme == Qt.ColorScheme.Dark)

    def _paint(self, dark: bool) -> None:
        tokens = DARK if dark else LIGHT
        self._app.setPalette(palette(tokens))
        self._app.setStyleSheet(stylesheet(tokens))
        changed = dark != self.is_dark
        self.is_dark = dark
        if changed:
            self.changed.emit(dark)
