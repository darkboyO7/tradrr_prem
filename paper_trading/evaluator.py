"""Trading Intelligence Platform - Prospective Paper-Trading Evaluation Engine.

Evaluates ONLY prospective paper-trading records stored in data/paper_trading/.
Enforces:
- Complete isolation from historical backtests and synthetic test records.
- Minimum 60-day / 100-observation prospective evidence gate.
- Reconciles metrics, baselines, and calibration on identical observations.
- Stationary Block Bootstrap uncertainty estimation accounting for serial and cross-currency dependence.
- Automated gate checking against policy POL-GOV-2026-001.
"""

import json
import logging
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix, log_loss

from core.storage_paths import resolve_paper_dir

logger = logging.getLogger("paper_trading.evaluator")

DEFAULT_PAPER_STORE_DIR = Path("data/paper_trading")
MIN_PROSPECTIVE_OBSERVATIONS = 100
MIN_PROSPECTIVE_CALENDAR_DAYS = 60


def compute_ece(probas: np.ndarray, y_true: np.ndarray, n_bins: int = 10) -> tuple[float, list[dict[str, Any]]]:
    probas = np.asarray(probas, dtype=float)
    raw_labels = np.asarray(y_true)
    try:
        numeric_labels = raw_labels.astype(float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("ECE labels must be numeric class IDs.") from exc
    if (
        not isinstance(n_bins, int)
        or n_bins < 1
        or probas.ndim != 2
        or raw_labels.ndim != 1
        or len(raw_labels) == 0
        or probas.shape != (len(raw_labels), 3)
        or not np.isfinite(numeric_labels).all()
        or not np.equal(numeric_labels, np.floor(numeric_labels)).all()
        or not np.isin(numeric_labels, (0, 1, 2)).all()
        or not np.isfinite(probas).all()
        or np.any(probas < 0.0)
        or np.any(probas > 1.0)
        or not np.allclose(probas.sum(axis=1), 1.0, rtol=0.0, atol=1e-5)
    ):
        raise ValueError("ECE requires aligned, finite, normalized three-class probabilities and labels.")
    y_true = numeric_labels.astype(int)
    probas = probas / probas.sum(axis=1, keepdims=True)
    confidences = np.max(probas, axis=1)
    predictions = np.argmax(probas, axis=1)
    accuracies = (predictions == y_true).astype(float)
    bin_boundaries = np.linspace(1.0 / 3.0, 1.0, n_bins + 1)
    ece = 0.0
    bin_records = []
    total = len(probas)
    for i in range(n_bins):
        low, high = bin_boundaries[i], bin_boundaries[i + 1]
        mask = (confidences >= low) & (confidences <= high if i == n_bins - 1 else confidences < high)
        cnt = int(np.sum(mask))
        if cnt > 0:
            bin_acc = float(np.mean(accuracies[mask]))
            bin_conf = float(np.mean(confidences[mask]))
            gap = abs(bin_acc - bin_conf)
            weight = cnt / total
            ece += weight * gap
            bin_records.append({
                "bin_low": round(low, 3), "bin_high": round(high, 3),
                "count": cnt, "confidence": round(bin_conf, 4),
                "accuracy": round(bin_acc, 4), "gap": round(gap, 4),
            })
        else:
            bin_records.append({
                "bin_low": round(low, 3), "bin_high": round(high, 3),
                "count": 0, "confidence": 0.0, "accuracy": 0.0, "gap": 0.0,
            })
    return float(ece), bin_records


def stationary_block_bootstrap(
    series: np.ndarray,
    expected_block_len: int = 5,
    n_bootstraps: int = 1000,
    random_seed: int = 42,
) -> tuple[float, float]:
    """Computes 95% confidence interval using stationary block bootstrap to preserve autocorrelation."""
    n = len(series)
    if n < 5:
        return float(np.mean(series)), float(np.mean(series))

    rng = np.random.default_rng(random_seed)
    p = 1.0 / expected_block_len
    bootstrap_means = []

    for _ in range(n_bootstraps):
        indices = []
        cur_idx = rng.integers(0, n)
        while len(indices) < n:
            indices.append(cur_idx)
            if rng.random() < p:
                cur_idx = rng.integers(0, n)
            else:
                cur_idx = (cur_idx + 1) % n
        sample = series[indices]
        bootstrap_means.append(float(np.mean(sample)))

    ci_low = float(np.percentile(bootstrap_means, 2.5))
    ci_high = float(np.percentile(bootstrap_means, 97.5))
    return ci_low, ci_high


class PaperTradingEvaluator:
    """Evaluates prospective paper-trading records in strict accordance with POL-GOV-2026-001."""

    def __init__(self, store_dir: Path | str | None = None):
        self.store_dir = resolve_paper_dir(
            store_dir,
            current_module_path=DEFAULT_PAPER_STORE_DIR,
        )
        self.predictions_file = self.store_dir / "paper_predictions.jsonl"
        self.outcomes_file = self.store_dir / "paper_outcomes.jsonl"

    def evaluate(self) -> dict[str, Any]:
        """Runs complete prospective evaluation. Enforces data isolation and minimum sample gates."""
        predictions: list[dict[str, Any]] = []
        outcomes: list[dict[str, Any]] = []

        if self.predictions_file.exists():
            with open(self.predictions_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        predictions.append(json.loads(line))

        if self.outcomes_file.exists():
            with open(self.outcomes_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        outcomes.append(json.loads(line))

        total_preds = len(predictions)
        resolved_outcomes = len(outcomes)
        pending_preds = total_preds - resolved_outcomes

        # Categorize outcomes
        valid_resolved = [o for o in outcomes if o.get("data_source_status") == "VALID_OBSERVATION"]
        expired_without_data = [o for o in outcomes if o.get("outcome") == "EXPIRED_WITHOUT_DATA"]
        invalid_data = [o for o in outcomes if o.get("outcome") == "INVALID_DATA"]

        # Date range calculation
        if predictions:
            pred_times = [datetime.fromisoformat(p["prediction_timestamp"]) for p in predictions]
            min_date = min(pred_times)
            max_date = max(pred_times)
            calendar_days = (max_date - min_date).total_seconds() / 86400.0
        else:
            calendar_days = 0.0
            min_date = None
            max_date = None

        has_min_obs = len(valid_resolved) >= MIN_PROSPECTIVE_OBSERVATIONS
        has_min_days = calendar_days >= MIN_PROSPECTIVE_CALENDAR_DAYS

        base_summary = {
            "evaluation_timestamp": datetime.now(UTC).isoformat(),
            "evaluation_policy": "POL-GOV-2026-001",
            "evidence_status": "INSUFFICIENT_PROSPECTIVE_EVIDENCE" if not (has_min_obs and has_min_days) else "COLLECTION_TARGET_MET",
            "sample_progress": {
                "valid_resolved_observations": len(valid_resolved),
                "required_minimum_observations": MIN_PROSPECTIVE_OBSERVATIONS,
                "calendar_days_accumulated": round(calendar_days, 1),
                "required_minimum_calendar_days": MIN_PROSPECTIVE_CALENDAR_DAYS,
                "total_predictions_recorded": total_preds,
                "pending_predictions": pending_preds,
                "expired_without_data": len(expired_without_data),
                "invalid_data_count": len(invalid_data),
                "collection_start_date": min_date.isoformat() if min_date else None,
                "latest_prediction_date": max_date.isoformat() if max_date else None,
            },
        }

        # If zero valid resolved observations, return progress report
        if not valid_resolved:
            base_summary["message"] = (
                "Prospective paper trading is currently in active collection. "
                f"Progress: {len(valid_resolved)}/{MIN_PROSPECTIVE_OBSERVATIONS} observations, "
                f"{calendar_days:.1f}/{MIN_PROSPECTIVE_CALENDAR_DAYS} calendar days."
            )
            return base_summary

        # Perform quantitative evaluation on valid resolved records
        df_out = pd.DataFrame(valid_resolved)
        pred_map = {p["prediction_id"]: p for p in predictions}

        # Reconcile labels and probabilities
        y_true = []
        y_pred = []
        probas = []
        net_returns = []
        gross_returns = []
        record_validation_errors: list[str] = []

        for _, row in df_out.iterrows():
            pid = row["prediction_id"]
            orig = pred_map.get(pid, {})
            if not orig:
                record_validation_errors.append(f"Missing prediction record for outcome {pid}.")
                continue
            probability_values = [
                orig.get("prob_sell_calibrated"),
                orig.get("prob_neutral_calibrated"),
                orig.get("prob_buy_calibrated"),
            ]
            try:
                probability_row = np.asarray(probability_values, dtype=float)
                entry_px = float(row["executable_entry_price"])
                exit_px = float(row["observed_exit_price"])
                net_return = float(row["net_return"])
                gross_return = float(row["gross_return"])
                outcome_decision = row["decision"]
            except (TypeError, ValueError, OverflowError, KeyError):
                record_validation_errors.append(f"Outcome {pid} has missing or non-numeric evaluation fields.")
                continue
            if (
                probability_row.shape != (3,)
                or not np.isfinite(probability_row).all()
                or np.any(probability_row < 0.0)
                or np.any(probability_row > 1.0)
                or not np.isclose(float(np.sum(probability_row)), 1.0, rtol=0.0, atol=1e-5)
                or not np.isfinite([entry_px, exit_px, net_return, gross_return]).all()
                or entry_px <= 0.0
                or exit_px <= 0.0
                or orig.get("decision") not in ("BUY", "SELL", "NO_TRADE")
                or outcome_decision != orig.get("decision")
            ):
                record_validation_errors.append(f"Outcome {pid} failed probability, price, return, or decision validation.")
                continue

            # True label from price movement
            raw_ret = (exit_px - entry_px) / entry_px
            target_cls = 2 if raw_ret > 0.0005 else (0 if raw_ret < -0.0005 else 1)
            y_true.append(target_cls)

            # Predicted class
            dec = outcome_decision
            pred_cls = 2 if dec == "BUY" else (0 if dec == "SELL" else 1)
            y_pred.append(pred_cls)

            probas.append(probability_row.tolist())
            net_returns.append(net_return)
            gross_returns.append(gross_return)

        if record_validation_errors:
            base_summary["evidence_status"] = "VALIDATION_FAILED"
            base_summary["invalid_evaluation_records"] = len(record_validation_errors)
            base_summary["validation_errors"] = record_validation_errors[:20]
            base_summary["message"] = "Prospective metrics were withheld because resolved records failed prediction/outcome reconciliation."
            return base_summary

        y_true = np.array(y_true)
        y_pred = np.array(y_pred)
        probas = np.array(probas)
        net_returns = np.array(net_returns)
        gross_returns = np.array(gross_returns)

        # 1. Prediction Quality Metrics
        cm = confusion_matrix(y_true, y_pred, labels=[0, 1, 2])
        acc = accuracy_score(y_true, y_pred)
        bal_acc = balanced_accuracy_score(y_true, y_pred)
        brier = float(np.mean([sum((probas[i, k] - (1.0 if y_true[i] == k else 0.0))**2 for k in range(3)) for i in range(len(y_true))]))
        ll = float(log_loss(y_true, probas, labels=[0, 1, 2]))
        ece, ece_bins = compute_ece(probas, y_true, n_bins=10)
        monotonic_bins = [record for record in ece_bins if record["count"] >= 10]
        if len(monotonic_bins) < 2:
            monotonicity_passed = False
            monotonicity_status = "INSUFFICIENT_POPULATED_BINS"
        else:
            monotonicity_passed = all(
                left["accuracy"] <= right["accuracy"]
                for left, right in zip(monotonic_bins, monotonic_bins[1:])
            )
            monotonicity_status = "PASS" if monotonicity_passed else "FAIL"

        # 2. Trading Performance Metrics
        active_trades = [r for r in valid_resolved if r["decision"] in ("BUY", "SELL")]
        active_cnt = len(active_trades)
        active_trade_returns = np.asarray([float(t["net_return"]) for t in active_trades], dtype=float)
        wins = active_trade_returns[active_trade_returns > 0.0]
        win_rate = (len(wins) / active_cnt * 100.0) if active_cnt > 0 else 0.0
        active_net_expectancy_bps = float(np.mean(active_trade_returns)) * 10000.0 if active_cnt else 0.0

        # Compounded equity curve
        eq = 100000.0
        eq_curve = [eq]
        for r in net_returns:
            eq *= (1.0 + r)
            eq_curve.append(eq)
        arr = np.array(eq_curve)
        peak = np.maximum.accumulate(arr)
        max_dd = float(np.max((peak - arr) / peak)) * 100.0
        cum_net_ret = (eq / eq_curve[0] - 1.0) * 100.0

        # Uncertainty estimation via block bootstrap
        ci_low, ci_high = stationary_block_bootstrap(net_returns, expected_block_len=5, n_bootstraps=1000)

        # 3. Promotion Gate Evaluation. Missing required policy gates fail closed.
        instrument_count = len({str(row.get("instrument", "")).strip() for row in valid_resolved if row.get("instrument")})
        data_completeness = len(valid_resolved) / len(outcomes) if outcomes else 0.0
        prior_probabilities = []
        has_prediction_time_prior = True
        prior_reference: np.ndarray | None = None
        for outcome_row in valid_resolved:
            prior_prediction = pred_map.get(outcome_row.get("prediction_id"), {})
            prior = prior_prediction.get("class_prior_probabilities")
            if prior is None:
                has_prediction_time_prior = False
                break
            prior_probabilities.append(prior)
        if has_prediction_time_prior:
            for prior in prior_probabilities:
                try:
                    prior_array = np.asarray(prior, dtype=float)
                except (TypeError, ValueError, OverflowError):
                    has_prediction_time_prior = False
                    break
                if (
                    prior_array.shape != (3,)
                    or not np.isfinite(prior_array).all()
                    or np.any(prior_array <= 0.0)
                    or not np.isclose(float(prior_array.sum()), 1.0, rtol=0.0, atol=1e-5)
                    or (
                        prior_reference is not None
                        and not np.allclose(prior_array, prior_reference, rtol=0.0, atol=1e-8)
                    )
                ):
                    has_prediction_time_prior = False
                    break
                prior_reference = prior_array / prior_array.sum()

        model_versions = {str(row.get("model_version", "")) for row in valid_resolved}
        model_hashes = {str(row.get("model_sha256", "")) for row in valid_resolved}
        single_candidate = len(model_versions) == 1 and "" not in model_versions and len(model_hashes) == 1 and "" not in model_hashes

        prior_brier = None
        prior_log_loss = None
        if has_prediction_time_prior:
            prior_matrix = np.asarray(prior_probabilities, dtype=float)
            prior_matrix = prior_matrix / prior_matrix.sum(axis=1, keepdims=True)
            prior_brier = float(np.mean([
                sum((prior_matrix[i, k] - (1.0 if y_true[i] == k else 0.0)) ** 2 for k in range(3))
                for i in range(len(y_true))
            ]))
            prior_log_loss = float(log_loss(y_true, prior_matrix, labels=[0, 1, 2]))
        candidate_beats_prior_brier = bool(has_prediction_time_prior and brier < prior_brier)
        candidate_beats_prior_log_loss = bool(has_prediction_time_prior and ll < prior_log_loss)

        # Gate Evaluation
        gate_checks = {
            "G1_MINIMUM_OBSERVATIONS": {"required": f">= {MIN_PROSPECTIVE_OBSERVATIONS}", "observed": len(valid_resolved), "passed": bool(has_min_obs)},
            "G2_MINIMUM_DURATION_DAYS": {"required": f">= {MIN_PROSPECTIVE_CALENDAR_DAYS}", "observed": round(calendar_days, 1), "passed": bool(has_min_days)},
            "G3_NET_RETURN_POSITIVE": {"required": "> 0.00%", "observed": f"{cum_net_ret:+.2f}%", "passed": bool(cum_net_ret > 0.0)},
            "G4_MAX_DRAWDOWN_BOUND": {"required": "<= 4.00%", "observed": f"{max_dd:.2f}%", "passed": bool(max_dd <= 4.0)},
            "G5_BRIER_VS_CLASS_PRIOR": {"required": "< prediction-time training class-prior Brier", "observed": round(prior_brier, 4) if prior_brier is not None else "NOT_AVAILABLE", "passed": candidate_beats_prior_brier},
            "G6_EXPECTED_CALIBRATION_ERROR": {"required": "<= 8.00%", "observed": f"{ece*100:.2f}%", "passed": bool(ece <= 0.08)},
            "G7_UNCERTAINTY_BOUND": {"required": "95% timestamp-grouped CI lower bound > -0.50%", "observed": "NOT_IMPLEMENTED", "passed": False},
            "G8_MINIMUM_ACTIVE_TRADES": {"required": ">= 35", "observed": active_cnt, "passed": bool(active_cnt >= 35)},
            "G9_INSTRUMENT_REPRESENTATION": {"required": ">= 3 independent instruments", "observed": instrument_count, "passed": bool(instrument_count >= 3)},
            "G10_DATA_COMPLETENESS": {"required": ">= 98.0%", "observed": round(data_completeness * 100.0, 2), "passed": bool(data_completeness >= 0.98)},
            "G11_NET_EXPECTANCY": {"required": ">= +2.0 bps per active trade", "observed": round(active_net_expectancy_bps, 2), "passed": bool(active_net_expectancy_bps >= 2.0)},
            "G12_NET_SHARPE": {"required": ">= 1.00 annualized", "observed": "NOT_IMPLEMENTED_TIMESTAMP_PORTFOLIO_SERIES", "passed": False},
            "G13_NET_WIN_RATE": {"required": ">= 52.0%", "observed": round(win_rate, 2), "passed": bool(win_rate >= 52.0)},
            "G14_CLASS_PRIOR_LOG_LOSS": {"required": "< prediction-time training class-prior log loss", "observed": round(prior_log_loss, 4) if prior_log_loss is not None else "NOT_AVAILABLE", "passed": candidate_beats_prior_log_loss},
            "G15_PERSISTENCE_BENCHMARK": {"required": "Outperform fixed persistence on balanced accuracy and net return", "observed": "NOT_IMPLEMENTED", "passed": False},
            "G16_CONFIDENCE_ACCURACY_MONOTONICITY": {"required": "Non-decreasing accuracy for populated bins with >= 10 observations", "observed": monotonicity_status, "passed": bool(monotonicity_passed)},
            "G17_REGIME_DRAWDOWN": {"required": "No regime drawdown > 3.5%", "observed": "NOT_IMPLEMENTED", "passed": False},
            "G18_MANUAL_DUAL_APPROVAL": {"required": "Explicit governance and human sign-off", "observed": "NOT_PROVIDED", "passed": False},
            "G19_SINGLE_CANDIDATE": {"required": "One frozen model version and SHA-256 for all evaluated observations", "observed": "PASS" if single_candidate else "FAIL", "passed": bool(single_candidate)},
        }

        all_passed = all(g["passed"] for g in gate_checks.values())

        report = {
            **base_summary,
            "promotion_recommendation": "NOT_PROMOTED_POLICY_GATES_INCOMPLETE_OR_FAILED",
            "automatic_promotion": False,
            "all_policy_gates_passed": bool(all_passed),
            "performance_metrics": {
                "active_trades_count": active_cnt,
                "coverage_pct": round(active_cnt / len(valid_resolved) * 100.0, 1),
                "net_win_rate_pct": round(win_rate, 2),
                "cumulative_net_return_pct": round(cum_net_ret, 2),
                "net_expectancy_per_trade_bps": round(active_net_expectancy_bps, 2),
                "maximum_drawdown_pct": round(max_dd, 2),
                "mean_observation_net_return_95_ci_pct": [round(ci_low * 100.0, 4), round(ci_high * 100.0, 4)],
                "uncertainty_notice": "This per-observation interval is not the policy-required timestamp-grouped cumulative-return confidence interval.",
            },
            "prediction_quality": {
                "raw_accuracy_pct": round(acc * 100.0, 2),
                "balanced_accuracy_pct": round(bal_acc * 100.0, 2),
                "multiclass_brier_score": round(brier, 4),
                "prediction_time_class_prior_available": bool(has_prediction_time_prior),
                "prediction_time_class_prior_brier_score": round(prior_brier, 4) if prior_brier is not None else None,
                "multiclass_log_loss": round(ll, 4),
                "prediction_time_class_prior_log_loss": round(prior_log_loss, 4) if prior_log_loss is not None else None,
                "ece_pct": round(ece * 100.0, 2),
                "confusion_matrix": cm.tolist(),
                "ece_bins": ece_bins,
                "confidence_accuracy_monotonicity": {
                    "status": monotonicity_status,
                    "eligible_bin_count": len(monotonic_bins),
                    "passed": bool(monotonicity_passed),
                },
            },
            "gate_compliance": gate_checks,
        }

        return report
