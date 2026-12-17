# Quanter

Quanter is a Python-based algorithmic trading research and execution application for MetaTrader 5. It implements two independently routed price-action strategies, Swing and Scalp, plus a Funded operating mode derived from Scalp. The project also provides a Tkinter desktop dashboard, live MT5 scanning and order execution, telemetry in JSONL format, and walk-forward-style historical replay from MT5 or local CSV/Parquet files.

The primary instrument is XAUUSD (Gold), with built-in calibration for BTCUSD, EURUSD, USDJPY, and GBPUSD. This repository is a working prototype rather than a packaged or formally validated trading product.

> **Risk notice:** Trading involves substantial risk. The Swing, Scalp, and Funded implementations are research-oriented and can place real broker orders when explicitly enabled. They should be tested with a demo account and historical data before any live use.

## Executive overview

Quanter is organized around an MT5 data provider, a strategy orchestrator, analytical engines, an execution layer, and a desktop GUI.

- **Swing mode** requires a sequence of higher-timeframe regime, Asian-range, sweep, displacement, order-block/FVG, lower-timeframe confirmation, and risk gates.
- **Scalp mode** is a separate M15/M5/M1 trend-and-breakout implementation with BOS-pullback and consolidation-breakout paths.
- **Funded mode** uses the Scalp implementation but adds drawdown indicators and funded-oriented risk settings in the GUI.
- **Live mode** fetches MT5 OHLCV data, emits signals, optionally sends market orders, and starts a client-side trailing-stop monitor.
- **Backtest mode** performs point-in-time replay over M5 bars and can simulate spread, commission, latency, trailing stops, and session closes.
- **GUI mode** exposes symbols, modes, risk, session filtering, date ranges, live positions, telemetry, performance, and equity views.

## Motivation and intended use

The project is intended for traders or engineers who want to inspect, test, and operate systematic ICT/Smart Money Concepts and short-term price-action logic through one MT5-integrated application.

Primary use cases:

- Scan XAUUSD or a supported symbol for configured Swing or Scalp setups.
- Generate and log trade signals without sending orders.
- Place market orders and manage trailing stops in a connected MT5 terminal.
- Replay strategies over historical MT5 or local OHLCV data.
- Observe gate rejection reasons and session-level performance from a desktop dashboard.

The repository does not establish that these strategies are profitable, robust out-of-sample, or suitable for a particular regulatory environment.

## Implemented features

### Swing pipeline

The Swing pipeline is implemented in `engine/` and routed by `ICTSMCSystem`:

1. Applies the shared session gate.
2. Fetches M1, M5, M15, H1, and H4 data.
3. Classifies H4 structure as markup, markdown, accumulation, distribution, or transition.
4. Builds the latest available Asian session range from M15 data.
5. Searches M5 data for a wick rejection beyond the Asian high or low.
6. Requires HTF bias to agree with sweep direction.
7. Requires impulsive M5 displacement and external break of structure.
8. Searches for an opposing-candle order block and optional FVG.
9. Requires M1 micro-break-of-structure or rejection-wick confirmation.
10. Calculates structural stop, TP1/TP2/TP3 levels, and a fixed-fractional lot size.

Only markup and markdown regimes produce Swing directional bias.

### Scalp pipeline

`engine/scalp_engine.py` implements a separate M15/M5/M1 strategy:

- Path A: M15 micro-trend, M5 break of structure, M1 pullback or continuation, M1 reversal/micro-BOS, and volatility guard.
- Path B: M15 micro-trend, M1 tight consolidation, directional M1 breakout, candle-body filter, and volatility guard.
- BOS cooldown suppresses repeated signals around a recently used level.
- Closed-trade edge tracking controls whether the engine uses a conservative 0.50% risk or the configured risk rate.
- Signal lot sizing is hard-capped by `SCALP_MAX_LOTS`; the code currently sets this value to `10.0`.

`system.py` passes Scalp a different timeframe mapping: M15 trend, M5 BOS, and M1 entry data.

### Execution

`execution/executor.py`:

- Prevents duplicate orders by checking open positions with the configured MT5 magic number.
- Sends IOC market orders with symbol, volume, broker SL, broker TP ceiling, deviation, and comment.
- Places an initial broker SL at the configured trail-gap distance and expands it to satisfy the broker's stop level.
- Sends an instrument-aware hard TP ceiling.
- Runs a daemon thread that ratchets the stop in the favorable direction after activation.
- Never widens a trailing stop in the unfavorable direction.

The broker SL and TP replacing or extending the engine's structural targets is significant. The `TradeSignal.stop_loss` remains a structural reference and is not necessarily the SL sent to MT5.

### Backtesting

`utils/backtester.py` supports:

- MT5 history with `copy_rates_range` and `copy_rates_from` fallback.
- Local CSV or Parquet OHLCV files.
- Automatic detection of M1, M5, M15, H1, and H4 files by filename.
- H4 synthesis from H1 and H1 synthesis from M15 when needed.
- A 30-bar warm-up period and M5-step replay.
- Session-filter rejection before strategy execution.
- Broker-cost-aware trail simulation using values in `core/pepperstone.py`.

In the replay loop, MT5 or file data is sliced at the current timestamp so only prior bars are visible to the engine. The M1 MT5 backtest path fetches M1 on demand; file mode preloads M1.

### GUI

`gui/app.py` provides a 1420x840 desktop window with:

- Swing, Scalp, and Funded mode controls.
- Symbol selection for XAUUSD, BTCUSD, EURUSD, USDJPY, and GBPUSD.
- Live and historical MT5 backtest controls.
- Local data-directory selection for file backtests.
- Session-filter toggle.
- Risk, balance, leverage, target, and trailing-stop controls.
- Virtual signal feed and gate-kill labels.
- Position, performance, and equity components.
- Live MT5 account polling and closed-deal synchronization.

The GUI entry point is `gui.py`.

## Implementation status

| Area | Status |
|---|---|
| Swing analysis pipeline | Implemented |
| Scalp analysis pipeline | Implemented |
| Funded mode / drawdown UI | Implemented as Scalp plus drawdown gauges and drawdown checks in the GUI |
| Live MT5 signal scanning | Implemented |
| Live MT5 order placement | Implemented behind `auto_execute=True` |
| Trailing-stop monitor | Implemented |
| MT5 backtest | Implemented |
| CSV/Parquet file backtest | Implemented |
| JSONL cycle telemetry | Implemented |
| Tkinter desktop dashboard | Implemented |
| Automated tests | Not present |
| CI workflow | Not present |
| Python packaging metadata | Not present |
| Database / migration system | Not present; JSONL and in-memory state are used |
| Production deployment configuration | Not present |

## Technology stack

- Python 3.9+ as stated by the existing README.
- MetaTrader5 Python package.
- pandas and NumPy.
- Tkinter for the desktop GUI.
- MT5 terminal for live data and execution.
- JSON and JSONL for cycle, session, and telemetry output.
- CSV and Parquet for optional backtest inputs.

## Architecture

```mermaid
flowchart LR
    CLI["main.py / __main__.py"] --> System["ICTSMCSystem"]
    GUI["gui.py / QuanterApp"] --> System
    Backtest["Backtester"] --> Historical["HistoricalDataProvider"]
    Historical --> System
    MT5["MT5DataProvider"] --> System

    System --> Session["SessionFilter"]
    System --> Swing["Swing Engines"]
    System --> Scalp["ScalpEngine"]
    System --> Risk["RiskManager"]
    System --> Executor["TradeExecutor"]
    MT5 --> Terminal["MetaTrader 5"]
    Executor --> Terminal

    Swing --> Models["TradeSignal / Dataclasses"]
    Scalp --> Models
    Models --> Telemetry["JSONL CycleTelemetry"]
    Models --> SessionStore["In-memory SessionStore"]
    SessionStore --> GUI
```

### Swing data flow

```mermaid
flowchart TD
    A["Session gate"] --> B["Fetch M1/M5/M15/H1/H4"]
    B --> C["Classify H4 regime"]
    C --> D["Find Asian M15 range"]
    D --> E["Find M5 liquidity sweep"]
    E --> F["Sweep agrees with HTF bias"]
    F --> G["Validate M5 displacement/BOS"]
    G --> H["Find M5 order block / FVG"]
    H --> I["Validate M1 confirmation"]
    I --> J["Calculate SL, TPs, and lot"]
    J --> K["TradeSignal"]
    K --> L["Optional MT5 market order"]
```

The analytical modules communicate through dataclasses in `core/models.py`. They are not coupled directly to MT5 order calls; order sending is isolated in `execution/executor.py`.

## Repository structure

```text
Quanter/
├── main.py                 # CLI/live entry and commented run-mode examples
├── __main__.py             # python -m Quanter entry
├── gui.py                  # Tkinter GUI entry
├── system.py               # Strategy routing and cycle orchestration
├── core/
│   ├── config.py           # Modes, symbols, timeframes, risk, and thresholds
│   ├── models.py           # SwingPoint, AsianRange, Sweep, and signal dataclasses
│   ├── session_filter.py   # UTC trade-window and weekend gate
│   ├── session_store.py    # Thread-safe in-memory performance ledger
│   ├── telemetry.py        # Per-cycle gate audit and JSONL persistence
│   ├── logging_setup.py    # Console and daily file logging
│   └── pepperstone.py      # Backtest-only broker environment estimates
├── engine/
│   ├── market_structure.py # Swing H4 regime classification
│   ├── liquidity.py        # Asian range and liquidity-pool detection
│   ├── sweep.py            # M5 liquidity-sweep validation
│   ├── displacement.py     # M5 displacement, BOS, and FVG detection
│   ├── entry.py            # M5 zone and M1 confirmation validation
│   ├── risk.py             # Swing SL, TP, and lot sizing
│   └── scalp_engine.py     # Independent M15/M5/M1 Scalp pipeline
├── execution/
│   ├── data_provider.py    # MT5 connection and OHLCV retrieval
│   └── executor.py         # MT5 order and trailing-stop implementation
├── gui/
│   ├── app.py              # Main application and worker-thread orchestration
│   ├── components/         # Feed, chart, positions, and performance widgets
│   └── theme.py            # Theme and widget styling
├── utils/backtester.py      # MT5/file historical replay
├── data/cycle_log.jsonl     # Existing cycle telemetry data
├── gui/session_log.jsonl    # Existing GUI/session data
├── requirements.txt        # Runtime dependencies
└── PROJECT_DOCS.md         # Additional project documentation
```

## Modes and configuration

The active mode is `Config.MODE`:

- `swing` — original M5 entry pipeline with H4 HTF.
- `scalp` — M1 entry pipeline with M15 trend and M5 BOS logic.
- `funded` — Scalp data mapping and thresholds with funded-account risk and drawdown settings.

Timeframe mappings are:

| Mode | M1/LTF | M5/Entry | M15/Asian | H1/Mid | H4/HTF |
|---|---|---|---|---|---|
| Swing | M1 | M5 | M15 | H1 | H4 |
| Scalp | M1 | M1 | M5 | M5 | M15 |
| Funded | M1 | M1 | M5 | M5 | M15 |

Scalp and Funded use 200 M1 bars, 120 M5 bars, and 60 M15 bars in the live fetch configuration.

### Asian session

The Asian range is defined as 03:00–10:00 Nairobi time, which corresponds to 00:00–07:00 UTC. The independent session filter only permits new trading activity from 06:00–22:00 UTC and blocks the Friday 22:00 UTC to Sunday 22:00 UTC weekend window.

### Symbol calibration

The repository defines calibration for:

- XAUUSD
- BTCUSD
- EURUSD
- USDJPY
- GBPUSD

Values include point size, point multiplier, minimum Asian range, FVG gap, hard TP, trailing gap, activation threshold, and descriptions. Broker stop distances and volume limits are also read from live MT5 `symbol_info` objects where applicable.

## Installation

MetaTrader 5 and the Python package are supported on Windows; the GUI and MT5 package are not portable to Linux/macOS in the same way. The repository does not provide a virtual-environment setup script or a platform-specific installer.

From the parent directory of `Quanter`:

```powershell
py -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r Quanter\requirements.txt
```

Install and log in to MetaTrader 5, open or allow access to the terminal's trading account, and ensure the selected symbol is available in Market Watch.

## Running

CLI/live loop from the parent directory:

```powershell
python -m Quanter
```

This invokes `main.py` with live signal execution disabled. It connects to MT5 and scans every configured loop interval.

To enable real orders, set `auto_execute=True` in `main.py`:

```python
system = ICTSMCSystem(config, auto_execute=True)
```

Run a single Python file mode:

```powershell
python main.py
python gui.py
```

Launch the desktop GUI from the repository directory:

```powershell
python gui.py
```

Backtesting can be started through the GUI or from Python:

```python
from datetime import datetime
from core.config import Config
from utils.backtester import Backtester

bt = Backtester(
    Config(),
    sim_balance=10_000.0,
    leverage=100,
)

results = bt.run_backtest(
    start_date=datetime(2026, 3, 1),
    end_date=datetime(2026, 6, 1),
)
```

For file mode:

```python
bt = Backtester(
    Config(),
    sim_balance=10_000.0,
    leverage=100,
    data_dir=r"C:\path\to\ohlcv",
)
```

The file loader requires M1 and M5 data for file backtests. H1 and H4 are optional, with synthesis fallbacks.

## Environment variables and secrets

No environment-variable-based configuration is currently required or implemented. `core/pepperstone.py` contains broker assumptions in source code, not credentials.

MT5 credentials are not read from this repository or stored in application configuration. Login is expected to happen in the local MT5 terminal.

The repository ignores `.env`, `secrets.py`, and `config_local.py`, but there is no corresponding loader in the documented application code.

## Logging and telemetry

Default CLI logging writes console output and a Nairobi-time daily file:

```text
logs/quanter_YYYYMMDD.log
```

Each strategy cycle writes a JSON object to:

```text
data/cycle_log.jsonl
```

The telemetry record includes timestamp, symbol, mode, final signal, first killing gate, gate observations, signal levels, lot size, and optional trail outcome fields.

Swing gate IDs include:

- `G1·SESSION`
- `G2·HTF`
- `G3·ASIAN`
- `G4·SWEEP`
- `G5·SWEEP_BIAS`
- `G6·DISP`
- `G7·OB`
- `G8·ENTRY`
- `G9·RISK`
- `DATA_FAIL`

Scalp uses separate trend, BOS, pullback, consolidation, breakout, and volatility gate labels.

## Database and data flow

There is no SQL or external database. Persistent application artifacts are flat files:

- `data/cycle_log.jsonl` for cycle-level telemetry.
- `gui/session_log.jsonl` for GUI/session logging.
- `logs/quanter_YYYYMMDD.log` for human-readable logs.

`SessionStore` keeps the live session ledger in memory and is reset with the GUI session. It tracks closed trades, gate kills, daily P&L, equity, and drawdown.

## APIs and integrations

### MetaTrader 5

The application directly uses the MT5 Python API for:

- Terminal initialization and shutdown.
- Account information.
- Symbol information and tick data.
- Historical and live OHLCV retrieval.
- Position queries and history queries.
- Market order submission.
- Position stop-loss modification.

The package does not implement an HTTP API or webhook interface.

### Broker assumptions

`core/pepperstone.py` provides backtest-only estimates for spread, round-turn commission, latency, swap, leverage, lot increments, contract size, and pip value. It is broker-specific and does not validate live broker terms. Live execution reads active MT5 symbol and account information instead.

## Security and reliability considerations

- Real order execution requires `auto_execute=True` or the GUI execution toggle.
- Duplicate positions are prevented only by the configured magic number and the selected symbol.
- There is no authentication layer for the desktop GUI because it is a local application.
- MT5 credentials are not read or committed by the project.
- Session filtering is applied in live and backtest paths.
- Telemetry and logs may contain prices, balances, trade details, and account-derived values; they should be kept private.
- The trailing-stop thread is daemonized and may stop with the process.
- Order and data failures are logged, but some calls do not return enough validation detail to guarantee broker-state reconciliation.
- The application does not appear to implement position reconciliation against partial fills, slippage, rejections, or broker restarts.

## Testing and validation

No automated test suite is included. There are no test directories, test dependencies, or CI workflows in the repository.

The strongest available validation is:

1. Run MT5 data connection checks with a demo terminal.
2. Use signal-only mode to observe Swing and Scalp cycle telemetry.
3. Backtest over local or MT5 history.
4. Simulate live execution on a demo account.
5. Compare GUI/telemetry counts against MT5 history.

No sample-data bundle is included for a deterministic, repeatable test run.

## Deployment and infrastructure

There is no Docker, systemd, Windows service, installer, release workflow, cloud deployment, or infrastructure-as-code configuration.

The closest supported deployment model is a local Windows PC or server running an installed MetaTrader 5 terminal and Python GUI/CLI process.

## Known limitations and trade-offs

- **No formal backtest result or reported edge:** There are no benchmark results, test curves, or validated performance metrics in the repository.
- **Heuristic strategy rules:** Swing and Scalp classification, pivot detection, and FVG thresholds are fixed code thresholds rather than learned or empirically selected models.
- **Backtest limitations:** MT5 and file replay do not represent every broker detail, partial fill, order queue, gap, or stop-level interaction.
- **Live P&L estimation:** GUI live accounting is partly based on actual MT5 history while some signal P&L simulation may use an assumed win rate.
- **Scalp edge tracker:** Edge statistics are held in memory and are not persisted across restarts.
- **Funded drawdown:** The GUI shows funded drawdown gauges and uses funded thresholds, but the repository does not define a complete funded-account compliance model.
- **Structural SL discrepancy:** Swing structural SL is logged in the signal but `TradeExecutor` sends a broker SL based on trailing-gap and stop-level rules.
- **Lot sizing inconsistency:** Scalp comments in configuration and the executor describe a 0.01 lot cap, while `SCALP_MAX_LOTS` is implemented as `10.0` and `calculate_lot_size` currently uses that value.
- **Potential funded-account bug:** Funded mode is a separate mode in configuration and GUI, but it is largely routed through Scalp; actual drawdown enforcement should be reviewed rather than assumed.
- **Swing displaced bar indexing:** The displacement engine scans bars around a sweep index recovered from a reset slice, so validation with live and backtest bar alignment is important.
- **Flat or stale position handling:** Reconciliation with partial closes and external position changes is limited.
- **No news or economic-calendar filter:** The session gate does not exclude news events.
- **No secrets or credentials in repository:** Live MT5 setup is dependent on manual terminal login.

## Possible future development

The repository does not contain a formal roadmap. The following are capability gaps, not confirmed plans:

- Automated unit and integration tests.
- Reproducible fixtures and sample historical datasets.
- Persisted Scalp edge-tracker state.
- A full backtest engine with execution queues and position lifecycle state.
- Live broker reconciliation for partial fills and externally closed positions.
- News/calendar risk controls.
- Environment-based broker and account configuration.
- Packaging and a Windows installer.
- CI for static checks and strategy validation.
- Explicit funded-account compliance and risk-mode enforcement.
- Formal walk-forward, Monte Carlo, or out-of-sample evaluation.

## Author and contribution

No explicit author, license, or contribution guide is included in the repository. The Git history identifies this project as a GitHub repository owned by `E-Nyakundi/Quanter`, but it does not provide maintainer contact or licensing terms.

Contributions cannot be governed by a documented workflow until the author adds a license, contributor guidance, and test/formatting conventions. Do not assume reuse or redistribution rights are granted.

## Outstanding questions for the author

1. Is the actual intended Scalp lot cap `0.01` or `10.0`? The comments and `SCALP_MAX_LOTS` disagree.
2. Should live orders use the structural Swing SL, or is the broker trailing-gap SL the intended risk model?
3. Is funded mode expected to enforce daily/all-time drawdown automatically, or is it primarily a dashboard mode?
4. Which broker and account type should be assumed for live validation and backtesting?
5. What out-of-sample data range and success metrics are considered acceptable for claiming the strategies are validated?
6. Should the GUI's live P&L simulation use actual trade outcomes only, rather than assumed win-rate P&L?
7. Is edge-tracker state expected to persist across application restarts?
8. What license applies to the repository and derivative use?
