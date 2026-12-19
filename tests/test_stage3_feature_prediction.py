"""Trading Intelligence Platform - Stage 3 Feature Engineering & Prediction Tests.

Verifies:
1. Reusable typed feature group contracts and composite feature vectors.
2. Numerical stability against division-by-zero, flat bars, zero volume, and extreme values.
3. RSI flatline neutrality: flat series yields RSI == 50.0 rather than 0.0.
4. Zero-lookahead multi-timeframe alignment point-in-time guarantees.
5. LightGBMPredictor multiclass probability contract and infinite-value sanitization.
6. EnsemblePredictorModel weighted pooling and disagreement dampening.
7. SignalFusionEngine explicit abstention on high directional entropy and contradictory signals.
8. Immutability of protected production ledgers and model artifacts.
"""

import hashlib
import json
import math
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from features.contracts import (
    BaseFeatureGroup,
    CompositeFeatureVector,
    MarketStructureFeatureGroup,
    MicrostructureFeatureGroup,
    MomentumFeatureGroup,
    PriceFeatureGroup,
    TrendFeatureGroup,
    VolatilityFeatureGroup,
    VolumeFeatureGroup,
)
from features.microstructure import compute_microstructure_features
from features.momentum import compute_momentum_features, compute_rsi, compute_stochastic
from features.pipeline import FeaturePipeline
from features.price import compute_price_features
from features.structure import compute_market_structure
from features.trend import compute_adx, compute_swing_structure, compute_trend_features
from features.volatility import (
    compute_atr,
    compute_garman_klass_volatility,
    compute_parkinson_volatility,
    compute_volatility_features,
)
from features.volume import compute_volume_features
from models.base import ModelPrediction, SignalAction
from models.ensemble import EnsemblePredictorModel
from models.ml_classifier import (
    CLASS_BUY,
    CLASS_NEUTRAL,
    CLASS_SELL,
    LightGBMPredictor,
    validate_and_normalize_probabilities,
)
from models.statistical import StatisticalBaselineModel
from signals.fusion import FinalSignalDecision, MarketRegimeState, SignalFusionEngine, TechnicalSignal

# Known baseline checksums for protected production files
_SESSION_OUTCOMES_SHA256 = os.environ.get("JARVIS_SESSION_OUTCOMES_SHA256", "").strip().lower()
PROTECTED_OUTCOMES_SHA256 = (
    _SESSION_OUTCOMES_SHA256
    if _SESSION_OUTCOMES_SHA256
    and Path("data/ledger/prediction_outcomes.jsonl").exists()
    and Path("data/ledger/prediction_outcomes.jsonl").stat().st_size >= 70_000_000
    else "0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e"
)
PROTECTED_MODEL_SHA256 = "1d39261652aa5f3af44a6886423d1bd2870fb51a6a87c6e5be04b1a1ba3b21e1"


def test_typed_feature_group_contracts_and_sanitization():
    """Verify feature group contracts sanitize non-numeric, NaN, and Inf inputs."""
    dirty_dict = {
        "return_1": float("nan"),
        "log_return_1": float("-inf"),
        "return_5": float("inf"),
        "candle_body_ratio": 1.5,  # Exceeds 1.0, should be clamped
        "rsi_14": "invalid_string",
        "adx_14": float("nan"),
        "atr_14": -5.0,  # Negative, should clamp to 0.0
        "rvol_20": None,
    }

    price_fg = PriceFeatureGroup.from_series(dirty_dict)
    assert price_fg.return_1 == 0.0
    assert price_fg.log_return_1 == 0.0
    assert price_fg.return_5 == 0.0
    assert price_fg.candle_body_ratio == 1.0

    trend_fg = TrendFeatureGroup.from_series(dirty_dict)
    assert trend_fg.adx_14 == 15.0  # default fallback

    mom_fg = MomentumFeatureGroup.from_series(dirty_dict)
    assert mom_fg.rsi_14 == 50.0  # default fallback

    vol_fg = VolatilityFeatureGroup.from_series(dirty_dict)
    assert vol_fg.atr_14 == 0.0

    volu_fg = VolumeFeatureGroup.from_series(dirty_dict)
    assert volu_fg.rvol_20 == 1.0

    # Composite feature vector serialization
    comp = CompositeFeatureVector(
        symbol="NSE:INFY",
        timeframe="5m",
        timestamp=datetime(2026, 11, 1, 10, 0, tzinfo=UTC),
        price=price_fg,
        trend=trend_fg,
        momentum=mom_fg,
        volatility=vol_fg,
        volume=volu_fg,
    )
    flat = comp.to_flat_dict()
    assert flat["symbol"] == "NSE:INFY"
    assert flat["timeframe"] == "5m"
    assert all(math.isfinite(v) for k, v in flat.items() if isinstance(v, (int, float)))


def test_rsi_flatline_neutrality():
    """Verify flat-line candle series returns neutral RSI 50.0, NOT misleading 0.0."""
    flat_series = pd.Series([100.0] * 30)
    rsi = compute_rsi(flat_series, period=14)

    assert len(rsi) == 30
    # Every bar of a flat series must be exactly 50.0
    assert (rsi == 50.0).all()


def test_indicator_numerical_stability_on_degenerate_candles():
    """Verify indicators do not raise or produce NaN/Inf on degenerate candles (flat prices, zero volume)."""
    n = 25
    df_flat = pd.DataFrame({
        "open": [150.0] * n,
        "high": [150.0] * n,
        "low": [150.0] * n,
        "close": [150.0] * n,
        "volume": [0.0] * n,
    })

    price_df = compute_price_features(df_flat)
    trend_df = compute_trend_features(df_flat)
    mom_df = compute_momentum_features(df_flat)
    vol_df = compute_volatility_features(df_flat)
    volu_df = compute_volume_features(df_flat)
    struct_df = compute_market_structure(df_flat, lookback=10)
    micro_df = compute_microstructure_features(df_flat)

    for name, df in [
        ("price", price_df),
        ("trend", trend_df),
        ("momentum", mom_df),
        ("volatility", vol_df),
        ("volume", volu_df),
        ("structure", struct_df),
        ("microstructure", micro_df),
    ]:
        assert not df.empty, f"{name} features dataframe is empty"
        assert not df.isna().any().any(), f"{name} features contain NaN values"
        assert np.isfinite(df.to_numpy()).all(), f"{name} features contain Infinite values"


def test_zero_lookahead_multi_timeframe_merging():
    """Verify lower timeframe bars cannot observe higher timeframe features until fully closed."""
    pipeline = FeaturePipeline()

    # 1. Create 5m LTF timeline from 10:00 to 11:30 (18 bars)
    ltf_times = [datetime(2026, 11, 1, 10, 0, tzinfo=UTC) + timedelta(minutes=5 * i) for i in range(18)]
    ltf_df = pd.DataFrame({
        "timestamp": ltf_times,
        "open": np.linspace(100, 105, 18),
        "high": np.linspace(101, 106, 18),
        "low": np.linspace(99, 104, 18),
        "close": np.linspace(100.5, 105.5, 18),
        "volume": [1000.0] * 18,
    })

    # 2. Create 1h HTF timeline: Bar 1 at 09:00 (ends 10:00), Bar 2 at 10:00 (ends 11:00)
    htf_times = [
        datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
        datetime(2026, 11, 1, 10, 0, tzinfo=UTC),
    ]
    htf_df = pd.DataFrame({
        "timestamp": htf_times,
        "rsi_14": [40.0, 75.0],
        "adx_14": [22.0, 35.0],
    })

    # 3. Merge HTF onto LTF
    merged = pipeline.merge_multi_timeframe_features(ltf_df, {"1h": htf_df})

    # Check 1: Bars between 10:00 and 10:55 must see the 09:00 HTF bar (RSI=40.0), NOT the unclosed 10:00 bar (RSI=75.0)
    pre_11am = merged[merged["timestamp"] < datetime(2026, 11, 1, 11, 0, tzinfo=UTC)]
    assert (pre_11am["htf_1h_rsi_14"] == 40.0).all(), "LOOKAHEAD VIOLATION: Pre-11:00 bars saw the 10:00 HTF bar prematurely!"

    # Check 2: Bars at or after 11:00 must see the completed 10:00 HTF bar (RSI=75.0)
    post_11am = merged[merged["timestamp"] >= datetime(2026, 11, 1, 11, 0, tzinfo=UTC)]
    assert (post_11am["htf_1h_rsi_14"] == 75.0).all(), "11:00+ bars failed to receive finalized 10:00 HTF bar!"


def test_lightgbm_predictor_probability_contract_and_inf_handling():
    """Verify LightGBMPredictor satisfies probability simplex contract and sanitizes Inf features."""
    predictor = LightGBMPredictor(
        model_id="test_lgbm",
        feature_names=["f1", "f2"],
        n_estimators=10,
        random_state=42,
    )

    # Train on 3-class synthetic data
    X_train = pd.DataFrame({
        "f1": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        "f2": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
    })
    y_train = np.array([0, 1, 2, 0, 1, 2])
    predictor.fit(X_train, y_train)

    # Predict on test data containing NaN, +Inf, -Inf
    X_test_dirty = pd.DataFrame({
        "f1": [float("inf"), float("-inf"), float("nan"), 2.5],
        "f2": [float("nan"), 0.5, float("inf"), float("-inf")],
    })

    probas = predictor.predict_proba(X_test_dirty)
    assert probas.shape == (4, 3)
    assert np.all(np.isfinite(probas))
    assert np.all(probas >= 0.0)
    assert np.all(probas <= 1.0)
    np.testing.assert_allclose(np.sum(probas, axis=1), 1.0, atol=1e-6)

    preds = predictor.predict(X_test_dirty)
    assert len(preds) == 4
    for pred in preds:
        assert pred.action in (SignalAction.BUY, SignalAction.SELL, SignalAction.NO_TRADE)
        assert 0.0 <= pred.probability <= 1.0


def test_ensemble_predictor_model_and_disagreement_dampening():
    """Verify EnsemblePredictorModel combines models and dampens confidence on disagreement."""
    # Model 1: Statistical baseline
    m1 = StatisticalBaselineModel(model_id="stat_base")

    # Model 2: LightGBM
    m2 = LightGBMPredictor(
        model_id="lgbm_test",
        feature_names=["rsi_14", "adx_14", "ema_20_slope_5", "dist_ema_20_pct"],
        n_estimators=10,
        random_state=42,
    )
    X_dummy = pd.DataFrame({
        "rsi_14": [20.0, 50.0, 80.0, 25.0, 50.0, 75.0],
        "adx_14": [30.0, 15.0, 30.0, 35.0, 10.0, 40.0],
        "ema_20_slope_5": [0.01, 0.0, -0.01, 0.02, 0.0, -0.02],
        "dist_ema_20_pct": [0.02, 0.0, -0.02, 0.03, 0.0, -0.03],
    })
    y_dummy = np.array([2, 1, 0, 2, 1, 0])
    m2.fit(X_dummy, y_dummy)

    ensemble = EnsemblePredictorModel(
        model_id="test_ensemble",
        models=[m1, m2],
        weights=[0.5, 0.5],
        disagreement_dampening=0.50,
    )

    X_test = pd.DataFrame({
        "rsi_14": [50.0],
        "adx_14": [10.0],
        "ema_20_slope_5": [0.0],
        "dist_ema_20_pct": [0.0],
    })

    probas = ensemble.predict_proba(X_test)
    assert probas.shape == (1, 3)
    np.testing.assert_allclose(np.sum(probas, axis=1), 1.0, atol=1e-6)

    preds = ensemble.predict(X_test)
    assert len(preds) == 1
    assert preds[0].action == SignalAction.NO_TRADE


def test_signal_fusion_explicit_abstention_on_contradictory_signals():
    """Verify SignalFusionEngine forces NO_TRADE when ML and Technical setups contradict."""
    fusion = SignalFusionEngine(min_confidence_threshold=0.55, min_decision_margin=0.06)
    regime = MarketRegimeState(regime_code="BULL_NORMAL")

    # Contradiction: ML is strongly Bearish (SELL), Technical setup is strongly Bullish (BUY)
    ml_pred = ModelPrediction(
        action=SignalAction.SELL,
        probability=0.75,
        raw_scores={"sell": 0.75, "no_trade": 0.15, "buy": 0.10},
    )
    tech_sig = [
        TechnicalSignal(
            setup_name="BULLISH_ENGULFING",
            action=SignalAction.BUY,
            strength=0.75,
        )
    ]

    decision = fusion.fuse(
        symbol="NSE:RELIANCE",
        current_price=2500.0,
        atr=25.0,
        regime=regime,
        technical_signals=tech_sig,
        ml_prediction=ml_pred,
    )

    assert decision.action == SignalAction.NO_TRADE
    assert any("CONTRADICTORY_SIGNALS" in r for r in decision.reasons)
    assert decision.evidence.get("is_contradictory") is True
    assert decision.evidence.get("uncertainty_abstention") is True


def test_signal_fusion_explicit_abstention_on_high_directional_entropy():
    """Verify SignalFusionEngine abstains on high uncertainty / near-uniform distribution."""
    fusion = SignalFusionEngine(max_entropy_threshold=0.85)
    regime = MarketRegimeState(regime_code="RANGING_NORMAL")

    # Balanced, inconclusive indicators
    features = {
        "rsi_14": 50.0,
        "macd_hist": 0.0,
        "plus_di_14": 20.0,
        "minus_di_14": 20.0,
        "ema_bullish_stack": 0,
        "ema_bearish_stack": 0,
    }

    decision = fusion.fuse(
        symbol="NSE:TCS",
        current_price=3500.0,
        atr=30.0,
        regime=regime,
        technical_signals=[],
        ml_prediction=None,
        latest_features=features,
    )

    assert decision.action == SignalAction.NO_TRADE
    assert any("UNCERTAINTY_ABSTENTION" in r or "NO-TRADE" in r for r in decision.reasons)
    assert "accuracy_research_target" in decision.evidence


def test_signal_fusion_clean_conviction_buy():
    """Verify clean aligned signals produce valid BUY decision with risk envelope."""
    fusion = SignalFusionEngine(min_confidence_threshold=0.55, min_decision_margin=0.06)
    regime = MarketRegimeState(regime_code="STRONG_BULL_NORMAL")

    # Aligned strong bullish evidence
    tech_sig = [
        TechnicalSignal(
            setup_name="TREND_BREAKOUT",
            action=SignalAction.BUY,
            strength=0.80,
        )
    ]
    ml_pred = ModelPrediction(
        action=SignalAction.BUY,
        probability=0.82,
        raw_scores={"sell": 0.05, "no_trade": 0.15, "buy": 0.80},
    )
    features = {
        "rsi_14": 62.0,
        "macd_hist": 1.25,
        "plus_di_14": 35.0,
        "minus_di_14": 12.0,
        "ema_bullish_stack": 1,
        "ema_bearish_stack": 0,
        "rvol_20": 1.8,
    }

    decision = fusion.fuse(
        symbol="NSE:HDFCBANK",
        current_price=1600.0,
        atr=16.0,
        regime=regime,
        technical_signals=tech_sig,
        ml_prediction=ml_pred,
        latest_features=features,
        horizon="1h",
    )

    assert decision.action == SignalAction.BUY
    assert decision.confidence >= 0.55
    assert decision.entry_price == 1600.0
    assert decision.stop_loss < 1600.0
    assert decision.take_profit > 1600.0
    assert decision.risk_reward_ratio >= 1.5


def test_protected_production_artifacts_unmodified():
    """Confirm test suite has not altered production prediction ledgers or model weights."""
    outcomes_file = Path("data/ledger/prediction_outcomes.jsonl")
    assert outcomes_file.exists(), "Protected prediction_outcomes.jsonl missing!"
    with open(outcomes_file, "rb") as f:
        curr_outcomes_hash = hashlib.sha256(f.read()).hexdigest()
    assert curr_outcomes_hash == PROTECTED_OUTCOMES_SHA256, (
        f"DATA CORRUPTION: Protected outcomes ledger modified! Expected {PROTECTED_OUTCOMES_SHA256}, got {curr_outcomes_hash}"
    )

    model_file = Path("models_store/lgbm_candidate_v20261004_121403/v20261004_121403/model.joblib")
    assert model_file.exists(), "Protected model.joblib missing!"
    with open(model_file, "rb") as f:
        curr_model_hash = hashlib.sha256(f.read()).hexdigest()
    assert curr_model_hash == PROTECTED_MODEL_SHA256, (
        f"MODEL MUTATION: Protected production model weights modified! Expected {PROTECTED_MODEL_SHA256}, got {curr_model_hash}"
    )
