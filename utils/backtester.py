"""
utils/backtester.py
===================
Backtester

Walk-forward replay backtesting over historical MT5 data.
Iterates over M5 bars in date range, injecting the real pipeline
at each step and collecting TradeSignal output.

Note: This uses live MT5 data fetches per cycle (not injected slices),
so it approximates real-time behaviour rather than true tick-level replay.
"""

import logging
from datetime import datetime
from typing import Dict, List

import MetaTrader5 as mt5
import pandas as pd

from core.config import Config
from system      import ICTSMCSystem


class Backtester:
    """
    Replay-based backtesting wrapper around ICTSMCSystem.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)
        self.system = ICTSMCSystem(config, auto_execute=False)

    def run_backtest(
        self, start_date: datetime, end_date: datetime
    ) -> List[Dict]:
        """
        Run the trading pipeline over a historical date range.

        Requires an active MT5 connection (handled internally).
        Steps through M5 bars every 5 bars and calls run_cycle()
        at each position, recording the signal output.

        Args:
            start_date: Inclusive start of the backtest window.
            end_date:   Inclusive end of the backtest window.

        Returns:
            List of dicts, one per cycle, with keys:
            time, signal, reason, entry, stop_loss, tp1, tp2, tp3, lot_size.
        """
        if not self.system.data_provider.connect():
            self.log.error("MT5 connection failed — backtest aborted.")
            return []

        df_m5_full = mt5.copy_rates_range(
            self.config.SYMBOL, mt5.TIMEFRAME_M5, start_date, end_date
        )
        if df_m5_full is None:
            self.log.error("Failed to fetch M5 historical data.")
            self.system.data_provider.disconnect()
            return []

        df_m5_full         = pd.DataFrame(df_m5_full)
        df_m5_full["time"] = pd.to_datetime(df_m5_full["time"], unit="s")

        self.log.info(
            f"Backtest: {len(df_m5_full)} M5 bars | "
            f"{start_date.date()} → {end_date.date()}"
        )

        results: List[Dict] = []

        # Minimum 200-bar lookback; step every 5 bars to reduce redundant cycles
        for i in range(200, len(df_m5_full), 5):
            try:
                signal = self.system.run_cycle()
                results.append({
                    "time":      df_m5_full["time"].iloc[i],
                    "signal":    signal.signal,
                    "reason":    signal.reason,
                    "entry":     signal.entry,
                    "stop_loss": signal.stop_loss,
                    "tp1":       signal.tp1,
                    "tp2":       signal.tp2,
                    "tp3":       signal.tp3,
                    "lot_size":  signal.lot_size,
                })
            except Exception as exc:
                self.log.warning(f"Backtest step error at i={i}: {exc}")

        self.system.data_provider.disconnect()

        trades = sum(1 for r in results if r["signal"] != "NO TRADE")
        self.log.info(
            f"Backtest complete: {len(results)} cycles, {trades} trade signals."
        )
        return results
