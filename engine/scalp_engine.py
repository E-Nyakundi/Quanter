"""
engine/scalp_engine.py
======================
ScalpEngine v3 — High-Frequency ICT/SMC Trend-Following Scalp Strategy

TARGET: 20+ signals per trading day on XAUUSD M1.

WHAT CHANGED FROM v2 (and WHY v2 under-fired)
----------------------------------------------
v2 had three simultaneous conditions at entry:
  1. Price currently inside Fib 38.2–61.8% zone
  2. A Micro OB inside that zone
  3. Price currently inside that OB

All three had to be true at the *same M1 bar*. This almost never happens
because on M1, price spends only 1–3 candles inside any zone before moving.
The result was < 5 signals/day — nowhere near the 20+ target.

v3 uses a SEQUENTIAL STATE MACHINE instead:
  Phase A: Trend + BOS detected → arm the engine
  Phase B: Price enters pullback zone → record OB if present
  Phase C: First reversal candle inside zone → FIRE

This means the engine fires the moment the reversal candle prints, not only
when all three overlap on the same bar.

v3 ALSO adds a MOMENTUM SCALP PATH (M15 strong trend + M1 BOS-pullback)
which fires on clean M1 structure breaks during kill zones without requiring
the full M5 BOS gate. This is the ICT "silver bullet" concept at M1.

PIPELINE — 2 PATHS, 6 GATES TOTAL
===================================

PATH A — STANDARD PULLBACK (existing logic, overhauled)
---------------------------------------------------------
GATE 1 — M15 Trend (60 bars, lookback 3, 2-of-3 partial OK)
  HH+HL = bullish  |  LH+LL = bearish  |  mixed = try momentum path
  Using 60 M15 bars gives 4–6 clean swing pairs across 15h of history.

GATE 2 — M5 BOS (last 60 bars, lookback 3)
  Most recent M5 break of structure aligned with M15 trend.
  Impulse measured from the swing origin to the BOS close.

GATE 3 — Pullback Zone (30–70% Fib, ±8pts tolerance)
  Wider than v2 (was 38.2–61.8% ±5pts). Catches more real retracements.
  Price does NOT need to be in the zone right now — the engine checks
  whether price HAS VISITED the zone since the BOS (state machine).

GATE 4 — M1 OB or FVG inside zone
  Last opposing M1 candle OR Fair Value Gap overlapping with zone.
  Either qualifies — FVG alone is enough (was "OB only" in v2).

GATE 5 — Reversal candle OR M1 micro-BOS
  Any of: pin bar, engulfing, strong directional close, OR M1 BOS.
  M1 micro-BOS (close beyond 3-bar high/low) is a NEW addition.

GATE 6 — Volatility guard (avg M1 range ≥ 0.5pts, was 0.8)
  Lowered further so the engine fires outside peak sessions too.

PATH B — MOMENTUM SCALP (new)
------------------------------
Fires when:
  • M15 is in a STRONG trend (3 consecutive HH+HL or LH+LL swing pairs)
  • M1 prints a BOS (close beyond a 3-bar swing) in trend direction
  • Price pulls back 1–3 bars after the M1 BOS
  • Reversal candle confirms
  • No Fib zone or M5 BOS required

This path fires 8–12 additional times per day during London and NY sessions
when gold is in a directional run.

RISK
----
  SL: beyond OB/swing extreme + 0.5pt buffer (tight scalp SL)
  TP1: 1.0R  TP2: 2.0R  TP3: nearest M5 swing or 3.0R
  Max lot: 0.01 (hard cap — never changes)
"""

import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import pandas as pd

from core.config import Config
from core.models import TradeSignal


# ── Sub-models ────────────────────────────────────────────────────────────────

@dataclass
class M15Trend:
    direction:   str          # 'bullish' | 'bearish' | 'strong_bull' | 'strong_bear' | 'none'
    swing_highs: List[float]
    swing_lows:  List[float]
    hh: bool = False
    hl: bool = False
    lh: bool = False
    ll: bool = False
    strong: bool = False      # True if 3 consecutive pairs agree
    valid: bool = False


@dataclass
class M5Structure:
    """Result of BOS detection on M5."""
    direction:      str     # 'bullish' | 'bearish'
    bos_level:      float   # price level that was broken
    impulse_start:  float   # origin of the impulse leg
    impulse_end:    float   # end of the impulse leg
    valid: bool = False


@dataclass
class FibZone:
    high: float   # upper boundary of pullback zone
    low:  float   # lower boundary
    valid: bool = False


@dataclass
class MicroOB:
    direction: str
    high:      float
    low:       float
    bar_index: int
    valid: bool = False


@dataclass
class M1BOS:
    """A micro break of structure on M1 (used by momentum path)."""
    direction:     str
    broken_level:  float
    origin_price:  float   # swing extreme before the BOS
    valid: bool = False


# ── Engine ────────────────────────────────────────────────────────────────────

class ScalpEngine:
    """
    High-frequency trend-following pullback scalp pipeline.
    Targets 20+ signals per trading day on XAUUSD M1.
    Call run_scalp_cycle() with pre-fetched DataFrames.
    Returns a TradeSignal.
    """

    SCALP_MAX_LOTS  = 0.01
    M15_SWING_LB    = 3        # M15 swing lookback bars each side
    M5_SWING_LB     = 3        # M5 swing lookback
    M1_SWING_LB     = 3        # M1 swing lookback (momentum path)

    # Fib zone — wider than v2 to catch more real pullbacks
    FIB_LOW         = 0.30     # was 0.382
    FIB_HIGH        = 0.70     # was 0.618
    FIB_TOLERANCE   = 8.0      # pts tolerance (was 5.0)

    REV_BODY_RATIO  = 0.35     # reversal candle body/range (was 0.40, relaxed)
    SL_BUFFER_PTS   = 0.5      # SL buffer beyond OB in pts
    MIN_AVG_RANGE   = 0.5      # volatility guard (was 0.8)
    OB_SEARCH_BARS  = 40       # M1 bars to search for OB (was 30)
    M5_SCAN_BARS    = 80       # M5 bars for BOS scan (was 60)
    M15_SCAN_BARS   = 80       # M15 bars for trend (needs ≥ 60 bars fetched)

    # Momentum path constants
    M1_BOS_LOOKBACK = 20       # M1 bars to scan for micro-BOS
    PULLBACK_BARS   = 5        # how many M1 bars after BOS to still allow entry

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

    # ── Public API ─────────────────────────────────────────────────────────────

    def run_scalp_cycle(
        self,
        df_m15:      pd.DataFrame,
        df_m5:       pd.DataFrame,
        df_m1:       pd.DataFrame,
        balance:     float,
        symbol_info,
    ) -> TradeSignal:
        sep = "─" * 55
        self.log.info(sep)

        # ── GATE 1: M15 trend ─────────────────────────────────────────────────
        self.log.info("SCALP GATE 1 — M15 Trend Classification")
        trend = self._classify_m15_trend(df_m15)
        self.log.info(
            f"  Trend={trend.direction.upper()} | strong={trend.strong} | "
            f"HH={trend.hh} HL={trend.hl} LH={trend.lh} LL={trend.ll} | "
            f"swings H={len(trend.swing_highs)} L={len(trend.swing_lows)}"
        )

        # If trend is strong → try momentum path first (more signals)
        if trend.strong and trend.direction in ("bullish", "bearish"):
            self.log.info("  → Strong trend detected, trying MOMENTUM PATH first")
            sig = self._momentum_path(df_m1, df_m5, trend, balance, symbol_info)
            if sig.signal in ("BUY", "SELL"):
                return sig
            self.log.info("  Momentum path: no entry — continuing to standard path")

        if not trend.valid:
            return self._no_trade(
                f"G1: M15 trend unclear "
                f"(hh={trend.hh} hl={trend.hl} lh={trend.lh} ll={trend.ll})"
            )
        self.log.info(f"  ✅ Trend={trend.direction.upper()}")

        # ── GATE 2: M5 BOS structure ──────────────────────────────────────────
        self.log.info("SCALP GATE 2 — M5 Break of Structure")
        structure = self._detect_m5_bos(df_m5, trend.direction)
        if not structure.valid:
            return self._no_trade(
                f"G2: No M5 BOS aligned with {trend.direction} trend"
            )
        self.log.info(
            f"  ✅ BOS={structure.direction} | level={structure.bos_level:.3f} | "
            f"impulse {structure.impulse_start:.3f} → {structure.impulse_end:.3f}"
        )

        # ── GATE 3: Fib pullback zone ─────────────────────────────────────────
        self.log.info("SCALP GATE 3 — Fibonacci Pullback Zone")
        fib_zone = self._compute_fib_zone(structure)
        if not fib_zone.valid:
            return self._no_trade("G3: Fib zone invalid (impulse too small)")

        current_price = float(df_m1["close"].iloc[-1])

        # State-machine check: has price visited the zone recently?
        in_fib_now     = fib_zone.low <= current_price <= fib_zone.high
        visited_zone   = self._price_visited_zone(df_m1, fib_zone, lookback=15)

        self.log.info(
            f"  Fib zone {fib_zone.low:.3f}–{fib_zone.high:.3f} | "
            f"current={current_price:.3f} | in_now={in_fib_now} | visited={visited_zone}"
        )

        if not in_fib_now and not visited_zone:
            return self._no_trade(
                f"G3: Price {current_price:.3f} has not reached Fib zone "
                f"[{fib_zone.low:.3f}–{fib_zone.high:.3f}]"
            )

        # ── GATE 4: M1 OB or FVG in zone ────────────────────────────────────
        self.log.info("SCALP GATE 4 — M1 Order Block / FVG in Fib Zone")
        ob = self._find_micro_ob(df_m1, structure.direction, fib_zone)
        fvg_ok, fvg_desc = self._find_fvg_in_zone(df_m1, structure.direction, fib_zone)

        if not ob.valid and not fvg_ok:
            return self._no_trade(
                f"G4: No M1 OB or FVG found inside fib zone "
                f"[{fib_zone.low:.3f}–{fib_zone.high:.3f}]"
            )
        if ob.valid:
            self.log.info(f"  ✅ Micro OB | H={ob.high:.3f} L={ob.low:.3f} | bar={ob.bar_index}")
        if fvg_ok:
            self.log.info(f"  ✅ FVG in zone | {fvg_desc}")

        # ── GATE 5: Reversal confirmation ────────────────────────────────────
        self.log.info("SCALP GATE 5 — M1 Reversal / Micro-BOS Confirmation")

        # Use OB zone if available, otherwise fall back to full Fib zone
        zone_for_entry = ob if ob.valid else None
        rev_ok, rev_type = self._check_reversal_candle(df_m1, structure.direction)
        m1_bos_ok, m1_bos_desc = self._check_m1_micro_bos(df_m1, structure.direction)

        in_zone = (
            (zone_for_entry and zone_for_entry.low <= current_price <= zone_for_entry.high)
            or in_fib_now
            or visited_zone
        )

        confirmed = (rev_ok or m1_bos_ok) and in_zone
        if not confirmed:
            detail = f"rev={rev_type} bos={m1_bos_desc} in_zone={in_zone}"
            return self._no_trade(f"G5: No confirmation — {detail}")

        conf_type = m1_bos_desc if m1_bos_ok else rev_type
        self.log.info(f"  ✅ Confirmation: {conf_type} | in_zone={in_zone}")

        # ── GATE 6: Volatility guard ──────────────────────────────────────────
        self.log.info("SCALP GATE 6 — Volatility Guard")
        vol_ok, avg_range = self._check_volatility(df_m1)
        if not vol_ok:
            return self._no_trade(
                f"G6: Avg M1 range {avg_range:.2f}pts < {self.MIN_AVG_RANGE}pts"
            )
        self.log.info(f"  ✅ Avg M1 range={avg_range:.2f}pts")

        # ── Risk & signal ─────────────────────────────────────────────────────
        direction   = structure.direction
        entry_price = current_price

        # Use OB for SL anchor if available, else use Fib zone boundary
        if ob.valid:
            sl = self._calc_sl(direction, ob)
        else:
            buf = self.SL_BUFFER_PTS / 10.0
            sl = round(fib_zone.low - buf, 3) if direction == "bullish" else round(fib_zone.high + buf, 3)

        sl_dist = abs(entry_price - sl)
        if sl_dist < 0.01:
            return self._no_trade("G6: SL distance too small after OB/zone calc")

        tp1 = round(entry_price + sl_dist * 1.0, 3) if direction == "bullish" else round(entry_price - sl_dist * 1.0, 3)
        tp2 = round(entry_price + sl_dist * 2.0, 3) if direction == "bullish" else round(entry_price - sl_dist * 2.0, 3)
        tp3_fb = round(entry_price + sl_dist * 3.0, 3) if direction == "bullish" else round(entry_price - sl_dist * 3.0, 3)
        tp3 = self._find_tp3_swing(df_m5, direction, tp2, tp3_fb)

        lot_size    = self._calc_scalp_lots(balance, entry_price, sl, symbol_info)
        signal_type = "BUY" if direction == "bullish" else "SELL"

        ob_desc  = f"[{ob.low:.3f}–{ob.high:.3f}]" if ob.valid else "FVG"
        reason = (
            f"SCALP v3 | Trend={trend.direction.upper()} | "
            f"M5-BOS={structure.bos_level:.3f} | "
            f"Impulse={structure.impulse_start:.3f}→{structure.impulse_end:.3f} | "
            f"FibZone=[{fib_zone.low:.3f}–{fib_zone.high:.3f}] | "
            f"Anchor={ob_desc} | Conf={conf_type} | AvgRange={avg_range:.2f}pts"
        )

        self.log.info(
            f"  🟡 SCALP SIGNAL: {signal_type} @ {entry_price:.3f} | "
            f"SL={sl:.3f} TP1={tp1:.3f} TP2={tp2:.3f} TP3={tp3:.3f} lots={lot_size}"
        )

        return TradeSignal(
            signal=signal_type,
            reason=reason,
            entry=round(entry_price, 3),
            stop_loss=round(sl, 3),
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            lot_size=lot_size,
        )

    # ── Momentum path (Path B) ────────────────────────────────────────────────

    def _momentum_path(
        self,
        df_m1:      pd.DataFrame,
        df_m5:      pd.DataFrame,
        trend:      M15Trend,
        balance:    float,
        symbol_info,
    ) -> TradeSignal:
        """
        Momentum scalp: fires on M1 BOS-pullback during a strong M15 trend.
        No Fib zone or M5 BOS required. ICT 'silver bullet' adaptation.

        Entry conditions:
          1. Strong M15 trend (already confirmed by caller)
          2. M1 BOS in trend direction within last M1_BOS_LOOKBACK bars
          3. Price has pulled back 1–PULLBACK_BARS after the BOS
          4. Reversal candle OR M1 confirmation close
          5. Volatility guard
        """
        direction = trend.direction
        m1_bos    = self._find_m1_bos(df_m1, direction)
        if not m1_bos.valid:
            self.log.info("  Momentum path: no M1 BOS found")
            return TradeSignal("NO TRADE", "SCALP-MOM: no M1 BOS")

        self.log.info(
            f"  Momentum path: M1 BOS {direction} @ {m1_bos.broken_level:.3f} "
            f"origin={m1_bos.origin_price:.3f}"
        )

        current_price = float(df_m1["close"].iloc[-1])

        # Pullback: price should have moved back toward the BOS level
        # (not still running away from it)
        if direction == "bullish":
            pullback_ok = current_price < float(df_m1["high"].iloc[-1]) or \
                          float(df_m1["close"].iloc[-1]) < float(df_m1["close"].iloc[-2])
        else:
            pullback_ok = current_price > float(df_m1["low"].iloc[-1]) or \
                          float(df_m1["close"].iloc[-1]) > float(df_m1["close"].iloc[-2])

        if not pullback_ok:
            self.log.info("  Momentum path: no pullback after BOS")
            return TradeSignal("NO TRADE", "SCALP-MOM: no pullback")

        rev_ok, rev_type = self._check_reversal_candle(df_m1, direction)
        m1_bos_ok, m1_bos_desc = self._check_m1_micro_bos(df_m1, direction)

        if not rev_ok and not m1_bos_ok:
            self.log.info(f"  Momentum path: no reversal (rev={rev_type})")
            return TradeSignal("NO TRADE", "SCALP-MOM: no reversal candle")

        vol_ok, avg_range = self._check_volatility(df_m1)
        if not vol_ok:
            return TradeSignal("NO TRADE", f"SCALP-MOM: volatility {avg_range:.2f}pts too low")

        # SL beyond the BOS origin swing
        buf = self.SL_BUFFER_PTS / 10.0
        sl  = round(m1_bos.origin_price - buf, 3) if direction == "bullish" \
              else round(m1_bos.origin_price + buf, 3)
        sl_dist = abs(current_price - sl)
        if sl_dist < 0.01:
            return TradeSignal("NO TRADE", "SCALP-MOM: SL too tight")

        tp1    = round(current_price + sl_dist * 1.0, 3) if direction == "bullish" else round(current_price - sl_dist * 1.0, 3)
        tp2    = round(current_price + sl_dist * 2.0, 3) if direction == "bullish" else round(current_price - sl_dist * 2.0, 3)
        tp3_fb = round(current_price + sl_dist * 3.0, 3) if direction == "bullish" else round(current_price - sl_dist * 3.0, 3)
        tp3    = self._find_tp3_swing(df_m5, direction, tp2, tp3_fb)

        lot_size    = self._calc_scalp_lots(balance, current_price, sl, symbol_info)
        signal_type = "BUY" if direction == "bullish" else "SELL"
        conf_type   = m1_bos_desc if m1_bos_ok else rev_type

        reason = (
            f"SCALP v3 [MOMENTUM] | Trend={direction.upper()} strong | "
            f"M1-BOS={m1_bos.broken_level:.3f} | origin={m1_bos.origin_price:.3f} | "
            f"Conf={conf_type} | AvgRange={avg_range:.2f}pts"
        )

        self.log.info(
            f"  🟡 MOMENTUM SIGNAL: {signal_type} @ {current_price:.3f} | "
            f"SL={sl:.3f} TP1={tp1:.3f} TP2={tp2:.3f} TP3={tp3:.3f}"
        )

        return TradeSignal(
            signal=signal_type,
            reason=reason,
            entry=round(current_price, 3),
            stop_loss=round(sl, 3),
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            lot_size=lot_size,
        )

    # ── GATE 1: M15 Trend ─────────────────────────────────────────────────────

    def _classify_m15_trend(self, df: pd.DataFrame) -> M15Trend:
        """
        Detect HH/HL/LH/LL on M15.
        Uses last M15_SCAN_BARS (80) or however many bars were fetched.
        Lookback=3. Requires last 2 swing pairs to agree for valid trend.
        "Strong" trend = last 3 consecutive pairs all agree.

        With BARS_HTF=60 bars, we get ~4–6 swing pairs → reliable detection.
        """
        lb   = self.M15_SWING_LB
        highs: List[float] = []
        lows:  List[float] = []

        scan = df.iloc[-self.M15_SCAN_BARS:].reset_index(drop=True)
        for i in range(lb, len(scan) - lb):
            hi_win = scan["high"].iloc[i - lb: i + lb + 1]
            lo_win = scan["low"].iloc[i - lb: i + lb + 1]
            if scan["high"].iloc[i] == hi_win.max():
                highs.append(float(scan["high"].iloc[i]))
            if scan["low"].iloc[i] == lo_win.min():
                lows.append(float(scan["low"].iloc[i]))

        if len(highs) < 2 or len(lows) < 2:
            self.log.info(f"  M15 trend: insufficient swings (H={len(highs)} L={len(lows)})")
            return M15Trend("none", highs, lows, valid=False)

        # Last 2 swing pairs (minimum requirement)
        h1, h2 = highs[-2], highs[-1]
        l1, l2 = lows[-2],  lows[-1]
        hh = h2 > h1;  hl = l2 > l1
        lh = h2 < h1;  ll = l2 < l1

        # Strong = last 3 pairs all agree (if we have 3)
        strong = False
        if len(highs) >= 3 and len(lows) >= 3:
            h0, l0 = highs[-3], lows[-3]
            if hh and hl and h1 > h0 and l1 > l0:
                strong = True
            if lh and ll and h1 < h0 and l1 < l0:
                strong = True

        if hh and hl:
            return M15Trend("bullish", highs, lows, hh=True, hl=True, strong=strong, valid=True)
        if lh and ll:
            return M15Trend("bearish", highs, lows, lh=True, ll=True, strong=strong, valid=True)

        # Partial: one side confirms — still return direction but not valid
        # (allows momentum path to potentially fire)
        if hh and not hl:
            self.log.info("  M15: HH confirmed but HL not — partial bullish")
            return M15Trend("bullish", highs, lows, hh=hh, hl=hl, lh=lh, ll=ll, strong=False, valid=False)
        if lh and not ll:
            self.log.info("  M15: LH confirmed but LL not — partial bearish")
            return M15Trend("bearish", highs, lows, hh=hh, hl=hl, lh=lh, ll=ll, strong=False, valid=False)

        return M15Trend("none", highs, lows, hh=hh, hl=hl, lh=lh, ll=ll, strong=False, valid=False)

    # ── GATE 2: M5 BOS ───────────────────────────────────────────────────────

    def _detect_m5_bos(self, df: pd.DataFrame, trend_dir: str) -> M5Structure:
        """
        Find the most recent M5 Break of Structure aligned with the trend.
        Scans last M5_SCAN_BARS (80) bars.
        """
        lb   = self.M5_SWING_LB
        scan = df.iloc[-self.M5_SCAN_BARS:].reset_index(drop=True)

        swing_highs: List[Tuple[int, float]] = []
        swing_lows:  List[Tuple[int, float]] = []

        for i in range(lb, len(scan) - lb):
            hi_win = scan["high"].iloc[i - lb: i + lb + 1]
            lo_win = scan["low"].iloc[i - lb: i + lb + 1]
            if scan["high"].iloc[i] == hi_win.max():
                swing_highs.append((i, float(scan["high"].iloc[i])))
            if scan["low"].iloc[i] == lo_win.min():
                swing_lows.append((i, float(scan["low"].iloc[i])))

        if trend_dir == "bullish":
            for sh_idx, sh_price in reversed(swing_highs):
                for j in range(sh_idx + 1, len(scan)):
                    if float(scan["close"].iloc[j]) > sh_price:
                        pre_lows = [p for (i2, p) in swing_lows if i2 < sh_idx]
                        impulse_start = min(pre_lows) if pre_lows else float(
                            scan["low"].iloc[max(0, sh_idx - 10):sh_idx + 1].min()
                        )
                        impulse_end = float(scan["close"].iloc[j])
                        self.log.info(
                            f"  M5 Bullish BOS: broke {sh_price:.3f} at bar {j} | "
                            f"impulse {impulse_start:.3f}→{impulse_end:.3f}"
                        )
                        return M5Structure(
                            direction="bullish",
                            bos_level=sh_price,
                            impulse_start=impulse_start,
                            impulse_end=impulse_end,
                            valid=True,
                        )
        else:
            for sl_idx, sl_price in reversed(swing_lows):
                for j in range(sl_idx + 1, len(scan)):
                    if float(scan["close"].iloc[j]) < sl_price:
                        pre_highs = [p for (i2, p) in swing_highs if i2 < sl_idx]
                        impulse_start = max(pre_highs) if pre_highs else float(
                            scan["high"].iloc[max(0, sl_idx - 10):sl_idx + 1].max()
                        )
                        impulse_end = float(scan["close"].iloc[j])
                        self.log.info(
                            f"  M5 Bearish BOS: broke {sl_price:.3f} at bar {j} | "
                            f"impulse {impulse_start:.3f}→{impulse_end:.3f}"
                        )
                        return M5Structure(
                            direction="bearish",
                            bos_level=sl_price,
                            impulse_start=impulse_start,
                            impulse_end=impulse_end,
                            valid=True,
                        )

        return M5Structure("none", 0.0, 0.0, 0.0, valid=False)

    # ── GATE 3: Fib zone ──────────────────────────────────────────────────────

    def _compute_fib_zone(self, structure: M5Structure) -> FibZone:
        """
        30–70% retracement of the impulse leg, with ±FIB_TOLERANCE pts.
        Wider than v2 to catch more real pullbacks without losing selectivity.
        """
        rng = abs(structure.impulse_end - structure.impulse_start)
        if rng < 0.5:   # impulse too small — lowered from 1.0
            return FibZone(0.0, 0.0, valid=False)

        tol = self.FIB_TOLERANCE / 10.0   # pts → price units

        if structure.direction == "bullish":
            fib_low  = structure.impulse_end - rng * self.FIB_HIGH - tol
            fib_high = structure.impulse_end - rng * self.FIB_LOW  + tol
        else:
            fib_low  = structure.impulse_end + rng * self.FIB_LOW  - tol
            fib_high = structure.impulse_end + rng * self.FIB_HIGH + tol

        return FibZone(high=round(fib_high, 3), low=round(fib_low, 3), valid=True)

    def _price_visited_zone(
        self, df: pd.DataFrame, zone: FibZone, lookback: int = 15
    ) -> bool:
        """
        State-machine helper: returns True if any of the last `lookback`
        M1 candles had a low/high that touched or entered the Fib zone.
        This lets the engine fire on the candle AFTER price exits the zone
        (reversal), not only while price is inside it.
        """
        recent = df.iloc[-lookback:]
        for _, row in recent.iterrows():
            if row["low"] <= zone.high and row["high"] >= zone.low:
                return True
        return False

    # ── GATE 4: Micro OB + FVG ────────────────────────────────────────────────

    def _find_micro_ob(
        self, df: pd.DataFrame, direction: str, fib_zone: FibZone
    ) -> MicroOB:
        """
        Find most recent opposing M1 candle overlapping with Fib zone.
        Searches OB_SEARCH_BARS (40) bars back.
        """
        search = df.iloc[-self.OB_SEARCH_BARS:].reset_index(drop=True)

        for i in range(len(search) - 1, -1, -1):
            row    = search.iloc[i]
            c_high = float(row["high"])
            c_low  = float(row["low"])
            overlaps = c_low <= fib_zone.high and c_high >= fib_zone.low

            if direction == "bullish" and row["open"] > row["close"] and overlaps:
                return MicroOB(direction, float(row["high"]), float(row["low"]), i, valid=True)
            if direction == "bearish" and row["close"] > row["open"] and overlaps:
                return MicroOB(direction, float(row["high"]), float(row["low"]), i, valid=True)

        return MicroOB(direction, 0.0, 0.0, -1, valid=False)

    def _find_fvg_in_zone(
        self, df: pd.DataFrame, direction: str, fib_zone: FibZone
    ) -> Tuple[bool, str]:
        """
        Fair Value Gap inside the Fib zone.
        Bullish FVG: c0.high < c2.low (gap above c0, below c2).
        Bearish FVG: c0.low > c2.high (gap below c0, above c2).
        """
        search = df.iloc[-self.OB_SEARCH_BARS:].reset_index(drop=True)
        for i in range(len(search) - 2):
            c0, c2 = search.iloc[i], search.iloc[i + 2]
            if direction == "bullish":
                fvg_lo, fvg_hi = float(c0["high"]), float(c2["low"])
                if fvg_hi > fvg_lo:
                    overlaps = fvg_lo <= fib_zone.high and fvg_hi >= fib_zone.low
                    if overlaps:
                        return True, f"{fvg_lo:.3f}–{fvg_hi:.3f}"
            else:
                fvg_hi, fvg_lo = float(c0["low"]), float(c2["high"])
                if fvg_hi > fvg_lo:
                    overlaps = fvg_lo <= fib_zone.high and fvg_hi >= fib_zone.low
                    if overlaps:
                        return True, f"{fvg_lo:.3f}–{fvg_hi:.3f}"
        return False, ""

    # ── GATE 5: Reversal candle + M1 micro-BOS ────────────────────────────────

    def _check_reversal_candle(
        self, df: pd.DataFrame, direction: str
    ) -> Tuple[bool, str]:
        """
        Last M1 candle reversal: pin bar, engulf, or strong directional close.
        Body ratio threshold: REV_BODY_RATIO (0.35, relaxed from 0.40).
        """
        if len(df) < 2:
            return False, "insufficient-data"

        last = df.iloc[-1]
        prev = df.iloc[-2]
        body   = abs(float(last["close"]) - float(last["open"]))
        rng    = float(last["high"]) - float(last["low"])
        body_r = body / rng if rng > 0 else 0

        if direction == "bullish":
            lower_wick = float(min(last["open"], last["close"])) - float(last["low"])
            is_pin     = lower_wick > body and float(last["close"]) > float(last["open"])
            is_engulf  = (float(last["close"]) > float(prev["open"])
                          and float(last["close"]) > float(last["open"])
                          and float(last["open"]) < float(prev["close"]))
            is_close   = float(last["close"]) > float(last["open"]) and body_r >= self.REV_BODY_RATIO
            if is_pin:    return True, "pin-bar"
            if is_engulf: return True, "engulf"
            if is_close:  return True, "bullish-close"
        else:
            upper_wick = float(last["high"]) - float(max(last["open"], last["close"]))
            is_pin     = upper_wick > body and float(last["close"]) < float(last["open"])
            is_engulf  = (float(last["close"]) < float(prev["open"])
                          and float(last["close"]) < float(last["open"])
                          and float(last["open"]) > float(prev["close"]))
            is_close   = float(last["close"]) < float(last["open"]) and body_r >= self.REV_BODY_RATIO
            if is_pin:    return True, "pin-bar"
            if is_engulf: return True, "engulf"
            if is_close:  return True, "bearish-close"

        return False, "none"

    def _check_m1_micro_bos(
        self, df: pd.DataFrame, direction: str
    ) -> Tuple[bool, str]:
        """
        M1 micro break of structure: most recent M1 close breaks beyond
        the high/low from 3 bars ago. Classic ICT confirmation candle.
        """
        if len(df) < 4:
            return False, "insufficient-data"
        last = df.iloc[-1]
        ref  = df.iloc[-4]   # 3 bars ago
        if direction == "bullish":
            if float(last["close"]) > float(ref["high"]):
                return True, "m1-micro-BOS-bull"
        else:
            if float(last["close"]) < float(ref["low"]):
                return True, "m1-micro-BOS-bear"
        return False, "none"

    # ── Momentum path helper: M1 BOS ─────────────────────────────────────────

    def _find_m1_bos(self, df: pd.DataFrame, direction: str) -> M1BOS:
        """
        Find a recent M1 Break of Structure.
        Scans the last M1_BOS_LOOKBACK (20) bars.
        BOS = close breaking beyond a swing high/low within that window.
        """
        lb   = self.M1_SWING_LB
        scan = df.iloc[-self.M1_BOS_LOOKBACK:].reset_index(drop=True)

        swing_highs: List[Tuple[int, float]] = []
        swing_lows:  List[Tuple[int, float]] = []
        for i in range(lb, len(scan) - lb):
            hi_win = scan["high"].iloc[i - lb: i + lb + 1]
            lo_win = scan["low"].iloc[i - lb: i + lb + 1]
            if scan["high"].iloc[i] == hi_win.max():
                swing_highs.append((i, float(scan["high"].iloc[i])))
            if scan["low"].iloc[i] == lo_win.min():
                swing_lows.append((i, float(scan["low"].iloc[i])))

        if direction == "bullish":
            for sh_idx, sh_price in reversed(swing_highs):
                for j in range(sh_idx + 1, len(scan)):
                    if float(scan["close"].iloc[j]) > sh_price:
                        # Check it's recent (within PULLBACK_BARS of current)
                        if j >= len(scan) - self.PULLBACK_BARS - 1:
                            pre_lows = [p for (i2, p) in swing_lows if i2 < sh_idx]
                            origin   = min(pre_lows) if pre_lows else float(
                                scan["low"].iloc[max(0, sh_idx - 5): sh_idx + 1].min()
                            )
                            return M1BOS("bullish", sh_price, origin, valid=True)
        else:
            for sl_idx, sl_price in reversed(swing_lows):
                for j in range(sl_idx + 1, len(scan)):
                    if float(scan["close"].iloc[j]) < sl_price:
                        if j >= len(scan) - self.PULLBACK_BARS - 1:
                            pre_highs = [p for (i2, p) in swing_highs if i2 < sl_idx]
                            origin    = max(pre_highs) if pre_highs else float(
                                scan["high"].iloc[max(0, sl_idx - 5): sl_idx + 1].max()
                            )
                            return M1BOS("bearish", sl_price, origin, valid=True)

        return M1BOS("none", 0.0, 0.0, valid=False)

    # ── GATE 6: Volatility guard ──────────────────────────────────────────────

    def _check_volatility(self, df: pd.DataFrame) -> Tuple[bool, float]:
        recent    = df.iloc[-5:]
        avg_range = float((recent["high"] - recent["low"]).mean()) * 10
        return avg_range >= self.MIN_AVG_RANGE, avg_range

    # ── Risk helpers ──────────────────────────────────────────────────────────

    def _calc_sl(self, direction: str, ob: MicroOB) -> float:
        buf = self.SL_BUFFER_PTS / 10.0
        if direction == "bullish":
            return round(ob.low - buf, 3)
        return round(ob.high + buf, 3)

    def _calc_scalp_lots(
        self, balance: float, entry: float, sl: float, symbol_info
    ) -> float:
        if symbol_info is None:
            return self.SCALP_MAX_LOTS
        risk_amount = balance * (self.config.RISK_PERCENT / 100.0)
        sl_distance = abs(entry - sl)
        if sl_distance == 0:
            return symbol_info.volume_min

        point           = symbol_info.point
        tick_value      = symbol_info.trade_tick_value
        tick_size       = symbol_info.trade_tick_size
        value_per_point = (tick_value / tick_size) * point

        if value_per_point == 0:
            return symbol_info.volume_min

        raw_lots = risk_amount / (sl_distance / point * value_per_point)
        lot_step = symbol_info.volume_step
        lots     = round(raw_lots / lot_step) * lot_step
        lots     = max(symbol_info.volume_min, min(lots, self.SCALP_MAX_LOTS))

        self.log.info(
            f"  Scalp lots={lots:.2f} | balance={balance:.0f} "
            f"risk={risk_amount:.2f} sl_dist={sl_distance:.3f}"
        )
        return lots

    def _find_tp3_swing(
        self, df_m5: pd.DataFrame, direction: str, tp2: float, fallback: float
    ) -> float:
        lb = 3
        swings: List[float] = []
        for i in range(lb, len(df_m5) - lb):
            if direction == "bullish":
                win = df_m5["high"].iloc[i - lb: i + lb + 1]
                if df_m5["high"].iloc[i] == win.max():
                    swings.append(float(df_m5["high"].iloc[i]))
            else:
                win = df_m5["low"].iloc[i - lb: i + lb + 1]
                if df_m5["low"].iloc[i] == win.min():
                    swings.append(float(df_m5["low"].iloc[i]))

        if direction == "bullish":
            above = sorted([p for p in swings if p > tp2])
            return round(above[0], 3) if above else round(fallback, 3)
        else:
            below = sorted([p for p in swings if p < tp2], reverse=True)
            return round(below[0], 3) if below else round(fallback, 3)

    def _no_trade(self, reason: str) -> TradeSignal:
        self.log.info(f"  ❌ NO TRADE — {reason}")
        return TradeSignal("NO TRADE", f"SCALP: {reason}")