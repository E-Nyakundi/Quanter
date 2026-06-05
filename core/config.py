"""
core/config.py
==============
Central configuration for the XAUUSD ICT/SMC trading system.
All tuneable parameters live here — no magic numbers anywhere else.
"""

import MetaTrader5 as mt5


class Config:
    # ── Instrument ────────────────────────────────────────────────────────────
    SYMBOL              = "XAUUSD"
    MAGIC               = 202401            # Unique order identifier

    # ── Timeframes ────────────────────────────────────────────────────────────
    TF_LTF              = mt5.TIMEFRAME_M1  # M1  — LTF confirmation
    TF_ENTRY            = mt5.TIMEFRAME_M5  # M5  — sweep + displacement + entry
    TF_ASIAN            = mt5.TIMEFRAME_M15 # M15 — Asian session range
    TF_MID              = mt5.TIMEFRAME_H1  # H1  — mid context
    TF_HTF              = mt5.TIMEFRAME_H4  # H4  — HTF regime

    # ── Bars to fetch per timeframe ───────────────────────────────────────────
    BARS_LTF            = 200
    BARS_ENTRY          = 200
    BARS_ASIAN          = 200
    BARS_MID            = 300
    BARS_HTF            = 300

    # ── Session timing (UTC hours) ────────────────────────────────────────────
    ASIAN_SESSION_START = 0                 # 00:00 UTC
    ASIAN_SESSION_END   = 7                 # 07:00 UTC (exclusive)

    # ── Risk parameters ───────────────────────────────────────────────────────
    RISK_PERCENT        = 0.75              # Default risk per trade (%)
    MAX_RISK_PERCENT    = 1.0               # Hard cap
    MIN_RISK_PERCENT    = 0.5               # Hard floor

    # ── Structure thresholds ──────────────────────────────────────────────────
    SWING_LOOKBACK      = 5                 # Pivot bars left/right for swing detection
    MIN_RANGE_POINTS    = 50                # Minimum valid Asian range (points)
    SWEEP_WICK_RATIO    = 0.4               # Wick ≥ 40% of candle range = valid rejection
    DISPLACEMENT_BODY_RATIO = 0.6           # Body ≥ 60% of candle range = impulsive
    DISPLACEMENT_BARS   = 3                 # Post-sweep bars to scan for displacement
    DEEP_RETRACE_RATIO  = 0.618             # Fib 61.8% — retracement beyond = displacement invalid
    OB_LOOKBACK         = 10                # Bars to search backwards for Order Block
    FVG_MIN_GAP         = 5.0              # Minimum FVG gap size (points)
    LTF_CONFIRM_BARS    = 10                # M1 bars to scan for LTF confirmation

    # ── HTF regime thresholds ─────────────────────────────────────────────────
    MIN_BOS_SWINGS      = 2                 # Swings needed to confirm expansion
    CHOP_THRESHOLD      = 0.35              # ATR/range ratio above this = transition/chop

    # ── Take profit R-multiple fallbacks ─────────────────────────────────────
    TP1_RATIO           = 1.5               # TP1 fallback if no liquidity pool found
    TP2_RATIO           = 3.0               # TP2 fallback
    TP3_RATIO           = 5.0               # TP3 fallback (HTF runner)

    # ── MT5 execution ─────────────────────────────────────────────────────────
    SLIPPAGE            = 10                # Max deviation in points
    LOOP_INTERVAL       = 60               # Seconds between live scan cycles