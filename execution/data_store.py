"""
execution/data_store.py
========================
LocalDataStore — persistent on-disk M1 OHLCV storage.

Why
---
The backtester used to re-fetch the entire history (M5/M15/H1/H4 + M1)
from MT5 on every run, and M1 was fetched bar-by-bar during the
simulation loop.  This is slow and wasteful — the same historical bars
never change.

What this module does
----------------------
1.  Stores raw M1 OHLCV bars for each symbol permanently in a Parquet
    file under <project_root>/data/<SYMBOL>_M1.parquet.
2.  `bootstrap()` does a one-time bulk download of as much M1 history
    as MT5 will give us (default: as far back as the terminal allows,
    capped by `max_years`).
3.  `sync()` performs an incremental top-up: fetches only the bars
    newer than the last stored timestamp and appends them.  Safe to
    call every time the GUI starts, or on a schedule — it is a no-op
    if the store is already up to date (within a few minutes).
4.  `load_range()` slices the stored M1 data to the requested date
    range (+ warmup) and derives M5 / M15 / H1 / H4 via
    `higher_tf_builder.resample_ohlc` — so only M1 ever needs to be
    fetched or stored.

Storage format
---------------
Parquet (pyarrow), one file per symbol:  data/<SYMBOL>_M1.parquet
Columns: time (UTC, tz-naive for storage), open, high, low, close,
         tick_volume, spread, real_volume (whatever MT5 returns)

The "time" column is stored tz-naive (UTC values) for Parquet
portability; `load_range()` returns tz-naive UTC timestamps which is
what `_HistoricalDataProvider` / the rest of the backtester expects
(see utils/backtester.py `_normalise_df`, which also strips tz).
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

from execution.higher_tf_builder import build_all_timeframes

log = logging.getLogger(__name__)

# <project_root>/data  (project_root = two levels up from this file: execution/..)
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# How far back bootstrap() reaches by default.
DEFAULT_BOOTSTRAP_YEARS = 3

# Chunk size (days) for bulk history pulls — MT5 can choke on huge
# single requests for M1 data, so we pull in monthly-ish windows.
_BOOTSTRAP_CHUNK_DAYS = 30

# If the newest stored bar is within this many minutes of "now", sync()
# is considered up-to-date and skipped (avoids hammering MT5 every call).
_SYNC_FRESH_MINUTES = 2


class LocalDataStore:
    """Persistent per-symbol M1 OHLCV store backed by Parquet files."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = Path(data_dir) if data_dir else _DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # ── Paths ─────────────────────────────────────────────────────────────

    def _path(self, symbol: str) -> Path:
        return self.data_dir / f"{symbol}_M1.parquet"

    # ── Status ────────────────────────────────────────────────────────────

    def has_data(self, symbol: str) -> bool:
        p = self._path(symbol)
        return p.exists() and p.stat().st_size > 0

    def info(self, symbol: str) -> Dict:
        """Return a small status dict for the GUI (rows, date range, last sync)."""
        p = self._path(symbol)
        if not p.exists():
            return {"exists": False, "rows": 0, "start": None, "end": None}
        try:
            df = pd.read_parquet(p, columns=["time"])
        except Exception as exc:
            log.warning(f"Failed to read store info for {symbol}: {exc}")
            return {"exists": True, "rows": 0, "start": None, "end": None, "error": str(exc)}
        if df.empty:
            return {"exists": True, "rows": 0, "start": None, "end": None}
        return {
            "exists": True,
            "rows":   len(df),
            "start":  df["time"].iloc[0],
            "end":    df["time"].iloc[-1],
        }

    # ── Read / write helpers ──────────────────────────────────────────────

    def _read(self, symbol: str) -> pd.DataFrame:
        p = self._path(symbol)
        if not p.exists():
            return pd.DataFrame(columns=["time", "open", "high", "low", "close"])
        try:
            df = pd.read_parquet(p)
        except Exception as exc:
            log.error(f"Failed to read local store for {symbol}: {exc}")
            return pd.DataFrame(columns=["time", "open", "high", "low", "close"])
        df["time"] = pd.to_datetime(df["time"], utc=False)
        return df.sort_values("time").reset_index(drop=True)

    def _write(self, symbol: str, df: pd.DataFrame) -> None:
        p = self._path(symbol)
        tmp = p.with_suffix(".tmp.parquet")
        df = df.sort_values("time").drop_duplicates(subset=["time"], keep="last").reset_index(drop=True)
        df.to_parquet(tmp, index=False)
        os.replace(tmp, p)  # atomic on POSIX & Windows

    @staticmethod
    def _safe_concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
        """pd.concat that drops empty/all-NA frames first to avoid the
        pandas FutureWarning about empty-entry dtype handling, and to
        avoid introducing spurious NaN columns."""
        non_empty = [f for f in frames if f is not None and not f.empty]
        if not non_empty:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close"])
        if len(non_empty) == 1:
            return non_empty[0].copy()
        return pd.concat(non_empty, ignore_index=True)

    # ── MT5 fetch helpers ────────────────────────────────────────────────

    @staticmethod
    def _mt5_symbol(symbol: str) -> str:
        from core.broker_profiles import active_profile
        return active_profile().resolve_symbol(symbol)

    def _fetch_m1_range(self, symbol: str, start: datetime, end: datetime) -> Optional[pd.DataFrame]:
        """Fetch M1 bars for [start, end] from MT5. Returns an (empty) DataFrame on no data."""
        import MetaTrader5 as mt5

        broker_symbol = self._mt5_symbol(symbol)
        rates = mt5.copy_rates_range(broker_symbol, mt5.TIMEFRAME_M1, start, end)
        if rates is None or len(rates) == 0:
            err = mt5.last_error()
            if err and err[0] != 1:  # 1 == RES_S_OK with empty range, not necessarily fatal
                log.warning(f"  M1 fetch {start.date()}–{end.date()}: empty ({err})")
            return pd.DataFrame(columns=["time", "open", "high", "low", "close"])

        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_localize(None)
        return df

    # ── Bootstrap (one-time bulk download) ──────────────────────────────────

    def bootstrap(self, symbol: str, years: int = DEFAULT_BOOTSTRAP_YEARS,
                   progress_cb=None) -> int:
        """
        Download up to *years* of M1 history in monthly chunks and store
        it.  If a store already exists, this extends backward only if the
        existing data starts later than the requested range, and forward
        via sync().  Returns the number of new rows written.

        progress_cb(done_days, total_days) is called after each chunk if
        provided (for a GUI progress bar).
        """
        import MetaTrader5 as mt5

        if not mt5.initialize():
            log.error(f"bootstrap({symbol}): mt5.initialize() failed: {mt5.last_error()}")
            return 0

        try:
            existing = self._read(symbol)
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            target_start = now - timedelta(days=365 * years)

            if not existing.empty:
                earliest = existing["time"].iloc[0]
                if earliest <= target_start:
                    log.info(f"bootstrap({symbol}): already covers {years}y of history.")
                    fetched_rows = 0
                else:
                    fetched_rows = self._fetch_chunks(symbol, target_start, earliest, progress_cb)
            else:
                fetched_rows = self._fetch_chunks(symbol, target_start, now, progress_cb)

            # Always top up to "now" as well.
            self.sync(symbol, _mt5_already_initialized=True)
            return fetched_rows
        finally:
            mt5.shutdown()

    def _fetch_chunks(self, symbol: str, start: datetime, end: datetime, progress_cb=None) -> int:
        """Fetch [start, end) in _BOOTSTRAP_CHUNK_DAYS-sized chunks, append, save once."""
        total_days = max(1, (end - start).days)
        chunks: list[pd.DataFrame] = []
        cur = start
        done_days = 0

        while cur < end:
            chunk_end = min(cur + timedelta(days=_BOOTSTRAP_CHUNK_DAYS), end)
            df = self._fetch_m1_range(symbol, cur, chunk_end)
            if df is not None and not df.empty:
                chunks.append(df)
            done_days += (chunk_end - cur).days
            if progress_cb:
                try:
                    progress_cb(done_days, total_days)
                except Exception:
                    pass
            cur = chunk_end

        if not chunks:
            log.warning(f"bootstrap({symbol}): no data returned for {start.date()}–{end.date()}.")
            return 0

        new_df = self._safe_concat(chunks)
        existing = self._read(symbol)
        combined = self._safe_concat([existing, new_df])
        before = len(existing)
        self._write(symbol, combined)
        after_df = self._read(symbol)
        added = len(after_df) - before
        log.info(
            f"bootstrap({symbol}): added {added:,} M1 bars "
            f"({start.date()} → {end.date()}). Store now {len(after_df):,} rows."
        )
        return added

    # ── Incremental daily sync ───────────────────────────────────────────

    def sync(self, symbol: str, _mt5_already_initialized: bool = False) -> int:
        """
        Fetch only the M1 bars newer than the last stored timestamp and
        append them.  Returns the number of new rows added (0 if already
        up to date or on failure).

        Safe to call frequently — if the store's latest bar is within
        _SYNC_FRESH_MINUTES of "now", this is a no-op.
        """
        with self._lock:
            existing = self._read(symbol)
            now = datetime.now(timezone.utc).replace(tzinfo=None)

            if existing.empty:
                log.info(f"sync({symbol}): no local data yet — run bootstrap() first.")
                return 0

            last_ts = existing["time"].iloc[-1]
            if (now - last_ts) < timedelta(minutes=_SYNC_FRESH_MINUTES):
                return 0

            owns_mt5 = False
            if not _mt5_already_initialized:
                import MetaTrader5 as mt5
                if not mt5.initialize():
                    log.error(f"sync({symbol}): mt5.initialize() failed: {mt5.last_error()}")
                    return 0
                owns_mt5 = True

            try:
                # Re-fetch starting one bar before the last stored bar to
                # cover any late-arriving/repainted final bar, then dedupe.
                fetch_start = last_ts - timedelta(minutes=1)
                new_df = self._fetch_m1_range(symbol, fetch_start, now)
                if new_df is None or new_df.empty:
                    return 0

                combined = self._safe_concat([existing, new_df])
                before = len(existing)
                self._write(symbol, combined)
                after_df = self._read(symbol)
                added = len(after_df) - before
                if added > 0:
                    log.info(
                        f"sync({symbol}): +{added:,} new M1 bars "
                        f"(now {len(after_df):,} rows, last={after_df['time'].iloc[-1]})"
                    )
                return max(0, added)
            finally:
                if owns_mt5:
                    import MetaTrader5 as mt5
                    mt5.shutdown()

    # ── Auto-update on a background schedule ─────────────────────────────

    def start_auto_sync(self, symbol: str, interval_seconds: int = 3600) -> threading.Thread:
        """
        Launch a daemon thread that calls sync(symbol) once immediately
        and then every *interval_seconds* (default hourly — well within
        the "daily" requirement, and cheap since sync() is incremental).
        """
        def _loop():
            while True:
                try:
                    self.sync(symbol)
                except Exception as exc:
                    log.warning(f"auto-sync({symbol}) failed: {exc}")
                threading.Event().wait(interval_seconds)

        t = threading.Thread(target=_loop, daemon=True, name=f"DataStoreAutoSync-{symbol}")
        t.start()
        return t

    # ── Range loading + timeframe derivation ─────────────────────────────

    def load_range(self, symbol: str, start: datetime, end: datetime,
                    warmup_days: int = 30) -> Dict[str, pd.DataFrame]:
        """
        Slice stored M1 data to [start - warmup_days, end] and derive
        M5/M15/H1/H4 via resampling.  Returns a dict keyed by TF label,
        each value a DataFrame with columns time/open/high/low/close
        (M1 also includes volume/spread columns if present).

        Returns {} if no data is stored. Individual TF entries are None
        if the resulting slice is empty.
        """
        df_m1 = self._read(symbol)
        if df_m1.empty:
            return {}

        lo = pd.Timestamp(start) - timedelta(days=warmup_days)
        hi = pd.Timestamp(end)

        sliced = df_m1[(df_m1["time"] >= lo) & (df_m1["time"] <= hi)].reset_index(drop=True)
        if sliced.empty:
            return {"M1": None, "M5": None, "M15": None, "H1": None, "H4": None}

        result: Dict[str, pd.DataFrame] = {"M1": sliced}
        higher = build_all_timeframes(sliced, ["M5", "M15", "H1", "H4"])
        for tf, df in higher.items():
            result[tf] = df if not df.empty else None

        return result


# ── Singleton accessor ───────────────────────────────────────────────────

_store_instance: Optional[LocalDataStore] = None
_store_lock = threading.Lock()


def get_store() -> LocalDataStore:
    """Return the process-wide LocalDataStore singleton."""
    global _store_instance
    if _store_instance is None:
        with _store_lock:
            if _store_instance is None:
                _store_instance = LocalDataStore()
    return _store_instance