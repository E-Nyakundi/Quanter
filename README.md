# XAUUSD ICT / SMC Liquidity-Based Trading System

A production-grade, fully modular algorithmic trading bot for **XAUUSD (Gold)** built on the **ICT / Smart Money Concepts (SMC)** framework. Runs on **MetaTrader 5** via the Python API.

---

## Strategy Summary

This system is a pure liquidity and market structure model. It does **not** use RSI, MACD, Bollinger Bands, or any conventional indicators. Every decision is derived from price structure, session ranges, and liquidity mechanics.

The logic chain that must fully complete before any trade is taken:

```
HTF Regime → Asian Range → Liquidity Sweep → Displacement → OB/FVG Retracement → LTF Confirmation → Entry
```

A single broken link in the chain = **NO TRADE**.

---

## Requirements

- Windows OS (MetaTrader5 Python package is Windows-only)
- MetaTrader 5 terminal installed and logged in
- Python 3.9+
- A broker with XAUUSD available

Install dependencies:

```bash
pip install -r requirements.txt
```

---

## Project Structure

```
Quanter/
├── __main__.py              # Enables: python -m Quanter
├── main.py                  # Entry point (modes: live, single cycle, backtest)
├── system.py                # ICTSMCSystem orchestrator
│
├── core/                    # Shared config, data models, logging
│   ├── config.py            # All tuneable parameters (edit here, nowhere else)
│   ├── models.py            # Dataclasses: SwingPoint, AsianRange, Sweep, Displacement, OrderBlock, TradeSignal
│   └── logging_setup.py     # Centralised logging (console + optional file)
│
├── engine/                  # Analytical modules (no MT5 order calls)
│   ├── market_structure.py  # Module 1 — HTF regime classification
│   ├── liquidity.py         # Module 2 — Asian range + liquidity pools
│   ├── sweep.py             # Module 3 — Liquidity sweep validation
│   ├── displacement.py      # Module 4 — Displacement + FVG detection
│   ├── entry.py             # Module 5 — Order Block + LTF confirmation
│   └── risk.py              # Module 6 — SL / TP / lot size
│
├── execution/               # MT5 interface (only layer that touches the broker)
│   ├── data_provider.py     # MT5DataProvider — connection + OHLCV fetching
│   └── executor.py          # TradeExecutor — order sending + position checks
│
└── utils/
    └── backtester.py        # Walk-forward replay backtesting
```

---

## Module Architecture

| # | Module | Class | Role |
|---|---|---|---|
| 1 | `engine/market_structure.py` | `MarketStructureEngine` | Classifies H4 regime: Markup, Markdown, Accumulation, Distribution, or Transition |
| 2 | `engine/liquidity.py` | `LiquidityDetector` | Identifies Asian session range (AH/AL), premium/discount zones, liquidity pools |
| 3 | `engine/sweep.py` | `SweepDetector` | Validates liquidity sweeps of AH or AL with rejection and non-grinding rules |
| 4 | `engine/displacement.py` | `DisplacementDetector` | Confirms impulsive BOS move, checks Fib 61.8% retracement, detects FVG |
| 5 | `engine/entry.py` | `EntryEngine` | Locates Order Block, validates price in OB/FVG zone, requires LTF confirmation |
| 6 | `engine/risk.py` | `RiskManager` | Calculates SL beyond displacement origin, liquidity-based TP1/2/3, lot size |
| 7 | `execution/executor.py` | `TradeExecutor` | Sends MT5 market orders, enforces one-trade-per-cycle rule |
| — | `execution/data_provider.py` | `MT5DataProvider` | Connects to terminal, fetches M1/M5/M15/H1/H4 OHLCV data |
| — | `system.py` | `ICTSMCSystem` | Orchestrator: runs the full analysis pipeline each cycle |
| — | `utils/backtester.py` | `Backtester` | Walk-forward replay over historical data |

---

## How to Run

### Command line (recommended)

```bash
# From the parent directory of Quanter/
python -m Quanter
```

### Live Mode — signal output only (no execution)

```python
from core.config import Config
from system import ICTSMCSystem

config = Config()
system = ICTSMCSystem(config, auto_execute=False)
system.run()
```

### Live Mode — with order execution

```python
config = Config()
system = ICTSMCSystem(config, auto_execute=True)
system.run()
```

### Single Cycle — manual trigger or testing

```python
config = Config()
system = ICTSMCSystem(config, auto_execute=False)
if system.data_provider.connect():
    signal = system.run_once()
    print(signal)
    system.data_provider.disconnect()
```

### Backtest Mode

```python
from datetime import datetime
from core.config import Config
from utils.backtester import Backtester

config = Config()
bt = Backtester(config)
results = bt.run_backtest(
    start_date=datetime(2024, 1, 1),
    end_date=datetime(2024, 6, 1)
)
```

All three run modes are also pre-wired as commented blocks in `main.py`.

---

## Signal Output

Each cycle produces a `TradeSignal` with the following fields:

| Field | Type | Description |
|---|---|---|
| `signal` | `str` | `BUY`, `SELL`, or `NO TRADE` |
| `reason` | `str` | Full explanation of the decision |
| `entry` | `float` | Entry price |
| `stop_loss` | `float` | Stop loss price |
| `tp1` | `float` | TP1 — nearest internal liquidity |
| `tp2` | `float` | TP2 — session liquidity |
| `tp3` | `float` | TP3 — HTF liquidity runner |
| `lot_size` | `float` | Calculated position size |

Example log output:

```
────────────────────────────────────────────────────────────
  ⚡ SIGNAL     : BUY
  📋 REASON     : HTF=MARKUP (bullish) | Asian AH=2345.120/AL=2331.880 |
                  Sweep=bullish @ 2331.880 | Displacement valid |
                  Entry confirmed from OB | LTF: LTF micro bullish BOS
  🎯 ENTRY      : 2334.210
  🛑 STOP LOSS  : 2330.645
  ✅ TP1        : 2339.550
  ✅ TP2        : 2348.870
  ✅ TP3        : 2361.200
  📦 LOT SIZE   : 0.12
────────────────────────────────────────────────────────────
```

---

## Configuration

All parameters live in `core/config.py`. Edit only that file — no magic numbers exist anywhere else in the codebase.

| Parameter | Default | Description |
|---|---|---|
| `SYMBOL` | `XAUUSD` | Trading instrument (broker-dependent — check exact name) |
| `RISK_PERCENT` | `0.75` | Risk per trade (0.5–1.0%) |
| `ASIAN_SESSION_START` | `0` | Asian session start hour (UTC) |
| `ASIAN_SESSION_END` | `7` | Asian session end hour (UTC) |
| `MIN_RANGE_POINTS` | `50` | Minimum Asian range size in points |
| `SWEEP_WICK_RATIO` | `0.4` | Minimum wick/range ratio for valid rejection |
| `DISPLACEMENT_BODY_RATIO` | `0.6` | Minimum body/range ratio for impulsive candle |
| `DEEP_RETRACE_RATIO` | `0.618` | Fib level above which displacement is invalidated |
| `OB_LOOKBACK` | `10` | Bars to search backwards for Order Block |
| `FVG_MIN_GAP` | `5.0` | Minimum FVG gap size in points |
| `TP1_RATIO` | `1.5` | TP1 R-multiple fallback if no liquidity pool found |
| `TP2_RATIO` | `3.0` | TP2 R-multiple fallback |
| `TP3_RATIO` | `5.0` | TP3 R-multiple fallback |
| `LOOP_INTERVAL` | `60` | Seconds between scan cycles |
| `MAGIC` | `202401` | MT5 magic number for order tracking |

---

## Trade Rules Enforced by Code

- **No trade without a confirmed sweep** — sweep detection gate is strict
- **No trade without valid displacement** — body ratio, external BOS, and Fib retracement all checked
- **Entry only on confirmation** — price must be inside OB or FVG *and* M1 must confirm
- **No averaging down** — one open position per magic number enforced
- **One trade per setup cycle** — `has_open_position()` checked before every order
- **HTF bias must align** — sweep direction must match H4 regime bias

---

## Invalid Trade Conditions (auto-rejected)

The system returns `NO TRADE` if any of the following are true:

- HTF regime is Transition, Accumulation, or Distribution (no clear bias)
- Asian range has fewer than 2 swing highs or 2 swing lows
- Asian range is compressed below the minimum points threshold
- No sweep occurs within the scan window
- Sweep direction conflicts with HTF bias
- Displacement shows no impulsive candles or no external BOS
- Displacement retracement exceeds 61.8% Fibonacci
- Price is not in OB or FVG zone
- LTF M1 shows no micro-BOS or rejection wick

---

## Timeframes Used

| Timeframe | Purpose |
|---|---|
| H4 | HTF regime classification |
| H1 | Mid-context reference (reserved for future use) |
| M15 | Asian session range definition + liquidity pools |
| M5 | Sweep detection, displacement detection, entry zone |
| M1 | LTF confirmation (micro-BOS, rejection wick) |

---

## Enabling File Logging

Pass `log_to_file=True` in `main.py`:

```python
setup_logging(log_to_file=True, log_dir="logs")
```

Logs are written to `logs/ict_smc_YYYYMMDD.log` and are excluded from git via `.gitignore`.

---

## Disclaimer

This software is provided for educational and research purposes. Algorithmic trading involves significant financial risk. Past performance does not guarantee future results. Always test thoroughly on a demo account before deploying live capital. The authors accept no responsibility for trading losses.
