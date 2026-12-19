"""Versioned Neural Prediction, Uncertainty & Abstention Contract (NI-06+).

Implements Section 6.4 structured output contracts and pure-NumPy
calibration / disagreement / abstention helpers shared across research
experiments (D:/ant_neural_research) and shadow inference (D:/ant).

Strictly analytical:
- `analytical_only` must remain True.
- `execution_authorized` must remain False.
- Never equates softmax probabilities with verified confidence.
"""

from __future__ import annotations

from enum import Enum
import math
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from neural_intelligence.contracts import (
    CLASS_MAPPING_V2_NEURAL,
    FEATURE_SCHEMA_V2_VERSION,
    NEURAL_CONTRACT_VERSION,
)


class AbstentionReason(str, Enum):
    """Explicit abstention codes explaining why a prediction is withheld."""

    NONE = "NONE"
    INSUFFICIENT_CONFIDENCE = "INSUFFICIENT_CONFIDENCE"
    HIGH_EPISTEMIC_UNCERTAINTY = "HIGH_EPISTEMIC_UNCERTAINTY"
    MODEL_DISAGREEMENT = "MODEL_DISAGREEMENT"
    CONFORMAL_AMBIGUOUS = "CONFORMAL_AMBIGUOUS"
    ANOMALY_OOD_QUARANTINE = "ANOMALY_OOD_QUARANTINE"
    TURBULENT_REGIME_CAUTION = "TURBULENT_REGIME_CAUTION"
    LOW_NET_EXPECTED_RETURN = "LOW_NET_EXPECTED_RETURN"
    MISSING_OR_STALE_FEATURES = "MISSING_OR_STALE_FEATURES"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"


class DirectionalProbabilities(BaseModel):
    """Canonical V2 probability simplex {SELL, NEUTRAL, BUY}."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sell: float = Field(ge=0.0, le=1.0)
    neutral: float = Field(ge=0.0, le=1.0)
    buy: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_simplex(self) -> "DirectionalProbabilities":
        total = self.sell + self.neutral + self.buy
        if not math.isfinite(total) or abs(total - 1.0) > 1e-3:
            raise ValueError(f"DirectionalProbabilities must sum to 1.0, got {total}")
        return self

    def as_array(self) -> np.ndarray:
        return np.array([self.sell, self.neutral, self.buy], dtype=float)


class NeuralPredictionContractV1(BaseModel):
    """Formal versioned prediction contract matching Master Directive Section 6.4."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_version: str = NEURAL_CONTRACT_VERSION
    prediction_id: str
    instrument: str
    market: str
    timeframe: str
    prediction_horizon_bars: int = Field(gt=0)
    action: Literal["BUY", "SELL", "HOLD", "ABSTAIN"]
    abstained: bool
    abstention_reason: AbstentionReason = AbstentionReason.NONE
    abstention_reasons: list[AbstentionReason] = Field(default_factory=list)
    directional_probabilities: DirectionalProbabilities
    expected_return_bps: float | None = None
    expected_return_q10_bps: float | None = None
    expected_return_q50_bps: float | None = None
    expected_return_q90_bps: float | None = None
    uncertainty: float = Field(ge=0.0, le=1.0)
    calibrated_confidence: float = Field(ge=0.0, le=1.0)
    model_disagreement: float = Field(ge=0.0, le=1.0)
    conformal_set: list[Literal["SELL", "NEUTRAL", "BUY"]] = Field(default_factory=list)
    regime: str
    anomaly_score: float = Field(ge=0.0, le=1.0)
    anomaly_mse: float | None = None
    data_provenance: dict[str, Any]
    feature_schema_version: str = FEATURE_SCHEMA_V2_VERSION
    class_mapping_version: str = CLASS_MAPPING_V2_NEURAL
    model_identities: list[dict[str, str]]
    prediction_timestamp_utc: str
    expiry_timestamp_utc: str
    analytical_only: Literal[True] = True
    execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def _validate_abstention_consistency(self) -> "NeuralPredictionContractV1":
        if self.abstained and self.action != "ABSTAIN":
            raise ValueError("Contract with abstained=True must set action='ABSTAIN'.")
        if self.abstained and self.abstention_reason == AbstentionReason.NONE and not self.abstention_reasons:
            raise ValueError("Abstained contract must supply at least one AbstentionReason.")
        return self


def shannon_entropy_normalized(probas: np.ndarray) -> np.ndarray:
    """Compute normalized Shannon entropy H(p)/ln(3) in [0, 1] for shape (..., 3)."""
    p = np.clip(np.asarray(probas, dtype=float), 1e-12, 1.0)
    p = p / p.sum(axis=-1, keepdims=True)
    return np.clip(-np.sum(p * np.log(p), axis=-1) / math.log(3.0), 0.0, 1.0)


def jensen_shannon_divergence_normalized(member_probas: np.ndarray) -> np.ndarray:
    """Compute cross-model JS divergence across members with shape (M, N, 3) -> (N,) in [0, 1]."""
    arr = np.clip(np.asarray(member_probas, dtype=float), 1e-12, 1.0)
    arr = arr / arr.sum(axis=-1, keepdims=True)
    mean_p = np.mean(arr, axis=0)
    h_mean = shannon_entropy_normalized(mean_p)
    mean_h = np.mean(shannon_entropy_normalized(arr), axis=0)
    return np.clip(h_mean - mean_h, 0.0, 1.0)


def conformal_prediction_sets(
    probas: np.ndarray,
    score_threshold_q: float,
    *,
    class_names: tuple[str, str, str] = ("SELL", "NEUTRAL", "BUY"),
) -> list[list[str]]:
    """Build split conformal label sets C(x) = {c : 1 - p_c(x) <= q}."""
    p = np.clip(np.asarray(probas, dtype=float), 0.0, 1.0)
    min_prob = max(0.0, 1.0 - float(score_threshold_q))
    sets: list[list[str]] = []
    for row in p:
        chosen = [class_names[i] for i in range(3) if float(row[i]) >= min_prob]
        if not chosen:
            chosen = [class_names[int(np.argmax(row))]]
        sets.append(chosen)
    return sets


def evaluate_abstention_gate(
    *,
    probas: np.ndarray,
    disagreement: np.ndarray,
    anomaly_mse: np.ndarray | None = None,
    tau_ood_quarantine: float | None = None,
    epistemic_uncertainty: np.ndarray | None = None,
    max_uncertainty: float | None = None,
    max_disagreement: float | None = None,
    expected_ret_bps: np.ndarray | None = None,
    min_abs_expected_ret_bps: float = 0.0,
    conformal_sets: list[list[str]] | None = None,
    require_conformal_singleton: bool = False,
    min_dir_prob: float = 0.42,
    min_margin: float = 0.05,
) -> tuple[np.ndarray, list[list[AbstentionReason]]]:
    """Apply deterministic NI-06 abstention rules returning actions (0=SELL,1=NEUTRAL/ABSTAIN,2=BUY) and reasons.

    Note: BUY/SELL signals blocked by governance/uncertainty/OOD/margin revert safely to NEUTRAL(1)
    along with explicit structured AbstentionReason metadata.
    """
    p = np.asarray(probas, dtype=float)
    n = len(p)
    pred_cls = np.argmax(p, axis=1)
    sorted_p = np.sort(p, axis=1)
    margin = sorted_p[:, -1] - sorted_p[:, -2]
    max_p = sorted_p[:, -1]

    actions = np.ones(n, dtype=int)  # 1 = HOLD / ABSTAIN / NO-TRADE
    reasons_all: list[list[AbstentionReason]] = [[] for _ in range(n)]

    for i in range(n):
        reasons: list[AbstentionReason] = []
        c = int(pred_cls[i])
        if c == 1:
            # Neutral class prediction naturally stays non-directional
            reasons_all[i] = reasons
            continue

        if anomaly_mse is not None and tau_ood_quarantine is not None and float(anomaly_mse[i]) >= tau_ood_quarantine:
            reasons.append(AbstentionReason.ANOMALY_OOD_QUARANTINE)
        if max_disagreement is not None and float(disagreement[i]) > max_disagreement:
            reasons.append(AbstentionReason.MODEL_DISAGREEMENT)
        if epistemic_uncertainty is not None and max_uncertainty is not None and float(epistemic_uncertainty[i]) > max_uncertainty:
            reasons.append(AbstentionReason.HIGH_EPISTEMIC_UNCERTAINTY)
        if require_conformal_singleton and conformal_sets is not None:
            cset = conformal_sets[i]
            expected_label = "BUY" if c == 2 else "SELL"
            if len(cset) != 1 or cset[0] != expected_label:
                reasons.append(AbstentionReason.CONFORMAL_AMBIGUOUS)
        if expected_ret_bps is not None and min_abs_expected_ret_bps > 0.0:
            signed_ret = float(expected_ret_bps[i]) if c == 2 else -float(expected_ret_bps[i])
            if signed_ret < min_abs_expected_ret_bps:
                reasons.append(AbstentionReason.LOW_NET_EXPECTED_RETURN)
        if float(max_p[i]) < min_dir_prob or float(margin[i]) < min_margin:
            reasons.append(AbstentionReason.INSUFFICIENT_CONFIDENCE)

        if not reasons:
            actions[i] = c
        reasons_all[i] = reasons

    return actions, reasons_all
