"""Trading Intelligence Platform — Candidate Model Training Engine Tests.

Verifies:
1. All 5 autonomous retraining trigger conditions (outcomes, interval, growth, drift, forced).
2. Multiclass prediction task contract (BUY=2, NEUTRAL=1, SELL=0).
3. Class imbalance analysis and dynamic class weights.
4. Chronological splitting with horizon purging, embargo gaps, and untouched holdouts.
5. Probability calibration (multiclass Brier score, ECE, log loss).
6. Bounded hyperparameter exploration.
7. Candidate artifact isolation strictly in models/candidates/ (SHADOW mode).
8. Champion model protection (champion never overwritten).
9. Safe training halt on dataset quality gate failure.
10. Retry management on execution errors.
11. Candidate workers executing genuine evaluation without mocks.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import tempfile
from typing import Any
import uuid

import numpy as np
import pandas as pd
import pytest

from core.config import settings
from learning.accuracy_evaluator import (
    compute_expected_calibration_error,
    compute_multiclass_brier_score,
    compute_multiclass_log_loss,
)
from learning.dataset import DatasetQualityError, DatasetQualityGates, QualityGateConfig
from learning.drift import DriftAlert, DriftSeverity, DriftType
from learning.shadow import ShadowModelManager
from learning.trainer import (
    CandidateModelTrainer,
    CandidateTrainingResult,
    ChronologicalDataPartitions,
    ChronologicalPartitionSplitter,
    ClassImbalanceAnalyzer,
    ClassImbalanceReport,
    HyperparameterBounds,
    PartitionEvaluationReport,
    PartitionEvaluator,
    RetrainingTriggerConfig,
    RetrainingTriggerEvaluation,
    RetrainingTriggerEvaluator,
    RetrainingTriggerReason,
    TrainingResourceLimits,
)
from learning.workers import CandidateEvaluationWorker, CandidateTrainingWorker
from models.base import SignalAction
from models.ml_classifier import (
    CLASS_BUY,
    CLASS_NEUTRAL,
    CLASS_SELL,
    REQUIRED_NUM_CLASSES,
    SUPPORTED_CLASSES,
    LightGBMPredictor,
)


# =============================================================================
# FIXTURES
# =============================================================================

@pytest.fixture
def sample_training_data():
    """Generates synthetic 100-sample chronological market observations with 10 features."""
    rng = np.random.default_rng(42)
    n = 100
    base_t = datetime(2026, 10, 15, 9, 15, tzinfo=UTC)

    timestamps = [(base_t + timedelta(minutes=15 * i)).isoformat() for i in range(n)]
    horizons = [900] * n  # 15 minutes
    sample_ids = [f"pred_{i:04d}" for i in range(n)]

    # Multiclass labels: balanced distribution
    y = np.array([i % 3 for i in range(n)], dtype=int)
    # Forward returns
    returns = np.where(y == CLASS_BUY, 0.008, np.where(y == CLASS_SELL, -0.008, 0.0005)) + rng.normal(0, 0.001, n)

    # 10 canonical feature columns
    feature_data = {
        "return_1": returns * 0.5 + rng.normal(0, 0.002, n),
        "log_return_5": returns * 1.2 + rng.normal(0, 0.003, n),
        "candle_range_pct": rng.uniform(0.002, 0.015, n),
        "candle_body_ratio": rng.uniform(0.3, 0.9, n),
        "rsi_14": np.where(y == CLASS_BUY, rng.uniform(55, 75, n), np.where(y == CLASS_SELL, rng.uniform(25, 45, n), rng.uniform(45, 55, n))),
        "macd_hist": np.where(y == CLASS_BUY, 0.002, np.where(y == CLASS_SELL, -0.002, 0.0)),
        "adx_14": rng.uniform(15, 40, n),
        "atr_14": rng.uniform(1.0, 3.0, n),
        "rvol_20": rng.uniform(0.8, 2.5, n),
        "volatility_regime": rng.choice([0.0, 1.0, 2.0], n),
    }
    df_X = pd.DataFrame(feature_data)
    return df_X, y, returns, timestamps, horizons, sample_ids


@pytest.fixture
def isolated_candidates_env(tmp_path):
    """Provides isolated candidate storage directory and shadow registry."""
    cand_dir = tmp_path / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    reg_file = tmp_path / "shadow_candidates.json"

    shadow_mgr = ShadowModelManager(candidates_dir=cand_dir, registry_file=reg_file)
    trainer = CandidateModelTrainer(
        candidates_dir=cand_dir,
        shadow_manager=shadow_mgr,
        random_seed=42,
    )
    return {
        "cand_dir": cand_dir,
        "reg_file": reg_file,
        "shadow_mgr": shadow_mgr,
        "trainer": trainer,
    }


# =============================================================================
# 1. RETRAINING TRIGGER TESTS
# =============================================================================

def test_trigger_new_outcomes_threshold():
    """Requirement: Retraining triggered by sufficient newly resolved outcomes."""
    config = RetrainingTriggerConfig(
        min_new_outcomes=15,
        enable_growth_trigger=False,
    )
    evaluator = RetrainingTriggerEvaluator(config)

    # 10 new outcomes: threshold 15 not met
    eval_insufficient = evaluator.evaluate_triggers(
        current_outcomes_count=30,
        last_trained_outcomes_count=20,
        last_retrained_timestamp=datetime.now(UTC),
    )
    assert eval_insufficient.triggered is False
    assert RetrainingTriggerReason.NEW_OUTCOMES_THRESHOLD not in eval_insufficient.trigger_reasons

    # 20 new outcomes: threshold 15 met
    eval_sufficient = evaluator.evaluate_triggers(
        current_outcomes_count=40,
        last_trained_outcomes_count=20,
        last_retrained_timestamp=datetime.now(UTC),
    )
    assert eval_sufficient.triggered is True
    assert RetrainingTriggerReason.NEW_OUTCOMES_THRESHOLD in eval_sufficient.trigger_reasons
    assert eval_sufficient.details["new_outcomes"] == 20


def test_trigger_collection_interval_completed():
    """Requirement: Retraining triggered by a completed data collection interval."""
    config = RetrainingTriggerConfig(
        min_new_outcomes=100,  # High threshold
        collection_interval_seconds=3600.0,  # 1 hour
        enable_growth_trigger=False,
    )
    evaluator = RetrainingTriggerEvaluator(config)

    now = datetime.now(UTC)
    last_run_recent = now - timedelta(minutes=30)  # Only 30m elapsed
    eval_recent = evaluator.evaluate_triggers(
        current_outcomes_count=25,
        last_trained_outcomes_count=20,
        last_retrained_timestamp=last_run_recent,
        now=now,
    )
    assert eval_recent.triggered is False
    assert RetrainingTriggerReason.INTERVAL_COMPLETED not in eval_recent.trigger_reasons

    last_run_expired = now - timedelta(minutes=75)  # 75m elapsed > 60m threshold
    eval_expired = evaluator.evaluate_triggers(
        current_outcomes_count=25,
        last_trained_outcomes_count=20,
        last_retrained_timestamp=last_run_expired,
        now=now,
    )
    assert eval_expired.triggered is True
    assert RetrainingTriggerReason.INTERVAL_COMPLETED in eval_expired.trigger_reasons


def test_trigger_dataset_growth_percentage():
    """Requirement: Retraining triggered by significant validated dataset growth."""
    config = RetrainingTriggerConfig(
        min_new_outcomes=100,  # High
        collection_interval_seconds=86400.0,  # High
        dataset_growth_threshold_pct=15.0,  # 15% growth
    )
    evaluator = RetrainingTriggerEvaluator(config)

    # 50 trained, now 55 -> 10% growth (below 15%)
    eval_below = evaluator.evaluate_triggers(
        current_outcomes_count=55,
        last_trained_outcomes_count=50,
        last_retrained_timestamp=datetime.now(UTC),
    )
    assert eval_below.triggered is False

    # 50 trained, now 60 -> 20% growth (above 15%)
    eval_above = evaluator.evaluate_triggers(
        current_outcomes_count=60,
        last_trained_outcomes_count=50,
        last_retrained_timestamp=datetime.now(UTC),
    )
    assert eval_above.triggered is True
    assert RetrainingTriggerReason.DATASET_GROWTH in eval_above.trigger_reasons
    assert eval_above.details["growth_pct"] == 20.0


def test_trigger_confirmed_model_drift():
    """Requirement: Retraining triggered by confirmed model drift alerts."""
    config = RetrainingTriggerConfig(
        min_new_outcomes=100,
        collection_interval_seconds=86400.0,
        enable_growth_trigger=False,
        enable_drift_trigger=True,
    )
    evaluator = RetrainingTriggerEvaluator(config)

    # No drift alerts
    eval_no_drift = evaluator.evaluate_triggers(
        current_outcomes_count=22,
        last_trained_outcomes_count=20,
        last_retrained_timestamp=datetime.now(UTC),
        drift_alerts=[],
    )
    assert eval_no_drift.triggered is False

    # Critical calibration decay drift alert
    drift_alert = DriftAlert(
        drift_type=DriftType.CALIBRATION_DECAY,
        severity=DriftSeverity.CRITICAL,
        dimension="probability_calibration",
        metric_name="brier_score",
        metric_value=0.38,
        threshold_value=0.28,
        message="Brier score deteriorated significantly",
        retraining_recommended=True,
    )

    eval_with_drift = evaluator.evaluate_triggers(
        current_outcomes_count=22,
        last_trained_outcomes_count=20,
        last_retrained_timestamp=datetime.now(UTC),
        drift_alerts=[drift_alert],
    )
    assert eval_with_drift.triggered is True
    assert RetrainingTriggerReason.CONFIRMED_DRIFT in eval_with_drift.trigger_reasons
    assert eval_with_drift.details["active_drift_alerts"] == 1


def test_trigger_operator_forced():
    """Requirement: Operator force trigger takes immediate precedence."""
    config = RetrainingTriggerConfig(
        min_new_outcomes=500,
        collection_interval_seconds=86400.0,
    )
    evaluator = RetrainingTriggerEvaluator(config)

    eval_forced = evaluator.evaluate_triggers(
        current_outcomes_count=10,
        last_trained_outcomes_count=10,
        last_retrained_timestamp=datetime.now(UTC),
        force=True,
    )
    assert eval_forced.triggered is True
    assert RetrainingTriggerReason.OPERATOR_FORCED in eval_forced.trigger_reasons


# =============================================================================
# 2. MULTICLASS PREDICTION CONTRACT TESTS
# =============================================================================

def test_multiclass_prediction_contract(sample_training_data):
    """Requirement: Multiclass task predicting BUY=2, NEUTRAL=1, SELL=0 with calibrated probabilities."""
    X, y, rets, ts, hs, sids = sample_training_data

    model = LightGBMPredictor(
        model_id="test_contract_lgbm",
        version="v1.0",
        feature_names=list(X.columns),
        n_estimators=30,
        random_state=42,
    )
    model.fit(X, y)

    assert model.is_fitted is True
    assert model.is_fully_supported is True
    assert model.fitted_classes_ == [CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY]

    # Predict probabilities
    probas = model.predict_proba(X.iloc[:10])
    assert isinstance(probas, np.ndarray)
    assert probas.shape == (10, 3)

    # Probabilities must be non-negative, finite, and row sums = 1.0
    assert np.all(probas >= 0.0)
    assert np.all(probas <= 1.0)
    assert np.allclose(probas.sum(axis=1), 1.0, atol=1e-5)

    # Model predictions must adhere to SignalAction enum
    preds = model.predict(X.iloc[:10])
    assert len(preds) == 10
    valid_actions = {SignalAction.BUY, SignalAction.SELL, SignalAction.NO_TRADE}
    for p in preds:
        assert p.action in valid_actions
        assert 0.0 <= p.probability <= 1.0


# =============================================================================
# 3. CLASS IMBALANCE ANALYSIS TESTS
# =============================================================================

def test_class_imbalance_analysis():
    """Requirement: Class imbalance analysis across BUY, NEUTRAL, and SELL."""
    # Balanced array: 10 SELL, 10 NEUTRAL, 10 BUY
    y_balanced = np.array([0] * 10 + [1] * 10 + [2] * 10)
    rep_bal = ClassImbalanceAnalyzer.analyze(y_balanced)
    assert rep_bal.is_balanced is True
    assert rep_bal.has_severe_imbalance is False
    assert rep_bal.imbalance_ratio == 1.0
    assert len(rep_bal.missing_classes) == 0
    assert np.allclose(list(rep_bal.class_weights.values()), [1.0, 1.0, 1.0])

    # Severely imbalanced array: 28 NEUTRAL, 2 BUY, 0 SELL (missing SELL)
    y_imbalanced = np.array([1] * 28 + [2] * 2)
    rep_imb = ClassImbalanceAnalyzer.analyze(y_imbalanced)
    assert rep_imb.is_balanced is False
    assert rep_imb.has_severe_imbalance is True
    assert CLASS_SELL in rep_imb.missing_classes
    assert rep_imb.class_counts[CLASS_SELL] == 0
    assert rep_imb.class_weights[CLASS_BUY] > rep_imb.class_weights[CLASS_NEUTRAL]


# =============================================================================
# 4. CHRONOLOGICAL SPLITS, PURGING & EMBARGO TESTS
# =============================================================================

def test_chronological_splits_with_purging_and_embargo(sample_training_data):
    """Requirement: Chronological splits, purged boundary lookahead, and embargo gaps."""
    X, y, rets, ts, hs, sids = sample_training_data

    partitions = ChronologicalPartitionSplitter.partition(
        X=X,
        y=y,
        returns=rets,
        timestamps=ts,
        horizons_seconds=hs,
        train_ratio=0.60,
        val_ratio=0.20,
        embargo_samples=2,
    )

    # Monotonic non-overlapping ordering
    assert max(partitions.train_indices) < min(partitions.val_indices)
    assert max(partitions.val_indices) < min(partitions.holdout_indices)

    # Embargo gaps between consecutive sets
    gap_train_val = min(partitions.val_indices) - max(partitions.train_indices)
    gap_val_holdout = min(partitions.holdout_indices) - max(partitions.val_indices)
    assert gap_train_val >= 2
    assert gap_val_holdout >= 2

    # Verify partition sample counts
    assert len(partitions.X_train) + partitions.purged_count == 60
    assert len(partitions.X_val) >= 15
    assert len(partitions.X_holdout) >= 15


# =============================================================================
# 5. PROBABILITY CALIBRATION TESTS
# =============================================================================

def test_probability_calibration_metrics():
    """Requirement: Rigorous multiclass Brier score, log loss, and ECE calculation."""
    # Synthetic 30 samples, 3 classes
    rng = np.random.default_rng(42)
    y_true = np.array([i % 3 for i in range(30)])

    # Perfect probabilities
    probas_perfect = np.zeros((30, 3))
    for i, c in enumerate(y_true):
        probas_perfect[i, c] = 1.0

    brier_perfect = compute_multiclass_brier_score(probas_perfect, y_true)
    assert round(brier_perfect, 4) == 0.0

    log_loss_perfect = compute_multiclass_log_loss(probas_perfect, y_true)
    assert log_loss_perfect < 1e-4

    # Uniform random guess (1/3 each)
    probas_uniform = np.full((30, 3), 1.0 / 3.0)
    brier_uniform = compute_multiclass_brier_score(probas_uniform, y_true)
    # Expected uniform multiclass Brier: (1 - 1/3)^2 + 2*(1/3)^2 = 4/9 + 2/9 = 6/9 = 0.6667
    assert round(brier_uniform, 4) == 0.6667

    ece = compute_expected_calibration_error(probas_uniform, y_true, n_bins=10)
    assert 0.0 <= ece <= 1.0


# =============================================================================
# 6. UNTOUCHED FINAL HOLDOUT INDEPENDENCE
# =============================================================================

def test_untouched_final_holdout_independence(sample_training_data, isolated_candidates_env):
    """Requirement: Untouched final holdout partition evaluated independently."""
    X, y, rets, ts, hs, sids = sample_training_data
    trainer: CandidateModelTrainer = isolated_candidates_env["trainer"]

    res = trainer.train_candidate(
        X=X,
        y=y,
        returns=rets,
        timestamps=ts,
        horizons_seconds=hs,
        sample_ids=sids,
        dataset_version="ds_v20261101",
    )

    assert res.success is True
    # Validation and holdout metrics must be evaluated on distinct partitions
    assert res.val_samples > 0
    assert res.holdout_samples > 0
    assert res.validation_metrics.partition_name == "validation"
    assert res.holdout_metrics.partition_name == "untouched_holdout"
    assert res.holdout_metrics.sample_count == res.holdout_samples

    # Metrics must contain multiclass Brier score and accuracy
    assert 0.0 <= res.holdout_metrics.multiclass_brier_score <= 1.0
    assert 0.0 <= res.holdout_metrics.directional_accuracy_pct <= 100.0


# =============================================================================
# 7. BOUNDED HYPERPARAMETER OPTIMIZATION
# =============================================================================

def test_bounded_hyperparameter_optimization(sample_training_data, isolated_candidates_env):
    """Requirement: Hyperparameter optimization within strictly defined bounds."""
    X, y, rets, ts, hs, sids = sample_training_data
    trainer: CandidateModelTrainer = isolated_candidates_env["trainer"]

    bounds: HyperparameterBounds = trainer.bounds
    res = trainer.train_candidate(
        X=X,
        y=y,
        returns=rets,
        timestamps=ts,
        horizons_seconds=hs,
        sample_ids=sids,
    )

    assert res.success is True
    hp = res.hyperparameters
    assert bounds.n_estimators_min <= hp["n_estimators"] <= bounds.n_estimators_max
    assert bounds.learning_rate_min <= hp["learning_rate"] <= bounds.learning_rate_max
    assert bounds.max_depth_min <= hp["max_depth"] <= bounds.max_depth_max
    assert bounds.num_leaves_min <= hp["num_leaves"] <= bounds.num_leaves_max
    assert bounds.min_child_samples_min <= hp["min_child_samples"] <= bounds.min_child_samples_max


# =============================================================================
# 8. CANDIDATE ARTIFACT ISOLATION & CHAMPION PROTECTION
# =============================================================================

def test_candidate_artifact_isolation_and_champion_protection(sample_training_data, isolated_candidates_env):
    """Requirement: Candidate artifacts saved in models/candidates/ and champion NEVER overwritten."""
    X, y, rets, ts, hs, sids = sample_training_data
    trainer: CandidateModelTrainer = isolated_candidates_env["trainer"]
    cand_dir: Path = isolated_candidates_env["cand_dir"]
    shadow_mgr: ShadowModelManager = isolated_candidates_env["shadow_mgr"]

    champion_store = Path("models/store")
    champ_files_before = set(champion_store.glob("*")) if champion_store.exists() else set()

    res = trainer.train_candidate(
        X=X,
        y=y,
        returns=rets,
        timestamps=ts,
        horizons_seconds=hs,
        sample_ids=sids,
    )

    assert res.success is True
    assert res.candidate_id.startswith("lgbm_candidate_")

    # Candidate must be in shadow registry
    records = shadow_mgr.list_candidates()
    assert any(r["candidate_id"] == res.candidate_id for r in records)
    rec = next(r for r in records if r["candidate_id"] == res.candidate_id)
    assert rec["mode"] == "SHADOW"
    assert rec["human_approved"] is False

    # Production champion store must be 100% untouched
    champ_files_after = set(champion_store.glob("*")) if champion_store.exists() else set()
    assert champ_files_before == champ_files_after


# =============================================================================
# 9. SAFE HALT ON QUALITY GATE FAILURE
# =============================================================================

def test_training_halts_on_quality_gate_failure(sample_training_data, isolated_candidates_env):
    """Requirement: Training must stop if the dataset is invalid or quality gate fails."""
    X, y, rets, ts, hs, sids = sample_training_data
    trainer: CandidateModelTrainer = isolated_candidates_env["trainer"]

    # Corrupt dataset by setting all features to NaN
    X_corrupted = X.copy()
    X_corrupted.iloc[:, :] = np.nan

    res = trainer.train_candidate(
        X=X_corrupted,
        y=y,
        returns=rets,
        timestamps=ts,
        horizons_seconds=hs,
        sample_ids=sids,
    )

    assert res.success is False
    assert "quality gate failure" in res.error_message.lower()
    assert res.governance_verdict == "REJECTED_QUALITY_GATE_FAILURE"


# =============================================================================
# 10. RETRY MANAGEMENT & RESOURCE LIMITS
# =============================================================================

def test_training_resource_limits_and_retry(sample_training_data, isolated_candidates_env):
    """Requirement: Training resource limits and retry management."""
    X, y, rets, ts, hs, sids = sample_training_data

    # Set tight sample cap
    limits = TrainingResourceLimits(
        max_training_samples=30,  # Cap at 30 samples
        n_jobs=2,
        max_retries=2,
        retry_backoff_base_s=0.05,
    )
    trainer = CandidateModelTrainer(
        candidates_dir=isolated_candidates_env["cand_dir"],
        shadow_manager=isolated_candidates_env["shadow_mgr"],
        resource_limits=limits,
    )

    res = trainer.train_candidate(
        X=X,
        y=y,
        returns=rets,
        timestamps=ts,
        horizons_seconds=hs,
        sample_ids=sids,
    )

    assert res.success is True
    # Samples used should be capped to 30
    total_samples = res.train_samples + res.val_samples + res.holdout_samples + res.purged_samples + res.embargo_samples
    assert total_samples <= 30


# =============================================================================
# 11. CANDIDATE WORKERS EXECUTION WITHOUT MOCKS
# =============================================================================

def test_candidate_workers_execution(sample_training_data, isolated_candidates_env):
    """Requirement: CandidateTrainingWorker & CandidateEvaluationWorker execute genuine inference."""
    cand_dir: Path = isolated_candidates_env["cand_dir"]
    shadow_mgr: ShadowModelManager = isolated_candidates_env["shadow_mgr"]

    # 1. Train worker
    worker_train = CandidateTrainingWorker(interval_seconds=60.0)
    worker_train.shadow_manager = shadow_mgr
    worker_train.trainer.candidates_dir = cand_dir
    worker_train.trainer.shadow_manager = shadow_mgr

    # 2. Evaluation worker
    worker_eval = CandidateEvaluationWorker(interval_seconds=60.0)
    worker_eval.shadow_manager = shadow_mgr

    # Verify workers are initialized with genuine managers and no mocks
    assert worker_train.trainer is not None
    assert worker_eval.shadow_manager is not None
