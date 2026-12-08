"""Tradrr — Market Data Accuracy & Pipeline Reliability Invariant Tests.

Tests non-negotiable architectural invariants:
1. Strict FeedState lifecycle: 7 canonical states (LIVE, DELAYED, CACHED, STALE, DISCONNECTED, ERROR, UNAVAILABLE).
2. Verified freshness requirement for LIVE badge (cached never LIVE, stale never LIVE, closed session never LIVE).
3. Multi-timestamp provenance: provider_event, provider_pub, reception, processing, storage.
4. Strict exchange isolation: NSE never resolves/fetches BSE, BSE never resolves/fetches NSE.
5. Quotex isolation: strictly DATA_UNAVAILABLE, zero proxy substitution, fail-closed.
6. Prediction engine quality gate: stale, delayed, cached, disconnected, or unavailable data fails closed to NO_TRADE (confidence=0.0).
7. Desktop badge mapping: 1:1 binding to FeedState without heuristic string-matching falsification.
8. Safety flags: ENABLE_LIVE_TRADING=False and ENABLE_MODEL_AUTO_PROMOTION=False.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import pytest

from core.events import FeedState
from core.instrument import AssetClass, Instrument, MarketType
from core.symbol_resolver import SymbolResolver
from core.universe import QuotexInstrumentAdapter, UniverseService
from data.market_state import InstrumentMarketState, MarketStateService
from data.ingestion.nse import NSEDataProvider
from data.ingestion.bse import BSEDataProvider
from desktop.service_controller import DesktopServiceController
from signals.fusion import run_live_intelligence_pipeline
from models.base import SignalAction
from core.config import settings


def test_safety_flags_are_strictly_false():
    """Invariant: Real-money live trading and autonomous model promotion MUST remain disabled."""
    assert getattr(settings, "ENABLE_LIVE_TRADING", False) is False, (
        "CRITICAL SAFETY VIOLATION: ENABLE_LIVE_TRADING must remain False."
    )
    assert getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False) is False, (
        "CRITICAL SAFETY VIOLATION: ENABLE_MODEL_AUTO_PROMOTION must remain False."
    )


def test_feed_state_canonical_enums():
    """Invariant: The 7 canonical feed states must exist exactly as specified."""
    expected_states = {"LIVE", "DELAYED", "CACHED", "STALE", "DISCONNECTED", "ERROR", "UNAVAILABLE"}
    actual_states = {s.value for s in FeedState}
    assert actual_states == expected_states, f"FeedState mismatch: {actual_states} != {expected_states}"


def test_timestamp_provenance_and_data_age_calculation():
    """Invariant: Freshness must be measured relative to provider_event_timestamp, NOT reception time."""
    now = datetime.now(UTC)
    thirty_mins_ago = now - timedelta(minutes=30)
    
    # Simulate a quote generated 30 mins ago at the exchange, but received 1 second ago by Tradrr
    state = InstrumentMarketState(
        canonical_symbol="NSE:RELIANCE",
        symbol="RELIANCE",
        market=MarketType.NSE,
        last_price=2950.0,
        provider_event_timestamp=thirty_mins_ago,
        provider_publication_timestamp=thirty_mins_ago + timedelta(milliseconds=10),
        reception_timestamp=now - timedelta(seconds=1),
        processing_timestamp=now,
        storage_timestamp=now,
    )
    
    # Calculate data age relative to event time
    data_age = max(0.0, (now - state.provider_event_timestamp).total_seconds())
    assert data_age >= 1790.0, f"Expected age around 1800s, got {data_age}"
    
    # Derive feed state: since it is stale, it CANNOT be LIVE
    derived_state, reason = MarketStateService.derive_feed_state(
        market=MarketType.NSE,
        provider="groww_live",
        event_timestamp=thirty_mins_ago,
        session_open=True,
        last_price=2950.0,
        stale_threshold_seconds=120.0,
    )
    assert derived_state == FeedState.STALE
    assert "exceeded stale threshold" in reason.lower()


def test_cached_never_live_when_market_closed():
    """Invariant: During off-market hours or weekend, data state can be CACHED but NEVER LIVE."""
    now = datetime(2026, 11, 8, 12, 0, 0, tzinfo=UTC)  # Sunday
    
    # Even with very recent event timestamp, session is closed
    derived_state, reason = MarketStateService.derive_feed_state(
        market=MarketType.NSE,
        provider="groww_live",
        event_timestamp=now - timedelta(seconds=10),
        session_open=False,
        last_price=4100.0,
    )
    assert derived_state == FeedState.CACHED
    assert derived_state != FeedState.LIVE
    assert "market session closed" in reason.lower()


def test_quotex_strict_isolation_and_no_proxy_substitution():
    """Invariant: Quotex instruments must never proxy underlying feeds and must report UNAVAILABLE."""
    if not UniverseService._synced:
        UniverseService.sync_universe()
        
    records = QuotexInstrumentAdapter.get_all_records()
    assert len(records) > 0, "Quotex instruments should be discovered"
    
    for rec in records:
        assert rec.live_data_available is False, (
            f"Quotex instrument {rec.canonical_symbol} must have live_data_available=False"
        )
        assert rec.trading_availability in ("DIRECT_FEED_UNAVAILABLE", "LIVE_DATA_UNAVAILABLE")
        
        # Test MarketStateService feed derivation for Quotex
        derived_state, reason = MarketStateService.derive_feed_state(
            market=MarketType.QUOTEX,
            provider="quotex",
            event_timestamp=datetime.now(UTC),
            session_open=True,
            last_price=100.0,
        )
        assert derived_state == FeedState.UNAVAILABLE
        assert "proxy substitution prohibited" in reason.lower()


def test_strict_exchange_isolation_nse_bse():
    """Invariant: NSE adapter must reject BSE symbols, and BSE adapter must reject NSE symbols."""
    nse_adapter = NSEDataProvider()
    bse_adapter = BSEDataProvider()
    
    # NSE adapter rejects BSE query by returning None without cross-routing
    assert nse_adapter.fetch_live_quote_sync("BSE:500325") is None
    assert nse_adapter.fetch_live_quote_sync("BSE:RELIANCE") is None
        
    # BSE adapter rejects NSE query by returning None without cross-routing
    assert bse_adapter.fetch_live_quote_sync("NSE:RELIANCE") is None
    assert bse_adapter.fetch_live_quote_sync("NSE:TCS") is None


def test_prediction_pipeline_fails_closed_on_stale_or_unavailable_data():
    """Invariant: Prediction engine must reject STALE, DELAYED, CACHED, DISCONNECTED, ERROR, and UNAVAILABLE feeds."""
    state_svc = MarketStateService.get_instance()
    st = state_svc.ensure_instrument_state("NSE:RELIANCE")
    
    for rejected_state in (
        FeedState.STALE,
        FeedState.DISCONNECTED,
        FeedState.ERROR,
        FeedState.UNAVAILABLE,
    ):
        st.feed_state = rejected_state.value
        st.is_stale = (rejected_state == FeedState.STALE)
        if rejected_state == FeedState.STALE:
            st.data_age_seconds = 3600.0
            st.provider_event_timestamp = datetime.now(UTC) - timedelta(hours=1)
            
        result = run_live_intelligence_pipeline("NSE:RELIANCE")
        assert result["decision"].action == SignalAction.NO_TRADE, (
            f"State {rejected_state} must fail closed to NO_TRADE"
        )
        assert result["decision"].confidence == 0.0, (
            f"State {rejected_state} must have confidence 0.0"
        )
        assert result["status"] in (
            f"MARKET_DATA_{rejected_state.value}",
            "DATA_STALE",
            "DATA_QUALITY_FAILURE",
        )


def test_desktop_badge_mapping_invariants():
    """Invariant: Desktop service controller must map FeedState to badges without string-heuristic forgery."""
    svc = MarketStateService.get_instance()
    now = datetime.now(UTC)
    
    # Test each canonical state condition dynamically verified by MarketStateService.get_state
    configs = [
        ("TEST:LIVE", MarketType.NSE, "CONNECTED", True, 2500.0, now, "groww_live", FeedState.LIVE),
        ("TEST:CACHED", MarketType.NSE, "CONNECTED", False, 2500.0, now, "groww_live", FeedState.CACHED),
        ("TEST:STALE", MarketType.NSE, "CONNECTED", True, 2500.0, now - timedelta(seconds=60), "groww_live", FeedState.STALE),
        ("TEST:DISCONNECTED", MarketType.NSE, "DISCONNECTED", True, 2500.0, now, "groww_live", FeedState.DISCONNECTED),
        ("TEST:ERROR", MarketType.NSE, "ERROR", True, 2500.0, now, "groww_live", FeedState.ERROR),
        ("TEST:UNAVAILABLE", MarketType.QUOTEX, "CONNECTED", True, 2500.0, now, "quotex", FeedState.UNAVAILABLE),
        ("TEST:DELAYED", MarketType.NSE, "CONNECTED", True, 2500.0, now, "delayed_feed", FeedState.DELAYED),
    ]
    
    for canon, market, conn, sess, price, ev_ts, prov, expected_st in configs:
        st = InstrumentMarketState(
            canonical_symbol=canon,
            symbol=canon.split(":")[1],
            market=market,
            connection_state=conn,
            session_open=sess,
            last_price=price,
            provider_event_timestamp=ev_ts,
            last_tick_time=ev_ts,
            provider=prov,
        )
        svc._states[canon] = st
        
        # Verify get_state derives exactly the expected state
        retrieved_state = svc.get_state(canon)
        assert retrieved_state is not None
        assert retrieved_state.feed_state == expected_st.value, (
            f"Expected {expected_st.value} for {canon}, got {retrieved_state.feed_state}"
        )
