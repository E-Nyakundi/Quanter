"""
execution/data_provider.py
==========================
MT5DataProvider — all MT5 connectivity and OHLCV data retrieval.

BROKER SYMBOL RESOLUTION
-------------------------
active_profile().resolve_symbol("XAUUSD") converts the canonical name to
the broker-specific name before every MT5 call:
  Pepperstone  →  XAUUSD    (no suffix)
  Exness       →  XAUUSDm   (suffix "m")

SYMBOL SUBSCRIPTION
--------------------
MT5 returns "Terminal: Call failed" (-1) when a symbol is not visible in
Market Watch.  connect() calls _ensure_symbol_visible() which calls
mt5.symbol_select(symbol, True) to subscribe it automatically.

TERMINAL PATH
-------------
If the saved terminal path does not exist on disk, connect() falls back to
auto-detect (mt5.initialize() with no arguments) so a bad saved path never
blocks startup.
"""

import logging
import os
import time
import pandas as pd
from typing import Dict, Optional

import MetaTrader5 as mt5

from core.config import Config
from core.broker_profiles import active_profile


class MT5DataProvider:

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _broker_symbol(self) -> str:
        """Return broker-specific symbol name (e.g. XAUUSDm for Exness)."""
        return active_profile().resolve_symbol(self.config.SYMBOL)

    def _ensure_symbol_visible(self, symbol: str) -> bool:
        """
        Subscribe *symbol* in Market Watch if it isn't already visible.
        MT5 returns 'Terminal: Call failed' on data requests for hidden symbols.

        Auto-suffix correction: if *symbol* is not found in the terminal at all,
        this method queries every available gold/XAU symbol, finds the one that
        matches the canonical root (e.g. 'XAUUSD') with a different suffix, patches
        the active broker profile in-memory, persists the corrected suffix to
        broker_paths.json, and continues — no manual intervention required.

        Returns True when the symbol is ready to use.
        """
        info = mt5.symbol_info(symbol)

        if info is None:
            # ── Auto-detect the correct suffix ────────────────────────────────
            all_symbols = mt5.symbols_get()
            available   = [s.name for s in all_symbols] if all_symbols else []

            profile   = active_profile()
            canonical = self.config.SYMBOL  # e.g. "XAUUSD"

            detected_suffix = profile.auto_detect_suffix(canonical, available)

            if detected_suffix is not None:
                old_suffix = profile.symbol_suffix
                profile.symbol_suffix = detected_suffix
                corrected  = profile.resolve_symbol(canonical)

                self.log.warning(
                    f"Symbol '{symbol}' not found. "
                    f"Auto-detected suffix '{detected_suffix}' → using '{corrected}'. "
                    f"(was: '{old_suffix}')"
                )

                # Persist the fix so it survives restart
                from core.broker_profiles import save_overrides
                save_overrides()

                # Re-run the check with the corrected symbol name
                symbol = corrected
                info   = mt5.symbol_info(symbol)

            if info is None:
                # Still not found even after auto-detect — log all gold symbols
                # so the user can fix it manually if the broker uses an unusual name.
                gold = [s for s in available
                        if "XAU" in s.upper() or "GOLD" in s.upper()]
                self.log.error(
                    f"Symbol '{symbol}' not found in this terminal even after "
                    f"auto-detect. Available gold/XAU symbols: {gold}. "
                    f"Open the broker switcher (⚡ button) and set the suffix manually."
                )
                return False

        if not info.visible:
            self.log.info(f"'{symbol}' not in Market Watch — subscribing…")
            if not mt5.symbol_select(symbol, True):
                self.log.error(
                    f"symbol_select('{symbol}', True) failed: {mt5.last_error()}"
                )
                return False
            time.sleep(2)   # let the terminal load historical bars
            self.log.info(f"'{symbol}' subscribed.")

        return True

    # ── Connection ────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        """
        Connect to the correct MT5 terminal and subscribe the active symbol.

        Path handling:
          - If broker profile has a terminal_path AND that file exists  → use it
          - If the path is set but the file is missing  → warn and auto-detect
          - If no path is set  → auto-detect (connects to the running terminal)
        """
        profile = active_profile()
        symbol  = self._broker_symbol()

        # ── Resolve terminal path ──────────────────────────────────────────────
        path    = profile.terminal_path
        kwargs  = {}

        if path:
            if os.path.isfile(path):
                kwargs["path"] = path
                self.log.info(f"Using terminal path: {path}")
            else:
                self.log.warning(
                    f"Saved terminal path not found: '{path}'\n"
                    f"  → Falling back to auto-detect (currently running MT5 terminal).\n"
                    f"  → Open the broker switcher, click Browse to set the correct path, "
                    f"then Apply & Save."
                )
        else:
            self.log.info("No terminal path set — auto-detecting running MT5 terminal.")

        self.log.info(
            f"mt5.initialize()  broker={profile.name}  symbol={symbol}"
        )

        if not mt5.initialize(**kwargs):
            err = mt5.last_error()
            self.log.error(
                f"mt5.initialize() failed: {err}\n"
                f"  Make sure the MT5 terminal for {profile.name} is running."
            )
            return False

        info = mt5.terminal_info()
        self.log.info(
            f"MT5 connected | build={info.build}  "
            f"company={info.company}  "
            f"broker_profile={profile.name}"
        )

        if not self._ensure_symbol_visible(symbol):
            return False

        self.diagnose_symbol()
        return True

    def disconnect(self) -> None:
        mt5.shutdown()
        self.log.info("MT5 disconnected.")

    # ── OHLCV data ────────────────────────────────────────────────────────────

    def get_ohlcv(self, timeframe: int, count: int) -> Optional[pd.DataFrame]:
        symbol = self._broker_symbol()
        rates  = mt5.copy_rates_from_pos(symbol, timeframe, 0, count)

        if rates is None or len(rates) == 0:
            err = mt5.last_error()
            self.log.error(
                f"Failed to fetch '{symbol}'  TF={timeframe}  error={err}"
            )
            # 'Terminal: Call failed' (-1) usually means symbol unsubscribed
            if err[0] == -1:
                self.log.info(f"Re-subscribing '{symbol}' and retrying once…")
                self._ensure_symbol_visible(symbol)
                rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, count)
                if rates is None or len(rates) == 0:
                    self.log.error(
                        f"Retry failed: '{symbol}' TF={timeframe}: {mt5.last_error()}"
                    )
                    return None

        df         = pd.DataFrame(rates)
        # FIX [UTC-1]: Attach UTC timezone so session-gate comparisons are
        # always correct regardless of the system clock timezone.
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        return df

    def get_all_timeframes(self) -> Dict[str, Optional[pd.DataFrame]]:
        return {
            "M1":  self.get_ohlcv(self.config.TF_LTF,   self.config.BARS_LTF),
            "M5":  self.get_ohlcv(self.config.TF_ENTRY,  self.config.BARS_ENTRY),
            "M15": self.get_ohlcv(self.config.TF_ASIAN,  self.config.BARS_ASIAN),
            "H1":  self.get_ohlcv(self.config.TF_MID,    self.config.BARS_MID),
            "H4":  self.get_ohlcv(self.config.TF_HTF,    self.config.BARS_HTF),
        }

    # ── Account info ──────────────────────────────────────────────────────────

    def get_account_balance(self) -> float:
        info = mt5.account_info()
        return float(info.balance) if info else 0.0

    def get_symbol_info(self):
        return mt5.symbol_info(self._broker_symbol())

    # ── Diagnostics ───────────────────────────────────────────────────────────

    def diagnose_symbol(self) -> None:
        """
        Log every gold/XAU symbol available in this terminal.
        Called after connect() completes (suffix may already have been auto-corrected).
        """
        all_symbols = mt5.symbols_get()
        if not all_symbols:
            self.log.info("diagnose_symbol: no symbols returned from terminal")
            return

        gold_symbols = [
            s.name for s in all_symbols
            if "XAU" in s.name.upper() or "GOLD" in s.name.upper()
        ]
        wanted = self._broker_symbol()
        status = "✓ FOUND" if wanted in gold_symbols else "✗ NOT FOUND"
        self.log.info(
            f"Gold symbols in terminal: {gold_symbols}  |  "
            f"'{wanted}' → {status}"
        )
