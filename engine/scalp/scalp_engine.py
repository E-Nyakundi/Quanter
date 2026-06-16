"""
engine/scalp_engine.py
======================
ScalpEngine v4 — Trend + Breakout Scalp Strategy
No Fibonacci. No zone waiting. Fires on price action.

TARGET: 20+ signals per trading day on XAUUSD M1.

WHY v3 FAILED
-------------
Gate 3 (Fib 30–70%) waited for price to retrace into a zone calculated from
a historical impulse. During a live trending move, price never retraces that
far — it just keeps pushing. Result: 0 signals across hundreds of cycles.

v4 PHILOSOPHY
-------------
Don't wait for price to come to a zone. Follow what price is DOING right now.
Two independent paths, both require trend agreement:

PATH A — BOS PULLBACK (trend continuation)
-------------------------------------------
1. M15 micro-trend: last 10 M15 closes slope bullish/bearish (simple EMA or
   close[0] vs close[-9] comparison + mid-point test)
2. M5 BOS: most recent M5 close breaks a swing high/low
3. M1 pullback: price retraces toward the BOS level (within BOS_PULL_BUFFER)
4. M1 reversal or micro-BOS confirms re-entry in trend direction
5. Volatility guard

PATH B — BREAKOUT (range expansion)
-------------------------------------
1. M15 micro-trend confirms direction (same as Path A gate 1)
2. M1 consolidation: last CONS_BARS (10) M1 candles have range < CONS_MAX_RANGE pts
3. Breakout: current M1 close breaks above/below the consolidation high/low
   by at least BREAKOUT_BUFFER pts, in trend direction
4. Breakout candle body ≥ BREAKOUT_BODY_RATIO of its range (no wicks faking out)
5. Volatility guard (must be moving, not dead)

RISK
----
  SL: beyond consolidation boundary or BOS origin + 0.5pt buffer
  Exit: 1000-point (100-pip) client-side trailing stop — no fixed TP.
  TP1/TP2/TP3 on TradeSignal are R-multiple reference levels for logging only.
  Lot size: fixed-fractional risk% of account balance (scales as balance grows).
"""

import logging
from dataclasses import dataclass, field
from datetime import timezone
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

from core.config import Config
from core.models import TradeSignal
# Phase 8.1: Import centralised session constants so changing them in
# session_filter.py automatically propagates here.
from core.session_filter import SCALP_HOUR_START, SCALP_HOUR_END
from engine.scalp.bayes_filter import BayesianGateFilter


# ── Sub-models ────────────────────────────────────────────────────────────────

@dataclass
class M15Trend:
    direction:    str    # 'bullish' | 'bearish' | 'none'
    slope_pts:    float  # close[-1] - close[-10] in price units
    valid:        bool  = False
    acceleration: float = 0.0   # Phase 13.2: 2nd derivative of poly fit
    r_squared:    float = 0.0   # Phase 13.2: goodness of fit (0–1)


@dataclass
class M5BOS:
    direction:     str
    bos_level:     float   # the swing that was broken
    impulse_start: float   # swing extreme before the break (SL anchor)
    valid: bool = False


@dataclass
class Consolidation:
    high:      float
    low:       float
    bar_count: int
    range_pts: float
    valid: bool = False


# ── Engine ────────────────────────────────────────────────────────────────────

class ScalpEngine:
    """
    Two-path scalp engine. No Fibonacci.
    Path A: BOS-pullback trend continuation.
    Path B: Tight-range breakout in trend direction.
    """

    # ── Trend (M15, last 10 candles) ──────────────────────────────────────────
    TREND_BARS        = 4    # how many M15 bars define the micro-trend
    # TREND_MIN_SLOPE is in raw price units (slope = close[-1] - close[0] in price).
    # XAUUSD: 2.0 price = $2.00 min move over 4 M15 bars. No unit conversion needed.
    TREND_MIN_SLOPE   = 2.0   # minimum slope in price units — NOT points, do NOT scale

    # ── M5 BOS (Path A) ───────────────────────────────────────────────────────
    M5_SWING_LB       = 3     # pivot lookback each side
    M5_SCAN_BARS      = 200    # how far back to search for BOS

    # ── Pullback gate (Path A) ────────────────────────────────────────────────
    # BOS_PULL_BUFFER in MT5 points. Multiplied by point * point_scale at runtime.
    BOS_PULL_BUFFER   = 3.0   # pts: how close to BOS level counts as "pulled back"
    PULL_LOOKBACK     = 20    # M1 bars to scan for pullback touch

    # ── Continuation entry (Path A, no-retrace trending markets) ─────────────
    # CONT_EXTEND_PTS in MT5 points. 5.0 pts = 0.05 price units.
    # Compared against extend_pts computed via (price_diff / 0.01). Correct.
    CONT_EXTEND_PTS   = 5.0   # pts price must be past BOS before we allow cont.
    CONT_M1_BARS      = 10     # M1 bars to look back for the micro-BOS

    # ── Breakout (Path B) ─────────────────────────────────────────────────────
    CONS_BARS         = 5    # M1 bars that form the consolidation
    # CONS_MAX_RANGE in MT5 points. range_pts computed via (price_range / point).
    # Compared against CONS_MAX_RANGE * point_scale at runtime.
    CONS_MAX_RANGE    = 200.0  # pts: max high-low range to call it consolidation
    # BREAKOUT_BUFFER in MT5 points. Multiplied by point * point_scale at runtime.
    BREAKOUT_BUFFER   = 5   # pts: close must exceed boundary by this much
    BREAKOUT_BODY_RATIO = 0.40 # breakout candle body/range minimum

    # ── Shared ────────────────────────────────────────────────────────────────
    # SL_BUFFER_PTS in MT5 points. Multiplied by point * point_scale at runtime.
    SL_BUFFER_PTS     = 0.5   # pts beyond anchor for SL
    # MIN_AVG_RANGE in MT5 points. avg_range = price_range / point at runtime,
    # then compared against MIN_AVG_RANGE * point_scale — handles all brokers.
    MIN_AVG_RANGE     = 20.0  # pts: volatility guard (avg of last 5 M1 ranges)
    REV_BODY_RATIO    = 0.30  # reversal candle minimum body ratio (Path A)

    # ── BOS cooldown (Fix 1) ──────────────────────────────────────────────────
    # Once a signal fires on a BOS level, suppress any new signal within
    # BOS_COOLDOWN_PTS price units of that same level.  A level is "expired"
    # when current price has moved BOS_EXPIRE_PTS beyond it in the trade
    # direction, meaning the structure has been used up and a fresh BOS is needed.
    BOS_COOLDOWN_PTS  = 3.0   # pts: proximity to a fired level → blocked
    BOS_EXPIRE_PTS    = 100.0  # pts: how far price must move for the level to clear

    # ── Edge verification / lot-size compounding (Fix 3) ─────────────────────
    # Lot size only escalates from BASE_RISK_PCT to RISK_PERCENT once the live
    # running record shows at least EDGE_MIN_TRADES completed trades with a
    # win-rate ≥ EDGE_MIN_WINRATE.  Until then the engine trades at BASE_RISK_PCT.
    # This prevents the compounding drawdown problem when the edge isn't confirmed.
    EDGE_MIN_TRADES   = 5    # need this many closed trades before scaling up
    EDGE_MIN_WINRATE  = 0.52  # 52% minimum win-rate to unlock full risk %
    BASE_RISK_PCT     = 0.50  # conservative risk until edge is proven

    def __init__(self, config: Config):
        self.config = config
        self.log    = logging.getLogger(__name__)

        # BOS cooldown registry: list of (bos_level, direction) tuples
        self._fired_bos: List[Tuple[float, str]] = []

        # Edge tracker: running record of closed trades
        # Call record_trade_result(won: bool) from executor/backtester after exit.
        self._edge_wins:   int = 0
        self._edge_losses: int = 0

        # Phase 13.4: Bayesian signal quality filter
        self._bayes = BayesianGateFilter()

    # ── Edge tracking public API ───────────────────────────────────────────────

    def record_trade_result(self, won: bool, path: str = "", session: str = "") -> None:
        """
        Call this after each trade closes to update the edge tracker.
        Optionally pass path and session to also update the Bayesian filter.
        """
        if won:
            self._edge_wins += 1
        else:
            self._edge_losses += 1
        # Phase 13.4: also update Bayesian bucket if labels provided
        if path and session:
            self._bayes.update(path, session, won)

    def _effective_risk_pct(self) -> float:
        """
        Return the risk % to use for the current trade.
        Until EDGE_MIN_TRADES have been recorded with ≥ EDGE_MIN_WINRATE,
        use BASE_RISK_PCT (conservative).  Once proven, use config.RISK_PERCENT.
        """
        total = self._edge_wins + self._edge_losses
        if total < self.EDGE_MIN_TRADES:
            self.log.info(
                f"  Edge unproven ({total}/{self.EDGE_MIN_TRADES} trades) — "
                f"using BASE risk {self.BASE_RISK_PCT}%"
            )
            return self.BASE_RISK_PCT
        wr = self._edge_wins / total
        if wr < self.EDGE_MIN_WINRATE:
            self.log.info(
                f"  Edge insufficient (WR={wr:.1%} < {self.EDGE_MIN_WINRATE:.0%}) — "
                f"using BASE risk {self.BASE_RISK_PCT}%"
            )
            return self.BASE_RISK_PCT
        self.log.info(
            f"  Edge proven ({total} trades, WR={wr:.1%}) — "
            f"using FULL risk {self.config.RISK_PERCENT}%"
        )
        return self.config.RISK_PERCENT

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

        # ── SESSION FILTER: London + NY overlap only ──────────────────────────
        # Phase 8.1: Use centralised SCALP_HOUR_START/END from session_filter.
        # Phase 1.2: Safely extract UTC hour whether timestamp is tz-aware or naive.
        last_bar_time = df_m1.iloc[-1]["time"]   # pd.Timestamp
        if hasattr(last_bar_time, "tzinfo") and last_bar_time.tzinfo is not None:
            utc_hour = last_bar_time.astimezone(timezone.utc).hour
        else:
            utc_hour = last_bar_time.hour  # naive — assumed UTC (MT5 server time)
        self.log.info(
            f"  Session check: raw_time={last_bar_time} → UTC hour={utc_hour}"
        )
        # The outer session gate in system.py already handled LONDON_NY / ALL_SESSIONS
        # / 24HR filtering.  This inner gate refines to London/NY hours specifically
        # when the engine is running in LONDON_NY mode (the default scalp mode).
        # When session_mode is ALL_SESSIONS or 24HR, skip this inner gate so the
        # outer gate's decision stands.
        session_mode = getattr(self.config, "SESSION_MODE", "LONDON_NY")
        if session_mode == "LONDON_NY":
            if not (SCALP_HOUR_START <= utc_hour < SCALP_HOUR_END):
                return self._no_trade(
                    f"SESSION: outside London/NY window "
                    f"(UTC hour={utc_hour}, need {SCALP_HOUR_START}–{SCALP_HOUR_END - 1})"
                )
        self.log.info(f"  ✅ Session OK (UTC hour={utc_hour})")

        # ── Derive live point value once — used throughout this cycle ────────
        point_live  = symbol_info.point if symbol_info is not None else 0.001
        # Constants were written assuming point=0.01 (2 dp, standard brokers).
        # Exness XAUUSDm uses point=0.001 (3 dp), so scale up by 10× to keep
        # all threshold distances (SL buffer, BOS buffer, etc.) correct.
        point_scale = round(0.01 / point_live)  # 1 for standard, 10 for Exness

        # ── GATE 1: M15 micro-trend (last 10 candles) ─────────────────────────
        self.log.info("SCALP GATE 1 — M15 Micro-Trend (last 10 candles)")
        trend = self._classify_m15_trend(df_m15, point_live, point_scale)
        self.log.info(
            f"  Trend={trend.direction.upper()} | slope={trend.slope_pts:+.3f}pts "
            f"accel={'↑' if trend.acceleration > 0 else '↓'} "
            f"R²={trend.r_squared:.2f} | valid={trend.valid}"
        )
        if not trend.valid:
            return self._no_trade(
                f"G1: M15 trend unclear (slope={trend.slope_pts:+.2f}pts, "
                f"need ≥{self.TREND_MIN_SLOPE}pts)"
            )
        self.log.info(f"  ✅ Trend={trend.direction.upper()}")

        # ── Phase 13.3: Multi-TF Confluence (log-only — activate after 2 weeks) ──
        confluence = self._confluence_score(df_m15, df_m5, df_m1)
        self.log.info(f"  Confluence score: {confluence:+.3f}")
        # After 2 weeks of observation, activate as hard gate:
        # if abs(confluence) < 0.4:
        #     return self._no_trade(f"G1: Weak confluence ({confluence:+.3f})")

        # ── Phase 13.4: Bayesian filter (wired below in _build_signal via record_trade_result) ──

        # ── Try PATH B first (breakout — fires more often) ────────────────────
        self.log.info("SCALP PATH B — Breakout Check")
        sig_b = self._breakout_path(df_m1, df_m5, trend, balance, symbol_info, point_live, point_scale)
        if sig_b.signal in ("BUY", "SELL"):
            return sig_b
        self.log.info("  Path B: no breakout setup — trying Path A (pullback)")

        # ── PATH A: M5 BOS + pullback ─────────────────────────────────────────
        self.log.info("SCALP PATH A — M5 BOS Pullback")

        self.log.info("  GATE 2 — M5 Break of Structure")
        bos = self._detect_m5_bos(df_m5, trend.direction)
        if not bos.valid:
            return self._no_trade(
                f"G2: No M5 BOS aligned with {trend.direction} trend"
            )
        self.log.info(
            f"  ✅ M5 BOS={bos.direction} | level={bos.bos_level:.3f} | "
            f"origin={bos.impulse_start:.3f}"
        )

        # ── BOS COOLDOWN CHECK (Fix 1) ────────────────────────────────────────
        current_price_for_cd = float(df_m1["close"].iloc[-1])
        blocked, cd_reason = self._is_bos_on_cooldown(
            bos.bos_level, bos.direction, current_price_for_cd, point_live, point_scale
        )
        if blocked:
            return self._no_trade(f"BOS-CD: {cd_reason}")

        self.log.info("  GATE 3 — M1 Pullback to BOS Level (or continuation)")
        current_price = float(df_m1["close"].iloc[-1])
        pulled_back   = self._has_pulled_back(df_m1, bos, point_live, point_scale)

        # Distance price has moved past the BOS level (in points).
        # Uses live symbol_info.point so the scale matches executor.py.
        if bos.direction == "bullish":
            extend_pts = (current_price - bos.bos_level) / point_live
        else:
            extend_pts = (bos.bos_level - current_price) / point_live

        in_continuation = extend_pts >= self.CONT_EXTEND_PTS

        self.log.info(
            f"  BOS={bos.bos_level:.3f} | current={current_price:.3f} | "
            f"buffer=±{self.BOS_PULL_BUFFER}pts | pulled_back={pulled_back} | "
            f"extend={extend_pts:.1f}pts | continuation={in_continuation}"
        )

        if not pulled_back and not in_continuation:
            return self._no_trade(
                f"G3: Price {current_price:.3f} has not pulled back to "
                f"BOS level {bos.bos_level:.3f} (±{self.BOS_PULL_BUFFER}pts) "
                f"and is only {extend_pts:.1f}pts past BOS (need {self.CONT_EXTEND_PTS}pts)"
            )

        if pulled_back:
            self.log.info("  ✅ Pullback confirmed — waiting for reversal (G4)")
        else:
            self.log.info(f"  ✅ Continuation entry — price {extend_pts:.1f}pts past BOS")

        self.log.info("  GATE 4 — M1 Reversal / Continuation Confirmation")
        rev_ok,   rev_type  = self._check_reversal(df_m1, trend.direction)
        mbos_ok,  mbos_type = self._check_m1_micro_bos(df_m1, trend.direction)

        # For continuation (no pullback), require a micro-BOS — reversal candle alone
        # is too weak when price is in full trend momentum.
        if in_continuation and not pulled_back:
            if not mbos_ok:
                return self._no_trade(
                    f"G4: Continuation needs M1 micro-BOS (got rev={rev_type}, "
                    f"m1bos={mbos_type})"
                )
            conf_type = mbos_type
        else:
            if not rev_ok and not mbos_ok:
                return self._no_trade(
                    f"G4: No M1 reversal (rev={rev_type}, m1bos={mbos_type})"
                )
            conf_type = mbos_type if mbos_ok else rev_type

        self.log.info(f"  ✅ Confirmation: {conf_type}")

        self.log.info("  GATE 5 — Volatility Guard")
        vol_ok, avg_range = self._check_volatility(df_m1, point_live, point_scale)
        if not vol_ok:
            return self._no_trade(
                f"G5: Avg M1 range {avg_range:.2f}pts < {self.MIN_AVG_RANGE}pts"
            )
        self.log.info(f"  ✅ Avg range={avg_range:.2f}pts")

        # ── Risk ──────────────────────────────────────────────────────────────
        direction   = trend.direction
        entry_price = current_price

        # SL: placed just beyond the nearest M1 swing low/high (last 5 bars),
        # NOT the distant BOS impulse origin which can be 40+ pts away.
        # Falls back to BOS level - buffer if no recent swing is found.
        sl = self._calc_tight_sl(df_m1, direction, bos.bos_level, entry_price, point_live, point_scale)

        path_tag = "PATH-A-CONT" if (in_continuation and not pulled_back) else "PATH-A"

        return self._build_signal(
            direction, entry_price, sl, df_m5, balance, symbol_info, point_live, point_scale,
            path=path_tag,
            bos_level=bos.bos_level,
            detail=(
                f"M15-slope={trend.slope_pts:+.2f}pts | "
                f"M5-BOS={bos.bos_level:.3f} | "
                f"{'cont+' if (in_continuation and not pulled_back) else 'pullback+'}{conf_type} | "
                f"extend={extend_pts:.1f}pts | range={avg_range:.2f}pts"
            )
        )

    # ── PATH B: Breakout ──────────────────────────────────────────────────────

    def _breakout_path(
        self,
        df_m1:       pd.DataFrame,
        df_m5:       pd.DataFrame,
        trend:       M15Trend,
        balance:     float,
        symbol_info,
        point:       float,
        point_scale: float,
    ) -> TradeSignal:
        """
        Breakout of a tight M1 consolidation in trend direction.
        Fires on the breakout candle itself — no waiting for pullback.
        """
        cons = self._detect_consolidation(df_m1, point, point_scale)
        if not cons.valid:
            self.log.info(
                f"  Path B: no consolidation "
                f"(range={cons.range_pts:.2f}pts, need <{self.CONS_MAX_RANGE}pts, "
                f"bars={cons.bar_count})"
            )
            return TradeSignal("NO TRADE", "SCALP-B: no consolidation")

        self.log.info(
            f"  Consolidation: H={cons.high:.3f} L={cons.low:.3f} "
            f"range={cons.range_pts:.2f}pts bars={cons.bar_count}"
        )

        # Phase 13.5 — Entropy log (activate as hard gate after 2 weeks):
        entropy = self._price_entropy(df_m1, n=self.CONS_BARS)
        self.log.info(f"  Consolidation entropy: {entropy:.3f}")
        # if cons.valid and entropy < 0.7:
        #     return TradeSignal(
        #         "NO TRADE",
        #         f"SCALP-B: directional grind entropy={entropy:.2f} < 0.70"
        #     )

        last  = df_m1.iloc[-1]
        close = float(last["close"])
        open_ = float(last["open"])
        high  = float(last["high"])
        low_  = float(last["low"])
        rng   = high - low_
        body  = abs(close - open_)
        body_r = body / rng if rng > 0 else 0
        buf   = self.BREAKOUT_BUFFER * point * point_scale

        broke_up   = close > cons.high + buf
        broke_down = close < cons.low  - buf

        direction = trend.direction

        if direction == "bullish" and not broke_up:
            self.log.info(
                f"  Path B: no bullish breakout "
                f"(close={close:.3f}, need >{cons.high + buf:.3f})"
            )
            return TradeSignal("NO TRADE", "SCALP-B: no bullish breakout")

        if direction == "bearish" and not broke_down:
            self.log.info(
                f"  Path B: no bearish breakout "
                f"(close={close:.3f}, need <{cons.low - buf:.3f})"
            )
            return TradeSignal("NO TRADE", "SCALP-B: no bearish breakout")

        # Breakout candle body check — avoid wick spikes
        if body_r < self.BREAKOUT_BODY_RATIO:
            self.log.info(
                f"  Path B: breakout candle body too small "
                f"(body_r={body_r:.2f} < {self.BREAKOUT_BODY_RATIO})"
            )
            return TradeSignal("NO TRADE", f"SCALP-B: weak breakout candle body_r={body_r:.2f}")

        # Volatility guard
        vol_ok, avg_range = self._check_volatility(df_m1, point, point_scale)
        if not vol_ok:
            return TradeSignal("NO TRADE", f"SCALP-B: volatility {avg_range:.2f}pts too low")

        buf_sl = self.SL_BUFFER_PTS * point * point_scale
        # For Path B, SL sits just beyond the consolidation boundary —
        # this is already tight (cons range < CONS_MAX_RANGE = 5pts).
        # Apply the same max-SL cap so a wide consolidation can't create huge risk.
        raw_sl = round(cons.low - buf_sl, 3) if direction == "bullish" \
                 else round(cons.high + buf_sl, 3)
        sl = self._cap_sl(raw_sl, close, direction, point, point_scale)

        self.log.info(
            f"  ✅ Path B BREAKOUT {direction.upper()} | "
            f"close={close:.3f} broke {'above' if broke_up else 'below'} "
            f"cons bound | body_r={body_r:.2f} | range={avg_range:.2f}pts"
        )

        return self._build_signal(
            direction, close, sl, df_m5, balance, symbol_info, point, point_scale,
            path="PATH-B",
            bos_level=(cons.high + cons.low) / 2,
            detail=(
                f"M15-slope={trend.slope_pts:+.2f}pts | "
                f"breakout={'above' if broke_up else 'below'} "
                f"cons[{cons.low:.3f}–{cons.high:.3f}] | "
                f"body_r={body_r:.2f} | range={avg_range:.2f}pts"
            )
        )

    # ── GATE 1: M15 micro-trend ───────────────────────────────────────────────

    def _atr(self, df: pd.DataFrame, period: int = 14, point: float = 0.001) -> float:
        """
        Phase 13.1 — ATR Normalisation.
        Compute Average True Range in MT5 points.
        Returns ATR expressed in points so every threshold can scale with it.
        `point` is symbol_info.point (e.g. 0.001 for XAUUSDm on Exness).
        """
        high  = df["high"].values.astype(float)
        low   = df["low"].values.astype(float)
        close = df["close"].values.astype(float)
        if len(high) < 2:
            return 10.0  # fallback: 10 pts
        tr = np.maximum(
            high[1:] - low[1:],
            np.maximum(
                np.abs(high[1:] - close[:-1]),
                np.abs(low[1:]  - close[:-1])
            )
        )
        return float(np.mean(tr[-period:])) / point  # convert price → points

    def _dynamic_thresholds(self, df_m1: pd.DataFrame, point: float = 0.001, point_scale: float = 1.0) -> dict:
        """
        Phase 13.1 — ATR-normalised thresholds (M1 basis).
        Used to scale scalp-engine gates to current market volatility.
        All returned values are in MT5 points.
        """
        atr = self._atr(df_m1, period=14, point=point)
        return {
            "cons_max_range":  atr * 0.5,
            "bos_pull_buffer": atr * 0.3,
            "breakout_buffer": atr * 0.1,
            "sl_buffer":       atr * 0.2,
            "min_avg_range":   atr * 0.8,
            "trend_min_slope": atr * 0.15,
        }

    def _dynamic_thresholds_m15(self, df_m15: pd.DataFrame, point: float = 0.001, point_scale: float = 1.0) -> dict:
        """
        Phase 13.1 — ATR-normalised thresholds (M15 basis for trend gate).

        Phase 13.1 amendment: multiplier lowered from 0.15 to 0.04.
        The polynomial slope (first derivative) is a per-bar value, not total
        move over 10 bars.  With XAUUSD M15 ATR ~30-80 pts, the old 0.15
        multiplier produced min_slope = 4.5-12 pts/bar, blocking almost every
        valid trend.  0.04 -> min_slope = 1.2-3.2 pts/bar, matching the 1.5pt floor.

        _atr() returns ATR in points, but slope_at_end (polyfit on raw close values)
        is in price units. Multiply by point * point_scale to convert back so the
        comparison slope_at_end > min_slope is unit-consistent.
        point_scale accounts for Exness XAUUSDm (point=0.001) vs standard (point=0.01).
        """
        atr = self._atr(df_m15, period=14, point=point)
        return {
            "trend_min_slope": atr * 0.04 * point * point_scale,
        }

    def _classify_m15_trend(self, df: pd.DataFrame, point: float = 0.001, point_scale: float = 1.0) -> M15Trend:
        """
        Phase 13.2 — Polynomial trend + R² quality filter.
        Fits a degree-2 polynomial to the last TREND_BARS M15 closes.
        Extracts slope at the most recent bar (first derivative) and
        acceleration (second derivative).  R² filters noisy zigzag markets.

        Phase 13.2 spec: requires R² > 0.70 and slope > ATR-scaled min.
        Logs all computed values for observation.
        """
        n = self.TREND_BARS
        if len(df) < n:
            return M15Trend("none", 0.0, valid=False)

        closes = df.iloc[-n:]["close"].values.astype(float)
        x      = np.arange(n)

        # Degree-2 polynomial fit: price ≈ ax² + bx + c
        try:
            coeffs    = np.polyfit(x, closes, deg=2)
        except Exception:
            return M15Trend("none", 0.0, valid=False)
        a, b, _ = coeffs

        # First derivative at last bar (slope)
        slope_at_end = 2 * a * (n - 1) + b

        # Second derivative (acceleration / deceleration)
        acceleration = 2 * a

        # Goodness of fit (R²)
        y_pred = np.polyval(coeffs, x)
        ss_res = np.sum((closes - y_pred) ** 2)
        ss_tot = np.sum((closes - np.mean(closes)) ** 2)
        r_sq   = float(1 - (ss_res / ss_tot)) if ss_tot > 0 else 0.0

        # ATR-scaled slope threshold (M15 basis)
        thresholds = self._dynamic_thresholds_m15(df, point, point_scale)
        min_slope  = thresholds.get("trend_min_slope", self.TREND_MIN_SLOPE)

        # Phase 13.2 amendment: R² > 0.45 (was 0.70 — too strict for real M15 OHLC;
        # blocked valid trends like slope=+2.21pts because real market data rarely
        # achieves R²>0.70 over only 10 bars in live conditions)
        direction = "none"
        if slope_at_end > min_slope and r_sq > 0.45:
            direction = "bullish"
        elif slope_at_end < -min_slope and r_sq > 0.45:
            direction = "bearish"

        self.log.info(
            f"  Trend fit: slope={slope_at_end:+.3f} "
            f"accel={acceleration:+.3f} R²={r_sq:.2f} → {direction.upper()}"
        )

        return M15Trend(
            direction    = direction,
            slope_pts    = slope_at_end,
            valid        = direction != "none",
            acceleration = acceleration,
            r_squared    = r_sq,
        )

    def _confluence_score(
        self,
        df_m15: pd.DataFrame,
        df_m5:  pd.DataFrame,
        df_m1:  pd.DataFrame,
    ) -> float:
        """
        Phase 13.3 — Multi-Timeframe Confluence Score.
        Returns a score in [-1, +1].  |score| < 0.4 indicates misalignment.
        A positive score means bullish confluence; negative means bearish.
        Log-only for now: activate the hard gate after 2 weeks of observation.
        """
        def slope_score(df: pd.DataFrame, n: int, weight: float) -> float:
            if len(df) < n:
                return 0.0
            closes = df.iloc[-n:]["close"].values.astype(float)
            x      = np.arange(n)
            try:
                coeffs = np.polyfit(x, closes, 1)
            except Exception:
                return 0.0
            slope  = coeffs[0]
            std    = np.std(closes) if np.std(closes) > 0 else 1.0
            return float(np.clip(slope / std, -1, 1)) * weight

        m15_s = slope_score(df_m15, 10, weight=0.5)
        m5_s  = slope_score(df_m5,  20, weight=0.3)
        m1_s  = slope_score(df_m1,  10, weight=0.2)

        return round(m15_s + m5_s + m1_s, 4)

    def _price_entropy(self, df: pd.DataFrame, n: int = 10) -> float:
        """
        Phase 13.5 — Shannon Entropy Consolidation Filter.
        Measures directional randomness over the last n candles.
        H=1.0 → perfectly mixed up/down (choppy).
        H=0.0 → all candles in one direction (strong trend or directional grind).
        Low entropy (H < 0.7) in a breakout context signals a slow grind,
        not a clean breakout.  Log-only until activated as hard gate.
        """
        if len(df) < n:
            return 1.0

        closes = df.iloc[-n:]["close"].values.astype(float)
        opens  = df.iloc[-n:]["open"].values.astype(float)
        dirs   = np.sign(closes - opens)

        n_up   = float(np.sum(dirs > 0))
        n_down = float(np.sum(dirs < 0))
        total  = n_up + n_down

        if total == 0:
            return 1.0

        p_up   = n_up   / total
        p_down = n_down / total

        H = 0.0
        if p_up   > 0: H -= p_up   * np.log2(p_up)
        if p_down > 0: H -= p_down * np.log2(p_down)

        return round(H, 4)

    # ── GATE 2: M5 BOS ────────────────────────────────────────────────────────

    def _detect_m5_bos(self, df: pd.DataFrame, trend_dir: str) -> M5BOS:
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
                        pre_lows  = [p for (i2, p) in swing_lows if i2 < sh_idx]
                        origin    = min(pre_lows) if pre_lows else float(
                            scan["low"].iloc[max(0, sh_idx - 10):sh_idx + 1].min()
                        )
                        self.log.info(
                            f"  M5 Bullish BOS: broke {sh_price:.3f} at bar {j} "
                            f"| origin={origin:.3f}"
                        )
                        return M5BOS("bullish", sh_price, origin, valid=True)
        else:
            for sl_idx, sl_price in reversed(swing_lows):
                for j in range(sl_idx + 1, len(scan)):
                    if float(scan["close"].iloc[j]) < sl_price:
                        pre_highs = [p for (i2, p) in swing_highs if i2 < sl_idx]
                        origin    = max(pre_highs) if pre_highs else float(
                            scan["high"].iloc[max(0, sl_idx - 10):sl_idx + 1].max()
                        )
                        self.log.info(
                            f"  M5 Bearish BOS: broke {sl_price:.3f} at bar {j} "
                            f"| origin={origin:.3f}"
                        )
                        return M5BOS("bearish", sl_price, origin, valid=True)

        return M5BOS("none", 0.0, 0.0, valid=False)

    # ── GATE 3: Pullback to BOS level ─────────────────────────────────────────

    def _has_pulled_back(self, df: pd.DataFrame, bos: M5BOS, point: float = 0.001, point_scale: float = 1.0) -> bool:
        """
        True if any of the last PULL_LOOKBACK M1 candles came within
        BOS_PULL_BUFFER pts of the BOS level.
        Uses lows for bullish (price dipped back), highs for bearish.
        buf = BOS_PULL_BUFFER * point * point_scale preserves the intended
        price distance regardless of whether point=0.01 or 0.001.
        """
        recent = df.iloc[-self.PULL_LOOKBACK:]
        buf    = self.BOS_PULL_BUFFER * point * point_scale

        if bos.direction == "bullish":
            return bool((recent["low"] <= bos.bos_level + buf).any())
        else:
            return bool((recent["high"] >= bos.bos_level - buf).any())

    # ── GATE 4: M1 Reversal ───────────────────────────────────────────────────

    def _check_reversal(self, df: pd.DataFrame, direction: str) -> Tuple[bool, str]:
        if len(df) < 2:
            return False, "insufficient-data"

        last = df.iloc[-1]
        prev = df.iloc[-2]
        body  = abs(float(last["close"]) - float(last["open"]))
        rng   = float(last["high"]) - float(last["low"])
        body_r = body / rng if rng > 0 else 0

        if direction == "bullish":
            lower_wick = float(min(last["open"], last["close"])) - float(last["low"])
            if lower_wick > body and float(last["close"]) > float(last["open"]):
                return True, "pin-bar-bull"
            if (float(last["close"]) > float(prev["open"])
                    and float(last["close"]) > float(last["open"])
                    and float(last["open"]) < float(prev["close"])):
                return True, "engulf-bull"
            if float(last["close"]) > float(last["open"]) and body_r >= self.REV_BODY_RATIO:
                return True, "bull-close"
        else:
            upper_wick = float(last["high"]) - float(max(last["open"], last["close"]))
            if upper_wick > body and float(last["close"]) < float(last["open"]):
                return True, "pin-bar-bear"
            if (float(last["close"]) < float(prev["open"])
                    and float(last["close"]) < float(last["open"])
                    and float(last["open"]) > float(prev["close"])):
                return True, "engulf-bear"
            if float(last["close"]) < float(last["open"]) and body_r >= self.REV_BODY_RATIO:
                return True, "bear-close"

        return False, "none"

    def _check_m1_micro_bos(self, df: pd.DataFrame, direction: str) -> Tuple[bool, str]:
        if len(df) < 4:
            return False, "insufficient-data"
        last = df.iloc[-1]
        ref  = df.iloc[-4]
        if direction == "bullish" and float(last["close"]) > float(ref["high"]):
            return True, "m1-BOS-bull"
        if direction == "bearish" and float(last["close"]) < float(ref["low"]):
            return True, "m1-BOS-bear"
        return False, "none"

    # ── PATH B: Consolidation detection ───────────────────────────────────────

    def _detect_consolidation(self, df: pd.DataFrame, point: float = 0.001, point_scale: float = 1.0) -> Consolidation:
        """
        Look at the last CONS_BARS M1 candles (excluding the very last one,
        which is the potential breakout candle).
        If the high-low range of that window < CONS_MAX_RANGE * point_scale pts
        -> consolidation valid.
        rng_pts is computed as price_range / point so it's in raw MT5 points,
        then compared against CONS_MAX_RANGE * point_scale to stay unit-consistent
        across brokers with different point sizes.
        """
        n = self.CONS_BARS
        if len(df) < n + 1:
            return Consolidation(0.0, 0.0, 0, 0.0, valid=False)

        window    = df.iloc[-(n + 1):-1]
        c_high    = float(window["high"].max())
        c_low     = float(window["low"].min())
        rng_pts   = (c_high - c_low) / point   # convert price range → points

        if rng_pts > self.CONS_MAX_RANGE * point_scale:
            return Consolidation(c_high, c_low, n, rng_pts, valid=False)

        return Consolidation(c_high, c_low, n, rng_pts, valid=True)

    # ── Shared helpers ────────────────────────────────────────────────────────

    def _check_volatility(self, df: pd.DataFrame, point: float = 0.001, point_scale: float = 1.0) -> Tuple[bool, float]:
        recent    = df.iloc[-5:]
        avg_range = float((recent["high"] - recent["low"]).mean()) / point
        return avg_range >= self.MIN_AVG_RANGE * point_scale, round(avg_range, 3)

    def _build_signal(
        self,
        direction:   str,
        entry_price: float,
        sl:          float,
        df_m5:       pd.DataFrame,
        balance:     float,
        symbol_info,
        point:       float,
        point_scale: float,
        path:        str,
        detail:      str,
        bos_level:   float = 0.0,
    ) -> TradeSignal:
        """
        Build a TradeSignal with SL-relative exit structure:

          Hard SL   : original sl (placed beyond swing low/high)
          TP (full) : entry +/- max(SL_dist x 3, 20pts) -- 3R target
          TP1       : entry +/- max(SL_dist x 1, 10pts) -- 1R reference
          TP2       : entry +/- max(SL_dist x 2, 15pts) -- 2R reference
          Trail gap : config TRAIL_GAP_PTS (30 pts default)
          Trail act : config TRAIL_ACT_PTS (15 pts default)

        tp1 / tp2 / tp3 on the signal are reference levels for the
        GUI feed and chart -- not sent to the broker.
        All pt floors (20, 10, 15) are scaled by point_scale for Exness compatibility.
        """
        sl_dist = abs(entry_price - sl)
        if sl_dist < 0.005:
            return self._no_trade(f"{path}: SL distance too small ({sl_dist:.4f})")

        sign  = 1 if direction == "bullish" else -1

        sl_pts  = round(abs(entry_price - sl) / point, 1)
        tp_pts  = max(sl_pts * 3.0, 20.0 * point_scale)
        tp1_pts = max(sl_pts * 1.0, 10.0 * point_scale)
        tp2_pts = max(sl_pts * 2.0, 15.0 * point_scale)
        tp_full = round(entry_price + sign * tp_pts  * point, 3)
        tp1     = round(entry_price + sign * tp1_pts * point, 3)
        tp2     = round(entry_price + sign * tp2_pts * point, 3)
        tp3     = tp_full

        lot_size    = self._calc_scalp_lots(balance, entry_price, sl, symbol_info)
        signal_type = "BUY" if direction == "bullish" else "SELL"
        reason      = f"SCALP v4 [{path}] | {detail}"

        if bos_level:
            self._register_fired_bos(bos_level, direction, point, point_scale)

        sl_dist_pts = round(abs(entry_price - sl) / point, 1)
        self.log.info(
            f"  🟢 {signal_type} @ {entry_price:.3f} | "
            f"SL={sl:.3f} ({sl_dist_pts}pts) TP={tp_full:.3f} ({tp_pts:.0f}pt/3R) | "
            f"Trail={self.config.symbol_param('TRAIL_GAP_PTS')}pt/"
            f"act={self.config.symbol_param('TRAIL_ACT_PTS')}pt | lots={lot_size} [{path}]"
        )

        # Phase 13.4 — Bayesian signal quality filter.
        # gate_active is read from config.BAYES_GATE_ACTIVE (default False = log-only).
        # The filter auto-inhibits itself when fewer than MIN_TRADES_TO_ACTIVATE trades
        # exist per bucket, so flipping BAYES_GATE_ACTIVE=True is safe at any time.
        gate_active = getattr(self.config, "BAYES_GATE_ACTIVE", False)
        ok, prob = self._bayes.should_trade(path, "all", min_prob=0.52, gate_active=gate_active)
        self.log.info(
            f"  Bayesian: {path}/all → win_prob={prob:.1%} → "
            f"{'PASS' if ok else ('BLOCK' if gate_active else 'BLOCK (log-only)')}"
        )
        if gate_active and not ok:
            return self._no_trade(f"Bayesian: {path} win_prob={prob:.1%} < 52%")

        return TradeSignal(
            signal=signal_type,
            reason=reason,
            entry=round(entry_price, 3),
            stop_loss=round(sl, 3),
            tp1=tp1,    # 500pt ref
            tp2=tp2,    # 1000pt ref
            tp3=tp_full,  # 2500pt hard TP
            lot_size=lot_size,
        )

    # ── BOS cooldown helpers (Fix 1) ──────────────────────────────────────────

    def _register_fired_bos(self, level: float, direction: str, point: float = 0.001, point_scale: float = 1.0) -> None:
        """Record that a signal just fired on this BOS level."""
        # Deduplicate: don't add if already registered nearby
        tol = self.BOS_COOLDOWN_PTS * point * point_scale
        for lvl, d in self._fired_bos:
            if d == direction and abs(lvl - level) <= tol:
                return
        self._fired_bos.append((level, direction))

    def _is_bos_on_cooldown(
        self, level: float, direction: str, current_price: float, point: float = 0.001,
        point_scale: float = 1.0
    ) -> Tuple[bool, str]:
        """
        Check if this BOS level is still on cooldown.
        Returns (blocked: bool, reason: str).

        A fired level expires (is removed from the registry) once price
        has moved BOS_EXPIRE_PTS in the trade direction beyond the level,
        meaning the structure has fully played out.
        """
        tol         = self.BOS_COOLDOWN_PTS * point * point_scale
        expire_dist = self.BOS_EXPIRE_PTS   * point * point_scale
        still_alive = []

        blocked    = False
        cd_reason  = ""

        for lvl, d in self._fired_bos:
            if d != direction:
                still_alive.append((lvl, d))
                continue

            # Check expiry: has price moved far enough past this level?
            if direction == "bullish":
                moved = current_price - lvl
            else:
                moved = lvl - current_price

            if moved >= expire_dist:
                # Level expired — drop it from registry
                self.log.info(
                    f"  BOS-CD: level {lvl:.3f} expired "
                    f"({moved / point:.0f}pts past) — cleared"
                )
                continue   # don't keep it

            still_alive.append((lvl, d))

            # Is the current BOS level too close to this fired one?
            if abs(level - lvl) <= tol:
                blocked   = True
                cd_reason = (
                    f"level {level:.3f} ≈ already-fired {lvl:.3f} "
                    f"(within {self.BOS_COOLDOWN_PTS}pts) — "
                    f"price must move {expire_dist - max(0, moved):.2f} "
                    f"more to clear"
                )

        self._fired_bos = still_alive

        if blocked:
            self.log.info(f"  BOS-CD: BLOCKED — {cd_reason}")
        return blocked, cd_reason

    def _calc_scalp_lots(
        self, balance: float, entry: float, sl: float, symbol_info
    ) -> float:
        if symbol_info is None:
            return 0.01
        risk_pct    = self._effective_risk_pct()          # Fix 3: edge-gated risk
        risk_amount = balance * (risk_pct / 100.0)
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
        lots     = max(symbol_info.volume_min, min(lots, symbol_info.volume_max))
        self.log.info(
            f"  Lots={lots:.2f} | balance={balance:.0f} "
            f"risk={risk_pct}% ({risk_amount:.2f}) sl_dist={sl_distance:.4f}"
        )
        return lots

    def _cap_sl(self, sl: float, entry: float, direction: str, point: float = 0.001, point_scale: float = 1.0) -> float:
        """
        Hard cap: SL must never be more than MAX_SL_PTS away from entry.
        If the calculated SL is further, pull it in to the cap distance.
        MAX_SL_PTS = 15 pts base. Multiplied by point * point_scale at runtime
        so the cap distance is broker-agnostic.
        """
        MAX_SL_PTS  = 15.0
        max_dist    = MAX_SL_PTS * point * point_scale   # price units
        buf         = self.SL_BUFFER_PTS  * point * point_scale
        if direction == "bullish":
            min_allowed = entry - max_dist
            return round(max(sl, min_allowed), 3)
        else:
            max_allowed = entry + max_dist
            return round(min(sl, max_allowed), 3)

    def _calc_tight_sl(
        self,
        df_m1:      pd.DataFrame,
        direction:  str,
        bos_level:  float,
        entry:      float,
        point:      float = 0.001,
        point_scale: float = 1.0,
    ) -> float:
        """
        Compute a tight SL from the most recent M1 swing low/high (last 5 bars),
        then cap it with _cap_sl so it can never be more than MAX_SL_PTS away.
        """
        buf = self.SL_BUFFER_PTS * point * point_scale
        n   = min(5, len(df_m1))
        recent = df_m1.iloc[-n:]

        if direction == "bullish":
            swing_low = float(recent["low"].min())
            raw_sl    = round(swing_low - buf, 3)
            raw_sl    = max(raw_sl, round(bos_level - buf, 3))
        else:
            swing_high = float(recent["high"].max())
            raw_sl     = round(swing_high + buf, 3)
            raw_sl     = min(raw_sl, round(bos_level + buf, 3))

        capped = self._cap_sl(raw_sl, entry, direction, point, point_scale)
        self.log.info(
            f"  SL calc: swing={'low' if direction=='bullish' else 'high'} "
            f"raw_sl={raw_sl:.3f} → capped={capped:.3f} "
            f"(max {15}pts * point_scale={point_scale} from entry={entry:.3f})"
        )
        return capped

    def _no_trade(self, reason: str) -> TradeSignal:
        self.log.info(f"  ❌ NO TRADE — {reason}")
        return TradeSignal("NO TRADE", f"SCALP: {reason}")