"""
gui/components/feed.py
======================
VirtualFeed — virtualised canvas table that displays trade signals.

Constants
---------
COL_WIDTHS  — pixel widths for each column
COL_HEADS   — column header labels
ROW_H       — row height in pixels
"""

from __future__ import annotations

import tkinter as tk
from typing import List

from gui.theme import _t, _tag, FONT_LABEL, FONT_SMALL, FONT_TINY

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