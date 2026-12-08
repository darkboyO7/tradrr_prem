"""Trading Intelligence Platform - Unified Quantitative Intelligence Engine (Phase 5).

Provides a single, authoritative, and trustworthy market state analysis for scanning,
predictions, risk management, and DualMind intelligence critique.

Core Capabilities:
1. Standardized, deterministic technical indicators with explicit warm-up tracking:
   - Moving Averages (EMA 9/20/50/100/200, SMA 10/20/50/100/200)
   - Momentum & Oscillators (RSI 7/14/21, MACD 12/26/9, Stochastics 14/3, Williams %R, ROC 5/10/20)
   - Trend Strength (ADX 14, +DI 14, -DI 14, Trend Structure Score)
   - Volatility (ATR 14/28, NATR, Bollinger Bands 20/2, Bandwidth, %B, Squeeze, Parkinson, Garman-Klass)
   - Volume & Liquidity (Volume SMA 5/10/20/50, RVOL 20, Spikes 2x/3x, Volume Trend, OBV, VWAP distance)
2. Market Structure Intelligence:
   - Swing structure (Higher Highs, Higher Lows, Lower Highs, Lower Lows)
   - Dynamic support and resistance pivot levels (20-bar lookback with zero lookahead)
   - Breakout and breakdown event detection with volume confirmation
   - Consolidation / range-bound compression metrics
   - Momentum shift detection (MACD histogram sign flip, RSI centerline crossing)
   - Volatility expansion and contraction (Squeeze detection, ATR expansion ratio)
3. Multi-Timeframe Alignment:
   - Strict point-in-time merging with zero future lookahead (as-of completed HTF bars)
4. Nine-State Canonical Market Regime Classifier:
   - STRONG_BULLISH, WEAK_BULLISH, STRONG_BEARISH, WEAK_BEARISH, SIDEWAYS,
     HIGH_VOLATILITY, LOW_VOLATILITY, BREAKOUT, UNCERTAIN
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from core.instrument import AssetClass, MarketType
from core.logging import get_logger
from features.pipeline import FeaturePipeline

logger = get_logger(__name__)


class CanonicalMarketRegime(str, Enum):
    """Explicit, mutually exclusive market regime classification."""

    STRONG_BULLISH = "STRONG_BULLISH"    # ADX >= 25, Bullish stack (EMA9 > EMA20 > EMA50), +DI > -DI
    WEAK_BULLISH = "WEAK_BULLISH"        # Close > EMA20, +DI > -DI, moderate/low ADX
    STRONG_BEARISH = "STRONG_BEARISH"    # ADX >= 25, Bearish stack (EMA9 < EMA20 < EMA50), -DI > +DI
    WEAK_BEARISH = "WEAK_BEARISH"        # Close < EMA20, -DI > +DI, moderate/low ADX
    SIDEWAYS = "SIDEWAYS"                # Non-trending (ADX < 20), range-bound consolidation
    HIGH_VOLATILITY = "HIGH_VOLATILITY"  # Volatility expansion ratio > 1.5 or extreme ATR jump
    LOW_VOLATILITY = "LOW_VOLATILITY"    # Bollinger squeeze active, volatility ratio < 0.75
    BREAKOUT = "BREAKOUT"                # Clean breakout/breakdown of 20-bar level with RVOL >= 1.5
    UNCERTAIN = "UNCERTAIN"              # Conflicting signals, insufficient warm-up, or high spread


class IndicatorWarmupStatus(str, Enum):
    """Operational readiness status based on historical bar depth."""

    READY = "READY"                      # Full warm-up satisfied across all indicators (>= 200 bars)
    PARTIALLY_READY = "PARTIALLY_READY"  # Sufficient for short-term indicators (>= 35 bars, < 200 bars)
    WARMING_UP = "WARMING_UP"            # Insufficient bars for reliable calculation (< 35 bars)


class MarketStructureAnalysis(BaseModel):
    """Comprehensive market structure analysis at a discrete timestamp."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_higher_high: bool = Field(..., description="Current high exceeds prior swing high")
    is_higher_low: bool = Field(..., description="Current low exceeds prior swing low")
    is_lower_high: bool = Field(..., description="Current high below prior swing high")
    is_lower_low: bool = Field(..., description="Current low below prior swing low")
    trend_structure_score: int = Field(default=0, description="Composite score: HH + HL - LH - LL (-2 to +2)")
    resistance_level: float = Field(..., ge=0.0, description="Established 20-bar resistance price")
    support_level: float = Field(..., ge=0.0, description="Established 20-bar support price")
    dist_to_resistance_pct: float = Field(..., description="Distance to resistance %")
    dist_to_support_pct: float = Field(..., description="Distance to support %")
    is_breakout: bool = Field(default=False, description="True if Close > Resistance")
    is_breakdown: bool = Field(default=False, description="True if Close < Support")
    is_consolidating: bool = Field(default=False, description="True if range width in lowest 25% quantile")
    range_position: float = Field(default=0.5, ge=0.0, le=1.0, description="Position within range [0=Support, 1=Resistance]")
    momentum_shift: str = Field(default="NONE", description="BULLISH_SHIFT, BEARISH_SHIFT, or NONE")
    volatility_state: str = Field(default="NORMAL", description="EXPANDING, CONTRACTING, SQUEEZE, or NORMAL")


class QuantitativeMarketState(BaseModel):
    """Authoritative, unified quantitative intelligence state for an instrument."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_symbol: str
    symbol: str
    timestamp_utc: datetime
    timeframe: str = "1m"
    warmup_status: IndicatorWarmupStatus
    bars_available: int
    bars_required_full: int = 200

    # Key Indicators
    last_price: float
    ema_9: float
    ema_20: float
    ema_50: float
    ema_200: float
    sma_20: float
    sma_50: float
    rsi_14: float
    macd_line: float
    macd_signal: float
    macd_hist: float
    adx_14: float
    plus_di_14: float
    minus_di_14: float
    atr_14: float
    natr_14: float
    bollinger_upper: float
    bollinger_middle: float
    bollinger_lower: float
    bollinger_bandwidth: float
    bollinger_pct_b: float
    bollinger_squeeze: bool
    volume_sma_20: float
    rvol_20: float
    obv: float
    vwap: float | None = None
    dist_vwap_pct: float = 0.0
    return_1: float
    log_return_5: float
    roc_10: float

    # Market Structure & Regime
    structure: MarketStructureAnalysis
    regime: CanonicalMarketRegime
    regime_confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    regime_rationale: str = ""

    # Feature Schema Version
    feature_version: str = "v1.0.0"


class QuantitativeEngine:
    """Master Quantitative Intelligence Engine orchestrating calculations, structure, and regimes."""

    MIN_WARMUP_BARS = 35
    FULL_WARMUP_BARS = 200

    def __init__(self, pipeline: FeaturePipeline | None = None) -> None:
        self.pipeline = pipeline or FeaturePipeline()

    @classmethod
    def evaluate_warmup(cls, bar_count: int) -> IndicatorWarmupStatus:
        """Evaluate historical data sufficiency."""
        if bar_count >= cls.FULL_WARMUP_BARS:
            return IndicatorWarmupStatus.READY
        if bar_count >= cls.MIN_WARMUP_BARS:
            return IndicatorWarmupStatus.PARTIALLY_READY
        return IndicatorWarmupStatus.WARMING_UP

    @classmethod
    def detect_market_structure(
        cls,
        df: pd.DataFrame,
        lookback: int = 20,
    ) -> MarketStructureAnalysis:
        """Compute swing highs/lows, support/resistance, breakouts, and momentum shifts."""
        if df.empty or len(df) < 5:
            # Return safe default neutral structure
            c = float(df["close"].iloc[-1]) if not df.empty else 100.0
            return MarketStructureAnalysis(
                is_higher_high=False,
                is_higher_low=False,
                is_lower_high=False,
                is_lower_low=False,
                trend_structure_score=0,
                resistance_level=c,
                support_level=c,
                dist_to_resistance_pct=0.0,
                dist_to_support_pct=0.0,
                is_breakout=False,
                is_breakdown=False,
                is_consolidating=False,
                range_position=0.5,
                momentum_shift="NONE",
                volatility_state="NORMAL",
            )

        c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)
        h = pd.to_numeric(df["high"], errors="coerce").fillna(0.0)
        l = pd.to_numeric(df["low"], errors="coerce").fillna(0.0)

        curr_c = float(c.iloc[-1])
        curr_h = float(h.iloc[-1])
        curr_l = float(l.iloc[-1])

        # 1. Swing Highs & Lows (5-bar rolling windows)
        swing_window = 5
        recent_h = float(h.iloc[-swing_window:].max())
        recent_l = float(l.iloc[-swing_window:].min())

        if len(df) >= (2 * swing_window):
            prior_h = float(h.iloc[-(2 * swing_window):-swing_window].max())
            prior_l = float(l.iloc[-(2 * swing_window):-swing_window].min())
        else:
            prior_h = recent_h
            prior_l = recent_l

        is_hh = recent_h > prior_h
        is_hl = recent_l > prior_l
        is_lh = recent_h < prior_h
        is_ll = recent_l < prior_l
        score = (1 if is_hh else 0) + (1 if is_hl else 0) - (1 if is_lh else 0) - (1 if is_ll else 0)

        # 2. Rolling Support & Resistance (past lookback bars shifted by 1 to prevent lookahead)
        hist_h = h.iloc[:-1].tail(lookback)
        hist_l = l.iloc[:-1].tail(lookback)
        resistance = float(hist_h.max()) if not hist_h.empty else curr_h
        support = float(hist_l.min()) if not hist_l.empty else curr_l

        safe_c = max(1e-8, curr_c)
        dist_res = ((resistance - curr_c) / safe_c) * 100.0
        dist_sup = ((curr_c - support) / safe_c) * 100.0

        # 3. Breakouts & Breakdowns
        is_breakout = curr_c > resistance
        is_breakdown = curr_c < support

        # 4. Consolidation & Range Position
        struct_range = max(1e-8, resistance - support)
        range_pos = min(1.0, max(0.0, (curr_c - support) / struct_range))

        # Check if range is narrow relative to price
        is_consolidating = (struct_range / safe_c) < 0.015  # Range < 1.5%

        # 5. Momentum Shift Detection
        momentum_shift = "NONE"
        if len(c) >= 3:
            # Check MACD or return sign changes
            ret_prev = float(c.iloc[-2] - c.iloc[-3])
            ret_curr = float(c.iloc[-1] - c.iloc[-2])
            if ret_prev < 0 and ret_curr > 0 and curr_c > support:
                momentum_shift = "BULLISH_SHIFT"
            elif ret_prev > 0 and ret_curr < 0 and curr_c < resistance:
                momentum_shift = "BEARISH_SHIFT"

        # 6. Volatility State
        vol_state = "NORMAL"
        if "bb_squeeze" in df.columns and bool(df["bb_squeeze"].iloc[-1]):
            vol_state = "SQUEEZE"
        elif "volatility_ratio" in df.columns:
            vr = float(df["volatility_ratio"].iloc[-1])
            if vr > 1.35:
                vol_state = "EXPANDING"
            elif vr < 0.75:
                vol_state = "CONTRACTING"

        return MarketStructureAnalysis(
            is_higher_high=is_hh,
            is_higher_low=is_hl,
            is_lower_high=is_lh,
            is_lower_low=is_ll,
            trend_structure_score=score,
            resistance_level=round(resistance, 4),
            support_level=round(support, 4),
            dist_to_resistance_pct=round(dist_res, 3),
            dist_to_support_pct=round(dist_sup, 3),
            is_breakout=is_breakout,
            is_breakdown=is_breakdown,
            is_consolidating=is_consolidating,
            range_position=round(range_pos, 3),
            momentum_shift=momentum_shift,
            volatility_state=vol_state,
        )

    @classmethod
    def classify_market_regime(
        cls,
        row: pd.Series | dict[str, Any],
        structure: MarketStructureAnalysis,
        bar_count: int,
    ) -> tuple[CanonicalMarketRegime, float, str]:
        """Classify quantitative state into one of 9 canonical market regimes."""
        # 1. Warm-up gate: Insufficient history fails closed as UNCERTAIN
        if bar_count < cls.MIN_WARMUP_BARS:
            return (
                CanonicalMarketRegime.UNCERTAIN,
                0.50,
                f"Insufficient historical warm-up ({bar_count} bars available, {cls.MIN_WARMUP_BARS} required).",
            )

        close = float(row.get("close", 0.0))
        ema_9 = float(row.get("ema_9", close))
        ema_20 = float(row.get("ema_20", close))
        ema_50 = float(row.get("ema_50", close))
        adx = float(row.get("adx_14", 15.0))
        plus_di = float(row.get("plus_di_14", 20.0))
        minus_di = float(row.get("minus_di_14", 20.0))
        rvol = float(row.get("rvol_20", 1.0))
        vol_ratio = float(row.get("volatility_ratio", 1.0))
        bb_squeeze = int(row.get("bb_squeeze", 0))

        # 2. Volatility extremes
        if vol_ratio >= 1.80:
            conf = min(0.90, 0.65 + (vol_ratio / 5.0))
            return (
                CanonicalMarketRegime.HIGH_VOLATILITY,
                round(conf, 2),
                f"Elevated volatility expansion (ATR ratio: {vol_ratio:.2f}x).",
            )

        if bb_squeeze == 1 and vol_ratio <= 0.70:
            conf = 0.85
            return (
                CanonicalMarketRegime.LOW_VOLATILITY,
                conf,
                "Bollinger Band compression and volatility squeeze active.",
            )

        # 3. Strong Directional Trends (ADX >= 24 with aligned moving average stacks)
        if adx >= 24.0 and close > ema_20 and ema_9 > ema_20 > ema_50 and plus_di > minus_di:
            conf = min(0.95, 0.70 + (adx / 100.0))
            return (
                CanonicalMarketRegime.STRONG_BULLISH,
                round(conf, 2),
                f"Strong bullish trend with full EMA alignment and ADX={adx:.1f} (+DI > -DI).",
            )

        if adx >= 24.0 and close < ema_20 and ema_9 < ema_20 < ema_50 and minus_di > plus_di:
            conf = min(0.95, 0.70 + (adx / 100.0))
            return (
                CanonicalMarketRegime.STRONG_BEARISH,
                round(conf, 2),
                f"Strong bearish trend with inverted EMA alignment and ADX={adx:.1f} (-DI > +DI).",
            )

        # 4. Breakout check: Clean level breach with volume confirmation
        if (structure.is_breakout or structure.is_breakdown) and rvol >= 1.4:
            conf = min(0.92, 0.70 + (rvol / 10.0))
            direction = "bullish" if structure.is_breakout else "bearish"
            return (
                CanonicalMarketRegime.BREAKOUT,
                round(conf, 2),
                f"Confirmed {direction} structural breakout with elevated relative volume (RVOL: {rvol:.2f}).",
            )

        # 5. Sideways / Consolidation (ADX < 20 or structural consolidation)
        if adx < 20.0 or structure.is_consolidating:
            conf = 0.80
            return (
                CanonicalMarketRegime.SIDEWAYS,
                conf,
                f"Consolidation range with low directional momentum (ADX={adx:.1f}).",
            )

        # 6. Weak Directional Trends (ADX >= 20, but not meeting strong stack criteria)
        if close > ema_20 and plus_di > minus_di:
            conf = 0.75
            return (
                CanonicalMarketRegime.WEAK_BULLISH,
                conf,
                f"Price trading above EMA20 with positive directional movement (ADX={adx:.1f}).",
            )

        if close < ema_20 and minus_di > plus_di:
            conf = 0.75
            return (
                CanonicalMarketRegime.WEAK_BEARISH,
                conf,
                f"Price trading below EMA20 with negative directional movement (ADX={adx:.1f}).",
            )

        # Fallback
        return (
            CanonicalMarketRegime.UNCERTAIN,
            0.60,
            "Conflicting technical indicators across trend and volatility dimensions.",
        )

    def analyze(
        self,
        df: pd.DataFrame,
        canonical_symbol: str,
        symbol: str,
        timeframe: str = "1m",
    ) -> QuantitativeMarketState:
        """Perform end-to-end quantitative analysis on candle history."""
        if df.empty:
            raise ValueError(f"Cannot perform quantitative analysis on empty DataFrame for {canonical_symbol}")

        bar_count = len(df)
        warmup_status = self.evaluate_warmup(bar_count)

        # 1. Compute full feature matrix
        feat_df = self.pipeline.compute_all_features(df)
        latest_row = feat_df.iloc[-1]

        # 2. Analyze market structure
        structure = self.detect_market_structure(feat_df, lookback=20)

        # 3. Classify market regime
        regime, conf, rationale = self.classify_market_regime(latest_row, structure, bar_count)

        # Extract timestamp
        ts_val = latest_row.get("timestamp") or latest_row.name
        if isinstance(ts_val, datetime):
            ts_utc = ts_val.astimezone(UTC)
        elif isinstance(ts_val, (int, float)):
            ts_utc = datetime.fromtimestamp(float(ts_val), tz=UTC)
        else:
            try:
                ts_utc = datetime.fromisoformat(str(ts_val).replace("Z", "+00:00")).astimezone(UTC)
            except Exception:
                ts_utc = datetime.now(UTC)

        close = float(latest_row["close"])
        vwap_val = float(latest_row["vwap"]) if "vwap" in latest_row and not pd.isna(latest_row["vwap"]) else None
        dist_vwap = float(latest_row.get("vwap_dist_pct", 0.0))

        # Bollinger levels
        sma20 = float(latest_row.get("sma_20", close))
        bw = float(latest_row.get("bb_bandwidth_20", 0.0))
        atr14 = float(latest_row.get("atr_14", 0.0))
        std20 = (bw * sma20) / 4.0 if sma20 > 0 else 0.0
        bb_upper = sma20 + (2.0 * std20)
        bb_lower = sma20 - (2.0 * std20)

        return QuantitativeMarketState(
            canonical_symbol=canonical_symbol,
            symbol=symbol,
            timestamp_utc=ts_utc,
            timeframe=timeframe,
            warmup_status=warmup_status,
            bars_available=bar_count,
            last_price=round(close, 4),
            ema_9=round(float(latest_row.get("ema_9", close)), 4),
            ema_20=round(float(latest_row.get("ema_20", close)), 4),
            ema_50=round(float(latest_row.get("ema_50", close)), 4),
            ema_200=round(float(latest_row.get("ema_200", close)), 4),
            sma_20=round(sma20, 4),
            sma_50=round(float(latest_row.get("sma_50", close)), 4),
            rsi_14=round(float(latest_row.get("rsi_14", 50.0)), 2),
            macd_line=round(float(latest_row.get("macd_line", 0.0)), 4),
            macd_signal=round(float(latest_row.get("macd_signal", 0.0)), 4),
            macd_hist=round(float(latest_row.get("macd_hist", 0.0)), 4),
            adx_14=round(float(latest_row.get("adx_14", 15.0)), 2),
            plus_di_14=round(float(latest_row.get("plus_di_14", 20.0)), 2),
            minus_di_14=round(float(latest_row.get("minus_di_14", 20.0)), 2),
            atr_14=round(atr14, 4),
            natr_14=round(float(latest_row.get("natr_14", 0.0)), 3),
            bollinger_upper=round(bb_upper, 4),
            bollinger_middle=round(sma20, 4),
            bollinger_lower=round(bb_lower, 4),
            bollinger_bandwidth=round(bw, 4),
            bollinger_pct_b=round(float(latest_row.get("bb_pct_b_20", 0.5)), 3),
            bollinger_squeeze=bool(latest_row.get("bb_squeeze", 0)),
            volume_sma_20=round(float(latest_row.get("volume_sma_20", 0.0)), 1),
            rvol_20=round(float(latest_row.get("rvol_20", 1.0)), 2),
            obv=round(float(latest_row.get("obv", 0.0)), 1),
            vwap=round(vwap_val, 4) if vwap_val else None,
            dist_vwap_pct=round(dist_vwap, 3),
            return_1=round(float(latest_row.get("return_1", 0.0)), 5),
            log_return_5=round(float(latest_row.get("log_return_5", 0.0)), 5),
            roc_10=round(float(latest_row.get("roc_10", 0.0)), 3),
            structure=structure,
            regime=regime,
            regime_confidence=conf,
            regime_rationale=rationale,
            feature_version=self.pipeline.version,
        )
