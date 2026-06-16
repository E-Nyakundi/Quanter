"""
engine/market_structure.py
==========================
MarketStructureEngine — Module 1

Classifies the HTF (H4) market regime:
  - markup       → bullish expansion  (HH + HL)
  - markdown     → bearish expansion  (LH + LL)
  - accumulation → range-bound, price in lower half
  - distribution → range-bound, price in upper half
  - transition   → chop / unclear

Only 'markup' and 'markdown' produce a valid trade bias.
All other regimes → NO TRADE.
"""

import logging
import pandas as pd
from typing import List, Tuple

from core.config import Config
from core.models import SwingPoint


class MarketStructureEngine:
    """
    Determines HTF market regime from H4 OHLCV data.
    Uses pivot-based swing detection and ATR chop ratio.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def classify_regime(self, df: pd.DataFrame) -> Tuple[str, str]:
        """
        Classify HTF regime and return directional bias.

        Args:
            df: H4 OHLCV DataFrame.

        Returns:
            (regime, bias)
            regime: 'markup' | 'markdown' | 'accumulation' | 'distribution' | 'transition'
            bias:   'bullish' | 'bearish' | 'none'
        """
        swings = self.detect_swing_points(df, self.config.SWING_LOOKBACK)
        highs  = [s for s in swings if s.kind == "high"]
        lows   = [s for s in swings if s.kind == "low"]

        if len(highs) < 2 or len(lows) < 2:
            self.log.warning("Insufficient swing points for regime classification.")
            return "transition", "none"

        n = self.config.MIN_BOS_SWINGS
        recent_highs = sorted(highs[-n:], key=lambda x: x.index)
        recent_lows  = sorted(lows[-n:],  key=lambda x: x.index)

        hh = all(recent_highs[i].price < recent_highs[i+1].price for i in range(len(recent_highs)-1))
        hl = all(recent_lows[i].price  < recent_lows[i+1].price  for i in range(len(recent_lows)-1))
        lh = all(recent_highs[i].price > recent_highs[i+1].price for i in range(len(recent_highs)-1))
        ll = all(recent_lows[i].price  > recent_lows[i+1].price  for i in range(len(recent_lows)-1))

        # Chop detection via ATR/range ratio
        atr         = self._calculate_atr(df, period=14)
        price_range = df["high"].iloc[-50:].max() - df["low"].iloc[-50:].min()
        chop_ratio  = atr / price_range if price_range > 0 else 1.0

        if hh and hl:
            self.log.info("HTF Regime: MARKUP (bullish expansion)")
            return "markup", "bullish"

        if lh and ll:
            self.log.info("HTF Regime: MARKDOWN (bearish expansion)")
            return "markdown", "bearish"

        if chop_ratio > self.config.CHOP_THRESHOLD:
            self.log.info(f"HTF Regime: TRANSITION (chop_ratio={chop_ratio:.3f})")
            return "transition", "none"

        # Range-bound: classify by price position
        range_100   = df["high"].iloc[-100:].max() - df["low"].iloc[-100:].min()
        price_pos   = (df["close"].iloc[-1] - df["low"].iloc[-100:].min()) / (range_100 + 1e-9)

        if price_pos < 0.4:
            self.log.info("HTF Regime: ACCUMULATION")
            return "accumulation", "none"

        self.log.info("HTF Regime: DISTRIBUTION")
        return "distribution", "none"

    def detect_swing_points(self, df: pd.DataFrame, lookback: int) -> List[SwingPoint]:
        """
        Detect external swing highs and lows using the pivot method.
        A bar qualifies as a swing high/low if it is the highest/lowest
        within a window of `lookback` bars on each side.

        Args:
            df:       OHLCV DataFrame.
            lookback: Bars on each side to consider.

        Returns:
            List of SwingPoint objects sorted by bar index.
        """
        swings = []
        for i in range(lookback, len(df) - lookback):
            high_window = df["high"].iloc[i - lookback: i + lookback + 1]
            low_window  = df["low"].iloc[i - lookback: i + lookback + 1]

            if df["high"].iloc[i] == high_window.max():
                swings.append(SwingPoint(
                    index=i,
                    price=df["high"].iloc[i],
                    kind="high",
                    time=df["time"].iloc[i],
                ))

            if df["low"].iloc[i] == low_window.min():
                swings.append(SwingPoint(
                    index=i,
                    price=df["low"].iloc[i],
                    kind="low",
                    time=df["time"].iloc[i],
                ))

        swings.sort(key=lambda s: s.index)
        return swings

    # ── Private helpers ───────────────────────────────────────────────────────

    def _calculate_atr(self, df: pd.DataFrame, period: int) -> float:
        """Standard Average True Range over `period` bars."""
        tr = pd.concat([
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"]  - df["close"].shift()).abs(),
        ], axis=1).max(axis=1)
        atr = tr.rolling(period).mean().iloc[-1]
        return float(atr) if not pd.isna(atr) else 0.0