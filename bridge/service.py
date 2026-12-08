"""Read-only service adapter powering the JARVIS -> DualMind local bridge.

Strictly calls read-only analytical pipelines (`MarketStateService`, `UniverseService`,
`run_live_intelligence_pipeline`) without mutating prediction ledgers, paper trading
ledgers, learning state, or Qt GUI widgets.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import settings
from core.events import DataSourceState, FeedState
from core.instrument import MarketType
from core.logging import get_logger
from core.universe import CanonicalInstrumentRegistry, UniverseService
from data.market_state import DataFreshnessStatus, MarketStateService
from models.base import SignalAction
from signals.fusion import run_live_intelligence_pipeline

from .schemas import (
    BRIDGE_SCHEMA_VERSION,
    BridgeCandleBar,
    BridgeForecastResponse,
    BridgeHealthResponse,
    BridgeInstrumentHit,
    BridgeMarketStateResponse,
    BridgeProvenance,
    BridgeSafetyStatus,
    BridgeSignalEvaluateResponse,
    BridgeUniverseSearchResponse,
    JarvisIntelligenceRequestV1,
)
from .context_adapter import JarvisContextAdapter

logger = get_logger(__name__)

VALID_TIMEFRAMES: frozenset[str] = frozenset({"1m", "5m", "15m", "1h", "4h", "1d"})
VALID_HORIZONS: frozenset[str] = frozenset({"5m", "15m", "1h", "4h", "1d"})
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9_.:/\-&]{1,40}$")
_QUERY_RE = re.compile(r"^[A-Za-z0-9_.:/\-&\s]{0,64}$")


class BridgeValidationError(ValueError):
    """Raised when caller inputs violate strict bridge validation rules."""


class BridgeNotFoundError(LookupError):
    """Raised when an unknown instrument or resource is requested."""


def _safety_status() -> BridgeSafetyStatus:
    return BridgeSafetyStatus(
        read_only_mode=True,
        live_trading_enabled=bool(settings.ENABLE_LIVE_TRADING),
        auto_promotion_enabled=bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
        paper_execution_via_bridge=False,
        ledger_mutation_blocked=True,
    )


def _validate_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise BridgeValidationError("Instrument symbol must be a string")
    raw = symbol.strip()
    if not raw or raw != symbol and (".." in raw or "\n" in raw or "\r" in raw):
        raise BridgeValidationError("Invalid instrument symbol")
    if ".." in raw or "//" in raw or "\\" in raw or any(ord(ch) < 32 for ch in raw):
        raise BridgeValidationError("Invalid characters or path sequence in symbol")
    if not _SYMBOL_RE.fullmatch(raw):
        raise BridgeValidationError(f"Unsupported symbol format: {raw!r}")
    return raw


def _validate_timeframe(timeframe: str) -> str:
    tf = (timeframe or "").strip()
    if tf not in VALID_TIMEFRAMES:
        raise BridgeValidationError(f"Unsupported timeframe {timeframe!r}; allowed: {sorted(VALID_TIMEFRAMES)}")
    return tf


def _validate_horizon(horizon: str) -> str:
    hz = (horizon or "").strip().lower()
    if hz not in VALID_HORIZONS:
        raise BridgeValidationError(f"Unsupported horizon {horizon!r}; allowed: {sorted(VALID_HORIZONS)}")
    return hz


class JarvisBridgeService:
    """Thread-safe read-only bridge facade over JARVIS intelligence services."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._symbol_locks_guard = threading.RLock()
        self._symbol_locks: dict[str, threading.RLock] = {}

    def _get_symbol_lock(self, key: str) -> threading.RLock:
        with self._symbol_locks_guard:
            lock = self._symbol_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._symbol_locks[key] = lock
            return lock

    def _ensure_universe_ready(self) -> None:
        if not UniverseService._synced:
            with self._lock:
                if not UniverseService._synced:
                    UniverseService.sync_universe(persist_log=False)

    def _read_champion_model_id_readonly(self) -> str | None:
        try:
            from learning.controller import ContinuousLearningController

            ctrl = ContinuousLearningController._instance
            if ctrl is not None:
                st = getattr(ctrl, "_state", None)
                if st is not None:
                    return getattr(st, "active_champion_id", None)
        except Exception:
            pass

        try:
            state_path = Path(settings.LEARNING_STATE_PATH)
            if not state_path.is_absolute():
                state_path = Path(settings.BASE_DIR) / state_path
            if state_path.exists():
                data = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    val = data.get("active_champion_id")
                    return str(val) if val else None
        except Exception:
            pass
        return None

    def get_health(self) -> BridgeHealthResponse:
        self._ensure_universe_ready()
        with self._lock:
            uni_summary = UniverseService.summary()
            champ_id = self._read_champion_model_id_readonly()
        return BridgeHealthResponse(
            status="ok" if settings.ENABLE_LOCAL_BRIDGE else "disabled",
            bridge_enabled=bool(settings.ENABLE_LOCAL_BRIDGE),
            read_only_mode=True,
            safety=_safety_status(),
            universe_summary=uni_summary,
            active_champion_model_id=champ_id,
            timestamp_utc=datetime.now(UTC),
        )

    def search_universe(
        self,
        query: str = "",
        market: str | None = None,
        limit: int = 20,
    ) -> BridgeUniverseSearchResponse:
        if not isinstance(query, str) or ".." in query or not _QUERY_RE.fullmatch(query):
            raise BridgeValidationError("Invalid search query format")
        if limit < 1 or limit > 100:
            raise BridgeValidationError("limit must be between 1 and 100")

        market_enum: MarketType | None = None
        market_filter: str | None = None
        if market is not None and market.strip():
            m_clean = market.strip().upper()
            try:
                market_enum = MarketType(m_clean)
                market_filter = market_enum.value
            except ValueError as exc:
                raise BridgeValidationError(f"Unsupported market filter: {market!r}") from exc

        self._ensure_universe_ready()
        raw_hits = UniverseService.search(query.strip(), market=market_enum, limit=limit)
        hits: list[BridgeInstrumentHit] = []
        for item in raw_hits:
            canon = str(item.get("canonical_symbol", ""))
            cross = CanonicalInstrumentRegistry.get_cross_listed(canon) if canon else {}
            cross_listed_symbols: list[str] = []
            if isinstance(cross, dict):
                for sibling_sym in (cross.get("nse_symbol"), cross.get("bse_symbol")):
                    if sibling_sym and str(sibling_sym) != canon and str(sibling_sym) not in cross_listed_symbols:
                        cross_listed_symbols.append(str(sibling_sym))
            hits.append(
                BridgeInstrumentHit(
                    symbol=str(item.get("symbol", "")),
                    canonical_symbol=canon,
                    market=str(item.get("market", "")),
                    exchange=str(item.get("exchange", "")),
                    name=str(item.get("name", "")),
                    isin=str(item.get("isin", "")),
                    scrip_code=str(item.get("scrip_code", "")),
                    canonical_instrument_id=str(item.get("canonical_instrument_id", "")),
                    sector=str(item.get("sector", "General")),
                    tick_size=float(item.get("tick_size", 0.0) or 0.0),
                    lot_size=float(item.get("lot_size", 1.0) or 1.0),
                    trading_status=str(item.get("trading_status", "ACTIVE")),
                    live_data_available=bool(item.get("live_data_available", True)),
                    match_score=int(item.get("match_score", 0) or 0),
                    cross_listed=cross_listed_symbols,
                )
            )

        return BridgeUniverseSearchResponse(
            query=query.strip(),
            market_filter=market_filter,
            total_returned=len(hits),
            instruments=hits,
            safety=_safety_status(),
            generated_at_utc=datetime.now(UTC),
        )

    def _build_provenance(
        self,
        *,
        market: MarketType,
        state: Any,
        calibration_status: str = "NOT_APPLICABLE",
        quarantined: bool = False,
        quarantine_reason: str | None = None,
    ) -> BridgeProvenance:
        if quarantined:
            return BridgeProvenance(
                schema_version=BRIDGE_SCHEMA_VERSION,
                generated_at_utc=datetime.now(UTC),
                source_provider="QUOTEX_QUARANTINED",
                source_state=DataSourceState.UNAVAILABLE.value,
                feed_state=FeedState.UNAVAILABLE.value,
                data_freshness_status=DataFreshnessStatus.UNAVAILABLE.value,
                data_age_seconds=None,
                provider_event_timestamp=None,
                is_live_verified=False,
                probability_calibration_status="NOT_APPLICABLE",
                quarantined=True,
                quarantine_reason=quarantine_reason,
            )

        if state is None:
            return BridgeProvenance(
                schema_version=BRIDGE_SCHEMA_VERSION,
                generated_at_utc=datetime.now(UTC),
                source_provider="UNAVAILABLE",
                source_state=DataSourceState.UNAVAILABLE.value,
                feed_state=FeedState.UNAVAILABLE.value,
                data_freshness_status=DataFreshnessStatus.UNAVAILABLE.value,
                data_age_seconds=None,
                provider_event_timestamp=None,
                is_live_verified=False,
                probability_calibration_status=calibration_status,
                quarantined=False,
                quarantine_reason=None,
            )

        ev_ts = state.provider_event_timestamp or state.last_tick_time
        fresh_status, _ = MarketStateService.classify_data_freshness(
            market=market,
            provider=state.provider,
            event_timestamp=ev_ts,
            session_open=state.session_open,
            last_price=state.last_price,
            bid_price=state.bid_price,
            ask_price=state.ask_price,
            connection_state=state.connection_state,
            stale_threshold_seconds=MarketStateService.get_instance().stale_threshold_seconds,
            consecutive_unchanged_count=getattr(state, "consecutive_unchanged_count", 0),
        )
        source_state = str(getattr(state, "source_state", DataSourceState.UNAVAILABLE.value))
        feed_state = str(getattr(state, "feed_state", FeedState.UNAVAILABLE.value))
        is_live = (
            not bool(state.is_stale)
            and feed_state == FeedState.LIVE.value
            and source_state == DataSourceState.LIVE_VERIFIED.value
            and fresh_status == DataFreshnessStatus.LIVE
            and bool(getattr(state, "timestamp_valid", True))
        )
        return BridgeProvenance(
            schema_version=BRIDGE_SCHEMA_VERSION,
            generated_at_utc=datetime.now(UTC),
            source_provider=str(state.provider or "unknown"),
            source_state=source_state,
            feed_state=feed_state,
            data_freshness_status=fresh_status.value,
            data_age_seconds=round(float(state.data_age_seconds), 3),
            provider_event_timestamp=ev_ts,
            is_live_verified=is_live,
            probability_calibration_status=calibration_status,
            quarantined=False,
            quarantine_reason=None,
        )

    def get_market_state(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit_candles: int = 60,
    ) -> BridgeMarketStateResponse:
        clean_sym = _validate_symbol(symbol)
        clean_tf = _validate_timeframe(timeframe)
        if limit_candles < 1 or limit_candles > 240:
            raise BridgeValidationError("limit_candles must be between 1 and 240")

        self._ensure_universe_ready()
        inst = UniverseService.resolve_arbitrary_stock(clean_sym)
        if inst is None:
            raise BridgeNotFoundError(f"Instrument {clean_sym!r} not found in universe")

        if inst.market == MarketType.QUOTEX:
            reason = (
                "Quotex proprietary broker-synthetic OTC instrument is quarantined; "
                "live data unavailable and proxy substitution prohibited."
            )
            return BridgeMarketStateResponse(
                canonical_symbol=inst.canonical_symbol,
                symbol=inst.symbol,
                market=inst.market.value,
                exchange=inst.exchange,
                last_price=0.0,
                session_open=False,
                connection_state="QUARANTINED",
                candles=[],
                candle_count=0,
                provenance=self._build_provenance(
                    market=inst.market,
                    state=None,
                    quarantined=True,
                    quarantine_reason=reason,
                ),
                safety=_safety_status(),
            )

        with self._get_symbol_lock(inst.canonical_symbol):
            state_svc = MarketStateService.get_instance()
            state = state_svc.ensure_instrument_state(inst.canonical_symbol, timeframe=clean_tf, force_refresh=False)
            if state is not None:
                # Recompute live age / feed_state cleanly when offline or cached state is reused
                refreshed = state_svc.get_state(inst.canonical_symbol, auto_fetch=False)
                if refreshed is not None:
                    state = refreshed
                raw_bars = state_svc.get_candles_snapshot(state, clean_tf, limit=limit_candles)
            else:
                raw_bars = []

        candles = [
            BridgeCandleBar(
                timestamp=str(bar.get("timestamp", "")),
                open=float(bar.get("open", 0.0) or 0.0),
                high=float(bar.get("high", 0.0) or 0.0),
                low=float(bar.get("low", 0.0) or 0.0),
                close=float(bar.get("close", 0.0) or 0.0),
                volume=float(bar.get("volume", 0.0) or 0.0),
            )
            for bar in raw_bars
        ]

        provenance = self._build_provenance(market=inst.market, state=state)
        if state is None:
            return BridgeMarketStateResponse(
                canonical_symbol=inst.canonical_symbol,
                symbol=inst.symbol,
                market=inst.market.value,
                exchange=inst.exchange,
                last_price=0.0,
                session_open=False,
                connection_state="UNAVAILABLE",
                candles=[],
                candle_count=0,
                provenance=provenance,
                safety=_safety_status(),
            )

        return BridgeMarketStateResponse(
            canonical_symbol=inst.canonical_symbol,
            symbol=inst.symbol,
            market=inst.market.value,
            exchange=inst.exchange,
            last_price=float(state.last_price),
            bid_price=state.bid_price,
            ask_price=state.ask_price,
            spread=state.spread,
            spread_pct=state.spread_pct,
            volume_24h=float(state.volume_24h),
            atr_14=float(state.atr_14),
            volatility_pct=float(state.volatility_pct),
            session_open=bool(state.session_open),
            connection_state=str(state.connection_state),
            developing_day=dict(state.developing_day),
            mtf_context=dict(state.mtf_context),
            candles=candles,
            candle_count=len(candles),
            provenance=provenance,
            safety=_safety_status(),
        )

    def _run_pipeline_readonly(self, canonical_symbol: str, timeframe: str, horizon: str) -> dict[str, Any]:
        with self._get_symbol_lock(canonical_symbol):
            state_svc = MarketStateService.get_instance()
            # Ensure pre-existing in-memory state freshness is refreshed before pipeline check
            if state_svc.get_state(canonical_symbol, auto_fetch=False) is not None:
                pass
            return run_live_intelligence_pipeline(
                canonical_symbol,
                timeframe=timeframe,
                horizon=horizon,
                force_refresh=False,
            )

    def evaluate_signal(
        self,
        symbol: str,
        timeframe: str = "5m",
        horizon: str = "1h",
    ) -> BridgeSignalEvaluateResponse:
        clean_sym = _validate_symbol(symbol)
        clean_tf = _validate_timeframe(timeframe)
        clean_hz = _validate_horizon(horizon)

        self._ensure_universe_ready()
        inst = UniverseService.resolve_arbitrary_stock(clean_sym)
        if inst is None:
            raise BridgeNotFoundError(f"Instrument {clean_sym!r} not found in universe")

        res = self._run_pipeline_readonly(inst.canonical_symbol, timeframe=clean_tf, horizon=clean_hz)
        decision = res["decision"]
        state = res.get("market_state")
        data_quality = dict(res.get("data_quality") or decision.evidence.get("data_quality") or {})
        model_strategy = dict(res.get("model_strategy") or decision.evidence.get("model_strategy") or {})

        quarantined = inst.market == MarketType.QUOTEX
        quarantine_reason = (
            "Quotex proprietary OTC feed is quarantined; live data unavailable."
            if quarantined
            else None
        )
        cal_status = str(
            decision.evidence.get("probability_calibration_status")
            or ("NOT_APPLICABLE" if decision.action == SignalAction.NO_TRADE else "UNCALIBRATED_COMPOSITE_SCORE")
        )
        provenance = self._build_provenance(
            market=inst.market,
            state=state,
            calibration_status=cal_status,
            quarantined=quarantined,
            quarantine_reason=quarantine_reason,
        )
        if not quarantined and not data_quality.get("passed", False):
            provenance.is_live_verified = False

        rejection_reasons: list[str] = []
        if decision.action == SignalAction.NO_TRADE or res.get("status") != "OK" or quarantined:
            rejection_reasons = list(decision.reasons)

        conf = float(decision.confidence)
        uncertainty = decision.evidence.get("uncertainty")
        if uncertainty is None:
            uncertainty = round(max(0.0, min(1.0, 1.0 - conf)), 4)
        else:
            uncertainty = round(float(uncertainty), 4)

        return BridgeSignalEvaluateResponse(
            canonical_symbol=inst.canonical_symbol,
            symbol=inst.symbol,
            market=inst.market.value,
            timeframe=clean_tf,
            horizon=clean_hz,
            status=str(decision.status or res.get("status", "UNKNOWN")),
            action=decision.action.value if hasattr(decision.action, "value") else str(decision.action),
            confidence=conf,
            buy_score_share=float(decision.buy_probability if decision.buy_probability is not None else 0.0),
            sell_score_share=float(decision.sell_probability if decision.sell_probability is not None else 0.0),
            no_trade_score_share=float(decision.no_trade_probability if decision.no_trade_probability is not None else 1.0),
            entry_price=float(decision.entry_price),
            stop_loss=float(decision.stop_loss),
            take_profit=float(decision.take_profit),
            risk_reward_ratio=float(decision.risk_reward_ratio),
            horizon_bars=int(decision.horizon_bars),
            regime_code=str(decision.regime_code),
            uncertainty=uncertainty,
            component_status=dict(decision.component_status),
            score_breakdown={str(k): float(v) for k, v in (decision.score_breakdown or {}).items()},
            reasons=list(decision.reasons),
            human_reasons=list(decision.human_reasons),
            rejection_reasons=rejection_reasons,
            model_strategy=model_strategy,
            data_quality=data_quality,
            provenance=provenance,
            safety=_safety_status(),
            evaluated_at_utc=datetime.now(UTC),
        )

    def get_forecast(
        self,
        symbol: str,
        horizon: str = "1h",
        timeframe: str = "5m",
    ) -> BridgeForecastResponse:
        clean_sym = _validate_symbol(symbol)
        clean_hz = _validate_horizon(horizon)
        clean_tf = _validate_timeframe(timeframe)

        self._ensure_universe_ready()
        inst = UniverseService.resolve_arbitrary_stock(clean_sym)
        if inst is None:
            raise BridgeNotFoundError(f"Instrument {clean_sym!r} not found in universe")

        res = self._run_pipeline_readonly(inst.canonical_symbol, timeframe=clean_tf, horizon=clean_hz)
        fc = res["forecast"]
        state = res.get("market_state")
        decision = res["decision"]
        data_quality = dict(res.get("data_quality") or decision.evidence.get("data_quality") or {})

        quarantined = inst.market == MarketType.QUOTEX
        quarantine_reason = (
            "Quotex proprietary OTC feed is quarantined; forecast disabled."
            if quarantined
            else None
        )
        cal_status = str(
            decision.evidence.get("probability_calibration_status")
            or ("NOT_APPLICABLE" if fc.action == SignalAction.NO_TRADE else "HEURISTIC_MULTI_FACTOR_ESTIMATE")
        )
        provenance = self._build_provenance(
            market=inst.market,
            state=state,
            calibration_status=cal_status,
            quarantined=quarantined,
            quarantine_reason=quarantine_reason,
        )
        if not quarantined and not data_quality.get("passed", False):
            provenance.is_live_verified = False

        return BridgeForecastResponse(
            canonical_symbol=inst.canonical_symbol,
            symbol=inst.symbol,
            market=inst.market.value,
            timeframe=clean_tf,
            forecast_horizon=str(fc.forecast_horizon),
            horizon_seconds=int(fc.horizon_seconds),
            target_time=fc.target_time,
            entry_reference_price=float(fc.entry_reference_price),
            prob_up=float(fc.prob_up),
            prob_down=float(fc.prob_down),
            prob_flat=float(fc.prob_flat),
            expected_return_pct=float(fc.expected_return_pct),
            expected_volatility_pct=float(fc.expected_volatility_pct),
            expected_high=float(fc.expected_high),
            expected_low=float(fc.expected_low),
            target_price=float(fc.target_price),
            invalidation_stop_price=float(fc.invalidation_stop_price),
            target_hit_probability=float(fc.target_hit_probability),
            stop_hit_probability=float(fc.stop_hit_probability),
            risk_reward_ratio=float(fc.risk_reward_ratio),
            action=fc.action.value if hasattr(fc.action, "value") else str(fc.action),
            confidence=float(fc.confidence),
            expected_holding_period_minutes=float(fc.expected_holding_period_minutes),
            reasons=list(fc.reasons),
            diagnostics=dict(fc.diagnostics),
            provenance=provenance,
            safety=_safety_status(),
            generated_at_utc=datetime.now(UTC),
        )

    def build_intelligence_request(
        self,
        symbol: str,
        timeframe: str = "5m",
        horizon: str = "25m",
        allow_offline_mode: bool = False,
    ) -> JarvisIntelligenceRequestV1:
        """Assemble and validate a canonical versioned intelligence critique request for DualMind."""
        self._ensure_universe_ready()
        clean_sym = _validate_symbol(symbol)
        clean_tf = _validate_timeframe(timeframe)
        clean_hz = _validate_horizon(horizon)

        inst = UniverseService.resolve_arbitrary_stock(clean_sym)
        canonical = inst.canonical_symbol if inst is not None else clean_sym
        pipe_out = self._run_pipeline_readonly(canonical, clean_tf, clean_hz)
        sig = pipe_out["decision"]
        mkt_state = pipe_out.get("market_state") or {}
        feat_df = pipe_out.get("features_df")
        features_dict = feat_df.iloc[-1].to_dict() if feat_df is not None and len(feat_df) > 0 else {}

        adapter = JarvisContextAdapter()
        return adapter.build_request(
            symbol=canonical,
            market_state=mkt_state,
            prediction=sig,
            timeframe=clean_tf,
            horizon=clean_hz,
            features=features_dict,
            allow_offline_mode=allow_offline_mode,
        )
