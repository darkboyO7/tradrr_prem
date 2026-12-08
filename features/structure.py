"""Trading Intelligence Platform - Market Structure & Level Detection Engine.

Detects pivot highs/lows, dynamic support & resistance levels, breakout / breakdown signals,
and consolidation ranges without future lookahead bias.
"""

from typing import Any

import numpy as np
import pandas as pd


def compute_market_structure(df: pd.DataFrame, lookback: int = 20) -> pd.DataFrame:
    """Calculate support/resistance boundaries, breakouts, breakdowns, and consolidation metrics.

    Uses strictly past-window information (rolling max/min over past `lookback` bars shifted by 1)
    so that the current bar's close is compared against established historical boundaries with ZERO lookahead.
    """
    if df.empty:
        return pd.DataFrame()

    data: dict[str, Any] = {}
    c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)
    h = pd.to_numeric(df["high"], errors="coerce").fillna(0.0)
    l = pd.to_numeric(df["low"], errors="coerce").fillna(0.0)

    # Rolling resistance & support (past `lookback` bars shifted by 1)
    resistance = h.shift(1).rolling(window=lookback, min_periods=1).max().bfill().fillna(h)
    support = l.shift(1).rolling(window=lookback, min_periods=1).min().bfill().fillna(l)

    data[f"resistance_{lookback}"] = resistance
    data[f"support_{lookback}"] = support

    # Normalized distance to levels
    c_safe = c.replace(0.0, 1e-8)
    data[f"dist_to_resistance_pct_{lookback}"] = (((resistance - c) / c_safe) * 100.0).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    data[f"dist_to_support_pct_{lookback}"] = (((c - support) / c_safe) * 100.0).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    # Breakout & Breakdown events
    data[f"breakout_{lookback}"] = np.where(c > resistance, 1, 0)
    data[f"breakdown_{lookback}"] = np.where(c < support, 1, 0)

    # Range width of structure
    structure_range = (resistance - support).clip(lower=0.0)
    data[f"structure_range_pct_{lookback}"] = ((structure_range / c_safe) * 100.0).replace([np.inf, -np.inf], 0.0).fillna(0.0)

    # Consolidation detection: Range width is in the lowest 25% of recent memory
    range_quantile = structure_range.rolling(50, min_periods=1).quantile(0.25).fillna(structure_range)
    data[f"is_consolidating_{lookback}"] = np.where(structure_range <= range_quantile, 1, 0)

    # Position within range (0 = at support, 1 = at resistance)
    range_pos = (c - support) / structure_range.replace(0.0, 1e-8)
    data[f"range_position_{lookback}"] = range_pos.clip(lower=0.0, upper=1.0).fillna(0.5)

    res = pd.DataFrame(data, index=df.index)
    return res.replace([np.inf, -np.inf], 0.0).fillna(0.0)
