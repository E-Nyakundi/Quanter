"""
gui/components/performance.py
==============================
PerformancePanel — "PERFORMANCE" centre tab.

Layout (top-to-bottom inside the tab):
  ┌─────────────────────────────────────────────────────────────┐
  │  SESSION SUMMARY BAR   (6 stat boxes in a row)              │
  ├─────────────────────────────────────────────────────────────┤
  │  EQUITY + DRAWDOWN CHART (canvas, resizable)                │
  ├─────────────────────────────────────────────────────────────┤
  │  GATE KILL BAR CHART  (canvas, fixed height ~130px)         │
  ├─────────────────────────────────────────────────────────────┤
  │  DAILY P&L TABLE       (virtualised canvas rows)            │
  └─────────────────────────────────────────────────────────────┘

All rendering is canvas-based (no ttk) to stay consistent with the rest
of the codebase and survive theme switches via recolour().

Public API
----------
  panel.refresh(snapshot: dict)   — called by QuanterApp._poll_queue every 150ms
  panel.recolour()                — called after a theme switch
"""

from __future__ import annotations

import tkinter as tk
from datetime import datetime
from typing   import Dict, List, Optional, Tuple

from gui.theme import _t, _tag, FONT_LABEL, FONT_SMALL, FONT_TINY, FONT_BIG, FONT_MED

# ── Layout constants ─────────────────────────────────────────────────────────
_CHART_H     = 180   # equity + drawdown chart height (px)
_GATE_H      = 130   # gate kill bar chart height (px)
_GATE_BAR_W  = 44    # max bar width in the gate chart
_TABLE_ROW_H = 20    # daily table row height
_SUMMARY_H   = 72    # session summary bar height

# Gate display order and short labels
_GATE_ORDER = [
    "G1·SESSION", "G2·HTF", "G3·ASIAN",
    "G4·SWEEP",   "G5·SWEEP_BIAS", "G6·DISP",
    "G7·OB",      "G8·ENTRY",
    # scalp alternates
    "G2·TREND", "G3·BOS", "G4·PULLBACK", "G3·CONS", "G4·BREAK",
    "DATA_FAIL",
]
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


class PerformancePanel(tk.Frame):
    """
    Composite performance panel.  Instantiate once; call refresh() regularly.
    """

    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        _tag(self, "bg")
        self._last_snap: Optional[dict] = None
        self._build()

    # ── Build ────────────────────────────────────────────────────────────────

    def _build(self):
        # ── Session summary bar ───────────────────────────────────────────────
        self._sum_frame = tk.Frame(self, bg=_t("BG3"), height=_SUMMARY_H)
        _tag(self._sum_frame, "canvas_bg3")
        self._sum_frame.pack(fill="x")
        self._sum_frame.pack_propagate(False)
        self._build_summary()

        tk.Frame(self, bg=_t("BORDER"), height=1).pack(fill="x")

        # ── Equity + drawdown chart ───────────────────────────────────────────
        chart_lbl = tk.Label(self, text="EQUITY  /  DRAWDOWN",
                             bg=_t("BG"), fg=_t("MUTED"),
                             font=("Courier New", 7, "bold"), anchor="w", padx=8)
        _tag(chart_lbl, "bg", "muted")
        chart_lbl.pack(fill="x")

        self._chart_cv = tk.Canvas(self, bg=_t("BG"),
                                   height=_CHART_H, highlightthickness=0)
        _tag(self._chart_cv, "canvas_w")
        self._chart_cv.pack(fill="x", padx=6, pady=(0, 4))
        self._chart_cv.bind("<Configure>", lambda e: self._draw_chart())

        tk.Frame(self, bg=_t("BORDER"), height=1).pack(fill="x")

        # ── Gate kill chart ───────────────────────────────────────────────────
        gate_lbl = tk.Label(self, text="GATE  KILL  BREAKDOWN",
                            bg=_t("BG"), fg=_t("MUTED"),
                            font=("Courier New", 7, "bold"), anchor="w", padx=8)
        _tag(gate_lbl, "bg", "muted")
        gate_lbl.pack(fill="x")

        self._gate_cv = tk.Canvas(self, bg=_t("BG"),
                                  height=_GATE_H, highlightthickness=0)
        _tag(self._gate_cv, "canvas_w")
        self._gate_cv.pack(fill="x", padx=6, pady=(0, 4))
        self._gate_cv.bind("<Configure>", lambda e: self._draw_gate_chart())

        tk.Frame(self, bg=_t("BORDER"), height=1).pack(fill="x")

        # ── Daily table ───────────────────────────────────────────────────────
        tbl_lbl = tk.Label(self, text="DAILY  P&L  BREAKDOWN",
                           bg=_t("BG"), fg=_t("MUTED"),
                           font=("Courier New", 7, "bold"), anchor="w", padx=8)
        _tag(tbl_lbl, "bg", "muted")
        tbl_lbl.pack(fill="x")

        tbl_hdr = tk.Canvas(self, bg=_t("BG3"), height=20, highlightthickness=0)
        _tag(tbl_hdr, "canvas_bg3")
        tbl_hdr.pack(fill="x", padx=6)
        self._tbl_hdr = tbl_hdr
        self._draw_table_header()

        body = tk.Frame(self, bg=_t("BG"))
        _tag(body, "bg")
        body.pack(fill="both", expand=True, padx=6)

        self._tbl_cv = tk.Canvas(body, bg=_t("BG"), highlightthickness=0)
        _tag(self._tbl_cv, "canvas_w")
        tbl_sb = tk.Scrollbar(body, orient="vertical", command=self._tbl_cv.yview)
        _tag(tbl_sb, "scrollbar")
        self._tbl_cv.configure(yscrollcommand=tbl_sb.set)
        self._tbl_cv.pack(side="left", fill="both", expand=True)
        tbl_sb.pack(side="right", fill="y")
        self._tbl_cv.bind("<Configure>", lambda e: self._draw_table())

        # mouse wheel
        for cv in (self._tbl_cv,):
            cv.bind("<MouseWheel>", self._mw)
            cv.bind("<Button-4>",   self._mw)
            cv.bind("<Button-5>",   self._mw)

    def _build_summary(self):
        """Six stat boxes in a horizontal row inside _sum_frame."""
        for w in self._sum_frame.winfo_children():
            w.destroy()
        self._sv: Dict[str, tk.StringVar] = {}
        specs = [
            ("SESSION P&L",   "session_pnl_str",   "GREEN"),
            ("SIGNALS FIRED", "session_signals_str","ACCENT"),
            ("REAL TRADES",   "session_trades_str", "YELLOW"),
            ("WIN RATE",      "win_rate_str",       "GREEN"),
            ("MAX DRAWDOWN",  "max_dd_str",         "RED"),
            ("NO-TRADES",     "no_trades_str",      "MUTED"),
        ]
        for label, key, col_key in specs:
            box = tk.Frame(self._sum_frame, bg=_t("BG3"), padx=10)
            _tag(box, "stat_box")
            box.pack(side="left", fill="both", expand=True, pady=8, padx=4)
            lbl = tk.Label(box, text=label, bg=_t("BG3"), fg=_t("MUTED"),
                           font=FONT_TINY, anchor="w")
            _tag(lbl, "stat_box", "muted")
            lbl.pack(anchor="w")
            var = tk.StringVar(value="—")
            self._sv[key] = var
            val_lbl = tk.Label(box, textvariable=var, bg=_t("BG3"),
                               fg=_t(col_key), font=("Courier New", 13, "bold"), anchor="w")
            _tag(val_lbl, "stat_box")
            val_lbl.pack(anchor="w")

    # ── Public API ───────────────────────────────────────────────────────────

    def refresh(self, snapshot: dict) -> None:
        """Called from QuanterApp._poll_queue — update all sub-widgets."""
        self._last_snap = snapshot
        self._update_summary(snapshot)
        self._draw_chart()
        self._draw_gate_chart()
        self._draw_table()

    def recolour(self) -> None:
        """Re-apply theme colours after a theme switch."""
        self._sum_frame.configure(bg=_t("BG3"))
        self._build_summary()
        if self._last_snap:
            self._update_summary(self._last_snap)
        self._chart_cv.configure(bg=_t("BG"))
        self._gate_cv.configure(bg=_t("BG"))
        self._tbl_hdr.configure(bg=_t("BG3"))
        self._tbl_cv.configure(bg=_t("BG"))
        self._draw_chart()
        self._draw_gate_chart()
        self._draw_table_header()
        self._draw_table()

    # ── Summary update ───────────────────────────────────────────────────────

    def _update_summary(self, s: dict) -> None:
        pnl = s.get("session_pnl", 0.0) or 0.0
        self._sv["session_pnl_str"].set(
            f"{'+'if pnl >= 0 else ''}${pnl:,.2f}"
        )
        self._sv["session_signals_str"].set(str(s.get("total_signals", 0)))
        self._sv["session_trades_str"].set(str(s.get("total_trades", 0)))
        wr = s.get("win_rate_pct")
        self._sv["win_rate_str"].set(f"{wr:.0f}%" if wr is not None else "—")
        dd = s.get("max_dd_pct", 0.0) or 0.0
        self._sv["max_dd_str"].set(f"{dd:.2f}%")
        self._sv["no_trades_str"].set(str(s.get("total_no_trades", 0)))

    # ── Equity / drawdown chart ───────────────────────────────────────────────

    def _draw_chart(self) -> None:
        c   = self._chart_cv
        c.delete("all")
        W   = max(c.winfo_width(),  10)
        H   = max(c.winfo_height(), 10)
        s   = self._last_snap
        if not s:
            c.create_text(W // 2, H // 2, text="No data yet",
                          fill=_t("MUTED"), font=FONT_LABEL)
            return

        eq  = s.get("equity", [])
        dd  = s.get("drawdown", [])
        if len(eq) < 2:
            c.create_text(W // 2, H // 2, text="Waiting for trades…",
                          fill=_t("MUTED"), font=FONT_LABEL)
            return

        pad_l, pad_r, pad_t, pad_b = 46, 10, 8, 20

        # ── Equity line (top 65% of chart) ────────────────────────────────────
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

        # grid
        for level in [eq_min, (eq_min + eq_max) / 2, eq_max]:
            y = _ey(level)
            c.create_line(pad_l, y, W - pad_r, y,
                          fill=_t("BORDER"), dash=(2, 4))
            c.create_text(pad_l - 4, y, text=f"{level:,.0f}",
                          anchor="e", fill=_t("MUTED"), font=FONT_TINY)

        # line
        pts = [(_ex(i), _ey(v)) for i, v in enumerate(eq_vals)]
        if len(pts) >= 2:
            flat = [x for p in pts for x in p]
            c.create_line(*flat, fill=_t("ACCENT"), width=1, smooth=True)

        # label
        c.create_text(pad_l, pad_t - 2, text="EQUITY",
                      anchor="w", fill=_t("ACCENT"), font=FONT_TINY)

        # ── Drawdown bars (bottom 35%) ─────────────────────────────────────────
        dd_top  = eq_h
        dd_vals = [v for _, v in dd]
        dd_max  = max(dd_vals) if dd_vals else 1.0
        dd_max  = dd_max or 1.0

        def _dy(v):
            frac = v / dd_max
            return H - pad_b - frac * (H - dd_top - pad_b - 4)

        c.create_line(pad_l, H - pad_b, W - pad_r, H - pad_b,
                      fill=_t("BORDER"))

        if len(dd_vals) >= 2:
            step = max(1, len(dd_vals) // 200)
            for i in range(0, len(dd_vals), step):
                x  = _ex(i * (len(eq) - 1) / max(len(dd) - 1, 1))
                y0 = _dy(dd_vals[i])
                c.create_line(x, H - pad_b, x, y0, fill=_t("RED"), width=1)

        dd_cur = dd_vals[-1] if dd_vals else 0.0
        c.create_text(pad_l, dd_top + 2, text=f"DD  {dd_cur:.2f}%",
                      anchor="w", fill=_t("RED"), font=FONT_TINY)

    # ── Gate kill bar chart ───────────────────────────────────────────────────

    def _draw_gate_chart(self) -> None:
        c = self._gate_cv
        c.delete("all")
        W = max(c.winfo_width(), 10)
        H = max(c.winfo_height(), 10)
        s = self._last_snap
        if not s:
            return

        kills = {k: v for k, v in s.get("gate_kills", {}).items() if v > 0}
        if not kills:
            c.create_text(W // 2, H // 2, text="No blocked cycles yet",
                          fill=_t("MUTED"), font=FONT_LABEL)
            return

        # Show at most 10 gates, sorted by kill count desc
        items    = sorted(kills.items(), key=lambda kv: -kv[1])[:10]
        n        = len(items)
        bar_area = W - 8
        slot_w   = bar_area / n
        max_val  = items[0][1] if items else 1
        pad_b    = 30   # room for labels
        bar_max_h = H - pad_b - 8

        for idx, (gate_id, count) in enumerate(items):
            x_centre = 4 + slot_w * idx + slot_w / 2
            bar_h    = int(count / max_val * bar_max_h)
            x0 = x_centre - min(slot_w * 0.35, _GATE_BAR_W / 2)
            x1 = x_centre + min(slot_w * 0.35, _GATE_BAR_W / 2)
            y0 = H - pad_b - bar_h
            y1 = H - pad_b

            # Colour by gate family
            if "SESSION" in gate_id:
                bar_col = _t("MUTED")
            elif "HTF" in gate_id or "TREND" in gate_id:
                bar_col = _t("ACCENT2")
            elif "ASIAN" in gate_id or "BOS" in gate_id or "CONS" in gate_id:
                bar_col = _t("YELLOW")
            elif "SWEEP" in gate_id or "PULLBACK" in gate_id or "BREAK" in gate_id:
                bar_col = _t("ACCENT")
            elif "DISP" in gate_id:
                bar_col = _t("RED")
            elif "ENTRY" in gate_id:
                bar_col = _t("GREEN")
            else:
                bar_col = _t("MUTED")

            c.create_rectangle(x0, y0, x1, y1, fill=bar_col, outline="")

            short = _GATE_SHORT.get(gate_id, gate_id[:7])
            c.create_text(x_centre, y1 + 4, text=short,
                          anchor="n", fill=_t("MUTED"), font=FONT_TINY)
            c.create_text(x_centre, y0 - 2, text=str(count),
                          anchor="s", fill=_t("TEXT2"), font=FONT_TINY)

    # ── Daily table ───────────────────────────────────────────────────────────

    def _draw_table_header(self) -> None:
        hdr = self._tbl_hdr
        hdr.delete("all")
        cols  = ["DATE",    "TRADES", "WINS",  "P&L",    "WIN%"]
        widths = [110,       60,       50,       90,       60]
        x = 4
        for head, w in zip(cols, widths):
            hdr.create_text(x + 4, 10, text=head, anchor="w",
                            fill=_t("MUTED"), font=("Courier New", 7, "bold"))
            x += w

    def _draw_table(self) -> None:
        c = self._tbl_cv
        c.delete("all")
        s = self._last_snap
        if not s:
            return
        rows  = s.get("daily_rows", [])
        W     = max(c.winfo_width(), 10)
        total = len(rows) * _TABLE_ROW_H
        c.configure(scrollregion=(0, 0, W, max(total, 1)))

        cols   = ["date",    "trades", "wins",  "pnl_usd", "wr_pct"]
        widths = [110,        60,       50,       90,        60]

        for idx, row in enumerate(rows):
            y0     = idx * _TABLE_ROW_H
            row_bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            c.create_rectangle(0, y0, W, y0 + _TABLE_ROW_H, fill=row_bg, outline="")

            pnl = row.get("pnl_usd", 0.0) or 0.0
            wr  = row.get("wr_pct")

            cells = [
                str(row.get("date", "—")),
                str(row.get("trades", 0)),
                str(row.get("wins", 0)),
                f"{'+'if pnl >= 0 else ''}${pnl:,.2f}",
                f"{wr:.0f}%" if wr is not None else "—",
            ]
            colors = [
                _t("TEXT2"),
                _t("ACCENT2"),
                _t("GREEN"),
                _t("GREEN") if pnl >= 0 else _t("RED"),
                _t("GREEN") if (wr or 0) >= 50 else _t("RED"),
            ]

            x = 4
            for text, col, w in zip(cells, colors, widths):
                c.create_text(x + 4, y0 + _TABLE_ROW_H // 2,
                              text=text, anchor="w",
                              fill=col, font=FONT_SMALL)
                x += w

    def _mw(self, event) -> None:
        delta = -1 if (event.num == 5 or event.delta < 0) else 1
        self._tbl_cv.yview_scroll(-delta, "units")