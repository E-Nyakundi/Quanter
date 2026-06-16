"""
core/config.py
==============
Central configuration for the ICT/SMC trading system.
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

Supported symbols (selectable from GUI or set directly):
  XAUUSD  — Gold vs USD  (primary / default)
  BTCUSD  — Bitcoin vs USD
  EURUSD  — Euro vs USD
  USDJPY  — USD vs Japanese Yen
  GBPUSD  — GBP vs USD  (note: broker name is GBPUSD, not USDGBP)

Each symbol carries its own calibrated parameter set in SYMBOL_PARAMS.
Access per-symbol values via  config.symbol_param("KEY").
"""

import MetaTrader5 as mt5


# ─────────────────────────────────────────────────────────────────────────────
#  Per-instrument calibrations
#  Every value that is instrument-specific lives here, nowhere else.
#
#  Keys explained:
#    POINT            — smallest price move (used for SL/TP distance maths)
#    POINT_MULTIPLIER — multiplier to convert raw (high-low) into "points"
#                       XAUUSD: MT5 point=0.01, so 1pt=0.01 price → multiply by 100
#                       EURUSD: price in pips, 1 pip = 0.0001 → multiply by 10000
#                       USDJPY: 1 pip = 0.01  → multiply by 100
#                       BTCUSD: 1 pt = 1.0  → multiply by 1
#                       GBPUSD: same as EURUSD → multiply by 10000
#    NOTE: POINT_MULTIPLIER is informational. All SL/TP/buffer runtime calcs use
#          symbol_info.point fetched live from MT5, never this config value.
#    MIN_RANGE_POINTS — minimum Asian range size in the instrument's "points"
#    FVG_MIN_GAP      — minimum Fair Value Gap in price units
#    TP_HARD_PTS      — hard ceiling TP sent to broker (in "points")
#    TRAIL_GAP_PTS    — trailing stop distance (in "points")
#    TRAIL_ACT_PTS    — trailing stop activation threshold (in "points")
#    DESCRIPTION      — human-readable label shown in GUI
# ─────────────────────────────────────────────────────────────────────────────

SYMBOL_PARAMS = {
    "XAUUSD": {
        "POINT":            0.01,
        "POINT_MULTIPLIER": 100,      # (high - low) / 0.01 = points  [FIX: was 10, wrong]
        "MIN_RANGE_POINTS": 50,       # 50 pts  ≈  $0.50 move (50 × 0.01)
        "FVG_MIN_GAP":      5.0,      # $0.50 gap
        "TP_HARD_PTS":      2500,     # $25 ceiling TP
        "TRAIL_GAP_PTS":    30,       # was 500 — trail gap = 30 pts ($0.30 per 0.01 lot)
        "TRAIL_ACT_PTS":    15,       # was 100 — trail activates at 15 pts profit
        "DESCRIPTION":      "Gold / USD  (primary)",
    },
    "BTCUSD": {
        "POINT":            1.0,
        "POINT_MULTIPLIER": 1,        # price already in whole dollars
        "MIN_RANGE_POINTS": 200,      # $200 minimum Asian range
        "FVG_MIN_GAP":      50.0,     # $50 gap
        "TP_HARD_PTS":      5000,     # $5000 ceiling TP
        "TRAIL_GAP_PTS":    1000,     # $1000 trail distance
        "TRAIL_ACT_PTS":    200,      # $200 trail activation
        "DESCRIPTION":      "Bitcoin / USD",
    },
    "EURUSD": {
        "POINT":            0.00001,
        "POINT_MULTIPLIER": 10000,    # (high - low) * 10000 = pips
        "MIN_RANGE_POINTS": 15,       # 15 pips minimum Asian range
        "FVG_MIN_GAP":      0.0003,   # 3 pip gap
        "TP_HARD_PTS":      250,      # 250 pips ceiling TP
        "TRAIL_GAP_PTS":    50,       # 50 pips trail distance
        "TRAIL_ACT_PTS":    10,       # 10 pips trail activation
        "DESCRIPTION":      "Euro / USD",
    },
    "USDJPY": {
        "POINT":            0.001,
        "POINT_MULTIPLIER": 100,      # (high - low) * 100 = pips
        "MIN_RANGE_POINTS": 15,       # 15 pips minimum Asian range
        "FVG_MIN_GAP":      0.03,     # 3 pip gap
        "TP_HARD_PTS":      250,      # 250 pips ceiling TP
        "TRAIL_GAP_PTS":    50,       # 50 pips trail distance
        "TRAIL_ACT_PTS":    10,       # 10 pips trail activation
        "DESCRIPTION":      "USD / Japanese Yen",
    },
    "GBPUSD": {
        "POINT":            0.00001,
        "POINT_MULTIPLIER": 10000,    # same structure as EURUSD
        "MIN_RANGE_POINTS": 20,       # 20 pips (GBP/USD is slightly wider)
        "FVG_MIN_GAP":      0.0004,   # 4 pip gap
        "TP_HARD_PTS":      300,      # 300 pips ceiling TP
        "TRAIL_GAP_PTS":    60,       # 60 pips trail distance
        "TRAIL_ACT_PTS":    12,       # 12 pips trail activation
        "DESCRIPTION":      "GBP / USD",
    },
}

# Canonical display names shown in the GUI pill buttons
SYMBOL_DISPLAY = {
    "XAUUSD": "XAUUSD",
    "BTCUSD": "BTCUSD",
    "EURUSD": "EURUSD",
    "USDJPY": "USDJPY",
    "GBPUSD": "GBPUSD",   # GUI shows GBPUSD; some brokers suffix with 'm' — adjust SYMBOL if needed
}

# Order matches the GUI pill row (XAUUSD always first/leftmost)
SYMBOL_ORDER = ["XAUUSD", "BTCUSD", "EURUSD", "USDJPY", "GBPUSD"]


class Config:
    # ── Instrument ────────────────────────────────────────────────────────────
    # XAUUSD is the default; the GUI writes to this attribute before each run.
    SYMBOL              = "XAUUSD"
    MAGIC               = 202401

    # ── Session mode ──────────────────────────────────────────────────────────
    # Controls which trading hours are allowed — applies to ALL 3 modes.
    # Values (from core.session_filter):
    #   "LONDON_NY"    — London/NY overlap only: 12:00–21:00 UTC (default)
    #   "ALL_SESSIONS" — All major sessions: Mon–Fri 06:00–22:00 UTC
    #   "24HR"         — Full forex week (no time filter, weekends still blocked)
    # The GUI session button cycles through these 3 states and writes here.
    SESSION_MODE = "ALL_SESSIONS"

    # Legacy alias kept for backward compatibility with any direct reads.
    # Now derived from SESSION_MODE in system.py — do not set this directly.
    SESSION_FILTER_ENABLED = True

    # ── Operating mode ────────────────────────────────────────────────────────
    MODE                = "scalp"   # "swing" | "scalp" | "funded"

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
    MAX_RISK_PERCENT    = 3.0
    MIN_RISK_PERCENT    = 0.05
    MAX_RISK_USD        = 100.0   # hard dollar cap — never risk more than this per trade

    # ── Funded account drawdown limits ────────────────────────────────────────
    FUNDED_MAX_DAILY_DD_PCT    = 4.5
    FUNDED_MAX_ALLTIME_DD_PCT  = 9.5
    FUNDED_RISK_PERCENT        = 0.5

    # (SESSION_MODE is defined above — see first session block)

    # ── Trailing stop ─────────────────────────────────────────────────────────
    TRAIL_DISTANCE_PTS  = 3000
    TRAIL_ACTIVATE_PTS  = 10
    TRAIL_POLL_SECONDS  = 5

    # ── Scalp hard lot cap ────────────────────────────────────────────────────
    SCALP_MAX_LOTS      = 10.0

    # ── Bayesian gate kill switch ─────────────────────────────────────────────
    # False = log-only (default). True = hard gate blocks low-probability paths.
    # Safe to flip True after ~20 live trades per path bucket.
    BAYES_GATE_ACTIVE   = False

    # ── Structure thresholds (swing) ─────────────────────────────────────────
    # NOTE: MIN_RANGE_POINTS and FVG_MIN_GAP are NOT here — they come from
    # SYMBOL_PARAMS so each instrument uses calibrated values.
    _SWING_STRUCT = dict(
        SWING_LOOKBACK         = 5,
        SWEEP_WICK_RATIO       = 0.4,
        DISPLACEMENT_BODY_RATIO= 0.6,
        DISPLACEMENT_BARS      = 3,
        DEEP_RETRACE_RATIO     = 0.618,
        OB_LOOKBACK            = 10,
        LTF_CONFIRM_BARS       = 10,
    )

    # ── Structure thresholds (scalp) ─────────────────────────────────────────
    _SCALP_STRUCT = dict(
        SWING_LOOKBACK         = 3,
        SWEEP_WICK_RATIO       = 0.35,
        DISPLACEMENT_BODY_RATIO= 0.50,
        DISPLACEMENT_BARS      = 5,
        DEEP_RETRACE_RATIO     = 0.70,
        OB_LOOKBACK            = 40,
        LTF_CONFIRM_BARS       = 5,
    )

    # ── Structure thresholds (funded) — same as scalp ────────────────────────
    _FUNDED_STRUCT = dict(
        SWING_LOOKBACK         = 3,
        SWEEP_WICK_RATIO       = 0.35,
        DISPLACEMENT_BODY_RATIO= 0.50,
        DISPLACEMENT_BARS      = 5,
        DEEP_RETRACE_RATIO     = 0.70,
        OB_LOOKBACK            = 40,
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
    _FUNDED_INTERVAL    = 15

    # ─────────────────────────────────────────────────────────────────────────
    #  Symbol-aware parameter helper
    # ─────────────────────────────────────────────────────────────────────────

    def symbol_param(self, key: str):
        """
        Return a per-instrument calibrated value for the active SYMBOL.
        Falls back to XAUUSD values if the symbol is not in SYMBOL_PARAMS.

        Usage:
            point     = config.symbol_param("POINT")
            fvg_gap   = config.symbol_param("FVG_MIN_GAP")
            range_min = config.symbol_param("MIN_RANGE_POINTS")
        """
        params = SYMBOL_PARAMS.get(self.SYMBOL, SYMBOL_PARAMS["XAUUSD"])
        return params[key]

    # ─────────────────────────────────────────────────────────────────────────
    # Dynamic attribute resolution — returns funded / scalp / swing value.
    # MIN_RANGE_POINTS and FVG_MIN_GAP are routed through symbol_param().
    # ─────────────────────────────────────────────────────────────────────────

    def __getattr__(self, name: str):
        # Instrument-specific params — always come from SYMBOL_PARAMS
        if name in ("MIN_RANGE_POINTS", "FVG_MIN_GAP"):
            return self.symbol_param(name)

        mode   = object.__getattribute__(self, "MODE")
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