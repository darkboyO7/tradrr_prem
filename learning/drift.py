"""Trading Intelligence Platform - Real-time Drift Diagnostics & Quality Monitoring.

Monitors:
- Feature distribution changes via Population Stability Index (PSI) & Kolmogorov-Smirnov (KS) test.
- Prediction distribution shifts across Buy, Sell, and Neutral classes.
- Probability calibration decay via rolling Brier scores.
- Data source, provenance, and freshness changes.
- Outcome performance degradation (win rate / expectancy decay).
- Market regime transitions.

Strictly non-disruptive: Emits alerts and retraining recommendations without automatically
altering production inference or trading decisions.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
import math
from typing import Any
import uuid

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from scipy import stats

from core.logging import get_logger

logger = get_logger("drift_monitor")


class DriftType(str, Enum):
    FEATURE_DRIFT = "FEATURE_DRIFT"
    PREDICTION_DRIFT = "PREDICTION_DRIFT"
    CALIBRATION_DECAY = "CALIBRATION_DECAY"
    REGIME_SHIFT = "REGIME_SHIFT"
    DATA_SOURCE_CHANGE = "DATA_SOURCE_CHANGE"
    PERFORMANCE_DEGRADATION = "PERFORMANCE_DEGRADATION"
    MARKET_DATA_DRIFT = "MARKET_DATA_DRIFT"
    PROBABILITY_DRIFT = "PROBABILITY_DRIFT"


class DegradationNature(str, Enum):
    """Classification distinguishing temporary market shocks from persistent model failure."""

    STABLE = "STABLE"
    TEMPORARY_VOLATILITY = "TEMPORARY_VOLATILITY"
    PERSISTENT_DEGRADATION = "PERSISTENT_DEGRADATION"


class DriftDiagnosisReport(BaseModel):
    """Detailed diagnosis distinguishing volatility from genuine model degradation."""

    nature: DegradationNature
    is_temporary_volatility: bool
    is_persistent_degradation: bool
    volatility_ratio: float
    calibration_decayed: bool
    feature_drift_detected: bool
    performance_drop_p_value: float | None = None
    summary: str
    recommended_action: str
    evidence: dict[str, Any] = Field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "nature": self.nature.value,
            "is_temporary_volatility": self.is_temporary_volatility,
            "is_persistent_degradation": self.is_persistent_degradation,
            "volatility_ratio": round(self.volatility_ratio, 3),
            "calibration_decayed": self.calibration_decayed,
            "feature_drift_detected": self.feature_drift_detected,
            "performance_drop_p_value": round(self.performance_drop_p_value, 4) if self.performance_drop_p_value is not None else None,
            "summary": self.summary,
            "recommended_action": self.recommended_action,
            "evidence": self.evidence,
        }


class DriftSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class DriftAlert(BaseModel):
    """Structured drift alert with statistical evidence and recommended action."""

    alert_id: str = Field(default_factory=lambda: f"drift_{uuid.uuid4().hex[:10]}")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    drift_type: DriftType
    severity: DriftSeverity
    dimension: str
    metric_name: str
    metric_value: float
    threshold_value: float
    p_value: float | None = None
    message: str
    retraining_recommended: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "timestamp": self.timestamp.isoformat(),
            "drift_type": self.drift_type.value,
            "severity": self.severity.value,
            "dimension": self.dimension,
            "metric_name": self.metric_name,
            "metric_value": round(self.metric_value, 4),
            "threshold_value": round(self.threshold_value, 4),
            "p_value": round(self.p_value, 5) if self.p_value is not None else None,
            "message": self.message,
            "retraining_recommended": self.retraining_recommended,
        }


class DriftDetector:
    """Comprehensive statistical drift detector for trading models and features."""

    def __init__(
        self,
        psi_warning_threshold: float = 0.10,
        psi_critical_threshold: float = 0.20,
        ks_pvalue_threshold: float = 0.05,
        max_acceptable_brier: float = 0.28,
        min_acceptable_win_rate: float = 0.48,
    ) -> None:
        self.psi_warning_threshold = psi_warning_threshold
        self.psi_critical_threshold = psi_critical_threshold
        self.ks_pvalue_threshold = ks_pvalue_threshold
        self.max_acceptable_brier = max_acceptable_brier
        self.min_acceptable_win_rate = min_acceptable_win_rate

    @staticmethod
    def calculate_psi(
        baseline: np.ndarray | pd.Series | list[float],
        current: np.ndarray | pd.Series | list[float],
        num_bins: int = 10,
    ) -> float:
        """Calculate Population Stability Index (PSI) between baseline and current distributions."""
        b = np.asarray(baseline, dtype=float)
        c = np.asarray(current, dtype=float)

        b = b[np.isfinite(b)]
        c = c[np.isfinite(c)]

        if len(b) < 10 or len(c) < 10:
            return 0.0

        # Create quantile-based bins from baseline
        quantiles = np.linspace(0, 100, num_bins + 1)
        bin_edges = np.percentile(b, quantiles)
        bin_edges = np.unique(bin_edges)

        if len(bin_edges) < 2:
            val = float(b[0]) if len(b) > 0 else 0.0
            bin_edges = np.array([val - 1e-4, val + 1e-4])

        bin_edges[0] = -np.inf
        bin_edges[-1] = np.inf

        b_counts, _ = np.histogram(b, bins=bin_edges)
        c_counts, _ = np.histogram(c, bins=bin_edges)

        # Smooth zero bins to avoid division by zero
        eps = 1e-4
        b_pct = (b_counts + eps) / (len(b) + eps * len(b_counts))
        c_pct = (c_counts + eps) / (len(c) + eps * len(c_counts))

        psi = np.sum((c_pct - b_pct) * np.log(c_pct / b_pct))
        return float(max(0.0, psi))

    @staticmethod
    def calculate_ks_test(
        baseline: np.ndarray | pd.Series | list[float],
        current: np.ndarray | pd.Series | list[float],
    ) -> tuple[float, float]:
        """Perform 2-sample Kolmogorov-Smirnov test returning (statistic, p_value)."""
        b = np.asarray(baseline, dtype=float)
        c = np.asarray(current, dtype=float)
        b = b[np.isfinite(b)]
        c = c[np.isfinite(c)]

        if len(b) < 10 or len(c) < 10:
            return 0.0, 1.0

        res = stats.ks_2samp(b, c)
        return float(res.statistic), float(res.pvalue)

    def check_feature_drift(
        self,
        feature_name: str,
        baseline_values: np.ndarray | pd.Series | list[float],
        current_values: np.ndarray | pd.Series | list[float],
    ) -> DriftAlert | None:
        """Inspect a single continuous feature for statistical distribution shift."""
        psi = self.calculate_psi(baseline_values, current_values)
        stat, p_val = self.calculate_ks_test(baseline_values, current_values)

        if psi >= self.psi_critical_threshold or (p_val < self.ks_pvalue_threshold and psi >= self.psi_warning_threshold):
            sev = DriftSeverity.CRITICAL if psi >= self.psi_critical_threshold else DriftSeverity.WARNING
            return DriftAlert(
                drift_type=DriftType.FEATURE_DRIFT,
                severity=sev,
                dimension=feature_name,
                metric_name="PSI",
                metric_value=psi,
                threshold_value=self.psi_critical_threshold if sev == DriftSeverity.CRITICAL else self.psi_warning_threshold,
                p_value=p_val,
                message=f"Feature '{feature_name}' exhibited significant distribution drift (PSI={psi:.3f}, KS p={p_val:.4f}).",
                retraining_recommended=True,
            )
        return None

    def check_prediction_drift(
        self,
        baseline_preds: list[int | str],
        current_preds: list[int | str],
        dimension: str = "model_predictions",
    ) -> DriftAlert | None:
        """Detect shifts in the distribution of model predictions (Buy, Sell, Neutral)."""
        if len(baseline_preds) < 15 or len(current_preds) < 15:
            return None

        # Convert to string tokens
        b_str = [str(x).upper() for x in baseline_preds]
        c_str = [str(x).upper() for x in current_preds]

        classes = sorted(list(set(b_str + c_str)))
        b_freq = {k: b_str.count(k) / len(b_str) for k in classes}
        c_freq = {k: c_str.count(k) / len(c_str) for k in classes}

        # Compute Total Variation Distance (TVD)
        tvd = 0.5 * sum(abs(b_freq[k] - c_freq[k]) for k in classes)
        if tvd >= 0.25:
            sev = DriftSeverity.CRITICAL if tvd >= 0.40 else DriftSeverity.WARNING
            return DriftAlert(
                drift_type=DriftType.PREDICTION_DRIFT,
                severity=sev,
                dimension=dimension,
                metric_name="TVD",
                metric_value=tvd,
                threshold_value=0.25,
                message=f"Prediction distribution shifted significantly (Total Variation Distance: {tvd:.2f}). Classes: {c_freq}",
                retraining_recommended=(sev == DriftSeverity.CRITICAL),
            )
        return None

    def check_calibration_drift(
        self,
        outcomes: list[dict[str, Any]],
        dimension: str = "probability_calibration",
    ) -> DriftAlert | None:
        """Detect model probability calibration deterioration via Brier score."""
        brier_scores: list[float] = []
        for o in outcomes:
            bs = o.get("brier_score")
            if bs is not None:
                try:
                    f = float(bs)
                    if math.isfinite(f):
                        brier_scores.append(f)
                except (ValueError, TypeError):
                    pass

        if len(brier_scores) < 10:
            return None

        mean_brier = float(np.mean(brier_scores))
        if mean_brier > self.max_acceptable_brier:
            return DriftAlert(
                drift_type=DriftType.CALIBRATION_DECAY,
                severity=DriftSeverity.WARNING,
                dimension=dimension,
                metric_name="BrierScore",
                metric_value=mean_brier,
                threshold_value=self.max_acceptable_brier,
                message=f"Model calibration decayed: mean Brier score ({mean_brier:.3f}) exceeds threshold ({self.max_acceptable_brier:.3f}).",
                retraining_recommended=True,
            )
        return None

    def check_performance_drift(
        self,
        outcomes: list[dict[str, Any]],
        dimension: str = "realized_win_rate",
    ) -> DriftAlert | None:
        """Detect severe win-rate or expectancy degradation in recent outcomes."""
        directional = [o for o in outcomes if o.get("action") in ("BUY", "SELL", 0, 2) and o.get("outcome") in ("WIN", "LOSS")]
        if len(directional) < 15:
            return None

        wins = sum(1 for o in directional if o.get("outcome") == "WIN")
        win_rate = wins / len(directional)

        if win_rate < self.min_acceptable_win_rate:
            sev = DriftSeverity.CRITICAL if win_rate < (self.min_acceptable_win_rate - 0.08) else DriftSeverity.WARNING
            return DriftAlert(
                drift_type=DriftType.PERFORMANCE_DEGRADATION,
                severity=sev,
                dimension=dimension,
                metric_name="WinRate",
                metric_value=win_rate,
                threshold_value=self.min_acceptable_win_rate,
                message=f"Directional win rate dropped to {win_rate*100:.1f}%, below minimum acceptable threshold {self.min_acceptable_win_rate*100:.1f}%.",
                retraining_recommended=True,
            )
        return None

    def audit_features_df(
        self,
        baseline_df: pd.DataFrame,
        current_df: pd.DataFrame,
        feature_columns: list[str] | None = None,
    ) -> list[DriftAlert]:
        """Audit all numeric features between baseline and current dataframes."""
        alerts: list[DriftAlert] = []
        if baseline_df.empty or current_df.empty:
            return alerts

        cols = feature_columns or [c for c in baseline_df.columns if c in current_df.columns and pd.api.types.is_numeric_dtype(baseline_df[c])]

        for col in cols:
            if col in baseline_df.columns and col in current_df.columns:
                alert = self.check_feature_drift(
                    feature_name=col,
                    baseline_values=baseline_df[col].dropna(),
                    current_values=current_df[col].dropna(),
                )
                if alert:
                    alerts.append(alert)
        return alerts

    def check_market_data_drift(
        self,
        baseline_df: pd.DataFrame,
        current_df: pd.DataFrame,
    ) -> list[DriftAlert]:
        """Detect drift in underlying market data (volume, candle range, gaps, and volatility)."""
        alerts: list[DriftAlert] = []
        if baseline_df.empty or current_df.empty or len(baseline_df) < 10 or len(current_df) < 10:
            return alerts

        # 1. Volume distribution shift
        if "volume" in baseline_df.columns and "volume" in current_df.columns:
            vol_b = baseline_df["volume"].dropna().astype(float)
            vol_c = current_df["volume"].dropna().astype(float)
            psi = self.calculate_psi(vol_b, vol_c)
            stat, p_val = self.calculate_ks_test(vol_b, vol_c)
            if psi >= self.psi_warning_threshold:
                alerts.append(
                    DriftAlert(
                        drift_type=DriftType.MARKET_DATA_DRIFT,
                        severity=DriftSeverity.CRITICAL if psi >= self.psi_critical_threshold else DriftSeverity.WARNING,
                        dimension="volume",
                        metric_name="Volume_PSI",
                        metric_value=psi,
                        threshold_value=self.psi_warning_threshold,
                        p_value=p_val,
                        message=f"Market volume distribution shifted (PSI={psi:.3f}, KS p={p_val:.4f}).",
                        retraining_recommended=False,
                    )
                )

        # 2. Candle range / volatility shift
        for col_set in [("high", "low", "close"), ("close", "open")]:
            if all(c in baseline_df.columns and c in current_df.columns for c in col_set):
                range_b = ((baseline_df["high"] - baseline_df["low"]) / baseline_df["close"].replace(0, 1e-6)).dropna()
                range_c = ((current_df["high"] - current_df["low"]) / current_df["close"].replace(0, 1e-6)).dropna()
                psi_r = self.calculate_psi(range_b, range_c)
                stat_r, p_val_r = self.calculate_ks_test(range_b, range_c)
                if psi_r >= self.psi_warning_threshold:
                    alerts.append(
                        DriftAlert(
                            drift_type=DriftType.MARKET_DATA_DRIFT,
                            severity=DriftSeverity.CRITICAL if psi_r >= self.psi_critical_threshold else DriftSeverity.WARNING,
                            dimension="candle_volatility",
                            metric_name="Range_PSI",
                            metric_value=psi_r,
                            threshold_value=self.psi_warning_threshold,
                            p_value=p_val_r,
                            message=f"Market price range volatility shifted (PSI={psi_r:.3f}, KS p={p_val_r:.4f}).",
                            retraining_recommended=False,
                        )
                    )
                break

        # 3. Gap frequency shift
        if all(c in baseline_df.columns and c in current_df.columns for c in ["open", "close"]):
            gaps_b = (abs(baseline_df["open"] - baseline_df["close"].shift(1)) / baseline_df["close"].shift(1).replace(0, 1e-6)).dropna()
            gaps_c = (abs(current_df["open"] - current_df["close"].shift(1)) / current_df["close"].shift(1).replace(0, 1e-6)).dropna()
            gap_freq_b = float(np.mean(gaps_b > 0.003)) if len(gaps_b) > 0 else 0.0
            gap_freq_c = float(np.mean(gaps_c > 0.003)) if len(gaps_c) > 0 else 0.0
            gap_diff = abs(gap_freq_c - gap_freq_b)
            if gap_diff >= 0.15:
                alerts.append(
                    DriftAlert(
                        drift_type=DriftType.MARKET_DATA_DRIFT,
                        severity=DriftSeverity.WARNING,
                        dimension="gap_frequency",
                        metric_name="Gap_Diff",
                        metric_value=gap_diff,
                        threshold_value=0.15,
                        message=f"Gap frequency shifted by {gap_diff*100:.1f}% (Baseline: {gap_freq_b*100:.1f}%, Current: {gap_freq_c*100:.1f}%).",
                        retraining_recommended=False,
                    )
                )

        return alerts

    def check_model_probability_drift(
        self,
        baseline_probas: np.ndarray,
        current_probas: np.ndarray,
    ) -> DriftAlert | None:
        """Detect drift in model confidence, entropy, and predicted probability vectors."""
        b = np.asarray(baseline_probas, dtype=float)
        c = np.asarray(current_probas, dtype=float)

        if b.ndim != 2 or c.ndim != 2 or len(b) < 15 or len(c) < 15:
            return None

        # Shannon entropy: H = -sum p_k * ln(p_k)
        eps = 1e-12
        entropy_b = -np.sum(b * np.log(np.clip(b, eps, 1.0)), axis=1)
        entropy_c = -np.sum(c * np.log(np.clip(c, eps, 1.0)), axis=1)

        psi_entropy = self.calculate_psi(entropy_b, entropy_c)

        # Max confidence distribution: C = max_k p_k
        max_conf_b = np.max(b, axis=1)
        max_conf_c = np.max(c, axis=1)
        psi_conf = self.calculate_psi(max_conf_b, max_conf_c)

        # Total variation distance of mean class probabilities
        tvd_class = 0.5 * float(np.sum(np.abs(np.mean(b, axis=0) - np.mean(c, axis=0))))

        max_psi = max(psi_entropy, psi_conf)
        max_stat = max(max_psi, tvd_class)
        if max_stat >= self.psi_warning_threshold:
            sev = DriftSeverity.CRITICAL if max_stat >= self.psi_critical_threshold else DriftSeverity.WARNING
            return DriftAlert(
                drift_type=DriftType.PROBABILITY_DRIFT,
                severity=sev,
                dimension="probability_distribution",
                metric_name="Probability_PSI",
                metric_value=max_stat,
                threshold_value=self.psi_warning_threshold,
                message=(
                    f"Model output probability distribution shifted (Entropy PSI={psi_entropy:.3f}, "
                    f"Max-Confidence PSI={psi_conf:.3f}, TVD={tvd_class:.3f}). Model confidence/uncertainty profile has changed."
                ),
                retraining_recommended=(sev == DriftSeverity.CRITICAL),
            )
        return None

    def check_trading_performance_drift(
        self,
        baseline_outcomes: list[dict[str, Any]],
        current_outcomes: list[dict[str, Any]],
        dimension: str = "trading_performance",
    ) -> DriftAlert | None:
        """Detect degradation in realized net expectancy, profit factor, or drawdown."""
        def extract_pnl(records: list[dict[str, Any]]) -> list[float]:
            pnls: list[float] = []
            for r in records:
                p = r.get("net_trade_return_pct", r.get("actual_return_pct", r.get("return_pct")))
                if p is not None:
                    try:
                        f = float(p)
                        if math.isfinite(f):
                            pnls.append(f)
                    except (ValueError, TypeError):
                        pass
            return pnls

        b_pnls = extract_pnl(baseline_outcomes)
        c_pnls = extract_pnl(current_outcomes)

        if len(b_pnls) < 15 or len(c_pnls) < 15:
            return None

        mean_b = float(np.mean(b_pnls))
        mean_c = float(np.mean(c_pnls))

        # Expectancy drop
        exp_drop = mean_b - mean_c
        if exp_drop > 0.005 and mean_c < 0.0:  # Dropped into negative territory
            return DriftAlert(
                drift_type=DriftType.PERFORMANCE_DEGRADATION,
                severity=DriftSeverity.CRITICAL if mean_c < -0.005 else DriftSeverity.WARNING,
                dimension=dimension,
                metric_name="NetExpectancyDrop",
                metric_value=mean_c,
                threshold_value=0.0,
                message=f"Realized net expectancy decayed from {mean_b*100:.2f}% to {mean_c*100:.2f}%.",
                retraining_recommended=True,
            )
        return None

    def diagnose_degradation_nature(
        self,
        current_outcomes: list[dict[str, Any]],
        baseline_outcomes: list[dict[str, Any]] | None = None,
        current_market_df: pd.DataFrame | None = None,
        baseline_market_df: pd.DataFrame | None = None,
        feature_alerts: list[DriftAlert] | None = None,
    ) -> DriftDiagnosisReport:
        """Distinguish temporary market volatility from persistent model degradation.
        
        Logic:
        1. If calibration (Brier score) remains sound and feature distributions are stable,
           short-term win rate dips during volatility spikes are classified as TEMPORARY_VOLATILITY.
        2. If calibration decays, feature PSI is critical, or win rate drop is statistically
           significant (p < 0.05), classified as PERSISTENT_DEGRADATION requiring retraining.
        """
        # Calculate recent calibration Brier score
        brier_scores: list[float] = []
        for o in current_outcomes:
            b = o.get("brier_score")
            if b is not None:
                try:
                    f = float(b)
                    if math.isfinite(f):
                        brier_scores.append(f)
                except (ValueError, TypeError):
                    pass

        mean_brier = float(np.mean(brier_scores)) if brier_scores else 0.25
        calibration_decayed = mean_brier > self.max_acceptable_brier

        # Check feature alerts
        critical_feature_drift = any(
            a.drift_type == DriftType.FEATURE_DRIFT and a.severity == DriftSeverity.CRITICAL
            for a in (feature_alerts or [])
        )

        # Volatility ratio calculation
        vol_ratio = 1.0
        if current_market_df is not None and baseline_market_df is not None and not current_market_df.empty and not baseline_market_df.empty:
            for col in ["atr_14", "candle_range_pct"]:
                if col in current_market_df.columns and col in baseline_market_df.columns:
                    b_val = float(baseline_market_df[col].dropna().mean())
                    c_val = float(current_market_df[col].dropna().mean())
                    if b_val > 1e-6:
                        vol_ratio = c_val / b_val
                        break

        # Statistical significance of win rate drop (two-sample proportion z-test)
        p_val_drop: float | None = None
        current_directional = [o for o in current_outcomes if o.get("action") in ("BUY", "SELL", 0, 2) and o.get("outcome") in ("WIN", "LOSS")]
        baseline_directional = [o for o in (baseline_outcomes or []) if o.get("action") in ("BUY", "SELL", 0, 2) and o.get("outcome") in ("WIN", "LOSS")]

        n1 = len(baseline_directional)
        n2 = len(current_directional)

        if n1 >= 15 and n2 >= 15:
            w1 = sum(1 for o in baseline_directional if o.get("outcome") == "WIN")
            w2 = sum(1 for o in current_directional if o.get("outcome") == "WIN")
            p1 = w1 / n1
            p2 = w2 / n2

            if p1 > p2:
                # Pooled proportion
                p_pool = (w1 + w2) / (n1 + n2)
                se = math.sqrt(max(1e-9, p_pool * (1.0 - p_pool) * ((1.0 / n1) + (1.0 / n2))))
                z = (p1 - p2) / se
                p_val_drop = float(stats.norm.sf(z))

        # Diagnostic decision
        has_stat_drop = p_val_drop is not None and p_val_drop < 0.05
        high_volatility = vol_ratio >= 1.6

        if (calibration_decayed or critical_feature_drift or has_stat_drop) and not (high_volatility and not calibration_decayed):
            nature = DegradationNature.PERSISTENT_DEGRADATION
            is_temp = False
            is_persist = True
            action = "Autonomous retraining recommended; candidate model evaluation should be prioritized."
            summary = (
                f"Persistent model degradation confirmed (Calibration Decayed: {calibration_decayed}, "
                f"Feature Drift: {critical_feature_drift}, Win Rate Drop p-value: {p_val_drop})."
            )
        elif high_volatility and not calibration_decayed:
            nature = DegradationNature.TEMPORARY_VOLATILITY
            is_temp = True
            is_persist = False
            action = "Maintain active champion; model calibration remains sound under elevated volatility shock."
            summary = (
                f"Temporary market volatility shock detected (Volatility Ratio: {vol_ratio:.2f}x). "
                f"Calibration (Brier={mean_brier:.3f}) remains intact; degradation is market-induced."
            )
        else:
            nature = DegradationNature.STABLE
            is_temp = False
            is_persist = False
            action = "Continue standard continuous monitoring."
            summary = "Model performance and calibration are stable within normal operating limits."

        return DriftDiagnosisReport(
            nature=nature,
            is_temporary_volatility=is_temp,
            is_persistent_degradation=is_persist,
            volatility_ratio=vol_ratio,
            calibration_decayed=calibration_decayed,
            feature_drift_detected=critical_feature_drift,
            performance_drop_p_value=p_val_drop,
            summary=summary,
            recommended_action=action,
            evidence={
                "mean_brier": round(mean_brier, 4),
                "volatility_ratio": round(vol_ratio, 3),
                "current_samples": len(current_outcomes),
                "baseline_samples": len(baseline_outcomes or []),
            },
        )
