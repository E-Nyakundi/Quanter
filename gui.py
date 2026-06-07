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

class EquityChart(tk.Frame):
    PAD = (60, 24, 24, 44)

    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        _tag(self, "bg")
        self._c = tk.Canvas(self, bg=_t("BG"), highlightthickness=0)
        _tag(self._c, "canvas_w")
        self._c.pack(fill="both", expand=True)
        self._c.bind("<Configure>", lambda e: self._schedule_redraw())
        self._points:  List[float] = []
        self._start:   float       = 0.0
        self._pending: bool        = False

    def reset(self, start: float):
        self._points = [start]
        self._start  = start
        self._schedule_redraw()

    def push(self, balance: float):
        self._points.append(balance)
        self._schedule_redraw()

    def recolour(self):
        self._c.configure(bg=_t("BG"))
        self._schedule_redraw()

    def _schedule_redraw(self):
        if not self._pending:
            self._pending = True
            self.after(CHART_REDRAW_MS, self._do_redraw)

    def _do_redraw(self):
        self._pending = False
        self._redraw()

    def _downsample(self, points, max_pts):
        n = len(points)
        if n <= max_pts:
            return points
        bucket = max(1, n // (max_pts // 2))
        out = []
        for i in range(0, n, bucket):
            chunk = points[i: i + bucket]
            if not chunk:
                continue
            mn, mx = min(chunk), max(chunk)
            if abs(chunk[0] - mn) <= abs(chunk[0] - mx):
                out.extend([mn, mx])
            else:
                out.extend([mx, mn])
        return out

    def _redraw(self):
        c  = self._c
        c.delete("all")
        W  = c.winfo_width()
        H  = c.winfo_height()
        if W < 20 or H < 20 or len(self._points) < 2:
            return
        pl, pr, pt, pb = self.PAD
        cw = W - pl - pr
        ch = H - pt - pb
        pts = self._downsample(self._points, max_pts=cw * 2)
        n   = len(pts)
        mn  = min(pts)
        mx  = max(pts)
        rng = mx - mn if mx != mn else 1.0

        def cx(i): return pl + i / (n - 1) * cw
        def cy(v): return pt + (1 - (v - mn) / rng) * ch

        for frac in [0, 0.25, 0.5, 0.75, 1.0]:
            gy  = pt + frac * ch
            val = mx - frac * rng
            c.create_line(pl, gy, W - pr, gy, fill=_t("BORDER"), dash=(4, 6))
            c.create_text(pl - 6, gy, text=f"${val:,.0f}",
                          anchor="e", fill=_t("TEXT2"), font=FONT_TINY)

        if mn <= self._start <= mx:
            sy = cy(self._start)
            c.create_line(pl, sy, W - pr, sy, fill=_t("MUTED"), dash=(2, 8))
            c.create_text(W - pr + 2, sy, text="START",
                          anchor="w", fill=_t("MUTED"), font=FONT_TINY)

        raw_peak_idx = self._points.index(max(self._points))
        raw_peak_val = self._points[raw_peak_idx]
        ds_ratio = (n - 1) / max(1, len(self._points) - 1)
        if raw_peak_val > self._start * 1.02 and raw_peak_idx < len(self._points) - 1:
            peak_x = cx(raw_peak_idx * ds_ratio)
            peak_y = cy(raw_peak_val)
            c.create_line(peak_x, peak_y, peak_x, pt + ch,
                          fill=_t("YELLOW"), dash=(3, 5), width=1)
            c.create_text(peak_x + 4, peak_y - 6, text="▲ PEAK",
                          anchor="sw", fill=_t("YELLOW"),
                          font=("Courier New", 7, "bold"))

        coords = [(cx(i), cy(v)) for i, v in enumerate(pts)]
        green_runs: List[List] = []
        red_runs:   List[List] = []
        cur_green: List = []
        cur_red:   List = []

        for i in range(1, n):
            going_up = pts[i] >= pts[i - 1]
            seg = (coords[i - 1], coords[i])
            if going_up:
                if cur_red:
                    cur_red.append(coords[i - 1])
                    red_runs.append(cur_red)
                    cur_red = []
                cur_green.extend(seg)
            else:
                if cur_green:
                    cur_green.append(coords[i - 1])
                    green_runs.append(cur_green)
                    cur_green = []
                cur_red.extend(seg)

        if cur_green: green_runs.append(cur_green)
        if cur_red:   red_runs.append(cur_red)

        def draw_run(run, col):
            if len(run) >= 2:
                flat = [v for pt_ in run for v in pt_]
                c.create_line(*flat, fill=col, width=2, smooth=False)

        for run in green_runs: draw_run(run, _t("GREEN"))
        for run in red_runs:   draw_run(run, _t("RED"))

        lx, ly = coords[-1]
        c.create_oval(lx - 4, ly - 4, lx + 4, ly + 4, fill=_t("ACCENT"), outline="")

        step = max(1, n // 8)
        for i in range(0, n, step):
            orig_i = int(i / ds_ratio) if ds_ratio else i
            c.create_text(cx(i), H - pb + 14, text=str(orig_i),
                          fill=_t("TEXT2"), font=FONT_TINY)

        c.create_text(pl, 10, text="BALANCE CURVE  (trade #)",
                      anchor="w", fill=_t("MUTED"),
                      font=("Courier New", 8, "bold"))
        final = self._points[-1]
        pnl   = final - self._start
        sign  = "+" if pnl >= 0 else ""
        c.create_text(W - pr, 10, anchor="e",
                      text=f"NET {sign}${pnl:,.2f}  |  {len(self._points)-1} trades",
                      fill=_t("GREEN") if pnl >= 0 else _t("RED"),
                      font=("Courier New", 8, "bold"))

        if len(self._points) > 5:
            peak_so_far = self._start
            max_dd = 0.0
            for v in self._points:
                if v > peak_so_far:
                    peak_so_far = v
                dd = (peak_so_far - v) / peak_so_far * 100 if peak_so_far > 0 else 0
                if dd > max_dd:
                    max_dd = dd
            c.create_text(pl, H - pb + 14, text=f"MaxDD {max_dd:.1f}%",
                          anchor="w",
                          fill=_t("RED") if max_dd > 20 else _t("MUTED"),
                          font=FONT_TINY)


# ─────────────────────────────────────────────────────────────────────────────
#  MAIN APPLICATION
# ─────────────────────────────────────────────────────────────────────────────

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
        chk.pack(anchor="w", padx=12, pady=4)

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

        self._lev_var = tk.StringVar(value="1:100")
        labeled_row(sec_sim, "Leverage:", lambda r: _optmenu(r, self._lev_var,
                    ["1:50", "1:100", "1:200", "1:500", "1:1000"]))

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

        self._feed_panel  = tk.Frame(content, bg=_t("BG"))
        _tag(self._feed_panel, "bg")
        self._chart_panel = tk.Frame(content, bg=_t("BG"))
        _tag(self._chart_panel, "bg")

        self._feed = VirtualFeed(self._feed_panel)
        self._feed.pack(fill="both", expand=True)

        self._equity_chart = EquityChart(self._chart_panel)
        self._equity_chart.pack(fill="both", expand=True)

        def switch(tab, btn_a, btn_b):
            if tab == "feed":
                self._chart_panel.pack_forget()
                self._feed_panel.pack(fill="both", expand=True)
                btn_a.config(fg=_t("ACCENT"), bg=_t("BORDER"))
                btn_b.config(fg=_t("TEXT2"),  bg=_t("BG3"))
            else:
                self._feed_panel.pack_forget()
                self._chart_panel.pack(fill="both", expand=True)
                btn_b.config(fg=_t("ACCENT"), bg=_t("BORDER"))
                btn_a.config(fg=_t("TEXT2"),  bg=_t("BG3"))

        btn_feed  = tk.Button(tab_bar, text="SIGNAL FEED",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BORDER"), fg=_t("ACCENT"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_chart = tk.Button(tab_bar, text="EQUITY CHART",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BG3"), fg=_t("TEXT2"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_feed.config( command=lambda: switch("feed",  btn_feed, btn_chart))
        btn_chart.config(command=lambda: switch("chart", btn_feed, btn_chart))
        _tag(btn_feed,  "btn_normal")
        _tag(btn_chart, "btn_normal")
        btn_feed.pack(side="left")
        btn_chart.pack(side="left")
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

    def _switch_symbol(self, sym: str):
        """Update the active symbol — repaint pills and subtitle."""
        self._symbol_var.set(sym)
        for s, btn in self._symbol_btns.items():
            active = (s == sym)
            btn.config(
                bg=_t("ACCENT") if active else _t("BG3"),
                fg=_t("BG")     if active else _t("TEXT2"),
            )
        self._subtitle_var.set(f"{sym}  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        self.title(f"QUANTER  //  {sym} ICT·SMC")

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
        cfg.SYMBOL             = self._symbol_var.get()
        cfg.MODE               = self._mode.get()
        cfg.RISK_PERCENT       = float(self._risk_var.get())
        cfg.TRAIL_DISTANCE_PTS = self._get_trail_gap()
        cfg.TRAIL_ACTIVATE_PTS = self._get_trail_act()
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
                self._equity_chart.push(self._sim_balance)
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
                system = ICTSMCSystem(cfg, auto_execute=autoex)
                if not system.data_provider.connect():
                    q.put({"kind": "status", "text": "MT5 CONNECT FAILED", "color": _t("RED")})
                    return
                q.put({"kind": "status", "text": "LIVE  SCANNING…", "color": _t("GREEN")})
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