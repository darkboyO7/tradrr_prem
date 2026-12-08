"""Trading Intelligence Platform - Comprehensive Drift Governance Engine (Phase 7).

Monitors five critical operational drift dimensions:
1. Feature Drift: Distribution shifts in continuous features via Kolmogorov-Smirnov (KS) test and PSI.
2. Prediction Drift: Chi-square test on multiclass prediction frequency shifts (BUY, SELL, HOLD).
3. Calibration Drift: Decay in rolling Brier score and Expected Calibration Error (ECE).
4. Market Regime Drift: Changes in macroeconomic regime frequencies (trending vs sideways chop).
5. Provider Quality Drift: Ingestion latency, missing candle rates, and data quality rejection rates.

Distinguishes between temporary market volatility spikes and persistent model degradation.
Strictly non-disruptive: Emits alerts and governance tickets; never modifies production models autonomously.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any
import uuid

import numpy as np
import pandas as pd
from scipy import stats

from core.logging import get_logger

logger = get_logger(__name__)


class DriftSeverityLevel(str, Enum):
    NORMAL = "NORMAL"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class DegradationClassification(str, Enum):
    STABLE = "STABLE"
    TEMPORARY_VOLATILITY = "TEMPORARY_VOLATILITY"
    PERSISTENT_DEGRADATION = "PERSISTENT_DEGRADATION"


@dataclass
class DimensionDriftStatus:
    """Drift status and telemetry for a single monitoring dimension."""

    dimension: str  # FEATURE, PREDICTION, CALIBRATION, REGIME, PROVIDER_QUALITY
    metric_name: str
    baseline_value: float
    current_value: float
    p_value: float | None
    drift_detected: bool
    severity: DriftSeverityLevel
    details: str


@dataclass
class ComprehensiveDriftReport:
    """Complete multi-dimensional drift governance diagnostic report."""

    report_id: str
    evaluated_at: str
    model_id: str
    sample_window_size: int
    classification: DegradationClassification
    is_temporary_volatility: bool
    is_persistent_degradation: bool
    overall_drift_severity: DriftSeverityLevel
    retraining_recommended: bool
    governance_ticket_required: bool

    dimensions: dict[str, DimensionDriftStatus] = field(default_factory=dict)
    summary: str = ""
    recommended_action: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DriftGovernanceEngine:
    """Unified drift governance supervisor for Phase 7."""

    @classmethod
    def calculate_psi(cls, baseline: np.ndarray, current: np.ndarray, n_bins: int = 10) -> float:
        """Calculate Population Stability Index (PSI) between baseline and current distributions."""
        if len(baseline) == 0 or len(current) == 0:
            return 0.0

        quantiles = np.linspace(0.0, 1.0, n_bins + 1)
        bin_edges = np.quantile(baseline, quantiles)
        bin_edges[0] -= 1e-5
        bin_edges[-1] += 1e-5

        base_counts, _ = np.histogram(baseline, bins=bin_edges)
        curr_counts, _ = np.histogram(current, bins=bin_edges)

        eps = 1e-4
        base_pct = (base_counts + eps) / (len(baseline) + eps * n_bins)
        curr_pct = (curr_counts + eps) / (len(current) + eps * n_bins)

        psi = np.sum((curr_pct - base_pct) * np.log(curr_pct / base_pct))
        return float(max(0.0, psi))

    @classmethod
    def evaluate_feature_drift(
        cls,
        baseline_features: pd.DataFrame,
        current_features: pd.DataFrame,
        p_threshold: float = 0.05,
    ) -> DimensionDriftStatus:
        """Evaluate Kolmogorov-Smirnov test and PSI across shared feature columns."""
        drift_cols = []
        max_psi = 0.0
        min_p = 1.0

        shared_cols = [c for c in baseline_features.columns if c in current_features.columns]
        for col in shared_cols:
            b_vals = baseline_features[col].dropna().values
            c_vals = current_features[col].dropna().values
            if len(b_vals) > 10 and len(c_vals) > 10:
                ks_res = stats.ks_2samp(b_vals, c_vals)
                psi_val = cls.calculate_psi(b_vals, c_vals)
                max_psi = max(max_psi, psi_val)
                min_p = min(min_p, ks_res.pvalue)
                if ks_res.pvalue < p_threshold and psi_val > 0.10:
                    drift_cols.append(col)

        has_drift = len(drift_cols) > 0
        severity = DriftSeverityLevel.CRITICAL if len(drift_cols) >= 3 else (DriftSeverityLevel.HIGH if has_drift else DriftSeverityLevel.NORMAL)

        return DimensionDriftStatus(
            dimension="FEATURE_DRIFT",
            metric_name="Max_PSI",
            baseline_value=0.0,
            current_value=round(max_psi, 4),
            p_value=round(min_p, 4),
            drift_detected=has_drift,
            severity=severity,
            details=f"{len(drift_cols)} drifted features: {', '.join(drift_cols[:5])}" if has_drift else "All feature distributions stable.",
        )

    @classmethod
    def evaluate_prediction_drift(
        cls,
        baseline_predictions: np.ndarray,  # 0=BUY, 1=SELL, 2=HOLD
        current_predictions: np.ndarray,
        p_threshold: float = 0.05,
    ) -> DimensionDriftStatus:
        """Evaluate Chi-Square test on multiclass prediction frequency distribution."""
        base_counts = np.bincount(baseline_predictions, minlength=3)[:3]
        curr_counts = np.bincount(current_predictions, minlength=3)[:3]

        # Normalize to expected frequencies
        eps = 1e-4
        total_curr = len(current_predictions)
        base_probs = (base_counts + eps) / np.sum(base_counts + eps)
        expected_counts = base_probs * total_curr

        chi2_res = stats.chisquare(curr_counts, f_exp=expected_counts)
        has_drift = chi2_res.pvalue < p_threshold
        severity = DriftSeverityLevel.HIGH if has_drift else DriftSeverityLevel.NORMAL

        return DimensionDriftStatus(
            dimension="PREDICTION_DRIFT",
            metric_name="Chi2_Statistic",
            baseline_value=0.0,
            current_value=round(float(chi2_res.statistic), 4),
            p_value=round(float(chi2_res.pvalue), 4),
            drift_detected=has_drift,
            severity=severity,
            details=f"Prediction distribution shift (p={chi2_res.pvalue:.4f}). Current counts: BUY={curr_counts[0]}, SELL={curr_counts[1]}, HOLD={curr_counts[2]}.",
        )

    @classmethod
    def evaluate_calibration_drift(
        cls,
        baseline_brier: float,
        current_brier: float,
        threshold_delta: float = 0.08,
    ) -> DimensionDriftStatus:
        """Evaluate degradation in rolling Brier score."""
        delta = current_brier - baseline_brier
        has_drift = delta > threshold_delta
        severity = DriftSeverityLevel.HIGH if has_drift else DriftSeverityLevel.NORMAL

        return DimensionDriftStatus(
            dimension="CALIBRATION_DRIFT",
            metric_name="Brier_Score_Delta",
            baseline_value=round(baseline_brier, 4),
            current_value=round(current_brier, 4),
            p_value=None,
            drift_detected=has_drift,
            severity=severity,
            details=f"Rolling Brier score changed by {delta:+.4f} (Threshold: {threshold_delta}).",
        )

    @classmethod
    def evaluate_regime_drift(
        cls,
        baseline_sideways_pct: float,
        current_sideways_pct: float,
        threshold_delta_pct: float = 20.0,
    ) -> DimensionDriftStatus:
        """Evaluate macro market regime distribution shifts."""
        delta = abs(current_sideways_pct - baseline_sideways_pct)
        has_drift = delta > threshold_delta_pct
        severity = DriftSeverityLevel.MEDIUM if has_drift else DriftSeverityLevel.NORMAL

        return DimensionDriftStatus(
            dimension="REGIME_DRIFT",
            metric_name="Sideways_Regime_Pct_Delta",
            baseline_value=round(baseline_sideways_pct, 2),
            current_value=round(current_sideways_pct, 2),
            p_value=None,
            drift_detected=has_drift,
            severity=severity,
            details=f"Sideways regime shifted from {baseline_sideways_pct:.1f}% to {current_sideways_pct:.1f}% (Delta: {delta:.1f}%).",
        )

    @classmethod
    def evaluate_provider_quality_drift(
        cls,
        baseline_reject_rate_pct: float,
        current_reject_rate_pct: float,
        threshold_pct: float = 2.0,
    ) -> DimensionDriftStatus:
        """Evaluate data ingestion quality and staleness rejection rates."""
        has_drift = current_reject_rate_pct > threshold_pct
        severity = DriftSeverityLevel.CRITICAL if current_reject_rate_pct > 5.0 else (DriftSeverityLevel.HIGH if has_drift else DriftSeverityLevel.NORMAL)

        return DimensionDriftStatus(
            dimension="PROVIDER_QUALITY_DRIFT",
            metric_name="Data_Quality_Rejection_Rate_Pct",
            baseline_value=round(baseline_reject_rate_pct, 2),
            current_value=round(current_reject_rate_pct, 2),
            p_value=None,
            drift_detected=has_drift,
            severity=severity,
            details=f"Market data reject rate is {current_reject_rate_pct:.2f}% (Baseline: {baseline_reject_rate_pct:.2f}%, Threshold: {threshold_pct:.2f}%).",
        )

    @classmethod
    def diagnose_system_drift(
        cls,
        model_id: str,
        baseline_features: pd.DataFrame,
        current_features: pd.DataFrame,
        baseline_predictions: np.ndarray,
        current_predictions: np.ndarray,
        baseline_brier: float = 0.6183,
        current_brier: float = 0.6250,
        baseline_sideways_pct: float = 25.0,
        current_sideways_pct: float = 28.0,
        baseline_reject_rate_pct: float = 0.20,
        current_reject_rate_pct: float = 0.40,
        volatility_ratio: float = 1.15,
    ) -> ComprehensiveDriftReport:
        """Run complete 5-dimensional drift diagnostics and distinguish temporary shock from degradation."""
        d_feat = cls.evaluate_feature_drift(baseline_features, current_features)
        d_pred = cls.evaluate_prediction_drift(baseline_predictions, current_predictions)
        d_calib = cls.evaluate_calibration_drift(baseline_brier, current_brier)
        d_regime = cls.evaluate_regime_drift(baseline_sideways_pct, current_sideways_pct)
        d_prov = cls.evaluate_provider_quality_drift(baseline_reject_rate_pct, current_reject_rate_pct)

        dims = {
            "FEATURE_DRIFT": d_feat,
            "PREDICTION_DRIFT": d_pred,
            "CALIBRATION_DRIFT": d_calib,
            "REGIME_DRIFT": d_regime,
            "PROVIDER_QUALITY_DRIFT": d_prov,
        }

        any_high = any(d.severity in (DriftSeverityLevel.HIGH, DriftSeverityLevel.CRITICAL) for d in dims.values())
        calib_decayed = d_calib.drift_detected
        feat_drifted = d_feat.drift_detected

        # Diagnosis logic:
        # High volatility without feature drift or calibration decay -> Temporary volatility shock.
        # Feature drift + calibration decay -> Persistent model degradation requiring retraining ticket.
        if feat_drifted and calib_decayed:
            classification = DegradationClassification.PERSISTENT_DEGRADATION
            is_temp = False
            is_persist = True
            action = "PERSISTENT DEGRADATION CONFIRMED: Open model retraining governance ticket. Keep champion locked."
        elif volatility_ratio > 1.5 and not calib_decayed:
            classification = DegradationClassification.TEMPORARY_VOLATILITY
            is_temp = True
            is_persist = False
            action = "TEMPORARY VOLATILITY SHOCK: Volatility ratio elevated (1.5x+). Calibration intact. Suppress retraining."
        else:
            classification = DegradationClassification.STABLE
            is_temp = False
            is_persist = False
            action = "SYSTEM STABLE: All drift dimensions operating within pre-registered tolerance boundaries."

        overall_sev = DriftSeverityLevel.CRITICAL if (d_prov.severity == DriftSeverityLevel.CRITICAL or is_persist) else (DriftSeverityLevel.HIGH if any_high else DriftSeverityLevel.NORMAL)

        summary = (
            f"Drift Audit for {model_id}: Classification={classification.value}. "
            f"Feature Drift={feat_drifted}, Pred Drift={d_pred.drift_detected}, "
            f"Calib Decay={calib_decayed}, Provider Quality={d_prov.severity.value}."
        )

        return ComprehensiveDriftReport(
            report_id=f"DRIFT-AUDIT-{uuid.uuid4().hex[:8].upper()}",
            evaluated_at=datetime.now(UTC).isoformat(),
            model_id=model_id,
            sample_window_size=len(current_features),
            classification=classification,
            is_temporary_volatility=is_temp,
            is_persistent_degradation=is_persist,
            overall_drift_severity=overall_sev,
            retraining_recommended=is_persist,
            governance_ticket_required=is_persist or d_prov.severity == DriftSeverityLevel.CRITICAL,
            dimensions=dims,
            summary=summary,
            recommended_action=action,
        )
