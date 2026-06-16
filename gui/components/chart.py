"""
gui/components/chart.py
=======================
EquityChart — interactive equity curve with time axis, zoom, pan, crosshair.

Interaction
-----------
Scroll wheel  : zoom in/out centred on cursor
Left drag     : pan left / right
Right-click   : reset view to full range
Hover         : crosshair + tooltip (balance, date/time)

Date axis labels
----------------
  > 180 days  →  "Jan 2025"
  30–180 days →  "Jan 15"
  1–30 days   →  "Jan 15 09:00"
  < 1 day     →  "09:00"
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import List, Optional, Tuple

from PyQt6.QtCore import Qt, QPoint, QRect, QTimer, QSize
from PyQt6.QtGui import (
    QColor, QCursor, QFont, QMouseEvent, QPainter, QPen,
    QWheelEvent, QResizeEvent,
)
from PyQt6.QtWidgets import QFrame, QSizePolicy, QToolTip, QWidget

from gui.theme import _t, qfont, CHART_REDRAW_MS

NAIROBI_TZ = timezone(timedelta(hours=3))


class EquityChart(QFrame):
    """
    Interactive equity curve widget.

    Public API matches the Tkinter version exactly:
      reset(start)           — clear data, set baseline
      push(balance, ts)      — add a trade point
      recolour()             — re-apply theme after switch
    """

    PAD         = (66, 20, 28, 48)   # left, right, top, bottom
    ZOOM_FACTOR = 0.15
    MIN_SPAN_S  = 60
    _NICE_STEPS = [
        60, 300, 600, 1800, 3600, 7200, 6*3600, 12*3600,
        86400, 2*86400, 7*86400, 14*86400, 30*86400,
        60*86400, 90*86400, 180*86400, 365*86400,
    ]

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
        self.setMinimumHeight(120)

        # Data
        self._data:  List[Tuple[datetime, float]] = []
        self._start: float = 0.0

        # View (epoch seconds)
        self._vmin: float = 0.0
        self._vmax: float = 1.0

        # Pan
        self._drag_x:    Optional[int]   = None
        self._drag_vmin: Optional[float] = None
        self._drag_vmax: Optional[float] = None

        # Hover
        self._hover_x: Optional[int] = None

        # Debounced repaint
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHART_REDRAW_MS)
        self._timer.timeout.connect(self.update)

    # ── Public API ─────────────────────────────────────────────────────────────

    def reset(self, start: float):
        self._data  = []
        self._start = start
        self._schedule()

    def set_start(self, start: float):
        self._start = start
        self._schedule()

    def push(self, balance: float, ts: Optional[datetime] = None):
        if ts is None:
            ts = datetime.now(NAIROBI_TZ)
        self._data.append((ts, balance))
        if len(self._data) <= 2:
            self._fit_view()
        elif self._vmax >= self._epoch(self._data[-2][0]) - 1:
            self._fit_view_right()
        self._schedule()

    def recolour(self):
        self._schedule()

    # ── View helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _epoch(dt: datetime) -> float:
        return dt.timestamp()

    def _fit_view(self):
        if not self._data:
            return
        ts   = [self._epoch(d[0]) for d in self._data]
        span = max(ts) - min(ts)
        pad  = max(span * 0.05, 60)
        self._vmin = min(ts) - pad
        self._vmax = max(ts) + pad

    def _fit_view_right(self):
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
        span = max(self._vmax - self._vmin, self.MIN_SPAN_S)
        lo, hi = min(ts), max(ts)
        if self._vmax < lo:
            self._vmax = lo + span * 0.1
            self._vmin = self._vmax - span
        if self._vmin > hi:
            self._vmin = hi - span * 0.1
            self._vmax = self._vmin + span
        self._vmax = self._vmin + span

    def _schedule(self):
        if not self._timer.isActive():
            self._timer.start()

    # ── Events ────────────────────────────────────────────────────────────────

    def wheelEvent(self, event: QWheelEvent):
        if not self._data:
            return
        pl, pr, pt, pb = self.PAD
        W  = self.width()
        cw = W - pl - pr
        frac   = max(0.0, min(1.0, (event.position().x() - pl) / max(cw, 1)))
        span   = self._vmax - self._vmin
        zoom_in = event.angleDelta().y() > 0
        delta  = span * self.ZOOM_FACTOR * (-1 if zoom_in else 1)
        new_span = max(self.MIN_SPAN_S, span + delta)
        pivot      = self._vmin + frac * span
        self._vmin = pivot - frac * new_span
        self._vmax = pivot + (1 - frac) * new_span
        self._clamp_view()
        self._schedule()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_x    = int(event.position().x())
            self._drag_vmin = self._vmin
            self._drag_vmax = self._vmax
        elif event.button() == Qt.MouseButton.RightButton:
            self._fit_view()
            self._schedule()

    def mouseMoveEvent(self, event: QMouseEvent):
        x = int(event.position().x())
        if self._drag_x is not None:
            pl, pr, pt, pb = self.PAD
            cw   = max(1, self.width() - pl - pr)
            span = self._drag_vmax - self._drag_vmin
            shift = -(x - self._drag_x) / cw * span
            self._vmin = self._drag_vmin + shift
            self._vmax = self._drag_vmax + shift
            self._clamp_view()
        self._hover_x = x
        self._schedule()

    def mouseReleaseEvent(self, event: QMouseEvent):
        self._drag_x = None

    def leaveEvent(self, event):
        self._hover_x = None
        self._schedule()

    # ── Painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        W  = self.width()
        H  = self.height()
        pl, pr, pt, pb = self.PAD
        cw = W - pl - pr
        ch = H - pt - pb

        if W < 60 or H < 60:
            return

        painter.fillRect(0, 0, W, H, QColor(_t("BG")))

        font_tiny  = qfont(7)
        font_label = qfont(9)
        font_small = qfont(8)
        font_bold  = qfont(8, bold=True)

        def draw_text(x, y, w, h, text, color, font=font_tiny,
                      align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter):
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRect(x, y, w, h), align, text)

        # ── Axes ──
        pen = QPen(QColor(_t("BORDER")))
        pen.setWidth(1)
        painter.setPen(pen)
        painter.drawLine(pl, pt, pl, pt + ch)
        painter.drawLine(pl, pt + ch, pl + cw, pt + ch)

        # ── Empty state ──
        if len(self._data) < 2:
            draw_text(0, 0, W, H,
                      "No trades yet  —  run a backtest to see the equity curve",
                      _t("MUTED"), font_label, Qt.AlignmentFlag.AlignCenter)
            draw_text(pl, 4, cw, 18, "EQUITY CURVE", _t("MUTED"), font_bold)
            painter.end()
            return

        # ── Coordinate helpers ──
        span = max(self._vmax - self._vmin, self.MIN_SPAN_S)

        def cx(ts: float) -> float:
            return pl + (ts - self._vmin) / span * cw

        vis = [(self._epoch(dt), bal)
               for dt, bal in self._data
               if self._vmin - span * 0.01 <= self._epoch(dt) <= self._vmax + span * 0.01]

        all_bals = [b for _, b in self._data]
        mn_all   = min(min(all_bals), self._start)
        mx_all   = max(max(all_bals), self._start)
        y_rng    = mx_all - mn_all if mx_all != mn_all else max(mx_all * 0.01, 1.0)
        mn_y     = mn_all - y_rng * 0.08
        mx_y     = mx_all + y_rng * 0.08
        y_rng2   = mx_y - mn_y

        def cy(v: float) -> float:
            return pt + (1 - (v - mn_y) / y_rng2) * ch

        # ── Y grid + labels ──
        for frac in [0.0, 0.25, 0.5, 0.75, 1.0]:
            gy  = int(pt + frac * ch)
            val = mx_y - frac * y_rng2
            pen = QPen(QColor(_t("BORDER")))
            pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.drawLine(pl, gy, pl + cw, gy)
            draw_text(0, gy - 9, pl - 4, 18, f"${val:,.0f}", _t("TEXT2"),
                      font_tiny, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # ── Start balance reference ──
        if mn_y <= self._start <= mx_y:
            sy = int(cy(self._start))
            pen = QPen(QColor(_t("MUTED")))
            pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.drawLine(pl, sy, pl + cw, sy)
            draw_text(pl + cw + 2, sy - 8, 42, 16, "START", _t("MUTED"), font_tiny)

        # ── X axis ticks ──
        max_ticks  = max(3, cw // 90)
        tick_step  = self._nice_tick_step(span, max_ticks)
        tick_t     = (int(self._vmin / tick_step) + 1) * tick_step
        while tick_t <= self._vmax:
            tx = int(cx(tick_t))
            if pl <= tx <= pl + cw:
                painter.setPen(QColor(_t("TEXT2")))
                painter.drawLine(tx, pt + ch, tx, pt + ch + 4)
                lbl = self._fmt_tick(tick_t, span)
                pen = QPen(QColor(_t("BORDER")))
                pen.setStyle(Qt.PenStyle.DotLine)
                painter.setPen(pen)
                painter.drawLine(tx, pt, tx, pt + ch)
                draw_text(tx - 36, H - pb + 5, 72, pb - 5, lbl,
                          _t("TEXT2"), font_tiny, Qt.AlignmentFlag.AlignCenter)
            tick_t += tick_step

        # ── Equity line (coloured segments) ──
        if len(vis) >= 2:
            coords = [(cx(t), cy(b)) for t, b in vis]
            for i in range(1, len(coords)):
                x0, y0 = coords[i - 1]
                x1, y1 = coords[i]
                going_up = vis[i][1] >= vis[i - 1][1]
                col = _t("GREEN") if going_up else _t("RED")
                pen = QPen(QColor(col))
                pen.setWidth(2)
                painter.setPen(pen)
                painter.drawLine(int(x0), int(y0), int(x1), int(y1))

            lx, ly = int(coords[-1][0]), int(coords[-1][1])
            painter.setBrush(QColor(_t("ACCENT")))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(lx - 4, ly - 4, 8, 8)

        # ── Peak marker ──
        all_epochs = [self._epoch(d[0]) for d in self._data]
        peak_idx   = all_bals.index(max(all_bals))
        peak_val   = all_bals[peak_idx]
        peak_ts    = all_epochs[peak_idx]
        if peak_val > self._start * 1.02 and self._vmin <= peak_ts <= self._vmax:
            px_ = int(cx(peak_ts))
            py_ = int(cy(peak_val))
            pen = QPen(QColor(_t("YELLOW")))
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(px_, py_, px_, pt + ch)
            draw_text(px_ + 2, py_ - 18, 60, 16, "▲ PEAK", _t("YELLOW"),
                      qfont(7, bold=True))

        # ── Crosshair + tooltip ──
        if self._hover_x is not None and pl <= self._hover_x <= pl + cw:
            hx = self._hover_x
            pen = QPen(QColor(_t("ACCENT")))
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(hx, pt, hx, pt + ch)

            if self._data:
                hover_t = self._vmin + (hx - pl) / cw * span
                nearest = min(self._data, key=lambda d: abs(self._epoch(d[0]) - hover_t))
                n_t     = self._epoch(nearest[0])
                n_bal   = nearest[1]
                ny      = int(cy(n_bal))

                pen = QPen(QColor(_t("ACCENT2")))
                pen.setStyle(Qt.PenStyle.DotLine)
                painter.setPen(pen)
                painter.drawLine(pl, ny, pl + cw, ny)

                # Tooltip box
                dt_str = nearest[0].strftime("%Y-%m-%d  %H:%M")
                pnl_   = n_bal - self._start
                sign   = "+" if pnl_ >= 0 else ""
                lines  = [dt_str, f"Balance: ${n_bal:,.2f}", f"PnL:     {sign}${pnl_:,.2f}"]

                tw, th = 168, 52
                tx = hx + 10 if hx + 10 + tw < pl + cw else hx - 10 - tw
                ty = ny - th - 8 if ny - th - 8 > pt else ny + 8

                painter.setBrush(QColor(_t("BG3")))
                pen = QPen(QColor(_t("BORDER")))
                pen.setWidth(1)
                painter.setPen(pen)
                painter.drawRect(tx, ty, tw, th)

                painter.setFont(font_tiny)
                painter.setPen(QColor(_t("TEXT")))
                for i, ln in enumerate(lines):
                    painter.drawText(tx + 8, ty + 8 + i * 15, ln)

                # Dot at nearest point
                nx_ = int(cx(n_t))
                painter.setBrush(QColor(_t("ACCENT")))
                pen = QPen(QColor(_t("BG")))
                pen.setWidth(2)
                painter.setPen(pen)
                painter.drawEllipse(nx_ - 5, ny - 5, 10, 10)

        # ── Title + summary ──
        draw_text(pl, 4, cw // 2, 16, "EQUITY CURVE", _t("MUTED"), font_bold)
        if self._data:
            final = self._data[-1][1]
            eff_start = self._start if self._start > 0 else self._data[0][1]
            pnl   = final - eff_start
            sign  = "+" if pnl >= 0 else ""
            n_tr  = len(self._data)
            summary = (f"NET {sign}${pnl:,.2f}  ·  {n_tr} trades  ·  "
                       "scroll=zoom  drag=pan  right-click=reset")
            col = _t("GREEN") if pnl >= 0 else _t("RED")
            draw_text(pl + cw // 2, 4, cw // 2, 16, summary, col,
                      font_bold, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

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
            col = _t("RED") if max_dd > 20 else _t("MUTED")
            draw_text(pl, H - pb + 5, 100, pb - 5,
                      f"MaxDD {max_dd:.1f}%", col, font_tiny)

        # ── No visible data hint ──
        if len(vis) < 2 and len(self._data) >= 2:
            draw_text(pl, pt, cw, ch,
                      "No data in visible range\nright-click to reset view",
                      _t("MUTED"), font_label, Qt.AlignmentFlag.AlignCenter)

        painter.end()

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _nice_tick_step(self, span_s: float, max_ticks: int) -> float:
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