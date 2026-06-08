"""
execution/executor.py
=====================
TradeExecutor — Module 7

EXIT STRUCTURE (per trade)
--------------------------
  Hard SL   : placed beyond BOS origin (set by ScalpEngine/RiskManager)
  Hard TP   : entry ± 2500 pts (250 pips) — sent to broker as the ceiling exit
  Trail gap : 500 pts (50 pips) — trailing SL distance once trail is active
  Trail act : 100 pts (10 pips) — trail activates after this profit is reached

Priority of exits:
  1. Hard SL   — price reverses to original stop (full loss)
  2. Trail SL  — price extends, trail locks in, then reverses (partial/full profit)
  3. Hard TP   — price reaches 2500 pts profit (broker closes; trail likely hit first)

The client-side trailing stop monitor runs in a background thread polling every
TRAIL_POLL_SECONDS, adjusting SL upward (BUY) or downward (SELL) as price extends.
SL only ever moves in the favourable direction (ratchet — never widened).

This is the only module that calls MT5 order functions.
"""

import logging
import threading
import time

import MetaTrader5 as mt5

from core.config  import Config
from core.models  import TradeSignal

class TradeExecutor:
    """
    Sends market orders to MT5 and manages the trailing stop monitor.
    Exit distances (TP ceiling, trail gap, trail activation) are read from
    SYMBOL_PARAMS via config.symbol_param() so they scale correctly for each
    instrument rather than being hardcoded for XAUUSD.
    """

    def __init__(self, config: Config):
        self.config      = config
        self.log         = logging.getLogger(__name__)
        self._trail_thread: threading.Thread | None = None
        self._stop_trail  = threading.Event()

    # ── Public API ────────────────────────────────────────────────────────────

    def has_open_position(self) -> bool:
        positions = mt5.positions_get(symbol=self.config.SYMBOL)
        if positions is None:
            return False
        return any(p.magic == self.config.MAGIC for p in positions)

    def send_order(self, signal: TradeSignal) -> bool:
        """
        Place a market order.

        Broker SL strategy
        ------------------
        The engine computes a tight structural SL (5–15 pts).  Most brokers
        enforce a minimum stop distance (Pepperstone XAUUSD ~30–100 pts).
        Sending the structural SL directly causes "Invalid stops".

        Solution: the initial broker SL is placed at the TRAIL GAP distance
        from the current price (same distance the trailing stop will use once
        it takes over).  This is always ≥ the broker minimum.  If the broker's
        freeze level is even wider, we extend further to satisfy it.

        The structural SL from the signal is stored as metadata (logged) but
        is NOT sent to the broker — the trailing stop is the real exit mechanism.

        TP sent to broker = entry ± TP_HARD_PTS (safety ceiling).
        """
        if signal.signal not in ("BUY", "SELL"):
            self.log.warning(f"Cannot send order — signal is '{signal.signal}'")
            return False

        if self.has_open_position():
            self.log.warning("Existing position — skipping (one trade per cycle).")
            return False

        symbol_info = mt5.symbol_info(self.config.SYMBOL)
        if symbol_info is None:
            self.log.error("Cannot fetch symbol_info — order aborted.")
            return False
        point = symbol_info.point

        tp_hard_pts   = self.config.symbol_param("TP_HARD_PTS")
        trail_gap_pts = self.config.symbol_param("TRAIL_GAP_PTS")
        trail_act_pts = self.config.symbol_param("TRAIL_ACT_PTS")

        # ── Current price ─────────────────────────────────────────────────────
        tick = mt5.symbol_info_tick(self.config.SYMBOL)
        if tick is None:
            self.log.error("Cannot fetch tick — order aborted.")
            return False
        exec_price = tick.ask if signal.signal == "BUY" else tick.bid
        sign       = 1 if signal.signal == "BUY" else -1

        # ── Hard TP (broker ceiling) ───────────────────────────────────────────
        tp_dist = tp_hard_pts * point
        hard_tp = round(exec_price + sign * tp_dist, symbol_info.digits)

        # ── Broker SL = trail gap distance from exec price ─────────────────────
        # Use the GUI-configured trail gap so the initial SL always satisfies the
        # broker's minimum stop distance requirement.
        # Also check the broker's own stop_level and expand if needed.
        min_broker_pts = max(
            trail_gap_pts,                      # user trail gap (e.g. 500 pts)
            int(symbol_info.trade_stops_level), # broker hard minimum (pts)
        )
        broker_sl_dist = min_broker_pts * point
        broker_sl      = round(exec_price - sign * broker_sl_dist, symbol_info.digits)

        order_type = (
            mt5.ORDER_TYPE_BUY if signal.signal == "BUY" else mt5.ORDER_TYPE_SELL
        )

        request = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       self.config.SYMBOL,
            "volume":       signal.lot_size,
            "type":         order_type,
            "price":        exec_price,
            "sl":           broker_sl,
            "tp":           hard_tp,
            "deviation":    self.config.SLIPPAGE,
            "magic":        self.config.MAGIC,
            "comment":      "ICT_SMC_BOT",
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        result = mt5.order_send(request)

        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            err = result.comment if result else "None"
            self.log.error(f"Order FAILED: {err}")
            # Log the full request for debugging
            self.log.error(
                f"  Request: {signal.signal} {signal.lot_size}L "
                f"@ {exec_price:.3f} SL={broker_sl:.3f} TP={hard_tp:.3f} "
                f"stop_level={symbol_info.trade_stops_level}pt "
                f"trail_gap={trail_gap_pts}pt"
            )
            return False

        self.log.info(
            f"✅ Order PLACED | {signal.signal} {signal.lot_size} lots "
            f"@ {exec_price:.3f} | "
            f"BrokerSL={broker_sl:.3f} ({min_broker_pts}pt from price) | "
            f"StructuralSL={signal.stop_loss:.3f} (engine ref, not sent) | "
            f"HardTP={hard_tp:.3f} (+{tp_hard_pts}pt) | "
            f"Trail: gap={trail_gap_pts}pt act={trail_act_pts}pt"
        )
        self._ensure_trail_running()
        return True

    def start_trailing_monitor(self) -> None:
        """Explicitly start the trailing stop monitor (e.g. on reconnect)."""
        self._ensure_trail_running()

    def stop_trailing_monitor(self) -> None:
        self._stop_trail.set()
        if self._trail_thread and self._trail_thread.is_alive():
            self._trail_thread.join(timeout=10)
        self.log.info("Trailing stop monitor stopped.")

    # ── Trailing stop internals ───────────────────────────────────────────────

    def _ensure_trail_running(self) -> None:
        if self._trail_thread and self._trail_thread.is_alive():
            return
        self._stop_trail.clear()
        self._trail_thread = threading.Thread(
            target=self._trail_loop,
            daemon=True,
            name="TrailingStopMonitor",
        )
        self._trail_thread.start()
        self.log.info(
            f"Trail monitor started | gap={self.config.symbol_param('TRAIL_GAP_PTS')}pt "
            f"act={self.config.symbol_param('TRAIL_ACT_PTS')}pt poll={self.config.TRAIL_POLL_SECONDS}s"
        )

    def _trail_loop(self) -> None:
        poll = self.config.TRAIL_POLL_SECONDS
        while not self._stop_trail.is_set():
            try:
                self._update_trailing_stops()
            except Exception as exc:
                self.log.warning(f"Trail loop error: {exc}")
            self._stop_trail.wait(timeout=poll)

    def _update_trailing_stops(self) -> None:
        """
        For every open position: compute 500-pt trailing SL and move it
        in the favourable direction once 100 pts of profit is reached.
        """
        positions = mt5.positions_get(symbol=self.config.SYMBOL)
        if not positions:
            return

        symbol_info = mt5.symbol_info(self.config.SYMBOL)
        if symbol_info is None:
            return
        point = symbol_info.point

        trail_gap   = self.config.symbol_param("TRAIL_GAP_PTS") * point
        activate    = self.config.symbol_param("TRAIL_ACT_PTS") * point
        tick = mt5.symbol_info_tick(self.config.SYMBOL)
        if tick is None:
            return
        bid, ask = tick.bid, tick.ask

        for pos in positions:
            if pos.magic != self.config.MAGIC:
                continue

            entry = pos.price_open

            if pos.type == mt5.ORDER_TYPE_BUY:
                if bid - entry < activate:
                    continue
                new_sl = round(bid - trail_gap, symbol_info.digits)
                if new_sl > pos.sl:
                    self._modify_sl(pos.ticket, new_sl, pos.tp)
                    self.log.info(
                        f"  📈 Trail BUY #{pos.ticket} | "
                        f"bid={bid:.3f} SL {pos.sl:.3f}→{new_sl:.3f}"
                    )

            elif pos.type == mt5.ORDER_TYPE_SELL:
                if entry - ask < activate:
                    continue
                new_sl = round(ask + trail_gap, symbol_info.digits)
                if new_sl < pos.sl or pos.sl == 0:
                    self._modify_sl(pos.ticket, new_sl, pos.tp)
                    self.log.info(
                        f"  📉 Trail SELL #{pos.ticket} | "
                        f"ask={ask:.3f} SL {pos.sl:.3f}→{new_sl:.3f}"
                    )

    def _modify_sl(self, ticket: int, new_sl: float, tp: float) -> None:
        request = {
            "action":   mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "sl":       new_sl,
            "tp":       tp,
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            err = result.comment if result else "None"
            self.log.warning(f"  Trail SL modify failed (#{ticket}): {err}")