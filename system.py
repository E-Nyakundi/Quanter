"""
system.py
=========
ICTSMCSystem — Orchestrator

Composes all analytical modules and runs one full pipeline cycle per call.

MODE ROUTING
------------
  swing  →  Original 7-gate ICT/SMC swing pipeline (M5 entry, H4 HTF).
             All engine modules used: MarketStructure → Liquidity → Sweep →
             Displacement → Entry → Risk → Executor.

  scalp  →  Dedicated ScalpEngine pipeline (M1 entry, M15 trend HTF).
             ScalpEngine owns all 7 gates internally.  The swing modules are
             NOT called in scalp mode — the pipelines are fully independent.
             Max lot size hard-capped at 0.01.

Each mode:
  1. Fetches multi-timeframe data from MT5 (timeframes differ by mode)
  2. Runs the appropriate pipeline
  3. Returns a TradeSignal
  4. Optionally executes via TradeExecutor

A single failed gate returns NO TRADE immediately.
No state is carried between cycles except MT5 open-position status.
"""

import logging
import time
from datetime import datetime, timezone, timedelta
from typing import List

NAIROBI_TZ = timezone(timedelta(hours=3))

from core.config   import Config
from core.models   import TradeSignal
from core.logging_setup import setup_logging
from core.session_filter import SessionFilter

from engine.market_structure  import MarketStructureEngine
from engine.liquidity         import LiquidityDetector
from engine.sweep             import SweepDetector
from engine.displacement      import DisplacementDetector
from engine.entry             import EntryEngine
from engine.risk              import RiskManager
from engine.scalp_engine      import ScalpEngine

from execution.data_provider  import MT5DataProvider
from execution.executor       import TradeExecutor


class ICTSMCSystem:
    """
    Top-level orchestrator.  Instantiate once, call run() for the live loop
    or run_once() for a single cycle.
    """

    def __init__(self, config: Config, auto_execute: bool = False):
        self.config    = config
        self.auto_exec = auto_execute
        self.log       = logging.getLogger(__name__)

        # Shared components
        self.data_provider  = MT5DataProvider(config)
        self.trade_executor = TradeExecutor(config)
        self.risk_manager   = RiskManager(config)

        # Swing pipeline
        self.ms_engine      = MarketStructureEngine(config)
        self.liq_detector   = LiquidityDetector(config)
        self.sweep_detector = SweepDetector(config)
        self.disp_detector  = DisplacementDetector(config)
        self.entry_engine   = EntryEngine(config)

        # Scalp pipeline
        self.scalp_engine   = ScalpEngine(config)

        # Session filter (shared by live and backtest)
        self.session_filter = SessionFilter()

    # ── Main cycle ────────────────────────────────────────────────────────────

    def run_cycle(self, cycle_time: datetime = None) -> TradeSignal:
        """Execute one full analysis cycle and return a TradeSignal."""
        # Use provided time (backtest) or wall-clock (live)
        now = cycle_time or datetime.now(NAIROBI_TZ)

        sep  = "=" * 70
        mode = self.config.MODE.upper()
        self.log.info(sep)
        self.log.info(
            f"NEW SCAN CYCLE [{mode}] — "
            f"{now.strftime('%Y-%m-%d %H:%M:%S')} NBI"
        )
        self.log.info(sep)

        # ── Session gate (weekend + overnight) ───────────────────────────────
        if getattr(self.config, "SESSION_FILTER_ENABLED", True):
            if not self.session_filter.is_tradeable(now):
                reason = self.session_filter.reason(now)
                self.log.info(reason)
                return TradeSignal("NO TRADE", reason)

        # ── Data fetch ────────────────────────────────────────────────────────
        data = self.data_provider.get_all_timeframes()
        for key, df in data.items():
            if df is None:
                reason = f"Data fetch failed for {key} — aborting cycle."
                self.log.error(reason)
                return TradeSignal("NO TRADE", reason)

        # ── Route by mode ─────────────────────────────────────────────────────
        if self.config.MODE == "scalp":
            signal = self._run_scalp_pipeline(data)
        else:
            signal = self._run_swing_pipeline(data)

        # ── Execute (if enabled) ──────────────────────────────────────────────
        if signal.signal in ("BUY", "SELL"):
            self._print_signal(signal)
            if self.auto_exec:
                self.trade_executor.send_order(signal)

        return signal

    # ── Scalp pipeline ────────────────────────────────────────────────────────

    def _run_scalp_pipeline(self, data) -> TradeSignal:
        """
        Delegates entirely to ScalpEngine.
        Data mapping for scalp mode:
          M15 → trend classification (HTF for scalp)
          M5  → micro-range + sweep
          M1  → displacement, momentum, entry confirmation
        """
        df_m15 = data["H4"]   # In scalp mode TF_HTF = TIMEFRAME_M15, key is still "H4"
        df_m5  = data["M15"]  # TF_ASIAN = TIMEFRAME_M5, key "M15"
        df_m1  = data["M1"]

        balance     = self.data_provider.get_account_balance()
        symbol_info = self.data_provider.get_symbol_info()

        return self.scalp_engine.run_scalp_cycle(
            df_m15=df_m15,
            df_m5=df_m5,
            df_m1=df_m1,
            balance=balance,
            symbol_info=symbol_info,
        )

    # ── Swing pipeline ────────────────────────────────────────────────────────

    def _run_swing_pipeline(self, data) -> TradeSignal:
        """Original 7-gate ICT/SMC swing pipeline (unchanged)."""
        df_h4  = data["H4"]
        df_m15 = data["M15"]
        df_m5  = data["M5"]
        df_m1  = data["M1"]

        # ── 2. HTF regime ─────────────────────────────────────────────────────
        regime, htf_bias = self.ms_engine.classify_regime(df_h4)
        if htf_bias == "none":
            reason = f"HTF regime '{regime}' — no directional bias. NO TRADE."
            self.log.info(reason)
            return TradeSignal("NO TRADE", reason)

        # ── 3. Asian range ────────────────────────────────────────────────────
        asian_range = self.liq_detector.get_asian_range(df_m15)
        if not asian_range.valid:
            reason = "Asian range invalid (insufficient swings or compressed). NO TRADE."
            self.log.info(reason)
            return TradeSignal("NO TRADE", reason)

        # ── 4. Liquidity pools ────────────────────────────────────────────────
        liq_pools  = self.liq_detector.find_liquidity_pools(df_m15, asian_range)
        htf_swings: List[float] = [
            s.price
            for s in self.ms_engine.detect_swing_points(df_h4, self.config.SWING_LOOKBACK)
        ]

        # ── 5. Sweep ──────────────────────────────────────────────────────────
        sweep = self.sweep_detector.detect_sweep(df_m5, asian_range)
        if not sweep.valid:
            reason = "No valid liquidity sweep detected. NO TRADE."
            self.log.info(reason)
            return TradeSignal("NO TRADE", reason)

        # ── 6. Sweep vs HTF bias ──────────────────────────────────────────────
        if sweep.direction != htf_bias:
            reason = (
                f"Sweep direction '{sweep.direction}' conflicts with "
                f"HTF bias '{htf_bias}'. NO TRADE."
            )
            self.log.info(reason)
            return TradeSignal("NO TRADE", reason)

        # ── 7. Displacement ───────────────────────────────────────────────────
        displacement = self.disp_detector.detect_displacement(df_m5, sweep)
        if not displacement.valid:
            reason = "No valid displacement after sweep. NO TRADE."
            self.log.info(reason)
            return TradeSignal("NO TRADE", reason)

        # ── 8. Order Block ────────────────────────────────────────────────────
        order_block = self.entry_engine.find_order_block(df_m5, displacement)

        # ── 9. Entry validation ───────────────────────────────────────────────
        entry_valid, entry_reason, entry_price = self.entry_engine.validate_entry(
            df_m5, df_m1, displacement, order_block, htf_bias
        )
        if not entry_valid:
            reason = f"Entry not valid: {entry_reason}. NO TRADE."
            self.log.info(reason)
            return TradeSignal("NO TRADE", reason)

        # ── 10. Risk calculation ──────────────────────────────────────────────
        sl               = self.risk_manager.calculate_sl(displacement.direction, displacement)
        tp1, tp2, tp3    = self.risk_manager.calculate_tps(
            displacement.direction, entry_price, sl, liq_pools, htf_swings
        )
        balance          = self.data_provider.get_account_balance()
        symbol_info      = self.data_provider.get_symbol_info()
        lot_size         = self.risk_manager.calculate_lot_size(
            balance, entry_price, sl, symbol_info
        )

        # ── 11. Build signal ──────────────────────────────────────────────────
        signal_type  = "BUY" if displacement.direction == "bullish" else "SELL"
        final_reason = (
            f"HTF={regime.upper()} ({htf_bias}) | "
            f"Asian AH={asian_range.high:.3f}/AL={asian_range.low:.3f} | "
            f"Sweep={sweep.direction} @ {sweep.swept_level:.3f} | "
            f"Displacement valid | {entry_reason}"
        )

        return TradeSignal(
            signal=signal_type,
            reason=final_reason,
            entry=round(entry_price, 3),
            stop_loss=round(sl, 3),
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            lot_size=lot_size,
        )

    # ── Public entry points ───────────────────────────────────────────────────

    def run(self) -> None:
        """
        Live loop — connects to MT5 and runs a cycle every LOOP_INTERVAL seconds.
        Stops cleanly on KeyboardInterrupt.
        """
        if not self.data_provider.connect():
            return
        try:
            while True:
                try:
                    self.run_cycle()
                except Exception as exc:
                    self.log.exception(f"Cycle error: {exc}")
                self.log.info(
                    f"Sleeping {self.config.LOOP_INTERVAL}s until next scan…"
                )
                time.sleep(self.config.LOOP_INTERVAL)
        except KeyboardInterrupt:
            self.log.info("System stopped by user.")
        finally:
            self.data_provider.disconnect()

    def run_once(self) -> TradeSignal:
        """
        Single-cycle run.  Caller is responsible for MT5 connect/disconnect.
        Useful for testing or manual trigger.
        """
        return self.run_cycle()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _print_signal(self, signal: TradeSignal) -> None:
        sep = "─" * 60
        self.log.info(sep)
        self.log.info(f"  ⚡ SIGNAL     : {signal.signal}")
        self.log.info(f"  📋 REASON     : {signal.reason}")
        self.log.info(f"  🎯 ENTRY      : {signal.entry}")
        self.log.info(f"  🛑 STOP LOSS  : {signal.stop_loss}")
        self.log.info(f"  ✅ TP1        : {signal.tp1}")
        self.log.info(f"  ✅ TP2        : {signal.tp2}")
        self.log.info(f"  ✅ TP3        : {signal.tp3}")
        self.log.info(f"  📦 LOT SIZE   : {signal.lot_size}")
        self.log.info(sep)