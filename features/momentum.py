"""Trading Intelligence Platform - Momentum Feature Engine.

Calculates Relative Strength Index (RSI), MACD, Rate of Change (ROC),
Stochastic Oscillator (%K, %D), and Williams %R with zero-range flatline
neutrality and robust numerical boundaries.
"""

from typing import Any

import numpy as np
import pandas as pd


def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Calculate Relative Strength Index using Wilder's exponential smoothing.

    Guarantees:
    - Truly flat series (zero gains and zero losses) resolves to neutral 50.0.
    - Strictly bounded in [0.0, 100.0].
    - No NaN / Inf values.
    """
    if len(close) == 0:
        return pd.Series(dtype=float)

    delta = close.diff()
    gain = delta.clip(lower=0.0).fillna(0.0)
    loss = (-delta).clip(lower=0.0).fillna(0.0)

    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=1, adjust=False).mean()

    flat_mask = (avg_gain <= 1e-12) & (avg_loss <= 1e-12)
    rs = avg_gain / avg_loss.replace(0.0, 1e-8)
    rsi = 100.0 - (100.0 / (1.0 + rs))

    rsi = rsi.mask(flat_mask, 50.0).fillna(50.0).clip(lower=0.0, upper=100.0)
    return rsi


def compute_stochastic(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    k_period: int = 14,
    d_period: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Calculate Stochastic Oscillator %K and %D with flatline protection."""
    if len(close) == 0:
        return pd.Series(dtype=float), pd.Series(dtype=float)

    lowest_low = low.rolling(window=k_period, min_periods=1).min()
    highest_high = high.rolling(window=k_period, min_periods=1).max()
    denom = highest_high - lowest_low

    flat_mask = denom <= 1e-12
    fast_k = np.where(flat_mask, 50.0, 100.0 * (close - lowest_low) / denom.replace(0.0, 1e-8))
    fast_k_s = pd.Series(fast_k, index=high.index).clip(lower=0.0, upper=100.0).fillna(50.0)
    fast_d_s = fast_k_s.rolling(window=d_period, min_periods=1).mean().clip(lower=0.0, upper=100.0).fillna(50.0)
    return fast_k_s, fast_d_s


def compute_momentum_features(df: pd.DataFrame) -> pd.DataFrame:
    """Calculate momentum indicators: RSI, MACD, ROC, Stochastic, and Williams %R."""
    if df.empty:
        return pd.DataFrame()

    data: dict[str, Any] = {}
    c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)
    h = pd.to_numeric(df["high"], errors="coerce").fillna(0.0)
    l = pd.to_numeric(df["low"], errors="coerce").fillna(0.0)

    # 1. RSI across multiple lookbacks
    for p in [7, 14, 21]:
        rsi_s = compute_rsi(c, period=p)
        data[f"rsi_{p}"] = rsi_s
        data[f"rsi_{p}_overbought"] = np.where(rsi_s >= 70.0, 1, 0)
        data[f"rsi_{p}_oversold"] = np.where(rsi_s <= 30.0, 1, 0)

    # 2. MACD (12, 26, 9)
    fast_ema = c.ewm(span=12, min_periods=1, adjust=False).mean()
    slow_ema = c.ewm(span=26, min_periods=1, adjust=False).mean()
    macd_line = fast_ema - slow_ema
    macd_signal = macd_line.ewm(span=9, min_periods=1, adjust=False).mean()
    macd_hist = macd_line - macd_signal

    data["macd_line"] = macd_line.fillna(0.0)
    data["macd_signal"] = macd_signal.fillna(0.0)
    data["macd_hist"] = macd_hist.fillna(0.0)
    data["macd_hist_slope_3"] = (macd_hist - macd_hist.shift(3).fillna(0.0)).fillna(0.0)

    # 3. Rate of Change (ROC)
    for p in [5, 10, 20]:
        shift_c = c.shift(p).bfill().fillna(c).replace(0.0, 1e-8)
        data[f"roc_{p}"] = (((c - shift_c) / shift_c) * 100.0).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    # 4. Stochastic Oscillator (14, 3)
    k_14, d_14 = compute_stochastic(h, l, c, k_period=14, d_period=3)
    data["stoch_k_14"] = k_14
    data["stoch_d_14"] = d_14

    # 5. Williams %R (14)
    highest_h14 = h.rolling(window=14, min_periods=1).max()
    lowest_l14 = l.rolling(window=14, min_periods=1).min()
    rng_14 = highest_h14 - lowest_l14
    w_r = np.where(
        rng_14 <= 1e-12,
        -50.0,
        -100.0 * (highest_h14 - c) / rng_14.replace(0.0, 1e-8),
    )
    data["williams_r_14"] = pd.Series(w_r, index=df.index).clip(lower=-100.0, upper=0.0).fillna(-50.0)

    res = pd.DataFrame(data, index=df.index)
    return res.replace([np.inf, -np.inf], 0.0).fillna(0.0)
