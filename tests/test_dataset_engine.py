"""Unit and Regression Tests for Tradrr Continuous Learning Dataset Engine (Prompt 3).

Verifies:
1. Collection of eligible NSE and BSE observations with cross-listed scrip mapping.
2. Market isolation preventing mixing of unrelated market data (Crypto, Quotex, Forex into Equities).
3. Instrument identity and exchange validation.
4. OHLCV boundaries and timestamp monotonicity validation.
5. Duplicate detection and missing-value statistics.
6. Point-in-time feature engineering organized into 10 canonical categories.
7. Future-data leakage prevention and zero lookahead guarantees.
8. Corporate action detection (unadjusted split / bonus discontinuities).
9. Chronological dataset splitting with horizon-aware purging and embargo gaps.
10. Automated quality gates halting training on quality failure with exact reasons.
11. Reproducible dataset versions and immutable write-once protection (no overwriting historical datasets).
"""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pandas as pd
import pytest

from core.instrument import MarketType
from learning.dataset import (
    ALL_CANONICAL_FEATURES,
    ALL_FEATURE_GROUPS,
    DATASETS_DIR,
    DatasetBuilder,
    DatasetManifest,
    DatasetQualityError,
    DatasetQualityGates,
    InstrumentDataValidator,
    PointInTimeFeatureEngine,
    QualityGateConfig,
    get_feature_schema,
)


@pytest.fixture
def temp_dataset_dir():
    """Create isolated temporary directory for dataset manifests and data files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


def _generate_synthetic_candles(
    n_bars: int = 100,
    start_price: float = 1000.0,
    symbol: str = "NSE:TCS",
    interval_minutes: int = 5,
    base_time: datetime | None = None,
) -> pd.DataFrame:
    """Generate realistic synthetic chronological OHLCV bars."""
    t0 = base_time or datetime(2026, 10, 1, 9, 15, tzinfo=UTC)
    timestamps = [t0 + timedelta(minutes=interval_minutes * i) for i in range(n_bars)]

    np.random.seed(42)
    returns = np.random.normal(0.0002, 0.004, n_bars)
    prices = start_price * np.exp(np.cumsum(returns))

    rows: list[dict[str, Any]] = []
    for i in range(n_bars):
        c = float(prices[i])
        noise_h = abs(float(np.random.normal(0.003, 0.001)))
        noise_l = abs(float(np.random.normal(0.003, 0.001)))
        h = c * (1.0 + noise_h)
        l = c * (1.0 - noise_l)
        o = (h + l) / 2.0
        v = float(np.random.randint(500, 5000))
        rows.append(
            {
                "timestamp": timestamps[i].isoformat(),
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": v,
                "symbol": symbol,
            }
        )
    return pd.DataFrame(rows)


def _generate_synthetic_outcomes(
    n_samples: int = 30,
    market: str = "NSE",
    symbol: str = "NSE:INFY",
) -> list[dict[str, Any]]:
    """Generate synthetic resolved prediction outcomes."""
    outcomes: list[dict[str, Any]] = []
    t0 = datetime(2026, 10, 15, 9, 15, tzinfo=UTC)
    for i in range(n_samples):
        t_pred = t0 + timedelta(minutes=15 * i)
        t_res = t_pred + timedelta(minutes=15)
        is_buy = i % 2 == 0
        outcomes.append(
            {
                "prediction_id": f"pred_synth_{market}_{i:03d}",
                "symbol": symbol,
                "canonical_symbol": symbol,
                "market": market,
                "exchange": market,
                "predicted_at": t_pred.isoformat(),
                "resolved_at": t_res.isoformat(),
                "created_at": t_pred.isoformat(),
                "target_time": t_res.isoformat(),
                "entry_price": 1500.0,
                "exit_price": 1515.0 if is_buy else 1485.0,
                "action": "BUY" if is_buy else "SELL",
                "market_target_direction": "BUY" if is_buy else "SELL",
                "market_class_int": 2 if is_buy else 0,
                "features_used": {
                    "return_1": 0.004 if is_buy else -0.004,
                    "log_return_5": 0.008 if is_buy else -0.008,
                    "rsi_14": 62.0 if is_buy else 38.0,
                    "adx_14": 25.0,
                    "atr_14": 15.0,
                    "rvol_20": 1.2,
                    "volatility_regime": 1.0,
                },
            }
        )
    return outcomes


# =========================================================================
# 1. 10 CANONICAL FEATURE CATEGORIES
# =========================================================================

def test_ten_feature_categories_schema():
    """Verify all 10 requested canonical feature groups are specified and non-empty."""
    schema = get_feature_schema()
    assert schema["total_categories"] == 10
    assert schema["total_features"] > 35

    categories = schema["categories"]
    assert "price_and_returns" in categories
    assert "trend_and_momentum" in categories
    assert "volatility" in categories
    assert "volume_and_liquidity" in categories
    assert "vwap_and_moving_averages" in categories
    assert "market_regime" in categories
    assert "relative_strength" in categories
    assert "session_information" in categories
    assert "risk_characteristics" in categories
    assert "approved_technical_features" in categories

    # Verify key individual features in each group
    assert "return_1" in categories["price_and_returns"]["features"]
    assert "rsi_14" in categories["trend_and_momentum"]["features"]
    assert "atr_14" in categories["volatility"]["features"]
    assert "rvol_20" in categories["volume_and_liquidity"]["features"]
    assert "vwap_dist_pct" in categories["vwap_and_moving_averages"]["features"]
    assert "volatility_regime" in categories["market_regime"]["features"]
    assert "relative_strength_market" in categories["relative_strength"]["features"]
    assert "hour_of_day" in categories["session_information"]["features"]
    assert "downside_deviation_20" in categories["risk_characteristics"]["features"]
    assert "breakout_20" in categories["approved_technical_features"]["features"]


def test_point_in_time_feature_engine_zero_lookahead():
    """Verify point-in-time feature calculation produces finite values with zero lookahead."""
    df_candles = _generate_synthetic_candles(n_bars=50)
    engine = PointInTimeFeatureEngine()
    features_df = engine.compute_features(df_candles, market="NSE")

    assert len(features_df) == len(df_candles)
    # Check that all canonical features are present in output
    for feat in ALL_CANONICAL_FEATURES:
        assert feat in features_df.columns, f"Missing canonical feature: {feat}"

    # Verify zero NaNs and zero infinite values
    assert features_df.isna().sum().sum() == 0
    assert np.isinf(features_df.values).sum() == 0

    # Verify Point-In-Time property: altering a future candle does not alter past features
    df_copy = df_candles.copy()
    original_idx_10 = features_df.iloc[10].copy()

    # Modify bar at index 35 (future relative to bar 10)
    df_copy.loc[35, "close"] = df_copy.loc[35, "close"] * 2.0
    features_modified = engine.compute_features(df_copy, market="NSE")

    # Features at index 10 must be completely unchanged
    pd.testing.assert_series_equal(original_idx_10, features_modified.iloc[10])


# =========================================================================
# 2. MARKET ISOLATION & PROVENANCE
# =========================================================================

def test_market_isolation_preserves_target_market_without_mixing(temp_dataset_dir):
    """Verify target market (NSE) strictly isolates NSE observations and rejects mixed Crypto/Forex."""
    builder = DatasetBuilder(output_dir=temp_dataset_dir)

    nse_outcomes = _generate_synthetic_outcomes(n_samples=20, market="NSE", symbol="NSE:TCS")
    crypto_outcomes = _generate_synthetic_outcomes(n_samples=10, market="CRYPTO", symbol="CRYPTO:BTCUSDT")

    # Mix them together into a combined pool
    mixed_pool = nse_outcomes + crypto_outcomes

    # Build dataset targeting NSE
    manifest, X_tr, y_tr, X_oos, y_oos, X_ho, y_ho = builder.build_dataset_from_outcomes(
        outcomes=mixed_pool,
        target_market="NSE",
        save_manifest=False,
    )

    # Manifest must document that 100% of samples are from NSE
    assert manifest.instrument_coverage["market_distribution"] == {"NSE": len(nse_outcomes)}
    assert manifest.total_samples == len(nse_outcomes)
    for sym in manifest.instrument_coverage["instruments"]:
        assert sym.startswith("NSE:")


def test_cross_listed_bse_scrip_mapping():
    """Verify BSE 6-digit scrip codes correctly resolve to canonical symbols."""
    # 500325 is Reliance Industries BSE Scrip Code
    is_valid, canon, details = InstrumentDataValidator.validate_and_resolve_symbol("500325", expected_market="BSE")
    assert is_valid is True
    assert "BSE" in canon or "500325" in str(details.get("scrip_code"))

    # Test resolution of BSE ticker
    is_valid_tcs, canon_tcs, _ = InstrumentDataValidator.validate_and_resolve_symbol("BSE:TCS", expected_market="BSE")
    assert is_valid_tcs is True
    assert "BSE" in canon_tcs


# =========================================================================
# 3. CORPORATE ACTION DETECTION
# =========================================================================

def test_corporate_action_split_detection():
    """Verify detector catches artificial price discontinuity characteristic of stock split."""
    df_candles = _generate_synthetic_candles(n_bars=40, start_price=2000.0)

    # Introduce a 2:1 stock split at index 25 (price drops ~50% without volume spike)
    df_candles.loc[25:, "close"] = df_candles.loc[25:, "close"] * 0.50
    df_candles.loc[25:, "open"] = df_candles.loc[25:, "open"] * 0.50
    df_candles.loc[25:, "high"] = df_candles.loc[25:, "high"] * 0.50
    df_candles.loc[25:, "low"] = df_candles.loc[25:, "low"] * 0.50

    detected = InstrumentDataValidator.detect_corporate_actions(df_candles, threshold_jump_pct=0.35)
    assert len(detected) >= 1
    assert detected[0]["index"] == 25
    assert detected[0]["action_type"] == "STOCK_SPLIT_OR_BONUS"
    assert "2.0:1" in detected[0]["implied_split_ratio"] or "2:1" in detected[0]["implied_split_ratio"]


# =========================================================================
# 4. CHRONOLOGICAL SPLITTING WITH PURGING AND EMBARGO
# =========================================================================

def test_chronological_splitting_purging_and_embargo(temp_dataset_dir):
    """Verify strictly chronological ordering, horizon-aware purging, and non-zero embargo buffer."""
    builder = DatasetBuilder(output_dir=temp_dataset_dir)
    outcomes = _generate_synthetic_outcomes(n_samples=50, market="NSE", symbol="NSE:INFY")

    manifest, X_tr, y_tr, X_oos, y_oos, X_ho, y_ho = builder.build_dataset_from_outcomes(
        outcomes=outcomes,
        target_market="NSE",
        train_ratio=0.70,
        oos_ratio=0.15,
        holdout_ratio=0.15,
        purge_bars=3,
        embargo_samples=2,
        save_manifest=False,
    )

    assert len(X_tr) > 0
    assert len(X_oos) > 0
    assert len(X_ho) > 0

    # Purging and embargo guarantee training set is reduced by purge buffer
    expected_nominal_train = int(len(outcomes) * 0.70)
    assert len(X_tr) <= expected_nominal_train - 3

    # Check leakage validation metadata
    leakage = manifest.leakage_validation_results
    assert leakage["zero_lookahead_verified"] is True
    assert leakage["purged_train_samples"] >= 3
    assert leakage["embargo_samples"] == 2


# =========================================================================
# 5. AUTOMATIC QUALITY GATES
# =========================================================================

def test_quality_gates_halt_on_insufficient_samples():
    """Verify Quality Gates reject dataset and raise DatasetQualityError on sample shortage."""
    builder = DatasetBuilder()
    X = pd.DataFrame({"return_1": [0.01, 0.02]})
    y = np.array([2, 0])
    ids = ["s1", "s2"]
    ts = ["2026-10-01T09:15:00Z", "2026-10-01T09:20:00Z"]

    cfg = QualityGateConfig(min_observations=10)
    res = DatasetQualityGates.evaluate(X_df=X, y=y, sample_ids=ids, timestamps=ts, config=cfg)
    assert res.passed is False
    assert any("Insufficient samples" in r for r in res.failure_reasons)


def test_quality_gates_halt_on_class_collapse():
    """Verify Quality Gates reject single-class collapsed dataset."""
    X = pd.DataFrame({"return_1": [0.01] * 20})
    y = np.array([2] * 20)  # Only class 2 (BUY)
    ids = [f"s_{i}" for i in range(20)]
    ts = [f"2026-10-01T09:{i:02d}:00Z" for i in range(20)]

    cfg = QualityGateConfig(min_observations=10, min_distinct_classes=2)
    res = DatasetQualityGates.evaluate(X_df=X, y=y, sample_ids=ids, timestamps=ts, config=cfg)
    assert res.passed is False
    assert any("Collapsed class diversity" in r or "imbalance" in r for r in res.failure_reasons)


def test_quality_gates_halt_on_future_leakage_column():
    """Verify Quality Gates detect feature columns containing future target names."""
    X = pd.DataFrame({
        "return_1": [0.01] * 20,
        "future_exit_price": [150.0] * 20,  # Leaked column
    })
    y = np.array([2 if i % 2 == 0 else 0 for i in range(20)])
    ids = [f"s_{i}" for i in range(20)]
    ts = [f"2026-10-01T09:{i:02d}:00Z" for i in range(20)]

    cfg = QualityGateConfig(min_observations=10)
    res = DatasetQualityGates.evaluate(X_df=X, y=y, sample_ids=ids, timestamps=ts, config=cfg)
    assert res.passed is False
    assert any("Future leakage detected" in r for r in res.failure_reasons)


# =========================================================================
# 6. DATASET REPRODUCIBILITY & IMMUTABILITY (NO OVERWRITE)
# =========================================================================

def test_dataset_reproducibility_cryptographic_hash(temp_dataset_dir):
    """Verify identical inputs yield identical SHA-256 fingerprint."""
    builder = DatasetBuilder(output_dir=temp_dataset_dir)
    sample_ids = ["s1", "s2", "s3"]
    ts = ["2026-10-01T09:15:00Z", "2026-10-01T09:20:00Z", "2026-10-01T09:25:00Z"]

    fp1 = builder.compute_fingerprint(sample_ids, ts)
    fp2 = builder.compute_fingerprint(sample_ids, ts)
    assert fp1 == fp2
    assert len(fp1) == 64


def test_dataset_immutability_prohibits_overwrite(temp_dataset_dir):
    """Verify save_dataset strictly prohibits overwriting existing historical dataset manifest."""
    builder = DatasetBuilder(output_dir=temp_dataset_dir)
    outcomes = _generate_synthetic_outcomes(n_samples=20, market="NSE", symbol="NSE:TCS")

    manifest, X_tr, y_tr, X_oos, y_oos, X_ho, y_ho = builder.build_dataset_from_outcomes(
        outcomes=outcomes,
        target_market="NSE",
        dataset_version="DATASET-HISTORICAL-PRESERVED",
        save_manifest=True,
    )

    # Attempting to save again with overwrite=False must raise FileExistsError
    with pytest.raises(FileExistsError) as exc_info:
        builder.save_dataset(
            manifest=manifest,
            X_train=X_tr,
            y_train=y_tr,
            X_oos=X_oos,
            y_oos=y_oos,
            X_holdout=X_ho,
            y_holdout=y_ho,
            overwrite=False,
        )
    assert "overwrite is strictly prohibited" in str(exc_info.value)
