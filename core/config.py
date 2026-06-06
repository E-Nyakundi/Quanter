"""
core/config.py
==============
Central configuration for the XAUUSD ICT/SMC trading system.
All tuneable parameters live here — no magic numbers anywhere else.

Two operating modes:
  SWING  (default) — original multi-hour setup, M5 entry / H4 HTF
  SCALP            — dedicated micro-scalp pipeline, M1 entry / M15 trend HTF
                     Uses ScalpEngine (engine/scalp_engine.py) — a fully
                     independent strategy.  Max lot size hard-capped at 0.01.
"""

import MetaTrader5 as mt5


class Config:
    # ── Instrument ────────────────────────────────────────────────────────────
    SYMBOL              = "XAUUSD"
    MAGIC               = 202401

    # ── Operating mode ────────────────────────────────────────────────────────
    # Set to "scalp" to activate the dedicated scalp pipeline.
    # The GUI writes to this attribute before starting a live/backtest run.
    MODE                = "swing"   # "swing" | "scalp"

    # ── Timeframes (swing) ────────────────────────────────────────────────────
    _SWING_TFS = dict(
        TF_LTF   = mt5.TIMEFRAME_M1,
        TF_ENTRY = mt5.TIMEFRAME_M5,
        TF_ASIAN = mt5.TIMEFRAME_M15,
        TF_MID   = mt5.TIMEFRAME_H1,
        TF_HTF   = mt5.TIMEFRAME_H4,
    )

    # ── Timeframes (scalp) ────────────────────────────────────────────────────
    # M15 = trend classification (HTF for scalp)
    # M5  = micro-range + sweep detection
    # M1  = displacement, momentum, micro-OB, entry confirmation
    _SCALP_TFS = dict(
        TF_LTF   = mt5.TIMEFRAME_M1,    # M1 confirmation
        TF_ENTRY = mt5.TIMEFRAME_M1,    # entry timeframe
        TF_ASIAN = mt5.TIMEFRAME_M5,    # micro-range on M5
        TF_MID   = mt5.TIMEFRAME_M5,    # same as asian for scalp context
        TF_HTF   = mt5.TIMEFRAME_M15,   # ← SCALP HTF = M15 (trend detection)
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
        BARS_LTF   = 200,   # M1 — enough for OB search (40 bars) + momentum BOS (20) + buffer
        BARS_ENTRY = 200,   # M1 entry (same feed as LTF in scalp mode)
        BARS_ASIAN = 120,   # M5 micro-range + BOS scan (80 bars used) with buffer
        BARS_MID   = 120,   # M5 (same feed as ASIAN in scalp mode)
        BARS_HTF   = 60,    # M15 trend — 60 bars = ~15h of history → 4–6 clean swing pairs
    )

    # ── Session timing (Nairobi time, UTC+3) ──────────────────────────────────
    ASIAN_SESSION_START = 3   # 03:00 NBI = 00:00 UTC
    ASIAN_SESSION_END   = 10  # 10:00 NBI = 07:00 UTC (exclusive)

    # ── Risk parameters ───────────────────────────────────────────────────────
    RISK_PERCENT        = 0.75
    MAX_RISK_PERCENT    = 1.0
    MIN_RISK_PERCENT    = 0.5

    # ── Trailing stop ─────────────────────────────────────────────────────────
    # Applied to ALL open positions once in profit.
    # 1000 points = 100 pips = 10.0 price units on XAUUSD (1 pt = 0.01 price)
    # The trailing engine activates only after price moves TRAIL_ACTIVATE_PTS
    # in favour, then maintains a trailing gap of TRAIL_DISTANCE_PTS.
    TRAIL_DISTANCE_PTS  = 1000   # 100 pips — gap maintained as price extends
    TRAIL_ACTIVATE_PTS  = 100    # activate trailing after 10 pips profit (optional guard)
    TRAIL_POLL_SECONDS  = 5      # how often the trailing monitor checks positions

    # ── Scalp hard lot cap (REMOVED — lot size now scales with balance) ────────
    # Kept at a large value so existing clamp code in RiskManager is harmless.
    SCALP_MAX_LOTS      = 100.0   # effectively no cap — risk % governs sizing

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
    # These back the fallback path in system.py only — ScalpEngine owns its
    # own thresholds internally.  Kept here for completeness and backtester use.
    # Values mirror ScalpEngine v3 class constants.
    _SCALP_STRUCT = dict(
        SWING_LOOKBACK         = 3,
        MIN_RANGE_POINTS       = 5,    # lowered (M1 impulses are small)
        SWEEP_WICK_RATIO       = 0.35,
        DISPLACEMENT_BODY_RATIO= 0.50, # relaxed from 0.55
        DISPLACEMENT_BARS      = 5,
        DEEP_RETRACE_RATIO     = 0.70, # matches FIB_HIGH in ScalpEngine v3
        OB_LOOKBACK            = 40,   # matches OB_SEARCH_BARS in ScalpEngine v3
        FVG_MIN_GAP            = 0.5,  # lowered from 0.8 for M1 scale
        LTF_CONFIRM_BARS       = 5,
    )

    # ── HTF regime thresholds ─────────────────────────────────────────────────
    MIN_BOS_SWINGS      = 2
    CHOP_THRESHOLD      = 0.35

    # ── Take profit R-multiple fallbacks ─────────────────────────────────────
    _SWING_TP = dict(TP1_RATIO=1.5, TP2_RATIO=3.0, TP3_RATIO=5.0)
    _SCALP_TP = dict(TP1_RATIO=1.5, TP2_RATIO=3.0, TP3_RATIO=5.0)

    # ── MT5 execution ─────────────────────────────────────────────────────────
    SLIPPAGE            = 10
    _SWING_INTERVAL     = 60
    _SCALP_INTERVAL     = 15   # scan every 15s in scalp mode

    # ─────────────────────────────────────────────────────────────────────────
    # Dynamic attribute resolution — returns scalp or swing value by mode
    # ─────────────────────────────────────────────────────────────────────────

    def __getattr__(self, name: str):
        scalp = (object.__getattribute__(self, "MODE") == "scalp")

        for swing_group, scalp_group in [
            (self._SWING_TFS,    self._SCALP_TFS),
            (self._SWING_BARS,   self._SCALP_BARS),
            (self._SWING_STRUCT, self._SCALP_STRUCT),
            (self._SWING_TP,     self._SCALP_TP),
        ]:
            group = scalp_group if scalp else swing_group
            if name in group:
                return group[name]

        if name == "LOOP_INTERVAL":
            return self._SCALP_INTERVAL if scalp else self._SWING_INTERVAL

        raise AttributeError(f"Config has no attribute '{name}'")