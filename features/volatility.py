"""Trading Intelligence Platform - Volatility Feature Engine.

Calculates Average True Range (ATR), normalized ATR, rolling return volatility,
Parkinson & Garman-Klass estimators, Bollinger Bands, and Volatility Regime categorization
with strict non-negativity and division-by-zero safeguards.
"""

from typing import Any

import numpy as np
import pandas as pd


def compute_atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """Calculate Average True Range using Wilder's smoothing."""
    if len(close) == 0:
        return pd.Series(dtype=float)

    prev_close = close.shift(1).bfill().fillna(close)
    tr1 = (high - low).clip(lower=0.0)
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.Series(np.maximum(tr1.values, np.maximum(tr2.values, tr3.values)), index=close.index)
    atr = tr.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean()
    return atr.clip(lower=0.0).fillna(0.0)


def compute_parkinson_volatility(high: pd.Series, low: pd.Series, window: int = 20) -> pd.Series:
    """Calculate Parkinson high-low volatility estimator with non-negative guarantee."""
    if len(high) == 0:
        return pd.Series(dtype=float)

    ratio = (high / low.replace(0.0, 1e-8)).clip(lower=1.0)
    hl_ratio = np.log(ratio) ** 2
    factor = 1.0 / (4.0 * np.log(2.0))
    variance = (factor * hl_ratio.rolling(window=window, min_periods=1).mean()).clip(lower=0.0)
    parkinson = np.sqrt(variance)
    return parkinson.clip(lower=0.0).fillna(0.0)


def compute_garman_klass_volatility(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    window: int = 20,
) -> pd.Series:
    """Calculate Garman-Klass volatility estimator incorporating OHLC."""
    if len(close) == 0:
        return pd.Series(dtype=float)

    hl_ratio = (high / low.replace(0.0, 1e-8)).clip(lower=1.0)
    hl = 0.5 * (np.log(hl_ratio) ** 2)
    co_ratio = (close / open_.replace(0.0, 1e-8)).clip(lower=1e-8, upper=1e8)
    co = (2.0 * np.log(2.0) - 1.0) * (np.log(co_ratio) ** 2)
    variance = (hl - co).rolling(window=window, min_periods=1).mean().clip(lower=0.0)
    gk = np.sqrt(variance)
    return gk.clip(lower=0.0).fillna(0.0)


def compute_volatility_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute comprehensive volatility metrics and regime classifications."""
    if df.empty:
        return pd.DataFrame()

    data: dict[str, Any] = {}
    c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)
    o = pd.to_numeric(df["open"], errors="coerce").fillna(0.0)
    h = pd.to_numeric(df["high"], errors="coerce").fillna(0.0)
    l = pd.to_numeric(df["low"], errors="coerce").fillna(0.0)

    # 1. ATR (14 and 28 period)
    atr_14 = compute_atr(h, l, c, period=14)
    atr_28 = compute_atr(h, l, c, period=28)
    data["atr_14"] = atr_14
    data["atr_28"] = atr_28
    data["natr_14"] = ((atr_14 / c.replace(0.0, 1e-8)) * 100.0).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    # 2. Rolling standard deviation of returns
    prev_c = c.shift(1).bfill().fillna(c).replace(0.0, 1e-8)
    ratio = (c / prev_c).clip(lower=1e-8, upper=1e8)
    log_ret = np.log(ratio).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    for w in [10, 20, 50]:
        data[f"rolling_vol_{w}"] = log_ret.rolling(window=w, min_periods=1).std().fillna(0.0).clip(lower=0.0)

    # 3. High-Low Parkinson & Garman-Klass estimators
    data["parkinson_vol_20"] = compute_parkinson_volatility(h, l, window=20)
    data["garman_klass_vol_20"] = compute_garman_klass_volatility(o, h, l, c, window=20)

    # 4. Bollinger Bands (20, 2)
    sma_20 = c.rolling(window=20, min_periods=1).mean()
    std_20 = c.rolling(window=20, min_periods=1).std().fillna(0.0)
    bb_upper = sma_20 + 2.0 * std_20
    bb_lower = sma_20 - 2.0 * std_20
    bb_bandwidth = ((bb_upper - bb_lower) / sma_20.replace(0.0, 1e-8)).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    bb_pct_b = ((c - bb_lower) / (bb_upper - bb_lower).replace(0.0, 1e-8)).replace([np.inf, -np.inf], 0.5).fillna(0.5)

    data["bb_upper_20"] = bb_upper
    data["bb_lower_20"] = bb_lower
    data["bb_bandwidth_20"] = bb_bandwidth
    data["bb_pct_b_20"] = bb_pct_b

    # Squeeze: Bandwidth in the lowest 20th percentile of last 50 bars
    data["bb_squeeze"] = np.where(
        bb_bandwidth <= bb_bandwidth.rolling(50, min_periods=1).quantile(0.20), 1, 0
    )

    # 5. Volatility Regime
    atr_long = compute_atr(h, l, c, period=100)
    vol_ratio = (atr_14 / atr_long.replace(0.0, 1e-8)).clip(lower=0.0, upper=10.0).fillna(1.0)
    data["volatility_ratio"] = vol_ratio

    # Regime encoding: 0 = Low, 1 = Normal, 2 = High, 3 = Extreme
    regime = np.where(
        vol_ratio < 0.75, 0,
        np.where(vol_ratio < 1.25, 1,
        np.where(vol_ratio < 2.0, 2, 3))
    )
    data["volatility_regime"] = regime

    res = pd.DataFrame(data, index=df.index)
    return res.replace([np.inf, -np.inf], 0.0).fillna(0.0)
