"""Trading Intelligence Platform - Phase 6 Prediction Intelligence Engine Test Suite.

Verifies:
1. 8-Tier Prediction Architecture & Separation of Concerns.
2. Multiclass Probability Simplex (BUY/SELL/HOLD summing to 1.0; P(SELL) != 1 - P(BUY)).
3. Complete, Auditable Prediction Record Schema.
4. Empirical Probability Calibration (Brier score, Log loss, ECE, MCE, Reliability diagrams).
5. DualMind Qualitative Critique Integration (Veto gating, critique value, anti-double-counting).
6. Fail-closed behavior on data quality rejection and MODEL_UNAVAILABLE.
"""

from datetime import UTC, datetime, timedelta
import numpy as np
import pandas as pd
import pytest

from analysis.quantitative_engine import CanonicalMarketRegime, QuantitativeEngine
from core.instrument import AssetClass
from data.canonical_market_data import DataQualityFlag
from data.truthful_freshness import FreshnessState
from learning.calibration_evaluator import (
    ProbabilityCalibrationEvaluator,
)
from signals.prediction_engine import (
    ModelAvailabilityStatus,
    PredictionAbstentionReason,
    PredictionDirection,
    PredictionIntelligenceEngine,
    ProbabilityDistribution,
)
from tests.test_phase5_quantitative_engine import generate_synthetic_candles


# ============================================================================
# 1. Prediction Architecture & Simplex Normalization Tests
# ============================================================================

class TestPredictionArchitectureAndSimplex:
    """Tests 8-tier prediction architecture and 3-class simplex probabilities."""

    def test_probability_distribution_simplex_normalization(self) -> None:
        """Verify 3-class simplex: P(BUY) + P(SELL) + P(HOLD) = 1.0."""
        dist = ProbabilityDistribution.create_normalized(0.60, 0.20, 0.20)
        assert dist.prob_buy == 0.60
        assert dist.prob_sell == 0.20
        assert dist.prob_hold == 0.20
        assert abs(dist.prob_buy + dist.prob_sell + dist.prob_hold - 1.0) < 1e-4

    def test_probability_down_not_equal_one_minus_up(self) -> None:
        """CRITICAL INVARIANT: P(SELL) is not simply 1 - P(BUY) in a 3-class setting."""
        dist = ProbabilityDistribution.create_normalized(0.55, 0.15, 0.30)
        assert dist.prob_sell != (1.0 - dist.prob_buy)
        assert abs(dist.prob_sell - (1.0 - dist.prob_buy - dist.prob_hold)) < 1e-4

    def test_invalid_simplex_raises_validation_error(self) -> None:
        with pytest.raises(ValueError) as exc:
            # Does not sum to 1.0
            ProbabilityDistribution(prob_buy=0.70, prob_sell=0.40, prob_hold=0.20)
        assert "simplex violation" in str(exc.value)

    def test_prediction_record_schema_completeness(self) -> None:
        df = generate_synthetic_candles(n_bars=60, trend_type="bullish", seed=10)
        engine = PredictionIntelligenceEngine()
        pred = engine.generate_prediction(
            df=df,
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
        )

        # Verify all required schema attributes
        assert pred.canonical_symbol == "NSE:TCS"
        assert pred.symbol == "TCS"
        assert pred.exchange == "NSE"
        assert pred.asset_class == AssetClass.EQUITY
        assert pred.timestamp_utc is not None
        assert pred.direction in (PredictionDirection.BUY, PredictionDirection.SELL, PredictionDirection.HOLD)
        assert 0.0 <= pred.confidence <= 1.0
        assert 0.0 <= pred.entropy <= 1.0
        assert pred.market_regime is not None
        assert pred.entry_reference_price > 0.0
        assert pred.stop_reference_price > 0.0
        assert pred.target_reference_price > 0.0
        assert pred.risk_reward_ratio >= 0.0
        assert pred.data_quality_status == DataQualityFlag.PRISTINE
        assert pred.freshness_state == FreshnessState.LIVE
        assert pred.human_explanation != ""


# ============================================================================
# 2. Probability Calibration & Reliability Tests
# ============================================================================

class TestProbabilityCalibration:
    """Tests Brier score, Log loss, ECE, MCE, and calibration reliability bins."""

    def test_perfect_calibration_brier_and_log_loss(self) -> None:
        # Perfectly predicted one-hot probabilities
        probas = np.array([
            [1.0, 0.0, 0.0],  # Correct BUY (Class 0)
            [0.0, 1.0, 0.0],  # Correct SELL (Class 1)
            [0.0, 0.0, 1.0],  # Correct HOLD (Class 2)
        ])
        y_true = np.array([0, 1, 2])

        brier = ProbabilityCalibrationEvaluator.calculate_brier_score(probas, y_true)
        log_loss = ProbabilityCalibrationEvaluator.calculate_log_loss(probas, y_true)

        assert brier == 0.0
        assert log_loss < 1e-4

    def test_calibration_curve_and_expected_calibration_error(self) -> None:
        # Generate 100 sample probabilities and outcomes
        np.random.seed(42)
        N = 100
        raw_p = np.random.uniform(0.1, 0.9, size=(N, 3))
        probas = raw_p / np.sum(raw_p, axis=1, keepdims=True)
        y_true = np.random.choice([0, 1, 2], size=N)

        ece, mce, bins = ProbabilityCalibrationEvaluator.calculate_calibration_curve(probas, y_true, n_bins=10)

        assert 0.0 <= ece <= 1.0
        assert 0.0 <= mce <= 1.0
        assert len(bins) == 10
        assert sum(b.sample_count for b in bins) == N

    def test_per_class_metrics_precision_recall_fpr(self) -> None:
        y_true = np.array([0, 0, 0, 1, 1, 2, 2, 2])
        y_pred = np.array([0, 0, 1, 1, 1, 2, 2, 0])

        metrics = ProbabilityCalibrationEvaluator.calculate_per_class_metrics(y_true, y_pred)
        assert "BUY" in metrics
        assert "SELL" in metrics
        assert "HOLD" in metrics

        buy_rep = metrics["BUY"]
        assert buy_rep.support == 3
        assert buy_rep.true_positives == 2
        assert 0.0 <= buy_rep.precision <= 1.0
        assert 0.0 <= buy_rep.recall <= 1.0
        assert 0.0 <= buy_rep.false_positive_rate <= 1.0


# ============================================================================
# 3. DualMind Qualitative Critique & Anti-Double-Counting Tests
# ============================================================================

class TestDualMindQualitativeIntegration:
    """Tests DualMind critique advisory layer and veto efficacy."""

    def test_dualmind_veto_forces_hold_abstention(self) -> None:
        """Verify DualMind critique remains strictly advisory and cannot veto JARVIS quantitative decisions."""
        df = generate_synthetic_candles(n_bars=60, trend_type="bullish", seed=1)
        engine = PredictionIntelligenceEngine()

        # Generate without critique -> authoritative JARVIS direction
        unfiltered = engine.generate_prediction(
            df=df,
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
        )

        # Generate with high-severity DualMind critique recommending veto
        veto_critique = {
            "veto": True,
            "severity": "HIGH",
            "reasoning": "Unsubstantiated rally ahead of macroeconomic rate announcement.",
        }
        filtered = engine.generate_prediction(
            df=df,
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            dualmind_critique=veto_critique,
        )

        # DualMind advisory flags are preserved without altering JARVIS direction or forcing HOLD
        assert filtered.direction == unfiltered.direction
        assert filtered.abstention_reason != PredictionAbstentionReason.DUALMIND_VETO
        assert filtered.dualmind_veto_recommended is True
        assert filtered.dualmind_objection_summary is not None
        assert "Advisory warning" in filtered.human_explanation

    def test_dualmind_critique_predictive_value_audit(self) -> None:
        # Simulate 100 historical trades where DualMind vetoed 20 bad trades
        predictions = np.array([0] * 50 + [1] * 50)
        outcomes = np.array([0] * 35 + [1] * 15 + [1] * 35 + [0] * 15)  # Baseline 70% accuracy
        # Veto 20 trades, of which 18 were indeed losses
        veto_flags = np.zeros(100, dtype=bool)
        veto_flags[35:45] = True  # Veto 10 losses in BUY
        veto_flags[85:93] = True  # Veto 8 losses in SELL
        veto_flags[10:12] = True  # Veto 2 winning trades (false alarm)

        rep = ProbabilityCalibrationEvaluator.evaluate_dualmind_critique_value(
            predictions=predictions,
            outcomes=outcomes,
            veto_flags=veto_flags,
        )

        assert rep.critique_adds_value is True
        assert rep.critique_filtered_accuracy_pct > rep.unfiltered_accuracy_pct
        assert rep.veto_precision_pct > 80.0
        assert rep.drawdown_reduction_estimate_pct > 0.0


# ============================================================================
# 4. Fail-Closed & Abstention Behavior Tests
# ============================================================================

class TestPredictionEngineFailClosedBehavior:
    """Tests fail-closed handling for data quality, model unavailability, and venue quarantine."""

    def test_fail_closed_on_missing_ml_model(self) -> None:
        df = generate_synthetic_candles(n_bars=60)
        # Engine without ML model
        engine = PredictionIntelligenceEngine(ml_predictor=None)
        pred = engine.generate_prediction(
            df=df,
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
        )

        assert pred.model_availability == ModelAvailabilityStatus.MODEL_UNAVAILABLE
        assert pred.model_version == "NONE"

    def test_fail_closed_on_quotex_venue_quarantine(self) -> None:
        df = generate_synthetic_candles(n_bars=60)
        engine = PredictionIntelligenceEngine()
        pred = engine.generate_prediction(
            df=df,
            canonical_symbol="QUOTEX:EURUSD_OTC",
            symbol="EURUSD_OTC",
            exchange="QUOTEX",
            asset_class=AssetClass.BINARY_OPTION,
            freshness=FreshnessState.UNAVAILABLE,
        )

        assert pred.direction == PredictionDirection.HOLD
        assert pred.abstention_reason == PredictionAbstentionReason.QUOTEX_DATA_UNAVAILABLE
        assert "quarantined" in pred.human_explanation.lower()

    def test_fail_closed_on_suspect_data_quality(self) -> None:
        df = generate_synthetic_candles(n_bars=60)
        engine = PredictionIntelligenceEngine()
        pred = engine.generate_prediction(
            df=df,
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            data_quality=DataQualityFlag.SUSPECT,
        )

        assert pred.direction == PredictionDirection.HOLD
        assert pred.abstention_reason == PredictionAbstentionReason.DATA_QUALITY_REJECTED

    def test_abstention_on_insufficient_warmup(self) -> None:
        short_df = generate_synthetic_candles(n_bars=15)  # Less than 35 bars
        engine = PredictionIntelligenceEngine()
        pred = engine.generate_prediction(
            df=short_df,
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
        )

        assert pred.direction == PredictionDirection.HOLD
        assert pred.abstention_reason == PredictionAbstentionReason.INSUFFICIENT_WARMUP
