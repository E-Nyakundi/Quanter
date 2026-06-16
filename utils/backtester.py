"""
utils/backtester.py
===================
Backtester

True walk-forward replay backtesting over historical data.

Data sources
------------
MT5 mode (default):
    Fetches full history for every required timeframe from MetaTrader 5.
    - M5/M15/H1/H4: copy_rates_range with copy_rates_from fallback.
    - M1: fetched on-demand per step (6-month M1 range is too large for bulk).

File mode (CSV / Parquet):
    Pass a directory path via Backtester(config, data_dir="path/to/csvs").
    The loader expects one file per timeframe, auto-detected by name pattern:
        *M1*  or  *1m*  → M1
        *M5*  or  *5m*  → M5
        *M15* or  *15m* → M15
        *H1*  or  *1h*  → H1 (optional)
        *H4*  or  *4h*  → H4 (optional — synthesised from H1 if absent)
    Files may be .csv or .parquet.  Required columns (case-insensitive):
        time (or date/datetime/timestamp), open, high, low, close
    The time column is parsed automatically; any timezone info is stripped and
    the values are treated as UTC (display in NBI = UTC+3).

Strategy
--------
1. At each simulation step, slice each pre-fetched DataFrame so it only
   contains bars visible at that moment — no future leakage.
2. Step every BACKTEST_STEP_BARS M5 bars (default 5 = 25 min) to keep
   runtime reasonable without skipping meaningful market moves.
"""

import logging
import os
import re
from datetime import datetime, timedelta
from pathlib  import Path
from typing   import Dict, List, Optional, Tuple, ClassVar

import pandas as pd

from core.config         import Config
from core.session_filter import SessionFilter, SESSION_LONDON_NY
from core.pepperstone    import (
    get_env, spread_in_price, commission_per_lot, latency_seconds,
    build_fake_symbol_info,
)
from core.telemetry      import flush_telemetry
from system              import ICTSMCSystem

BACKTEST_STEP_BARS = 5   # M5 bars between simulation steps

# ─────────────────────────────────────────────────────────────────────────────
#  FILE LOADER
# ─────────────────────────────────────────────────────────────────────────────

_TF_PATTERNS: List[Tuple[str, List[str]]] = [
    ("M1",  [r"M1\b", r"1m\b",  r"_1min",  r"1minute"]),
    ("M5",  [r"M5\b", r"5m\b",  r"_5min",  r"5minute"]),
    ("M15", [r"M15\b",r"15m\b", r"_15min", r"15minute"]),
    ("H1",  [r"H1\b", r"1h\b",  r"_1hour", r"1hour"]),
    ("H4",  [r"H4\b", r"4h\b",  r"_4hour", r"4hour"]),
]

def _detect_tf(filename: str) -> Optional[str]:
    """Return the timeframe label for a filename, or None if unrecognised."""
    name = Path(filename).stem.upper()
    for label, patterns in _TF_PATTERNS:
        for pat in patterns:
            if re.search(pat.upper(), name):
                return label
    return None


def _normalise_df(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """
    Lowercase column names, find the time column, parse it to datetime,
    strip tz, ensure ohlc columns present, return a clean DataFrame.
    """
    df.columns = [c.lower().strip() for c in df.columns]

    # Locate time column
    time_col = None
    for candidate in ("time", "date", "datetime", "timestamp", "open_time"):
        if candidate in df.columns:
            time_col = candidate
            break
    if time_col is None:
        return None

    df = df.rename(columns={time_col: "time"}).copy()
    df["time"] = pd.to_datetime(df["time"], utc=False, errors="coerce")
    # Strip tz if present (treat everything as UTC / wall-clock)
    if hasattr(df["time"].dtype, "tz") and df["time"].dtype.tz is not None:
        df["time"] = df["time"].dt.tz_localize(None)
    df = df.dropna(subset=["time"])

    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            return None
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.sort_values("time").reset_index(drop=True)
    return df[["time", "open", "high", "low", "close"]]


def load_data_dir(data_dir: str) -> Dict[str, pd.DataFrame]:
    """
    Scan *data_dir* for CSV / Parquet files and map them to timeframe labels.
    Returns a dict keyed by TF label ("M1", "M5", ...) with cleaned DataFrames.
    Raises FileNotFoundError if the directory is missing.
    Warns (does not raise) for unrecognised files.
    """
    log = logging.getLogger(__name__)
    p   = Path(data_dir)
    if not p.is_dir():
        raise FileNotFoundError(f"Data directory not found: {data_dir}")

    result: Dict[str, pd.DataFrame] = {}
    for fp in sorted(p.iterdir()):
        if fp.suffix.lower() not in (".csv", ".parquet", ".txt"):
            continue
        tf = _detect_tf(fp.name)
        if tf is None:
            log.warning(f"  Skipped (unrecognised TF): {fp.name}")
            continue
        try:
            if fp.suffix.lower() == ".parquet":
                df = pd.read_parquet(fp)
            else:
                df = pd.read_csv(fp)
            df = _normalise_df(df)
            if df is None or df.empty:
                log.warning(f"  Skipped (bad columns or empty): {fp.name}")
                continue
            result[tf] = df
            log.info(f"  Loaded {tf}: {len(df):,} bars from {fp.name}")
        except Exception as exc:
            log.warning(f"  Failed to load {fp.name}: {exc}")

    return result


def _synthesise_h4(df_h1: pd.DataFrame) -> pd.DataFrame:
    """Resample H1 data into H4 OHLC bars (fallback when H4 file is absent)."""
    df = df_h1.set_index("time").copy()
    h4 = df[["open", "high", "low", "close"]].resample("4h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna().reset_index()
    return h4


# ─────────────────────────────────────────────────────────────────────────────
#  DATA PROVIDERS
# ─────────────────────────────────────────────────────────────────────────────

class _HistoricalDataProvider:
    """
    Drop-in replacement for MT5DataProvider used during backtesting.
    Holds pre-fetched DataFrames and returns point-in-time slices
    when get_all_timeframes() is called.
    M1 data is either pre-loaded (file mode) or fetched live from MT5 per step.
    """

    def __init__(self, config: Config, full_data: Dict[str, pd.DataFrame],
                 file_mode: bool = False, balance: float = 10_000.0):
        self.config    = config
        self.log       = logging.getLogger(__name__)
        self._full     = full_data
        self._as_of:   Optional[pd.Timestamp] = None
        self._file_mode = file_mode
        # Mutable — the backtest loop updates this after every closed trade
        # so lot sizing compounds with the simulated account balance instead
        # of being pinned to whatever value was passed in at construction.
        self.balance   = balance

    def connect(self)    -> bool: return True
    def disconnect(self) -> None: pass

    def get_account_balance(self) -> float:
        return self.balance

    def get_symbol_info(self):
        if self._file_mode:
            # No live MT5 connection in file/local-store backtests — synthesize
            # a realistic symbol_info from the Pepperstone broker profile.
            # Previously this returned None, which made calculate_lot_size()
            # and _calc_scalp_lots() silently fall back to a fixed 0.01 lots
            # on every single trade — see build_fake_symbol_info() docstring.
            return build_fake_symbol_info(self.config.SYMBOL, self.config)
        import MetaTrader5 as mt5
        return mt5.symbol_info(self.config.SYMBOL)

    def get_all_timeframes(self) -> Dict[str, Optional[pd.DataFrame]]:
        if self._as_of is None:
            raise RuntimeError("_as_of must be set before calling get_all_timeframes()")

        caps = {
            "M5":  self.config.BARS_ENTRY,
            "M15": self.config.BARS_ASIAN,
            "H1":  self.config.BARS_MID,
            "H4":  self.config.BARS_HTF,
        }

        result: Dict[str, Optional[pd.DataFrame]] = {}

        for tf, cap in caps.items():
            df = self._full.get(tf)
            if df is None or df.empty:
                result[tf] = None
                continue
            visible = df[df["time"] <= self._as_of].tail(cap).copy()
            result[tf] = visible if len(visible) >= 10 else None

        # M1 handling
        if self._file_mode:
            df_m1 = self._full.get("M1")
            if df_m1 is not None and not df_m1.empty:
                visible_m1 = df_m1[df_m1["time"] <= self._as_of].tail(self.config.BARS_LTF).copy()
                result["M1"] = visible_m1 if len(visible_m1) >= 10 else None
            else:
                result["M1"] = None
        else:
            import MetaTrader5 as mt5
            m1_rates = mt5.copy_rates_from(
                self.config.SYMBOL,
                mt5.TIMEFRAME_M1,
                self._as_of.to_pydatetime(),
                self.config.BARS_LTF,
            )
            if m1_rates is not None and len(m1_rates) >= 10:
                df_m1         = pd.DataFrame(m1_rates)
                df_m1["time"] = pd.to_datetime(df_m1["time"], unit="s")
                result["M1"]  = df_m1
            else:
                self.log.warning(f"M1 fetch returned no data for as_of={self._as_of}")
                result["M1"] = None

        return result


# ─────────────────────────────────────────────────────────────────────────────
#  BACKTESTER
# ─────────────────────────────────────────────────────────────────────────────

class Backtester:
    # Class-level in-memory cache (MT5 path only).
    # The local-store path reads directly from on-disk Parquet — no memory cache needed.
    # Key: (symbol, mode, start_date_iso, end_date_iso)
    # Value: dict of DataFrames keyed by TF label
    _data_cache: Dict[Tuple, Dict[str, "pd.DataFrame"]] = {}

    def __init__(self, config: Config, sim_balance: float = 10_000.0,
                 leverage: int = 100, data_dir: Optional[str] = None,
                 use_local_store: bool = False):
        self.config          = config
        self.sim_balance     = sim_balance
        self.leverage        = leverage
        self.data_dir        = data_dir         # CSV/file mode
        self.use_local_store = use_local_store  # persistent Parquet store mode
        self.log             = logging.getLogger(__name__)

    @classmethod
    def clear_cache(cls) -> None:
        """Discard in-memory MT5 cache. Does NOT touch the local Parquet store."""
        cls._data_cache.clear()

    def _cache_key(self, fetch_start: datetime, fetch_end: datetime) -> Tuple:
        return (
            self.config.SYMBOL,
            self.config.MODE,
            fetch_start.date().isoformat(),
            fetch_end.date().isoformat(),
        )

    def run_backtest(self, start_date: datetime, end_date: datetime) -> List[Dict]:
        if self.use_local_store:
            return self._run_local_backtest(start_date, end_date)
        if self.data_dir:
            return self._run_file_backtest(start_date, end_date)
        return self._run_mt5_backtest(start_date, end_date)

    # ── Local-store backtest (persistent Parquet) ─────────────────────────────

    def _run_local_backtest(self, start_date: datetime, end_date: datetime) -> List[Dict]:
        from execution.data_store import get_store
        store  = get_store()
        symbol = self.config.SYMBOL

        self.log.info(
            f"Local-store backtest | {start_date.date()} → {end_date.date()} | "
            f"symbol={symbol}"
        )

        if not store.has_data(symbol):
            self.log.error(
                f"No local data found for {symbol}. "
                "Use 'Sync Local Store' in the GUI to download data first."
            )
            return []

        # Load all timeframes from the store (M1 sliced, rest resampled)
        all_data = store.load_range(symbol, start_date, end_date, warmup_days=30)

        # Validate required timeframes
        missing = [tf for tf in ("M1", "M5") if all_data.get(tf) is None]
        if missing:
            self.log.error(
                f"Required timeframes missing from local store: {missing}. "
                f"The stored data may not cover {start_date.date()} – {end_date.date()}."
            )
            return []

        # Synthesise missing higher TFs from M1 (fallback, usually not needed)
        if all_data.get("H4") is None and all_data.get("H1") is not None:
            self.log.info("  H4 missing — synthesising from H1")
            all_data["H4"] = _synthesise_h4(all_data["H1"])

        system        = ICTSMCSystem(self.config, auto_execute=False)
        hist_provider = _HistoricalDataProvider(
            self.config, all_data, file_mode=True, balance=self.sim_balance)
        system.data_provider = hist_provider

        m5       = all_data["M5"]
        sim_bars = m5[
            (m5["time"] >= pd.Timestamp(start_date)) &
            (m5["time"] <= pd.Timestamp(end_date))
        ].reset_index(drop=True)

        if sim_bars.empty:
            self.log.error(
                f"No M5 bars in simulation window {start_date.date()} – {end_date.date()}. "
                "Try syncing the local store to get more recent data."
            )
            return []

        self.log.info(
            f"M5 bars in sim window: {len(sim_bars)} | "
            f"step every {BACKTEST_STEP_BARS} bars"
        )
        return self._run_loop(system, hist_provider, sim_bars)

    # ── File-based backtest ───────────────────────────────────────────────────

    def _run_file_backtest(self, start_date: datetime, end_date: datetime) -> List[Dict]:
        self.log.info(
            f"File backtest | {start_date.date()} → {end_date.date()} | "
            f"data_dir={self.data_dir}"
        )

        all_data = load_data_dir(self.data_dir)

        # Synthesise H4 from H1 if missing
        if "H4" not in all_data and "H1" in all_data:
            self.log.info("  H4 not found — synthesising from H1")
            all_data["H4"] = _synthesise_h4(all_data["H1"])

        # Synthesise H1 from M15 if missing (very rough)
        if "H1" not in all_data and "M15" in all_data:
            self.log.info("  H1 not found — synthesising from M15")
            df_m15 = all_data["M15"].set_index("time")
            h1 = df_m15[["open","high","low","close"]].resample("1h", label="left", closed="left").agg(
                {"open":"first","high":"max","low":"min","close":"last"}
            ).dropna().reset_index()
            all_data["H1"] = h1

        required = {"M1", "M5"}
        missing = required - set(all_data.keys())
        if missing:
            self.log.error(
                f"Required timeframes missing from data directory: {missing}. "
                "Ensure you have M1 and M5 CSV files."
            )
            return []

        # Filter to date range (with warmup)
        warmup = timedelta(days=30)
        for tf in list(all_data.keys()):
            df = all_data[tf]
            df = df[
                (df["time"] >= pd.Timestamp(start_date - warmup)) &
                (df["time"] <= pd.Timestamp(end_date))
            ].reset_index(drop=True)
            if df.empty:
                self.log.warning(f"  {tf}: no bars in requested date range — skipping.")
                all_data.pop(tf)
            else:
                all_data[tf] = df

        system        = ICTSMCSystem(self.config, auto_execute=False)
        hist_provider = _HistoricalDataProvider(
            self.config, all_data, file_mode=True, balance=self.sim_balance)
        system.data_provider = hist_provider

        m5       = all_data.get("M5", pd.DataFrame())
        sim_bars = m5[
            (m5["time"] >= pd.Timestamp(start_date)) &
            (m5["time"] <= pd.Timestamp(end_date))
        ].reset_index(drop=True)

        if sim_bars.empty:
            self.log.error("No M5 bars in simulation window.")
            return []

        self.log.info(
            f"M5 bars in sim window: {len(sim_bars)} | "
            f"step every {BACKTEST_STEP_BARS} bars"
        )

        return self._run_loop(system, hist_provider, sim_bars)

    # ── MT5-based backtest ────────────────────────────────────────────────────

    def _run_mt5_backtest(self, start_date: datetime, end_date: datetime) -> List[Dict]:
        import MetaTrader5 as mt5
        if not mt5.initialize():
            self.log.error(f"MT5 initialize() failed: {mt5.last_error()}")
            return []

        self.log.info(
            f"MT5 backtest | {start_date.date()} → {end_date.date()} | "
            f"symbol={self.config.SYMBOL}"
        )

        warmup_days = 30
        fetch_start = start_date - timedelta(days=warmup_days)
        window_days = (end_date - fetch_start).days + 1

        cache_key = self._cache_key(fetch_start, end_date)
        if cache_key in Backtester._data_cache:
            self.log.info("📦 Using cached MT5 data (skipping re-fetch).")
            full_data = Backtester._data_cache[cache_key]
        else:
            full_data = self._fetch_all_timeframes(fetch_start, end_date, window_days)
            if full_data is None:
                mt5.shutdown()
                return []
            Backtester._data_cache[cache_key] = full_data
            self.log.info(
                f"📥 MT5 data cached under key "
                f"{self.config.SYMBOL}/{self.config.MODE} "
                f"{fetch_start.date()}→{end_date.date()}"
            )

        system               = ICTSMCSystem(self.config, auto_execute=False)
        hist_provider        = _HistoricalDataProvider(
            self.config, full_data, file_mode=False, balance=self.sim_balance)
        system.data_provider = hist_provider

        m5       = full_data["M5"]
        sim_bars = m5[
            (m5["time"] >= pd.Timestamp(start_date)) &
            (m5["time"] <= pd.Timestamp(end_date))
        ].reset_index(drop=True)

        self.log.info(
            f"M5 bars in simulation window: {len(sim_bars)} | "
            f"step every {BACKTEST_STEP_BARS} bars"
        )

        results = self._run_loop(system, hist_provider, sim_bars)
        mt5.shutdown()
        return results

    # ── Shared simulation loop ────────────────────────────────────────────────

    def _run_loop(self, system, hist_provider, sim_bars: pd.DataFrame) -> List[Dict]:
        """
        Walk-forward simulation loop.

        One-trade-at-a-time discipline:
          Once a BUY or SELL signal fires, every subsequent signal is skipped
          until that trade resolves (trail exit, SL hit, or hard TP hit in
          _simulate_trail).  Only then does the backtester re-enter on the
          next qualifying signal.  This matches live system behaviour exactly.

        Balance compounding:
          hist_provider.balance is the single source of truth for both lot
          sizing (read by system.run_cycle() -> data_provider.get_account_
          balance()) and realized P&L.  After each trade resolves we compute
          its USD P&L directly from the lot size that was ACTUALLY used
          (itself sized off the running balance) and feed the updated
          balance back into hist_provider before the next cycle — this is
          what makes lot size and account balance compound together instead
          of every trade being sized off a frozen starting balance.
        """
        results: List[Dict] = []
        session_mode = getattr(system.config, "SESSION_MODE", SESSION_LONDON_NY)
        sf = SessionFilter(mode=session_mode)
        in_trade: bool = False        # True while a simulated trade is open

        running_balance = hist_provider.balance
        pip_value        = get_env(self.config.SYMBOL)["PIP_VALUE_USD"]
        mode             = system.config.MODE

        for i in range(0, len(sim_bars), BACKTEST_STEP_BARS):
            bar_time              = sim_bars["time"].iloc[i]
            hist_provider._as_of  = bar_time
            # Feed the compounding balance forward BEFORE this cycle runs so
            # the signal's lot size reflects the result of every prior trade.
            hist_provider.balance = running_balance

            # Convert to timezone-aware datetime for session filter
            bar_dt = bar_time.to_pydatetime()
            if bar_dt.tzinfo is None:
                from datetime import timezone
                bar_dt = bar_dt.replace(tzinfo=timezone.utc)

            # ── Session gate — apply configured session mode ──────────────
            if not sf.is_tradeable(bar_dt):
                results.append({
                    "time":          bar_time,
                    "signal":        "NO TRADE",
                    "reason":        sf.reason(bar_dt),
                    "entry":         None, "stop_loss": None,
                    "tp1":           None, "tp2":       None, "tp3": None,
                    "lot_size":      None, "trail_exit": None, "trail_pnl_pts": None,
                    "kill_gate":     "G1·SESSION",
                    "executed":      False,
                    "pnl":           None,
                    "balance_after": round(running_balance, 2),
                })
                continue

            try:
                signal, telem = system.run_cycle(cycle_time=bar_dt)
                result_row = {
                    "time":          bar_time,
                    "signal":        signal.signal,
                    "reason":        signal.reason,
                    "entry":         signal.entry,
                    "stop_loss":     signal.stop_loss,
                    "tp1":           signal.tp1,
                    "tp2":           signal.tp2,
                    "tp3":           signal.tp3,
                    "lot_size":      signal.lot_size,
                    "trail_exit":    None,
                    "trail_pnl_pts": None,
                    "kill_gate":     telem.kill_label,
                    "pnl":           None,
                    "balance_after": round(running_balance, 2),
                }

                if signal.signal in ("BUY", "SELL") and signal.entry and signal.stop_loss:
                    if in_trade:
                        # Previous trade still open — skip this signal
                        result_row["signal"]   = "NO TRADE"
                        result_row["reason"]   = "IN_TRADE (one-at-a-time)"
                        result_row["kill_gate"] = "G·IN_TRADE"
                        result_row["executed"] = False
                    else:
                        # ── Mirror executor.py's broker-SL lot rescale ──────
                        # The engine sizes signal.lot_size against the tight
                        # STRUCTURAL stop (signal.stop_loss). The live
                        # executor places the broker-side protective stop at
                        # the WIDER of TRAIL_GAP_PTS or the broker minimum,
                        # then scales lots down so dollar risk stays constant
                        # against that wider stop (see executor.py "TASK 2
                        # FIX"). Without doing the same here, the backtest
                        # would simulate roughly double the live position
                        # size whenever trail_gap > structural SL distance —
                        # which is the common case for the scalp engine
                        # (15pt structural cap vs 30pt default trail gap).
                        signal.lot_size = self._resolve_broker_lot_size(signal)

                        # Enter the trade and simulate its exit
                        in_trade = True
                        trail_exit, trail_pts = self._simulate_trail(sim_bars, i, signal)
                        result_row["lot_size"]      = signal.lot_size
                        result_row["trail_exit"]    = trail_exit
                        result_row["trail_pnl_pts"] = trail_pts
                        result_row["executed"]      = True   # simulated execution
                        telem.attach_outcome(trail_exit, trail_pts)
                        # Trade has resolved → allow next signal
                        in_trade = False

                        # ── Realized $ P&L from the ACTUAL lot size used for
                        # this trade (sized off running_balance above, then
                        # broker-SL-rescaled above), not a re-derived
                        # approximation.  trail_pts is already net of
                        # commission (see _net_pts_after_commission inside
                        # _simulate_trail), so this is the true net result.
                        if trail_pts is not None and signal.lot_size:
                            pnl_usd = round(trail_pts * pip_value * signal.lot_size, 2)
                            running_balance += pnl_usd
                            result_row["pnl"]           = pnl_usd
                            result_row["balance_after"] = round(running_balance, 2)

                            # Feed the live edge tracker exactly like the
                            # executor does in live trading, so
                            # _effective_risk_pct() can ramp from
                            # BASE_RISK_PCT to the configured RISK_PERCENT as
                            # the backtest itself proves out an edge — instead
                            # of staying pinned at the conservative base rate
                            # for the entire backtest (it was never fed any
                            # trade results before this fix).
                            try:
                                won = pnl_usd > 0
                                if mode == "funded" and hasattr(system, "funded_engine"):
                                    system.funded_engine.record_trade_result(won)
                                elif mode == "scalp" and hasattr(system, "scalp_engine"):
                                    system.scalp_engine.record_trade_result(won)
                            except Exception:
                                pass
                        # else: trade entered but ran off the end of the
                        # dataset before resolving — leave pnl=None, don't
                        # touch running_balance or the edge tracker.
                else:
                    result_row["executed"] = False

                results.append(result_row)
            except Exception as exc:
                self.log.warning(f"Cycle error at {bar_time}: {exc}")

        # Final balance settles back onto the provider so callers inspecting
        # hist_provider.balance after run_backtest() see the ending balance.
        hist_provider.balance = running_balance

        trades = sum(1 for r in results if r["signal"] not in ("NO TRADE",))
        self.log.info(
            f"Backtest complete | {len(results)} cycles | "
            f"{trades} trade signals."
        )
        return results

    # ── MT5 fetch helpers ─────────────────────────────────────────────────────

    def _fetch_all_timeframes(self, fetch_start, fetch_end, window_days):
        import MetaTrader5 as mt5
        expected = {
            "M5":  window_days * 24 * 12,
            "M15": window_days * 24 * 4,
            "H1":  window_days * 24,
            "H4":  window_days * 6,
        }
        tf_map = {
            "M5":  mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "H1":  mt5.TIMEFRAME_H1,
            "H4":  mt5.TIMEFRAME_H4,
        }
        full_data: Dict[str, pd.DataFrame] = {}
        for label, tf in tf_map.items():
            df = self._fetch_tf(label, tf, fetch_start, fetch_end, expected[label])
            if df is None:
                return None
            full_data[label] = df
            self.log.info(f"  {label}: {len(df)} bars fetched.")
        full_data["M1"] = pd.DataFrame()
        return full_data

    def _prime_history(self, tf: int, fetch_start: datetime) -> None:
        import MetaTrader5 as mt5
        import time
        MAX_RETRIES = 5
        for attempt in range(1, MAX_RETRIES + 1):
            rates = mt5.copy_rates_from(self.config.SYMBOL, tf, fetch_start, 1)
            if rates is not None and len(rates) > 0:
                return
            wait = attempt * 2
            self.log.info(
                f"    Waiting for terminal history sync "
                f"(attempt {attempt}/{MAX_RETRIES}, sleeping {wait}s)…"
            )
            time.sleep(wait)

    def _fetch_tf(self, label, tf, fetch_start, fetch_end, expected):
        import MetaTrader5 as mt5
        min_expected = max(10, expected // 5)
        self._prime_history(tf, fetch_start)
        rates = mt5.copy_rates_range(self.config.SYMBOL, tf, fetch_start, fetch_end)
        if rates is not None and len(rates) >= min_expected:
            df         = pd.DataFrame(rates)
            df["time"] = pd.to_datetime(df["time"], unit="s")
            return df
        got = len(rates) if rates is not None else 0
        self.log.warning(
            f"  {label}: copy_rates_range returned {got} bars "
            f"(need ≥{min_expected}) — trying copy_rates_from fallback."
        )
        rates = mt5.copy_rates_from(self.config.SYMBOL, tf, fetch_end, expected)
        if rates is None or len(rates) == 0:
            self.log.error(
                f"  {label}: copy_rates_from also failed: {mt5.last_error()}\n"
                f"  ➜ Open an XAUUSD chart in MT5 manually, scroll back to "
                f"{fetch_start.date()}, then re-run the backtest."
            )
            return None
        df         = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s")
        df         = df[
            (df["time"] >= pd.Timestamp(fetch_start)) &
            (df["time"] <= pd.Timestamp(fetch_end))
        ].reset_index(drop=True)
        if len(df) == 0:
            self.log.error(
                f"  {label}: fallback returned bars but none within "
                f"{fetch_start.date()} – {fetch_end.date()}."
            )
            return None
        return df

    # ── Broker-SL lot rescale (mirrors executor.py) ───────────────────────────

    def _resolve_broker_lot_size(self, signal) -> float:
        """
        Mirror execution/executor.py's broker-SL lot rescale so backtest risk
        matches what the live executor would actually place.

        signal.lot_size was sized against the engine's STRUCTURAL stop loss
        (signal.stop_loss — for the scalp engine this is capped tight, e.g.
        15pts). The live executor places the broker-side protective stop at
        the WIDER of TRAIL_GAP_PTS or the broker's minimum stop distance,
        then scales the lot size down so dollar risk stays constant against
        that wider stop. We don't have a live broker's trade_stops_level in
        backtest, so — same as the dominant real-world case — we use
        TRAIL_GAP_PTS as the broker SL distance.
        """
        if not signal.lot_size or not signal.stop_loss or not signal.entry:
            return signal.lot_size or 0.0

        point          = self.config.symbol_param("POINT")
        trail_gap_pts  = self.config.symbol_param("TRAIL_GAP_PTS")
        broker_sl_dist = trail_gap_pts * point
        structural_sl_dist = abs(signal.entry - signal.stop_loss)

        if broker_sl_dist > structural_sl_dist > 0:
            scale_factor = structural_sl_dist / broker_sl_dist
            env          = get_env(self.config.SYMBOL)
            lot_step     = env["LOT_STEP"]
            lot_min      = env["MIN_LOT"]
            scaled       = max(
                lot_min, round(signal.lot_size * scale_factor / lot_step) * lot_step
            )
            return scaled
        return signal.lot_size

    # ── Trail simulation ──────────────────────────────────────────────────────

    def _simulate_trail(self, sim_bars, entry_bar_idx, signal):
        """
        Simulate trade outcome using Pepperstone Razor account conditions:

        1. Spread cost  — applied at entry (widens entry price adversely)
        2. Commission   — round-turn commission deducted from P&L in USD
        3. Latency      — execution delay shifts entry to a later bar's price
        4. Session gate — trail simulation stops if bar crosses into an
                          overnight / weekend window (forced close at that price)
        5. Trailing SL  — same logic as before, but on adjusted prices

        No swap charges applied (positions are same-session by design).
        """
        import random
        from datetime import timezone

        symbol    = self.config.SYMBOL
        env       = get_env(symbol)
        point     = self.config.symbol_param("POINT")

        # ── Broker parameters ────────────────────────────────────────────────
        spread_pts = spread_in_price(symbol, wide=False)
        comm_usd   = commission_per_lot(symbol)
        latency_s  = latency_seconds(symbol, spike=False)
        # Randomly spike latency ~10% of the time (news / slippage)
        if random.random() < 0.10:
            latency_s = latency_seconds(symbol, spike=True)

        trail_gap  = self.config.symbol_param("TRAIL_GAP_PTS")  * point
        activate   = self.config.symbol_param("TRAIL_ACT_PTS")  * point
        direction  = "bullish" if signal.signal == "BUY" else "bearish"

        # ── Latency: skip bars matching the delay ────────────────────────────
        # Each M5 bar = 300 seconds; latency_s is typically 0.1 s → skip 0 bars
        # but we still adjust the entry price by the spread and latency slippage
        latency_bars = max(0, int(latency_s / 300))
        effective_start = entry_bar_idx + 1 + latency_bars

        # ── Spread-adjusted entry ─────────────────────────────────────────────
        # Buying: fill at ask = mid + half-spread
        # Selling: fill at bid = mid − half-spread
        half_spread = spread_pts / 2.0
        raw_entry   = signal.entry
        if direction == "bullish":
            adj_entry = raw_entry + half_spread
        else:
            adj_entry = raw_entry - half_spread

        # ── Hard SL = trail gap distance from entry (GUI trailing stop IS the SL) ──
        # The initial stop loss placed at the broker equals exactly the trailing
        # stop distance, so trail gap and initial SL are always in sync.
        if direction == "bullish":
            hard_sl = adj_entry - trail_gap
        else:
            hard_sl = adj_entry + trail_gap
        forward = sim_bars.iloc[effective_start:].reset_index(drop=True)
        if forward.empty:
            return None, None

        # ── Session-aware trail loop ──────────────────────────────────────────
        sf   = SessionFilter()
        peak = adj_entry
        trail_sl: float = None

        for _, bar in forward.iterrows():
            # Force close if bar enters a non-tradeable window (overnight/weekend)
            bar_ts = bar["time"]
            bar_dt = bar_ts.to_pydatetime() if hasattr(bar_ts, "to_pydatetime") else bar_ts
            if bar_dt.tzinfo is None:
                bar_dt = bar_dt.replace(tzinfo=timezone.utc)
            if not sf.is_tradeable(bar_dt):
                # Close at bar open (conservative — first available price)
                close_price = float(bar["open"])
                raw_pnl_pts = (
                    (close_price - adj_entry) / point if direction == "bullish"
                    else (adj_entry - close_price) / point
                )
                net_pts = self._net_pts_after_commission(
                    raw_pnl_pts, comm_usd, signal.lot_size or env["MIN_LOT"],
                    point, env["PIP_VALUE_USD"]
                )
                self.log.debug(
                    f"  Session close at {bar_dt} | "
                    f"price={close_price:.5f} raw_pts={raw_pnl_pts:.1f}"
                )
                return close_price, round(net_pts, 1)

            bar_high = float(bar["high"])
            bar_low  = float(bar["low"])

            if direction == "bullish":
                if bar_high > peak:
                    peak = bar_high
                if peak - adj_entry >= activate:
                    trail_sl = peak - trail_gap
                if bar_low <= hard_sl:
                    exit_price = hard_sl
                    raw_pnl_pts = (exit_price - adj_entry) / point
                    net_pts = self._net_pts_after_commission(
                        raw_pnl_pts, comm_usd, signal.lot_size or env["MIN_LOT"],
                        point, env["PIP_VALUE_USD"]
                    )
                    return exit_price, round(net_pts, 1)
                if trail_sl is not None and bar_low <= trail_sl:
                    exit_price = trail_sl
                    raw_pnl_pts = (exit_price - adj_entry) / point
                    net_pts = self._net_pts_after_commission(
                        raw_pnl_pts, comm_usd, signal.lot_size or env["MIN_LOT"],
                        point, env["PIP_VALUE_USD"]
                    )
                    return exit_price, round(net_pts, 1)
            else:
                if bar_low < peak:
                    peak = bar_low
                if adj_entry - peak >= activate:
                    trail_sl = peak + trail_gap
                if bar_high >= hard_sl:
                    exit_price = hard_sl
                    raw_pnl_pts = (adj_entry - exit_price) / point
                    net_pts = self._net_pts_after_commission(
                        raw_pnl_pts, comm_usd, signal.lot_size or env["MIN_LOT"],
                        point, env["PIP_VALUE_USD"]
                    )
                    return exit_price, round(net_pts, 1)
                if trail_sl is not None and bar_high >= trail_sl:
                    exit_price = trail_sl
                    raw_pnl_pts = (adj_entry - exit_price) / point
                    net_pts = self._net_pts_after_commission(
                        raw_pnl_pts, comm_usd, signal.lot_size or env["MIN_LOT"],
                        point, env["PIP_VALUE_USD"]
                    )
                    return exit_price, round(net_pts, 1)

        # Never hit SL or trail — return last close
        last_close = float(forward["close"].iloc[-1])
        raw_pnl_pts = (
            (last_close - adj_entry) / point if direction == "bullish"
            else (adj_entry - last_close) / point
        )
        net_pts = self._net_pts_after_commission(
            raw_pnl_pts, comm_usd, signal.lot_size or env["MIN_LOT"],
            point, env["PIP_VALUE_USD"]
        )
        return last_close, round(net_pts, 1)

    def _net_pts_after_commission(
        self,
        raw_pnl_pts: float,
        comm_usd:    float,
        lot_size:    float,
        point:       float,
        pip_value:   float,
    ) -> float:
        """
        Convert commission from USD to points and subtract from raw P&L.
        comm_pts = commission_usd / (pip_value_per_lot × lot_size)
        (where pip_value is in price-unit points, not 10× pip)
        """
        if pip_value <= 0 or lot_size <= 0:
            return raw_pnl_pts
        # pip_value is per standard lot; scale by actual lot_size
        usd_per_pt  = pip_value * lot_size
        comm_pts    = comm_usd / usd_per_pt if usd_per_pt > 0 else 0.0
        return raw_pnl_pts - comm_pts