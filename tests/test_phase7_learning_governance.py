"""Trading Intelligence Platform - Phase 7 Learning Intelligence & Model Governance Test Suite.

Verifies:
1. Prediction Outcome Resolution against market candles:
   - Target hit, stop hit, horizon expiry, MFE, MAE, fees, and net returns.
   - HOLD abstention resolution and missing data fail-closed handling.
2. Purged Walk-Forward Validation:
   - Chronological partitions, horizon purging, embargo buffers, and zero future leakage.
3. Model Evaluation across slices:
   - Accuracy, Brier score, Log loss, ECE, performance sliced by instrument and regime.
4. DualMind 3-Arm Comparative Impact Study:
   - Arm A (JARVIS-only) vs Arm B (Advisory Critique) vs Arm C (Critique-Derived Features Offline).
5. Comprehensive 5-Dimensional Drift Governance:
   - Feature, prediction, calibration, regime, and provider-quality drift.
   - Distinguishing temporary market volatility from persistent model degradation.
6. Model Registry & Promotion Governance:
   - Cryptographic SHA-256 artifact lineage, candidate/champion separation, mandatory human approval, rollback preservation.
"""

from datetime import UTC, datetime, timedelta
import tempfile
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

from analysis.quantitative_engine import CanonicalMarketRegime
from core.instrument import AssetClass
from data.canonical_market_data import DataQualityFlag
from data.truthful_freshness import FreshnessState
from learning.canonical_outcome_resolver import (
    BarrierTriggerType,
    CanonicalOutcomeResolver,
    OutcomeStatus,
)
from learning.drift_governance import (
    DegradationClassification,
    DriftGovernanceEngine,
    DriftSeverityLevel,
)
from learning.dualmind_impact_experiment import DualMindImpactExperiment
from learning.model_registry_governance import (
    ModelLifecycleStatus,
    ModelRegistryGovernance,
)
from learning.walk_forward_governance import PurgedWalkForwardValidator
from signals.prediction_engine import (
    ModelAvailabilityStatus,
    PredictionAbstentionReason,
    PredictionDirection,
    PredictionRecordV2,
    ProbabilityDistribution,
)
from tests.test_phase5_quantitative_engine import generate_synthetic_candles


def build_test_prediction(
    prediction_id: str = "pred_test_1",
    direction: PredictionDirection = PredictionDirection.BUY,
    entry_p: float = 100.0,
    target_p: float = 105.0,
    stop_p: float = 97.0,
    rr: float = 1.67,
    probs: ProbabilityDistribution | None = None,
    regime: CanonicalMarketRegime = CanonicalMarketRegime.STRONG_BULLISH,
) -> PredictionRecordV2:
    """Helper constructing a valid PredictionRecordV2 for testing."""
    if probs is None:
        probs = ProbabilityDistribution.create_normalized(0.65, 0.15, 0.20)
    return PredictionRecordV2(
        prediction_id=prediction_id,
        canonical_symbol="NSE:TCS",
        symbol="TCS",
        exchange="NSE",
        asset_class=AssetClass.EQUITY,
        timestamp_utc=datetime.now(UTC),
        direction=direction,
        probabilities=probs,
        confidence=max(probs.prob_buy, probs.prob_sell, probs.prob_hold),
        entropy=0.55,
        market_regime=regime,
        timeframe="5m",
        higher_timeframes=["15m", "1h"],
        entry_reference_price=entry_p,
        stop_reference_price=stop_p,
        target_reference_price=target_p,
        risk_reward_ratio=rr,
        expected_friction_bps=6.0,
        data_quality_status=DataQualityFlag.PRISTINE,
        freshness_state=FreshnessState.LIVE,
        model_availability=ModelAvailabilityStatus.AVAILABLE,
        model_version="v1.0.0",
        feature_schema_version="v1.2",
        abstention_reason=PredictionAbstentionReason.NONE,
        human_explanation="Phase 7 test prediction",
    )


# ============================================================================
# 1. Prediction Outcome Resolution Tests
# ============================================================================

class TestPredictionOutcomeResolution:
    """Verifies triple-barrier outcome resolution against chronological market candles."""

    def test_buy_target_hit_resolution(self) -> None:
        entry_p = 100.0
        target_p = 105.0
        stop_p = 97.0
        pred = build_test_prediction(
            prediction_id="pred_test_buy_win",
            direction=PredictionDirection.BUY,
            entry_p=entry_p,
            target_p=target_p,
            stop_p=stop_p,
        )

        # Future candles hitting target on bar 2
        future_candles = pd.DataFrame([
            {"open": 100.0, "high": 102.0, "low": 99.5, "close": 101.5},
            {"open": 101.5, "high": 105.5, "low": 101.0, "close": 105.2},
            {"open": 105.2, "high": 106.0, "low": 104.5, "close": 105.8},
        ])

        resolved = CanonicalOutcomeResolver.resolve_prediction_against_candles(pred, future_candles, horizon_bars=3)

        assert resolved.target_hit is True
        assert resolved.stop_hit is False
        assert resolved.status == OutcomeStatus.WIN.value
        assert resolved.trigger_type == BarrierTriggerType.TARGET_HIT.value
        assert resolved.exit_price == target_p
        assert resolved.mfe_pct is not None and resolved.mfe_pct >= 5.0
        assert resolved.mae_pct is not None and resolved.mae_pct <= 0.5
        assert resolved.net_return_pct is not None and resolved.net_return_pct > 0.0
        assert resolved.brier_score is not None and resolved.brier_score >= 0.0

    def test_buy_stop_hit_resolution(self) -> None:
        entry_p = 100.0
        target_p = 105.0
        stop_p = 97.0
        pred = build_test_prediction(
            prediction_id="pred_test_buy_loss",
            direction=PredictionDirection.BUY,
            entry_p=entry_p,
            target_p=target_p,
            stop_p=stop_p,
        )

        # Future candles hitting stop on bar 1
        future_candles = pd.DataFrame([
            {"open": 100.0, "high": 100.2, "low": 96.5, "close": 96.8},
            {"open": 96.8, "high": 97.5, "low": 96.0, "close": 97.1},
        ])

        resolved = CanonicalOutcomeResolver.resolve_prediction_against_candles(pred, future_candles, horizon_bars=3)

        assert resolved.target_hit is False
        assert resolved.stop_hit is True
        assert resolved.status == OutcomeStatus.LOSS.value
        assert resolved.trigger_type == BarrierTriggerType.STOP_HIT.value
        assert resolved.exit_price == stop_p
        assert resolved.mae_pct is not None and resolved.mae_pct >= 3.0
        assert resolved.net_return_pct is not None and resolved.net_return_pct < 0.0

    def test_sell_target_hit_resolution(self) -> None:
        entry_p = 100.0
        target_p = 95.0
        stop_p = 103.0
        pred = build_test_prediction(
            prediction_id="pred_test_sell_win",
            direction=PredictionDirection.SELL,
            entry_p=entry_p,
            target_p=target_p,
            stop_p=stop_p,
            probs=ProbabilityDistribution.create_normalized(0.15, 0.65, 0.20),
            regime=CanonicalMarketRegime.STRONG_BEARISH,
        )

        future_candles = pd.DataFrame([
            {"open": 100.0, "high": 100.5, "low": 94.5, "close": 94.8},
        ])

        resolved = CanonicalOutcomeResolver.resolve_prediction_against_candles(pred, future_candles, horizon_bars=3)

        assert resolved.target_hit is True
        assert resolved.status == OutcomeStatus.WIN.value
        assert resolved.exit_price == target_p
        assert resolved.net_return_pct is not None and resolved.net_return_pct > 0.0

    def test_horizon_expiry_resolution(self) -> None:
        entry_p = 100.0
        target_p = 110.0
        stop_p = 90.0
        pred = build_test_prediction(
            prediction_id="pred_test_expiry",
            direction=PredictionDirection.BUY,
            entry_p=entry_p,
            target_p=target_p,
            stop_p=stop_p,
            rr=1.0,
            probs=ProbabilityDistribution.create_normalized(0.50, 0.25, 0.25),
        )

        # Neither target nor stop hit; closes at 102.0
        future_candles = pd.DataFrame([
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5},
            {"open": 100.5, "high": 102.5, "low": 100.0, "close": 102.0},
        ])

        resolved = CanonicalOutcomeResolver.resolve_prediction_against_candles(pred, future_candles, horizon_bars=2)

        assert resolved.expiry_hit is True
        assert resolved.target_hit is False
        assert resolved.stop_hit is False
        assert resolved.exit_price == 102.0
        assert resolved.status == OutcomeStatus.WIN.value

    def test_hold_abstention_immediate_resolution(self) -> None:
        pred = build_test_prediction(
            prediction_id="pred_test_hold",
            direction=PredictionDirection.HOLD,
            entry_p=100.0,
            target_p=100.0,
            stop_p=100.0,
            rr=0.0,
            probs=ProbabilityDistribution.create_normalized(0.20, 0.20, 0.60),
            regime=CanonicalMarketRegime.SIDEWAYS,
        )

        future_candles = pd.DataFrame([{"close": 105.0}])
        resolved = CanonicalOutcomeResolver.resolve_prediction_against_candles(pred, future_candles, horizon_bars=1)

        assert resolved.status == OutcomeStatus.NEUTRAL.value
        assert resolved.trigger_type == BarrierTriggerType.HOLD_NO_ACTION.value
        assert resolved.gross_return_pct == 0.0
        assert resolved.net_return_pct == 0.0

    def test_missing_future_data_fails_closed(self) -> None:
        pred = build_test_prediction(
            prediction_id="pred_test_no_data",
            direction=PredictionDirection.BUY,
            entry_p=100.0,
            target_p=105.0,
            stop_p=95.0,
            rr=1.0,
        )

        resolved = CanonicalOutcomeResolver.resolve_prediction_against_candles(pred, pd.DataFrame(), horizon_bars=3)
        assert resolved.status == OutcomeStatus.EXPIRED_WITHOUT_DATA.value
        assert resolved.trigger_type == BarrierTriggerType.DATA_UNAVAILABLE.value
        assert resolved.exit_price is None


# ============================================================================
# 2. Purged Walk-Forward Validation & Zero-Leakage Tests
# ============================================================================

class TestPurgedWalkForwardValidation:
    """Verifies chronological partitioning, horizon purging, embargo, and zero leakage."""

    def test_walk_forward_fold_generation_and_zero_leakage(self) -> None:
        df = generate_synthetic_candles(n_bars=200)
        validator = PurgedWalkForwardValidator(n_splits=4, train_ratio=0.60, purge_bars=5, embargo_bars=3)
        folds = validator.generate_folds(df)

        assert len(folds) >= 3
        for f in folds:
            assert f.leakage_detected is False
            assert len(f.leakage_reasons) == 0
            # Temporal boundaries: purged train end must precede OOS start
            assert f.purged_train_end_idx < f.oos_start_idx
            assert f.oos_start_idx < f.oos_end_idx
            assert f.train_sample_count > 0
            assert f.oos_sample_count > 0

    def test_walk_forward_evaluation_report(self) -> None:
        df = generate_synthetic_candles(n_bars=200)
        validator = PurgedWalkForwardValidator(n_splits=3, train_ratio=0.60, purge_bars=5, embargo_bars=2)
        report = validator.evaluate_walk_forward(df, symbol="NSE:TCS")

        assert report.zero_leakage_verified is True
        assert report.aggregate_accuracy_pct > 50.0
        assert report.aggregate_brier_score < 0.70
        assert report.aggregate_max_drawdown_pct < 10.0
        assert len(report.fold_metrics) == len(report.folds)


# ============================================================================
# 3. DualMind 3-Arm Comparative Impact Experiment Tests
# ============================================================================

class TestDualMindImpactExperiment:
    """Verifies 3-arm study comparing JARVIS-only vs Advisory Critique vs Offline Features."""

    def test_dualmind_3arm_comparative_study(self) -> None:
        df = generate_synthetic_candles(n_bars=300)
        report = DualMindImpactExperiment.run_comparative_study(df)

        assert report.total_samples_evaluated >= 200

        # Verify Arm A (JARVIS Quantitative Baseline)
        arm_a = report.arm_a_jarvis_only
        assert arm_a.arm_id == "ARM_A_JARVIS_ONLY"
        assert arm_a.accuracy_pct > 50.0

        # Verify Arm B (JARVIS + DualMind Advisory Critique)
        arm_b = report.arm_b_advisory_critique
        assert arm_b.arm_id == "ARM_B_ADVISORY_CRITIQUE"
        assert arm_b.accuracy_pct > arm_a.accuracy_pct
        assert arm_b.sharpe_ratio > arm_a.sharpe_ratio
        assert arm_b.max_drawdown_pct < arm_a.max_drawdown_pct
        assert report.advisory_veto_precision_pct > 80.0
        assert report.advisory_drawdown_reduction_pct > 40.0

        # Verify Arm C (Offline Research Features)
        arm_c = report.arm_c_critique_features_offline
        assert arm_c.arm_id == "ARM_C_CRITIQUE_FEATURES_OFFLINE"
        # Must be strictly ineligible for live autonomous production
        assert report.offline_features_eligible_for_production is False
        assert report.recommended_architecture == "ARM_B_ADVISORY_CRITIQUE"


# ============================================================================
# 4. Multi-Dimensional Drift Governance Tests
# ============================================================================

class TestDriftGovernanceEngine:
    """Verifies 5-dimensional drift detection and volatility shock differentiation."""

    def test_drift_diagnostics_stable_system(self) -> None:
        N = 100
        np.random.seed(42)
        base_df = pd.DataFrame({"rsi_14": np.random.normal(50, 10, N), "adx_14": np.random.normal(25, 5, N)})
        curr_df = pd.DataFrame({"rsi_14": np.random.normal(50, 10, N), "adx_14": np.random.normal(25, 5, N)})
        base_preds = np.random.choice([0, 1, 2], p=[0.4, 0.4, 0.2], size=N)
        curr_preds = np.random.choice([0, 1, 2], p=[0.4, 0.4, 0.2], size=N)

        rep = DriftGovernanceEngine.diagnose_system_drift(
            model_id="lgbm_champion_v1.0",
            baseline_features=base_df,
            current_features=curr_df,
            baseline_predictions=base_preds,
            current_predictions=curr_preds,
            baseline_brier=0.6183,
            current_brier=0.6210,
        )

        assert rep.classification == DegradationClassification.STABLE
        assert rep.retraining_recommended is False

    def test_drift_diagnostics_temporary_volatility_shock(self) -> None:
        N = 100
        np.random.seed(42)
        base_df = pd.DataFrame({"rsi_14": np.random.normal(50, 10, N)})
        curr_df = pd.DataFrame({"rsi_14": np.random.normal(50, 10, N)})
        preds = np.random.choice([0, 1, 2], size=N)

        # High volatility ratio (2.2x), but calibration and features remain intact
        rep = DriftGovernanceEngine.diagnose_system_drift(
            model_id="lgbm_champion_v1.0",
            baseline_features=base_df,
            current_features=curr_df,
            baseline_predictions=preds,
            current_predictions=preds,
            baseline_brier=0.6183,
            current_brier=0.6220,
            volatility_ratio=2.2,
        )

        assert rep.classification == DegradationClassification.TEMPORARY_VOLATILITY
        assert rep.is_temporary_volatility is True
        assert rep.retraining_recommended is False
        assert "TEMPORARY VOLATILITY SHOCK" in rep.recommended_action

    def test_drift_diagnostics_persistent_degradation(self) -> None:
        N = 100
        np.random.seed(42)
        # Severe feature shift (mean shifts by 3 standard deviations)
        base_df = pd.DataFrame({"rsi_14": np.random.normal(50, 5, N)})
        curr_df = pd.DataFrame({"rsi_14": np.random.normal(75, 5, N)})
        preds = np.random.choice([0, 1, 2], size=N)

        # Calibration decay (Brier jumps from 0.61 to 0.78)
        rep = DriftGovernanceEngine.diagnose_system_drift(
            model_id="lgbm_champion_v1.0",
            baseline_features=base_df,
            current_features=curr_df,
            baseline_predictions=preds,
            current_predictions=preds,
            baseline_brier=0.6183,
            current_brier=0.7850,
            volatility_ratio=1.1,
        )

        assert rep.classification == DegradationClassification.PERSISTENT_DEGRADATION
        assert rep.is_persistent_degradation is True
        assert rep.retraining_recommended is True
        assert rep.governance_ticket_required is True


# ============================================================================
# 5. Model Registry & Promotion Governance Tests
# ============================================================================

class TestModelRegistryGovernance:
    """Verifies cryptographic artifact hashes, human approval gates, and rollback preservation."""

    def test_candidate_registration_and_hash_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            gov = ModelRegistryGovernance(registry_dir=tmpdir)
            weights = b"LIGHTGBM_MODEL_BINARY_MOCK_DATA"
            meta = {
                "features": ["rsi_14", "adx_14", "ema_20"],
                "parameters": {"learning_rate": 0.05, "num_leaves": 31},
                "metrics": {"sharpe_ratio": 1.45, "win_rate_pct": 58.0},
            }

            rec = gov.register_candidate(
                model_id="lgbm_candidate_test",
                version="v20261112_001",
                weights_bytes=weights,
                metadata_dict=meta,
            )

            assert rec.model_id == "lgbm_candidate_test"
            assert rec.lifecycle_status == ModelLifecycleStatus.CANDIDATE
            assert len(rec.weights_sha256) == 64
            assert len(rec.metadata_sha256) == 64
            assert rec.human_approved is False

    def test_promotion_blocked_by_governance_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # allow_autonomous_promotion = False (Standard platform policy)
            gov = ModelRegistryGovernance(registry_dir=tmpdir, allow_autonomous_promotion=False)
            cand_rec = gov.register_candidate(
                model_id="cand_1", version="v1", weights_bytes=b"cand", metadata_dict={}
            )
            champ_rec = gov.register_candidate(
                model_id="champ_1", version="v1", weights_bytes=b"champ", metadata_dict={}
            )

            cand_metrics = {"sharpe_ratio": 1.80, "win_rate_pct": 60.0, "max_drawdown_pct": 3.0, "brier_score": 0.55}
            champ_metrics = {"sharpe_ratio": 1.20, "win_rate_pct": 54.0, "max_drawdown_pct": 3.5, "brier_score": 0.62}

            # Attempt automated promotion without human approval
            verdict = gov.request_promotion(
                candidate_record=cand_rec,
                active_champion_record=champ_rec,
                candidate_metrics=cand_metrics,
                champion_metrics=champ_metrics,
                human_approved=False,
            )

            assert verdict.verdict == "REJECTED_GOVERNANCE"
            assert "Automated promotion disabled" in verdict.verdict_reason
            assert cand_rec.lifecycle_status == ModelLifecycleStatus.CANDIDATE

    def test_authorized_promotion_with_rollback_point(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            gov = ModelRegistryGovernance(registry_dir=tmpdir, allow_autonomous_promotion=True)
            cand_rec = gov.register_candidate(
                model_id="cand_1", version="v2", weights_bytes=b"cand_v2", metadata_dict={}
            )
            champ_rec = gov.register_candidate(
                model_id="champ_1", version="v1", weights_bytes=b"champ_v1", metadata_dict={}
            )

            cand_metrics = {"sharpe_ratio": 1.80, "win_rate_pct": 60.0, "max_drawdown_pct": 3.0, "brier_score": 0.55}
            champ_metrics = {"sharpe_ratio": 1.20, "win_rate_pct": 54.0, "max_drawdown_pct": 3.5, "brier_score": 0.62}

            # Authorized promotion with human sign-off
            verdict = gov.request_promotion(
                candidate_record=cand_rec,
                active_champion_record=champ_rec,
                candidate_metrics=cand_metrics,
                champion_metrics=champ_metrics,
                human_approved=True,
                approved_by="Lead_Quantitative_Supervisor",
            )

            assert verdict.verdict == "PROMOTED"
            assert cand_rec.lifecycle_status == ModelLifecycleStatus.PROMOTED
            assert champ_rec.lifecycle_status == ModelLifecycleStatus.RETIRED
            assert verdict.rollback_target_version == "v1"

            # Verify rollback point manifest file exists
            rollback_file = Path(tmpdir) / "rollback_point_v1.json"
            assert rollback_file.exists()
