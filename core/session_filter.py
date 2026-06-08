"""
core/session_filter.py
======================
SessionFilter — shared gate for both live trading and backtesting.

Rules (applies to ALL symbols, both modes):
  NO TRADE if:
    - Weekend      : Friday 22:00 UTC through Sunday 22:00 UTC
                     (forex closes Fri ~22:00 UTC, reopens Sun ~22:00 UTC)
    - Overnight    : 22:00–06:00 UTC (server/broker night — thin liquidity,
                     wide spreads, gap risk on re-open)

  TRADE WINDOW:
    Monday 06:00 UTC  →  Friday 22:00 UTC
    Within each weekday: 06:00 UTC – 22:00 UTC  (16-hour window)

    Expressed in Nairobi time (UTC+3):
    Monday 09:00 NBI  →  Friday midnight (~01:00 Sat NBI)
    Each day:  09:00 NBI – 01:00 NBI (+1)   ≈ London open through NY close

Why these hours:
  06:00 UTC = London pre-market open (volume picks up)
  22:00 UTC = New York session hard close / broker daily rollover
  The Asian session (00:00–07:00 UTC) is USED for range identification by the
  strategy but no new entries are opened in that window — only signals that
  form after the London open are acted on.

Usage:
    from core.session_filter import SessionFilter
    sf = SessionFilter()
    if not sf.is_tradeable(dt):
        return TradeSignal("NO TRADE", sf.reason(dt))
"""

from datetime import datetime, timezone, timedelta
from typing   import Optional

# ── Constants ────────────────────────────────────────────────────────────────
UTC = timezone.utc

# Trading window in UTC hours (inclusive start, exclusive end)
TRADE_HOUR_START = 6    # 06:00 UTC  (09:00 NBI)
TRADE_HOUR_END   = 22   # 22:00 UTC  (01:00 NBI next day) — exclusive

# Forex market closes Friday 22:00 UTC, reopens Sunday 22:00 UTC
FRIDAY_CLOSE_HOUR  = 22
SUNDAY_OPEN_HOUR   = 22

# Weekday integers (Monday=0, Sunday=6)
FRIDAY  = 4
SATURDAY = 5
SUNDAY  = 6


class SessionFilter:
    """
    Determines whether a given datetime falls inside a tradeable window.
    All comparisons are done in UTC regardless of input timezone.
    """

    def is_tradeable(self, dt: datetime) -> bool:
        """Return True if *dt* is within the allowed trading window."""
        utc_dt = self._to_utc(dt)
        return not self._is_weekend(utc_dt) and not self._is_overnight(utc_dt)

    def reason(self, dt: datetime) -> str:
        """Human-readable explanation for why *dt* is not tradeable."""
        utc_dt = self._to_utc(dt)
        if self._is_weekend(utc_dt):
            return (
                f"Weekend session — no new entries "
                f"(market closed Fri 22:00 – Sun 22:00 UTC). NO TRADE."
            )
        if self._is_overnight(utc_dt):
            return (
                f"Overnight session ({utc_dt.strftime('%H:%M')} UTC) — "
                f"outside trade window 06:00–22:00 UTC. NO TRADE."
            )
        return "Session filter: no specific reason."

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
    def _is_overnight(utc_dt: datetime) -> bool:
        """True if outside the 06:00–22:00 UTC daily trading window."""
        h = utc_dt.hour
        return h < TRADE_HOUR_START or h >= TRADE_HOUR_END