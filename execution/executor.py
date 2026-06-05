"""
execution/executor.py
=====================
TradeExecutor — Module 7

Handles all MT5 order operations:
  - Send market orders with SL and TP1
  - Check for existing open positions (one-trade-per-cycle enforcement)
  - Log TP2 and TP3 as manual runner targets

This is the only module that calls MT5 order functions.
The analytical pipeline (ICTSMCSystem and all engine modules) never
touches this layer — separation is intentional and must be preserved.
"""

import logging

import MetaTrader5 as mt5

from core.config  import Config
from core.models  import TradeSignal


class TradeExecutor:
    """
    Sends market orders to MT5 and enforces the one-trade rule.
    """

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ────────────────────────────────────────────────────────────

    def has_open_position(self) -> bool:
        """
        Return True if an open position already exists for this symbol
        with the configured magic number.
        """
        positions = mt5.positions_get(symbol=self.config.SYMBOL)
        if positions is None:
            return False
        return any(p.magic == self.config.MAGIC for p in positions)

    def send_order(self, signal: TradeSignal) -> bool:
        """
        Place a market order based on a confirmed TradeSignal.
        TP1 is used as the primary exit; TP2/TP3 are logged for manual management.

        Args:
            signal: A TradeSignal with signal='BUY' or 'SELL'.

        Returns:
            True if the order was accepted by the broker, False otherwise.
        """
        if signal.signal not in ("BUY", "SELL"):
            self.log.warning(f"Cannot send order — signal is '{signal.signal}'")
            return False

        if self.has_open_position():
            self.log.warning(
                "Existing position detected — no new order (one trade per cycle)."
            )
            return False

        order_type = (
            mt5.ORDER_TYPE_BUY if signal.signal == "BUY" else mt5.ORDER_TYPE_SELL
        )

        request = {
            "action":       mt5.TRADE_ACTION_DEAL,
            "symbol":       self.config.SYMBOL,
            "volume":       signal.lot_size,
            "type":         order_type,
            "price":        signal.entry,
            "sl":           signal.stop_loss,
            "tp":           signal.tp1,
            "deviation":    self.config.SLIPPAGE,
            "magic":        self.config.MAGIC,
            "comment":      "ICT_SMC_BOT",
            "type_time":    mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        result = mt5.order_send(request)

        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            err = result.comment if result else "None"
            self.log.error(f"Order FAILED: {err}")
            return False

        self.log.info(
            f"✅ Order PLACED | {signal.signal} {signal.lot_size} lots "
            f"@ {signal.entry:.3f} | SL={signal.stop_loss:.3f}, "
            f"TP1={signal.tp1:.3f} | "
            f"TP2={signal.tp2:.3f}, TP3={signal.tp3:.3f} [manual runner targets]"
        )
        return True
