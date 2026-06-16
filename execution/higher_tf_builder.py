"""
execution/higher_tf_builder.py
===============================
Resample stored M1 OHLCV data into higher timeframes (M5, M15, H1, H4)
on-demand.  Only M1 is persisted to disk — every other timeframe is
derived from it, guaranteeing perfect consistency between timeframes
and avoiding redundant storage.

Usage
-----
    from execution.higher_tf_builder import resample_ohlc

    df_m5 = resample_ohlc(df_m1, "5min")
    df_h4 = resample_ohlc(df_m1, "4h")
"""

from __future__ import annotations

import pandas as pd

# Maps the TF labels used throughout the codebase to pandas resample rules.
TF_RULES = {
    "M1":  "1min",
    "M5":  "5min",
    "M15": "15min",
    "H1":  "1h",
    "H4":  "4h",
}


def resample_ohlc(df_m1: pd.DataFrame, rule: str) -> pd.DataFrame:
    """
    Resample an M1 OHLCV DataFrame (columns: time, open, high, low, close,
    optionally tick_volume / real_volume / spread) into *rule* bars.

    Returns a DataFrame with columns: time, open, high, low, close
    (volume columns are summed if present).  Empty input returns an
    empty DataFrame with the same columns.
    """
    if df_m1 is None or df_m1.empty:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close"])

    df = df_m1.set_index("time").sort_index()

    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    for vol_col in ("tick_volume", "real_volume", "volume"):
        if vol_col in df.columns:
            agg[vol_col] = "sum"

    out = (
        df.resample(rule, label="left", closed="left")
          .agg(agg)
          .dropna(subset=["open", "high", "low", "close"])
          .reset_index()
    )
    return out


def build_all_timeframes(df_m1: pd.DataFrame,
                          timeframes: list[str] | None = None) -> dict[str, pd.DataFrame]:
    """
    Build a dict of {label: DataFrame} for every label in *timeframes*
    (default: M5, M15, H1, H4) by resampling df_m1.  M1 itself is passed
    through unchanged if requested.
    """
    if timeframes is None:
        timeframes = ["M5", "M15", "H1", "H4"]

    result: dict[str, pd.DataFrame] = {}
    for label in timeframes:
        if label == "M1":
            result["M1"] = df_m1
            continue
        rule = TF_RULES.get(label)
        if rule is None:
            continue
        result[label] = resample_ohlc(df_m1, rule)
    return result