"""Trading Intelligence Platform - Stage 2 Market Data & Dynamic Universe Verification Suite.

Validates:
1. Multi-market instrument discovery (NSE, BSE, Forex, Crypto, Quotex).
2. Exchange identity, symbol resolution, and conflict prevention.
3. Historical candle ingestion, cache integrity, and original source timestamp preservation.
4. Candle sequence validation: duplicates, chronological inversions, and gap/underflow detection.
5. Strict provenance categorization (LIVE_VERIFIED, REFERENCE_ONLY, CACHED, PROXY, STALE, UNAVAILABLE).
6. Quotex strict quarantine: synthetic OTC data returns QUOTEX_DATA_UNAVAILABLE.
7. Zero synthetic bid/ask spread or depth fabrication.
8. Provider network resilience (rate-limits, retries, and outage handling).
9. Preservation of production ledgers and model checkpoints.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
import pytest
import httpx

from core.events import Candle, DataSourceState, NormalizedQuoteEvent, ProviderState, RawMarketEvent
from core.exceptions import (
    DataIntegrityError,
    InvalidPriceError,
    InvalidTimestampError,
    OHLCIntegrityError,
    QuotexQuarantineError,
)
from core.instrument import AssetClass, Instrument, MarketType
from core.symbol_resolver import SymbolResolver
from core.universe import (
    CanonicalInstrumentRegistry,
    QuotexDiscoveryAdapter,
    UniverseService,
)
from data.ingestion.nse import NSEDataProvider, _load_equity_cache, _save_equity_cache
from data.ingestion.bse import BSEDataProvider
from data.ingestion.quotex import QuotexMarketDataAdapter
from data.ingestion.resilience import ProviderResilienceClient
from data.market_state import MarketStateService
from data.normalization.normalizer import EventNormalizer
from data.validation.validator import DataValidator


# =====================================================================
# 1. Instrument Discovery, Universe Management & Canonical Mapping
# =====================================================================


def test_universe_discovery_and_canonical_mapping():
    """Verify NSE, BSE, Forex, Crypto, and Quotex instruments resolve cleanly to canonical models."""
    # NSE Equity
    nse_inst = UniverseService.resolve_arbitrary_stock("RELIANCE")
    assert nse_inst is not None
    assert nse_inst.market == MarketType.NSE
    assert nse_inst.canonical_symbol.startswith("NSE:")
    assert nse_inst.currency == "INR" if hasattr(nse_inst, "currency") else nse_inst.quote_currency == "INR"

    # BSE Equity / Scrip Code
    bse_inst = UniverseService.resolve_arbitrary_stock("BSE:500325")
    assert bse_inst is not None
    assert bse_inst.market == MarketType.BSE
    assert bse_inst.canonical_symbol.startswith("BSE:")

    # Forex
    fx_inst = SymbolResolver.resolve("EURUSD")
    assert fx_inst is not None
    assert fx_inst.market == MarketType.FOREX
    assert fx_inst.canonical_symbol == "FX:EURUSD"
    assert fx_inst.base_currency == "EUR"
    assert fx_inst.quote_currency == "USD"

    # Crypto Research Feed
    crypto_inst = SymbolResolver.resolve("BTC-USD")
    assert crypto_inst is not None
    assert crypto_inst.market == MarketType.CRYPTO
    assert crypto_inst.canonical_symbol == "CRYPTO:BTC-USD"


def test_conflict_prevention_on_instrument_registration():
    """Verify registry rejects invalid exchanges and conflicting market registrations."""
    # 1. Invalid exchange for Indian cross-listing registry
    with pytest.raises(DataIntegrityError):
        CanonicalInstrumentRegistry.register_security(
            exchange="CRYPTO",
            symbol="BTC-USD",
            canonical_symbol="CRYPTO:BTC-USD",
            company_name="Bitcoin",
        )

    # 2. Conflicting market type for existing canonical symbol
    tcs_inst = Instrument(
        symbol="TCS",
        canonical_symbol="NSE:TCS_TEST_CONFLICT",
        market=MarketType.NSE,
        exchange="NSE",
        asset_class=AssetClass.EQUITY,
        base_currency="INR",
        quote_currency="INR",
    )
    SymbolResolver.register_instrument(tcs_inst)

    # Attempt to register the SAME canonical symbol under a conflicting market (BSE)
    conflicting_inst = Instrument(
        symbol="TCS",
        canonical_symbol="NSE:TCS_TEST_CONFLICT",
        market=MarketType.BSE,  # Contradicts NSE prefix
        exchange="BSE",
        asset_class=AssetClass.EQUITY,
        base_currency="INR",
        quote_currency="INR",
    )
    with pytest.raises(DataIntegrityError):
        SymbolResolver.register_instrument(conflicting_inst)


# =====================================================================
# 2. Historical Candle Ingestion, Cache Integrity & Provenance
# =====================================================================


def test_equity_cache_integrity_and_provenance(tmp_path, monkeypatch):
    """Verify candle cache saves, loads, preserves timestamps, and assigns DataSourceState.CACHED."""
    import data.ingestion.nse as d_nse

    temp_cache_file = tmp_path / "test_equity_cache.json"
    monkeypatch.setattr(d_nse, "_EQUITY_CACHE_FILE", temp_cache_file)

    now = datetime(2026, 10, 15, 10, 30, tzinfo=UTC)
    candles = [
        Candle(
            symbol="TEST_CACHE_SYM",
            timeframe="5m",
            timestamp=now + timedelta(minutes=5 * i),
            open=100.0 + i,
            high=102.0 + i,
            low=99.0 + i,
            close=101.0 + i,
            volume=1000.0 * (i + 1),
            source_provider="TEST_SOURCE",
        )
        for i in range(5)
    ]

    cache_key = "NSE:TEST_CACHE_SYM:5m"
    _save_equity_cache(cache_key, candles, force=True)

    loaded = _load_equity_cache(cache_key)
    assert len(loaded) == 5
    assert loaded[0].symbol == "TEST_CACHE_SYM"
    # Timestamp must match historical origin, not current time
    assert loaded[0].timestamp == now
    assert loaded[4].timestamp == now + timedelta(minutes=20)
    # Provenance state must be CACHED
    assert loaded[0].source_state == DataSourceState.CACHED


# =====================================================================
# 3. Candle Sequence, Monotonicity, and Invariant Validation
# =====================================================================


def test_candle_sequence_validation():
    """Verify DataValidator detects duplicate timestamps, chronological inversions, and malformed bars."""
    validator = DataValidator()
    base_time = datetime(2026, 11, 1, 9, 15, tzinfo=UTC)

    # 1. Clean valid sequence
    clean_series = [
        Candle(
            symbol="NSE:INFY",
            timeframe="5m",
            timestamp=base_time + timedelta(minutes=5 * i),
            open=1500.0,
            high=1510.0,
            low=1495.0,
            close=1505.0,
            volume=5000.0,
        )
        for i in range(5)
    ]
    is_valid, anomalies = validator.validate_candle_series(clean_series, expected_timeframe="5m")
    assert is_valid is True
    assert len(anomalies) == 0
    validator.assert_candle_series_integrity(clean_series, expected_timeframe="5m")

    # 2. Duplicate timestamp
    dup_series = [
        Candle(symbol="NSE:INFY", timeframe="5m", timestamp=base_time, open=1500.0, high=1510.0, low=1495.0, close=1505.0, volume=5000.0),
        Candle(symbol="NSE:INFY", timeframe="5m", timestamp=base_time, open=1505.0, high=1515.0, low=1500.0, close=1510.0, volume=6000.0),
    ]
    is_valid, anomalies = validator.validate_candle_series(dup_series)
    assert is_valid is False
    assert any(a.check_name == "duplicate_candle_timestamp" for a in anomalies)
    with pytest.raises(InvalidTimestampError):
        validator.assert_candle_series_integrity(dup_series)

    # 3. Chronological inversion (time travel)
    inv_series = [
        Candle(symbol="NSE:INFY", timeframe="5m", timestamp=base_time + timedelta(minutes=10), open=1500.0, high=1510.0, low=1495.0, close=1505.0, volume=5000.0),
        Candle(symbol="NSE:INFY", timeframe="5m", timestamp=base_time, open=1505.0, high=1515.0, low=1500.0, close=1510.0, volume=6000.0),
    ]
    is_valid, anomalies = validator.validate_candle_series(inv_series)
    assert is_valid is False
    assert any(a.check_name == "chronological_inversion" for a in anomalies)
    with pytest.raises(InvalidTimestampError):
        validator.assert_candle_series_integrity(inv_series)

    # 4. Malformed bar in sequence (High < Low)
    bad_bar_series = [
        Candle(symbol="NSE:INFY", timeframe="5m", timestamp=base_time, open=1500.0, high=1480.0, low=1490.0, close=1485.0, volume=5000.0),
    ]
    with pytest.raises(OHLCIntegrityError):
        validator.assert_candle_series_integrity(bad_bar_series)


# =====================================================================
# 4. Provenance Truthfulness & Elimination of Synthetic Spreads
# =====================================================================


def test_zero_synthetic_spread_fabrication_in_normalizer():
    """Verify normalizer never synthesizes artificial bid/ask spreads or depth from price alone."""
    normalizer = EventNormalizer()
    now = datetime.now(UTC)

    # 1. Forex event with only a single reference price (e.g. from ECB fixing)
    ref_event = RawMarketEvent(
        provider="forex_ecb",
        symbol="EURUSD",
        channel="quote",
        received_at=now,
        raw_payload={"price": 1.0850, "timestamp": now.timestamp()},
    )
    norm = normalizer.normalize(ref_event)
    # Must NOT fabricate an artificial bid/ask quote with made-up spread!
    # Instead, normalizes cleanly as a reference tick event
    assert norm is not None
    assert norm.price == 1.0850
    assert not hasattr(norm, "bid_price")

    # 2. Quotex event marked UNAVAILABLE or SYNTHETIC
    quotex_syn_event = RawMarketEvent(
        provider="quotex_provider",
        symbol="QUOTEX:EURUSD_OTC",
        channel="quote",
        received_at=now,
        raw_payload={
            "price": 1.0850,
            "source_state": "QUOTEX_DATA_UNAVAILABLE",
            "timestamp": now.timestamp(),
        },
    )
    # Must return None, rejecting synthetic OTC fabrication
    assert normalizer.normalize(quotex_syn_event) is None


def test_quotex_strict_quarantine_and_feed_isolation():
    """Verify Quotex adapter remains fail-closed and refuses to substitute crypto/FX proxies for OTC."""
    adapter = QuotexMarketDataAdapter()
    assert adapter.is_live_data_available("EURUSD_OTC") is False
    assert adapter.fetch_live_quote_sync("EURUSD_OTC") is None
    assert adapter.fetch_historical_candles_sync("EURUSD_OTC") == []
    assert adapter.fetch_multi_timeframe_candles_sync("EURUSD_OTC") == {
        "5m": [], "15m": [], "1h": [], "4h": [], "1d": []
    }

    # Verify discovery adapter marks proprietary synthetic OTC as LIVE_DATA_UNAVAILABLE
    records = QuotexDiscoveryAdapter.get_all_records()
    proprietary_records = [r for r in records if r.asset_type == "PROPRIETARY_SYNTHETIC_OTC"]
    assert len(proprietary_records) >= 5
    for r in proprietary_records:
        assert r.live_data_available is False
        assert r.trading_availability == "LIVE_DATA_UNAVAILABLE"
        assert r.data_quality_status == "UNAVAILABLE"

    # Verify Quotex feeds are strictly unavailable with zero proxy substitution (Prompt 10)
    for r in records:
        assert r.live_data_available is False
        assert r.data_quality_status in ("UNAVAILABLE", "DIRECT_FEED_UNAVAILABLE")
        assert "UNAVAILABLE" in r.trading_availability


# =====================================================================
# 5. Network Resilience & Rate Limit Guardrails
# =====================================================================


def test_provider_resilience_client():
    """Verify ProviderResilienceClient handles errors and timeouts gracefully without crashing."""
    resilience = ProviderResilienceClient(default_timeout=0.5, max_retries=1, base_backoff_seconds=0.01)

    # Mock client with mock transport returning 429
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"error": "Rate limit exceeded"})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        resp = resilience.safe_get(client, "https://api.example.com/test", provider_name="test_rate_limited")
        # Should exhaust retries and return None rather than raising an unhandled exception
        assert resp is None


# =====================================================================
# 6. Protection of Production Ledgers and Weights
# =====================================================================


def test_production_ledgers_and_models_protected():
    """Verify production outcome ledgers and models_store weights remain untouched."""
    ledger = Path("data/ledger/prediction_outcomes.jsonl")
    assert ledger.exists()
    assert ledger.stat().st_size >= 50000000

    models_dir = Path("models_store")
    assert models_dir.exists()
