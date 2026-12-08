# PHASE 6 — PREDICTION RECORD SCHEMA SPECIFICATION (v2.0.0)

**Schema Identifier:** `PRED-RECORD-v2.0.0`  
**System:** JARVIS Multi-Asset Trading Intelligence Platform  
**Target Repositories:** `D:\ant` and `D:\DualMind`  
**Governance Standard:** POL-GOV-2026-001  
**Date:** 2026-11-12  

---

## 1. Schema Overview

`PRED-RECORD-v2.0.0` defines the authoritative, immutable data contract for every market prediction emitted by JARVIS. It captures the complete analytical provenance, normalized 3-class probability simplex, dynamic risk parameters, market regime context, data quality flags, and DualMind qualitative critique advisory records.

---

## 2. Formal Schema Specification

### 2.1 Pydantic Model Definition

```python
class PredictionDirection(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"

class ProbabilityDistribution(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    prob_buy: float = Field(..., ge=0.0, le=1.0)
    prob_sell: float = Field(..., ge=0.0, le=1.0)
    prob_hold: float = Field(..., ge=0.0, le=1.0)

class PredictionRecordV2(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prediction_id: str
    canonical_symbol: str
    symbol: str
    exchange: str
    asset_class: AssetClass
    timestamp_utc: datetime
    direction: PredictionDirection
    probabilities: ProbabilityDistribution
    confidence: float
    entropy: float
    market_regime: CanonicalMarketRegime
    timeframe: str
    higher_timeframes: list[str]

    # Risk Envelope
    entry_reference_price: float
    stop_reference_price: float
    target_reference_price: float
    risk_reward_ratio: float
    expected_friction_bps: float

    # Operational Provenance
    data_quality_status: DataQualityFlag
    freshness_state: FreshnessState
    model_availability: ModelAvailabilityStatus
    model_version: str
    feature_schema_version: str
    abstention_reason: PredictionAbstentionReason

    # DualMind Critique Advisory
    dualmind_critique_available: bool
    dualmind_veto_recommended: bool
    dualmind_objection_summary: str | None

    # Structured Explainability
    technical_reasons: list[str]
    structural_reasons: list[str]
    human_explanation: str
```

---

## 3. Field-by-Field Dictionary

| Field Name | Data Type | Constraints | Description |
| :--- | :---: | :--- | :--- |
| `prediction_id` | `str` | UUID v4 string | Unique identifier for the prediction event. |
| `canonical_symbol`| `str` | Qualified canonical string | Authoritative symbol (e.g. `NSE:TCS`, `FOREX:EURUSD`). |
| `symbol` | `str` | Local ticker string | Local trading symbol (e.g. `TCS`, `EURUSD`). |
| `exchange` | `str` | Exchange string | Operating exchange venue (e.g. `NSE`, `BSE`, `KRAKEN`). |
| `asset_class` | `str` | `AssetClass` enum | `EQUITY`, `FOREX`, `CRYPTO`, `BINARY_OPTION`. |
| `timestamp_utc` | `datetime` | ISO 8601 UTC string | UTC timestamp when prediction decision was generated. |
| `direction` | `str` | `BUY`, `SELL`, `HOLD` | Mutually exclusive target trading direction. |
| `probabilities` | `object` | Simplex $\sum P = 1.0$ | Normalized distribution: `prob_buy`, `prob_sell`, `prob_hold`. |
| `confidence` | `float` | $[0.0, 1.0]$ | Maximum class probability in the distribution. |
| `entropy` | `float` | $[0.0, 1.0]$ | Normalized Shannon entropy ($0.0$ = decisive, $1.0$ = uniform noise). |
| `market_regime` | `str` | 9 Canonical Regimes | `STRONG_BULLISH`, `WEAK_BULLISH`, `SIDEWAYS`, `BREAKOUT`, etc. |
| `timeframe` | `str` | Interval string | Base execution timeframe (e.g. `1m`, `5m`). |
| `higher_timeframes`| `list[str]` | List of interval strings | As-of higher timeframes incorporated (e.g. `["15m", "1h"]`). |
| `entry_reference_price`| `float` | $> 0.0$ | Last traded price at evaluation timestamp. |
| `stop_reference_price` | `float` | $> 0.0$ | ATR-based dynamic invalidation stop price. |
| `target_reference_price`| `float`| $> 0.0$ | ATR-based dynamic profit target price. |
| `risk_reward_ratio` | `float` | $\ge 0.0$ | Projected target-to-stop distance ratio ($\ge 1.40$ required for active trades). |
| `expected_friction_bps`| `float` | $\ge 0.0$ | Estimated round-trip transaction costs and slippage in bps. |
| `data_quality_status` | `str` | `DataQualityFlag` | Ingest quality flag (`PRISTINE`, `DELAYED`, `CACHED`, `STALE`, `SUSPECT`). |
| `freshness_state` | `str` | `FreshnessState` | Freshness audit state (`LIVE`, `CACHED`, `STALE`, `CLOSED`, `UNAVAILABLE`). |
| `model_availability` | `str` | `ModelAvailabilityStatus`| `AVAILABLE`, `MODEL_UNAVAILABLE`, `WARMING_UP`. |
| `model_version` | `str` | Model version tag | Active champion model version (e.g. `v20261020_044046` or `NONE`). |
| `feature_schema_version`| `str` | Schema version tag | Feature dictionary version (`v1.0.0`). |
| `abstention_reason` | `str` | `PredictionAbstentionReason` | Reason code if direction is `HOLD` (e.g. `NONE`, `DATA_STALE`, `HIGH_ENTROPY`). |
| `dualmind_critique_available` | `bool` | Boolean | True if DualMind critique advisory was received for this event. |
| `dualmind_veto_recommended` | `bool` | Boolean | True if DualMind critique recommended abstention / trade veto. |
| `dualmind_objection_summary` | `str` or `null` | String or null | Summary of qualitative objection points raised by DualMind. |
| `technical_reasons` | `list[str]` | List of strings | Specific technical indicator rules triggered. |
| `structural_reasons`| `list[str]` | List of strings | Market structure milestones (breakout, swing score, levels). |
| `human_explanation` | `str` | Plain text | Executive decision summary suitable for audit and user inspection. |

---

## 4. Complete Example Serialization (JSON)

```json
{
  "schema_version": "PRED-RECORD-v2.0.0",
  "prediction_id": "4a71d932-84b2-4d76-88c9-9e81b67f102e",
  "canonical_symbol": "NSE:TCS",
  "symbol": "TCS",
  "exchange": "NSE",
  "asset_class": "EQUITY",
  "timestamp_utc": "2026-11-12T10:15:00.000000Z",
  "direction": "BUY",
  "probabilities": {
    "prob_buy": 0.61205,
    "prob_sell": 0.14320,
    "prob_hold": 0.24475
  },
  "confidence": 0.612,
  "entropy": 0.812,
  "market_regime": "STRONG_BULLISH",
  "timeframe": "1m",
  "higher_timeframes": ["15m", "1h"],
  "entry_reference_price": 3850.50,
  "stop_reference_price": 3818.25,
  "target_reference_price": 3904.25,
  "risk_reward_ratio": 1.67,
  "expected_friction_bps": 6.0,
  "data_quality_status": "PRISTINE",
  "freshness_state": "LIVE",
  "model_availability": "AVAILABLE",
  "model_version": "v20261020_044046",
  "feature_schema_version": "v1.0.0",
  "abstention_reason": "NONE",
  "dualmind_critique_available": true,
  "dualmind_veto_recommended": false,
  "dualmind_objection_summary": "Macro environment favorable; no contradictory sector headwind detected.",
  "technical_reasons": [
    "Bullish EMA alignment (EMA9: 3848.20 > EMA20: 3841.50 > EMA50: 3830.10)",
    "Positive MACD histogram expansion (macd_hist: 2.45)",
    "RSI in strong momentum zone (rsi_14: 62.4)"
  ],
  "structural_reasons": [
    "Confirmed structural breakout above resistance (3845.00)",
    "Higher highs and higher lows swing structure established (trend_structure_score: +2)"
  ],
  "human_explanation": "Evaluated BUY with confidence 61.20%. Regime: STRONG_BULLISH. Risk/Reward ratio favorable at 1.67:1."
}
```
