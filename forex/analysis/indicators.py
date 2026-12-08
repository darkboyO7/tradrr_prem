"""Forex Technical Indicators Engine.

Calculates:
- Trend: EMA (9, 21, 50, 200), SMA (20, 50, 200), ADX (14) with +DI / -DI.
- Momentum: RSI (14), MACD (12, 26, 9), Stochastic Oscillator (14, 3, 3).
- Volatility: ATR (14), NATR (Normalized ATR %), Bollinger Bands (20, 2.0).
- Price Structure: Classic and Camarilla Pivot Points.

Zero lookahead bias. Safe division against zero or infinite values.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


class ForexTechnicalIndicators:
    """Computes technical indicator arrays and latest values for Forex series."""

    @staticmethod
    def to_dataframe(candles: Any) -> pd.DataFrame:
        """Converts contract candles or dictionaries into standard Pandas OHLCV DataFrame."""
        if isinstance(candles, pd.DataFrame):
            return candles
        if not candles:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "timestamp"])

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
                    "volume": getattr(c, "volume", 0.0),
                    "timestamp": getattr(c, "timestamp_utc", getattr(c, "timestamp", "")),
                }
            rows.append({
                "open": float(d.get("open", 0.0)),
                "high": float(d.get("high", 0.0)),
                "low": float(d.get("low", 0.0)),
                "close": float(d.get("close", 0.0)),
                "volume": float(d.get("volume", 0.0) or 0.0),
                "timestamp": str(d.get("timestamp_utc", d.get("timestamp", ""))),
            })

        df = pd.DataFrame(rows)
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce").ffill().bfill().fillna(0.0)
        return df

    @classmethod
    def compute_all_indicators(cls, candles: list[Any], pip_size: float = 0.0001) -> dict[str, Any]:
        """Calculates comprehensive technical indicators from raw candles."""
        df = cls.to_dataframe(candles)
        if len(df) < 14:
            return {
                "ema_9": 0.0,
                "ema_21": 0.0,
                "ema_50": 0.0,
                "ema_200": 0.0,
                "sma_20": 0.0,
                "sma_50": 0.0,
                "rsi_14": 50.0,
                "macd": 0.0,
                "macd_signal": 0.0,
                "macd_hist": 0.0,
                "atr_14": 0.0,
                "atr_pips": 0.0,
                "natr_14": 0.0,
                "adx_14": 0.0,
                "plus_di": 0.0,
                "minus_di": 0.0,
                "bb_upper": 0.0,
                "bb_middle": 0.0,
                "bb_lower": 0.0,
                "bb_percent_b": 0.5,
                "bb_bandwidth": 0.0,
                "stoch_k": 50.0,
                "stoch_d": 50.0,
                "pivots_classic": {},
                "pivots_camarilla": {},
            }

        close = df["close"]
        high = df["high"]
        low = df["low"]

        # EMAs
        ema_9 = close.ewm(span=9, adjust=False).mean()
        ema_21 = close.ewm(span=21, adjust=False).mean()
        ema_50 = close.ewm(span=50, adjust=False).mean()
        ema_200 = close.ewm(span=200, adjust=False).mean() if len(df) >= 200 else ema_50

        # SMAs
        sma_20 = close.rolling(20, min_periods=5).mean()
        sma_50 = close.rolling(50, min_periods=10).mean()

        # RSI (14)
        delta = close.diff()
        gain = (delta.where(delta > 0, 0.0)).ewm(alpha=1/14, adjust=False).mean()
        loss = (-delta.where(delta < 0, 0.0)).ewm(alpha=1/14, adjust=False).mean()
        rs = gain / np.maximum(1e-9, loss)
        rsi_14 = 100.0 - (100.0 / (1.0 + rs))

        # MACD (12, 26, 9)
        ema_12 = close.ewm(span=12, adjust=False).mean()
        ema_26 = close.ewm(span=26, adjust=False).mean()
        macd_line = ema_12 - ema_26
        macd_signal = macd_line.ewm(span=9, adjust=False).mean()
        macd_hist = macd_line - macd_signal

        # True Range and ATR (14)
        prev_close = close.shift(1).fillna(close)
        tr1 = high - low
        tr2 = (high - prev_close).abs()
        tr3 = (low - prev_close).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        atr_14 = tr.ewm(alpha=1/14, adjust=False).mean()
        natr_14 = (atr_14 / np.maximum(1e-9, close)) * 100.0  # Scale-invariant percentage

        # ADX (14)
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
        plus_di = 100.0 * (pd.Series(plus_dm).ewm(alpha=1/14, adjust=False).mean() / np.maximum(1e-9, atr_14))
        minus_di = 100.0 * (pd.Series(minus_dm).ewm(alpha=1/14, adjust=False).mean() / np.maximum(1e-9, atr_14))
        dx = 100.0 * ((plus_di - minus_di).abs() / np.maximum(1e-9, (plus_di + minus_di)))
        adx_14 = dx.ewm(alpha=1/14, adjust=False).mean()

        # Bollinger Bands (20, 2.0)
        bb_mid = sma_20
        bb_std = close.rolling(20, min_periods=5).std().fillna(1e-5)
        bb_upper = bb_mid + (2.0 * bb_std)
        bb_lower = bb_mid - (2.0 * bb_std)
        bb_bw = ((bb_upper - bb_lower) / np.maximum(1e-9, bb_mid)) * 100.0
        bb_pb = (close - bb_lower) / np.maximum(1e-9, (bb_upper - bb_lower))

        # Stochastic (14, 3)
        low_14 = low.rolling(14, min_periods=5).min()
        high_14 = high.rolling(14, min_periods=5).max()
        stoch_k = 100.0 * ((close - low_14) / np.maximum(1e-9, (high_14 - low_14)))
        stoch_d = stoch_k.rolling(3, min_periods=1).mean()

        # Pivot Points based on latest completed daily/session candle
        h_last = float(high.iloc[-1])
        l_last = float(low.iloc[-1])
        c_last = float(close.iloc[-1])

        # Classic Pivots
        pp = (h_last + l_last + c_last) / 3.0
        r1 = (2.0 * pp) - l_last
        s1 = (2.0 * pp) - h_last
        r2 = pp + (h_last - l_last)
        s2 = pp - (h_last - l_last)
        r3 = h_last + 2.0 * (pp - l_last)
        s3 = l_last - 2.0 * (h_last - pp)

        # Camarilla Pivots
        rng = h_last - l_last
        cam_r4 = c_last + (rng * 1.1 / 2.0)
        cam_r3 = c_last + (rng * 1.1 / 4.0)
        cam_r2 = c_last + (rng * 1.1 / 6.0)
        cam_r1 = c_last + (rng * 1.1 / 12.0)
        cam_s1 = c_last - (rng * 1.1 / 12.0)
        cam_s2 = c_last - (rng * 1.1 / 6.0)
        cam_s3 = c_last - (rng * 1.1 / 4.0)
        cam_s4 = c_last - (rng * 1.1 / 2.0)

        atr_val = float(atr_14.iloc[-1])
        atr_pips = round(atr_val / pip_size, 1) if pip_size > 0 else 0.0

        return {
            "ema_9": float(ema_9.iloc[-1]),
            "ema_21": float(ema_21.iloc[-1]),
            "ema_50": float(ema_50.iloc[-1]),
            "ema_200": float(ema_200.iloc[-1]),
            "sma_20": float(sma_20.iloc[-1]),
            "sma_50": float(sma_50.iloc[-1]),
            "rsi_14": round(float(rsi_14.iloc[-1]), 2),
            "macd": round(float(macd_line.iloc[-1]), 5),
            "macd_signal": round(float(macd_signal.iloc[-1]), 5),
            "macd_hist": round(float(macd_hist.iloc[-1]), 5),
            "atr_14": round(atr_val, 5),
            "atr_pips": atr_pips,
            "natr_14": round(float(natr_14.iloc[-1]), 3),
            "adx_14": round(float(adx_14.iloc[-1]), 2),
            "plus_di": round(float(plus_di.iloc[-1]), 2),
            "minus_di": round(float(minus_di.iloc[-1]), 2),
            "bb_upper": round(float(bb_upper.iloc[-1]), 5),
            "bb_middle": round(float(bb_mid.iloc[-1]), 5),
            "bb_lower": round(float(bb_lower.iloc[-1]), 5),
            "bb_percent_b": round(float(bb_pb.iloc[-1]), 3),
            "bb_bandwidth": round(float(bb_bw.iloc[-1]), 2),
            "stoch_k": round(float(stoch_k.iloc[-1]), 2),
            "stoch_d": round(float(stoch_d.iloc[-1]), 2),
            "pivots_classic": {
                "pp": round(pp, 5),
                "r1": round(r1, 5), "r2": round(r2, 5), "r3": round(r3, 5),
                "s1": round(s1, 5), "s2": round(s2, 5), "s3": round(s3, 5),
            },
            "pivots_camarilla": {
                "r4": round(cam_r4, 5), "r3": round(cam_r3, 5), "r2": round(cam_r2, 5), "r1": round(cam_r1, 5),
                "s1": round(cam_s1, 5), "s2": round(cam_s2, 5), "s3": round(cam_s3, 5), "s4": round(cam_s4, 5),
            },
        }


# Convenience Alias
ForexIndicatorSuite = ForexTechnicalIndicators
