"""
gui/components/performance.py
==============================
PerformancePanel — "PERFORMANCE" centre tab.

Layout (top-to-bottom):
  ┌─────────────────────────────────────────────────────────────┐
  │  SESSION SUMMARY BAR   (6 stat boxes in a row)              │
  ├─────────────────────────────────────────────────────────────┤
  │  EQUITY + DRAWDOWN CHART  (custom-painted, resizable)       │
  ├─────────────────────────────────────────────────────────────┤
  │  GATE KILL BAR CHART      (custom-painted, fixed height)    │
  ├─────────────────────────────────────────────────────────────┤
  │  DAILY P&L TABLE          (virtualised rows)                │
  └─────────────────────────────────────────────────────────────┘

Public API
----------
  panel.refresh(snapshot: dict)   — called by QuanterApp poll loop every 150ms
  panel.recolour()                — called after a theme switch
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import Qt, QRect, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollBar, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from gui.theme import _t, qfont

# ── Layout ────────────────────────────────────────────────────────────────────
_CHART_H     = 180
_GATE_H      = 130
_GATE_BAR_W  = 44
_TABLE_ROW_H = 20
_SUMMARY_H   = 72

_GATE_SHORT = {
    "G1·SESSION":    "G1 SES",
    "G2·HTF":        "G2 HTF",
    "G3·ASIAN":      "G3 ASN",
    "G4·SWEEP":      "G4 SWP",
    "G5·SWEEP_BIAS": "G5 BIA",
    "G6·DISP":       "G6 DSP",
    "G7·OB":         "G7 OB",
    "G8·ENTRY":      "G8 ENT",
    "G2·TREND":      "G2 TRD",
    "G3·BOS":        "G3 BOS",
    "G4·PULLBACK":   "G4 PBK",
    "G3·CONS":       "G3 CON",
    "G4·BREAK":      "G4 BRK",
    "DATA_FAIL":     "DATA",
}


# ── Sub-widgets ───────────────────────────────────────────────────────────────

class _ChartWidget(QWidget):
    def __init__(self, panel: "PerformancePanel"):
        super().__init__(panel)
        self._panel = panel
        self.setFixedHeight(_CHART_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event):
        s = self._panel._last_snap
        W = self.width()
        H = self.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(0, 0, W, H, QColor(_t("BG")))

        tiny  = qfont(7)
        label = qfont(9)

        if not s:
            painter.setFont(label)
            painter.setPen(QColor(_t("MUTED")))
            painter.drawText(QRect(0, 0, W, H), Qt.AlignmentFlag.AlignCenter, "No data yet")
            painter.end()
            return

        eq  = s.get("equity", [])
        dd  = s.get("drawdown", [])
        if len(eq) < 2:
            painter.setFont(label)
            painter.setPen(QColor(_t("MUTED")))
            painter.drawText(QRect(0, 0, W, H), Qt.AlignmentFlag.AlignCenter, "Waiting for trades…")
            painter.end()
            return

        pad_l, pad_r, pad_t, pad_b = 46, 10, 8, 20
        eq_h     = int(H * 0.65)
        eq_vals  = [v for _, v in eq]
        eq_min   = min(eq_vals)
        eq_max   = max(eq_vals)
        eq_range = eq_max - eq_min or 1.0

        def _ex(i):
            return pad_l + (i / (len(eq) - 1)) * (W - pad_l - pad_r)

        def _ey(v):
            frac = (v - eq_min) / eq_range
            return pad_t + (1 - frac) * (eq_h - pad_t - 4)

        # Y grid
        for level in [eq_min, (eq_min + eq_max) / 2, eq_max]:
            y = int(_ey(level))
            pen = QPen(QColor(_t("BORDER")))
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(pad_l, y, W - pad_r, y)
            painter.setFont(tiny)
            painter.setPen(QColor(_t("MUTED")))
            painter.drawText(QRect(0, y - 8, pad_l - 4, 16),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             f"{level:,.0f}")

        # Equity line
        pts = [(int(_ex(i)), int(_ey(v))) for i, v in enumerate(eq_vals)]
        if len(pts) >= 2:
            pen = QPen(QColor(_t("ACCENT")))
            pen.setWidth(1)
            painter.setPen(pen)
            for i in range(1, len(pts)):
                painter.drawLine(pts[i-1][0], pts[i-1][1], pts[i][0], pts[i][1])

        painter.setFont(tiny)
        painter.setPen(QColor(_t("ACCENT")))
        painter.drawText(QRect(pad_l, pad_t - 2, 60, 12),
                         Qt.AlignmentFlag.AlignLeft, "EQUITY")

        # Drawdown bars (bottom 35%)
        dd_top  = eq_h
        dd_vals = [v for _, v in dd]
        dd_max  = max(dd_vals) if dd_vals else 1.0
        dd_max  = dd_max or 1.0

        painter.drawLine(pad_l, H - pad_b, W - pad_r, H - pad_b)

        if len(dd_vals) >= 2:
            def _dy(v):
                frac = v / dd_max
                return H - pad_b - int(frac * (H - dd_top - pad_b - 4))

            pen = QPen(QColor(_t("RED")))
            pen.setWidth(1)
            painter.setPen(pen)
            step = max(1, len(dd_vals) // 200)
            for i in range(0, len(dd_vals), step):
                x  = int(_ex(i * (len(eq) - 1) / max(len(dd) - 1, 1)))
                painter.drawLine(x, H - pad_b, x, _dy(dd_vals[i]))

        dd_cur = dd_vals[-1] if dd_vals else 0.0
        painter.setFont(tiny)
        painter.setPen(QColor(_t("RED")))
        painter.drawText(QRect(pad_l, dd_top + 2, 80, 12),
                         Qt.AlignmentFlag.AlignLeft, f"DD  {dd_cur:.2f}%")

        painter.end()


class _GateChart(QWidget):
    def __init__(self, panel: "PerformancePanel"):
        super().__init__(panel)
        self._panel = panel
        self.setFixedHeight(_GATE_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event):
        s = self._panel._last_snap
        W = self.width()
        H = self.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(0, 0, W, H, QColor(_t("BG")))

        if not s:
            painter.end()
            return

        kills = {k: v for k, v in s.get("gate_kills", {}).items() if v > 0}
        if not kills:
            painter.setFont(qfont(9))
            painter.setPen(QColor(_t("MUTED")))
            painter.drawText(QRect(0, 0, W, H),
                             Qt.AlignmentFlag.AlignCenter, "No blocked cycles yet")
            painter.end()
            return

        items    = sorted(kills.items(), key=lambda kv: -kv[1])[:10]
        n        = len(items)
        bar_area = W - 8
        slot_w   = bar_area / n
        max_val  = items[0][1]
        pad_b    = 30
        bar_max_h = H - pad_b - 8

        for idx, (gate_id, count) in enumerate(items):
            xc   = 4 + slot_w * idx + slot_w / 2
            bar_h = int(count / max_val * bar_max_h)
            bw   = min(slot_w * 0.7, _GATE_BAR_W)
            x0   = int(xc - bw / 2)
            x1   = int(xc + bw / 2)
            y0   = H - pad_b - bar_h
            y1   = H - pad_b

            if "SESSION" in gate_id:   col = _t("MUTED")
            elif "HTF" in gate_id or "TREND" in gate_id: col = _t("ACCENT2")
            elif "ASIAN" in gate_id or "BOS" in gate_id or "CONS" in gate_id: col = _t("YELLOW")
            elif "SWEEP" in gate_id or "PULLBACK" in gate_id or "BREAK" in gate_id: col = _t("ACCENT")
            elif "DISP" in gate_id:    col = _t("RED")
            elif "ENTRY" in gate_id:   col = _t("GREEN")
            else:                      col = _t("MUTED")

            painter.fillRect(x0, y0, x1 - x0, y1 - y0, QColor(col))

            short = _GATE_SHORT.get(gate_id, gate_id[:7])
            painter.setFont(qfont(7))
            painter.setPen(QColor(_t("MUTED")))
            painter.drawText(QRect(x0, y1 + 2, x1 - x0, pad_b - 2),
                             Qt.AlignmentFlag.AlignCenter, short)
            painter.setPen(QColor(_t("TEXT2")))
            painter.drawText(QRect(x0, y0 - 14, x1 - x0, 14),
                             Qt.AlignmentFlag.AlignCenter, str(count))

        painter.end()


class _TableCanvas(QWidget):
    def __init__(self, panel: "PerformancePanel"):
        super().__init__(panel)
        self._panel   = panel
        self._scroll_y = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, event):
        s = self._panel._last_snap
        W = self.width()
        H = self.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(0, 0, W, H, QColor(_t("BG")))

        if not s:
            painter.end()
            return

        rows = s.get("daily_rows", [])
        if not rows:
            painter.end()
            return

        tiny = qfont(7)
        col_keys   = ["date",    "trades", "wins",  "pnl_usd", "wr_pct", "max_dd_pct"]
        col_widths = [110,        60,       50,       90,        60,       70]

        scroll = self._scroll_y
        first  = max(0, scroll // _TABLE_ROW_H)
        last   = min(len(rows) - 1, (scroll + H) // _TABLE_ROW_H + 1)

        for idx in range(first, last + 1):
            row = rows[idx]
            y0  = idx * _TABLE_ROW_H - scroll
            bg  = _t("BG2") if idx % 2 == 0 else _t("BG")
            painter.fillRect(0, y0, W, _TABLE_ROW_H, QColor(bg))

            pnl = row.get("pnl_usd", 0.0) or 0.0
            wr  = row.get("wr_pct")
            ddd = row.get("max_dd_pct", 0.0) or 0.0

            cells  = [
                str(row.get("date", "—")),
                str(row.get("trades", 0)),
                str(row.get("wins",   0)),
                f"{'+'if pnl >= 0 else ''}${pnl:,.2f}",
                f"{wr:.0f}%" if wr is not None else "—",
                f"{ddd:.2f}%" if ddd > 0 else "—",
            ]
            colors = [
                _t("TEXT2"),
                _t("ACCENT2"),
                _t("GREEN"),
                _t("GREEN") if pnl >= 0 else _t("RED"),
                _t("GREEN") if (wr or 0) >= 50 else _t("RED"),
                _t("RED")   if ddd > 0 else _t("MUTED"),
            ]

            x = 4
            painter.setFont(tiny)
            for text, col, cw in zip(cells, colors, col_widths):
                painter.setPen(QColor(col))
                painter.drawText(QRect(x + 4, y0, cw - 6, _TABLE_ROW_H),
                                 Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                                 text)
                x += cw

        painter.end()

    def total_h(self) -> int:
        s    = self._panel._last_snap
        rows = s.get("daily_rows", []) if s else []
        return len(rows) * _TABLE_ROW_H


# ── Main panel ────────────────────────────────────────────────────────────────

class PerformancePanel(QFrame):
    """Composite performance panel. Call refresh() regularly."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._last_snap: Optional[dict] = None
        self._build()

    # ── Build ─────────────────────────────────────────────────────────────────

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ── Summary bar ──
        self._sum_frame = QWidget()
        self._sum_frame.setFixedHeight(_SUMMARY_H)
        self._sum_frame.setStyleSheet(f"background:{_t('BG3')};")
        self._sum_layout = QHBoxLayout(self._sum_frame)
        self._sum_layout.setContentsMargins(4, 6, 4, 6)
        self._sum_layout.setSpacing(4)
        self._stat_labels: Dict[str, QLabel] = {}
        self._build_summary()
        layout.addWidget(self._sum_frame)

        # ── Divider ──
        layout.addWidget(self._divider())

        # ── Chart label + chart ──
        layout.addWidget(self._section_label("EQUITY  /  DRAWDOWN"))
        self._chart_widget = _ChartWidget(self)
        layout.addWidget(self._chart_widget)
        layout.addWidget(self._divider())

        # ── Gate chart ──
        layout.addWidget(self._section_label("GATE  KILL  BREAKDOWN"))
        self._gate_widget = _GateChart(self)
        layout.addWidget(self._gate_widget)
        layout.addWidget(self._divider())

        # ── Daily table ──
        layout.addWidget(self._section_label("DAILY  P&L  BREAKDOWN"))

        # Table header
        self._tbl_hdr = QWidget()
        self._tbl_hdr.setFixedHeight(20)
        self._tbl_hdr.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._tbl_hdr.paintEvent = self._paint_tbl_header   # type: ignore[method-assign]
        layout.addWidget(self._tbl_hdr)

        # Table body
        tbl_row = QWidget()
        tbl_row_layout = QHBoxLayout(tbl_row)
        tbl_row_layout.setContentsMargins(0, 0, 0, 0)
        tbl_row_layout.setSpacing(0)

        self._tbl_canvas = _TableCanvas(self)
        self._tbl_vbar   = QScrollBar(Qt.Orientation.Vertical)
        self._tbl_vbar.setSingleStep(_TABLE_ROW_H)
        self._tbl_vbar.valueChanged.connect(self._on_tbl_scroll)

        tbl_row_layout.addWidget(self._tbl_canvas)
        tbl_row_layout.addWidget(self._tbl_vbar)
        layout.addWidget(tbl_row, 1)  # stretch=1 → takes remaining space

    def _build_summary(self):
        for i in reversed(range(self._sum_layout.count())):
            w = self._sum_layout.itemAt(i).widget()
            if w:
                w.deleteLater()
        self._stat_labels.clear()

        specs = [
            ("SESSION P&L",   "session_pnl_str",    "GREEN"),
            ("SIGNALS FIRED", "session_signals_str", "ACCENT"),
            ("REAL TRADES",   "session_trades_str",  "YELLOW"),
            ("WIN RATE",      "win_rate_str",        "GREEN"),
            ("MAX DRAWDOWN",  "max_dd_str",          "RED"),
            ("NO-TRADES",     "no_trades_str",       "MUTED"),
        ]
        for lbl_text, key, col_key in specs:
            box = QWidget()
            box.setStyleSheet(f"background:{_t('BG3')};border-radius:3px;")
            bl  = QVBoxLayout(box)
            bl.setContentsMargins(8, 4, 8, 4)
            bl.setSpacing(1)

            title = QLabel(lbl_text)
            title.setFont(qfont(7))
            title.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
            bl.addWidget(title)

            val = QLabel("—")
            val.setFont(qfont(12, bold=True))
            val.setStyleSheet(f"color:{_t(col_key)};background:transparent;")
            bl.addWidget(val)

            self._stat_labels[key] = val
            self._sum_layout.addWidget(box)

    def _divider(self) -> QWidget:
        d = QWidget()
        d.setFixedHeight(1)
        d.setStyleSheet(f"background:{_t('BORDER')};")
        return d

    def _section_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setFont(qfont(7, bold=True))
        lbl.setStyleSheet(f"color:{_t('MUTED')};background:{_t('BG')};padding:2px 8px;")
        return lbl

    def _paint_tbl_header(self, event):
        painter = QPainter(self._tbl_hdr)
        painter.fillRect(0, 0, self._tbl_hdr.width(), 20, QColor(_t("BG3")))
        painter.setFont(qfont(7, bold=True))
        painter.setPen(QColor(_t("MUTED")))
        cols   = ["DATE",  "TRADES", "WINS", "P&L",  "WIN%",  "DDD"]
        widths = [110,      60,       50,     90,      60,      70]
        x = 4
        for head, w in zip(cols, widths):
            painter.drawText(QRect(x + 4, 0, w - 6, 20),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             head)
            x += w
        painter.end()

    # ── Public API ────────────────────────────────────────────────────────────

    def refresh(self, snapshot: dict) -> None:
        self._last_snap = snapshot
        self._update_summary(snapshot)
        self._chart_widget.update()
        self._gate_widget.update()
        self._update_tbl_scrollbar()
        self._tbl_canvas.update()

    def recolour(self) -> None:
        self._sum_frame.setStyleSheet(f"background:{_t('BG3')};")
        self._build_summary()
        if self._last_snap:
            self._update_summary(self._last_snap)
        self._chart_widget.update()
        self._gate_widget.update()
        self._tbl_hdr.update()
        self._tbl_canvas.update()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _update_summary(self, s: dict) -> None:
        pnl = s.get("session_pnl", 0.0) or 0.0
        self._stat_labels["session_pnl_str"].setText(
            f"{'+'if pnl >= 0 else ''}${pnl:,.2f}")
        self._stat_labels["session_signals_str"].setText(str(s.get("total_signals", 0)))
        self._stat_labels["session_trades_str"].setText(str(s.get("total_trades",  0)))
        wr = s.get("win_rate_pct")
        self._stat_labels["win_rate_str"].setText(f"{wr:.0f}%" if wr is not None else "—")
        dd = s.get("max_dd_pct", 0.0) or 0.0
        self._stat_labels["max_dd_str"].setText(f"{dd:.2f}%")
        self._stat_labels["no_trades_str"].setText(str(s.get("total_no_trades", 0)))

    def _update_tbl_scrollbar(self):
        total   = self._tbl_canvas.total_h()
        visible = self._tbl_canvas.height()
        maximum = max(0, total - visible)
        self._tbl_vbar.setMaximum(maximum)
        self._tbl_vbar.setPageStep(max(1, visible))

    def _on_tbl_scroll(self, value: int):
        self._tbl_canvas._scroll_y = value
        self._tbl_canvas.update()

    def wheelEvent(self, event):
        delta = -event.angleDelta().y() // 8
        self._tbl_vbar.setValue(
            max(0, min(self._tbl_vbar.maximum(), self._tbl_vbar.value() + delta)))
        event.accept()