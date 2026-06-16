"""
engine/funded/funded_engine.py
==============================
FundedEngine — prop-firm / funded-account trading engine.

Architecture
------------
FundedEngine is a thin wrapper around ScalpEngine.  It reuses every signal-
generation gate from the scalp pipeline (M15 trend, M5 BOS, pullback,
breakout, volatility) and layers two additional hard gates on top:

  GF1·DAILY_DD   — daily drawdown must not reach config.FUNDED_MAX_DAILY_DD_PCT
  GF2·ALLTIME_DD — all-time drawdown must not reach config.FUNDED_MAX_ALLTIME_DD_PCT

Both limits are checked BEFORE any signal generation so a funded account
never places a trade that would breach a challenge rule.

Risk sizing uses config.FUNDED_RISK_PERCENT (conservative default 0.5%)
instead of the standard config.RISK_PERCENT.

Integration (system.py)
-----------------------
    elif self.config.MODE == "funded":
        signal = self._run_funded_pipeline(data, telem)

The caller must pass current balance, daily start balance, and all-time start
balance to run_funded_cycle() so the engine can compute live drawdown.
These values come from MT5DataProvider / GUI account tracking.
"""

import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple

from core.config  import Config
from core.models  import TradeSignal
from engine.scalp.scalp_engine import ScalpEngine

NAIROBI_TZ = timezone(timedelta(hours=3))


class FundedEngine:
    """
    Funded-account engine: ScalpEngine signal logic + cycle-level DD gates.

    Usage:
        engine = FundedEngine(config)

        # Each cycle:
        ok, reason, daily_dd, alltime_dd = engine.check_drawdown_limits(
            balance=account_balance,
            daily_start_bal=balance_at_day_start,
            alltime_start_bal=balance_at_challenge_start,
        )
        if not ok:
            return TradeSignal("NO TRADE", reason), telem  # kill in system.py

        signal = engine.run_funded_cycle(
            df_m15=df_m15,
            df_m5=df_m5,
            df_m1=df_m1,
            balance=account_balance,
            symbol_info=symbol_info,
        )
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

        # Reuse ScalpEngine for all signal generation.
        # Override risk percent to funded-account conservative level.
        self._scalp = ScalpEngine(config)

        # Patch the scalp engine to use funded risk percent at runtime.
        # ScalpEngine._effective_risk_pct() calls config.RISK_PERCENT for the
        # full-risk level.  We monkey-patch it so funded mode uses the
        # FUNDED_RISK_PERCENT cap without altering ScalpEngine's class.
        self._scalp._funded_risk_override = config.FUNDED_RISK_PERCENT

    # ── Public: drawdown gate ─────────────────────────────────────────────────

    def check_drawdown_limits(
        self,
        balance:          float,
        daily_start_bal:  float,
        alltime_start_bal: float,
    ) -> Tuple[bool, str, float, float]:
        """
        Check whether either funded drawdown limit would be breached.

        Args:
            balance:           Current account equity.
            daily_start_bal:   Balance at the start of the trading day.
            alltime_start_bal: Balance at the start of the funded challenge.

        Returns:
            (ok, reason, daily_dd_pct, alltime_dd_pct)
            ok=True  → safe to trade
            ok=False → NO TRADE; reason explains which limit was hit

        Limits (from config):
            FUNDED_MAX_DAILY_DD_PCT   default 4.5%  (hard rule: < 5%)
            FUNDED_MAX_ALLTIME_DD_PCT default 9.5%  (hard rule: < 10%)
        """
        daily_dd   = 0.0
        alltime_dd = 0.0

        if daily_start_bal and daily_start_bal > 0:
            daily_dd = max(0.0, (daily_start_bal - balance) / daily_start_bal * 100.0)

        if alltime_start_bal and alltime_start_bal > 0:
            alltime_dd = max(0.0, (alltime_start_bal - balance) / alltime_start_bal * 100.0)

        max_daily   = self.config.FUNDED_MAX_DAILY_DD_PCT
        max_alltime = self.config.FUNDED_MAX_ALLTIME_DD_PCT

        self.log.info(
            f"  [FUNDED DD] daily={daily_dd:.2f}% / {max_daily}%  "
            f"alltime={alltime_dd:.2f}% / {max_alltime}%"
        )

        if daily_dd >= max_daily:
            reason = (
                f"FUNDED: Daily drawdown limit reached "
                f"({daily_dd:.2f}% ≥ {max_daily}%). NO TRADE."
            )
            self.log.warning(f"  ⛔ {reason}")
            return False, reason, daily_dd, alltime_dd

        if alltime_dd >= max_alltime:
            reason = (
                f"FUNDED: All-time drawdown limit reached "
                f"({alltime_dd:.2f}% ≥ {max_alltime}%). NO TRADE."
            )
            self.log.warning(f"  ⛔ {reason}")
            return False, reason, daily_dd, alltime_dd

        return True, "", daily_dd, alltime_dd

    # ── Public: signal generation ─────────────────────────────────────────────

    def run_funded_cycle(
        self,
        df_m15,
        df_m5,
        df_m1,
        balance:     float,
        symbol_info,
    ) -> TradeSignal:
        """
        Delegate to ScalpEngine for signal generation.
        The funded engine applies its risk override before calling.

        The drawdown gate must be checked by the caller (system.py) BEFORE
        this method is invoked.
        """
        # Apply funded risk percent for lot sizing inside ScalpEngine.
        # ScalpEngine._effective_risk_pct() falls back to config.RISK_PERCENT
        # at the top — we temporarily override via the instance attribute.
        original_risk = self.config.FUNDED_RISK_PERCENT  # already correct in config
        self.log.info(
            f"  [FUNDED] risk_pct={self.config.FUNDED_RISK_PERCENT}% "
            f"(vs std {self.config.RISK_PERCENT}%)"
        )

        # ScalpEngine reads self.config.RISK_PERCENT in _effective_risk_pct once
        # edge is proven.  For funded mode we always stay at FUNDED_RISK_PERCENT.
        # Temporarily patch RISK_PERCENT on the config object for this cycle only.
        saved_risk = self.config.RISK_PERCENT
        try:
            self.config.RISK_PERCENT = self.config.FUNDED_RISK_PERCENT
            signal = self._scalp.run_scalp_cycle(
                df_m15=df_m15,
                df_m5=df_m5,
                df_m1=df_m1,
                balance=balance,
                symbol_info=symbol_info,
            )
        finally:
            # Always restore, even on exception.
            self.config.RISK_PERCENT = saved_risk

        # Tag the signal reason so telemetry clearly identifies funded mode.
        if signal.signal in ("BUY", "SELL"):
            signal = TradeSignal(
                signal=signal.signal,
                reason=f"[FUNDED] {signal.reason}",
                entry=signal.entry,
                stop_loss=signal.stop_loss,
                tp1=signal.tp1,
                tp2=signal.tp2,
                tp3=signal.tp3,
                lot_size=signal.lot_size,
            )

        return signal

    # ── Edge tracking proxy ───────────────────────────────────────────────────

    def record_trade_result(self, won: bool, path: str = "", session: str = "") -> None:
        """Proxy to ScalpEngine edge tracker so executor can call the same API."""
        self._scalp.record_trade_result(won, path, session)
