"""
gui/components/feed.py
======================
VirtualFeed — virtualised canvas table that displays trade signals.

Constants
---------
COL_WIDTHS  — pixel widths for each column
COL_HEADS   — column header labels
ROW_H       — row height in pixels

Changes (telemetry edition)
---------------------------
  • New "GATE" column (last) — shows the kill-gate label (e.g. "G3·ASIAN") for
    NO TRADE rows, coloured amber (YELLOW).  BUY/SELL rows show "—".
  • Row background for NO TRADE rows is now BG (dark) as before, but NO TRADE
    rows with a gate label get a faint amber left-edge tick (2px rectangle).
  • The "SIG" cell for NO TRADE rows shows "NT" in MUTED; for BUY/SELL it shows
    the full signal in GREEN/RED as before.
"""

from __future__ import annotations

import tkinter as tk
from typing import List

from gui.theme import _t, _tag, FONT_LABEL, FONT_SMALL, FONT_TINY

# ── Column layout ─────────────────────────────────────────────────────────────
#  TIME  SIG  ENTRY  SL  TP1  TP2  TP3  LOTS  TRAIL EXIT  GATE
COL_WIDTHS = [130, 40, 80, 80, 80, 80, 80, 50, 110, 90]
COL_HEADS  = ["TIME", "SIG", "ENTRY", "SL", "TP1", "TP2", "TP3", "LOTS",
              "TRAIL EXIT", "GATE"]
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
            sig    = r.get("signal", "")
            is_trade = sig in ("BUY", "SELL")

            row_bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            c.create_rectangle(0, y0, W, y0 + ROW_H, fill=row_bg, outline="")

            # ── Kill gate tick (2px left edge for NO TRADE with a gate) ───────
            kill_label = r.get("kill_gate", "") or ""
            if not is_trade and kill_label and kill_label != "G1·SESSION":
                c.create_rectangle(0, y0, 2, y0 + ROW_H,
                                   fill=_t("YELLOW"), outline="")

            # ── Signal cell colour ────────────────────────────────────────────
            if sig == "BUY":
                sig_col  = _t("GREEN")
                sig_text = "BUY"
            elif sig == "SELL":
                sig_col  = _t("RED")
                sig_text = "SELL"
            else:
                sig_col  = _t("MUTED")
                sig_text = "NT"

            # ── Time ─────────────────────────────────────────────────────────
            t = r.get("time", "")
            if hasattr(t, "strftime"):
                t = t.strftime("%m-%d %H:%M")

            # ── Trail exit cell ───────────────────────────────────────────────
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

            # ── Gate kill cell ────────────────────────────────────────────────
            if is_trade:
                gate_text = "—"
                gate_col  = _t("MUTED")
            elif kill_label:
                gate_text = kill_label
                gate_col  = _t("YELLOW")
            else:
                gate_text = "NO TRADE"
                gate_col  = _t("MUTED")

            cells = [
                (str(t),             _t("TEXT2")),
                (sig_text,           sig_col),
                (fmt("entry"),       _t("TEXT")),
                (fmt("stop_loss"),   _t("RED")   if is_trade else _t("MUTED")),
                (fmt("tp1"),         _t("GREEN") if is_trade else _t("MUTED")),
                (fmt("tp2"),         _t("GREEN") if is_trade else _t("MUTED")),
                (fmt("tp3"),         _t("GREEN") if is_trade else _t("MUTED")),
                (fmt("lot_size", 2), _t("ACCENT") if is_trade else _t("MUTED")),
                (trail_str,          trail_col),
                (gate_text,          gate_col),
            ]

            x = 4
            for (text, col), w in zip(cells, COL_WIDTHS):
                c.create_text(x + 4, y0 + ROW_H // 2, text=text[:18],
                              anchor="w", fill=col, font=FONT_SMALL)
                x += w