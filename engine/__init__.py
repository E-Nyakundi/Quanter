"""
engine/__init__.py
==================
Re-exports all engine components for backward compatibility.

Internal layout:
  engine/scalp/   — ScalpEngine, BayesianGateFilter
  engine/swing/   — MarketStructureEngine, LiquidityDetector, SweepDetector,
                    DisplacementDetector, EntryEngine
  engine/funded/  — FundedEngine
  engine/shared/  — RiskManager

Any code that previously imported from `engine.xyz` directly still works.
"""

from engine.swing.market_structure  import MarketStructureEngine
from engine.swing.liquidity         import LiquidityDetector
from engine.swing.sweep             import SweepDetector
from engine.swing.displacement      import DisplacementDetector
from engine.swing.entry             import EntryEngine
from engine.shared.risk             import RiskManager
from engine.scalp.scalp_engine      import ScalpEngine
from engine.scalp.bayes_filter      import BayesianGateFilter
from engine.funded.funded_engine    import FundedEngine

__all__ = [
    "MarketStructureEngine",
    "LiquidityDetector",
    "SweepDetector",
    "DisplacementDetector",
    "EntryEngine",
    "RiskManager",
    "ScalpEngine",
    "BayesianGateFilter",
    "FundedEngine",
]
