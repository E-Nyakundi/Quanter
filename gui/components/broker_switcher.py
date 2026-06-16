"""
gui/components/broker_switcher.py
==================================
BrokerSwitcherPanel — PyQt6 widget for selecting the active MT5 broker.

    from gui.components.broker_switcher import open_broker_switcher
    open_broker_switcher(parent=self, on_change=my_callback)
"""

from __future__ import annotations

import os
from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QRadioButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from core.broker_profiles import (
    BROKER_PROFILES,
    BrokerProfile,
    active_profile,
    active_key,
    set_active,
    save_overrides,
)
from gui.theme import _t, qfont


def _lbl(text: str, font=None, color_key: str = "TEXT2",
         bold: bool = False, parent=None) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setFont(font or qfont(9, bold=bold))
    lbl.setStyleSheet(f"color:{_t(color_key)};background:transparent;")
    return lbl


def _sep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet(f"color:{_t('BORDER')};")
    return f


class BrokerSwitcherPanel(QWidget):
    """
    Embeddable panel.

    Parameters
    ----------
    parent    : Qt parent widget
    on_change : optional callback(profile: BrokerProfile) fired after Apply & Save
    """

    def __init__(self, parent=None, on_change: Optional[Callable] = None):
        super().__init__(parent)
        self._on_change    = on_change
        self._path_edits:   dict = {}
        self._suffix_edits: dict = {}
        self._radios:       dict = {}
        self._selected_key: str  = active_key()
        self.setStyleSheet(f"background:{_t('BG2')};")
        self._build()

    # ── Build ─────────────────────────────────────────────────────────────────

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        # Title row
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        t = _lbl("MT5 BROKER", qfont(11, bold=True), "ACCENT")
        title_row.addWidget(t)
        title_row.addWidget(_lbl("  select terminal + symbol suffix", qfont(8), "TEXT2"))
        title_row.addStretch()
        root.addLayout(title_row)
        root.addWidget(_sep())

        # Broker radio list
        self._radio_container = QVBoxLayout()
        self._radio_container.setSpacing(6)
        root.addLayout(self._radio_container)
        self._rebuild_radios()
        root.addWidget(_sep())

        # Detail editor (scrollable)
        self._detail_frame = QWidget()
        self._detail_frame.setStyleSheet(f"background:{_t('BG2')};")
        self._detail_layout = QVBoxLayout(self._detail_frame)
        self._detail_layout.setContentsMargins(0, 0, 0, 0)
        self._detail_layout.setSpacing(6)
        root.addWidget(self._detail_frame)
        self._refresh_detail()

        root.addWidget(_sep())

        # Apply row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)

        self._apply_btn = QPushButton("✔  APPLY & SAVE")
        self._apply_btn.setFont(qfont(9, bold=True))
        self._apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_btn.setStyleSheet(
            f"QPushButton{{background:{_t('ACCENT')};color:{_t('BG')};"
            f"border:none;border-radius:3px;padding:5px 14px;}}"
            f"QPushButton:hover{{background:{_t('ACCENT2')};}}"
        )
        self._apply_btn.clicked.connect(self._apply)
        btn_row.addWidget(self._apply_btn)

        self._status_lbl = QLabel("")
        self._status_lbl.setFont(qfont(8))
        self._status_lbl.setStyleSheet(f"color:{_t('GREEN')};background:transparent;")
        btn_row.addWidget(self._status_lbl)
        btn_row.addStretch()
        root.addLayout(btn_row)

    def _rebuild_radios(self):
        # Clear
        while self._radio_container.count():
            item = self._radio_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._radios.clear()
        cur = active_key()

        for key, profile in BROKER_PROFILES.items():
            row = QWidget()
            row.setStyleSheet(f"background:{_t('BG2')};")
            rl  = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)

            rb = QRadioButton(f"  {profile.name}")
            rb.setFont(qfont(9))
            rb.setChecked(key == self._selected_key)
            rb.setStyleSheet(
                f"QRadioButton{{color:{_t('TEXT')};background:transparent;}}"
                f"QRadioButton::indicator{{width:12px;height:12px;}}"
            )
            rb.toggled.connect(lambda checked, k=key: self._on_radio(checked, k))
            self._radios[key] = rb
            rl.addWidget(rb)

            dot = QLabel("●")
            dot.setFont(qfont(9))
            dot.setStyleSheet(f"color:{profile.color};background:transparent;")
            rl.addWidget(dot)

            desc = _lbl(profile.description, qfont(8), "TEXT2")
            rl.addWidget(desc)
            rl.addStretch()

            if key == cur:
                badge = QLabel(" ACTIVE ")
                badge.setFont(qfont(8))
                badge.setStyleSheet(
                    f"background:{_t('GREEN')};color:{_t('BG')};"
                    "padding:1px 4px;border-radius:2px;")
                rl.addWidget(badge)

            self._radio_container.addWidget(row)

    def _on_radio(self, checked: bool, key: str):
        if checked:
            self._selected_key = key
            self._refresh_detail()

    # ── Detail editor ─────────────────────────────────────────────────────────

    def _refresh_detail(self):
        # Clear
        while self._detail_layout.count():
            item = self._detail_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        key     = self._selected_key
        profile = BROKER_PROFILES[key]

        # Ensure edit widgets exist
        if key not in self._path_edits:
            e = QLineEdit(profile.terminal_path or "")
            e.setFont(qfont(8))
            e.setStyleSheet(
                f"background:{_t('BG3')};color:{_t('TEXT')};"
                f"border:1px solid {_t('BORDER')};padding:3px 6px;border-radius:2px;")
            self._path_edits[key] = e

        if key not in self._suffix_edits:
            e = QLineEdit(profile.symbol_suffix)
            e.setFont(qfont(10, bold=True))
            e.setFixedWidth(60)
            e.setStyleSheet(
                f"background:{_t('BG3')};color:{profile.color};"
                f"border:1px solid {_t('BORDER')};padding:3px 6px;border-radius:2px;")
            self._suffix_edits[key] = e

        path_edit   = self._path_edits[key]
        suffix_edit = self._suffix_edits[key]

        # ── Terminal path row ──
        pr = QHBoxLayout()
        pr.setSpacing(6)
        pr.addWidget(_lbl("terminal64.exe:", qfont(8), "TEXT2"))
        pr.addWidget(path_edit, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.setFont(qfont(8))
        browse_btn.setFixedHeight(26)
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.setStyleSheet(
            f"QPushButton{{background:{_t('BORDER')};color:{_t('TEXT')};"
            "border:none;padding:2px 8px;border-radius:2px;}"
            f"QPushButton:hover{{background:{_t('BG3')};}}")
        browse_btn.clicked.connect(lambda: self._browse(path_edit))
        pr.addWidget(browse_btn)
        pr.addWidget(_lbl("(blank = auto-detect)", qfont(8), "TEXT2"))
        pr_w = QWidget()
        pr_w.setStyleSheet("background:transparent;")
        pr_w.setLayout(pr)
        self._detail_layout.addWidget(pr_w)

        # ── Symbol suffix row ──
        sr = QHBoxLayout()
        sr.setSpacing(6)
        sr.addWidget(_lbl("symbol suffix:", qfont(8), "TEXT2"))
        sr.addWidget(suffix_edit)

        auto_btn = QPushButton("⚡ Auto-detect")
        auto_btn.setFont(qfont(8))
        auto_btn.setFixedHeight(26)
        auto_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        auto_btn.setStyleSheet(
            f"QPushButton{{background:{_t('BG3')};color:{_t('ACCENT')};"
            "border:none;padding:2px 8px;border-radius:2px;}"
            f"QPushButton:hover{{color:{_t('ACCENT2')};}}")
        auto_btn.clicked.connect(lambda: self._auto_detect(profile, suffix_edit))
        sr.addWidget(auto_btn)

        # Preview label
        preview = QLabel()
        preview.setFont(qfont(8))
        preview.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        sr.addWidget(preview)
        sr.addStretch()

        def _update():
            sfx  = suffix_edit.text()
            syms = ["XAUUSD", "EURUSD", "GBPUSD"]
            preview.setText("   ".join(f"{s}→{s}{sfx}" for s in syms))

        suffix_edit.textChanged.connect(lambda _: _update())
        _update()

        sr_w = QWidget()
        sr_w.setStyleSheet("background:transparent;")
        sr_w.setLayout(sr)
        self._detail_layout.addWidget(sr_w)

        # Warning note
        note = _lbl("⚠  Stop and restart the live session after switching broker.",
                    qfont(8), "YELLOW")
        self._detail_layout.addWidget(note)

    # ── Apply / save ──────────────────────────────────────────────────────────

    def _apply(self):
        key     = self._selected_key
        profile = BROKER_PROFILES[key]

        raw_path = self._path_edits.get(key, QLineEdit()).text().strip()
        if raw_path and not os.path.isfile(raw_path):
            self._status_lbl.setStyleSheet(f"color:{_t('RED')};background:transparent;")
            self._status_lbl.setText("Path not found — leave blank for auto-detect")
            return

        profile.terminal_path = raw_path or None
        profile.symbol_suffix = self._suffix_edits.get(key, QLineEdit()).text()
        set_active(key)
        save_overrides()
        self._rebuild_radios()

        resolved  = profile.resolve_symbol("XAUUSD")
        path_note = profile.terminal_path or "(auto-detect)"
        self._status_lbl.setStyleSheet(f"color:{_t('GREEN')};background:transparent;")
        self._status_lbl.setText(
            f"Saved  ·  {profile.name}  ·  XAUUSD → {resolved}  ·  {path_note}")

        if self._on_change:
            self._on_change(profile)

    def _browse(self, edit: QLineEdit):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select terminal64.exe",
            "C:/Program Files",
            "MT5 terminal (terminal64.exe);;All files (*.*)",
        )
        if path:
            edit.setText(path)

    def _auto_detect(self, profile: "BrokerProfile", edit: QLineEdit):
        try:
            import MetaTrader5 as mt5
            syms = mt5.symbols_get()
            if not syms:
                self._status_lbl.setStyleSheet(
                    f"color:{_t('YELLOW')};background:transparent;")
                self._status_lbl.setText(
                    "Auto-detect: MT5 not connected — start the terminal first.")
                return
            available = [s.name for s in syms]
            detected  = profile.auto_detect_suffix("XAUUSD", available)
            if detected is not None:
                edit.setText(detected)
                label = f"'XAUUSD{detected}'" if detected else "'XAUUSD' (no suffix)"
                self._status_lbl.setStyleSheet(
                    f"color:{_t('GREEN')};background:transparent;")
                self._status_lbl.setText(
                    f"Auto-detected: {label}  ·  click Apply & Save to confirm")
            else:
                gold = [s for s in available if "XAU" in s.upper() or "GOLD" in s.upper()]
                self._status_lbl.setStyleSheet(
                    f"color:{_t('RED')};background:transparent;")
                self._status_lbl.setText(
                    f"Could not detect — available gold symbols: {gold}")
        except Exception as exc:
            self._status_lbl.setStyleSheet(f"color:{_t('RED')};background:transparent;")
            self._status_lbl.setText(f"Auto-detect error: {exc}")


# ── Floating window helper ─────────────────────────────────────────────────────

def open_broker_switcher(
    parent=None,
    on_change: Optional[Callable] = None,
) -> QDialog:
    """Open the broker switcher as a modal-ish floating dialog."""
    dlg = QDialog(parent)
    dlg.setWindowTitle("Quanter — MT5 Broker Switcher")
    dlg.setModal(False)
    dlg.setMinimumWidth(620)
    dlg.setStyleSheet(f"background:{_t('BG')};")

    layout = QVBoxLayout(dlg)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    # Title bar
    bar = QWidget()
    bar.setFixedHeight(40)
    bar.setStyleSheet(f"background:{_t('BG3')};")
    bl  = QHBoxLayout(bar)
    bl.setContentsMargins(12, 0, 12, 0)
    title = QLabel("  ⚙  MT5 BROKER SWITCHER")
    title.setFont(qfont(11, bold=True))
    title.setStyleSheet(f"color:{_t('ACCENT')};background:transparent;")
    bl.addWidget(title)
    layout.addWidget(bar)

    panel = BrokerSwitcherPanel(dlg, on_change=on_change)
    layout.addWidget(panel)

    dlg.adjustSize()
    if parent:
        geo  = parent.geometry()
        dlg.move(geo.center().x() - dlg.width() // 2,
                 geo.center().y() - dlg.height() // 2)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg