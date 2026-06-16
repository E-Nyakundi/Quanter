"""
engine/risk.py
==============
RiskManager — Module 6

Responsibilities:
  - Stop loss: placed beyond the displacement origin with a small buffer
  - TP1: nearest internal liquidity pool (equal highs/lows) above/below entry
  - TP2: session high/low
  - TP3: HTF swing liquidity or R-multiple runner fallback
  - Position size: fixed fractional risk (clamped to 0.5–1.0%)
"""

import logging
from typing import Dict, List, Tuple

from core.config import Config
from core.models import Displacement


class RiskManager:
    """
    Calculates SL, TP targets, and lot size for a confirmed trade signal.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def calculate_sl(
        self,
        direction:    str,
        displacement: Displacement,
        buffer_pct:   float = 0.001,
    ) -> float:
        """
        Stop loss placed just beyond the swept level (displacement origin).

        Bullish trade: SL below origin by buffer_pct.
        Bearish trade: SL above origin by buffer_pct.

        Args:
            direction:    'bullish' or 'bearish'.
            displacement: Validated Displacement object.
            buffer_pct:   Fractional buffer beyond origin (default 0.1%).

        Returns:
            Stop loss price, rounded to 3 decimal places.
        """
        origin = displacement.origin_price
        if direction == "bullish":
            sl = origin * (1.0 - buffer_pct)
        else:
            sl = origin * (1.0 + buffer_pct)

        self.log.info(
            f"Stop loss | origin={origin:.3f}, dir={direction}, SL={sl:.3f}"
        )
        return round(sl, 3)

    def calculate_tps(
        self,
        direction:       str,
        entry:           float,
        sl:              float,
        liquidity_pools: Dict,
        htf_swings:      List[float],
    ) -> Tuple[float, float, float]:
        """
        Liquidity-based take profit levels.

        TP1 — nearest equal high/low cluster beyond entry (fallback: 1.5R).
        TP2 — session high/low (fallback: 3.0R).
        TP3 — nearest HTF swing beyond TP2 (fallback: 5.0R).

        Args:
            direction:       'bullish' or 'bearish'.
            entry:           Entry price.
            sl:              Stop loss price.
            liquidity_pools: Dict from LiquidityDetector.find_liquidity_pools().
            htf_swings:      List of H4 swing prices.

        Returns:
            (tp1, tp2, tp3) as floats rounded to 3 decimal places.
        """
        sl_dist   = abs(entry - sl)
        tp1_ratio = entry + sl_dist * self.config.TP1_RATIO
        tp2_ratio = entry + sl_dist * self.config.TP2_RATIO
        tp3_ratio = entry + sl_dist * self.config.TP3_RATIO

        if direction == "bullish":
            eq_highs     = sorted(
                [p for p in liquidity_pools.get("equal_highs", []) if p > entry]
            )
            tp1          = eq_highs[0] if eq_highs else tp1_ratio
            tp1          = tp1 if tp1 > entry else tp1_ratio

            session_high = liquidity_pools.get("session_high")
            tp2          = session_high if (session_high and session_high > tp1) else tp2_ratio

            htf_above    = sorted([p for p in htf_swings if p > tp2])
            tp3          = htf_above[0] if htf_above else tp3_ratio
            tp3          = tp3 if tp3 > tp2 else tp3_ratio

        else:
            tp1_ratio = entry - sl_dist * self.config.TP1_RATIO
            tp2_ratio = entry - sl_dist * self.config.TP2_RATIO
            tp3_ratio = entry - sl_dist * self.config.TP3_RATIO

            eq_lows     = sorted(
                [p for p in liquidity_pools.get("equal_lows", []) if p < entry],
                reverse=True,
            )
            tp1         = eq_lows[0] if eq_lows else tp1_ratio
            tp1         = tp1 if tp1 < entry else tp1_ratio

            session_low = liquidity_pools.get("session_low")
            tp2         = session_low if (session_low and session_low < tp1) else tp2_ratio

            htf_below   = sorted([p for p in htf_swings if p < tp2], reverse=True)
            tp3         = htf_below[0] if htf_below else tp3_ratio
            tp3         = tp3 if tp3 < tp2 else tp3_ratio

        self.log.info(
            f"TPs | dir={direction}, entry={entry:.3f}, SL={sl:.3f} → "
            f"TP1={tp1:.3f}, TP2={tp2:.3f}, TP3={tp3:.3f}"
        )
        return round(tp1, 3), round(tp2, 3), round(tp3, 3)

    def calculate_lot_size(
        self,
        account_balance: float,
        entry:           float,
        sl:              float,
        symbol_info,
    ) -> float:
        """
        Tiered fixed-fractional position sizing with hard dollar cap.

        Risk tier:
          balance < $500   → 0.25 % (micro-account protection)
          balance < $2 000 → 0.50 %
          balance >= $2 000 → config.RISK_PERCENT (default 0.75 %)

        An absolute dollar cap (MAX_RISK_USD) prevents outsized risk at
        any balance level — the effective risk is the lesser of the
        percentage-based amount and the hard cap.

        lot_size = risk_amount / (sl_distance_in_points × point_value_per_lot)

        Args:
            account_balance: Current account equity/balance.
            entry:           Entry price.
            sl:              Stop loss price.
            symbol_info:     MT5 symbol_info object.

        Returns:
            Lot size as a float.
        """
        # ── Tiered risk percentage ─────────────────────────────────────────
        if account_balance < 500:
            risk_pct = 0.25
        elif account_balance < 2_000:
            risk_pct = 0.50
        else:
            risk_pct = self.config.RISK_PERCENT

        pct_risk_amount = account_balance * (risk_pct / 100.0)

        # ── Absolute dollar cap — never risk more than MAX_RISK_USD ───────
        max_risk_usd    = getattr(self.config, "MAX_RISK_USD", 20.0)
        risk_amount     = min(pct_risk_amount, max_risk_usd)

        sl_distance     = abs(entry - sl)
        point           = symbol_info.point
        tick_value      = symbol_info.trade_tick_value
        tick_size       = symbol_info.trade_tick_size
        value_per_point = (tick_value / tick_size) * point

        if value_per_point == 0 or sl_distance == 0:
            return symbol_info.volume_min

        raw_lots = risk_amount / (sl_distance / point * value_per_point)
        lot_step = symbol_info.volume_step
        lots     = round(raw_lots / lot_step) * lot_step

        # Scalp mode: hard cap at SCALP_MAX_LOTS
        vol_max = (
            self.config.SCALP_MAX_LOTS
            if self.config.MODE == "scalp"
            else symbol_info.volume_max
        )
        lots = max(symbol_info.volume_min, min(lots, vol_max))

        self.log.info(
            f"Lot size: {lots:.2f} | balance={account_balance:.2f}, "
            f"risk_pct={risk_pct:.2f}%, risk_amount={risk_amount:.2f} "
            f"(cap=${max_risk_usd}), SL_dist={sl_distance:.3f}"
        )
        return lots