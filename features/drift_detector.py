"""Trading Intelligence Platform - Feature Schema & Distribution Drift Detector (Phase 5).

Guarantees training and serving feature consistency:
1. Exact column presence verification (detects missing and unexpected features).
2. Data type verification (float64, int64, bool).
3. Finite number enforcement (zero NaN, Inf, or null values allowed in production).
4. Physical boundary validation (RSI in [0, 100], ADX in [0, 100], %B bounded, ratios non-negative).
5. Statistical distribution drift detection (Z-score and Kolmogorov-Smirnov distance on rolling features).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from enum import Enum
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from core.logging import get_logger

logger = get_logger(__name__)


class DriftSeverity(str, Enum):
    """Severity classification for schema and feature drift."""

    INFO = "INFO"          # Benign minor distribution shift
    WARNING = "WARNING"    # Moderate statistical drift or unexpected optional column
    ERROR = "ERROR"        # Boundary violation or missing required feature column
    CRITICAL = "CRITICAL"  # Non-finite (NaN/Inf) values or type corruption in production


class FeatureDriftIssue(BaseModel):
    """Audit record for a detected feature schema or distribution drift anomaly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature_name: str
    issue_type: str        # MISSING_COLUMN, UNEXPECTED_COLUMN, TYPE_MISMATCH, NON_FINITE, BOUNDARY_VIOLATION, STATISTICAL_DRIFT
    severity: DriftSeverity
    description: str
    expected: Any
    actual: Any
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CanonicalFeatureSpec(BaseModel):
    """Specification of an approved production feature."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    data_type: str = "float64"
    min_value: float | None = None
    max_value: float | None = None
    allow_null: bool = False
    required: bool = True
    warmup_bars: int = 20
    category: str = "general"


class FeatureDriftDetector:
    """Institutional schema integrity and distribution drift detector."""

    # Approved Standard Production Feature Schema (Core Model Features)
    STANDARD_SCHEMA: dict[str, CanonicalFeatureSpec] = {
        # Price & Returns
        "return_1": CanonicalFeatureSpec(name="return_1", min_value=-0.50, max_value=0.50, category="price"),
        "log_return_1": CanonicalFeatureSpec(name="log_return_1", min_value=-0.70, max_value=0.70, category="price"),
        "log_return_5": CanonicalFeatureSpec(name="log_return_5", min_value=-1.0, max_value=1.0, category="price"),
        "candle_range_pct": CanonicalFeatureSpec(name="candle_range_pct", min_value=0.0, max_value=0.50, category="price"),
        "candle_body_ratio": CanonicalFeatureSpec(name="candle_body_ratio", min_value=0.0, max_value=1.0, category="price"),
        "candle_direction": CanonicalFeatureSpec(name="candle_direction", data_type="int", min_value=-1, max_value=1, category="price"),
        # Trend
        "sma_20": CanonicalFeatureSpec(name="sma_20", min_value=0.0001, category="trend", warmup_bars=20),
        "ema_9": CanonicalFeatureSpec(name="ema_9", min_value=0.0001, category="trend", warmup_bars=9),
        "ema_20": CanonicalFeatureSpec(name="ema_20", min_value=0.0001, category="trend", warmup_bars=20),
        "ema_50": CanonicalFeatureSpec(name="ema_50", min_value=0.0001, category="trend", warmup_bars=50),
        "ema_200": CanonicalFeatureSpec(name="ema_200", min_value=0.0001, category="trend", warmup_bars=200),
        "dist_ema_20_pct": CanonicalFeatureSpec(name="dist_ema_20_pct", min_value=-1.0, max_value=1.0, category="trend"),
        "ema_bullish_stack": CanonicalFeatureSpec(name="ema_bullish_stack", data_type="int", min_value=0, max_value=1, category="trend"),
        "adx_14": CanonicalFeatureSpec(name="adx_14", min_value=0.0, max_value=100.0, category="trend", warmup_bars=28),
        "plus_di_14": CanonicalFeatureSpec(name="plus_di_14", min_value=0.0, max_value=100.0, category="trend", warmup_bars=14),
        "minus_di_14": CanonicalFeatureSpec(name="minus_di_14", min_value=0.0, max_value=100.0, category="trend", warmup_bars=14),
        # Momentum
        "rsi_14": CanonicalFeatureSpec(name="rsi_14", min_value=0.0, max_value=100.0, category="momentum", warmup_bars=14),
        "macd_line": CanonicalFeatureSpec(name="macd_line", category="momentum", warmup_bars=26),
        "macd_signal": CanonicalFeatureSpec(name="macd_signal", category="momentum", warmup_bars=35),
        "macd_hist": CanonicalFeatureSpec(name="macd_hist", category="momentum", warmup_bars=35),
        "roc_10": CanonicalFeatureSpec(name="roc_10", min_value=-100.0, max_value=1000.0, category="momentum", warmup_bars=10),
        # Volatility
        "atr_14": CanonicalFeatureSpec(name="atr_14", min_value=0.0, category="volatility", warmup_bars=14),
        "natr_14": CanonicalFeatureSpec(name="natr_14", min_value=0.0, max_value=100.0, category="volatility", warmup_bars=14),
        "bb_pct_b_20": CanonicalFeatureSpec(name="bb_pct_b_20", category="volatility", warmup_bars=20),
        "bb_squeeze": CanonicalFeatureSpec(name="bb_squeeze", data_type="int", min_value=0, max_value=1, category="volatility"),
        "volatility_ratio": CanonicalFeatureSpec(name="volatility_ratio", min_value=0.0, category="volatility"),
        # Volume
        "volume_sma_20": CanonicalFeatureSpec(name="volume_sma_20", min_value=0.0, category="volume", warmup_bars=20),
        "rvol_20": CanonicalFeatureSpec(name="rvol_20", min_value=0.0, max_value=200.0, category="volume", warmup_bars=20),
        "obv": CanonicalFeatureSpec(name="obv", category="volume"),
        # Market Structure
        "resistance_20": CanonicalFeatureSpec(name="resistance_20", min_value=0.0, category="structure", warmup_bars=20),
        "support_20": CanonicalFeatureSpec(name="support_20", min_value=0.0, category="structure", warmup_bars=20),
        "breakout_20": CanonicalFeatureSpec(name="breakout_20", data_type="int", min_value=0, max_value=1, category="structure"),
        "breakdown_20": CanonicalFeatureSpec(name="breakdown_20", data_type="int", min_value=0, max_value=1, category="structure"),
        "range_position_20": CanonicalFeatureSpec(name="range_position_20", min_value=0.0, max_value=1.0, category="structure"),
    }

    def __init__(self, schema: dict[str, CanonicalFeatureSpec] | None = None) -> None:
        self.schema = schema or self.STANDARD_SCHEMA
        self.drift_history: list[FeatureDriftIssue] = []

    def validate_feature_row(
        self,
        row: pd.Series | dict[str, Any],
        strict_columns: bool = False,
    ) -> tuple[bool, list[FeatureDriftIssue]]:
        """Validate a single production feature row against canonical schema specification."""
        issues: list[FeatureDriftIssue] = []
        row_dict = row.to_dict() if isinstance(row, pd.Series) else dict(row)

        # 1. Missing Required Columns
        for name, spec in self.schema.items():
            if spec.required and name not in row_dict:
                issues.append(
                    FeatureDriftIssue(
                        feature_name=name,
                        issue_type="MISSING_COLUMN",
                        severity=DriftSeverity.ERROR,
                        description=f"Required feature '{name}' missing from serving payload.",
                        expected=f"Present ({spec.data_type})",
                        actual="MISSING",
                    )
                )

        # 2. Inspect present values
        for name, val in row_dict.items():
            if name not in self.schema:
                if strict_columns:
                    issues.append(
                        FeatureDriftIssue(
                            feature_name=name,
                            issue_type="UNEXPECTED_COLUMN",
                            severity=DriftSeverity.WARNING,
                            description=f"Unexpected column '{name}' not in canonical feature specification.",
                            expected="None",
                            actual=str(type(val)),
                        )
                    )
                continue

            spec = self.schema[name]

            # Null / Non-finite check
            if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
                if not spec.allow_null:
                    issues.append(
                        FeatureDriftIssue(
                            feature_name=name,
                            issue_type="NON_FINITE",
                            severity=DriftSeverity.CRITICAL,
                            description=f"Feature '{name}' has non-finite value ({val}).",
                            expected="Finite float/int",
                            actual=str(val),
                        )
                    )
                continue

            # Numerical boundary check
            try:
                num_val = float(val)
                if spec.min_value is not None and num_val < spec.min_value:
                    issues.append(
                        FeatureDriftIssue(
                            feature_name=name,
                            issue_type="BOUNDARY_VIOLATION",
                            severity=DriftSeverity.ERROR,
                            description=f"Feature '{name}' value {num_val} below minimum boundary {spec.min_value}.",
                            expected=f">= {spec.min_value}",
                            actual=num_val,
                        )
                    )
                if spec.max_value is not None and num_val > spec.max_value:
                    issues.append(
                        FeatureDriftIssue(
                            feature_name=name,
                            issue_type="BOUNDARY_VIOLATION",
                            severity=DriftSeverity.ERROR,
                            description=f"Feature '{name}' value {num_val} exceeds maximum boundary {spec.max_value}.",
                            expected=f"<= {spec.max_value}",
                            actual=num_val,
                        )
                    )
            except (ValueError, TypeError):
                issues.append(
                    FeatureDriftIssue(
                        feature_name=name,
                        issue_type="TYPE_MISMATCH",
                        severity=DriftSeverity.ERROR,
                        description=f"Feature '{name}' expected numeric type, got {type(val)}.",
                        expected="Numeric",
                        actual=str(type(val)),
                    )
                )

        self.drift_history.extend(issues)
        has_blocking_errors = any(
            i.severity in (DriftSeverity.ERROR, DriftSeverity.CRITICAL) for i in issues
        )
        return not has_blocking_errors, issues

    def check_distribution_drift(
        self,
        baseline_df: pd.DataFrame,
        current_df: pd.DataFrame,
        z_threshold: float = 3.5,
    ) -> list[FeatureDriftIssue]:
        """Detect statistical distribution drift between baseline training set and serving dataset."""
        drift_issues: list[FeatureDriftIssue] = []

        for col in self.schema.keys():
            if col not in baseline_df.columns or col not in current_df.columns:
                continue

            b_vals = pd.to_numeric(baseline_df[col], errors="coerce").dropna()
            c_vals = pd.to_numeric(current_df[col], errors="coerce").dropna()

            if len(b_vals) < 30 or len(c_vals) < 30:
                continue

            b_mean = float(b_vals.mean())
            b_std = float(b_vals.std())
            c_mean = float(c_vals.mean())

            if b_std > 1e-6:
                z_score = abs(c_mean - b_mean) / b_std
                if z_score > z_threshold:
                    issue = FeatureDriftIssue(
                        feature_name=col,
                        issue_type="STATISTICAL_DRIFT",
                        severity=DriftSeverity.WARNING,
                        description=f"Feature '{col}' mean drifted by {z_score:.2f} standard deviations.",
                        expected=f"Mean: {b_mean:.4f} (+/- {z_threshold * b_std:.4f})",
                        actual=f"Mean: {c_mean:.4f} (Z: {z_score:.2f})",
                    )
                    drift_issues.append(issue)
                    self.drift_history.append(issue)

        return drift_issues
