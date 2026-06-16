"""
core/telemetry.py
=================
CycleTelemetry — per-cycle gate audit trail.

Every pipeline cycle (swing or scalp) fills one CycleTelemetry object as it
runs gate-by-gate.  The object serves two purposes:

  1. GUI visibility  — the signal feed shows which gate killed a NO TRADE cycle
     (e.g. "G3·SWEEP") so you can spot systematic blockages without reading logs.

  2. Research logging — every completed cycle is appended as one JSON line to
     data/cycle_log.jsonl (create the directory if it does not exist).
     This flat file is the raw dataset for future ML / analysis work.

JSONL schema (one object per line)
------------------------------------
{
  "ts":            "2026-06-08T09:15:00+03:00",  # cycle timestamp (ISO, NBI)
  "symbol":        "XAUUSD",
  "mode":          "swing",
  "signal":        "BUY" | "SELL" | "NO TRADE",
  "kill_gate":     null | "G1·SESSION" | "G2·HTF" | "G3·ASIAN" | "G4·SWEEP"
                        | "G5·SWEEP_BIAS" | "G6·DISP" | "G7·OB" | "G8·ENTRY"
                        | "G9·RISK" | "DATA_FAIL",
  "gates": {
    "session":        true | false | null,
    "htf_regime":     "markup" | "markdown" | … | null,
    "htf_bias":       "bullish" | "bearish" | "none" | null,
    "asian_valid":    true | false | null,
    "asian_high":     float | null,
    "asian_low":      float | null,
    "sweep_valid":    true | false | null,
    "sweep_dir":      "bullish" | "bearish" | "none" | null,
    "sweep_level":    float | null,
    "disp_valid":     true | false | null,
    "disp_dir":       "bullish" | "bearish" | null,
    "has_fvg":        true | false | null,
    "ob_valid":       true | false | null,
    "entry_valid":    true | false | null,
    "entry_reason":   str | null,

    # scalp-only
    "scalp_path":     "A" | "B" | null,
    "m15_trend":      "bullish" | "bearish" | "none" | null,
    "m5_bos_valid":   true | false | null,
    "cons_valid":     true | false | null,
  },
  "signal_data": {
    "entry":     float | null,
    "stop_loss": float | null,
    "tp1":       float | null,
    "tp2":       float | null,
    "tp3":       float | null,
    "lot_size":  float | null,
  },
  "outcome": {
    "trail_exit":     float | null,
    "trail_pnl_pts":  float | null,
  }
}

Usage in system.py
------------------
    from core.telemetry import CycleTelemetry, flush_telemetry

    telem = CycleTelemetry(ts=now, symbol=cfg.SYMBOL, mode=cfg.MODE)

    # after each gate:
    telem.gates["session"] = True
    # or on failure:
    telem.kill("G3·ASIAN")

    # attach final signal:
    telem.attach_signal(signal)

    # before returning from run_cycle():
    flush_telemetry(telem)          # writes JSONL line
    return signal, telem            # caller unpacks both
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime   import datetime, timezone, timedelta
from typing     import Any, Dict, Optional

NAIROBI_TZ   = timezone(timedelta(hours=3))
_LOG_DIR     = "data"
_LOG_FILE    = os.path.join(_LOG_DIR, "cycle_log.jsonl")

# Gate IDs used in kill_gate and in the feed display
GATE_SESSION    = "G1·SESSION"
GATE_HTF        = "G2·HTF"
GATE_ASIAN      = "G3·ASIAN"
GATE_SWEEP      = "G4·SWEEP"
GATE_SWEEP_BIAS = "G5·SWEEP_BIAS"
GATE_DISP       = "G6·DISP"
GATE_OB         = "G7·OB"         # not currently a hard gate but logged
GATE_ENTRY      = "G8·ENTRY"
GATE_RISK       = "G9·RISK"
GATE_DATA       = "DATA_FAIL"

# Scalp-specific gate IDs
GATE_SCALP_TREND = "G2·TREND"
GATE_SCALP_BOS   = "G3·BOS"
GATE_SCALP_PULL  = "G4·PULLBACK"
GATE_SCALP_CONS  = "G3·CONS"
GATE_SCALP_BREAK = "G4·BREAK"

# Funded-specific gate IDs
GATE_FUNDED_DD_DAILY   = "GF1·DAILY_DD"
GATE_FUNDED_DD_ALLTIME = "GF2·ALLTIME_DD"


@dataclass
class CycleTelemetry:
    """Mutable audit object filled in gate-by-gate inside the pipeline."""
    ts:      datetime
    symbol:  str
    mode:    str

    # Which gate killed this cycle (None means a trade signal was produced)
    kill_gate: Optional[str] = None

    # All per-gate observations (filled as the pipeline progresses)
    gates: Dict[str, Any] = field(default_factory=lambda: {
        "session":      None,
        "htf_regime":   None,
        "htf_bias":     None,
        "asian_valid":  None,
        "asian_high":   None,
        "asian_low":    None,
        "sweep_valid":  None,
        "sweep_dir":    None,
        "sweep_level":  None,
        "disp_valid":   None,
        "disp_dir":     None,
        "has_fvg":      None,
        "ob_valid":     None,
        "entry_valid":  None,
        "entry_reason": None,
        # scalp-only
        "scalp_path":   None,
        "m15_trend":    None,
        "m5_bos_valid": None,
        "cons_valid":   None,
        # funded-only
        "funded_daily_dd":   None,
        "funded_alltime_dd": None,
    })

    signal_data: Dict[str, Any] = field(default_factory=lambda: {
        "signal":    "NO TRADE",
        "entry":     None,
        "stop_loss": None,
        "tp1":       None,
        "tp2":       None,
        "tp3":       None,
        "lot_size":  None,
        "reason":    None,
    })

    outcome: Dict[str, Any] = field(default_factory=lambda: {
        "trail_exit":    None,
        "trail_pnl_pts": None,
    })

    # ── Convenience helpers ───────────────────────────────────────────────────

    def kill(self, gate_id: str) -> None:
        """Mark this cycle as killed at gate_id (idempotent — first kill wins)."""
        if self.kill_gate is None:
            self.kill_gate = gate_id

    def attach_signal(self, signal) -> None:
        """Copy a TradeSignal into signal_data."""
        self.signal_data.update({
            "signal":    signal.signal,
            "entry":     signal.entry,
            "stop_loss": signal.stop_loss,
            "tp1":       signal.tp1,
            "tp2":       signal.tp2,
            "tp3":       signal.tp3,
            "lot_size":  signal.lot_size,
            "reason":    signal.reason,
        })

    def attach_outcome(self, trail_exit: Optional[float],
                       trail_pnl_pts: Optional[float]) -> None:
        self.outcome["trail_exit"]    = trail_exit
        self.outcome["trail_pnl_pts"] = trail_pnl_pts

    def to_dict(self) -> dict:
        """Serialisable snapshot (safe for json.dumps)."""
        ts_str = (
            self.ts.isoformat()
            if self.ts.tzinfo
            else self.ts.replace(tzinfo=NAIROBI_TZ).isoformat()
        )
        return {
            "ts":          ts_str,
            "symbol":      self.symbol,
            "mode":        self.mode,
            "signal":      self.signal_data.get("signal", "NO TRADE"),
            "kill_gate":   self.kill_gate,
            "gates":       dict(self.gates),
            "signal_data": dict(self.signal_data),
            "outcome":     dict(self.outcome),
        }

    @property
    def kill_label(self) -> str:
        """Short label for the feed column, e.g. 'G3·ASIAN' or '' for a trade."""
        if self.signal_data.get("signal") in ("BUY", "SELL"):
            return ""
        return self.kill_gate or "NO TRADE"


# ─────────────────────────────────────────────────────────────────────────────
#  JSONL PERSISTENCE
# ─────────────────────────────────────────────────────────────────────────────

# Maximum age of cycle log entries to keep (days).
# Lines older than this are pruned on each flush (every ~15s in scalp mode).
# At ~2KB per JSONL line and ~4 cycles/min, 7 days ≈ 80MB — manageable.
# Set to 0 or None to disable rotation.
CYCLE_LOG_MAX_DAYS: int = 7


def _rotate_cycle_log(log_file: str, max_days: int) -> None:
    """
    Remove lines from cycle_log.jsonl that are older than max_days.
    Called once per flush; silently skips on any I/O or parse error.
    Rotation is done in-place: reads all lines, filters, rewrites.
    This is safe for a single-writer process (the trading loop).
    """
    if not max_days or not os.path.exists(log_file):
        return
    try:
        cutoff = datetime.now(NAIROBI_TZ).timestamp() - max_days * 86400
        kept: list = []
        with open(log_file, encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                    ts_str = obj.get("ts", "")
                    # Parse ISO timestamp; keep if we cannot parse (safety net)
                    from datetime import datetime as _dt
                    ts = _dt.fromisoformat(ts_str).timestamp()
                    if ts >= cutoff:
                        kept.append(raw)
                except Exception:
                    kept.append(raw)  # keep unparseable lines
        with open(log_file, "w", encoding="utf-8") as fh:
            fh.write("\n".join(kept) + ("\n" if kept else ""))
    except Exception:
        pass  # rotation failure must never crash the trading loop


def flush_telemetry(telem: CycleTelemetry, log_file: str = _LOG_FILE) -> None:
    """
    Append one JSON line to the cycle log.
    Creates the data/ directory if it does not exist.
    Rotates old entries (> CYCLE_LOG_MAX_DAYS days) every flush.
    Silently swallows I/O errors so a write failure never crashes the trading loop.
    """
    try:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        line = json.dumps(telem.to_dict(), default=str)
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        # Rotate after writing so the freshly-written line is always kept.
        _rotate_cycle_log(log_file, CYCLE_LOG_MAX_DAYS)
    except Exception:
        pass  # never let logging kill the loop


# ─────────────────────────────────────────────────────────────────────────────
#  JSONL READER  (used by SessionStore and offline analysis)
# ─────────────────────────────────────────────────────────────────────────────

def load_telemetry(
    log_file: str = _LOG_FILE,
    symbol:   Optional[str] = None,
    mode:     Optional[str] = None,
    limit:    Optional[int] = None,
) -> list:
    """
    Read cycle_log.jsonl and return a list of dicts (most-recent-last).
    Optionally filters by symbol and/or mode.
    If the file does not exist, returns an empty list.
    """
    if not os.path.exists(log_file):
        return []

    rows = []
    try:
        with open(log_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if symbol and obj.get("symbol") != symbol:
                    continue
                if mode and obj.get("mode") != mode:
                    continue
                rows.append(obj)
    except OSError:
        pass

    if limit:
        rows = rows[-limit:]
    return rows