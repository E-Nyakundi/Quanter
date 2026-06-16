"""
engine/entry.py
===============
EntryEngine — Module 5

Entry is ONLY valid when ALL of the following are true:
  1. HTF bias aligns with displacement direction
  2. Current price has retraced into the Order Block OR the FVG zone
  3. LTF (M1) confirms with a micro-BOS or rejection wick

Entry is taken on confirmation, never on first touch.
"""

import logging
import pandas as pd
from typing import Tuple

from core.config import Config
from core.models import Displacement, OrderBlock


class EntryEngine:
    """
    Locates the Order Block and validates the full entry condition set.
    Operates on M5 (entry zone) and M1 (LTF confirmation) data.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def find_order_block(
        self, df: pd.DataFrame, displacement: Displacement
    ) -> OrderBlock:
        """
        The Order Block is the last opposing candle before the displacement move.

        Bullish displacement → last bearish (open > close) candle before the move.
        Bearish displacement → last bullish (close > open) candle before the move.

        Args:
            df:           M5 OHLCV DataFrame.
            displacement: Validated Displacement object.

        Returns:
            OrderBlock (valid=True if found, False if none located).
        """
        if not displacement.valid:
            return OrderBlock("none", 0.0, 0.0, -1, valid=False)

        direction  = displacement.direction
        search_df  = df.iloc[-self.config.OB_LOOKBACK:].reset_index(drop=True)

        ob_idx  = None
        ob_high = None
        ob_low  = None

        if direction == "bullish":
            for i in range(len(search_df) - 1, -1, -1):
                row = search_df.iloc[i]
                if row["open"] > row["close"]:   # Bearish candle
                    ob_idx, ob_high, ob_low = i, float(row["high"]), float(row["low"])
                    break
        else:
            for i in range(len(search_df) - 1, -1, -1):
                row = search_df.iloc[i]
                if row["close"] > row["open"]:   # Bullish candle
                    ob_idx, ob_high, ob_low = i, float(row["high"]), float(row["low"])
                    break

        if ob_idx is None:
            self.log.info("No valid Order Block found in lookback window.")
            return OrderBlock(direction, 0.0, 0.0, -1, valid=False)

        self.log.info(
            f"Order Block found | dir={direction}, "
            f"high={ob_high:.3f}, low={ob_low:.3f}, bar={ob_idx}"
        )
        return OrderBlock(direction, ob_high, ob_low, ob_idx, valid=True)

    def validate_entry(
        self,
        df_entry: pd.DataFrame,
        df_ltf:   pd.DataFrame,
        displacement: Displacement,
        order_block:  OrderBlock,
        htf_bias: str,
    ) -> Tuple[bool, str, float]:
        """
        Full entry validation gate.

        Args:
            df_entry:     M5 DataFrame (for current price).
            df_ltf:       M1 DataFrame (for LTF confirmation).
            displacement: Validated Displacement.
            order_block:  Located OrderBlock.
            htf_bias:     'bullish' or 'bearish' from HTF regime.

        Returns:
            (is_valid: bool, reason: str, entry_price: float)
        """
        if not displacement.valid:
            return False, "Displacement not valid", 0.0

        direction     = displacement.direction
        current_price = float(df_entry["close"].iloc[-1])

        # ── 1. HTF bias alignment ─────────────────────────────────────────────
        if direction == "bullish" and htf_bias != "bullish":
            return False, f"HTF bias '{htf_bias}' does not align with bullish displacement", 0.0
        if direction == "bearish" and htf_bias != "bearish":
            return False, f"HTF bias '{htf_bias}' does not align with bearish displacement", 0.0

        # ── 2. Price in OB or FVG zone ────────────────────────────────────────
        in_ob  = (
            order_block.valid
            and order_block.low <= current_price <= order_block.high
        )
        in_fvg = (
            displacement.has_fvg
            and displacement.fvg_high is not None
            and displacement.fvg_low  is not None
            and displacement.fvg_low  <= current_price <= displacement.fvg_high
        )

        if not in_ob and not in_fvg:
            self.log.info(
                f"Price {current_price:.3f} not in OB "
                f"[{order_block.low:.3f}–{order_block.high:.3f}] "
                f"or FVG [{displacement.fvg_low}–{displacement.fvg_high}]"
            )
            return False, "Price not in OB or FVG zone", 0.0

        zone = "OB" if in_ob else "FVG"

        # ── 3. LTF confirmation ───────────────────────────────────────────────
        ltf_ok, ltf_reason = self._ltf_confirmation(df_ltf, direction)
        if not ltf_ok:
            return False, f"LTF confirmation failed: {ltf_reason}", 0.0

        entry_price = current_price
        self.log.info(
            f"✅ Entry VALID | dir={direction}, zone={zone}, "
            f"LTF={ltf_reason}, entry={entry_price:.3f}"
        )
        return True, f"Entry confirmed from {zone} | LTF: {ltf_reason}", entry_price

    # ── Private helpers ───────────────────────────────────────────────────────

    def _ltf_confirmation(
        self, df_ltf: pd.DataFrame, direction: str
    ) -> Tuple[bool, str]:
        """
        M1 LTF confirmation via either:
          a) Micro-BOS: last close breaks beyond the candle 3 bars ago.
          b) Rejection wick: large wick on the last candle with opposing close.

        Scans the last LTF_CONFIRM_BARS candles.
        """
        recent = df_ltf.iloc[-self.config.LTF_CONFIRM_BARS:].reset_index(drop=True)
        n      = len(recent)

        if n < 4:
            return False, "Insufficient LTF data"

        last = recent.iloc[-1]
        body     = abs(float(last["close"]) - float(last["open"]))

        if direction == "bullish":
            # Micro-BOS: close exceeds the high from 3 bars back
            if float(recent["close"].iloc[-1]) > float(recent["high"].iloc[-3]):
                return True, "LTF micro bullish BOS"
            # Rejection wick: large lower shadow, bullish close
            wick_low = float(min(last["open"], last["close"])) - float(last["low"])
            if wick_low > body and float(last["close"]) > float(last["open"]):
                return True, "LTF bullish rejection wick"
        else:
            # Micro-BOS: close drops below the low from 3 bars back
            if float(recent["close"].iloc[-1]) < float(recent["low"].iloc[-3]):
                return True, "LTF micro bearish BOS"
            # Rejection wick: large upper shadow, bearish close
            wick_high = float(last["high"]) - float(max(last["open"], last["close"]))
            if wick_high > body and float(last["close"]) < float(last["open"]):
                return True, "LTF bearish rejection wick"

        return False, "No LTF confirmation signal"
