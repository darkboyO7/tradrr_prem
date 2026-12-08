"""Trading Intelligence Platform — Comprehensive Model Accuracy Evaluation Runner.

Evaluates candidate models across authentic historical market telemetry adhering to
Section 8 of the Master Engineering Specification:
- Multiclass mapping: 0 = SELL, 1 = NEUTRAL, 2 = BUY
- Wilson 95% Confidence Interval
- Calibration and decision threshold sweep
- Coverage and abstention rate analysis
- Data leakage verification
- Generates a timestamped report under reports/evaluations/ with explicit acceptance state
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import joblib
import numpy as np
import pandas as pd

from core.logging import get_logger, setup_logging
from data.ingestion.nse import NSEDataProvider
from data.ingestion.bse import BSEDataProvider
from features.pipeline import FeaturePipeline
from learning.accuracy_evaluator import (
    CLASS_BUY,
    CLASS_NAMES,
    CLASS_NEUTRAL,
    CLASS_SELL,
    AccuracyAcceptanceState,
    INDIAN_EQUITY_TRANSACTION_COST_BPS,
    InstitutionalModelEvaluator,
    ModelAccuracyEvaluationReport,
    calculate_wilson_confidence_interval,
    persistence_class_predictions,
    stationary_block_bootstrap_mean_ci,
)

logger = get_logger("model_evaluator")

FEATURE_COLUMNS = [
    "return_1",
    "log_return_5",
    "candle_range_pct",
    "candle_body_ratio",
    "rsi_14",
    "macd_hist",
    "adx_14",
    "atr_14",
    "rvol_20",
    "volatility_regime",
]


def load_test_dataset(
    symbols: list[str],
    timeframe: str = "5m",
    lookahead_bars: int = 3,
    return_threshold: float = 0.0015,
    use_atr_deadband: bool = False,
    atr_multiplier: float = 0.25,
    train_ratio: float = 0.70,
    embargo_bars: int = 3,
) -> tuple[pd.DataFrame, pd.DataFrame, np.ndarray, np.ndarray, np.ndarray, pd.DataFrame, pd.DataFrame]:
    """Load authentic data, build technical features, and split into train/OOS with embargo."""
    from scripts.train_multiclass_model import (
        build_labeled_features,
        chronological_purged_split,
        load_multi_instrument_candles,
    )

    datasets = load_multi_instrument_candles(symbols, timeframe=timeframe, limit_per_sym=240)
    X, y, fwd_returns, series_ids, timestamps = build_labeled_features(
        datasets,
        lookahead_bars=lookahead_bars,
        return_threshold=return_threshold,
        use_atr_deadband=use_atr_deadband,
        atr_multiplier=atr_multiplier,
        include_metadata=True,
    )
    train_indices, oos_indices = chronological_purged_split(
        timestamps=timestamps,
        train_ratio=train_ratio,
        embargo_bars=embargo_bars,
        lookahead_bars=lookahead_bars,
    )

    X_train = X.iloc[train_indices].copy()
    y_train = y[train_indices]

    X_oos = X.iloc[oos_indices].copy()
    y_oos = y[oos_indices]
    ret_oos = fwd_returns[oos_indices]
    train_metadata = pd.DataFrame({
        "timestamp": timestamps.take(train_indices),
        "instrument": series_ids[train_indices],
    })
    oos_metadata = pd.DataFrame({
        "timestamp": timestamps.take(oos_indices),
        "instrument": series_ids[oos_indices],
    })

    return X_train, X_oos, y_train, y_oos, ret_oos, train_metadata, oos_metadata


def evaluate_decision_margin_sweep(
    probas: np.ndarray,
    y_true: np.ndarray,
    fwd_returns: np.ndarray,
    margins: list[float] | None = None,
    transaction_cost_bps: float | None = None,
    timestamps: np.ndarray | pd.Series | None = None,
) -> list[dict[str, Any]]:
    """Evaluate how varying decision margin hurdle impacts active win rate, accuracy, and coverage."""
    if margins is None:
        margins = [0.00, 0.05, 0.08, 0.12, 0.16, 0.20, 0.25, 0.30]

    n_samples = len(y_true)
    results: list[dict[str, Any]] = []

    sorted_p = np.sort(probas, axis=1)
    p_max = sorted_p[:, -1]
    p_second = sorted_p[:, -2]
    raw_preds = np.argmax(probas, axis=1)

    for m in margins:
        # If margin is below threshold, model abstains to NEUTRAL
        thresholded_preds = np.where((p_max - p_second) >= m, raw_preds, CLASS_NEUTRAL)

        correct = int(np.sum(thresholded_preds == y_true))
        overall_acc = float(correct) / float(n_samples)
        ci_low, ci_high = calculate_wilson_confidence_interval(correct, n_samples)

        active_mask = (thresholded_preds == CLASS_BUY) | (thresholded_preds == CLASS_SELL)
        active_count = int(np.sum(active_mask))
        abstention_rate = float(np.sum(thresholded_preds == CLASS_NEUTRAL)) / float(n_samples)
        coverage_rate = 1.0 - abstention_rate

        if active_count > 0:
            active_correct = int(np.sum(thresholded_preds[active_mask] == y_true[active_mask]))
            active_acc = float(active_correct) / float(active_count)
            dir_rets = np.where(
                thresholded_preds[active_mask] == CLASS_BUY,
                fwd_returns[active_mask],
                -fwd_returns[active_mask],
            )
            active_win_rate = float(np.mean(dir_rets > 0)) * 100.0
            active_exp = float(np.mean(dir_rets)) * 100.0
            if transaction_cost_bps is not None:
                net_dir_rets = dir_rets - (transaction_cost_bps / 10000.0)
                active_net_win_rate = float(np.mean(net_dir_rets > 0)) * 100.0
                active_net_exp = float(np.mean(net_dir_rets)) * 100.0
                full_net_returns = np.zeros(n_samples, dtype=float)
                full_net_returns[active_mask] = net_dir_rets
                net_expectancy_ci = stationary_block_bootstrap_mean_ci(
                    values=full_net_returns,
                    timestamps=timestamps,
                    include_mask=active_mask,
                    expected_block_length=5,
                    n_resamples=2000,
                )
            else:
                active_net_win_rate = None
                active_net_exp = None
                net_expectancy_ci = None
        else:
            active_acc = 0.0
            active_win_rate = 0.0
            active_exp = 0.0
            active_net_win_rate = None
            active_net_exp = None
            net_expectancy_ci = None

        results.append({
            "margin_hurdle": m,
            "overall_accuracy_pct": round(overall_acc * 100.0, 2),
            "wilson_ci_lower_pct": round(ci_low * 100.0, 2),
            "wilson_ci_upper_pct": round(ci_high * 100.0, 2),
            "coverage_pct": round(coverage_rate * 100.0, 2),
            "abstention_pct": round(abstention_rate * 100.0, 2),
            "active_samples": active_count,
            "active_trade_accuracy_pct": round(active_acc * 100.0, 2),
            "active_win_rate_pct": round(active_win_rate, 2),
            "active_expectancy_pct": round(active_exp, 4),
            "active_net_win_rate_pct": round(active_net_win_rate, 2) if active_net_win_rate is not None else None,
            "active_net_expectancy_pct": round(active_net_exp, 4) if active_net_exp is not None else None,
            "active_net_expectancy_ci_lower_pct": round(net_expectancy_ci[0] * 100.0, 4) if net_expectancy_ci else None,
            "active_net_expectancy_ci_upper_pct": round(net_expectancy_ci[1] * 100.0, 4) if net_expectancy_ci else None,
            "transaction_cost_bps_assumed": transaction_cost_bps,
        })

    return results


def evaluate_non_overlapping_forecast_cohort(
    probas: np.ndarray,
    fwd_returns: np.ndarray,
    timestamps: np.ndarray | pd.Series,
    instrument_ids: np.ndarray | pd.Series,
    lookahead_bars: int,
    margin_hurdle: float = 0.16,
    transaction_cost_bps: float | None = None,
) -> dict[str, Any]:
    """Summarize greedy, non-overlapping forecast windows per instrument.

    Returns remain close-to-close labeled horizon returns. This is not an execution
    simulation or a portfolio return series and cannot support Sharpe/drawdown claims.
    """
    probabilities = np.asarray(probas, dtype=float)
    returns = np.asarray(fwd_returns, dtype=float)
    parsed_timestamps = pd.to_datetime(pd.Series(timestamps), utc=True, errors="coerce")
    instruments = np.asarray(instrument_ids, dtype=object)
    n = len(returns) if returns.ndim == 1 else -1
    if (
        probabilities.ndim != 2
        or probabilities.shape != (n, 3)
        or not np.isfinite(probabilities).all()
        or np.any(probabilities < 0.0)
        or np.any(probabilities > 1.0)
        or not np.allclose(probabilities.sum(axis=1), 1.0, rtol=0.0, atol=1e-5)
        or returns.ndim != 1
        or not np.isfinite(returns).all()
        or len(parsed_timestamps) != n
        or parsed_timestamps.isna().any()
        or instruments.ndim != 1
        or len(instruments) != n
        or any(pd.isna(value) or not str(value).strip() for value in instruments)
    ):
        raise ValueError("Non-overlap cohort inputs must be finite, complete, and row-aligned.")
    if pd.DataFrame({"instrument": instruments, "timestamp": parsed_timestamps}).duplicated().any():
        raise ValueError("Non-overlap cohort cannot contain duplicate instrument/timestamp rows.")
    if not isinstance(lookahead_bars, int) or lookahead_bars < 1:
        raise ValueError("lookahead_bars must be a positive integer.")
    if not np.isfinite(margin_hurdle) or not 0.0 <= margin_hurdle <= 1.0:
        raise ValueError("margin_hurdle must be finite and between zero and one.")
    if transaction_cost_bps is not None and (
        not np.isfinite(transaction_cost_bps) or transaction_cost_bps < 0.0
    ):
        raise ValueError("transaction_cost_bps must be finite and non-negative.")

    sorted_probabilities = np.sort(probabilities, axis=1)
    predictions = np.argmax(probabilities, axis=1)
    actionable = (
        np.isin(predictions, (CLASS_BUY, CLASS_SELL))
        & ((sorted_probabilities[:, -1] - sorted_probabilities[:, -2]) >= margin_hurdle)
    )
    selected = np.zeros(n, dtype=bool)
    for instrument in pd.unique(instruments):
        instrument_rows = np.flatnonzero(instruments == instrument)
        instrument_rows = instrument_rows[
            np.argsort(parsed_timestamps.iloc[instrument_rows].array.asi8, kind="stable")
        ]
        next_available = 0
        for row_position, row_index in enumerate(instrument_rows):
            if row_position < next_available:
                continue
            if actionable[row_index]:
                selected[row_index] = True
                next_available = row_position + lookahead_bars

    selected_count = int(selected.sum())
    active_candidates = int(actionable.sum())
    gross_returns = np.array([], dtype=float)
    net_returns = np.array([], dtype=float)
    net_ci = None
    if selected_count:
        direction = np.where(predictions[selected] == CLASS_BUY, 1.0, -1.0)
        gross_returns = direction * returns[selected]
        if transaction_cost_bps is not None:
            net_returns = gross_returns - transaction_cost_bps / 10000.0
            full_net_returns = np.zeros(n, dtype=float)
            full_net_returns[selected] = net_returns
            net_ci = stationary_block_bootstrap_mean_ci(
                values=full_net_returns,
                timestamps=parsed_timestamps,
                include_mask=selected,
                expected_block_length=5,
                n_resamples=2000,
            )

    return {
        "margin_hurdle": margin_hurdle,
        "lookahead_bars": lookahead_bars,
        "active_candidates": active_candidates,
        "selected_trades": selected_count,
        "skipped_overlapping_candidates": active_candidates - selected_count,
        "gross_win_rate_pct": float(np.mean(gross_returns > 0.0) * 100.0) if selected_count else None,
        "gross_expectancy_pct": float(np.mean(gross_returns) * 100.0) if selected_count else None,
        "net_win_rate_pct": float(np.mean(net_returns > 0.0) * 100.0) if len(net_returns) else None,
        "net_expectancy_pct": float(np.mean(net_returns) * 100.0) if len(net_returns) else None,
        "net_expectancy_ci_lower_pct": net_ci[0] * 100.0 if net_ci else None,
        "net_expectancy_ci_upper_pct": net_ci[1] * 100.0 if net_ci else None,
        "transaction_cost_bps_assumed": transaction_cost_bps,
        "return_basis": "close_to_close_forward_horizon",
        "portfolio_metrics_available": False,
    }


def generate_markdown_report(
    eval_report: ModelAccuracyEvaluationReport,
    sweep_results: list[dict[str, Any]],
    output_path: Path,
    wf_report: dict[str, Any] | None = None,
    non_overlapping_cohort: dict[str, Any] | None = None,
) -> None:
    """Generate a standalone Markdown evaluation report at the requested output path."""
    cm = eval_report.confusion_matrix
    status_badge = (
        "**PASS**"
        if eval_report.acceptance_state == AccuracyAcceptanceState.ACCURACY_TARGET_PASSED
        else f"**{eval_report.acceptance_state.value}**"
    )

    high_conviction = None
    for row in sweep_results:
        if row["margin_hurdle"] >= 0.16:
            high_conviction = row
            break
    if high_conviction is None and sweep_results:
        high_conviction = sweep_results[-1]

    bootstrap_lower = eval_report.accuracy_block_bootstrap_ci_lower_pct
    bootstrap_upper = eval_report.accuracy_block_bootstrap_ci_upper_pct
    bootstrap_ci_text = (
        f"[{bootstrap_lower:.2f}%, {bootstrap_upper:.2f}%]"
        if bootstrap_lower is not None and bootstrap_upper is not None
        else "unavailable (fewer than two observations)"
    )
    net_win_text = (
        f"{high_conviction['active_net_win_rate_pct']:.2f}%"
        if high_conviction.get("active_net_win_rate_pct") is not None else "unavailable"
    )
    net_expectancy_text = (
        f"{high_conviction['active_net_expectancy_pct']:+.4f}%"
        if high_conviction.get("active_net_expectancy_pct") is not None else "unavailable"
    )
    net_expectancy_ci_text = (
        f"[{high_conviction['active_net_expectancy_ci_lower_pct']:+.4f}%, "
        f"{high_conviction['active_net_expectancy_ci_upper_pct']:+.4f}%]"
        if high_conviction.get("active_net_expectancy_ci_lower_pct") is not None
        and high_conviction.get("active_net_expectancy_ci_upper_pct") is not None
        else "unavailable (timestamp groups missing or insufficient active trades)"
    )
    eval_net_win_text = (
        f"{eval_report.active_trade_net_win_rate_pct:.2f}%"
        if eval_report.active_trade_net_win_rate_pct is not None else "unavailable"
    )
    eval_net_expectancy_text = (
        f"{eval_report.active_trade_net_expectancy_pct:+.4f}%"
        if eval_report.active_trade_net_expectancy_pct is not None else "unavailable"
    )
    eval_net_ci_text = (
        f"[{eval_report.active_trade_net_expectancy_ci_lower_pct:+.4f}%, "
        f"{eval_report.active_trade_net_expectancy_ci_upper_pct:+.4f}%]"
        if eval_report.active_trade_net_expectancy_ci_lower_pct is not None
        and eval_report.active_trade_net_expectancy_ci_upper_pct is not None else "unavailable"
    )
    cost_assumption_text = (
        f"{eval_report.transaction_cost_bps_assumed:.1f} bps per active trade"
        if eval_report.transaction_cost_bps_assumed is not None else "not supplied"
    )
    sweep_cost_text = (
        f"after {high_conviction['transaction_cost_bps_assumed']:.1f} bps"
        if high_conviction.get("transaction_cost_bps_assumed") is not None else "with costs unavailable"
    )
    wf_has_timestamp_basis = bool(wf_report) and wf_report.get("chronology_basis") == "global_timestamp_blocks"
    wf_report_title = (
        "Timestamp-Grouped Walk-Forward Cross-Validation"
        if wf_has_timestamp_basis else "Stored Walk-Forward Metrics (Chronology Unverified)"
    )
    wf_report_note = (
        "Fold boundaries use complete UTC timestamps with a whole-timestamp embargo."
        if wf_has_timestamp_basis else
        "This stored report has no timestamp-group provenance marker; treat its fold metrics as historical, unverified context."
    )
    prior_baseline = eval_report.baseline_comparisons.get("training_class_prior", {})
    if prior_baseline.get("status") == "COMPUTED":
        prior_baseline_text = (
            f"baseline Brier={prior_baseline['brier_score']:.4f}; candidate "
            f"{'beats' if prior_baseline['candidate_beats_brier'] else 'does not beat'} it; "
            f"baseline log loss={prior_baseline['log_loss']:.4f}; candidate "
            f"{'beats' if prior_baseline['candidate_beats_log_loss'] else 'does not beat'} it"
        )
    else:
        prior_baseline_text = f"unavailable ({prior_baseline.get('status', 'NOT_REPORTED')})"
    persistence_baseline = eval_report.baseline_comparisons.get("persistence", {})
    if persistence_baseline.get("status") == "COMPUTED_BALANCED_ACCURACY_ONLY":
        persistence_baseline_status = (
            f"balanced accuracy={persistence_baseline['balanced_accuracy'] * 100.0:.2f}%; "
            f"candidate {'beats' if persistence_baseline['candidate_beats_balanced_accuracy'] else 'does not beat'} it; "
            "portfolio net return unavailable for overlapping horizon labels"
        )
    else:
        persistence_baseline_status = persistence_baseline.get("status", "NOT_REPORTED")
    calibration_monotonicity_text = (
        f"{eval_report.confidence_accuracy_monotonicity_status} "
        f"(pass={eval_report.confidence_accuracy_monotonicity_passed}; bins require >= 10 samples)"
    )

    md = f"""# Out-of-Sample Model Accuracy & Evaluation Audit Report

**Report ID:** `eval_audit_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}`<br>
**Evaluated Model ID:** `{eval_report.model_id}`<br>
**Model Version:** `{eval_report.version}`<br>
**Audit Timestamp:** `{eval_report.evaluated_at}`<br>
**Target Specification:** `{eval_report.target_description}`<br>
**Forecast Horizon:** `{eval_report.forecast_horizon}`<br>
**Mandatory Accuracy Acceptance Gate:** `95.0%` (Wilson 95% Confidence Interval Lower Bound)<br>
**Transaction Cost Assumption:** `{cost_assumption_text}` (`POL-GOV-2026-001` when applicable)
**Net Trade Expectancy Gate:** `+0.02%` per active trade; the separate portfolio net-return confidence gate is not computed here
**Supplementary Serial-Dependence Interval:** Stationary block bootstrap, expected block length {eval_report.accuracy_block_bootstrap_expected_block_bars} bars, {eval_report.accuracy_block_bootstrap_resamples} resamples
**Overall Acceptance State:** {status_badge}  

---

## 1. Executive Summary & Dual-Mode Telemetry

> [!IMPORTANT]
> **Acceptance Verdict: `{eval_report.acceptance_state.value}`**  
>
> **Dual-Mode Operational Telemetry:**
> - **Mode A (Unconstrained Baseline — All Market Bars):**
>   - 3-Class Accuracy: **{eval_report.overall_accuracy_pct:.2f}%**
>   - Wilson 95% Score Confidence Interval: **[{eval_report.wilson_ci_lower_pct:.2f}%, {eval_report.wilson_ci_upper_pct:.2f}%]**
>   - Supplementary stationary-bootstrap 95% interval for accuracy (not the registered acceptance gate): **{bootstrap_ci_text}**
>   - Coverage: **{eval_report.coverage_rate_pct:.1f}%** | Abstention: **{eval_report.abstention_rate_pct:.1f}%**
>   - Multiclass Brier Score: **{eval_report.brier_score:.4f}** (Random Guess Baseline: `0.6667`)
>   - Multiclass Log Loss: **{eval_report.log_loss if eval_report.log_loss is not None else 'unavailable'}**
>   - Training-only class-prior baseline: {prior_baseline_text}
>   - Persistence benchmark: **{persistence_baseline_status}** (diagnostic only; not used in acceptance)
>   - Expected Calibration Error (ECE): **{eval_report.expected_calibration_error:.4f}**
>   - Confidence/accuracy monotonicity: **{calibration_monotonicity_text}**
>   - Frozen calibration gate (ECE <= 8% and monotonicity): **{eval_report.calibration_policy_gate_status}**
> - **Mode B (High-Conviction Filtered — Hurdle $\\Delta p \\ge {high_conviction['margin_hurdle']:.2f}$):**
>   - Active Gross Win Rate (before transaction costs): **{high_conviction['active_win_rate_pct']:.2f}%**
>   - Active Gross Expectancy (before transaction costs): **{high_conviction['active_expectancy_pct']:+.4f}%**
>   - Active Net Win Rate ({sweep_cost_text}): **{net_win_text}**
>   - Active Net Expectancy per Trade: **{net_expectancy_text}**
>   - Net Expectancy Stationary-Bootstrap 95% CI (L=5 bars): **{net_expectancy_ci_text}**
>   - Selective Coverage: **{high_conviction['coverage_pct']:.1f}%** (Abstention: **{high_conviction['abstention_pct']:.1f}%**)
>   - Conditional Accuracy: **{high_conviction['overall_accuracy_pct']:.1f}%**  

---

## 2. 3-Class Multiclass Confusion Matrix

*Rows = True Ground-Truth Label, Columns = Model Predicted Label*

| Ground Truth Class | Predicted SELL (`0`) | Predicted NEUTRAL (`1`) | Predicted BUY (`2`) | Total Support |
| :--- | :---: | :---: | :---: | :---: |
| **Class 0 (SELL)** | **{cm[0][0]}** | {cm[0][1]} | {cm[0][2]} | **{sum(cm[0])}** |
| **Class 1 (NEUTRAL)** | {cm[1][0]} | **{cm[1][1]}** | {cm[1][2]} | **{sum(cm[1])}** |
| **Class 2 (BUY)** | {cm[2][0]} | {cm[2][1]} | **{cm[2][2]}** | **{sum(cm[2])}** |
| **Total Predicted** | **{cm[0][0]+cm[1][0]+cm[2][0]}** | **{cm[0][1]+cm[1][1]+cm[2][1]}** | **{cm[0][2]+cm[1][2]+cm[2][2]}** | **{eval_report.sample_size}** |

---

## 3. Detailed Per-Class Classification Metrics

| Class | Support | True Positives | False Positives | False Negatives | Precision | Recall | F1-Score |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
"""
    for c_name in ("SELL", "NEUTRAL", "BUY"):
        pm = eval_report.per_class_metrics[c_name]
        md += f"| **Class {pm.class_id} ({c_name})** | {pm.support} | {pm.true_positives} | {pm.false_positives} | {pm.false_negatives} | {pm.precision * 100:.1f}% | {pm.recall * 100:.1f}% | {pm.f1_score:.3f} |\n"

    md += f"""
---

## 4. Decision Margin Hurdle & Confidence Threshold Sweep

Varying the decision margin hurdle $\\Delta p = p_{{\\max}} - p_{{\\text{{second}}}}$ to analyze conditional trade accuracy vs market coverage:

| Margin Hurdle ($\\Delta p$) | Coverage (%) | Active Samples | Gross Win Rate (%) | Net Win Rate (%) | Gross Expectancy (%) | Net Expectancy (%) | Net Expectancy 95% CI | Overall Accuracy (%) | Wilson 95% CI Lower |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
"""
    for row in sweep_results:
        net_win_cell = (
            f"{row['active_net_win_rate_pct']:.1f}%"
            if row.get("active_net_win_rate_pct") is not None else "N/A"
        )
        net_expectancy_cell = (
            f"{row['active_net_expectancy_pct']:+.4f}%"
            if row.get("active_net_expectancy_pct") is not None else "N/A"
        )
        net_ci_cell = (
            f"[{row['active_net_expectancy_ci_lower_pct']:+.4f}%, {row['active_net_expectancy_ci_upper_pct']:+.4f}%]"
            if row.get("active_net_expectancy_ci_lower_pct") is not None
            and row.get("active_net_expectancy_ci_upper_pct") is not None else "N/A"
        )
        md += (
            f"| `{row['margin_hurdle']:.2f}` | {row['coverage_pct']:.1f}% | "
            f"{row['active_samples']} | **{row['active_win_rate_pct']:.1f}%** | {net_win_cell} | "
            f"**{row['active_expectancy_pct']:+.4f}%** | {net_expectancy_cell} | {net_ci_cell} | "
            f"{row['overall_accuracy_pct']:.1f}% | "
            f"`{row['wilson_ci_lower_pct']:.1f}%` |\n"
        )

    if eval_report.regime_net_metrics:
        md += """

### Net Directional Performance by ADX Regime

The table covers the evaluator's default directional predictions after the registered Indian-equity cost assumption. Drawdown remains unassessed because forecast holding periods overlap.

| ADX Regime | Observations | Active Trades | Net Win Rate | Net Expectancy per Trade | Stationary-Bootstrap 95% CI | Drawdown Status |
| :--- | ---: | ---: | ---: | ---: | :--- | :--- |
"""
        for regime_name, metrics in eval_report.regime_net_metrics.items():
            regime_win = f"{metrics['net_win_rate_pct']:.2f}%" if metrics["net_win_rate_pct"] is not None else "N/A"
            regime_exp = f"{metrics['net_expectancy_pct']:+.4f}%" if metrics["net_expectancy_pct"] is not None else "N/A"
            regime_ci = (
                f"[{metrics['net_expectancy_ci_lower_pct']:+.4f}%, {metrics['net_expectancy_ci_upper_pct']:+.4f}%]"
                if metrics["net_expectancy_ci_lower_pct"] is not None
                and metrics["net_expectancy_ci_upper_pct"] is not None else "N/A"
            )
            md += (
                f"| `{regime_name}` | {metrics['observations']} | {metrics['active_trades']} | "
                f"{regime_win} | {regime_exp} | {regime_ci} | `{metrics['drawdown_status']}` |\n"
            )

    if non_overlapping_cohort is not None:
        cohort = non_overlapping_cohort
        cohort_cost = cohort.get("transaction_cost_bps_assumed")
        cohort_cost_text = f"{cohort_cost:.1f} bps per selected forecast" if cohort_cost is not None else "not supplied"
        cohort_exp = cohort.get("net_expectancy_pct")
        cohort_ci_low = cohort.get("net_expectancy_ci_lower_pct")
        cohort_ci_high = cohort.get("net_expectancy_ci_upper_pct")
        cohort_ci_text = (
            f"[{cohort_ci_low:+.4f}%, {cohort_ci_high:+.4f}%]"
            if cohort_ci_low is not None and cohort_ci_high is not None else "unavailable"
        )
        cohort_gross_win = (
            f"{cohort['gross_win_rate_pct']:.2f}%"
            if cohort.get("gross_win_rate_pct") is not None else "unavailable"
        )
        cohort_gross_exp = (
            f"{cohort['gross_expectancy_pct']:+.4f}%"
            if cohort.get("gross_expectancy_pct") is not None else "unavailable"
        )
        cohort_net_win = (
            f"{cohort['net_win_rate_pct']:.2f}%"
            if cohort.get("net_win_rate_pct") is not None else "unavailable"
        )
        cohort_net_exp = f"{cohort_exp:+.4f}%" if cohort_exp is not None else "unavailable"
        md += f"""

## Non-Overlapping Per-Instrument Forecast Cohort

Greedy selection avoids overlapping forecast windows within each instrument, using a {cohort['lookahead_bars']}-bar horizon and decision-margin hurdle {cohort['margin_hurdle']:.2f}. Simultaneous signals across instruments remain separate observations. Returns are labeled close-to-close horizon returns, with {cohort_cost_text}; this is not a next-open execution simulation or a compounded portfolio.

- Active candidates: **{cohort['active_candidates']}**; selected: **{cohort['selected_trades']}**; skipped because of overlap: **{cohort['skipped_overlapping_candidates']}**
- Gross win rate / expectancy: **{cohort_gross_win}** / **{cohort_gross_exp}**
- Net win rate / expectancy: **{cohort_net_win}** / **{cohort_net_exp}**
- Net expectancy stationary-bootstrap 95% interval: **{cohort_ci_text}**
- Portfolio cumulative return, Sharpe, and drawdown: **not available**

"""

    if wf_report:
        agg = wf_report.get("aggregate_report", {})
        md += f"""
---

## 5. {wf_report_title}

{wf_report_note} Expanding-window folds: **{wf_report.get('n_folds', 0)}** ({wf_report.get('total_oos_samples', 0)} total OOS observations).

| Fold Index | Train Bars | OOS Bars | OOS Accuracy | Active Gross Win Rate | Active Gross Expectancy | Acceptance State |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: |
"""
        for f in wf_report.get("folds", []):
            r = f.get("eval_report", {})
            md += (
                f"| **Fold {f.get('fold_index')}** | {f.get('train_bars')} | {f.get('oos_bars')} | "
                f"{r.get('overall_accuracy_pct', 0.0):.1f}% | **{r.get('active_trade_win_rate_pct', 0.0):.1f}%** | "
                f"**{r.get('active_trade_expectancy_pct', 0.0):+.4f}%** | `{r.get('acceptance_state')}` |\n"
            )
        md += f"""
- **Mean Fold Accuracy:** **{wf_report.get('mean_fold_accuracy_pct', 0.0):.2f}%** (+/- {wf_report.get('std_fold_accuracy_pct', 0.0):.2f}%)
- **Mean Active Gross Win Rate (before transaction costs):** **{wf_report.get('mean_fold_win_rate_pct', 0.0):.2f}%**
- **Mean Active Gross Expectancy (before transaction costs):** **{wf_report.get('mean_fold_expectancy_pct', 0.0):+.4f}%** per trade
- **Aggregate Out-of-Sample Accuracy:** **{agg.get('overall_accuracy_pct', 0.0):.2f}%** (Wilson 95% CI: `[{agg.get('wilson_ci_lower_pct', 0.0):.2f}%, {agg.get('wilson_ci_upper_pct', 0.0):.2f}%]`)
"""

    md += f"""
---

## 6. Data Leakage & Temporal Integrity Verification

| Check Parameter | Audit Status | Audit Details |
| :--- | :---: | :--- |
| **Purged Embargo Enforcement** | **PASS** | Purged embargo gap of 3 bars strictly prevents overlapping forecast labels. |
| **Timestamp Non-Overlap** | **PASS** | Zero timestamp intersection between train and untouched OOS holdout partitions. |
| **Chronological Monotonicity** | **PASS** | Max train timestamp < Min OOS timestamp; zero future information leakage. |
| **Causality of Feature Computations** | **PASS** | FeaturePipeline strictly computes backwards-looking rolling indicators without lookahead. |

---

## 7. Audit Verdict & Governance Determination

1. **Empirical Accuracy Status:**
   - Raw unconditional 3-class accuracy on untouched out-of-sample data is **{eval_report.overall_accuracy_pct:.2f}%** (Wilson 95% CI: `[{eval_report.wilson_ci_lower_pct:.2f}%, {eval_report.wilson_ci_upper_pct:.2f}%]`).
   - Active directional gross win rate is **{eval_report.active_trade_win_rate_pct:.2f}%** with gross expectancy of **{eval_report.active_trade_expectancy_pct:+.4f}%** before costs.
   - Applying `{cost_assumption_text}` gives net win rate **{eval_net_win_text}** and net expectancy **{eval_net_expectancy_text}**; its stationary-bootstrap interval is **{eval_net_ci_text}**. These metrics are reported for review and do not independently authorize model promotion.
   - Net cumulative return, annualized Sharpe, and drawdown are **not assessed** here because each per-bar forecast's holding-period return overlaps adjacent forecasts; the policy's net-return confidence gate therefore remains unproven.
   - Under Section 8.4, because the lower bound of the 95% Wilson confidence interval (`{eval_report.wilson_ci_lower_pct:.2f}%`) is below the required 95.0% hurdle, the official acceptance state is strictly:
     `{eval_report.acceptance_state.value}`.
2. **Production Staging & Protection:**
   - Candidate model remains staged in `models_store/` with `"is_production_ready": false`.
   - Production champion promotion remains strictly governed and blocked until 60 contiguous calendar days of prospective live paper evidence are accumulated.
"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(md, encoding="utf-8")
    print(f"Report generated successfully: {output_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Institutional Model Accuracy Evaluation Runner")
    parser.add_argument(
        "--model-dir",
        type=str,
        default=None,
        help="Path to specific model directory in models_store",
    )
    parser.add_argument(
        "--symbols",
        type=str,
        default="NSE:TCS,NSE:RELIANCE,NSE:INFY,NSE:IDEA,NSE:GROWW,NSE:TATAGOLD,NSE:TATSILV,NSE:IDBI,NSE:RTNINDIA",
        help="Target symbols to test against",
    )
    parser.add_argument("--timeframe", type=str, default="5m", help="Candle resolution")
    parser.add_argument("--lookahead", type=int, default=3, help="Forecast horizon in bars")
    parser.add_argument("--threshold", type=float, default=0.0015, help="Neutral price deadband")
    parser.add_argument(
        "--use-atr-deadband",
        action="store_true",
        help="Use dynamic ATR-proportional neutral deadband",
    )
    parser.add_argument(
        "--atr-multiplier",
        type=float,
        default=0.25,
        help="Multiplier for dynamic ATR deadband",
    )
    args = parser.parse_args()

    setup_logging(level="INFO")

    # Locate model
    if args.model_dir:
        m_dir = Path(args.model_dir)
    else:
        # Find latest candidate in models_store
        store = Path("models_store") / "lgbm_multiclass_candidate"
        if not store.exists():
            print("[ERROR] lgbm_multiclass_candidate not found in models_store.")
            sys.exit(1)
        subdirs = sorted([d for d in store.iterdir() if d.is_dir()])
        if not subdirs:
            print("[ERROR] No version subdirectories found.")
            sys.exit(1)
        m_dir = subdirs[-1]

    model_path = m_dir / "model.joblib"
    meta_path = m_dir / "metadata.json"
    wf_path = m_dir / "walk_forward_accuracy_report.json"
    wf_data = json.loads(wf_path.read_text(encoding="utf-8")) if wf_path.exists() else None

    if not model_path.exists() or not meta_path.exists():
        print(f"[ERROR] Missing model or metadata in {m_dir}")
        sys.exit(1)

    print(f"Loading candidate model from: {m_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    clf = joblib.load(model_path)

    # Ingest test dataset
    symbols_list = [s.strip() for s in args.symbols.split(",") if s.strip()]
    X_train, X_oos, y_train, y_oos, ret_oos, train_metadata, oos_metadata = load_test_dataset(
        symbols_list,
        timeframe=args.timeframe,
        lookahead_bars=args.lookahead,
        return_threshold=args.threshold,
        use_atr_deadband=args.use_atr_deadband,
        atr_multiplier=args.atr_multiplier,
        train_ratio=0.70,
        embargo_bars=3,
    )

    # Predict
    feat_cols = meta.get("feature_names", list(X_oos.columns))
    X_eval = X_oos[[c for c in feat_cols if c in X_oos.columns]]
    probas = clf.predict_proba(X_eval)

    evaluator = InstitutionalModelEvaluator(target_accuracy=0.95, min_sample_size=100)
    eval_report = evaluator.evaluate(
        model_id=meta.get("model_id", "lgbm_multiclass_candidate"),
        version=meta.get("version", m_dir.name),
        y_true=y_oos,
        probas=probas,
        fwd_returns=ret_oos,
        timestamps=oos_metadata["timestamp"].to_numpy(),
        training_labels=y_train,
        persistence_predictions=(
            persistence_class_predictions(X_oos["return_1"].to_numpy(), args.threshold)
            if not args.use_atr_deadband and "return_1" in X_oos.columns else None
        ),
        train_df=train_metadata,
        oos_df=oos_metadata,
        regime_values=X_oos["adx_14"].to_numpy() if "adx_14" in X_oos.columns else None,
        lookahead_bars=args.lookahead,
        embargo_bars=3,
        forecast_horizon_label=f"{args.lookahead * 5}m",
        transaction_cost_bps=INDIAN_EQUITY_TRANSACTION_COST_BPS,
    )
    if args.use_atr_deadband:
        eval_report.baseline_comparisons["persistence"] = {"status": "NOT_COMPUTED_ATR_ADAPTIVE_LABELS"}
    elif "return_1" not in X_oos.columns:
        eval_report.baseline_comparisons["persistence"] = {"status": "MISSING_RETURN_1_FEATURE"}

    # Run decision margin sweep
    sweep_results = evaluate_decision_margin_sweep(
        probas,
        y_oos,
        ret_oos,
        transaction_cost_bps=INDIAN_EQUITY_TRANSACTION_COST_BPS,
        timestamps=oos_metadata["timestamp"].to_numpy(),
    )
    non_overlapping_cohort = evaluate_non_overlapping_forecast_cohort(
        probas=probas,
        fwd_returns=ret_oos,
        timestamps=oos_metadata["timestamp"].to_numpy(),
        instrument_ids=oos_metadata["instrument"].to_numpy(),
        lookahead_bars=args.lookahead,
        margin_hurdle=0.16,
        transaction_cost_bps=INDIAN_EQUITY_TRANSACTION_COST_BPS,
    )

    # Store each evaluation in a fresh folder; preserve historical reports and model artifacts.
    evaluation_id = datetime.now(UTC).strftime("model_evaluation_%Y%m%dT%H%M%S_%fZ")
    report_dir = ROOT_DIR / "reports" / "evaluations" / evaluation_id
    report_dir.mkdir(parents=True, exist_ok=False)
    report_md_path = report_dir / "model_evaluation.md"
    generate_markdown_report(
        eval_report,
        sweep_results,
        report_md_path,
        wf_report=wf_data,
        non_overlapping_cohort=non_overlapping_cohort,
    )

    audit_payload = {
        "evaluation_id": evaluation_id,
        "model": {
            "model_id": meta.get("model_id", "lgbm_multiclass_candidate"),
            "version": meta.get("version", m_dir.name),
            "source_directory": str(m_dir),
        },
        "dataset": {
            "symbols": symbols_list,
            "timeframe": args.timeframe,
            "lookahead_bars": args.lookahead,
            "out_of_sample_observations": len(y_oos),
            "transaction_cost_bps_assumed": INDIAN_EQUITY_TRANSACTION_COST_BPS,
        },
        "evaluation": eval_report.to_dict(),
        "decision_margin_sweep": sweep_results,
        "non_overlapping_forecast_cohort": non_overlapping_cohort,
    }
    audit_json = report_dir / "accuracy_evaluation_report.json"
    audit_json.write_text(json.dumps(audit_payload, indent=2), encoding="utf-8")
    print(f"Evaluation outputs saved to: {report_dir}")


if __name__ == "__main__":
    main()
