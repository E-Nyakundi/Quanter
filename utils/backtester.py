"""
utils/backtester.py
===================
Backtester

True walk-forward replay backtesting over historical MT5 data.

Strategy
--------
1. Fetch the full history for every required timeframe up front.
   - M5/M15/H1/H4: try copy_rates_range first; fall back to copy_rates_from
     if the broker returns suspiciously few bars (Pepperstone truncates small TFs).
   - M1: fetched on-demand per step via copy_rates_from — a 6-month M1 range
     (~260k bars) is too large for most brokers.
2. At each simulation step, slice each pre-fetched DataFrame so it only contains
   bars visible at that moment — no future leakage.
3. Inject the sliced data via _HistoricalDataProvider, a drop-in replacement
   for MT5DataProvider that the ICTSMCSystem uses transparently.
4. Step every BACKTEST_STEP_BARS M5 bars (default 5 = 25 min) to keep runtime
   reasonable without skipping meaningful market moves.
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import MetaTrader5 as mt5
import pandas as pd

from core.config import Config
from system      import ICTSMCSystem

BACKTEST_STEP_BARS = 5   # M5 bars between simulation steps


class _HistoricalDataProvider:
    """
    Drop-in replacement for MT5DataProvider used during backtesting.
    Holds pre-fetched DataFrames and returns point-in-time slices
    when get_all_timeframes() is called.
    M1 is fetched live from MT5 on each step using copy_rates_from.
    """

    def __init__(self, config: Config, full_data: Dict[str, pd.DataFrame]):
        self.config  = config
        self.log     = logging.getLogger(__name__)
        self._full   = full_data
        self._as_of: Optional[pd.Timestamp] = None

    def connect(self)    -> bool: return True
    def disconnect(self) -> None: pass

    def get_account_balance(self) -> float:
        return 10_000.0

    def get_symbol_info(self):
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

        # Pre-fetched timeframes: slice to point-in-time view
        for tf, cap in caps.items():
            df = self._full.get(tf)
            if df is None or df.empty:
                result[tf] = None
                continue
            visible = df[df["time"] <= self._as_of].tail(cap).copy()
            result[tf] = visible if len(visible) >= 10 else None

        # M1: fetch on-demand — copy_rates_from returns `count` bars ending at as_of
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


class Backtester:

    def __init__(self, config: Config, sim_balance: float = 10_000.0, leverage: int = 100):
        self.config       = config
        self.sim_balance  = sim_balance   # informational — used by GUI P&L simulation
        self.leverage     = leverage      # informational — display only
        self.log          = logging.getLogger(__name__)

    def run_backtest(self, start_date: datetime, end_date: datetime) -> List[Dict]:
        if not mt5.initialize():
            self.log.error(f"MT5 initialize() failed: {mt5.last_error()}")
            return []

        self.log.info(
            f"Backtest | {start_date.date()} → {end_date.date()} | "
            f"symbol={self.config.SYMBOL}"
        )

        warmup_days  = 30
        fetch_start  = start_date - timedelta(days=warmup_days)
        window_days  = (end_date - fetch_start).days + 1

        full_data = self._fetch_all_timeframes(fetch_start, end_date, window_days)
        if full_data is None:
            mt5.shutdown()
            return []

        system               = ICTSMCSystem(self.config, auto_execute=False)
        hist_provider        = _HistoricalDataProvider(self.config, full_data)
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

        results: List[Dict] = []
        # M1 data pre-fetched index for trailing simulation
        m1_all = full_data.get("M1", pd.DataFrame())

        for i in range(0, len(sim_bars), BACKTEST_STEP_BARS):
            bar_time             = sim_bars["time"].iloc[i]
            hist_provider._as_of = bar_time

            try:
                signal = system.run_cycle()
                result_row = {
                    "time":      bar_time,
                    "signal":    signal.signal,
                    "reason":    signal.reason,
                    "entry":     signal.entry,
                    "stop_loss": signal.stop_loss,
                    "tp1":       signal.tp1,
                    "tp2":       signal.tp2,
                    "tp3":       signal.tp3,
                    "lot_size":  signal.lot_size,
                    "trail_exit": None,
                    "trail_pnl_pts": None,
                }

                # ── Trailing stop simulation (forward-walk on M5) ─────────────
                if signal.signal in ("BUY", "SELL") and signal.entry and signal.stop_loss:
                    trail_exit, trail_pts = self._simulate_trail(
                        sim_bars, i, signal
                    )
                    result_row["trail_exit"]     = trail_exit
                    result_row["trail_pnl_pts"]  = trail_pts

                results.append(result_row)
            except Exception as exc:
                self.log.warning(f"Cycle error at {bar_time}: {exc}")

        mt5.shutdown()

        trades = sum(1 for r in results if r["signal"] != "NO TRADE")
        self.log.info(
            f"Backtest complete | {len(results)} cycles evaluated | "
            f"{trades} trade signals generated."
        )
        return results

    # ── Private helpers ───────────────────────────────────────────────────────

    def _fetch_all_timeframes(
        self,
        fetch_start:  datetime,
        fetch_end:    datetime,
        window_days:  int,
    ) -> Optional[Dict[str, pd.DataFrame]]:
        """
        Fetch M5/M15/H1/H4 history.
        Tries copy_rates_range first; falls back to copy_rates_from if the broker
        returns suspiciously few bars (Pepperstone silently truncates M5 ranges).
        """
        # Expected bar counts for the full fetch window (trading hours only would
        # be ~70% of this, so MIN_EXPECTED uses 20% as a very conservative floor).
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

        full_data["M1"] = pd.DataFrame()   # populated per-step
        return full_data

    def _prime_history(self, tf: int, fetch_start: datetime) -> None:
        """
        MT5 only returns historical data it has already downloaded into the
        terminal's local cache.  Calling copy_rates_from_pos(0, 1) on a symbol
        that hasn't been opened yet does nothing; we need to explicitly request
        the date we want so the terminal fetches it from the broker server.

        Strategy:
          1. Ask for 1 bar at fetch_start — this tells the terminal the earliest
             date we need and triggers a background server sync if required.
          2. Sleep briefly to give the terminal time to download.
          3. Repeat up to MAX_RETRIES times, backing off each attempt.
        """
        import time
        MAX_RETRIES = 5
        for attempt in range(1, MAX_RETRIES + 1):
            rates = mt5.copy_rates_from(self.config.SYMBOL, tf, fetch_start, 1)
            if rates is not None and len(rates) > 0:
                return   # terminal has data for this date
            wait = attempt * 2
            self.log.info(
                f"    Waiting for terminal history sync "
                f"(attempt {attempt}/{MAX_RETRIES}, sleeping {wait}s)…"
            )
            time.sleep(wait)

    def _fetch_tf(
        self,
        label:       str,
        tf:          int,
        fetch_start: datetime,
        fetch_end:   datetime,
        expected:    int,
    ) -> Optional[pd.DataFrame]:
        min_expected = max(10, expected // 5)

        # Prime the terminal cache for this date range before fetching
        self._prime_history(tf, fetch_start)

        # --- Attempt 1: copy_rates_range ---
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

        # --- Attempt 2: copy_rates_from(end_date, large_count) then filter ---
        rates = mt5.copy_rates_from(self.config.SYMBOL, tf, fetch_end, expected)
        if rates is None or len(rates) == 0:
            self.log.error(
                f"  {label}: copy_rates_from also failed: {mt5.last_error()}\n"
                f"  ➜ Open an XAUUSD M5 chart in MT5 manually, scroll back to "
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
                f"{fetch_start.date()} – {fetch_end.date()}. "
                "Broker may not store history that far back."
            )
            return None

        return df

    def _simulate_trail(
        self,
        sim_bars: "pd.DataFrame",
        entry_bar_idx: int,
        signal,
    ):
        """
        Walk forward on M5 bars from entry_bar_idx and simulate a
        1000-point (100-pip) trailing stop.

        Logic mirrors TradeExecutor._update_trailing_stops():
          - trail_gap  = TRAIL_DISTANCE_PTS * 0.01  (price units)
          - activate   = TRAIL_ACTIVATE_PTS  * 0.01
          - For BUY:  peak_price tracks the highest high seen.
                      trailing SL = peak_price - trail_gap.
                      Exit when bar low ≤ current trailing SL.
          - For SELL: trough_price tracks the lowest low seen.
                      trailing SL = trough_price + trail_gap.
                      Exit when bar high ≥ current trailing SL.
          - Hard SL (original stop_loss) is still respected — if hit
            before trail activates, that is the exit.

        Returns:
            (exit_price: float, pnl_pts: float)
            pnl_pts positive = profit, negative = loss (in XAUUSD points).
            Returns (None, None) if forward data runs out before exit.
        """
        POINT       = 0.01   # XAUUSD: 1 point = 0.01 price units
        trail_gap   = self.config.TRAIL_DISTANCE_PTS * POINT   # 10.0
        activate    = self.config.TRAIL_ACTIVATE_PTS  * POINT  # 1.0

        entry       = signal.entry
        hard_sl     = signal.stop_loss
        direction   = "bullish" if signal.signal == "BUY" else "bearish"

        # Start scanning the bar AFTER the signal bar
        forward = sim_bars.iloc[entry_bar_idx + 1:].reset_index(drop=True)
        if forward.empty:
            return None, None

        peak    = entry   # highest high for BUY / lowest low for SELL
        trail_sl = None   # activates once price moves by `activate`

        for _, bar in forward.iterrows():
            bar_high = float(bar["high"])
            bar_low  = float(bar["low"])

            if direction == "bullish":
                # Update peak
                if bar_high > peak:
                    peak = bar_high

                # Activate trailing stop once in profit by `activate`
                if peak - entry >= activate:
                    trail_sl = peak - trail_gap

                # Check hard SL first (price wicked below original SL)
                if bar_low <= hard_sl:
                    exit_price = hard_sl
                    pnl_pts    = round((exit_price - entry) / POINT, 1)
                    return exit_price, pnl_pts

                # Check trailing SL
                if trail_sl is not None and bar_low <= trail_sl:
                    exit_price = trail_sl
                    pnl_pts    = round((exit_price - entry) / POINT, 1)
                    return exit_price, pnl_pts

            else:  # bearish / SELL
                if bar_low < peak:
                    peak = bar_low   # peak = lowest low for SELL

                if entry - peak >= activate:
                    trail_sl = peak + trail_gap

                if bar_high >= hard_sl:
                    exit_price = hard_sl
                    pnl_pts    = round((entry - exit_price) / POINT, 1)
                    return exit_price, pnl_pts

                if trail_sl is not None and bar_high >= trail_sl:
                    exit_price = trail_sl
                    pnl_pts    = round((entry - exit_price) / POINT, 1)
                    return exit_price, pnl_pts

        # Forward data exhausted without an exit (end of backtest window)
        last_close  = float(forward["close"].iloc[-1])
        if direction == "bullish":
            pnl_pts = round((last_close - entry) / POINT, 1)
        else:
            pnl_pts = round((entry - last_close) / POINT, 1)
        return last_close, pnl_pts