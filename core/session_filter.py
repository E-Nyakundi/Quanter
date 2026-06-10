"""
core/session_filter.py
======================
SessionFilter — shared gate for both live trading and backtesting.

SESSION MODES (applies to ALL 3 trading modes: swing, scalp, funded)
---------------------------------------------------------------------
  SESSION_MODE values:
    "LONDON_NY"    — Trade only during London/NY overlap session
                     Monday 12:00–21:00 UTC  (15:00–00:00 NBI)
                     This is the most selective mode, highest-quality setups.

    "ALL_SESSIONS" — Trade during all major sessions Mon–Fri
                     Monday 06:00 UTC  →  Friday 22:00 UTC
                     Within each weekday: 06:00–22:00 UTC
                     (London pre-market open through NY hard close)
                     Expressed in NBI time: 09:00–01:00 next day
                     Excludes weekends and overnight (22:00–06:00 UTC).

    "24HR"         — Trade any time forex markets are open
                     Sunday 22:00 UTC → Friday 22:00 UTC
                     (Full forex week — Asian session included)
                     Still respects broker weekend close.

  All modes still respect the broker weekend window:
    Saturday (all day), Friday ≥ 22:00 UTC, Sunday < 22:00 UTC → NO TRADE.

Usage:
    from core.session_filter import SessionFilter, SESSION_LONDON_NY
    sf = SessionFilter(mode=SESSION_LONDON_NY)
    if not sf.is_tradeable(dt):
        return TradeSignal("NO TRADE", sf.reason(dt))
"""

from datetime import datetime, timezone, timedelta
from typing   import Optional

# ── Constants ────────────────────────────────────────────────────────────────
UTC = timezone.utc

# Session mode identifiers
SESSION_LONDON_NY    = "LONDON_NY"    # London/NY overlap only (12:00–21:00 UTC)
SESSION_ALL_SESSIONS = "ALL_SESSIONS" # All major sessions (06:00–22:00 UTC)
SESSION_24HR         = "24HR"         # Full forex week (no time filter)

# ── Session hour windows (UTC) ────────────────────────────────────────────────
# London/NY overlap — used by scalp engine internally AND by session filter
SCALP_HOUR_START = 12   # London/NY overlap open (UTC)
SCALP_HOUR_END   = 21   # NY hard close (UTC)

# All sessions window
ALL_SESSIONS_HOUR_START = 6    # 06:00 UTC (09:00 NBI) — London pre-market
ALL_SESSIONS_HOUR_END   = 22   # 22:00 UTC (01:00 NBI) — NY close / broker rollover

# Forex market closes Friday 22:00 UTC, reopens Sunday 22:00 UTC
FRIDAY_CLOSE_HOUR  = 22
SUNDAY_OPEN_HOUR   = 22

# Weekday integers (Monday=0, Sunday=6)
FRIDAY   = 4
SATURDAY = 5
SUNDAY   = 6


class SessionFilter:
    """
    Determines whether a given datetime falls inside a tradeable window.
    All comparisons are done in UTC regardless of input timezone.

    Three modes:
      SESSION_LONDON_NY    — 12:00–21:00 UTC, Mon–Fri only
      SESSION_ALL_SESSIONS — 06:00–22:00 UTC, Mon–Fri only
      SESSION_24HR         — Any time, Mon–Fri (no overnight filter)
    """

    def __init__(self, mode: str = SESSION_LONDON_NY):
        """
        Args:
            mode: One of SESSION_LONDON_NY, SESSION_ALL_SESSIONS, SESSION_24HR.
                  Defaults to SESSION_LONDON_NY (most selective).
        """
        self.mode = mode

    def is_tradeable(self, dt: datetime) -> bool:
        """Return True if *dt* is within the allowed trading window."""
        utc_dt = self._to_utc(dt)

        # Weekend always blocks all modes
        if self._is_weekend(utc_dt):
            return False

        # 24HR mode: only weekend is blocked
        if self.mode == SESSION_24HR:
            return True

        # ALL_SESSIONS mode: 06:00–22:00 UTC
        if self.mode == SESSION_ALL_SESSIONS:
            return not self._is_overnight_all(utc_dt)

        # LONDON_NY mode (default): 12:00–21:00 UTC
        return self._is_london_ny(utc_dt)

    def reason(self, dt: datetime) -> str:
        """Human-readable explanation for why *dt* is not tradeable."""
        utc_dt = self._to_utc(dt)
        if self._is_weekend(utc_dt):
            return (
                f"Weekend session — no new entries "
                f"(market closed Fri 22:00 – Sun 22:00 UTC). NO TRADE."
            )
        if self.mode == SESSION_24HR:
            return "Session filter: no specific reason."

        if self.mode == SESSION_ALL_SESSIONS:
            if self._is_overnight_all(utc_dt):
                return (
                    f"Overnight session ({utc_dt.strftime('%H:%M')} UTC) — "
                    f"outside all-sessions window 06:00–22:00 UTC. NO TRADE."
                )
            return "Session filter: no specific reason."

        # LONDON_NY
        h = utc_dt.hour
        if not (SCALP_HOUR_START <= h < SCALP_HOUR_END):
            return (
                f"SESSION: outside London/NY window "
                f"({utc_dt.strftime('%H:%M')} UTC, need "
                f"{SCALP_HOUR_START:02d}:00–{SCALP_HOUR_END:02d}:00 UTC). NO TRADE."
            )
        return "Session filter: no specific reason."

    def mode_label(self) -> str:
        """Short label for GUI display."""
        if self.mode == SESSION_LONDON_NY:
            return "LONDON/NY"
        if self.mode == SESSION_ALL_SESSIONS:
            return "ALL SESSIONS"
        return "24HR"

    def next_mode(self) -> "SessionFilter":
        """Return a new SessionFilter cycling to the next mode."""
        cycle = [SESSION_LONDON_NY, SESSION_ALL_SESSIONS, SESSION_24HR]
        idx = cycle.index(self.mode) if self.mode in cycle else 0
        return SessionFilter(mode=cycle[(idx + 1) % len(cycle)])

    # ── Private ───────────────────────────────────────────────────────────────

    @staticmethod
    def _to_utc(dt: datetime) -> datetime:
        """Convert to UTC; assume UTC if naive."""
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    @staticmethod
    def _is_weekend(utc_dt: datetime) -> bool:
        """
        True if within the broker weekend window:
          Saturday (all day)
          Friday  >= 22:00 UTC
          Sunday  <  22:00 UTC
        """
        wd = utc_dt.weekday()
        h  = utc_dt.hour
        if wd == SATURDAY:
            return True
        if wd == FRIDAY and h >= FRIDAY_CLOSE_HOUR:
            return True
        if wd == SUNDAY and h < SUNDAY_OPEN_HOUR:
            return True
        return False

    @staticmethod
    def _is_overnight_all(utc_dt: datetime) -> bool:
        """True if outside the 06:00–22:00 UTC all-sessions daily window."""
        h = utc_dt.hour
        return h < ALL_SESSIONS_HOUR_START or h >= ALL_SESSIONS_HOUR_END

    @staticmethod
    def _is_london_ny(utc_dt: datetime) -> bool:
        """True if inside the 12:00–21:00 UTC London/NY overlap window."""
        h = utc_dt.hour
        return SCALP_HOUR_START <= h < SCALP_HOUR_END
