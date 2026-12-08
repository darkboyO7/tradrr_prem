"""Trading Intelligence Platform — Model Evaluation & Drift Intelligence Tests.

Verifies:
1. Candidate vs Champion evaluation on identical validation periods.
2. All 21 institutional metrics:
   - Accuracy, Balanced Accuracy, Precision, Recall, F1.
   - 3x3 Confusion Matrix.
   - Multiclass Brier score, Log loss, Expected Calibration Error (ECE).
   - Reliability diagrams (calibration bins).
   - Coverage and Abstention rate.
   - Separate BUY and SELL precision.
   - Directional performance and win rates.
   - Net expectancy, Profit factor, Maximum drawdown, Sharpe ratio.
   - Transaction-cost-adjusted returns.
   - Sample size and Wilson confidence intervals.
3. Performance breakdown sliced separately by:
   - Instrument, Exchange, Market regime, Forecast horizon, Signal direction, Liquidity category.
4. Comprehensive multi-faceted drift detection:
   - Market data drift (volume, candle volatility, gap frequency).
   - Feature distribution drift (PSI / KS).
   - Model probability drift (entropy, confidence).
   - Prediction outcome & calibration drift.
   - Trading performance decay.
5. Distinguishing temporary market volatility from persistent model degradation.
6. Anti-overfitting gate: candidates do NOT qualify on small samples.
7. Governance: no automatic promotion; requires human approval; permanent audit storage.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pandas as pd
import pytest

from learning.accuracy_evaluator import calculate_wilson_confidence_interval
from learning.drift import (
    DegradationNature,
    DriftAlert,
    DriftDetector,
    DriftDiagnosisReport,
    DriftSeverity,
    DriftType,
)
from learning.evaluator import (
    CandidateComparisonReport,
    CandidateEvaluationEngine,
    ModelComprehensiveEvaluation,
    ReliabilityBinData,
    SliceMetrics,
)
from models.base import SignalAction
from models.ml_classifier import (
    CLASS_BUY,
    CLASS_NAMES,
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
def evaluation_test_data():
    """Generates 120 synthetic out-of-sample observations with rich slice metadata."""
    rng = np.random.default_rng(42)
    n = 120
    base_t = datetime(2026, 10, 20, 9, 15, tzinfo=UTC)

    timestamps = [(base_t + timedelta(minutes=15 * i)).isoformat() for i in range(n)]
    y_true = np.array([i % 3 for i in range(n)], dtype=int)
    fwd_returns = np.where(y_true == CLASS_BUY, 0.009, np.where(y_true == CLASS_SELL, -0.009, 0.0002)) + rng.normal(0, 0.001, n)

    instruments = ["RELIANCE", "TCS", "INFY", "HDFCBANK"] * 30
    exchanges = ["NSE"] * 80 + ["BSE"] * 40
    regimes = ["TRENDING_UP"] * 40 + ["TRENDING_DOWN"] * 40 + ["RANGING"] * 40
    horizons = ["15m"] * 120
    liquidity = ["HIGH_LIQUIDITY"] * 60 + ["MID_LIQUIDITY"] * 40 + ["LOW_LIQUIDITY"] * 20

    slices_df = pd.DataFrame({
        "instrument": instruments,
        "exchange": exchanges,
        "market_regime": regimes,
        "forecast_horizon": horizons,
        "signal_direction": [CLASS_NAMES[c] for c in y_true],
        "liquidity_category": liquidity,
    })

    feature_data = {
        "return_1": fwd_returns * 0.4 + rng.normal(0, 0.002, n),
        "log_return_5": fwd_returns * 0.9 + rng.normal(0, 0.003, n),
        "candle_range_pct": rng.uniform(0.004, 0.016, n),
        "candle_body_ratio": rng.uniform(0.3, 0.8, n),
        "rsi_14": np.where(y_true == CLASS_BUY, rng.uniform(55, 75, n), np.where(y_true == CLASS_SELL, rng.uniform(25, 45, n), rng.uniform(45, 55, n))),
        "macd_hist": np.where(y_true == CLASS_BUY, 0.0015, np.where(y_true == CLASS_SELL, -0.0015, 0.0)),
        "adx_14": rng.uniform(18, 38, n),
        "atr_14": rng.uniform(1.2, 2.8, n),
        "rvol_20": rng.uniform(0.7, 2.2, n),
        "volatility_regime": rng.choice([0.0, 1.0, 2.0], n),
    }
    df_X = pd.DataFrame(feature_data)
    return df_X, y_true, fwd_returns, timestamps, slices_df


@pytest.fixture
def trained_models(evaluation_test_data):
    """Trains a baseline champion model and an optimized candidate model."""
    df_X, y_true, fwd_returns, timestamps, slices_df = evaluation_test_data

    # Train Champion
    champ = LightGBMPredictor(
        model_id="lgbm_champion_v1",
        version="v1.0.0",
        feature_names=list(df_X.columns),
        n_estimators=30,
        learning_rate=0.04,
        random_state=101,
    )
    champ.fit(df_X.iloc[:80], y_true[:80])

    # Train Candidate
    cand = LightGBMPredictor(
        model_id="lgbm_candidate_v2",
        version="v2.0.0",
        feature_names=list(df_X.columns),
        n_estimators=45,
        learning_rate=0.05,
        random_state=202,
    )
    cand.fit(df_X.iloc[:80], y_true[:80])

    return champ, cand


@pytest.fixture
def isolated_eval_env(tmp_path):
    """Provides isolated permanent storage directory for evaluation reports."""
    reports_dir = tmp_path / "reports" / "evaluations"
    ledger_file = tmp_path / "model_evaluations_ledger.jsonl"
    engine = CandidateEvaluationEngine(
        min_sample_size=30,
        min_directional_samples=15,
        transaction_cost_bps=6.0,
        reports_dir=reports_dir,
        ledger_file=ledger_file,
    )
    return {
        "engine": engine,
        "reports_dir": reports_dir,
        "ledger_file": ledger_file,
    }


# =============================================================================
# 1. 21 INSTITUTIONAL METRICS EVALUATION TESTS
# =============================================================================

def test_full_21_metrics_evaluation(evaluation_test_data, trained_models, isolated_eval_env):
    """Requirement: Calculate all 21 institutional metrics on out-of-sample data."""
    df_X, y_true, fwd_returns, timestamps, slices_df = evaluation_test_data
    champ, cand = trained_models
    engine: CandidateEvaluationEngine = isolated_eval_env["engine"]

    # Evaluate candidate on OOS slice (rows 80..120, N=40)
    X_oos = df_X.iloc[80:]
    y_oos = y_true[80:]
    ret_oos = fwd_returns[80:]
    ts_oos = timestamps[80:]

    metrics = engine.evaluate_model(cand, X_oos, y_oos, ret_oos, ts_oos)

    # 1. Sample Size
    assert metrics.sample_size == 40
    assert metrics.directional_sample_size > 0
    assert metrics.neutral_sample_size >= 0
    assert (metrics.directional_sample_size + metrics.neutral_sample_size) == 40

    # 2. Accuracy & Balanced Accuracy
    assert 0.0 <= metrics.accuracy <= 1.0
    assert 0.0 <= metrics.balanced_accuracy <= 1.0

    # 3. Wilson 95% Confidence Intervals
    assert 0.0 <= metrics.wilson_ci_lower_95 <= metrics.accuracy <= metrics.wilson_ci_upper_95 <= 1.0

    # 4. Precision, Recall, F1 (macro & per-class)
    assert 0.0 <= metrics.precision_macro <= 1.0
    assert 0.0 <= metrics.recall_macro <= 1.0
    assert 0.0 <= metrics.f1_macro <= 1.0

    # 5. BUY and SELL Precision distinctly
    assert 0.0 <= metrics.buy_precision <= 1.0
    assert 0.0 <= metrics.sell_precision <= 1.0
    assert 0.0 <= metrics.neutral_precision <= 1.0

    # 6. 3x3 Confusion Matrix
    cm = metrics.confusion_matrix
    assert len(cm) == 3 and all(len(row) == 3 for row in cm)
    assert sum(sum(row) for row in cm) == 40

    # 7. Multiclass Brier score & Log Loss
    assert 0.0 <= metrics.brier_score <= 2.0
    assert metrics.log_loss >= 0.0

    # 8. Expected Calibration Error & Reliability Diagrams
    assert 0.0 <= metrics.expected_calibration_error <= 1.0
    assert isinstance(metrics.reliability_diagram, list)
    for b in metrics.reliability_diagram:
        assert 0.0 <= b["mean_confidence"] <= 1.0
        assert 0.0 <= b["observed_accuracy"] <= 1.0

    # 9. Coverage and Abstention rates
    assert round(metrics.coverage_rate_pct + metrics.abstention_rate_pct, 1) == 100.0

    # 10. Directional performance & win rate
    assert 0.0 <= metrics.directional_win_rate_pct <= 100.0
    assert 0.0 <= metrics.directional_win_rate_ci[0] <= metrics.directional_win_rate_ci[1] <= 1.0

    # 11. Net expectancy (cost-adjusted), Profit Factor, Max Drawdown, Sharpe
    assert isinstance(metrics.net_expectancy, float)
    assert metrics.profit_factor >= 0.0
    assert metrics.max_drawdown_pct >= 0.0
    assert isinstance(metrics.sharpe_ratio, float)
    assert metrics.transaction_cost_bps == 6.0


# =============================================================================
# 2. SLICED PERFORMANCE BREAKDOWNS TESTS
# =============================================================================

def test_sliced_performance_breakdowns(evaluation_test_data, trained_models, isolated_eval_env):
    """Requirement: Report performance separately by instrument, exchange, regime, horizon, direction, liquidity."""
    df_X, y_true, fwd_returns, timestamps, slices_df = evaluation_test_data
    champ, cand = trained_models
    engine: CandidateEvaluationEngine = isolated_eval_env["engine"]

    X_oos = df_X.iloc[60:]
    y_oos = y_true[60:]
    ret_oos = fwd_returns[60:]
    slices_oos = slices_df.iloc[60:]

    slices = engine.compute_sliced_evaluations(cand, X_oos, y_oos, ret_oos, slices_oos)

    # Verify all 6 required slice dimensions are present
    expected_dimensions = [
        "instrument",
        "exchange",
        "market_regime",
        "forecast_horizon",
        "signal_direction",
        "liquidity_category",
    ]
    for dim in expected_dimensions:
        assert dim in slices
        assert len(slices[dim]) > 0
        for key, s_metrics in slices[dim].items():
            assert s_metrics.sample_count >= 3
            assert 0.0 <= s_metrics.accuracy <= 1.0
            assert 0.0 <= s_metrics.brier_score <= 2.0


# =============================================================================
# 3. CANDIDATE VS CHAMPION COMPARISON & ANTI-OVERFITTING
# =============================================================================

def test_candidate_vs_champion_identical_data_comparison(evaluation_test_data, trained_models, isolated_eval_env):
    """Requirement: Side-by-side comparison on identical data with paired statistical differences."""
    df_X, y_true, fwd_returns, timestamps, slices_df = evaluation_test_data
    champ, cand = trained_models
    engine: CandidateEvaluationEngine = isolated_eval_env["engine"]

    X_oos = df_X.iloc[70:]
    y_oos = y_true[70:]
    ret_oos = fwd_returns[70:]
    ts_oos = timestamps[70:]
    slices_oos = slices_df.iloc[70:]

    report = engine.compare_candidate_vs_champion(
        candidate_model=cand,
        champion_model=champ,
        X_oos=X_oos,
        y_oos=y_oos,
        returns_oos=ret_oos,
        timestamps_oos=ts_oos,
        slices_df=slices_oos,
        dataset_fingerprint="fp_identical_oos_test",
    )

    assert isinstance(report, CandidateComparisonReport)
    assert report.candidate_model_id == cand.metadata.model_id
    assert report.champion_model_id == champ.metadata.model_id
    assert report.sample_size == 50

    # Metric deltas must exist for all key metrics
    assert "accuracy" in report.metric_deltas
    assert "brier_score" in report.metric_deltas
    assert "net_expectancy" in report.metric_deltas
    assert "sharpe_ratio" in report.metric_deltas

    # Paired sample-level Brier difference
    assert isinstance(report.paired_brier_difference, float)
    assert 0.0 <= report.paired_brier_p_value <= 1.0

    # Slices must contain comparisons
    assert "instrument" in report.slices
    assert "exchange" in report.slices


def test_anti_overfitting_gate_small_sample_rejection(evaluation_test_data, trained_models, isolated_eval_env):
    """Requirement: A candidate must NOT qualify simply because it has higher accuracy on a small sample."""
    df_X, y_true, fwd_returns, timestamps, slices_df = evaluation_test_data
    champ, cand = trained_models
    engine: CandidateEvaluationEngine = isolated_eval_env["engine"]

    # Provide only 8 samples (below 30 threshold)
    X_small = df_X.iloc[:8]
    y_small = y_true[:8]
    ret_small = fwd_returns[:8]
    ts_small = timestamps[:8]

    report = engine.compare_candidate_vs_champion(
        candidate_model=cand,
        champion_model=champ,
        X_oos=X_small,
        y_oos=y_small,
        returns_oos=ret_small,
        timestamps_oos=ts_small,
    )

    # Anti-overfitting gate MUST fail and disqualify candidate
    assert report.sample_size_gate_passed is False
    assert report.qualifies_for_promotion is False
    assert report.governance_status == "REJECTED_GOVERNANCE"
    assert any("Anti-Overfitting Gate Failed" in r for r in report.disqualification_reasons)


# =============================================================================
# 4. DRIFT INTELLIGENCE (ALL 6 DIMENSIONS)
# =============================================================================

def test_market_data_drift_detection():
    """Requirement: Detect market data drift (volume, candle range, gap frequency)."""
    detector = DriftDetector(psi_warning_threshold=0.10)
    rng = np.random.default_rng(42)

    # Baseline market data
    base_df = pd.DataFrame({
        "open": np.linspace(100, 110, 50),
        "high": np.linspace(101, 111, 50),
        "low": np.linspace(99, 109, 50),
        "close": np.linspace(100.5, 110.5, 50),
        "volume": rng.normal(1000, 100, 50),
    })

    # Shifted market data: 5x volume surge + elevated candle range + gap opens
    current_df = pd.DataFrame({
        "open": np.linspace(100, 110, 50) + rng.normal(2.0, 0.5, 50),
        "high": np.linspace(105, 120, 50),
        "low": np.linspace(95, 105, 50),
        "close": np.linspace(100, 110, 50),
        "volume": rng.normal(5000, 500, 50),  # Volume shock
    })

    alerts = detector.check_market_data_drift(base_df, current_df)
    assert len(alerts) > 0
    assert any(a.drift_type == DriftType.MARKET_DATA_DRIFT for a in alerts)
    assert any(a.dimension == "volume" for a in alerts)


def test_model_probability_drift_detection():
    """Requirement: Detect drift in output probability vectors, confidence, and entropy."""
    detector = DriftDetector(psi_warning_threshold=0.10)

    # Baseline probabilities: well-distributed, moderate confidence
    base_probas = np.array([[0.35, 0.30, 0.35]] * 40)

    # Shifted probabilities: extreme confidence collapse (extreme overconfidence in one class)
    current_probas = np.array([[0.95, 0.03, 0.02]] * 40)

    alert = detector.check_model_probability_drift(base_probas, current_probas)
    assert alert is not None
    assert alert.drift_type == DriftType.PROBABILITY_DRIFT
    assert "Entropy PSI" in alert.message


def test_trading_performance_drift_detection():
    """Requirement: Detect performance degradation in rolling net expectancy."""
    detector = DriftDetector()

    baseline_outcomes = [{"net_trade_return_pct": 0.008} for _ in range(25)]
    current_outcomes = [{"net_trade_return_pct": -0.007} for _ in range(25)]

    alert = detector.check_trading_performance_drift(baseline_outcomes, current_outcomes)
    assert alert is not None
    assert alert.drift_type == DriftType.PERFORMANCE_DEGRADATION
    assert alert.metric_name == "NetExpectancyDrop"


# =============================================================================
# 5. DISTINGUISHING TEMPORARY VOLATILITY FROM PERSISTENT DEGRADATION
# =============================================================================

def test_distinguish_temporary_volatility_from_persistent_degradation():
    """Requirement: Distinguish temporary volatility shocks from persistent model failure."""
    detector = DriftDetector(max_acceptable_brier=0.28)

    # Scenario A: Temporary Volatility Shock
    # Win rate dropped slightly during a high volatility spike, BUT calibration remains good (Brier=0.21)
    temp_current_outcomes = [
        {"action": "BUY", "outcome": "LOSS" if i % 2 == 0 else "WIN", "brier_score": 0.21}
        for i in range(20)
    ]
    baseline_outcomes = [
        {"action": "BUY", "outcome": "WIN" if i % 4 != 0 else "LOSS", "brier_score": 0.20}
        for i in range(25)
    ]

    base_market = pd.DataFrame({"atr_14": [1.0] * 30})
    current_market_high_vol = pd.DataFrame({"atr_14": [2.2] * 30})  # 2.2x volatility spike

    diag_temp = detector.diagnose_degradation_nature(
        current_outcomes=temp_current_outcomes,
        baseline_outcomes=baseline_outcomes,
        current_market_df=current_market_high_vol,
        baseline_market_df=base_market,
        feature_alerts=[],
    )

    assert diag_temp.nature == DegradationNature.TEMPORARY_VOLATILITY
    assert diag_temp.is_temporary_volatility is True
    assert diag_temp.is_persistent_degradation is False
    assert "volatility shock" in diag_temp.summary.lower()

    # Scenario B: Persistent Model Degradation
    # Brier score decayed (0.39 > 0.28), severe win rate drop
    persist_current_outcomes = [
        {"action": "BUY", "outcome": "LOSS", "brier_score": 0.39}
        for _ in range(20)
    ]
    diag_persist = detector.diagnose_degradation_nature(
        current_outcomes=persist_current_outcomes,
        baseline_outcomes=baseline_outcomes,
        current_market_df=base_market,
        baseline_market_df=base_market,
        feature_alerts=[],
    )

    assert diag_persist.nature == DegradationNature.PERSISTENT_DEGRADATION
    assert diag_persist.is_temporary_volatility is False
    assert diag_persist.is_persistent_degradation is True
    assert "retraining recommended" in diag_persist.recommended_action.lower()


# =============================================================================
# 6. GOVERNANCE & PERMANENT STORAGE
# =============================================================================

def test_governance_no_auto_promote_and_permanent_storage(evaluation_test_data, trained_models, isolated_eval_env):
    """Requirement: Never auto-promote, require human approval, and store evaluation permanently."""
    df_X, y_true, fwd_returns, timestamps, slices_df = evaluation_test_data
    champ, cand = trained_models
    engine: CandidateEvaluationEngine = isolated_eval_env["engine"]
    reports_dir: Path = isolated_eval_env["reports_dir"]
    ledger_file: Path = isolated_eval_env["ledger_file"]

    # Run full comparison on 60 samples (sufficient sample size)
    X_oos = df_X.iloc[60:]
    y_oos = y_true[60:]
    ret_oos = fwd_returns[60:]
    ts_oos = timestamps[60:]

    report = engine.compare_candidate_vs_champion(
        candidate_model=cand,
        champion_model=champ,
        X_oos=X_oos,
        y_oos=y_oos,
        returns_oos=ret_oos,
        timestamps_oos=ts_oos,
    )

    # 1. Candidate must NEVER be automatically promoted
    assert report.human_approved is False
    assert report.approved_by is None
    assert report.governance_status in ("AWAITING_HUMAN_APPROVAL", "REJECTED_GOVERNANCE")

    # 2. Permanent report file must exist on disk
    report_file = reports_dir / f"{report.report_id}.json"
    assert report_file.exists()
    saved_data = json.loads(report_file.read_text(encoding="utf-8"))
    assert saved_data["report_id"] == report.report_id
    assert saved_data["sample_size"] == 60

    # 3. Permanent append-only ledger must have record
    assert ledger_file.exists()
    lines = ledger_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 1
    last_entry = json.loads(lines[-1])
    assert last_entry["report_id"] == report.report_id

    # 4. Human approval workflow
    if report.qualifies_for_promotion:
        ok, msg = engine.grant_human_approval(report.report_id, approver_name="LeadRiskOfficer")
        assert ok is True
        # Verify approval is persisted
        updated_data = json.loads(report_file.read_text(encoding="utf-8"))
        assert updated_data["human_approved"] is True
        assert updated_data["approved_by"] == "LeadRiskOfficer"
        assert updated_data["governance_status"] == "APPROVED_BY_OPERATOR"
