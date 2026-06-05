"""
main.py
=======
Entry point for the XAUUSD ICT / SMC trading system.

Run modes
---------
Live (signal only, no execution):
    python -m Quanter

Live (with order execution):
    Set auto_execute=True below, then: python -m Quanter

Single cycle (testing):
    Uncomment the SINGLE CYCLE block, comment out system.run().

Backtest:
    Uncomment the BACKTEST block, comment out system.run().
"""

from core.config        import Config
from core.logging_setup import setup_logging
from system             import ICTSMCSystem


def main() -> None:
    setup_logging(log_to_file=False)

    config = Config()

    # ── LIVE MODE ─────────────────────────────────────────────────────────────
    # Set auto_execute=True to send real orders.
    system = ICTSMCSystem(config, auto_execute=False)
    system.run()

    # ── SINGLE CYCLE (manual / testing) ──────────────────────────────────────
    # system = ICTSMCSystem(config, auto_execute=False)
    # if system.data_provider.connect():
    #     signal = system.run_once()
    #     print(signal)
    #     system.data_provider.disconnect()

    # ── BACKTEST MODE ─────────────────────────────────────────────────────────
    # from datetime import datetime
    # from utils.backtester import Backtester
    # bt = Backtester(config)
    # results = bt.run_backtest(
    #     start_date=datetime(2024, 1, 1),
    #     end_date=datetime(2024, 6, 1),
    # )
    # import json
    # print(json.dumps(results[:5], indent=2, default=str))


if __name__ == "__main__":
    main()
