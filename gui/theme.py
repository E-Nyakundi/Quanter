"""
gui/theme.py
============
Shared theme system for the PyQt6 GUI.

Palettes map colour-role keys to hex strings, identical to the original
Tkinter version so all callers using _t("KEY") continue to work.

The Qt-specific helpers (qt_color, qt_palette, apply_qt_stylesheet) are
used by the main window to style Qt widgets globally via QSS.
"""

from __future__ import annotations
from typing import Dict

from PyQt6.QtGui import QColor, QPalette, QFont
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

# ─────────────────────────────────────────────────────────────────────────────
#  PALETTES  (identical key-set to original theme.py)
# ─────────────────────────────────────────────────────────────────────────────

THEMES: Dict[str, Dict[str, str]] = {
    "Dark": {
        "BG":      "#0d0f14",
        "BG2":     "#13161e",
        "BG3":     "#1a1e2a",
        "BORDER":  "#252a38",
        "ACCENT":  "#c8a96e",
        "ACCENT2": "#7eb8c9",
        "GREEN":   "#3ddc84",
        "RED":     "#ff5f5f",
        "YELLOW":  "#f0c040",
        "MUTED":   "#4a5168",
        "TEXT":    "#e8e4da",
        "TEXT2":   "#8a8fa8",
    },
    "Midnight": {
        "BG":      "#050810",
        "BG2":     "#0b0f1c",
        "BG3":     "#101628",
        "BORDER":  "#1a2240",
        "ACCENT":  "#a78bfa",
        "ACCENT2": "#60a5fa",
        "GREEN":   "#34d399",
        "RED":     "#f87171",
        "YELLOW":  "#fbbf24",
        "MUTED":   "#374165",
        "TEXT":    "#e2e8f0",
        "TEXT2":   "#64748b",
    },
    "Light": {
        "BG":      "#f5f5f0",
        "BG2":     "#e8e8e3",
        "BG3":     "#ddddd8",
        "BORDER":  "#c8c8c0",
        "ACCENT":  "#b45309",
        "ACCENT2": "#0369a1",
        "GREEN":   "#15803d",
        "RED":     "#b91c1c",
        "YELLOW":  "#a16207",
        "MUTED":   "#78716c",
        "TEXT":    "#1c1917",
        "TEXT2":   "#44403c",
    },
    "Solarized": {
        "BG":      "#002b36",
        "BG2":     "#073642",
        "BG3":     "#0d4452",
        "BORDER":  "#134f5c",
        "ACCENT":  "#cb4b16",
        "ACCENT2": "#268bd2",
        "GREEN":   "#859900",
        "RED":     "#dc322f",
        "YELLOW":  "#b58900",
        "MUTED":   "#586e75",
        "TEXT":    "#fdf6e3",
        "TEXT2":   "#93a1a1",
    },
}

# Live palette — all modules read from this single dict
T: Dict[str, str] = dict(THEMES["Dark"])

# ─────────────────────────────────────────────────────────────────────────────
#  FONT CONSTANTS  (Qt fonts)
# ─────────────────────────────────────────────────────────────────────────────

FONT_MONO     = "Courier New"
FONT_LABEL    = (FONT_MONO, 9)
FONT_SMALL    = (FONT_MONO, 8)
FONT_TINY     = (FONT_MONO, 7)
FONT_BIG      = (FONT_MONO, 18)
FONT_MED      = (FONT_MONO, 12)
CHART_REDRAW_MS = 400


def qfont(size: int = 9, bold: bool = False) -> QFont:
    f = QFont(FONT_MONO, size)
    f.setBold(bold)
    return f


# ─────────────────────────────────────────────────────────────────────────────
#  COLOUR ACCESSORS
# ─────────────────────────────────────────────────────────────────────────────

def _t(key: str) -> str:
    """Return current hex colour for a palette key."""
    return T.get(key, "#ff00ff")


def qt_color(key: str) -> QColor:
    """Return current palette colour as QColor."""
    return QColor(_t(key))


def apply_theme(name: str) -> None:
    """Swap the live palette in-place for the named theme."""
    T.clear()
    T.update(THEMES[name])


# ─────────────────────────────────────────────────────────────────────────────
#  QSS STYLESHEET GENERATOR
# ─────────────────────────────────────────────────────────────────────────────

def build_stylesheet() -> str:
    """Generate a QSS stylesheet from the current palette T."""
    bg    = _t("BG")
    bg2   = _t("BG2")
    bg3   = _t("BG3")
    brd   = _t("BORDER")
    acc   = _t("ACCENT")
    acc2  = _t("ACCENT2")
    green = _t("GREEN")
    red   = _t("RED")
    yel   = _t("YELLOW")
    mut   = _t("MUTED")
    txt   = _t("TEXT")
    txt2  = _t("TEXT2")

    return f"""
/* ── Base ── */
QWidget {{
    background-color: {bg};
    color: {txt};
    font-family: "Courier New";
    font-size: 9pt;
    selection-background-color: {acc};
    selection-color: {bg};
}}

QMainWindow, QDialog {{
    background-color: {bg};
}}

/* ── Frames / panels ── */
QFrame {{
    background-color: {bg};
    border: none;
}}

/* ── Labels ── */
QLabel {{
    background-color: transparent;
    color: {txt2};
}}

/* ── Push buttons ── */
QPushButton {{
    background-color: {bg3};
    color: {txt};
    border: 1px solid {brd};
    border-radius: 3px;
    padding: 5px 14px;
    font-family: "Courier New";
    font-size: 9pt;
    font-weight: bold;
}}
QPushButton:hover {{
    background-color: {brd};
    color: {acc};
}}
QPushButton:pressed {{
    background-color: {acc};
    color: {bg};
}}
QPushButton:disabled {{
    background-color: {bg2};
    color: {mut};
    border-color: {bg3};
}}

/* ── Radio buttons ── */
QRadioButton {{
    background-color: transparent;
    color: {txt};
    spacing: 6px;
}}
QRadioButton::indicator {{
    width: 12px;
    height: 12px;
    border-radius: 6px;
    border: 1px solid {mut};
    background-color: {bg3};
}}
QRadioButton::indicator:checked {{
    background-color: {acc};
    border-color: {acc};
}}

/* ── Check boxes ── */
QCheckBox {{
    background-color: transparent;
    color: {txt};
    spacing: 6px;
}}
QCheckBox::indicator {{
    width: 12px;
    height: 12px;
    border: 1px solid {mut};
    border-radius: 2px;
    background-color: {bg3};
}}
QCheckBox::indicator:checked {{
    background-color: {acc};
    border-color: {acc};
}}

/* ── Line edits / spin boxes ── */
QLineEdit, QSpinBox, QDoubleSpinBox {{
    background-color: {bg3};
    color: {acc};
    border: 1px solid {brd};
    border-radius: 3px;
    padding: 3px 6px;
    selection-background-color: {acc};
    selection-color: {bg};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {acc};
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    background-color: {bg3};
    border: none;
    width: 14px;
}}

/* ── Combo boxes ── */
QComboBox {{
    background-color: {bg3};
    color: {txt};
    border: 1px solid {brd};
    border-radius: 3px;
    padding: 3px 6px;
}}
QComboBox:hover {{ border-color: {acc}; }}
QComboBox::drop-down {{
    border: none;
    width: 18px;
}}
QComboBox QAbstractItemView {{
    background-color: {bg3};
    color: {txt};
    selection-background-color: {acc};
    selection-color: {bg};
    border: 1px solid {brd};
}}

/* ── Sliders ── */
QSlider::groove:horizontal {{
    height: 4px;
    background: {bg3};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {acc};
    border: none;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}
QSlider::sub-page:horizontal {{
    background: {acc};
    border-radius: 2px;
}}

/* ── Scroll bars ── */
QScrollBar:vertical {{
    background: {bg2};
    width: 8px;
    border: none;
}}
QScrollBar::handle:vertical {{
    background: {bg3};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: {mut};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{
    background: {bg2};
    height: 8px;
    border: none;
}}
QScrollBar::handle:horizontal {{
    background: {bg3};
    border-radius: 4px;
    min-width: 24px;
}}
QScrollBar::handle:horizontal:hover {{ background: {mut}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

/* ── Table / tree widgets ── */
QTableWidget, QTreeWidget, QListWidget {{
    background-color: {bg};
    alternate-background-color: {bg2};
    color: {txt};
    gridline-color: {brd};
    border: none;
    outline: none;
}}
QHeaderView::section {{
    background-color: {bg3};
    color: {mut};
    border: none;
    border-right: 1px solid {brd};
    padding: 4px 6px;
    font-family: "Courier New";
    font-size: 8pt;
    font-weight: bold;
}}
QTableWidget::item:selected, QTreeWidget::item:selected {{
    background-color: {brd};
    color: {acc};
}}
QTableWidget::item:hover, QTreeWidget::item:hover {{
    background-color: {bg2};
}}

/* ── Tab bar ── */
QTabBar {{
    background: {bg3};
}}
QTabBar::tab {{
    background: {bg3};
    color: {txt2};
    padding: 6px 16px;
    font-family: "Courier New";
    font-size: 9pt;
    font-weight: bold;
    border: none;
}}
QTabBar::tab:selected {{
    background: {brd};
    color: {acc};
    border-bottom: 2px solid {acc};
}}
QTabBar::tab:hover:!selected {{
    background: {bg2};
    color: {txt};
}}
QTabWidget::pane {{
    border: none;
    background: {bg};
}}

/* ── Group boxes ── */
QGroupBox {{
    background-color: {bg2};
    border: 1px solid {brd};
    border-radius: 4px;
    margin-top: 10px;
    font-family: "Courier New";
    font-size: 8pt;
    font-weight: bold;
    color: {mut};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
    color: {mut};
}}

/* ── Splitter ── */
QSplitter::handle {{
    background: {brd};
    width: 1px;
    height: 1px;
}}

/* ── Scroll area ── */
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ── Tooltip ── */
QToolTip {{
    background-color: {bg3};
    color: {txt};
    border: 1px solid {brd};
    padding: 4px 8px;
    font-family: "Courier New";
    font-size: 8pt;
}}

/* ── Menu ── */
QMenu {{
    background-color: {bg3};
    color: {txt};
    border: 1px solid {brd};
}}
QMenu::item:selected {{
    background-color: {acc};
    color: {bg};
}}

/* ── Status bar ── */
QStatusBar {{
    background-color: {bg2};
    color: {mut};
    font-family: "Courier New";
    font-size: 8pt;
}}
"""


def apply_qt_stylesheet(app: QApplication, theme_name: str = "Dark") -> None:
    """Apply theme to a QApplication instance."""
    apply_theme(theme_name)
    app.setStyleSheet(build_stylesheet())