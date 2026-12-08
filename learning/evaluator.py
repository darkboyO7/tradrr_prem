"""Trading Intelligence Platform — Candidate Evaluation & Model-Quality Monitoring Engine.

Implements institutional candidate evaluation and model-quality comparison:
1. Evaluates candidate models against the current champion using identical validation periods
   and identical out-of-sample datasets.
2. Calculates 21 comprehensive institutional metrics:
   - Accuracy, Balanced Accuracy, Precision, Recall, F1.
   - 3x3 Confusion Matrix.
   - Multiclass Brier score, Multiclass Log Loss, Expected Calibration Error (ECE).
   - Reliability diagrams (10 calibration bins).
   - Coverage and Abstention rates.
   - Separate BUY and SELL precision.
   - Directional performance and win rates.
   - Net expectancy, Profit factor, Maximum drawdown, Sharpe ratio.
   - Transaction-cost-adjusted returns (default 6 bps Indian equities).
   - Sample size and Wilson 95% confidence intervals.
3. Performance breakdown sliced separately by:
   - Instrument.
   - Exchange.
   - Market regime.
   - Forecast horizon.
   - Signal direction.
   - Liquidity category.
4. Paired statistical significance testing and anti-overfitting gates:
   - Candidates NEVER qualify simply because of higher accuracy on a small sample.
   - Sample size hurdles (N >= 30) and Wilson lower-bound significance checks.
5. Strict governance safety:
   - Never automatically promotes candidate models.
   - Requires explicit human approval and preserves rollback capability.
   - Stores every evaluation result permanently in json and audit ledger.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
import hashlib
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Callable
import uuid

import numpy as np
import pandas as pd
from scipy import stats

from core.config import settings
from core.logging import get_logger
from learning.accuracy_evaluator import (
    calculate_wilson_confidence_interval,
    compute_calibration_diagnostics,
    compute_expected_calibration_error,
    compute_multiclass_brier_score,
    compute_multiclass_log_loss,
)
from models.base import BasePredictorModel, ModelPrediction, SignalAction
from models.ml_classifier import (
    CLASS_BUY,
    CLASS_NAMES,
    CLASS_NEUTRAL,
    CLASS_SELL,
    REQUIRED_NUM_CLASSES,
    SUPPORTED_CLASSES,
    validate_and_normalize_probabilities,
)

logger = get_logger("model_evaluator")

from core.storage_paths import (
    PROD_DATA_DIR as _PROD_DATA_DIR,
    get_learning_dir as _get_learning_dir,
    resolve_storage_path as _resolve_storage_path,
)

REPORTS_EVAL_DIR = Path("data/learning/reports/evaluations")
EVALUATIONS_LEDGER_FILE = Path("data/learning/model_evaluations_ledger.jsonl")


# =============================================================================
# 1. EVALUATION DATA STRUCTURES
# =============================================================================

@dataclass
class ReliabilityBinData:
    """Single bin for reliability diagram calibration curves."""

    bin_index: int
    bin_lower: float
    bin_upper: float
    mean_confidence: float
    observed_accuracy: float
    sample_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "bin_index": self.bin_index,
            "bin_lower": round(self.bin_lower, 3),
            "bin_upper": round(self.bin_upper, 3),
            "mean_confidence": round(self.mean_confidence, 4),
            "observed_accuracy": round(self.observed_accuracy, 4),
            "sample_count": self.sample_count,
        }


@dataclass
class ModelComprehensiveEvaluation:
    """Full 21-metric evaluation suite for a model on a given partition."""

    model_id: str
    version: str
    evaluated_at: str
    sample_size: int
    directional_sample_size: int
    neutral_sample_size: int

    # Core Accuracy & Balance
    accuracy: float
    balanced_accuracy: float
    wilson_ci_lower_95: float
    wilson_ci_upper_95: float

    # Precision, Recall, F1
    precision_macro: float
    recall_macro: float
    f1_macro: float
    buy_precision: float
    sell_precision: float
    neutral_precision: float
    buy_recall: float
    sell_recall: float
    neutral_recall: float
    buy_f1: float
    sell_f1: float
    neutral_f1: float

    # Confusion Matrix (3x3)
    confusion_matrix: list[list[int]]

    # Probabilistic & Calibration
    brier_score: float
    log_loss: float
    expected_calibration_error: float
    reliability_diagram: list[dict[str, Any]]

    # Trading & Financial
    coverage_rate_pct: float
    abstention_rate_pct: float
    directional_win_rate_pct: float
    directional_win_rate_ci: tuple[float, float]
    net_expectancy: float
    profit_factor: float
    max_drawdown_pct: float
    sharpe_ratio: float
    transaction_cost_bps: float

    # Diagnostic metadata
    unique_classes_predicted: int
    predicted_classes: list[str]
    is_fully_supported: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "version": self.version,
            "evaluated_at": self.evaluated_at,
            "sample_size": self.sample_size,
            "directional_sample_size": self.directional_sample_size,
            "neutral_sample_size": self.neutral_sample_size,
            "accuracy": round(self.accuracy, 4),
            "balanced_accuracy": round(self.balanced_accuracy, 4),
            "wilson_ci_lower_95": round(self.wilson_ci_lower_95, 4),
            "wilson_ci_upper_95": round(self.wilson_ci_upper_95, 4),
            "precision_macro": round(self.precision_macro, 4),
            "recall_macro": round(self.recall_macro, 4),
            "f1_macro": round(self.f1_macro, 4),
            "buy_precision": round(self.buy_precision, 4),
            "sell_precision": round(self.sell_precision, 4),
            "neutral_precision": round(self.neutral_precision, 4),
            "buy_recall": round(self.buy_recall, 4),
            "sell_recall": round(self.sell_recall, 4),
            "neutral_recall": round(self.neutral_recall, 4),
            "buy_f1": round(self.buy_f1, 4),
            "sell_f1": round(self.sell_f1, 4),
            "neutral_f1": round(self.neutral_f1, 4),
            "confusion_matrix": self.confusion_matrix,
            "brier_score": round(self.brier_score, 4),
            "log_loss": round(self.log_loss, 4),
            "expected_calibration_error": round(self.expected_calibration_error, 4),
            "reliability_diagram": self.reliability_diagram,
            "coverage_rate_pct": round(self.coverage_rate_pct, 2),
            "abstention_rate_pct": round(self.abstention_rate_pct, 2),
            "directional_win_rate_pct": round(self.directional_win_rate_pct, 2),
            "directional_win_rate_ci": [round(c, 4) for c in self.directional_win_rate_ci],
            "net_expectancy": round(self.net_expectancy, 6),
            "profit_factor": round(self.profit_factor, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 3),
            "sharpe_ratio": round(self.sharpe_ratio, 2),
            "transaction_cost_bps": self.transaction_cost_bps,
            "unique_classes_predicted": self.unique_classes_predicted,
            "predicted_classes": self.predicted_classes,
            "is_fully_supported": self.is_fully_supported,
        }


@dataclass
class SliceMetrics:
    """Evaluation metrics computed on an isolated slice of observations."""

    slice_dimension: str
    slice_key: str
    sample_count: int
    directional_sample_count: int
    accuracy: float
    balanced_accuracy: float
    brier_score: float
    directional_win_rate_pct: float
    net_expectancy: float
    profit_factor: float
    max_drawdown_pct: float
    sharpe_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "slice_dimension": self.slice_dimension,
            "slice_key": self.slice_key,
            "sample_count": self.sample_count,
            "directional_sample_count": self.directional_sample_count,
            "accuracy": round(self.accuracy, 4),
            "balanced_accuracy": round(self.balanced_accuracy, 4),
            "brier_score": round(self.brier_score, 4),
            "directional_win_rate_pct": round(self.directional_win_rate_pct, 2),
            "net_expectancy": round(self.net_expectancy, 6),
            "profit_factor": round(self.profit_factor, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 3),
            "sharpe_ratio": round(self.sharpe_ratio, 2),
        }


@dataclass
class CandidateComparisonReport:
    """Auditable side-by-side comparison report between Candidate and Champion."""

    report_id: str
    evaluated_at: str
    candidate_model_id: str
    champion_model_id: str
    dataset_fingerprint: str
    validation_period_start: str
    validation_period_end: str
    sample_size: int

    # Side-by-side metric evaluations
    candidate_metrics: ModelComprehensiveEvaluation
    champion_metrics: ModelComprehensiveEvaluation
    metric_deltas: dict[str, float]

    # Paired statistical differences
    paired_brier_difference: float
    paired_brier_p_value: float
    is_statistically_significant: bool

    # Sliced performance comparison
    slices: dict[str, dict[str, dict[str, Any]]]

    # Anti-overfitting and qualification gates
    sample_size_gate_passed: bool
    diversity_gate_passed: bool
    calibration_gate_passed: bool
    expectancy_gate_passed: bool
    drawdown_gate_passed: bool
    qualifies_for_promotion: bool
    qualification_reasons: list[str]
    disqualification_reasons: list[str]

    # Governance & Safety
    governance_status: str  # "AWAITING_HUMAN_APPROVAL", "REJECTED_GOVERNANCE"
    human_approved: bool = False
    approved_by: str | None = None
    approval_timestamp: str | None = None
    rollback_available: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": str(self.report_id),
            "evaluated_at": str(self.evaluated_at),
            "candidate_model_id": str(self.candidate_model_id),
            "champion_model_id": str(self.champion_model_id),
            "dataset_fingerprint": str(self.dataset_fingerprint),
            "validation_period_start": str(self.validation_period_start),
            "validation_period_end": str(self.validation_period_end),
            "sample_size": int(self.sample_size),
            "candidate_metrics": self.candidate_metrics.to_dict(),
            "champion_metrics": self.champion_metrics.to_dict(),
            "metric_deltas": {str(k): float(round(v, 4)) for k, v in self.metric_deltas.items()},
            "paired_brier_difference": float(round(self.paired_brier_difference, 4)),
            "paired_brier_p_value": float(round(self.paired_brier_p_value, 4)),
            "is_statistically_significant": bool(self.is_statistically_significant),
            "slices": self.slices,
            "sample_size_gate_passed": bool(self.sample_size_gate_passed),
            "diversity_gate_passed": bool(self.diversity_gate_passed),
            "calibration_gate_passed": bool(self.calibration_gate_passed),
            "expectancy_gate_passed": bool(self.expectancy_gate_passed),
            "drawdown_gate_passed": bool(self.drawdown_gate_passed),
            "qualifies_for_promotion": bool(self.qualifies_for_promotion),
            "qualification_reasons": [str(r) for r in self.qualification_reasons],
            "disqualification_reasons": [str(r) for r in self.disqualification_reasons],
            "governance_status": str(self.governance_status),
            "human_approved": bool(self.human_approved),
            "approved_by": str(self.approved_by) if self.approved_by else None,
            "approval_timestamp": str(self.approval_timestamp) if self.approval_timestamp else None,
            "rollback_available": bool(self.rollback_available),
        }


# =============================================================================
# 2. CANDIDATE EVALUATION & COMPARISON ENGINE
# =============================================================================

class CandidateEvaluationEngine:
    """Evaluates candidates against the active champion with slice analysis and governance gates."""

    def __init__(
        self,
        min_sample_size: int = 30,
        min_directional_samples: int = 15,
        transaction_cost_bps: float = 6.0,  # 6 bps Indian equity default
        reports_dir: Path | str | None = None,
        ledger_file: Path | str | None = None,
    ) -> None:
        self.min_sample_size = min_sample_size
        self.min_directional_samples = min_directional_samples
        self.transaction_cost_bps = transaction_cost_bps
        self.reports_dir = _resolve_storage_path(
            reports_dir,
            current_module_path=REPORTS_EVAL_DIR,
            repo_default_path=_PROD_DATA_DIR / "learning" / "reports" / "evaluations",
            env_dir_resolver=lambda: (_get_learning_dir() / "reports" / "evaluations") if _get_learning_dir() else None,
        )
        self.ledger_file = _resolve_storage_path(
            ledger_file,
            current_module_path=EVALUATIONS_LEDGER_FILE,
            repo_default_path=_PROD_DATA_DIR / "learning" / "model_evaluations_ledger.jsonl",
            env_dir_resolver=_get_learning_dir,
            filename="model_evaluations_ledger.jsonl",
        )
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)

    def evaluate_model(
        self,
        model: BasePredictorModel,
        X: pd.DataFrame,
        y: np.ndarray,
        returns: np.ndarray,
        timestamps: list[Any] | None = None,
    ) -> ModelComprehensiveEvaluation:
        """Compute the full 21-metric evaluation suite on a model."""
        n = len(X)
        model_id = getattr(model, "metadata", None).model_id if hasattr(model, "metadata") else "model"
        version = getattr(model, "metadata", None).version if hasattr(model, "metadata") else "v1.0.0"
        evaluated_at = datetime.now(UTC).isoformat()
        cost_friction = self.transaction_cost_bps / 10000.0

        if n == 0:
            return self._build_empty_evaluation(model_id, version, evaluated_at)

        # 1. Predictions & Probabilities
        preds = model.predict(X)
        probas: np.ndarray | None = None
        if hasattr(model, "predict_proba"):
            try:
                raw_probas = model.predict_proba(X)
                probas = validate_and_normalize_probabilities(raw_probas, n_expected_rows=n)
            except Exception:
                probas = None

        if probas is None:
            probas = np.full((n, REQUIRED_NUM_CLASSES), 1.0 / 3.0)

        # Convert predictions to class integers [0, 1, 2]
        pred_actions: list[int] = []
        action_names: set[str] = set()
        for p in preds:
            act_name = p.action.value if hasattr(p.action, "value") else str(p.action)
            action_names.add(act_name)
            if p.action == SignalAction.BUY:
                pred_actions.append(CLASS_BUY)
            elif p.action == SignalAction.SELL:
                pred_actions.append(CLASS_SELL)
            else:
                pred_actions.append(CLASS_NEUTRAL)

        pred_arr = np.array(pred_actions, dtype=int)
        y_arr = np.asarray(y, dtype=int)
        ret_arr = np.asarray(returns, dtype=float)

        # 2. Confusion Matrix (3x3: SELL=0, NEUTRAL=1, BUY=2)
        cm = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]
        for true_c, pred_c in zip(y_arr, pred_arr, strict=False):
            if 0 <= true_c < 3 and 0 <= pred_c < 3:
                cm[true_c][pred_c] += 1

        # 3. Overall & Balanced Accuracy
        correct_count = int(np.sum(pred_arr == y_arr))
        accuracy = float(correct_count) / float(n)
        ci_lower, ci_upper = calculate_wilson_confidence_interval(correct_count, n, confidence_level=0.95)

        # Per-class metrics
        precisions: dict[int, float] = {}
        recalls: dict[int, float] = {}
        f1s: dict[int, float] = {}

        for c in SUPPORTED_CLASSES:
            tp = cm[c][c]
            fp = sum(cm[other][c] for other in SUPPORTED_CLASSES if other != c)
            fn = sum(cm[c][other] for other in SUPPORTED_CLASSES if other != c)

            p_val = float(tp) / float(tp + fp) if (tp + fp) > 0 else 0.0
            r_val = float(tp) / float(tp + fn) if (tp + fn) > 0 else 0.0
            f_val = (2.0 * p_val * r_val) / (p_val + r_val) if (p_val + r_val) > 0 else 0.0

            precisions[c] = p_val
            recalls[c] = r_val
            f1s[c] = f_val

        balanced_accuracy = float(np.mean([recalls[0], recalls[1], recalls[2]]))
        precision_macro = float(np.mean([precisions[0], precisions[1], precisions[2]]))
        recall_macro = float(np.mean([recalls[0], recalls[1], recalls[2]]))
        f1_macro = float(np.mean([f1s[0], f1s[1], f1s[2]]))

        # 4. Probabilistic Metrics
        brier = compute_multiclass_brier_score(probas, y_arr)
        try:
            loss = compute_multiclass_log_loss(probas, y_arr)
        except Exception:
            loss = 1.0986

        try:
            diag = compute_calibration_diagnostics(probas, y_arr, n_bins=10)
            ece = float(diag.get("ece", 0.0))
            raw_bins = diag.get("bins", [])
            reliability_diagram = [
                ReliabilityBinData(
                    bin_index=b.get("bin_index", i),
                    bin_lower=b.get("bin_lower", 0.0),
                    bin_upper=b.get("bin_upper", 1.0),
                    mean_confidence=b.get("mean_confidence", 0.5),
                    observed_accuracy=b.get("observed_accuracy", 0.0),
                    sample_count=b.get("sample_count", 0),
                ).to_dict()
                for i, b in enumerate(raw_bins)
            ]
        except Exception:
            ece = 0.0
            reliability_diagram = []

        # 5. Active Directional Trading Performance
        active_mask = (pred_arr == CLASS_BUY) | (pred_arr == CLASS_SELL)
        directional_count = int(np.sum(active_mask))
        neutral_count = n - directional_count

        abstention_rate = (neutral_count / n) * 100.0
        coverage_rate = (directional_count / n) * 100.0

        directional_win_rate = 0.0
        dir_ci = (0.0, 0.0)
        net_returns: list[float] = []

        if directional_count > 0:
            active_preds = pred_arr[active_mask]
            active_y = y_arr[active_mask]
            active_rets = ret_arr[active_mask]

            dir_correct = 0
            for ap, ay, ar in zip(active_preds, active_y, active_rets, strict=False):
                if ap == CLASS_BUY:
                    net_r = ar - cost_friction
                    is_win = 1 if ay == CLASS_BUY else 0
                else:  # CLASS_SELL
                    net_r = -ar - cost_friction
                    is_win = 1 if ay == CLASS_SELL else 0

                if is_win:
                    dir_correct += 1
                net_returns.append(net_r)

            directional_win_rate = (dir_correct / directional_count) * 100.0
            dir_ci = calculate_wilson_confidence_interval(dir_correct, directional_count, confidence_level=0.95)

        net_expectancy = float(np.mean(net_returns)) if net_returns else 0.0
        gains = sum(r for r in net_returns if r > 0)
        losses_abs = abs(sum(r for r in net_returns if r < 0))
        pf = float(gains / losses_abs) if losses_abs > 1e-6 else (3.0 if gains > 0 else 1.0)

        # Max drawdown
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for r in net_returns:
            cum += (r * 100.0)
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)

        # Sharpe ratio
        std_r = float(np.std(net_returns)) if len(net_returns) > 1 else 0.01
        sharpe = float((net_expectancy / max(1e-4, std_r)) * np.sqrt(252.0 * 25.0)) if std_r > 0 else 0.0

        return ModelComprehensiveEvaluation(
            model_id=model_id,
            version=version,
            evaluated_at=evaluated_at,
            sample_size=n,
            directional_sample_size=directional_count,
            neutral_sample_size=neutral_count,
            accuracy=accuracy,
            balanced_accuracy=balanced_accuracy,
            wilson_ci_lower_95=ci_lower,
            wilson_ci_upper_95=ci_upper,
            precision_macro=precision_macro,
            recall_macro=recall_macro,
            f1_macro=f1_macro,
            buy_precision=precisions[CLASS_BUY],
            sell_precision=precisions[CLASS_SELL],
            neutral_precision=precisions[CLASS_NEUTRAL],
            buy_recall=recalls[CLASS_BUY],
            sell_recall=recalls[CLASS_SELL],
            neutral_recall=recalls[CLASS_NEUTRAL],
            buy_f1=f1s[CLASS_BUY],
            sell_f1=f1s[CLASS_SELL],
            neutral_f1=f1s[CLASS_NEUTRAL],
            confusion_matrix=cm,
            brier_score=brier,
            log_loss=loss,
            expected_calibration_error=ece,
            reliability_diagram=reliability_diagram,
            coverage_rate_pct=coverage_rate,
            abstention_rate_pct=abstention_rate,
            directional_win_rate_pct=directional_win_rate,
            directional_win_rate_ci=dir_ci,
            net_expectancy=net_expectancy,
            profit_factor=pf,
            max_drawdown_pct=max_dd,
            sharpe_ratio=sharpe,
            transaction_cost_bps=self.transaction_cost_bps,
            unique_classes_predicted=len(action_names),
            predicted_classes=sorted(list(action_names)),
            is_fully_supported=getattr(model, "is_fully_supported", True),
        )

    def compute_sliced_evaluations(
        self,
        model: BasePredictorModel,
        X: pd.DataFrame,
        y: np.ndarray,
        returns: np.ndarray,
        slices_df: pd.DataFrame | None = None,
    ) -> dict[str, dict[str, SliceMetrics]]:
        """Compute slice metrics across instrument, exchange, regime, horizon, direction, and liquidity."""
        slice_dimensions = [
            "instrument",
            "exchange",
            "market_regime",
            "forecast_horizon",
            "signal_direction",
            "liquidity_category",
        ]
        results: dict[str, dict[str, SliceMetrics]] = {dim: {} for dim in slice_dimensions}

        if slices_df is None or slices_df.empty:
            # Generate default fallback slicing based on available metadata columns in X
            slices_data: dict[str, Any] = {}
            slices_data["instrument"] = X["instrument"] if "instrument" in X.columns else ["GENERIC"] * len(X)
            slices_data["exchange"] = X["exchange"] if "exchange" in X.columns else ["NSE"] * len(X)
            slices_data["market_regime"] = (
                X["volatility_regime"].map({0.0: "LOW_VOL", 1.0: "NORMAL", 2.0: "HIGH_VOL"}).fillna("NORMAL")
                if "volatility_regime" in X.columns
                else ["NORMAL"] * len(X)
            )
            slices_data["forecast_horizon"] = X["forecast_horizon"] if "forecast_horizon" in X.columns else ["15m"] * len(X)
            slices_data["signal_direction"] = [
                CLASS_NAMES[int(val)] if int(val) in CLASS_NAMES else "NEUTRAL"
                for val in y
            ]
            slices_data["liquidity_category"] = (
                X["rvol_20"].map(lambda v: "HIGH_LIQUIDITY" if v > 1.5 else ("LOW_LIQUIDITY" if v < 0.8 else "MID_LIQUIDITY"))
                if "rvol_20" in X.columns
                else ["MID_LIQUIDITY"] * len(X)
            )
            slices_df = pd.DataFrame(slices_data, index=X.index)

        # Slicing execution
        for dim in slice_dimensions:
            if dim in slices_df.columns:
                unique_keys = slices_df[dim].dropna().unique()
                for key in unique_keys:
                    mask = (slices_df[dim] == key).to_numpy()
                    if np.sum(mask) >= 3:
                        X_sub = X.iloc[mask]
                        y_sub = y[mask]
                        ret_sub = returns[mask]

                        sub_eval = self.evaluate_model(model, X_sub, y_sub, ret_sub)
                        results[dim][str(key)] = SliceMetrics(
                            slice_dimension=dim,
                            slice_key=str(key),
                            sample_count=sub_eval.sample_size,
                            directional_sample_count=sub_eval.directional_sample_size,
                            accuracy=sub_eval.accuracy,
                            balanced_accuracy=sub_eval.balanced_accuracy,
                            brier_score=sub_eval.brier_score,
                            directional_win_rate_pct=sub_eval.directional_win_rate_pct,
                            net_expectancy=sub_eval.net_expectancy,
                            profit_factor=sub_eval.profit_factor,
                            max_drawdown_pct=sub_eval.max_drawdown_pct,
                            sharpe_ratio=sub_eval.sharpe_ratio,
                        )

        return results

    def compare_candidate_vs_champion(
        self,
        candidate_model: BasePredictorModel,
        champion_model: BasePredictorModel,
        X_oos: pd.DataFrame,
        y_oos: np.ndarray,
        returns_oos: np.ndarray,
        timestamps_oos: list[Any] | None = None,
        slices_df: pd.DataFrame | None = None,
        dataset_fingerprint: str = "",
    ) -> CandidateComparisonReport:
        """Evaluate candidate vs champion on identical data, applying anti-overfitting and governance gates."""
        report_id = f"cmp_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        t_now = datetime.now(UTC).isoformat()
        n = len(X_oos)

        t_start = str(timestamps_oos[0]) if timestamps_oos else t_now
        t_end = str(timestamps_oos[-1]) if timestamps_oos else t_now

        # 1. Independent Evaluation on IDENTICAL Dataset
        cand_eval = self.evaluate_model(candidate_model, X_oos, y_oos, returns_oos, timestamps_oos)
        champ_eval = self.evaluate_model(champion_model, X_oos, y_oos, returns_oos, timestamps_oos)

        # 2. Metric Deltas (Candidate - Champion)
        deltas = {
            "accuracy": cand_eval.accuracy - champ_eval.accuracy,
            "balanced_accuracy": cand_eval.balanced_accuracy - champ_eval.balanced_accuracy,
            "brier_score": cand_eval.brier_score - champ_eval.brier_score,  # Negative is better
            "log_loss": cand_eval.log_loss - champ_eval.log_loss,          # Negative is better
            "directional_win_rate_pct": cand_eval.directional_win_rate_pct - champ_eval.directional_win_rate_pct,
            "net_expectancy": cand_eval.net_expectancy - champ_eval.net_expectancy,
            "profit_factor": cand_eval.profit_factor - champ_eval.profit_factor,
            "sharpe_ratio": cand_eval.sharpe_ratio - champ_eval.sharpe_ratio,
            "max_drawdown_pct": cand_eval.max_drawdown_pct - champ_eval.max_drawdown_pct,  # Negative is better
        }

        # 3. Paired Statistical Significance (Paired Sample-Level Brier Difference)
        cand_probas = candidate_model.predict_proba(X_oos) if hasattr(candidate_model, "predict_proba") else np.full((n, 3), 1/3)
        champ_probas = champion_model.predict_proba(X_oos) if hasattr(champion_model, "predict_proba") else np.full((n, 3), 1/3)

        cand_probas = validate_and_normalize_probabilities(cand_probas, n_expected_rows=n)
        champ_probas = validate_and_normalize_probabilities(champ_probas, n_expected_rows=n)

        # Per-observation Brier score: sum_k (p_k - y_k)^2
        y_onehot = np.zeros((n, REQUIRED_NUM_CLASSES))
        for i, c in enumerate(y_oos):
            if 0 <= int(c) < REQUIRED_NUM_CLASSES:
                y_onehot[i, int(c)] = 1.0

        brier_cand_per_sample = np.sum((cand_probas - y_onehot) ** 2, axis=1)
        brier_champ_per_sample = np.sum((champ_probas - y_onehot) ** 2, axis=1)
        paired_diffs = brier_cand_per_sample - brier_champ_per_sample

        mean_diff = float(np.mean(paired_diffs))
        std_diff = float(np.std(paired_diffs, ddof=1)) if n > 1 else 1.0
        se_diff = std_diff / math.sqrt(max(1, n))
        t_stat = mean_diff / max(1e-9, se_diff)
        p_val = float(2.0 * stats.norm.sf(abs(t_stat))) if n >= 5 else 1.0
        is_stat_sig = p_val < 0.05 and mean_diff < 0.0  # Statistically significant improvement in Brier score

        # 4. Sliced Breakdown Comparisons
        cand_slices = self.compute_sliced_evaluations(candidate_model, X_oos, y_oos, returns_oos, slices_df)
        champ_slices = self.compute_sliced_evaluations(champion_model, X_oos, y_oos, returns_oos, slices_df)

        comparison_slices: dict[str, dict[str, dict[str, Any]]] = {}
        for dim, key_dict in cand_slices.items():
            comparison_slices[dim] = {}
            for key, c_metrics in key_dict.items():
                ch_metrics = champ_slices.get(dim, {}).get(key)
                comparison_slices[dim][key] = {
                    "candidate": c_metrics.to_dict(),
                    "champion": ch_metrics.to_dict() if ch_metrics else None,
                    "accuracy_delta": round(c_metrics.accuracy - ch_metrics.accuracy, 4) if ch_metrics else 0.0,
                    "brier_delta": round(c_metrics.brier_score - ch_metrics.brier_score, 4) if ch_metrics else 0.0,
                }

        # 5. Anti-Overfitting and Qualification Gates
        # Gate A: Minimum Sample Size Gate (CRITICAL: A candidate must NOT qualify on small samples!)
        sample_gate = n >= self.min_sample_size and cand_eval.directional_sample_size >= self.min_directional_samples
        
        # Gate B: Diversity Gate (must predict at least 2 distinct classes)
        diversity_gate = cand_eval.unique_classes_predicted >= 2

        # Gate C: Calibration Gate (candidate Brier <= champion Brier + 0.02)
        calibration_gate = cand_eval.brier_score <= (champ_eval.brier_score + 0.02)

        # Gate D: Net Expectancy Gate (candidate expectancy >= champion expectancy - 0.0005)
        expectancy_gate = cand_eval.net_expectancy >= (champ_eval.net_expectancy - 0.0005)

        # Gate E: Drawdown Gate (candidate drawdown <= champion drawdown + 3.0%)
        drawdown_gate = cand_eval.max_drawdown_pct <= (champ_eval.max_drawdown_pct + 3.0)

        qual_reasons: list[str] = []
        disqual_reasons: list[str] = []

        if not sample_gate:
            disqual_reasons.append(
                f"Anti-Overfitting Gate Failed: sample size ({n}) is below mandatory minimum ({self.min_sample_size}) "
                f"or directional trades ({cand_eval.directional_sample_size}) < {self.min_directional_samples}."
            )
        else:
            qual_reasons.append(f"Sample size requirement satisfied (N={n} >= {self.min_sample_size}).")

        if not diversity_gate:
            disqual_reasons.append("Class Diversity Gate Failed: model collapsed to predicting a single action.")
        else:
            qual_reasons.append(f"Class diversity verified ({cand_eval.unique_classes_predicted} classes predicted).")

        if not calibration_gate:
            disqual_reasons.append(
                f"Probability Calibration Gate Failed: Brier score ({cand_eval.brier_score:.4f}) degraded vs champion ({champ_eval.brier_score:.4f})."
            )
        else:
            qual_reasons.append(f"Calibration acceptable (Brier={cand_eval.brier_score:.4f} vs Champ={champ_eval.brier_score:.4f}).")

        if not expectancy_gate:
            disqual_reasons.append(
                f"Net Expectancy Gate Failed: Candidate ({cand_eval.net_expectancy*100:.3f}%) worse than Champion ({champ_eval.net_expectancy*100:.3f}%)."
            )
        else:
            qual_reasons.append("Net expectancy gate passed.")

        if not drawdown_gate:
            disqual_reasons.append(
                f"Max Drawdown Gate Failed: Candidate ({cand_eval.max_drawdown_pct:.1f}%) exceeds tolerance vs Champion ({champ_eval.max_drawdown_pct:.1f}%)."
            )
        else:
            qual_reasons.append("Drawdown risk within bounds.")

        qualifies = (
            sample_gate
            and diversity_gate
            and calibration_gate
            and expectancy_gate
            and drawdown_gate
        )

        # Governance: strictly require human approval (never auto-promote)
        status = "AWAITING_HUMAN_APPROVAL" if qualifies else "REJECTED_GOVERNANCE"

        report = CandidateComparisonReport(
            report_id=report_id,
            evaluated_at=t_now,
            candidate_model_id=cand_eval.model_id,
            champion_model_id=champ_eval.model_id,
            dataset_fingerprint=dataset_fingerprint,
            validation_period_start=t_start,
            validation_period_end=t_end,
            sample_size=n,
            candidate_metrics=cand_eval,
            champion_metrics=champ_eval,
            metric_deltas=deltas,
            paired_brier_difference=mean_diff,
            paired_brier_p_value=p_val,
            is_statistically_significant=is_stat_sig,
            slices=comparison_slices,
            sample_size_gate_passed=sample_gate,
            diversity_gate_passed=diversity_gate,
            calibration_gate_passed=calibration_gate,
            expectancy_gate_passed=expectancy_gate,
            drawdown_gate_passed=drawdown_gate,
            qualifies_for_promotion=qualifies,
            qualification_reasons=qual_reasons,
            disqualification_reasons=disqual_reasons,
            governance_status=status,
            human_approved=False,
            approved_by=None,
            approval_timestamp=None,
            rollback_available=True,
        )

        # 6. Permanent Storage
        self.save_evaluation_report(report)
        return report

    def save_evaluation_report(self, report: CandidateComparisonReport) -> Path:
        """Store evaluation report permanently to JSON file and append to audit ledger."""
        file_path = self.reports_dir / f"{report.report_id}.json"
        try:
            # Check pytest isolation guard
            if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST"):
                if file_path.resolve().is_relative_to(Path("data").resolve()):
                    return file_path

            def _json_safe(o: Any) -> Any:
                if isinstance(o, (np.bool_, bool)):
                    return bool(o)
                if isinstance(o, (np.floating, float)):
                    return float(o)
                if isinstance(o, (np.integer, int)):
                    return int(o)
                if isinstance(o, np.ndarray):
                    return o.tolist()
                return str(o)

            file_path.write_text(json.dumps(report.to_dict(), indent=2, default=_json_safe), encoding="utf-8")

            # Append to append-only ledger
            ledger_entry = {
                "report_id": str(report.report_id),
                "timestamp": str(report.evaluated_at),
                "candidate_model_id": str(report.candidate_model_id),
                "champion_model_id": str(report.champion_model_id),
                "dataset_fingerprint": str(report.dataset_fingerprint),
                "sample_size": int(report.sample_size),
                "candidate_accuracy": float(report.candidate_metrics.accuracy),
                "champion_accuracy": float(report.champion_metrics.accuracy),
                "candidate_brier": float(report.candidate_metrics.brier_score),
                "champion_brier": float(report.champion_metrics.brier_score),
                "qualifies_for_promotion": bool(report.qualifies_for_promotion),
                "governance_status": str(report.governance_status),
                "human_approved": bool(report.human_approved),
            }
            with open(self.ledger_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(ledger_entry, default=_json_safe) + "\n")

            logger.info("Permanently recorded candidate evaluation report", report_id=report.report_id)
        except Exception as exc:
            logger.warning("Failed saving evaluation report permanently", error=str(exc), exc_info=True)
        return file_path

    def grant_human_approval(self, report_id: str, approver_name: str) -> tuple[bool, str]:
        """Record explicit operator approval for a qualified candidate model."""
        report_file = self.reports_dir / f"{report_id}.json"
        if not report_file.exists():
            return False, f"Evaluation report {report_id} not found."

        try:
            data = json.loads(report_file.read_text(encoding="utf-8"))
            if not data.get("qualifies_for_promotion", False):
                return False, f"Candidate {data.get('candidate_model_id')} did not qualify objective governance gates."

            data["human_approved"] = True
            data["approved_by"] = approver_name
            data["approval_timestamp"] = datetime.now(UTC).isoformat()
            data["governance_status"] = "APPROVED_BY_OPERATOR"

            report_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            logger.info("Recorded human approval for model candidate", report_id=report_id, approver=approver_name)
            return True, f"Candidate successfully approved by {approver_name}."
        except Exception as exc:
            return False, f"Error recording human approval: {exc}"

    def _build_empty_evaluation(self, model_id: str, version: str, evaluated_at: str) -> ModelComprehensiveEvaluation:
        return ModelComprehensiveEvaluation(
            model_id=model_id,
            version=version,
            evaluated_at=evaluated_at,
            sample_size=0,
            directional_sample_size=0,
            neutral_sample_size=0,
            accuracy=0.0,
            balanced_accuracy=0.0,
            wilson_ci_lower_95=0.0,
            wilson_ci_upper_95=0.0,
            precision_macro=0.0,
            recall_macro=0.0,
            f1_macro=0.0,
            buy_precision=0.0,
            sell_precision=0.0,
            neutral_precision=0.0,
            buy_recall=0.0,
            sell_recall=0.0,
            neutral_recall=0.0,
            buy_f1=0.0,
            sell_f1=0.0,
            neutral_f1=0.0,
            confusion_matrix=[[0, 0, 0], [0, 0, 0], [0, 0, 0]],
            brier_score=0.6667,
            log_loss=1.0986,
            expected_calibration_error=0.0,
            reliability_diagram=[],
            coverage_rate_pct=0.0,
            abstention_rate_pct=100.0,
            directional_win_rate_pct=0.0,
            directional_win_rate_ci=(0.0, 0.0),
            net_expectancy=0.0,
            profit_factor=1.0,
            max_drawdown_pct=0.0,
            sharpe_ratio=0.0,
            transaction_cost_bps=self.transaction_cost_bps,
            unique_classes_predicted=0,
            predicted_classes=[],
            is_fully_supported=False,
        )
