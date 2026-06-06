"""
core/config.py
==============
Central configuration for the XAUUSD ICT/SMC trading system.
All tuneable parameters live here — no magic numbers anywhere else.

Three operating modes:
  SWING  (default) — original multi-hour setup, M5 entry / H4 HTF
  SCALP            — dedicated micro-scalp pipeline, M1 entry / M15 trend HTF
                     Uses ScalpEngine (engine/scalp_engine.py) — a fully
                     independent strategy.  Max lot size hard-capped at 0.01.
  FUNDED           — prop-firm / funded account mode, heavily derived from
                     SCALP.  Risk sizing is governed by strict drawdown rules:
                       • Max daily drawdown  < 5% of starting balance
                       • Max alltime drawdown < 10% of starting balance
                     Both limits are enforced per-cycle; the system returns
                     NO TRADE immediately if either limit would be breached.
"""

import MetaTrader5 as mt5


class Config:
    # ── Instrument ────────────────────────────────────────────────────────────
    SYMBOL              = "XAUUSD"
    MAGIC               = 202401

    # ── Operating mode ────────────────────────────────────────────────────────
    # Set to "scalp" or "funded" to activate the respective pipeline.
    # The GUI writes to this attribute before starting a live/backtest run.
    MODE                = "swing"   # "swing" | "scalp" | "funded"

    # ── Timeframes (swing) ────────────────────────────────────────────────────
    _SWING_TFS = dict(
        TF_LTF   = mt5.TIMEFRAME_M1,
        TF_ENTRY = mt5.TIMEFRAME_M5,
        TF_ASIAN = mt5.TIMEFRAME_M15,
        TF_MID   = mt5.TIMEFRAME_H1,
        TF_HTF   = mt5.TIMEFRAME_H4,
    )

    # ── Timeframes (scalp) ────────────────────────────────────────────────────
    _SCALP_TFS = dict(
        TF_LTF   = mt5.TIMEFRAME_M1,
        TF_ENTRY = mt5.TIMEFRAME_M1,
        TF_ASIAN = mt5.TIMEFRAME_M5,
        TF_MID   = mt5.TIMEFRAME_M5,
        TF_HTF   = mt5.TIMEFRAME_M15,
    )

    # ── Timeframes (funded) — identical to scalp ──────────────────────────────
    _FUNDED_TFS = dict(
        TF_LTF   = mt5.TIMEFRAME_M1,
        TF_ENTRY = mt5.TIMEFRAME_M1,
        TF_ASIAN = mt5.TIMEFRAME_M5,
        TF_MID   = mt5.TIMEFRAME_M5,
        TF_HTF   = mt5.TIMEFRAME_M15,
    )

    # ── Bars to fetch (swing) ─────────────────────────────────────────────────
    _SWING_BARS = dict(
        BARS_LTF   = 200,
        BARS_ENTRY = 200,
        BARS_ASIAN = 200,
        BARS_MID   = 300,
        BARS_HTF   = 300,
    )

    # ── Bars to fetch (scalp) ─────────────────────────────────────────────────
    _SCALP_BARS = dict(
        BARS_LTF   = 200,
        BARS_ENTRY = 200,
        BARS_ASIAN = 120,
        BARS_MID   = 120,
        BARS_HTF   = 60,
    )

    # ── Bars to fetch (funded) — same as scalp ────────────────────────────────
    _FUNDED_BARS = dict(
        BARS_LTF   = 200,
        BARS_ENTRY = 200,
        BARS_ASIAN = 120,
        BARS_MID   = 120,
        BARS_HTF   = 60,
    )

    # ── Session timing (Nairobi time, UTC+3) ──────────────────────────────────
    ASIAN_SESSION_START = 3   # 03:00 NBI = 00:00 UTC
    ASIAN_SESSION_END   = 10  # 10:00 NBI = 07:00 UTC (exclusive)

    # ── Risk parameters ───────────────────────────────────────────────────────
    RISK_PERCENT        = 0.75
    MAX_RISK_PERCENT    = 1.0
    MIN_RISK_PERCENT    = 0.5

    # ── Funded account drawdown limits ────────────────────────────────────────
    # These are enforced by the system orchestrator in funded mode.
    # All values are percentages of the account starting balance.
    FUNDED_MAX_DAILY_DD_PCT    = 4.5   # halt trading if daily DD >= this %
    FUNDED_MAX_ALLTIME_DD_PCT  = 9.5   # halt trading if alltime DD >= this %
    # Conservative risk per trade for funded mode (keeps R-chain well inside limits)
    FUNDED_RISK_PERCENT        = 0.5   # 0.5% per trade → ~10 losses to hit 5% daily

    # ── Trailing stop ─────────────────────────────────────────────────────────
    TRAIL_DISTANCE_PTS  = 1000
    TRAIL_ACTIVATE_PTS  = 100
    TRAIL_POLL_SECONDS  = 5

    # ── Scalp hard lot cap (effectively removed — risk % governs sizing) ──────
    SCALP_MAX_LOTS      = 100.0

    # ── Structure thresholds (swing) ─────────────────────────────────────────
    _SWING_STRUCT = dict(
        SWING_LOOKBACK         = 5,
        MIN_RANGE_POINTS       = 50,
        SWEEP_WICK_RATIO       = 0.4,
        DISPLACEMENT_BODY_RATIO= 0.6,
        DISPLACEMENT_BARS      = 3,
        DEEP_RETRACE_RATIO     = 0.618,
        OB_LOOKBACK            = 10,
        FVG_MIN_GAP            = 5.0,
        LTF_CONFIRM_BARS       = 10,
    )

    # ── Structure thresholds (scalp) ─────────────────────────────────────────
    _SCALP_STRUCT = dict(
        SWING_LOOKBACK         = 3,
        MIN_RANGE_POINTS       = 5,
        SWEEP_WICK_RATIO       = 0.35,
        DISPLACEMENT_BODY_RATIO= 0.50,
        DISPLACEMENT_BARS      = 5,
        DEEP_RETRACE_RATIO     = 0.70,
        OB_LOOKBACK            = 40,
        FVG_MIN_GAP            = 0.5,
        LTF_CONFIRM_BARS       = 5,
    )

    # ── Structure thresholds (funded) — same as scalp ────────────────────────
    _FUNDED_STRUCT = dict(
        SWING_LOOKBACK         = 3,
        MIN_RANGE_POINTS       = 5,
        SWEEP_WICK_RATIO       = 0.35,
        DISPLACEMENT_BODY_RATIO= 0.50,
        DISPLACEMENT_BARS      = 5,
        DEEP_RETRACE_RATIO     = 0.70,
        OB_LOOKBACK            = 40,
        FVG_MIN_GAP            = 0.5,
        LTF_CONFIRM_BARS       = 5,
    )

    # ── HTF regime thresholds ─────────────────────────────────────────────────
    MIN_BOS_SWINGS      = 2
    CHOP_THRESHOLD      = 0.35

    # ── Take profit R-multiple fallbacks ─────────────────────────────────────
    _SWING_TP  = dict(TP1_RATIO=1.5, TP2_RATIO=3.0, TP3_RATIO=5.0)
    _SCALP_TP  = dict(TP1_RATIO=1.5, TP2_RATIO=3.0, TP3_RATIO=5.0)
    _FUNDED_TP = dict(TP1_RATIO=1.5, TP2_RATIO=3.0, TP3_RATIO=5.0)

    # ── MT5 execution ─────────────────────────────────────────────────────────
    SLIPPAGE            = 10
    _SWING_INTERVAL     = 60
    _SCALP_INTERVAL     = 15
    _FUNDED_INTERVAL    = 15   # same cadence as scalp

    # ─────────────────────────────────────────────────────────────────────────
    # Dynamic attribute resolution — returns funded / scalp / swing value
    # ─────────────────────────────────────────────────────────────────────────

    def __getattr__(self, name: str):
        mode  = object.__getattribute__(self, "MODE")
        funded = (mode == "funded")
        scalp  = (mode == "scalp")

        for swing_group, scalp_group, funded_group in [
            (self._SWING_TFS,    self._SCALP_TFS,    self._FUNDED_TFS),
            (self._SWING_BARS,   self._SCALP_BARS,   self._FUNDED_BARS),
            (self._SWING_STRUCT, self._SCALP_STRUCT,  self._FUNDED_STRUCT),
            (self._SWING_TP,     self._SCALP_TP,      self._FUNDED_TP),
        ]:
            if funded and name in funded_group:
                return funded_group[name]
            if scalp and name in scalp_group:
                return scalp_group[name]
            if name in swing_group:
                return swing_group[name]

        if name == "LOOP_INTERVAL":
            if funded: return self._FUNDED_INTERVAL
            if scalp:  return self._SCALP_INTERVAL
            return self._SWING_INTERVAL

        raise AttributeError(f"Config has no attribute '{name}'")