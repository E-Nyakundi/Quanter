"""
core/models.py
==============
Shared data structures (dataclasses) used across all modules.
Every module communicates through these typed objects.
All carry a `valid` boolean flag so pipeline gates are explicit.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Tuple


@dataclass
class SwingPoint:
    """A detected external swing high or low."""
    index: int
    price: float
    kind:  str          # 'high' or 'low'
    time:  datetime


@dataclass
class AsianRange:
    """
    The Asian session high/low range with derived zones.
    valid=False means the range did not meet structural requirements
    and no trade should proceed.
    """
    high:          float
    low:           float
    high_time:     datetime
    low_time:      datetime
    premium_zone:  Tuple[float, float] = field(default_factory=tuple)  # Upper half
    discount_zone: Tuple[float, float] = field(default_factory=tuple)  # Lower half
    valid:         bool = False


@dataclass
class Sweep:
    """
    A validated liquidity sweep of the Asian High or Low.
    direction = 'bullish' means the Asian LOW was swept (price swept stops below).
    direction = 'bearish' means the Asian HIGH was swept (price swept stops above).
    """
    direction:       str    # 'bullish', 'bearish', or 'none'
    swept_level:     float
    sweep_bar_index: int
    rejection:       bool
    valid:           bool = False


@dataclass
class Displacement:
    """
    A validated impulsive displacement move following a sweep.
    Contains FVG bounds if a Fair Value Gap was detected within the move.
    """
    direction:    str            # 'bullish' or 'bearish'
    origin_price: float          # The swept level (displacement start)
    end_price:    float          # Furthest point of the displacement move
    fvg_high:     Optional[float] = None
    fvg_low:      Optional[float] = None
    has_fvg:      bool = False
    valid:        bool = False


@dataclass
class OrderBlock:
    """
    The last opposing candle before the displacement move.
    This represents the source of institutional order flow.
    """
    direction: str    # 'bullish' or 'bearish'
    high:      float
    low:       float
    index:     int
    valid:     bool = False


@dataclass
class TradeSignal:
    """
    Final output of one analysis cycle.
    signal = 'BUY' | 'SELL' | 'NO TRADE'
    """
    signal:    str                    # 'BUY', 'SELL', 'NO TRADE'
    reason:    str                    # Human-readable explanation
    entry:     Optional[float] = None
    stop_loss: Optional[float] = None
    tp1:       Optional[float] = None # Internal liquidity target
    tp2:       Optional[float] = None # Session liquidity target
    tp3:       Optional[float] = None # HTF liquidity runner
    lot_size:  Optional[float] = None