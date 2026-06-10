"""
gui/app.py
==========
QuanterApp — top-level Tk window and orchestrator.

Responsibilities
----------------
- Build the three-panel layout (left controls, centre tabs, right stats)
- Own the inter-thread queue and _poll_queue loop
- Handle _start_live / _start_backtest / _stop
- Delegate rendering to VirtualFeed, EquityChart, PositionManager
"""

from __future__ import annotations

import queue
import random
import threading
import time
import tkinter as tk
import tkinter.filedialog as filedialog
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from gui.theme import (
    THEMES, T, _t, _tag, _recolour_tree, apply_theme,
    FONT_LABEL, FONT_SMALL, FONT_TINY, FONT_BIG, FONT_MED,
)
from gui.components.feed        import VirtualFeed
from gui.components.chart       import EquityChart
from gui.components.positions   import PositionManager
from gui.components.performance import PerformancePanel
from core.session_store         import SessionStore
from core.telemetry             import flush_telemetry
from core.broker_profiles       import active_profile, active_key
from gui.components.broker_switcher import open_broker_switcher

NAIROBI_TZ = timezone(timedelta(hours=3))
UTC_TZ     = timezone.utc

POLL_BATCH_SIZE = 80


# ─────────────────────────────────────────────────────────────────────────────
#  SESSION DETECTION  (UTC boundaries)
# ─────────────────────────────────────────────────────────────────────────────

def _current_session():
    """Return (session_name, theme_colour_key) for the current UTC time."""
    h = datetime.now(UTC_TZ).hour
    in_asian  = 0  <= h < 9
    in_london = 7  <= h < 16
    in_ny     = 13 <= h < 22

    if in_london and in_ny:
        return "LONDON / NY", "YELLOW"
    if in_asian and in_london:
        return "ASIAN / LONDON", "ACCENT2"
    if in_ny:
        return "NEW YORK", "RED"
    if in_london:
        return "LONDON", "ACCENT2"
    if in_asian:
        return "ASIAN", "ACCENT"
    return "OFF-HOURS", "MUTED"


# ─────────────────────────────────────────────────────────────────────────────
#  DATE PICKER
# ─────────────────────────────────────────────────────────────────────────────

class _DatePicker(tk.Toplevel):
    DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]

    def __init__(self, anchor: tk.Widget, var: tk.StringVar, initial: date):
        super().__init__(anchor)
        self.overrideredirect(True)
        self.configure(bg=_t("BG3"))
        self._var   = var
        self._year  = initial.year
        self._month = initial.month
        self._build()
        self.update_idletasks()
        x = anchor.winfo_rootx()
        y = anchor.winfo_rooty() + anchor.winfo_height() + 2
        self.geometry(f"+{x}+{y}")
        self.focus_set()
        self.bind("<FocusOut>", lambda e: self.destroy())

    def _build(self):
        for w in self.winfo_children():
            w.destroy()
        self.configure(bg=_t("BG3"))
        hdr = tk.Frame(self, bg=_t("BG3"))
        hdr.pack(fill="x", pady=4, padx=4)
        tk.Button(hdr, text="◀", bg=_t("BG3"), fg=_t("ACCENT"), relief="flat",
                  font=FONT_LABEL, command=self._prev, cursor="hand2").pack(side="left")
        tk.Label(hdr, text=date(self._year, self._month, 1).strftime("%B %Y"),
                 bg=_t("BG3"), fg=_t("TEXT"),
                 font=("Courier New", 9, "bold")).pack(side="left", expand=True)
        tk.Button(hdr, text="▶", bg=_t("BG3"), fg=_t("ACCENT"), relief="flat",
                  font=FONT_LABEL, command=self._next, cursor="hand2").pack(side="right")
        grid = tk.Frame(self, bg=_t("BG3"))
        grid.pack(padx=4, pady=(0, 4))
        for c, d in enumerate(self.DAYS):
            tk.Label(grid, text=d, bg=_t("BG3"), fg=_t("MUTED"),
                     font=FONT_TINY, width=3).grid(row=0, column=c)
        import calendar
        for r, week in enumerate(calendar.monthcalendar(self._year, self._month), 1):
            for c, day in enumerate(week):
                if day == 0:
                    tk.Label(grid, text="", bg=_t("BG3"), width=3).grid(row=r, column=c)
                else:
                    tk.Button(grid, text=str(day), width=3, bg=_t("BG3"),
                              fg=_t("TEXT"), relief="flat", font=FONT_TINY,
                              cursor="hand2",
                              command=lambda d=day: self._pick(d)).grid(row=r, column=c, pady=1)

    def _prev(self):
        self._month -= 1
        if self._month == 0:
            self._month, self._year = 12, self._year - 1
        self._build()

    def _next(self):
        self._month += 1
        if self._month == 13:
            self._month, self._year = 1, self._year + 1
        self._build()

    def _pick(self, day: int):
        self._var.set(f"{self._year}-{self._month:02d}-{day:02d}")
        self.destroy()


def _date_entry(parent: tk.Widget, var: tk.StringVar, initial: str) -> tk.Frame:
    var.set(initial)
    try:
        d0 = datetime.strptime(initial, "%Y-%m-%d").date()
    except ValueError:
        d0 = date.today()
    frame = tk.Frame(parent, bg=_t("BG2"))
    entry = tk.Entry(frame, textvariable=var, bg=_t("BG3"), fg=_t("TEXT"),
                     font=FONT_LABEL, insertbackground=_t("ACCENT"), relief="flat",
                     width=11, state="readonly", readonlybackground=_t("BG3"),
                     highlightthickness=1, highlightbackground=_t("BORDER"),
                     highlightcolor=_t("BORDER"))
    entry.pack(side="left")
    btn = tk.Button(frame, text="📅", bg=_t("BG3"), fg=_t("ACCENT"),
                    relief="flat", font=FONT_LABEL, cursor="hand2", padx=3,
                    command=lambda: _DatePicker(btn, var,
                        datetime.strptime(var.get(), "%Y-%m-%d").date()
                        if var.get() else date.today()))
    btn.pack(side="left", padx=(2, 0))
    return frame


# ─────────────────────────────────────────────────────────────────────────────
#  QUANTER APP
# ─────────────────────────────────────────────────────────────────────────────

class QuanterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        _bp = active_profile()
        self.title(f"QUANTER  //  {_bp.name.upper()}  //  XAUUSD ICT·SMC")
        self.geometry("1420x840")
        self.minsize(1080, 660)
        self.resizable(True, True)

        self._q           = queue.Queue()
        self._run_thread: Optional[threading.Thread] = None
        self._stop_flag   = threading.Event()
        self._is_live     = False   # True while live MT5 session is running
        self._live_recorded_deals: set = set()  # MT5 deal tickets already in session_store

        self._results:    List[dict] = []
        self._wins        = 0
        self._losses      = 0
        self._sim_balance = 10_000.0
        self._start_bal   = 10_000.0

        # Performance tracking
        self._session_store = SessionStore(start_balance=10_000.0)

        # Funded drawdown tracking
        self._daily_start_bal  = 10_000.0
        self._last_day_checked: Optional[date] = None

        self._theme_name = tk.StringVar(value="Dark")

        self.configure(bg=_t("BG"))
        self._build_ui()
        self._poll_queue()
        # Hook window close → save session then quit cleanly
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ─────────────────────────────────────────────────────────────────────────
    #  UI SKELETON
    # ─────────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        # Top bar
        top = tk.Frame(self, bg=_t("BG"), height=46)
        _tag(top, "bg")
        top.pack(fill="x", side="top")
        top.pack_propagate(False)

        title_lbl = tk.Label(top, text="◈ QUANTER", bg=_t("BG"), fg=_t("ACCENT"),
                             font=("Courier New", 15, "bold"), padx=16)
        _tag(title_lbl, "bg", "accent")
        title_lbl.pack(side="left", pady=8)

        # ── Symbol pill switcher ──────────────────────────────────────────────
        self._symbol_var = tk.StringVar(value="XAUUSD")
        self._symbol_btns: dict = {}

        pill_frame = tk.Frame(top, bg=_t("BG"))
        _tag(pill_frame, "bg")
        pill_frame.pack(side="left", padx=(4, 0))

        _SYMBOL_ORDER = ["XAUUSD", "BTCUSD", "EURUSD", "USDJPY", "GBPUSD"]

        def _make_pill(sym: str):
            is_primary = (sym == "XAUUSD")
            btn = tk.Button(
                pill_frame, text=sym,
                bg=_t("ACCENT") if is_primary else _t("BG3"),
                fg=_t("BG")     if is_primary else _t("TEXT2"),
                font=("Courier New", 7, "bold"),
                relief="flat", padx=6, pady=2,
                cursor="hand2", bd=0,
                command=lambda s=sym: self._switch_symbol(s),
            )
            _tag(btn, "symbol_pill_active" if is_primary else "symbol_pill")
            btn.pack(side="left", padx=2, pady=8)
            self._symbol_btns[sym] = btn

        for sym in _SYMBOL_ORDER:
            _make_pill(sym)

        # Subtitle reflects active symbol
        self._subtitle_var = tk.StringVar(value="XAUUSD  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        sub_lbl = tk.Label(top, textvariable=self._subtitle_var,
                           bg=_t("BG"), fg=_t("MUTED"), font=FONT_LABEL)
        _tag(sub_lbl, "bg", "muted")
        sub_lbl.pack(side="left", padx=(8, 0))

        # Session badge
        self._session_var = tk.StringVar(value="")
        self._session_lbl = tk.Label(top, textvariable=self._session_var,
                                     bg=_t("BG"), fg=_t("ACCENT"),
                                     font=("Courier New", 9, "bold"), padx=10)
        _tag(self._session_lbl, "bg")
        self._session_lbl.pack(side="left", padx=(16, 0))
        self._tick_session()

        # Theme selector
        theme_frame = tk.Frame(top, bg=_t("BG"))
        _tag(theme_frame, "bg")
        theme_frame.pack(side="right", padx=14, pady=6)
        theme_lbl = tk.Label(theme_frame, text="THEME:", bg=_t("BG"),
                              fg=_t("MUTED"), font=FONT_TINY)
        _tag(theme_lbl, "bg", "muted")
        theme_lbl.pack(side="left")
        self._theme_radios = []
        for name in THEMES:
            rb = tk.Radiobutton(
                theme_frame, text=name, variable=self._theme_name, value=name,
                bg=_t("BG"), fg=_t("TEXT2"), selectcolor=_t("BG3"),
                activebackground=_t("BG"), activeforeground=_t("ACCENT"),
                font=FONT_TINY, indicatoron=True, bd=0, relief="flat",
                command=self._switch_theme,
            )
            _tag(rb, "radio_w")
            rb.pack(side="left", padx=4)
            self._theme_radios.append(rb)

        self._clock_var = tk.StringVar(value="")
        clock_lbl = tk.Label(top, textvariable=self._clock_var, bg=_t("BG"),
                             fg=_t("TEXT2"), font=FONT_LABEL, padx=12)
        _tag(clock_lbl, "bg", "text2")
        clock_lbl.pack(side="right")
        self._tick_clock()

        sep = tk.Frame(self, bg=_t("BORDER"), height=1)
        _tag(sep, "border_line")
        sep.pack(fill="x")

        body = tk.Frame(self, bg=_t("BG"))
        _tag(body, "bg")
        body.pack(fill="both", expand=True)

        self._build_left(body)
        self._build_right(body)
        self._build_center(body)

    def _switch_theme(self):
        """Apply new theme palette in-place — no widget rebuild needed."""
        apply_theme(self._theme_name.get())
        _recolour_tree(self)
        self._feed.recolour()
        self._equity_chart.recolour()
        self._pos_manager.recolour()
        self._perf_panel.recolour()
        for rb in self._theme_radios:
            try:
                rb.configure(bg=_t("BG"), fg=_t("TEXT2"), selectcolor=_t("BG3"),
                             activebackground=_t("BG"), activeforeground=_t("ACCENT"))
            except tk.TclError:
                pass
        # Re-apply pill colours so active/inactive contrast survives theme change
        active_sym = self._symbol_var.get()
        for s, btn in self._symbol_btns.items():
            active = (s == active_sym)
            try:
                btn.config(
                    bg=_t("ACCENT") if active else _t("BG3"),
                    fg=_t("BG")     if active else _t("TEXT2"),
                )
            except tk.TclError:
                pass

    # ─────────────────────────────────────────────────────────────────────────
    #  LEFT PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_left(self, parent):
        lf = tk.Frame(parent, bg=_t("BG2"), width=278)
        _tag(lf, "bg2")
        lf.pack(side="left", fill="y", padx=(10, 0), pady=10)
        lf.pack_propagate(False)

        ic = tk.Canvas(lf, bg=_t("BG2"), highlightthickness=0)
        _tag(ic, "canvas_bg2")
        sb = tk.Scrollbar(lf, orient="vertical", command=ic.yview)
        _tag(sb, "scrollbar")
        self._left_inner = tk.Frame(ic, bg=_t("BG2"))
        _tag(self._left_inner, "bg2")
        self._left_inner.bind("<Configure>",
            lambda e: ic.configure(scrollregion=ic.bbox("all")))
        _left_win = ic.create_window((0, 0), window=self._left_inner, anchor="nw")
        ic.configure(yscrollcommand=sb.set)
        ic.bind("<Configure>",
            lambda e: ic.itemconfigure(_left_win, width=e.width))
        ic.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def _on_mw(event):
            delta = -1 if (getattr(event, "num", 0) == 5 or
                           getattr(event, "delta", 1) < 0) else 1
            ic.yview_scroll(-delta, "units")
        for widget in (ic, self._left_inner):
            widget.bind("<MouseWheel>", _on_mw)
            widget.bind("<Button-4>",   _on_mw)
            widget.bind("<Button-5>",   _on_mw)

        inner = self._left_inner

        # ── Accordion section helper ──────────────────────────────────────────
        def accordion(title: str, expanded: bool = True):
            state   = {"open": expanded}
            header  = tk.Frame(inner, bg=_t("BG3"), cursor="hand2")
            _tag(header, "bg3")
            header.pack(fill="x", padx=6, pady=(6, 0))

            arrow_lbl = tk.Label(
                header,
                text="▼" if expanded else "▶",
                bg=_t("BG3"), fg=_t("ACCENT"),
                font=("Courier New", 8, "bold"), padx=4,
            )
            _tag(arrow_lbl, "bg3", "accent")
            arrow_lbl.pack(side="left")

            title_lbl = tk.Label(
                header, text=title,
                bg=_t("BG3"), fg=_t("MUTED"),
                font=("Courier New", 8, "bold"),
            )
            _tag(title_lbl, "bg3", "muted")
            title_lbl.pack(side="left", pady=4)

            body = tk.Frame(inner, bg=_t("BG2"))
            _tag(body, "bg2")
            if expanded:
                body.pack(after=header, fill="x", padx=6, pady=(0, 2))
            else:
                body.pack_forget()

            def toggle(_evt=None, _body=body, _header=header, _arrow=arrow_lbl, _s=state):
                _s["open"] = not _s["open"]
                if _s["open"]:
                    _body.pack(after=_header, fill="x", padx=6, pady=(0, 2))
                    _arrow.config(text="▼")
                else:
                    _body.pack_forget()
                    _arrow.config(text="▶")
                inner.update_idletasks()
                ic.configure(scrollregion=ic.bbox("all"))

            for w in (header, arrow_lbl, title_lbl):
                w.bind("<Button-1>", toggle)

            return body, toggle

        # ── MODE ──────────────────────────────────────────────────────────────
        sec_mode, _ = accordion("MODE", expanded=True)
        self._mode = tk.StringVar(value="scalp")
        for val, lbl_txt, desc in [
            ("swing",  "SWING",  "M5 entry · H4 HTF"),
            ("scalp",  "SCALP",  "M1 entry · M15 HTF"),
            ("funded", "FUNDED", "Prop-firm · DD-guarded"),
        ]:
            row = tk.Frame(sec_mode, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            rb = tk.Radiobutton(row, text=lbl_txt, variable=self._mode, value=val,
                                bg=_t("BG2"), fg=_t("TEXT"), selectcolor=_t("BG3"),
                                activebackground=_t("BG2"), activeforeground=_t("ACCENT"),
                                font=("Courier New", 9, "bold"), indicatoron=True,
                                bd=0, relief="flat",
                                command=self._on_mode_change)
            _tag(rb, "radio_w")
            rb.pack(side="left")
            desc_lbl = tk.Label(row, text=desc, bg=_t("BG2"), fg=_t("MUTED"),
                                font=FONT_TINY)
            _tag(desc_lbl, "bg2", "muted")
            desc_lbl.pack(side="left", padx=6)

        # ── RISK ──────────────────────────────────────────────────────────────
        sec_risk, _ = accordion("RISK  PER  TRADE", expanded=True)
        self._risk_var = tk.DoubleVar(value=0.75)
        rrow = tk.Frame(sec_risk, bg=_t("BG2"))
        _tag(rrow, "bg2")
        rrow.pack(fill="x", padx=10, pady=(4, 0))
        self._risk_lbl = tk.Label(rrow, text="0.75%", bg=_t("BG2"),
                                  fg=_t("ACCENT"), font=("Courier New", 14, "bold"), width=7)
        _tag(self._risk_lbl, "bg2", "accent")
        self._risk_lbl.pack(side="right")
        rlbl = tk.Label(rrow, text="Risk/trade:", bg=_t("BG2"), fg=_t("TEXT2"),
                        font=FONT_LABEL)
        _tag(rlbl, "bg2", "text2")
        rlbl.pack(side="left")
        risk_scale = tk.Scale(sec_risk, from_=0.1, to=3.0, resolution=0.05,
                              orient="horizontal", variable=self._risk_var,
                              bg=_t("BG2"), fg=_t("TEXT"), troughcolor=_t("BG3"),
                              highlightthickness=0, bd=0, showvalue=False, length=256,
                              command=lambda v: self._risk_lbl.config(text=f"{float(v):.2f}%"))
        _tag(risk_scale, "scale_w")
        risk_scale.pack(padx=10, pady=(2, 4))

        # Funded drawdown info (inside risk section, shown only in funded mode)
        self._funded_frame = tk.Frame(sec_risk, bg=_t("BG2"))
        _tag(self._funded_frame, "bg2")
        self._funded_frame.pack(fill="x", padx=10, pady=2)
        funded_note = (
            "  Daily DD limit:    < 5%\n"
            "  Alltime DD limit: < 10%\n"
            "  Risk auto-set to  0.5%"
        )
        self._funded_lbl = tk.Label(
            self._funded_frame, text=funded_note, bg=_t("BG2"),
            fg=_t("YELLOW"), font=FONT_TINY, justify="left", padx=4)
        _tag(self._funded_lbl, "bg2", "yellow")
        self._funded_lbl.pack(anchor="w")
        self._funded_frame.pack_forget()

        # ── EXECUTION ─────────────────────────────────────────────────────────
        sec_exec, _ = accordion("EXECUTION", expanded=True)
        self._autoex = tk.BooleanVar(value=False)
        chk = tk.Checkbutton(sec_exec, text="Auto-execute live orders",
                             variable=self._autoex, bg=_t("BG2"), fg=_t("TEXT"),
                             selectcolor=_t("BG3"), activebackground=_t("BG2"),
                             activeforeground=_t("ACCENT"), font=FONT_LABEL)
        _tag(chk, "check_w")
        chk.pack(anchor="w", padx=12, pady=(6, 2))

        # ── Session mode (3-state cycle) ──────────────────────────────────────
        # Cycles: LONDON_NY → ALL_SESSIONS → 24HR → LONDON_NY …
        # Applies universally to all 3 trading modes (swing, scalp, funded).
        self._session_mode = "LONDON_NY"   # "LONDON_NY" | "ALL_SESSIONS" | "24HR"

        sf_row = tk.Frame(sec_exec, bg=_t("BG2"))
        _tag(sf_row, "bg2")
        sf_row.pack(fill="x", padx=10, pady=(2, 6))

        sf_lbl = tk.Label(sf_row, text="Session:", bg=_t("BG2"),
                          fg=_t("TEXT2"), font=FONT_LABEL)
        _tag(sf_lbl, "bg2", "text2")
        sf_lbl.pack(side="left")

        self._sf_btn = tk.Button(
            sf_row,
            text="LONDON/NY",
            bg=_t("GREEN"), fg=_t("BG"),
            font=("Courier New", 8, "bold"),
            relief="flat", padx=8, pady=3,
            cursor="hand2", bd=0,
            command=self._cycle_session_mode,
        )
        _tag(self._sf_btn, "btn_normal")
        self._sf_btn.pack(side="left", padx=(6, 4))

        # ── Broker switcher button ────────────────────────────────────────────
        _abp = active_profile()
        self._broker_btn = tk.Button(
            sf_row,
            text="⚡ " + _abp.name.upper(),
            bg=_abp.color, fg=_t("BG"),
            font=("Courier New", 8, "bold"),
            relief="flat", padx=10, pady=3,
            cursor="hand2", bd=0,
            command=self._open_broker_switcher,
        )
        self._broker_btn.pack(side="left", padx=(8, 2))
        self._broker_name_lbl = tk.Label(
            sf_row,
            text="",
            bg=_t("BG2"), fg=_abp.color,
            font=("Courier New", 7),
        )
        self._broker_name_lbl.pack(side="left")

        sf_hint = tk.Label(
            sf_row,
            text="Mon–Fri 06–22 UTC",
            bg=_t("BG2"), fg=_t("MUTED"), font=FONT_TINY,
        )
        _tag(sf_hint, "bg2", "muted")
        sf_hint.pack(side="left")

        # ── DATA SOURCE ───────────────────────────────────────────────────────
        sec_data, _ = accordion("DATA  SOURCE", expanded=True)
        self._data_src = tk.StringVar(value="mt5")
        for val, lbl_txt in [("mt5", "MT5 Live"), ("file", "File / CSV")]:
            row = tk.Frame(sec_data, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            rb = tk.Radiobutton(row, text=lbl_txt, variable=self._data_src, value=val,
                                bg=_t("BG2"), fg=_t("TEXT"), selectcolor=_t("BG3"),
                                activebackground=_t("BG2"), activeforeground=_t("ACCENT"),
                                font=FONT_LABEL, indicatoron=True, bd=0, relief="flat",
                                command=self._on_datasrc_change)
            _tag(rb, "radio_w")
            rb.pack(side="left")

        self._file_row = tk.Frame(sec_data, bg=_t("BG2"))
        _tag(self._file_row, "bg2")
        self._file_row.pack(fill="x", padx=10, pady=2)
        self._data_dir_var = tk.StringVar(value="")
        dir_entry = tk.Entry(self._file_row, textvariable=self._data_dir_var,
                             bg=_t("BG3"), fg=_t("TEXT2"), font=FONT_TINY,
                             relief="flat", width=20, state="readonly",
                             readonlybackground=_t("BG3"),
                             highlightthickness=1,
                             highlightbackground=_t("BORDER"))
        _tag(dir_entry, "entry_w")
        dir_entry.pack(side="left", fill="x", expand=True)
        browse_btn = tk.Button(self._file_row, text="Browse",
                               bg=_t("BG3"), fg=_t("ACCENT2"),
                               relief="flat", font=FONT_TINY, cursor="hand2",
                               command=self._browse_data_dir)
        _tag(browse_btn, "btn_normal")
        browse_btn.pack(side="left", padx=(4, 0))
        self._file_row.pack_forget()

        # ── CONTROL ───────────────────────────────────────────────────────────
        sec_ctrl, _ = accordion("CONTROL", expanded=True)
        self._btn_live = self._btn(sec_ctrl, "▶  START LIVE",   _t("GREEN"),   self._start_live)
        self._btn_bt   = self._btn(sec_ctrl, "⏮  RUN BACKTEST", _t("ACCENT2"), self._start_backtest)
        self._btn_stop = self._btn(sec_ctrl, "■  STOP",          _t("RED"),     self._stop)
        self._btn_reset_session = self._btn(sec_ctrl, "↺  RESET SESSION", _t("YELLOW"), self._reset_session_data)
        self._btn_clr_cache = self._btn(sec_ctrl, "🗑  CLEAR DATA CACHE", _t("MUTED"),
                                        self._clear_bt_cache)
        # ── Fixed profit mode — custom USD target ─────────────────────────────
        self._fixed10_var = tk.BooleanVar(value=False)
        self._fixed10_lbl = tk.Label(
            sec_ctrl, text="◻  FIXED PROFIT TARGET MODE", bg=_t("BG2"),
            fg=_t("MUTED"), font=("Courier New", 8, "bold"),
            cursor="hand2", padx=10, anchor="w",
        )
        _tag(self._fixed10_lbl, "bg2")
        self._fixed10_lbl.bind("<Button-1>", lambda e: self._on_fixed10_toggle())

        # Custom profit target amount
        fp_row = tk.Frame(sec_ctrl, bg=_t("BG2"))
        _tag(fp_row, "bg2")
        fp_lbl = tk.Label(fp_row, text="  Target ($):", bg=_t("BG2"),
                          fg=_t("TEXT2"), font=FONT_LABEL, width=12, anchor="w")
        _tag(fp_lbl, "bg2", "text2")
        fp_lbl.pack(side="left")
        self._profit_target_var = tk.StringVar(value="10")
        fp_entry = tk.Entry(fp_row, textvariable=self._profit_target_var,
                            bg=_t("BG3"), fg=_t("TEXT"), font=FONT_LABEL,
                            width=8, bd=0, insertbackground=_t("TEXT"))
        _tag(fp_entry, "bg3", "text")
        fp_entry.pack(side="left", padx=(0, 8))

        # ── Multi-position toggle + quantity ───────────────────────────────────
        mp_row = tk.Frame(sec_ctrl, bg=_t("BG2"))
        _tag(mp_row, "bg2")
        self._multi_pos_var = tk.BooleanVar(value=False)
        self._multi_pos_lbl = tk.Label(
            mp_row, text="◻  MULTI-POSITION", bg=_t("BG2"),
            fg=_t("MUTED"), font=("Courier New", 8, "bold"),
            cursor="hand2", padx=10, anchor="w", width=20,
        )
        _tag(self._multi_pos_lbl, "bg2")
        self._multi_pos_lbl.bind("<Button-1>", lambda e: self._on_multipos_toggle())
        self._multi_pos_lbl.pack(side="left")
        mp_qty_lbl = tk.Label(mp_row, text="Max:", bg=_t("BG2"),
                              fg=_t("TEXT2"), font=FONT_LABEL, anchor="w")
        _tag(mp_qty_lbl, "bg2", "text2")
        mp_qty_lbl.pack(side="left")
        self._multi_pos_qty = tk.StringVar(value="3")
        mp_qty_entry = tk.Entry(mp_row, textvariable=self._multi_pos_qty,
                                bg=_t("BG3"), fg=_t("TEXT"), font=FONT_LABEL,
                                width=4, bd=0, insertbackground=_t("TEXT"))
        _tag(mp_qty_entry, "bg3", "text")
        mp_qty_entry.pack(side="left", padx=4)

        for b in [self._btn_live, self._btn_bt, self._btn_stop,
                  self._btn_reset_session, self._btn_clr_cache]:
            b.pack(fill="x", padx=10, pady=2)
        self._fixed10_lbl.pack(fill="x", padx=10, pady=(4, 0))
        fp_row.pack(fill="x", padx=10, pady=(2, 4))
        mp_row.pack(fill="x", padx=10, pady=(2, 4))
        self._btn_stop.config(state="disabled")
        self._cache_lbl = tk.Label(sec_ctrl, text="Cache: empty", bg=_t("BG2"),
                                   fg=_t("MUTED"), font=FONT_TINY)
        _tag(self._cache_lbl, "bg2", "muted")
        self._cache_lbl.pack(anchor="w", padx=14, pady=(0, 4))

        # ── BACKTEST WINDOW ───────────────────────────────────────────────────
        sec_bt, _ = accordion("BACKTEST  WINDOW", expanded=True)
        self._bt_start = tk.StringVar(value="2025-01-01")
        self._bt_end   = tk.StringVar(value="2025-06-01")
        for lbl_txt, var in [("Start:", self._bt_start), ("End:", self._bt_end)]:
            row = tk.Frame(sec_bt, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            lbl = tk.Label(row, text=lbl_txt, bg=_t("BG2"), fg=_t("TEXT2"),
                           font=FONT_LABEL, width=8, anchor="w")
            _tag(lbl, "bg2", "text2")
            lbl.pack(side="left")
            _date_entry(row, var, var.get()).pack(side="left")

        # ── SIMULATION PARAMETERS ─────────────────────────────────────────────
        self._sim_params_open = False
        sec_sim, _sim_toggle_raw = accordion("SIMULATION  PARAMETERS", expanded=False)

        def _sim_toggle_tracked():
            self._sim_params_open = not self._sim_params_open
            _sim_toggle_raw()

        self._sim_accordion_toggle = _sim_toggle_tracked

        def _entry(parent_row, default, fg_key="ACCENT", w=12):
            e = tk.Entry(parent_row, bg=_t("BG3"), fg=_t(fg_key),
                         font=FONT_LABEL, insertbackground=_t("ACCENT"),
                         relief="flat", width=w,
                         highlightthickness=1,
                         highlightbackground=_t("BORDER"),
                         highlightcolor=_t(fg_key))
            _tag(e, "entry_w")
            e.insert(0, default)
            return e

        def _optmenu(parent_row, var, choices):
            om = tk.OptionMenu(parent_row, var, *choices)
            om.config(bg=_t("BG3"), fg=_t("TEXT"), relief="flat", font=FONT_LABEL,
                      highlightthickness=0, bd=0, width=9,
                      activebackground=_t("BORDER"), activeforeground=_t("ACCENT"))
            om["menu"].config(bg=_t("BG3"), fg=_t("TEXT"), font=FONT_LABEL,
                              activebackground=_t("BORDER"), activeforeground=_t("ACCENT"))
            _tag(om, "optmenu")
            return om

        def labeled_row(parent, label_text, widget_factory):
            row = tk.Frame(parent, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            lbl = tk.Label(row, text=label_text, bg=_t("BG2"), fg=_t("TEXT2"),
                           font=FONT_LABEL, width=8, anchor="w")
            _tag(lbl, "bg2", "text2")
            lbl.pack(side="left")
            w = widget_factory(row)
            if w is not None:
                w.pack(side="left", fill="x", expand=True)
            return row

        def bal_factory(r):
            self._bal_entry = _entry(r, "10000", "ACCENT", w=14)
            return self._bal_entry
        labeled_row(sec_sim, "Bal $:", bal_factory)

        # Live-source indicator — shown only during live session
        self._sim_live_row = tk.Frame(sec_sim, bg=_t("BG2"))
        _tag(self._sim_live_row, "bg2")
        self._sim_live_row.pack(fill="x", padx=10, pady=(0, 2))
        self._sim_live_lbl = tk.Label(
            self._sim_live_row,
            text="⬤  Values pulled from MT5 account",
            bg=_t("BG2"), fg=_t("GREEN"),
            font=("Courier New", 7, "bold"), anchor="w",
        )
        _tag(self._sim_live_lbl, "bg2")
        self._sim_live_lbl.pack(anchor="w")
        self._sim_live_row.pack_forget()   # hidden until live connect

        _PEPPER_LEV = {
            "XAUUSD": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:300", "1:400", "1:500"],
            "BTCUSD": ["1:2",  "1:5",  "1:10"],
            "EURUSD": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:500"],
            "USDJPY": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:500"],
            "GBPUSD": ["1:10", "1:20", "1:50", "1:100", "1:200", "1:500"],
        }
        _PEPPER_LEV_DEFAULT = {
            "XAUUSD": "1:200",
            "BTCUSD": "1:5",
            "EURUSD": "1:100",
            "USDJPY": "1:100",
            "GBPUSD": "1:100",
        }

        self._lev_var  = tk.StringVar(value="1:100")
        self._lev_menu = None

        def _rebuild_lev_menu(sym: str):
            choices = _PEPPER_LEV.get(sym, _PEPPER_LEV["XAUUSD"])
            default = _PEPPER_LEV_DEFAULT.get(sym, "1:100")
            self._lev_var.set(default)
            if self._lev_menu is not None:
                menu = self._lev_menu["menu"]
                menu.delete(0, "end")
                for c in choices:
                    menu.add_command(label=c,
                                     command=lambda v=c: self._lev_var.set(v))

        self._rebuild_lev_menu = _rebuild_lev_menu

        def _lev_factory(r):
            init_sym     = self._symbol_var.get()
            init_choices = _PEPPER_LEV.get(init_sym, _PEPPER_LEV["XAUUSD"])
            om = _optmenu(r, self._lev_var, init_choices)
            self._lev_menu = om
            return om

        labeled_row(sec_sim, "Leverage:", _lev_factory)

        lev_note = tk.Label(sec_sim,
                            text="  Pepperstone: metals 1:200 · forex 1:500 · crypto 1:10",
                            bg=_t("BG2"), fg=_t("MUTED"), font=FONT_TINY, anchor="w")
        _tag(lev_note, "bg2", "muted")
        lev_note.pack(fill="x", padx=10, pady=(0, 2))

        self._tp_var = tk.StringVar(value="Trail")
        labeled_row(sec_sim, "TP target:", lambda r: _optmenu(r, self._tp_var,
                    ["Trail", "TP1", "TP2", "TP3"]))

        # ── WIN RATE ASSUMPTION ───────────────────────────────────────────────
        sec_wr, _ = accordion("WIN  RATE  ASSUMPTION", expanded=False)
        wr_row = tk.Frame(sec_wr, bg=_t("BG2"))
        _tag(wr_row, "bg2")
        wr_row.pack(fill="x", padx=10, pady=(4, 0))
        wr_lbl = tk.Label(wr_row, text="Assumed WR:", bg=_t("BG2"), fg=_t("TEXT2"),
                          font=FONT_LABEL)
        _tag(wr_lbl, "bg2", "text2")
        wr_lbl.pack(side="left")
        self._wr_var = tk.IntVar(value=55)
        self._wr_lbl = tk.Label(wr_row, text="55%", bg=_t("BG2"),
                                fg=_t("ACCENT2"), font=("Courier New", 10, "bold"), width=5)
        _tag(self._wr_lbl, "bg2", "accent2")
        self._wr_lbl.pack(side="right")
        wr_scale = tk.Scale(sec_wr, from_=30, to=80, resolution=5,
                            orient="horizontal", variable=self._wr_var,
                            bg=_t("BG2"), fg=_t("TEXT"), troughcolor=_t("BG3"),
                            highlightthickness=0, bd=0, showvalue=False, length=256,
                            command=lambda v: self._wr_lbl.config(text=f"{int(float(v))}%"))
        _tag(wr_scale, "scale_w")
        wr_scale.pack(padx=10, pady=(2, 4))

        # ── TRAILING STOP ─────────────────────────────────────────────────────
        sec_trail, _ = accordion("TRAILING  STOP  (pts)", expanded=False)
        for lbl_txt, attr, default, hint in [
            ("Gap:", "_trail_gap", "500", "distance"),
            ("Act:", "_trail_act", "100", "activation"),
        ]:
            row = tk.Frame(sec_trail, bg=_t("BG2"))
            _tag(row, "bg2")
            row.pack(fill="x", padx=10, pady=2)
            l = tk.Label(row, text=lbl_txt, bg=_t("BG2"), fg=_t("TEXT2"),
                         font=FONT_LABEL, width=8, anchor="w")
            _tag(l, "bg2", "text2")
            l.pack(side="left")
            e = _entry(row, default, "ACCENT2", w=7)
            e.pack(side="left")
            h = tk.Label(row, text=hint, bg=_t("BG2"), fg=_t("MUTED"), font=FONT_TINY)
            _tag(h, "bg2", "muted")
            h.pack(side="left", padx=4)
            setattr(self, attr, e)

        # ── LARGE ACCOUNT NOTE ────────────────────────────────────────────────
        sec_note, _ = accordion("LARGE  ACCOUNT  NOTE", expanded=False)
        note = (
            "Accounts > $1M:\n"
            "  • Check broker lot limits\n"
            "  • Use 0.25–0.5% risk\n"
            "  • Split across sub-accounts\n"
            "  • Lot sizing scales automatically"
        )
        note_lbl = tk.Label(sec_note, text=note, bg=_t("BG2"), fg=_t("MUTED"),
                            font=FONT_TINY, justify="left", wraplength=256,
                            padx=12, pady=4)
        _tag(note_lbl, "bg2", "muted")
        note_lbl.pack(anchor="w")

        self._status_var = tk.StringVar(value="IDLE")
        self._status_lbl = tk.Label(inner, textvariable=self._status_var,
                                    bg=_t("BG2"), fg=_t("MUTED"), font=FONT_LABEL)
        _tag(self._status_lbl, "bg2", "muted")
        self._status_lbl.pack(pady=8)

    # ─────────────────────────────────────────────────────────────────────────
    #  RIGHT PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_right(self, parent):
        rf = tk.Frame(parent, bg=_t("BG2"), width=230)
        _tag(rf, "bg2")
        rf.pack(side="right", fill="y", padx=(0, 10), pady=10)
        rf.pack_propagate(False)

        rc = tk.Canvas(rf, bg=_t("BG2"), highlightthickness=0)
        _tag(rc, "canvas_bg2")
        rsb = tk.Scrollbar(rf, orient="vertical", command=rc.yview)
        _tag(rsb, "scrollbar")
        self._right_inner = tk.Frame(rc, bg=_t("BG2"))
        _tag(self._right_inner, "bg2")
        self._right_inner.bind("<Configure>",
            lambda e: rc.configure(scrollregion=rc.bbox("all")))
        _right_win = rc.create_window((0, 0), window=self._right_inner, anchor="nw")
        rc.configure(yscrollcommand=rsb.set)
        rc.bind("<Configure>",
            lambda e: rc.itemconfigure(_right_win, width=e.width))
        rc.pack(side="left", fill="both", expand=True)
        rsb.pack(side="right", fill="y")

        def _on_mw(event):
            delta = -1 if (getattr(event, "num", 0) == 5 or
                           getattr(event, "delta", 1) < 0) else 1
            rc.yview_scroll(-delta, "units")
        for widget in (rc, self._right_inner):
            widget.bind("<MouseWheel>", _on_mw)
            widget.bind("<Button-4>",   _on_mw)
            widget.bind("<Button-5>",   _on_mw)

        inner = self._right_inner

        def accordion(title: str, expanded: bool = True):
            state  = {"open": expanded}
            header = tk.Frame(inner, bg=_t("BG3"), cursor="hand2")
            _tag(header, "bg3")
            header.pack(fill="x", padx=6, pady=(6, 0))

            arrow_lbl = tk.Label(
                header,
                text="▼" if expanded else "▶",
                bg=_t("BG3"), fg=_t("ACCENT"),
                font=("Courier New", 8, "bold"), padx=4,
            )
            _tag(arrow_lbl, "bg3", "accent")
            arrow_lbl.pack(side="left")

            title_lbl = tk.Label(
                header, text=title,
                bg=_t("BG3"), fg=_t("MUTED"),
                font=("Courier New", 8, "bold"),
            )
            _tag(title_lbl, "bg3", "muted")
            title_lbl.pack(side="left", pady=4)

            body = tk.Frame(inner, bg=_t("BG2"))
            _tag(body, "bg2")
            if expanded:
                body.pack(after=header, fill="x", padx=6, pady=(0, 2))
            else:
                body.pack_forget()

            def toggle(_evt=None, _body=body, _header=header, _arrow=arrow_lbl, _s=state):
                _s["open"] = not _s["open"]
                if _s["open"]:
                    _body.pack(after=_header, fill="x", padx=6, pady=(0, 2))
                    _arrow.config(text="▼")
                else:
                    _body.pack_forget()
                    _arrow.config(text="▶")
                inner.update_idletasks()
                rc.configure(scrollregion=rc.bbox("all"))

            for w in (header, arrow_lbl, title_lbl):
                w.bind("<Button-1>", toggle)

            return body, toggle

        def stat(parent, label, var, col=None, fs=18):
            f = tk.Frame(parent, bg=_t("BG3"))
            _tag(f, "stat_box")
            f.pack(fill="x", padx=10, pady=4)
            l1 = tk.Label(f, text=label, bg=_t("BG3"), fg=_t("MUTED"), font=FONT_TINY)
            _tag(l1, "stat_box", "muted")
            l1.pack(anchor="w", padx=8, pady=(5, 0))
            l2 = tk.Label(f, textvariable=var, bg=_t("BG3"),
                          fg=col or _t("TEXT"),
                          font=("Courier New", fs, "bold"))
            _tag(l2, "stat_box")
            l2.pack(anchor="w", padx=8, pady=(0, 5))
            return l2

        # ── SIGNAL STATS ──────────────────────────────────────────────────────
        sec_sig_stats, _ = accordion("SIGNAL  STATS", expanded=True)
        self._v_cycles  = tk.StringVar(value="0")
        self._v_signals = tk.StringVar(value="0")
        self._v_mode    = tk.StringVar(value="SCALP")
        stat(sec_sig_stats, "CYCLES SCANNED", self._v_cycles,  _t("ACCENT2"))
        stat(sec_sig_stats, "SIGNALS FIRED",  self._v_signals, _t("ACCENT"))
        stat(sec_sig_stats, "MODE",           self._v_mode,    _t("TEXT"), fs=14)

        # ── TRADE STATS ───────────────────────────────────────────────────────
        sec_trade_stats, _ = accordion("TRADE  STATS", expanded=True)
        self._v_trades = tk.StringVar(value="0")
        self._v_wr     = tk.StringVar(value="—")
        stat(sec_trade_stats, "REAL TRADES",  self._v_trades, _t("YELLOW"))
        stat(sec_trade_stats, "WIN RATE",     self._v_wr,     _t("GREEN"))

        # ── FUNDED DRAWDOWN ───────────────────────────────────────────────────
        sec_dd, _ = accordion("FUNDED  DRAWDOWN", expanded=True)
        self._funded_gauge_frame = tk.Frame(sec_dd, bg=_t("BG3"))
        _tag(self._funded_gauge_frame, "stat_box")
        self._funded_gauge_frame.pack(fill="x", padx=10, pady=4)

        self._v_daily_dd   = tk.StringVar(value="—")
        self._v_alltime_dd = tk.StringVar(value="—")
        self._v_dd_status  = tk.StringVar(value="OK")

        for lbl_txt, var, col in [
            ("DAILY DD",   self._v_daily_dd,   _t("YELLOW")),
            ("ALLTIME DD", self._v_alltime_dd,  _t("RED")),
            ("STATUS",     self._v_dd_status,   _t("GREEN")),
        ]:
            row = tk.Frame(self._funded_gauge_frame, bg=_t("BG3"))
            _tag(row, "stat_box")
            row.pack(fill="x", padx=8, pady=2)
            l1 = tk.Label(row, text=lbl_txt, bg=_t("BG3"), fg=_t("MUTED"),
                          font=FONT_TINY, width=12, anchor="w")
            _tag(l1, "stat_box", "muted")
            l1.pack(side="left")
            l2 = tk.Label(row, textvariable=var, bg=_t("BG3"),
                          fg=col, font=("Courier New", 9, "bold"))
            _tag(l2, "stat_box")
            l2.pack(side="left")

        # ── BACKTEST P&L ──────────────────────────────────────────────────────
        sec_pnl, _ = accordion("BACKTEST  P&L", expanded=True)
        self._v_start = tk.StringVar(value="—")
        self._v_final = tk.StringVar(value="—")
        self._v_pnl   = tk.StringVar(value="—")
        self._v_pct   = tk.StringVar(value="—")
        stat(sec_pnl, "START BAL",  self._v_start, _t("TEXT2"), fs=12)
        stat(sec_pnl, "FINAL BAL",  self._v_final, _t("ACCENT"), fs=15)
        stat(sec_pnl, "NET P&L",    self._v_pnl,   _t("GREEN"),  fs=15)
        stat(sec_pnl, "RETURN %",   self._v_pct,   _t("YELLOW"), fs=13)

        wl = tk.Frame(sec_pnl, bg=_t("BG3"))
        _tag(wl, "stat_box")
        wl.pack(fill="x", padx=10, pady=4)
        self._v_wins = tk.StringVar(value="0")
        self._v_loss = tk.StringVar(value="0")
        for col_idx, (lbl_txt, var, col) in enumerate([
            ("WINS",   self._v_wins, _t("GREEN")),
            ("LOSSES", self._v_loss, _t("RED")),
        ]):
            l1 = tk.Label(wl, text=lbl_txt, bg=_t("BG3"), fg=_t("MUTED"), font=FONT_TINY)
            _tag(l1, "stat_box", "muted")
            l1.grid(row=0, column=col_idx, padx=8, pady=(5, 0), sticky="w")
            l2 = tk.Label(wl, textvariable=var, bg=_t("BG3"), fg=col,
                          font=("Courier New", 15, "bold"))
            _tag(l2, "stat_box")
            l2.grid(row=1, column=col_idx, padx=8, pady=(0, 5), sticky="w")
        wl.columnconfigure(0, weight=1)
        wl.columnconfigure(1, weight=1)

        # ── LAST SIGNAL ───────────────────────────────────────────────────────
        sec_sig, _ = accordion("LAST  SIGNAL", expanded=True)
        self._last_box = tk.Frame(sec_sig, bg=_t("BG3"))
        _tag(self._last_box, "stat_box")
        self._last_box.pack(fill="x", padx=10, pady=4)
        self._last_lines = []
        for _ in range(9):
            lbl = tk.Label(self._last_box, text="", bg=_t("BG3"), fg=_t("TEXT2"),
                           font=FONT_TINY, anchor="w", justify="left", wraplength=200)
            _tag(lbl, "stat_box", "text2")
            lbl.pack(anchor="w", padx=6, pady=1)
            self._last_lines.append(lbl)

    # ─────────────────────────────────────────────────────────────────────────
    #  CENTER PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_center(self, parent):
        cf = tk.Frame(parent, bg=_t("BG"))
        _tag(cf, "bg")
        cf.pack(side="left", fill="both", expand=True, padx=10, pady=10)

        tab_bar = tk.Frame(cf, bg=_t("BG3"))
        _tag(tab_bar, "canvas_bg3")
        tab_bar.pack(fill="x")

        content = tk.Frame(cf, bg=_t("BG"))
        _tag(content, "bg")
        content.pack(fill="both", expand=True)

        self._feed_panel     = tk.Frame(content, bg=_t("BG"))
        _tag(self._feed_panel, "bg")
        self._chart_panel    = tk.Frame(content, bg=_t("BG"))
        _tag(self._chart_panel, "bg")
        self._position_panel = tk.Frame(content, bg=_t("BG"))
        _tag(self._position_panel, "bg")
        self._perf_panel_frame = tk.Frame(content, bg=_t("BG"))
        _tag(self._perf_panel_frame, "bg")

        self._feed = VirtualFeed(self._feed_panel)
        self._feed.pack(fill="both", expand=True)

        self._equity_chart = EquityChart(self._chart_panel)
        self._equity_chart.pack(fill="both", expand=True)

        self._pos_manager = PositionManager(self._position_panel)
        self._pos_manager.pack(fill="both", expand=True)

        self._perf_panel = PerformancePanel(self._perf_panel_frame)
        self._perf_panel.pack(fill="both", expand=True)

        # ── Live MT5 account stats bar (shown only in POSITIONS tab) ──────────
        self._acct_bar = tk.Frame(self._position_panel, bg=_t("BG3"), height=32)
        _tag(self._acct_bar, "canvas_bg3")
        self._acct_bar.pack(fill="x", side="bottom")
        self._acct_bar.pack_propagate(False)

        self._v_live_bal    = tk.StringVar(value="Balance: —")
        self._v_live_equity = tk.StringVar(value="Equity: —")
        self._v_live_margin = tk.StringVar(value="Margin: —")
        self._v_live_pnl    = tk.StringVar(value="Float P&L: —")
        for var, col in [
            (self._v_live_bal,    "TEXT"),
            (self._v_live_equity, "ACCENT"),
            (self._v_live_pnl,    "GREEN"),
            (self._v_live_margin, "TEXT2"),
        ]:
            lbl = tk.Label(self._acct_bar, textvariable=var,
                           bg=_t("BG3"), fg=_t(col),
                           font=("Courier New", 8, "bold"), padx=12)
            _tag(lbl, "canvas_bg3")
            lbl.pack(side="left", pady=6)

        all_panels   = [self._feed_panel, self._chart_panel, self._position_panel, self._perf_panel_frame]
        all_btns: list = []

        def switch(target_panel, active_btn):
            for p in all_panels:
                p.pack_forget()
            target_panel.pack(fill="both", expand=True)
            for b in all_btns:
                b.config(fg=_t("TEXT2"), bg=_t("BG3"))
            active_btn.config(fg=_t("ACCENT"), bg=_t("BORDER"))

        btn_feed  = tk.Button(tab_bar, text="SIGNAL FEED",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BORDER"), fg=_t("ACCENT"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_chart = tk.Button(tab_bar, text="EQUITY CHART",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BG3"), fg=_t("TEXT2"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_pos   = tk.Button(tab_bar, text="POSITIONS",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BG3"), fg=_t("TEXT2"),
                              relief="flat", pady=5, padx=14, cursor="hand2")
        btn_perf  = tk.Button(tab_bar, text="PERFORMANCE",
                              font=("Courier New", 9, "bold"),
                              bg=_t("BG3"), fg=_t("TEXT2"),
                              relief="flat", pady=5, padx=14, cursor="hand2")

        all_btns.extend([btn_feed, btn_chart, btn_pos, btn_perf])
        btn_feed.config( command=lambda: switch(self._feed_panel,       btn_feed))
        btn_chart.config(command=lambda: switch(self._chart_panel,      btn_chart))
        btn_pos.config(  command=lambda: switch(self._position_panel,   btn_pos))
        btn_perf.config( command=lambda: switch(self._perf_panel_frame, btn_perf))

        for b in all_btns:
            _tag(b, "btn_normal")
            b.pack(side="left")

        tab_sep = tk.Frame(tab_bar, bg=_t("BORDER"), height=1)
        _tag(tab_sep, "border_line")
        tab_sep.pack(side="bottom", fill="x")

        self._feed_panel.pack(fill="both", expand=True)

    # ─────────────────────────────────────────────────────────────────────────
    #  HELPERS
    # ─────────────────────────────────────────────────────────────────────────

    def _btn(self, parent, text, color, cmd):
        b = tk.Button(parent, text=text, command=cmd,
                      bg=_t("BG3"), fg=color,
                      activebackground=_t("BORDER"), activeforeground=color,
                      relief="flat", font=("Courier New", 9, "bold"),
                      pady=7, cursor="hand2",
                      highlightthickness=1, highlightbackground=_t("BORDER"))
        _tag(b, "btn_normal")
        b.bind("<Enter>", lambda e: b.config(bg=_t("BORDER")))
        b.bind("<Leave>", lambda e: b.config(bg=_t("BG3")))
        return b

    def _tick_clock(self):
        self._clock_var.set(datetime.now(NAIROBI_TZ).strftime("NBI  %Y-%m-%d  %H:%M:%S"))
        self.after(1000, self._tick_clock)

    def _tick_session(self):
        name, col_key = _current_session()
        self._session_var.set(f"◉  {name}")
        self._session_lbl.config(fg=_t(col_key))
        self.after(10_000, self._tick_session)

    def _open_broker_switcher(self):
        """Open the floating broker switcher dialog."""
        def _on_broker_change(profile):
            self._broker_name_lbl.config(text="", fg=profile.color)
            self._broker_btn.config(text="⚡ " + profile.name.upper(), bg=profile.color)
            self.title("QUANTER  //  " + profile.name.upper() + "  //  XAUUSD ICT·SMC")
            if getattr(self, "_is_live", False):
                import tkinter.messagebox as mb
                msg = ("Switched to " + profile.name + ".\n"
                       "Stop and restart the live session to reconnect "
                       "MT5 to the new terminal.")
                mb.showwarning("Broker Changed", msg, parent=self)
        open_broker_switcher(parent=self, on_change=_on_broker_change)
    def _cycle_session_mode(self):
        """
        Cycle through session modes: LONDON_NY → ALL_SESSIONS → 24HR → LONDON_NY …
        Applies to all 3 trading modes (swing, scalp, funded).

        LONDON_NY    — London/NY overlap only: 12:00–21:00 UTC (best quality, scalp default)
        ALL_SESSIONS — All major sessions: Mon–Fri 06:00–22:00 UTC
        24HR         — Full forex week, only weekend blocked
        """
        cycle = ["LONDON_NY", "ALL_SESSIONS", "24HR"]
        idx = cycle.index(self._session_mode) if self._session_mode in cycle else 0
        self._session_mode = cycle[(idx + 1) % len(cycle)]
        self._update_session_btn()

    def _update_session_btn(self):
        """Refresh the session mode button label and colour to match current mode."""
        mode = self._session_mode
        if mode == "LONDON_NY":
            self._sf_btn.config(
                text="LONDON/NY",
                bg=_t("GREEN"), fg=_t("BG"),
            )
        elif mode == "ALL_SESSIONS":
            self._sf_btn.config(
                text="ALL SESSIONS",
                bg=_t("ACCENT"), fg=_t("BG"),
            )
        else:  # 24HR
            self._sf_btn.config(
                text="24HR",
                bg=_t("YELLOW"), fg=_t("BG"),
            )

    def _switch_symbol(self, sym: str):
        self._symbol_var.set(sym)
        for s, btn in self._symbol_btns.items():
            active = (s == sym)
            btn.config(
                bg=_t("ACCENT") if active else _t("BG3"),
                fg=_t("BG")     if active else _t("TEXT2"),
            )
        self._subtitle_var.set(f"{sym}  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        self.title(f"QUANTER  //  {sym} ICT·SMC")
        if hasattr(self, "_rebuild_lev_menu"):
            self._rebuild_lev_menu(sym)

    def _on_mode_change(self):
        mode = self._mode.get()
        self._v_mode.set(mode.upper())
        if mode == "funded":
            self._funded_frame.pack(fill="x", padx=10, pady=2)
            self._risk_var.set(0.5)
            self._risk_lbl.config(text="0.50%")
        else:
            self._funded_frame.pack_forget()

    def _clear_bt_cache(self):
        from utils.backtester import Backtester
        Backtester.clear_cache()
        self._update_cache_label()
        self._set_status("Data cache cleared.", _t("MUTED"))

    def _on_fixed10_toggle(self):
        """Toggle Fixed Profit Target Mode on/off."""
        self._fixed10_var.set(not self._fixed10_var.get())
        is_on  = self._fixed10_var.get()
        target = self._profit_target_var.get().strip() or "10"
        self._fixed10_lbl.config(
            text=(f"◼  FIXED PROFIT TARGET MODE  ✓  (${target})" if is_on
                  else "◻  FIXED PROFIT TARGET MODE"),
            fg=_t("ACCENT2") if is_on else _t("MUTED"),
        )
        # Apply to executor if system is running
        try:
            if hasattr(self, "_system") and self._system:
                self._system.trade_executor.fixed_10_mode     = is_on
                self._system.trade_executor.profit_target_usd = self._get_profit_target_usd()
        except Exception:
            pass
        self._set_status(
            f"Fixed profit target mode {'ENABLED' if is_on else 'DISABLED'} "
            f"(${target} per trade).",
            _t("ACCENT2") if is_on else _t("MUTED"),
        )

    def _on_multipos_toggle(self):
        """Toggle allow-multiple-positions on/off."""
        self._multi_pos_var.set(not self._multi_pos_var.get())
        is_on = self._multi_pos_var.get()
        qty   = self._multi_pos_qty.get().strip() or "3"
        self._multi_pos_lbl.config(
            text=(f"◼  MULTI-POSITION  ✓  (max {qty})" if is_on
                  else "◻  MULTI-POSITION"),
            fg=_t("ACCENT2") if is_on else _t("MUTED"),
        )
        # Apply to executor if system is running
        try:
            if hasattr(self, "_system") and self._system:
                self._system.trade_executor.max_concurrent = self._get_max_concurrent()
        except Exception:
            pass
        self._set_status(
            f"Multi-position {'ENABLED (max ' + qty + ')' if is_on else 'DISABLED (single trade)'}.",
            _t("ACCENT2") if is_on else _t("MUTED"),
        )

    def _get_profit_target_usd(self) -> float:
        try:
            v = float(self._profit_target_var.get().strip())
            return max(1.0, v)
        except Exception:
            return 10.0

    def _get_max_concurrent(self) -> int:
        if not self._multi_pos_var.get():
            return 1   # single trade at a time (off = strictly sequential)
        try:
            v = int(self._multi_pos_qty.get().strip())
            return max(1, min(v, 20))
        except Exception:
            return 3

    def _reset_session_data(self):
        """Persist current session to disk then wipe in-memory state fresh."""
        self._save_session_to_disk()
        self._reset_stats()
        self._set_status("Session reset. Ready for new session.", _t("GREEN"))

    def _save_session_to_disk(self):
        """Append the current session snapshot to a JSONL log file."""
        import json, os
        snap  = self._session_store.snapshot()
        entry = {
            "saved_at":      datetime.now(NAIROBI_TZ).isoformat(),
            "start_balance": snap.get("start_balance"),
            "balance":       snap.get("balance"),
            "session_pnl":   snap.get("session_pnl"),
            "total_trades":  snap.get("total_trades"),
            "total_signals": snap.get("total_signals"),
            "win_rate_pct":  snap.get("win_rate_pct"),
            "max_dd_pct":    snap.get("max_dd_pct"),
            "daily_rows":    snap.get("daily_rows", []),
        }
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), active_profile().session_log_name())
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def _on_close(self):
        """Save session data then destroy the window."""
        try:
            self._stop_flag.set()   # stop any running threads
            self._save_session_to_disk()
        except Exception:
            pass
        self.destroy()

    def _update_cache_label(self):
        try:
            from utils.backtester import Backtester
            n = len(Backtester._data_cache)
            self._cache_lbl.config(
                text=f"Cache: {n} entr{'y' if n == 1 else 'ies'}"
            )
        except Exception:
            pass

    def _on_datasrc_change(self):
        if self._data_src.get() == "file":
            self._file_row.pack(fill="x", padx=10, pady=2)
        else:
            self._file_row.pack_forget()

    def _browse_data_dir(self):
        d = filedialog.askdirectory(title="Select data directory containing CSV/Parquet files")
        if d:
            self._data_dir_var.set(d)

    def _get_balance(self) -> float:
        try:
            return max(10.0, float(self._bal_entry.get().replace(",", "").strip()))
        except ValueError:
            return 10_000.0

    def _get_lev(self) -> int:
        try:
            return int(self._lev_var.get().split(":")[1])
        except (IndexError, ValueError):
            return 100

    def _get_trail_gap(self) -> int:
        try:
            return max(50, int(self._trail_gap.get().strip()))
        except ValueError:
            return 500

    def _get_trail_act(self) -> int:
        try:
            return max(0, int(self._trail_act.get().strip()))
        except ValueError:
            return 100

    def _get_config(self):
        from core.config import Config
        cfg = Config()
        cfg.SYMBOL                  = self._symbol_var.get()
        cfg.MODE                    = self._mode.get()
        cfg.RISK_PERCENT            = float(self._risk_var.get())
        cfg.TRAIL_DISTANCE_PTS      = self._get_trail_gap()
        cfg.TRAIL_ACTIVATE_PTS      = self._get_trail_act()
        # Sync GUI trail values into symbol_param so TradeExecutor uses them
        if hasattr(cfg, "SYMBOL_PARAMS") and isinstance(cfg.SYMBOL_PARAMS, dict):
            sym = cfg.SYMBOL
            if sym in cfg.SYMBOL_PARAMS:
                cfg.SYMBOL_PARAMS[sym]["TRAIL_GAP_PTS"] = self._get_trail_gap()
                cfg.SYMBOL_PARAMS[sym]["TRAIL_ACT_PTS"] = self._get_trail_act()
        # Fallback: patch symbol_param method if SYMBOL_PARAMS not directly editable
        _gap = self._get_trail_gap()
        _act = self._get_trail_act()
        _orig_sp = getattr(cfg, "symbol_param", None)
        if callable(_orig_sp):
            def _patched_sp(key, _orig=_orig_sp, gap=_gap, act=_act):
                if key == "TRAIL_GAP_PTS":
                    return gap
                if key == "TRAIL_ACT_PTS":
                    return act
                return _orig(key)
            cfg.symbol_param = _patched_sp
        cfg.SESSION_MODE = self._session_mode
        # Legacy alias for any code that still reads SESSION_FILTER_ENABLED
        cfg.SESSION_FILTER_ENABLED = (self._session_mode != "24HR")
        return cfg

    def _set_status(self, text: str, color: str = ""):
        self._status_var.set(text)
        self._status_lbl.config(fg=color or _t("MUTED"))

    def _set_running(self, running: bool):
        s_run  = "disabled" if running else "normal"
        s_stop = "normal"   if running else "disabled"
        self._btn_live.config(state=s_run)
        self._btn_bt.config(state=s_run)
        self._btn_stop.config(state=s_stop)

    def _stop(self):
        self._stop_flag.set()
        self._set_status("STOPPING…", _t("ACCENT"))

    def _on_run_done(self):
        self._set_running(False)
        n = len(self._results)
        t = sum(1 for r in self._results if r.get("signal") != "NO TRADE")
        self._set_status(f"DONE  {t} signals / {n} cycles", _t("GREEN"))

    def _reset_stats(self):
        self._is_live = False   # will be set True by _start_live after connect
        self._live_recorded_deals = set()
        self._results.clear()
        self._wins = self._losses = 0
        start = self._get_balance()
        self._start_bal        = start
        self._sim_balance      = start
        self._daily_start_bal  = start
        self._last_day_checked = None
        self._session_store.reset(start)
        self._feed.clear()
        self._equity_chart.reset(start)
        self._pos_manager.reset()
        self._v_cycles.set("0")
        self._v_signals.set("0")
        self._v_trades.set("0")
        self._v_wr.set("—")
        self._v_mode.set(self._mode.get().upper())
        self._v_start.set(f"${start:,.2f}")
        self._v_final.set("—")
        self._v_pnl.set("—")
        self._v_pct.set("—")
        self._v_wins.set("0")
        self._v_loss.set("0")
        self._v_daily_dd.set("—")
        self._v_alltime_dd.set("—")
        self._v_dd_status.set("OK")
        for lbl in self._last_lines:
            lbl.config(text="")

    def _update_pnl_display(self):
        pnl  = self._sim_balance - self._start_bal
        pct  = pnl / self._start_bal * 100 if self._start_bal else 0
        sign = "+" if pnl >= 0 else ""
        self._v_start.set(f"${self._start_bal:,.2f}")
        self._v_final.set(f"${self._sim_balance:,.2f}")
        self._v_pnl.set(f"{sign}${pnl:,.2f}")
        self._v_pct.set(f"{sign}{pct:.1f}%")

    def _update_funded_gauges(self, result_time=None):
        if self._mode.get() != "funded":
            return
        today = date.today()
        if result_time and hasattr(result_time, "date"):
            today = result_time.date() if callable(result_time.date) else result_time.date
        if self._last_day_checked != today:
            self._daily_start_bal  = self._sim_balance
            self._last_day_checked = today

        daily_dd   = (self._daily_start_bal  - self._sim_balance) / self._daily_start_bal  * 100
        alltime_dd = (self._start_bal         - self._sim_balance) / self._start_bal        * 100
        daily_dd   = max(0.0, daily_dd)
        alltime_dd = max(0.0, alltime_dd)

        self._v_daily_dd.set(f"{daily_dd:.2f}%  / 5%")
        self._v_alltime_dd.set(f"{alltime_dd:.2f}%  / 10%")

        if daily_dd >= 4.5 or alltime_dd >= 9.5:
            self._v_dd_status.set("⚠ LIMIT HIT")
        elif daily_dd >= 3.0 or alltime_dd >= 7.0:
            self._v_dd_status.set("CAUTION")
        else:
            self._v_dd_status.set("OK")

    # ─────────────────────────────────────────────────────────────────────────
    #  P&L SIMULATION
    # ─────────────────────────────────────────────────────────────────────────

    def _calc_pnl(self, r: dict) -> Optional[float]:
        trail_pts = r.get("trail_pnl_pts")
        entry     = r.get("entry")
        sl        = r.get("stop_loss")

        # ── Backtest / trail-simulated path ───────────────────────────────────
        # When trail_pnl_pts is present the backtester ran a real price replay.
        # Convert points directly to USD using the risk-dollar amount and the
        # SL distance (trail gap == initial SL distance).
        if trail_pts is not None and entry and sl:
            sl_pts = abs(entry - sl) / 0.01
            if sl_pts > 0:
                risk = self._sim_balance * (float(self._risk_var.get()) / 100.0)
                return round(risk * (trail_pts / sl_pts), 2)

        # ── Live / no-trail path — use TP target + assumed win rate ──────────
        tp_key = {"Trail": "tp1", "TP1": "tp1", "TP2": "tp2", "TP3": "tp3"}.get(
            self._tp_var.get(), "tp1")
        tp = r.get(tp_key)
        if not (entry and sl and tp):
            return None
        sl_d = abs(entry - sl)
        if sl_d == 0:
            return None
        risk   = self._sim_balance * (float(self._risk_var.get()) / 100.0)
        r_mult = abs(entry - tp) / sl_d
        won    = random.random() < (self._wr_var.get() / 100.0)
        return round(risk * r_mult, 2) if won else round(-risk, 2)

    def _process_result(self, r: dict):
        self._results.append(r)
        sig = r.get("signal")   # assign FIRST — used throughout this method

        # ── SL = trail gap distance from entry ────────────────────────────────
        if sig in ("BUY", "SELL") and r.get("entry"):
            try:
                trail_gap   = self._get_trail_gap()
                _POINT      = {"XAUUSD": 0.01, "BTCUSD": 1.0,
                               "EURUSD": 0.00001, "USDJPY": 0.001, "GBPUSD": 0.00001}
                point       = _POINT.get(self._symbol_var.get(), 0.01)
                gap_dist    = trail_gap * point
                entry_price = float(r["entry"])
                if sig == "BUY":
                    r = dict(r, stop_loss=round(entry_price - gap_dist, 3))
                else:
                    r = dict(r, stop_loss=round(entry_price + gap_dist, 3))
            except Exception:
                pass

        # Signal feed: ALL cycles go to the feed
        self._feed.add_row(r)

        # ── Opposing-signal exit rule ──────────────────────────────────────────
        if sig in ("BUY", "SELL") and self._is_live:
            try:
                if hasattr(self, "_system") and self._system:
                    closed = self._system.trade_executor.notify_signal(sig)
                    for ticket in closed:
                        self._set_status(
                            f"OPP-EXIT: #{ticket} closed (opp rule)",
                            _t("YELLOW"),
                        )
            except Exception:
                pass
        n   = len(self._results)
        # _v_signals counts BUY/SELL signals detected (fired by engine)
        # _v_trades  counts real executed MT5 trades (updated by mt5_deals in live)
        #            or simulated backtest trades (updated here when not live)
        s   = sum(1 for x in self._results if x.get("signal") in ("BUY", "SELL"))

        if n % 10 == 0 or sig in ("BUY", "SELL"):
            self._v_cycles.set(str(n))
            self._v_signals.set(str(s))
            if not self._is_live:
                # In live mode, _v_trades is updated only by mt5_deals (real trades)
                real_trades = self._wins + self._losses
                self._v_trades.set(str(real_trades))

        pnl_for_store: Optional[float] = None

        if sig in ("BUY", "SELL"):
            # ── Update "Last Signal" box always (signal info, not trade info) ──
            def fmt(key, dec=3):
                v = r.get(key)
                return f"{v:.{dec}f}" if v else "—"
            t_str = r.get("time", "")
            if hasattr(t_str, "strftime"):
                t_str = t_str.strftime("%m-%d %H:%M")
            sig_col = _t("GREEN") if sig == "BUY" else _t("RED")
            rows = [
                ("SIGNAL",    sig,               sig_col),
                ("TIME",      str(t_str),        _t("TEXT2")),
                ("ENTRY",     fmt("entry"),       _t("TEXT")),
                ("STOP LOSS", fmt("stop_loss"),   _t("RED")),
                ("TP 1",      fmt("tp1"),         _t("GREEN")),
                ("TP 2",      fmt("tp2"),         _t("GREEN")),
                ("TP 3",      fmt("tp3"),         _t("GREEN")),
                ("LOTS",      fmt("lot_size", 2), _t("ACCENT")),
                ("REASON",    str(r.get("reason", ""))[:55], _t("MUTED")),
            ]
            for i, (k, v, c) in enumerate(rows):
                self._last_lines[i].config(text=f"{k:<9} {v}", fg=c)

            # ── Backtest only: simulate P&L, update equity, add to positions ──
            # In live mode, real trade data arrives via mt5_deals / mt5_account.
            # Mixing simulated P&L with live signals causes the phantom equity
            # spike and fake position rows you see in the screenshots.
            if not self._is_live:
                pnl = self._calc_pnl(r)
                if pnl is not None:
                    pnl_for_store = pnl
                    self._sim_balance += pnl

                    ts_raw = r.get("time")
                    if isinstance(ts_raw, datetime):
                        ts_push = ts_raw
                    elif isinstance(ts_raw, str):
                        try:
                            ts_push = datetime.fromisoformat(ts_raw).replace(tzinfo=NAIROBI_TZ)
                        except Exception:
                            ts_push = None
                    else:
                        ts_push = None

                    # Equity chart — trade-triggered updates only
                    self._equity_chart.push(self._sim_balance, ts_push)

                    if pnl > 0:
                        self._wins += 1
                    else:
                        self._losses += 1
                    total = self._wins + self._losses
                    self._v_wr.set(f"{self._wins/total*100:.0f}%")
                    self._v_wins.set(str(self._wins))
                    self._v_loss.set(str(self._losses))
                    self._update_pnl_display()
                    self._update_funded_gauges(result_time=r.get("time"))

                    trail_exit_price = r.get("trail_exit")
                    trail_pts        = r.get("trail_pnl_pts")

                    # Status derived from trail replay outcome, not random draw
                    if trail_pts is not None:
                        trade_status = "TP HIT" if trail_pts >= 0 else "SL HIT"
                    else:
                        trade_status = "TP HIT" if pnl > 0 else "SL HIT"

                    # Positions panel: only backtest-simulated trades
                    self._pos_manager.add_bt_position({
                        "symbol":        r.get("symbol", self._symbol_var.get()),
                        "direction":     sig,
                        "entry":         r.get("entry"),
                        "sl":            r.get("stop_loss"),
                        "tp1":           r.get("tp1"),
                        "tp2":           r.get("tp2"),
                        "tp3":           r.get("tp3"),
                        "lots":          r.get("lot_size"),
                        "open_time":     r.get("time"),
                        "pnl":           pnl,
                        "trail_exit":    trail_exit_price,
                        "trail_pnl_pts": trail_pts,
                        "status":        trade_status,
                    })

        # ── Feed session store (all cycles — for gate kill tracking) ──────────
        ts_obj = r.get("time")
        if not isinstance(ts_obj, datetime):
            ts_obj = datetime.now(NAIROBI_TZ)
        elif ts_obj.tzinfo is None:
            ts_obj = ts_obj.replace(tzinfo=NAIROBI_TZ)

        self._session_store.record_cycle(
            ts          = ts_obj,
            signal      = sig or "NO TRADE",
            pnl_usd     = pnl_for_store,   # None for no-trade cycles
            new_balance = self._sim_balance,
            kill_gate   = r.get("kill_gate"),
        )

    # ─────────────────────────────────────────────────────────────────────────
    #  QUEUE POLLING
    # ─────────────────────────────────────────────────────────────────────────

    def _poll_queue(self):
        processed = 0
        try:
            while processed < POLL_BATCH_SIZE:
                msg  = self._q.get_nowait()
                kind = msg.get("kind")

                if kind == "batch":
                    for r in msg["data"]:
                        self._process_result(r)
                        processed += 1
                        if processed >= POLL_BATCH_SIZE:
                            rest = msg["data"][processed:]
                            if rest:
                                self._q.put({"kind": "batch", "data": rest})
                            break

                elif kind == "result":
                    self._process_result(msg["data"])
                    processed += 1

                elif kind == "status":
                    self._set_status(msg["text"], msg.get("color", ""))

                elif kind == "mt5_account":
                    d = msg["data"]
                    bal    = d.get("balance",  0.0)
                    eq     = d.get("equity",   0.0)
                    margin = d.get("margin",   0.0)
                    flt    = d.get("float_pnl", 0.0)
                    self._v_live_bal.set(   f"Balance  ${bal:,.2f}")
                    self._v_live_equity.set(f"Equity   ${eq:,.2f}")
                    self._v_live_margin.set(f"Margin   ${margin:,.2f}")
                    self._v_live_pnl.set(   f"Float P&L  {'+'if flt>=0 else ''}${flt:,.2f}")
                    self._equity_chart.push(eq, datetime.now(NAIROBI_TZ))
                    self._v_final.set(f"${eq:,.2f}")

                elif kind == "mt5_deals":
                    d = msg["data"]
                    wins   = d.get("wins",    0)
                    losses = d.get("losses",  0)
                    net    = d.get("net_pnl", 0.0)
                    bal    = d.get("balance",  self._start_bal)
                    deals  = d.get("deals",   [])   # list of {profit, time} dicts
                    total  = wins + losses
                    self._wins   = wins
                    self._losses = losses
                    self._v_wins.set(str(wins))
                    self._v_loss.set(str(losses))
                    self._v_trades.set(str(total))   # real MT5 executed trades only
                    if total > 0:
                        self._v_wr.set(f"{wins/total*100:.0f}%")
                    sign = "+" if net >= 0 else ""
                    self._v_pnl.set(f"{sign}${net:,.2f}")
                    pct = net / self._start_bal * 100 if self._start_bal else 0
                    self._v_pct.set(f"{'+'if pct>=0 else ''}{pct:.1f}%")
                    self._sim_balance = bal
                    self._update_funded_gauges()

                    # Feed each NEW closed deal into session_store so Performance
                    # panel equity curve, drawdown, and daily table are real.
                    # _acct_poll sends cumulative deals every 3s — deduplicate.
                    for deal in deals:
                        ticket = deal.get("ticket")
                        if ticket and ticket in self._live_recorded_deals:
                            continue
                        if ticket:
                            self._live_recorded_deals.add(ticket)
                        deal_pnl  = deal.get("profit", 0.0)
                        deal_time = deal.get("time")
                        if not isinstance(deal_time, datetime):
                            deal_time = datetime.now(NAIROBI_TZ)
                        elif deal_time.tzinfo is None:
                            deal_time = deal_time.replace(tzinfo=NAIROBI_TZ)
                        sig_str = "BUY" if deal.get("type", 1) == 0 else "SELL"
                        self._session_store.record_cycle(
                            ts          = deal_time,
                            signal      = sig_str,
                            pnl_usd     = deal_pnl,
                            new_balance = bal,
                            kill_gate   = None,
                        )

                elif kind == "mt5_refresh_positions":
                    try:
                        self._pos_manager._fetch_mt5_positions()
                    except Exception:
                        pass

                elif kind == "done":
                    self._on_run_done()
                    break

        except queue.Empty:
            pass

        # Refresh performance panel every poll cycle
        try:
            self._perf_panel.refresh(self._session_store.snapshot())
        except Exception:
            pass

        self.after(150, self._poll_queue)

    # ─────────────────────────────────────────────────────────────────────────
    #  LIVE MODE
    # ─────────────────────────────────────────────────────────────────────────

    def _start_live(self):
        self._reset_stats()
        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("CONNECTING…", _t("ACCENT2"))

        cfg    = self._get_config()
        autoex = self._autoex.get()
        q      = self._q
        stop   = self._stop_flag

        def run():
            try:
                from system import ICTSMCSystem
                import MetaTrader5 as mt5
                system = ICTSMCSystem(cfg, auto_execute=autoex)
                # Store reference for opp-exit rule and profit/multipos toggles
                self._system = system
                # Apply current Fixed Profit Target and Multi-Position state
                system.trade_executor.fixed_10_mode     = self._fixed10_var.get()
                system.trade_executor.profit_target_usd = self._get_profit_target_usd()
                system.trade_executor.max_concurrent    = self._get_max_concurrent()
                if not system.data_provider.connect():
                    q.put({"kind": "status", "text": "MT5 CONNECT FAILED", "color": _t("RED")})
                    return

                # ── Populate balance & leverage from live MT5 account ─────────
                try:
                    acct = mt5.account_info()
                    if acct:
                        live_bal = float(acct.balance)
                        live_lev = int(acct.leverage)
                        # Push to GUI fields from the main thread via after()
                        def _sync_acct_fields(bal=live_bal, lev=live_lev):
                            try:
                                self._bal_entry.config(state="normal")
                                self._bal_entry.delete(0, "end")
                                self._bal_entry.insert(0, f"{bal:,.2f}")
                                # Match leverage to nearest option in menu, or set as-is
                                lev_str = f"1:{lev}"
                                menu    = self._lev_menu
                                if menu:
                                    opts = [menu["menu"].entrycget(i, "label")
                                            for i in range(menu["menu"].index("end") + 1)]
                                    if lev_str not in opts:
                                        # Add the broker's actual leverage to menu
                                        menu["menu"].add_command(
                                            label=lev_str,
                                            command=lambda v=lev_str: self._lev_var.set(v))
                                self._lev_var.set(lev_str)
                                # Update start balance tracking
                                self._start_bal       = live_bal
                                self._sim_balance     = live_bal
                                self._daily_start_bal = live_bal
                                self._session_store.reset(live_bal)
                                self._equity_chart.reset(live_bal)
                                self._v_start.set(f"${live_bal:,.2f}")
                                # Open SIMULATION PARAMETERS if currently collapsed,
                                # and show the "pulled from MT5" badge
                                if not self._sim_params_open:
                                    self._sim_accordion_toggle()
                                self._sim_live_row.pack(fill="x", padx=10, pady=(0, 2))
                            except Exception:
                                pass
                        self.after(0, _sync_acct_fields)
                except Exception:
                    pass
                q.put({"kind": "status", "text": "LIVE  SCANNING…", "color": _t("GREEN")})
                self.after(0, lambda: setattr(self, "_is_live", True))

                self._pos_manager.set_mode(live=True, config=cfg)

                _session_start = datetime.now(UTC_TZ).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )

                def _acct_poll():
                    while not stop.is_set():
                        try:
                            info = mt5.account_info()
                            if info:
                                positions = mt5.positions_get() or []
                                float_pnl = sum(p.profit for p in positions)
                                q.put({"kind": "mt5_account", "data": {
                                    "balance":   float(info.balance),
                                    "equity":    float(info.equity),
                                    "margin":    float(info.margin),
                                    "float_pnl": float(float_pnl),
                                }})

                            deals = mt5.history_deals_get(
                                _session_start,
                                datetime.now(UTC_TZ)
                            )
                            if deals:
                                magic_val = cfg.MAGIC
                                session_deals = [
                                    d for d in deals
                                    if d.magic == magic_val
                                    and d.entry == mt5.DEAL_ENTRY_OUT
                                ]
                                wins   = sum(1 for d in session_deals if d.profit > 0)
                                losses = sum(1 for d in session_deals if d.profit <= 0)
                                net    = sum(d.profit for d in session_deals)
                                if session_deals:
                                    q.put({"kind": "mt5_deals", "data": {
                                        "wins":    wins,
                                        "losses":  losses,
                                        "net_pnl": net,
                                        "balance": float(info.balance) if info else 0.0,
                                        # Pass per-deal detail so Performance panel
                                        # can build a real equity curve from actual trades
                                        "deals": [
                                            {
                                                "ticket": int(d.order),
                                                "profit": float(d.profit),
                                                "time":   datetime.fromtimestamp(
                                                              d.time, tz=NAIROBI_TZ),
                                                "type":   d.type,
                                            }
                                            for d in session_deals
                                        ],
                                    }})

                            q.put({"kind": "mt5_refresh_positions"})
                        except Exception:
                            pass
                        stop.wait(3.0)

                acct_thread = threading.Thread(target=_acct_poll, daemon=True,
                                               name="MT5AccountPoller")
                acct_thread.start()

                while not stop.is_set():
                    try:
                        signal, telem = system.run_cycle()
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
                            "kill_gate":     telem.kill_label,
                        }})
                    except Exception as exc:
                        q.put({"kind": "status", "text": f"ERR: {exc}", "color": _t("RED")})
                    for _ in range(cfg.LOOP_INTERVAL * 2):
                        if stop.is_set(): break
                        time.sleep(0.5)

                self._is_live = False
                self._pos_manager.set_mode(live=False)
                try:
                    self._sim_live_row.pack_forget()
                except Exception:
                    pass
                system.data_provider.disconnect()
            except Exception as exc:
                q.put({"kind": "status", "text": f"ERROR: {exc}", "color": _t("RED")})
            finally:
                q.put({"kind": "done"})

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()

    # ─────────────────────────────────────────────────────────────────────────
    #  BACKTEST MODE
    # ─────────────────────────────────────────────────────────────────────────

    def _start_backtest(self):
        self._reset_stats()
        try:
            start = datetime.strptime(self._bt_start.get().strip(), "%Y-%m-%d")
            end   = datetime.strptime(self._bt_end.get().strip(),   "%Y-%m-%d")
        except ValueError:
            self._set_status("BAD DATE FORMAT", _t("RED"))
            return

        data_src = self._data_src.get()
        data_dir = self._data_dir_var.get().strip() if data_src == "file" else None
        if data_src == "file" and not data_dir:
            self._set_status("SELECT A DATA DIRECTORY FIRST", _t("RED"))
            return

        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("LOADING HISTORY…", _t("ACCENT2"))

        cfg      = self._get_config()
        sim_bal  = self._get_balance()
        leverage = self._get_lev()
        q        = self._q
        stop     = self._stop_flag

        def run():
            try:
                from utils.backtester import Backtester
                bt = Backtester(cfg, sim_balance=sim_bal, leverage=leverage,
                                data_dir=data_dir)
                q.put({"kind": "status", "text": "RUNNING BACKTEST…", "color": _t("ACCENT2")})
                results = bt.run_backtest(start, end)
                if stop.is_set():
                    return
                payload = [{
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
                    "kill_gate":     r.get("kill_gate", ""),
                } for r in results]
                q.put({"kind": "batch", "data": payload})
            except Exception as exc:
                q.put({"kind": "status", "text": f"ERROR: {exc}", "color": _t("RED")})
            finally:
                q.put({"kind": "done"})
                self.after(0, self._update_cache_label)

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()