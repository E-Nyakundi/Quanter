"""
gui/components/positions.py
============================
PositionManager — virtualised canvas table of open and recently closed positions.

Backtest mode  — fed by add_bt_position(); no MT5 calls.
Live mode      — background QTimer polls MT5 every LIVE_POLL_S seconds.
                 A ✕ close button on each live-open row sends a market-close order.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import List, Optional

from PyQt6.QtCore import Qt, QRect, QSize, QTimer
from PyQt6.QtGui import (
    QColor, QFont, QMouseEvent, QPainter, QPen, QWheelEvent,
)
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollBar,
    QSizePolicy, QVBoxLayout, QWidget,
)

from gui.theme import _t, qfont

UTC_TZ     = timezone.utc
NAIROBI_TZ = timezone(timedelta(hours=3))

PM_COLS   = ["#",  "SYMBOL", "DIR",  "ENTRY", "CURR",  "SL",   "TP1",  "LOTS", "UNREAL P&L", "DURATION", "STATUS"]
PM_WIDTHS = [28,    72,       50,     80,      80,      80,      80,     52,     105,           88,         70]
PM_ROW_H  = 24
HDR_H     = 26


def _fmt_duration(td) -> str:
    try:
        total_s = int(td.total_seconds())
        if total_s < 0:
            return "—"
        d, rem = divmod(total_s, 86400)
        h, rem = divmod(rem, 3600)
        m, s   = divmod(rem, 60)
        if d:   return f"{d}d {h}h"
        if h:   return f"{h}h {m}m"
        if m:   return f"{m}m"
        return f"{s}s"
    except Exception:
        return "—"


class _PosCanvas(QWidget):
    """Raw painting surface for the positions table."""

    def __init__(self, manager: "PositionManager"):
        super().__init__(manager)
        self._mgr = manager
        self.setMouseTracking(True)

    def paintEvent(self, event):
        mgr     = self._mgr
        rows    = list(reversed(mgr._positions))   # newest first
        n       = len(rows)
        W       = self.width()
        H       = self.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(0, 0, W, H, QColor(_t("BG")))

        # ── Header ──
        painter.fillRect(0, 0, W, HDR_H, QColor(_t("BG3")))
        painter.setFont(qfont(8, bold=True))
        painter.setPen(QColor(_t("MUTED")))
        x = 4
        for head, w in zip(PM_COLS, PM_WIDTHS):
            painter.drawText(QRect(x + 4, 0, w - 6, HDR_H),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             head)
            x += w
        if mgr._live_mode:
            painter.drawText(QRect(x + 4, 0, 60, HDR_H),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             "CLOSE")

        # 1px separator
        painter.fillRect(0, HDR_H, W, 1, QColor(_t("BORDER")))

        if n == 0:
            painter.setFont(qfont(9))
            painter.setPen(QColor(_t("MUTED")))
            body_top = HDR_H + 1
            painter.drawText(QRect(0, body_top, W, H - body_top),
                             Qt.AlignmentFlag.AlignCenter, "No positions yet")
            painter.end()
            return

        # ── Rows (virtualised) ──
        body_top   = HDR_H + 1
        scroll_y   = mgr._scroll_y
        viewport_h = H - body_top
        first = max(0, scroll_y // PM_ROW_H)
        last  = min(n - 1, (scroll_y + viewport_h) // PM_ROW_H + 1)

        painter.setFont(qfont(8))

        for idx in range(first, last + 1):
            pos = rows[idx]
            y0  = body_top + idx * PM_ROW_H - scroll_y
            y_c = y0 + PM_ROW_H // 2

            status  = pos.get("status", "OPEN")
            is_open = (status == "OPEN")

            bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            painter.fillRect(0, y0, W, PM_ROW_H, QColor(bg))

            direction = pos.get("direction", "")
            dir_col   = _t("GREEN") if direction == "BUY" else _t("RED")

            entry   = pos.get("entry",   0.0) or 0.0
            current = pos.get("current", entry) or entry
            sl      = pos.get("sl",      0.0) or 0.0
            tp1     = pos.get("tp1",     0.0) or 0.0
            lots    = pos.get("lots",    0.0) or 0.0

            # Unrealised P&L
            if is_open:
                unreal = pos.get("unreal")
                if unreal is not None:
                    unreal_str = f"${unreal:+,.2f}"
                    unreal_col = _t("GREEN") if unreal >= 0 else _t("RED")
                else:
                    diff = current - entry
                    if direction == "SELL":
                        diff = -diff
                    unreal_str = f"~{diff:+.2f}pt"
                    unreal_col = _t("GREEN") if diff >= 0 else _t("RED")
            else:
                pnl_pts = pos.get("pnl_pts")
                close_p = pos.get("close_price")
                if pnl_pts is not None:
                    unreal_str = f"{pnl_pts:+.1f}pt"
                    unreal_col = _t("GREEN") if pnl_pts >= 0 else _t("RED")
                elif close_p is not None:
                    diff = (close_p - entry) if direction == "BUY" else (entry - close_p)
                    unreal_str = f"{diff:+.2f}pt"
                    unreal_col = _t("GREEN") if diff >= 0 else _t("RED")
                else:
                    unreal_str, unreal_col = "—", _t("MUTED")

            # Duration
            open_time = pos.get("open_time")
            if is_open and open_time:
                try:
                    ot = open_time if isinstance(open_time, datetime) else open_time.to_pydatetime()
                    if ot.tzinfo is None:
                        ot = ot.replace(tzinfo=UTC_TZ)
                    dur_str = _fmt_duration(datetime.now(UTC_TZ) - ot)
                except Exception:
                    dur_str = pos.get("duration", "—")
            else:
                dur_str = pos.get("duration", "—")

            sc_map = {"OPEN": _t("ACCENT"), "CLOSED": _t("MUTED"),
                      "SL HIT": _t("RED"), "TP HIT": _t("GREEN")}
            status_col = sc_map.get(status, _t("MUTED"))

            def _f(v, d=3):
                try:    return f"{float(v):.{d}f}"
                except: return "—"

            cells = [
                (str(pos.get("id", "?")),      _t("TEXT2")),
                (str(pos.get("symbol", "—")),  _t("TEXT")),
                (direction,                     dir_col),
                (_f(entry),                     _t("TEXT")),
                (_f(current),                   dir_col if is_open else _t("MUTED")),
                (_f(sl),                        _t("RED")),
                (_f(tp1),                       _t("GREEN")),
                (_f(lots, 2),                   _t("ACCENT")),
                (unreal_str,                    unreal_col),
                (dur_str,                       _t("TEXT2")),
                (status,                        status_col),
            ]

            x = 4
            for (text, col), w in zip(cells, PM_WIDTHS):
                painter.setPen(QColor(col))
                painter.drawText(QRect(x + 4, y0, w - 6, PM_ROW_H),
                                 Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                                 str(text)[:14])
                x += w

            # Live close button
            if mgr._live_mode and is_open and pos.get("source") == "live":
                bx = W - 32
                by = y0 + 4
                bw, bh = 26, PM_ROW_H - 8
                painter.fillRect(bx, by, bw, bh, QColor(_t("RED")))
                painter.setPen(QColor(_t("BG")))
                painter.setFont(qfont(9, bold=True))
                painter.drawText(QRect(bx, by, bw, bh),
                                 Qt.AlignmentFlag.AlignCenter, "✕")
                painter.setFont(qfont(8))

            # Open accent bar — 3px left edge
            if is_open:
                painter.fillRect(0, y0 + 2, 3, PM_ROW_H - 4, QColor(dir_col))

        painter.end()

    def mousePressEvent(self, event: QMouseEvent):
        mgr = self._mgr
        if not mgr._live_mode:
            return
        rows = list(reversed(mgr._positions))
        n    = len(rows)
        click_y = int(event.position().y()) + mgr._scroll_y - HDR_H - 1
        row_idx = click_y // PM_ROW_H
        if row_idx < 0 or row_idx >= n:
            return
        pos = rows[row_idx]
        if pos.get("status") != "OPEN" or pos.get("source") != "live":
            return
        if int(event.position().x()) >= self.width() - 34:
            mgr._close_position(pos["ticket"])

    def sizeHint(self) -> QSize:
        n = len(self._mgr._positions)
        return QSize(sum(PM_WIDTHS), HDR_H + 1 + max(n, 4) * PM_ROW_H)


class PositionManager(QFrame):
    """Drop-in PyQt6 replacement for the Tkinter PositionManager."""

    LIVE_POLL_S = 3
    MAX_CLOSED  = 50

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._positions: List[dict] = []
        self._live_mode = False
        self._config    = None
        self._next_id   = 1
        self._scroll_y  = 0

        # ── Toolbar ──
        self._toolbar = QWidget(self)
        self._toolbar.setFixedHeight(34)
        self._toolbar.setStyleSheet(f"background:{_t('BG3')};")

        tl = QHBoxLayout(self._toolbar)
        tl.setContentsMargins(8, 0, 8, 0)
        tl.setSpacing(10)

        self._mode_lbl = QLabel("BACKTEST")
        self._mode_lbl.setFont(qfont(8, bold=True))
        self._mode_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
        tl.addWidget(self._mode_lbl)

        self._summary_lbl = QLabel("No positions")
        self._summary_lbl.setFont(qfont(7))
        self._summary_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        tl.addWidget(self._summary_lbl)
        tl.addStretch()

        self._clear_btn = QPushButton("CLEAR CLOSED")
        self._clear_btn.setFont(qfont(7))
        self._clear_btn.setFixedHeight(24)
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setStyleSheet(
            f"QPushButton{{background:{_t('BG3')};color:{_t('MUTED')};border:none;padding:2px 8px;}}"
            f"QPushButton:hover{{color:{_t('TEXT')};}}"
        )
        self._clear_btn.clicked.connect(self._clear_closed)
        tl.addWidget(self._clear_btn)

        # ── Canvas + scrollbar ──
        self._canvas = _PosCanvas(self)
        self._vbar   = QScrollBar(Qt.Orientation.Vertical, self)
        self._vbar.setSingleStep(PM_ROW_H)
        self._vbar.valueChanged.connect(self._on_scrollbar)

        # ── Poll timer ──
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self.LIVE_POLL_S * 1000)
        self._poll_timer.timeout.connect(self._fetch_mt5_positions)

        # ── Redraw timer ──
        self._redraw_timer = QTimer(self)
        self._redraw_timer.setSingleShot(True)
        self._redraw_timer.setInterval(30)
        self._redraw_timer.timeout.connect(self._canvas.update)

    # ── Layout ────────────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        W = self.width()
        H = self.height()
        tb_h = self._toolbar.height()
        sb_w = self._vbar.sizeHint().width()
        self._toolbar.setGeometry(0, 0, W, tb_h)
        self._canvas.setGeometry(0, tb_h, W - sb_w, H - tb_h)
        self._vbar.setGeometry(W - sb_w, tb_h, sb_w, H - tb_h)
        self._update_scrollbar()
        self._canvas.update()

    def wheelEvent(self, event: QWheelEvent):
        delta = -event.angleDelta().y() // 8
        self._vbar.setValue(max(0, min(self._vbar.maximum(), self._vbar.value() + delta)))
        event.accept()

    # ── Public API ────────────────────────────────────────────────────────────

    def set_mode(self, live: bool, config=None):
        self._live_mode = live
        self._config    = config
        self._mode_lbl.setText("LIVE  MT5" if live else "BACKTEST")
        if live:
            self._poll_timer.start()
        else:
            self._poll_timer.stop()

    def reset(self):
        self._positions.clear()
        self._next_id  = 1
        self._scroll_y = 0
        self._update_scrollbar()
        self._canvas.update()
        self._update_summary()

    def live_open_count(self) -> int:
        """Return the number of live positions currently OPEN (source=='live')."""
        return sum(
            1 for p in self._positions
            if p.get("source") == "live" and p.get("status") == "OPEN"
        )

    def add_live_provisional(self, r: dict):
        """
        Immediately inject a provisional live position row the moment an order
        is placed — before the 3-s MT5 poll has a chance to discover it.

        The row is tagged source='live' and status='OPEN' with no ticket yet
        (ticket=None).  When _fetch_mt5_positions() next runs it will find the
        real MT5 position and either:
          - match on ticket and update current/unreal/duration (normal path), or
          - add a fresh MT5-sourced row (which is fine — the provisional has no
            ticket so the dedup check won't collide).

        To avoid showing a ghost row if MT5 never confirms the order, the
        provisional is replaced the first time _fetch_mt5_positions() runs and
        adds a real row; any unmatched provisional with status still "OPEN" and
        ticket=None is removed at that point.
        """
        direction = r.get("direction") or r.get("signal", "")
        if direction not in ("BUY", "SELL"):
            return
        entry = r.get("entry") or 0.0
        pos = {
            "id":          self._next_id,
            "ticket":      None,          # unknown until MT5 confirms
            "symbol":      r.get("symbol", "XAUUSD"),
            "direction":   direction,
            "entry":       entry,
            "current":     entry,
            "sl":          r.get("sl") or r.get("stop_loss") or 0.0,
            "tp1":         r.get("tp1") or 0.0,
            "lots":        r.get("lots") or r.get("lot_size") or 0.0,
            "open_time":   r.get("open_time") or r.get("time"),
            "status":      "OPEN",
            "close_price": None,
            "close_time":  None,
            "source":      "live",
            "provisional": True,          # flagged so _fetch_mt5_positions can clean it up
            "unreal":      None,
            "duration":    "0s",
            "pnl_pts":     None,
        }
        self._next_id += 1
        self._positions.append(pos)
        self._schedule_redraw()
        self._update_summary()

    def add_bt_position(self, r: dict):
        direction = r.get("direction") or r.get("signal", "")
        if direction not in ("BUY", "SELL"):
            return
        entry       = r.get("entry") or 0.0
        pnl         = r.get("pnl")
        status      = r.get("status", "OPEN")
        close_price = r.get("trail_exit")
        pos = {
            "id":          self._next_id,
            "symbol":      r.get("symbol", "XAUUSD"),
            "direction":   direction,
            "entry":       entry,
            "current":     close_price if close_price is not None else entry,
            "sl":          r.get("sl") or r.get("stop_loss") or 0.0,
            "tp1":         r.get("tp1") or 0.0,
            "lots":        r.get("lots") or r.get("lot_size") or 0.0,
            "open_time":   r.get("open_time") or r.get("time"),
            "status":      status,
            "close_price": close_price,
            "close_time":  r.get("time"),
            "source":      "backtest",
            "unreal":      pnl,
            "pnl_pts":     r.get("trail_pnl_pts"),
        }
        self._next_id += 1
        self._positions.append(pos)
        closed = [p for p in self._positions if p["status"] != "OPEN"]
        if len(closed) > self.MAX_CLOSED:
            self._positions.remove(closed[0])
        self._schedule_redraw()
        self._update_summary()

    def recolour(self):
        self._toolbar.setStyleSheet(f"background:{_t('BG3')};")
        self._mode_lbl.setStyleSheet(f"color:{_t('MUTED')};background:transparent;")
        self._summary_lbl.setStyleSheet(f"color:{_t('TEXT2')};background:transparent;")
        self._canvas.update()

    # ── Live polling ──────────────────────────────────────────────────────────

    def _fetch_mt5_positions(self):
        try:
            import MetaTrader5 as mt5
            raw   = mt5.positions_get() or []
            magic = getattr(self._config, "MAGIC", 0) if self._config else 0
            tick_map = {}
            for p in raw:
                tick_map.setdefault(p.symbol, mt5.symbol_info_tick(p.symbol))

            live_ids = set()
            for p in raw:
                if magic and p.magic != magic:
                    continue
                live_ids.add(p.ticket)
                tick      = tick_map.get(p.symbol)
                curr      = (tick.bid if p.type == 0 else tick.ask) if tick else p.price_open
                unreal    = p.profit
                duration  = _fmt_duration(
                    datetime.now(UTC_TZ) - datetime.fromtimestamp(p.time, tz=UTC_TZ))
                direction = "BUY" if p.type == 0 else "SELL"
                existing  = next((x for x in self._positions
                                  if x.get("ticket") == p.ticket), None)
                if existing:
                    existing["current"]     = curr
                    existing["unreal"]      = unreal
                    existing["duration"]    = duration
                    existing["status"]      = "OPEN"
                    existing["provisional"] = False   # confirmed by MT5
                else:
                    # Before adding a fresh row from MT5, absorb any matching
                    # provisional row (same symbol+direction, ticket=None, OPEN).
                    provisional = next(
                        (x for x in self._positions
                         if x.get("provisional")
                         and x.get("ticket") is None
                         and x.get("source") == "live"
                         and x.get("status") == "OPEN"
                         and x.get("symbol") == p.symbol
                         and x.get("direction") == direction),
                        None,
                    )
                    if provisional:
                        # Upgrade the provisional in-place — preserves its list
                        # position (oldest-first ordering stays intact).
                        provisional["ticket"]      = p.ticket
                        provisional["id"]          = p.ticket
                        provisional["entry"]       = p.price_open
                        provisional["current"]     = curr
                        provisional["sl"]          = p.sl
                        provisional["tp1"]         = p.tp
                        provisional["lots"]        = p.volume
                        provisional["open_time"]   = datetime.fromtimestamp(
                                                         p.time, tz=NAIROBI_TZ)
                        provisional["unreal"]      = unreal
                        provisional["duration"]    = duration
                        provisional["provisional"] = False
                    else:
                        self._positions.append({
                            "id":          p.ticket,
                            "ticket":      p.ticket,
                            "symbol":      p.symbol,
                            "direction":   direction,
                            "entry":       p.price_open,
                            "current":     curr,
                            "sl":          p.sl,
                            "tp1":         p.tp,
                            "lots":        p.volume,
                            "open_time":   datetime.fromtimestamp(p.time, tz=NAIROBI_TZ),
                            "status":      "OPEN",
                            "close_price": None,
                            "close_time":  None,
                            "source":      "live",
                            "provisional": False,
                            "unreal":      unreal,
                            "duration":    duration,
                            "pnl_pts":     None,
                        })

            # Mark closed any tracked live positions that MT5 no longer reports.
            # Also remove stale provisionals (ticket=None) that MT5 never confirmed —
            # this can happen if the order was rejected after send_order returned True
            # due to a race before MT5 persisted it (rare but possible).
            for pos in self._positions:
                if pos.get("source") == "live" and pos.get("status") == "OPEN":
                    if pos.get("provisional") and pos.get("ticket") is None:
                        # Still unconfirmed — leave it for one more poll cycle;
                        # mark it as "stale" on second miss so it doesn't linger.
                        if pos.get("_provisional_miss"):
                            pos["status"] = "CLOSED"
                            if not pos.get("close_time"):
                                pos["close_time"] = datetime.now(NAIROBI_TZ)
                        else:
                            pos["_provisional_miss"] = True
                    elif pos.get("ticket") not in live_ids:
                        pos["status"] = "CLOSED"
                        if not pos.get("close_time"):
                            pos["close_time"] = datetime.now(NAIROBI_TZ)

            self._schedule_redraw()
            self._update_summary()
        except Exception:
            pass

    def finalize_live_position(
        self,
        position_ticket: int,
        close_price: float | None,
        close_time,
        profit: float,
        swap: float = 0.0,
        commission: float = 0.0,
    ) -> bool:
        """
        Called from the mt5_deals handler once a closing deal arrives.

        Stamps the matching live position with its real close price, close time,
        and final P&L so the positions tab renders correct numbers instead of "—".

        Uses d.position (the position ticket) — NOT d.order (the closing order
        ticket) — because _pos_manager tracks positions by p.ticket which equals
        d.position, not d.order.

        Returns True if a matching OPEN position was found and updated.
        """
        net_pnl = profit + swap + commission
        for pos in self._positions:
            if pos.get("ticket") == position_ticket and pos.get("source") == "live":
                pos["status"]      = "CLOSED"
                pos["close_price"] = close_price
                pos["close_time"]  = close_time
                pos["unreal"]      = net_pnl          # final realised P&L in $
                pos["profit"]      = profit
                pos["swap"]        = swap
                pos["commission"]  = commission
                # pnl_pts: point difference for display in the P&L column
                if close_price is not None:
                    entry = pos.get("entry", 0.0) or 0.0
                    direction = pos.get("direction", "BUY")
                    pos["pnl_pts"] = (
                        (close_price - entry) if direction == "BUY"
                        else (entry - close_price)
                    )
                # Duration: freeze it at close time
                open_time = pos.get("open_time")
                if open_time and close_time:
                    try:
                        ot = open_time if isinstance(open_time, datetime)                              else open_time.to_pydatetime()
                        if ot.tzinfo is None:
                            ot = ot.replace(tzinfo=UTC_TZ)
                        ct = close_time if isinstance(close_time, datetime)                              else datetime.now(NAIROBI_TZ)
                        if ct.tzinfo is None:
                            ct = ct.replace(tzinfo=NAIROBI_TZ)
                        pos["duration"] = _fmt_duration(ct - ot)
                    except Exception:
                        pass
                self._schedule_redraw()
                self._update_summary()
                return True
        return False

    def _close_position(self, ticket: int):
        try:
            import MetaTrader5 as mt5
            pos = mt5.positions_get(ticket=ticket)
            if not pos:
                return
            p    = pos[0]
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick:
                return
            close_type  = mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY
            close_price = tick.bid            if p.type == 0 else tick.ask
            req = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       p.symbol,
                "volume":       p.volume,
                "type":         close_type,
                "price":        close_price,
                "position":     ticket,
                "deviation":    20,
                "magic":        p.magic,
                "comment":      "QUANTER_CLOSE",
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": mt5.ORDER_FILLING_IOC,
            }
            result = mt5.order_send(req)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                for pos_d in self._positions:
                    if pos_d.get("ticket") == ticket:
                        pos_d["status"]      = "CLOSED"
                        pos_d["close_time"]  = datetime.now(NAIROBI_TZ)
                        pos_d["close_price"] = close_price
                self._schedule_redraw()
                self._update_summary()
        except Exception:
            pass

    # ── Internal ──────────────────────────────────────────────────────────────

    def _schedule_redraw(self):
        if not self._redraw_timer.isActive():
            self._redraw_timer.start()

    def _update_scrollbar(self):
        body_h  = self._canvas.height() - HDR_H - 1
        content = len(self._positions) * PM_ROW_H
        maximum = max(0, content - body_h)
        self._vbar.setMaximum(maximum)
        self._vbar.setPageStep(max(1, body_h))
        self._scroll_y = min(self._scroll_y, maximum)

    def _on_scrollbar(self, value: int):
        self._scroll_y = value
        self._canvas.update()

    def _clear_closed(self):
        self._positions = [p for p in self._positions if p.get("status") == "OPEN"]
        self._scroll_y  = 0
        self._update_scrollbar()
        self._schedule_redraw()
        self._update_summary()

    def _update_summary(self):
        open_  = sum(1 for p in self._positions if p.get("status") == "OPEN")
        closed = [p for p in self._positions if p.get("status") != "OPEN"]
        wins   = sum(1 for p in closed if p.get("status") == "TP HIT")
        losses = sum(1 for p in closed if p.get("status") == "SL HIT")
        net    = sum(p.get("unreal") or 0.0 for p in closed if p.get("source") == "backtest")
        pnl_s  = f"   Net ${net:+,.2f}" if net != 0.0 else ""
        wr_s   = f"   WR {wins/(wins+losses)*100:.0f}%" if (wins + losses) > 0 else ""
        self._summary_lbl.setText(
            f"Open: {open_}   Closed: {len(closed)}   W:{wins} L:{losses}{wr_s}{pnl_s}")