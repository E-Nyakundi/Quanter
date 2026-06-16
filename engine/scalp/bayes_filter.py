"""
engine/scalp/bayes_filter.py
=============================
Phase 13.4 — Bayesian Signal Quality Filter.

Self-learning gate: accumulates win/loss counts per (path, session) bucket
using a Beta distribution prior.  Once enough data exists (MIN_TRADES_TO_ACTIVATE
trades per bucket), it can suppress path/session combinations that historically
underperform.

ACTIVATION
----------
The gate is controlled by config.BAYES_GATE_ACTIVE (default False).
When False: every call to should_trade() returns (True, prob) — log-only mode.
When True:  calls return (prob >= min_prob, prob) — hard gate mode.

Set config.BAYES_GATE_ACTIVE = True only after each bucket has accumulated at
least MIN_TRADES_TO_ACTIVATE trades.  The recommended minimum is 20 for M1
XAUUSD (roughly 1–2 weeks of active trading), not 50, because the M1 frame
generates sufficient signal frequency.

Persistence
-----------
Win/loss history is saved to data/bayes_history.jsonl (one JSON object per
trade) and to logs/bayes_priors.json (aggregated Beta priors).  On startup,
both are loaded so the filter resumes without losing context across restarts.

GUI surface
-----------
Call get_bucket_stats() to retrieve per-bucket (path, session, win_prob,
trade_count) dicts.  This is consumed by the performance panel without any
Tkinter coupling — the caller formats and renders it.
"""

import json
import logging
import os
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

NAIROBI_TZ = timezone(timedelta(hours=3))

# Minimum trades per bucket before the hard gate is meaningful.
# At M1 on XAUUSD the engine fires ~10–30 signals per day;
# 20 trades = roughly 1–3 days of live running per bucket.
MIN_TRADES_TO_ACTIVATE = 20


class BayesianGateFilter:
    PRIORS_PATH  = os.path.join("logs",  "bayes_priors.json")
    HISTORY_PATH = os.path.join("data",  "bayes_history.jsonl")

    def __init__(self):
        self._priors: Dict[str, List[float]] = {}
        self._load_priors()

    # ── Public API ────────────────────────────────────────────────────────────

    def update(self, path: str, session: str, won: bool) -> None:
        """
        Update win/loss tally for this (path, session) bucket and persist.
        Call this from ScalpEngine.record_trade_result() after each closed trade.
        """
        key = self._key(path, session)
        if key not in self._priors:
            self._priors[key] = [2.0, 2.0]  # Beta(2,2) — weak uninformative prior

        idx = 0 if won else 1
        self._priors[key][idx] += 1

        self._persist_priors()
        self._append_history(path, session, won)

        log.debug(
            f"  Bayes update [{key}]: wins={self._priors[key][0]:.0f} "
            f"losses={self._priors[key][1]:.0f} "
            f"prob={self.win_probability(path, session):.1%}"
        )

    def win_probability(self, path: str, session: str) -> float:
        """
        Bayesian estimate of the win probability for this bucket.
        Returns 0.5 (uniform prior) when there is no data.
        """
        key = self._key(path, session)
        if key not in self._priors:
            return 0.5
        a, b = self._priors[key]
        return a / (a + b)

    def trade_count(self, path: str, session: str) -> int:
        """
        Number of real (non-prior) trades recorded for this bucket.
        The prior starts at Beta(2,2) so we subtract 4 from the sum.
        """
        key = self._key(path, session)
        if key not in self._priors:
            return 0
        a, b = self._priors[key]
        return max(0, int(round(a + b)) - 4)  # subtract the 2+2 prior

    def should_trade(
        self,
        path:      str,
        session:   str,
        min_prob:  float = 0.52,
        gate_active: bool = False,
    ) -> Tuple[bool, float]:
        """
        Returns (ok: bool, prob: float).

        gate_active controls whether the gate actually blocks signals:
          False (default) → always returns ok=True (log-only mode)
          True            → returns ok=(prob >= min_prob)

        Pass gate_active=config.BAYES_GATE_ACTIVE from the caller so the kill
        switch lives in config, not here.

        The gate is automatically inhibited when trade_count < MIN_TRADES_TO_ACTIVATE
        even if gate_active=True, to avoid suppressing signals on thin data.
        """
        prob   = self.win_probability(path, session)
        count  = self.trade_count(path, session)

        if not gate_active:
            return True, prob

        if count < MIN_TRADES_TO_ACTIVATE:
            log.debug(
                f"  Bayes [{self._key(path, session)}]: only {count} trades "
                f"(need {MIN_TRADES_TO_ACTIVATE}) — gate inactive"
            )
            return True, prob

        ok = prob >= min_prob
        return ok, prob

    def get_bucket_stats(self) -> List[dict]:
        """
        Return a list of per-bucket stats for GUI display.
        No Tkinter coupling — caller formats/renders this.

        Each dict:
            {
                "key":         str,   # "A_london" etc.
                "path":        str,
                "session":     str,
                "win_prob":    float, # 0.0 – 1.0
                "trade_count": int,
                "ready":       bool,  # True when count >= MIN_TRADES_TO_ACTIVATE
            }
        """
        stats = []
        for key, (a, b) in self._priors.items():
            parts   = key.split("_", 1)
            path    = parts[0] if len(parts) > 0 else key
            session = parts[1] if len(parts) > 1 else "all"
            count   = max(0, int(round(a + b)) - 4)
            stats.append({
                "key":         key,
                "path":        path,
                "session":     session,
                "win_prob":    round(a / (a + b), 4),
                "trade_count": count,
                "ready":       count >= MIN_TRADES_TO_ACTIVATE,
            })
        return sorted(stats, key=lambda x: x["key"])

    # ── Private ───────────────────────────────────────────────────────────────

    @staticmethod
    def _key(path: str, session: str) -> str:
        return f"{path}_{session}"

    def _load_priors(self) -> None:
        """Load aggregated priors from JSON file on startup."""
        if os.path.exists(self.PRIORS_PATH):
            try:
                with open(self.PRIORS_PATH) as f:
                    self._priors = json.load(f)
                log.info(
                    f"  Bayes: loaded {len(self._priors)} bucket(s) "
                    f"from {self.PRIORS_PATH}"
                )
            except Exception as exc:
                log.warning(f"  Bayes: could not load priors ({exc}) — starting fresh")
                self._priors = {}

    def _persist_priors(self) -> None:
        """Save aggregated priors to JSON file."""
        try:
            os.makedirs(os.path.dirname(self.PRIORS_PATH) or ".", exist_ok=True)
            with open(self.PRIORS_PATH, "w") as f:
                json.dump(self._priors, f, indent=2)
        except Exception as exc:
            log.warning(f"  Bayes: could not persist priors ({exc})")

    def _append_history(self, path: str, session: str, won: bool) -> None:
        """Append one trade record to the JSONL history file."""
        try:
            os.makedirs(os.path.dirname(self.HISTORY_PATH) or ".", exist_ok=True)
            record = {
                "ts":      datetime.now(NAIROBI_TZ).isoformat(),
                "path":    path,
                "session": session,
                "won":     won,
            }
            with open(self.HISTORY_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as exc:
            log.warning(f"  Bayes: could not append history ({exc})")
