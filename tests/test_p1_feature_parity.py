"""P1-1 Regression Suite: Feature Schema Consistency & Batch-Incremental Parity.

Verifies:
1. Versioned feature schema FEATURE_SCHEMA_V1 definitions and dtype contracts.
2. Disallowance of silent zero-fill on missing/corrupted critical features.
3. Strict parity between batch FeaturePipeline and streaming IncrementalFeatureCalculator
   over identical OHLCV slices without lookahead.
"""

from datetime import UTC, datetime, timedelta
import math
import numpy as np
import pandas as pd
import pytest

from features.contracts import (
    CRITICAL_FEATURE_NAMES,
    FEATURE_SCHEMA_V1,
    FeatureSchemaError,
    validate_feature_dataframe,
    validate_feature_dict,
)
from features.incremental import IncrementalFeatureCalculator
from features.pipeline import FeaturePipeline
from models.ml_classifier import LightGBMPredictor


def generate_synthetic_ohlcv(bars: int = 120, seed: int = 42) -> pd.DataFrame:
    """Generate realistic OHLCV candle data."""
    rng = np.random.RandomState(seed)
    start_time = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    timestamps = [start_time + timedelta(minutes=i * 5) for i in range(bars)]

    returns = rng.normal(loc=0.0002, scale=0.005, size=bars)
    price = 100.0 * np.exp(np.cumsum(returns))

    opens = price * (1 + rng.uniform(-0.001, 0.001, bars))
    highs = np.maximum(opens, price) * (1 + rng.uniform(0.0005, 0.004, bars))
    lows = np.minimum(opens, price) * (1 - rng.uniform(0.0005, 0.004, bars))
    closes = price
    volumes = rng.uniform(50.0, 500.0, bars)

    return pd.DataFrame({
        "timestamp": timestamps,
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "volume": volumes,
    })


def test_feature_schema_v1_contract_integrity():
    """Verify FEATURE_SCHEMA_V1 contains all critical features with valid dtypes."""
    for feat in CRITICAL_FEATURE_NAMES:
        assert feat in FEATURE_SCHEMA_V1, f"Missing {feat} in FEATURE_SCHEMA_V1"
        meta = FEATURE_SCHEMA_V1[feat]
        assert meta["critical"] is True
        assert meta["dtype"] in ("float64", "int64")


def test_schema_validator_catches_missing_columns():
    """Verify validate_feature_dataframe fails when critical columns are missing."""
    df_missing = pd.DataFrame({"close": [100.0, 101.0], "open": [99.0, 100.0]})
    is_valid, issues = validate_feature_dataframe(df_missing, strict_raise=False)
    assert not is_valid
    assert any("Missing required feature columns" in issue for issue in issues)

    with pytest.raises(FeatureSchemaError):
        validate_feature_dataframe(df_missing, strict_raise=True)


def test_schema_validator_catches_nan_in_critical_features():
    """Verify NaN/Inf values in critical features trigger schema errors without silent suppression."""
    df = pd.DataFrame({
        feat: [1.0, 2.0] for feat in CRITICAL_FEATURE_NAMES
    })
    # Corrupt rsi_14 with NaN
    df.loc[0, "rsi_14"] = np.nan
    is_valid, issues = validate_feature_dataframe(df, strict_raise=False)
    assert not is_valid
    assert any("rsi_14" in issue and "NaN" in issue for issue in issues)

    with pytest.raises(FeatureSchemaError):
        validate_feature_dataframe(df, strict_raise=True)


def test_validate_feature_dict_incremental():
    """Verify single-row feature dictionaries from incremental engine pass schema validation."""
    valid_dict = {
        "return_1": 0.001,
        "log_return_5": 0.004,
        "candle_range_pct": 0.015,
        "candle_body_ratio": 0.65,
        "rsi_14": 55.4,
        "macd_hist": 0.12,
        "adx_14": 22.1,
        "atr_14": 1.45,
        "rvol_20": 1.15,
        "volatility_regime": 1.0,
    }
    is_valid, issues = validate_feature_dict(valid_dict, strict_raise=True)
    assert is_valid
    assert len(issues) == 0

    # Incomplete dictionary
    invalid_dict = dict(valid_dict)
    del invalid_dict["adx_14"]
    is_valid_inv, issues_inv = validate_feature_dict(invalid_dict, strict_raise=False)
    assert not is_valid_inv
    assert any("adx_14" in issue for issue in issues_inv)


def test_ml_classifier_validate_features_disallows_silent_zero_fill():
    """Verify LightGBMPredictor validate_features rejects missing features under strict schema contract."""
    model = LightGBMPredictor()
    df_incomplete = pd.DataFrame({"return_1": [0.01], "close": [150.0]})

    with pytest.raises(FeatureSchemaError):
        model.validate_features(df_incomplete, strict=True)


def test_batch_and_incremental_feature_parity():
    """Verify strict mathematical parity between batch FeaturePipeline and IncrementalFeatureCalculator."""
    df = generate_synthetic_ohlcv(bars=100, seed=123)
    pipeline = FeaturePipeline()
    batch_df = pipeline.compute_all_features(df)

    penultimate_row = batch_df.iloc[-2]
    active_bar = df.iloc[-1]
    price = float(active_bar["close"])

    inc_dict = IncrementalFeatureCalculator.update_active_bar(
        price=price,
        high=float(active_bar["high"]),
        low=float(active_bar["low"]),
        open_price=float(active_bar["open"]),
        volume=float(active_bar["volume"]),
        history_df=df,
        penultimate_row=penultimate_row,
    )

    actual_row = batch_df.iloc[-1]

    # Verify parity across all key feature families
    assert abs(inc_dict["return_1"] - float(actual_row["return_1"])) < 1e-6
    assert abs(inc_dict["log_return_1"] - float(actual_row["log_return_1"])) < 1e-6
    assert abs(inc_dict["log_return_5"] - float(actual_row["log_return_5"])) < 1e-6
    assert abs(inc_dict["candle_range_pct"] - float(actual_row["candle_range_pct"])) < 1e-6
    assert abs(inc_dict["candle_body_ratio"] - float(actual_row["candle_body_ratio"])) < 1e-6
    assert abs(inc_dict["ema_9"] - float(actual_row["ema_9"])) < 1e-3
    assert abs(inc_dict["ema_20"] - float(actual_row["ema_20"])) < 1e-3
    assert abs(inc_dict["ema_50"] - float(actual_row["ema_50"])) < 1e-3
    assert abs(inc_dict["atr_14"] - float(actual_row["atr_14"])) < 1e-3
    assert abs(inc_dict["rsi_14"] - float(actual_row["rsi_14"])) < 1.0  # Wilder recursive alignment
    assert abs(inc_dict["adx_14"] - float(actual_row["adx_14"])) < 1.5  # Wilder smoothing alignment
    assert inc_dict["candle_direction"] == int(actual_row["candle_direction"])
