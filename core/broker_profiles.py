"""
core/broker_profiles.py
=======================
Multi-broker profile registry for Quanter.

HOW SYMBOL SUFFIX WORKS
-----------------------
  Pepperstone  →  XAUUSD, EURUSD   (no suffix)
  Exness       →  XAUUSDm, EURUSDm (lowercase 'm' suffix)

  active_profile().resolve_symbol("XAUUSD")  →  "XAUUSDm"  on Exness
                                             →  "XAUUSD"   on Pepperstone

  MT5DataProvider calls this automatically before every data fetch and
  every order — you never touch symbol names manually.

PERSISTENCE
-----------
  broker_paths.json  (lives in core/)  stores:
    - active_broker   ← which broker is selected
    - terminal paths  ← where each MT5 .exe lives
    - symbol suffixes ← in case you need to override

  "Apply & Save" in the GUI writes this file.  On next launch the last-used
  broker is restored automatically — no CLI args needed.

DUAL INSTANCES
--------------
  launch_pepperstone.bat   →  python gui.py --broker pepperstone
  launch_exness.bat        →  python gui.py --broker exness

  --broker overrides the saved active_broker for that process only.
  Both processes share broker_paths.json for paths/suffixes, but each
  has its own in-memory active broker.
"""

import json
import os
import sys
from dataclasses import dataclass
from typing import Optional, Dict


@dataclass
class BrokerProfile:
    key:           str
    name:          str
    terminal_path: Optional[str]
    symbol_suffix: str
    symbol_prefix: str
    description:   str
    color:         str

    def resolve_symbol(self, canonical: str) -> str:
        """XAUUSD  →  XAUUSDm  (or unchanged when suffix is empty)."""
        return f"{self.symbol_prefix}{canonical}{self.symbol_suffix}"

    def canonical_symbol(self, broker_name: str) -> str:
        """XAUUSDm  →  XAUUSD  (strip prefix/suffix)."""
        s = broker_name
        if self.symbol_prefix and s.startswith(self.symbol_prefix):
            s = s[len(self.symbol_prefix):]
        if self.symbol_suffix and s.endswith(self.symbol_suffix):
            s = s[: -len(self.symbol_suffix)]
        return s

    def auto_detect_suffix(self, canonical: str, available_symbols: list) -> str | None:
        """
        Given the canonical name (e.g. 'XAUUSD') and the list of symbol
        names the connected terminal actually has, find the one that matches
        canonical + some suffix (or prefix) and return just the suffix.

        Returns the detected suffix string (may be empty string for no suffix),
        or None if no match could be found at all.

        Examples:
            available = ['XAUUSD', 'XAUUSD-F', 'XAUUSDm', ...]
            canonical = 'XAUUSD'
            → tries exact first ('XAUUSD' found → suffix '')
            → if not found, tries each available name that starts with canonical
              and returns the trailing part as the suffix.
        """
        # Exact match first (no suffix case)
        if canonical in available_symbols:
            return ""
        # Try all symbols that start with the canonical root
        candidates = [s for s in available_symbols if s.startswith(canonical)]
        if not candidates:
            return None
        # Prefer the shortest suffix (closest to the canonical name)
        candidates.sort(key=len)
        best = candidates[0]
        return best[len(canonical):]

    def session_log_path(self) -> str:
        """
        Per-broker session log path.
        Moved out of gui/ into data/sessions/<broker>/ so runtime data is
        never inside the package directory and is excluded by .gitignore.
        Returns an absolute-ready relative path: data/sessions/<key>/session_log.jsonl
        """
        return os.path.join("data", "sessions", self.key, "session_log.jsonl")

    def session_log_name(self) -> str:
        """Legacy alias — kept for any code that still calls this method.
        New code should use session_log_path() instead.
        """
        return self.session_log_path()


# ─────────────────────────────────────────────────────────────────────────────
#  Registry  — edit terminal_path after you've confirmed the .exe location
# ─────────────────────────────────────────────────────────────────────────────

BROKER_PROFILES: Dict[str, BrokerProfile] = {

    "pepperstone": BrokerProfile(
        key           = "pepperstone",
        name          = "Pepperstone",
        terminal_path = None,   # e.g. C:/Program Files/Pepperstone MetaTrader 5/terminal64.exe
        symbol_suffix = "",
        symbol_prefix = "",
        description   = "Pepperstone — no symbol suffix",
        color         = "#E8A020",
    ),

    "exness": BrokerProfile(
        key           = "exness",
        name          = "Exness",
        terminal_path = None,   # e.g. C:/Program Files/Exness MetaTrader 5/terminal64.exe
        symbol_suffix = "m",    # XAUUSD → XAUUSDm
        symbol_prefix = "",
        description   = "Exness — symbols use a lowercase 'm' suffix",
        color         = "#1DB954",
    ),

    "icmarkets": BrokerProfile(
        key           = "icmarkets",
        name          = "IC Markets",
        terminal_path = None,
        symbol_suffix = "",
        symbol_prefix = "",
        description   = "IC Markets Raw Spread — no suffix",
        color         = "#2196F3",
    ),

    "xm": BrokerProfile(
        key           = "xm",
        name          = "XM",
        terminal_path = None,
        symbol_suffix = "",
        symbol_prefix = "",
        description   = "XM Group MT5 — no suffix",
        color         = "#E53935",
    ),

    "custom": BrokerProfile(
        key           = "custom",
        name          = "Custom",
        terminal_path = None,
        symbol_suffix = "",
        symbol_prefix = "",
        description   = "Custom broker — configure path and suffix in the GUI",
        color         = "#9C27B0",
    ),
}


# ─────────────────────────────────────────────────────────────────────────────
#  Persistence
# ─────────────────────────────────────────────────────────────────────────────

_OVERRIDE_FILE = os.path.join(os.path.dirname(__file__), "broker_paths.json")

_active_key: str = "pepperstone"


def load_overrides() -> None:
    """
    Restore saved state from broker_paths.json:
      - active_broker  (which broker was last selected)
      - terminal paths
      - symbol suffix/prefix overrides

    Called automatically on import.
    """
    global _active_key
    if not os.path.exists(_OVERRIDE_FILE):
        return
    try:
        with open(_OVERRIDE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        # ── Restore active broker ─────────────────────────────────────────────
        saved_key = data.get("active_broker", "")
        if saved_key in BROKER_PROFILES:
            _active_key = saved_key

        # ── Restore per-broker path/suffix overrides ──────────────────────────
        brokers = data.get("brokers", {})
        for key, vals in brokers.items():
            if key in BROKER_PROFILES:
                p = BROKER_PROFILES[key]
                if "terminal_path" in vals:
                    raw = vals["terminal_path"]
                    if raw and not os.path.isfile(raw):
                        # Path was saved but no longer exists — silently clear it
                        # so auto-detect is used instead of crashing mt5.initialize()
                        print(
                            f"[broker_profiles] Saved path for '{key}' not found: '{raw}'\n"
                            f"  Cleared. Using auto-detect. Set a valid path in the broker switcher."
                        )
                        raw = None
                    p.terminal_path = raw or None
                if "symbol_suffix" in vals:
                    p.symbol_suffix = vals["symbol_suffix"]
                if "symbol_prefix" in vals:
                    p.symbol_prefix = vals["symbol_prefix"]

    except Exception as exc:
        print(f"[broker_profiles] Could not load broker_paths.json: {exc}")


def save_overrides() -> None:
    """
    Persist active broker + all path/suffix settings to broker_paths.json.
    Called by the GUI when user clicks Apply & Save.
    """
    data = {
        "active_broker": _active_key,
        "brokers": {
            key: {
                "terminal_path": p.terminal_path,
                "symbol_suffix": p.symbol_suffix,
                "symbol_prefix": p.symbol_prefix,
            }
            for key, p in BROKER_PROFILES.items()
        },
    }
    try:
        with open(_OVERRIDE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        print(f"[broker_profiles] Saved — active broker: {_active_key}")
    except Exception as exc:
        print(f"[broker_profiles] Could not save broker_paths.json: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
#  Active profile helpers
# ─────────────────────────────────────────────────────────────────────────────

def get_profile(key: str) -> BrokerProfile:
    return BROKER_PROFILES.get(key, BROKER_PROFILES["pepperstone"])


def active_profile() -> BrokerProfile:
    return get_profile(_active_key)


def active_key() -> str:
    return _active_key


def set_active(key: str) -> BrokerProfile:
    global _active_key
    if key in BROKER_PROFILES:
        _active_key = key
    return active_profile()


def init_from_argv() -> BrokerProfile:
    """
    Check sys.argv for  --broker <key>  and override the saved active broker
    for this process only (does not write to disk).

        python gui.py --broker exness
        python gui.py --broker pepperstone
    """
    args = sys.argv[1:]
    if "--broker" in args:
        idx = args.index("--broker")
        if idx + 1 < len(args):
            key = args[idx + 1].lower()
            if key in BROKER_PROFILES:
                set_active(key)
                print(f"[broker_profiles] --broker override: {active_profile().name}  "
                      f"(suffix='{active_profile().symbol_suffix}')")
            else:
                known = ", ".join(BROKER_PROFILES.keys())
                print(f"[broker_profiles] Unknown --broker '{key}'. Known: {known}")
    return active_profile()


# Load saved state on import, then honour any CLI override
load_overrides()
