"""
engine/displacement.py
======================
DisplacementDetector — Module 4

Valid displacement requires ALL of:
  1. At least one impulsive candle (body ≥ 60% of range) after the sweep
  2. External Break of Structure (BOS) — close beyond pre-sweep swing
  3. No deep retracement (≥ 61.8% Fib) within the displacement window
  4. FVG detection (optional marker, recorded if present)
"""

import logging
import pandas as pd
from typing import Optional, Tuple

from core.config import Config
from core.models import Sweep, Displacement


class DisplacementDetector:
    """
    Validates an impulsive displacement move following a confirmed liquidity sweep.
    Operates on M5 data.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def detect_displacement(self, df: pd.DataFrame, sweep: Sweep) -> Displacement:
        """
        Scan bars immediately after the sweep for a valid displacement move.

        Args:
            df:    M5 OHLCV DataFrame.
            sweep: Confirmed Sweep object (valid=True required).

        Returns:
            Displacement with valid=True if all rules pass, False otherwise.
        """
        if not sweep.valid:
            return Displacement("none", 0.0, 0.0, valid=False)

        start = sweep.sweep_bar_index + 1
        end   = min(start + self.config.DISPLACEMENT_BARS + 5, len(df))
        post  = df.iloc[start:end].reset_index(drop=True)

        if len(post) < 2:
            self.log.warning("Not enough bars after sweep for displacement check.")
            return Displacement("none", 0.0, 0.0, valid=False)

        direction = sweep.direction
        origin    = sweep.swept_level

        # ── 1. Impulsive candle check ─────────────────────────────────────────
        impulsive_count = 0
        for _, row in post.iterrows():
            body = abs(row["close"] - row["open"])
            rng  = row["high"] - row["low"]
            if rng > 0 and (body / rng) >= self.config.DISPLACEMENT_BODY_RATIO:
                impulsive_count += 1

        if impulsive_count < 1:
            self.log.info("❌ Displacement INVALID: no impulsive candles found after sweep.")
            return Displacement(direction, origin, 0.0, valid=False)

        # ── 2. External BOS ───────────────────────────────────────────────────
        if direction == "bullish":
            pre_sweep_high = df.iloc[max(0, sweep.sweep_bar_index - 20): sweep.sweep_bar_index]["high"].max()
            bos_confirmed  = post["close"].max() > pre_sweep_high
        else:
            pre_sweep_low = df.iloc[max(0, sweep.sweep_bar_index - 20): sweep.sweep_bar_index]["low"].min()
            bos_confirmed = post["close"].min() < pre_sweep_low

        if not bos_confirmed:
            self.log.info("❌ Displacement INVALID: no external BOS confirmed after sweep.")
            return Displacement(direction, origin, 0.0, valid=False)

        # ── 3. End price of displacement ──────────────────────────────────────
        end_price = post["high"].max() if direction == "bullish" else post["low"].min()

        # ── 4. Deep retracement check (Fib 61.8%) ────────────────────────────
        displacement_range = abs(end_price - origin)
        if direction == "bullish":
            retrace_ratio = (end_price - post["low"].min()) / (displacement_range + 1e-9)
        else:
            retrace_ratio = (post["high"].max() - end_price) / (displacement_range + 1e-9)

        if retrace_ratio >= self.config.DEEP_RETRACE_RATIO:
            self.log.info(
                f"❌ Displacement INVALID: deep retracement "
                f"({retrace_ratio:.3f} ≥ {self.config.DEEP_RETRACE_RATIO})."
            )
            return Displacement(direction, origin, end_price, valid=False)

        # ── 5. FVG detection (optional) ───────────────────────────────────────
        fvg_high, fvg_low, has_fvg = self._detect_fvg(post, direction)

        self.log.info(
            f"✅ Displacement VALID | dir={direction}, origin={origin:.3f}, "
            f"end={end_price:.3f}, BOS=True, FVG={has_fvg}, "
            f"retrace_ratio={retrace_ratio:.3f}"
        )
        return Displacement(
            direction=direction,
            origin_price=origin,
            end_price=end_price,
            fvg_high=fvg_high,
            fvg_low=fvg_low,
            has_fvg=has_fvg,
            valid=True,
        )

    # ── Private helpers ───────────────────────────────────────────────────────

    def _detect_fvg(
        self, df: pd.DataFrame, direction: str
    ) -> Tuple[Optional[float], Optional[float], bool]:
        """
        Fair Value Gap: 3-candle pattern.
        Bullish FVG: candle[0].high < candle[2].low (gap above candle 0).
        Bearish FVG: candle[0].low > candle[2].high (gap below candle 0).
        Returns (fvg_high, fvg_low, has_fvg).
        """
        for i in range(len(df) - 2):
            c0, c1, c2 = df.iloc[i], df.iloc[i + 1], df.iloc[i + 2]
            if direction == "bullish":
                gap = c2["low"] - c0["high"]
                if gap >= self.config.FVG_MIN_GAP:
                    self.log.info(f"FVG detected (bullish): {c0['high']:.3f} – {c2['low']:.3f}")
                    return c2["low"], c0["high"], True
            else:
                gap = c0["low"] - c2["high"]
                if gap >= self.config.FVG_MIN_GAP:
                    self.log.info(f"FVG detected (bearish): {c2['high']:.3f} – {c0['low']:.3f}")
                    return c0["low"], c2["high"], True
        return None, None, False
