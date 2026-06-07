"""
engine/liquidity.py
===================
LiquidityDetector — Module 2

Responsibilities:
  - Identify Asian session high/low (AH/AL)
  - Validate range structure (≥2 swing highs + ≥2 swing lows, min range size)
  - Define premium (upper half) and discount (lower half) zones
  - Map liquidity pools for TP target selection:
      equal highs / equal lows (stop clusters)
      session high / session low (last 24h)
"""

import logging
import numpy as np
import pandas as pd
from typing import Dict, List, Tuple

from core.config import Config
from core.models import AsianRange


class LiquidityDetector:
    """
    Identifies the Asian session range and maps all relevant liquidity pools.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def get_asian_range(self, df: pd.DataFrame) -> AsianRange:
        """
        Extract and validate the most recent Asian session range from M15 data.

        Validity requires:
          - At least 4 candles in session
          - ≥ 2 internal swing highs
          - ≥ 2 internal swing lows
          - Range size ≥ MIN_RANGE_POINTS

        Args:
            df: M15 OHLCV DataFrame.

        Returns:
            AsianRange (valid=True if all rules pass, False otherwise).
        """
        asian_df = self._filter_asian_session(df)

        if asian_df.empty or len(asian_df) < 4:
            self.log.warning("Asian session data insufficient (< 4 candles).")
            return AsianRange(0.0, 0.0, asian_df["time"].iloc[0] if not asian_df.empty else pd.Timestamp.now(), pd.Timestamp.now(), valid=False)

        ah      = float(asian_df["high"].max())
        al      = float(asian_df["low"].min())
        ah_time = asian_df.loc[asian_df["high"].idxmax(), "time"]
        al_time = asian_df.loc[asian_df["low"].idxmin(),  "time"]

        swing_highs = self._count_internal_swings(asian_df, "high")
        swing_lows  = self._count_internal_swings(asian_df, "low")
        range_pts   = (ah - al) * self.config.symbol_param("POINT_MULTIPLIER")

        if swing_highs < 2 or swing_lows < 2:
            self.log.warning(
                f"Asian range INVALID: swing_highs={swing_highs}, "
                f"swing_lows={swing_lows} — need ≥2 each."
            )
            return AsianRange(ah, al, ah_time, al_time, valid=False)

        if range_pts < self.config.MIN_RANGE_POINTS:
            self.log.warning(
                f"Asian range INVALID: compressed range={range_pts:.1f}pts "
                f"< {self.config.MIN_RANGE_POINTS}pts minimum."
            )
            return AsianRange(ah, al, ah_time, al_time, valid=False)

        midpoint     = (ah + al) / 2
        premium_zone = (midpoint, ah)
        discount_zone = (al, midpoint)

        self.log.info(
            f"Asian Range VALID | AH={ah:.3f}, AL={al:.3f}, "
            f"range={range_pts:.1f}pts | "
            f"Premium={premium_zone[0]:.3f}–{premium_zone[1]:.3f} | "
            f"Discount={discount_zone[0]:.3f}–{discount_zone[1]:.3f}"
        )
        return AsianRange(
            high=ah,
            low=al,
            high_time=ah_time,
            low_time=al_time,
            premium_zone=premium_zone,
            discount_zone=discount_zone,
            valid=True,
        )

    def find_liquidity_pools(
        self, df: pd.DataFrame, asian_range: AsianRange
    ) -> Dict:
        """
        Map all relevant liquidity pools for TP target selection.

        Returns dict with keys:
          'equal_highs'  : list of cluster midpoints (stop clusters above)
          'equal_lows'   : list of cluster midpoints (stop clusters below)
          'session_high' : float — highest high in last ~24h of M15
          'session_low'  : float — lowest low in last ~24h of M15

        Args:
            df:           M15 OHLCV DataFrame.
            asian_range:  Already-validated AsianRange (for context, not filtering).
        """
        # Session high/low: last 96 M15 bars ≈ 24 hours
        session_data = df.iloc[-96:]
        session_high = float(session_data["high"].max())
        session_low  = float(session_data["low"].min())

        swing_highs = self._get_swing_prices(df, "high")
        swing_lows  = self._get_swing_prices(df, "low")

        equal_highs = self._find_clusters(swing_highs, tolerance=0.001)
        equal_lows  = self._find_clusters(swing_lows,  tolerance=0.001)

        pools = {
            "equal_highs":  equal_highs,
            "equal_lows":   equal_lows,
            "session_high": session_high,
            "session_low":  session_low,
        }

        self.log.info(
            f"Liquidity pools | session_high={session_high:.3f}, "
            f"session_low={session_low:.3f}, "
            f"equal_highs={len(equal_highs)}, "
            f"equal_lows={len(equal_lows)}"
        )
        return pools

    # ── Private helpers ───────────────────────────────────────────────────────

    def _filter_asian_session(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Return candles from the most recent Asian session.
        Falls back to the previous day if today's session has < 4 bars
        (session may not have started yet).
        """
        df = df.copy()
        # MT5 bar timestamps are UTC. Convert to Nairobi (UTC+3) before
        # comparing against the session hours stored in config.
        from datetime import timezone, timedelta
        NAIROBI_TZ   = timezone(timedelta(hours=3))
        times        = pd.to_datetime(df["time"], utc=True).dt.tz_convert(NAIROBI_TZ)
        df["_hour"]  = times.dt.hour
        df["_date"]  = times.dt.date

        def _mask_for_date(target_date):
            return (
                (df["_date"] == target_date) &
                (df["_hour"] >= self.config.ASIAN_SESSION_START) &
                (df["_hour"] <  self.config.ASIAN_SESSION_END)
            )

        dates   = sorted(df["_date"].unique())
        today   = dates[-1]
        session = df[_mask_for_date(today)].drop(columns=["_hour", "_date"])

        if len(session) < 4 and len(dates) >= 2:
            prev_day = dates[-2]
            session  = df[_mask_for_date(prev_day)].drop(columns=["_hour", "_date"])
            if len(session) >= 4:
                self.log.info(f"Using previous day Asian session ({prev_day}).")

        return session.reset_index(drop=True)

    def _count_internal_swings(self, df: pd.DataFrame, kind: str) -> int:
        """Count swing highs or lows within a session using lookback=2."""
        if len(df) < 5:
            return 0
        col   = "high" if kind == "high" else "low"
        lb    = 2
        count = 0
        for i in range(lb, len(df) - lb):
            window = df[col].iloc[i - lb: i + lb + 1]
            if kind == "high" and df[col].iloc[i] == window.max():
                count += 1
            elif kind == "low" and df[col].iloc[i] == window.min():
                count += 1
        return count

    def _get_swing_prices(self, df: pd.DataFrame, kind: str) -> List[float]:
        """Return list of all swing high or low prices from the full dataframe."""
        prices = []
        col    = "high" if kind == "high" else "low"
        lb     = self.config.SWING_LOOKBACK
        for i in range(lb, len(df) - lb):
            window = df[col].iloc[i - lb: i + lb + 1]
            if kind == "high" and df[col].iloc[i] == window.max():
                prices.append(float(df[col].iloc[i]))
            elif kind == "low" and df[col].iloc[i] == window.min():
                prices.append(float(df[col].iloc[i]))
        return prices

    def _find_clusters(self, prices: List[float], tolerance: float) -> List[float]:
        """
        Group prices within `tolerance` (fractional) of each other.
        Returns the midpoint of each cluster that has ≥ 2 members.
        These midpoints represent equal high / equal low liquidity pools.
        """
        if not prices:
            return []
        prices  = sorted(prices)
        clusters: List[List[float]] = []
        group   = [prices[0]]

        for p in prices[1:]:
            if abs(p - group[-1]) / (group[-1] + 1e-9) <= tolerance:
                group.append(p)
            else:
                if len(group) >= 2:
                    clusters.append(group)
                group = [p]
        if len(group) >= 2:
            clusters.append(group)

        return [float(np.mean(g)) for g in clusters]