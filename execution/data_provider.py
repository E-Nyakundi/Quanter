"""
execution/data_provider.py
==========================
MT5DataProvider

Handles all MetaTrader 5 connectivity and multi-timeframe OHLCV data retrieval.
No analytical logic lives here — pure data access only.
"""

import logging
import pandas as pd
from typing import Dict, Optional

import MetaTrader5 as mt5

from core.config import Config


class MT5DataProvider:
    """
    Manages the MT5 terminal connection and fetches OHLCV data
    for all required timeframes.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Connection ────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        """
        Initialize the MT5 terminal connection.

        Returns:
            True if connection succeeded, False otherwise.
        """
        if not mt5.initialize():
            self.log.error(f"MT5 initialize() failed: {mt5.last_error()}")
            return False
        info = mt5.terminal_info()
        self.log.info(
            f"MT5 connected | Build={info.build}, Company={info.company}"
        )
        return True

    def disconnect(self) -> None:
        """Shut down the MT5 terminal connection."""
        mt5.shutdown()
        self.log.info("MT5 disconnected.")

    # ── Data Retrieval ────────────────────────────────────────────────────────

    def get_ohlcv(self, timeframe: int, count: int) -> Optional[pd.DataFrame]:
        """
        Fetch the most recent `count` OHLCV bars for XAUUSD on `timeframe`.

        Args:
            timeframe: MT5 timeframe constant (e.g. mt5.TIMEFRAME_M5).
            count:     Number of bars to retrieve.

        Returns:
            DataFrame with columns [time, open, high, low, close,
            tick_volume, spread, real_volume], or None on failure.
        """
        rates = mt5.copy_rates_from_pos(self.config.SYMBOL, timeframe, 0, count)
        if rates is None or len(rates) == 0:
            self.log.error(
                f"Failed to fetch {self.config.SYMBOL} "
                f"TF={timeframe}: {mt5.last_error()}"
            )
            return None
        df         = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s")
        return df

    def get_all_timeframes(self) -> Dict[str, Optional[pd.DataFrame]]:
        """
        Fetch all five required timeframes in one call.

        Returns:
            Dict with keys 'M1', 'M5', 'M15', 'H1', 'H4'.
            Values are DataFrames or None if the fetch failed.
        """
        return {
            "M1":  self.get_ohlcv(self.config.TF_LTF,   self.config.BARS_LTF),
            "M5":  self.get_ohlcv(self.config.TF_ENTRY,  self.config.BARS_ENTRY),
            "M15": self.get_ohlcv(self.config.TF_ASIAN,  self.config.BARS_ASIAN),
            "H1":  self.get_ohlcv(self.config.TF_MID,    self.config.BARS_MID),
            "H4":  self.get_ohlcv(self.config.TF_HTF,    self.config.BARS_HTF),
        }

    # ── Account Info ──────────────────────────────────────────────────────────

    def get_account_balance(self) -> float:
        """Return the current account balance, or 0.0 on failure."""
        info = mt5.account_info()
        return float(info.balance) if info else 0.0

    def get_symbol_info(self):
        """Return the MT5 symbol_info object for XAUUSD."""
        return mt5.symbol_info(self.config.SYMBOL)
