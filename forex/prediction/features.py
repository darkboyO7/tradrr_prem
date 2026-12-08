"""Scale-Invariant Forex Feature Extractor.

Guarantees:
- Zero asset-scale sensitivity: Features are dimensionless ratios, normalized percentages, or bounded oscillators.
- Seamless compatibility between low-nominal pairs (EURUSD ~1.08) and high-nominal pairs (USDJPY ~156.00).
- Zero lookahead bias: Computes indicators strictly point-in-time using closed and current bars.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from forex.analysis.indicators import ForexTechnicalIndicators


class ForexFeatureExtractor:
    """Extracts scale-invariant feature vectors for Forex predictive modeling."""

    FEATURE_NAMES: list[str] = [
        "log_ret_1",
        "log_ret_3",
        "log_ret_6",
        "log_ret_12",
        "natr_14",
        "rsi_norm",
        "macd_norm",
        "macd_hist_norm",
        "bb_percent_b",
        "bb_bandwidth",
        "adx_norm",
        "di_spread",
        "stoch_k_norm",
        "stoch_d_norm",
        "trend_alignment",
        "dist_to_ema21_pct",
        "dist_to_ema50_pct",
    ]

    @classmethod
    def extract_features(cls, candles: list[Any], pip_size: float = 0.0001) -> dict[str, float]:
        """Extracts latest feature map from candle sequence."""
        df = ForexTechnicalIndicators.to_dataframe(candles)
        if len(df) < 15:
            return {name: 0.0 for name in cls.FEATURE_NAMES}

        close = df["close"].values
        closes_s = pd.Series(close)

        # Log returns
        ret_1 = math.log(close[-1] / max(1e-6, close[-2])) if len(close) >= 2 else 0.0
        ret_3 = math.log(close[-1] / max(1e-6, close[-4])) if len(close) >= 4 else 0.0
        ret_6 = math.log(close[-1] / max(1e-6, close[-7])) if len(close) >= 7 else 0.0
        ret_12 = math.log(close[-1] / max(1e-6, close[-13])) if len(close) >= 13 else 0.0

        ind = ForexTechnicalIndicators.compute_all_indicators(candles, pip_size=pip_size)

        c_now = close[-1]
        atr_val = max(1e-6, ind.get("atr_14", 1e-4))

        # Normalized features
        natr = ind.get("natr_14", 0.0)
        rsi_norm = (ind.get("rsi_14", 50.0) - 50.0) / 50.0  # -1.0 to +1.0
        macd_norm = ind.get("macd", 0.0) / atr_val
        macd_h_norm = ind.get("macd_hist", 0.0) / atr_val
        bb_pb = ind.get("bb_percent_b", 0.5)
        bb_bw = ind.get("bb_bandwidth", 0.0)
        adx_norm = ind.get("adx_14", 0.0) / 100.0
        di_spread = (ind.get("plus_di", 0.0) - ind.get("minus_di", 0.0)) / 100.0
        stoch_k_norm = (ind.get("stoch_k", 50.0) - 50.0) / 50.0
        stoch_d_norm = (ind.get("stoch_d", 50.0) - 50.0) / 50.0

        ema_21 = ind.get("ema_21", c_now)
        ema_50 = ind.get("ema_50", c_now)
        dist_ema21 = (c_now - ema_21) / max(1e-5, c_now) * 100.0
        dist_ema50 = (c_now - ema_50) / max(1e-5, c_now) * 100.0

        # Multi-timeframe trend alignment (1.0 = strong bull, -1.0 = strong bear, 0.0 = neutral)
        trend_score = 0.0
        if c_now > ema_21 > ema_50:
            trend_score = 1.0
        elif c_now < ema_21 < ema_50:
            trend_score = -1.0
        elif c_now > ema_21:
            trend_score = 0.5
        elif c_now < ema_21:
            trend_score = -0.5

        return {
            "log_ret_1": round(ret_1, 6),
            "log_ret_3": round(ret_3, 6),
            "log_ret_6": round(ret_6, 6),
            "log_ret_12": round(ret_12, 6),
            "natr_14": round(natr, 4),
            "rsi_norm": round(rsi_norm, 4),
            "macd_norm": round(macd_norm, 4),
            "macd_hist_norm": round(macd_h_norm, 4),
            "bb_percent_b": round(bb_pb, 4),
            "bb_bandwidth": round(bb_bw, 4),
            "adx_norm": round(adx_norm, 4),
            "di_spread": round(di_spread, 4),
            "stoch_k_norm": round(stoch_k_norm, 4),
            "stoch_d_norm": round(stoch_d_norm, 4),
            "trend_alignment": round(trend_score, 2),
            "dist_to_ema21_pct": round(dist_ema21, 4),
            "dist_to_ema50_pct": round(dist_ema50, 4),
        }
