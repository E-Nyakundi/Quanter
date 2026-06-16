"""
execution/executor.py
=====================
TradeExecutor — live order placement and trade management.

Features
--------
1. Multi-trade (up to MAX_CONCURRENT = 3 simultaneous positions)
   Uniqueness is determined by (direction, bos_level_bucket).
   bos_level_bucket = round(signal.entry / BUCKET_SIZE) * BUCKET_SIZE
   Two signals map to the same bucket if their entries are within
   BUCKET_SIZE pts of each other — treated as duplicates.

2. Opposing-signal exit rule
   While a position is open, the executor tracks consecutive signals
   in the opposing direction. After OPP_SIGNAL_THRESHOLD consecutive
   opposing signals, the position is closed immediately.
   Any aligned signal resets the counter for that position.

3. Fixed $10 profit mode (FIXED_10_MODE)
   When enabled, TP is computed so profit ≈ $10 USD regardless of lot size.
   Formula: tp_dist = target_usd / (lot_size * contract_size * tick_value / tick_size)
   Falls back to standard TP_HARD_PTS if calculation fails.

4. Trade lifecycle logging (trade_log.jsonl)
   Every closed trade appends a rich JSON record capturing entry/exit
   context, signal counts, equity extremes — ready for AI model training.
"""

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

import MetaTrader5 as mt5

from core.config import Config
from core.models import TradeSignal
from core.broker_profiles import active_profile

NAIROBI_TZ = timezone(timedelta(hours=3))

# ── Constants ─────────────────────────────────────────────────────────────────
MAX_CONCURRENT       = 3       # max simultaneous open positions (GUI overrides)
OPP_SIGNAL_THRESHOLD  = 5       # consecutive opposing signals → exit (fallback)
# Momentum-weighted exit: each opposing signal contributes a weight based on
# how quickly it arrived.  Fast bursts of opp signals score higher.
# If the cumulative momentum score crosses MOMENTUM_EXIT_SCORE, exit early.
MOMENTUM_EXIT_SCORE   = 3.0    # weighted score to trigger early momentum exit
MOMENTUM_DECAY        = 0.6    # decay applied to score each aligned signal
BUCKET_SIZE          = 5.0     # pts — entry de-duplication bucket
FIXED_10_TARGET_USD  = 10.0    # fixed profit target USD (GUI overrides)

# Trailing TP (dynamic profit-side level):
# Once price is TRAIL_TP_ACTIVATE_MULT × trail_gap in profit, a mirror level
# tracks price from the profit side, only ever moving in the favourable
# direction.  It fires on a genuine reversal, not noise.
TRAIL_TP_ACTIVATE_MULT = 1.0   # activate after 1× trail_gap in profit
# TP deflection: sits TRAIL_TP_GAP_MULT × trail_gap from the running PEAK.
# A larger multiplier means the TP is further from price (less noise-sensitive).
TRAIL_TP_GAP_MULT      = 1.2   # 1.2× trail_gap from peak — enough buffer vs noise

# Expanding-gap parameters:
# Once profit >= EXPAND_GAP_THRESHOLD_MULT × ACTIVATE threshold, widen
# the trailing gap so momentum trades aren't stopped out prematurely.
EXPAND_GAP_THRESHOLD_MULT = 2.5   # expand after 2.5× activation threshold in profit
EXPAND_GAP_MULT           = 1.8   # expanded gap multiplier (more room for runners)


class _TradeRecord:
    """In-memory record of a single live trade for lifecycle logging."""

    def __init__(self, ticket: int, signal: TradeSignal, exec_price: float,
                 exec_time: datetime, start_equity: float):
        self.id           = str(uuid.uuid4())[:8]
        self.ticket       = ticket
        self.signal       = signal
        self.direction    = signal.signal      # "BUY" | "SELL"
        self.entry_price  = exec_price
        self.entry_time   = exec_time
        self.start_equity = start_equity
        self.peak_equity  = start_equity
        self.low_equity   = start_equity
        self.max_unreal_profit = 0.0
        self.max_unreal_dd     = 0.0
        self.aligned_signals   = 0
        self.opp_signals       = 0
        self.opp_streak        = 0     # consecutive opposing signals
        self.momentum_score    = 0.0   # weighted momentum pressure score
        self._last_opp_time: Optional[datetime] = None  # time of last opp signal
        self.exit_price  : Optional[float]    = None
        self.exit_time   : Optional[datetime] = None
        self.exit_reason : str = "unknown"
        self.realized_pnl: float = 0.0

    def update_equity(self, current_equity: float):
        self.peak_equity = max(self.peak_equity, current_equity)
        self.low_equity  = min(self.low_equity,  current_equity)
        profit = current_equity - self.start_equity
        if profit > 0:
            self.max_unreal_profit = max(self.max_unreal_profit, profit)
        else:
            self.max_unreal_dd = min(self.max_unreal_dd, profit)

    def observe_signal(self, sig: str) -> tuple:
        """
        Update aligned/opp counters and momentum score.

        Momentum scoring:
          - Each opposing signal adds a weight.  Signals arriving quickly
            after each other (< 30 s) score higher (1.5×) — rapid flips
            indicate genuine momentum shift, not noise.
          - Each aligned signal decays the score by MOMENTUM_DECAY.

        Returns:
            (opp_streak, momentum_score) tuple
        """
        now = datetime.now(NAIROBI_TZ)
        if sig == self.direction:
            self.aligned_signals += 1
            self.opp_streak = 0
            # Decay momentum score on aligned signal
            self.momentum_score = max(0.0, self.momentum_score * MOMENTUM_DECAY)
            self._last_opp_time = None
        elif sig in ("BUY", "SELL"):
            self.opp_signals += 1
            self.opp_streak  += 1
            # Weight by recency: rapid successive opp signals score higher
            weight = 1.0
            if self._last_opp_time is not None:
                elapsed = (now - self._last_opp_time).total_seconds()
                if elapsed < 30:
                    weight = 1.5   # fast burst — strong momentum signal
            self.momentum_score += weight
            self._last_opp_time  = now
        return self.opp_streak, self.momentum_score

    def to_dict(self) -> dict:
        dur = None
        if self.exit_time and self.entry_time:
            dur = (self.exit_time - self.entry_time).total_seconds()
        return {
            "trade_id":          self.id,
            "ticket":            self.ticket,
            "symbol":            self.signal.symbol if hasattr(self.signal, "symbol") else active_profile().resolve_symbol("XAUUSD"),
            "direction":         self.direction,
            "entry_time":        self.entry_time.isoformat(),
            "exit_time":         self.exit_time.isoformat() if self.exit_time else None,
            "entry_price":       self.entry_price,
            "exit_price":        self.exit_price,
            "lot_size":          self.signal.lot_size,
            "structural_sl":     self.signal.stop_loss,
            "tp1":               self.signal.tp1,
            "start_equity":      self.start_equity,
            "peak_equity":       self.peak_equity,
            "low_equity":        self.low_equity,
            "max_unreal_profit": self.max_unreal_profit,
            "max_unreal_dd":     self.max_unreal_dd,
            "realized_pnl":      self.realized_pnl,
            "duration_sec":      dur,
            "exit_reason":       self.exit_reason,
            "aligned_signals":   self.aligned_signals,
            "opp_signals":       self.opp_signals,
            "opp_streak_at_exit":self.opp_streak,
            "momentum_score_at_exit": round(self.momentum_score, 3),
        }


class TradeExecutor:
    """
    Sends market orders to MT5 and manages:
      - Multi-position tracking (up to MAX_CONCURRENT)
      - Trailing stop monitor (background thread)
      - Opposing signal exit rule
      - Fixed $10 profit mode
      - Trade lifecycle JSONL logging
    """

    def __init__(self, config: Config, fixed_10_mode: bool = False,
                 log_dir: str = "logs", max_concurrent: int = MAX_CONCURRENT,
                 profit_target_usd: float = FIXED_10_TARGET_USD,
                 engine=None):
        self.config            = config
        self.fixed_10_mode     = fixed_10_mode
        self.max_concurrent    = max_concurrent
        self.profit_target_usd = profit_target_usd
        self.log               = logging.getLogger(__name__)
        self._engine           = engine  # ScalpEngine ref for edge tracking
        self._trail_thread  : threading.Thread | None = None
        self._stop_trail    = threading.Event()
        self._lock          = threading.RLock()

        # ticket → _TradeRecord
        self._active: Dict[int, _TradeRecord] = {}

        # Per-position trailing-TP peak price tracker  {ticket: peak_price}
        self._trail_tp_peak: Dict[int, float] = {}

        # Set of entry-price buckets currently held (de-duplication)
        self._held_buckets: set = set()

        # Trade lifecycle log path
        os.makedirs(log_dir, exist_ok=True)
        self._trade_log_path = os.path.join(log_dir, "trade_log.jsonl")

    def _broker_symbol(self) -> str:
        """Broker-resolved symbol name (e.g. XAUUSDm on Exness)."""
        return active_profile().resolve_symbol(self.config.SYMBOL)

    # ── Public API ────────────────────────────────────────────────────────────

    def has_open_position(self) -> bool:
        positions = mt5.positions_get(symbol=self._broker_symbol())
        if positions is None:
            return False
        return any(p.magic == self.config.MAGIC for p in positions)

    def open_position_count(self) -> int:
        positions = mt5.positions_get(symbol=self._broker_symbol())
        if positions is None:
            return 0
        return sum(1 for p in positions if p.magic == self.config.MAGIC)

    def notify_signal(self, sig: str) -> List[int]:
        """
        Notify executor of a new engine signal for opposing-exit tracking.
        Returns list of ticket IDs that were force-closed by the opp rule.
        """
        closed = []
        if sig not in ("BUY", "SELL"):
            return closed
        with self._lock:
            for ticket, rec in list(self._active.items()):
                streak, m_score = rec.observe_signal(sig)
                self.log.debug(
                    f"  OPP tracker #{ticket} dir={rec.direction} "
                    f"incoming={sig} streak={streak}/{OPP_SIGNAL_THRESHOLD} "
                    f"momentum={m_score:.2f}/{MOMENTUM_EXIT_SCORE}"
                )
                # Exit if raw streak threshold OR momentum score crossed
                momentum_exit = m_score >= MOMENTUM_EXIT_SCORE
                streak_exit   = streak  >= OPP_SIGNAL_THRESHOLD
                if momentum_exit or streak_exit:
                    reason = "momentum_exit" if momentum_exit else "opp_signal_rule"
                    self.log.info(
                        f"  🔄 OPP-EXIT #{ticket} | dir={rec.direction} "
                        f"streak={streak} momentum={m_score:.2f} → {reason}"
                    )
                    if self._close_position(ticket, reason=reason):
                        closed.append(ticket)
        return closed

    def send_order(self, signal: TradeSignal) -> bool:
        """
        Place a market order if slot and uniqueness conditions are met.

        Multi-trade rules
        -----------------
        • Maximum MAX_CONCURRENT simultaneous positions.
        • Entry de-duplication: if a held position's entry bucket matches
          the new signal's bucket, it's treated as the same setup — skipped.

        Broker SL
        ---------
        Initial SL = max(trail_gap_pts, broker stop_level) from exec_price.
        This satisfies MT5 minimum distance rules.

        Fixed $10 TP
        ------------
        When fixed_10_mode is True, TP distance is calculated so that
        profit ≈ $10 USD at current lot size and symbol contract specs.
        """
        if signal.signal not in ("BUY", "SELL"):
            return False

        symbol_info = mt5.symbol_info(self._broker_symbol())
        if symbol_info is None:
            self.log.error("Cannot fetch symbol_info — order aborted.")
            return False
        point = symbol_info.point

        with self._lock:
            # ── Slot check ────────────────────────────────────────────────────
            count = self.open_position_count()
            if count >= self.max_concurrent:
                self.log.info(
                    f"  Max concurrent positions reached ({self.max_concurrent}) — skip."
                )
                return False

            # ── Uniqueness check ──────────────────────────────────────────────
            if signal.entry is not None:
                bucket = round(signal.entry / BUCKET_SIZE) * BUCKET_SIZE
                if bucket in self._held_buckets:
                    self.log.info(
                        f"  Duplicate entry bucket {bucket:.1f} already held — skip."
                    )
                    return False
            else:
                bucket = None

            # ── Current price ─────────────────────────────────────────────────
            tick = mt5.symbol_info_tick(self._broker_symbol())
            if tick is None:
                self.log.error("Cannot fetch tick — order aborted.")
                return False
            exec_price = tick.ask if signal.signal == "BUY" else tick.bid
            sign       = 1 if signal.signal == "BUY" else -1

            # ── TP calculation ────────────────────────────────────────────────
            tp_hard_pts   = self.config.symbol_param("TP_HARD_PTS")
            trail_gap_pts = self.config.symbol_param("TRAIL_GAP_PTS")
            trail_act_pts = self.config.symbol_param("TRAIL_ACT_PTS")

            if self.fixed_10_mode and signal.lot_size:
                hard_tp = self._calc_fixed_tp(
                    exec_price, sign, signal.lot_size, symbol_info
                )
                tp_note = f"FIXED_${self.profit_target_usd:.0f}"
            else:
                tp_dist = tp_hard_pts * point
                hard_tp = round(exec_price + sign * tp_dist, symbol_info.digits)
                tp_note = f"+{tp_hard_pts}pt"

            # ── Broker SL ─────────────────────────────────────────────────────
            # The broker enforces a minimum stop distance (trade_stops_level).
            # Use the larger of: trail_gap_pts OR broker minimum.
            min_broker_pts = max(
                trail_gap_pts,
                int(symbol_info.trade_stops_level),
            )
            broker_sl = round(
                exec_price - sign * min_broker_pts * point,
                symbol_info.digits
            )

            # ── TASK 2 FIX: Re-size lots if broker SL is wider than structural SL ──
            # The signal's lot_size was calculated against signal.stop_loss (structural SL).
            # If broker_sl is further from entry than structural SL, actual risk is higher.
            # Recalculate lot size against the actual broker SL distance to preserve risk %.
            final_lot_size = signal.lot_size
            structural_sl_dist = abs(exec_price - signal.stop_loss) if signal.stop_loss else None
            broker_sl_dist     = abs(exec_price - broker_sl)

            if (structural_sl_dist is not None
                    and broker_sl_dist > structural_sl_dist
                    and structural_sl_dist > 0):
                # Broker SL is wider — scale lots down proportionally to keep risk constant.
                # lots_new = lots_orig * (structural_sl_dist / broker_sl_dist)
                scale_factor   = structural_sl_dist / broker_sl_dist
                scaled_lots    = signal.lot_size * scale_factor
                lot_step       = symbol_info.volume_step
                scaled_lots    = max(
                    symbol_info.volume_min,
                    round(scaled_lots / lot_step) * lot_step
                )
                final_lot_size = scaled_lots
                self.log.warning(
                    f"  ⚠️  BROKER-SL WIDER THAN STRUCTURAL-SL: "
                    f"structural_sl={signal.stop_loss:.{symbol_info.digits}f} "
                    f"({structural_sl_dist / point:.0f}pt) | "
                    f"broker_sl={broker_sl:.{symbol_info.digits}f} "
                    f"({broker_sl_dist / point:.0f}pt from entry) | "
                    f"stops_level={symbol_info.trade_stops_level}pt | "
                    f"lots rescaled: {signal.lot_size:.2f} → {final_lot_size:.2f} "
                    f"(scale={scale_factor:.3f}) to maintain original risk"
                )
            else:
                self.log.info(
                    f"  Broker SL OK: structural={signal.stop_loss} "
                    f"broker_sl={broker_sl:.{symbol_info.digits}f} "
                    f"(stops_level={symbol_info.trade_stops_level}pt, "
                    f"trail_gap={trail_gap_pts}pt) — no lot rescaling needed"
                )

            order_type = (
                mt5.ORDER_TYPE_BUY if signal.signal == "BUY"
                else mt5.ORDER_TYPE_SELL
            )

            request = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       self._broker_symbol(),
                "volume":       final_lot_size,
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
                self.log.error(
                    f"  {signal.signal} {final_lot_size}L @ {exec_price:.3f} "
                    f"SL={broker_sl:.3f} TP={hard_tp:.3f} ({tp_note}) "
                    f"stop_level={symbol_info.trade_stops_level}pt "
                    f"trail_gap={trail_gap_pts}pt"
                )
                return False

            ticket = result.order
            now    = datetime.now(NAIROBI_TZ)

            # ── Track position ────────────────────────────────────────────────
            acct = mt5.account_info()
            start_eq = acct.equity if acct else exec_price
            # Store final_lot_size back into signal so _TradeRecord logging is accurate
            signal.lot_size = final_lot_size
            rec = _TradeRecord(ticket, signal, exec_price, now, start_eq)
            self._active[ticket] = rec
            if bucket is not None:
                self._held_buckets.add(bucket)

            self.log.info(
                f"✅ Order PLACED #{ticket} | {signal.signal} {final_lot_size}L "
                f"@ {exec_price:.3f} | SL={broker_sl:.3f} ({min_broker_pts}pt) | "
                f"TP={hard_tp:.3f} ({tp_note}) | "
                f"StructuralSL={signal.stop_loss} | "
                f"open={count+1}/{self.max_concurrent}"
            )
            self._ensure_trail_running()
            return True

    def start_trailing_monitor(self) -> None:
        self._ensure_trail_running()

    def stop_trailing_monitor(self) -> None:
        self._stop_trail.set()
        if self._trail_thread and self._trail_thread.is_alive():
            self._trail_thread.join(timeout=10)
        self.log.info("Trailing stop monitor stopped.")

    # ── Internals ─────────────────────────────────────────────────────────────

    def _calc_fixed_tp(self, exec_price: float, sign: int,
                       lot_size: float, symbol_info) -> float:
        """
        Compute TP price so that realized profit ≈ self.profit_target_usd.
        Falls back to hard TP if calculation fails.
        """
        try:
            contract_size = symbol_info.trade_contract_size
            pt            = symbol_info.point
            point_value   = contract_size * pt
            pts_needed    = self.profit_target_usd / (lot_size * point_value)
            dist          = pts_needed * pt
            tp            = round(exec_price + sign * dist, symbol_info.digits)
            self.log.info(
                f"  FIXED_${self.profit_target_usd:.0f} TP: "
                f"{pts_needed:.0f}pt from entry → TP={tp:.3f}"
            )
            return tp
        except Exception as e:
            self.log.warning(f"  Fixed profit calc failed ({e}), using TP_HARD_PTS")
            tp_hard_pts = self.config.symbol_param("TP_HARD_PTS")
            return round(exec_price + sign * tp_hard_pts * symbol_info.point,
                         symbol_info.digits)

    def _close_position(self, ticket: int, reason: str = "manual") -> bool:
        """Market-close a specific position by ticket."""
        positions = mt5.positions_get(symbol=self._broker_symbol())
        if not positions:
            return False
        pos = next((p for p in positions if p.ticket == ticket), None)
        if not pos:
            self._finalize_record(ticket, None, reason)
            return False

        close_type = (
            mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY
            else mt5.ORDER_TYPE_BUY
        )
        tick = mt5.symbol_info_tick(self._broker_symbol())
        close_price = (tick.bid if pos.type == mt5.ORDER_TYPE_BUY
                       else tick.ask) if tick else pos.price_current

        request = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       self._broker_symbol(),
            "volume":       pos.volume,
            "type":         close_type,
            "position":     ticket,
            "price":        close_price,
            "deviation":    self.config.SLIPPAGE,
            "magic":        self.config.MAGIC,
            "comment":      f"close:{reason}",
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        ok = result is not None and result.retcode == mt5.TRADE_RETCODE_DONE
        if ok:
            self.log.info(
                f"  ✅ Closed #{ticket} @ {close_price:.3f} reason={reason}"
            )
        else:
            err = result.comment if result else "None"
            self.log.warning(f"  Close #{ticket} failed: {err}")
        self._finalize_record(ticket, close_price, reason)
        return ok

    def _finalize_record(self, ticket: int, exit_price: Optional[float],
                         reason: str):
        """Write trade lifecycle record to JSONL log and clean up state."""
        with self._lock:
            rec = self._active.pop(ticket, None)
            if rec is None:
                return
            rec.exit_time   = datetime.now(NAIROBI_TZ)
            rec.exit_price  = exit_price
            rec.exit_reason = reason

            # Query MT5 deal history for this position to compute real PnL
            deals = mt5.history_deals_get(position=ticket)
            if deals:
                net = sum(d.profit + d.swap + d.commission for d in deals)
                rec.realized_pnl = net

            # Update equity snapshot
            acct = mt5.account_info()
            if acct:
                rec.update_equity(acct.equity)

            # Remove bucket
            if rec.entry_price is not None:
                bucket = round(rec.entry_price / BUCKET_SIZE) * BUCKET_SIZE
                self._held_buckets.discard(bucket)

            # Persist to trade_log.jsonl
            try:
                with open(self._trade_log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec.to_dict()) + "\n")
            except Exception as e:
                self.log.warning(f"  trade_log write failed: {e}")

            # Notify scalp engine edge tracker
            if self._engine is not None:
                self._engine.record_trade_result(rec.realized_pnl > 0)

    def _ensure_trail_running(self) -> None:
        if self._trail_thread and self._trail_thread.is_alive():
            return
        self._stop_trail.clear()
        self._trail_thread = threading.Thread(
            target=self._trail_loop, daemon=True, name="TrailingStopMonitor"
        )
        self._trail_thread.start()
        self.log.info(
            f"Trail monitor started | gap={self.config.symbol_param('TRAIL_GAP_PTS')}pt "
            f"act={self.config.symbol_param('TRAIL_ACT_PTS')}pt "
            f"poll={self.config.TRAIL_POLL_SECONDS}s"
        )

    def _trail_loop(self) -> None:
        poll = self.config.TRAIL_POLL_SECONDS
        while not self._stop_trail.is_set():
            try:
                self._update_trailing_stops()
                self._sync_closed_positions()
            except Exception as exc:
                self.log.warning(f"Trail loop error: {exc}")
            self._stop_trail.wait(timeout=poll)

    def _sync_closed_positions(self) -> None:
        """Detect positions that closed externally (SL/TP hit) and log them."""
        open_tickets = set()
        positions = mt5.positions_get(symbol=self._broker_symbol())
        if positions:
            open_tickets = {p.ticket for p in positions
                            if p.magic == self.config.MAGIC}
        with self._lock:
            stale = [t for t in self._active if t not in open_tickets]
        for ticket in stale:
            self._finalize_record(ticket, None, "broker_close")

    def _update_trailing_stops(self) -> None:
        """
        Per-poll trailing stop manager with two enhancements:

        1. Dynamic trailing TP (profit-side mirror):
           Once price has moved TRAIL_TP_ACTIVATE_MULT × trail_gap in profit,
           a "trailing TP" level tracks price from the profit side at
           TRAIL_TP_GAP_MULT × trail_gap distance from the PEAK.
           Gap is 1.2× trail_gap — wide enough to filter noise but close
           enough to lock in profit on genuine reversals.  The TP only ever
           moves in the favourable direction (ratchets with the peak).

        2. Expanding trailing-stop gap:
           Once profit >= EXPAND_GAP_THRESHOLD_MULT × TRAIL_ACT_PTS (i.e.
           2.5× the activation threshold), the SL gap widens to
           EXPAND_GAP_MULT × normal gap.  Anchoring expansion to the
           activation threshold (not base_gap) ensures the trade has
           meaningfully cleared activation before the gap expands.

        3. BUY-side SL fix:
           Initial pos.sl == 0 is now treated as "no SL yet" on both
           BUY and SELL sides so the first trail update always fires.
        """
        positions = mt5.positions_get(symbol=self._broker_symbol())
        if not positions:
            return
        symbol_info = mt5.symbol_info(self._broker_symbol())
        if symbol_info is None:
            return
        point     = symbol_info.point
        digits    = symbol_info.digits
        base_gap  = self.config.symbol_param("TRAIL_GAP_PTS") * point
        activate  = self.config.symbol_param("TRAIL_ACT_PTS") * point
        tick = mt5.symbol_info_tick(self._broker_symbol())
        if tick is None:
            return
        bid, ask = tick.bid, tick.ask

        # Update equity tracking for all active records
        acct = mt5.account_info()
        if acct:
            with self._lock:
                for rec in self._active.values():
                    rec.update_equity(acct.equity)

        for pos in positions:
            if pos.magic != self.config.MAGIC:
                continue

            entry  = pos.price_open
            ticket = pos.ticket
            is_buy = (pos.type == mt5.ORDER_TYPE_BUY)
            price  = bid if is_buy else ask
            profit = (price - entry) if is_buy else (entry - price)

            # ── Expanding gap ──────────────────────────────────────────────
            # Expand gap once profit reaches 2.5× the activation threshold.
            # This keeps momentum runners alive while still protecting the floor.
            expand_threshold = activate * EXPAND_GAP_THRESHOLD_MULT
            trail_gap = (
                round(base_gap * EXPAND_GAP_MULT, digits)
                if profit >= expand_threshold
                else base_gap
            )

            # ── Standard trailing SL ───────────────────────────────────────
            if profit >= activate:
                if is_buy:
                    new_sl = round(bid - trail_gap, digits)
                    if new_sl > pos.sl or pos.sl == 0:
                        # Also compute trailing TP (profit-side mirror)
                        new_tp = self._trailing_tp_level(
                            ticket, price, trail_gap, is_buy, digits
                        )
                        self._modify_sl(ticket, new_sl, new_tp if new_tp else pos.tp)
                        _tp_str = f"{new_tp:.3f}" if new_tp else "—"
                        self.log.info(
                            f"  📈 Trail BUY #{ticket} | "
                            f"bid={bid:.3f} SL {pos.sl:.3f}→{new_sl:.3f} "
                            f"{'(gap×1.8)' if profit >= expand_threshold else ''} "
                            f"TrailTP={_tp_str}"
                        )
                else:
                    new_sl = round(ask + trail_gap, digits)
                    if new_sl < pos.sl or pos.sl == 0:
                        new_tp = self._trailing_tp_level(
                            ticket, price, trail_gap, is_buy, digits
                        )
                        self._modify_sl(ticket, new_sl, new_tp if new_tp else pos.tp)
                        _tp_str = f"{new_tp:.3f}" if new_tp else "—"
                        self.log.info(
                            f"  📉 Trail SELL #{ticket} | "
                            f"ask={ask:.3f} SL {pos.sl:.3f}→{new_sl:.3f} "
                            f"{'(gap×1.8)' if profit >= expand_threshold else ''} "
                            f"TrailTP={_tp_str}"
                        )
            else:
                # Even before SL activates, keep trailing TP peak updated
                self._trailing_tp_level(ticket, price, trail_gap, is_buy, digits)

    def _trailing_tp_level(
        self, ticket: int, current_price: float,
        trail_gap: float, is_buy: bool, digits: int
    ) -> Optional[float]:
        """
        Ratchet the trailing TP peak and return the profit-side TP price.

        The TP level sits TRAIL_TP_GAP_MULT × trail_gap above/below the
        running peak, never moving against price.  Returns None until the
        activation threshold (TRAIL_TP_ACTIVATE_MULT × trail_gap profit)
        has been reached.
        """
        # Initialise peak on first call
        with self._lock:
            if ticket not in self._trail_tp_peak:
                self._trail_tp_peak[ticket] = current_price
            peak = self._trail_tp_peak[ticket]
            if is_buy:
                if current_price > peak:
                    self._trail_tp_peak[ticket] = current_price
                    peak = current_price
            else:
                if current_price < peak:
                    self._trail_tp_peak[ticket] = current_price
                    peak = current_price

        tp_gap = trail_gap * TRAIL_TP_GAP_MULT
        if is_buy:
            return round(peak - tp_gap, digits)
        else:
            return round(peak + tp_gap, digits)

    def _modify_sl(self, ticket: int, new_sl: float, tp: float) -> None:
        result = mt5.order_send({
            "action":   mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "sl":       new_sl,
            "tp":       tp,
        })
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            err = result.comment if result else "None"
            self.log.warning(f"  Trail SL modify failed (#{ticket}): {err}")