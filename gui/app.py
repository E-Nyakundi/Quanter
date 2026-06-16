"""
gui/app.py
==========
QuanterApp — top-level QMainWindow and orchestrator.

Responsibilities
----------------
- Build the three-panel layout (left controls, centre tabs, right stats)
- Own the inter-thread queue and _poll_queue timer
- Handle _start_live / _start_backtest / _stop
- Delegate rendering to VirtualFeed, EquityChart, PositionManager, PerformancePanel
"""

from __future__ import annotations

import calendar
import json
import os
import queue
import random
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from PyQt6.QtCore import Qt, QTimer, QSize
from PyQt6.QtGui import QFont, QColor
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
    QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPushButton, QRadioButton,
    QScrollArea, QScrollBar, QSizePolicy, QSlider, QSplitter,
    QStackedWidget, QStatusBar, QToolButton, QVBoxLayout, QWidget,
    QGridLayout, QSpinBox, QCalendarWidget,
)

from gui.theme import (
    THEMES, T, _t, apply_theme, apply_qt_stylesheet, build_stylesheet,
    FONT_MONO, qfont,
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
POLL_INTERVAL_MS = 150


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

class _DatePicker(QDialog):
    """
    Compact calendar date-picker dialog.
    Clicking a day emits a date string YYYY-MM-DD to the connected QLineEdit.
    """
    MONTHS = ["Jan","Feb","Mar","Apr","May","Jun",
              "Jul","Aug","Sep","Oct","Nov","Dec"]

    def __init__(self, parent: QWidget, initial: date, on_pick):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setStyleSheet(f"background:{_t('BG3')};color:{_t('TEXT')};")
        self._on_pick = on_pick
        self._year  = initial.year
        self._month = initial.month
        self._day   = initial.day
        self._build()

    def _build(self):
        # Remove any existing layout
        old = self.layout()
        if old:
            QWidget().setLayout(old)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        # ── Nav row ──────────────────────────────────────────────────────────
        nav = QHBoxLayout()
        nav.setSpacing(4)

        prev_btn = QPushButton("◀")
        prev_btn.setFixedWidth(28)
        prev_btn.setStyleSheet(f"background:{_t('BG3')};color:{_t('ACCENT')};border:none;")
        prev_btn.clicked.connect(self._prev)
        nav.addWidget(prev_btn)

        self._month_combo = QComboBox()
        self._month_combo.addItems(self.MONTHS)
        self._month_combo.setCurrentIndex(self._month - 1)
        self._month_combo.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('TEXT')};border:1px solid {_t('BORDER')};")
        self._month_combo.currentIndexChanged.connect(
            lambda i: self._set_month(i + 1))
        nav.addWidget(self._month_combo)

        self._year_spin = QSpinBox()
        self._year_spin.setRange(2000, 2099)
        self._year_spin.setValue(self._year)
        self._year_spin.setFixedWidth(62)
        self._year_spin.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('ACCENT')};border:1px solid {_t('BORDER')};")
        self._year_spin.valueChanged.connect(self._set_year)
        nav.addWidget(self._year_spin)

        next_btn = QPushButton("▶")
        next_btn.setFixedWidth(28)
        next_btn.setStyleSheet(f"background:{_t('BG3')};color:{_t('ACCENT')};border:none;")
        next_btn.clicked.connect(self._next)
        nav.addWidget(next_btn)
        root.addLayout(nav)

        # ── Day headers ───────────────────────────────────────────────────────
        grid = QGridLayout()
        grid.setSpacing(1)
        for c, d in enumerate(["Mo","Tu","We","Th","Fr","Sa","Su"]):
            lbl = QLabel(d)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(f"color:{_t('MUTED')};font-size:7pt;")
            grid.addWidget(lbl, 0, c)

        today = date.today()
        for r, week in enumerate(calendar.monthcalendar(self._year, self._month), 1):
            for c, day in enumerate(week):
                if day == 0:
                    grid.addWidget(QLabel(""), r, c)
                    continue
                is_sel   = (day == self._day)
                is_today = (day == today.day and
                            self._month == today.month and
                            self._year  == today.year)
                btn = QPushButton(str(day))
                btn.setFixedSize(28, 22)
                if is_sel:
                    style = f"background:{_t('ACCENT')};color:{_t('BG')};border:none;font-size:7pt;"
                elif is_today:
                    style = f"background:{_t('BG2')};color:{_t('ACCENT')};border:none;font-size:7pt;"
                else:
                    style = f"background:{_t('BG3')};color:{_t('TEXT')};border:none;font-size:7pt;"
                btn.setStyleSheet(style)
                btn.clicked.connect(lambda _checked, d=day: self._pick(d))
                grid.addWidget(btn, r, c)
        root.addLayout(grid)

        # ── Today shortcut ────────────────────────────────────────────────────
        today_btn = QPushButton("Today")
        today_btn.setStyleSheet(
            f"background:{_t('BG2')};color:{_t('ACCENT2')};border:none;padding:3px;font-size:8pt;")
        today_btn.clicked.connect(self._pick_today)
        root.addWidget(today_btn)

    def _set_month(self, m: int):
        self._month = m
        self._day = min(self._day, calendar.monthrange(self._year, self._month)[1])
        self._build()

    def _set_year(self, y: int):
        self._year = y
        self._day  = min(self._day, calendar.monthrange(self._year, self._month)[1])
        self._build()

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
        self._day = day
        self._on_pick(f"{self._year}-{self._month:02d}-{day:02d}")
        self.accept()

    def _pick_today(self):
        t = date.today()
        self._on_pick(t.strftime("%Y-%m-%d"))
        self.accept()


def _date_entry(parent: QWidget, initial: str, on_change=None) -> QWidget:
    """
    Date entry widget: editable QLineEdit + 📅 button that opens _DatePicker.
    Returns a QWidget container. Call .get_date() for current value string.
    """
    today_str = date.today().strftime("%Y-%m-%d")
    try:
        datetime.strptime(initial, "%Y-%m-%d")
    except ValueError:
        initial = today_str

    frame = QWidget(parent)
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)

    edit = QLineEdit(initial)
    edit.setFixedWidth(90)
    edit.setFont(qfont(9))
    edit.setStyleSheet(
        f"background:{_t('BG3')};color:{_t('TEXT')};border:1px solid {_t('BORDER')};"
        f"padding:2px 4px;")
    if on_change:
        edit.textChanged.connect(on_change)
    layout.addWidget(edit)

    def _open():
        try:
            current = datetime.strptime(edit.text().strip(), "%Y-%m-%d").date()
        except ValueError:
            current = date.today()
        def _set(s):
            edit.setText(s)
        picker = _DatePicker(frame, current, _set)
        picker.move(frame.mapToGlobal(frame.rect().bottomLeft()))
        picker.exec()

    cal_btn = QPushButton("📅")
    cal_btn.setFixedSize(28, 24)
    cal_btn.setStyleSheet(
        f"background:{_t('BG3')};color:{_t('ACCENT')};border:none;font-size:10pt;")
    cal_btn.clicked.connect(_open)
    layout.addWidget(cal_btn)

    frame.get_date = lambda: edit.text()
    frame._edit    = edit
    return frame


# ─────────────────────────────────────────────────────────────────────────────
#  HELPER WIDGETS
# ─────────────────────────────────────────────────────────────────────────────

def _section_header(title: str) -> QLabel:
    lbl = QLabel(title)
    lbl.setFont(qfont(8, bold=True))
    lbl.setStyleSheet(
        f"background:{_t('BG3')};color:{_t('MUTED')};"
        f"padding:4px 8px;letter-spacing:1px;")
    lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return lbl


def _stat_box(label: str, color_key: str = "TEXT", font_size: int = 18) -> tuple:
    """Returns (container QFrame, value QLabel)."""
    frame = QFrame()
    frame.setStyleSheet(f"background:{_t('BG3')};border-radius:2px;")
    v = QVBoxLayout(frame)
    v.setContentsMargins(8, 5, 8, 5)
    v.setSpacing(0)
    title_lbl = QLabel(label)
    title_lbl.setFont(qfont(7))
    title_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
    val_lbl = QLabel("—")
    val_lbl.setFont(qfont(font_size, bold=True))
    val_lbl.setStyleSheet(f"color:{_t(color_key)};background:transparent;")
    v.addWidget(title_lbl)
    v.addWidget(val_lbl)
    return frame, val_lbl


# ─────────────────────────────────────────────────────────────────────────────
#  ACCORDION SECTION
# ─────────────────────────────────────────────────────────────────────────────

class _Accordion(QWidget):
    """Collapsible section with a header toggle button and a body widget."""

    def __init__(self, title: str, expanded: bool = True, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._expanded = expanded

        hdr = QPushButton(("▼ " if expanded else "▶ ") + title)
        hdr.setFont(qfont(8, bold=True))
        hdr.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('MUTED')};"
            f"border:none;text-align:left;padding:4px 8px;")
        hdr.clicked.connect(self._toggle)
        root.addWidget(hdr)
        self._hdr = hdr

        self._body = QWidget()
        self._body.setStyleSheet(f"background:{_t('BG2')};")
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        root.addWidget(self._body)
        self._body_layout = body_layout

        if not expanded:
            self._body.hide()

    def body_layout(self) -> QVBoxLayout:
        return self._body_layout

    def add_widget(self, w: QWidget):
        self._body_layout.addWidget(w)

    def _toggle(self):
        self._expanded = not self._expanded
        self._body.setVisible(self._expanded)
        self._hdr.setText(("▼ " if self._expanded else "▶ ") + self._hdr.text()[2:])


# ─────────────────────────────────────────────────────────────────────────────
#  QUANTER APP
# ─────────────────────────────────────────────────────────────────────────────

class QuanterApp(QMainWindow):
    def __init__(self):
        super().__init__()
        _bp = active_profile()
        self.setWindowTitle(f"QUANTER  //  {_bp.name.upper()}  //  XAUUSD ICT·SMC")
        self.resize(1420, 840)
        self.setMinimumSize(1080, 660)

        # Apply Qt stylesheet from theme
        apply_qt_stylesheet(QApplication.instance(), "Dark")

        self._q           = queue.Queue()
        self._run_thread: Optional[threading.Thread] = None
        self._stop_flag   = threading.Event()
        self._is_live     = False
        self._live_recorded_deals: set = set()

        self._results:    List[dict] = []
        self._wins        = 0
        self._losses      = 0
        self._sim_balance = 10_000.0
        self._start_bal   = 10_000.0
        # Tracks open backtest "slots" so incoming signals while in a trade
        # are ignored for P&L / positions / equity.
        self._bt_open_trades: int = 0

        self._session_store = SessionStore(start_balance=10_000.0)
        self._daily_start_bal  = 10_000.0
        self._last_day_checked: Optional[date] = None

        self._current_theme = "Dark"
        self._symbol        = "XAUUSD"
        self._session_mode  = "LONDON_NY"

        self._build_ui()

        # Restore persisted UI settings (session mode, sliders, balance, etc.)
        self._load_ui_settings()

        # Poll timer (replaces Tkinter after())
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_queue)
        self._poll_timer.start(POLL_INTERVAL_MS)

        # Clock timer
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._clock_timer.start(1000)

        # Session badge timer
        self._session_timer = QTimer(self)
        self._session_timer.timeout.connect(self._tick_session)
        self._session_timer.start(10_000)
        self._tick_clock()
        self._tick_session()

        # Local store status
        QTimer.singleShot(500, self._refresh_local_store_label)
        self._start_local_auto_sync()

    def closeEvent(self, event):
        try:
            self._stop_flag.set()
            self._save_ui_settings()
            self._save_session_to_disk()
        except Exception:
            pass
        event.accept()

    # ─────────────────────────────────────────────────────────────────────────
    #  UI SKELETON
    # ─────────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_v = QVBoxLayout(central)
        main_v.setContentsMargins(0, 0, 0, 0)
        main_v.setSpacing(0)

        # ── Top bar ───────────────────────────────────────────────────────────
        top = QWidget()
        top.setFixedHeight(46)
        top.setStyleSheet(f"background:{_t('BG')};")
        top_h = QHBoxLayout(top)
        top_h.setContentsMargins(0, 0, 0, 0)
        top_h.setSpacing(0)

        title_lbl = QLabel("◈ QUANTER")
        title_lbl.setFont(qfont(15, bold=True))
        title_lbl.setStyleSheet(f"color:{_t('ACCENT')};background:transparent;padding:0 16px;")
        top_h.addWidget(title_lbl)

        # Symbol pill switcher
        self._symbol_btns: Dict[str, QPushButton] = {}
        _SYMBOL_ORDER = ["XAUUSD", "BTCUSD", "EURUSD", "USDJPY", "GBPUSD"]
        pill_widget = QWidget()
        pill_widget.setStyleSheet(f"background:{_t('BG')};")
        pill_h = QHBoxLayout(pill_widget)
        pill_h.setContentsMargins(4, 0, 4, 0)
        pill_h.setSpacing(4)
        for sym in _SYMBOL_ORDER:
            is_primary = (sym == "XAUUSD")
            btn = QPushButton(sym)
            btn.setFont(qfont(7, bold=True))
            btn.setFixedHeight(22)
            if is_primary:
                btn.setStyleSheet(
                    f"background:{_t('ACCENT')};color:{_t('BG')};"
                    f"border:none;padding:0 6px;border-radius:2px;")
            else:
                btn.setStyleSheet(
                    f"background:{_t('BG3')};color:{_t('TEXT2')};"
                    f"border:none;padding:0 6px;border-radius:2px;")
            btn.clicked.connect(lambda _c, s=sym: self._switch_symbol(s))
            pill_h.addWidget(btn)
            self._symbol_btns[sym] = btn
        top_h.addWidget(pill_widget)

        # Subtitle
        self._subtitle_lbl = QLabel("XAUUSD  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        self._subtitle_lbl.setFont(qfont(9))
        self._subtitle_lbl.setStyleSheet(
            f"color:{_t('MUTED')};background:transparent;padding:0 8px;")
        top_h.addWidget(self._subtitle_lbl)

        # Session badge
        self._session_lbl = QLabel("")
        self._session_lbl.setFont(qfont(9, bold=True))
        self._session_lbl.setStyleSheet(
            f"color:{_t('ACCENT')};background:transparent;padding:0 10px;")
        top_h.addWidget(self._session_lbl)

        top_h.addStretch()

        # Clock
        self._clock_lbl = QLabel("")
        self._clock_lbl.setFont(qfont(9))
        self._clock_lbl.setStyleSheet(
            f"color:{_t('TEXT2')};background:transparent;padding:0 12px;")
        top_h.addWidget(self._clock_lbl)

        # Theme selector
        theme_widget = QWidget()
        theme_widget.setStyleSheet(f"background:{_t('BG')};")
        theme_h = QHBoxLayout(theme_widget)
        theme_h.setContentsMargins(6, 0, 14, 0)
        theme_h.setSpacing(4)
        theme_lbl = QLabel("THEME:")
        theme_lbl.setFont(qfont(7))
        theme_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
        theme_h.addWidget(theme_lbl)
        self._theme_btn_grp = QButtonGroup(self)
        self._theme_rbs: List[QRadioButton] = []
        for name in THEMES:
            rb = QRadioButton(name)
            rb.setFont(qfont(7))
            rb.setStyleSheet(
                f"color:{_t('TEXT2')};background:transparent;")
            rb.setChecked(name == "Dark")
            rb.toggled.connect(lambda checked, n=name: checked and self._switch_theme(n))
            self._theme_btn_grp.addButton(rb)
            theme_h.addWidget(rb)
            self._theme_rbs.append(rb)
        top_h.addWidget(theme_widget)

        main_v.addWidget(top)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color:{_t('BORDER')};")
        sep.setFixedHeight(1)
        main_v.addWidget(sep)

        # ── Body row ──────────────────────────────────────────────────────────
        body = QWidget()
        body_h = QHBoxLayout(body)
        body_h.setContentsMargins(10, 10, 10, 10)
        body_h.setSpacing(0)

        self._build_left(body_h)
        self._build_center(body_h)
        self._build_right(body_h)

        main_v.addWidget(body, 1)

    def _switch_theme(self, name: str):
        self._current_theme = name
        apply_qt_stylesheet(QApplication.instance(), name)
        # Recolour components that use _t() directly
        self._feed.recolour()
        self._equity_chart.recolour()
        self._pos_manager.recolour()
        self._perf_panel.recolour()

    # ─────────────────────────────────────────────────────────────────────────
    #  LEFT PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_left(self, parent_layout: QHBoxLayout):
        outer = QWidget()
        outer.setFixedWidth(278)
        outer.setStyleSheet(f"background:{_t('BG2')};")
        v = QVBoxLayout(outer)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("border:none;background:transparent;")

        inner = QWidget()
        inner.setStyleSheet(f"background:{_t('BG2')};")
        self._left_inner = inner
        inner_v = QVBoxLayout(inner)
        inner_v.setContentsMargins(0, 0, 0, 0)
        inner_v.setSpacing(0)

        # ── MODE ──────────────────────────────────────────────────────────────
        sec_mode = _Accordion("MODE", expanded=True)
        self._mode_grp = QButtonGroup(self)
        for val, lbl_txt, desc in [
            ("swing",  "SWING",  "M5 entry · H4 HTF"),
            ("scalp",  "SCALP",  "M1 entry · M15 HTF"),
            ("funded", "FUNDED", "Prop-firm · DD-guarded"),
        ]:
            row_w = QWidget()
            row_w.setStyleSheet(f"background:{_t('BG2')};")
            row_h = QHBoxLayout(row_w)
            row_h.setContentsMargins(10, 2, 10, 2)
            rb = QRadioButton(lbl_txt)
            rb.setFont(qfont(9, bold=True))
            rb.setStyleSheet(f"color:{_t('TEXT')};background:transparent;")
            rb.setProperty("mode_val", val)
            rb.setChecked(val == "scalp")
            rb.toggled.connect(lambda checked, v=val: checked and self._on_mode_change(v))
            self._mode_grp.addButton(rb)
            row_h.addWidget(rb)
            d_lbl = QLabel(desc)
            d_lbl.setFont(qfont(7))
            d_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;padding:0 6px;")
            row_h.addWidget(d_lbl)
            row_h.addStretch()
            sec_mode.add_widget(row_w)
        inner_v.addWidget(sec_mode)

        # ── RISK ──────────────────────────────────────────────────────────────
        sec_risk = _Accordion("RISK  PER  TRADE", expanded=True)
        rrow_w = QWidget()
        rrow_w.setStyleSheet(f"background:{_t('BG2')};")
        rrow_h = QHBoxLayout(rrow_w)
        rrow_h.setContentsMargins(10, 4, 10, 0)
        risk_title_lbl = QLabel("Risk/trade:")
        risk_title_lbl.setFont(qfont(9))
        risk_title_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        rrow_h.addWidget(risk_title_lbl)
        rrow_h.addStretch()
        self._risk_lbl = QLabel("0.75%")
        self._risk_lbl.setFont(qfont(14, bold=True))
        self._risk_lbl.setStyleSheet(f"color:{_t('ACCENT')};background:transparent;")
        rrow_h.addWidget(self._risk_lbl)
        sec_risk.add_widget(rrow_w)

        risk_slide_w = QWidget()
        risk_slide_w.setStyleSheet(f"background:{_t('BG2')};")
        risk_slide_h = QHBoxLayout(risk_slide_w)
        risk_slide_h.setContentsMargins(10, 2, 10, 4)
        self._risk_slider = QSlider(Qt.Orientation.Horizontal)
        self._risk_slider.setRange(10, 300)   # 0.10–3.00 × 0.01
        self._risk_slider.setValue(75)         # 0.75%
        self._risk_slider.valueChanged.connect(self._on_risk_changed)
        risk_slide_h.addWidget(self._risk_slider)
        sec_risk.add_widget(risk_slide_w)

        # Funded drawdown info
        self._funded_frame = QWidget()
        self._funded_frame.setStyleSheet(f"background:{_t('BG2')};")
        ff_v = QVBoxLayout(self._funded_frame)
        ff_v.setContentsMargins(10, 2, 10, 2)
        funded_note = (
            "  Daily DD limit:    < 5%\n"
            "  Alltime DD limit: < 10%\n"
            "  Risk auto-set to  0.5%"
        )
        funded_note_lbl = QLabel(funded_note)
        funded_note_lbl.setFont(qfont(7))
        funded_note_lbl.setStyleSheet(f"color:{_t('YELLOW')};background:transparent;")
        ff_v.addWidget(funded_note_lbl)
        sec_risk.add_widget(self._funded_frame)
        self._funded_frame.hide()
        inner_v.addWidget(sec_risk)

        # ── EXECUTION ─────────────────────────────────────────────────────────
        sec_exec = _Accordion("EXECUTION", expanded=True)
        self._autoex_chk = QCheckBox("Auto-execute live orders")
        self._autoex_chk.setFont(qfont(9))
        self._autoex_chk.setStyleSheet(
            f"color:{_t('TEXT')};background:transparent;padding:6px 12px 2px 12px;")
        sec_exec.add_widget(self._autoex_chk)

        sf_row_w = QWidget()
        sf_row_w.setStyleSheet(f"background:{_t('BG2')};")
        sf_row_h = QHBoxLayout(sf_row_w)
        sf_row_h.setContentsMargins(10, 2, 10, 6)
        sf_row_h.setSpacing(6)
        sf_lbl = QLabel("Session:")
        sf_lbl.setFont(qfont(9))
        sf_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        sf_row_h.addWidget(sf_lbl)

        self._sf_btn = QPushButton("LONDON/NY")
        self._sf_btn.setFont(qfont(8, bold=True))
        self._sf_btn.setStyleSheet(
            f"background:{_t('GREEN')};color:{_t('BG')};border:none;padding:3px 8px;")
        self._sf_btn.clicked.connect(self._cycle_session_mode)
        sf_row_h.addWidget(self._sf_btn)

        _abp = active_profile()
        self._broker_btn = QPushButton("⚡ " + _abp.name.upper())
        self._broker_btn.setFont(qfont(8, bold=True))
        self._broker_btn.setStyleSheet(
            f"background:{_abp.color};color:{_t('BG')};border:none;padding:3px 10px;")
        self._broker_btn.clicked.connect(self._open_broker_switcher)
        sf_row_h.addWidget(self._broker_btn)

        sf_hint = QLabel("Mon–Fri 06–22 UTC")
        sf_hint.setFont(qfont(7))
        sf_hint.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
        sf_row_h.addWidget(sf_hint)
        sf_row_h.addStretch()
        sec_exec.add_widget(sf_row_w)
        inner_v.addWidget(sec_exec)

        # ── DATA SOURCE ───────────────────────────────────────────────────────
        sec_data = _Accordion("DATA  SOURCE", expanded=True)
        self._data_src_grp = QButtonGroup(self)
        for val, lbl_txt in [("local","Local Store"),("mt5","MT5 Live"),("file","File / CSV")]:
            dsrow_w = QWidget()
            dsrow_w.setStyleSheet(f"background:{_t('BG2')};")
            dsrow_h = QHBoxLayout(dsrow_w)
            dsrow_h.setContentsMargins(10, 2, 10, 2)
            rb = QRadioButton(lbl_txt)
            rb.setFont(qfont(9))
            rb.setStyleSheet(f"color:{_t('TEXT')};background:transparent;")
            rb.setProperty("src_val", val)
            rb.setChecked(val == "local")
            rb.toggled.connect(lambda checked, v=val: checked and self._on_datasrc_change(v))
            self._data_src_grp.addButton(rb)
            dsrow_h.addWidget(rb)
            dsrow_h.addStretch()
            sec_data.add_widget(dsrow_w)

        self._file_row = QWidget()
        self._file_row.setStyleSheet(f"background:{_t('BG2')};")
        fr_h = QHBoxLayout(self._file_row)
        fr_h.setContentsMargins(10, 2, 10, 2)
        self._data_dir_edit = QLineEdit()
        self._data_dir_edit.setReadOnly(True)
        self._data_dir_edit.setFont(qfont(7))
        self._data_dir_edit.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('TEXT2')};border:1px solid {_t('BORDER')};")
        fr_h.addWidget(self._data_dir_edit, 1)
        browse_btn = QPushButton("Browse")
        browse_btn.setFont(qfont(7))
        browse_btn.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('ACCENT2')};border:none;padding:2px 6px;")
        browse_btn.clicked.connect(self._browse_data_dir)
        fr_h.addWidget(browse_btn)
        sec_data.add_widget(self._file_row)
        self._file_row.hide()

        self._local_row = QWidget()
        self._local_row.setStyleSheet(f"background:{_t('BG2')};")
        lr_h = QHBoxLayout(self._local_row)
        lr_h.setContentsMargins(10, 2, 10, 2)
        self._local_store_lbl = QLabel("Store: checking…")
        self._local_store_lbl.setFont(qfont(7))
        self._local_store_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
        lr_h.addWidget(self._local_store_lbl, 1)
        sync_btn = QPushButton("Sync")
        sync_btn.setFont(qfont(7))
        sync_btn.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('ACCENT2')};border:none;padding:2px 6px;")
        sync_btn.clicked.connect(self._sync_local_store)
        lr_h.addWidget(sync_btn)
        boot_btn = QPushButton("Bootstrap")
        boot_btn.setFont(qfont(7))
        boot_btn.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('ACCENT2')};border:none;padding:2px 6px;")
        boot_btn.clicked.connect(self._bootstrap_local_store)
        lr_h.addWidget(boot_btn)
        sec_data.add_widget(self._local_row)
        inner_v.addWidget(sec_data)

        # ── CONTROL ───────────────────────────────────────────────────────────
        sec_ctrl = _Accordion("CONTROL", expanded=True)

        self._btn_live  = self._make_btn("▶  START LIVE",    "GREEN",   self._start_live)
        self._btn_bt    = self._make_btn("⏮  RUN BACKTEST",  "ACCENT2", self._start_backtest)
        self._btn_stop  = self._make_btn("■  STOP",           "RED",     self._stop)
        self._btn_reset = self._make_btn("↺  RESET SESSION", "YELLOW",  self._reset_session_data)
        self._btn_clr   = self._make_btn("🗑  CLEAR DATA CACHE","MUTED", self._clear_bt_cache)
        self._btn_stop.setEnabled(False)
        for b in [self._btn_live, self._btn_bt, self._btn_stop,
                  self._btn_reset, self._btn_clr]:
            bw = QWidget()
            bw.setStyleSheet(f"background:{_t('BG2')};")
            bh = QHBoxLayout(bw)
            bh.setContentsMargins(10, 2, 10, 2)
            bh.addWidget(b)
            sec_ctrl.add_widget(bw)

        # Fixed profit target toggle
        self._fixed10_on = False
        self._fixed10_lbl = QLabel("◻  FIXED PROFIT TARGET MODE")
        self._fixed10_lbl.setFont(qfont(8, bold=True))
        self._fixed10_lbl.setStyleSheet(
            f"color:{_t('MUTED')};background:{_t('BG2')};padding:4px 10px 0 10px;")
        self._fixed10_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fixed10_lbl.mousePressEvent = lambda e: self._on_fixed10_toggle()
        fp_container = QWidget()
        fp_container.setStyleSheet(f"background:{_t('BG2')};")
        fp_v = QVBoxLayout(fp_container)
        fp_v.setContentsMargins(0,0,0,0)
        fp_v.setSpacing(0)
        fp_v.addWidget(self._fixed10_lbl)

        fp_row_w = QWidget()
        fp_row_w.setStyleSheet(f"background:{_t('BG2')};")
        fp_row_h = QHBoxLayout(fp_row_w)
        fp_row_h.setContentsMargins(10, 2, 10, 4)
        fp_target_lbl = QLabel("Target ($):")
        fp_target_lbl.setFont(qfont(9))
        fp_target_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        fp_row_h.addWidget(fp_target_lbl)
        self._profit_target_edit = QLineEdit("10")
        self._profit_target_edit.setFixedWidth(70)
        self._profit_target_edit.setFont(qfont(9))
        self._profit_target_edit.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('TEXT')};border:none;padding:2px 4px;")
        fp_row_h.addWidget(self._profit_target_edit)
        fp_row_h.addStretch()
        fp_v.addWidget(fp_row_w)
        sec_ctrl.add_widget(fp_container)

        # Multi-position toggle
        self._multi_pos_on = False
        mp_container = QWidget()
        mp_container.setStyleSheet(f"background:{_t('BG2')};")
        mp_row_h = QHBoxLayout(mp_container)
        mp_row_h.setContentsMargins(10, 2, 10, 4)
        self._multi_pos_lbl = QLabel("◻  MULTI-POSITION")
        self._multi_pos_lbl.setFont(qfont(8, bold=True))
        self._multi_pos_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
        self._multi_pos_lbl.mousePressEvent = lambda e: self._on_multipos_toggle()
        mp_row_h.addWidget(self._multi_pos_lbl)
        mp_max_lbl = QLabel("Max:")
        mp_max_lbl.setFont(qfont(9))
        mp_max_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        mp_row_h.addWidget(mp_max_lbl)
        self._multi_pos_qty_edit = QLineEdit("3")
        self._multi_pos_qty_edit.setFixedWidth(40)
        self._multi_pos_qty_edit.setFont(qfont(9))
        self._multi_pos_qty_edit.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('TEXT')};border:none;padding:2px 4px;")
        mp_row_h.addWidget(self._multi_pos_qty_edit)
        mp_row_h.addStretch()
        sec_ctrl.add_widget(mp_container)

        self._cache_lbl = QLabel("Cache: empty")
        self._cache_lbl.setFont(qfont(7))
        self._cache_lbl.setStyleSheet(
            f"color:{_t('MUTED')};background:{_t('BG2')};padding:0 14px 4px 14px;")
        sec_ctrl.add_widget(self._cache_lbl)
        inner_v.addWidget(sec_ctrl)

        # ── BACKTEST WINDOW ───────────────────────────────────────────────────
        sec_bt = _Accordion("BACKTEST  WINDOW", expanded=True)
        _today_str = date.today().strftime("%Y-%m-%d")
        self._bt_start_w = _date_entry(inner, _today_str)
        self._bt_end_w   = _date_entry(inner, _today_str)
        for lbl_txt, de_w in [("Start:", self._bt_start_w), ("End:", self._bt_end_w)]:
            brow_w = QWidget()
            brow_w.setStyleSheet(f"background:{_t('BG2')};")
            brow_h = QHBoxLayout(brow_w)
            brow_h.setContentsMargins(10, 2, 10, 2)
            bl = QLabel(lbl_txt)
            bl.setFont(qfont(9))
            bl.setFixedWidth(50)
            bl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
            brow_h.addWidget(bl)
            brow_h.addWidget(de_w)
            brow_h.addStretch()
            sec_bt.add_widget(brow_w)
        inner_v.addWidget(sec_bt)

        # ── SIMULATION PARAMETERS ─────────────────────────────────────────────
        self._sim_params_open = False
        self._sec_sim = _Accordion("SIMULATION  PARAMETERS", expanded=False)

        # Balance entry
        bal_row_w = QWidget()
        bal_row_w.setStyleSheet(f"background:{_t('BG2')};")
        bal_row_h = QHBoxLayout(bal_row_w)
        bal_row_h.setContentsMargins(10, 2, 10, 2)
        bal_lbl = QLabel("Bal $:")
        bal_lbl.setFont(qfont(9))
        bal_lbl.setFixedWidth(60)
        bal_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        bal_row_h.addWidget(bal_lbl)
        self._bal_entry = QLineEdit("10000")
        self._bal_entry.setFont(qfont(9))
        self._bal_entry.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('ACCENT')};border:1px solid {_t('BORDER')};padding:2px 6px;")
        bal_row_h.addWidget(self._bal_entry)
        self._sec_sim.add_widget(bal_row_w)

        # Live MT5 badge
        self._sim_live_lbl = QLabel("⬤  Values pulled from MT5 account")
        self._sim_live_lbl.setFont(qfont(7, bold=True))
        self._sim_live_lbl.setStyleSheet(
            f"color:{_t('GREEN')};background:{_t('BG2')};padding:0 10px 2px 10px;")
        self._sim_live_lbl.hide()
        self._sec_sim.add_widget(self._sim_live_lbl)

        # Leverage
        _PEPPER_LEV = {
            "XAUUSD": ["1:10","1:20","1:50","1:100","1:200","1:300","1:400","1:500"],
            "BTCUSD": ["1:2","1:5","1:10"],
            "EURUSD": ["1:10","1:20","1:50","1:100","1:200","1:500"],
            "USDJPY": ["1:10","1:20","1:50","1:100","1:200","1:500"],
            "GBPUSD": ["1:10","1:20","1:50","1:100","1:200","1:500"],
        }
        _PEPPER_LEV_DEFAULT = {
            "XAUUSD":"1:200","BTCUSD":"1:5","EURUSD":"1:100","USDJPY":"1:100","GBPUSD":"1:100",
        }
        self._PEPPER_LEV         = _PEPPER_LEV
        self._PEPPER_LEV_DEFAULT = _PEPPER_LEV_DEFAULT
        lev_row_w = QWidget()
        lev_row_w.setStyleSheet(f"background:{_t('BG2')};")
        lev_row_h = QHBoxLayout(lev_row_w)
        lev_row_h.setContentsMargins(10, 2, 10, 2)
        lev_lbl = QLabel("Leverage:")
        lev_lbl.setFont(qfont(9))
        lev_lbl.setFixedWidth(60)
        lev_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        lev_row_h.addWidget(lev_lbl)
        self._lev_combo = QComboBox()
        self._lev_combo.addItems(_PEPPER_LEV["XAUUSD"])
        self._lev_combo.setCurrentText("1:200")
        self._lev_combo.setFont(qfont(9))
        self._lev_combo.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('TEXT')};border:1px solid {_t('BORDER')};")
        lev_row_h.addWidget(self._lev_combo)
        lev_row_h.addStretch()
        self._sec_sim.add_widget(lev_row_w)

        lev_note = QLabel("  Pepperstone: metals 1:200 · forex 1:500 · crypto 1:10")
        lev_note.setFont(qfont(7))
        lev_note.setStyleSheet(
            f"color:{_t('MUTED')};background:{_t('BG2')};padding:0 10px 2px 10px;")
        self._sec_sim.add_widget(lev_note)

        tp_row_w = QWidget()
        tp_row_w.setStyleSheet(f"background:{_t('BG2')};")
        tp_row_h = QHBoxLayout(tp_row_w)
        tp_row_h.setContentsMargins(10, 2, 10, 2)
        tp_row_lbl = QLabel("TP target:")
        tp_row_lbl.setFont(qfont(9))
        tp_row_lbl.setFixedWidth(60)
        tp_row_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        tp_row_h.addWidget(tp_row_lbl)
        self._tp_combo = QComboBox()
        self._tp_combo.addItems(["Trail","TP1","TP2","TP3"])
        self._tp_combo.setFont(qfont(9))
        self._tp_combo.setStyleSheet(
            f"background:{_t('BG3')};color:{_t('TEXT')};border:1px solid {_t('BORDER')};")
        tp_row_h.addWidget(self._tp_combo)
        tp_row_h.addStretch()
        self._sec_sim.add_widget(tp_row_w)
        inner_v.addWidget(self._sec_sim)

        # ── WIN RATE ASSUMPTION ───────────────────────────────────────────────
        sec_wr = _Accordion("WIN  RATE  ASSUMPTION", expanded=False)
        wr_row_w = QWidget()
        wr_row_w.setStyleSheet(f"background:{_t('BG2')};")
        wr_row_h = QHBoxLayout(wr_row_w)
        wr_row_h.setContentsMargins(10, 4, 10, 0)
        wr_title = QLabel("Assumed WR:")
        wr_title.setFont(qfont(9))
        wr_title.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        wr_row_h.addWidget(wr_title)
        wr_row_h.addStretch()
        self._wr_lbl = QLabel("55%")
        self._wr_lbl.setFont(qfont(10, bold=True))
        self._wr_lbl.setStyleSheet(f"color:{_t('ACCENT2')};background:transparent;")
        wr_row_h.addWidget(self._wr_lbl)
        sec_wr.add_widget(wr_row_w)

        wr_slide_w = QWidget()
        wr_slide_w.setStyleSheet(f"background:{_t('BG2')};")
        wr_slide_h = QHBoxLayout(wr_slide_w)
        wr_slide_h.setContentsMargins(10, 2, 10, 4)
        self._wr_slider = QSlider(Qt.Orientation.Horizontal)
        self._wr_slider.setRange(30, 80)
        self._wr_slider.setSingleStep(5)
        self._wr_slider.setValue(55)
        self._wr_slider.valueChanged.connect(
            lambda v: self._wr_lbl.setText(f"{v}%"))
        wr_slide_h.addWidget(self._wr_slider)
        sec_wr.add_widget(wr_slide_w)
        inner_v.addWidget(sec_wr)

        # ── TRAILING STOP ─────────────────────────────────────────────────────
        sec_trail = _Accordion("TRAILING  STOP  (pts)", expanded=False)
        self._trail_entries: Dict[str, QLineEdit] = {}
        for lbl_txt, attr, default, hint in [
            ("Gap:",     "_trail_gap",     "500",  "distance"),
            ("Act:",     "_trail_act",     "100",  "activation"),
            ("TP Hard:", "_tp_hard_entry", "2500", "hard ceiling TP"),
        ]:
            tr_row_w = QWidget()
            tr_row_w.setStyleSheet(f"background:{_t('BG2')};")
            tr_row_h = QHBoxLayout(tr_row_w)
            tr_row_h.setContentsMargins(10, 2, 10, 2)
            tl = QLabel(lbl_txt)
            tl.setFont(qfont(9))
            tl.setFixedWidth(65)
            tl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
            tr_row_h.addWidget(tl)
            te = QLineEdit(default)
            te.setFixedWidth(60)
            te.setFont(qfont(9))
            te.setStyleSheet(
                f"background:{_t('BG3')};color:{_t('ACCENT2')};"
                f"border:1px solid {_t('BORDER')};padding:2px 4px;")
            tr_row_h.addWidget(te)
            th = QLabel(hint)
            th.setFont(qfont(7))
            th.setStyleSheet(f"color:{_t('MUTED')};background:transparent;padding:0 4px;")
            tr_row_h.addWidget(th)
            tr_row_h.addStretch()
            setattr(self, attr, te)
            sec_trail.add_widget(tr_row_w)
        inner_v.addWidget(sec_trail)

        # ── LARGE ACCOUNT NOTE ────────────────────────────────────────────────
        sec_note = _Accordion("LARGE  ACCOUNT  NOTE", expanded=False)
        note_text = (
            "Accounts > $1M:\n"
            "  • Check broker lot limits\n"
            "  • Use 0.25–0.5% risk\n"
            "  • Split across sub-accounts\n"
            "  • Lot sizing scales automatically"
        )
        note_lbl = QLabel(note_text)
        note_lbl.setFont(qfont(7))
        note_lbl.setStyleSheet(
            f"color:{_t('MUTED')};background:{_t('BG2')};padding:4px 12px;")
        note_lbl.setWordWrap(True)
        sec_note.add_widget(note_lbl)
        inner_v.addWidget(sec_note)

        # Status label
        self._status_lbl = QLabel("IDLE")
        self._status_lbl.setFont(qfont(9))
        self._status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_lbl.setStyleSheet(
            f"color:{_t('MUTED')};background:{_t('BG2')};padding:8px;")
        self._status_lbl.setWordWrap(True)
        inner_v.addWidget(self._status_lbl)
        inner_v.addStretch()

        scroll.setWidget(inner)
        v.addWidget(scroll)
        parent_layout.addWidget(outer)

    # ─────────────────────────────────────────────────────────────────────────
    #  CENTER PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_center(self, parent_layout: QHBoxLayout):
        cf = QWidget()
        cf.setStyleSheet(f"background:{_t('BG')};")
        cf_v = QVBoxLayout(cf)
        cf_v.setContentsMargins(10, 0, 10, 0)
        cf_v.setSpacing(0)

        # Tab bar
        tab_bar = QWidget()
        tab_bar.setFixedHeight(34)
        tab_bar.setStyleSheet(f"background:{_t('BG3')};")
        tab_h = QHBoxLayout(tab_bar)
        tab_h.setContentsMargins(0, 0, 0, 0)
        tab_h.setSpacing(0)

        self._stack = QStackedWidget()

        # Feed panel
        feed_panel = QWidget()
        feed_panel.setStyleSheet(f"background:{_t('BG')};")
        fp_v = QVBoxLayout(feed_panel)
        fp_v.setContentsMargins(0, 0, 0, 0)
        self._feed = VirtualFeed(feed_panel)
        fp_v.addWidget(self._feed)

        # Chart panel
        chart_panel = QWidget()
        chart_panel.setStyleSheet(f"background:{_t('BG')};")
        cp_v = QVBoxLayout(chart_panel)
        cp_v.setContentsMargins(0, 0, 0, 0)
        self._equity_chart = EquityChart(chart_panel)
        cp_v.addWidget(self._equity_chart)

        # Positions panel (with live account bar at bottom)
        pos_panel = QWidget()
        pos_panel.setStyleSheet(f"background:{_t('BG')};")
        pp_v = QVBoxLayout(pos_panel)
        pp_v.setContentsMargins(0, 0, 0, 0)
        pp_v.setSpacing(0)
        self._pos_manager = PositionManager(pos_panel)
        pp_v.addWidget(self._pos_manager, 1)

        acct_bar = QWidget()
        acct_bar.setFixedHeight(32)
        acct_bar.setStyleSheet(f"background:{_t('BG3')};")
        acct_bar_h = QHBoxLayout(acct_bar)
        acct_bar_h.setContentsMargins(0, 0, 0, 0)
        acct_bar_h.setSpacing(0)
        self._live_bal_lbl    = QLabel("Balance: —")
        self._live_equity_lbl = QLabel("Equity: —")
        self._live_pnl_lbl    = QLabel("Float P&L: —")
        self._live_margin_lbl = QLabel("Margin: —")
        for lbl, col in [
            (self._live_bal_lbl,    "TEXT"),
            (self._live_equity_lbl, "ACCENT"),
            (self._live_pnl_lbl,    "GREEN"),
            (self._live_margin_lbl, "TEXT2"),
        ]:
            lbl.setFont(qfont(8, bold=True))
            lbl.setStyleSheet(
                f"color:{_t(col)};background:transparent;padding:0 12px;")
            acct_bar_h.addWidget(lbl)
        acct_bar_h.addStretch()
        pp_v.addWidget(acct_bar)

        # Performance panel
        perf_panel = QWidget()
        perf_panel.setStyleSheet(f"background:{_t('BG')};")
        perf_v = QVBoxLayout(perf_panel)
        perf_v.setContentsMargins(0, 0, 0, 0)
        self._perf_panel = PerformancePanel(perf_panel)
        perf_v.addWidget(self._perf_panel)

        self._stack.addWidget(feed_panel)
        self._stack.addWidget(chart_panel)
        self._stack.addWidget(pos_panel)
        self._stack.addWidget(perf_panel)

        # Tab buttons
        _tabs = [
            ("SIGNAL FEED",  0),
            ("EQUITY CHART", 1),
            ("POSITIONS",    2),
            ("PERFORMANCE",  3),
        ]
        self._tab_btns: List[QPushButton] = []
        for label, idx in _tabs:
            btn = QPushButton(label)
            btn.setFont(qfont(9, bold=True))
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.setStyleSheet(
                "QPushButton{background:%s;color:%s;border:none;padding:5px 14px;}"
                "QPushButton:checked{background:%s;color:%s;border-bottom:2px solid %s;}" % (
                    _t("BG3"), _t("TEXT2"),
                    _t("BORDER"), _t("ACCENT"), _t("ACCENT"),
                ))
            btn.clicked.connect(lambda _c, i=idx, b=btn: self._switch_tab(i, b))
            tab_h.addWidget(btn)
            self._tab_btns.append(btn)
        tab_h.addStretch()

        tab_sep = QFrame()
        tab_sep.setFrameShape(QFrame.Shape.HLine)
        tab_sep.setStyleSheet(f"color:{_t('BORDER')};")

        cf_v.addWidget(tab_bar)
        cf_v.addWidget(tab_sep)
        cf_v.addWidget(self._stack, 1)
        parent_layout.addWidget(cf, 1)

    def _switch_tab(self, idx: int, active_btn: QPushButton):
        self._stack.setCurrentIndex(idx)
        for b in self._tab_btns:
            b.setChecked(b is active_btn)

    # ─────────────────────────────────────────────────────────────────────────
    #  RIGHT PANEL
    # ─────────────────────────────────────────────────────────────────────────

    def _build_right(self, parent_layout: QHBoxLayout):
        outer = QWidget()
        outer.setFixedWidth(230)
        outer.setStyleSheet(f"background:{_t('BG2')};")
        v = QVBoxLayout(outer)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("border:none;background:transparent;")

        inner = QWidget()
        inner.setStyleSheet(f"background:{_t('BG2')};")
        inner_v = QVBoxLayout(inner)
        inner_v.setContentsMargins(0, 0, 0, 0)
        inner_v.setSpacing(0)

        def _add_stat(parent_v, label, color_key, fs=18):
            frame, val_lbl = _stat_box(label, color_key, fs)
            pw = QWidget()
            pw.setStyleSheet(f"background:{_t('BG2')};")
            ph = QHBoxLayout(pw)
            ph.setContentsMargins(10, 4, 10, 4)
            ph.addWidget(frame)
            parent_v.addWidget(pw)
            return val_lbl

        # ── SIGNAL STATS ──────────────────────────────────────────────────────
        sec_sig_stats = _Accordion("SIGNAL  STATS", expanded=True)
        self._v_cycles  = _add_stat(sec_sig_stats.body_layout(), "CYCLES SCANNED", "ACCENT2")
        self._v_cycles.setText("0")
        self._v_signals = _add_stat(sec_sig_stats.body_layout(), "SIGNALS FIRED",  "ACCENT")
        self._v_signals.setText("0")
        self._v_mode    = _add_stat(sec_sig_stats.body_layout(), "MODE",           "TEXT", fs=14)
        self._v_mode.setText("SCALP")
        inner_v.addWidget(sec_sig_stats)

        # ── TRADE STATS ───────────────────────────────────────────────────────
        sec_trade_stats = _Accordion("TRADE  STATS", expanded=True)
        self._v_trades = _add_stat(sec_trade_stats.body_layout(), "REAL TRADES", "YELLOW")
        self._v_trades.setText("0")
        self._v_wr     = _add_stat(sec_trade_stats.body_layout(), "WIN RATE",    "GREEN")
        self._v_wr.setText("—")
        inner_v.addWidget(sec_trade_stats)

        # ── FUNDED DRAWDOWN ───────────────────────────────────────────────────
        sec_dd = _Accordion("FUNDED  DRAWDOWN", expanded=True)
        self._v_daily_dd   = _add_stat(sec_dd.body_layout(), "DAILY DD",   "YELLOW", fs=12)
        self._v_daily_dd.setText("—")
        self._v_alltime_dd = _add_stat(sec_dd.body_layout(), "ALLTIME DD", "RED",    fs=12)
        self._v_alltime_dd.setText("—")
        self._v_dd_status  = _add_stat(sec_dd.body_layout(), "STATUS",     "GREEN",  fs=12)
        self._v_dd_status.setText("OK")
        inner_v.addWidget(sec_dd)

        # ── BACKTEST P&L ──────────────────────────────────────────────────────
        sec_pnl = _Accordion("BACKTEST  P&L", expanded=True)
        self._v_start = _add_stat(sec_pnl.body_layout(), "START BAL",  "TEXT2",  fs=12)
        self._v_start.setText("—")
        self._v_final = _add_stat(sec_pnl.body_layout(), "FINAL BAL",  "ACCENT", fs=15)
        self._v_final.setText("—")
        self._v_pnl   = _add_stat(sec_pnl.body_layout(), "NET P&L",    "GREEN",  fs=15)
        self._v_pnl.setText("—")
        self._v_pct   = _add_stat(sec_pnl.body_layout(), "RETURN %",   "YELLOW", fs=13)
        self._v_pct.setText("—")

        # Wins/Losses box
        wl_frame = QFrame()
        wl_frame.setStyleSheet(f"background:{_t('BG3')};border-radius:2px;")
        wl_grid = QGridLayout(wl_frame)
        wl_grid.setContentsMargins(8, 5, 8, 5)
        wl_grid.setSpacing(4)
        for col_i, (lbl_txt, color_key) in enumerate([("WINS","GREEN"),("LOSSES","RED")]):
            title = QLabel(lbl_txt)
            title.setFont(qfont(7))
            title.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
            wl_grid.addWidget(title, 0, col_i)
            val = QLabel("0")
            val.setFont(qfont(15, bold=True))
            val.setStyleSheet(f"color:{_t(color_key)};background:transparent;")
            wl_grid.addWidget(val, 1, col_i)
            if color_key == "GREEN":
                self._v_wins = val
            else:
                self._v_loss = val
        wl_pw = QWidget()
        wl_pw.setStyleSheet(f"background:{_t('BG2')};")
        wl_ph = QHBoxLayout(wl_pw)
        wl_ph.setContentsMargins(10, 4, 10, 4)
        wl_ph.addWidget(wl_frame)
        sec_pnl.body_layout().addWidget(wl_pw)
        inner_v.addWidget(sec_pnl)

        # ── LAST SIGNAL ───────────────────────────────────────────────────────
        sec_sig = _Accordion("LAST  SIGNAL", expanded=True)
        last_box_frame = QFrame()
        last_box_frame.setStyleSheet(f"background:{_t('BG3')};border-radius:2px;")
        last_box_v = QVBoxLayout(last_box_frame)
        last_box_v.setContentsMargins(6, 4, 6, 4)
        last_box_v.setSpacing(1)
        self._last_lines: List[QLabel] = []
        for _ in range(9):
            lbl = QLabel("")
            lbl.setFont(qfont(7))
            lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
            lbl.setWordWrap(False)
            last_box_v.addWidget(lbl)
            self._last_lines.append(lbl)
        last_pw = QWidget()
        last_pw.setStyleSheet(f"background:{_t('BG2')};")
        last_ph = QHBoxLayout(last_pw)
        last_ph.setContentsMargins(10, 4, 10, 4)
        last_ph.addWidget(last_box_frame)
        sec_sig.body_layout().addWidget(last_pw)
        inner_v.addWidget(sec_sig)
        inner_v.addStretch()

        scroll.setWidget(inner)
        v.addWidget(scroll)
        parent_layout.addWidget(outer)

    # ─────────────────────────────────────────────────────────────────────────
    #  HELPERS
    # ─────────────────────────────────────────────────────────────────────────

    def _make_btn(self, text: str, color_key: str, cmd) -> QPushButton:
        btn = QPushButton(text)
        btn.setFont(qfont(9, bold=True))
        btn.setStyleSheet(
            f"QPushButton{{background:{_t('BG3')};color:{_t(color_key)};"
            f"border:1px solid {_t('BORDER')};padding:7px;border-radius:2px;}}"
            f"QPushButton:hover{{background:{_t('BORDER')};}}"
            f"QPushButton:disabled{{color:{_t('MUTED')};border-color:{_t('BG3')};}}")
        btn.clicked.connect(cmd)
        return btn

    def _tick_clock(self):
        self._clock_lbl.setText(
            datetime.now(NAIROBI_TZ).strftime("NBI  %Y-%m-%d  %H:%M:%S"))

    def _tick_session(self):
        name, col_key = _current_session()
        self._session_lbl.setText(f"◉  {name}")
        self._session_lbl.setStyleSheet(
            f"color:{_t(col_key)};background:transparent;padding:0 10px;")

    # ── UI Settings Persistence ───────────────────────────────────────────────
    # Saves session mode, sliders, balance etc. to data/ui_settings.json so
    # they survive restarts. Loaded after _build_ui() so all widgets exist.

    _UI_SETTINGS_PATH = os.path.join("data", "ui_settings.json")

    def _save_ui_settings(self) -> None:
        try:
            os.makedirs("data", exist_ok=True)
            payload = {
                "session_mode": self._session_mode,
                "risk_slider":  self._risk_slider.value(),
                "wr_slider":    self._wr_slider.value(),
                "tp_combo":     self._tp_combo.currentText(),
                "trail_gap":    self._trail_gap.text(),
                "balance":      self._bal_entry.text(),
            }
            with open(self._UI_SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except Exception:
            pass

    def _load_ui_settings(self) -> None:
        try:
            if not os.path.exists(self._UI_SETTINGS_PATH):
                return
            with open(self._UI_SETTINGS_PATH, encoding="utf-8") as f:
                s = json.load(f)
            if "session_mode" in s:
                self._session_mode = s["session_mode"]
                self._update_session_btn()
            if "risk_slider" in s:
                self._risk_slider.setValue(int(s["risk_slider"]))
            if "wr_slider" in s:
                self._wr_slider.setValue(int(s["wr_slider"]))
            if "tp_combo" in s:
                idx = self._tp_combo.findText(s["tp_combo"])
                if idx >= 0:
                    self._tp_combo.setCurrentIndex(idx)
            if "trail_gap" in s:
                self._trail_gap.setText(str(s["trail_gap"]))
            if "balance" in s:
                self._bal_entry.setText(str(s["balance"]))
        except Exception:
            pass

    def _open_broker_switcher(self):
        def _on_broker_change(profile):
            self._broker_btn.setText("⚡ " + profile.name.upper())
            self._broker_btn.setStyleSheet(
                f"background:{profile.color};color:{_t('BG')};border:none;padding:3px 10px;")
            self.setWindowTitle("QUANTER  //  " + profile.name.upper() + "  //  XAUUSD ICT·SMC")
            if getattr(self, "_is_live", False):
                QMessageBox.warning(
                    self, "Broker Changed",
                    f"Switched to {profile.name}.\n"
                    "Stop and restart the live session to reconnect MT5 to the new terminal.")
        open_broker_switcher(parent=self, on_change=_on_broker_change)

    def _cycle_session_mode(self):
        cycle = ["LONDON_NY", "ALL_SESSIONS", "24HR"]
        idx = cycle.index(self._session_mode) if self._session_mode in cycle else 0
        self._session_mode = cycle[(idx + 1) % len(cycle)]
        self._update_session_btn()

    def _update_session_btn(self):
        mode = self._session_mode
        if mode == "LONDON_NY":
            self._sf_btn.setText("LONDON/NY")
            self._sf_btn.setStyleSheet(
                f"background:{_t('GREEN')};color:{_t('BG')};border:none;padding:3px 8px;")
        elif mode == "ALL_SESSIONS":
            self._sf_btn.setText("ALL SESSIONS")
            self._sf_btn.setStyleSheet(
                f"background:{_t('ACCENT')};color:{_t('BG')};border:none;padding:3px 8px;")
        else:
            self._sf_btn.setText("24HR")
            self._sf_btn.setStyleSheet(
                f"background:{_t('YELLOW')};color:{_t('BG')};border:none;padding:3px 8px;")

    def _switch_symbol(self, sym: str):
        self._symbol = sym
        for s, btn in self._symbol_btns.items():
            active = (s == sym)
            if active:
                btn.setStyleSheet(
                    f"background:{_t('ACCENT')};color:{_t('BG')};"
                    f"border:none;padding:0 6px;border-radius:2px;")
            else:
                btn.setStyleSheet(
                    f"background:{_t('BG3')};color:{_t('TEXT2')};"
                    f"border:none;padding:0 6px;border-radius:2px;")
        self._subtitle_lbl.setText(f"{sym}  ·  ICT / SMC  ·  LIQUIDITY ENGINE")
        self.setWindowTitle(f"QUANTER  //  {sym} ICT·SMC")
        # Rebuild leverage choices
        choices  = self._PEPPER_LEV.get(sym, self._PEPPER_LEV["XAUUSD"])
        default  = self._PEPPER_LEV_DEFAULT.get(sym, "1:100")
        self._lev_combo.blockSignals(True)
        self._lev_combo.clear()
        self._lev_combo.addItems(choices)
        self._lev_combo.setCurrentText(default)
        self._lev_combo.blockSignals(False)
        self._refresh_local_store_label()
        self._start_local_auto_sync()

    def _on_mode_change(self, mode: str):
        self._v_mode.setText(mode.upper())
        if mode == "funded":
            self._funded_frame.show()
            self._risk_slider.setValue(50)   # 0.50%
        else:
            self._funded_frame.hide()

    def _on_risk_changed(self, val: int):
        pct = val / 100.0
        self._risk_lbl.setText(f"{pct:.2f}%")

    def _get_risk_pct(self) -> float:
        return self._risk_slider.value() / 100.0

    def _get_mode(self) -> str:
        for btn in self._mode_grp.buttons():
            if btn.isChecked():
                return btn.property("mode_val") or "scalp"
        return "scalp"

    def _get_data_src(self) -> str:
        for btn in self._data_src_grp.buttons():
            if btn.isChecked():
                return btn.property("src_val") or "local"
        return "local"

    def _clear_bt_cache(self):
        from utils.backtester import Backtester
        Backtester.clear_cache()
        self._update_cache_label()
        self._set_status("Data cache cleared.", _t("MUTED"))

    def _on_fixed10_toggle(self):
        self._fixed10_on = not self._fixed10_on
        is_on  = self._fixed10_on
        target = self._profit_target_edit.text().strip() or "10"
        self._fixed10_lbl.setText(
            f"◼  FIXED PROFIT TARGET MODE  ✓  (${target})" if is_on
            else "◻  FIXED PROFIT TARGET MODE")
        self._fixed10_lbl.setStyleSheet(
            f"color:{_t('ACCENT2') if is_on else _t('MUTED')};"
            f"background:{_t('BG2')};padding:4px 10px 0 10px;")
        try:
            if hasattr(self, "_system") and self._system:
                self._system.trade_executor.fixed_10_mode     = is_on
                self._system.trade_executor.profit_target_usd = self._get_profit_target_usd()
        except Exception:
            pass
        self._set_status(
            f"Fixed profit target mode {'ENABLED' if is_on else 'DISABLED'} (${target} per trade).",
            _t("ACCENT2") if is_on else _t("MUTED"))

    def _on_multipos_toggle(self):
        self._multi_pos_on = not self._multi_pos_on
        is_on = self._multi_pos_on
        qty   = self._multi_pos_qty_edit.text().strip() or "3"
        self._multi_pos_lbl.setText(
            f"◼  MULTI-POSITION  ✓  (max {qty})" if is_on else "◻  MULTI-POSITION")
        self._multi_pos_lbl.setStyleSheet(
            f"color:{_t('ACCENT2') if is_on else _t('MUTED')};background:transparent;")
        try:
            if hasattr(self, "_system") and self._system:
                self._system.trade_executor.max_concurrent = self._get_max_concurrent()
        except Exception:
            pass
        self._set_status(
            f"Multi-position {'ENABLED (max ' + qty + ')' if is_on else 'DISABLED (single trade)'}.",
            _t("ACCENT2") if is_on else _t("MUTED"))

    def _get_profit_target_usd(self) -> float:
        try:
            v = float(self._profit_target_edit.text().strip())
            return max(1.0, v)
        except Exception:
            return 10.0

    def _get_max_concurrent(self) -> int:
        if not self._multi_pos_on:
            return 1
        try:
            v = int(self._multi_pos_qty_edit.text().strip())
            return max(1, min(v, 20))
        except Exception:
            return 3

    def _reset_session_data(self):
        self._save_session_to_disk()
        self._reset_stats()
        self._set_status("Session reset. Ready for new session.", _t("GREEN"))

    def _save_session_to_disk(self):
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
        log_path = active_profile().session_log_path()
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def _update_cache_label(self):
        try:
            from utils.backtester import Backtester
            n = len(Backtester._data_cache)
            self._cache_lbl.setText(f"Cache: {n} entr{'y' if n == 1 else 'ies'}")
        except Exception:
            pass

    def _on_datasrc_change(self, src: str):
        self._file_row.setVisible(src == "file")
        self._local_row.setVisible(src == "local")

    def _browse_data_dir(self):
        d = QFileDialog.getExistingDirectory(
            self, "Select data directory containing CSV/Parquet files")
        if d:
            self._data_dir_edit.setText(d)

    # ── Local data store ──────────────────────────────────────────────────────

    def _refresh_local_store_label(self):
        try:
            from execution.data_store import get_store
            store  = get_store()
            symbol = self._symbol
            info   = store.info(symbol)
            if not info.get("exists") or info.get("rows", 0) == 0:
                text  = f"Store: {symbol} empty — click Bootstrap"
                color = _t("YELLOW")
            else:
                start = info["start"].strftime("%Y-%m-%d")
                end   = info["end"].strftime("%Y-%m-%d %H:%M")
                text  = f"Store: {symbol}  {info['rows']:,} bars  {start} → {end}"
                color = _t("MUTED")
            self._local_store_lbl.setText(text)
            self._local_store_lbl.setStyleSheet(
                f"color:{color};background:transparent;")
        except Exception as exc:
            self._local_store_lbl.setText(f"Store: error ({exc})")
            self._local_store_lbl.setStyleSheet(
                f"color:{_t('RED')};background:transparent;")

    def _start_local_auto_sync(self):
        try:
            from execution.data_store import get_store
            store  = get_store()
            symbol = self._symbol
            if store.has_data(symbol):
                store.start_auto_sync(symbol)
        except Exception:
            pass

    def _sync_local_store(self):
        symbol = self._symbol
        self._set_status(f"Syncing local store for {symbol}…", _t("ACCENT2"))
        self._local_store_lbl.setText(f"Store: syncing {symbol}…")

        def run():
            try:
                from execution.data_store import get_store
                store = get_store()
                if not store.has_data(symbol):
                    QTimer.singleShot(0, lambda: self._set_status(
                        "No local data yet — click Bootstrap first.", _t("YELLOW")))
                    QTimer.singleShot(0, self._refresh_local_store_label)
                    return
                added = store.sync(symbol)
                msg = (f"Sync complete: +{added:,} new bars." if added
                       else "Sync complete: already up to date.")
                QTimer.singleShot(0, lambda m=msg: self._set_status(m, _t("GREEN")))
            except Exception as exc:
                err_msg = f"Sync error: {exc}"
                QTimer.singleShot(0, lambda m=err_msg: self._set_status(m, _t("RED")))
            finally:
                QTimer.singleShot(0, self._refresh_local_store_label)

        threading.Thread(target=run, daemon=True).start()

    def _bootstrap_local_store(self):
        symbol = self._symbol
        self._set_status(
            f"Bootstrapping local store for {symbol}… this may take a while.", _t("ACCENT2"))
        self._local_store_lbl.setText(f"Store: downloading {symbol}…")

        def progress_cb(done, total):
            pct = int(100 * done / max(1, total))
            QTimer.singleShot(0, lambda: self._local_store_lbl.setText(
                f"Store: downloading {symbol}… {pct}%"))

        def run():
            try:
                from execution.data_store import get_store, DEFAULT_BOOTSTRAP_YEARS
                store = get_store()
                added = store.bootstrap(symbol, years=DEFAULT_BOOTSTRAP_YEARS,
                                        progress_cb=progress_cb)
                msg = (f"Bootstrap complete: +{added:,} new bars." if added
                       else "Bootstrap complete: store already up to date.")
                QTimer.singleShot(0, lambda m=msg: self._set_status(m, _t("GREEN")))
                QTimer.singleShot(0, self._start_local_auto_sync)
            except Exception as exc:
                err_msg = f"Bootstrap error: {exc}"
                QTimer.singleShot(0, lambda m=err_msg: self._set_status(m, _t("RED")))
            finally:
                QTimer.singleShot(0, self._refresh_local_store_label)

        threading.Thread(target=run, daemon=True).start()

    def _get_balance(self) -> float:
        try:
            return max(10.0, float(self._bal_entry.text().replace(",", "").strip()))
        except ValueError:
            return 10_000.0

    def _get_lev(self) -> int:
        try:
            return int(self._lev_combo.currentText().split(":")[1])
        except (IndexError, ValueError):
            return 100

    def _get_trail_gap(self) -> int:
        try:
            return max(50, int(self._trail_gap.text().strip()))
        except ValueError:
            return 500

    def _get_trail_act(self) -> int:
        try:
            return max(0, int(self._trail_act.text().strip()))
        except ValueError:
            return 100

    def _get_tp_hard(self) -> int:
        try:
            return max(1, int(self._tp_hard_entry.text().strip()))
        except ValueError:
            from core import config as _cfg
            return _cfg.SYMBOL_PARAMS.get(self._symbol, {}).get("TP_HARD_PTS", 2500)

    def _get_config(self):
        from core.config import Config
        cfg = Config()
        cfg.SYMBOL             = self._symbol
        cfg.MODE               = self._get_mode()
        cfg.RISK_PERCENT       = self._get_risk_pct()
        cfg.TRAIL_DISTANCE_PTS = self._get_trail_gap()
        cfg.TRAIL_ACTIVATE_PTS = self._get_trail_act()
        if hasattr(cfg, "SYMBOL_PARAMS") and isinstance(cfg.SYMBOL_PARAMS, dict):
            sym = cfg.SYMBOL
            if sym in cfg.SYMBOL_PARAMS:
                cfg.SYMBOL_PARAMS[sym]["TRAIL_GAP_PTS"] = self._get_trail_gap()
                cfg.SYMBOL_PARAMS[sym]["TRAIL_ACT_PTS"] = self._get_trail_act()
                cfg.SYMBOL_PARAMS[sym]["TP_HARD_PTS"]   = self._get_tp_hard()
        _gap  = self._get_trail_gap()
        _act  = self._get_trail_act()
        _tphr = self._get_tp_hard()
        _orig_sp = getattr(cfg, "symbol_param", None)
        if callable(_orig_sp):
            def _patched_sp(key, _orig=_orig_sp, gap=_gap, act=_act, tphr=_tphr):
                if key == "TRAIL_GAP_PTS": return gap
                if key == "TRAIL_ACT_PTS": return act
                if key == "TP_HARD_PTS":   return tphr
                return _orig(key)
            cfg.symbol_param = _patched_sp
        cfg.SESSION_MODE           = self._session_mode
        cfg.SESSION_FILTER_ENABLED = (self._session_mode != "24HR")
        return cfg

    def _set_status(self, text: str, color: str = ""):
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(
            f"color:{color or _t('MUTED')};background:{_t('BG2')};padding:8px;")

    def _set_running(self, running: bool):
        self._btn_live.setEnabled(not running)
        self._btn_bt.setEnabled(not running)
        self._btn_stop.setEnabled(running)

    def _stop(self):
        self._stop_flag.set()
        self._set_status("STOPPING…", _t("ACCENT"))

    def _on_run_done(self):
        self._set_running(False)
        n = len(self._results)
        t = sum(1 for r in self._results if r.get("signal") != "NO TRADE")
        self._set_status(f"DONE  {t} signals / {n} cycles", _t("GREEN"))

    def _reset_stats(self):
        self._is_live = False
        self._live_recorded_deals = set()
        self._results.clear()
        self._wins = self._losses = 0
        self._bt_open_trades = 0
        start = self._get_balance()
        self._start_bal        = start
        self._sim_balance      = start
        self._daily_start_bal  = start
        self._last_day_checked = None
        self._session_store.reset(start)
        self._feed.clear()
        self._equity_chart.reset(start)
        self._pos_manager.reset()
        self._v_cycles.setText("0")
        self._v_signals.setText("0")
        self._v_trades.setText("0")
        self._v_wr.setText("—")
        self._v_mode.setText(self._get_mode().upper())
        self._v_start.setText(f"${start:,.2f}")
        self._v_final.setText("—")
        self._v_pnl.setText("—")
        self._v_pct.setText("—")
        self._v_wins.setText("0")
        self._v_loss.setText("0")
        self._v_daily_dd.setText("—")
        self._v_alltime_dd.setText("—")
        self._v_dd_status.setText("OK")
        for lbl in self._last_lines:
            lbl.setText("")

    def _update_pnl_display(self):
        pnl  = self._sim_balance - self._start_bal
        pct  = pnl / self._start_bal * 100 if self._start_bal else 0
        sign = "+" if pnl >= 0 else ""
        self._v_start.setText(f"${self._start_bal:,.2f}")
        self._v_final.setText(f"${self._sim_balance:,.2f}")
        self._v_pnl.setText(f"{sign}${pnl:,.2f}")
        self._v_pct.setText(f"{sign}{pct:.1f}%")

    def _update_funded_gauges(self, result_time=None):
        if self._get_mode() != "funded":
            return
        today = date.today()
        if result_time and hasattr(result_time, "date"):
            today = result_time.date() if callable(result_time.date) else result_time.date
        if self._last_day_checked != today:
            self._daily_start_bal  = self._sim_balance
            self._last_day_checked = today

        daily_dd   = max(0.0, (self._daily_start_bal - self._sim_balance)
                         / self._daily_start_bal * 100)
        alltime_dd = max(0.0, (self._start_bal - self._sim_balance)
                         / self._start_bal * 100)

        self._v_daily_dd.setText(f"{daily_dd:.2f}%  / 5%")
        self._v_alltime_dd.setText(f"{alltime_dd:.2f}%  / 10%")

        if daily_dd >= 4.5 or alltime_dd >= 9.5:
            self._v_dd_status.setText("⚠ LIMIT HIT")
        elif daily_dd >= 3.0 or alltime_dd >= 7.0:
            self._v_dd_status.setText("CAUTION")
        else:
            self._v_dd_status.setText("OK")

    # ─────────────────────────────────────────────────────────────────────────
    #  P&L SIMULATION
    # ─────────────────────────────────────────────────────────────────────────

    # NOTE: PnL is no longer computed here. The backtester (utils/backtester.py)
    # now computes realized P&L directly from the lot size actually used for
    # each trade (itself sized off the compounding balance) and ships it in
    # the result row as "pnl" / "balance_after". This removes the old dual-
    # bookkeeping bug where this method re-derived a DIFFERENT P&L using a
    # hardcoded XAUUSD point size (broken for every other symbol) and, in the
    # fallback branch, a random() win/loss roll that had nothing to do with
    # the actual simulated trade outcome.

    def _process_result(self, r: dict):
        self._results.append(r)
        sig = r.get("signal")

        if sig in ("BUY", "SELL") and r.get("entry"):
            try:
                trail_gap   = self._get_trail_gap()
                _POINT      = {"XAUUSD":0.01,"BTCUSD":1.0,
                               "EURUSD":0.00001,"USDJPY":0.001,"GBPUSD":0.00001}
                point       = _POINT.get(self._symbol, 0.01)
                gap_dist    = trail_gap * point
                entry_price = float(r["entry"])
                if sig == "BUY":
                    r = dict(r, stop_loss=round(entry_price - gap_dist, 3))
                else:
                    r = dict(r, stop_loss=round(entry_price + gap_dist, 3))
            except Exception:
                pass

        # ── Live mode: "executed" now arrives pre-set from system.run_cycle() ──
        # send_order()'s actual return value was captured in telem.order_placed
        # and forwarded here.  We no longer override it with a stale slot-count
        # check — that check was racing against the 3-s MT5 poll and was wrong
        # when the executor itself blocked the order (slot full, duplicate entry,
        # MT5 reject, etc.).
        # executed=True  → "TRADE" label in the feed AND an immediate position row.
        # executed=False → "SIGNAL" label, no position row added here.

        self._feed.add_row(r)

        if sig in ("BUY", "SELL") and self._is_live:
            # Immediately inject a provisional position row when the order was
            # actually placed, so the positions tab is live right away instead
            # of waiting up to 3 s for the MT5 poll to discover it.
            if r.get("executed"):
                self._pos_manager.add_live_provisional({
                    "symbol":    r.get("symbol", self._symbol),
                    "direction": sig,
                    "entry":     r.get("entry"),
                    "sl":        r.get("stop_loss"),
                    "tp1":       r.get("tp1"),
                    "lots":      r.get("lot_size"),
                    "open_time": r.get("time"),
                })
            try:
                if hasattr(self, "_system") and self._system:
                    closed = self._system.trade_executor.notify_signal(sig)
                    for ticket in closed:
                        self._set_status(
                            f"OPP-EXIT: #{ticket} closed (opp rule)", _t("YELLOW"))
            except Exception:
                pass

        n = len(self._results)
        s = sum(1 for x in self._results if x.get("signal") in ("BUY", "SELL"))

        if n % 10 == 0 or sig in ("BUY", "SELL"):
            self._v_cycles.setText(str(n))
            self._v_signals.setText(str(s))
            if not self._is_live:
                self._v_trades.setText(str(self._wins + self._losses))
            # In live mode _wins/_losses are never incremented (backtest path only).
            # The live trade count comes from session_store, updated by mt5_deals.
            # We read it here so the sidebar stays current on every BUY/SELL scan.
            else:
                snap = self._session_store.snapshot()
                self._v_trades.setText(str(snap.get("total_trades", 0)))

        pnl_for_store: Optional[float] = None

        if sig in ("BUY", "SELL"):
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
                ("REASON",    str(r.get("reason",""))[:55], _t("MUTED")),
            ]
            for i, (k, v, c) in enumerate(rows):
                self._last_lines[i].setText(f"{k:<9} {v}")
                self._last_lines[i].setStyleSheet(
                    f"color:{c};background:transparent;")

            # ── Backtest: use the executed flag set by the backtester ──────────
            # The backtester already enforces one-trade-at-a-time (in_trade gate)
            # so executed=True means the signal was actually simulated as a trade.
            # We still guard against live mode leaking through this path.
            is_executed_trade = (
                not self._is_live
                and bool(r.get("executed"))
                and r.get("lot_size") is not None
            )

            if is_executed_trade:
                # pnl/balance_after are computed by the backtester itself from
                # the lot size actually used for this trade (which was sized
                # off the running balance at the time) — the GUI no longer
                # re-derives a separate, inconsistent P&L figure here.
                # pnl can be None when the trade ran off the end of the
                # dataset before _simulate_trail could resolve an exit.
                pnl = r.get("pnl")
                if pnl is not None:
                    pnl_for_store = pnl
                    bal_after     = r.get("balance_after")
                    self._sim_balance = bal_after if bal_after is not None else (self._sim_balance + pnl)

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

                    self._equity_chart.push(self._sim_balance, ts_push)

                    if pnl > 0:
                        self._wins += 1
                    else:
                        self._losses += 1
                    total = self._wins + self._losses
                    self._v_wr.setText(f"{self._wins/total*100:.0f}%")
                    self._v_wins.setText(str(self._wins))
                    self._v_loss.setText(str(self._losses))
                    self._update_pnl_display()
                    self._update_funded_gauges(result_time=r.get("time"))

                    trail_pts        = r.get("trail_pnl_pts")
                    trail_exit_price = r.get("trail_exit")
                    if trail_pts is not None:
                        trade_status = "TP HIT" if trail_pts >= 0 else "SL HIT"
                    else:
                        trade_status = "TP HIT" if pnl > 0 else "SL HIT"

                    self._pos_manager.add_bt_position({
                        "symbol":        r.get("symbol", self._symbol),
                        "direction":     sig,
                        "entry":         r.get("entry"),
                        "sl":            r.get("stop_loss"),
                        "tp1":           r.get("tp1"),
                        "tp2":           r.get("tp2"),
                        "tp3":           r.get("tp3"),
                        "lots":          r.get("lot_size"),
                        "open_time":     r.get("time"),
                        "pnl":           pnl,
                        "balance_after": self._sim_balance,
                        "trail_exit":    trail_exit_price,
                        "trail_pnl_pts": trail_pts,
                        "status":        trade_status,
                    })


        ts_obj = r.get("time")
        if not isinstance(ts_obj, datetime):
            ts_obj = datetime.now(NAIROBI_TZ)
        elif ts_obj.tzinfo is None:
            ts_obj = ts_obj.replace(tzinfo=NAIROBI_TZ)

        # In live mode: BUY/SELL signals must NOT be recorded as trades here.
        # Trade accounting (P&L, wins, losses, _total_trades, _total_signals)
        # is owned exclusively by the mt5_deals handler which uses real MT5
        # deal data. Calling record_cycle with signal="BUY"/"SELL" here would
        # double-count _total_signals, making SIGNALS FIRED == REAL TRADES.
        # We still record NO TRADE cycles so gate-kill tallies are accurate.
        record_signal = sig if not self._is_live else "NO TRADE"
        record_gate   = r.get("kill_gate") if record_signal == "NO TRADE" else None
        self._session_store.record_cycle(
            ts          = ts_obj,
            signal      = record_signal,
            pnl_usd     = pnl_for_store,
            new_balance = self._sim_balance,
            kill_gate   = record_gate,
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
                    d      = msg["data"]
                    bal    = d.get("balance",   0.0)
                    eq     = d.get("equity",    0.0)
                    margin = d.get("margin",    0.0)
                    flt    = d.get("float_pnl", 0.0)
                    self._live_bal_lbl.setText(   f"Balance  ${bal:,.2f}")
                    self._live_equity_lbl.setText(f"Equity   ${eq:,.2f}")
                    self._live_margin_lbl.setText(f"Margin   ${margin:,.2f}")
                    self._live_pnl_lbl.setText(
                        f"Float P&L  {'+'if flt>=0 else ''}${flt:,.2f}")
                    self._equity_chart.push(eq, datetime.now(NAIROBI_TZ))
                    self._v_final.setText(f"${eq:,.2f}")

                elif kind == "mt5_deals":
                    d      = msg["data"]
                    wins   = d.get("wins",    0)
                    losses = d.get("losses",  0)
                    net    = d.get("net_pnl", 0.0)
                    bal    = d.get("balance",  self._start_bal)
                    deals  = d.get("deals",   [])
                    total  = wins + losses
                    self._wins   = wins
                    self._losses = losses
                    self._v_wins.setText(str(wins))
                    self._v_loss.setText(str(losses))
                    self._v_trades.setText(str(total))
                    if total > 0:
                        self._v_wr.setText(f"{wins/total*100:.0f}%")
                    sign = "+" if net >= 0 else ""
                    self._v_pnl.setText(f"{sign}${net:,.2f}")
                    pct = net / self._start_bal * 100 if self._start_bal else 0
                    self._v_pct.setText(f"{'+'if pct>=0 else ''}{pct:.1f}%")
                    self._sim_balance = bal
                    self._update_funded_gauges()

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
                        # Back-fill close details onto the matching live position so
                        # the positions tab shows real exit price, P&L, and close time.
                        pos_ticket = deal.get("position")
                        if pos_ticket:
                            self._pos_manager.finalize_live_position(
                                position_ticket = pos_ticket,
                                close_price     = deal.get("price"),
                                close_time      = deal_time,
                                profit          = deal_pnl,
                                swap            = deal.get("swap", 0.0),
                                commission      = deal.get("commission", 0.0),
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

        try:
            self._perf_panel.refresh(self._session_store.snapshot())
        except Exception:
            pass

    # ─────────────────────────────────────────────────────────────────────────
    #  LIVE MODE
    # ─────────────────────────────────────────────────────────────────────────

    def _start_live(self):
        self._reset_stats()
        self._stop_flag.clear()
        self._set_running(True)
        self._set_status("CONNECTING…", _t("ACCENT2"))

        cfg    = self._get_config()
        autoex = self._autoex_chk.isChecked()
        q      = self._q
        stop   = self._stop_flag

        def run():
            try:
                from system import ICTSMCSystem
                import MetaTrader5 as mt5
                system = ICTSMCSystem(cfg, auto_execute=autoex)
                self._system = system
                system.trade_executor.fixed_10_mode     = self._fixed10_on
                system.trade_executor.profit_target_usd = self._get_profit_target_usd()
                system.trade_executor.max_concurrent    = self._get_max_concurrent()
                if not system.data_provider.connect():
                    q.put({"kind":"status","text":"MT5 CONNECT FAILED","color":_t("RED")})
                    return

                try:
                    acct = mt5.account_info()
                    if acct:
                        live_bal = float(acct.balance)
                        live_lev = int(acct.leverage)
                        def _sync_acct_fields(bal=live_bal, lev=live_lev):
                            try:
                                self._bal_entry.setText(f"{bal:,.2f}")
                                lev_str = f"1:{lev}"
                                if self._lev_combo.findText(lev_str) < 0:
                                    self._lev_combo.addItem(lev_str)
                                self._lev_combo.setCurrentText(lev_str)
                                self._start_bal       = live_bal
                                self._sim_balance     = live_bal
                                self._daily_start_bal = live_bal
                                self._session_store.reset(live_bal)
                                self._equity_chart.reset(live_bal)
                                self._v_start.setText(f"${live_bal:,.2f}")
                                if not self._sim_params_open:
                                    self._sec_sim._toggle()
                                    self._sim_params_open = True
                                self._sim_live_lbl.show()
                            except Exception:
                                pass
                        QTimer.singleShot(0, _sync_acct_fields)
                except Exception:
                    pass

                q.put({"kind":"status","text":"LIVE  SCANNING…","color":_t("GREEN")})
                QTimer.singleShot(0, lambda: setattr(self, "_is_live", True))
                self._pos_manager.set_mode(live=True, config=cfg)

                _session_start = datetime.now(UTC_TZ).replace(
                    hour=0, minute=0, second=0, microsecond=0)

                def _acct_poll():
                    while not stop.is_set():
                        try:
                            info = mt5.account_info()
                            if info:
                                positions = mt5.positions_get() or []
                                float_pnl = sum(p.profit for p in positions)
                                q.put({"kind":"mt5_account","data":{
                                    "balance":   float(info.balance),
                                    "equity":    float(info.equity),
                                    "margin":    float(info.margin),
                                    "float_pnl": float(float_pnl),
                                }})
                            deals = mt5.history_deals_get(
                                _session_start, datetime.now(UTC_TZ))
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
                                    q.put({"kind":"mt5_deals","data":{
                                        "wins":    wins,
                                        "losses":  losses,
                                        "net_pnl": net,
                                        "balance": float(info.balance) if info else 0.0,
                                        "deals": [{
                                            # d.position = position ticket (matches _pos_manager id/ticket)
                                            # d.order    = closing order ticket (different — not the pos key)
                                            "ticket":     int(d.order),      # deal dedup key
                                            "position":   int(d.position),   # links back to the open position
                                            "profit":     float(d.profit),
                                            "price":      float(d.price),    # actual close price
                                            "swap":       float(d.swap),
                                            "commission": float(d.commission),
                                            "time":       datetime.fromtimestamp(
                                                              d.time, tz=NAIROBI_TZ),
                                            "type":       d.type,
                                        } for d in session_deals],
                                    }})
                            q.put({"kind":"mt5_refresh_positions"})
                        except Exception:
                            pass
                        stop.wait(3.0)

                acct_thread = threading.Thread(target=_acct_poll, daemon=True,
                                               name="MT5AccountPoller")
                acct_thread.start()

                while not stop.is_set():
                    try:
                        signal, telem = system.run_cycle()
                        # order_placed is set by system.run_cycle() after send_order().
                        # True  → MT5 accepted the order → feed shows "TRADE".
                        # False → no order sent (no-signal, slot full, or MT5 reject).
                        order_placed = getattr(telem, "order_placed", False)
                        q.put({"kind":"result","data":{
                            "time":          datetime.now(NAIROBI_TZ),
                            "signal":        signal.signal,
                            "reason":        signal.reason,
                            "entry":         signal.entry,
                            "stop_loss":     signal.stop_loss,
                            "tp1":           signal.tp1,
                            "tp2":           signal.tp2,
                            "tp3":           signal.tp3,
                            "lot_size":      signal.lot_size,
                            # executed=True  → "TRADE" label in the feed.
                            # Driven by the real send_order() return value, not
                            # a stale slot-count check in _process_result.
                            "executed":      order_placed,
                            "trail_exit":    None,
                            "trail_pnl_pts": None,
                            "kill_gate":     telem.kill_label,
                        }})
                    except Exception as exc:
                        q.put({"kind":"status","text":f"ERR: {exc}","color":_t("RED")})
                    for _ in range(cfg.LOOP_INTERVAL * 2):
                        if stop.is_set(): break
                        time.sleep(0.5)

                self._is_live = False
                self._pos_manager.set_mode(live=False)
                QTimer.singleShot(0, self._sim_live_lbl.hide)
                system.data_provider.disconnect()
            except Exception as exc:
                q.put({"kind":"status","text":f"ERROR: {exc}","color":_t("RED")})
            finally:
                q.put({"kind":"done"})

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()

    # ─────────────────────────────────────────────────────────────────────────
    #  BACKTEST MODE
    # ─────────────────────────────────────────────────────────────────────────

    def _start_backtest(self):
        self._reset_stats()
        try:
            start = datetime.strptime(self._bt_start_w.get_date().strip(), "%Y-%m-%d")
            end   = datetime.strptime(self._bt_end_w.get_date().strip(),   "%Y-%m-%d")
        except ValueError:
            self._set_status("BAD DATE FORMAT", _t("RED"))
            return

        data_src = self._get_data_src()
        data_dir = self._data_dir_edit.text().strip() if data_src == "file" else None
        use_local_store = (data_src == "local")
        if data_src == "file" and not data_dir:
            self._set_status("SELECT A DATA DIRECTORY FIRST", _t("RED"))
            return
        if use_local_store:
            from execution.data_store import get_store
            if not get_store().has_data(self._symbol):
                self._set_status("NO LOCAL DATA — CLICK BOOTSTRAP FIRST", _t("RED"))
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
                                data_dir=data_dir, use_local_store=use_local_store)
                q.put({"kind":"status","text":"RUNNING BACKTEST…","color":_t("ACCENT2")})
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
                    "kill_gate":     r.get("kill_gate",""),
                    # executed=True when the backtester actually simulated a
                    # trade (not skipped by IN_TRADE or gate-kill).
                    "executed":      r.get("executed", False),
                    # pnl / balance_after are computed by the backtester
                    # itself from the lot size actually used for that trade —
                    # this is the single source of truth for P&L, replacing
                    # the GUI's old independent (and inconsistent) re-calc.
                    "pnl":           r.get("pnl"),
                    "balance_after": r.get("balance_after"),
                } for r in results]
                q.put({"kind":"batch","data":payload})
            except Exception as exc:
                q.put({"kind":"status","text":f"ERROR: {exc}","color":_t("RED")})
            finally:
                q.put({"kind":"done"})
                QTimer.singleShot(0, self._update_cache_label)

        self._run_thread = threading.Thread(target=run, daemon=True)
        self._run_thread.start()