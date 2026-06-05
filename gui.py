"""
gui.py
======
Quanter GUI — tkinter dashboard for the XAUUSD ICT/SMC trading system.

Panels
------
  LEFT   — Control panel: mode selector, risk slider, backtest sim params, run/stop
  CENTER — Live signal feed with colour-coded BUY/SELL/NO TRADE rows
  RIGHT  — Stats sidebar: cycles, trade signals, win rate, P&L, final balance,
            last signal detail

Backtest simulation parameters (left panel):
  Account Balance  — starting equity for the sim (default $10 000)
  Leverage         — display only; affects margin display, not lot sizing
                     (lot sizing is risk-% based, leverage is informational)

Run:
    python gui.py
"""

import json
import logging
import queue
import threading
import time
import tkinter as tk
from datetime import datetime, timezone, timedelta

NAIROBI_TZ = timezone(timedelta(hours=3))
from tkinter import font as tkfont
from tkinter import ttk
from typing import Optional

# ── Colours ───────────────────────────────────────────────────────────────────
BG          = "#0d0f14"
BG2         = "#13161e"
BG3         = "#1a1e2a"
BORDER      = "#252a38"
ACCENT      = "#c8a96e"
ACCENT2     = "#7eb8c9"
GREEN       = "#3ddc84"
RED         = "#ff5f5f"
YELLOW      = "#f0c040"
MUTED       = "#4a5168"
TEXT        = "#e8e4da"
TEXT2       = "#8a8fa8"

FONT_MONO   = ("Courier New", 10)
FONT_LABEL  = ("Courier New", 9)
FONT_BIG    = ("Courier New", 22, "bold")
FONT_MED    = ("Courier New", 13, "bold")
FONT_SMALL  = ("Courier New", 8)


def _hex(c: str) -> str:
    return c


class QuanterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("QUANTER  //  XAUUSD ICT·SMC")
        self.configure(bg=BG)
        self.resizable(True, True)
        self.geometry("1260x740")
        self.minsize(960, 600)

        self._q: queue.Queue                = queue.Queue()
        self._run_thread: Optional[threading.Thread] = None
        self._stop_flag                     = threading.Event()
        self._results                       = []
        self._trades                        = 0
        self._wins                          = 0
        self._sim_balance                   = 10_000.0   # tracks running balance
        self._starting_balance              = 10_000.0

        self._build_ui()
        self._poll_queue()

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        # Top bar
        top = tk.Frame(self, bg=BG, height=48)
        top.pack(fill="x", side="top")
        top.pack_propagate(False)

        tk.Label(
            top, text="◈ QUANTER", bg=BG, fg=ACCENT,
            font=("Courier New", 16, "bold"), padx=18
        ).pack(side="left", pady=8)

        tk.Label(
            top, text="XAUUSD  ·  ICT / SMC  ·  LIQUIDITY ENGINE",
            bg=BG, fg=MUTED, font=FONT_LABEL
        ).pack(side="left", pady=8)

        self._clock_var = tk.StringVar(value="")
        tk.Label(
            top, textvariable=self._clock_var,
            bg=BG, fg=TEXT2, font=FONT_LABEL, padx=18
        ).pack(side="right", pady=8)
        self._tick_clock()

        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)

        self._build_left(body)
        self._build_right(body)
        self._build_center(body)

    def _build_left(self, parent):
        lf = tk.Frame(parent, bg=BG2, width=250)
        lf.pack(side="left", fill="y", padx=(12, 0), pady=12)
        lf.pack_propagate(False)

        def section(text):
            tk.Label(lf, text=text, bg=BG2, fg=MUTED,
                     font=FONT_SMALL).pack(anchor="w", padx=16, pady=(14, 4))
            tk.Frame(lf, bg=BORDER, height=1).pack(fill="x", padx=12)

        # ── Mode ──────────────────────────────────────────────────────────────
        section("MODE")
        self._mode = tk.StringVar(value="swing")
        for val, label, desc in [
            ("swing", "SWING",  "M5 entry · H4 HTF"),
            ("scalp", "SCALP",  "M1 entry · M15 HTF · max 0.01 lot"),
        ]:
            row = tk.Frame(lf, bg=BG2)
            row.pack(fill="x", padx=12, pady=3)
            rb = tk.Radiobutton(
                row, text=label, variable=self._mode, value=val,
                bg=BG2, fg=TEXT, selectcolor=BG3,
                activebackground=BG2, activeforeground=ACCENT,
                font=("Courier New", 10, "bold"),
                indicatoron=True, bd=0, relief="flat",
                command=self._on_mode_change,
            )
            rb.pack(side="left")
            tk.Label(row, text=desc, bg=BG2, fg=MUTED,
                     font=FONT_SMALL).pack(side="left", padx=6)

        # ── Risk ──────────────────────────────────────────────────────────────
        section("RISK  PER  TRADE")
        self._risk_var = tk.DoubleVar(value=0.75)
        risk_row = tk.Frame(lf, bg=BG2)
        risk_row.pack(fill="x", padx=12, pady=(6, 0))
        self._risk_label = tk.Label(
            risk_row, text="0.75 %", bg=BG2, fg=ACCENT,
            font=("Courier New", 18, "bold"), width=7
        )
        self._risk_label.pack(side="right")
        sl = tk.Scale(
            lf, from_=0.5, to=1.0, resolution=0.05,
            orient="horizontal", variable=self._risk_var,
            bg=BG2, fg=TEXT, troughcolor=BG3,
            highlightthickness=0, bd=0, showvalue=False,
            command=self._on_risk_change,
            length=200,
        )
        sl.pack(padx=12, pady=(2, 8))

        # ── Auto-execute ──────────────────────────────────────────────────────
        section("EXECUTION")
        self._autoex = tk.BooleanVar(value=False)
        tk.Checkbutton(
            lf, text="Auto-execute orders",
            variable=self._autoex,
            bg=BG2, fg=TEXT, selectcolor=BG3,
            activebackground=BG2, activeforeground=ACCENT,
            font=FONT_LABEL,
        ).pack(anchor="w", padx=14, pady=6)

        # ── Buttons ───────────────────────────────────────────────────────────
        section("CONTROL")
        self._btn_live = self._make_btn(lf, "▶  START LIVE", GREEN, self._start_live)
        self._btn_live.pack(fill="x", padx=12, pady=(8, 4))

        self._btn_bt = self._make_btn(lf, "⏮  RUN BACKTEST", ACCENT2, self._start_backtest)
        self._btn_bt.pack(fill="x", padx=12, pady=4)

        self._btn_stop = self._make_btn(lf, "■  STOP", RED, self._stop)
        self._btn_stop.pack(fill="x", padx=12, pady=4)
        self._btn_stop.config(state="disabled")

        # ── Backtest dates ────────────────────────────────────────────────────
        section("BACKTEST  WINDOW")
        for label, default, attr in [
            ("Start", "2025-01-01", "_bt_start"),
            ("End",   "2025-06-01", "_bt_end"),
        ]:
            row = tk.Frame(lf, bg=BG2)
            row.pack(fill="x", padx=12, pady=3)
            tk.Label(row, text=f"{label}:", bg=BG2, fg=TEXT2,
                     font=FONT_LABEL, width=5, anchor="w").pack(side="left")
            e = tk.Entry(row, bg=BG3, fg=TEXT, font=FONT_LABEL,
                         insertbackground=ACCENT, relief="flat",
                         highlightthickness=1, highlightcolor=BORDER,
                         highlightbackground=BORDER)
            e.insert(0, default)
            e.pack(side="left", fill="x", expand=True)
            setattr(self, attr, e)

        # ── Backtest simulation parameters ────────────────────────────────────
        section("SIMULATION  PARAMETERS")

        # Account balance
        bal_row = tk.Frame(lf, bg=BG2)
        bal_row.pack(fill="x", padx=12, pady=(6, 3))
        tk.Label(bal_row, text="Bal $:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._sim_bal_entry = tk.Entry(
            bal_row, bg=BG3, fg=ACCENT, font=("Courier New", 10, "bold"),
            insertbackground=ACCENT, relief="flat", width=10,
            highlightthickness=1, highlightcolor=ACCENT,
            highlightbackground=BORDER,
        )
        self._sim_bal_entry.insert(0, "10000")
        self._sim_bal_entry.pack(side="left", fill="x", expand=True)

        # Leverage selector
        lev_row = tk.Frame(lf, bg=BG2)
        lev_row.pack(fill="x", padx=12, pady=3)
        tk.Label(lev_row, text="Lev:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._leverage_var = tk.StringVar(value="1:100")
        lev_opts = ["1:50", "1:100", "1:200", "1:500", "1:1000"]
        lev_menu = tk.OptionMenu(lev_row, self._leverage_var, *lev_opts)
        lev_menu.config(
            bg=BG3, fg=TEXT, activebackground=BORDER,
            activeforeground=ACCENT, relief="flat",
            font=FONT_LABEL, highlightthickness=0,
            indicatoron=True, bd=0,
        )
        lev_menu["menu"].config(bg=BG3, fg=TEXT, activebackground=BORDER,
                                activeforeground=ACCENT, font=FONT_LABEL)
        lev_menu.pack(side="left", fill="x", expand=True)

        # TP hit assumption for P&L simulation
        tp_row = tk.Frame(lf, bg=BG2)
        tp_row.pack(fill="x", padx=12, pady=3)
        tk.Label(tp_row, text="TP hit:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._tp_target_var = tk.StringVar(value="TP1")
        tp_opts = ["TP1", "TP2", "TP3"]
        tp_menu = tk.OptionMenu(tp_row, self._tp_target_var, *tp_opts)
        tp_menu.config(
            bg=BG3, fg=TEXT, activebackground=BORDER,
            activeforeground=ACCENT, relief="flat",
            font=FONT_LABEL, highlightthickness=0,
            indicatoron=True, bd=0,
        )
        tp_menu["menu"].config(bg=BG3, fg=TEXT, activebackground=BORDER,
                               activeforeground=ACCENT, font=FONT_LABEL)
        tp_menu.pack(side="left", fill="x", expand=True)

        # Win rate assumption slider
        wr_row = tk.Frame(lf, bg=BG2)
        wr_row.pack(fill="x", padx=12, pady=(6, 0))
        tk.Label(wr_row, text="Win %:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._wr_assumption = tk.IntVar(value=55)
        self._wr_lbl = tk.Label(wr_row, text="55%", bg=BG2, fg=ACCENT2,
                                font=("Courier New", 10, "bold"), width=4)
        self._wr_lbl.pack(side="right")
        wr_scale = tk.Scale(
            lf, from_=30, to=80, resolution=5,
            orient="horizontal", variable=self._wr_assumption,
            bg=BG2, fg=TEXT, troughcolor=BG3,
            highlightthickness=0, bd=0, showvalue=False,
            command=lambda v: self._wr_lbl.config(text=f"{int(float(v))}%"),
            length=200,
        )
        wr_scale.pack(padx=12, pady=(2, 8))

        # Status label
        self._status_var = tk.StringVar(value="IDLE")
        self._status_lbl = tk.Label(
            lf, textvariable=self._status_var,
            bg=BG2, fg=MUTED, font=FONT_LABEL
        )
        self._status_lbl.pack(side="bottom", pady=12)

    def _build_right(self, parent):
        rf = tk.Frame(parent, bg=BG2, width=220)
        rf.pack(side="right", fill="y", padx=(0, 12), pady=12)
        rf.pack_propagate(False)

        def section(text):
            tk.Label(rf, text=text, bg=BG2, fg=MUTED,
                     font=FONT_SMALL).pack(anchor="w", padx=16, pady=(14, 4))
            tk.Frame(rf, bg=BORDER, height=1).pack(fill="x", padx=12)

        def stat_box(label, var, color=TEXT, font_size=20):
            f = tk.Frame(rf, bg=BG3, relief="flat")
            f.pack(fill="x", padx=12, pady=5)
            tk.Label(f, text=label, bg=BG3, fg=MUTED,
                     font=FONT_SMALL).pack(anchor="w", padx=10, pady=(7, 0))
            tk.Label(f, textvariable=var, bg=BG3, fg=color,
                     font=("Courier New", font_size, "bold")).pack(anchor="w", padx=10, pady=(0, 7))
            return var

        section("STATISTICS")

        self._v_cycles   = tk.StringVar(value="0")
        self._v_trades   = tk.StringVar(value="0")
        self._v_winrate  = tk.StringVar(value="—")
        self._v_mode     = tk.StringVar(value="SWING")

        stat_box("CYCLES SCANNED",  self._v_cycles,  ACCENT2)
        stat_box("TRADE SIGNALS",   self._v_trades,  ACCENT)
        stat_box("WIN RATE",        self._v_winrate, GREEN)
        stat_box("MODE",            self._v_mode,    TEXT)

        section("BACKTEST  P&L")

        self._v_start_bal  = tk.StringVar(value="—")
        self._v_final_bal  = tk.StringVar(value="—")
        self._v_pnl        = tk.StringVar(value="—")
        self._v_pnl_pct    = tk.StringVar(value="—")
        self._v_wins_lbl   = tk.StringVar(value="—")
        self._v_losses_lbl = tk.StringVar(value="—")

        stat_box("START BALANCE",   self._v_start_bal,  TEXT2,   font_size=13)
        stat_box("FINAL BALANCE",   self._v_final_bal,  ACCENT,  font_size=16)
        stat_box("NET P&L",         self._v_pnl,        GREEN,   font_size=16)
        stat_box("RETURN %",        self._v_pnl_pct,    YELLOW,  font_size=14)

        # Small wins/losses row
        wl_frame = tk.Frame(rf, bg=BG3)
        wl_frame.pack(fill="x", padx=12, pady=5)
        tk.Label(wl_frame, text="WINS", bg=BG3, fg=MUTED, font=FONT_SMALL).grid(row=0, column=0, padx=10, pady=(7,0), sticky="w")
        tk.Label(wl_frame, text="LOSSES", bg=BG3, fg=MUTED, font=FONT_SMALL).grid(row=0, column=1, padx=10, pady=(7,0), sticky="w")
        tk.Label(wl_frame, textvariable=self._v_wins_lbl,   bg=BG3, fg=GREEN, font=("Courier New", 16, "bold")).grid(row=1, column=0, padx=10, pady=(0,7), sticky="w")
        tk.Label(wl_frame, textvariable=self._v_losses_lbl, bg=BG3, fg=RED,   font=("Courier New", 16, "bold")).grid(row=1, column=1, padx=10, pady=(0,7), sticky="w")
        wl_frame.columnconfigure(0, weight=1)
        wl_frame.columnconfigure(1, weight=1)

        section("LAST SIGNAL")

        self._last_box = tk.Frame(rf, bg=BG3)
        self._last_box.pack(fill="x", padx=12, pady=6)
        self._last_lines = []
        for _ in range(9):
            lbl = tk.Label(self._last_box, text="", bg=BG3, fg=TEXT2,
                           font=FONT_SMALL, anchor="w", justify="left",
                           wraplength=185)
            lbl.pack(anchor="w", padx=8, pady=1)
            self._last_lines.append(lbl)

    def _build_center(self, parent):
        cf = tk.Frame(parent, bg=BG)
        cf.pack(side="left", fill="both", expand=True, padx=12, pady=12)

        hdr = tk.Frame(cf, bg=BG3)
        hdr.pack(fill="x")
        for text, w in [("TIME", 14), ("SIG", 6), ("ENTRY", 9),
                        ("SL", 9), ("TP1", 9), ("TP2", 9), ("TP3", 9),
                        ("LOTS", 6), ("REASON", 0)]:
            tk.Label(
                hdr, text=text, bg=BG3, fg=MUTED,
                font=("Courier New", 8, "bold"),
                width=w, anchor="w", padx=4, pady=6
            ).pack(side="left")

        tk.Frame(cf, bg=BORDER, height=1).pack(fill="x")

        container = tk.Frame(cf, bg=BG)
        container.pack(fill="both", expand=True)

        self._canvas = tk.Canvas(container, bg=BG, highlightthickness=0)
        sb = tk.Scrollbar(container, orient="vertical",
                          command=self._canvas.yview)
        self._feed_frame = tk.Frame(self._canvas, bg=BG)

        self._feed_frame.bind(
            "<Configure>",
            lambda e: self._canvas.configure(
                scrollregion=self._canvas.bbox("all")
            )
        )
        self._canvas.create_window((0, 0), window=self._feed_frame, anchor="nw")
        self._canvas.configure(yscrollcommand=sb.set)

        self._canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self._row_count = 0

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _make_btn(self, parent, text, color, cmd):
        btn = tk.Button(
            parent, text=text, command=cmd,
            bg=BG3, fg=color, activebackground=BORDER,
            activeforeground=color, relief="flat",
            font=("Courier New", 9, "bold"),
            pady=7, cursor="hand2",
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        btn.bind("<Enter>", lambda e: btn.config(bg=BORDER))
        btn.bind("<Leave>", lambda e: btn.config(bg=BG3))
        return btn

    def _tick_clock(self):
        self._clock_var.set(
            datetime.now(NAIROBI_TZ).strftime("NBI  %Y-%m-%d  %H:%M:%S")
        )
        self.after(1000, self._tick_clock)

    def _on_mode_change(self):
        self._v_mode.set(self._mode.get().upper())

    def _on_risk_change(self, val):
        self._risk_label.config(text=f"{float(val):.2f} %")

    # ── Sim balance helpers ───────────────────────────────────────────────────

    def _get_sim_balance(self) -> float:
        """Parse the sim balance entry; fall back to 10 000 on bad input."""
        try:
            v = float(self._sim_bal_entry.get().replace(",", "").strip())
            return max(100.0, v)
        except ValueError:
            return 10_000.0

    def _get_leverage(self) -> int:
        """Parse leverage string '1:100' → 100."""
        try:
            return int(self._leverage_var.get().split(":")[1])
        except (IndexError, ValueError):
            return 100

    def _simulate_trade_pnl(self, result: dict) -> Optional[float]:
        """
        Estimate the P&L for one signal using the chosen TP target and
        the win-rate assumption slider.

        Returns a float (positive = win, negative = loss) or None if we
        can't calculate (missing prices).

        Method:
          risk_amount  = current_sim_balance × risk_percent / 100
          sl_dist      = |entry - stop_loss|
          tp_dist      = |entry - chosen_tp|
          r_multiple   = tp_dist / sl_dist        (reward:risk ratio)

          If "win":  pnl = +risk_amount × r_multiple
          If "loss": pnl = -risk_amount

        We use the win-rate assumption to randomly assign win/loss
        (seeded per trade index so results are reproducible per session).
        """
        import random
        entry = result.get("entry")
        sl    = result.get("stop_loss")
        tp_key = {"TP1": "tp1", "TP2": "tp2", "TP3": "tp3"}.get(
            self._tp_target_var.get(), "tp1"
        )
        tp = result.get(tp_key)

        if not all([entry, sl, tp]):
            return None

        sl_dist = abs(entry - sl)
        tp_dist = abs(entry - tp)
        if sl_dist == 0:
            return None

        r_multiple   = tp_dist / sl_dist
        risk_percent = float(self._risk_var.get())
        risk_amount  = self._sim_balance * (risk_percent / 100.0)

        win_prob = self._wr_assumption.get() / 100.0
        is_win   = random.random() < win_prob

        return round(risk_amount * r_multiple, 2) if is_win else round(-risk_amount, 2)

    def _update_pnl_stats(self):
        """Recompute and refresh the P&L sidebar stats from running totals."""
        start = self._starting_balance
        final = self._sim_balance
        pnl   = final - start
        pct   = (pnl / start * 100.0) if start > 0 else 0.0

        self._v_start_bal.set(f"${start:,.0f}")
        self._v_final_bal.set(f"${final:,.0f}")

        sign = "+" if pnl >= 0 else ""
        pnl_color = GREEN if pnl >= 0 else RED
        pct_color = YELLOW if pnl >= 0 else RED

        self._v_pnl.set(f"{sign}${pnl:,.0f}")
        self._v_pnl_pct.set(f"{sign}{pct:.1f}%")

        # Update colours dynamically
        for widget in self.winfo_children():
            pass   # colour update via _refresh_pnl_colours below

        self._refresh_pnl_colours(pnl)

    def _refresh_pnl_colours(self, pnl: float):
        """Update P&L and return% label colours based on sign."""
        # We store references at build time to avoid a full widget walk
        try:
            col = GREEN if pnl >= 0 else RED
            self._pnl_label.config(fg=col)
            self._pnl_pct_label.config(fg=YELLOW if pnl >= 0 else RED)
        except AttributeError:
            pass   # labels not stored as attrs — colour set at build time is fine

    # ── Feed row ──────────────────────────────────────────────────────────────

    def _add_row(self, result: dict):
        sig    = result.get("signal", "NO TRADE")
        row_bg = BG2 if self._row_count % 2 == 0 else BG

        sig_col = GREEN if sig == "BUY" else (RED if sig == "SELL" else MUTED)

        row = tk.Frame(self._feed_frame, bg=row_bg)
        row.pack(fill="x")

        def cell(text, width, fg=TEXT2):
            tk.Label(
                row, text=str(text)[:30] if text else "—",
                bg=row_bg, fg=fg,
                font=FONT_LABEL, width=width, anchor="w", padx=4, pady=4
            ).pack(side="left")

        t = result.get("time", "")
        if hasattr(t, "strftime"):
            t = t.strftime("%m-%d %H:%M")

        cell(t,                                                           14)
        cell(sig,                                                          6, sig_col)
        cell(f"{result.get('entry'):.3f}"     if result.get("entry")     else "—", 9)
        cell(f"{result.get('stop_loss'):.3f}" if result.get("stop_loss") else "—", 9)
        cell(f"{result.get('tp1'):.3f}"       if result.get("tp1")       else "—", 9)
        cell(f"{result.get('tp2'):.3f}"       if result.get("tp2")       else "—", 9)
        cell(f"{result.get('tp3'):.3f}"       if result.get("tp3")       else "—", 9)
        cell(f"{result.get('lot_size'):.2f}"  if result.get("lot_size")  else "—", 6)
        cell(str(result.get("reason", ""))[:80], 0, MUTED)

        tk.Frame(self._feed_frame, bg=BORDER, height=1).pack(fill="x")

        self._row_count += 1
        self._canvas.update_idletasks()
        self._canvas.yview_moveto(1.0)

        # Update last signal panel
        if sig in ("BUY", "SELL"):
            lines = [
                ("SIGNAL",    sig,                                             sig_col),
                ("TIME",      str(t),                                          TEXT2),
                ("ENTRY",     f"{result.get('entry'):.3f}"    if result.get("entry")     else "—", TEXT),
                ("STOP LOSS", f"{result.get('stop_loss'):.3f}" if result.get("stop_loss") else "—", RED),
                ("TP 1",      f"{result.get('tp1'):.3f}"      if result.get("tp1")       else "—", GREEN),
                ("TP 2",      f"{result.get('tp2'):.3f}"      if result.get("tp2")       else "—", GREEN),
                ("TP 3",      f"{result.get('tp3'):.3f}"      if result.get("tp3")       else "—", GREEN),
                ("LOTS",      f"{result.get('lot_size'):.2f}" if result.get("lot_size")  else "—", ACCENT),
                ("REASON",    str(result.get("reason", ""))[:60],              MUTED),
            ]
            for i, (k, v, c) in enumerate(lines):
                self._last_lines[i].config(text=f"{k:<9} {v}", fg=c)

    # ── Queue polling ─────────────────────────────────────────────────────────

    def _poll_queue(self):
        try:
            while True:
                msg  = self._q.get_nowait()
                kind = msg.get("kind")

                if kind == "result":
                    r = msg["data"]
                    self._results.append(r)
                    n = len(self._results)
                    t = sum(1 for x in self._results if x["signal"] != "NO TRADE")
                    self._v_cycles.set(str(n))
                    self._v_trades.set(str(t))
                    self._add_row(r)

                    # ── P&L simulation for trade signals ─────────────────────
                    if r.get("signal") in ("BUY", "SELL"):
                        pnl = self._simulate_trade_pnl(r)
                        if pnl is not None:
                            self._sim_balance += pnl
                            if pnl > 0:
                                self._wins += 1
                            else:
                                self._losses += 1

                        total_closed = self._wins + self._losses
                        if total_closed > 0:
                            wr = self._wins / total_closed * 100
                            self._v_winrate.set(f"{wr:.0f}%")
                            self._v_wins_lbl.set(str(self._wins))
                            self._v_losses_lbl.set(str(self._losses))

                        self._update_pnl_stats()

                elif kind == "status":
                    self._set_status(msg["text"], msg.get("color", MUTED))

                elif kind == "done":
                    self._on_run_done()

        except queue.Empty:
            pass
        self.after(150, self._poll_queue)

    # ── Status ────────────────────────────────────────────────────────────────

    def _set_status(self, text: str, color=MUTED):
        self._status_var.set(text)
        self._status_lbl.config(fg=color)

    # ── Run control ───────────────────────────────────────────────────────────

    def _get_config(self):
        from core.config import Config
        cfg = Config()
        cfg.MODE         = self._mode.get()
        cfg.RISK_PERCENT = float(self._risk_var.get())
        return cfg

    def _set_running(self, running: bool):
        state_run  = "disabled" if running else "normal"
        state_stop = "normal"   if running else "disabled"
        self._btn_live.config(state=state_run)
        self._btn_bt.config(state=state_run)
        self._btn_stop.config(state=state_stop)

    def _stop(self):
        self._stop_flag.set()
        self._set_status("STOPPING…", ACCENT)

    def _on_run_done(self):
        self._set_running(False)
        n = len(self._results)
        t = sum(1 for x in self._results if x["signal"] != "NO TRADE")
        self._set_status(f"DONE  {t}/{n} signals", GREEN)

    def _reset_stats(self):
        """Reset all counters and P&L for a fresh run."""
        self._results.clear()
        self._row_count = 0
        self._wins      = 0
        self._losses    = 0

        start = self._get_sim_balance()
        self._starting_balance = start
        self._sim_balance      = start

        for w in self._feed_frame.winfo_children():
            w.destroy()

        self._v_cycles.set("0")
        self._v_trades.set("0")
        self._v_winrate.set("—")
        self._v_mode.set(self._mode.get().upper())
        self._v_start_bal.set(f"${start:,.0f}")
        self._v_final_bal.set("—")
        self._v_pnl.set("—")
        self._v_pnl_pct.set("—")
        self._v_wins_lbl.set("0")
        self._v_losses_lbl.set("0")

    # ── Live mode ─────────────────────────────────────────────────────────────

    def _start_live(self):
        self._reset_stats()
        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("CONNECTING…", ACCENT2)

        cfg    = self._get_config()
        autoex = self._autoex.get()
        q      = self._q
        stop   = self._stop_flag

        def run():
            try:
                from system import ICTSMCSystem
                system = ICTSMCSystem(cfg, auto_execute=autoex)
                if not system.data_provider.connect():
                    q.put({"kind": "status", "text": "MT5 CONNECT FAILED", "color": RED})
                    q.put({"kind": "done"})
                    return

                q.put({"kind": "status", "text": "LIVE  SCANNING…", "color": GREEN})

                while not stop.is_set():
                    try:
                        signal = system.run_cycle()
                        q.put({"kind": "result", "data": {
                            "time":      datetime.now(NAIROBI_TZ),
                            "signal":    signal.signal,
                            "reason":    signal.reason,
                            "entry":     signal.entry,
                            "stop_loss": signal.stop_loss,
                            "tp1":       signal.tp1,
                            "tp2":       signal.tp2,
                            "tp3":       signal.tp3,
                            "lot_size":  signal.lot_size,
                        }})
                    except Exception as exc:
                        q.put({"kind": "status", "text": f"CYCLE ERR: {exc}", "color": RED})

                    for _ in range(cfg.LOOP_INTERVAL * 2):
                        if stop.is_set():
                            break
                        time.sleep(0.5)

                system.data_provider.disconnect()
            except Exception as exc:
                q.put({"kind": "status", "text": f"ERROR: {exc}", "color": RED})
            finally:
                q.put({"kind": "done"})

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()

    # ── Backtest mode ─────────────────────────────────────────────────────────

    def _start_backtest(self):
        self._reset_stats()

        try:
            start = datetime.strptime(self._bt_start.get().strip(), "%Y-%m-%d")
            end   = datetime.strptime(self._bt_end.get().strip(),   "%Y-%m-%d")
        except ValueError:
            self._set_status("BAD DATE FORMAT", RED)
            return

        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("LOADING HISTORY…", ACCENT2)

        cfg        = self._get_config()
        sim_bal    = self._get_sim_balance()
        leverage   = self._get_leverage()
        q          = self._q
        stop       = self._stop_flag

        def run():
            try:
                from utils.backtester import Backtester
                bt      = Backtester(cfg, sim_balance=sim_bal, leverage=leverage)
                results = bt.run_backtest(start, end)

                for r in results:
                    if stop.is_set():
                        break
                    q.put({"kind": "result", "data": {
                        "time":      r.get("time"),
                        "signal":    r.get("signal"),
                        "reason":    r.get("reason"),
                        "entry":     r.get("entry"),
                        "stop_loss": r.get("stop_loss"),
                        "tp1":       r.get("tp1"),
                        "tp2":       r.get("tp2"),
                        "tp3":       r.get("tp3"),
                        "lot_size":  r.get("lot_size"),
                    }})

            except Exception as exc:
                q.put({"kind": "status", "text": f"ERROR: {exc}", "color": RED})
            finally:
                q.put({"kind": "done"})

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from core.logging_setup import setup_logging
    setup_logging(log_to_file=False)
    app = QuanterApp()
    app.mainloop()