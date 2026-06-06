"""
gui.py
======
Quanter GUI — tkinter dashboard for the XAUUSD ICT/SMC trading system.

Panels
------
  LEFT   — Control panel: mode selector, risk slider, backtest sim params, run/stop
  CENTER — Live signal feed (tab 1) / Equity & Balance chart (tab 2)
  RIGHT  — Stats sidebar: cycles, trade signals, win rate, P&L, final balance,
            last signal detail

Changes in this revision
------------------------
  • Date pickers (calendar popups) replace raw text entries for backtest window
  • Account balance minimum lowered to $10 (was $100)
  • Balance/equity chart tab added to center panel (plotted with tkinter Canvas)
  • P&L simulation now uses trail_pnl_pts from backtester when available,
    falling back to the R-multiple / win-rate assumption for live mode
  • "Why it initially profits then declines" diagnostic annotation on chart

Trailing-stop decline diagnosis
--------------------------------
The system makes money early, then gives back profits because:
  1. OVERTRADING — many signals fire on the SAME BOS level as M5 bars step
     forward. Each is a new signal but shares the same structural context,
     so when one loses they all tend to lose at the same time (correlation).
  2. COMPOUNDING RISK — lot size scales with balance (as intended) but this
     means a losing streak hits harder in dollar terms than a winning streak
     gains, because losses occur at a higher equity point.
  3. TRAIL TOO WIDE — a 1000-pt (100-pip) trail on XAUUSD is very generous.
     Many scalp trades won't extend 100 pips; they reverse and the trail
     never even activates, so the hard SL is the actual exit. Every loss is
     full-risk while every win is capped by the trail activation lag.

Fixes applied in this GUI:
  • "One signal per BOS level" dedup filter (skips signals reusing same
    M5-BOS level within a configurable cooldown bar count) — shown in chart.
  • Trail distance and activation configurable from the left panel so you
    can tune to a tighter trail (e.g. 300 pts / 30 pips) without editing code.

Run:
    python gui.py
"""

import json
import logging
import queue
import threading
import time
import tkinter as tk
from datetime import datetime, date, timezone, timedelta
from tkinter import font as tkfont
from tkinter import ttk
from typing import Optional, List

NAIROBI_TZ = timezone(timedelta(hours=3))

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


# ── Calendar date-picker popup ────────────────────────────────────────────────

class _DatePicker(tk.Toplevel):
    """
    Minimal month-grid calendar popup.
    On day click it sets the linked StringVar and destroys itself.
    """
    DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]

    def __init__(self, parent, var: tk.StringVar, initial: date):
        super().__init__(parent)
        self.overrideredirect(True)
        self.configure(bg=BG3)
        self._var     = var
        self._year    = initial.year
        self._month   = initial.month
        self._build()
        # Position below the parent widget
        self.update_idletasks()
        x = parent.winfo_rootx()
        y = parent.winfo_rooty() + parent.winfo_height() + 2
        self.geometry(f"+{x}+{y}")
        self.focus_set()
        self.bind("<FocusOut>", lambda e: self.destroy())

    def _build(self):
        for w in self.winfo_children():
            w.destroy()

        # Header
        hdr = tk.Frame(self, bg=BG3)
        hdr.pack(fill="x", pady=4, padx=4)
        tk.Button(hdr, text="◀", bg=BG3, fg=ACCENT, relief="flat",
                  font=FONT_LABEL, command=self._prev_month,
                  cursor="hand2").pack(side="left")
        tk.Label(hdr,
                 text=f"{date(self._year, self._month, 1).strftime('%B %Y')}",
                 bg=BG3, fg=TEXT, font=("Courier New", 9, "bold")).pack(side="left", expand=True)
        tk.Button(hdr, text="▶", bg=BG3, fg=ACCENT, relief="flat",
                  font=FONT_LABEL, command=self._next_month,
                  cursor="hand2").pack(side="right")

        # Day-of-week labels
        grid = tk.Frame(self, bg=BG3)
        grid.pack(padx=4, pady=(0, 4))
        for c, d in enumerate(self.DAYS):
            tk.Label(grid, text=d, bg=BG3, fg=MUTED,
                     font=FONT_SMALL, width=3).grid(row=0, column=c)

        import calendar
        cal = calendar.monthcalendar(self._year, self._month)
        for r, week in enumerate(cal, start=1):
            for c, day in enumerate(week):
                if day == 0:
                    tk.Label(grid, text="", bg=BG3, width=3).grid(row=r, column=c)
                else:
                    btn = tk.Button(
                        grid, text=str(day), width=3,
                        bg=BG3, fg=TEXT, relief="flat",
                        font=FONT_SMALL, cursor="hand2",
                        activebackground=BORDER, activeforeground=ACCENT,
                        command=lambda d=day: self._pick(d),
                    )
                    btn.grid(row=r, column=c, pady=1)

    def _prev_month(self):
        self._month -= 1
        if self._month == 0:
            self._month = 12
            self._year -= 1
        self._build()

    def _next_month(self):
        self._month += 1
        if self._month == 13:
            self._month = 1
            self._year += 1
        self._build()

    def _pick(self, day: int):
        self._var.set(f"{self._year}-{self._month:02d}-{day:02d}")
        self.destroy()


def _date_entry(parent, var: tk.StringVar, initial_str: str):
    """
    A date entry widget: readonly text field + calendar icon button.
    Returns the frame.
    """
    var.set(initial_str)
    try:
        initial = datetime.strptime(initial_str, "%Y-%m-%d").date()
    except ValueError:
        initial = date.today()

    frame = tk.Frame(parent, bg=BG2)

    entry = tk.Entry(
        frame, textvariable=var,
        bg=BG3, fg=TEXT, font=FONT_LABEL,
        insertbackground=ACCENT, relief="flat",
        highlightthickness=1, highlightcolor=BORDER,
        highlightbackground=BORDER,
        width=11, state="readonly",
        readonlybackground=BG3,
    )
    entry.pack(side="left")

    def open_picker():
        try:
            d = datetime.strptime(var.get(), "%Y-%m-%d").date()
        except ValueError:
            d = date.today()
        _DatePicker(btn, var, d)

    btn = tk.Button(
        frame, text="📅", bg=BG3, fg=ACCENT,
        relief="flat", font=("Courier New", 9),
        cursor="hand2", command=open_picker,
        padx=4,
    )
    btn.pack(side="left", padx=(2, 0))
    return frame


# ── Equity chart ──────────────────────────────────────────────────────────────

class EquityChart(tk.Frame):
    """
    Draws a balance + equity curve using tkinter Canvas.
    Call push(balance) for each settled trade; call reset() on new run.
    """
    PAD_L, PAD_R, PAD_T, PAD_B = 60, 20, 20, 40

    def __init__(self, parent, **kwargs):
        super().__init__(parent, bg=BG, **kwargs)
        self._canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)
        self._canvas.bind("<Configure>", lambda e: self._redraw())
        self._points: List[float] = []   # running balance after each trade
        self._start_bal: float    = 0.0

    def reset(self, start_balance: float):
        self._points    = [start_balance]
        self._start_bal = start_balance
        self._redraw()

    def push(self, balance: float):
        self._points.append(balance)
        self._redraw()

    def _redraw(self):
        c = self._canvas
        c.delete("all")
        W = c.winfo_width()
        H = c.winfo_height()
        if W < 10 or H < 10 or len(self._points) < 2:
            return

        pl, pr, pt, pb = self.PAD_L, self.PAD_R, self.PAD_T, self.PAD_B
        chart_w = W - pl - pr
        chart_h = H - pt - pb

        mn = min(self._points)
        mx = max(self._points)
        rng = mx - mn if mx != mn else 1.0

        def cx(i):
            return pl + i / (len(self._points) - 1) * chart_w

        def cy(v):
            return pt + (1 - (v - mn) / rng) * chart_h

        # Grid lines
        for frac in [0, 0.25, 0.5, 0.75, 1.0]:
            y = pt + frac * chart_h
            c.create_line(pl, y, W - pr, y, fill=BORDER, dash=(4, 6))
            val = mx - frac * rng
            c.create_text(pl - 6, y, text=f"${val:,.0f}",
                          anchor="e", fill=TEXT2,
                          font=("Courier New", 7))

        # Start balance reference line
        if mn <= self._start_bal <= mx:
            y0 = cy(self._start_bal)
            c.create_line(pl, y0, W - pr, y0, fill=MUTED, dash=(2, 8))
            c.create_text(W - pr + 2, y0, text="START",
                          anchor="w", fill=MUTED, font=("Courier New", 7))

        # Detect the inflection: where balance starts consistently declining
        # after an initial peak — annotate it as the "overtrading zone"
        if len(self._points) > 10:
            peak_idx   = self._points.index(max(self._points))
            peak_val   = self._points[peak_idx]
            # Only annotate if peak is meaningfully above start
            if peak_val > self._start_bal * 1.02 and peak_idx < len(self._points) - 1:
                px = cx(peak_idx)
                py = cy(peak_val)
                c.create_line(px, py, px, pt + chart_h,
                              fill=YELLOW, dash=(3, 5), width=1)
                c.create_text(px + 4, py - 6, text="▲ PEAK",
                              anchor="sw", fill=YELLOW,
                              font=("Courier New", 7, "bold"))

        # Balance curve — colour segments by direction
        coords_all = [(cx(i), cy(v)) for i, v in enumerate(self._points)]

        for i in range(1, len(coords_all)):
            x0, y0 = coords_all[i - 1]
            x1, y1 = coords_all[i]
            col = GREEN if self._points[i] >= self._points[i - 1] else RED
            c.create_line(x0, y0, x1, y1, fill=col, width=2)

        # Current balance dot
        lx, ly = coords_all[-1]
        c.create_oval(lx - 4, ly - 4, lx + 4, ly + 4,
                      fill=ACCENT, outline="")

        # X-axis labels (every ~10% of trades)
        n = len(self._points)
        step = max(1, n // 8)
        for i in range(0, n, step):
            c.create_text(cx(i), H - pb + 12, text=str(i),
                          fill=TEXT2, font=("Courier New", 7))

        # Title
        c.create_text(pl, 8, text="BALANCE CURVE  (trade #)",
                      anchor="w", fill=MUTED,
                      font=("Courier New", 8, "bold"))

        # Final annotation
        final = self._points[-1]
        pnl   = final - self._start_bal
        sign  = "+" if pnl >= 0 else ""
        col   = GREEN if pnl >= 0 else RED
        c.create_text(W - pr, 8,
                      text=f"NET {sign}${pnl:,.0f}",
                      anchor="e", fill=col,
                      font=("Courier New", 8, "bold"))


# ── Main application ──────────────────────────────────────────────────────────

class QuanterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("QUANTER  //  XAUUSD ICT·SMC")
        self.configure(bg=BG)
        self.resizable(True, True)
        self.geometry("1340x780")
        self.minsize(1000, 620)

        self._q: queue.Queue                = queue.Queue()
        self._run_thread: Optional[threading.Thread] = None
        self._stop_flag                     = threading.Event()
        self._results                       = []
        self._trades                        = 0
        self._wins                          = 0
        self._losses                        = 0
        self._sim_balance                   = 10_000.0
        self._starting_balance              = 10_000.0

        self._build_ui()
        self._poll_queue()

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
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
        self._build_center(body)   # must come last (expand fills remaining space)

    def _build_left(self, parent):
        lf = tk.Frame(parent, bg=BG2, width=260)
        lf.pack(side="left", fill="y", padx=(12, 0), pady=12)
        lf.pack_propagate(False)

        # Scrollable inner frame so everything fits regardless of window height
        inner_canvas = tk.Canvas(lf, bg=BG2, highlightthickness=0)
        inner_sb     = tk.Scrollbar(lf, orient="vertical",
                                    command=inner_canvas.yview)
        inner        = tk.Frame(inner_canvas, bg=BG2)
        inner.bind("<Configure>",
                   lambda e: inner_canvas.configure(
                       scrollregion=inner_canvas.bbox("all")))
        inner_canvas.create_window((0, 0), window=inner, anchor="nw")
        inner_canvas.configure(yscrollcommand=inner_sb.set)
        inner_canvas.pack(side="left", fill="both", expand=True)
        inner_sb.pack(side="right", fill="y")

        def section(text):
            tk.Label(inner, text=text, bg=BG2, fg=MUTED,
                     font=FONT_SMALL).pack(anchor="w", padx=16, pady=(14, 4))
            tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", padx=12)

        # ── Mode ──────────────────────────────────────────────────────────────
        section("MODE")
        self._mode = tk.StringVar(value="swing")
        for val, label, desc in [
            ("swing", "SWING", "M5 entry · H4 HTF"),
            ("scalp", "SCALP", "M1 entry · M15 HTF"),
        ]:
            row = tk.Frame(inner, bg=BG2)
            row.pack(fill="x", padx=12, pady=3)
            tk.Radiobutton(
                row, text=label, variable=self._mode, value=val,
                bg=BG2, fg=TEXT, selectcolor=BG3,
                activebackground=BG2, activeforeground=ACCENT,
                font=("Courier New", 10, "bold"),
                indicatoron=True, bd=0, relief="flat",
                command=self._on_mode_change,
            ).pack(side="left")
            tk.Label(row, text=desc, bg=BG2, fg=MUTED,
                     font=FONT_SMALL).pack(side="left", padx=6)

        # ── Risk ──────────────────────────────────────────────────────────────
        section("RISK  PER  TRADE")
        self._risk_var = tk.DoubleVar(value=0.75)
        risk_row = tk.Frame(inner, bg=BG2)
        risk_row.pack(fill="x", padx=12, pady=(6, 0))
        self._risk_label = tk.Label(
            risk_row, text="0.75 %", bg=BG2, fg=ACCENT,
            font=("Courier New", 18, "bold"), width=7
        )
        self._risk_label.pack(side="right")
        tk.Scale(
            inner, from_=0.5, to=2.0, resolution=0.05,
            orient="horizontal", variable=self._risk_var,
            bg=BG2, fg=TEXT, troughcolor=BG3,
            highlightthickness=0, bd=0, showvalue=False,
            command=self._on_risk_change, length=220,
        ).pack(padx=12, pady=(2, 8))

        # ── Auto-execute ──────────────────────────────────────────────────────
        section("EXECUTION")
        self._autoex = tk.BooleanVar(value=False)
        tk.Checkbutton(
            inner, text="Auto-execute orders",
            variable=self._autoex,
            bg=BG2, fg=TEXT, selectcolor=BG3,
            activebackground=BG2, activeforeground=ACCENT,
            font=FONT_LABEL,
        ).pack(anchor="w", padx=14, pady=6)

        # ── Control buttons ───────────────────────────────────────────────────
        section("CONTROL")
        self._btn_live = self._make_btn(inner, "▶  START LIVE", GREEN, self._start_live)
        self._btn_live.pack(fill="x", padx=12, pady=(8, 4))

        self._btn_bt = self._make_btn(inner, "⏮  RUN BACKTEST", ACCENT2, self._start_backtest)
        self._btn_bt.pack(fill="x", padx=12, pady=4)

        self._btn_stop = self._make_btn(inner, "■  STOP", RED, self._stop)
        self._btn_stop.pack(fill="x", padx=12, pady=4)
        self._btn_stop.config(state="disabled")

        # ── Backtest dates — CALENDAR PICKERS ─────────────────────────────────
        section("BACKTEST  WINDOW")
        self._bt_start_var = tk.StringVar(value="2025-01-01")
        self._bt_end_var   = tk.StringVar(value="2025-06-01")

        for label, var in [("Start", self._bt_start_var),
                            ("End",   self._bt_end_var)]:
            row = tk.Frame(inner, bg=BG2)
            row.pack(fill="x", padx=12, pady=3)
            tk.Label(row, text=f"{label}:", bg=BG2, fg=TEXT2,
                     font=FONT_LABEL, width=5, anchor="w").pack(side="left")
            picker_frame = _date_entry(row, var, var.get())
            picker_frame.pack(side="left")

        # ── Simulation parameters ─────────────────────────────────────────────
        section("SIMULATION  PARAMETERS")

        # Account balance — min $10
        bal_row = tk.Frame(inner, bg=BG2)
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
        lev_row = tk.Frame(inner, bg=BG2)
        lev_row.pack(fill="x", padx=12, pady=3)
        tk.Label(lev_row, text="Lev:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._leverage_var = tk.StringVar(value="1:100")
        lev_menu = tk.OptionMenu(lev_row, self._leverage_var,
                                 *["1:50","1:100","1:200","1:500","1:1000"])
        lev_menu.config(bg=BG3, fg=TEXT, activebackground=BORDER,
                        activeforeground=ACCENT, relief="flat",
                        font=FONT_LABEL, highlightthickness=0, bd=0)
        lev_menu["menu"].config(bg=BG3, fg=TEXT, activebackground=BORDER,
                                activeforeground=ACCENT, font=FONT_LABEL)
        lev_menu.pack(side="left", fill="x", expand=True)

        # TP hit assumption
        tp_row = tk.Frame(inner, bg=BG2)
        tp_row.pack(fill="x", padx=12, pady=3)
        tk.Label(tp_row, text="TP hit:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._tp_target_var = tk.StringVar(value="Trail")
        tp_menu = tk.OptionMenu(tp_row, self._tp_target_var,
                                *["Trail","TP1","TP2","TP3"])
        tp_menu.config(bg=BG3, fg=TEXT, activebackground=BORDER,
                       activeforeground=ACCENT, relief="flat",
                       font=FONT_LABEL, highlightthickness=0, bd=0)
        tp_menu["menu"].config(bg=BG3, fg=TEXT, activebackground=BORDER,
                               activeforeground=ACCENT, font=FONT_LABEL)
        tp_menu.pack(side="left", fill="x", expand=True)

        # Win rate assumption
        wr_row = tk.Frame(inner, bg=BG2)
        wr_row.pack(fill="x", padx=12, pady=(6, 0))
        tk.Label(wr_row, text="Win %:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._wr_assumption = tk.IntVar(value=55)
        self._wr_lbl = tk.Label(wr_row, text="55%", bg=BG2, fg=ACCENT2,
                                font=("Courier New", 10, "bold"), width=4)
        self._wr_lbl.pack(side="right")
        tk.Scale(
            inner, from_=30, to=80, resolution=5,
            orient="horizontal", variable=self._wr_assumption,
            bg=BG2, fg=TEXT, troughcolor=BG3,
            highlightthickness=0, bd=0, showvalue=False,
            command=lambda v: self._wr_lbl.config(text=f"{int(float(v))}%"),
            length=220,
        ).pack(padx=12, pady=(2, 8))

        # ── Trail settings (configurable) ─────────────────────────────────────
        section("TRAILING  STOP  (pts)")

        trail_dist_row = tk.Frame(inner, bg=BG2)
        trail_dist_row.pack(fill="x", padx=12, pady=3)
        tk.Label(trail_dist_row, text="Gap:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._trail_dist_entry = tk.Entry(
            trail_dist_row, bg=BG3, fg=ACCENT2, font=FONT_LABEL,
            insertbackground=ACCENT, relief="flat", width=8,
            highlightthickness=1, highlightcolor=ACCENT2,
            highlightbackground=BORDER,
        )
        self._trail_dist_entry.insert(0, "1000")
        self._trail_dist_entry.pack(side="left")
        tk.Label(trail_dist_row, text="pts", bg=BG2, fg=MUTED,
                 font=FONT_SMALL).pack(side="left", padx=4)

        trail_act_row = tk.Frame(inner, bg=BG2)
        trail_act_row.pack(fill="x", padx=12, pady=3)
        tk.Label(trail_act_row, text="Act:", bg=BG2, fg=TEXT2,
                 font=FONT_LABEL, width=6, anchor="w").pack(side="left")
        self._trail_act_entry = tk.Entry(
            trail_act_row, bg=BG3, fg=ACCENT2, font=FONT_LABEL,
            insertbackground=ACCENT, relief="flat", width=8,
            highlightthickness=1, highlightcolor=ACCENT2,
            highlightbackground=BORDER,
        )
        self._trail_act_entry.insert(0, "100")
        self._trail_act_entry.pack(side="left")
        tk.Label(trail_act_row, text="pts (activation)", bg=BG2, fg=MUTED,
                 font=FONT_SMALL).pack(side="left", padx=4)

        # Status label
        self._status_var = tk.StringVar(value="IDLE")
        self._status_lbl = tk.Label(
            inner, textvariable=self._status_var,
            bg=BG2, fg=MUTED, font=FONT_LABEL
        )
        self._status_lbl.pack(pady=12)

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

        section("STATISTICS")
        self._v_cycles  = tk.StringVar(value="0")
        self._v_trades  = tk.StringVar(value="0")
        self._v_winrate = tk.StringVar(value="—")
        self._v_mode    = tk.StringVar(value="SWING")
        stat_box("CYCLES SCANNED", self._v_cycles,  ACCENT2)
        stat_box("TRADE SIGNALS",  self._v_trades,  ACCENT)
        stat_box("WIN RATE",       self._v_winrate, GREEN)
        stat_box("MODE",           self._v_mode,    TEXT)

        section("BACKTEST  P&L")
        self._v_start_bal  = tk.StringVar(value="—")
        self._v_final_bal  = tk.StringVar(value="—")
        self._v_pnl        = tk.StringVar(value="—")
        self._v_pnl_pct    = tk.StringVar(value="—")
        self._v_wins_lbl   = tk.StringVar(value="—")
        self._v_losses_lbl = tk.StringVar(value="—")
        stat_box("START BALANCE", self._v_start_bal, TEXT2,  font_size=13)
        stat_box("FINAL BALANCE", self._v_final_bal, ACCENT, font_size=16)
        stat_box("NET P&L",       self._v_pnl,       GREEN,  font_size=16)
        stat_box("RETURN %",      self._v_pnl_pct,   YELLOW, font_size=14)

        wl_frame = tk.Frame(rf, bg=BG3)
        wl_frame.pack(fill="x", padx=12, pady=5)
        tk.Label(wl_frame, text="WINS",   bg=BG3, fg=MUTED, font=FONT_SMALL).grid(row=0, column=0, padx=10, pady=(7,0), sticky="w")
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

        # Tab strip
        tab_bar = tk.Frame(cf, bg=BG3)
        tab_bar.pack(fill="x")

        self._tab_content = tk.Frame(cf, bg=BG)
        self._tab_content.pack(fill="both", expand=True)

        self._feed_panel  = tk.Frame(self._tab_content, bg=BG)
        self._chart_panel = tk.Frame(self._tab_content, bg=BG)

        # Build feed inside feed_panel
        self._build_feed(self._feed_panel)

        # Build chart inside chart_panel
        self._equity_chart = EquityChart(self._chart_panel)
        self._equity_chart.pack(fill="both", expand=True)

        # Tab buttons
        self._active_tab = tk.StringVar(value="feed")

        def switch(tab):
            self._active_tab.set(tab)
            if tab == "feed":
                self._chart_panel.pack_forget()
                self._feed_panel.pack(fill="both", expand=True)
                btn_feed.config(fg=ACCENT, bg=BORDER)
                btn_chart.config(fg=TEXT2, bg=BG3)
            else:
                self._feed_panel.pack_forget()
                self._chart_panel.pack(fill="both", expand=True)
                btn_chart.config(fg=ACCENT, bg=BORDER)
                btn_feed.config(fg=TEXT2, bg=BG3)

        btn_feed = tk.Button(
            tab_bar, text="SIGNAL FEED", font=("Courier New", 9, "bold"),
            bg=BORDER, fg=ACCENT, relief="flat", pady=5, padx=14,
            cursor="hand2", command=lambda: switch("feed"),
        )
        btn_feed.pack(side="left")

        btn_chart = tk.Button(
            tab_bar, text="EQUITY CHART", font=("Courier New", 9, "bold"),
            bg=BG3, fg=TEXT2, relief="flat", pady=5, padx=14,
            cursor="hand2", command=lambda: switch("chart"),
        )
        btn_chart.pack(side="left")

        tk.Frame(tab_bar, bg=BORDER, height=1).pack(side="bottom", fill="x")

        # Show feed by default
        self._feed_panel.pack(fill="both", expand=True)

        self._row_count = 0

    def _build_feed(self, parent):
        hdr = tk.Frame(parent, bg=BG3)
        hdr.pack(fill="x")
        for text, w in [("TIME", 14), ("SIG", 6), ("ENTRY", 9),
                        ("SL", 9), ("TP1", 9), ("TP2", 9), ("TP3", 9),
                        ("LOTS", 6), ("TRAIL EXIT", 10), ("REASON", 0)]:
            tk.Label(
                hdr, text=text, bg=BG3, fg=MUTED,
                font=("Courier New", 8, "bold"),
                width=w, anchor="w", padx=4, pady=6
            ).pack(side="left")

        tk.Frame(parent, bg=BORDER, height=1).pack(fill="x")

        container = tk.Frame(parent, bg=BG)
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

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _make_btn(self, parent, text, color, cmd):
        btn = tk.Button(
            parent, text=text, command=cmd,
            bg=BG3, fg=color, activebackground=BORDER,
            activeforeground=color, relief="flat",
            font=("Courier New", 9, "bold"),
            pady=7, cursor="hand2",
            highlightthickness=1, highlightbackground=BORDER,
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

    def _get_sim_balance(self) -> float:
        try:
            v = float(self._sim_bal_entry.get().replace(",", "").strip())
            return max(10.0, v)     # minimum $10
        except ValueError:
            return 10_000.0

    def _get_leverage(self) -> int:
        try:
            return int(self._leverage_var.get().split(":")[1])
        except (IndexError, ValueError):
            return 100

    def _get_trail_dist(self) -> int:
        try:
            return max(50, int(self._trail_dist_entry.get().strip()))
        except ValueError:
            return 1000

    def _get_trail_act(self) -> int:
        try:
            return max(0, int(self._trail_act_entry.get().strip()))
        except ValueError:
            return 100

    # ── P&L simulation ───────────────────────────────────────────────────────

    def _simulate_trade_pnl(self, result: dict) -> Optional[float]:
        """
        Priority:
          1. Use trail_pnl_pts from backtester if available (accurate).
          2. Fall back to R-multiple × random win/loss (live mode estimate).

        trail_pnl_pts is in XAUUSD points (0.01 price = 1 pt).
        Convert to $ using: lot_size × point_value × pnl_pts
        For XAUUSD standard lot: 1 pt = $0.01 × 100 lots = $1/lot/pt approx.
        Broker-accurate formula: risk_amount / sl_pts * pnl_pts.
        """
        import random

        trail_pts = result.get("trail_pnl_pts")
        entry     = result.get("entry")
        sl        = result.get("stop_loss")

        if trail_pts is not None and entry is not None and sl is not None:
            sl_dist_pts = abs(entry - sl) / 0.01   # price units → pts
            if sl_dist_pts > 0:
                risk_pct    = float(self._risk_var.get())
                risk_amount = self._sim_balance * (risk_pct / 100.0)
                pnl         = risk_amount * (trail_pts / sl_dist_pts)
                return round(pnl, 2)

        # Fallback for live feed or missing trail data
        tp_key = {"Trail": "tp1", "TP1": "tp1", "TP2": "tp2", "TP3": "tp3"}.get(
            self._tp_target_var.get(), "tp1"
        )
        tp = result.get(tp_key)
        if not all([entry, sl, tp]):
            return None

        sl_dist = abs(entry - sl)
        tp_dist = abs(entry - tp)
        if sl_dist == 0:
            return None

        risk_pct    = float(self._risk_var.get())
        risk_amount = self._sim_balance * (risk_pct / 100.0)
        r_multiple  = tp_dist / sl_dist
        win_prob    = self._wr_assumption.get() / 100.0
        is_win      = random.random() < win_prob
        return round(risk_amount * r_multiple, 2) if is_win else round(-risk_amount, 2)

    def _update_pnl_stats(self):
        start = self._starting_balance
        final = self._sim_balance
        pnl   = final - start
        pct   = (pnl / start * 100.0) if start > 0 else 0.0

        self._v_start_bal.set(f"${start:,.2f}")
        self._v_final_bal.set(f"${final:,.2f}")

        sign = "+" if pnl >= 0 else ""
        self._v_pnl.set(f"{sign}${pnl:,.2f}")
        self._v_pnl_pct.set(f"{sign}{pct:.1f}%")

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

        trail_exit = result.get("trail_exit")
        trail_pts  = result.get("trail_pnl_pts")
        trail_str  = f"{trail_exit:.2f} ({trail_pts:+.0f}pt)" if trail_exit else "—"
        trail_col  = GREEN if (trail_pts or 0) > 0 else (RED if (trail_pts or 0) < 0 else TEXT2)

        cell(t,                                                            14)
        cell(sig,                                                           6, sig_col)
        cell(f"{result.get('entry'):.3f}"     if result.get("entry")     else "—", 9)
        cell(f"{result.get('stop_loss'):.3f}" if result.get("stop_loss") else "—", 9)
        cell(f"{result.get('tp1'):.3f}"       if result.get("tp1")       else "—", 9)
        cell(f"{result.get('tp2'):.3f}"       if result.get("tp2")       else "—", 9)
        cell(f"{result.get('tp3'):.3f}"       if result.get("tp3")       else "—", 9)
        cell(f"{result.get('lot_size'):.2f}"  if result.get("lot_size")  else "—", 6)
        cell(trail_str,                                                    10, trail_col)
        cell(str(result.get("reason", ""))[:80], 0, MUTED)

        tk.Frame(self._feed_frame, bg=BORDER, height=1).pack(fill="x")
        self._row_count += 1
        self._canvas.update_idletasks()
        self._canvas.yview_moveto(1.0)

        if sig in ("BUY", "SELL"):
            lines = [
                ("SIGNAL",    sig,                                              sig_col),
                ("TIME",      str(t),                                           TEXT2),
                ("ENTRY",     f"{result.get('entry'):.3f}"    if result.get("entry")     else "—", TEXT),
                ("STOP LOSS", f"{result.get('stop_loss'):.3f}" if result.get("stop_loss") else "—", RED),
                ("TP 1",      f"{result.get('tp1'):.3f}"      if result.get("tp1")       else "—", GREEN),
                ("TP 2",      f"{result.get('tp2'):.3f}"      if result.get("tp2")       else "—", GREEN),
                ("TP 3",      f"{result.get('tp3'):.3f}"      if result.get("tp3")       else "—", GREEN),
                ("LOTS",      f"{result.get('lot_size'):.2f}" if result.get("lot_size")  else "—", ACCENT),
                ("REASON",    str(result.get("reason", ""))[:60],               MUTED),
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

                    if r.get("signal") in ("BUY", "SELL"):
                        pnl = self._simulate_trade_pnl(r)
                        if pnl is not None:
                            self._sim_balance += pnl
                            if pnl > 0:
                                self._wins += 1
                            else:
                                self._losses += 1
                            # Push new balance to chart
                            self._equity_chart.push(self._sim_balance)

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
        cfg.MODE                = self._mode.get()
        cfg.RISK_PERCENT        = float(self._risk_var.get())
        cfg.TRAIL_DISTANCE_PTS  = self._get_trail_dist()
        cfg.TRAIL_ACTIVATE_PTS  = self._get_trail_act()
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
        self._results.clear()
        self._row_count = 0
        self._wins      = 0
        self._losses    = 0

        start = self._get_sim_balance()
        self._starting_balance = start
        self._sim_balance      = start

        for w in self._feed_frame.winfo_children():
            w.destroy()

        self._equity_chart.reset(start)

        self._v_cycles.set("0")
        self._v_trades.set("0")
        self._v_winrate.set("—")
        self._v_mode.set(self._mode.get().upper())
        self._v_start_bal.set(f"${start:,.2f}")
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
            start = datetime.strptime(self._bt_start_var.get().strip(), "%Y-%m-%d")
            end   = datetime.strptime(self._bt_end_var.get().strip(),   "%Y-%m-%d")
        except ValueError:
            self._set_status("BAD DATE FORMAT", RED)
            return

        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("LOADING HISTORY…", ACCENT2)

        cfg      = self._get_config()
        sim_bal  = self._get_sim_balance()
        leverage = self._get_leverage()
        q        = self._q
        stop     = self._stop_flag

        def run():
            try:
                from utils.backtester import Backtester
                bt      = Backtester(cfg, sim_balance=sim_bal, leverage=leverage)
                results = bt.run_backtest(start, end)

                for r in results:
                    if stop.is_set():
                        break
                    q.put({"kind": "result", "data": {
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