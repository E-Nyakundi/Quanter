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

  funded →  Prop-firm / funded-account mode.  Uses FundedEngine, which is a
             thin wrapper around ScalpEngine with two additional hard gates:
               GF1·DAILY_DD   — daily drawdown < config.FUNDED_MAX_DAILY_DD_PCT
               GF2·ALLTIME_DD — all-time drawdown < config.FUNDED_MAX_ALLTIME_DD_PCT
             Both limits are enforced per-cycle BEFORE signal generation.
             Risk sizing uses config.FUNDED_RISK_PERCENT.

Each mode:
  1. Fetches multi-timeframe data from MT5 (timeframes differ by mode)
  2. Runs the appropriate pipeline
  3. Returns a (TradeSignal, CycleTelemetry) tuple
  4. Optionally executes via TradeExecutor

A single failed gate returns NO TRADE immediately.
No state is carried between cycles except MT5 open-position status.

TELEMETRY
---------
Every cycle produces a CycleTelemetry object that records which gate passed or
killed the cycle.  The caller (QuanterApp / Backtester) receives it alongside
the TradeSignal and is responsible for:
  - Calling flush_telemetry(telem) to persist the JSONL log line
  - Forwarding the telem to SessionStore.record_cycle()
  - Passing telem.kill_label into the feed row dict ("kill_gate" key)
"""

import logging
import time
from datetime import datetime, timezone, timedelta
from typing import List, Tuple

NAIROBI_TZ = timezone(timedelta(hours=3))

from core.config   import Config
from core.models   import TradeSignal
from core.logging_setup import setup_logging
from core.session_filter import SessionFilter, SESSION_LONDON_NY, SESSION_ALL_SESSIONS, SESSION_24HR
from core.telemetry import (
    CycleTelemetry, flush_telemetry,
    GATE_SESSION, GATE_HTF, GATE_ASIAN, GATE_SWEEP, GATE_SWEEP_BIAS,
    GATE_DISP, GATE_OB, GATE_ENTRY, GATE_RISK, GATE_DATA,
    GATE_FUNDED_DD_DAILY, GATE_FUNDED_DD_ALLTIME,
)

# ── Engine imports (all from subpackages; old flat paths still work via __init__) ──
from engine.swing.market_structure  import MarketStructureEngine
from engine.swing.liquidity         import LiquidityDetector
from engine.swing.sweep             import SweepDetector
from engine.swing.displacement      import DisplacementDetector
from engine.swing.entry             import EntryEngine
from engine.shared.risk             import RiskManager
from engine.scalp.scalp_engine      import ScalpEngine
from engine.funded.funded_engine    import FundedEngine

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
        self.risk_manager   = RiskManager(config)

        # Scalp pipeline
        self.scalp_engine   = ScalpEngine(config)

        # Funded pipeline (wraps ScalpEngine internally)
        self.funded_engine  = FundedEngine(config)

        # Shared executor — passes scalp_engine for edge tracking.
        # Funded mode also proxies edge results through scalp_engine via
        # FundedEngine.record_trade_result().
        self.trade_executor = TradeExecutor(config, engine=self.scalp_engine)

        # Swing pipeline
        self.ms_engine      = MarketStructureEngine(config)
        self.liq_detector   = LiquidityDetector(config)
        self.sweep_detector = SweepDetector(config)
        self.disp_detector  = DisplacementDetector(config)
        self.entry_engine   = EntryEngine(config)

        # Session filter (shared by live and backtest)
        self.session_filter = SessionFilter()

        # Funded balance tracking — updated each cycle from MT5 account info.
        # The GUI may also write to these attributes directly.
        self._funded_alltime_start_bal: float = 0.0
        self._funded_daily_start_bal:   float = 0.0
        self._funded_last_day:          int   = -1  # day-of-year for reset detection

    # ── Main cycle ────────────────────────────────────────────────────────────

    def run_cycle(
        self, cycle_time: datetime = None
    ) -> Tuple[TradeSignal, CycleTelemetry]:
        """
        Execute one full analysis cycle.

        Returns:
            (TradeSignal, CycleTelemetry)

        The caller is responsible for calling flush_telemetry(telem) and
        forwarding the telemetry to SessionStore / the GUI queue.
        """
        now  = cycle_time or datetime.now(NAIROBI_TZ)
        mode = self.config.MODE.upper()

        telem = CycleTelemetry(
            ts     = now,
            symbol = self.config.SYMBOL,
            mode   = self.config.MODE,
        )

        sep = "=" * 70
        self.log.info(sep)
        self.log.info(
            f"NEW SCAN CYCLE [{mode}] — "
            f"{now.strftime('%Y-%m-%d %H:%M:%S')} NBI"
        )
        self.log.info(sep)

        # ── Gate 1: Session filter ────────────────────────────────────────────
        session_mode = getattr(self.config, "SESSION_MODE", SESSION_LONDON_NY)
        self.session_filter = SessionFilter(mode=session_mode)

        if not self.session_filter.is_tradeable(now):
            reason = self.session_filter.reason(now)
            self.log.info(reason)
            telem.gates["session"] = False
            telem.kill(GATE_SESSION)
            signal = TradeSignal("NO TRADE", reason)
            telem.attach_signal(signal)
            flush_telemetry(telem)
            return signal, telem
        telem.gates["session"] = True

        # ── Data fetch ────────────────────────────────────────────────────────
        data = self.data_provider.get_all_timeframes()
        for key, df in data.items():
            if df is None:
                reason = f"Data fetch failed for {key} — aborting cycle."
                self.log.error(reason)
                telem.kill(GATE_DATA)
                signal = TradeSignal("NO TRADE", reason)
                telem.attach_signal(signal)
                flush_telemetry(telem)
                return signal, telem

        # ── Route by mode ─────────────────────────────────────────────────────
        if self.config.MODE == "scalp":
            signal = self._run_scalp_pipeline(data, telem)
        elif self.config.MODE == "funded":
            signal = self._run_funded_pipeline(data, telem, now)
        else:
            signal = self._run_swing_pipeline(data, telem)

        telem.attach_signal(signal)

        # ── Execute (if enabled) ──────────────────────────────────────────────
        if signal.signal in ("BUY", "SELL"):
            self._print_signal(signal)
            if self.auto_exec:
                order_placed = self.trade_executor.send_order(signal)
                # Surface the result so the GUI can set executed=True immediately
                # and push to the positions panel without waiting for the 3s poll.
                telem.order_placed = order_placed
            else:
                telem.order_placed = False
        else:
            telem.order_placed = False

        flush_telemetry(telem)
        return signal, telem

    # ── Scalp pipeline ────────────────────────────────────────────────────────

    def _run_scalp_pipeline(self, data, telem: CycleTelemetry) -> TradeSignal:
        """
        Delegates entirely to ScalpEngine, then reads back the internal
        gate outcomes from the signal reason string and populates telem.

        FIX 1.1: data["H4"] holds M15 bars in scalp mode (TF_HTF=M15),
        data["M15"] holds M5 bars (TF_ASIAN=M5), data["M1"] holds M1 bars.
        The dict keys are logical names — the actual timeframes are set by
        Config._SCALP_TFS and what get_all_timeframes() fetches.
        """
        df_m15 = data["H4"]    # M15 bars in scalp mode (TF_HTF = TIMEFRAME_M15)
        df_m5  = data["M15"]   # M5 bars in scalp mode  (TF_ASIAN = TIMEFRAME_M5)
        df_m1  = data["M1"]

        assert len(df_m15) > 0 and len(df_m5) > 0, \
            "Scalp data fetch returned empty frames"

        balance     = self.data_provider.get_account_balance()
        symbol_info = self.data_provider.get_symbol_info()

        signal = self.scalp_engine.run_scalp_cycle(
            df_m15=df_m15,
            df_m5=df_m5,
            df_m1=df_m1,
            balance=balance,
            symbol_info=symbol_info,
        )

        self._populate_scalp_telem(signal, telem)
        return signal

    # ── Funded pipeline ───────────────────────────────────────────────────────

    def _run_funded_pipeline(
        self, data, telem: CycleTelemetry, now: datetime
    ) -> TradeSignal:
        """
        Funded-account pipeline.

        Gate order:
          GF1 — Daily drawdown limit check
          GF2 — All-time drawdown limit check
          [then delegates to ScalpEngine signal gates via FundedEngine]

        Balance tracking:
          _funded_alltime_start_bal is set once on first funded cycle (or when
          the GUI initialises a challenge).
          _funded_daily_start_bal resets at the start of each new calendar day
          (Nairobi time).
        """
        # Data layout is identical to scalp (same TFs in funded mode).
        df_m15 = data["H4"]
        df_m5  = data["M15"]
        df_m1  = data["M1"]

        assert len(df_m15) > 0 and len(df_m5) > 0, \
            "Funded data fetch returned empty frames"

        balance     = self.data_provider.get_account_balance()
        symbol_info = self.data_provider.get_symbol_info()

        # ── Initialise balance anchors on first funded cycle ──────────────────
        if self._funded_alltime_start_bal <= 0.0:
            self._funded_alltime_start_bal = balance
            self.log.info(
                f"  [FUNDED] All-time start balance initialised: "
                f"${balance:,.2f}"
            )

        # ── Daily reset at NBI day boundary ──────────────────────────────────
        day_of_year = now.timetuple().tm_yday
        if self._funded_last_day != day_of_year:
            self._funded_daily_start_bal = balance
            self._funded_last_day        = day_of_year
            self.log.info(
                f"  [FUNDED] Daily start balance reset: ${balance:,.2f} "
                f"(NBI day {day_of_year})"
            )

        # ── Gate GF1 / GF2: drawdown limits ──────────────────────────────────
        ok, reason, daily_dd, alltime_dd = self.funded_engine.check_drawdown_limits(
            balance           = balance,
            daily_start_bal   = self._funded_daily_start_bal,
            alltime_start_bal = self._funded_alltime_start_bal,
        )

        telem.gates["funded_daily_dd"]   = round(daily_dd, 3)
        telem.gates["funded_alltime_dd"] = round(alltime_dd, 3)

        if not ok:
            if "Daily" in reason:
                telem.kill(GATE_FUNDED_DD_DAILY)
            else:
                telem.kill(GATE_FUNDED_DD_ALLTIME)
            return TradeSignal("NO TRADE", reason)

        # ── Signal generation via FundedEngine → ScalpEngine ─────────────────
        signal = self.funded_engine.run_funded_cycle(
            df_m15=df_m15,
            df_m5=df_m5,
            df_m1=df_m1,
            balance=balance,
            symbol_info=symbol_info,
        )

        self._populate_scalp_telem(signal, telem)
        return signal

    # ── Swing pipeline ────────────────────────────────────────────────────────

    def _run_swing_pipeline(self, data, telem: CycleTelemetry) -> TradeSignal:
        """Original 7-gate ICT/SMC swing pipeline — now instruments telem."""
        df_h4  = data["H4"]
        df_m15 = data["M15"]
        df_m5  = data["M5"]
        df_m1  = data["M1"]

        # ── Gate 2: HTF regime ────────────────────────────────────────────────
        regime, htf_bias = self.ms_engine.classify_regime(df_h4)
        telem.gates["htf_regime"] = regime
        telem.gates["htf_bias"]   = htf_bias

        if htf_bias == "none":
            reason = f"HTF regime '{regime}' — no directional bias. NO TRADE."
            self.log.info(reason)
            telem.kill(GATE_HTF)
            return TradeSignal("NO TRADE", reason)

        # ── Gate 3: Asian range ───────────────────────────────────────────────
        asian_range = self.liq_detector.get_asian_range(df_m15)
        telem.gates["asian_valid"] = asian_range.valid
        telem.gates["asian_high"]  = asian_range.high if asian_range.valid else None
        telem.gates["asian_low"]   = asian_range.low  if asian_range.valid else None

        if not asian_range.valid:
            reason = "Asian range invalid (insufficient swings or compressed). NO TRADE."
            self.log.info(reason)
            telem.kill(GATE_ASIAN)
            return TradeSignal("NO TRADE", reason)

        # ── Gate 4: Liquidity pools ───────────────────────────────────────────
        liq_pools  = self.liq_detector.find_liquidity_pools(df_m15, asian_range)
        htf_swings: List[float] = [
            s.price
            for s in self.ms_engine.detect_swing_points(df_h4, self.config.SWING_LOOKBACK)
        ]

        # ── Gate 5: Sweep ─────────────────────────────────────────────────────
        sweep = self.sweep_detector.detect_sweep(df_m5, asian_range)
        telem.gates["sweep_valid"] = sweep.valid
        telem.gates["sweep_dir"]   = sweep.direction
        telem.gates["sweep_level"] = sweep.swept_level if sweep.valid else None

        if not sweep.valid:
            reason = "No valid liquidity sweep detected. NO TRADE."
            self.log.info(reason)
            telem.kill(GATE_SWEEP)
            return TradeSignal("NO TRADE", reason)

        # ── Gate 6: Sweep vs HTF bias ─────────────────────────────────────────
        if sweep.direction != htf_bias:
            reason = (
                f"Sweep direction '{sweep.direction}' conflicts with "
                f"HTF bias '{htf_bias}'. NO TRADE."
            )
            self.log.info(reason)
            telem.kill(GATE_SWEEP_BIAS)
            return TradeSignal("NO TRADE", reason)

        # ── Gate 7: Displacement ──────────────────────────────────────────────
        displacement = self.disp_detector.detect_displacement(df_m5, sweep)
        telem.gates["disp_valid"] = displacement.valid
        telem.gates["disp_dir"]   = displacement.direction
        telem.gates["has_fvg"]    = displacement.has_fvg

        if not displacement.valid:
            reason = "No valid displacement after sweep. NO TRADE."
            self.log.info(reason)
            telem.kill(GATE_DISP)
            return TradeSignal("NO TRADE", reason)

        # ── Order Block (observation, not a hard gate) ────────────────────────
        order_block = self.entry_engine.find_order_block(df_m5, displacement)
        telem.gates["ob_valid"] = order_block.valid

        # ── Gate 8: Entry validation ──────────────────────────────────────────
        entry_valid, entry_reason, entry_price = self.entry_engine.validate_entry(
            df_m5, df_m1, displacement, order_block, htf_bias
        )
        telem.gates["entry_valid"]  = entry_valid
        telem.gates["entry_reason"] = entry_reason

        if not entry_valid:
            reason = f"Entry not valid: {entry_reason}. NO TRADE."
            self.log.info(reason)
            telem.kill(GATE_ENTRY)
            return TradeSignal("NO TRADE", reason)

        # ── Gate 9: Risk calculation ──────────────────────────────────────────
        sl               = self.risk_manager.calculate_sl(displacement.direction, displacement)
        tp1, tp2, tp3    = self.risk_manager.calculate_tps(
            displacement.direction, entry_price, sl, liq_pools, htf_swings
        )
        balance          = self.data_provider.get_account_balance()
        symbol_info      = self.data_provider.get_symbol_info()
        lot_size         = self.risk_manager.calculate_lot_size(
            balance, entry_price, sl, symbol_info
        )

        # ── Build signal ──────────────────────────────────────────────────────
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

    # ── Shared: populate scalp/funded telemetry ───────────────────────────────

    def _populate_scalp_telem(self, signal: TradeSignal, telem: CycleTelemetry) -> None:
        """
        Parse ScalpEngine reason string to populate telem gate fields.
        Used by both scalp and funded pipelines (identical signal format).
        """
        reason = signal.reason or ""

        if "M15 trend" in reason or "micro-trend" in reason.lower():
            telem.gates["m15_trend"] = "bullish" if "bullish" in reason.lower() else "bearish"

        if "NO TRADE" in signal.signal:
            if "SESSION" in reason or "session" in reason.lower():
                telem.kill(GATE_SESSION)
            elif "trend" in reason.lower() or "M15" in reason:
                from core.telemetry import GATE_SCALP_TREND
                telem.gates["m15_trend"] = "none"
                telem.kill(GATE_SCALP_TREND)
            elif "BOS" in reason:
                from core.telemetry import GATE_SCALP_BOS
                telem.gates["m5_bos_valid"] = False
                telem.kill(GATE_SCALP_BOS)
            elif "consolidat" in reason.lower():
                from core.telemetry import GATE_SCALP_CONS
                telem.gates["cons_valid"] = False
                telem.kill(GATE_SCALP_CONS)
            elif "pullback" in reason.lower():
                from core.telemetry import GATE_SCALP_PULL
                telem.kill(GATE_SCALP_PULL)
            elif "breakout" in reason.lower():
                from core.telemetry import GATE_SCALP_BREAK
                telem.kill(GATE_SCALP_BREAK)
            elif "volatil" in reason.lower():
                telem.kill("G5·VOL")
            elif "Path A" in reason or "Path B" in reason:
                pass
            else:
                telem.kill("G?·SCALP")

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

    def run_once(self) -> Tuple[TradeSignal, CycleTelemetry]:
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
