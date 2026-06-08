"""
gui/theme.py
============
Shared theme system.  All colours flow through the single mutable dict T.

Exports
-------
THEMES          — dict of named palettes
T               — live palette (mutable, shared across all modules)
_t(key)         — read a colour from T
_tag(w, *roles) — attach recolour-role tags to a widget
_recolour_widget(w)  — apply current T to one widget
_recolour_tree(root) — recursively recolour all tagged widgets
apply_theme(name)    — swap T in-place for a new named palette
"""

from __future__ import annotations

import tkinter as tk
from typing import Dict, List, Tuple

# ─────────────────────────────────────────────────────────────────────────────
#  PALETTES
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
#  SHARED FONT CONSTANTS  (used by every component)
# ─────────────────────────────────────────────────────────────────────────────

FONT_LABEL = ("Courier New", 9)
FONT_SMALL = ("Courier New", 8)
FONT_TINY  = ("Courier New", 7)
FONT_BIG   = ("Courier New", 18, "bold")
FONT_MED   = ("Courier New", 12, "bold")

CHART_REDRAW_MS = 400


def _t(key: str) -> str:
    """Return the current colour for a palette key."""
    return T.get(key, "#ff00ff")


def apply_theme(name: str) -> None:
    """Swap the live palette in-place for the named theme."""
    T.clear()
    T.update(THEMES[name])


# ─────────────────────────────────────────────────────────────────────────────
#  WIDGET RECOLOURING
# ─────────────────────────────────────────────────────────────────────────────

_ROLE_MAP: Dict[str, List[Tuple[str, str]]] = {
    "bg":          [("bg", "BG")],
    "bg2":         [("bg", "BG2")],
    "bg3":         [("bg", "BG3")],
    "text":        [("fg", "TEXT")],
    "text2":       [("fg", "TEXT2")],
    "muted":       [("fg", "MUTED")],
    "accent":      [("fg", "ACCENT")],
    "accent2":     [("fg", "ACCENT2")],
    "green":       [("fg", "GREEN")],
    "red":         [("fg", "RED")],
    "yellow":      [("fg", "YELLOW")],
    "border_line": [("bg", "BORDER")],
    "btn_normal":  [("bg", "BG3"), ("activebackground", "BORDER"),
                    ("highlightbackground", "BORDER")],
    "entry_w":     [("bg", "BG3"), ("fg", "TEXT"),
                    ("insertbackground", "ACCENT"),
                    ("highlightbackground", "BORDER"),
                    ("highlightcolor", "ACCENT")],
    "optmenu":     [("bg", "BG3"), ("fg", "TEXT"),
                    ("activebackground", "BORDER"),
                    ("activeforeground", "ACCENT")],
    "scale_w":     [("bg", "BG2"), ("fg", "TEXT"), ("troughcolor", "BG3")],
    "check_w":     [("bg", "BG2"), ("fg", "TEXT"), ("selectcolor", "BG3"),
                    ("activebackground", "BG2"), ("activeforeground", "ACCENT")],
    "radio_w":     [("bg", "BG2"), ("fg", "TEXT"), ("selectcolor", "BG3"),
                    ("activebackground", "BG2"), ("activeforeground", "ACCENT")],
    "canvas_w":    [("bg", "BG")],
    "canvas_bg2":  [("bg", "BG2")],
    "canvas_bg3":  [("bg", "BG3")],
    "scrollbar":   [("bg", "BG3"), ("troughcolor", "BG2")],
    "stat_box":    [("bg", "BG3")],
}


def _tag(widget, *roles):
    """Attach recolour role tags to a widget."""
    widget._theme_roles = list(roles)
    return widget


def _recolour_widget(w):
    """Apply current theme colours to one widget based on its _theme_roles."""
    roles = getattr(w, "_theme_roles", [])
    for role in roles:
        pairs = _ROLE_MAP.get(role, [])
        for opt, col_key in pairs:
            try:
                w.configure(**{opt: _t(col_key)})
            except tk.TclError:
                pass
    # Canvas widgets need a redraw trigger
    if isinstance(w, tk.Canvas):
        try:
            w.event_generate("<Configure>")
        except tk.TclError:
            pass


def _recolour_tree(root):
    """Recursively recolour all tagged widgets in the hierarchy."""
    _recolour_widget(root)
    for child in root.winfo_children():
        _recolour_tree(child)