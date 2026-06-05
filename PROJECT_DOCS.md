# XAUUSD ICT / SMC Trading System — Project Documentation

**Document Type:** Technical Project Documentation  
**Version:** 2.0.0  
**Status:** Active Development  
**Last Updated:** June 2026

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Strategic Foundation](#2-strategic-foundation)
3. [System Architecture](#3-system-architecture)
4. [Data Flow](#4-data-flow)
5. [Module Specifications](#5-module-specifications)
6. [Decision Logic & Rules Engine](#6-decision-logic--rules-engine)
7. [Risk Framework](#7-risk-framework)
8. [MT5 Integration Layer](#8-mt5-integration-layer)
9. [Configuration Reference](#9-configuration-reference)
10. [Edge Cases & Known Limitations](#10-edge-cases--known-limitations)
11. [Testing & Validation](#11-testing--validation)
12. [Deployment](#12-deployment)
13. [Future Roadmap](#13-future-roadmap)
14. [Glossary](#14-glossary)

---

## 1. Project Overview

### 1.1 Purpose

This system automates a liquidity-based ICT (Inner Circle Trader) / SMC (Smart Money Concepts) trading strategy on XAUUSD (spot gold) using MetaTrader 5 as the execution broker and Python as the analytical and orchestration layer.

The core premise is that institutional participants leave behind traceable footprints in price — specifically through liquidity sweeps, displacement moves, and order flow imbalances. This system detects those footprints algorithmically and produces trade signals or executes orders when all conditions are simultaneously met.

### 1.2 Goals

- Translate a manual ICT/SMC discretionary model into a deterministic, rule-based system
- Enforce strict entry conditions to eliminate low-quality setups
- Produce fully explainable, logged trade decisions
- Support both live execution and historical backtesting
- Maintain modularity so individual components can be updated independently

### 1.3 Scope

| In Scope | Out of Scope |
|---|---|
| XAUUSD signal generation | Other instruments |
| MT5 market order execution | Limit/stop order entry types |
| Asian session range model | London / New York specific models |
| Multi-timeframe analysis (M1–H4) | Tick-level analysis |
| Fixed fractional risk sizing | Portfolio-level risk management |
| Backtest signal replay | Full P&L simulation engine |

### 1.4 Version History

| Version | Change |
|---|---|
| 1.0.0 | Single-file monolith (`base.py`) |
| 2.0.0 | Full modular refactor into `core/`, `engine/`, `execution/`, `utils/` packages |

---

## 2. Strategic Foundation

### 2.1 Core Concept

The strategy operates on the principle that price moves to collect liquidity before reversing. Institutional orders cannot be filled at a single price — they require a pool of opposing orders to fill against. These pools accumulate above swing highs, below swing lows, and at session extremes. The strategy identifies when price has swept one of these pools and then trades the resulting institutional reversal.

### 2.2 The Four Conditions That Must Coexist

Every valid trade requires all four of the following to be true simultaneously:

```
1. CONTEXT    — HTF (H4) structure is in a defined expansion phase
2. TRIGGER    — Price sweeps the Asian session high or low
3. MOMENTUM   — A valid displacement move follows the sweep
4. TIMING     — Price retraces to a supply/demand zone with LTF confirmation
```

None of these four conditions can substitute for another. They are sequential gates, not scored criteria.

### 2.3 Why Asian Session Range

The Asian session (00:00–07:00 UTC) is characterised by low volatility and range-bound price action. This creates a well-defined liquidity zone — retail traders place stops above the high and below the low. The London and New York sessions frequently begin by sweeping one of these levels before establishing their true directional move for the day.

### 2.4 Why External Structure Only

The strategy deliberately ignores internal (minor) swing points for directional bias. Only external structure — the most recent significant swing high or swing low — is used to define a Break of Structure (BOS). Internal swings create noise and lead to premature bias shifts. This is a core ICT principle preserved exactly in the implementation.

### 2.5 Why Entry on Confirmation, Not Touch

Entering on touch of an Order Block or FVG is a common cause of loss in SMC trading. Price may wick into a zone and continue without reversing. The LTF confirmation requirement (M1 micro-BOS or rejection wick) ensures that institutional order flow has already been activated at the zone before entry is taken.

---

## 3. System Architecture

### 3.1 Package Layout

```
Quanter/
├── __main__.py              # Enables: python -m Quanter
├── main.py                  # Entry point — live / single cycle / backtest modes
├── system.py                # ICTSMCSystem orchestrator
│
├── core/                    # Shared infrastructure
│   ├── config.py            # All tuneable parameters
│   ├── models.py            # Dataclasses passed between all modules
│   └── logging_setup.py     # Centralised logging configuration
│
├── engine/                  # Analytical modules — no MT5 order calls ever
│   ├── market_structure.py  # Module 1
│   ├── liquidity.py         # Module 2
│   ├── sweep.py             # Module 3
│   ├── displacement.py      # Module 4
│   ├── entry.py             # Module 5
│   └── risk.py              # Module 6
│
├── execution/               # MT5 interface — only layer that calls broker APIs
│   ├── data_provider.py     # MT5DataProvider
│   └── executor.py          # TradeExecutor
│
└── utils/
    └── backtester.py        # Walk-forward replay
```

### 3.2 High-Level Pipeline

```
┌─────────────────────────────────────────────────────────────────┐
│                        ICTSMCSystem                             │
│                    system.py / run_cycle()                      │
└────────────────────────────┬────────────────────────────────────┘
                             │
        ┌────────────────────▼─────────────────────┐
        │         execution/data_provider.py        │
        │   MT5DataProvider.get_all_timeframes()    │
        └───┬───────┬───────┬───────┬───────┬───────┘
           M1      M5     M15      H1      H4
            │       │       │       │       │
            │       │       │       │       ▼
            │       │       │       │  engine/market_structure.py
            │       │       │       │  → HTF regime + bias
            │       │       ▼       │
            │       │  engine/liquidity.py
            │       │  → Asian range (AH/AL)
            │       │  → Liquidity pools (TP targets)
            │       │
            │       ▼
            │   engine/sweep.py
            │   → Sweep of AH or AL
            │   → Rejection + non-grind validation
            │
            │   engine/displacement.py
            │   → Impulsive BOS
            │   → FVG detection
            │   → Deep retrace check
            │
            │   engine/entry.py
            │   → Order Block location
            │   → OB / FVG zone check
            │   ▼
            M1  LTF confirmation
            → Micro-BOS or rejection wick
                             │
                             ▼
                        engine/risk.py
                        → SL calculation
                        → TP1 / TP2 / TP3
                        → Lot size
                             │
                             ▼
                        core/models.py → TradeSignal
                        (BUY / SELL / NO TRADE)
                             │
                      [if auto_execute=True]
                             ▼
                        execution/executor.py
                        → MT5 order_send()
```

### 3.3 Design Principles

**Sequential gate logic** — Each module is a pass/fail gate. If any gate returns invalid, the pipeline short-circuits and returns NO TRADE immediately. There is no scoring system, no partial credit, no weighted conditions.

**Immutable data structures** — All intermediate results (Sweep, Displacement, OrderBlock, etc.) are Python dataclasses defined in `core/models.py` with a `valid` boolean flag. This makes pipeline state explicit and traceable at every step.

**Stateless cycles** — Each scan cycle fetches fresh data and re-evaluates all conditions from scratch. No state is carried between cycles except MT5 open position checks (to enforce the one-trade rule).

**Separation of analysis and execution** — The `engine/` package and `system.py` never import from `execution/executor.py`. Only `TradeExecutor` communicates with the MT5 order API. This separation allows the full analytical pipeline to run in backtest mode with zero broker calls.

**Single source of truth for config** — All parameters live in `core/config.py`. No hardcoded values exist anywhere else in the codebase.

### 3.4 Class Dependency Map

```
core/config.py (Config)
   │
   ├──► execution/data_provider.py  (MT5DataProvider)
   ├──► engine/market_structure.py  (MarketStructureEngine)
   ├──► engine/liquidity.py         (LiquidityDetector)
   ├──► engine/sweep.py             (SweepDetector)
   ├──► engine/displacement.py      (DisplacementDetector)
   ├──► engine/entry.py             (EntryEngine)
   ├──► engine/risk.py              (RiskManager)
   └──► execution/executor.py       (TradeExecutor)
            │
            └──► system.py (ICTSMCSystem — composes all of the above)
                      │
                      └──► utils/backtester.py (Backtester)
```

All modules receive `Config` at construction and communicate via the typed dataclasses from `core/models.py`.

---

## 4. Data Flow

### 4.1 Per-Cycle Data Pipeline

```
Step 1: MT5DataProvider.get_all_timeframes()
        → Returns dict: { "M1": df, "M5": df, "M15": df, "H1": df, "H4": df }
        → Each df: columns = [time, open, high, low, close, tick_volume, spread, real_volume]

Step 2: MarketStructureEngine.classify_regime(df_H4)
        → Detects swing highs/lows on H4
        → Returns (regime: str, bias: str)
        → Gate: bias must be 'bullish' or 'bearish' to continue

Step 3: LiquidityDetector.get_asian_range(df_M15)
        → Filters M15 to Asian session hours
        → Validates 2+ swing highs and 2+ swing lows
        → Validates range size ≥ MIN_RANGE_POINTS
        → Returns AsianRange (valid=True/False)
        → Gate: must be valid to continue

Step 4: LiquidityDetector.find_liquidity_pools(df_M15, asian_range)
        → Scans for equal highs/lows clusters
        → Records session high/low (last 96 M15 bars = ~24h)
        → Returns pools dict (used later for TP targets)

Step 5: SweepDetector.detect_sweep(df_M5, asian_range)
        → Scans last 20 M5 candles
        → Tests each candle for wick through AH or AL
        → Validates rejection wick ≥ 40% of candle range
        → Validates close back inside range
        → Validates no grinding (≤1 post-sweep close beyond level)
        → Returns Sweep (valid=True/False)
        → Gate: must be valid AND direction must match HTF bias

Step 6: DisplacementDetector.detect_displacement(df_M5, sweep)
        → Scans bars immediately after sweep
        → Counts impulsive candles (body ≥ 60% of range)
        → Confirms external BOS (close beyond pre-sweep swing)
        → Calculates retracement ratio vs displacement range
        → Gate: retracement must be < 61.8%
        → Detects FVG (3-candle gap ≥ FVG_MIN_GAP points)
        → Returns Displacement (valid=True/False)

Step 7: EntryEngine.find_order_block(df_M5, displacement)
        → Searches last OB_LOOKBACK candles
        → Finds last opposing candle before displacement
        → Returns OrderBlock with high/low bounds

Step 8: EntryEngine.validate_entry(df_M5, df_M1, displacement, order_block, htf_bias)
        → Checks current price is inside OB or FVG zone
        → Runs LTF confirmation on M1 (micro-BOS or rejection wick)
        → Gate: both must pass
        → Returns (is_valid, reason, entry_price)

Step 9: RiskManager.calculate_sl / calculate_tps / calculate_lot_size
        → SL: displacement origin ± 0.1% buffer
        → TPs: pulled from liquidity pools, fallback to R-multiples
        → Lot: fixed fractional based on account balance

Step 10: TradeSignal constructed and logged
         → If auto_execute=True: TradeExecutor.send_order()
```

### 4.2 Timeframe Roles

| Timeframe | Bars Fetched | Primary Role | Secondary Role |
|---|---|---|---|
| H4 | 300 | HTF regime classification | HTF swing liquidity for TP3 |
| H1 | 300 | Context reference | Reserved for future mid-structure module |
| M15 | 200 | Asian session range | Session high/low, liquidity pools |
| M5 | 200 | Sweep detection | Displacement detection, entry zone |
| M1 | 200 | LTF confirmation | — |

---

## 5. Module Specifications

### 5.1 MarketStructureEngine (`engine/market_structure.py`)

**Input:** H4 OHLCV DataFrame  
**Output:** `(regime: str, bias: str)`

**Regime Classification Logic:**

| Condition | Regime | Bias |
|---|---|---|
| HH + HL over last N swings | markup | bullish |
| LH + LL over last N swings | markdown | bearish |
| ATR/range ratio > CHOP_THRESHOLD | transition | none |
| Price in lower 40% of 100-bar range | accumulation | none |
| Price in upper 60% of 100-bar range | distribution | none |

**Swing Detection:** Pivot method. A bar is a swing high if its high is the highest value in a window of `SWING_LOOKBACK` bars on each side. Same logic inverted for swing lows. Only external structure qualifies.

**ATR Calculation:** Standard 14-period Average True Range. Used exclusively for chop detection, not for stop placement.

---

### 5.2 LiquidityDetector (`engine/liquidity.py`)

**Input:** M15 OHLCV DataFrame  
**Output:** `AsianRange`, `Dict` of liquidity pools

**Asian Range Validity Rules:**

```
1. Session must contain ≥ 4 candles
2. ≥ 2 internal swing highs within the session
3. ≥ 2 internal swing lows within the session
4. (AH - AL) × 10 ≥ MIN_RANGE_POINTS (50 by default)
```

**Premium / Discount Zones:**

```
Midpoint    = (AH + AL) / 2
Premium     = (Midpoint, AH)    ← sell zone in bearish context
Discount    = (AL, Midpoint)    ← buy zone in bullish context
```

**Equal Highs/Lows Detection:**
Swing prices within 0.1% of each other are grouped into clusters. Cluster midpoints are recorded as equal high/low liquidity pools and used as TP targets.

**Session Fallback:** If today's Asian session has fewer than 4 candles (session still in progress), the system automatically falls back to the previous day's session.

---

### 5.3 SweepDetector (`engine/sweep.py`)

**Input:** M5 OHLCV DataFrame, `AsianRange`  
**Output:** `Sweep`

**Valid Sweep — All Three Must Be True:**

```
1. Wick condition:    candle.low  < asian_range.low  (bullish sweep)
                   OR candle.high > asian_range.high (bearish sweep)

2. Rejection:         wick_size / candle_range ≥ SWEEP_WICK_RATIO (0.4)
                      AND close back inside range
                      (checked on sweep candle or next candle)

3. Non-grind:         post-sweep candles do NOT have ≥ 2 closes beyond level
```

**Invalid Sweep Conditions:**

| Condition | Detection Method |
|---|---|
| Slow breakout continuation | Close does not return inside range |
| No rejection | Wick ratio < 0.4 |
| Grinding above/below level | ≥ 2 closes beyond level in 4 post-sweep bars |

---

### 5.4 DisplacementDetector (`engine/displacement.py`)

**Input:** M5 OHLCV DataFrame, `Sweep`  
**Output:** `Displacement`

**Validation Sequence:**

```
1. Impulsive candle check:
   — Scan DISPLACEMENT_BARS candles after sweep
   — At least 1 candle must have body/range ≥ 0.6

2. External BOS confirmation:
   — Bullish: any close > max(high) of 20 bars before sweep
   — Bearish: any close < min(low) of 20 bars before sweep

3. Deep retracement check:
   — displacement_range = |end_price - origin|
   — retrace_ratio = how far price pulled back from end_price
   — If retrace_ratio ≥ 0.618 → INVALID

4. FVG detection (non-blocking, marker only):
   — 3-candle pattern: candle[0].high < candle[2].low (bullish)
   — Gap must be ≥ FVG_MIN_GAP (5.0 points)
   — Recorded as fvg_high / fvg_low on Displacement object
```

**Design Note — FVG as Optional Marker:**  
FVG is not required for displacement to be valid. When present it provides a second entry zone alongside the Order Block. The system uses whichever zone price reaches first.

---

### 5.5 EntryEngine (`engine/entry.py`)

**Input:** M5 DataFrame, M1 DataFrame, `Displacement`, `OrderBlock`, `htf_bias`  
**Output:** `(is_valid: bool, reason: str, entry_price: float)`

**Order Block Definition:**

```
Bullish displacement → last bearish (open > close) candle before move
Bearish displacement → last bullish (close > open) candle before move
```

**Entry Zone Check:**  
Current M5 close must be inside `[ob.low, ob.high]` or `[fvg.low, fvg.high]`. Price outside both zones = NO TRADE.

**LTF Confirmation (M1):**

| Signal | Condition |
|---|---|
| Micro bullish BOS | Last M1 close > high of 3 bars ago |
| Bullish rejection wick | Lower wick > body AND close > open on last M1 candle |
| Micro bearish BOS | Last M1 close < low of 3 bars ago |
| Bearish rejection wick | Upper wick > body AND close < open on last M1 candle |

Only one of the four signals is needed.

---

### 5.6 RiskManager (`engine/risk.py`)

**Input:** `Displacement`, entry price, liquidity pools, HTF swings, account info  
**Output:** `sl`, `tp1`, `tp2`, `tp3`, `lot_size`

**Stop Loss:**

```
Bullish: SL = displacement.origin_price × (1 - 0.001)   ← 0.1% below swept low
Bearish: SL = displacement.origin_price × (1 + 0.001)   ← 0.1% above swept high
```

**Take Profit Priority:**

```
For each TP level:
  1. Check if a real liquidity pool exists in the correct direction
  2. If yes → use that pool price as the TP
  3. If no  → fall back to R-multiple ratio (1.5R, 3R, 5R)
```

**Lot Size Formula:**

```
risk_amount       = account_balance × (RISK_PERCENT / 100)
sl_distance_pts   = |entry - sl| / point_size
value_per_point   = (tick_value / tick_size) × point_size
lot_size_raw      = risk_amount / (sl_distance_pts × value_per_point)
lot_size          = round to nearest volume_step, clamped to [volume_min, volume_max]
```

---

### 5.7 TradeExecutor (`execution/executor.py`)

**Input:** `TradeSignal`  
**Output:** MT5 order result (bool)

**Order Parameters:**

| Field | Value |
|---|---|
| Action | `TRADE_ACTION_DEAL` (market order) |
| Type | `ORDER_TYPE_BUY` or `ORDER_TYPE_SELL` |
| TP on order | TP1 only (TP2/TP3 logged for manual management) |
| Filling | `ORDER_FILLING_IOC` |
| Magic | `Config.MAGIC` (202401) |
| Comment | `ICT_SMC_BOT` |

**One-Trade Rule:**  
Before sending any order, `positions_get()` is called filtering by symbol and magic number. If any position exists, the order is blocked. No averaging, no pyramiding.

**Design Note — TP1 Only on Order:**  
MT5 supports only one TP per position natively. TP2 and TP3 are logged as runner targets for manual partial close management. A future version may implement partial close logic via `TRADE_ACTION_SLTP`.

---

### 5.8 MT5DataProvider (`execution/data_provider.py`)

**Responsibilities:**
- `connect()` / `disconnect()` — MT5 terminal lifecycle
- `get_ohlcv(timeframe, count)` — single-timeframe fetch
- `get_all_timeframes()` — fetches all 5 timeframes in one call, returns `Dict[str, DataFrame]`
- `get_account_balance()` — returns current balance as float
- `get_symbol_info()` — returns MT5 symbol_info object for lot/tick calculations

This is the only module that calls `mt5.copy_rates_from_pos()`. All other modules receive DataFrames — none of them know MT5 exists.

---

## 6. Decision Logic & Rules Engine

### 6.1 Full Gate Sequence

```
Gate 1: HTF bias ∈ {bullish, bearish}
         → FAIL: return NO TRADE ("HTF regime unclear")

Gate 2: asian_range.valid == True
         → FAIL: return NO TRADE ("Asian range invalid")

Gate 3: sweep.valid == True
         → FAIL: return NO TRADE ("No valid sweep")

Gate 4: sweep.direction == htf_bias
         → FAIL: return NO TRADE ("Sweep direction conflicts with HTF bias")

Gate 5: displacement.valid == True
         → FAIL: return NO TRADE ("No valid displacement")

Gate 6: entry_valid == True (OB/FVG zone + LTF confirmation)
         → FAIL: return NO TRADE ("Entry not yet valid: [reason]")

PASS ALL → return BUY or SELL signal
```

### 6.2 Reason String Format

```
Valid trade:
  "HTF=MARKUP (bullish) | Asian AH=2345.120/AL=2331.880 |
   Sweep=bullish @ 2331.880 | Displacement valid |
   Entry confirmed from OB | LTF: LTF micro bullish BOS"

Failed gate example:
  "Displacement INVALID: deep retracement (0.652 ≥ 0.618). NO TRADE."
```

---

## 7. Risk Framework

### 7.1 Risk Per Trade

- Default: 0.75% of account balance
- Range: 0.5% – 1.0% (configurable via `RISK_PERCENT`)
- Hard limits: `MAX_RISK_PERCENT = 1.0`, `MIN_RISK_PERCENT = 0.5`

### 7.2 Risk Edge Cases

| Condition | Handling |
|---|---|
| Lot size below volume_min | Clamps to volume_min |
| Lot size above volume_max | Clamps to volume_max |
| No account balance data | Returns volume_min as fallback |
| SL distance = 0 | Returns volume_min as fallback |

### 7.3 Rules Not Implemented (by design)

| Rule | Reason Not Automated |
|---|---|
| Daily drawdown limit | Requires session-level state tracking (v1.1 roadmap) |
| News filter | Requires external economic calendar API (v1.3 roadmap) |
| TP2 / TP3 partial close | MT5 native limitation (v1.1 roadmap) |

---

## 8. MT5 Integration Layer

### 8.1 Connection Lifecycle

```
mt5.initialize()          ← called once at system startup (data_provider.connect())
  ↓
mt5.copy_rates_from_pos() ← called every cycle for each timeframe
  ↓
mt5.account_info()        ← called once per cycle for balance
mt5.symbol_info()         ← called once per cycle for lot calculation
  ↓
mt5.positions_get()       ← called before every order (one-trade rule)
  ↓
mt5.order_send()          ← called only if auto_execute=True and all gates pass
  ↓
mt5.shutdown()            ← called on KeyboardInterrupt or system exit
```

### 8.2 Error Handling

| Scenario | Behaviour |
|---|---|
| `mt5.initialize()` fails | Logs error, system does not start |
| `copy_rates_from_pos()` returns None | Cycle aborts, NO TRADE returned |
| `order_send()` retcode ≠ DONE | Logs error with MT5 comment string |
| `account_info()` returns None | Lot size defaults to volume_min |

### 8.3 MT5 DataFrame Columns

```
time          → datetime (converted from Unix timestamp)
open, high, low, close  → float
tick_volume   → int
spread        → int
real_volume   → int
```

Only `time`, `open`, `high`, `low`, `close` are used by the analytical modules.

---

## 9. Configuration Reference

All parameters are defined in `core/config.py`. No hardcoded values exist outside this file.

| Parameter | Default | Type | Description |
|---|---|---|---|
| `SYMBOL` | `XAUUSD` | str | MT5 symbol name (broker-dependent) |
| `MAGIC` | `202401` | int | Order identifier |
| `TF_LTF` | `TIMEFRAME_M1` | int | LTF for confirmation |
| `TF_ENTRY` | `TIMEFRAME_M5` | int | Entry + displacement TF |
| `TF_ASIAN` | `TIMEFRAME_M15` | int | Asian range TF |
| `TF_MID` | `TIMEFRAME_H1` | int | Mid context TF |
| `TF_HTF` | `TIMEFRAME_H4` | int | HTF regime TF |
| `BARS_LTF` | `200` | int | Candles to fetch for M1 |
| `BARS_ENTRY` | `200` | int | Candles to fetch for M5 |
| `BARS_ASIAN` | `200` | int | Candles to fetch for M15 |
| `BARS_MID` | `300` | int | Candles to fetch for H1 |
| `BARS_HTF` | `300` | int | Candles to fetch for H4 |
| `ASIAN_SESSION_START` | `0` | int | UTC hour start |
| `ASIAN_SESSION_END` | `7` | int | UTC hour end (exclusive) |
| `RISK_PERCENT` | `0.75` | float | % of balance risked per trade |
| `MAX_RISK_PERCENT` | `1.0` | float | Hard cap |
| `MIN_RISK_PERCENT` | `0.5` | float | Hard floor |
| `SWING_LOOKBACK` | `5` | int | Bars each side for pivot detection |
| `MIN_RANGE_POINTS` | `50` | int | Min Asian range size in points |
| `SWEEP_WICK_RATIO` | `0.4` | float | Min wick/range ratio for rejection |
| `DISPLACEMENT_BODY_RATIO` | `0.6` | float | Min body/range ratio for impulse |
| `DISPLACEMENT_BARS` | `3` | int | Bars to scan post-sweep |
| `DEEP_RETRACE_RATIO` | `0.618` | float | Fib invalidation level |
| `OB_LOOKBACK` | `10` | int | Bars to search for Order Block |
| `FVG_MIN_GAP` | `5.0` | float | Min FVG gap in points |
| `LTF_CONFIRM_BARS` | `10` | int | M1 bars for LTF confirmation check |
| `MIN_BOS_SWINGS` | `2` | int | Swing count required for BOS |
| `CHOP_THRESHOLD` | `0.35` | float | ATR/range ratio above which = chop |
| `TP1_RATIO` | `1.5` | float | R-multiple fallback TP1 |
| `TP2_RATIO` | `3.0` | float | R-multiple fallback TP2 |
| `TP3_RATIO` | `5.0` | float | R-multiple fallback TP3 |
| `SLIPPAGE` | `10` | int | Max deviation in points |
| `LOOP_INTERVAL` | `60` | int | Seconds between cycles |

### 9.1 Broker-Specific Adjustments

| Broker Setting | What to Check |
|---|---|
| Symbol name | Some brokers use `XAUUSDm`, `GOLD`, `XAUUSD.` |
| Server UTC offset | Adjust `ASIAN_SESSION_START/END` accordingly |
| Point size | Verified automatically via `symbol_info.point` |
| Volume step | Handled in lot size calculation |

---

## 10. Edge Cases & Known Limitations

### 10.1 Edge Cases Handled

| Scenario | Handling |
|---|---|
| Asian session not yet complete | Falls back to previous day's session |
| Fewer than 4 Asian candles | Range marked invalid, NO TRADE |
| Zero-range candles (doji/gaps) | Wick ratio check prevents division by zero |
| Account balance = 0 | Lot defaults to `volume_min` |
| No swings found in HTF window | Returns transition/none regime |
| FVG gap below minimum | FVG not recorded; OB-only entry considered |
| Sweep candle has no next candle yet | Rejection window limited to available bars |

### 10.2 Known Limitations

**1. Backtesting is live-data replay, not true simulation**
The `Backtester` calls `run_cycle()` which fetches live MT5 data at the time of each step. It does not inject historical data slices. True bar-by-bar simulation requires a separate historical data injection layer that overrides `MT5DataProvider`.

**2. TP2 / TP3 are not auto-managed**
Only TP1 is placed on the MT5 order. TP2 and TP3 are logged values. Partial position management is a manual responsibility or requires a companion EA.

**3. News spike detection is absent**
The system has no connection to an economic calendar. Avoiding high-impact news windows is a manual monitoring responsibility during live trading.

**4. Asian session timing assumes UTC broker time**
If a broker's server time differs from UTC, `ASIAN_SESSION_START` and `ASIAN_SESSION_END` must be adjusted manually.

**5. LTF confirmation is simplified**
The M1 logic uses a fixed 3-bar lookback for micro-BOS and a single-candle wick check. Full micro-structure analysis is a candidate for the v1.2 refinement module.

**6. Single instrument only**
The system is architected for XAUUSD. Supporting multiple symbols requires either multiple system instances or a full symbol-parameterisation refactor (v2.0 roadmap).

---

## 11. Testing & Validation

### 11.1 Unit Test Targets

Each module should be tested independently with synthetic OHLCV DataFrames:

| Module | Test Cases |
|---|---|
| `MarketStructureEngine` | HH/HL series → markup; LH/LL → markdown; flat → transition |
| `LiquidityDetector` | Valid range with 2+ swings; invalid compressed range; incomplete session fallback |
| `SweepDetector` | Valid wick + rejection; grinding invalidation; no rejection |
| `DisplacementDetector` | Valid BOS + impulse; deep retrace invalidation; FVG present/absent |
| `EntryEngine` | Price in OB zone with LTF BOS; price outside zone; LTF fails |
| `RiskManager` | SL placement; TP from pools vs ratio fallback; lot size calculation |

### 11.2 Integration Test

Run `system.run_once()` with MT5 connected on a demo account. Verify:

- All 5 timeframes return data
- Logging shows each gate result
- `TradeSignal` is fully populated or returns `NO TRADE` with reason
- No uncaught exceptions during normal market hours

### 11.3 Recommended Pre-Live Checklist

- [ ] Demo account test: minimum 30 cycles with NO TRADE filtering working correctly
- [ ] Confirm symbol name matches broker exactly (e.g. `XAUUSD` vs `XAUUSDm`)
- [ ] Confirm Asian session hours match broker server time (UTC)
- [ ] Run with `auto_execute=False` during initial observation period
- [ ] Review logged NO TRADE reasons to confirm all gates are triggering as expected
- [ ] Enable `auto_execute=True` only after manual validation of at least 3 signal cycles

---

## 12. Deployment

### 12.1 System Requirements

| Component | Requirement |
|---|---|
| OS | Windows 10 / 11 (MetaTrader5 Python package limitation) |
| Python | 3.9 or higher |
| MT5 Terminal | Installed, logged in, AutoTrading enabled |
| RAM | 4GB minimum |
| Network | Stable connection to broker server |

### 12.2 Running the System

```bash
# Standard launch — from the parent directory of Quanter/
python -m Quanter

# With file logging enabled (edit main.py)
# setup_logging(log_to_file=True, log_dir="logs")
```

### 12.3 Running as a Background Process (Windows)

Create `run_bot.bat`:

```batch
@echo off
cd C:\path\to\project
python -m Quanter >> logs\bot.log 2>&1
pause
```

Use Windows Task Scheduler to run on startup. The `logs/` directory is excluded from git via `.gitignore`.

### 12.4 File Logging

In `main.py`, change:

```python
setup_logging(log_to_file=False)
```
to:
```python
setup_logging(log_to_file=True, log_dir="logs")
```

Logs are written to `logs/ict_smc_YYYYMMDD.log`.

---

## 13. Future Roadmap

### v1.1 — Risk & Execution
- [ ] Daily drawdown limit (configurable max % loss per day halts trading)
- [ ] TP2 / TP3 partial close management via position monitoring loop
- [ ] Trailing stop activation after TP1 is hit

### v1.2 — Signal Quality
- [ ] Full LTF micro-structure engine (replace simplified 3-bar check)
- [ ] Premium / discount zone filter as hard gate (not just context)
- [ ] Session overlap filter (avoid London-NY crossover chop)

### v1.3 — Infrastructure
- [ ] Economic calendar API integration (news spike filter)
- [ ] Telegram / Discord webhook for signal notifications
- [ ] Web dashboard for live signal monitoring
- [ ] True bar-by-bar historical backtesting with P&L simulation

### v2.0 — Multi-Instrument
- [ ] Parameterise symbol throughout all modules
- [ ] Configuration profiles per instrument (EURUSD, US30, NQ)
- [ ] Portfolio-level risk allocation across simultaneous setups

---

## 14. Glossary

| Term | Definition |
|---|---|
| **AH / AL** | Asian High / Asian Low — extremes of the Asian session range |
| **BOS** | Break of Structure — price closes beyond a prior external swing point |
| **Displacement** | A strong, impulsive directional move following a liquidity sweep |
| **External Structure** | The most significant swing high or low (as opposed to minor internal swings) |
| **FVG** | Fair Value Gap — a 3-candle price imbalance where a gap exists between candle 1 and candle 3 |
| **HTF** | Higher Timeframe — in this system, H4 |
| **ICT** | Inner Circle Trader — a trading methodology developed by Michael J. Huddleston |
| **LTF** | Lower Timeframe — in this system, M1 |
| **Liquidity Pool** | A cluster of resting stop-loss orders above swing highs or below swing lows |
| **Liquidity Sweep** | Price moves into a liquidity pool, triggers stops, then reverses |
| **Markup / Markdown** | Wyckoff-derived terms for bullish and bearish expansion phases |
| **OB** | Order Block — the last opposing candle before a displacement move |
| **Premium Zone** | Upper half of the Asian range — institutional selling area |
| **Discount Zone** | Lower half of the Asian range — institutional buying area |
| **SMC** | Smart Money Concepts — a retail interpretation of institutional order flow analysis |
| **TP1 / TP2 / TP3** | Take profit levels 1, 2, and 3 (internal, session, HTF liquidity) |
