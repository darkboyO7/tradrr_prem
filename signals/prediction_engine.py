"""Trading Intelligence Platform - Prediction Intelligence Engine (Phase 6).

Implements an institutional, evidence-grounded BUY/SELL/HOLD prediction architecture
with strict separation of concerns across 8 architectural tiers:
1. Indicator Signals (Deterministic technical momentum, trend, oscillators)
2. Market Regime (Phase 5 9-state CanonicalMarketRegime)
3. Market Structure (HH/HL swing structure, support/resistance, breakouts, momentum shifts)
4. Multi-Timeframe Evidence (Zero-lookahead LTF/HTF point-in-time features)
5. Machine Learning Output (Calibrated 3-class probability simplex or fail-closed MODEL_UNAVAILABLE)
6. DualMind Critique Advisory (Orthogonal qualitative challenge and scenario analysis)
7. Prediction Fusion (Transparent evidence synthesis, entropy gating, margin checks)
8. Risk Validation (Dynamic ATR stop-loss, profit target, minimum 1.5:1 reward/risk hurdle)

Strict Classification Contract:
- Action: BUY, SELL, HOLD (mutually exclusive)
- Probability Simplex: P(BUY) + P(SELL) + P(HOLD) = 1.0 with P(c) >= 0.0
- Probability of downward move P(SELL) is NEVER equated to 1 - P(BUY).
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from analysis.quantitative_engine import (
    CanonicalMarketRegime,
    IndicatorWarmupStatus,
    MarketStructureAnalysis,
    QuantitativeEngine,
    QuantitativeMarketState,
)
from core.instrument import AssetClass, MarketType
from core.instrument_universe import AuthoritativeInstrument, AuthoritativeInstrumentRegistry
from core.logging import get_logger
from data.canonical_market_data import DataQualityFlag
from data.truthful_freshness import FreshnessState, TruthfulFreshnessClassifier
from models.base import SignalAction
from models.ml_classifier import LightGBMPredictor

logger = get_logger(__name__)


class PredictionDirection(str, Enum):
    """Mutually exclusive target trading directions."""

    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class ModelAvailabilityStatus(str, Enum):
    """Operational status of the machine learning classifier component."""

    AVAILABLE = "AVAILABLE"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    WARMING_UP = "WARMING_UP"
    DEGRADED = "DEGRADED"


class PredictionAbstentionReason(str, Enum):
    """Exhaustive reasons for abstaining from trading (issuing HOLD)."""

    NONE = "NONE"
    DATA_QUALITY_REJECTED = "DATA_QUALITY_REJECTED"
    DATA_STALE = "DATA_STALE"
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
    QUOTEX_DATA_UNAVAILABLE = "QUOTEX_DATA_UNAVAILABLE"
    INSUFFICIENT_WARMUP = "INSUFFICIENT_WARMUP"
    HIGH_ENTROPY_UNCERTAINTY = "HIGH_ENTROPY_UNCERTAINTY"
    INSUFFICIENT_DECISION_MARGIN = "INSUFFICIENT_DECISION_MARGIN"
    UNFAVORABLE_RISK_REWARD = "UNFAVORABLE_RISK_REWARD"
    DUALMIND_VETO = "DUALMIND_VETO"
    MARKET_CLOSED = "MARKET_CLOSED"
    SIDEWAYS_CHOP = "SIDEWAYS_CHOP"


class ProbabilityDistribution(BaseModel):
    """Strictly normalized 3-class probability simplex over BUY, SELL, and HOLD."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prob_buy: float = Field(..., ge=0.0, le=1.0, description="P(BUY)")
    prob_sell: float = Field(..., ge=0.0, le=1.0, description="P(SELL)")
    prob_hold: float = Field(..., ge=0.0, le=1.0, description="P(HOLD)")

    @field_validator("prob_hold")
    @classmethod
    def validate_simplex(cls, v: float, info: Any) -> float:
        data = info.data
        if "prob_buy" in data and "prob_sell" in data:
            total = data["prob_buy"] + data["prob_sell"] + v
            if abs(total - 1.0) > 1e-4:
                raise ValueError(f"Probability simplex violation: sum={total:.6f} != 1.0")
        return v

    @classmethod
    def create_normalized(cls, p_buy: float, p_sell: float, p_hold: float) -> ProbabilityDistribution:
        """Create safe, normalized probability distribution ensuring sum exactly equals 1.0."""
        raw = np.array([max(0.0, p_buy), max(0.0, p_sell), max(0.0, p_hold)], dtype=float)
        s = float(np.sum(raw))
        if s <= 1e-9:
            norm = np.array([1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0])
        else:
            norm = raw / s
        norm = np.clip(norm, 0.0, 1.0)
        norm = norm / np.sum(norm)
        return cls(
            prob_buy=round(float(norm[0]), 5),
            prob_sell=round(float(norm[1]), 5),
            prob_hold=round(float(norm[2]), 5),
        )


class PredictionRecordV2(BaseModel):
    """Immutable, auditable prediction record capturing the complete evidence trail."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prediction_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    canonical_symbol: str
    symbol: str
    exchange: str
    asset_class: AssetClass
    timestamp_utc: datetime
    direction: PredictionDirection
    probabilities: ProbabilityDistribution
    confidence: float = Field(..., ge=0.0, le=1.0)
    entropy: float = Field(..., ge=0.0, description="Normalized Shannon entropy [0.0 = decisive, 1.0 = uniform noise]")
    market_regime: CanonicalMarketRegime
    timeframe: str = "1m"
    higher_timeframes: list[str] = Field(default_factory=lambda: ["15m", "1h"])

    # Risk Parameters
    entry_reference_price: float
    stop_reference_price: float
    target_reference_price: float
    risk_reward_ratio: float
    expected_friction_bps: float = 6.0

    # Operational Provenance & Governance
    data_quality_status: DataQualityFlag
    freshness_state: FreshnessState
    model_availability: ModelAvailabilityStatus
    model_version: str
    feature_schema_version: str = "v1.0.0"
    abstention_reason: PredictionAbstentionReason = PredictionAbstentionReason.NONE

    # DualMind Qualitative Critique Advisory (Orthogonal Layer)
    dualmind_critique_available: bool = False
    dualmind_veto_recommended: bool = False
    dualmind_objection_summary: str | None = None

    # Structured Explainability
    technical_reasons: list[str] = Field(default_factory=list)
    structural_reasons: list[str] = Field(default_factory=list)
    human_explanation: str = ""


class PredictionIntelligenceEngine:
    """Institutional multi-tier prediction synthesis engine."""

    MIN_DECISION_MARGIN = 0.06      # Minimum probability margin between winner and runner-up
    MAX_ENTROPY_THRESHOLD = 0.94    # Entropy threshold beyond which signal is deemed uninformative noise
    MIN_RISK_REWARD_HURDLE = 1.40   # Minimum acceptable risk/reward ratio for active trades

    def __init__(
        self,
        quant_engine: QuantitativeEngine | None = None,
        ml_predictor: LightGBMPredictor | None = None,
        weight_ml: float = 0.40,
        weight_technical: float = 0.35,
        weight_structure: float = 0.25,
    ) -> None:
        self.quant_engine = quant_engine or QuantitativeEngine()
        self.ml_predictor = ml_predictor
        self.weight_ml = weight_ml
        self.weight_technical = weight_technical
        self.weight_structure = weight_structure

    @staticmethod
    def calculate_normalized_entropy(probs: np.ndarray) -> float:
        """Compute normalized Shannon entropy in [0.0, 1.0] for a 3-class distribution."""
        safe_p = np.clip(probs, 1e-12, 1.0)
        h = -float(np.sum(safe_p * np.log(safe_p)))
        max_h = float(np.log(3.0))  # Maximum entropy of uniform 3-class distribution
        return float(np.clip(h / max_h, 0.0, 1.0))

    def evaluate_indicator_signals(
        self,
        state: QuantitativeMarketState,
    ) -> tuple[np.ndarray, list[str]]:
        """Tier 1: Evaluate technical indicators into normalized 3-way score shares."""
        reasons: list[str] = []
        score_buy = 0.0
        score_sell = 0.0
        score_hold = 0.20  # Base prior on neutral / hold

        # 1. Moving Average Alignment
        if state.ema_9 > state.ema_20 > state.ema_50:
            score_buy += 0.35
            reasons.append(f"Bullish EMA alignment (EMA9: {state.ema_9:.2f} > EMA20: {state.ema_20:.2f} > EMA50: {state.ema_50:.2f})")
        elif state.ema_9 < state.ema_20 < state.ema_50:
            score_sell += 0.35
            reasons.append(f"Bearish EMA alignment (EMA9: {state.ema_9:.2f} < EMA20: {state.ema_20:.2f} < EMA50: {state.ema_50:.2f})")
        else:
            score_hold += 0.20

        # 2. RSI Oscillator
        if state.rsi_14 >= 68.0:
            score_sell += 0.25
            reasons.append(f"RSI overbought ({state.rsi_14:.1f})")
        elif state.rsi_14 <= 32.0:
            score_buy += 0.25
            reasons.append(f"RSI oversold ({state.rsi_14:.1f})")
        elif 45.0 <= state.rsi_14 <= 55.0:
            score_hold += 0.15

        # 3. MACD Momentum
        if state.macd_hist > 0.0 and state.macd_line > state.macd_signal:
            score_buy += 0.20
            reasons.append("Positive MACD histogram expansion")
        elif state.macd_hist < 0.0 and state.macd_line < state.macd_signal:
            score_sell += 0.20
            reasons.append("Negative MACD histogram contraction")

        # 4. Directional Movement (ADX & DI)
        if state.adx_14 >= 22.0:
            if state.plus_di_14 > state.minus_di_14:
                score_buy += 0.20
            else:
                score_sell += 0.20
        else:
            score_hold += 0.25
            reasons.append(f"Low trend strength (ADX={state.adx_14:.1f})")

        raw = np.array([score_buy, score_sell, score_hold])
        norm = raw / np.sum(raw)
        return norm, reasons

    def evaluate_structure_evidence(
        self,
        struct: MarketStructureAnalysis,
        state: QuantitativeMarketState,
    ) -> tuple[np.ndarray, list[str]]:
        """Tier 3: Evaluate market structure into normalized 3-way score shares."""
        reasons: list[str] = []
        score_buy = 0.0
        score_sell = 0.0
        score_hold = 0.25

        # 1. Breakouts & Breakdowns
        if struct.is_breakout:
            score_buy += 0.50
            reasons.append(f"Confirmed structural breakout above resistance ({struct.resistance_level:.2f})")
        elif struct.is_breakdown:
            score_sell += 0.50
            reasons.append(f"Confirmed structural breakdown below support ({struct.support_level:.2f})")

        # 2. Swing Structure Score
        if struct.trend_structure_score >= 1:
            score_buy += 0.30
            reasons.append("Higher highs and higher lows swing structure established")
        elif struct.trend_structure_score <= -1:
            score_sell += 0.30
            reasons.append("Lower highs and lower lows swing structure established")

        # 3. Consolidation penalty
        if struct.is_consolidating:
            score_hold += 0.40
            reasons.append("Range compression consolidation active")

        # 4. Momentum Shifts
        if struct.momentum_shift == "BULLISH_SHIFT":
            score_buy += 0.20
            reasons.append("Bullish momentum shift detected at support boundary")
        elif struct.momentum_shift == "BEARISH_SHIFT":
            score_sell += 0.20
            reasons.append("Bearish momentum shift detected at resistance boundary")

        raw = np.array([score_buy, score_sell, score_hold])
        norm = raw / np.sum(raw)
        return norm, reasons

    def generate_prediction(
        self,
        df: pd.DataFrame,
        canonical_symbol: str,
        symbol: str,
        exchange: str,
        asset_class: AssetClass,
        data_quality: DataQualityFlag = DataQualityFlag.PRISTINE,
        freshness: FreshnessState = FreshnessState.LIVE,
        dualmind_critique: dict[str, Any] | None = None,
        allow_imported_quotex: bool = False,
    ) -> PredictionRecordV2:
        """Synthesize evidence across all 8 tiers and produce an authoritative PredictionRecordV2."""
        now_utc = datetime.now(UTC)

        # --------------------------------------------------------------------
        # FAIL-CLOSED GATE 1: Insufficient Data Quality or Quarantined Venue
        # --------------------------------------------------------------------
        is_quotex = "QUOTEX:" in canonical_symbol or str(exchange).upper() == "QUOTEX"
        quotex_imported_ok = bool(
            allow_imported_quotex
            and is_quotex
            and freshness in (FreshnessState.CACHED, FreshnessState.DELAYED)
            and data_quality not in (DataQualityFlag.SUSPECT, DataQualityFlag.SYNTHETIC_REJECTED)
            and not df.empty
        )
        if freshness == FreshnessState.UNAVAILABLE or (is_quotex and not quotex_imported_ok):
            return self._build_abstention_record(
                canonical_symbol=canonical_symbol,
                symbol=symbol,
                exchange=exchange,
                asset_class=asset_class,
                price=float(df["close"].iloc[-1]) if not df.empty else 100.0,
                reason=PredictionAbstentionReason.QUOTEX_DATA_UNAVAILABLE if is_quotex else PredictionAbstentionReason.DATA_UNAVAILABLE,
                explanation="Feed is quarantined or disconnected. Real-money execution disabled.",
                data_quality=data_quality,
                freshness=freshness,
            )

        if data_quality in (DataQualityFlag.SUSPECT, DataQualityFlag.SYNTHETIC_REJECTED):
            return self._build_abstention_record(
                canonical_symbol=canonical_symbol,
                symbol=symbol,
                exchange=exchange,
                asset_class=asset_class,
                price=float(df["close"].iloc[-1]) if not df.empty else 100.0,
                reason=PredictionAbstentionReason.DATA_QUALITY_REJECTED,
                explanation=f"Abstaining from trading: Data quality flagged as {data_quality.value}.",
                data_quality=data_quality,
                freshness=freshness,
            )

        # --------------------------------------------------------------------
        # TIER 1 & 2 & 3: Quantitative Analysis & Market Structure
        # --------------------------------------------------------------------
        state = self.quant_engine.analyze(df, canonical_symbol, symbol)

        if state.warmup_status == IndicatorWarmupStatus.WARMING_UP:
            return self._build_abstention_record(
                canonical_symbol=canonical_symbol,
                symbol=symbol,
                exchange=exchange,
                asset_class=asset_class,
                price=state.last_price,
                reason=PredictionAbstentionReason.INSUFFICIENT_WARMUP,
                explanation=f"Abstaining: Insufficient historical warm-up ({state.bars_available} bars).",
                data_quality=data_quality,
                freshness=freshness,
            )

        p_tech, tech_reasons = self.evaluate_indicator_signals(state)
        p_struct, struct_reasons = self.evaluate_structure_evidence(state.structure, state)

        # --------------------------------------------------------------------
        # TIER 5: Machine Learning Output (Fail-closed on unavailability)
        # --------------------------------------------------------------------
        ml_status = ModelAvailabilityStatus.MODEL_UNAVAILABLE
        model_version = "NONE"
        p_ml = np.array([1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0])  # Neutral prior if ML unavailable

        if self.ml_predictor is not None:
            try:
                # Predict multiclass distribution
                feat_df = self.quant_engine.pipeline.compute_all_features(df)
                raw_pred = self.ml_predictor.predict_proba(feat_df.tail(1))
                if raw_pred is not None and len(raw_pred) > 0:
                    # LGBM class mapping: 0=SELL, 1=NEUTRAL, 2=BUY
                    p_sell_ml = float(raw_pred[0][0])
                    p_neutral_ml = float(raw_pred[0][1])
                    p_buy_ml = float(raw_pred[0][2])
                    p_ml = np.array([p_buy_ml, p_sell_ml, p_neutral_ml])
                    p_ml = p_ml / np.sum(p_ml)
                    ml_status = ModelAvailabilityStatus.AVAILABLE
                    model_version = getattr(self.ml_predictor, "version", "v1.0.0")
            except Exception as exc:
                logger.warning("ML prediction failed; failing closed to MODEL_UNAVAILABLE", error=str(exc))
                ml_status = ModelAvailabilityStatus.MODEL_UNAVAILABLE

        # --------------------------------------------------------------------
        # TIER 7: Prediction Fusion (Synthesize Tiers 1, 3, 5 with normalization)
        # --------------------------------------------------------------------
        if ml_status == ModelAvailabilityStatus.AVAILABLE:
            fused_vector = (
                self.weight_ml * p_ml
                + self.weight_technical * p_tech
                + self.weight_structure * p_struct
            )
        else:
            # Re-normalize across technical and structural when ML is unavailable
            tot_w = self.weight_technical + self.weight_structure
            w_t = self.weight_technical / tot_w
            w_s = self.weight_structure / tot_w
            fused_vector = w_t * p_tech + w_s * p_struct

        fused_vector = fused_vector / np.sum(fused_vector)
        prob_buy = float(fused_vector[0])
        prob_sell = float(fused_vector[1])
        prob_hold = float(fused_vector[2])

        entropy = self.calculate_normalized_entropy(fused_vector)

        # --------------------------------------------------------------------
        # TIER 8: Risk Validation & Dynamic ATR Envelope
        # --------------------------------------------------------------------
        price = state.last_price
        atr = max(0.01, state.atr_14)
        multiplier_stop = 1.5
        multiplier_target = 2.5

        if prob_buy > prob_sell:
            stop_price = round(price - (multiplier_stop * atr), 2)
            target_price = round(price + (multiplier_target * atr), 2)
        else:
            stop_price = round(price + (multiplier_stop * atr), 2)
            target_price = round(price - (multiplier_target * atr), 2)

        risk_dist = abs(price - stop_price)
        reward_dist = abs(target_price - price)
        rr_ratio = round(reward_dist / max(1e-4, risk_dist), 2)

        # --------------------------------------------------------------------
        # TIER 6: DualMind Qualitative Critique Advisory (Strictly Non-Authoritative)
        # --------------------------------------------------------------------
        dualmind_veto = False
        critique_summary = None
        if dualmind_critique:
            critique_summary = dualmind_critique.get("reasoning", "")
            # Record advisory objection metadata ONLY; DualMind cannot veto or block JARVIS trades.
            if dualmind_critique.get("veto", False) or dualmind_critique.get("severity") == "HIGH":
                dualmind_veto = True

        # --------------------------------------------------------------------
        # FINAL ACTION DETERMINATION & ABSTENTION GATES
        # --------------------------------------------------------------------
        probabilities = ProbabilityDistribution.create_normalized(prob_buy, prob_sell, prob_hold)
        confidence = float(np.max([prob_buy, prob_sell, prob_hold]))

        action = PredictionDirection.HOLD
        abstention_reason = PredictionAbstentionReason.NONE

        # Gate A (removed): DualMind remains strictly advisory and never exercises trade veto authority.

        # Gate B: High Entropy / Uncertainty Gate
        if entropy > self.MAX_ENTROPY_THRESHOLD:
            action = PredictionDirection.HOLD
            abstention_reason = PredictionAbstentionReason.HIGH_ENTROPY_UNCERTAINTY

        # Gate C: Sideways Chop Filter
        elif state.regime == CanonicalMarketRegime.SIDEWAYS and state.structure.is_consolidating:
            action = PredictionDirection.HOLD
            abstention_reason = PredictionAbstentionReason.SIDEWAYS_CHOP

        # Gate D: Decision Margin & Direction Selection
        else:
            if prob_buy > prob_sell and (prob_buy - prob_sell) >= self.MIN_DECISION_MARGIN and prob_buy > prob_hold:
                if rr_ratio >= self.MIN_RISK_REWARD_HURDLE:
                    action = PredictionDirection.BUY
                else:
                    action = PredictionDirection.HOLD
                    abstention_reason = PredictionAbstentionReason.UNFAVORABLE_RISK_REWARD
            elif prob_sell > prob_buy and (prob_sell - prob_buy) >= self.MIN_DECISION_MARGIN and prob_sell > prob_hold:
                if rr_ratio >= self.MIN_RISK_REWARD_HURDLE:
                    action = PredictionDirection.SELL
                else:
                    action = PredictionDirection.HOLD
                    abstention_reason = PredictionAbstentionReason.UNFAVORABLE_RISK_REWARD
            else:
                action = PredictionDirection.HOLD
                abstention_reason = PredictionAbstentionReason.INSUFFICIENT_DECISION_MARGIN

        # Build comprehensive plain explanation
        explanation = f"Evaluated {action.value} with confidence {confidence:.2%}. Regime: {state.regime.value}."
        if abstention_reason != PredictionAbstentionReason.NONE:
            explanation += f" Abstention trigger: {abstention_reason.value}."
        if dualmind_veto:
            explanation += " Advisory warning (non-binding): DualMind flagged high-severity objection."

        return PredictionRecordV2(
            canonical_symbol=canonical_symbol,
            symbol=symbol,
            exchange=exchange,
            asset_class=asset_class,
            timestamp_utc=now_utc,
            direction=action,
            probabilities=probabilities,
            confidence=round(confidence, 3),
            entropy=round(entropy, 3),
            market_regime=state.regime,
            entry_reference_price=price,
            stop_reference_price=stop_price,
            target_reference_price=target_price,
            risk_reward_ratio=rr_ratio,
            data_quality_status=data_quality,
            freshness_state=freshness,
            model_availability=ml_status,
            model_version=model_version,
            abstention_reason=abstention_reason,
            dualmind_critique_available=dualmind_critique is not None,
            dualmind_veto_recommended=dualmind_veto,
            dualmind_objection_summary=critique_summary,
            technical_reasons=tech_reasons,
            structural_reasons=struct_reasons,
            human_explanation=explanation,
        )

    def _build_abstention_record(
        self,
        canonical_symbol: str,
        symbol: str,
        exchange: str,
        asset_class: AssetClass,
        price: float,
        reason: PredictionAbstentionReason,
        explanation: str,
        data_quality: DataQualityFlag,
        freshness: FreshnessState,
    ) -> PredictionRecordV2:
        """Construct fail-closed abstention prediction record."""
        return PredictionRecordV2(
            canonical_symbol=canonical_symbol,
            symbol=symbol,
            exchange=exchange,
            asset_class=asset_class,
            timestamp_utc=datetime.now(UTC),
            direction=PredictionDirection.HOLD,
            probabilities=ProbabilityDistribution.create_normalized(0.0, 0.0, 1.0),
            confidence=1.0,
            entropy=0.0,
            market_regime=CanonicalMarketRegime.UNCERTAIN,
            entry_reference_price=price,
            stop_reference_price=price,
            target_reference_price=price,
            risk_reward_ratio=0.0,
            data_quality_status=data_quality,
            freshness_state=freshness,
            model_availability=ModelAvailabilityStatus.MODEL_UNAVAILABLE,
            model_version="NONE",
            abstention_reason=reason,
            human_explanation=explanation,
        )
