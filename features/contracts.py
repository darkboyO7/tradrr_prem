"""Trading Intelligence Platform - Reusable Typed Feature Group Contracts.

Defines standardized Pydantic models for individual feature families:
Price, Trend, Momentum, Volatility, Volume, Market Structure, and Microstructure.
Enforces numerical validation, finite values (no NaN / Inf), and timestamp/provenance metadata.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator


class BaseFeatureGroup(BaseModel):
    """Base class for all feature groups with strict finite-number validation."""

    class Config:
        arbitrary_types_allowed = True
        validate_assignment = True

    @classmethod
    def sanitize_float(cls, val: Any, default: float = 0.0) -> float:
        """Sanitize any numeric value, guaranteeing finite float."""
        if val is None:
            return default
        try:
            f = float(val)
            if math.isnan(f) or math.isinf(f):
                return default
            return f
        except (ValueError, TypeError):
            return default


class PriceFeatureGroup(BaseFeatureGroup):
    """Normalized price dynamics, returns, candle geometry, and gaps."""

    return_1: float = Field(default=0.0, description="1-bar simple return")
    log_return_1: float = Field(default=0.0, description="1-bar log return")
    return_5: float = Field(default=0.0, description="5-bar simple return")
    log_return_5: float = Field(default=0.0, description="5-bar log return")
    return_20: float = Field(default=0.0, description="20-bar simple return")
    log_return_20: float = Field(default=0.0, description="20-bar log return")
    candle_range: float = Field(default=0.0, ge=0.0, description="High minus Low")
    candle_range_pct: float = Field(default=0.0, ge=0.0, description="Range normalized by Close")
    candle_body: float = Field(default=0.0, ge=0.0, description="Absolute Close minus Open")
    candle_body_ratio: float = Field(default=0.0, ge=0.0, le=1.0, description="Body to Range ratio")
    upper_wick_ratio: float = Field(default=0.0, ge=0.0, le=1.0, description="Upper wick to Range ratio")
    lower_wick_ratio: float = Field(default=0.0, ge=0.0, le=1.0, description="Lower wick to Range ratio")
    candle_direction: int = Field(default=0, description="Polarity: 1=bullish, -1=bearish, 0=neutral")
    gap_pct: float = Field(default=0.0, description="Percentage gap from previous close to open")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> PriceFeatureGroup:
        return cls(
            return_1=cls.sanitize_float(s.get("return_1")),
            log_return_1=cls.sanitize_float(s.get("log_return_1")),
            return_5=cls.sanitize_float(s.get("return_5")),
            log_return_5=cls.sanitize_float(s.get("log_return_5")),
            return_20=cls.sanitize_float(s.get("return_20")),
            log_return_20=cls.sanitize_float(s.get("log_return_20")),
            candle_range=cls.sanitize_float(s.get("candle_range")),
            candle_range_pct=cls.sanitize_float(s.get("candle_range_pct")),
            candle_body=cls.sanitize_float(s.get("candle_body")),
            candle_body_ratio=min(1.0, max(0.0, cls.sanitize_float(s.get("candle_body_ratio")))),
            upper_wick_ratio=min(1.0, max(0.0, cls.sanitize_float(s.get("upper_wick_ratio")))),
            lower_wick_ratio=min(1.0, max(0.0, cls.sanitize_float(s.get("lower_wick_ratio")))),
            candle_direction=int(cls.sanitize_float(s.get("candle_direction"))),
            gap_pct=cls.sanitize_float(s.get("gap_pct")),
        )


class TrendFeatureGroup(BaseFeatureGroup):
    """Moving average alignments, slope dynamics, ADX, and swing structure."""

    sma_20: float = Field(default=0.0, description="20-period simple moving average")
    dist_sma_20_pct: float = Field(default=0.0, description="Close percentage distance from SMA20")
    ema_9: float = Field(default=0.0, description="9-period exponential moving average")
    ema_20: float = Field(default=0.0, description="20-period exponential moving average")
    ema_50: float = Field(default=0.0, description="50-period exponential moving average")
    ema_200: float = Field(default=0.0, description="200-period exponential moving average")
    dist_ema_20_pct: float = Field(default=0.0, description="Close percentage distance from EMA20")
    ema_9_slope_5: float = Field(default=0.0, description="5-bar slope of EMA9")
    ema_20_slope_5: float = Field(default=0.0, description="5-bar slope of EMA20")
    ema_bullish_stack: int = Field(default=0, description="1 if EMA9 > EMA20 > EMA50 else 0")
    ema_bearish_stack: int = Field(default=0, description="1 if EMA9 < EMA20 < EMA50 else 0")
    plus_di_14: float = Field(default=20.0, ge=0.0, le=100.0, description="+DI (14)")
    minus_di_14: float = Field(default=20.0, ge=0.0, le=100.0, description="-DI (14)")
    adx_14: float = Field(default=15.0, ge=0.0, le=100.0, description="ADX trend strength (14)")
    trend_structure_score: int = Field(default=0, description="Swing structure score (-2 to +2)")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> TrendFeatureGroup:
        return cls(
            sma_20=cls.sanitize_float(s.get("sma_20")),
            dist_sma_20_pct=cls.sanitize_float(s.get("dist_sma_20_pct")),
            ema_9=cls.sanitize_float(s.get("ema_9")),
            ema_20=cls.sanitize_float(s.get("ema_20")),
            ema_50=cls.sanitize_float(s.get("ema_50")),
            ema_200=cls.sanitize_float(s.get("ema_200")),
            dist_ema_20_pct=cls.sanitize_float(s.get("dist_ema_20_pct")),
            ema_9_slope_5=cls.sanitize_float(s.get("ema_9_slope_5")),
            ema_20_slope_5=cls.sanitize_float(s.get("ema_20_slope_5")),
            ema_bullish_stack=int(cls.sanitize_float(s.get("ema_bullish_stack"))),
            ema_bearish_stack=int(cls.sanitize_float(s.get("ema_bearish_stack"))),
            plus_di_14=min(100.0, max(0.0, cls.sanitize_float(s.get("plus_di_14"), default=20.0))),
            minus_di_14=min(100.0, max(0.0, cls.sanitize_float(s.get("minus_di_14"), default=20.0))),
            adx_14=min(100.0, max(0.0, cls.sanitize_float(s.get("adx_14"), default=15.0))),
            trend_structure_score=int(cls.sanitize_float(s.get("trend_structure_score"))),
        )


class MomentumFeatureGroup(BaseFeatureGroup):
    """Oscillators, divergence components, MACD, and Rate of Change."""

    rsi_7: float = Field(default=50.0, ge=0.0, le=100.0, description="7-period RSI")
    rsi_14: float = Field(default=50.0, ge=0.0, le=100.0, description="14-period RSI")
    rsi_21: float = Field(default=50.0, ge=0.0, le=100.0, description="21-period RSI")
    macd_line: float = Field(default=0.0, description="MACD line (12, 26)")
    macd_signal: float = Field(default=0.0, description="MACD signal line (9)")
    macd_hist: float = Field(default=0.0, description="MACD histogram")
    macd_hist_slope_3: float = Field(default=0.0, description="3-bar slope of MACD histogram")
    roc_5: float = Field(default=0.0, description="5-bar Rate of Change %")
    roc_10: float = Field(default=0.0, description="10-bar Rate of Change %")
    roc_20: float = Field(default=0.0, description="20-bar Rate of Change %")
    stoch_k_14: float = Field(default=50.0, ge=0.0, le=100.0, description="Stochastic %K (14)")
    stoch_d_14: float = Field(default=50.0, ge=0.0, le=100.0, description="Stochastic %D (3)")
    williams_r_14: float = Field(default=-50.0, ge=-100.0, le=0.0, description="Williams %R (14)")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> MomentumFeatureGroup:
        return cls(
            rsi_7=min(100.0, max(0.0, cls.sanitize_float(s.get("rsi_7"), default=50.0))),
            rsi_14=min(100.0, max(0.0, cls.sanitize_float(s.get("rsi_14"), default=50.0))),
            rsi_21=min(100.0, max(0.0, cls.sanitize_float(s.get("rsi_21"), default=50.0))),
            macd_line=cls.sanitize_float(s.get("macd_line")),
            macd_signal=cls.sanitize_float(s.get("macd_signal")),
            macd_hist=cls.sanitize_float(s.get("macd_hist")),
            macd_hist_slope_3=cls.sanitize_float(s.get("macd_hist_slope_3")),
            roc_5=cls.sanitize_float(s.get("roc_5")),
            roc_10=cls.sanitize_float(s.get("roc_10")),
            roc_20=cls.sanitize_float(s.get("roc_20")),
            stoch_k_14=min(100.0, max(0.0, cls.sanitize_float(s.get("stoch_k_14"), default=50.0))),
            stoch_d_14=min(100.0, max(0.0, cls.sanitize_float(s.get("stoch_d_14"), default=50.0))),
            williams_r_14=min(0.0, max(-100.0, cls.sanitize_float(s.get("williams_r_14"), default=-50.0))),
        )


class VolatilityFeatureGroup(BaseFeatureGroup):
    """Average True Range, Bollinger Bands, and empirical volatility regime."""

    atr_14: float = Field(default=0.0, ge=0.0, description="14-period Average True Range")
    atr_28: float = Field(default=0.0, ge=0.0, description="28-period Average True Range")
    natr_14: float = Field(default=0.0, ge=0.0, description="Normalized ATR % (ATR / Close * 100)")
    rolling_vol_10: float = Field(default=0.0, ge=0.0, description="10-bar return standard deviation")
    rolling_vol_20: float = Field(default=0.0, ge=0.0, description="20-bar return standard deviation")
    parkinson_vol_20: float = Field(default=0.0, ge=0.0, description="20-bar Parkinson high-low volatility")
    garman_klass_vol_20: float = Field(default=0.0, ge=0.0, description="20-bar Garman-Klass volatility")
    bb_bandwidth_20: float = Field(default=0.0, ge=0.0, description="Bollinger Bandwidth (20, 2)")
    bb_pct_b_20: float = Field(default=0.5, description="Bollinger %B (20, 2)")
    bb_squeeze: int = Field(default=0, description="1 if in Bollinger squeeze else 0")
    volatility_ratio: float = Field(default=1.0, ge=0.0, description="Ratio of ATR14 to ATR100")
    volatility_regime: int = Field(default=1, ge=0, le=3, description="0=Low, 1=Normal, 2=High, 3=Extreme")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> VolatilityFeatureGroup:
        return cls(
            atr_14=max(0.0, cls.sanitize_float(s.get("atr_14"))),
            atr_28=max(0.0, cls.sanitize_float(s.get("atr_28"))),
            natr_14=max(0.0, cls.sanitize_float(s.get("natr_14"))),
            rolling_vol_10=max(0.0, cls.sanitize_float(s.get("rolling_vol_10"))),
            rolling_vol_20=max(0.0, cls.sanitize_float(s.get("rolling_vol_20"))),
            parkinson_vol_20=max(0.0, cls.sanitize_float(s.get("parkinson_vol_20"))),
            garman_klass_vol_20=max(0.0, cls.sanitize_float(s.get("garman_klass_vol_20"))),
            bb_bandwidth_20=max(0.0, cls.sanitize_float(s.get("bb_bandwidth_20"))),
            bb_pct_b_20=cls.sanitize_float(s.get("bb_pct_b_20"), default=0.5),
            bb_squeeze=int(cls.sanitize_float(s.get("bb_squeeze"))),
            volatility_ratio=max(0.0, cls.sanitize_float(s.get("volatility_ratio"), default=1.0)),
            volatility_regime=int(min(3, max(0, cls.sanitize_float(s.get("volatility_regime"), default=1)))),
        )


class VolumeFeatureGroup(BaseFeatureGroup):
    """Volume dynamics, relative volume (RVOL), spikes, OBV, and VWAP distance."""

    volume_sma_20: float = Field(default=0.0, ge=0.0, description="20-bar volume moving average")
    rvol_20: float = Field(default=1.0, ge=0.0, description="Relative Volume vs 20-bar SMA")
    volume_spike_2x: int = Field(default=0, description="1 if RVOL >= 2.0 else 0")
    volume_spike_3x: int = Field(default=0, description="1 if RVOL >= 3.0 else 0")
    volume_trend_5_20: float = Field(default=1.0, ge=0.0, description="Ratio of Volume SMA5 to SMA20")
    obv: float = Field(default=0.0, description="On-Balance Volume")
    obv_slope_5: float = Field(default=0.0, description="5-bar slope of OBV")
    vwap_dist_pct: float = Field(default=0.0, description="Percentage distance from VWAP")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> VolumeFeatureGroup:
        return cls(
            volume_sma_20=max(0.0, cls.sanitize_float(s.get("volume_sma_20"))),
            rvol_20=max(0.0, cls.sanitize_float(s.get("rvol_20"), default=1.0)),
            volume_spike_2x=int(cls.sanitize_float(s.get("volume_spike_2x"))),
            volume_spike_3x=int(cls.sanitize_float(s.get("volume_spike_3x"))),
            volume_trend_5_20=max(0.0, cls.sanitize_float(s.get("volume_trend_5_20"), default=1.0)),
            obv=cls.sanitize_float(s.get("obv")),
            obv_slope_5=cls.sanitize_float(s.get("obv_slope_5")),
            vwap_dist_pct=cls.sanitize_float(s.get("vwap_dist_pct")),
        )


class MarketStructureFeatureGroup(BaseFeatureGroup):
    """Support/resistance boundaries, breakouts, breakdowns, and consolidation metrics."""

    resistance_20: float = Field(default=0.0, ge=0.0, description="20-bar rolling resistance level")
    support_20: float = Field(default=0.0, ge=0.0, description="20-bar rolling support level")
    dist_to_resistance_pct_20: float = Field(default=0.0, description="Distance to resistance %")
    dist_to_support_pct_20: float = Field(default=0.0, description="Distance to support %")
    breakout_20: int = Field(default=0, description="1 if Close > Resistance else 0")
    breakdown_20: int = Field(default=0, description="1 if Close < Support else 0")
    is_consolidating_20: int = Field(default=0, description="1 if in narrow consolidation band else 0")
    range_position_20: float = Field(default=0.5, ge=0.0, le=1.0, description="Position within range [0=support, 1=resistance]")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> MarketStructureFeatureGroup:
        return cls(
            resistance_20=max(0.0, cls.sanitize_float(s.get("resistance_20"))),
            support_20=max(0.0, cls.sanitize_float(s.get("support_20"))),
            dist_to_resistance_pct_20=cls.sanitize_float(s.get("dist_to_resistance_pct_20")),
            dist_to_support_pct_20=cls.sanitize_float(s.get("dist_to_support_pct_20")),
            breakout_20=int(cls.sanitize_float(s.get("breakout_20"))),
            breakdown_20=int(cls.sanitize_float(s.get("breakdown_20"))),
            is_consolidating_20=int(cls.sanitize_float(s.get("is_consolidating_20"))),
            range_position_20=min(1.0, max(0.0, cls.sanitize_float(s.get("range_position_20"), default=0.5))),
        )


class MicrostructureFeatureGroup(BaseFeatureGroup):
    """Order book balance, micro-price premium, spread expansion, and liquidity vacuum."""

    spread_bps: float = Field(default=5.0, ge=0.0, description="Bid-ask spread in basis points")
    obi_top5: float = Field(default=0.0, ge=-1.0, le=1.0, description="Order book imbalance [-1.0, +1.0]")
    depth_ratio: float = Field(default=1.0, ge=0.0, description="Bid depth / Ask depth")
    micro_price_bps: float = Field(default=0.0, description="Micro-price premium in basis points")
    spread_expansion_ratio: float = Field(default=1.0, ge=0.0, description="Current spread / rolling median spread")
    liquidity_vacuum: int = Field(default=0, description="1 if spread blown out or severe thinness else 0")

    @classmethod
    def from_series(cls, s: pd.Series | dict[str, Any]) -> MicrostructureFeatureGroup:
        return cls(
            spread_bps=max(0.0, cls.sanitize_float(s.get("spread_bps"), default=5.0)),
            obi_top5=min(1.0, max(-1.0, cls.sanitize_float(s.get("obi_top5")))),
            depth_ratio=max(0.0, cls.sanitize_float(s.get("depth_ratio"), default=1.0)),
            micro_price_bps=cls.sanitize_float(s.get("micro_price_bps")),
            spread_expansion_ratio=max(0.0, cls.sanitize_float(s.get("spread_expansion_ratio"), default=1.0)),
            liquidity_vacuum=int(cls.sanitize_float(s.get("liquidity_vacuum"))),
        )


class CompositeFeatureVector(BaseModel):
    """Complete strongly typed, validated feature vector for an individual candle bar."""

    symbol: str
    timeframe: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    price: PriceFeatureGroup = Field(default_factory=PriceFeatureGroup)
    trend: TrendFeatureGroup = Field(default_factory=TrendFeatureGroup)
    momentum: MomentumFeatureGroup = Field(default_factory=MomentumFeatureGroup)
    volatility: VolatilityFeatureGroup = Field(default_factory=VolatilityFeatureGroup)
    volume: VolumeFeatureGroup = Field(default_factory=VolumeFeatureGroup)
    structure: MarketStructureFeatureGroup = Field(default_factory=MarketStructureFeatureGroup)
    microstructure: MicrostructureFeatureGroup = Field(default_factory=MicrostructureFeatureGroup)

    class Config:
        arbitrary_types_allowed = True

    def to_flat_dict(self) -> dict[str, Any]:
        """Convert all nested feature groups into a unified single-level dictionary."""
        d: dict[str, Any] = {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": self.timestamp.isoformat(),
        }
        d.update(self.price.model_dump())
        d.update(self.trend.model_dump())
        d.update(self.momentum.model_dump())
        d.update(self.volatility.model_dump())
        d.update(self.volume.model_dump())
        d.update(self.structure.model_dump())
        d.update(self.microstructure.model_dump())
        return d

    @classmethod
    def from_dataframe_row(
        cls,
        row: pd.Series | dict[str, Any],
        symbol: str,
        timeframe: str,
    ) -> CompositeFeatureVector:
        """Construct validated feature vector from a pandas Series or dictionary."""
        s = row if isinstance(row, dict) else row.to_dict()
        ts = s.get("timestamp")
        if isinstance(ts, pd.Timestamp):
            ts = ts.to_pydatetime()
        elif not isinstance(ts, datetime):
            ts = datetime.now(UTC)

        return cls(
            symbol=symbol,
            timeframe=timeframe,
            timestamp=ts,
            price=PriceFeatureGroup.from_series(s),
            trend=TrendFeatureGroup.from_series(s),
            momentum=MomentumFeatureGroup.from_series(s),
            volatility=VolatilityFeatureGroup.from_series(s),
            volume=VolumeFeatureGroup.from_series(s),
            structure=MarketStructureFeatureGroup.from_series(s),
            microstructure=MicrostructureFeatureGroup.from_series(s),
        )


class FeatureSchemaError(ValueError):
    """Raised when feature inputs violate the authoritative feature schema contract."""


CRITICAL_FEATURE_NAMES: tuple[str, ...] = (
    "return_1",
    "log_return_5",
    "candle_range_pct",
    "candle_body_ratio",
    "rsi_14",
    "macd_hist",
    "adx_14",
    "atr_14",
    "rvol_20",
    "volatility_regime",
)

FEATURE_SCHEMA_V1: dict[str, dict[str, Any]] = {
    "close": {"dtype": "float64", "critical": True, "min": 0.0, "max": None},
    "return_1": {"dtype": "float64", "critical": True, "min": -1.0, "max": 10.0},
    "log_return_5": {"dtype": "float64", "critical": True, "min": -10.0, "max": 10.0},
    "candle_range_pct": {"dtype": "float64", "critical": True, "min": 0.0, "max": 1.0},
    "candle_body_ratio": {"dtype": "float64", "critical": True, "min": 0.0, "max": 1.0},
    "rsi_14": {"dtype": "float64", "critical": True, "min": 0.0, "max": 100.0},
    "macd_hist": {"dtype": "float64", "critical": True, "min": None, "max": None},
    "adx_14": {"dtype": "float64", "critical": True, "min": 0.0, "max": 100.0},
    "atr_14": {"dtype": "float64", "critical": True, "min": 0.0, "max": None},
    "rvol_20": {"dtype": "float64", "critical": True, "min": 0.0, "max": None},
    "volatility_regime": {"dtype": "float64", "critical": True, "min": 0.0, "max": 3.0},
    "ema_9": {"dtype": "float64", "critical": False, "min": 0.0, "max": None},
    "ema_20": {"dtype": "float64", "critical": False, "min": 0.0, "max": None},
    "ema_50": {"dtype": "float64", "critical": False, "min": 0.0, "max": None},
    "plus_di_14": {"dtype": "float64", "critical": False, "min": 0.0, "max": 100.0},
    "minus_di_14": {"dtype": "float64", "critical": False, "min": 0.0, "max": 100.0},
    "macd": {"dtype": "float64", "critical": False, "min": None, "max": None},
    "macd_signal": {"dtype": "float64", "critical": False, "min": None, "max": None},
    "bb_pct_b_20": {"dtype": "float64", "critical": False, "min": None, "max": None},
    "bb_squeeze": {"dtype": "int64", "critical": False, "min": 0, "max": 1},
    "breakout_20": {"dtype": "int64", "critical": False, "min": 0, "max": 1},
    "breakdown_20": {"dtype": "int64", "critical": False, "min": 0, "max": 1},
}


def validate_feature_dataframe(
    df: pd.DataFrame,
    required_features: list[str] | tuple[str, ...] | None = None,
    disallow_nan_critical: bool = True,
    strict_raise: bool = True,
) -> tuple[bool, list[str]]:
    """Validate a DataFrame against the authoritative feature schema contract.

    Args:
        df: Input feature DataFrame.
        required_features: List of feature names required. If None, checks CRITICAL_FEATURE_NAMES.
        disallow_nan_critical: If True, flags NaN/Inf values in required features.
        strict_raise: If True, raises FeatureSchemaError on failure.

    Returns:
        Tuple of (is_valid: bool, issues: list[str]).
    """
    issues: list[str] = []
    reqs = list(required_features or CRITICAL_FEATURE_NAMES)

    if df.empty:
        issues.append("Feature DataFrame is completely empty (0 rows).")
        if strict_raise:
            raise FeatureSchemaError(issues[0])
        return False, issues

    missing_cols = [f for f in reqs if f not in df.columns]
    if missing_cols:
        issues.append(f"Missing required feature columns: {missing_cols}. Silent zero-fill is disallowed.")

    if disallow_nan_critical:
        for f in reqs:
            if f in df.columns:
                series = df[f]
                # Check for non-numeric or non-finite values
                nan_count = int(series.isna().sum())
                inf_count = int(np.isinf(pd.to_numeric(series, errors="coerce")).sum())
                if nan_count > 0:
                    issues.append(f"Feature '{f}' contains {nan_count} NaN values without valid data.")
                if inf_count > 0:
                    issues.append(f"Feature '{f}' contains {inf_count} Infinite values.")

    is_valid = len(issues) == 0
    if not is_valid and strict_raise:
        raise FeatureSchemaError("; ".join(issues))
    return is_valid, issues


def validate_feature_dict(
    feat_dict: dict[str, Any],
    required_features: list[str] | tuple[str, ...] | None = None,
    strict_raise: bool = True,
) -> tuple[bool, list[str]]:
    """Validate a single feature dictionary (e.g. from incremental engine) against schema."""
    issues: list[str] = []
    reqs = list(required_features or CRITICAL_FEATURE_NAMES)

    missing = [f for f in reqs if f not in feat_dict]
    if missing:
        issues.append(f"Missing required feature keys: {missing}. Silent zero-fill is disallowed.")

    for f in reqs:
        if f in feat_dict:
            val = feat_dict[f]
            if val is None:
                issues.append(f"Feature '{f}' is None.")
            else:
                try:
                    fval = float(val)
                    if math.isnan(fval) or math.isinf(fval):
                        issues.append(f"Feature '{f}' has non-finite value: {val}.")
                except (ValueError, TypeError):
                    issues.append(f"Feature '{f}' is non-numeric: {val}.")

    is_valid = len(issues) == 0
    if not is_valid and strict_raise:
        raise FeatureSchemaError("; ".join(issues))
    return is_valid, issues

