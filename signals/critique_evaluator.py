"""JARVIS Critique Evaluator (Phase 3B).

Evaluates DualMind qualitative critiques against the original quantitative prediction.
Enforces strict advisory-mode isolation:
- Critiques are advisory-only in Phase 3B.
- Critiques NEVER automatically override quantitative predictions or authorize trades directly.
- Performs factual sanity audits to detect and disqualify hallucinations or contradictory quotes.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from bridge.schemas import (
    CritiqueRecommendationEnum,
    DualMindCritiqueResponseV1,
    EvidenceAttributionEnum,
    JarvisIntelligenceRequestV1,
    ObjectionSeverityEnum,
    SignalActionEnum,
)

logger = logging.getLogger("jarvis.signals.critique_evaluator")


@dataclass
class EvaluatedCritiqueRecord:
    """Standardized evaluation record capturing qualitative impact and advisory decisions."""

    request_id: str
    response_id: str
    canonical_symbol: str
    timestamp_utc: datetime
    original_action: SignalActionEnum
    original_confidence: float
    recommendation: CritiqueRecommendationEnum
    critique_confidence: float
    epistemic_uncertainty: float
    factual_integrity_passed: bool
    discordance_reasons: list[str] = field(default_factory=list)
    advisory_verdict: str = "ADVISORY_CONFIRMED"
    advisory_sizing_multiplier: float = 1.0
    effective_action: SignalActionEnum = SignalActionEnum.NO_TRADE
    advisory_mode_active: bool = True
    trade_authorized: bool = False
    synthesis_summary: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "response_id": self.response_id,
            "canonical_symbol": self.canonical_symbol,
            "timestamp_utc": self.timestamp_utc.isoformat(),
            "original_action": self.original_action.value,
            "original_confidence": self.original_confidence,
            "recommendation": self.recommendation.value,
            "critique_confidence": self.critique_confidence,
            "epistemic_uncertainty": self.epistemic_uncertainty,
            "factual_integrity_passed": self.factual_integrity_passed,
            "discordance_reasons": self.discordance_reasons,
            "advisory_verdict": self.advisory_verdict,
            "advisory_sizing_multiplier": self.advisory_sizing_multiplier,
            "effective_action": self.effective_action.value,
            "advisory_mode_active": self.advisory_mode_active,
            "trade_authorized": self.trade_authorized,
            "synthesis_summary": self.synthesis_summary,
            "notes": self.notes,
        }


class JarvisCritiqueEvaluator:
    """Evaluates DualMind critiques under strict advisory-only safety controls."""

    def __init__(self, advisory_mode: bool = True) -> None:
        self.advisory_mode = bool(advisory_mode)

    def evaluate(
        self,
        request: JarvisIntelligenceRequestV1,
        critique: DualMindCritiqueResponseV1,
    ) -> EvaluatedCritiqueRecord:
        """Evaluate a critique and compute advisory sizing and verdicts."""
        now_utc = datetime.now(UTC)
        original_action = request.quantitative_proposal.action
        orig_conf = request.quantitative_proposal.composite_confidence

        # 1. Factual Sanity Audit
        factual_passed, discordance = self._audit_factual_integrity(request, critique)

        notes: list[str] = []
        if not factual_passed:
            notes.append("CRITIQUE_FACTUAL_DISCORDANCE: Critique claims conflict with verified request facts")
            advisory_verdict = "ADVISORY_DISQUALIFIED_FACTUAL_ERROR"
            advisory_sizing = 1.0
        else:
            # 2. Derive advisory verdict & sizing multiplier
            rec = critique.recommendation
            c_conf = critique.critique_confidence
            c_uncert = critique.epistemic_uncertainty

            if rec == CritiqueRecommendationEnum.SUPPORT:
                advisory_verdict = "ADVISORY_CONFIRMED"
                # Sizing boost up to 1.25x if confidence is high and uncertainty low
                advisory_sizing = min(1.25, max(1.0, 1.0 + (0.25 * (c_conf - 0.50) * (1.0 - c_uncert))))
                notes.append("DualMind supports quantitative hypothesis; sizing validated")

            elif rec == CritiqueRecommendationEnum.CHALLENGE:
                has_high_severity = any(
                    f.failure_impact in (ObjectionSeverityEnum.HIGH, ObjectionSeverityEnum.CRITICAL)
                    for f in critique.fragile_assumptions
                ) or any(
                    r.severity in (ObjectionSeverityEnum.HIGH, ObjectionSeverityEnum.CRITICAL)
                    for r in critique.identified_risks
                )

                if has_high_severity and c_conf >= 0.70:
                    advisory_verdict = "ADVISORY_VETO"
                    advisory_sizing = 0.0
                    notes.append("DualMind identifies high-severity fatal flaw; advisory recommends VETO")
                else:
                    advisory_verdict = "ADVISORY_DOWNSCALE"
                    advisory_sizing = 0.50
                    notes.append("DualMind identifies moderate contradiction; advisory recommends 50% downscale")

            else:  # INSUFFICIENT_EVIDENCE
                advisory_verdict = "ADVISORY_CONSERVATIVE"
                advisory_sizing = 0.50
                notes.append("DualMind reports high epistemic uncertainty; advisory recommends defensive sizing")

        # 3. Advisory Safety Enforcement:
        # In advisory mode, critiques NEVER override the original quantitative decision
        effective_action = original_action

        return EvaluatedCritiqueRecord(
            request_id=request.request_id,
            response_id=critique.response_id,
            canonical_symbol=request.instrument.canonical_symbol,
            timestamp_utc=now_utc,
            original_action=original_action,
            original_confidence=orig_conf,
            recommendation=critique.recommendation,
            critique_confidence=critique.critique_confidence,
            epistemic_uncertainty=critique.epistemic_uncertainty,
            factual_integrity_passed=factual_passed,
            discordance_reasons=discordance,
            advisory_verdict=advisory_verdict,
            advisory_sizing_multiplier=round(advisory_sizing, 2),
            effective_action=effective_action,
            advisory_mode_active=self.advisory_mode,
            trade_authorized=False,  # Critiques never authorize trades directly
            synthesis_summary=critique.synthesis_summary,
            notes=notes,
        )

    def _audit_factual_integrity(
        self,
        request: JarvisIntelligenceRequestV1,
        critique: DualMindCritiqueResponseV1,
    ) -> tuple[bool, list[str]]:
        """Verify that critique claims tagged as SUPPLIED_QUANT_FACT do not hallucinate numbers."""
        discordance: list[str] = []

        all_facts = [
            item for item in (critique.supporting_evidence + critique.contradictory_evidence)
            if item.attribution == EvidenceAttributionEnum.SUPPLIED_QUANT_FACT
        ]

        last_price = float(getattr(request.market_state, "last_price", 0.0) or 0.0)
        atr_14 = float(getattr(request.market_state, "atr_14", 0.0) or 0.0)
        q_prop = getattr(request, "quantitative_proposal", None) or getattr(request, "proposal", None)
        raw_act = getattr(q_prop, "action", "") if q_prop is not None else ""
        expected_action = str(getattr(raw_act, "value", raw_act)).upper().strip()

        def _extract_floats(text: str) -> list[float]:
            vals: list[float] = []
            for raw in re.findall(r"(?<![A-Za-z_])[-+]?\d+(?:,\d{3})*(?:\.\d+)?", text):
                try:
                    num = float(raw.replace(",", ""))
                except ValueError:
                    continue
                if num > 0:
                    vals.append(num)
            return vals

        for fact in all_facts:
            stmt = fact.statement.lower()
            nums = _extract_floats(fact.statement)

            # Verify cited price claims match request.market_state.last_price within tolerance
            if last_price > 0 and any(kw in stmt for kw in ("last price", "current price", "price of", "spot price")):
                if nums and not any(abs(n - last_price) / last_price <= 0.02 for n in nums):
                    discordance.append(
                        f"Factual price mismatch in SUPPLIED_QUANT_FACT: '{fact.statement[:120]}' "
                        f"does not match supplied last_price={last_price:.4f}."
                    )

            # Verify cited ATR values match request.market_state.atr_14 when numeric ATR is explicitly stated
            if atr_14 > 0 and ("atr" in stmt or "atr_14" in stmt):
                # Strip literal indicator period identifier "14" before evaluating numeric magnitudes
                cleaned_stmt = re.sub(r"\batr(?:[_\s-]*14)\b", "atr", stmt)
                atr_nums = _extract_floats(cleaned_stmt)
                if atr_nums and not any(abs(n - atr_14) / max(atr_14, 1e-9) <= 0.05 for n in atr_nums):
                    discordance.append(
                        f"Factual ATR mismatch in SUPPLIED_QUANT_FACT: '{fact.statement[:120]}' "
                        f"does not match supplied atr_14={atr_14:.4f}."
                    )

            # Verify directional proposal attribution consistency
            if expected_action in ("BUY", "SELL"):
                if ("proposed buy" in stmt or "proposal: buy" in stmt) and expected_action != "BUY":
                    discordance.append(
                        f"Factual action mismatch: statement cites BUY while JARVIS proposal is {expected_action}."
                    )
                if ("proposed sell" in stmt or "proposal: sell" in stmt) and expected_action != "SELL":
                    discordance.append(
                        f"Factual action mismatch: statement cites SELL while JARVIS proposal is {expected_action}."
                    )

        return (len(discordance) == 0, discordance)
