"""
core/pepperstone.py
===================
Pepperstone broker environment constants used ONLY in backtesting.

These values emulate the real trading environment so backtest results
reflect what would actually happen on a live Pepperstone Razor account
(MT5, ASIC/FSCA region — up to 1:500 leverage on majors).

Live trading: MT5 handles all of this natively — no simulation needed.

Sources
-------
- Pepperstone official spreads page (Nov–Dec 2025 data):
    https://pepperstone.com/en/ways-to-trade/pricing/
- Pepperstone Razor account: raw ECN spreads + $7 round-turn commission
    per standard lot (100,000 units) on MT4/MT5
- Execution speed: Pepperstone advertise "from 50ms"; typical ~100–120ms
    on MT5 during active sessions; spikes to 200–500ms on news events
- Leverage: ASIC/FSCA — up to 1:500 majors, 1:200 commodities/metals,
    1:10 crypto CFDs
- Swap rates: approximate overnight financing based on current rate
    environment (mid-2025). Longs pay, shorts receive (or pay) depending
    on the rate differential.  Values in USD per lot per day.

Data structure
--------------
BROKER_ENV  — dict keyed by symbol, each value is a dict with:

    AVG_SPREAD_PIPS   — average spread in pips (floating, Razor account)
    WIDE_SPREAD_PIPS  — spread during low-liquidity / news (approx 3-5×)
    COMMISSION_USD    — round-turn commission per standard lot in USD
    POINT             — smallest price move (matches config.py SYMBOL_PARAMS)
    PIP_VALUE_USD     — USD value of 1 pip on a standard lot
    MAX_LEVERAGE      — maximum available leverage (ASIC/FSCA retail)
    TYPICAL_LEVERAGE  — sensible default for risk-adjusted trading
    LATENCY_MS        — typical execution latency in milliseconds
    LATENCY_SPIKE_MS  — latency during news / volatility events
    SWAP_LONG_USD     — overnight financing cost per lot (long), USD/day
    SWAP_SHORT_USD    — overnight financing cost per lot (short), USD/day
                        (positive = you receive, negative = you pay)
    MIN_LOT           — minimum trade size in lots
    LOT_STEP          — lot increment
    CONTRACT_SIZE     — units per standard lot

Notes on overnight trades
-------------------------
Since SessionFilter blocks overnight and weekend positions, swap charges
only apply to positions that were entered during the day and held through
the 22:00 UTC rollover.  The strategy is designed as a same-session model
(enter and exit within the trading window), so swap is nearly always zero.
The values are included for completeness and edge-case scenarios.
"""

from typing import Dict, Any

BROKER_ENV: Dict[str, Dict[str, Any]] = {

    "XAUUSD": {
        # Spreads (in price units — XAUUSD point = $0.01)
        # Pepperstone Razor avg ~$0.13/oz (≈ 13 pts); widens to ~$0.50 off-hours
        "AVG_SPREAD_PIPS":  0.13,   # $/oz (price units, not pips)
        "WIDE_SPREAD_PIPS": 0.50,   # off-hours / news
        # Commission: $5.83 round-turn per lot (Pepperstone gold CFD)
        # Gold lot = 100 oz; $3.50/side ≈ $7 RT on standard fx lot
        # For gold: Pepperstone charges approx $5.83/lot RT (based on oz)
        "COMMISSION_USD":   5.83,
        "POINT":            0.01,
        "PIP_VALUE_USD":    1.0,    # $1 per 0.01 point move per lot (100 oz)
        "MAX_LEVERAGE":     200,    # 1:200 for commodities/metals (ASIC)
        "TYPICAL_LEVERAGE": 100,
        "LATENCY_MS":       100,
        "LATENCY_SPIKE_MS": 400,
        "SWAP_LONG_USD":    -3.50,  # cost per lot per day (long)
        "SWAP_SHORT_USD":    1.20,  # receive per lot per day (short)
        "MIN_LOT":          0.01,
        "LOT_STEP":         0.01,
        "CONTRACT_SIZE":    100,    # 100 troy oz per lot
    },

    "BTCUSD": {
        # BTCUSD on Pepperstone: spread typically $20–50; widens heavily
        "AVG_SPREAD_PIPS":  25.0,   # USD spread (price units)
        "WIDE_SPREAD_PIPS": 150.0,
        "COMMISSION_USD":   0.0,    # No separate commission — spread-only CFD
        "POINT":            1.0,
        "PIP_VALUE_USD":    1.0,    # $1 per $1 move per lot
        "MAX_LEVERAGE":     10,     # 1:10 crypto (ASIC regulated)
        "TYPICAL_LEVERAGE": 5,
        "LATENCY_MS":       100,
        "LATENCY_SPIKE_MS": 500,
        "SWAP_LONG_USD":   -12.0,
        "SWAP_SHORT_USD":   -8.0,
        "MIN_LOT":          0.01,
        "LOT_STEP":         0.01,
        "CONTRACT_SIZE":    1,      # 1 BTC per lot
    },

    "EURUSD": {
        # Razor avg ~0.1 pip; typical 0.1–0.3 pip; widens to 1–3 on news
        "AVG_SPREAD_PIPS":  0.10,   # pips (1 pip = 0.0001)
        "WIDE_SPREAD_PIPS": 1.50,
        "COMMISSION_USD":   7.0,    # $7 round-turn per standard lot (Razor MT5)
        "POINT":            0.00001,
        "PIP_VALUE_USD":    10.0,   # $10 per pip per standard lot
        "MAX_LEVERAGE":     500,    # 1:500 majors (ASIC/FSCA)
        "TYPICAL_LEVERAGE": 100,
        "LATENCY_MS":       80,
        "LATENCY_SPIKE_MS": 300,
        "SWAP_LONG_USD":   -5.50,
        "SWAP_SHORT_USD":   3.20,
        "MIN_LOT":          0.01,
        "LOT_STEP":         0.01,
        "CONTRACT_SIZE":    100_000,
    },

    "USDJPY": {
        # Razor avg ~0.25 pip; widens to 1–2 on news
        "AVG_SPREAD_PIPS":  0.25,
        "WIDE_SPREAD_PIPS": 1.50,
        "COMMISSION_USD":   7.0,
        "POINT":            0.001,
        "PIP_VALUE_USD":    9.1,    # ~$9.10 per pip at ~110 USDJPY
        "MAX_LEVERAGE":     500,
        "TYPICAL_LEVERAGE": 100,
        "LATENCY_MS":       80,
        "LATENCY_SPIKE_MS": 300,
        "SWAP_LONG_USD":    3.80,   # USD higher rate → long earns
        "SWAP_SHORT_USD":  -8.20,
        "MIN_LOT":          0.01,
        "LOT_STEP":         0.01,
        "CONTRACT_SIZE":    100_000,
    },

    "GBPUSD": {
        # Razor avg ~0.49 pip; widens to 2–4 on news
        "AVG_SPREAD_PIPS":  0.49,
        "WIDE_SPREAD_PIPS": 2.50,
        "COMMISSION_USD":   7.0,
        "POINT":            0.00001,
        "PIP_VALUE_USD":    10.0,
        "MAX_LEVERAGE":     500,
        "TYPICAL_LEVERAGE": 100,
        "LATENCY_MS":       80,
        "LATENCY_SPIKE_MS": 350,
        "SWAP_LONG_USD":   -4.20,
        "SWAP_SHORT_USD":   1.80,
        "MIN_LOT":          0.01,
        "LOT_STEP":         0.01,
        "CONTRACT_SIZE":    100_000,
    },
}


def get_env(symbol: str) -> Dict[str, Any]:
    """
    Return the broker environment dict for *symbol*.
    Falls back to XAUUSD if the symbol is not found.
    """
    return BROKER_ENV.get(symbol, BROKER_ENV["XAUUSD"])


def spread_in_price(symbol: str, wide: bool = False) -> float:
    """
    Return the spread in native price units (not pips) for *symbol*.
    For XAUUSD/BTCUSD this is already in price units.
    For forex pairs (EURUSD etc) 1 pip = 0.0001, so we convert.
    """
    env  = get_env(symbol)
    pips = env["WIDE_SPREAD_PIPS"] if wide else env["AVG_SPREAD_PIPS"]
    # For instruments where PIP_VALUE ≠ POINT, convert pips → price units
    # XAUUSD / BTCUSD: already expressed in price units (not pip-denominated)
    if symbol in ("XAUUSD", "BTCUSD"):
        return pips   # value already in price units
    # Forex pairs: 1 pip = 10 × POINT (e.g. EURUSD: 1 pip = 0.0001 = 10 × 0.00001)
    return pips * env["POINT"] * 10


def commission_per_lot(symbol: str) -> float:
    """Return round-turn commission in USD per standard lot."""
    return get_env(symbol)["COMMISSION_USD"]


def latency_seconds(symbol: str, spike: bool = False) -> float:
    """Return typical execution latency in seconds."""
    env = get_env(symbol)
    ms  = env["LATENCY_SPIKE_MS"] if spike else env["LATENCY_MS"]
    return ms / 1000.0