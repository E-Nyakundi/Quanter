"""
gui/components/feed.py
======================
VirtualFeed — virtualised canvas table for trade signals.

Architecture
------------
The feed uses a simple fixed-size deque buffer (MAX_ROWS=500).
Rendering is purely canvas-based: only rows visible in the viewport
are drawn each frame. This keeps performance flat regardless of history size.

Scroll design
-------------
- Starts at TOP on startup (newest entries scroll INTO view as they arrive,
  but user is not forcibly jumped to bottom)
- Auto-follows bottom ONLY when the user has already scrolled to within
  one viewport height of the end (i.e. they are "watching" new data arrive)
- scrollregion is set EXACTLY to (0, 0, W, n*ROW_H) — no phantom space
- yview fractions are computed AFTER scrollregion is set — never stale
- Scrollbar is linked directly; no manual fraction arithmetic needed
"""

from __future__ import annotations

import tkinter as tk
from collections import deque

from gui.theme import _t, _tag, FONT_LABEL, FONT_SMALL

# ── Layout ────────────────────────────────────────────────────────────────────
COL_WIDTHS = [130, 40, 80, 80, 80, 80, 80, 50, 110, 90]
COL_HEADS  = ["TIME", "SIG", "ENTRY", "SL", "TP1", "TP2", "TP3",
              "LOTS", "TRAIL EXIT", "GATE"]
ROW_H    = 22
MAX_ROWS = 500   # hard cap — oldest rows evicted from front automatically


class VirtualFeed(tk.Frame):

    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        self._rows: deque = deque(maxlen=MAX_ROWS)
        self._follow = True   # whether to auto-scroll to bottom on new rows
        _tag(self, "bg")

        # ── Header row ────────────────────────────────────────────────────────
        hdr = tk.Canvas(self, bg=_t("BG3"), height=28, highlightthickness=0)
        _tag(hdr, "canvas_bg3")
        hdr.pack(fill="x")
        self._hdr = hdr
        self._draw_header()

        sep = tk.Frame(self, bg=_t("BORDER"), height=1)
        _tag(sep, "border_line")
        sep.pack(fill="x")

        # ── Body ──────────────────────────────────────────────────────────────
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
        self._cv.bind("<MouseWheel>", self._on_wheel)
        self._cv.bind("<Button-4>",   self._on_wheel)
        self._cv.bind("<Button-5>",   self._on_wheel)

        # Detect when user manually scrolls (disables auto-follow)
        self._sb.bind("<ButtonPress-1>",   self._user_scrolled)
        self._sb.bind("<B1-Motion>",       self._user_scrolled)
        self._cv.bind("<MouseWheel>",      self._on_wheel)

    # ── Public API ────────────────────────────────────────────────────────────

    def recolour(self):
        self._hdr.configure(bg=_t("BG3"))
        self._draw_header()
        self._cv.configure(bg=_t("BG"))
        self._redraw()

    def clear(self):
        self._rows.clear()
        self._follow = True
        self._cv.yview_moveto(0.0)
        self._redraw()

    def add_row(self, r: dict):
        self._rows.append(r)

        # Update scrollregion FIRST so yview() returns correct fractions
        n        = len(self._rows)
        W        = max(self._cv.winfo_width(),  10)
        H        = max(self._cv.winfo_height(), 10)
        total_h  = n * ROW_H
        self._cv.configure(scrollregion=(0, 0, W, max(total_h, H)))

        # Auto-follow: only if we were already at or near the bottom
        if self._follow:
            self._cv.yview_moveto(1.0)

        self._redraw()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _draw_header(self):
        self._hdr.delete("all")
        x = 4
        for head, w in zip(COL_HEADS, COL_WIDTHS):
            self._hdr.create_text(x + 4, 14, text=head, anchor="w",
                                  fill=_t("MUTED"),
                                  font=("Courier New", 8, "bold"))
            x += w

    def _user_scrolled(self, event=None):
        """User grabbed the scrollbar — disable auto-follow."""
        self._follow = False

    def _on_wheel(self, event):
        delta = -1 if (event.num == 5 or event.delta < 0) else 1
        self._cv.yview_scroll(-delta, "units")
        # Re-enable auto-follow only when scrolled to the very bottom
        yv = self._cv.yview()
        self._follow = yv[1] >= 0.999
        self._redraw()

    def _redraw(self):
        c = self._cv
        c.delete("all")
        W = max(c.winfo_width(),  10)
        H = max(c.winfo_height(), 10)
        n = len(self._rows)

        if n == 0:
            c.configure(scrollregion=(0, 0, W, H))
            c.create_text(W // 2, H // 2, text="No signals yet",
                          fill=_t("MUTED"), font=FONT_LABEL)
            return

        # Set scrollregion precisely — no phantom space
        total_h = n * ROW_H
        c.configure(scrollregion=(0, 0, W, total_h))

        # Compute visible rows from current yview fractions
        # yview() returns fractions of scrollregion — multiply by total_h
        yv     = c.yview()
        top_px = int(yv[0] * total_h)
        bot_px = int(yv[1] * total_h)

        first = max(0,     top_px // ROW_H)
        last  = min(n - 1, bot_px  // ROW_H + 1)

        rows_list = list(self._rows)   # stable snapshot
        for idx in range(first, last + 1):
            r        = rows_list[idx]
            # y0 = pixel position of row top RELATIVE to canvas viewport top
            y0       = idx * ROW_H - top_px
            sig      = r.get("signal", "")
            is_trade = sig in ("BUY", "SELL")

            # Row background (alternating)
            row_bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            c.create_rectangle(0, y0, W, y0 + ROW_H, fill=row_bg, outline="")

            # 2px left edge tick for NO-TRADE rows with a kill gate
            kill_label = r.get("kill_gate", "") or ""
            if not is_trade and kill_label and kill_label != "G1·SESSION":
                c.create_rectangle(0, y0, 2, y0 + ROW_H,
                                   fill=_t("YELLOW"), outline="")

            # Signal cell
            if sig == "BUY":
                sig_col, sig_text = _t("GREEN"), "BUY"
            elif sig == "SELL":
                sig_col, sig_text = _t("RED"),   "SELL"
            else:
                sig_col, sig_text = _t("MUTED"), "NT"

            # Time cell
            t = r.get("time", "")
            if hasattr(t, "strftime"):
                t = t.strftime("%m-%d %H:%M")

            # Trail exit cell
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
                (sig_text,           sig_col),
                (fmt("entry"),       _t("TEXT")),
                (fmt("stop_loss"),   _t("RED")    if is_trade else _t("MUTED")),
                (fmt("tp1"),         _t("GREEN")  if is_trade else _t("MUTED")),
                (fmt("tp2"),         _t("GREEN")  if is_trade else _t("MUTED")),
                (fmt("tp3"),         _t("GREEN")  if is_trade else _t("MUTED")),
                (fmt("lot_size", 2), _t("ACCENT") if is_trade else _t("MUTED")),
                (trail_str,          trail_col),
                (gate_text,          gate_col),
            ]

            x = 4
            for (text, col), w in zip(cells, COL_WIDTHS):
                c.create_text(x + 4, y0 + ROW_H // 2,
                              text=str(text)[:20], anchor="w",
                              fill=col, font=FONT_SMALL)
                x += w
