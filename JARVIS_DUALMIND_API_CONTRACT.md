# JARVIS + DualMind: Versioned Integration API Contract

**Contract Schema Version:** `2.0.0`  
**Classification:** Canonical Machine-to-Machine Interface Specification  
**Status:** Design Complete — Pending Implementation Authorization  
**Authoritative Locations:**  
- Schema Definition (JARVIS): `D:\ant\bridge\schemas.py`  
- Schema Definition (DualMind): `D:\DualMind\integrations\jarvis_schemas.py`  
**Security Boundary:** Authenticated Local Loopback Only (`127.0.0.1`)

---

## 1. Architectural Contract Overview & Versioning Policy

This document defines the formal, immutable, versioned API contract between the **JARVIS Trading Intelligence Platform** (`D:\ant`) and the **DualMind AI Multi-Agent Platform** (`D:\DualMind`).

### 1.1 Versioning Policy
- Contract versions adhere to Semantic Versioning (`MAJOR.MINOR.PATCH`).
- `MAJOR` version increments indicate breaking schema modifications (field renames, type mutations, removed fields).
- `MINOR` version increments indicate backward-compatible additions (optional fields, new diagnostic telemetry).
- `PATCH` version increments indicate documentation clarifications or validator refinements.
- Both endpoints strictly enforce validation: payloads bearing mismatched `MAJOR` versions are rejected with `HTTP 422 Unprocessable Entity` and error code `INCOMPATIBLE_SCHEMA_VERSION`.

---

## 2. Pydantic v2 Class Definitions

The following Python code represents the authoritative Pydantic v2 models to be integrated into `D:\ant\bridge\schemas.py` and `D:\DualMind\integrations\jarvis_schemas.py`.

```python
"""Authoritative Pydantic v2 DTO schemas for JARVIS-DualMind Intelligence Integration (v2.0.0)."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


# =====================================================================
# 1. ENUMS & LITERALS
# =====================================================================

class MarketTypeEnum(str, Enum):
    NSE = "NSE"
    BSE = "BSE"
    FOREX = "FOREX"
    CRYPTO = "CRYPTO"
    QUOTEX = "QUOTEX"


class AssetClassEnum(str, Enum):
    EQUITY = "EQUITY"
    INDEX = "INDEX"
    CURRENCY = "CURRENCY"
    COMMODITY = "COMMODITY"
    CRYPTO = "CRYPTO"
    DERIVATIVE = "DERIVATIVE"


class MarketSessionPhaseEnum(str, Enum):
    PRE_MARKET = "PRE_MARKET"
    REGULAR = "REGULAR"
    POST_MARKET = "POST_MARKET"
    CLOSED = "CLOSED"
    SPECIAL_AUCTION = "SPECIAL_AUCTION"


class DataFreshnessStatusEnum(str, Enum):
    LIVE_VERIFIED = "LIVE_VERIFIED"
    STALE = "STALE"
    DELAYED = "DELAYED"
    OFFLINE = "OFFLINE"


class SignalActionEnum(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    NO_TRADE = "NO_TRADE"


class CritiqueRecommendationEnum(str, Enum):
    SUPPORT = "SUPPORT"
    CHALLENGE = "CHALLENGE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


class EvidenceAttributionEnum(str, Enum):
    SUPPLIED_QUANT_FACT = "SUPPLIED_QUANT_FACT"
    INFERRED_REASONING_CLAIM = "INFERRED_REASONING_CLAIM"


class ObjectionSeverityEnum(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


# =====================================================================
# 2. BASE MODEL
# =====================================================================

class ContractBaseModel(BaseModel):
    """Strict configuration rejecting unknown extra fields."""
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# =====================================================================
# 3. REQUEST SUB-MODELS (JARVIS -> DUALMIND)
# =====================================================================

class InstrumentIdentityV1(ContractBaseModel):
    symbol: str = Field(..., description="Local trading symbol, e.g. 'TCS'")
    canonical_symbol: str = Field(..., description="Canonical qualified symbol, e.g. 'NSE:TCS'")
    market: MarketTypeEnum = Field(..., description="Exchange identifier")
    asset_class: AssetClassEnum = Field(..., description="Asset class category")
    quote_currency: str = Field(default="INR", description="Base quote currency, e.g. 'INR', 'USD'")
    lot_size: int = Field(default=1, ge=1, description="Minimum trading lot size")
    tick_size: float = Field(default=0.05, gt=0.0, description="Minimum price movement increment")


class TemporalContextV1(ContractBaseModel):
    timestamp_utc: datetime = Field(..., description="Event generation timestamp in UTC")
    exchange_local_time: str = Field(..., description="Local exchange timestamp (ISO 8601 with tz offset)")
    session_phase: MarketSessionPhaseEnum = Field(..., description="Current session state")
    source_candle_interval: str = Field(..., description="Source bar timeframe, e.g. '5m', '15m'")
    prediction_horizon: str = Field(..., description="Target forecast horizon, e.g. '25m', '1h'")
    horizon_bars: int = Field(default=5, ge=1, description="Number of bars in forecast horizon")


class MarketProvenanceV1(ContractBaseModel):
    source_provider: str = Field(..., description="Underlying quote provider, e.g. 'angel_one', 'yahoo_finance'")
    data_freshness_status: DataFreshnessStatusEnum = Field(..., description="Freshness classification")
    data_age_seconds: float = Field(ge=0.0, description="Elapsed seconds since latest tick quote")
    is_live_verified: bool = Field(..., description="True if quote was validated against real-time feed")
    feed_state: str = Field(default="ACTIVE", description="Transport state: ACTIVE, DEGRADED, REPLAY")


class QuantitativeMarketStateV1(ContractBaseModel):
    last_price: float = Field(gt=0.0, description="Latest verified traded price")
    bid_price: float | None = Field(default=None, gt=0.0, description="Best bid price")
    ask_price: float | None = Field(default=None, gt=0.0, description="Best ask price")
    spread_bps: float | None = Field(default=None, ge=0.0, description="Bid-ask spread in basis points")
    volume_24h: float = Field(ge=0.0, description="Total rolling 24-hour volume")
    atr_14: float = Field(gt=0.0, description="14-period Average True Range")
    volatility_pct: float = Field(ge=0.0, description="Annualized or normalized volatility percentage")
    trend_regime: str = Field(..., description="Identified trend regime: BULLISH, BEARISH, RANGING")
    volatility_regime: str = Field(..., description="Identified volatility regime: LOW, NORMAL, HIGH, EXTREME")
    vwap_distance_pct: float = Field(..., description="Percentage deviation from Volume Weighted Average Price")
    relative_volume_20: float = Field(ge=0.0, description="Ratio of current volume to 20-period average")


class QuantPredictionProposalV1(ContractBaseModel):
    model_version: str = Field(..., description="Production champion model identifier")
    feature_pipeline_version: str = Field(..., description="Version of feature extraction engine")
    action: SignalActionEnum = Field(..., description="Proposed action: BUY, SELL, NO_TRADE")
    buy_probability: float = Field(ge=0.0, le=1.0, description="Calibrated class probability for BUY")
    sell_probability: float = Field(ge=0.0, le=1.0, description="Calibrated class probability for SELL")
    no_trade_probability: float = Field(ge=0.0, le=1.0, description="Calibrated class probability for NO_TRADE")
    composite_confidence: float = Field(ge=0.0, le=1.0, description="Multi-source composite fusion confidence")
    epistemic_uncertainty: float = Field(ge=0.0, le=1.0, description="Model entropy / uncertainty metric")
    entry_price: float = Field(gt=0.0, description="Target execution entry price")
    stop_loss_price: float = Field(gt=0.0, description="Protective stop-loss price")
    take_profit_price: float = Field(gt=0.0, description="Primary profit target price")
    risk_reward_ratio: float = Field(gt=0.0, description="Ratio of profit distance to stop distance")
    expected_friction_bps: float = Field(ge=0.0, description="Estimated total round-trip friction in basis points")
    break_even_win_rate_pct: float = Field(ge=0.0, le=100.0, description="Required win-rate to break even given R:R and fees")


class ContributingEvidenceItemV1(ContractBaseModel):
    source_component: str = Field(..., description="Originating module: Technical, ML, Pattern, Microstructure")
    indicator_name: str = Field(..., description="Metric name, e.g. 'RSI_14', 'MACD_Histogram', 'Pinbar'")
    metric_value: float = Field(..., description="Observed numeric value")
    signal_interpretation: str = Field(..., description="Interpreted direction: BULLISH, BEARISH, NEUTRAL")
    weight_in_fusion: float = Field(ge=0.0, le=1.0, description="Normalized weight assigned in fusion engine")


# =====================================================================
# 4. PRIMARY REQUEST MODEL: JarvisIntelligenceRequestV1
# =====================================================================

class JarvisIntelligenceRequestV1(ContractBaseModel):
    """Complete context payload dispatched from JARVIS to DualMind."""
    schema_version: Literal["2.0.0"] = Field(default="2.0.0", description="Contract schema version")
    request_id: str = Field(..., description="Unique UUIDv4 identifying this evaluation cycle")
    instrument: InstrumentIdentityV1 = Field(..., description="Instrument identification")
    temporal_context: TemporalContextV1 = Field(..., description="Timing and session details")
    provenance: MarketProvenanceV1 = Field(..., description="Data lineage and freshness telemetry")
    market_state: QuantitativeMarketStateV1 = Field(..., description="Current quantitative state")
    quantitative_proposal: QuantPredictionProposalV1 = Field(..., description="JARVIS baseline prediction")
    contributing_evidence: list[ContributingEvidenceItemV1] = Field(default_factory=list, description="Features and indicators")
    client_timeout_ms: int = Field(default=3000, ge=500, le=60000, description="Client round-trip timeout budget in ms")


# =====================================================================
# 5. RESPONSE SUB-MODELS (DUALMIND -> JARVIS)
# =====================================================================

class AttributedEvidenceItemV1(ContractBaseModel):
    attribution: EvidenceAttributionEnum = Field(..., description="Grounding: SUPPLIED_QUANT_FACT or INFERRED_REASONING_CLAIM")
    statement: str = Field(..., min_length=5, description="Clear, concise fact or reasoned observation")
    source_metric: str | None = Field(default=None, description="Referenced request field, e.g. 'market_state.atr_14'")


class AlternativeHypothesisV1(ContractBaseModel):
    hypothesis_name: str = Field(..., description="Descriptive label, e.g. 'Liquidity Sweep / Bull Trap'")
    scenario_description: str = Field(..., min_length=10, description="Detailed counter-narrative")
    probability_assessment: float = Field(ge=0.0, le=1.0, description="Qualitative likelihood estimate")
    invalidation_level: float | None = Field(default=None, description="Price level invalidating this hypothesis")


class FragileAssumptionCheckV1(ContractBaseModel):
    underlying_assumption: str = Field(..., description="Assumption taken by the quantitative model")
    vulnerability_rationale: str = Field(..., description="Why this assumption may fail under current conditions")
    failure_impact: ObjectionSeverityEnum = Field(..., description="Severity if assumption is breached")


class IdentifiedRiskFactorV1(ContractBaseModel):
    risk_category: str = Field(..., description="Category: SPREAD_EXPANSION, OVERHEAD_SUPPLY, EVENT_HAZARD, VOLATILITY_SPIKE")
    severity: ObjectionSeverityEnum = Field(..., description="Assessed risk severity")
    mitigation_suggestion: str = Field(..., description="Actionable adjustment, e.g. 'Trail stop by +0.5 ATR', 'Halve size'")


class ModelDebateTelemetryV1(ContractBaseModel):
    rounds_executed: int = Field(ge=1, le=5, description="Debate rounds between Primary Analyst and Critic")
    primary_model_id: str = Field(..., description="Identifier of primary analyst model")
    critic_model_id: str = Field(..., description="Identifier of red-team critic model")
    tokens_consumed: int = Field(ge=0, description="Total prompt and generation tokens used")
    reasoning_latency_ms: int = Field(ge=0, description="Time spent in LLM inference")


# =====================================================================
# 6. PRIMARY RESPONSE MODEL: DualMindCritiqueResponseV1
# =====================================================================

class DualMindCritiqueResponseV1(ContractBaseModel):
    """Complete qualitative critique payload returned from DualMind to JARVIS."""
    critique_schema_version: Literal["2.0.0"] = Field(default="2.0.0", description="Contract schema version")
    response_id: str = Field(..., description="Unique UUIDv4 identifying this critique output")
    request_id_ref: str = Field(..., description="Matching request_id from JarvisIntelligenceRequestV1")
    evaluated_at_utc: datetime = Field(..., description="Evaluation completion timestamp")
    recommendation: CritiqueRecommendationEnum = Field(..., description="Verdict: SUPPORT, CHALLENGE, INSUFFICIENT_EVIDENCE")
    critique_confidence: float = Field(ge=0.0, le=1.0, description="Confidence in the critique verdict")
    epistemic_uncertainty: float = Field(ge=0.0, le=1.0, description="Assessed qualitative / epistemic uncertainty")
    
    # Structured Analytic Sections
    supporting_evidence: list[AttributedEvidenceItemV1] = Field(default_factory=list, description="Corroborating factors")
    contradictory_evidence: list[AttributedEvidenceItemV1] = Field(default_factory=list, description="Counter-indicators and flaws")
    alternative_hypotheses: list[AlternativeHypothesisV1] = Field(default_factory=list, description="Plausible competing market scenarios")
    fragile_assumptions: list[FragileAssumptionCheckV1] = Field(default_factory=list, description="Flawed or brittle model assumptions")
    identified_risks: list[IdentifiedRiskFactorV1] = Field(default_factory=list, description="Downside and tail-risk catalysts")
    
    # Synthesis & Sizing
    synthesis_summary: str = Field(..., min_length=20, description="Concise executive synthesis of the debate")
    recommended_sizing_multiplier: float = Field(ge=0.0, le=1.25, description="Recommended position scaling factor (0.0 to 1.25)")
    
    # Diagnostics & Telemetry
    telemetry: ModelDebateTelemetryV1 = Field(..., description="Model orchestration execution metadata")


# =====================================================================
# 7. STANDARDIZED ERROR PAYLOAD
# =====================================================================

class ErrorCodeEnum(str, Enum):
    INVALID_PAYLOAD = "INVALID_PAYLOAD"
    INCOMPATIBLE_SCHEMA_VERSION = "INCOMPATIBLE_SCHEMA_VERSION"
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    INSUFFICIENT_MEMORY = "INSUFFICIENT_MEMORY"
    CRITIQUE_TIMEOUT = "CRITIQUE_TIMEOUT"
    DEBATE_ORCHESTRATION_ERROR = "DEBATE_ORCHESTRATION_ERROR"
    CIRCUIT_BREAKER_ACTIVE = "CIRCUIT_BREAKER_ACTIVE"
    INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"


class DualMindErrorResponseV1(ContractBaseModel):
    error_code: ErrorCodeEnum = Field(..., description="Canonical machine-readable error token")
    message: str = Field(..., description="Human-readable error explanation")
    request_id_ref: str | None = Field(default=None, description="Associated request ID if available")
    timestamp_utc: datetime = Field(..., description="Failure timestamp in UTC")
    retryable: bool = Field(default=False, description="True if caller may retry after backoff")
    retry_after_seconds: float | None = Field(default=None, description="Recommended backoff duration")
```

---

## 3. Canonical JSON Schemas

### 3.1 JSON Schema: `JarvisIntelligenceRequestV1`
```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "JarvisIntelligenceRequestV1",
  "type": "object",
  "properties": {
    "schema_version": {"type": "string", "const": "2.0.0"},
    "request_id": {"type": "string", "format": "uuid"},
    "instrument": {
      "type": "object",
      "required": ["symbol", "canonical_symbol", "market", "asset_class"],
      "properties": {
        "symbol": {"type": "string"},
        "canonical_symbol": {"type": "string"},
        "market": {"type": "string", "enum": ["NSE", "BSE", "FOREX", "CRYPTO", "QUOTEX"]},
        "asset_class": {"type": "string", "enum": ["EQUITY", "INDEX", "CURRENCY", "COMMODITY", "CRYPTO", "DERIVATIVE"]},
        "quote_currency": {"type": "string"},
        "lot_size": {"type": "integer", "minimum": 1},
        "tick_size": {"type": "number", "exclusiveMinimum": 0.0}
      }
    },
    "temporal_context": {
      "type": "object",
      "required": ["timestamp_utc", "exchange_local_time", "session_phase", "source_candle_interval", "prediction_horizon"],
      "properties": {
        "timestamp_utc": {"type": "string", "format": "date-time"},
        "exchange_local_time": {"type": "string"},
        "session_phase": {"type": "string", "enum": ["PRE_MARKET", "REGULAR", "POST_MARKET", "CLOSED", "SPECIAL_AUCTION"]},
        "source_candle_interval": {"type": "string"},
        "prediction_horizon": {"type": "string"},
        "horizon_bars": {"type": "integer", "minimum": 1}
      }
    },
    "provenance": {
      "type": "object",
      "required": ["source_provider", "data_freshness_status", "data_age_seconds", "is_live_verified"],
      "properties": {
        "source_provider": {"type": "string"},
        "data_freshness_status": {"type": "string", "enum": ["LIVE_VERIFIED", "STALE", "DELAYED", "OFFLINE"]},
        "data_age_seconds": {"type": "number", "minimum": 0.0},
        "is_live_verified": {"type": "boolean"},
        "feed_state": {"type": "string"}
      }
    },
    "market_state": {
      "type": "object",
      "required": ["last_price", "volume_24h", "atr_14", "volatility_pct", "trend_regime", "volatility_regime", "vwap_distance_pct", "relative_volume_20"],
      "properties": {
        "last_price": {"type": "number", "exclusiveMinimum": 0.0},
        "bid_price": {"type": ["number", "null"]},
        "ask_price": {"type": ["number", "null"]},
        "spread_bps": {"type": ["number", "null"]},
        "volume_24h": {"type": "number", "minimum": 0.0},
        "atr_14": {"type": "number", "exclusiveMinimum": 0.0},
        "volatility_pct": {"type": "number", "minimum": 0.0},
        "trend_regime": {"type": "string"},
        "volatility_regime": {"type": "string"},
        "vwap_distance_pct": {"type": "number"},
        "relative_volume_20": {"type": "number", "minimum": 0.0}
      }
    },
    "quantitative_proposal": {
      "type": "object",
      "required": ["model_version", "feature_pipeline_version", "action", "buy_probability", "sell_probability", "no_trade_probability", "composite_confidence", "epistemic_uncertainty", "entry_price", "stop_loss_price", "take_profit_price", "risk_reward_ratio", "expected_friction_bps", "break_even_win_rate_pct"],
      "properties": {
        "model_version": {"type": "string"},
        "feature_pipeline_version": {"type": "string"},
        "action": {"type": "string", "enum": ["BUY", "SELL", "NO_TRADE"]},
        "buy_probability": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "sell_probability": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "no_trade_probability": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "composite_confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "epistemic_uncertainty": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "entry_price": {"type": "number", "exclusiveMinimum": 0.0},
        "stop_loss_price": {"type": "number", "exclusiveMinimum": 0.0},
        "take_profit_price": {"type": "number", "exclusiveMinimum": 0.0},
        "risk_reward_ratio": {"type": "number", "exclusiveMinimum": 0.0},
        "expected_friction_bps": {"type": "number", "minimum": 0.0},
        "break_even_win_rate_pct": {"type": "number", "minimum": 0.0, "maximum": 100.0}
      }
    },
    "contributing_evidence": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["source_component", "indicator_name", "metric_value", "signal_interpretation", "weight_in_fusion"],
        "properties": {
          "source_component": {"type": "string"},
          "indicator_name": {"type": "string"},
          "metric_value": {"type": "number"},
          "signal_interpretation": {"type": "string"},
          "weight_in_fusion": {"type": "number", "minimum": 0.0, "maximum": 1.0}
        }
      }
    },
    "client_timeout_ms": {"type": "integer", "minimum": 500, "maximum": 60000}
  },
  "required": [
    "schema_version",
    "request_id",
    "instrument",
    "temporal_context",
    "provenance",
    "market_state",
    "quantitative_proposal"
  ]
}
```

---

## 4. REST API Endpoint Specifications

### 4.1 Endpoint: `POST /api/v1/critique/evaluate`
Dispatches a synchronous intelligence critique request to DualMind.

- **URL:** `http://127.0.0.1:8521/api/v1/critique/evaluate`
- **Method:** `POST`
- **Content-Type:** `application/json`
- **Authentication:** Scoped API Token Header `X-Bridge-Token: <token>`
- **Required Scopes:** `evaluate:critique`

#### Request Headers:
```http
POST /api/v1/critique/evaluate HTTP/1.1
Host: 127.0.0.1:8521
Content-Type: application/json
Accept: application/json
X-Bridge-Token: secret-bridge-token-value
X-Request-ID: 7a8f3b21-89ce-4bc9-93e8-5b486d34b971
X-Client-Timestamp: 2026-11-12T10:15:00.125Z
```

#### Status Codes:
- `200 OK`: Critique evaluated and synthesized successfully.
- `400 Bad Request`: Payload parsing error or non-conforming parameters.
- `401 Unauthorized`: Missing or invalid `X-Bridge-Token`.
- `403 Forbidden`: Token lacks required scope `evaluate:critique`.
- `408 Request Timeout`: Evaluation exceeded `client_timeout_ms`.
- `422 Unprocessable Entity`: Validation failure against `JarvisIntelligenceRequestV1`.
- `503 Service Unavailable`: Local Ollama models unloaded or memory constrained.
- `504 Gateway Timeout`: DualMind debate orchestration exceeded session deadline.

---

## 5. Comprehensive Example Payloads

### 5.1 Realistic Request: `NSE:RELIANCE` Buy Proposal
```json
{
  "schema_version": "2.0.0",
  "request_id": "7a8f3b21-89ce-4bc9-93e8-5b486d34b971",
  "instrument": {
    "symbol": "RELIANCE",
    "canonical_symbol": "NSE:RELIANCE",
    "market": "NSE",
    "asset_class": "EQUITY",
    "quote_currency": "INR",
    "lot_size": 1,
    "tick_size": 0.05
  },
  "temporal_context": {
    "timestamp_utc": "2026-11-12T04:45:00Z",
    "exchange_local_time": "2026-11-12T10:15:00+05:30",
    "session_phase": "REGULAR",
    "source_candle_interval": "5m",
    "prediction_horizon": "25m",
    "horizon_bars": 5
  },
  "provenance": {
    "source_provider": "angel_one",
    "data_freshness_status": "LIVE_VERIFIED",
    "data_age_seconds": 0.42,
    "is_live_verified": true,
    "feed_state": "ACTIVE"
  },
  "market_state": {
    "last_price": 2845.50,
    "bid_price": 2845.45,
    "ask_price": 2845.55,
    "spread_bps": 0.35,
    "volume_24h": 4825900.0,
    "atr_14": 14.80,
    "volatility_pct": 18.2,
    "trend_regime": "BULLISH_TRENDING",
    "volatility_regime": "NORMAL",
    "vwap_distance_pct": 0.85,
    "relative_volume_20": 1.65
  },
  "quantitative_proposal": {
    "model_version": "lgbm_champion_v1.0.0",
    "feature_pipeline_version": "v1.2",
    "action": "BUY",
    "buy_probability": 0.685,
    "sell_probability": 0.115,
    "no_trade_probability": 0.200,
    "composite_confidence": 0.742,
    "epistemic_uncertainty": 0.285,
    "entry_price": 2845.50,
    "stop_loss_price": 2823.30,
    "take_profit_price": 2889.90,
    "risk_reward_ratio": 2.00,
    "expected_friction_bps": 6.0,
    "break_even_win_rate_pct": 34.5
  },
  "contributing_evidence": [
    {
      "source_component": "Technical",
      "indicator_name": "RSI_14",
      "metric_value": 61.5,
      "signal_interpretation": "BULLISH",
      "weight_in_fusion": 0.35
    },
    {
      "source_component": "Technical",
      "indicator_name": "MACD_Histogram",
      "metric_value": 3.82,
      "signal_interpretation": "BULLISH",
      "weight_in_fusion": 0.25
    },
    {
      "source_component": "Pattern",
      "indicator_name": "Bullish_Engulfing",
      "metric_value": 1.0,
      "signal_interpretation": "BULLISH",
      "weight_in_fusion": 0.20
    },
    {
      "source_component": "Microstructure",
      "indicator_name": "Order_Book_Imbalance",
      "metric_value": 0.28,
      "signal_interpretation": "BULLISH",
      "weight_in_fusion": 0.20
    }
  ],
  "client_timeout_ms": 3000
}
```

---

### 5.2 Realistic Response: `CHALLENGE` Critique with Factual Attribution
```json
{
  "critique_schema_version": "2.0.0",
  "response_id": "c92d5412-4e78-4389-91a0-87a192bc581e",
  "request_id_ref": "7a8f3b21-89ce-4bc9-93e8-5b486d34b971",
  "evaluated_at_utc": "2026-11-12T04:45:02.110Z",
  "recommendation": "CHALLENGE",
  "critique_confidence": 0.82,
  "epistemic_uncertainty": 0.32,
  "supporting_evidence": [
    {
      "attribution": "SUPPLIED_QUANT_FACT",
      "statement": "Price is trading above VWAP by 0.85% with relative volume expanding to 1.65x 20-period average.",
      "source_metric": "market_state.relative_volume_20"
    },
    {
      "attribution": "SUPPLIED_QUANT_FACT",
      "statement": "RSI-14 at 61.5 confirms positive upward momentum without entering extreme overbought territory.",
      "source_metric": "contributing_evidence.RSI_14"
    }
  ],
  "contradictory_evidence": [
    {
      "attribution": "INFERRED_REASONING_CLAIM",
      "statement": "Price at 2845.50 is approaching the major daily institutional volume node and round psychological strike at 2850.00, which has demonstrated repeated supply rejections over the previous 3 sessions.",
      "source_metric": "market_state.last_price"
    },
    {
      "attribution": "SUPPLIED_QUANT_FACT",
      "statement": "The take-profit target at 2889.90 requires an extension of +44.40 points (+1.56%), which exceeds the 14-period daily ATR (14.80) by a factor of 3.0x on an intraday 25-minute horizon.",
      "source_metric": "quantitative_proposal.take_profit_price"
    }
  ],
  "alternative_hypotheses": [
    {
      "hypothesis_name": "Overhead Supply Absorption Trap",
      "scenario_description": "Initial morning push absorbs liquidity up to 2850-2855 before institutional profit-taking triggers a sharp mean reversion back to the VWAP benchmark at 2821.",
      "probability_assessment": 0.65,
      "invalidation_level": 2862.00
    }
  ],
  "fragile_assumptions": [
    {
      "underlying_assumption": "Linear trend persistence through the 2850 supply wall without significant pullback.",
      "vulnerability_rationale": "High relative volume at resistance frequently signals absorption by larger sellers rather than continuation breakout.",
      "failure_impact": "HIGH"
    }
  ],
  "identified_risks": [
    {
      "risk_category": "OVERHEAD_SUPPLY",
      "severity": "HIGH",
      "mitigation_suggestion": "Veto full entry or reduce position size to 0.25x; compress take-profit target to 2852.00 to front-run the resistance band."
    }
  ],
  "synthesis_summary": "While quantitative momentum and technical metrics strongly support bullish continuation, the proposal assumes unrealistic intraday extension through a proven multi-session institutional resistance level at 2850. The risk-reward ratio of 2.0 is distorted by placing the target 3x beyond standard ATR. Recommend challenging the signal to prevent entering directly into overhead supply.",
  "recommended_sizing_multiplier": 0.0,
  "telemetry": {
    "rounds_executed": 2,
    "primary_model_id": "deepseek-r1:14b",
    "critic_model_id": "qwen2.5:14b",
    "tokens_consumed": 1845,
    "reasoning_latency_ms": 1980
  }
}
```

---

### 5.3 Standardized Error Response Example
```json
{
  "error_code": "CRITIQUE_TIMEOUT",
  "message": "DualMind debate orchestration exceeded client deadline of 3000ms. Local model execution stepped down.",
  "request_id_ref": "7a8f3b21-89ce-4bc9-93e8-5b486d34b971",
  "timestamp_utc": "2026-11-12T04:45:03.150Z",
  "retryable": true,
  "retry_after_seconds": 1.0
}
```
