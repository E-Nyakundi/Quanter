"""
core/session_store.py
=====================
SessionStore — thread-safe, in-memory performance ledger.

Populated by QuanterApp._process_result() (both live and backtest).
Consumed by the performance panel widget in real time.

Tracks
------
  • Session trades   — list of closed trade dicts for today
  • Session P&L      — cumulative USD P&L for the current calendar day (NBI)
  • Win rate         — rolling session win %
  • Equity curve     — (timestamp, balance) pairs since last reset
  • Drawdown series  — (timestamp, drawdown_pct) pairs
  • Gate kill counts — how many cycles each gate has killed this session
                       (e.g. {"G3·ASIAN": 14, "G4·SWEEP": 6, …})
  • Daily P&L table  — list of {date, trades, wins, pnl_usd, wr_pct}

Thread safety: all writes go through _lock (reentrant).  The GUI reads
snapshot() which returns a plain dict — no lock needed on the read side.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from datetime import datetime, timezone, timedelta, date
from typing   import Dict, List, Optional, Tuple

NAIROBI_TZ = timezone(timedelta(hours=3))


class SessionStore:
    """
    Central in-memory store for live/backtest performance data.
    Instantiate once in QuanterApp and pass it down to the feed and
    performance panel.
    """

    def __init__(self, start_balance: float = 10_000.0):
        self._lock     = threading.RLock()
        self._reset(start_balance)

    # ── Public write API ──────────────────────────────────────────────────────

    def reset(self, start_balance: float) -> None:
        with self._lock:
            self._reset(start_balance)

    def record_cycle(
        self,
        ts:           datetime,
        signal:       str,           # "BUY" | "SELL" | "NO TRADE"
        pnl_usd:      Optional[float],
        new_balance:  float,
        kill_gate:    Optional[str],
    ) -> None:
        """
        Call once per processed cycle result.

        pnl_usd   — actual P&L in USD for this trade (None for NO TRADE cycles).
        kill_gate — gate ID string for NO TRADE cycles, None for trade signals.

        Equity curve and drawdown are updated ONLY when a trade closes (pnl_usd
        is not None). NO TRADE cycles only update gate kill tallies. This keeps
        the equity curve, drawdown, and max-DD purely trade-based.
        """
        with self._lock:
            ts_nbi  = ts.astimezone(NAIROBI_TZ) if ts.tzinfo else ts.replace(tzinfo=NAIROBI_TZ)
            day_key = ts_nbi.date()

            # ── Gate kill tallies (NO TRADE cycles) ───────────────────────────
            if signal == "NO TRADE" and kill_gate:
                self._gate_kills[kill_gate] += 1
                self._total_no_trades += 1

            # ── Signal count (every BUY/SELL detected, regardless of execution) ─
            if signal in ("BUY", "SELL"):
                self._total_signals += 1

            # ── Trade accounting (only when a real trade P&L is available) ────
            if signal in ("BUY", "SELL") and pnl_usd is not None:
                self._total_trades += 1
                if pnl_usd > 0:
                    self._wins   += 1
                    self._session_wins += 1
                else:
                    self._losses += 1

                # Equity curve & drawdown — trade-triggered only
                self._equity.append((ts_nbi, new_balance))
                peak = self._peak_balance
                if new_balance > peak:
                    self._peak_balance = new_balance
                    peak = new_balance
                dd_pct = (peak - new_balance) / peak * 100.0 if peak > 0 else 0.0
                self._drawdown.append((ts_nbi, dd_pct))
                self._max_dd = max(self._max_dd, dd_pct)

                # ── Per-day table ─────────────────────────────────────────────
                day = self._daily.setdefault(day_key, {
                    "date":         day_key,
                    "trades":       0,
                    "wins":         0,
                    "pnl_usd":      0.0,
                    "start_balance": new_balance,  # balance at first trade of the day
                    "peak_balance":  new_balance,  # intraday peak for DDD calc
                    "max_dd_pct":    0.0,          # worst intraday drawdown %
                })
                day["trades"]  += 1
                day["pnl_usd"] += pnl_usd
                if pnl_usd > 0:
                    day["wins"] += 1

                # Update intraday peak and max drawdown for this day
                if new_balance > day["peak_balance"]:
                    day["peak_balance"] = new_balance
                day_peak = day["peak_balance"]
                if day_peak > 0:
                    day_dd = (day_peak - new_balance) / day_peak * 100.0
                    if day_dd > day["max_dd_pct"]:
                        day["max_dd_pct"] = day_dd

                # ── Session P&L ───────────────────────────────────────────────
                today_key = datetime.now(NAIROBI_TZ).date()
                if day_key == today_key:
                    self._session_pnl += pnl_usd

    # ── Public read API ───────────────────────────────────────────────────────

    def snapshot(self) -> dict:
        """
        Return a plain-dict snapshot safe to read on the GUI thread.
        Keys:
          balance         — latest simulated balance
          start_balance   — balance at reset
          session_pnl     — today's P&L (USD)
          session_trades  — total trade signals emitted today
          session_wins    — winning trades today
          win_rate_pct    — session win % (0–100, or None if no trades)
          total_trades    — all-session trade count
          total_no_trades — all NO TRADE cycles this session
          max_dd_pct      — maximum drawdown % since reset
          gate_kills      — dict {gate_id: count}  sorted by count desc
          equity          — list of (datetime, float) pairs
          drawdown        — list of (datetime, float) pairs
          daily_rows      — list of dicts [{date, trades, wins, pnl_usd, wr_pct}]
                            sorted newest-first
        """
        with self._lock:
            total = self._wins + self._losses
            wr    = self._wins / total * 100.0 if total > 0 else None

            gate_kills_sorted = dict(
                sorted(self._gate_kills.items(), key=lambda kv: -kv[1])
            )

            daily_rows = []
            for day, d in sorted(self._daily.items(), reverse=True):
                t  = d["trades"]
                w  = d["wins"]
                daily_rows.append({
                    "date":       str(day),
                    "trades":     t,
                    "wins":       w,
                    "pnl_usd":   d["pnl_usd"],
                    "wr_pct":    w / t * 100.0 if t > 0 else None,
                    "max_dd_pct": d.get("max_dd_pct", 0.0),
                })

            eq  = list(self._equity)
            dd  = list(self._drawdown)
            bal = eq[-1][1] if eq else self._start_balance

            return {
                "balance":         bal,
                "start_balance":   self._start_balance,
                "session_pnl":     self._session_pnl,
                "session_trades":  self._total_trades,   # real executed trades
                "session_signals": self._total_signals,  # signals fired (detected)
                "session_wins":    self._session_wins,
                "win_rate_pct":    wr,
                "total_trades":    self._total_trades,
                "total_signals":   self._total_signals,
                "total_no_trades": self._total_no_trades,
                "max_dd_pct":      self._max_dd,
                "gate_kills":      gate_kills_sorted,
                "equity":          eq,
                "drawdown":        dd,
                "daily_rows":      daily_rows,
            }

    # ── Private ───────────────────────────────────────────────────────────────

    def _reset(self, start_balance: float) -> None:
        self._start_balance  = start_balance
        self._peak_balance   = start_balance
        self._max_dd         = 0.0
        self._wins           = 0
        self._losses         = 0
        self._session_wins   = 0
        self._session_pnl    = 0.0
        self._total_trades   = 0
        self._total_signals  = 0
        self._total_no_trades = 0
        self._gate_kills: Dict[str, int]                  = defaultdict(int)
        self._daily:      Dict[date, dict]                = {}
        self._equity:     List[Tuple[datetime, float]]    = []
        self._drawdown:   List[Tuple[datetime, float]]    = []