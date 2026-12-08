"""Trading Intelligence Platform - Volume & Liquidity Feature Engine.

Calculates volume moving averages, Relative Volume (RVOL), volume spikes,
volume trends, On-Balance Volume (OBV), and VWAP distance metrics
with zero-volume illiquidity protection.
"""

from typing import Any

import numpy as np
import pandas as pd


def compute_obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """Calculate cumulative On-Balance Volume (OBV)."""
    if len(close) == 0:
        return pd.Series(dtype=float)

    direction = np.sign(close.diff().fillna(0.0))
    obv = (direction * volume).cumsum()
    return obv.fillna(0.0)


def compute_volume_features(df: pd.DataFrame) -> pd.DataFrame:
    """Calculate volume dynamics, relative volume, spikes, and OBV indicators."""
    if df.empty:
        return pd.DataFrame()

    data: dict[str, Any] = {}
    v = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
    c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)

    # 1. Volume moving averages
    for w in [5, 10, 20, 50]:
        v_sma = v.rolling(window=w, min_periods=1).mean().clip(lower=0.0)
        data[f"volume_sma_{w}"] = v_sma

    # 2. Relative Volume (RVOL)
    v_sma_20 = data["volume_sma_20"].replace(0.0, 1e-8)
    rvol = (v / v_sma_20).clip(lower=0.0, upper=100.0).fillna(1.0)
    data["rvol_20"] = rvol

    # 3. Volume spikes
    data["volume_spike_2x"] = np.where(rvol >= 2.0, 1, 0)
    data["volume_spike_3x"] = np.where(rvol >= 3.0, 1, 0)

    # 4. Volume Trend (Ratio of short-term volume to medium-term volume)
    data["volume_trend_5_20"] = (data["volume_sma_5"] / v_sma_20).clip(lower=0.0, upper=100.0).fillna(1.0)

    # 5. On-Balance Volume (OBV) & OBV EMA
    obv = compute_obv(c, v)
    data["obv"] = obv
    data["obv_ema_20"] = obv.ewm(span=20, min_periods=1, adjust=False).mean().fillna(0.0)
    data["obv_slope_5"] = (obv - obv.shift(5).bfill().fillna(obv)).fillna(0.0)

    # 6. VWAP distance (if vwap present in input DataFrame, else computed)
    if "vwap" in df.columns:
        vwap = pd.to_numeric(df["vwap"], errors="coerce").fillna(c)
    elif "quote_volume" in df.columns:
        qv = pd.to_numeric(df["quote_volume"], errors="coerce").fillna(0.0)
        vwap = (qv / v.replace(0.0, 1e-8)).fillna(c)
    else:
        vwap = c

    vwap_safe = vwap.replace(0.0, 1e-8)
    data["vwap_dist_pct"] = (((c - vwap) / vwap_safe) * 100.0).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    res = pd.DataFrame(data, index=df.index)
    return res.replace([np.inf, -np.inf], 0.0).fillna(0.0)
