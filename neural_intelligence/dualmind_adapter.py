"""DualMind Advisory-Only Neural Shadow Adapter (NI-08+).

Converts verified NeuralPredictionContractV1 instances into strictly sanitized,
non-authoritative advisory payloads compatible with DualMind bridge boundaries.
Preserves BridgeBaseModel(extra='forbid') cleanly without modifying bridge/schemas.py.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from neural_intelligence.prediction_contract import NeuralPredictionContractV1

_INJECTION_PATTERNS = re.compile(
    r"(?i)(ignore\s+previous|override\s+risk|force\s+order|enable\s+live|bypass\s+token|execute\s+trade)"
)


def _sanitize_text(text: str, max_len: int = 96) -> str:
    cleaned = "".join(ch for ch in str(text) if ch.isprintable())
    cleaned = _INJECTION_PATTERNS.sub("[REDACTED_POLICY_TERM]", cleaned)
    return cleaned[:max_len]


class NeuralAdvisoryContext(BaseModel):
    """Advisory-only summary passed to DualMind as analytical evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prediction_id: str
    instrument: str
    market: str
    timeframe: str
    neural_action: Literal["BUY", "SELL", "HOLD", "ABSTAIN"]
    abstained: bool
    abstention_reason: str
    calibrated_confidence: float = Field(ge=0.0, le=1.0)
    model_disagreement: float = Field(ge=0.0, le=1.0)
    anomaly_score: float = Field(ge=0.0, le=1.0)
    regime: str
    feature_schema_version: str
    trade_authorized: Literal[False] = False
    can_override_risk: Literal[False] = False
    can_modify_position_size: Literal[False] = False


def build_dualmind_neural_advisory(contract: NeuralPredictionContractV1) -> NeuralAdvisoryContext:
    """Project verified contract into sanitized read-only DualMind advisory context."""
    return NeuralAdvisoryContext(
        prediction_id=_sanitize_text(contract.prediction_id, 64),
        instrument=_sanitize_text(contract.instrument, 48),
        market=_sanitize_text(contract.market, 16),
        timeframe=_sanitize_text(contract.timeframe, 12),
        neural_action=contract.action,
        abstained=contract.abstained,
        abstention_reason=_sanitize_text(contract.abstention_reason.value, 64),
        calibrated_confidence=round(float(contract.calibrated_confidence), 4),
        model_disagreement=round(float(contract.model_disagreement), 4),
        anomaly_score=round(float(contract.anomaly_score), 4),
        regime=_sanitize_text(contract.regime, 32),
        feature_schema_version=_sanitize_text(contract.feature_schema_version, 32),
    )
