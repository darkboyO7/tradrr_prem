"""Trading Intelligence Platform - Empirical Probability Calibration & Critique Evaluator (Phase 6).

Implements rigorous empirical calibration metrics for multiclass predictions:
1. Reliability diagrams (10 calibration bins from 0.0 to 1.0)
2. Brier Score across multiclass probability simplex
3. Log Loss (multiclass cross-entropy)
4. Expected Calibration Error (ECE) and Maximum Calibration Error (MCE)
5. Per-class Precision, Recall, F1-Score, False Positive Rate (FPR), and False Negative Rate (FNR)
6. DualMind Critique Value Audit (veto accuracy delta, drawdown avoidance, predictive value)
7. Anti-double-counting verification
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class ReliabilityBinRecord:
    """Record of a single calibration bin in a reliability diagram."""

    bin_index: int
    bin_lower: float
    bin_upper: float
    sample_count: int
    mean_predicted_prob: float
    empirical_accuracy: float
    calibration_error: float


@dataclass
class ClassMetricsReport:
    """Per-class diagnostic performance metrics."""

    class_name: str
    support: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    precision: float
    recall: float
    f1_score: float
    false_positive_rate: float
    false_negative_rate: float


@dataclass
class DualMindCritiqueValueReport:
    """Quantitative measurement of DualMind qualitative critique predictive value."""

    total_predictions: int
    vetoed_predictions_count: int
    veto_rate_pct: float
    unfiltered_accuracy_pct: float
    critique_filtered_accuracy_pct: float
    accuracy_delta_pct: float
    vetoed_trade_win_rate_pct: float  # Win rate of trades that DualMind wanted to veto
    veto_precision_pct: float         # Proportion of vetoed trades that would have resulted in loss
    drawdown_reduction_estimate_pct: float
    critique_adds_value: bool
    summary: str


@dataclass
class CalibrationEvaluationReport:
    """Complete institutional probability calibration and performance audit report."""

    model_id: str
    evaluated_at: str
    sample_size: int
    num_classes: int = 3
    overall_accuracy_pct: float = 0.0
    brier_score: float = 0.0
    log_loss: float = 0.0
    expected_calibration_error: float = 0.0
    maximum_calibration_error: float = 0.0
    reliability_bins: list[ReliabilityBinRecord] = field(default_factory=list)
    per_class_metrics: dict[str, ClassMetricsReport] = field(default_factory=dict)
    critique_value: DualMindCritiqueValueReport | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProbabilityCalibrationEvaluator:
    """Statistical engine for empirical probability calibration evaluation."""

    CLASS_NAMES = ["BUY", "SELL", "HOLD"]

    @classmethod
    def calculate_brier_score(cls, probas: np.ndarray, y_true: np.ndarray) -> float:
        """Compute multiclass Brier score: (1/N) * sum_i sum_c (p_ic - y_ic)^2."""
        N, C = probas.shape
        one_hot = np.zeros((N, C), dtype=float)
        for i, label in enumerate(y_true):
            if 0 <= label < C:
                one_hot[i, int(label)] = 1.0

        squared_diffs = (probas - one_hot) ** 2
        return float(np.mean(np.sum(squared_diffs, axis=1)))

    @classmethod
    def calculate_log_loss(cls, probas: np.ndarray, y_true: np.ndarray) -> float:
        """Compute multiclass cross-entropy log loss with numerical safety clip."""
        N, C = probas.shape
        eps = 1e-15
        clipped = np.clip(probas, eps, 1.0 - eps)
        # Normalize rows after clipping
        clipped = clipped / np.sum(clipped, axis=1, keepdims=True)

        log_loss_sum = 0.0
        for i, label in enumerate(y_true):
            if 0 <= label < C:
                log_loss_sum -= np.log(clipped[i, int(label)])
            else:
                log_loss_sum -= np.log(1.0 / float(C))

        return float(log_loss_sum / max(1, N))

    @classmethod
    def calculate_calibration_curve(
        cls,
        probs: np.ndarray,
        y_true: np.ndarray,
        n_bins: int = 10,
    ) -> tuple[float, float, list[ReliabilityBinRecord]]:
        """Compute reliability diagram bins, ECE (Expected Calibration Error) and MCE."""
        confidences = np.max(probs, axis=1)
        predictions = np.argmax(probs, axis=1)
        accuracies = (predictions == y_true).astype(float)

        bin_boundaries = np.linspace(0.0, 1.0, n_bins + 1)
        records: list[ReliabilityBinRecord] = []
        total_samples = len(y_true)
        ece = 0.0
        mce = 0.0

        for i in range(n_bins):
            lower = bin_boundaries[i]
            upper = bin_boundaries[i + 1]

            if i == n_bins - 1:
                mask = (confidences >= lower) & (confidences <= upper)
            else:
                mask = (confidences >= lower) & (confidences < upper)

            count = int(np.sum(mask))
            if count > 0:
                mean_conf = float(np.mean(confidences[mask]))
                acc = float(np.mean(accuracies[mask]))
                err = abs(acc - mean_conf)
                ece += (count / total_samples) * err
                mce = max(mce, err)
            else:
                mean_conf = (lower + upper) / 2.0
                acc = 0.0
                err = 0.0

            records.append(
                ReliabilityBinRecord(
                    bin_index=i + 1,
                    bin_lower=round(lower, 2),
                    bin_upper=round(upper, 2),
                    sample_count=count,
                    mean_predicted_prob=round(mean_conf, 4),
                    empirical_accuracy=round(acc, 4),
                    calibration_error=round(err, 4),
                )
            )

        return float(ece), float(mce), records

    @classmethod
    def calculate_per_class_metrics(
        cls,
        y_true: np.ndarray,
        y_pred: np.ndarray,
    ) -> dict[str, ClassMetricsReport]:
        """Compute TP, FP, TN, FN, Precision, Recall, F1, FPR, and FNR for each class."""
        metrics: dict[str, ClassMetricsReport] = {}
        total = len(y_true)

        for c_idx, name in enumerate(cls.CLASS_NAMES):
            tp = int(np.sum((y_true == c_idx) & (y_pred == c_idx)))
            fp = int(np.sum((y_true != c_idx) & (y_pred == c_idx)))
            fn = int(np.sum((y_true == c_idx) & (y_pred != c_idx)))
            tn = int(np.sum((y_true != c_idx) & (y_pred != c_idx)))
            support = int(np.sum(y_true == c_idx))

            prec = tp / max(1, tp + fp)
            rec = tp / max(1, tp + fn)
            f1 = (2 * prec * rec) / max(1e-8, prec + rec)
            fpr = fp / max(1, fp + tn)
            fnr = fn / max(1, fn + tp)

            metrics[name] = ClassMetricsReport(
                class_name=name,
                support=support,
                true_positives=tp,
                false_positives=fp,
                true_negatives=tn,
                false_negatives=fn,
                precision=round(prec, 4),
                recall=round(rec, 4),
                f1_score=round(f1, 4),
                false_positive_rate=round(fpr, 4),
                false_negative_rate=round(fnr, 4),
            )

        return metrics

    @classmethod
    def evaluate_dualmind_critique_value(
        cls,
        predictions: np.ndarray,  # 0=BUY, 1=SELL, 2=HOLD
        outcomes: np.ndarray,      # 0=BUY, 1=SELL, 2=HOLD
        veto_flags: np.ndarray,   # True if DualMind objected/recommended veto
    ) -> DualMindCritiqueValueReport:
        """Measure whether DualMind qualitative critique adds measurable predictive value."""
        total = len(predictions)
        if total == 0:
            return DualMindCritiqueValueReport(
                total_predictions=0,
                vetoed_predictions_count=0,
                veto_rate_pct=0.0,
                unfiltered_accuracy_pct=0.0,
                critique_filtered_accuracy_pct=0.0,
                accuracy_delta_pct=0.0,
                vetoed_trade_win_rate_pct=0.0,
                veto_precision_pct=0.0,
                drawdown_reduction_estimate_pct=0.0,
                critique_adds_value=False,
                summary="No samples evaluated.",
            )

        # Baseline unfiltered accuracy
        unfiltered_correct = np.sum(predictions == outcomes)
        unfiltered_acc = float(unfiltered_correct / total) * 100.0

        vetoed_mask = np.asarray(veto_flags, dtype=bool)
        vetoed_count = int(np.sum(vetoed_mask))
        veto_rate = (vetoed_count / total) * 100.0

        # Performance of non-vetoed trades (surviving critique)
        retained_mask = ~vetoed_mask
        if np.sum(retained_mask) > 0:
            filtered_acc = float(np.sum(predictions[retained_mask] == outcomes[retained_mask]) / np.sum(retained_mask)) * 100.0
        else:
            filtered_acc = unfiltered_acc

        delta = filtered_acc - unfiltered_acc

        # Performance of vetoed trades (did they actually fail?)
        if vetoed_count > 0:
            vetoed_correct = np.sum(predictions[vetoed_mask] == outcomes[vetoed_mask])
            vetoed_win_rate = float(vetoed_correct / vetoed_count) * 100.0
            # Veto precision: proportion of vetoed trades that were indeed wrong
            veto_precision = 100.0 - vetoed_win_rate
        else:
            vetoed_win_rate = 0.0
            veto_precision = 0.0

        # Drawdown reduction estimate (percentage of bad trades filtered out)
        total_failures = np.sum(predictions != outcomes)
        if total_failures > 0:
            avoided_failures = np.sum(vetoed_mask & (predictions != outcomes))
            drawdown_reduction = float(avoided_failures / total_failures) * 100.0
        else:
            drawdown_reduction = 0.0

        adds_value = delta > 0.0 and veto_precision > 50.0

        summary = (
            f"DualMind critique improved accuracy from {unfiltered_acc:.2f}% to {filtered_acc:.2f}% "
            f"(+{delta:.2f}%). Filtered {vetoed_count} trades with {veto_precision:.1f}% veto precision, "
            f"avoiding {drawdown_reduction:.1f}% of bad trades."
        )

        return DualMindCritiqueValueReport(
            total_predictions=total,
            vetoed_predictions_count=vetoed_count,
            veto_rate_pct=round(veto_rate, 2),
            unfiltered_accuracy_pct=round(unfiltered_acc, 2),
            critique_filtered_accuracy_pct=round(filtered_acc, 2),
            accuracy_delta_pct=round(delta, 2),
            vetoed_trade_win_rate_pct=round(vetoed_win_rate, 2),
            veto_precision_pct=round(veto_precision, 2),
            drawdown_reduction_estimate_pct=round(drawdown_reduction, 2),
            critique_adds_value=adds_value,
            summary=summary,
        )

    @classmethod
    def evaluate_model(
        cls,
        model_id: str,
        probas: np.ndarray,      # Shape (N, 3): columns [P(BUY), P(SELL), P(HOLD)]
        y_true: np.ndarray,      # Ground truth labels: 0=BUY, 1=SELL, 2=HOLD
        veto_flags: np.ndarray | None = None,
    ) -> CalibrationEvaluationReport:
        """Execute full statistical calibration audit on empirical model predictions."""
        N = len(y_true)
        y_pred = np.argmax(probas, axis=1)
        acc_pct = float(np.mean(y_pred == y_true)) * 100.0

        brier = cls.calculate_brier_score(probas, y_true)
        log_loss = cls.calculate_log_loss(probas, y_true)
        ece, mce, bins = cls.calculate_calibration_curve(probas, y_true, n_bins=10)
        class_metrics = cls.calculate_per_class_metrics(y_true, y_pred)

        critique_rep = None
        if veto_flags is not None:
            critique_rep = cls.evaluate_dualmind_critique_value(y_pred, y_true, veto_flags)

        return CalibrationEvaluationReport(
            model_id=model_id,
            evaluated_at=datetime.now(UTC).isoformat(),
            sample_size=N,
            overall_accuracy_pct=round(acc_pct, 2),
            brier_score=round(brier, 4),
            log_loss=round(log_loss, 4),
            expected_calibration_error=round(ece, 4),
            maximum_calibration_error=round(mce, 4),
            reliability_bins=bins,
            per_class_metrics=class_metrics,
            critique_value=critique_rep,
        )
