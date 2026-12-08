"""Strict Pydantic v2 DTO contracts for the JARVIS -> DualMind Read-Only Bridge (Phase 1)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BRIDGE_SCHEMA_VERSION = "1.0.0"


class BridgeBaseModel(BaseModel):
    """Base DTO enforcing strict extra-field rejection across bridge responses."""

    model_config = ConfigDict(extra="forbid")


class BridgeProvenance(BridgeBaseModel):
    """Explicit data provenance, freshness, calibration, and quarantine metadata."""

    schema_version: str = BRIDGE_SCHEMA_VERSION
    generated_at_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source_provider: str = "unknown"
    source_state: str = "UNAVAILABLE"
    feed_state: str = "UNAVAILABLE"
    data_freshness_status: str = "UNAVAILABLE"
    data_age_seconds: float | None = None
    provider_event_timestamp: datetime | None = None
    is_live_verified: bool = False
    probability_calibration_status: str = "NOT_APPLICABLE"
    quarantined: bool = False
    quarantine_reason: str | None = None
    disclaimer: str = "Read-only analytical intelligence; not financial advice or an execution order."


class BridgeSafetyStatus(BridgeBaseModel):
    """Explicit safety invariants confirming strict read-only Phase 1 operation."""

    read_only_mode: bool = True
    live_trading_enabled: bool = False
    auto_promotion_enabled: bool = False
    paper_execution_via_bridge: bool = False
    ledger_mutation_blocked: bool = True


class BridgeHealthResponse(BridgeBaseModel):
    """Bridge health, universe overview, and safety status."""

    service: str = "jarvis-dualmind-bridge"
    version: str = "1.0.0"
    schema_version: str = BRIDGE_SCHEMA_VERSION
    status: str
    bridge_enabled: bool
    read_only_mode: bool = True
    safety: BridgeSafetyStatus
    universe_summary: dict[str, Any] = Field(default_factory=dict)
    active_champion_model_id: str | None = None
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class BridgeInstrumentHit(BridgeBaseModel):
    """Instrument search result item."""

    symbol: str
    canonical_symbol: str
    market: str
    exchange: str
    name: str
    isin: str = ""
    scrip_code: str = ""
    canonical_instrument_id: str = ""
    sector: str = "General"
    tick_size: float = 0.0
    lot_size: float = 1.0
    trading_status: str = "ACTIVE"
    live_data_available: bool = True
    match_score: int = 0
    cross_listed: list[str] = Field(default_factory=list)


class BridgeUniverseSearchResponse(BridgeBaseModel):
    """Instrument discovery response."""

    schema_version: str = BRIDGE_SCHEMA_VERSION
    query: str
    market_filter: str | None = None
    total_returned: int
    instruments: list[BridgeInstrumentHit] = Field(default_factory=list)
    safety: BridgeSafetyStatus
    generated_at_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class BridgeCandleBar(BridgeBaseModel):
    """Normalized OHLCV bar for bridge consumers."""

    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class BridgeMarketStateResponse(BridgeBaseModel):
    """Current market state, rolling OHLCV history, and provenance for one instrument."""

    schema_version: str = BRIDGE_SCHEMA_VERSION
    canonical_symbol: str
    symbol: str
    market: str
    exchange: str
    last_price: float = 0.0
    bid_price: float | None = None
    ask_price: float | None = None
    spread: float | None = None
    spread_pct: float | None = None
    volume_24h: float = 0.0
    atr_14: float = 0.0
    volatility_pct: float = 0.0
    session_open: bool = False
    connection_state: str = "UNKNOWN"
    developing_day: dict[str, Any] = Field(default_factory=dict)
    mtf_context: dict[str, Any] = Field(default_factory=dict)
    candles: list[BridgeCandleBar] = Field(default_factory=list)
    candle_count: int = 0
    provenance: BridgeProvenance
    safety: BridgeSafetyStatus


class BridgeSignalEvaluateResponse(BridgeBaseModel):
    """Read-only fused trading signal evaluation response."""

    schema_version: str = BRIDGE_SCHEMA_VERSION
    canonical_symbol: str
    symbol: str
    market: str
    timeframe: str
    horizon: str
    status: str
    action: str
    confidence: float = Field(ge=0.0, le=1.0)
    buy_score_share: float = Field(ge=0.0, le=1.0)
    sell_score_share: float = Field(ge=0.0, le=1.0)
    no_trade_score_share: float = Field(ge=0.0, le=1.0)
    entry_price: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0
    risk_reward_ratio: float = 0.0
    horizon_bars: int = 5
    regime_code: str = "UNKNOWN"
    uncertainty: float | None = None
    component_status: dict[str, str] = Field(default_factory=dict)
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)
    human_reasons: list[str] = Field(default_factory=list)
    rejection_reasons: list[str] = Field(default_factory=list)
    model_strategy: dict[str, Any] = Field(default_factory=dict)
    data_quality: dict[str, Any] = Field(default_factory=dict)
    provenance: BridgeProvenance
    safety: BridgeSafetyStatus
    evaluated_at_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class BridgeForecastResponse(BridgeBaseModel):
    """Read-only multi-factor horizon probabilistic forecast response."""

    schema_version: str = BRIDGE_SCHEMA_VERSION
    canonical_symbol: str
    symbol: str
    market: str
    timeframe: str
    forecast_horizon: str
    horizon_seconds: int
    target_time: datetime
    entry_reference_price: float = 0.0
    prob_up: float = Field(ge=0.0, le=1.0)
    prob_down: float = Field(ge=0.0, le=1.0)
    prob_flat: float = Field(ge=0.0, le=1.0)
    expected_return_pct: float = 0.0
    expected_volatility_pct: float = 0.0
    expected_high: float = 0.0
    expected_low: float = 0.0
    target_price: float = 0.0
    invalidation_stop_price: float = 0.0
    target_hit_probability: float = Field(ge=0.0, le=1.0)
    stop_hit_probability: float = Field(ge=0.0, le=1.0)
    risk_reward_ratio: float = 0.0
    action: str
    confidence: float = Field(ge=0.0, le=1.0)
    expected_holding_period_minutes: float = 0.0
    reasons: list[str] = Field(default_factory=list)
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    provenance: BridgeProvenance
    safety: BridgeSafetyStatus
    generated_at_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class BridgeErrorResponse(BridgeBaseModel):
    """Standardized bridge JSON error payload (never leaks tracebacks or secrets)."""

    error_code: str
    detail: str
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


# =====================================================================
# Phase 3B: Version 2.0.0 JARVIS-DualMind Intelligence Integration Schemas
# =====================================================================

INTEGRATION_SCHEMA_VERSION = "2.0.0"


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


class InstrumentIdentityV1(BridgeBaseModel):
    symbol: str = Field(..., description="Local trading symbol, e.g. 'TCS'")
    canonical_symbol: str = Field(..., description="Canonical qualified symbol, e.g. 'NSE:TCS'")
    market: MarketTypeEnum = Field(..., description="Exchange identifier")
    asset_class: AssetClassEnum = Field(..., description="Asset class category")
    quote_currency: str = Field(default="INR", description="Base quote currency, e.g. 'INR', 'USD'")
    lot_size: int = Field(default=1, ge=1, description="Minimum trading lot size")
    tick_size: float = Field(default=0.05, gt=0.0, description="Minimum price movement increment")


class TemporalContextV1(BridgeBaseModel):
    timestamp_utc: datetime = Field(..., description="Event generation timestamp in UTC")
    exchange_local_time: str = Field(..., description="Local exchange timestamp (ISO 8601 with tz offset)")
    session_phase: MarketSessionPhaseEnum = Field(..., description="Current session state")
    source_candle_interval: str = Field(..., description="Source bar timeframe, e.g. '5m', '15m'")
    prediction_horizon: str = Field(..., description="Target forecast horizon, e.g. '25m', '1h'")
    horizon_bars: int = Field(default=5, ge=1, description="Number of bars in forecast horizon")


class MarketProvenanceV1(BridgeBaseModel):
    source_provider: str = Field(..., description="Underlying quote provider, e.g. 'angel_one', 'yahoo_finance'")
    data_freshness_status: DataFreshnessStatusEnum = Field(..., description="Freshness classification")
    data_age_seconds: float = Field(ge=0.0, description="Elapsed seconds since latest tick quote")
    is_live_verified: bool = Field(..., description="True if quote was validated against real-time feed")
    feed_state: str = Field(default="ACTIVE", description="Transport state: ACTIVE, DEGRADED, REPLAY")


class QuantitativeMarketStateV1(BridgeBaseModel):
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


class QuantPredictionProposalV1(BridgeBaseModel):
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


class ContributingEvidenceItemV1(BridgeBaseModel):
    source_component: str = Field(..., description="Originating module: Technical, ML, Pattern, Microstructure")
    indicator_name: str = Field(..., description="Metric name, e.g. 'RSI_14', 'MACD_Histogram', 'Pinbar'")
    metric_value: float = Field(..., description="Observed numeric value")
    signal_interpretation: str = Field(..., description="Interpreted direction: BULLISH, BEARISH, NEUTRAL")
    weight_in_fusion: float = Field(ge=0.0, le=1.0, description="Normalized weight assigned in fusion engine")


class JarvisIntelligenceRequestV1(BridgeBaseModel):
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


class AttributedEvidenceItemV1(BridgeBaseModel):
    attribution: EvidenceAttributionEnum = Field(..., description="Grounding: SUPPLIED_QUANT_FACT or INFERRED_REASONING_CLAIM")
    statement: str = Field(..., min_length=5, description="Clear, concise fact or reasoned observation")
    source_metric: str | None = Field(default=None, description="Referenced request field, e.g. 'market_state.atr_14'")


class AlternativeHypothesisV1(BridgeBaseModel):
    hypothesis_name: str = Field(..., description="Descriptive label, e.g. 'Liquidity Sweep / Bull Trap'")
    scenario_description: str = Field(..., min_length=10, description="Detailed counter-narrative")
    probability_assessment: float = Field(ge=0.0, le=1.0, description="Qualitative likelihood estimate")
    invalidation_level: float | None = Field(default=None, description="Price level invalidating this hypothesis")


class FragileAssumptionCheckV1(BridgeBaseModel):
    underlying_assumption: str = Field(..., description="Assumption taken by the quantitative model")
    vulnerability_rationale: str = Field(..., description="Why this assumption may fail under current conditions")
    failure_impact: ObjectionSeverityEnum = Field(..., description="Severity if assumption is breached")


class IdentifiedRiskFactorV1(BridgeBaseModel):
    risk_category: str = Field(..., description="Category: SPREAD_EXPANSION, OVERHEAD_SUPPLY, EVENT_HAZARD, VOLATILITY_SPIKE")
    severity: ObjectionSeverityEnum = Field(..., description="Assessed risk severity")
    mitigation_suggestion: str = Field(..., description="Actionable adjustment, e.g. 'Trail stop by +0.5 ATR', 'Halve size'")


class ModelDebateTelemetryV1(BridgeBaseModel):
    rounds_executed: int = Field(default=0, ge=0, le=5, description="Debate rounds between Primary Analyst and Critic (0 for heuristic)")
    primary_model_id: str = Field(..., description="Identifier of primary analyst model")
    critic_model_id: str = Field(..., description="Identifier of red-team critic model")
    tokens_consumed: int = Field(default=0, ge=0, description="Total prompt and generation tokens used")
    reasoning_latency_ms: int = Field(default=0, ge=0, description="Time spent in LLM inference")
    provenance: Literal["LLM_CRITIQUE", "HEURISTIC_CRITIQUE", "CRITIQUE_UNAVAILABLE"] = Field(
        default="HEURISTIC_CRITIQUE",
        description="Explicit execution provenance",
    )
    is_llm_execution: bool = Field(
        default=False,
        description="Trusted flag certifying successful real model inference",
    )


class DualMindCritiqueResponseV1(BridgeBaseModel):
    """Complete qualitative critique payload returned from DualMind to JARVIS."""

    critique_schema_version: Literal["2.0.0"] = Field(default="2.0.0", description="Contract schema version")
    response_id: str = Field(..., description="Unique UUIDv4 identifying this critique output")
    request_id_ref: str = Field(..., description="Matching request_id from JarvisIntelligenceRequestV1")
    evaluated_at_utc: datetime = Field(..., description="Evaluation completion timestamp")
    recommendation: CritiqueRecommendationEnum = Field(..., description="Verdict: SUPPORT, CHALLENGE, INSUFFICIENT_EVIDENCE")
    critique_confidence: float = Field(ge=0.0, le=1.0, description="Confidence in the critique verdict")
    epistemic_uncertainty: float = Field(ge=0.0, le=1.0, description="Assessed qualitative / epistemic uncertainty")
    supporting_evidence: list[AttributedEvidenceItemV1] = Field(default_factory=list, description="Corroborating factors")
    contradictory_evidence: list[AttributedEvidenceItemV1] = Field(default_factory=list, description="Counter-indicators and flaws")
    alternative_hypotheses: list[AlternativeHypothesisV1] = Field(default_factory=list, description="Plausible competing market scenarios")
    fragile_assumptions: list[FragileAssumptionCheckV1] = Field(default_factory=list, description="Flawed or brittle model assumptions")
    identified_risks: list[IdentifiedRiskFactorV1] = Field(default_factory=list, description="Downside and tail-risk catalysts")
    synthesis_summary: str = Field(..., min_length=20, description="Concise executive synthesis of the debate")
    recommended_sizing_multiplier: float = Field(ge=0.0, le=1.25, description="Recommended position scaling factor (0.0 to 1.25)")
    telemetry: ModelDebateTelemetryV1 = Field(..., description="Model orchestration execution metadata")
    provenance: Literal["LLM_CRITIQUE", "HEURISTIC_CRITIQUE", "CRITIQUE_UNAVAILABLE"] = Field(
        default="HEURISTIC_CRITIQUE",
        description="Execution provenance classification",
    )
    is_llm_execution: bool = Field(
        default=False,
        description="Trusted flag certifying successful real model inference",
    )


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


class DualMindErrorResponseV1(BridgeBaseModel):
    error_code: ErrorCodeEnum = Field(..., description="Canonical machine-readable error token")
    message: str = Field(..., description="Human-readable error explanation")
    request_id_ref: str | None = Field(default=None, description="Associated request ID if available")
    timestamp_utc: datetime = Field(..., description="Failure timestamp in UTC")
    retryable: bool = Field(default=False, description="True if caller may retry after backoff")
    retry_after_seconds: float | None = Field(default=None, description="Recommended backoff duration")
