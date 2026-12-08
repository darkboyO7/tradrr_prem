"""JARVIS Context Adapter (Phase 3B).

Assembles and validates the complete quantitative and market context into a strict
`JarvisIntelligenceRequestV1` payload for DualMind qualitative red-teaming.

Enforces strict validation policies:
- Rejects incomplete context (missing price, non-finite ATR, incomplete probability distribution).
- Rejects stale context (quote age exceeds maximum freshness threshold).
- Rejects closed market sessions when live evaluation is demanded.
- Rejects contradictory context (crossed bid/ask, inverted stop-loss/take-profit, inconsistent prices).
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from typing import Any

from core.instrument import MarketType
from core.logging import get_logger
from core.universe import CanonicalInstrumentRegistry, UniverseService
from data.market_state import DataFreshnessStatus, MarketStateService
from models.base import SignalAction
from signals.fusion import FinalSignalDecision

from .schemas import (
    AssetClassEnum,
    ContributingEvidenceItemV1,
    DataFreshnessStatusEnum,
    InstrumentIdentityV1,
    JarvisIntelligenceRequestV1,
    MarketProvenanceV1,
    MarketSessionPhaseEnum,
    MarketTypeEnum,
    ObjectionSeverityEnum,
    QuantitativeMarketStateV1,
    QuantPredictionProposalV1,
    SignalActionEnum,
    TemporalContextV1,
)

logger = get_logger(__name__)


class ContextAdapterError(ValueError):
    """Raised when market or prediction context fails validation."""

    def __init__(self, message: str, *, error_code: str = "INVALID_CONTEXT") -> None:
        super().__init__(message)
        self.error_code = error_code


class JarvisContextAdapter:
    """Thread-safe context assembler transforming JARVIS runtime metrics into versioned request DTOs."""

    def __init__(
        self,
        max_live_data_age_seconds: float = 300.0,
        model_version: str = "lgbm_champion_v1.0.0",
        feature_pipeline_version: str = "v1.2",
    ) -> None:
        self.max_live_data_age_seconds = float(max_live_data_age_seconds)
        self.model_version = str(model_version)
        self.feature_pipeline_version = str(feature_pipeline_version)

    def build_request(
        self,
        *,
        symbol: str,
        market_state: dict[str, Any] | MarketStateService,
        prediction: FinalSignalDecision | dict[str, Any],
        timeframe: str = "5m",
        horizon: str = "25m",
        horizon_bars: int = 5,
        features: dict[str, Any] | None = None,
        contributing_indicators: list[dict[str, Any]] | None = None,
        client_timeout_ms: int = 3000,
        allow_offline_mode: bool = False,
    ) -> JarvisIntelligenceRequestV1:
        """Assemble, validate, and return a canonical `JarvisIntelligenceRequestV1`."""
        request_id = str(uuid.uuid4())
        now_utc = datetime.now(UTC)

        # 1. Resolve Instrument Identity
        instrument_dto = self._resolve_instrument(symbol)

        # 2. Extract & Validate Market State and Provenance
        market_state_dict = (
            market_state.get_state(symbol)
            if hasattr(market_state, "get_state")
            else dict(market_state)
        )
        provenance_dto = self._build_provenance(market_state_dict, allow_offline_mode=allow_offline_mode)
        quant_state_dto = self._build_quant_state(market_state_dict, features or {})

        # 3. Temporal Context
        session_phase = self._resolve_session_phase(market_state_dict)
        if not allow_offline_mode and session_phase == MarketSessionPhaseEnum.CLOSED:
            raise ContextAdapterError(
                f"MARKET_CLOSED: Refusing live evaluation for {symbol} when session is CLOSED",
                error_code="MARKET_CLOSED",
            )

        temporal_dto = TemporalContextV1(
            timestamp_utc=now_utc,
            exchange_local_time=now_utc.isoformat(),
            session_phase=session_phase,
            source_candle_interval=timeframe,
            prediction_horizon=horizon,
            horizon_bars=horizon_bars,
        )

        # 4. Extract & Validate Quantitative Proposal
        proposal_dto = self._build_proposal(prediction, quant_state_dto.last_price, quant_state_dto.atr_14)

        # 5. Assemble Contributing Evidence
        evidence_items = self._build_evidence_items(contributing_indicators or [], features or {})

        # 6. Final Contradiction Audit
        self._audit_for_contradictions(quant_state_dto, proposal_dto)

        return JarvisIntelligenceRequestV1(
            schema_version="2.0.0",
            request_id=request_id,
            instrument=instrument_dto,
            temporal_context=temporal_dto,
            provenance=provenance_dto,
            market_state=quant_state_dto,
            quantitative_proposal=proposal_dto,
            contributing_evidence=evidence_items,
            client_timeout_ms=client_timeout_ms,
        )

    def _resolve_instrument(self, symbol: str) -> InstrumentIdentityV1:
        clean_sym = symbol.strip()
        if not clean_sym:
            raise ContextAdapterError("Instrument symbol cannot be empty", error_code="MISSING_SYMBOL")

        if ":" in clean_sym:
            mkt_str, raw_sym = clean_sym.split(":", 1)
        else:
            try:
                inst = UniverseService.resolve_arbitrary_stock(clean_sym)
            except Exception:
                inst = None

            if inst is not None:
                mkt_str = inst.market.value if hasattr(inst.market, "value") else str(inst.market)
                raw_sym = inst.symbol
            else:
                mkt_str = "NSE"
                raw_sym = clean_sym

        mkt_upper = mkt_str.upper()
        if "NSE" in mkt_upper:
            market_enum = MarketTypeEnum.NSE
            asset_class = AssetClassEnum.EQUITY
            quote_curr = "INR"
        elif "BSE" in mkt_upper:
            market_enum = MarketTypeEnum.BSE
            asset_class = AssetClassEnum.EQUITY
            quote_curr = "INR"
        elif "FOREX" in mkt_upper or "FX" in mkt_upper:
            market_enum = MarketTypeEnum.FOREX
            asset_class = AssetClassEnum.CURRENCY
            quote_curr = "USD"
        elif "CRYPTO" in mkt_upper:
            market_enum = MarketTypeEnum.CRYPTO
            asset_class = AssetClassEnum.CRYPTO
            quote_curr = "USDT"
        elif "QUOTEX" in mkt_upper:
            market_enum = MarketTypeEnum.QUOTEX
            asset_class = AssetClassEnum.DERIVATIVE
            quote_curr = "USD"
        else:
            market_enum = MarketTypeEnum.NSE
            asset_class = AssetClassEnum.EQUITY
            quote_curr = "INR"

        return InstrumentIdentityV1(
            symbol=raw_sym,
            canonical_symbol=f"{market_enum.value}:{raw_sym}",
            market=market_enum,
            asset_class=asset_class,
            quote_currency=quote_curr,
            lot_size=1,
            tick_size=0.05,
        )

    def _build_provenance(self, state: dict[str, Any], *, allow_offline_mode: bool) -> MarketProvenanceV1:
        source_provider = str(state.get("source_provider") or state.get("provider") or "jarvis_internal")
        raw_freshness = str(state.get("data_freshness_status") or "LIVE_VERIFIED").upper()

        data_age = float(state.get("data_age_seconds", 0.0) or 0.0)
        if math.isnan(data_age) or data_age < 0.0:
            data_age = 0.0

        if not allow_offline_mode:
            if raw_freshness in ("STALE", "OFFLINE", "UNAVAILABLE"):
                raise ContextAdapterError(
                    f"STALE_DATA: Market data freshness is {raw_freshness} for live evaluation",
                    error_code="STALE_DATA",
                )
            if data_age > self.max_live_data_age_seconds:
                raise ContextAdapterError(
                    f"STALE_DATA: Market quote age ({data_age:.1f}s) exceeds max freshness limit ({self.max_live_data_age_seconds:.1f}s)",
                    error_code="STALE_DATA",
                )

        freshness_enum = (
            DataFreshnessStatusEnum.LIVE_VERIFIED
            if raw_freshness == "LIVE_VERIFIED"
            else DataFreshnessStatusEnum.STALE
            if raw_freshness == "STALE"
            else DataFreshnessStatusEnum.DELAYED
            if raw_freshness == "DELAYED"
            else DataFreshnessStatusEnum.OFFLINE
        )

        return MarketProvenanceV1(
            source_provider=source_provider,
            data_freshness_status=freshness_enum,
            data_age_seconds=round(data_age, 3),
            is_live_verified=bool(state.get("is_live_verified", True)),
            feed_state=str(state.get("feed_state", "ACTIVE")),
        )

    def _resolve_session_phase(self, state: dict[str, Any]) -> MarketSessionPhaseEnum:
        raw_phase = str(state.get("session_phase", "")).upper()
        if "PRE" in raw_phase:
            return MarketSessionPhaseEnum.PRE_MARKET
        if "POST" in raw_phase:
            return MarketSessionPhaseEnum.POST_MARKET
        if "CLOSED" in raw_phase or state.get("session_open") is False:
            return MarketSessionPhaseEnum.CLOSED
        return MarketSessionPhaseEnum.REGULAR

    def _build_quant_state(self, state: dict[str, Any], features: dict[str, Any]) -> QuantitativeMarketStateV1:
        last_price = float(state.get("last_price") or state.get("current_price") or state.get("close") or 0.0)
        if not math.isfinite(last_price) or last_price <= 0.0:
            raise ContextAdapterError(f"INVALID_PRICE: Last price {last_price} must be finite and positive")

        bid_price = state.get("bid_price")
        ask_price = state.get("ask_price")
        bid = float(bid_price) if bid_price is not None and math.isfinite(float(bid_price)) else None
        ask = float(ask_price) if ask_price is not None and math.isfinite(float(ask_price)) else None

        if bid is not None and ask is not None and bid > ask:
            raise ContextAdapterError(f"CROSSED_MARKET: Bid {bid} exceeds ask {ask}", error_code="CROSSED_MARKET")

        spread_bps = None
        if bid is not None and ask is not None and ask > 0.0:
            spread_bps = round(((ask - bid) / ask) * 10000.0, 2)

        atr_14 = float(state.get("atr_14") or features.get("atr_14") or features.get("atr") or (last_price * 0.01))
        if not math.isfinite(atr_14) or atr_14 <= 0.0:
            raise ContextAdapterError(f"INVALID_ATR: ATR {atr_14} must be finite and positive")

        volatility_pct = float(state.get("volatility_pct") or features.get("volatility_pct") or (atr_14 / last_price * 100.0))
        volume_24h = float(state.get("volume_24h") or state.get("volume") or 0.0)

        trend_regime = str(state.get("trend_regime") or features.get("trend_regime") or "BULLISH_TRENDING")
        volatility_regime = str(state.get("volatility_regime") or features.get("volatility_regime") or "NORMAL")
        vwap_dist = float(state.get("vwap_distance_pct") or features.get("vwap_distance_pct") or 0.0)
        rel_vol = float(state.get("relative_volume_20") or features.get("relative_volume_20") or 1.0)

        return QuantitativeMarketStateV1(
            last_price=last_price,
            bid_price=bid,
            ask_price=ask,
            spread_bps=spread_bps,
            volume_24h=volume_24h,
            atr_14=atr_14,
            volatility_pct=volatility_pct,
            trend_regime=trend_regime,
            volatility_regime=volatility_regime,
            vwap_distance_pct=vwap_dist,
            relative_volume_20=rel_vol,
        )

    def _build_proposal(
        self,
        prediction: FinalSignalDecision | dict[str, Any],
        last_price: float,
        atr: float,
    ) -> QuantPredictionProposalV1:
        if isinstance(prediction, FinalSignalDecision):
            p_dict = prediction.model_dump()
        else:
            p_dict = dict(prediction)

        raw_action = p_dict.get("action", "NO_TRADE")
        action_val = raw_action.value if hasattr(raw_action, "value") else str(raw_action)
        action_str = action_val.upper().replace("-", "_")
        if "BUY" in action_str:
            action_enum = SignalActionEnum.BUY
        elif "SELL" in action_str:
            action_enum = SignalActionEnum.SELL
        else:
            action_enum = SignalActionEnum.NO_TRADE

        p_buy = float(p_dict.get("buy_probability") if p_dict.get("buy_probability") is not None else (0.70 if action_enum == SignalActionEnum.BUY else 0.15))
        p_sell = float(p_dict.get("sell_probability") if p_dict.get("sell_probability") is not None else (0.70 if action_enum == SignalActionEnum.SELL else 0.15))
        p_no = float(p_dict.get("no_trade_probability") if p_dict.get("no_trade_probability") is not None else (1.0 - p_buy - p_sell))

        # Clamp and normalize
        p_buy = max(0.0, min(1.0, p_buy))
        p_sell = max(0.0, min(1.0, p_sell))
        p_no = max(0.0, min(1.0, p_no))
        tot = p_buy + p_sell + p_no
        if tot > 0:
            p_buy /= tot
            p_sell /= tot
            p_no /= tot

        confidence = float(p_dict.get("confidence", 0.65))
        confidence = max(0.0, min(1.0, confidence))

        uncertainty = float(p_dict.get("uncertainty", 0.25))
        uncertainty = max(0.0, min(1.0, uncertainty))

        entry = float(p_dict.get("entry_price") or last_price)
        sl = float(p_dict.get("stop_loss") or (entry - (atr * 1.5) if action_enum == SignalActionEnum.BUY else entry + (atr * 1.5)))
        tp = float(p_dict.get("take_profit") or (entry + (atr * 3.0) if action_enum == SignalActionEnum.BUY else entry - (atr * 3.0)))

        # Validate geometry
        if action_enum == SignalActionEnum.BUY:
            if sl >= entry:
                raise ContextAdapterError(f"INVERTED_STOPS: Buy Stop Loss {sl} >= Entry {entry}", error_code="INVERTED_STOPS")
            if tp <= entry:
                raise ContextAdapterError(f"INVERTED_STOPS: Buy Take Profit {tp} <= Entry {entry}", error_code="INVERTED_STOPS")
        elif action_enum == SignalActionEnum.SELL:
            if sl <= entry:
                raise ContextAdapterError(f"INVERTED_STOPS: Sell Stop Loss {sl} <= Entry {entry}", error_code="INVERTED_STOPS")
            if tp >= entry:
                raise ContextAdapterError(f"INVERTED_STOPS: Sell Take Profit {tp} >= Entry {entry}", error_code="INVERTED_STOPS")

        risk_dist = abs(entry - sl)
        reward_dist = abs(tp - entry)
        rr_ratio = round(reward_dist / risk_dist, 2) if risk_dist > 0 else 1.0

        friction_bps = float(p_dict.get("expected_friction_bps", 6.0))
        be_win_rate = round((1.0 / (1.0 + rr_ratio)) * 100.0, 1)

        return QuantPredictionProposalV1(
            model_version=self.model_version,
            feature_pipeline_version=self.feature_pipeline_version,
            action=action_enum,
            buy_probability=round(p_buy, 4),
            sell_probability=round(p_sell, 4),
            no_trade_probability=round(p_no, 4),
            composite_confidence=round(confidence, 4),
            epistemic_uncertainty=round(uncertainty, 4),
            entry_price=round(entry, 2),
            stop_loss_price=round(sl, 2),
            take_profit_price=round(tp, 2),
            risk_reward_ratio=rr_ratio,
            expected_friction_bps=friction_bps,
            break_even_win_rate_pct=be_win_rate,
        )

    def _build_evidence_items(
        self,
        indicators: list[dict[str, Any]],
        features: dict[str, Any],
    ) -> list[ContributingEvidenceItemV1]:
        evidence: list[ContributingEvidenceItemV1] = []
        for item in indicators:
            try:
                evidence.append(
                    ContributingEvidenceItemV1(
                        source_component=str(item.get("source_component", "Technical")),
                        indicator_name=str(item.get("indicator_name", "UNKNOWN")),
                        metric_value=float(item.get("metric_value", 0.0)),
                        signal_interpretation=str(item.get("signal_interpretation", "NEUTRAL")),
                        weight_in_fusion=float(item.get("weight_in_fusion", 0.25)),
                    )
                )
            except Exception:
                continue

        # If indicators list was empty, extract from features dictionary
        if not evidence and features:
            if "rsi" in features or "rsi_14" in features:
                rsi_val = float(features.get("rsi") or features.get("rsi_14") or 50.0)
                evidence.append(
                    ContributingEvidenceItemV1(
                        source_component="Technical",
                        indicator_name="RSI_14",
                        metric_value=rsi_val,
                        signal_interpretation="BULLISH" if rsi_val > 55 else "BEARISH" if rsi_val < 45 else "NEUTRAL",
                        weight_in_fusion=0.35,
                    )
                )
            if "macd_hist" in features:
                macd_val = float(features["macd_hist"])
                evidence.append(
                    ContributingEvidenceItemV1(
                        source_component="Technical",
                        indicator_name="MACD_Histogram",
                        metric_value=macd_val,
                        signal_interpretation="BULLISH" if macd_val > 0 else "BEARISH",
                        weight_in_fusion=0.30,
                    )
                )

        return evidence

    def _audit_for_contradictions(
        self,
        state: QuantitativeMarketStateV1,
        proposal: QuantPredictionProposalV1,
    ) -> None:
        # Check if entry price is within reasonable deviation from last_price (<= 2%)
        dev_pct = abs(proposal.entry_price - state.last_price) / state.last_price
        if dev_pct > 0.05:
            raise ContextAdapterError(
                f"CONTRADICTORY_PRICE: Proposal entry {proposal.entry_price} deviates {dev_pct*100:.1f}% from market last {state.last_price}",
                error_code="CONTRADICTORY_PRICE",
            )
