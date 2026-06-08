"""
gui.py  —  Quanter Dashboard
=============================

Changes vs previous version
-----------------------------
THEME FIX
  Theme switching no longer destroys and rebuilds the entire widget tree.
  Instead, apply_theme() swaps the palette dict in-place and
  _recolour_all() walks every widget recursively, patching bg/fg/etc.
  All state (results, chart points, entry values, running threads) is
  fully preserved across theme switches.

FUNDED MODE
  A third trading mode "FUNDED" is now available alongside SWING and SCALP.
  It runs the same ScalpEngine pipeline but enforces strict prop-firm limits:
    • Daily drawdown  < 5% of starting balance
    • Alltime drawdown < 10% of starting balance
  The GUI shows a live drawdown gauge in the right panel when funded mode
  is active.  Risk per trade defaults to 0.5% in this mode.

SESSION BADGE
  The top bar now shows which trading session is currently active:
  ASIAN / LONDON / NEW YORK / OFF-HOURS  (colour-coded, updates every second).
  Session boundaries are in UTC:
    Asian:    00:00 – 09:00 UTC
    London:   07:00 – 16:00 UTC  (overlaps Asian end)
    New York: 13:00 – 22:00 UTC  (overlaps London end)

DATA SOURCE SELECTOR
  Backtest can now use downloaded CSV / Parquet files instead of MT5.
  A "Data Source" row in the left panel lets you switch between:
    MT5 Live   — original behaviour (requires MetaTrader 5 connection)
    File/CSV   — browse for a directory containing per-TF CSV/Parquet files
  When File/CSV is selected a folder-picker button appears.  The selected
  path is passed to Backtester(data_dir=...) which handles all loading.
  File naming convention expected by the loader:
    *M1* / *1m*  → M1   |   *M5* / *5m*  → M5
    *M15*/ *15m* → M15  |   *H1* / *1h*  → H1
    *H4* / *4h*  → H4   (synthesised from H1 if absent)
"""

from __future__ import annotations

import queue
import random
import threading
import time
import tkinter as tk
import tkinter.filedialog as filedialog
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

NAIROBI_TZ = timezone(timedelta(hours=3))
UTC_TZ     = timezone.utc

# ─────────────────────────────────────────────────────────────────────────────
#  THEME SYSTEM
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

T: Dict[str, str] = dict(THEMES["Dark"])

def _t(key: str) -> str:
    return T.get(key, "#ff00ff")

def apply_theme(name: str) -> None:
    T.clear()
    T.update(THEMES[name])

FONT_LABEL = ("Courier New", 9)
FONT_SMALL = ("Courier New", 8)
FONT_TINY  = ("Courier New", 7)
FONT_BIG   = ("Courier New", 18, "bold")
FONT_MED   = ("Courier New", 12, "bold")

POLL_BATCH_SIZE = 80
CHART_REDRAW_MS = 400

# ─────────────────────────────────────────────────────────────────────────────
#  SESSION DETECTION  (UTC boundaries)
# ─────────────────────────────────────────────────────────────────────────────

def _current_session() -> Tuple[str, str]:
    """Return (session_name, theme_colour_key) for the current UTC time."""
    h = datetime.now(UTC_TZ).hour
    # Overlap logic: London/NY overlap 13-16, Asian/London overlap 07-09
    in_asian  = 0  <= h < 9
    in_london = 7  <= h < 16
    in_ny     = 13 <= h < 22

    if in_london and in_ny:
        return "LONDON / NY", "YELLOW"
    if in_asian and in_london:
        return "ASIAN / LONDON", "ACCENT2"
    if in_ny:
        return "NEW YORK", "RED"
    if in_london:
        return "LONDON", "ACCENT2"
    if in_asian:
        return "ASIAN", "ACCENT"
    return "OFF-HOURS", "MUTED"


# ─────────────────────────────────────────────────────────────────────────────
#  WIDGET RECOLOURING (theme-switch without rebuild)
# ─────────────────────────────────────────────────────────────────────────────

# Map from a widget's stored "role" tag to (option, colour_key) pairs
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


# ─────────────────────────────────────────────────────────────────────────────
#  DATE PICKER
# ─────────────────────────────────────────────────────────────────────────────

class _DatePicker(tk.Toplevel):
    DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]

    def __init__(self, anchor: tk.Widget, var: tk.StringVar, initial: date):
        super().__init__(anchor)
        self.overrideredirect(True)
        self.configure(bg=_t("BG3"))
        self._var   = var
        self._year  = initial.year
        self._month = initial.month
        self._build()
        self.update_idletasks()
        x = anchor.winfo_rootx()
        y = anchor.winfo_rooty() + anchor.winfo_height() + 2
        self.geometry(f"+{x}+{y}")
        self.focus_set()
        self.bind("<FocusOut>", lambda e: self.destroy())

    def _build(self):
        for w in self.winfo_children():
            w.destroy()
        self.configure(bg=_t("BG3"))
        hdr = tk.Frame(self, bg=_t("BG3"))
        hdr.pack(fill="x", pady=4, padx=4)
        tk.Button(hdr, text="◀", bg=_t("BG3"), fg=_t("ACCENT"), relief="flat",
                  font=FONT_LABEL, command=self._prev, cursor="hand2").pack(side="left")
        tk.Label(hdr, text=date(self._year, self._month, 1).strftime("%B %Y"),
                 bg=_t("BG3"), fg=_t("TEXT"),
                 font=("Courier New", 9, "bold")).pack(side="left", expand=True)
        tk.Button(hdr, text="▶", bg=_t("BG3"), fg=_t("ACCENT"), relief="flat",
                  font=FONT_LABEL, command=self._next, cursor="hand2").pack(side="right")
        grid = tk.Frame(self, bg=_t("BG3"))
        grid.pack(padx=4, pady=(0, 4))
        for c, d in enumerate(self.DAYS):
            tk.Label(grid, text=d, bg=_t("BG3"), fg=_t("MUTED"),
                     font=FONT_TINY, width=3).grid(row=0, column=c)
        import calendar
        for r, week in enumerate(calendar.monthcalendar(self._year, self._month), 1):
            for c, day in enumerate(week):
                if day == 0:
                    tk.Label(grid, text="", bg=_t("BG3"), width=3).grid(row=r, column=c)
                else:
                    tk.Button(grid, text=str(day), width=3, bg=_t("BG3"),
                              fg=_t("TEXT"), relief="flat", font=FONT_TINY,
                              cursor="hand2",
                              command=lambda d=day: self._pick(d)).grid(row=r, column=c, pady=1)

    def _prev(self):
        self._month -= 1
        if self._month == 0:
            self._month, self._year = 12, self._year - 1
        self._build()

    def _next(self):
        self._month += 1
        if self._month == 13:
            self._month, self._year = 1, self._year + 1
        self._build()

    def _pick(self, day: int):
        self._var.set(f"{self._year}-{self._month:02d}-{day:02d}")
        self.destroy()


def _date_entry(parent: tk.Widget, var: tk.StringVar, initial: str) -> tk.Frame:
    var.set(initial)
    try:
        d0 = datetime.strptime(initial, "%Y-%m-%d").date()
    except ValueError:
        d0 = date.today()
    frame = tk.Frame(parent, bg=_t("BG2"))
    entry = tk.Entry(frame, textvariable=var, bg=_t("BG3"), fg=_t("TEXT"),
                     font=FONT_LABEL, insertbackground=_t("ACCENT"), relief="flat",
                     width=11, state="readonly", readonlybackground=_t("BG3"),
                     highlightthickness=1, highlightbackground=_t("BORDER"),
                     highlightcolor=_t("BORDER"))
    entry.pack(side="left")
    btn = tk.Button(frame, text="📅", bg=_t("BG3"), fg=_t("ACCENT"),
                    relief="flat", font=FONT_LABEL, cursor="hand2", padx=3,
                    command=lambda: _DatePicker(btn, var,
                        datetime.strptime(var.get(), "%Y-%m-%d").date()
                        if var.get() else date.today()))
    btn.pack(side="left", padx=(2, 0))
    return frame


# ─────────────────────────────────────────────────────────────────────────────
#  VIRTUAL FEED CANVAS
# ─────────────────────────────────────────────────────────────────────────────

COL_WIDTHS = [130, 55, 80, 80, 80, 80, 80, 55, 110]
COL_HEADS  = ["TIME", "SIG", "ENTRY", "SL", "TP1", "TP2", "TP3", "LOTS", "TRAIL EXIT"]
ROW_H      = 22


class VirtualFeed(tk.Frame):
    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        self._rows: List[dict] = []
        _tag(self, "bg")

        hdr = tk.Canvas(self, bg=_t("BG3"), height=28, highlightthickness=0)
        _tag(hdr, "canvas_bg3")
        hdr.pack(fill="x")
        self._hdr = hdr
        self._draw_header()

        sep = tk.Frame(self, bg=_t("BORDER"), height=1)
        _tag(sep, "border_line")
        sep.pack(fill="x")

        body = tk.Frame(self, bg=_t("BG"))
        _tag(body, "bg")
        body.pack(fill="both", expand=True)

        self._cv = tk.Canvas(body, bg=_t("BG"), highlightthickness=0)
        _tag(self._cv, "canvas_w")
        self._sb = tk.Scrollbar(body, orient="vertical", command=self._on_scroll)
        _tag(self._sb, "scrollbar")
        self._cv.configure(yscrollcommand=self._sb.set)
        self._cv.pack(side="left", fill="both", expand=True)
        self._sb.pack(side="right", fill="y")

        self._cv.bind("<Configure>", lambda e: self._redraw())
        self._cv.bind("<MouseWheel>", self._mouse_wheel)
        self._cv.bind("<Button-4>",   self._mouse_wheel)
        self._cv.bind("<Button-5>",   self._mouse_wheel)

    def _draw_header(self):
        self._hdr.delete("all")
        x = 4
        for head, w in zip(COL_HEADS, COL_WIDTHS):
            self._hdr.create_text(x + 4, 14, text=head, anchor="w",
                                  fill=_t("MUTED"), font=("Courier New", 8, "bold"))
            x += w

    def recolour(self):
        """Called after a theme switch — redraw header and body."""
        self._hdr.configure(bg=_t("BG3"))
        self._draw_header()
        self._cv.configure(bg=_t("BG"))
        self._redraw()

    def clear(self):
        self._rows.clear()
        self._cv.yview_moveto(0)
        self._redraw()

    def add_row(self, r: dict):
        self._rows.append(r)
        self._redraw()
        total_h = len(self._rows) * ROW_H
        vh = self._cv.winfo_height()
        if total_h > vh:
            self._cv.yview_moveto(1.0)

    def _on_scroll(self, *args):
        self._cv.yview(*args)
        self._redraw()

    def _mouse_wheel(self, event):
        delta = -1 if (event.num == 5 or event.delta < 0) else 1
        self._cv.yview_scroll(-delta, "units")
        self._redraw()

    def _redraw(self):
        c = self._cv
        c.delete("all")
        W = max(c.winfo_width(), 10)
        H = max(c.winfo_height(), 10)
        n = len(self._rows)
        if n == 0:
            c.create_text(W // 2, H // 2, text="No signals yet",
                          fill=_t("MUTED"), font=FONT_LABEL)
            return
        total_h = n * ROW_H
        c.configure(scrollregion=(0, 0, W, total_h))
        yview  = c.yview()
        top_px = int(yview[0] * total_h)
        bot_px = int(yview[1] * total_h)
        first  = max(0, top_px // ROW_H)
        last   = min(n - 1, bot_px // ROW_H + 1)

        for idx in range(first, last + 1):
            r      = self._rows[idx]
            y0     = idx * ROW_H - top_px
            row_bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            c.create_rectangle(0, y0, W, y0 + ROW_H, fill=row_bg, outline="")

            sig     = r.get("signal", "")
            sig_col = _t("GREEN") if sig == "BUY" else (_t("RED") if sig == "SELL" else _t("MUTED"))

            t = r.get("time", "")
            if hasattr(t, "strftime"):
                t = t.strftime("%m-%d %H:%M")

            tp_pts = r.get("trail_pnl_pts")
            te     = r.get("trail_exit")
            if te and tp_pts is not None:
                trail_str = f"{te:.2f} ({tp_pts:+.0f})"
                trail_col = _t("GREEN") if tp_pts > 0 else _t("RED")
            else:
                trail_str, trail_col = "—", _t("MUTED")

            def fmt(key, dec=3):
                v = r.get(key)
                return f"{v:.{dec}f}" if v is not None else "—"

            cells = [
                (str(t),            _t("TEXT2")),
                (sig,               sig_col),
                (fmt("entry"),      _t("TEXT")),
                (fmt("stop_loss"),  _t("RED") if sig else _t("TEXT2")),
                (fmt("tp1"),        _t("GREEN") if sig else _t("TEXT2")),
                (fmt("tp2"),        _t("GREEN") if sig else _t("TEXT2")),
                (fmt("tp3"),        _t("GREEN") if sig else _t("TEXT2")),
                (fmt("lot_size", 2), _t("ACCENT")),
                (trail_str,         trail_col),
            ]

            x = 4
            for (text, col), w in zip(cells, COL_WIDTHS):
                c.create_text(x + 4, y0 + ROW_H // 2, text=text[:16],
                              anchor="w", fill=col, font=FONT_SMALL)
                x += w


# ─────────────────────────────────────────────────────────────────────────────
#  EQUITY CHART
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
#  EQUITY CHART  —  interactive, time-axis, zoom + pan
# ─────────────────────────────────────────────────────────────────────────────

class EquityChart(tk.Frame):
    """
    Interactive equity curve.

    Data model
    ----------
    _data : list of (datetime, float)  — one point per completed trade
    _view : (t_min, t_max) in epoch-seconds — the visible window

    Interaction
    -----------
    Scroll wheel  : zoom in/out centred on cursor
    Left drag     : pan left / right
    Right-click   : reset view to full range
    Hover         : crosshair + tooltip (balance, date/time)

    Date axis labels
    ----------------
    The label format is chosen dynamically by visible span:
      > 180 days  →  "Jan 2025"
      30–180 days →  "Jan 15"
      1–30 days   →  "Jan 15 09:00"
      < 1 day     →  "09:00"  (HH:MM only)
    Tick density is capped so labels never overlap.
    """

    PAD = (66, 20, 28, 48)   # left, right, top, bottom
    ZOOM_FACTOR  = 0.15       # fraction of span to shrink/expand per scroll step
    MIN_SPAN_S   = 60         # minimum visible window = 1 minute
    _NICE_STEPS  = [
        60, 300, 600, 1800, 3600, 7200, 6*3600, 12*3600,
        86400, 2*86400, 7*86400, 14*86400, 30*86400,
        60*86400, 90*86400, 180*86400, 365*86400,
    ]

    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        _tag(self, "bg")
        c = tk.Canvas(self, bg=_t("BG"), highlightthickness=0, cursor="crosshair")
        _tag(c, "canvas_w")
        c.pack(fill="both", expand=True)
        self._c = c

        # State
        self._data:    List[Tuple[datetime, float]] = []
        self._start:   float  = 0.0
        self._pending: bool   = False

        # View window (epoch seconds)
        self._vmin: float = 0.0
        self._vmax: float = 1.0

        # Pan state
        self._drag_x:    Optional[int]   = None
        self._drag_vmin: Optional[float] = None
        self._drag_vmax: Optional[float] = None

        # Hover crosshair
        self._hover_x: Optional[int] = None

        # Bindings
        c.bind("<Configure>",       lambda e: self._schedule_redraw())
        c.bind("<MouseWheel>",      self._on_scroll)
        c.bind("<Button-4>",        self._on_scroll)   # Linux scroll up
        c.bind("<Button-5>",        self._on_scroll)   # Linux scroll down
        c.bind("<ButtonPress-1>",   self._on_drag_start)
        c.bind("<B1-Motion>",       self._on_drag)
        c.bind("<ButtonRelease-1>", self._on_drag_end)
        c.bind("<Button-3>",        self._reset_view)
        c.bind("<Motion>",          self._on_hover)
        c.bind("<Leave>",           self._on_leave)

    # ── Public API ─────────────────────────────────────────────────────────────

    def reset(self, start: float):
        self._data  = []
        self._start = start
        self._schedule_redraw()

    def push(self, balance: float, ts: Optional[datetime] = None):
        if ts is None:
            ts = datetime.now(NAIROBI_TZ)
        self._data.append((ts, balance))
        # On the first or second point, fit the whole range
        if len(self._data) <= 2:
            self._fit_view()
        # Auto-scroll right only if view was already at the right edge
        elif self._vmax >= self._epoch(self._data[-2][0]) - 1:
            self._fit_view_right()
        self._schedule_redraw()

    def recolour(self):
        self._c.configure(bg=_t("BG"))
        self._schedule_redraw()

    # ── View helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _epoch(dt: datetime) -> float:
        return dt.timestamp()

    def _fit_view(self):
        if not self._data:
            return
        ts = [self._epoch(d[0]) for d in self._data]
        span = max(ts) - min(ts)
        pad  = max(span * 0.05, 60)
        self._vmin = min(ts) - pad
        self._vmax = max(ts) + pad

    def _fit_view_right(self):
        """Keep the right edge just past the newest point."""
        if not self._data:
            return
        newest = self._epoch(self._data[-1][0])
        span   = self._vmax - self._vmin
        self._vmax = newest + span * 0.05
        self._vmin = self._vmax - span

    def _clamp_view(self):
        if not self._data:
            return
        ts   = [self._epoch(d[0]) for d in self._data]
        lo   = min(ts)
        hi   = max(ts)
        span = self._vmax - self._vmin
        span = max(span, self.MIN_SPAN_S)
        # Don't let the view slide entirely off the data
        if self._vmax < lo:
            self._vmax = lo + span * 0.1
            self._vmin = self._vmax - span
        if self._vmin > hi:
            self._vmin = hi - span * 0.1
            self._vmax = self._vmin + span
        self._vmax = self._vmin + span

    # ── Interaction ────────────────────────────────────────────────────────────

    def _on_scroll(self, event):
        if not self._data:
            return
        W = self._c.winfo_width()
        pl, pr, pt, pb = self.PAD
        cw   = W - pl - pr
        # Cursor fraction within the chart area
        frac = max(0.0, min(1.0, (event.x - pl) / max(cw, 1)))
        span = self._vmax - self._vmin

        if hasattr(event, "delta") and event.delta != 0:
            zoom_in = event.delta > 0
        else:
            zoom_in = (event.num == 4)

        factor = self.ZOOM_FACTOR
        delta  = span * factor * (-1 if zoom_in else 1)
        new_span = max(self.MIN_SPAN_S, span + delta)

        pivot       = self._vmin + frac * span
        self._vmin  = pivot - frac * new_span
        self._vmax  = pivot + (1 - frac) * new_span
        self._clamp_view()
        self._schedule_redraw()

    def _on_drag_start(self, event):
        self._drag_x    = event.x
        self._drag_vmin = self._vmin
        self._drag_vmax = self._vmax

    def _on_drag(self, event):
        if self._drag_x is None:
            return
        W  = self._c.winfo_width()
        pl, pr, pt, pb = self.PAD
        cw   = max(1, W - pl - pr)
        span = self._drag_vmax - self._drag_vmin
        dx   = event.x - self._drag_x
        shift = -dx / cw * span
        self._vmin = self._drag_vmin + shift
        self._vmax = self._drag_vmax + shift
        self._clamp_view()
        self._schedule_redraw()

    def _on_drag_end(self, event):
        self._drag_x = None

    def _reset_view(self, event=None):
        self._fit_view()
        self._schedule_redraw()

    def _on_hover(self, event):
        self._hover_x = event.x
        self._schedule_redraw()

    def _on_leave(self, event):
        self._hover_x = None
        self._schedule_redraw()

    # ── Drawing ────────────────────────────────────────────────────────────────

    def _schedule_redraw(self):
        if not self._pending:
            self._pending = True
            self.after(CHART_REDRAW_MS, self._do_redraw)

    def _do_redraw(self):
        self._pending = False
        self._redraw()

    def _nice_tick_step(self, span_s: float, max_ticks: int) -> float:
        """Return the largest step from _NICE_STEPS that gives ≤ max_ticks ticks."""
        for step in self._NICE_STEPS:
            if span_s / step <= max_ticks:
                return step
        return self._NICE_STEPS[-1]

    def _fmt_tick(self, ts: float, span_s: float) -> str:
        dt = datetime.fromtimestamp(ts, tz=NAIROBI_TZ)
        if span_s > 180 * 86400:
            return dt.strftime("%b %Y")
        if span_s > 30 * 86400:
            return dt.strftime("%b %d")
        if span_s > 86400:
            return dt.strftime("%b %d\n%H:%M")
        return dt.strftime("%H:%M")

    def _redraw(self):
        c  = self._c
        c.delete("all")
        W  = c.winfo_width()
        H  = c.winfo_height()
        pl, pr, pt, pb = self.PAD
        cw = W - pl - pr
        ch = H - pt - pb

        if W < 60 or H < 60:
            return

        # ── Empty state ──
        if len(self._data) < 2:
            c.create_text(W // 2, H // 2,
                          text="No trades yet  —  run a backtest to see the equity curve",
                          fill=_t("MUTED"), font=FONT_LABEL, anchor="center")
            c.create_text(pl, 10, text="EQUITY CURVE",
                          anchor="w", fill=_t("MUTED"),
                          font=("Courier New", 8, "bold"))
            # Draw empty axes
            c.create_line(pl, pt, pl, pt + ch, fill=_t("BORDER"), width=1)
            c.create_line(pl, pt + ch, pl + cw, pt + ch, fill=_t("BORDER"), width=1)
            return

        # ── Coordinate helpers ──
        span = max(self._vmax - self._vmin, self.MIN_SPAN_S)

        def cx(ts: float) -> float:
            return pl + (ts - self._vmin) / span * cw

        # Visible data points only
        vis = [(self._epoch(dt), bal)
               for dt, bal in self._data
               if self._vmin - span * 0.01 <= self._epoch(dt) <= self._vmax + span * 0.01]

        # Y range from ALL data (not just visible) so scale is stable
        all_bals = [b for _, b in self._data]
        mn_all   = min(all_bals)
        mx_all   = max(all_bals)
        # Expand to include start balance
        mn_all   = min(mn_all, self._start)
        mx_all   = max(mx_all, self._start)
        y_rng    = mx_all - mn_all if mx_all != mn_all else max(mx_all * 0.01, 1.0)
        # Add 8% padding above and below
        mn_y     = mn_all - y_rng * 0.08
        mx_y     = mx_all + y_rng * 0.08
        y_rng2   = mx_y - mn_y

        def cy(v: float) -> float:
            return pt + (1 - (v - mn_y) / y_rng2) * ch

        # ── Axes ──
        c.create_line(pl, pt, pl, pt + ch,       fill=_t("BORDER"), width=1)
        c.create_line(pl, pt + ch, pl + cw, pt + ch, fill=_t("BORDER"), width=1)

        # ── Y grid lines & labels (5 fixed fractions) ──
        for frac in [0.0, 0.25, 0.5, 0.75, 1.0]:
            gy  = pt + frac * ch
            val = mx_y - frac * y_rng2
            c.create_line(pl, gy, pl + cw, gy,
                          fill=_t("BORDER"), dash=(3, 6), width=1)
            c.create_text(pl - 6, gy, text=f"${val:,.0f}",
                          anchor="e", fill=_t("TEXT2"), font=FONT_TINY)

        # ── Start balance reference line ──
        if mn_y <= self._start <= mx_y:
            sy = cy(self._start)
            c.create_line(pl, sy, pl + cw, sy,
                          fill=_t("MUTED"), dash=(2, 8), width=1)
            c.create_text(pl + cw + 3, sy, text="START",
                          anchor="w", fill=_t("MUTED"), font=FONT_TINY)

        # ── X axis ticks ──
        max_ticks    = max(3, cw // 90)
        tick_step    = self._nice_tick_step(span, max_ticks)
        first_tick_t = (int(self._vmin / tick_step) + 1) * tick_step
        tick_t       = first_tick_t
        while tick_t <= self._vmax:
            tx = cx(tick_t)
            if pl <= tx <= pl + cw:
                c.create_line(tx, pt + ch, tx, pt + ch + 4,
                              fill=_t("TEXT2"), width=1)
                lbl = self._fmt_tick(tick_t, span)
                c.create_text(tx, H - pb + 6, text=lbl,
                              anchor="n", fill=_t("TEXT2"), font=FONT_TINY,
                              justify="center")
                # Faint vertical guide
                c.create_line(tx, pt, tx, pt + ch,
                              fill=_t("BORDER"), dash=(1, 8), width=1)
            tick_t += tick_step

        # ── Equity line (visible segment only) ──
        if len(vis) >= 2:
            # Build full list of visible coords
            coords = [(cx(t), cy(b)) for t, b in vis]

            # Colour segments green/red by direction
            for i in range(1, len(coords)):
                x0, y0 = coords[i - 1]
                x1, y1 = coords[i]
                going_up = vis[i][1] >= vis[i - 1][1]
                col = _t("GREEN") if going_up else _t("RED")
                c.create_line(x0, y0, x1, y1, fill=col, width=2, smooth=False)

            # Last point dot
            lx, ly = coords[-1]
            c.create_oval(lx - 4, ly - 4, lx + 4, ly + 4,
                          fill=_t("ACCENT"), outline="")

        # ── Peak marker ──
        all_epochs   = [self._epoch(d[0]) for d in self._data]
        peak_idx     = all_bals.index(max(all_bals))
        peak_val     = all_bals[peak_idx]
        peak_ts      = all_epochs[peak_idx]
        if peak_val > self._start * 1.02 and self._vmin <= peak_ts <= self._vmax:
            px = cx(peak_ts)
            py = cy(peak_val)
            c.create_line(px, py, px, pt + ch,
                          fill=_t("YELLOW"), dash=(3, 5), width=1)
            c.create_text(px + 4, py - 6, text="▲ PEAK",
                          anchor="sw", fill=_t("YELLOW"),
                          font=("Courier New", 7, "bold"))

        # ── Crosshair + tooltip on hover ──
        if self._hover_x is not None and pl <= self._hover_x <= pl + cw:
            hx = self._hover_x
            c.create_line(hx, pt, hx, pt + ch,
                          fill=_t("ACCENT"), dash=(2, 4), width=1)

            # Find nearest data point
            hover_t = self._vmin + (hx - pl) / cw * span
            if self._data:
                nearest = min(self._data, key=lambda d: abs(self._epoch(d[0]) - hover_t))
                n_t     = self._epoch(nearest[0])
                n_bal   = nearest[1]
                ny      = cy(n_bal)

                # Horizontal line to y-axis
                c.create_line(pl, ny, pl + cw, ny,
                              fill=_t("ACCENT2"), dash=(1, 6), width=1)

                # Tooltip box
                dt_str  = nearest[0].strftime("%Y-%m-%d  %H:%M")
                pnl_    = n_bal - self._start
                sign    = "+" if pnl_ >= 0 else ""
                tip_lines = [
                    dt_str,
                    f"Balance:  ${n_bal:,.2f}",
                    f"PnL:      {sign}${pnl_:,.2f}",
                ]
                tip_text = "\n".join(tip_lines)
                tw, th   = 160, 52
                # Position tooltip: prefer right of cursor, flip if near edge
                tx = hx + 10 if hx + 10 + tw < pl + cw else hx - 10 - tw
                # Prefer above the cursor dot, flip if near top
                ty = ny - th - 8 if ny - th - 8 > pt else ny + 8
                c.create_rectangle(tx, ty, tx + tw, ty + th,
                                   fill=_t("BG3"), outline=_t("BORDER"), width=1)
                c.create_text(tx + 8, ty + 8, text=tip_text,
                              anchor="nw", fill=_t("TEXT"), font=FONT_TINY,
                              justify="left")

                # Dot at nearest point
                nx_ = cx(n_t)
                c.create_oval(nx_ - 5, ny - 5, nx_ + 5, ny + 5,
                              fill=_t("ACCENT"), outline=_t("BG"), width=2)

        # ── Title + summary ──
        c.create_text(pl, 10, text="EQUITY CURVE",
                      anchor="w", fill=_t("MUTED"),
                      font=("Courier New", 8, "bold"))
        if self._data:
            final = self._data[-1][1]
            pnl   = final - self._start
            sign  = "+" if pnl >= 0 else ""
            n_tr  = len(self._data)
            c.create_text(pl + cw, 10, anchor="e",
                          text=f"NET {sign}${pnl:,.2f}  ·  {n_tr} trades  ·  "
                               f"scroll=zoom  drag=pan  right-click=reset",
                          fill=_t("GREEN") if pnl >= 0 else _t("RED"),
                          font=("Courier New", 8, "bold"))

        # ── Max drawdown watermark ──
        if len(all_bals) > 5:
            peak_v = self._start
            max_dd = 0.0
            for v in all_bals:
                if v > peak_v:
                    peak_v = v
                dd = (peak_v - v) / peak_v * 100 if peak_v > 0 else 0
                if dd > max_dd:
                    max_dd = dd
            c.create_text(pl, H - pb + 6, text=f"MaxDD {max_dd:.1f}%",
                          anchor="nw",
                          fill=_t("RED") if max_dd > 20 else _t("MUTED"),
                          font=FONT_TINY)

        # ── Hint when no visible data ──
        if len(vis) < 2 and len(self._data) >= 2:
            c.create_text(pl + cw // 2, pt + ch // 2,
                          text="No data in visible range\nright-click to reset view",
                          fill=_t("MUTED"), font=FONT_LABEL, anchor="center",
                          justify="center")


# ─────────────────────────────────────────────────────────────────────────────
#  POSITION MANAGER
# ─────────────────────────────────────────────────────────────────────────────

PM_COLS  = ["#",  "SYMBOL", "DIR", "ENTRY",  "CURR",  "SL",    "TP1",   "LOTS", "UNREAL P&L", "DURATION", "STATUS"]
PM_WIDTHS= [28,    72,       50,    80,        80,      80,       80,     52,      105,           88,         70]
PM_ROW_H = 24


class PositionManager(tk.Frame):
    """
    Shows open (and recently closed) positions.

    Backtest mode  — fed by _add_bt_position() / _close_bt_position() from
                     _process_result; no MT5 calls.
    Live mode      — background poller hits MT5 every LIVE_POLL_S seconds and
                     refreshes the table.  A ✕ close button on each row sends
                     a market-close order.

    Columns:
      #  SYMBOL  DIR  ENTRY  CURR  SL  TP1  LOTS  UNREAL P&L  DURATION  STATUS
    """

    LIVE_POLL_S  = 3
    MAX_CLOSED   = 50   # keep last N closed positions in the table

    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        _tag(self, "bg")

        # ── Toolbar ──────────────────────────────────────────────────────────
        toolbar = tk.Frame(self, bg=_t("BG3"), height=32)
        _tag(toolbar, "canvas_bg3")
        toolbar.pack(fill="x")
        toolbar.pack_propagate(False)

        self._mode_lbl = tk.Label(toolbar, text="BACKTEST", bg=_t("BG3"),
                                  fg=_t("MUTED"), font=("Courier New", 8, "bold"),
                                  padx=10)
        _tag(self._mode_lbl, "canvas_bg3", "muted")
        self._mode_lbl.pack(side="left", pady=6)

        self._summary_lbl = tk.Label(toolbar, text="No positions", bg=_t("BG3"),
                                     fg=_t("TEXT2"), font=FONT_TINY, padx=10)
        _tag(self._summary_lbl, "canvas_bg3", "text2")
        self._summary_lbl.pack(side="left")

        clear_btn = tk.Button(toolbar, text="CLEAR CLOSED", bg=_t("BG3"),
                              fg=_t("MUTED"), font=FONT_TINY, relief="flat",
                              cursor="hand2", padx=8,
                              command=self._clear_closed)
        _tag(clear_btn, "btn_normal")
        clear_btn.pack(side="right", padx=6, pady=4)

        # ── Header ───────────────────────────────────────────────────────────
        hdr = tk.Canvas(self, bg=_t("BG3"), height=26, highlightthickness=0)
        _tag(hdr, "canvas_bg3")
        hdr.pack(fill="x")
        self._hdr = hdr
        self._draw_header()

        sep = tk.Frame(self, bg=_t("BORDER"), height=1)
        _tag(sep, "border_line")
        sep.pack(fill="x")

        # ── Body canvas with scrollbar ────────────────────────────────────────
        body = tk.Frame(self, bg=_t("BG"))
        _tag(body, "bg")
        body.pack(fill="both", expand=True)

        self._cv = tk.Canvas(body, bg=_t("BG"), highlightthickness=0)
        _tag(self._cv, "canvas_w")
        self._sb = tk.Scrollbar(body, orient="vertical", command=self._cv.yview)
        _tag(self._sb, "scrollbar")
        self._cv.configure(yscrollcommand=self._sb.set)
        self._cv.pack(side="left", fill="both", expand=True)
        self._sb.pack(side="right", fill="y")

        self._cv.bind("<Configure>",  lambda e: self._redraw())
        self._cv.bind("<MouseWheel>", self._mouse_wheel)
        self._cv.bind("<Button-4>",   self._mouse_wheel)
        self._cv.bind("<Button-5>",   self._mouse_wheel)
        self._cv.bind("<Button-1>",   self._on_click)

        # ── State ─────────────────────────────────────────────────────────────
        # Each position dict:
        #   id, symbol, direction, entry, sl, tp1, tp2, tp3, lots,
        #   open_time, status ("OPEN"|"CLOSED"|"SL HIT"|"TP HIT"),
        #   close_price, close_time, source ("live"|"backtest")
        self._positions: List[dict]    = []
        self._live_mode: bool          = False
        self._config                   = None   # set by parent before live poll
        self._poll_after               = None
        self._next_id                  = 1
        self._pending_redraw: bool     = False

    # ── Public API ─────────────────────────────────────────────────────────────

    def set_mode(self, live: bool, config=None):
        self._live_mode = live
        self._config    = config
        self._mode_lbl.config(text="LIVE  MT5" if live else "BACKTEST")
        if live:
            self._start_live_poll()
        else:
            self._stop_live_poll()

    def reset(self):
        self._positions.clear()
        self._next_id = 1
        self._schedule_redraw()
        self._update_summary()

    def add_bt_position(self, r: dict):
        """Called from _process_result for each BUY/SELL signal in backtest."""
        direction = r.get("direction") or r.get("signal", "")
        if direction not in ("BUY", "SELL"):
            return

        entry       = r.get("entry") or 0.0
        pnl         = r.get("pnl")               # dollar P&L from simulation
        status      = r.get("status", "OPEN")    # "TP HIT" / "SL HIT" / "OPEN"
        close_price = r.get("trail_exit")        # prefer trail exit if present

        pos = {
            "id":          self._next_id,
            "symbol":      r.get("symbol", "XAUUSD"),
            "direction":   direction,
            "entry":       entry,
            "current":     close_price if close_price is not None else entry,
            "sl":          r.get("sl") or r.get("stop_loss") or 0.0,
            "tp1":         r.get("tp1") or 0.0,
            "lots":        r.get("lots") or r.get("lot_size") or 0.0,
            "open_time":   r.get("open_time") or r.get("time"),
            "status":      status,
            "close_price": close_price,
            "close_time":  r.get("time"),
            "source":      "backtest",
            "unreal":      pnl,
            "pnl_pts":     r.get("trail_pnl_pts"),
        }
        self._next_id += 1
        self._positions.append(pos)

        # Cull oldest closed if over limit
        closed = [p for p in self._positions if p["status"] != "OPEN"]
        if len(closed) > self.MAX_CLOSED:
            self._positions.remove(closed[0])
        self._schedule_redraw()
        self._update_summary()

    def recolour(self):
        self._hdr.configure(bg=_t("BG3"))
        self._draw_header()
        self._cv.configure(bg=_t("BG"))
        self._redraw()

    # ── Live polling ──────────────────────────────────────────────────────────

    def _start_live_poll(self):
        self._stop_live_poll()
        self._live_poll()

    def _stop_live_poll(self):
        if self._poll_after is not None:
            try:
                self.after_cancel(self._poll_after)
            except Exception:
                pass
            self._poll_after = None

    def _fetch_mt5_positions(self):
        """Fetch open positions from MT5 and refresh table (no scheduling)."""
        try:
            import MetaTrader5 as mt5
            raw = mt5.positions_get()
            if raw is None:
                raw = []
            magic = getattr(self._config, "MAGIC", 0) if self._config else 0
            tick_map = {}
            for p in raw:
                tick_map.setdefault(p.symbol, mt5.symbol_info_tick(p.symbol))

            live_ids = set()
            for p in raw:
                if magic and p.magic != magic:
                    continue
                live_ids.add(p.ticket)
                tick     = tick_map.get(p.symbol)
                curr     = (tick.bid if p.type == 0 else tick.ask) if tick else p.price_open
                unreal   = p.profit
                duration = _fmt_duration(
                    datetime.now(UTC_TZ) -
                    datetime.fromtimestamp(p.time, tz=UTC_TZ)
                )
                direction = "BUY" if p.type == 0 else "SELL"
                existing  = next((x for x in self._positions
                                  if x.get("ticket") == p.ticket), None)
                if existing:
                    existing["current"]  = curr
                    existing["unreal"]   = unreal
                    existing["duration"] = duration
                    existing["status"]   = "OPEN"
                else:
                    self._positions.append({
                        "id":        p.ticket,
                        "ticket":    p.ticket,
                        "symbol":    p.symbol,
                        "direction": direction,
                        "entry":     p.price_open,
                        "current":   curr,
                        "sl":        p.sl,
                        "tp1":       p.tp,
                        "lots":      p.volume,
                        "open_time": datetime.fromtimestamp(p.time, tz=NAIROBI_TZ),
                        "status":    "OPEN",
                        "close_price": None,
                        "close_time":  None,
                        "source":    "live",
                        "unreal":    unreal,
                        "duration":  duration,
                        "pnl_pts":   None,
                    })

            # Mark positions no longer in MT5 as closed
            for pos in self._positions:
                if pos.get("source") == "live" and pos.get("status") == "OPEN":
                    if pos.get("ticket") not in live_ids:
                        pos["status"] = "CLOSED"
                        pos["close_time"] = datetime.now(NAIROBI_TZ)

            self._schedule_redraw()
            self._update_summary()
        except Exception:
            pass

    def _live_poll(self):
        """Scheduled poller — fetches MT5 data then re-queues itself."""
        self._fetch_mt5_positions()
        self._poll_after = self.after(self.LIVE_POLL_S * 1000, self._live_poll)

    def _close_position(self, ticket: int):
        """Send a market close order for the given ticket."""
        try:
            import MetaTrader5 as mt5
            pos = mt5.positions_get(ticket=ticket)
            if not pos:
                return
            p    = pos[0]
            sym  = p.symbol
            info = mt5.symbol_info(sym)
            tick = mt5.symbol_info_tick(sym)
            if not info or not tick:
                return
            close_type  = mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY
            close_price = tick.bid            if p.type == 0 else tick.ask
            req = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       sym,
                "volume":       p.volume,
                "type":         close_type,
                "price":        close_price,
                "position":     ticket,          # <-- links order to the open position
                "deviation":    20,
                "magic":        p.magic,
                "comment":      "QUANTER_CLOSE",
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_IOC,
            }
            result = mt5.order_send(req)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                # Immediately mark closed in the local table; poller will confirm
                for pos_d in self._positions:
                    if pos_d.get("ticket") == ticket:
                        pos_d["status"]      = "CLOSED"
                        pos_d["close_time"]  = datetime.now(NAIROBI_TZ)
                        pos_d["close_price"] = close_price
                self._schedule_redraw()
                self._update_summary()
        except Exception:
            pass

    # ── Interaction ───────────────────────────────────────────────────────────

    def _on_click(self, event):
        if not self._live_mode:
            return
        W        = self._cv.winfo_width()
        yview    = self._cv.yview()
        n        = len(self._positions)
        total_h  = n * PM_ROW_H
        top_px   = int(yview[0] * total_h)
        click_y  = event.y + top_px
        row_idx  = click_y // PM_ROW_H
        if row_idx >= n:
            return
        pos = list(reversed(self._positions))[row_idx]   # newest first
        if pos.get("status") != "OPEN" or pos.get("source") != "live":
            return
        # Close button hit zone: last 30px of row
        if event.x >= W - 34:
            self._close_position(pos["ticket"])

    def _mouse_wheel(self, event):
        delta = -1 if (event.num == 5 or event.delta < 0) else 1
        self._cv.yview_scroll(-delta, "units")
        self._redraw()

    def _clear_closed(self):
        self._positions = [p for p in self._positions if p.get("status") == "OPEN"]
        self._schedule_redraw()
        self._update_summary()

    # ── Drawing ───────────────────────────────────────────────────────────────

    def _draw_header(self):
        self._hdr.delete("all")
        x = 4
        for head, w in zip(PM_COLS, PM_WIDTHS):
            self._hdr.create_text(x + 4, 13, text=head, anchor="w",
                                  fill=_t("MUTED"),
                                  font=("Courier New", 8, "bold"))
            x += w
        # Close column header (live only)
        self._hdr.create_text(x + 4, 13, text="CLOSE", anchor="w",
                              fill=_t("MUTED"), font=("Courier New", 8, "bold"))

    def _schedule_redraw(self):
        if not self._pending_redraw:
            self._pending_redraw = True
            self.after(30, self._do_redraw)

    def _do_redraw(self):
        self._pending_redraw = False
        self._redraw()

    def _redraw(self):
        c = self._cv
        c.delete("all")
        W = max(c.winfo_width(), 10)
        H = max(c.winfo_height(), 10)

        rows = list(reversed(self._positions))   # newest first
        n    = len(rows)
        if n == 0:
            c.create_text(W // 2, H // 2,
                          text="No positions yet",
                          fill=_t("MUTED"), font=FONT_LABEL, anchor="center")
            c.configure(scrollregion=(0, 0, W, H))
            return

        total_h = n * PM_ROW_H
        c.configure(scrollregion=(0, 0, W, max(total_h, H)))
        yview  = c.yview()
        top_px = int(yview[0] * total_h)
        bot_px = int(yview[1] * total_h)
        first  = max(0, top_px // PM_ROW_H)
        last   = min(n - 1, bot_px // PM_ROW_H + 1)

        for idx in range(first, last + 1):
            pos  = rows[idx]
            y0   = idx * PM_ROW_H - top_px
            y_c  = y0 + PM_ROW_H // 2

            status  = pos.get("status", "OPEN")
            is_open = (status == "OPEN")

            row_bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            c.create_rectangle(0, y0, W, y0 + PM_ROW_H, fill=row_bg, outline="")

            # Colour-code open/closed rows
            if not is_open:
                pnl_pts = pos.get("pnl_pts") or (pos.get("unreal") or 0)
                row_tint = _t("BG2")   # neutral for closed
            else:
                unreal  = pos.get("unreal", 0) or 0
                row_tint = row_bg

            direction = pos.get("direction", "")
            dir_col   = _t("GREEN") if direction == "BUY" else _t("RED")

            entry   = pos.get("entry",   0.0) or 0.0
            current = pos.get("current", entry) or entry
            sl      = pos.get("sl",      0.0) or 0.0
            tp1     = pos.get("tp1",     0.0) or 0.0
            lots    = pos.get("lots",    0.0) or 0.0

            # Unrealised P&L display
            if is_open:
                unreal = pos.get("unreal")
                if unreal is not None:
                    unreal_str = f"${unreal:+,.2f}"
                    unreal_col = _t("GREEN") if unreal >= 0 else _t("RED")
                else:
                    # Rough estimate: (current - entry) × 1 unit for backtest
                    diff = current - entry
                    if direction == "SELL":
                        diff = -diff
                    unreal_str = f"~{diff:+.2f}pt"
                    unreal_col = _t("GREEN") if diff >= 0 else _t("RED")
            else:
                pnl_pts = pos.get("pnl_pts")
                close_p = pos.get("close_price")
                if pnl_pts is not None:
                    unreal_str = f"{pnl_pts:+.1f}pt"
                    unreal_col = _t("GREEN") if pnl_pts >= 0 else _t("RED")
                elif close_p is not None:
                    diff = (close_p - entry) if direction == "BUY" else (entry - close_p)
                    unreal_str = f"{diff:+.2f}pt"
                    unreal_col = _t("GREEN") if diff >= 0 else _t("RED")
                else:
                    unreal_str, unreal_col = "—", _t("MUTED")

            # Duration
            open_time = pos.get("open_time")
            if is_open and open_time:
                try:
                    ot = open_time if isinstance(open_time, datetime) else \
                         open_time.to_pydatetime()
                    if ot.tzinfo is None:
                        ot = ot.replace(tzinfo=UTC_TZ)
                    dur_str = _fmt_duration(datetime.now(UTC_TZ) - ot)
                except Exception:
                    dur_str = pos.get("duration", "—")
            else:
                dur_str = pos.get("duration", "—")

            # Status colour
            sc_map = {
                "OPEN":    _t("ACCENT"),
                "CLOSED":  _t("MUTED"),
                "SL HIT":  _t("RED"),
                "TP HIT":  _t("GREEN"),
            }
            status_col = sc_map.get(status, _t("MUTED"))

            def _f(v, d=3):
                try: return f"{float(v):.{d}f}"
                except: return "—"

            cells = [
                (str(pos.get("id", "?")),        _t("TEXT2")),
                (str(pos.get("symbol", "—")),     _t("TEXT")),
                (direction,                        dir_col),
                (_f(entry),                        _t("TEXT")),
                (_f(current),                      dir_col if is_open else _t("MUTED")),
                (_f(sl),                           _t("RED")),
                (_f(tp1),                          _t("GREEN")),
                (_f(lots, 2),                      _t("ACCENT")),
                (unreal_str,                       unreal_col),
                (dur_str,                          _t("TEXT2")),
                (status,                           status_col),
            ]

            x = 4
            for (text, col), w in zip(cells, PM_WIDTHS):
                c.create_text(x + 4, y_c, text=str(text)[:14],
                              anchor="w", fill=col, font=FONT_SMALL)
                x += w

            # Live close button
            if self._live_mode and is_open and pos.get("source") == "live":
                btn_x = W - 32
                btn_y = y0 + 4
                c.create_rectangle(btn_x, btn_y, btn_x + 26, y0 + PM_ROW_H - 4,
                                   fill=_t("RED"), outline="")
                c.create_text(btn_x + 13, y_c, text="✕",
                              fill=_t("BG"), font=("Courier New", 9, "bold"),
                              anchor="center")

            # Open row accent bar on left edge
            if is_open:
                c.create_rectangle(0, y0 + 2, 3, y0 + PM_ROW_H - 2,
                                   fill=dir_col, outline="")

    def _update_summary(self):
        open_   = sum(1 for p in self._positions if p.get("status") == "OPEN")
        closed_ = [p for p in self._positions if p.get("status") != "OPEN"]
        wins    = sum(1 for p in closed_ if p.get("status") == "TP HIT")
        losses  = sum(1 for p in closed_ if p.get("status") == "SL HIT")
        net_pnl = sum(p.get("unreal") or 0.0 for p in closed_ if p.get("source") == "backtest")
        pnl_str = f"   Net ${net_pnl:+,.2f}" if net_pnl != 0.0 else ""
        wr_str  = f"   WR {wins/(wins+losses)*100:.0f}%" if (wins + losses) > 0 else ""
        self._summary_lbl.config(
            text=f"Open: {open_}   Closed: {len(closed_)}   W:{wins} L:{losses}{wr_str}{pnl_str}"
        )


def _fmt_duration(td) -> str:
    """Format a timedelta as '2d 3h', '45m', '30s' etc."""
    try:
        total_s = int(td.total_seconds())
        if total_s < 0:
            return "—"
        d, rem  = divmod(total_s, 86400)
        h, rem  = divmod(rem, 3600)
        m, s    = divmod(rem, 60)
        if d:
            return f"{d}d {h}h"
        if h:
            return f"{h}h {m}m"
        if m:
            return f"{m}m"
        return f"{s}s"
    except Exception:
        return "—"

class QuanterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("QUANTER  //  XAUUSD ICT·SMC")
        self.geometry("1420x840")
        self.minsize(1080, 660)
        self.resizable(True, True)

        self._q           = queue.Queue()
        self._run_thread: Optional[threading.Thread] = None
        self._stop_flag   = threading.Event()

        self._results:    List[dict] = []
        self._wins        = 0
        self._losses      = 0
        self._sim_balance = 10_000.0
        self._start_bal   = 10_000.0

        # Funded drawdown tracking
        self._daily_start_bal  = 10_000.0   # reset each trading day
        self._last_day_checked: Optional[date] = None

        self._theme_name = tk.StringVar(value="Dark")

        self.configure(bg=_t("BG"))
        self._build_ui()
        self._poll_queue()

    # ─────────────────────────────────────────────────────────────────────────
    #  UI SKELETON
    # ─────────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        # Top bar
        top = tk.Frame(self, bg=_t("BG"), height=46)
        _tag(top, "bg")
        top.pack(fill="x", side="top")
        top.pack_propagate(False)

        title_lbl = tk.Label(top, text="◈ QUANTER", bg=_t("BG"), fg=_t("ACCENT"),
                             font=("Courier New", 15, "bold"), padx=16)
        _tag(title_lbl, "bg", "accent")
        title_lbl.pack(side="left", pady=8)

        # ── Symbol pill switcher ──────────────────────────────────────────────
        self._symbol_var = tk.StringVar(value="XAUUSD")
        self._symbol_btns: dict = {}

        pill_frame = tk.Frame(top, bg=_t("BG"))
        _tag(pill_frame, "bg")
        pill_frame.pack(side="left", padx=(4, 0))

        _SYMBOL_ORDER = ["XAUUSD", "BTCUSD", "EURUSD", "USDJPY", "GBPUSD"]

        def _make_pill(sym: str):
            is_primary = (sym == "XAUUSD")
            btn = tk.Button(
                pill_frame, text=sym,
                bg=_t("ACCENT") if is_primary else _t("BG3"),
                fg=_t("BG")     if is_primary else _t("TEXT2"),
                font=("Courier New", 7, "bold"),
                relief="flat", padx=6, pady=2,
                cursor="hand2", bd=0,
                command=lambda s=sym: self._switch_symbol(s),
            )
            _tag(btn, "symbol_pill_active" if is_primary else "symbol_pill")
            btn.pack(side="left", padx=2, pady=8)
            self._symbol_btns[sym] = btn

        for sym in _SYMBOL_ORDER:
            _make_pill(sym)

        # Subtitle reflects active symbol
        self._subtitle_var = tk.StringVar(value="XAUUSD  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        sub_lbl = tk.Label(top, textvariable=self._subtitle_var,
                           bg=_t("BG"), fg=_t("MUTED"), font=FONT_LABEL)
        _tag(sub_lbl, "bg", "muted")
        sub_lbl.pack(side="left", padx=(8, 0))

        # Session badge
        self._session_var = tk.StringVar(value="")
        self._session_lbl = tk.Label(top, textvariable=self._session_var,
                                     bg=_t("BG"), fg=_t("ACCENT"),
                                     font=("Courier New", 9, "bold"), padx=10)
        _tag(self._session_lbl, "bg")
        self._session_lbl.pack(side="left", padx=(16, 0))
        self._tick_session()

        # Theme selector
        theme_frame = tk.Frame(top, bg=_t("BG"))
        _tag(theme_frame, "bg")
        theme_frame.pack(side="right", padx=14, pady=6)
        theme_lbl = tk.Label(theme_frame, text="THEME:", bg=_t("BG"),
                              fg=_t("MUTED"), font=FONT_TINY)
        _tag(theme_lbl, "bg", "muted")
        theme_lbl.pack(side="left")
        self._theme_radios = []
        for name in THEMES:
            rb = tk.Radiobutton(
                theme_frame, text=name, variable=self._theme_name, value=name,
                bg=_t("BG"), fg=_t("TEXT2"), selectcolor=_t("BG3"),
                activebackground=_t("BG"), activeforeground=_t("ACCENT"),
                font=FONT_TINY, indicatoron=True, bd=0, relief="flat",
                command=self._switch_theme,
            )
            _tag(rb, "radio_w")
            rb.pack(side="left", padx=4)
            self._theme_radios.append(rb)

        self._clock_var = tk.StringVar(value="")
        clock_lbl = tk.Label(top, textvariable=self._clock_var, bg=_t("BG"),
                             fg=_t("TEXT2"), font=FONT_LABEL, padx=12)
        _tag(clock_lbl, "bg", "text2")
        clock_lbl.pack(side="right")
        self._tick_clock()

        sep = tk.Frame(self, bg=_t("BORDER"), height=1)
        _tag(sep, "border_line")
        sep.pack(fill="x")

        body = tk.Frame(self, bg=_t("BG"))
        _tag(body, "bg")
        body.pack(fill="both", expand=True)

        self._build_left(body)
        self._build_right(body)
        self._build_center(body)

    def _switch_theme(self):
        """Apply new theme palette in-place — no widget rebuild needed."""
        apply_theme(self._theme_name.get())
        _recolour_tree(self)
        self._feed.recolour()
        self._equity_chart.recolour()
        self._pos_manager.recolour()
        for rb in self._theme_radios:
            try:
                rb.configure(bg=_t("BG"), fg=_t("TEXT2"), selectcolor=_t("BG3"),
                             activebackground=_t("BG"), activeforeground=_t("ACCENT"))
            except tk.TclError:
                pass
        # Re-apply pill colours so active/inactive contrast survives theme change
        active_sym = self._symbol_var.get()
        for s, btn in self._symbol_btns.items():
            active = (s == active_sym)
            try:
                btn.config(
                    bg=_t("ACCENT") if active else _t("BG3"),
                    fg=_t("BG")     if active else _t("TEXT2"),
                )
            except tk.TclError:
                pass

    # ─────────────────────────────────────────────────────────────────────────
    #  LEFT PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_left(self, parent):
        lf = tk.Frame(parent, bg=_t("BG2"), width=278)
        _tag(lf, "bg2")
        lf.pack(side="left", fill="y", padx=(10, 0), pady=10)
        lf.pack_propagate(False)

        ic = tk.Canvas(lf, bg=_t("BG2"), highlightthickness=0)
        _tag(ic, "canvas_bg2")
        sb = tk.Scrollbar(lf, orient="vertical", command=ic.yview)
        _tag(sb, "scrollbar")
        self._left_inner = tk.Frame(ic, bg=_t("BG2"))
        _tag(self._left_inner, "bg2")
        self._left_inner.bind("<Configure>",
            lambda e: ic.configure(scrollregion=ic.bbox("all")))
        _left_win = ic.create_window((0, 0), window=self._left_inner, anchor="nw")
        ic.configure(yscrollcommand=sb.set)
        # Keep inner frame stretched to the full canvas width
        ic.bind("<Configure>",
            lambda e: ic.itemconfigure(_left_win, width=e.width))
        ic.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def _on_mw(event):
            delta = -1 if (getattr(event, "num", 0) == 5 or
                           getattr(event, "delta", 1) < 0) else 1
            ic.yview_scroll(-delta, "units")
        for widget in (ic, self._left_inner):
            widget.bind("<MouseWheel>", _on_mw)
            widget.bind("<Button-4>",   _on_mw)
            widget.bind("<Button-5>",   _on_mw)

        inner = self._left_inner

        # ── Accordion section helper ──────────────────────────────────────────
        # Matches the Adobe-style collapsed/expanded panel pattern.
        # Returns (body_frame, toggle_fn) so callers can populate the body
        # and optionally keep a reference to toggle programmatically.
        def accordion(title: str, expanded: bool = True):
            state   = {"open": expanded}
            header  = tk.Frame(inner, bg=_t("BG3"), cursor="hand2")
            _tag(header, "bg3")
            header.pack(fill="x", padx=6, pady=(6, 0))

            arrow_lbl = tk.Label(
                header,
                text="▼" if expanded else "▶",
                bg=_t("BG3"), fg=_t("ACCENT"),
                font=("Courier New", 8, "bold"), padx=4,
            )
            _tag(arrow_lbl, "bg3", "accent")
            arrow_lbl.pack(side="left")

            title_lbl = tk.Label(
                header, text=title,
                bg=_t("BG3"), fg=_t("MUTED"),
                font=("Courier New", 8, "bold"),
            )
            _tag(title_lbl, "bg3", "muted")
            title_lbl.pack(side="left", pady=4)

            body = tk.Frame(inner, bg=_t("BG2"))
            _tag(body, "bg2")
            if expanded:
                body.pack(after=header, fill="x", padx=6, pady=(0, 2))
            else:
                body.pack_forget()

            def toggle(_evt=None, _body=body, _header=header, _arrow=arrow_lbl, _s=state):
                _s["open"] = not _s["open"]
                if _s["open"]:
                    _body.pack(after=_header, fill="x", padx=6, pady=(0, 2))
                    _arrow.config(text="▼")
                else:
                    _body.pack_forget()
                    _arrow.config(text="▶")
                inner.update_idletasks()
                ic.configure(scrollregion=ic.bbox("all"))

            for w in (header, arrow_lbl, title_lbl):
                w.bind("<Button-1>", toggle)

            return body, toggle

        # ── MODE ──────────────────────────────────────────────────────────────
        sec_mode, _ = accordion("MODE", expanded=True)
        self._mode = tk.StringVar(value="scalp")
        for val, lbl_txt, desc in [
            ("swing",  "SWING",  "M5 entry · H4 HTF"),
            ("scalp",  "SCALP",  "M1 entry · M15 HTF"),
            ("funded", "FUNDED", "Prop-firm · DD-guarded"),
        ]:
            row = tk.Frame(sec_mode, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            rb = tk.Radiobutton(row, text=lbl_txt, variable=self._mode, value=val,
                                bg=_t("BG2"), fg=_t("TEXT"), selectcolor=_t("BG3"),
                                activebackground=_t("BG2"), activeforeground=_t("ACCENT"),
                                font=("Courier New", 9, "bold"), indicatoron=True,
                                bd=0, relief="flat",
                                command=self._on_mode_change)
            _tag(rb, "radio_w")
            rb.pack(side="left")
            desc_lbl = tk.Label(row, text=desc, bg=_t("BG2"), fg=_t("MUTED"),
                                font=FONT_TINY)
            _tag(desc_lbl, "bg2", "muted")
            desc_lbl.pack(side="left", padx=6)

        # ── RISK ──────────────────────────────────────────────────────────────
        sec_risk, _ = accordion("RISK  PER  TRADE", expanded=True)
        self._risk_var = tk.DoubleVar(value=0.75)
        rrow = tk.Frame(sec_risk, bg=_t("BG2"))
        _tag(rrow, "bg2")
        rrow.pack(fill="x", padx=10, pady=(4, 0))
        self._risk_lbl = tk.Label(rrow, text="0.75%", bg=_t("BG2"),
                                  fg=_t("ACCENT"), font=("Courier New", 14, "bold"), width=7)
        _tag(self._risk_lbl, "bg2", "accent")
        self._risk_lbl.pack(side="right")
        rlbl = tk.Label(rrow, text="Risk/trade:", bg=_t("BG2"), fg=_t("TEXT2"),
                        font=FONT_LABEL)
        _tag(rlbl, "bg2", "text2")
        rlbl.pack(side="left")
        risk_scale = tk.Scale(sec_risk, from_=0.1, to=3.0, resolution=0.05,
                              orient="horizontal", variable=self._risk_var,
                              bg=_t("BG2"), fg=_t("TEXT"), troughcolor=_t("BG3"),
                              highlightthickness=0, bd=0, showvalue=False, length=256,
                              command=lambda v: self._risk_lbl.config(text=f"{float(v):.2f}%"))
        _tag(risk_scale, "scale_w")
        risk_scale.pack(padx=10, pady=(2, 4))

        # Funded drawdown info (inside risk section, shown only in funded mode)
        self._funded_frame = tk.Frame(sec_risk, bg=_t("BG2"))
        _tag(self._funded_frame, "bg2")
        self._funded_frame.pack(fill="x", padx=10, pady=2)
        funded_note = (
            "  Daily DD limit:    < 5%\n"
            "  Alltime DD limit: < 10%\n"
            "  Risk auto-set to  0.5%"
        )
        self._funded_lbl = tk.Label(
            self._funded_frame, text=funded_note, bg=_t("BG2"),
            fg=_t("YELLOW"), font=FONT_TINY, justify="left", padx=4)
        _tag(self._funded_lbl, "bg2", "yellow")
        self._funded_lbl.pack(anchor="w")
        self._funded_frame.pack_forget()   # shown only in funded mode

        # ── EXECUTION ─────────────────────────────────────────────────────────
        sec_exec, _ = accordion("EXECUTION", expanded=True)
        self._autoex = tk.BooleanVar(value=False)
        chk = tk.Checkbutton(sec_exec, text="Auto-execute live orders",
                             variable=self._autoex, bg=_t("BG2"), fg=_t("TEXT"),
                             selectcolor=_t("BG3"), activebackground=_t("BG2"),
                             activeforeground=_t("ACCENT"), font=FONT_LABEL)
        _tag(chk, "check_w")
        chk.pack(anchor="w", padx=12, pady=(6, 2))

        # ── Session filter toggle ─────────────────────────────────────────────
        # ON  = only trade Mon–Fri 06:00–22:00 UTC (recommended)
        # OFF = trade 24/7 (weekend gaps, overnight risk — use with caution)
        self._session_filter_on = tk.BooleanVar(value=True)

        sf_row = tk.Frame(sec_exec, bg=_t("BG2"))
        _tag(sf_row, "bg2")
        sf_row.pack(fill="x", padx=10, pady=(2, 6))

        sf_lbl = tk.Label(sf_row, text="Session filter:", bg=_t("BG2"),
                          fg=_t("TEXT2"), font=FONT_LABEL)
        _tag(sf_lbl, "bg2", "text2")
        sf_lbl.pack(side="left")

        self._sf_status_lbl = tk.Label(
            sf_row, text="ON", bg=_t("BG2"),
            fg=_t("GREEN"), font=("Courier New", 9, "bold"), width=4
        )
        _tag(self._sf_status_lbl, "bg2")
        self._sf_status_lbl.pack(side="left", padx=(6, 2))

        self._sf_btn = tk.Button(
            sf_row,
            text="DAYTIME ONLY",
            bg=_t("GREEN"), fg=_t("BG"),
            font=("Courier New", 8, "bold"),
            relief="flat", padx=8, pady=3,
            cursor="hand2", bd=0,
            command=self._toggle_session_filter,
        )
        _tag(self._sf_btn, "btn_normal")
        self._sf_btn.pack(side="left", padx=(0, 4))

        sf_hint = tk.Label(
            sf_row,
            text="Mon–Fri 06–22 UTC",
            bg=_t("BG2"), fg=_t("MUTED"), font=FONT_TINY,
        )
        _tag(sf_hint, "bg2", "muted")
        sf_hint.pack(side="left")

        # ── DATA SOURCE ───────────────────────────────────────────────────────
        sec_data, _ = accordion("DATA  SOURCE", expanded=True)
        self._data_src = tk.StringVar(value="mt5")
        for val, lbl_txt in [("mt5", "MT5 Live"), ("file", "File / CSV")]:
            row = tk.Frame(sec_data, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            rb = tk.Radiobutton(row, text=lbl_txt, variable=self._data_src, value=val,
                                bg=_t("BG2"), fg=_t("TEXT"), selectcolor=_t("BG3"),
                                activebackground=_t("BG2"), activeforeground=_t("ACCENT"),
                                font=FONT_LABEL, indicatoron=True, bd=0, relief="flat",
                                command=self._on_datasrc_change)
            _tag(rb, "radio_w")
            rb.pack(side="left")

        self._file_row = tk.Frame(sec_data, bg=_t("BG2"))
        _tag(self._file_row, "bg2")
        self._file_row.pack(fill="x", padx=10, pady=2)
        self._data_dir_var = tk.StringVar(value="")
        dir_entry = tk.Entry(self._file_row, textvariable=self._data_dir_var,
                             bg=_t("BG3"), fg=_t("TEXT2"), font=FONT_TINY,
                             relief="flat", width=20, state="readonly",
                             readonlybackground=_t("BG3"),
                             highlightthickness=1,
                             highlightbackground=_t("BORDER"))
        _tag(dir_entry, "entry_w")
        dir_entry.pack(side="left", fill="x", expand=True)
        browse_btn = tk.Button(self._file_row, text="Browse",
                               bg=_t("BG3"), fg=_t("ACCENT2"),
                               relief="flat", font=FONT_TINY, cursor="hand2",
                               command=self._browse_data_dir)
        _tag(browse_btn, "btn_normal")
        browse_btn.pack(side="left", padx=(4, 0))
        self._file_row.pack_forget()  # hidden by default

        # ── CONTROL ───────────────────────────────────────────────────────────
        sec_ctrl, _ = accordion("CONTROL", expanded=True)
        self._btn_live = self._btn(sec_ctrl, "▶  START LIVE",   _t("GREEN"),   self._start_live)
        self._btn_bt   = self._btn(sec_ctrl, "⏮  RUN BACKTEST", _t("ACCENT2"), self._start_backtest)
        self._btn_stop = self._btn(sec_ctrl, "■  STOP",          _t("RED"),     self._stop)
        self._btn_clr_cache = self._btn(sec_ctrl, "🗑  CLEAR DATA CACHE", _t("MUTED"),
                                        self._clear_bt_cache)
        for b in [self._btn_live, self._btn_bt, self._btn_stop, self._btn_clr_cache]:
            b.pack(fill="x", padx=10, pady=2)
        self._btn_stop.config(state="disabled")
        self._cache_lbl = tk.Label(sec_ctrl, text="Cache: empty", bg=_t("BG2"),
                                   fg=_t("MUTED"), font=FONT_TINY)
        _tag(self._cache_lbl, "bg2", "muted")
        self._cache_lbl.pack(anchor="w", padx=14, pady=(0, 4))

        # ── BACKTEST WINDOW ───────────────────────────────────────────────────
        sec_bt, _ = accordion("BACKTEST  WINDOW", expanded=True)
        self._bt_start = tk.StringVar(value="2025-01-01")
        self._bt_end   = tk.StringVar(value="2025-06-01")
        for lbl_txt, var in [("Start:", self._bt_start), ("End:", self._bt_end)]:
            row = tk.Frame(sec_bt, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            lbl = tk.Label(row, text=lbl_txt, bg=_t("BG2"), fg=_t("TEXT2"),
                           font=FONT_LABEL, width=8, anchor="w")
            _tag(lbl, "bg2", "text2")
            lbl.pack(side="left")
            _date_entry(row, var, var.get()).pack(side="left")

        # ── SIMULATION PARAMETERS ─────────────────────────────────────────────
        sec_sim, _ = accordion("SIMULATION  PARAMETERS", expanded=False)

        def _entry(parent_row, default, fg_key="ACCENT", w=12):
            e = tk.Entry(parent_row, bg=_t("BG3"), fg=_t(fg_key),
                         font=FONT_LABEL, insertbackground=_t("ACCENT"),
                         relief="flat", width=w,
                         highlightthickness=1,
                         highlightbackground=_t("BORDER"),
                         highlightcolor=_t(fg_key))
            _tag(e, "entry_w")
            e.insert(0, default)
            return e

        def _optmenu(parent_row, var, choices):
            om = tk.OptionMenu(parent_row, var, *choices)
            om.config(bg=_t("BG3"), fg=_t("TEXT"), relief="flat", font=FONT_LABEL,
                      highlightthickness=0, bd=0, width=9,
                      activebackground=_t("BORDER"), activeforeground=_t("ACCENT"))
            om["menu"].config(bg=_t("BG3"), fg=_t("TEXT"), font=FONT_LABEL,
                              activebackground=_t("BORDER"), activeforeground=_t("ACCENT"))
            _tag(om, "optmenu")
            return om

        def labeled_row(parent, label_text, widget_factory):
            row = tk.Frame(parent, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            lbl = tk.Label(row, text=label_text, bg=_t("BG2"), fg=_t("TEXT2"),
                           font=FONT_LABEL, width=8, anchor="w")
            _tag(lbl, "bg2", "text2")
            lbl.pack(side="left")
            w = widget_factory(row)
            if w is not None:
                w.pack(side="left", fill="x", expand=True)
            return row

        def bal_factory(r):
            self._bal_entry = _entry(r, "10000", "ACCENT", w=14)
            return self._bal_entry
        labeled_row(sec_sim, "Bal $:", bal_factory)

        # Pepperstone leverage options per asset class:
        #   Forex majors (EURUSD, USDJPY, GBPUSD) → up to 1:500 (ASIC/FSCA)
        #   Metals / commodities (XAUUSD)          → up to 1:200
        #   Crypto CFDs (BTCUSD)                   → up to 1:10
        _PEPPER_LEV = {
            "XAUUSD": ["1:10", "1:20", "1:50", "1:100", "1:200"],
            "BTCUSD": ["1:2",  "1:5",  "1:10"],
            "EURUSD": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:500"],
            "USDJPY": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:500"],
            "GBPUSD": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:500"],
        }
        _PEPPER_LEV_DEFAULT = {
            "XAUUSD": "1:100",
            "BTCUSD": "1:5",
            "EURUSD": "1:100",
            "USDJPY": "1:100",
            "GBPUSD": "1:100",
        }

        self._lev_var  = tk.StringVar(value="1:100")
        self._lev_menu = None   # reference kept so we can rebuild choices

        def _rebuild_lev_menu(sym: str):
            choices = _PEPPER_LEV.get(sym, _PEPPER_LEV["XAUUSD"])
            default = _PEPPER_LEV_DEFAULT.get(sym, "1:100")
            self._lev_var.set(default)
            if self._lev_menu is not None:
                menu = self._lev_menu["menu"]
                menu.delete(0, "end")
                for c in choices:
                    menu.add_command(label=c,
                                     command=lambda v=c: self._lev_var.set(v))

        self._rebuild_lev_menu = _rebuild_lev_menu   # expose for _switch_symbol

        def _lev_factory(r):
            init_sym     = self._symbol_var.get()
            init_choices = _PEPPER_LEV.get(init_sym, _PEPPER_LEV["XAUUSD"])
            om = _optmenu(r, self._lev_var, init_choices)
            self._lev_menu = om
            return om

        lev_row = labeled_row(sec_sim, "Leverage:", _lev_factory)

        # Note label explaining Pepperstone caps
        lev_note = tk.Label(sec_sim,
                            text="  Pepperstone: metals 1:200 · forex 1:500 · crypto 1:10",
                            bg=_t("BG2"), fg=_t("MUTED"), font=FONT_TINY, anchor="w")
        _tag(lev_note, "bg2", "muted")
        lev_note.pack(fill="x", padx=10, pady=(0, 2))

        self._tp_var = tk.StringVar(value="Trail")
        labeled_row(sec_sim, "TP target:", lambda r: _optmenu(r, self._tp_var,
                    ["Trail", "TP1", "TP2", "TP3"]))

        # ── WIN RATE ASSUMPTION ───────────────────────────────────────────────
        sec_wr, _ = accordion("WIN  RATE  ASSUMPTION", expanded=False)
        wr_row = tk.Frame(sec_wr, bg=_t("BG2"))
        _tag(wr_row, "bg2")
        wr_row.pack(fill="x", padx=10, pady=(4, 0))
        wr_lbl = tk.Label(wr_row, text="Assumed WR:", bg=_t("BG2"), fg=_t("TEXT2"),
                          font=FONT_LABEL)
        _tag(wr_lbl, "bg2", "text2")
        wr_lbl.pack(side="left")
        self._wr_var = tk.IntVar(value=55)
        self._wr_lbl = tk.Label(wr_row, text="55%", bg=_t("BG2"),
                                fg=_t("ACCENT2"), font=("Courier New", 10, "bold"), width=5)
        _tag(self._wr_lbl, "bg2", "accent2")
        self._wr_lbl.pack(side="right")
        wr_scale = tk.Scale(sec_wr, from_=30, to=80, resolution=5,
                            orient="horizontal", variable=self._wr_var,
                            bg=_t("BG2"), fg=_t("TEXT"), troughcolor=_t("BG3"),
                            highlightthickness=0, bd=0, showvalue=False, length=256,
                            command=lambda v: self._wr_lbl.config(text=f"{int(float(v))}%"))
        _tag(wr_scale, "scale_w")
        wr_scale.pack(padx=10, pady=(2, 4))

        # ── TRAILING STOP ─────────────────────────────────────────────────────
        sec_trail, _ = accordion("TRAILING  STOP  (pts)", expanded=False)
        for lbl_txt, attr, default, hint in [
            ("Gap:", "_trail_gap", "500", "distance"),
            ("Act:", "_trail_act", "100", "activation"),
        ]:
            row = tk.Frame(sec_trail, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            l = tk.Label(row, text=lbl_txt, bg=_t("BG2"), fg=_t("TEXT2"),
                         font=FONT_LABEL, width=8, anchor="w")
            _tag(l, "bg2", "text2")
            l.pack(side="left")
            e = _entry(row, default, "ACCENT2", w=7)
            e.pack(side="left")
            h = tk.Label(row, text=hint, bg=_t("BG2"), fg=_t("MUTED"), font=FONT_TINY)
            _tag(h, "bg2", "muted")
            h.pack(side="left", padx=4)
            setattr(self, attr, e)

        # ── LARGE ACCOUNT NOTE ────────────────────────────────────────────────
        sec_note, _ = accordion("LARGE  ACCOUNT  NOTE", expanded=False)
        note = (
            "Accounts > $1M:\n"
            "  • Check broker lot limits\n"
            "  • Use 0.25–0.5% risk\n"
            "  • Split across sub-accounts\n"
            "  • Lot sizing scales automatically"
        )
        note_lbl = tk.Label(sec_note, text=note, bg=_t("BG2"), fg=_t("MUTED"),
                            font=FONT_TINY, justify="left", wraplength=256,
                            padx=12, pady=4)
        _tag(note_lbl, "bg2", "muted")
        note_lbl.pack(anchor="w")

        self._status_var = tk.StringVar(value="IDLE")
        self._status_lbl = tk.Label(inner, textvariable=self._status_var,
                                    bg=_t("BG2"), fg=_t("MUTED"), font=FONT_LABEL)
        _tag(self._status_lbl, "bg2", "muted")
        self._status_lbl.pack(pady=8)

    # ─────────────────────────────────────────────────────────────────────────
    #  RIGHT PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_right(self, parent):
        rf = tk.Frame(parent, bg=_t("BG2"), width=230)
        _tag(rf, "bg2")
        rf.pack(side="right", fill="y", padx=(0, 10), pady=10)
        rf.pack_propagate(False)

        # ── Scrollable canvas (mirrors left panel) ────────────────────────────
        rc = tk.Canvas(rf, bg=_t("BG2"), highlightthickness=0)
        _tag(rc, "canvas_bg2")
        rsb = tk.Scrollbar(rf, orient="vertical", command=rc.yview)
        _tag(rsb, "scrollbar")
        self._right_inner = tk.Frame(rc, bg=_t("BG2"))
        _tag(self._right_inner, "bg2")
        self._right_inner.bind("<Configure>",
            lambda e: rc.configure(scrollregion=rc.bbox("all")))
        _right_win = rc.create_window((0, 0), window=self._right_inner, anchor="nw")
        rc.configure(yscrollcommand=rsb.set)
        # Keep inner frame stretched to the full canvas width
        rc.bind("<Configure>",
            lambda e: rc.itemconfigure(_right_win, width=e.width))
        rc.pack(side="left", fill="both", expand=True)
        rsb.pack(side="right", fill="y")

        def _on_mw(event):
            delta = -1 if (getattr(event, "num", 0) == 5 or
                           getattr(event, "delta", 1) < 0) else 1
            rc.yview_scroll(-delta, "units")
        for widget in (rc, self._right_inner):
            widget.bind("<MouseWheel>", _on_mw)
            widget.bind("<Button-4>",   _on_mw)
            widget.bind("<Button-5>",   _on_mw)

        inner = self._right_inner

        # ── Accordion helper (same pattern as left panel) ─────────────────────
        def accordion(title: str, expanded: bool = True):
            state  = {"open": expanded}
            header = tk.Frame(inner, bg=_t("BG3"), cursor="hand2")
            _tag(header, "bg3")
            header.pack(fill="x", padx=6, pady=(6, 0))

            arrow_lbl = tk.Label(
                header,
                text="▼" if expanded else "▶",
                bg=_t("BG3"), fg=_t("ACCENT"),
                font=("Courier New", 8, "bold"), padx=4,
            )
            _tag(arrow_lbl, "bg3", "accent")
            arrow_lbl.pack(side="left")

            title_lbl = tk.Label(
                header, text=title,
                bg=_t("BG3"), fg=_t("MUTED"),
                font=("Courier New", 8, "bold"),
            )
            _tag(title_lbl, "bg3", "muted")
            title_lbl.pack(side="left", pady=4)

            body = tk.Frame(inner, bg=_t("BG2"))
            _tag(body, "bg2")
            if expanded:
                body.pack(after=header, fill="x", padx=6, pady=(0, 2))
            else:
                body.pack_forget()

            def toggle(_evt=None, _body=body, _header=header, _arrow=arrow_lbl, _s=state):
                _s["open"] = not _s["open"]
                if _s["open"]:
                    _body.pack(after=_header, fill="x", padx=6, pady=(0, 2))
                    _arrow.config(text="▼")
                else:
                    _body.pack_forget()
                    _arrow.config(text="▶")
                inner.update_idletasks()
                rc.configure(scrollregion=rc.bbox("all"))

            for w in (header, arrow_lbl, title_lbl):
                w.bind("<Button-1>", toggle)

            return body, toggle

        # stat() now packs into whichever body frame is passed
        def stat(parent, label, var, col=None, fs=18):
            f = tk.Frame(parent, bg=_t("BG3"))
            _tag(f, "stat_box")
            f.pack(fill="x", padx=10, pady=4)
            l1 = tk.Label(f, text=label, bg=_t("BG3"), fg=_t("MUTED"), font=FONT_TINY)
            _tag(l1, "stat_box", "muted")
            l1.pack(anchor="w", padx=8, pady=(5, 0))
            l2 = tk.Label(f, textvariable=var, bg=_t("BG3"),
                          fg=col or _t("TEXT"),
                          font=("Courier New", fs, "bold"))
            _tag(l2, "stat_box")
            l2.pack(anchor="w", padx=8, pady=(0, 5))
            return l2

        # ── STATISTICS ────────────────────────────────────────────────────────
        sec_stats, _ = accordion("STATISTICS", expanded=True)
        self._v_cycles = tk.StringVar(value="0")
        self._v_trades = tk.StringVar(value="0")
        self._v_wr     = tk.StringVar(value="—")
        self._v_mode   = tk.StringVar(value="SCALP")
        stat(sec_stats, "CYCLES SCANNED", self._v_cycles, _t("ACCENT2"))
        stat(sec_stats, "TRADE SIGNALS",  self._v_trades, _t("ACCENT"))
        stat(sec_stats, "WIN RATE",       self._v_wr,     _t("GREEN"))
        stat(sec_stats, "MODE",           self._v_mode,   _t("TEXT"), fs=14)

        # ── FUNDED DRAWDOWN ───────────────────────────────────────────────────
        sec_dd, _ = accordion("FUNDED  DRAWDOWN", expanded=True)
        self._funded_gauge_frame = tk.Frame(sec_dd, bg=_t("BG3"))
        _tag(self._funded_gauge_frame, "stat_box")
        self._funded_gauge_frame.pack(fill="x", padx=10, pady=4)

        self._v_daily_dd   = tk.StringVar(value="—")
        self._v_alltime_dd = tk.StringVar(value="—")
        self._v_dd_status  = tk.StringVar(value="OK")

        for lbl_txt, var, col in [
            ("DAILY DD",   self._v_daily_dd,   _t("YELLOW")),
            ("ALLTIME DD", self._v_alltime_dd,  _t("RED")),
            ("STATUS",     self._v_dd_status,   _t("GREEN")),
        ]:
            row = tk.Frame(self._funded_gauge_frame, bg=_t("BG3"))
            _tag(row, "stat_box")
            row.pack(fill="x", padx=8, pady=2)
            l1 = tk.Label(row, text=lbl_txt, bg=_t("BG3"), fg=_t("MUTED"),
                          font=FONT_TINY, width=12, anchor="w")
            _tag(l1, "stat_box", "muted")
            l1.pack(side="left")
            l2 = tk.Label(row, textvariable=var, bg=_t("BG3"),
                          fg=col, font=("Courier New", 9, "bold"))
            _tag(l2, "stat_box")
            l2.pack(side="left")

        # ── BACKTEST P&L ──────────────────────────────────────────────────────
        sec_pnl, _ = accordion("BACKTEST  P&L", expanded=True)
        self._v_start = tk.StringVar(value="—")
        self._v_final = tk.StringVar(value="—")
        self._v_pnl   = tk.StringVar(value="—")
        self._v_pct   = tk.StringVar(value="—")
        stat(sec_pnl, "START BAL",  self._v_start, _t("TEXT2"), fs=12)
        stat(sec_pnl, "FINAL BAL",  self._v_final, _t("ACCENT"), fs=15)
        stat(sec_pnl, "NET P&L",    self._v_pnl,   _t("GREEN"),  fs=15)
        stat(sec_pnl, "RETURN %",   self._v_pct,   _t("YELLOW"), fs=13)

        wl = tk.Frame(sec_pnl, bg=_t("BG3"))
        _tag(wl, "stat_box")
        wl.pack(fill="x", padx=10, pady=4)
        self._v_wins = tk.StringVar(value="0")
        self._v_loss = tk.StringVar(value="0")
        for col_idx, (lbl_txt, var, col) in enumerate([
            ("WINS",   self._v_wins, _t("GREEN")),
            ("LOSSES", self._v_loss, _t("RED")),
        ]):
            l1 = tk.Label(wl, text=lbl_txt, bg=_t("BG3"), fg=_t("MUTED"), font=FONT_TINY)
            _tag(l1, "stat_box", "muted")
            l1.grid(row=0, column=col_idx, padx=8, pady=(5, 0), sticky="w")
            l2 = tk.Label(wl, textvariable=var, bg=_t("BG3"), fg=col,
                          font=("Courier New", 15, "bold"))
            _tag(l2, "stat_box")
            l2.grid(row=1, column=col_idx, padx=8, pady=(0, 5), sticky="w")
        wl.columnconfigure(0, weight=1)
        wl.columnconfigure(1, weight=1)

        # ── LAST SIGNAL ───────────────────────────────────────────────────────
        sec_sig, _ = accordion("LAST  SIGNAL", expanded=True)
        self._last_box = tk.Frame(sec_sig, bg=_t("BG3"))
        _tag(self._last_box, "stat_box")
        self._last_box.pack(fill="x", padx=10, pady=4)
        self._last_lines = []
        for _ in range(9):
            lbl = tk.Label(self._last_box, text="", bg=_t("BG3"), fg=_t("TEXT2"),
                           font=FONT_TINY, anchor="w", justify="left", wraplength=200)
            _tag(lbl, "stat_box", "text2")
            lbl.pack(anchor="w", padx=6, pady=1)
            self._last_lines.append(lbl)

    # ─────────────────────────────────────────────────────────────────────────
    #  CENTER PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_center(self, parent):
        cf = tk.Frame(parent, bg=_t("BG"))
        _tag(cf, "bg")
        cf.pack(side="left", fill="both", expand=True, padx=10, pady=10)

        tab_bar = tk.Frame(cf, bg=_t("BG3"))
        _tag(tab_bar, "canvas_bg3")
        tab_bar.pack(fill="x")

        content = tk.Frame(cf, bg=_t("BG"))
        _tag(content, "bg")
        content.pack(fill="both", expand=True)

        self._feed_panel     = tk.Frame(content, bg=_t("BG"))
        _tag(self._feed_panel, "bg")
        self._chart_panel    = tk.Frame(content, bg=_t("BG"))
        _tag(self._chart_panel, "bg")
        self._position_panel = tk.Frame(content, bg=_t("BG"))
        _tag(self._position_panel, "bg")

        self._feed = VirtualFeed(self._feed_panel)
        self._feed.pack(fill="both", expand=True)

        self._equity_chart = EquityChart(self._chart_panel)
        self._equity_chart.pack(fill="both", expand=True)

        self._pos_manager = PositionManager(self._position_panel)
        self._pos_manager.pack(fill="both", expand=True)

        # ── Live MT5 account stats bar (shown only in POSITIONS tab) ──────────
        self._acct_bar = tk.Frame(self._position_panel, bg=_t("BG3"), height=32)
        _tag(self._acct_bar, "canvas_bg3")
        self._acct_bar.pack(fill="x", side="bottom")
        self._acct_bar.pack_propagate(False)

        self._v_live_bal    = tk.StringVar(value="Balance: —")
        self._v_live_equity = tk.StringVar(value="Equity: —")
        self._v_live_margin = tk.StringVar(value="Margin: —")
        self._v_live_pnl    = tk.StringVar(value="Float P&L: —")
        for var, col in [
            (self._v_live_bal,    "TEXT"),
            (self._v_live_equity, "ACCENT"),
            (self._v_live_pnl,    "GREEN"),
            (self._v_live_margin, "TEXT2"),
        ]:
            lbl = tk.Label(self._acct_bar, textvariable=var,
                           bg=_t("BG3"), fg=_t(col),
                           font=("Courier New", 8, "bold"), padx=12)
            _tag(lbl, "canvas_bg3")
            lbl.pack(side="left", pady=6)

        all_panels   = [self._feed_panel, self._chart_panel, self._position_panel]
        all_btns: list = []

        def switch(target_panel, active_btn):
            for p in all_panels:
                p.pack_forget()
            target_panel.pack(fill="both", expand=True)
            for b in all_btns:
                b.config(fg=_t("TEXT2"), bg=_t("BG3"))
            active_btn.config(fg=_t("ACCENT"), bg=_t("BORDER"))

        btn_feed  = tk.Button(tab_bar, text="SIGNAL FEED",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BORDER"), fg=_t("ACCENT"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_chart = tk.Button(tab_bar, text="EQUITY CHART",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BG3"), fg=_t("TEXT2"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_pos   = tk.Button(tab_bar, text="POSITIONS",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BG3"), fg=_t("TEXT2"),
                              relief="flat", pady=5, padx=14, cursor="hand2")

        all_btns.extend([btn_feed, btn_chart, btn_pos])
        btn_feed.config( command=lambda: switch(self._feed_panel,     btn_feed))
        btn_chart.config(command=lambda: switch(self._chart_panel,    btn_chart))
        btn_pos.config(  command=lambda: switch(self._position_panel, btn_pos))

        for b in all_btns:
            _tag(b, "btn_normal")
            b.pack(side="left")

        tab_sep = tk.Frame(tab_bar, bg=_t("BORDER"), height=1)
        _tag(tab_sep, "border_line")
        tab_sep.pack(side="bottom", fill="x")

        self._feed_panel.pack(fill="both", expand=True)

    # ─────────────────────────────────────────────────────────────────────────
    #  HELPERS
    # ─────────────────────────────────────────────────────────────────────────

    def _btn(self, parent, text, color, cmd):
        b = tk.Button(parent, text=text, command=cmd,
                      bg=_t("BG3"), fg=color,
                      activebackground=_t("BORDER"), activeforeground=color,
                      relief="flat", font=("Courier New", 9, "bold"),
                      pady=7, cursor="hand2",
                      highlightthickness=1, highlightbackground=_t("BORDER"))
        _tag(b, "btn_normal")
        b.bind("<Enter>", lambda e: b.config(bg=_t("BORDER")))
        b.bind("<Leave>", lambda e: b.config(bg=_t("BG3")))
        return b

    def _tick_clock(self):
        self._clock_var.set(datetime.now(NAIROBI_TZ).strftime("NBI  %Y-%m-%d  %H:%M:%S"))
        self.after(1000, self._tick_clock)

    def _tick_session(self):
        name, col_key = _current_session()
        self._session_var.set(f"◉  {name}")
        self._session_lbl.config(fg=_t(col_key))
        self.after(10_000, self._tick_session)  # update every 10s (sessions don't change rapidly)

    def _toggle_session_filter(self):
        """Flip the session filter ON/OFF and repaint the button."""
        is_on = not self._session_filter_on.get()
        self._session_filter_on.set(is_on)
        if is_on:
            self._sf_btn.config(
                text="DAYTIME ONLY",
                bg=_t("GREEN"), fg=_t("BG"),
            )
            self._sf_status_lbl.config(text="ON",  fg=_t("GREEN"))
        else:
            self._sf_btn.config(
                text="24 / 7",
                bg=_t("YELLOW"), fg=_t("BG"),
            )
            self._sf_status_lbl.config(text="OFF", fg=_t("YELLOW"))

    def _switch_symbol(self, sym: str):
        """Update the active symbol — repaint pills, subtitle, leverage menu."""
        self._symbol_var.set(sym)
        for s, btn in self._symbol_btns.items():
            active = (s == sym)
            btn.config(
                bg=_t("ACCENT") if active else _t("BG3"),
                fg=_t("BG")     if active else _t("TEXT2"),
            )
        self._subtitle_var.set(f"{sym}  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        self.title(f"QUANTER  //  {sym} ICT·SMC")
        # Rebuild leverage menu with Pepperstone caps for this asset class
        if hasattr(self, "_rebuild_lev_menu"):
            self._rebuild_lev_menu(sym)

    def _on_mode_change(self):
        mode = self._mode.get()
        self._v_mode.set(mode.upper())
        if mode == "funded":
            self._funded_frame.pack(fill="x", padx=10, pady=2)
            self._risk_var.set(0.5)
            self._risk_lbl.config(text="0.50%")
        else:
            self._funded_frame.pack_forget()

    def _clear_bt_cache(self):
        from utils.backtester import Backtester
        Backtester.clear_cache()
        self._update_cache_label()
        self._set_status("Data cache cleared.", _t("MUTED"))

    def _update_cache_label(self):
        try:
            from utils.backtester import Backtester
            n = len(Backtester._data_cache)
            self._cache_lbl.config(
                text=f"Cache: {n} entr{'y' if n == 1 else 'ies'}"
            )
        except Exception:
            pass

    def _on_datasrc_change(self):
        if self._data_src.get() == "file":
            self._file_row.pack(fill="x", padx=10, pady=2)
        else:
            self._file_row.pack_forget()

    def _browse_data_dir(self):
        d = filedialog.askdirectory(title="Select data directory containing CSV/Parquet files")
        if d:
            self._data_dir_var.set(d)

    def _get_balance(self) -> float:
        try:
            return max(10.0, float(self._bal_entry.get().replace(",", "").strip()))
        except ValueError:
            return 10_000.0

    def _get_lev(self) -> int:
        try:
            return int(self._lev_var.get().split(":")[1])
        except (IndexError, ValueError):
            return 100

    def _get_trail_gap(self) -> int:
        try:
            return max(50, int(self._trail_gap.get().strip()))
        except ValueError:
            return 500

    def _get_trail_act(self) -> int:
        try:
            return max(0, int(self._trail_act.get().strip()))
        except ValueError:
            return 100

    def _get_config(self):
        from core.config import Config
        cfg = Config()
        cfg.SYMBOL                  = self._symbol_var.get()
        cfg.MODE                    = self._mode.get()
        cfg.RISK_PERCENT            = float(self._risk_var.get())
        cfg.TRAIL_DISTANCE_PTS      = self._get_trail_gap()
        cfg.TRAIL_ACTIVATE_PTS      = self._get_trail_act()
        cfg.SESSION_FILTER_ENABLED  = self._session_filter_on.get()
        return cfg

    def _set_status(self, text: str, color: str = ""):
        self._status_var.set(text)
        self._status_lbl.config(fg=color or _t("MUTED"))

    def _set_running(self, running: bool):
        s_run  = "disabled" if running else "normal"
        s_stop = "normal"   if running else "disabled"
        self._btn_live.config(state=s_run)
        self._btn_bt.config(state=s_run)
        self._btn_stop.config(state=s_stop)

    def _stop(self):
        self._stop_flag.set()
        self._set_status("STOPPING…", _t("ACCENT"))

    def _on_run_done(self):
        self._set_running(False)
        n = len(self._results)
        t = sum(1 for r in self._results if r.get("signal") != "NO TRADE")
        self._set_status(f"DONE  {t} signals / {n} cycles", _t("GREEN"))

    def _reset_stats(self):
        self._results.clear()
        self._wins = self._losses = 0
        start = self._get_balance()
        self._start_bal        = start
        self._sim_balance      = start
        self._daily_start_bal  = start
        self._last_day_checked = None
        self._feed.clear()
        self._equity_chart.reset(start)
        self._pos_manager.reset()
        self._v_cycles.set("0")
        self._v_trades.set("0")
        self._v_wr.set("—")
        self._v_mode.set(self._mode.get().upper())
        self._v_start.set(f"${start:,.2f}")
        self._v_final.set("—")
        self._v_pnl.set("—")
        self._v_pct.set("—")
        self._v_wins.set("0")
        self._v_loss.set("0")
        self._v_daily_dd.set("—")
        self._v_alltime_dd.set("—")
        self._v_dd_status.set("OK")
        for lbl in self._last_lines:
            lbl.config(text="")

    def _update_pnl_display(self):
        pnl  = self._sim_balance - self._start_bal
        pct  = pnl / self._start_bal * 100 if self._start_bal else 0
        sign = "+" if pnl >= 0 else ""
        self._v_start.set(f"${self._start_bal:,.2f}")
        self._v_final.set(f"${self._sim_balance:,.2f}")
        self._v_pnl.set(f"{sign}${pnl:,.2f}")
        self._v_pct.set(f"{sign}{pct:.1f}%")

    def _update_funded_gauges(self, result_time=None):
        """Recompute and display daily / alltime drawdown for funded mode."""
        if self._mode.get() != "funded":
            return
        today = date.today()
        if result_time and hasattr(result_time, "date"):
            today = result_time.date() if callable(result_time.date) else result_time.date
        if self._last_day_checked != today:
            self._daily_start_bal  = self._sim_balance
            self._last_day_checked = today

        daily_dd   = (self._daily_start_bal  - self._sim_balance) / self._daily_start_bal  * 100
        alltime_dd = (self._start_bal         - self._sim_balance) / self._start_bal        * 100
        daily_dd   = max(0.0, daily_dd)
        alltime_dd = max(0.0, alltime_dd)

        self._v_daily_dd.set(f"{daily_dd:.2f}%  / 5%")
        self._v_alltime_dd.set(f"{alltime_dd:.2f}%  / 10%")

        if daily_dd >= 4.5 or alltime_dd >= 9.5:
            self._v_dd_status.set("⚠ LIMIT HIT")
        elif daily_dd >= 3.0 or alltime_dd >= 7.0:
            self._v_dd_status.set("CAUTION")
        else:
            self._v_dd_status.set("OK")

    # ─────────────────────────────────────────────────────────────────────────
    #  P&L SIMULATION
    # ─────────────────────────────────────────────────────────────────────────

    def _calc_pnl(self, r: dict) -> Optional[float]:
        trail_pts = r.get("trail_pnl_pts")
        entry     = r.get("entry")
        sl        = r.get("stop_loss")

        if trail_pts is not None and entry and sl:
            sl_pts = abs(entry - sl) / 0.01
            if sl_pts > 0:
                risk = self._sim_balance * (float(self._risk_var.get()) / 100.0)
                return round(risk * (trail_pts / sl_pts), 2)

        tp_key = {"Trail": "tp1", "TP1": "tp1", "TP2": "tp2", "TP3": "tp3"}.get(
            self._tp_var.get(), "tp1")
        tp = r.get(tp_key)
        if not (entry and sl and tp):
            return None
        sl_d = abs(entry - sl)
        if sl_d == 0:
            return None
        risk   = self._sim_balance * (float(self._risk_var.get()) / 100.0)
        r_mult = abs(entry - tp) / sl_d
        won    = random.random() < (self._wr_var.get() / 100.0)
        return round(risk * r_mult, 2) if won else round(-risk, 2)

    def _process_result(self, r: dict):
        self._results.append(r)
        self._feed.add_row(r)

        sig = r.get("signal")
        n   = len(self._results)
        t   = sum(1 for x in self._results if x.get("signal") != "NO TRADE")

        if n % 10 == 0 or sig in ("BUY", "SELL"):
            self._v_cycles.set(str(n))
            self._v_trades.set(str(t))

        if sig in ("BUY", "SELL"):
            pnl = self._calc_pnl(r)
            if pnl is not None:
                self._sim_balance += pnl
                ts_raw = r.get("time")
                if isinstance(ts_raw, datetime):
                    ts_push = ts_raw
                elif isinstance(ts_raw, str):
                    try:
                        ts_push = datetime.fromisoformat(ts_raw).replace(tzinfo=NAIROBI_TZ)
                    except Exception:
                        ts_push = None
                else:
                    ts_push = None
                self._equity_chart.push(self._sim_balance, ts_push)
                if pnl > 0:
                    self._wins += 1
                else:
                    self._losses += 1
                total = self._wins + self._losses
                self._v_wr.set(f"{self._wins/total*100:.0f}%")
                self._v_wins.set(str(self._wins))
                self._v_loss.set(str(self._losses))
                self._update_pnl_display()
                self._update_funded_gauges(result_time=r.get("time"))

                # ── Feed backtest trade into PositionManager ──────────────────
                won = pnl > 0
                self._pos_manager.add_bt_position({
                    "symbol":      "XAUUSD",
                    "direction":   "BUY" if sig == "BUY" else "SELL",
                    "entry":       r.get("entry"),
                    "sl":         r.get("stop_loss"),
                    "tp1":        r.get("tp1"),
                    "tp2":        r.get("tp2"),
                    "tp3":        r.get("tp3"),
                    "lots":       r.get("lot_size"),
                    "open_time":  r.get("time"),
                    "pnl":        pnl,
                    "status":     "TP HIT" if won else "SL HIT",
                })

            def fmt(key, dec=3):
                v = r.get(key)
                return f"{v:.{dec}f}" if v else "—"
            t_str = r.get("time", "")
            if hasattr(t_str, "strftime"):
                t_str = t_str.strftime("%m-%d %H:%M")
            sig_col = _t("GREEN") if sig == "BUY" else _t("RED")
            rows = [
                ("SIGNAL",    sig,               sig_col),
                ("TIME",      str(t_str),        _t("TEXT2")),
                ("ENTRY",     fmt("entry"),       _t("TEXT")),
                ("STOP LOSS", fmt("stop_loss"),   _t("RED")),
                ("TP 1",      fmt("tp1"),         _t("GREEN")),
                ("TP 2",      fmt("tp2"),         _t("GREEN")),
                ("TP 3",      fmt("tp3"),         _t("GREEN")),
                ("LOTS",      fmt("lot_size", 2), _t("ACCENT")),
                ("REASON",    str(r.get("reason", ""))[:55], _t("MUTED")),
            ]
            for i, (k, v, c) in enumerate(rows):
                self._last_lines[i].config(text=f"{k:<9} {v}", fg=c)

    # ─────────────────────────────────────────────────────────────────────────
    #  QUEUE POLLING
    # ─────────────────────────────────────────────────────────────────────────

    def _poll_queue(self):
        processed = 0
        try:
            while processed < POLL_BATCH_SIZE:
                msg  = self._q.get_nowait()
                kind = msg.get("kind")

                if kind == "batch":
                    for r in msg["data"]:
                        self._process_result(r)
                        processed += 1
                        if processed >= POLL_BATCH_SIZE:
                            rest = msg["data"][processed:]
                            if rest:
                                self._q.put({"kind": "batch", "data": rest})
                            break

                elif kind == "result":
                    self._process_result(msg["data"])
                    processed += 1

                elif kind == "status":
                    self._set_status(msg["text"], msg.get("color", ""))

                elif kind == "mt5_account":
                    # Live MT5 account data — update stats bar in Positions tab
                    d = msg["data"]
                    bal    = d.get("balance",  0.0)
                    eq     = d.get("equity",   0.0)
                    margin = d.get("margin",   0.0)
                    flt    = d.get("float_pnl", 0.0)
                    self._v_live_bal.set(   f"Balance  ${bal:,.2f}")
                    self._v_live_equity.set(f"Equity   ${eq:,.2f}")
                    self._v_live_margin.set(f"Margin   ${margin:,.2f}")
                    self._v_live_pnl.set(   f"Float P&L  {'+'if flt>=0 else ''}${flt:,.2f}")
                    # Push real equity to chart
                    self._equity_chart.push(eq, datetime.now(NAIROBI_TZ))
                    self._v_final.set(f"${eq:,.2f}")

                elif kind == "mt5_deals":
                    # Real closed-deal stats from MT5 history — update stats panel
                    d = msg["data"]
                    wins   = d.get("wins",    0)
                    losses = d.get("losses",  0)
                    net    = d.get("net_pnl", 0.0)
                    bal    = d.get("balance",  self._start_bal)
                    total  = wins + losses
                    self._wins   = wins
                    self._losses = losses
                    self._v_wins.set(str(wins))
                    self._v_loss.set(str(losses))
                    self._v_trades.set(str(total))
                    if total > 0:
                        self._v_wr.set(f"{wins/total*100:.0f}%")
                    sign = "+" if net >= 0 else ""
                    self._v_pnl.set(f"{sign}${net:,.2f}")
                    pct = net / self._start_bal * 100 if self._start_bal else 0
                    self._v_pct.set(f"{'+'if pct>=0 else ''}{pct:.1f}%")

                elif kind == "mt5_refresh_positions":
                    # Trigger PositionManager to pull fresh data from MT5
                    # Call the internal fetch only — don't re-schedule the after() timer
                    try:
                        self._pos_manager._fetch_mt5_positions()
                    except Exception:
                        pass

                elif kind == "done":
                    self._on_run_done()
                    break

        except queue.Empty:
            pass

        self.after(150, self._poll_queue)

    # ─────────────────────────────────────────────────────────────────────────
    #  LIVE MODE
    # ─────────────────────────────────────────────────────────────────────────

    def _start_live(self):
        self._reset_stats()
        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("CONNECTING…", _t("ACCENT2"))

        cfg    = self._get_config()
        autoex = self._autoex.get()
        q      = self._q
        stop   = self._stop_flag

        def run():
            try:
                from system import ICTSMCSystem
                import MetaTrader5 as mt5
                system = ICTSMCSystem(cfg, auto_execute=autoex)
                if not system.data_provider.connect():
                    q.put({"kind": "status", "text": "MT5 CONNECT FAILED", "color": _t("RED")})
                    return
                q.put({"kind": "status", "text": "LIVE  SCANNING…", "color": _t("GREEN")})

                # ── Activate PositionManager in live mode ─────────────────────
                self._pos_manager.set_mode(live=True, config=cfg)

                # ── MT5 account data poller (every 3 s) ───────────────────────
                _session_start = datetime.now(timezone.utc).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )

                def _acct_poll():
                    while not stop.is_set():
                        try:
                            info = mt5.account_info()
                            if info:
                                positions = mt5.positions_get() or []
                                float_pnl = sum(p.profit for p in positions)
                                q.put({"kind": "mt5_account", "data": {
                                    "balance":   float(info.balance),
                                    "equity":    float(info.equity),
                                    "margin":    float(info.margin),
                                    "float_pnl": float(float_pnl),
                                }})

                            # Pull closed deals since session start
                            deals = mt5.history_deals_get(
                                _session_start,
                                datetime.now(timezone.utc)
                            )
                            if deals:
                                magic_val = cfg.MAGIC
                                session_deals = [
                                    d for d in deals
                                    if d.magic == magic_val
                                    and d.entry == mt5.DEAL_ENTRY_OUT  # closing deals only
                                ]
                                wins   = sum(1 for d in session_deals if d.profit > 0)
                                losses = sum(1 for d in session_deals if d.profit <= 0)
                                net    = sum(d.profit for d in session_deals)
                                if session_deals:
                                    q.put({"kind": "mt5_deals", "data": {
                                        "wins":   wins,
                                        "losses": losses,
                                        "net_pnl": net,
                                        "balance": float(info.balance) if info else 0.0,
                                    }})

                            q.put({"kind": "mt5_refresh_positions"})
                        except Exception:
                            pass
                        stop.wait(3.0)

                acct_thread = threading.Thread(target=_acct_poll, daemon=True,
                                               name="MT5AccountPoller")
                acct_thread.start()

                while not stop.is_set():
                    try:
                        signal = system.run_cycle()
                        q.put({"kind": "result", "data": {
                            "time":          datetime.now(NAIROBI_TZ),
                            "signal":        signal.signal,
                            "reason":        signal.reason,
                            "entry":         signal.entry,
                            "stop_loss":     signal.stop_loss,
                            "tp1":           signal.tp1,
                            "tp2":           signal.tp2,
                            "tp3":           signal.tp3,
                            "lot_size":      signal.lot_size,
                            "trail_exit":    None,
                            "trail_pnl_pts": None,
                        }})
                    except Exception as exc:
                        q.put({"kind": "status", "text": f"ERR: {exc}", "color": _t("RED")})
                    for _ in range(cfg.LOOP_INTERVAL * 2):
                        if stop.is_set(): break
                        time.sleep(0.5)

                # ── Cleanup ───────────────────────────────────────────────────
                self._pos_manager.set_mode(live=False)
                system.data_provider.disconnect()
            except Exception as exc:
                q.put({"kind": "status", "text": f"ERROR: {exc}", "color": _t("RED")})
            finally:
                q.put({"kind": "done"})

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()

    # ─────────────────────────────────────────────────────────────────────────
    #  BACKTEST MODE
    # ─────────────────────────────────────────────────────────────────────────

    def _start_backtest(self):
        self._reset_stats()
        try:
            start = datetime.strptime(self._bt_start.get().strip(), "%Y-%m-%d")
            end   = datetime.strptime(self._bt_end.get().strip(),   "%Y-%m-%d")
        except ValueError:
            self._set_status("BAD DATE FORMAT", _t("RED"))
            return

        data_src = self._data_src.get()
        data_dir = self._data_dir_var.get().strip() if data_src == "file" else None
        if data_src == "file" and not data_dir:
            self._set_status("SELECT A DATA DIRECTORY FIRST", _t("RED"))
            return

        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("LOADING HISTORY…", _t("ACCENT2"))

        cfg      = self._get_config()
        sim_bal  = self._get_balance()
        leverage = self._get_lev()
        q        = self._q
        stop     = self._stop_flag

        def run():
            try:
                from utils.backtester import Backtester
                bt = Backtester(cfg, sim_balance=sim_bal, leverage=leverage,
                                data_dir=data_dir)
                q.put({"kind": "status", "text": "RUNNING BACKTEST…", "color": _t("ACCENT2")})
                results = bt.run_backtest(start, end)
                if stop.is_set():
                    return
                payload = [{
                    "time":          r.get("time"),
                    "signal":        r.get("signal"),
                    "reason":        r.get("reason"),
                    "entry":         r.get("entry"),
                    "stop_loss":     r.get("stop_loss"),
                    "tp1":           r.get("tp1"),
                    "tp2":           r.get("tp2"),
                    "tp3":           r.get("tp3"),
                    "lot_size":      r.get("lot_size"),
                    "trail_exit":    r.get("trail_exit"),
                    "trail_pnl_pts": r.get("trail_pnl_pts"),
                } for r in results]
                q.put({"kind": "batch", "data": payload})
            except Exception as exc:
                q.put({"kind": "status", "text": f"ERROR: {exc}", "color": _t("RED")})
            finally:
                q.put({"kind": "done"})
                # Refresh cache label (safe to call from thread — just configures a label)
                self.after(0, self._update_cache_label)

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()


# ─────────────────────────────────────────────────────────────────────────────
#  ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from core.logging_setup import setup_logging
    setup_logging(log_to_file=False)
    app = QuanterApp()
    app.mainloop()