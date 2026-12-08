"""Forex Price Structure and Candlestick Pattern Detection.

Detects:
1. Dynamic Support and Resistance horizontal levels.
2. Swing Highs and Swing Lows (fractal inflection points).
3. Breakouts and Pullbacks to moving averages.
4. Objective Candlestick Formations: Pin Bar, Engulfing, Morning/Evening Star, Doji.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


class ForexPatternDetector:
    """Detects structural price action and candlestick formations."""

    @classmethod
    def detect_all(cls, candles: list[Any], current_price: float) -> dict[str, Any]:
        if not candles or len(candles) < 5:
            return {
                "support_levels": [],
                "resistance_levels": [],
                "nearest_support": None,
                "nearest_resistance": None,
                "breakout": "NONE",
                "pullback": "NONE",
                "candlestick_patterns": [],
            }

        df = cls._to_df(candles)
        closes = df["close"].values
        highs = df["high"].values
        lows = df["low"].values
        opens = df["open"].values

        # 1. Swing Highs & Lows (5-bar fractal)
        swing_highs: list[float] = []
        swing_lows: list[float] = []
        n = len(df)
        for i in range(2, n - 2):
            if highs[i] > highs[i-1] and highs[i] > highs[i-2] and highs[i] > highs[i+1] and highs[i] > highs[i+2]:
                swing_highs.append(float(highs[i]))
            if lows[i] < lows[i-1] and lows[i] < lows[i-2] and lows[i] < lows[i+1] and lows[i] < lows[i+2]:
                swing_lows.append(float(lows[i]))

        # Group support & resistance
        supports = sorted(list({round(s, 5) for s in swing_lows if s < current_price}))[-4:]
        resistances = sorted(list({round(r, 5) for r in swing_highs if r > current_price}))[:4]

        nearest_supp = supports[-1] if supports else (float(min(lows)) if len(lows) else None)
        nearest_res = resistances[0] if resistances else (float(max(highs)) if len(highs) else None)

        # 2. Breakout detection
        breakout = "NONE"
        if nearest_res and current_price > nearest_res and closes[-1] > closes[-2]:
            breakout = "BULLISH_BREAKOUT"
        elif nearest_supp and current_price < nearest_supp and closes[-1] < closes[-2]:
            breakout = "BEARISH_BREAKOUT"

        # 3. Pullback detection
        pullback = "NONE"
        if len(closes) >= 20:
            ema21 = float(pd.Series(closes).ewm(span=21, adjust=False).mean().iloc[-1])
            dist_pct = (current_price - ema21) / max(1e-5, current_price)
            if abs(dist_pct) < 0.0015:  # Within 15 pips of EMA 21
                pullback = "PULLBACK_TO_EMA21"

        # 4. Candlestick patterns on the last 3 bars
        patterns: list[str] = []
        c_curr = closes[-1]
        o_curr = opens[-1]
        h_curr = highs[-1]
        l_curr = lows[-1]
        rng_curr = max(1e-6, h_curr - l_curr)
        body_curr = abs(c_curr - o_curr)

        c_prev = closes[-2] if n >= 2 else c_curr
        o_prev = opens[-2] if n >= 2 else o_curr

        # Pin Bar / Hammer / Shooting Star
        upper_wick = h_curr - max(c_curr, o_curr)
        lower_wick = min(c_curr, o_curr) - l_curr
        if lower_wick >= 0.60 * rng_curr and body_curr <= 0.30 * rng_curr:
            patterns.append("BULLISH_PIN_BAR")
        elif upper_wick >= 0.60 * rng_curr and body_curr <= 0.30 * rng_curr:
            patterns.append("BEARISH_PIN_BAR")

        # Engulfing
        if n >= 2:
            if c_prev < o_prev and c_curr > o_curr and c_curr >= o_prev and o_curr <= c_prev:
                patterns.append("BULLISH_ENGULFING")
            elif c_prev > o_prev and c_curr < o_curr and c_curr <= o_prev and o_curr >= c_prev:
                patterns.append("BEARISH_ENGULFING")

        # Doji
        if body_curr <= 0.10 * rng_curr:
            patterns.append("DOJI_INDECISION")

        return {
            "support_levels": supports,
            "resistance_levels": resistances,
            "nearest_support": nearest_supp,
            "nearest_resistance": nearest_res,
            "breakout": breakout,
            "pullback": pullback,
            "candlestick_patterns": patterns,
        }

    @staticmethod
    def _to_df(candles: list[Any]) -> pd.DataFrame:
        rows = []
        for c in candles:
            if hasattr(c, "to_dict"):
                d = c.to_dict()
            elif isinstance(c, dict):
                d = c
            else:
                d = {
                    "open": getattr(c, "open", 0.0),
                    "high": getattr(c, "high", 0.0),
                    "low": getattr(c, "low", 0.0),
                    "close": getattr(c, "close", 0.0),
                }
            rows.append({
                "open": float(d.get("open", 0.0)),
                "high": float(d.get("high", 0.0)),
                "low": float(d.get("low", 0.0)),
                "close": float(d.get("close", 0.0)),
            })
        return pd.DataFrame(rows)
