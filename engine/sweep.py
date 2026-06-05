"""
engine/sweep.py
===============
SweepDetector — Module 3

A valid liquidity sweep requires ALL of the following:
  1. Price wicks through the Asian High or Low
  2. Strong rejection wick (wick ≥ 40% of candle range) on same or next candle
  3. Close returns back inside the Asian range
  4. No grinding — post-sweep candles do NOT close beyond the level repeatedly

Invalid if:
  - Slow breakout with continuation (close stays beyond level)
  - No wick rejection
  - ≥ 2 post-sweep closes beyond the swept level (grinding)
"""

import logging
import pandas as pd
from typing import Tuple

from core.config import Config
from core.models import AsianRange, Sweep


class SweepDetector:
    """
    Scans M5 data for a valid external liquidity sweep of the Asian range.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def detect_sweep(self, df: pd.DataFrame, asian_range: AsianRange) -> Sweep:
        """
        Scan the last 20 M5 candles for a valid sweep of AH or AL.

        Args:
            df:           M5 OHLCV DataFrame.
            asian_range:  Validated AsianRange object.

        Returns:
            Sweep with valid=True if a qualifying sweep is found,
            otherwise Sweep with valid=False.
        """
        if not asian_range.valid:
            return Sweep("none", 0.0, -1, False, valid=False)

        scan = df.iloc[-20:].reset_index(drop=True)

        for i in range(len(scan)):
            candle = scan.iloc[i]

            # ── Bullish sweep: wick below Asian Low ──────────────────────────
            if candle["low"] < asian_range.low:
                if self._has_rejection(scan, i, asian_range.low, "bullish"):
                    if candle["close"] > asian_range.low:
                        if not self._is_grinding(scan, i, asian_range.low, "bullish"):
                            self.log.info(
                                f"✅ Bullish sweep | level={asian_range.low:.3f}, "
                                f"wick_low={candle['low']:.3f}, bar={i}"
                            )
                            return Sweep(
                                direction="bullish",
                                swept_level=asian_range.low,
                                sweep_bar_index=i,
                                rejection=True,
                                valid=True,
                            )
                        else:
                            self.log.info(
                                f"❌ Bullish sweep INVALID: grinding below AL={asian_range.low:.3f}"
                            )

            # ── Bearish sweep: wick above Asian High ─────────────────────────
            if candle["high"] > asian_range.high:
                if self._has_rejection(scan, i, asian_range.high, "bearish"):
                    if candle["close"] < asian_range.high:
                        if not self._is_grinding(scan, i, asian_range.high, "bearish"):
                            self.log.info(
                                f"✅ Bearish sweep | level={asian_range.high:.3f}, "
                                f"wick_high={candle['high']:.3f}, bar={i}"
                            )
                            return Sweep(
                                direction="bearish",
                                swept_level=asian_range.high,
                                sweep_bar_index=i,
                                rejection=True,
                                valid=True,
                            )
                        else:
                            self.log.info(
                                f"❌ Bearish sweep INVALID: grinding above AH={asian_range.high:.3f}"
                            )

        self.log.info("No valid sweep detected in last 20 bars.")
        return Sweep("none", 0.0, -1, False, valid=False)

    # ── Private helpers ───────────────────────────────────────────────────────

    def _has_rejection(
        self, df: pd.DataFrame, i: int, level: float, direction: str
    ) -> bool:
        """
        Check for a rejection wick on the sweep candle or the next candle.
        Rejection = wick size beyond level ≥ SWEEP_WICK_RATIO × total candle range,
        with close back inside the range.

        Checking two candles handles the case where the sweep candle closes
        ambiguously near the level but the next candle confirms the rejection.
        """
        for j in range(i, min(i + 2, len(df))):
            c     = df.iloc[j]
            rng   = c["high"] - c["low"]
            if rng == 0:
                continue

            if direction == "bullish":
                wick = level - c["low"]
                if wick > 0 and (wick / rng) >= self.config.SWEEP_WICK_RATIO and c["close"] > level:
                    return True
            else:
                wick = c["high"] - level
                if wick > 0 and (wick / rng) >= self.config.SWEEP_WICK_RATIO and c["close"] < level:
                    return True

        return False

    def _is_grinding(
        self, df: pd.DataFrame, sweep_i: int, level: float, direction: str
    ) -> bool:
        """
        Returns True if price grinds beyond the swept level after the sweep,
        which would invalidate it (slow breakout continuation).
        Grinding = ≥ 2 closes beyond level in the 4 bars following the sweep.
        """
        post = df.iloc[sweep_i + 1: sweep_i + 5]
        if post.empty:
            return False

        if direction == "bullish":
            return int((post["close"] < level).sum()) >= 2
        else:
            return int((post["close"] > level).sum()) >= 2