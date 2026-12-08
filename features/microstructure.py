"""Trading Intelligence Platform - Market Microstructure Feature Engine.

Calculates high-frequency order book imbalance, micro-price premiums,
spread expansion ratios, and liquidity vacuum warning flags
with robust zero-spread and zero-depth protection.
"""

from typing import Any

import numpy as np
import pandas as pd


def compute_microstructure_features(df: pd.DataFrame) -> pd.DataFrame:
    """Extract quantitative microstructure features from order book snapshots or tick records."""
    if df.empty:
        return pd.DataFrame()

    data: dict[str, Any] = {}

    # 1. Spread and Basis Points
    if "best_bid" in df.columns and "best_ask" in df.columns:
        bb = pd.to_numeric(df["best_bid"], errors="coerce").fillna(0.0)
        ba = pd.to_numeric(df["best_ask"], errors="coerce").fillna(0.0)
        mid = (ba + bb) / 2.0
        spread = (ba - bb).clip(lower=0.0)
        data["mid_price"] = mid
        data["spread"] = spread
        spread_bps = np.where(mid > 0, (spread / mid) * 10000.0, 0.0)
        data["spread_bps"] = pd.Series(spread_bps, index=df.index).replace([np.inf, -np.inf], 5.0).fillna(5.0)
    elif "spread_bps" in df.columns:
        spread_bps = pd.to_numeric(df["spread_bps"], errors="coerce").replace([np.inf, -np.inf], 5.0).fillna(5.0)
        data["spread_bps"] = spread_bps
    else:
        spread_bps = pd.Series(5.0, index=df.index)
        data["spread_bps"] = spread_bps

    # 2. Order Book Imbalance (OBI)
    if "bid_depth_top5" in df.columns and "ask_depth_top5" in df.columns:
        b_qty = pd.to_numeric(df["bid_depth_top5"], errors="coerce").fillna(0.0).clip(lower=0.0)
        a_qty = pd.to_numeric(df["ask_depth_top5"], errors="coerce").fillna(0.0).clip(lower=0.0)
        total_d = b_qty + a_qty
        obi = np.where(total_d > 0, (b_qty - a_qty) / total_d, 0.0)
        data["obi_top5"] = pd.Series(obi, index=df.index).clip(-1.0, 1.0).fillna(0.0)
        data["depth_ratio"] = np.where(a_qty > 0, b_qty / a_qty, 1.0)
    elif "order_book_imbalance" in df.columns:
        obi = pd.to_numeric(df["order_book_imbalance"], errors="coerce").clip(-1.0, 1.0).fillna(0.0)
        data["obi_top5"] = obi
        data["depth_ratio"] = pd.Series(1.0, index=df.index)
    else:
        data["obi_top5"] = pd.Series(0.0, index=df.index)
        data["depth_ratio"] = pd.Series(1.0, index=df.index)

    # 3. Micro-Price Premium in Basis Points
    if "micro_price" in df.columns and "mid_price" in df.columns:
        mp = pd.to_numeric(df["micro_price"], errors="coerce").fillna(0.0)
        mid = pd.to_numeric(df["mid_price"], errors="coerce").fillna(0.0)
        data["micro_price_bps"] = np.where(mid > 0, ((mp - mid) / mid) * 10000.0, 0.0)
    else:
        data["micro_price_bps"] = data["obi_top5"] * (data["spread_bps"] * 0.5)

    # 4. Spread Expansion & Liquidity Vacuum Flag
    s_bps_series = data["spread_bps"] if isinstance(data["spread_bps"], pd.Series) else pd.Series(data["spread_bps"], index=df.index)
    rolling_median_spread = s_bps_series.rolling(20, min_periods=1).median().replace(0.0, 1e-8)
    expansion_ratio = np.where(
        rolling_median_spread > 0, s_bps_series / rolling_median_spread, 1.0
    )
    data["spread_expansion_ratio"] = pd.Series(expansion_ratio, index=df.index).replace([np.inf, -np.inf], 1.0).fillna(1.0)

    # Liquidity vacuum occurs when spread blows out >= 2.5x normal or exceeds 35 bps
    data["liquidity_vacuum"] = (
        (data["spread_expansion_ratio"] >= 2.5) | (s_bps_series >= 35.0)
    ).astype(int)

    res = pd.DataFrame(data, index=df.index)
    return res.replace([np.inf, -np.inf], 0.0).fillna(0.0)
