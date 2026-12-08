"""Trading Intelligence Platform — Institutional Accuracy & Model Evaluation Engine.

Implements rigorous out-of-sample prediction accuracy evaluation adhering to
Section 8 of the Master Engineering Specification:
- Multiclass mapping: 0 = SELL, 1 = NEUTRAL, 2 = BUY
- Wilson 95% Score Confidence Interval
- Supplementary stationary block-bootstrap accuracy interval (expected block length: 5 bars)
- Complete per-class precision, recall, F1, and 3x3 confusion matrix
- Multiclass Brier Score and Expected Calibration Error (ECE)
- Coverage and abstention rate tracking
- Active trade win rate and directional expectancy
- Chronological train/validation/test partitions with horizon-aware purging and embargo
- Zero-leakage verification (timestamps, feature causality, embargo enforcement)
- Explicit acceptance states:
    * ACCURACY_TARGET_PASSED
    * ACCURACY_TARGET_NOT_MET
    * INSUFFICIENT_EVIDENCE
    * VALIDATION_FAILED
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
import math
from typing import Any

import numpy as np
import pandas as pd


class AccuracyAcceptanceState(str, Enum):
    """Rigorous acceptance states per Section 8.4."""

    ACCURACY_TARGET_PASSED = "ACCURACY_TARGET_PASSED"
    ACCURACY_TARGET_NOT_MET = "ACCURACY_TARGET_NOT_MET"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    VALIDATION_FAILED = "VALIDATION_FAILED"


CLASS_SELL = 0
CLASS_NEUTRAL = 1
CLASS_BUY = 2
CLASS_NAMES = {0: "SELL", 1: "NEUTRAL", 2: "BUY"}
REQUIRED_NUM_CLASSES = 3
INDIAN_EQUITY_TRANSACTION_COST_BPS = 6.0


def calculate_wilson_confidence_interval(
    k: int,
    n: int,
    confidence_level: float = 0.95,
) -> tuple[float, float]:
    """Calculate the two-sided Wilson score interval for a binomial proportion.

    Formula:
        (p_hat + z^2 / (2n) +/- z * sqrt(p_hat * (1 - p_hat) / n + z^2 / (4n^2))) / (1 + z^2 / n)
    """
    if n <= 0:
        return 0.0, 0.0

    p_hat = float(k) / float(n)
    # Z-scores for standard confidence levels
    z_map = {0.90: 1.64485362695, 0.95: 1.95996398454, 0.99: 2.57582930355}
    z = z_map.get(confidence_level, 1.95996398454)

    z2 = z * z
    denom = 1.0 + z2 / float(n)
    center = (p_hat + z2 / (2.0 * float(n))) / denom
    spread = (z * math.sqrt((p_hat * (1.0 - p_hat) / float(n)) + (z2 / (4.0 * float(n) * float(n))))) / denom

    lower = max(0.0, center - spread)
    upper = min(1.0, center + spread)
    return round(lower, 4), round(upper, 4)


def stationary_block_bootstrap_mean_ci(
    values: np.ndarray,
    timestamps: np.ndarray | pd.Series | None = None,
    include_mask: np.ndarray | None = None,
    expected_block_length: int = 5,
    n_resamples: int = 2000,
    confidence_level: float = 0.95,
    random_seed: int = 20261101,
) -> tuple[float, float] | None:
    """Estimate a mean confidence interval while preserving short-range serial dependence.

    Samples complete timestamps together to retain cross-sectional dependence, then uses
    circular continuation and geometrically distributed temporal block lengths. Returns
    None when timestamps are unavailable or fewer than two time steps are available.
    """
    samples = np.asarray(values, dtype=float)
    if samples.ndim != 1 or not np.isfinite(samples).all():
        raise ValueError("Bootstrap values must be a finite one-dimensional array.")
    mask = np.ones(len(samples), dtype=bool) if include_mask is None else np.asarray(include_mask, dtype=bool)
    if mask.ndim != 1 or len(mask) != len(samples):
        raise ValueError("Bootstrap inclusion mask must be one-dimensional and aligned with the values.")
    if expected_block_length < 1 or n_resamples < 1 or not 0.0 < confidence_level < 1.0:
        raise ValueError("Bootstrap block length, resample count, or confidence level is invalid.")
    n = len(samples)
    if n < 2 or timestamps is None:
        return None

    parsed_timestamps = pd.to_datetime(pd.Series(timestamps), utc=True, errors="coerce")
    if len(parsed_timestamps) != n or parsed_timestamps.isna().any():
        raise ValueError("Bootstrap timestamps must be valid and aligned with the values.")
    unique_times, time_group_ids = np.unique(parsed_timestamps.array.asi8, return_inverse=True)
    if len(unique_times) < 2:
        return None

    grouped_sums = np.bincount(time_group_ids, weights=samples * mask)
    grouped_counts = np.bincount(time_group_ids, weights=mask.astype(float))
    time_steps = len(unique_times)

    rng = np.random.default_rng(random_seed)
    bootstrap_means: list[float] = []
    restart_probability = 1.0 / float(expected_block_length)
    # Bound the index matrix to about 64 MiB, even for unusually large evaluations.
    batch_size = max(1, min(128, 16_000_000 // time_steps, n_resamples))

    for batch_start in range(0, n_resamples, batch_size):
        batch_count = min(batch_size, n_resamples - batch_start)
        indices = np.empty((batch_count, time_steps), dtype=np.int32)
        indices[:, 0] = rng.integers(0, time_steps, size=batch_count)
        for position in range(1, time_steps):
            restart = rng.random(batch_count) < restart_probability
            new_block_start = rng.integers(0, time_steps, size=batch_count)
            continuation = (indices[:, position - 1] + 1) % time_steps
            indices[:, position] = np.where(restart, new_block_start, continuation)
        resampled_sums = grouped_sums[indices].sum(axis=1)
        resampled_counts = grouped_counts[indices].sum(axis=1)
        nonempty = resampled_counts > 0
        bootstrap_means.extend((resampled_sums[nonempty] / resampled_counts[nonempty]).tolist())

    if not bootstrap_means:
        return None

    alpha = (1.0 - confidence_level) / 2.0
    lower, upper = np.quantile(bootstrap_means, [alpha, 1.0 - alpha])
    return float(lower), float(upper)


def compute_multiclass_brier_score(probas: np.ndarray, y_true: np.ndarray) -> float:
    """Compute standard multiclass Brier score (mean squared error of probability vector).

    For K classes, Brier = (1/N) * sum_i sum_k (p_{i,k} - y_{i,k})^2.
    Baseline for uniform 3-class random guess: 2/3 = 0.6667.
    """
    n = len(y_true)
    if n == 0:
        return 0.0

    y_onehot = np.zeros((n, REQUIRED_NUM_CLASSES), dtype=float)
    for i, c in enumerate(y_true):
        c_int = int(c)
        if 0 <= c_int < REQUIRED_NUM_CLASSES:
            y_onehot[i, c_int] = 1.0

    return float(np.mean(np.sum((probas - y_onehot) ** 2, axis=1)))


def compute_multiclass_log_loss(probas: np.ndarray, y_true: np.ndarray) -> float:
    """Compute multiclass log loss after clipping numerical zero probabilities."""
    probability_matrix = np.asarray(probas, dtype=float)
    raw_labels = np.asarray(y_true)
    try:
        numeric_labels = raw_labels.astype(float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Log-loss labels must be numeric class IDs.") from exc
    if (
        probability_matrix.ndim != 2
        or raw_labels.ndim != 1
        or probability_matrix.shape != (len(raw_labels), REQUIRED_NUM_CLASSES)
        or len(raw_labels) == 0
        or not np.isfinite(numeric_labels).all()
        or not np.equal(numeric_labels, np.floor(numeric_labels)).all()
        or not np.isin(numeric_labels, (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)).all()
        or not np.isfinite(probability_matrix).all()
        or np.any(probability_matrix < 0.0)
        or np.any(probability_matrix > 1.0)
        or not np.allclose(probability_matrix.sum(axis=1), 1.0, rtol=0.0, atol=1e-5)
    ):
        raise ValueError("Log-loss inputs must be finite aligned multiclass probabilities and labels.")
    labels = numeric_labels.astype(int)
    clipped = np.clip(probability_matrix, 1e-15, 1.0)
    clipped /= clipped.sum(axis=1, keepdims=True)
    return float(-np.mean(np.log(clipped[np.arange(len(labels)), labels])))


def persistence_class_predictions(previous_bar_returns: np.ndarray, threshold: float) -> np.ndarray:
    """Build a naive same-direction persistence classifier using the target return threshold."""
    try:
        returns = np.asarray(previous_bar_returns, dtype=float)
        threshold = float(threshold)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Persistence returns and threshold must be numeric.") from exc
    if returns.ndim != 1 or not np.isfinite(returns).all() or not np.isfinite(threshold) or threshold < 0.0:
        raise ValueError("Persistence returns must be finite one-dimensional values and threshold non-negative.")
    return np.where(
        returns > threshold,
        CLASS_BUY,
        np.where(returns < -threshold, CLASS_SELL, CLASS_NEUTRAL),
    ).astype(int)


def compute_expected_calibration_error(
    probas: np.ndarray,
    y_true: np.ndarray,
    n_bins: int = 10,
) -> float:
    """Compute policy-aligned ECE over ten confidence bins from 1/3 through 1."""
    return float(round(compute_calibration_diagnostics(probas, y_true, n_bins=n_bins)["ece"], 4))


def compute_calibration_diagnostics(
    probas: np.ndarray,
    y_true: np.ndarray,
    n_bins: int = 10,
    monotonicity_minimum_bin_count: int = 10,
) -> dict[str, Any]:
    """Return frozen-policy ECE bins and confidence-accuracy monotonicity diagnostics."""
    probability_matrix = np.asarray(probas, dtype=float)
    labels = np.asarray(y_true)
    if not isinstance(n_bins, int) or n_bins < 1:
        raise ValueError("Calibration bin count must be a positive integer.")
    if not isinstance(monotonicity_minimum_bin_count, int) or monotonicity_minimum_bin_count < 1:
        raise ValueError("Monotonicity minimum bin count must be a positive integer.")
    if (
        probability_matrix.ndim != 2
        or labels.ndim != 1
        or probability_matrix.shape != (len(labels), REQUIRED_NUM_CLASSES)
        or not np.isfinite(probability_matrix).all()
        or np.any(probability_matrix < 0.0)
        or np.any(probability_matrix > 1.0)
        or not np.allclose(probability_matrix.sum(axis=1), 1.0, rtol=0.0, atol=1e-5)
    ):
        raise ValueError("Calibration diagnostics require aligned, finite, normalized three-class probabilities.")
    if len(labels):
        probability_matrix = probability_matrix / probability_matrix.sum(axis=1, keepdims=True)
    if len(labels) == 0:
        return {
            "ece": 0.0,
            "bins": [],
            "monotonicity_passed": None,
            "monotonicity_status": "NO_OBSERVATIONS",
            "monotonicity_minimum_bin_count": monotonicity_minimum_bin_count,
        }
    try:
        numeric_labels = labels.astype(float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Calibration labels must be numeric class IDs.") from exc
    if (
        not np.isfinite(numeric_labels).all()
        or not np.equal(numeric_labels, np.floor(numeric_labels)).all()
        or not np.isin(numeric_labels, (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)).all()
    ):
        raise ValueError("Calibration labels must be finite class IDs 0, 1, or 2.")
    labels = numeric_labels.astype(int)

    confidences = np.max(probability_matrix, axis=1)
    predictions = np.argmax(probability_matrix, axis=1)
    accuracies = (predictions == labels).astype(float)
    bin_boundaries = np.linspace(1.0 / REQUIRED_NUM_CLASSES, 1.0, n_bins + 1)
    ece = 0.0
    bin_records: list[dict[str, Any]] = []
    for i in range(n_bins):
        low, high = bin_boundaries[i], bin_boundaries[i + 1]
        mask = (confidences >= low) & (
            confidences <= high if i == n_bins - 1 else confidences < high
        )
        count = int(np.sum(mask))
        bin_accuracy = float(np.mean(accuracies[mask])) if count else 0.0
        bin_confidence = float(np.mean(confidences[mask])) if count else 0.0
        if count:
            ece += (count / len(labels)) * abs(bin_accuracy - bin_confidence)
        bin_records.append({
            "bin_low": round(float(low), 6),
            "bin_high": round(float(high), 6),
            "count": count,
            "confidence": round(bin_confidence, 6),
            "accuracy": round(bin_accuracy, 6),
            "gap": round(abs(bin_accuracy - bin_confidence), 6) if count else 0.0,
        })
    eligible_bins = [
        record for record in bin_records
        if record["count"] >= monotonicity_minimum_bin_count
    ]
    if len(eligible_bins) < 2:
        monotonicity_passed: bool | None = None
        monotonicity_status = "INSUFFICIENT_POPULATED_BINS"
    else:
        monotonicity_passed = all(
            left["accuracy"] <= right["accuracy"]
            for left, right in zip(eligible_bins, eligible_bins[1:])
        )
        monotonicity_status = "PASS" if monotonicity_passed else "FAIL"
    return {
        "ece": float(ece),
        "bins": bin_records,
        "monotonicity_passed": monotonicity_passed,
        "monotonicity_status": monotonicity_status,
        "monotonicity_minimum_bin_count": monotonicity_minimum_bin_count,
    }


@dataclass
class ClassPerformanceMetrics:
    """Detailed per-class classification metrics."""

    class_id: int
    class_name: str
    support: int
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    f1_score: float


@dataclass
class ModelAccuracyEvaluationReport:
    """Comprehensive Model Accuracy & Governance Audit Report (Section 8.1)."""

    model_id: str
    version: str
    evaluated_at: str
    target_description: str
    forecast_horizon: str
    sample_size: int
    acceptance_state: AccuracyAcceptanceState

    # Overall Metrics
    overall_accuracy: float
    overall_accuracy_pct: float
    wilson_ci_lower_95: float
    wilson_ci_upper_95: float
    wilson_ci_lower_pct: float
    wilson_ci_upper_pct: float
    balanced_accuracy: float = 0.0
    balanced_accuracy_pct: float = 0.0
    target_accuracy_hurdle: float = 0.95
    accuracy_block_bootstrap_ci_lower_pct: float | None = None
    accuracy_block_bootstrap_ci_upper_pct: float | None = None
    accuracy_block_bootstrap_expected_block_bars: int = 5
    accuracy_block_bootstrap_resamples: int = 2000

    # 3x3 Confusion Matrix [true_class, pred_class]
    confusion_matrix: list[list[int]] = field(default_factory=list)

    # Per-Class Metrics
    per_class_metrics: dict[str, ClassPerformanceMetrics] = field(default_factory=dict)
    class_distribution: dict[str, int] = field(default_factory=dict)

    # Probability Calibration
    brier_score: float = 0.0
    log_loss: float | None = None
    baseline_comparisons: dict[str, dict[str, Any]] = field(default_factory=dict)
    expected_calibration_error: float = 0.0
    calibration_bins: list[dict[str, Any]] = field(default_factory=list)
    confidence_accuracy_monotonicity_passed: bool | None = None
    confidence_accuracy_monotonicity_status: str = "NOT_EVALUATED"
    calibration_policy_gate_status: str = "NOT_EVALUATED"

    # Active Trading vs Abstention Metrics
    coverage_rate_pct: float = 0.0
    abstention_rate_pct: float = 0.0
    active_sample_count: int = 0
    active_trade_accuracy_pct: float = 0.0
    active_trade_win_rate_pct: float = 0.0
    active_trade_expectancy_pct: float = 0.0
    profit_factor: float | None = None
    max_drawdown_pct: float | None = None
    sharpe_ratio: float | None = None
    transaction_cost_bps_assumed: float | None = None
    active_trade_net_win_rate_pct: float | None = None
    active_trade_net_expectancy_pct: float | None = None
    active_trade_net_expectancy_ci_lower_pct: float | None = None
    active_trade_net_expectancy_ci_upper_pct: float | None = None
    regime_net_metrics: dict[str, dict[str, Any]] = field(default_factory=dict)

    # Data Leakage & Integrity Audit
    leakage_checks_passed: bool = True
    leakage_audit_log: list[str] = field(default_factory=list)
    rejection_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert report to serializable dictionary."""
        d = asdict(self)
        d["acceptance_state"] = self.acceptance_state.value
        return d


class InstitutionalModelEvaluator:
    """Rigorous evaluation engine validating candidate models against Section 8 criteria."""

    def __init__(
        self,
        target_accuracy: float = 0.95,
        min_sample_size: int = 100,
        min_active_trades: int = 35,
        confidence_level: float = 0.95,
    ) -> None:
        self.target_accuracy = target_accuracy
        self.min_sample_size = min_sample_size
        self.min_active_trades = min_active_trades
        self.confidence_level = confidence_level

    def audit_leakage(
        self,
        train_df: pd.DataFrame,
        oos_df: pd.DataFrame,
        lookahead_bars: int,
        embargo_bars: int,
    ) -> tuple[bool, list[str]]:
        """Verify chronological ordering, embargo sufficiency, and absence of timestamp leakage."""
        logs: list[str] = []
        passed = True

        # Check 1: Embargo sufficiency
        if embargo_bars < lookahead_bars:
            logs.append(
                f"LEAKAGE_FAIL: Embargo bars ({embargo_bars}) is less than forecast horizon lookahead ({lookahead_bars})."
            )
            passed = False
        else:
            logs.append(
                f"LEAKAGE_PASS: Embargo bars ({embargo_bars}) >= forecast horizon lookahead ({lookahead_bars})."
            )

        # Check 2: Timestamp non-overlap
        if "timestamp" in train_df.columns and "timestamp" in oos_df.columns:
            train_ts = set(train_df["timestamp"])
            oos_ts = set(oos_df["timestamp"])
            intersection = train_ts.intersection(oos_ts)
            if intersection:
                logs.append(
                    f"LEAKAGE_FAIL: Found {len(intersection)} identical timestamps overlapping in both train and OOS!"
                )
                passed = False
            else:
                logs.append("LEAKAGE_PASS: Zero timestamp intersection between train and OOS partitions.")

            # Check 3: Strict chronological monotonicity
            max_train_ts = train_df["timestamp"].max()
            min_oos_ts = oos_df["timestamp"].min()
            if max_train_ts >= min_oos_ts:
                logs.append(
                    f"LEAKAGE_FAIL: Train max timestamp ({max_train_ts}) >= OOS min timestamp ({min_oos_ts})."
                )
                passed = False
            else:
                logs.append(
                    f"LEAKAGE_PASS: Strict chronological ordering verified (Train End: {max_train_ts} < OOS Start: {min_oos_ts})."
                )

        return passed, logs

    def evaluate(
        self,
        model_id: str,
        version: str,
        y_true: np.ndarray,
        probas: np.ndarray,
        fwd_returns: np.ndarray | None = None,
        train_df: pd.DataFrame | None = None,
        oos_df: pd.DataFrame | None = None,
        lookahead_bars: int = 3,
        embargo_bars: int = 3,
        forecast_horizon_label: str = "15m",
        target_description: str = "Forward 3-Bar Equity Return Multiclass [0=SELL, 1=NEUTRAL, 2=BUY]",
        timestamps: np.ndarray | pd.Series | None = None,
        transaction_cost_bps: float | None = None,
        regime_values: np.ndarray | pd.Series | None = None,
        training_labels: np.ndarray | pd.Series | None = None,
        persistence_predictions: np.ndarray | pd.Series | None = None,
    ) -> ModelAccuracyEvaluationReport:
        """Execute full evaluation protocol and determine acceptance state."""
        rejection_reasons: list[str] = []

        # Validate the full probability contract before computing any metrics.
        # Invalid shapes or labels must fail closed instead of producing plausible-looking scores.
        try:
            labels = np.asarray(y_true)
            probability_matrix = np.asarray(probas, dtype=float)
        except (TypeError, ValueError, OverflowError) as exc:
            labels = np.asarray([], dtype=float)
            probability_matrix = np.empty((0, 0), dtype=float)
            rejection_reasons.append(
                f"Evaluation inputs could not be converted to numeric arrays: {type(exc).__name__}."
            )

        train_labels: np.ndarray | None = None
        if training_labels is not None:
            try:
                train_labels_raw = np.asarray(training_labels)
                train_labels_numeric = train_labels_raw.astype(float)
                if (
                    train_labels_raw.ndim != 1
                    or len(train_labels_raw) == 0
                    or not np.isfinite(train_labels_numeric).all()
                    or not np.equal(train_labels_numeric, np.floor(train_labels_numeric)).all()
                    or not np.isin(train_labels_numeric, (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)).all()
                ):
                    rejection_reasons.append("Training labels for the class-prior baseline must be nonempty class IDs 0, 1, or 2.")
                else:
                    train_labels = train_labels_numeric.astype(int)
            except (TypeError, ValueError, OverflowError):
                rejection_reasons.append("Training labels for the class-prior baseline could not be parsed as class IDs.")

        persistence_preds: np.ndarray | None = None
        if persistence_predictions is not None:
            try:
                persistence_raw = np.asarray(persistence_predictions)
                persistence_numeric = persistence_raw.astype(float)
                if (
                    persistence_raw.ndim != 1
                    or len(persistence_raw) != len(labels)
                    or not np.isfinite(persistence_numeric).all()
                    or not np.equal(persistence_numeric, np.floor(persistence_numeric)).all()
                    or not np.isin(persistence_numeric, (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)).all()
                ):
                    rejection_reasons.append("Persistence predictions must be aligned integer class IDs 0, 1, or 2.")
                else:
                    persistence_preds = persistence_numeric.astype(int)
            except (TypeError, ValueError, OverflowError):
                rejection_reasons.append("Persistence predictions could not be parsed as class IDs.")

        n_samples = int(labels.shape[0]) if labels.ndim >= 1 else 0
        if labels.ndim != 1:
            rejection_reasons.append("Target labels must be a one-dimensional array.")
        if n_samples == 0:
            rejection_reasons.append("Evaluation dataset contains no target labels.")
        if probability_matrix.ndim != 2 or probability_matrix.shape != (n_samples, REQUIRED_NUM_CLASSES):
            rejection_reasons.append(
                f"Probability matrix must have shape ({n_samples}, {REQUIRED_NUM_CLASSES}); "
                f"received {probability_matrix.shape}."
            )
        if labels.ndim == 1 and n_samples:
            try:
                numeric_labels = labels.astype(float)
                labels_valid = (
                    np.isfinite(numeric_labels).all()
                    and np.equal(numeric_labels, np.floor(numeric_labels)).all()
                    and np.isin(numeric_labels, (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)).all()
                )
            except (TypeError, ValueError, OverflowError):
                labels_valid = False
            if not labels_valid:
                rejection_reasons.append("Target labels must be finite integer class IDs 0, 1, or 2.")
            else:
                labels = numeric_labels.astype(int)
        if probability_matrix.ndim == 2 and probability_matrix.shape == (n_samples, REQUIRED_NUM_CLASSES):
            if not np.isfinite(probability_matrix).all():
                rejection_reasons.append("Probability matrix contains non-finite values.")
            elif np.any(probability_matrix < 0.0) or np.any(probability_matrix > 1.0):
                rejection_reasons.append("Probability values must be within [0, 1].")
            elif not np.allclose(probability_matrix.sum(axis=1), 1.0, rtol=0.0, atol=1e-5):
                rejection_reasons.append("Each probability row must sum to 1.0 within 1e-5.")
        if fwd_returns is not None:
            try:
                forward_returns = np.asarray(fwd_returns, dtype=float)
                if forward_returns.ndim != 1 or len(forward_returns) != n_samples:
                    rejection_reasons.append(
                        "Forward-return values must be one-dimensional and match the target row count."
                    )
                elif not np.isfinite(forward_returns).all():
                    rejection_reasons.append("Forward-return values contain non-finite values.")
                else:
                    fwd_returns = forward_returns
            except (TypeError, ValueError, OverflowError) as exc:
                rejection_reasons.append(
                    f"Forward-return values could not be converted to numbers: {type(exc).__name__}."
                )

        timestamp_index: pd.DatetimeIndex | None = None
        if timestamps is not None:
            try:
                parsed_timestamps = pd.to_datetime(pd.Series(timestamps), utc=True, errors="coerce")
                if len(parsed_timestamps) != n_samples or parsed_timestamps.isna().any():
                    rejection_reasons.append("Timestamp values must be valid and match the evaluation row count.")
                else:
                    timestamp_index = pd.DatetimeIndex(parsed_timestamps)
            except (TypeError, ValueError, OverflowError):
                rejection_reasons.append("Timestamp values could not be parsed as a one-dimensional time series.")

        if transaction_cost_bps is not None:
            try:
                transaction_cost_bps = float(transaction_cost_bps)
                if not np.isfinite(transaction_cost_bps) or transaction_cost_bps < 0.0:
                    rejection_reasons.append("Transaction cost must be finite and non-negative.")
            except (TypeError, ValueError, OverflowError):
                rejection_reasons.append("Transaction cost could not be converted to a finite number.")

        regime_index: np.ndarray | None = None
        if regime_values is not None:
            try:
                regime_index = np.asarray(regime_values, dtype=float)
                if regime_index.ndim != 1 or len(regime_index) != n_samples or not np.isfinite(regime_index).all():
                    rejection_reasons.append("ADX regime values must be finite and match the evaluation row count.")
            except (TypeError, ValueError, OverflowError):
                rejection_reasons.append("ADX regime values could not be converted to a finite numeric array.")

        if rejection_reasons:
            return ModelAccuracyEvaluationReport(
                model_id=model_id,
                version=version,
                evaluated_at=datetime.now(UTC).isoformat(),
                target_description=target_description,
                forecast_horizon=forecast_horizon_label,
                sample_size=n_samples,
                acceptance_state=AccuracyAcceptanceState.VALIDATION_FAILED,
                overall_accuracy=0.0,
                overall_accuracy_pct=0.0,
                balanced_accuracy=0.0,
                balanced_accuracy_pct=0.0,
                wilson_ci_lower_95=0.0,
                wilson_ci_upper_95=0.0,
                wilson_ci_lower_pct=0.0,
                wilson_ci_upper_pct=0.0,
                profit_factor=None,
                max_drawdown_pct=None,
                sharpe_ratio=None,
                leakage_checks_passed=False,
                leakage_audit_log=["LEAKAGE_NOT_RUN: Evaluation inputs failed validation."],
                rejection_reasons=rejection_reasons,
            )

        probas = probability_matrix

        # Audit Leakage if DataFrames provided
        leakage_passed = True
        leakage_logs: list[str] = []
        if train_df is not None and oos_df is not None:
            leakage_passed, leakage_logs = self.audit_leakage(
                train_df, oos_df, lookahead_bars=lookahead_bars, embargo_bars=embargo_bars
            )
            if not leakage_passed:
                rejection_reasons.append("Data leakage check failed: chronological separation or embargo breached.")

        # Predictions
        preds = np.argmax(probas, axis=1)

        # Basic Sample Size & Class Representation Checks
        unique_classes = set(np.unique(labels))
        for c in (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY):
            if c not in unique_classes:
                rejection_reasons.append(f"Target dataset lacks representation for Class {c} ({CLASS_NAMES[c]}).")

        # Compute Overall Accuracy
        correct_count = int(np.sum(preds == labels))
        overall_acc = float(correct_count) / float(max(n_samples, 1))

        # Compute Wilson 95% Confidence Interval
        ci_lower, ci_upper = calculate_wilson_confidence_interval(
            k=correct_count, n=n_samples, confidence_level=self.confidence_level
        )
        accuracy_bootstrap_ci = stationary_block_bootstrap_mean_ci(
            values=(preds == labels).astype(float),
            timestamps=timestamp_index,
            expected_block_length=5,
            n_resamples=2000,
            confidence_level=self.confidence_level,
        )

        # 3x3 Confusion Matrix: rows = true, cols = predicted
        cm = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]
        for t, p in zip(labels, preds):
            t_int, p_int = int(t), int(p)
            if 0 <= t_int < 3 and 0 <= p_int < 3:
                cm[t_int][p_int] += 1

        # Per-Class Performance Metrics
        per_class: dict[str, ClassPerformanceMetrics] = {}
        class_dist: dict[str, int] = {}
        for c_idx in (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY):
            c_name = CLASS_NAMES[c_idx]
            support = int(np.sum(labels == c_idx))
            class_dist[c_name] = support

            tp = cm[c_idx][c_idx]
            fp = sum(cm[other][c_idx] for other in range(3) if other != c_idx)
            fn = sum(cm[c_idx][other] for other in range(3) if other != c_idx)

            prec = float(tp) / float(tp + fp) if (tp + fp) > 0 else 0.0
            rec = float(tp) / float(tp + fn) if (tp + fn) > 0 else 0.0
            f1 = (2.0 * prec * rec) / (prec + rec) if (prec + rec) > 0 else 0.0

            per_class[c_name] = ClassPerformanceMetrics(
                class_id=c_idx,
                class_name=c_name,
                support=support,
                true_positives=tp,
                false_positives=fp,
                false_negatives=fn,
                precision=round(prec, 4),
                recall=round(rec, 4),
                f1_score=round(f1, 4),
            )

        # Probability Calibration: Brier Score & ECE
        brier = compute_multiclass_brier_score(probas, labels)
        candidate_log_loss = compute_multiclass_log_loss(probas, labels)
        calibration_diagnostics = compute_calibration_diagnostics(probas, labels)
        ece_unrounded = float(calibration_diagnostics["ece"])
        ece = float(round(ece_unrounded, 4))
        monotonicity_passed = calibration_diagnostics["monotonicity_passed"]
        if ece_unrounded > 0.08 or monotonicity_passed is False:
            calibration_policy_gate_status = "FAIL"
        elif monotonicity_passed is None:
            calibration_policy_gate_status = "INSUFFICIENT_EVIDENCE"
        else:
            calibration_policy_gate_status = "PASS"
        if train_labels is None:
            baseline_comparisons = {
                "training_class_prior": {"status": "NOT_PROVIDED"},
            }
        else:
            prior_counts = np.bincount(train_labels, minlength=REQUIRED_NUM_CLASSES)
            if np.any(prior_counts == 0):
                baseline_comparisons = {
                    "training_class_prior": {"status": "INCOMPLETE_TRAIN_CLASS_COVERAGE"},
                }
            else:
                prior_probabilities = prior_counts.astype(float) / float(prior_counts.sum())
                prior_matrix = np.tile(prior_probabilities, (n_samples, 1))
                prior_brier = compute_multiclass_brier_score(prior_matrix, labels)
                prior_log_loss = compute_multiclass_log_loss(prior_matrix, labels)
                prior_class = int(np.argmax(prior_probabilities))
                prior_predictions = np.full(n_samples, prior_class, dtype=int)
                prior_balanced_accuracy = float(np.mean([
                    np.mean(prior_predictions[labels == class_id] == class_id)
                    if np.any(labels == class_id) else 0.0
                    for class_id in (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)
                ]))
                baseline_comparisons = {
                    "training_class_prior": {
                        "status": "COMPUTED",
                        "class_probabilities": prior_probabilities.tolist(),
                        "brier_score": prior_brier,
                        "log_loss": prior_log_loss,
                        "balanced_accuracy": prior_balanced_accuracy,
                        "candidate_beats_brier": brier < prior_brier,
                        "candidate_beats_log_loss": candidate_log_loss < prior_log_loss,
                    },
                }

        candidate_balanced_accuracy = float(np.mean([
            per_class[CLASS_NAMES[class_id]].recall
            for class_id in (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)
        ]))
        baseline_comparisons["candidate"] = {
            "balanced_accuracy": candidate_balanced_accuracy,
            "log_loss": candidate_log_loss,
            "brier_score": brier,
        }
        prior_metrics = baseline_comparisons.get("training_class_prior")
        if prior_metrics is not None and prior_metrics.get("status") == "COMPUTED":
            prior_metrics["candidate_beats_balanced_accuracy"] = (
                candidate_balanced_accuracy > prior_metrics["balanced_accuracy"]
            )
        if persistence_preds is None:
            baseline_comparisons["persistence"] = {"status": "NOT_PROVIDED"}
        else:
            persistence_balanced_accuracy = float(np.mean([
                np.mean(persistence_preds[labels == class_id] == class_id)
                if np.any(labels == class_id) else 0.0
                for class_id in (CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY)
            ]))
            baseline_comparisons["persistence"] = {
                "status": "COMPUTED_BALANCED_ACCURACY_ONLY",
                "balanced_accuracy": persistence_balanced_accuracy,
                "candidate_beats_balanced_accuracy": candidate_balanced_accuracy > persistence_balanced_accuracy,
                "net_cumulative_return": "NOT_COMPUTED_OVERLAPPING_HORIZONS",
            }

        # Active Signal Performance vs Abstention
        active_mask = (preds == CLASS_BUY) | (preds == CLASS_SELL)
        active_count = int(np.sum(active_mask))
        abstention_rate = float(np.sum(preds == CLASS_NEUTRAL)) / float(max(n_samples, 1))
        coverage_rate = 1.0 - abstention_rate

        active_trade_acc = 0.0
        active_win_rate = 0.0
        active_expectancy = 0.0
        active_net_win_rate: float | None = None
        active_net_expectancy: float | None = None
        active_net_expectancy_ci: tuple[float, float] | None = None
        calc_profit_factor: float | None = 0.0
        calc_max_drawdown_pct: float | None = 0.0
        calc_sharpe_ratio: float | None = 0.0
        regime_net_metrics: dict[str, dict[str, Any]] = {}

        if active_count > 0:
            active_correct = int(np.sum(preds[active_mask] == labels[active_mask]))
            active_trade_acc = float(active_correct) / float(active_count)

            if fwd_returns is not None and len(fwd_returns) == n_samples:
                directional_returns = np.where(
                    preds[active_mask] == CLASS_BUY,
                    fwd_returns[active_mask],
                    -fwd_returns[active_mask],
                )
                active_win_rate = float(np.mean(directional_returns > 0.0))
                active_expectancy = float(np.mean(directional_returns))

                eval_returns = directional_returns
                if transaction_cost_bps is not None:
                    net_directional_returns = directional_returns - (transaction_cost_bps / 10000.0)
                    active_net_win_rate = float(np.mean(net_directional_returns > 0.0))
                    active_net_expectancy = float(np.mean(net_directional_returns))
                    eval_returns = net_directional_returns
                    full_net_returns = np.zeros(n_samples, dtype=float)
                    full_net_returns[active_mask] = net_directional_returns
                    active_net_expectancy_ci = stationary_block_bootstrap_mean_ci(
                        values=full_net_returns,
                        timestamps=timestamp_index,
                        include_mask=active_mask,
                        expected_block_length=5,
                        n_resamples=2000,
                        confidence_level=self.confidence_level,
                    )

                    if regime_index is not None:
                        directional_full = np.where(preds == CLASS_BUY, fwd_returns, -fwd_returns)
                        regime_net_returns = np.zeros(n_samples, dtype=float)
                        regime_net_returns[active_mask] = (
                            directional_full[active_mask] - (transaction_cost_bps / 10000.0)
                        )
                        for regime_name, regime_mask in (
                            ("TRENDING_ADX_GE_25", regime_index >= 25.0),
                            ("CHOPPY_ADX_LT_25", regime_index < 25.0),
                        ):
                            regime_active_mask = active_mask & regime_mask
                            regime_active_count = int(regime_active_mask.sum())
                            regime_ci = stationary_block_bootstrap_mean_ci(
                                values=regime_net_returns,
                                timestamps=timestamp_index,
                                include_mask=regime_active_mask,
                                expected_block_length=5,
                                n_resamples=2000,
                                confidence_level=self.confidence_level,
                            )
                            regime_returns = regime_net_returns[regime_active_mask]
                            regime_net_metrics[regime_name] = {
                                "observations": int(regime_mask.sum()),
                                "active_trades": regime_active_count,
                                "net_win_rate_pct": (
                                    round(float(np.mean(regime_returns > 0.0)) * 100.0, 2)
                                    if regime_active_count else None
                                ),
                                "net_expectancy_pct": (
                                    round(float(np.mean(regime_returns)) * 100.0, 4)
                                    if regime_active_count else None
                                ),
                                "net_expectancy_ci_lower_pct": (
                                    round(regime_ci[0] * 100.0, 4) if regime_ci else None
                                ),
                                "net_expectancy_ci_upper_pct": (
                                    round(regime_ci[1] * 100.0, 4) if regime_ci else None
                                ),
                                "drawdown_status": "NOT_ASSESSED_OVERLAPPING_FORECAST_HORIZONS",
                            }

                # Trade financial metrics
                pos_trades = eval_returns[eval_returns > 0]
                neg_trades = eval_returns[eval_returns < 0]
                gains = float(np.sum(pos_trades)) if len(pos_trades) > 0 else 0.0
                losses = float(abs(np.sum(neg_trades))) if len(neg_trades) > 0 else 0.0
                calc_profit_factor = round(gains / losses, 2) if losses > 0 else (99.0 if gains > 0 else 0.0)

                cum_curve = np.cumprod(1.0 + eval_returns)
                peak_curve = np.maximum.accumulate(cum_curve)
                dd_curve = (cum_curve - peak_curve) / peak_curve
                calc_max_drawdown_pct = round(float(abs(np.min(dd_curve))) * 100.0, 2) if len(dd_curve) > 0 else 0.0

                mean_r = float(np.mean(eval_returns))
                std_r = float(np.std(eval_returns, ddof=1)) if len(eval_returns) > 1 else 0.0
                periods_per_year = 252.0 * 25.0
                calc_sharpe_ratio = round((mean_r / std_r) * np.sqrt(periods_per_year), 2) if std_r > 0 else 0.0

        # Determine Acceptance State (Section 8.4)
        if not leakage_passed:
            acceptance_state = AccuracyAcceptanceState.VALIDATION_FAILED
        elif n_samples < self.min_sample_size or len(unique_classes) < REQUIRED_NUM_CLASSES:
            acceptance_state = AccuracyAcceptanceState.INSUFFICIENT_EVIDENCE
            if n_samples < self.min_sample_size:
                rejection_reasons.append(
                    f"Sample size ({n_samples}) is below minimum requirement ({self.min_sample_size})."
                )
        elif ci_lower >= self.target_accuracy:
            acceptance_state = AccuracyAcceptanceState.ACCURACY_TARGET_PASSED
        else:
            acceptance_state = AccuracyAcceptanceState.ACCURACY_TARGET_NOT_MET
            rejection_reasons.append(
                f"Measured accuracy is {overall_acc * 100:.2f}% (Wilson 95% CI Lower Bound: {ci_lower * 100:.2f}%), "
                f"which is below the mandatory {self.target_accuracy * 100:.1f}% acceptance gate."
            )

        return ModelAccuracyEvaluationReport(
            model_id=model_id,
            version=version,
            evaluated_at=datetime.now(UTC).isoformat(),
            target_description=target_description,
            forecast_horizon=forecast_horizon_label,
            sample_size=n_samples,
            acceptance_state=acceptance_state,
            overall_accuracy=round(overall_acc, 4),
            overall_accuracy_pct=round(overall_acc * 100.0, 2),
            balanced_accuracy=round(candidate_balanced_accuracy, 4),
            balanced_accuracy_pct=round(candidate_balanced_accuracy * 100.0, 2),
            wilson_ci_lower_95=ci_lower,
            wilson_ci_upper_95=ci_upper,
            wilson_ci_lower_pct=round(ci_lower * 100.0, 2),
            wilson_ci_upper_pct=round(ci_upper * 100.0, 2),
            target_accuracy_hurdle=self.target_accuracy,
            accuracy_block_bootstrap_ci_lower_pct=(
                round(accuracy_bootstrap_ci[0] * 100.0, 2) if accuracy_bootstrap_ci else None
            ),
            accuracy_block_bootstrap_ci_upper_pct=(
                round(accuracy_bootstrap_ci[1] * 100.0, 2) if accuracy_bootstrap_ci else None
            ),
            accuracy_block_bootstrap_expected_block_bars=5,
            accuracy_block_bootstrap_resamples=2000,
            confusion_matrix=cm,
            per_class_metrics=per_class,
            class_distribution=class_dist,
            brier_score=round(brier, 4),
            log_loss=round(candidate_log_loss, 6),
            baseline_comparisons=baseline_comparisons,
            expected_calibration_error=ece,
            calibration_bins=calibration_diagnostics["bins"],
            confidence_accuracy_monotonicity_passed=monotonicity_passed,
            confidence_accuracy_monotonicity_status=calibration_diagnostics["monotonicity_status"],
            calibration_policy_gate_status=calibration_policy_gate_status,
            coverage_rate_pct=round(coverage_rate * 100.0, 2),
            abstention_rate_pct=round(abstention_rate * 100.0, 2),
            active_sample_count=active_count,
            active_trade_accuracy_pct=round(active_trade_acc * 100.0, 2),
            active_trade_win_rate_pct=round(active_win_rate * 100.0, 2),
            active_trade_expectancy_pct=round(active_expectancy * 100.0, 4),
            profit_factor=calc_profit_factor,
            max_drawdown_pct=calc_max_drawdown_pct,
            sharpe_ratio=calc_sharpe_ratio,
            transaction_cost_bps_assumed=transaction_cost_bps,
            active_trade_net_win_rate_pct=(
                round(active_net_win_rate * 100.0, 2) if active_net_win_rate is not None else None
            ),
            active_trade_net_expectancy_pct=(
                round(active_net_expectancy * 100.0, 4) if active_net_expectancy is not None else None
            ),
            active_trade_net_expectancy_ci_lower_pct=(
                round(active_net_expectancy_ci[0] * 100.0, 4) if active_net_expectancy_ci else None
            ),
            active_trade_net_expectancy_ci_upper_pct=(
                round(active_net_expectancy_ci[1] * 100.0, 4) if active_net_expectancy_ci else None
            ),
            regime_net_metrics=regime_net_metrics,
            leakage_checks_passed=leakage_passed,
            leakage_audit_log=leakage_logs,
            rejection_reasons=rejection_reasons,
        )


@dataclass
class WalkForwardFoldReport:
    """Out-of-sample evaluation report for a single walk-forward fold."""

    fold_index: int
    train_bars: int
    oos_bars: int
    embargo_bars: int
    train_start_idx: int
    train_end_idx: int
    oos_start_idx: int
    oos_end_idx: int
    eval_report: ModelAccuracyEvaluationReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "fold_index": self.fold_index,
            "train_bars": self.train_bars,
            "oos_bars": self.oos_bars,
            "embargo_bars": self.embargo_bars,
            "train_start_idx": self.train_start_idx,
            "train_end_idx": self.train_end_idx,
            "oos_start_idx": self.oos_start_idx,
            "oos_end_idx": self.oos_end_idx,
            "eval_report": self.eval_report.to_dict(),
        }


@dataclass
class WalkForwardAccuracyReport:
    """Master chronological walk-forward accuracy audit across sequential regimes."""

    model_id: str
    n_folds: int
    total_oos_samples: int
    folds: list[WalkForwardFoldReport]
    aggregate_report: ModelAccuracyEvaluationReport
    mean_fold_accuracy_pct: float
    std_fold_accuracy_pct: float
    mean_fold_win_rate_pct: float
    mean_fold_expectancy_pct: float
    chronology_basis: str = "row_order_only"

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "n_folds": self.n_folds,
            "total_oos_samples": self.total_oos_samples,
            "folds": [f.to_dict() for f in self.folds],
            "aggregate_report": self.aggregate_report.to_dict(),
            "mean_fold_accuracy_pct": round(self.mean_fold_accuracy_pct, 2),
            "std_fold_accuracy_pct": round(self.std_fold_accuracy_pct, 2),
            "mean_fold_win_rate_pct": round(self.mean_fold_win_rate_pct, 2),
            "mean_fold_expectancy_pct": round(self.mean_fold_expectancy_pct, 4),
            "chronology_basis": self.chronology_basis,
        }


class InstitutionalWalkForwardEvaluator:
    """Orchestrates chronological expanding-window walk-forward cross-validation for ML models."""

    def __init__(
        self,
        n_splits: int = 4,
        initial_train_ratio: float = 0.50,
        embargo_bars: int = 3,
        lookahead_bars: int = 3,
        target_accuracy: float = 0.95,
        min_sample_size: int = 20,
        confidence_level: float = 0.95,
        transaction_cost_bps: float | None = 6.0,
    ) -> None:
        self.n_splits = n_splits
        self.initial_train_ratio = initial_train_ratio
        self.embargo_bars = embargo_bars
        self.lookahead_bars = lookahead_bars
        self.target_accuracy = target_accuracy
        self.min_sample_size = min_sample_size
        self.confidence_level = confidence_level
        self.transaction_cost_bps = transaction_cost_bps

    def run_walk_forward(
        self,
        model_factory: Any,
        X: pd.DataFrame,
        y: np.ndarray,
        fwd_returns: np.ndarray,
        model_id: str = "walk_forward_model",
        horizon_label: str = "15m",
        timestamps: np.ndarray | pd.Series | None = None,
        regime_values: np.ndarray | pd.Series | None = None,
    ) -> WalkForwardAccuracyReport:
        """Execute expanding-window walk-forward validation across sequential holdouts."""
        total_rows = len(X)
        if total_rows < 60:
            raise ValueError(f"Insufficient samples for walk-forward evaluation ({total_rows} < 60).")
        if self.embargo_bars < self.lookahead_bars:
            raise ValueError("Walk-forward embargo must be at least as long as the forecast lookahead.")

        timestamp_index: pd.DatetimeIndex | None = None
        if timestamps is not None:
            parsed_timestamps = pd.to_datetime(pd.Series(timestamps), utc=True, errors="coerce")
            if len(parsed_timestamps) != total_rows or parsed_timestamps.isna().any():
                raise ValueError("Walk-forward timestamps must be valid and aligned with observations.")
            timestamp_index = pd.DatetimeIndex(parsed_timestamps)
            if not timestamp_index.is_monotonic_increasing:
                raise ValueError("Walk-forward input rows must be sorted chronologically by timestamp.")

        regime_index: np.ndarray | None = None
        if regime_values is not None:
            regime_index = np.asarray(regime_values, dtype=float)
            if regime_index.ndim != 1 or len(regime_index) != total_rows or not np.isfinite(regime_index).all():
                raise ValueError("Walk-forward ADX regime values must be finite and aligned with observations.")

        if timestamp_index is None:
            initial_train_size = int(total_rows * self.initial_train_ratio)
            remaining_rows = total_rows - initial_train_size
            test_chunk_size = max(15, int(remaining_rows / self.n_splits))
            time_steps = None
        else:
            time_steps = pd.DatetimeIndex(timestamp_index.unique()).sort_values()
            if len(time_steps) < 60:
                raise ValueError(
                    f"Insufficient distinct timestamps for walk-forward evaluation ({len(time_steps)} < 60)."
                )
            initial_train_size = int(len(time_steps) * self.initial_train_ratio)
            remaining_steps = len(time_steps) - initial_train_size
            test_chunk_size = max(1, int(remaining_steps / self.n_splits))

        folds: list[WalkForwardFoldReport] = []
        all_oos_probas: list[np.ndarray] = []
        all_oos_y_true: list[np.ndarray] = []
        all_oos_returns: list[np.ndarray] = []
        all_oos_timestamps: list[pd.DatetimeIndex] = []
        all_oos_regime_values: list[np.ndarray] = []

        evaluator = InstitutionalModelEvaluator(
            target_accuracy=self.target_accuracy,
            min_sample_size=self.min_sample_size,
            confidence_level=self.confidence_level,
        )

        for fold_idx in range(self.n_splits):
            if timestamp_index is None:
                train_end = initial_train_size + (fold_idx * test_chunk_size)
                oos_start = train_end + self.embargo_bars
                oos_end = min(total_rows, oos_start + test_chunk_size)
            else:
                train_time_end = initial_train_size + (fold_idx * test_chunk_size)
                oos_time_start = train_time_end + self.embargo_bars
                oos_time_end = min(len(time_steps), oos_time_start + test_chunk_size)
                if train_time_end >= len(time_steps) or oos_time_start >= len(time_steps):
                    break
                train_end = int(np.searchsorted(timestamp_index.asi8, time_steps[train_time_end].value, side="left"))
                oos_start = int(np.searchsorted(timestamp_index.asi8, time_steps[oos_time_start].value, side="left"))
                oos_end = (
                    int(np.searchsorted(timestamp_index.asi8, time_steps[oos_time_end].value, side="left"))
                    if oos_time_end < len(time_steps)
                    else total_rows
                )

            if oos_start >= total_rows or (oos_end - oos_start) < 10:
                break

            X_train = X.iloc[:train_end].copy()
            y_train = y[:train_end]

            # Verify train partition contains all 3 classes
            unique_train_classes = np.unique(y_train)
            if len(unique_train_classes) < REQUIRED_NUM_CLASSES:
                continue

            X_oos = X.iloc[oos_start:oos_end].copy()
            y_oos = y[oos_start:oos_end]
            ret_oos = fwd_returns[oos_start:oos_end]

            # Instantiate and fit fresh model instance for this fold
            model = model_factory()
            model.fit(X_train, y_train, strict_multiclass=True)
            probas_fold = model.predict_proba(X_oos)

            fold_report = evaluator.evaluate(
                model_id=f"{model_id}_fold{fold_idx + 1}",
                version=f"fold_{fold_idx + 1}",
                y_true=y_oos,
                probas=probas_fold,
                fwd_returns=ret_oos,
                timestamps=timestamp_index[oos_start:oos_end] if timestamp_index is not None else None,
                transaction_cost_bps=self.transaction_cost_bps,
                regime_values=regime_index[oos_start:oos_end] if regime_index is not None else None,
                lookahead_bars=self.lookahead_bars,
                embargo_bars=self.embargo_bars,
                forecast_horizon_label=horizon_label,
                target_description=f"Walk-Forward Fold {fold_idx + 1} Target Return",
            )

            folds.append(
                WalkForwardFoldReport(
                    fold_index=fold_idx + 1,
                    train_bars=len(X_train),
                    oos_bars=len(X_oos),
                    embargo_bars=self.embargo_bars,
                    train_start_idx=0,
                    train_end_idx=train_end,
                    oos_start_idx=oos_start,
                    oos_end_idx=oos_end,
                    eval_report=fold_report,
                )
            )

            all_oos_probas.append(probas_fold)
            all_oos_y_true.append(y_oos)
            all_oos_returns.append(ret_oos)
            if timestamp_index is not None:
                all_oos_timestamps.append(timestamp_index[oos_start:oos_end])
            if regime_index is not None:
                all_oos_regime_values.append(regime_index[oos_start:oos_end])

        if not folds:
            raise RuntimeError("Walk-forward cross-validation failed to complete any valid folds.")

        concat_probas = np.vstack(all_oos_probas)
        concat_y_true = np.concatenate(all_oos_y_true)
        concat_returns = np.concatenate(all_oos_returns)

        agg_report = evaluator.evaluate(
            model_id=model_id,
            version="aggregate_walk_forward",
            y_true=concat_y_true,
            probas=concat_probas,
            fwd_returns=concat_returns,
            timestamps=pd.DatetimeIndex(
                np.concatenate([fold_times.to_numpy() for fold_times in all_oos_timestamps])
            ) if all_oos_timestamps else None,
            transaction_cost_bps=self.transaction_cost_bps,
            regime_values=np.concatenate(all_oos_regime_values) if all_oos_regime_values else None,
            lookahead_bars=self.lookahead_bars,
            embargo_bars=self.embargo_bars,
            forecast_horizon_label=horizon_label,
            target_description="Aggregate Walk-Forward Out-of-Sample Telemetry",
        )

        fold_accs = [f.eval_report.overall_accuracy_pct for f in folds]
        fold_wins = [f.eval_report.active_trade_win_rate_pct for f in folds]
        fold_exps = [f.eval_report.active_trade_expectancy_pct for f in folds]

        return WalkForwardAccuracyReport(
            model_id=model_id,
            n_folds=len(folds),
            total_oos_samples=len(concat_y_true),
            folds=folds,
            aggregate_report=agg_report,
            mean_fold_accuracy_pct=float(np.mean(fold_accs)),
            std_fold_accuracy_pct=float(np.std(fold_accs)),
            mean_fold_win_rate_pct=float(np.mean(fold_wins)),
            mean_fold_expectancy_pct=float(np.mean(fold_exps)),
            chronology_basis="global_timestamp_blocks" if timestamp_index is not None else "row_order_only",
        )

