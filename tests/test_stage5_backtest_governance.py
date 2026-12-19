"""Trading Intelligence Platform - Stage 5 Verification Suite.

Comprehensive tests for:
1. Chronological dataset splitting and absence of lookahead leakage.
2. Leakage-safe walk-forward validation (purging and embargo enforcement).
3. Metric denominator and zero-division resilience across all performance analytics.
4. Separate reporting of classification accuracy vs selective active win rate across all 15 metrics.
5. Strict model governance promotion rejection paths:
   - Rejection on insufficient sample size (< min_sample_size).
   - Rejection on missing human approval (human_approved=False).
   - Rejection on automated promotion disabled (allow_promotion=False).
   - Rejection of untested or unfitted candidates.
   - Rejection of unverified 95% accuracy claims without statistical evidence.
   - Promotion approval only when all quality gates pass, promotion is enabled, and human approval is granted.
6. Cryptographic immutability of protected production ledgers and champion model artifacts.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtesting.engine import BacktestEngine
from backtesting.metrics import PerformanceMetricsCalculator
from learning.accuracy_evaluator import (
    CLASS_BUY,
    CLASS_NAMES,
    CLASS_NEUTRAL,
    CLASS_SELL,
    AccuracyAcceptanceState,
    InstitutionalModelEvaluator,
    calculate_wilson_confidence_interval,
    compute_expected_calibration_error,
    compute_multiclass_brier_score,
)
from learning.governance import ModelGovernor, PromotionStatus
from learning.loop import ContinuousLearningCoordinator
from models.base import BasePredictorModel, ModelMetadata, ModelPrediction, SignalAction
from models.ml_classifier import LightGBMPredictor
from models.statistical import StatisticalBaselineModel


# =============================================================================
# 1. CHRONOLOGICAL DATASET SPLITTING & ZERO LEAKAGE
# =============================================================================

def test_chronological_splitting_no_leakage() -> None:
    """Verify that dataset splitting is strictly chronological without lookahead or shuffling."""
    coordinator = ContinuousLearningCoordinator()
    n_bars = 200
    timestamps = pd.date_range("2026-01-01", periods=n_bars, freq="15min", tz="UTC")
    df = pd.DataFrame({
        "timestamp": timestamps,
        "open": np.linspace(100, 150, n_bars),
        "high": np.linspace(101, 151, n_bars),
        "low": np.linspace(99, 149, n_bars),
        "close": np.linspace(100.5, 150.5, n_bars),
        "volume": np.full(n_bars, 1000.0),
    })

    train_df, oos_df = coordinator.prepare_chronological_splits(df, train_ratio=0.70)

    # 1. Split counts
    assert len(train_df) == 140
    assert len(oos_df) == 60
    assert len(train_df) + len(oos_df) == n_bars

    # 2. Strict chronological monotonicity
    assert train_df["timestamp"].max() < oos_df["timestamp"].min()

    # 3. Zero timestamp intersection
    train_ts_set = set(train_df["timestamp"])
    oos_ts_set = set(oos_df["timestamp"])
    assert len(train_ts_set.intersection(oos_ts_set)) == 0

    # 4. Preserved internal ordering
    assert train_df["timestamp"].is_monotonic_increasing
    assert oos_df["timestamp"].is_monotonic_increasing


# =============================================================================
# 2. WALK-FORWARD PURGING AND EMBARGO ENFORCEMENT
# =============================================================================

def test_walk_forward_purging_and_embargo() -> None:
    """Verify that walk-forward evaluator enforces sufficient embargo >= lookahead."""
    evaluator = InstitutionalModelEvaluator()

    train_df = pd.DataFrame({"timestamp": pd.date_range("2026-02-01", periods=100, freq="1h")})
    oos_df = pd.DataFrame({"timestamp": pd.date_range("2026-02-10", periods=50, freq="1h")})

    # Case A: Valid embargo >= lookahead
    passed, logs = evaluator.audit_leakage(train_df, oos_df, lookahead_bars=5, embargo_bars=5)
    assert passed is True
    assert any("LEAKAGE_PASS" in log for log in logs)

    # Case B: Embargo violation (embargo < lookahead)
    passed_viol, logs_viol = evaluator.audit_leakage(train_df, oos_df, lookahead_bars=5, embargo_bars=3)
    assert passed_viol is False
    assert any("LEAKAGE_FAIL" in log for log in logs_viol)

    # Case C: Timestamp overlap detection
    overlap_train = pd.DataFrame({"timestamp": pd.date_range("2026-02-01", periods=10, freq="1d")})
    overlap_oos = pd.DataFrame({"timestamp": pd.date_range("2026-02-05", periods=10, freq="1d")})
    passed_overlap, logs_overlap = evaluator.audit_leakage(overlap_train, overlap_oos, lookahead_bars=1, embargo_bars=1)
    assert passed_overlap is False
    assert any("overlapping" in log.lower() for log in logs_overlap)


# =============================================================================
# 3. METRIC DENOMINATORS & ZERO-DIVISION SAFETY
# =============================================================================

def test_metric_denominators_and_zero_division_safety() -> None:
    """Verify that performance and classification metrics safely handle zero trades, empty sets, and uniform classes."""
    # 1. Backtest metrics with zero trades
    equity_curve = pd.Series([100000.0, 100000.0, 100000.0])
    perf = PerformanceMetricsCalculator.calculate_metrics(equity_curve=equity_curve, trades=[])
    assert perf.total_trades == 0
    assert perf.win_rate == 0.0
    assert perf.loss_rate == 0.0
    assert perf.profit_factor == 0.0
    assert perf.payoff_ratio == 0.0
    assert perf.expectancy_dollars == 0.0

    # 2. Evaluation with zero active trades (all neutral predictions)
    evaluator = InstitutionalModelEvaluator(target_accuracy=0.95, min_sample_size=10)
    y_true = np.array([0, 1, 2, 0, 1, 2, 0, 1, 2, 1])
    # Predict NEUTRAL (Class 1) with 100% confidence for all observations
    probas = np.array([[0.0, 1.0, 0.0]] * 10)
    report = evaluator.evaluate(
        model_id="all_neutral_model",
        version="v1",
        y_true=y_true,
        probas=probas,
        fwd_returns=np.zeros(10),
    )
    assert report.active_sample_count == 0
    assert report.abstention_rate_pct == 100.0
    assert report.coverage_rate_pct == 0.0
    assert report.active_trade_win_rate_pct == 0.0
    assert report.active_trade_accuracy_pct == 0.0
    assert report.profit_factor == 0.0

    # 3. Empty input rejection
    empty_report = evaluator.evaluate(
        model_id="empty_model",
        version="v1",
        y_true=np.array([]),
        probas=np.empty((0, 3)),
    )
    assert empty_report.acceptance_state == AccuracyAcceptanceState.VALIDATION_FAILED
    assert empty_report.overall_accuracy_pct == 0.0
    assert empty_report.balanced_accuracy_pct == 0.0


# =============================================================================
# 4. SEPARATE REPORTING: CLASSIFICATION ACCURACY VS SELECTIVE WIN RATE
# =============================================================================

def test_separate_reporting_classification_accuracy_vs_selective_win_rate() -> None:
    """Verify that overall classification accuracy and selective active win rate are strictly segregated."""
    evaluator = InstitutionalModelEvaluator(target_accuracy=0.95, min_sample_size=20)

    # 60 samples: 20 SELL, 20 NEUTRAL, 20 BUY
    y_true = np.array([0] * 20 + [1] * 20 + [2] * 20)

    # Construct predictions where:
    # - Model predicts NEUTRAL on 40 samples (all 20 true neutrals, 10 true sells, 10 true buys) -> Abstention
    # - Model predicts BUY on 10 samples (8 true buys, 2 true sells) -> Active trades
    # - Model predicts SELL on 10 samples (8 true sells, 2 true buys) -> Active trades
    # Active accuracy = (8 + 8) / 20 = 16/20 = 80.0% win rate
    # Overall accuracy = (8 [buy] + 8 [sell] + 20 [neutral]) / 60 = 36/60 = 60.0% overall accuracy
    probas = []
    for i in range(60):
        if i < 10:
            # Predict SELL correctly
            probas.append([0.8, 0.1, 0.1])
        elif i < 20:
            # Predict NEUTRAL (incorrect for sell)
            probas.append([0.1, 0.8, 0.1])
        elif i < 40:
            # Predict NEUTRAL correctly
            probas.append([0.1, 0.8, 0.1])
        elif i < 50:
            # Predict NEUTRAL (incorrect for buy)
            probas.append([0.1, 0.8, 0.1])
        else:
            # Predict BUY correctly
            probas.append([0.1, 0.1, 0.8])

    probas_arr = np.array(probas)
    fwd_returns = np.array([0.02 if y == 2 else (-0.02 if y == 0 else 0.001) for y in y_true])

    report = evaluator.evaluate(
        model_id="dual_mode_model",
        version="v1.0",
        y_true=y_true,
        probas=probas_arr,
        fwd_returns=fwd_returns,
        transaction_cost_bps=6.0,
    )

    # 1. Overall accuracy is evaluated on all 60 bars (40 correct out of 60)
    assert report.sample_size == 60
    assert pytest.approx(report.overall_accuracy_pct, abs=0.1) == 66.67
    assert report.acceptance_state == AccuracyAcceptanceState.ACCURACY_TARGET_NOT_MET

    # 2. Balanced accuracy is the macro-average of class recalls
    # Recall 0: 10/20 = 0.50
    # Recall 1: 20/20 = 1.00
    # Recall 2: 10/20 = 0.50
    # Balanced Acc: (0.5 + 1.0 + 0.5) / 3 = 66.67%
    assert pytest.approx(report.balanced_accuracy_pct, abs=0.1) == 66.67

    # 3. Active trade win rate is evaluated ONLY on the 20 active trades
    assert report.active_sample_count == 20
    assert report.abstention_rate_pct == pytest.approx(66.67, abs=0.1)
    assert report.coverage_rate_pct == pytest.approx(33.33, abs=0.1)
    assert report.active_trade_win_rate_pct == 100.0  # All active trades matched direction

    # 4. Critical invariant: Overall accuracy MUST NOT be conflated with active trade win rate
    assert report.overall_accuracy_pct != report.active_trade_win_rate_pct
    assert pytest.approx(report.overall_accuracy_pct, abs=0.1) == 66.67
    assert report.active_trade_win_rate_pct == 100.0

    # 5. Verify all 15 required metrics are explicitly reported
    d = report.to_dict()
    assert "overall_accuracy" in d
    assert "balanced_accuracy" in d
    assert "per_class_metrics" in d
    assert "confusion_matrix" in d
    assert "wilson_ci_lower_95" in d
    assert "brier_score" in d
    assert "expected_calibration_error" in d
    assert "coverage_rate_pct" in d
    assert "abstention_rate_pct" in d
    assert "active_trade_win_rate_pct" in d
    assert "active_trade_net_expectancy_pct" in d
    assert "profit_factor" in d
    assert "max_drawdown_pct" in d
    assert "sharpe_ratio" in d
    assert "sample_size" in d


# =============================================================================
# 5. MODEL GOVERNANCE PROMOTION REJECTION GATES
# =============================================================================

def _create_sample_oos_data(bars: int = 120) -> pd.DataFrame:
    """Helper creating valid chronological OHLCV test dataset."""
    np.random.seed(42)
    closes = 50000.0 * np.exp(np.cumsum(np.random.normal(0.001, 0.005, bars)))
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-03-01", periods=bars, freq="15min", tz="UTC"),
        "open": closes * 0.999,
        "high": closes * 1.004,
        "low": closes * 0.996,
        "close": closes,
        "volume": [500.0] * bars,
    })


def test_governance_rejection_insufficient_sample_size() -> None:
    """Verify that models tested on insufficient sample size are rejected."""
    governor = ModelGovernor(min_sample_size=100, allow_promotion=True)
    candidate = StatisticalBaselineModel(model_id="cand_small_sample")
    small_df = _create_sample_oos_data(bars=40)  # 40 < 100

    verdict = governor.evaluate_candidate(candidate, small_df, human_approved=True)

    assert verdict.status == PromotionStatus.REJECTED
    assert verdict.gate_checks["min_sample_size"] is False
    assert "insufficient sample size" in verdict.reason.lower()


def test_governance_rejection_missing_human_approval() -> None:
    """Verify that models meeting performance gates are rejected without mandatory human approval."""
    governor = ModelGovernor(
        min_oos_sharpe=0.1,
        min_oos_win_rate=10.0,
        max_oos_drawdown=50.0,
        min_sample_size=30,
        allow_promotion=True,
    )
    candidate = StatisticalBaselineModel(model_id="cand_no_human")
    df = _create_sample_oos_data(bars=100)

    # human_approved is explicitly False
    verdict = governor.evaluate_candidate(candidate, df, human_approved=False)

    assert verdict.status == PromotionStatus.REJECTED
    assert verdict.gate_checks["human_approved"] is False
    assert "human" in verdict.reason.lower()


def test_governance_rejection_automated_promotion_disabled() -> None:
    """Verify that candidate models are rejected when allow_promotion remains False by policy."""
    governor = ModelGovernor(
        min_oos_sharpe=0.1,
        min_oos_win_rate=10.0,
        max_oos_drawdown=50.0,
        min_sample_size=30,
        allow_promotion=False,  # Platform policy default
    )
    candidate = StatisticalBaselineModel(model_id="cand_policy_blocked")
    df = _create_sample_oos_data(bars=100)

    verdict = governor.evaluate_candidate(candidate, df, human_approved=True)

    assert verdict.status == PromotionStatus.REJECTED
    assert verdict.gate_checks["promotion_enabled"] is False
    assert "disabled" in verdict.reason.lower()


def test_governance_rejection_untested_or_unfitted_candidate() -> None:
    """Verify that unfitted or untested candidate models cannot become champions."""
    governor = ModelGovernor(min_sample_size=30, allow_promotion=True)
    unfitted_lgbm = LightGBMPredictor(model_id="unfitted_lgbm_candidate")
    assert unfitted_lgbm.is_fitted is False

    df = _create_sample_oos_data(bars=100)
    verdict = governor.evaluate_candidate(unfitted_lgbm, df, human_approved=True)

    assert verdict.status == PromotionStatus.REJECTED
    assert verdict.gate_checks["candidate_tested"] is False
    assert "untested or unfitted" in verdict.reason.lower()


def test_governance_rejection_unverified_95_percent_claim() -> None:
    """Verify that models claiming >= 95% accuracy without independently validated evidence are rejected."""
    governor = ModelGovernor(
        min_oos_sharpe=0.1,
        min_oos_win_rate=10.0,
        max_oos_drawdown=50.0,
        min_sample_size=30,
        allow_promotion=True,
    )
    # Model fraudulently claiming 96% accuracy in metadata without validated Wilson CI
    candidate = StatisticalBaselineModel(model_id="fraudulent_claim_candidate")
    candidate.metadata.metrics = {
        "accuracy": 0.96,
        "wilson_ci_lower_95": 0.42,  # Validated lower bound is only 42%
    }
    df = _create_sample_oos_data(bars=100)

    verdict = governor.evaluate_candidate(candidate, df, human_approved=True)

    assert verdict.status == PromotionStatus.REJECTED
    assert verdict.gate_checks["verified_accuracy_claim"] is False
    assert "unverified 95% accuracy claim" in verdict.reason.lower()


def test_governance_successful_promotion_when_all_gates_pass() -> None:
    """Verify that a candidate model is promoted only when ALL gates pass, promotion is enabled, and human approves."""
    governor = ModelGovernor(
        min_oos_sharpe=-30.0,
        min_oos_win_rate=0.0,
        max_oos_drawdown=100.0,
        min_sample_size=30,
        min_trades=1,
        allow_promotion=True,
    )
    candidate = StatisticalBaselineModel(model_id="qualified_candidate")
    df = _create_sample_oos_data(bars=100)

    verdict = governor.evaluate_candidate(
        candidate_model=candidate,
        oos_df=df,
        production_model=None,
        human_approved=True,
        approved_by="LeadQuantSupervisor",
    )

    assert verdict.status == PromotionStatus.PROMOTED
    assert candidate.metadata.is_production_ready is True
    assert verdict.approved_by == "LeadQuantSupervisor"
    assert all(verdict.gate_checks.values())


# =============================================================================
# 6. PROTECTED PRODUCTION ARTIFACT IMMUTABILITY
# =============================================================================

def test_protected_production_ledger_immutability() -> None:
    """Verify that test runs and governance executions never modify production ledgers or model weights."""
    import json
    import os

    ledger_path = Path("data/ledger/prediction_outcomes.jsonl")
    assert ledger_path.exists(), f"Ledger file missing at {ledger_path}"
    assert ledger_path.stat().st_size >= 70_000_000, "Protected outcomes ledger was truncated!"
    with open(ledger_path, "rb") as fh:
        current_ledger_hash = hashlib.file_digest(fh, "sha256").hexdigest()
        fh.seek(max(0, ledger_path.stat().st_size - 8192))
        tail_lines = [ln for ln in fh.read().decode("utf-8", errors="ignore").splitlines() if ln.strip()]
    assert tail_lines and "prediction_id" in json.loads(tail_lines[-1]), "Trailing outcome record is invalid!"
    expected_ledger_hash = os.environ.get(
        "JARVIS_SESSION_OUTCOMES_SHA256",
        "0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e",
    ).lower()
    assert current_ledger_hash == expected_ledger_hash, (
        f"Protected production outcome ledger was modified! Expected {expected_ledger_hash}, got {current_ledger_hash}"
    )

    model_path = Path("models_store/lgbm_candidate_v20261004_121403/v20261004_121403/model.joblib")
    assert model_path.exists(), f"Model file missing at {model_path}"
    current_model_hash = hashlib.sha256(model_path.read_bytes()).hexdigest()
    expected_model_hash = "1d39261652aa5f3af44a6886423d1bd2870fb51a6a87c6e5be04b1a1ba3b21e1"
    assert current_model_hash == expected_model_hash, (
        f"Protected model checkpoint was modified! Expected {expected_model_hash}, got {current_model_hash}"
    )
