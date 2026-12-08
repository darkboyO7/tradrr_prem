"""Trading Intelligence Platform - Price & Return Feature Engine.

Calculates returns, log returns, range dynamics, candle bodies, wicks,
gaps, and rolling cumulative returns with strict division-by-zero
and NaN/Inf numerical safeguards.
"""

from typing import Any

import numpy as np
import pandas as pd


def compute_price_features(df: pd.DataFrame) -> pd.DataFrame:
    """Calculate vectorized price, return, and candle geometry features.

    Expects columns: open, high, low, close, volume.
    Returns DataFrame containing engineered price feature columns with finite floats.
    """
    if df.empty:
        return pd.DataFrame()

    c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)
    o = pd.to_numeric(df["open"], errors="coerce").fillna(0.0)
    h = pd.to_numeric(df["high"], errors="coerce").fillna(0.0)
    l = pd.to_numeric(df["low"], errors="coerce").fillna(0.0)
    prev_c = c.shift(1).replace(0.0, np.nan).ffill().bfill().fillna(1.0)

    data: dict[str, Any] = {}

    # 1. Simple returns & Log returns
    c_safe = c.replace(0.0, 1e-8)
    prev_c_safe = prev_c.replace(0.0, 1e-8)

    ratio_1 = (c_safe / prev_c_safe).clip(lower=1e-8, upper=1e8)
    data["return_1"] = ((c - prev_c) / prev_c_safe).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    data["log_return_1"] = np.log(ratio_1).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    # 2. Rolling returns
    for window in [3, 5, 10, 20, 50]:
        shift_c = c.shift(window).replace(0.0, np.nan).ffill().bfill().fillna(1.0).replace(0.0, 1e-8)
        ratio_w = (c_safe / shift_c).clip(lower=1e-8, upper=1e8)
        data[f"return_{window}"] = ((c - shift_c) / shift_c).replace([np.inf, -np.inf], 0.0).fillna(0.0)
        data[f"log_return_{window}"] = np.log(ratio_w).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    # 3. Candle geometry
    full_range = (h - l).clip(lower=0.0)
    full_range_safe = full_range.replace(0.0, 1e-8)
    body = (c - o).abs()

    data["candle_range"] = full_range
    data["candle_range_pct"] = (full_range / c_safe).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    data["candle_body"] = body
    data["candle_body_ratio"] = (body / full_range_safe).clip(lower=0.0, upper=1.0).fillna(0.0)

    # 4. Upper & lower wicks
    upper_wick = (h - np.maximum(o, c)).clip(lower=0.0)
    lower_wick = (np.minimum(o, c) - l).clip(lower=0.0)
    data["upper_wick"] = upper_wick
    data["lower_wick"] = lower_wick
    data["upper_wick_ratio"] = (upper_wick / full_range_safe).clip(lower=0.0, upper=1.0).fillna(0.0)
    data["lower_wick_ratio"] = (lower_wick / full_range_safe).clip(lower=0.0, upper=1.0).fillna(0.0)

    # 5. Directional candle polarity (1 = bullish, -1 = bearish, 0 = neutral)
    data["candle_direction"] = np.where(c > o, 1, np.where(c < o, -1, 0))

    # 6. Price gap between previous close and current open
    gap = o - prev_c
    gap_pct = (gap / prev_c_safe).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    data["gap"] = gap.fillna(0.0)
    data["gap_pct"] = gap_pct

    res = pd.DataFrame(data, index=df.index)
    return res.replace([np.inf, -np.inf], 0.0).fillna(0.0)
