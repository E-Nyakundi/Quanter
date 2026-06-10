"""
gui/components/chart.py
=======================
EquityChart — interactive equity curve with time axis, zoom, pan, crosshair.
"""

from __future__ import annotations

import tkinter as tk
from datetime import datetime
from typing import List, Optional, Tuple

from gui.theme import _t, _tag, FONT_LABEL, FONT_TINY, CHART_REDRAW_MS

# Imported at use-site to avoid a circular import with app.py's NAIROBI_TZ
from datetime import timezone, timedelta
NAIROBI_TZ = timezone(timedelta(hours=3))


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

    def set_start(self, start: float):
        """Update the baseline start balance without clearing data."""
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
            # Use start from actual first data point if start wasn't explicitly set
            # (avoids phantom NET when live MT5 balance differs from default 10k)
            effective_start = self._start if self._start > 0 else self._data[0][1]
            pnl   = final - effective_start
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