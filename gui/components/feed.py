"""
gui/components/feed.py
======================
VirtualFeed — virtualised QAbstractScrollArea table for trade signals.

Architecture
------------
Uses a custom QWidget with QPainter for pixel-perfect virtualised rendering.
Only rows visible in the viewport are drawn each frame — performance is flat
regardless of history size (MAX_ROWS=500 hard cap).

Scroll design
-------------
- Auto-follows bottom ONLY when the user is already near the bottom
- Manual scroll disables auto-follow until user scrolls back to bottom
"""

from __future__ import annotations

from collections import deque
from typing import Optional

from PyQt6.QtCore import Qt, QRect, QSize
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPen, QResizeEvent,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QFrame, QScrollBar, QSizePolicy, QWidget,
)

from gui.theme import _t, qfont

# ── Layout ─────────────────────────────────────────────────────────────────────
COL_WIDTHS = [125, 55, 38, 75, 75, 75, 75, 75, 48, 80, 100, 90]
COL_HEADS  = ["TIME", "TYPE", "SIG", "ENTRY", "SL", "TP1", "TP2", "TP3",
              "LOTS", "BAL", "TRAIL EXIT", "GATE"]
ROW_H    = 22
HDR_H    = 28
MAX_ROWS = 500


class _FeedCanvas(QWidget):
    """Raw painting surface — header + body rows."""

    def __init__(self, parent: "VirtualFeed"):
        super().__init__(parent)
        self._feed = parent
        self.setFont(qfont(8))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        W = self.width()
        rows = list(self._feed._rows)
        n    = len(rows)

        # ── Header ──
        painter.fillRect(0, 0, W, HDR_H, QColor(_t("BG3")))
        painter.setFont(qfont(8, bold=True))
        painter.setPen(QColor(_t("MUTED")))
        x = 4
        for head, w in zip(COL_HEADS, COL_WIDTHS):
            painter.drawText(x + 4, 0, w - 4, HDR_H,
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             head)
            x += w

        # 1px separator
        painter.fillRect(0, HDR_H, W, 1, QColor(_t("BORDER")))

        if n == 0:
            painter.setFont(qfont(9))
            painter.setPen(QColor(_t("MUTED")))
            body_y = HDR_H + 1
            body_h = self.height() - body_y
            painter.drawText(0, body_y, W, body_h,
                             Qt.AlignmentFlag.AlignCenter, "No signals yet")
            return

        # ── Body rows (virtualised) ──
        body_top = HDR_H + 1
        scroll_y = self._feed._scroll_y
        total_h  = n * ROW_H
        viewport_h = self.height() - body_top

        first = max(0, scroll_y // ROW_H)
        last  = min(n - 1, (scroll_y + viewport_h) // ROW_H + 1)

        painter.setFont(qfont(8))

        for idx in range(first, last + 1):
            r   = rows[idx]
            y0  = body_top + idx * ROW_H - scroll_y

            sig      = r.get("signal", "")
            is_trade = sig in ("BUY", "SELL")

            # Row background
            bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            painter.fillRect(0, y0, W, ROW_H, QColor(bg))

            # Left-edge tick: green for trade signals, yellow for blocked cycles
            kill_label = r.get("kill_gate", "") or ""
            # "executed" is set explicitly for live rows (True = slot was free).
            # Backtest rows don't set it, so fall back to lot_size presence.
            _exec_flag = r.get("executed")
            if _exec_flag is not None:
                executed = bool(_exec_flag)
            else:
                executed = is_trade and r.get("lot_size") is not None
            if executed:
                painter.fillRect(0, y0, 3, ROW_H, QColor(_t("GREEN")))
            elif is_trade:
                painter.fillRect(0, y0, 3, ROW_H, QColor(_t("ACCENT")))
            elif not is_trade and kill_label and kill_label != "G1·SESSION":
                painter.fillRect(0, y0, 2, ROW_H, QColor(_t("YELLOW")))

            # Signal colour
            if sig == "BUY":
                sig_col, sig_text = _t("GREEN"), "BUY"
            elif sig == "SELL":
                sig_col, sig_text = _t("RED"), "SELL"
            else:
                sig_col, sig_text = _t("MUTED"), "NT"

            # Row type label — distinguishes signal from no-trade
            if executed:
                type_text, type_col = "TRADE", _t("GREEN")
            elif is_trade:
                type_text, type_col = "SIGNAL", _t("ACCENT")
            else:
                type_text, type_col = "SKIP", _t("MUTED")

            # Time
            t = r.get("time", "")
            if hasattr(t, "strftime"):
                t = t.strftime("%m-%d %H:%M")

            # Trail exit
            tp_pts = r.get("trail_pnl_pts")
            te     = r.get("trail_exit")
            if te and tp_pts is not None:
                trail_str = f"{te:.2f} ({tp_pts:+.0f})"
                trail_col = _t("GREEN") if tp_pts > 0 else _t("RED")
            else:
                trail_str, trail_col = "—", _t("MUTED")

            def fmt(key, dec=3, _r=r):
                v = _r.get(key)
                return f"{v:.{dec}f}" if v is not None else "—"

            # Running account balance after this row (backtest: set by the
            # backtester on every cycle; live: only meaningful once trades
            # have been recorded). Blank for rows where it was never set.
            bal = r.get("balance_after")
            bal_str = f"${bal:,.0f}" if bal is not None else "—"

            # Gate cell
            opp = r.get("opp_count")
            if is_trade and opp:
                gate_text, gate_col = f"OPP:{opp}", _t("YELLOW")
            elif is_trade:
                gate_text, gate_col = "—", _t("MUTED")
            elif kill_label:
                gate_text, gate_col = kill_label, _t("YELLOW")
            else:
                gate_text, gate_col = "NO TRADE", _t("MUTED")

            cells = [
                (str(t),             _t("TEXT2")),
                (type_text,          type_col),
                (sig_text,           sig_col),
                (fmt("entry"),       _t("TEXT")),
                (fmt("stop_loss"),   _t("RED")    if is_trade else _t("MUTED")),
                (fmt("tp1"),         _t("GREEN")  if is_trade else _t("MUTED")),
                (fmt("tp2"),         _t("GREEN")  if is_trade else _t("MUTED")),
                (fmt("tp3"),         _t("GREEN")  if is_trade else _t("MUTED")),
                (fmt("lot_size", 2), _t("ACCENT") if is_trade else _t("MUTED")),
                (bal_str,            _t("TEXT2")  if bal is not None else _t("MUTED")),
                (trail_str,          trail_col),
                (gate_text,          gate_col),
            ]

            x = 4
            for (text, col), cw in zip(cells, COL_WIDTHS):
                painter.setPen(QColor(col))
                painter.drawText(x + 4, y0, cw - 6, ROW_H,
                                 Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                                 str(text)[:20])
                x += cw

        painter.end()

    def sizeHint(self) -> QSize:
        n = len(self._feed._rows)
        return QSize(sum(COL_WIDTHS), HDR_H + 1 + max(n, 1) * ROW_H)


class VirtualFeed(QFrame):
    """Virtualised signal feed widget — drop-in replacement for the Tkinter version."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._rows: deque = deque(maxlen=MAX_ROWS)
        self._follow   = True
        self._scroll_y = 0          # current vertical scroll offset in pixels

        self._canvas = _FeedCanvas(self)
        self._canvas.setMinimumHeight(HDR_H + 1)

        self._vbar = QScrollBar(Qt.Orientation.Vertical, self)
        self._vbar.setSingleStep(ROW_H)
        self._vbar.setPageStep(ROW_H * 10)
        self._vbar.valueChanged.connect(self._on_scrollbar)

        self._layout_widgets()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # ── Layout ────────────────────────────────────────────────────────────────

    def _layout_widgets(self):
        """Position canvas and scrollbar manually (no layout manager needed)."""
        pass

    def resizeEvent(self, event: QResizeEvent):
        W = self.width()
        H = self.height()
        sb_w = self._vbar.sizeHint().width()
        self._canvas.setGeometry(0, 0, W - sb_w, H)
        self._vbar.setGeometry(W - sb_w, 0, sb_w, H)
        self._update_scrollbar()
        self._canvas.update()

    # ── Public API ────────────────────────────────────────────────────────────

    def recolour(self):
        self._canvas.update()

    def clear(self):
        self._rows.clear()
        self._follow   = True
        self._scroll_y = 0
        self._update_scrollbar()
        self._canvas.update()

    def add_row(self, r: dict):
        self._rows.append(r)
        self._update_scrollbar()
        if self._follow:
            self._vbar.setValue(self._vbar.maximum())
        self._canvas.update()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _body_height(self) -> int:
        return self._canvas.height() - HDR_H - 1

    def _total_content_h(self) -> int:
        return len(self._rows) * ROW_H

    def _update_scrollbar(self):
        body_h   = self._body_height()
        content  = self._total_content_h()
        maximum  = max(0, content - body_h)
        self._vbar.setMaximum(maximum)
        self._vbar.setPageStep(max(1, body_h))
        self._scroll_y = min(self._scroll_y, maximum)

    def _on_scrollbar(self, value: int):
        body_h  = self._body_height()
        content = self._total_content_h()
        # Re-enable auto-follow only when truly at the bottom
        at_bottom = (value >= self._vbar.maximum() - 2)
        self._follow   = at_bottom
        self._scroll_y = value
        self._canvas.update()

    def wheelEvent(self, event: QWheelEvent):
        delta = -event.angleDelta().y() // 8    # pixels
        new_val = max(0, min(self._vbar.maximum(), self._vbar.value() + delta))
        self._vbar.setValue(new_val)
        event.accept()