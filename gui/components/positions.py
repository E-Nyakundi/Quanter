"""
gui/components/positions.py
============================
PositionManager — virtualised canvas table of open and recently closed positions.

Constants
---------
PM_COLS    — column header labels
PM_WIDTHS  — pixel widths for each column
PM_ROW_H   — row height in pixels
"""

from __future__ import annotations

import tkinter as tk
from datetime import datetime, timezone, timedelta
from typing import List

from gui.theme import _t, _tag, FONT_LABEL, FONT_SMALL, FONT_TINY

UTC_TZ     = timezone.utc
NAIROBI_TZ = timezone(timedelta(hours=3))

PM_COLS   = ["#",  "SYMBOL", "DIR", "ENTRY",  "CURR",  "SL",    "TP1",   "LOTS", "UNREAL P&L", "DURATION", "STATUS"]
PM_WIDTHS = [28,    72,       50,    80,        80,      80,       80,     52,      105,           88,         70]
PM_ROW_H  = 24


def _fmt_duration(td) -> str:
    """Format a timedelta as '2d 3h', '45m', '30s' etc."""
    try:
        total_s = int(td.total_seconds())
        if total_s < 0:
            return "—"
        d, rem  = divmod(total_s, 86400)
        h, rem  = divmod(rem, 3600)
        m, s    = divmod(rem, 60)
        if d:
            return f"{d}d {h}h"
        if h:
            return f"{h}h {m}m"
        if m:
            return f"{m}m"
        return f"{s}s"
    except Exception:
        return "—"


class PositionManager(tk.Frame):
    """
    Shows open (and recently closed) positions.

    Backtest mode  — fed by add_bt_position() from _process_result; no MT5 calls.
    Live mode      — background poller hits MT5 every LIVE_POLL_S seconds and
                     refreshes the table.  A ✕ close button on each row sends
                     a market-close order.

    Columns:
      #  SYMBOL  DIR  ENTRY  CURR  SL  TP1  LOTS  UNREAL P&L  DURATION  STATUS
    """

    LIVE_POLL_S  = 3
    MAX_CLOSED   = 50   # keep last N closed positions in the table

    def __init__(self, parent: tk.Widget, **kwargs):
        super().__init__(parent, bg=_t("BG"), **kwargs)
        _tag(self, "bg")

        # ── Toolbar ──────────────────────────────────────────────────────────
        toolbar = tk.Frame(self, bg=_t("BG3"), height=32)
        _tag(toolbar, "canvas_bg3")
        toolbar.pack(fill="x")
        toolbar.pack_propagate(False)

        self._mode_lbl = tk.Label(toolbar, text="BACKTEST", bg=_t("BG3"),
                                  fg=_t("MUTED"), font=("Courier New", 8, "bold"),
                                  padx=10)
        _tag(self._mode_lbl, "canvas_bg3", "muted")
        self._mode_lbl.pack(side="left", pady=6)

        self._summary_lbl = tk.Label(toolbar, text="No positions", bg=_t("BG3"),
                                     fg=_t("TEXT2"), font=FONT_TINY, padx=10)
        _tag(self._summary_lbl, "canvas_bg3", "text2")
        self._summary_lbl.pack(side="left")

        clear_btn = tk.Button(toolbar, text="CLEAR CLOSED", bg=_t("BG3"),
                              fg=_t("MUTED"), font=FONT_TINY, relief="flat",
                              cursor="hand2", padx=8,
                              command=self._clear_closed)
        _tag(clear_btn, "btn_normal")
        clear_btn.pack(side="right", padx=6, pady=4)

        # ── Header ───────────────────────────────────────────────────────────
        hdr = tk.Canvas(self, bg=_t("BG3"), height=26, highlightthickness=0)
        _tag(hdr, "canvas_bg3")
        hdr.pack(fill="x")
        self._hdr = hdr
        self._draw_header()

        sep = tk.Frame(self, bg=_t("BORDER"), height=1)
        _tag(sep, "border_line")
        sep.pack(fill="x")

        # ── Body canvas with scrollbar ────────────────────────────────────────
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
        self._cv.bind("<MouseWheel>", self._mouse_wheel)
        self._cv.bind("<Button-4>",   self._mouse_wheel)
        self._cv.bind("<Button-5>",   self._mouse_wheel)
        self._cv.bind("<Button-1>",   self._on_click)

        # ── State ─────────────────────────────────────────────────────────────
        self._positions: List[dict]    = []
        self._live_mode: bool          = False
        self._config                   = None
        self._poll_after               = None
        self._next_id                  = 1
        self._pending_redraw: bool     = False

    # ── Public API ─────────────────────────────────────────────────────────────

    def set_mode(self, live: bool, config=None):
        self._live_mode = live
        self._config    = config
        self._mode_lbl.config(text="LIVE  MT5" if live else "BACKTEST")
        if live:
            self._start_live_poll()
        else:
            self._stop_live_poll()

    def reset(self):
        self._positions.clear()
        self._next_id = 1
        self._schedule_redraw()
        self._update_summary()

    def add_bt_position(self, r: dict):
        """Called from _process_result for each BUY/SELL signal in backtest."""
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

        # Cull oldest closed if over limit
        closed = [p for p in self._positions if p["status"] != "OPEN"]
        if len(closed) > self.MAX_CLOSED:
            self._positions.remove(closed[0])
        self._schedule_redraw()
        self._update_summary()

    def recolour(self):
        self._hdr.configure(bg=_t("BG3"))
        self._draw_header()
        self._cv.configure(bg=_t("BG"))
        self._redraw()

    # ── Live polling ──────────────────────────────────────────────────────────

    def _start_live_poll(self):
        self._stop_live_poll()
        self._live_poll()

    def _stop_live_poll(self):
        if self._poll_after is not None:
            try:
                self.after_cancel(self._poll_after)
            except Exception:
                pass
            self._poll_after = None

    def _fetch_mt5_positions(self):
        """Fetch open positions from MT5 and refresh table (no scheduling)."""
        try:
            import MetaTrader5 as mt5
            raw = mt5.positions_get()
            if raw is None:
                raw = []
            magic = getattr(self._config, "MAGIC", 0) if self._config else 0
            tick_map = {}
            for p in raw:
                tick_map.setdefault(p.symbol, mt5.symbol_info_tick(p.symbol))

            live_ids = set()
            for p in raw:
                if magic and p.magic != magic:
                    continue
                live_ids.add(p.ticket)
                tick     = tick_map.get(p.symbol)
                curr     = (tick.bid if p.type == 0 else tick.ask) if tick else p.price_open
                unreal   = p.profit
                duration = _fmt_duration(
                    datetime.now(UTC_TZ) -
                    datetime.fromtimestamp(p.time, tz=UTC_TZ)
                )
                direction = "BUY" if p.type == 0 else "SELL"
                existing  = next((x for x in self._positions
                                  if x.get("ticket") == p.ticket), None)
                if existing:
                    existing["current"]  = curr
                    existing["unreal"]   = unreal
                    existing["duration"] = duration
                    existing["status"]   = "OPEN"
                else:
                    self._positions.append({
                        "id":        p.ticket,
                        "ticket":    p.ticket,
                        "symbol":    p.symbol,
                        "direction": direction,
                        "entry":     p.price_open,
                        "current":   curr,
                        "sl":        p.sl,
                        "tp1":       p.tp,
                        "lots":      p.volume,
                        "open_time": datetime.fromtimestamp(p.time, tz=NAIROBI_TZ),
                        "status":    "OPEN",
                        "close_price": None,
                        "close_time":  None,
                        "source":    "live",
                        "unreal":    unreal,
                        "duration":  duration,
                        "pnl_pts":   None,
                    })

            # Mark positions no longer in MT5 as closed
            for pos in self._positions:
                if pos.get("source") == "live" and pos.get("status") == "OPEN":
                    if pos.get("ticket") not in live_ids:
                        pos["status"] = "CLOSED"
                        pos["close_time"] = datetime.now(NAIROBI_TZ)

            self._schedule_redraw()
            self._update_summary()
        except Exception:
            pass

    def _live_poll(self):
        """Scheduled poller — fetches MT5 data then re-queues itself."""
        self._fetch_mt5_positions()
        self._poll_after = self.after(self.LIVE_POLL_S * 1000, self._live_poll)

    def _close_position(self, ticket: int):
        """Send a market close order for the given ticket."""
        try:
            import MetaTrader5 as mt5
            pos = mt5.positions_get(ticket=ticket)
            if not pos:
                return
            p    = pos[0]
            sym  = p.symbol
            info = mt5.symbol_info(sym)
            tick = mt5.symbol_info_tick(sym)
            if not info or not tick:
                return
            close_type  = mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY
            close_price = tick.bid            if p.type == 0 else tick.ask
            req = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       sym,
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

    # ── Interaction ───────────────────────────────────────────────────────────

    def _on_click(self, event):
        if not self._live_mode:
            return
        W        = self._cv.winfo_width()
        yview    = self._cv.yview()
        n        = len(self._positions)
        total_h  = n * PM_ROW_H
        top_px   = int(yview[0] * total_h)
        click_y  = event.y + top_px
        row_idx  = click_y // PM_ROW_H
        if row_idx >= n:
            return
        pos = list(reversed(self._positions))[row_idx]
        if pos.get("status") != "OPEN" or pos.get("source") != "live":
            return
        # Close button hit zone: last 30px of row
        if event.x >= W - 34:
            self._close_position(pos["ticket"])

    def _mouse_wheel(self, event):
        delta = -1 if (event.num == 5 or event.delta < 0) else 1
        self._cv.yview_scroll(-delta, "units")
        self._redraw()

    def _clear_closed(self):
        self._positions = [p for p in self._positions if p.get("status") == "OPEN"]
        self._schedule_redraw()
        self._update_summary()

    # ── Drawing ───────────────────────────────────────────────────────────────

    def _draw_header(self):
        self._hdr.delete("all")
        x = 4
        for head, w in zip(PM_COLS, PM_WIDTHS):
            self._hdr.create_text(x + 4, 13, text=head, anchor="w",
                                  fill=_t("MUTED"),
                                  font=("Courier New", 8, "bold"))
            x += w
        # Close column header (live only)
        self._hdr.create_text(x + 4, 13, text="CLOSE", anchor="w",
                              fill=_t("MUTED"), font=("Courier New", 8, "bold"))

    def _schedule_redraw(self):
        if not self._pending_redraw:
            self._pending_redraw = True
            self.after(30, self._do_redraw)

    def _do_redraw(self):
        self._pending_redraw = False
        self._redraw()

    def _redraw(self):
        c = self._cv
        c.delete("all")
        W = max(c.winfo_width(), 10)
        H = max(c.winfo_height(), 10)

        rows = list(reversed(self._positions))   # newest first
        n    = len(rows)
        if n == 0:
            c.create_text(W // 2, H // 2,
                          text="No positions yet",
                          fill=_t("MUTED"), font=FONT_LABEL, anchor="center")
            c.configure(scrollregion=(0, 0, W, H))
            return

        total_h = n * PM_ROW_H
        c.configure(scrollregion=(0, 0, W, max(total_h, H)))
        yview  = c.yview()
        top_px = int(yview[0] * total_h)
        bot_px = int(yview[1] * total_h)
        first  = max(0, top_px // PM_ROW_H)
        last   = min(n - 1, bot_px // PM_ROW_H + 1)

        for idx in range(first, last + 1):
            pos  = rows[idx]
            y0   = idx * PM_ROW_H - top_px
            y_c  = y0 + PM_ROW_H // 2

            status  = pos.get("status", "OPEN")
            is_open = (status == "OPEN")

            row_bg = _t("BG2") if idx % 2 == 0 else _t("BG")
            c.create_rectangle(0, y0, W, y0 + PM_ROW_H, fill=row_bg, outline="")

            direction = pos.get("direction", "")
            dir_col   = _t("GREEN") if direction == "BUY" else _t("RED")

            entry   = pos.get("entry",   0.0) or 0.0
            current = pos.get("current", entry) or entry
            sl      = pos.get("sl",      0.0) or 0.0
            tp1     = pos.get("tp1",     0.0) or 0.0
            lots    = pos.get("lots",    0.0) or 0.0

            # Unrealised P&L display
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
                    ot = open_time if isinstance(open_time, datetime) else \
                         open_time.to_pydatetime()
                    if ot.tzinfo is None:
                        ot = ot.replace(tzinfo=UTC_TZ)
                    dur_str = _fmt_duration(datetime.now(UTC_TZ) - ot)
                except Exception:
                    dur_str = pos.get("duration", "—")
            else:
                dur_str = pos.get("duration", "—")

            # Status colour
            sc_map = {
                "OPEN":    _t("ACCENT"),
                "CLOSED":  _t("MUTED"),
                "SL HIT":  _t("RED"),
                "TP HIT":  _t("GREEN"),
            }
            status_col = sc_map.get(status, _t("MUTED"))

            def _f(v, d=3):
                try: return f"{float(v):.{d}f}"
                except: return "—"

            cells = [
                (str(pos.get("id", "?")),        _t("TEXT2")),
                (str(pos.get("symbol", "—")),     _t("TEXT")),
                (direction,                        dir_col),
                (_f(entry),                        _t("TEXT")),
                (_f(current),                      dir_col if is_open else _t("MUTED")),
                (_f(sl),                           _t("RED")),
                (_f(tp1),                          _t("GREEN")),
                (_f(lots, 2),                      _t("ACCENT")),
                (unreal_str,                       unreal_col),
                (dur_str,                          _t("TEXT2")),
                (status,                           status_col),
            ]

            x = 4
            for (text, col), w in zip(cells, PM_WIDTHS):
                c.create_text(x + 4, y_c, text=str(text)[:14],
                              anchor="w", fill=col, font=FONT_SMALL)
                x += w

            # Live close button
            if self._live_mode and is_open and pos.get("source") == "live":
                btn_x = W - 32
                btn_y = y0 + 4
                c.create_rectangle(btn_x, btn_y, btn_x + 26, y0 + PM_ROW_H - 4,
                                   fill=_t("RED"), outline="")
                c.create_text(btn_x + 13, y_c, text="✕",
                              fill=_t("BG"), font=("Courier New", 9, "bold"),
                              anchor="center")

            # Open row accent bar on left edge
            if is_open:
                c.create_rectangle(0, y0 + 2, 3, y0 + PM_ROW_H - 2,
                                   fill=dir_col, outline="")

    def _update_summary(self):
        open_   = sum(1 for p in self._positions if p.get("status") == "OPEN")
        closed_ = [p for p in self._positions if p.get("status") != "OPEN"]
        wins    = sum(1 for p in closed_ if p.get("status") == "TP HIT")
        losses  = sum(1 for p in closed_ if p.get("status") == "SL HIT")
        net_pnl = sum(p.get("unreal") or 0.0 for p in closed_ if p.get("source") == "backtest")
        pnl_str = f"   Net ${net_pnl:+,.2f}" if net_pnl != 0.0 else ""
        wr_str  = f"   WR {wins/(wins+losses)*100:.0f}%" if (wins + losses) > 0 else ""
        self._summary_lbl.config(
            text=f"Open: {open_}   Closed: {len(closed_)}   W:{wins} L:{losses}{wr_str}{pnl_str}"
        )