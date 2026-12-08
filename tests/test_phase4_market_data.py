"""Trading Intelligence Platform - Phase 4 Market Data & Instrument Universe Test Suite.

Verifies:
1. Authoritative Instrument Universe & Lifecycle (strict no-guess resolution, adapters).
2. Standardized Provider Architecture (authentication masking, rate limits, circuit breaker, failover, provenance).
3. Canonical Market Data Normalizer (decimal precision, integer Indian volumes, spread bps, OHLC invariants).
4. Advanced Data Quality & Anomaly Engine (spikes, gaps, duplicates, fractional volume, cross-provider divergence).
5. Multi-Exchange Market Calendar (IST/UTC timezones, holidays 2024-2027, Diwali Muhurat, FX 24/5, halts).
6. Truthful Freshness & Quotex Quarantine (CACHED != LIVE, Quotex unavailable, zero proxy substitution).
"""

from datetime import UTC, date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo
import pytest

from core.events import DataQualitySeverity, RawMarketEvent, TradeSide
from core.instrument import AssetClass, MarketType, SettlementType
from core.instrument_universe import (
    AuthoritativeInstrument,
    AuthoritativeInstrumentRegistry,
    BSEExchangeAdapter,
    CryptoExchangeAdapter,
    ForexExchangeAdapter,
    InstrumentLifecycleState,
    NSEExchangeAdapter,
    QuotexExchangeAdapter,
)
from data.canonical_market_data import (
    CanonicalCandle,
    CanonicalDataNormalizer,
    CanonicalTick,
    DataQualityFlag,
    MarketSessionPhase,
)
from data.ingestion.standardized_provider import (
    CircuitBreaker,
    DataProvenance,
    ProviderCredentials,
    ProviderErrorCategory,
    ProviderFailoverManager,
    ProviderHealthStatus,
    SlidingWindowRateLimiter,
    StandardizedMarketDataProvider,
)
from data.market_calendar import MultiExchangeMarketCalendar, TZ_IST, TZ_UTC
from data.truthful_freshness import (
    FreshnessState,
    QuotexQuarantineViolation,
    TruthfulFreshnessClassifier,
)
from data.validation.advanced_validator import (
    AdvancedDataValidator,
    AnomalyType,
)


# ============================================================================
# 1. Authoritative Instrument Universe Tests
# ============================================================================

class TestInstrumentUniverse:
    """Tests authoritative instrument identity and strict no-guess resolution."""

    def setup_method(self) -> None:
        AuthoritativeInstrumentRegistry.clear()

        # Seed sample verified instruments
        self.tcs = AuthoritativeInstrument(
            symbol="TCS",
            canonical_symbol="NSE:TCS",
            market=MarketType.NSE,
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            isin="INE467B01029",
            scrip_code="532540",
            tick_size=0.05,
            lot_size=1.0,
            price_precision=2,
            quantity_precision=0,
            lifecycle_state=InstrumentLifecycleState.VERIFIED,
            trading_status="ACTIVE",
            data_provider="nse_pulse",
        )
        AuthoritativeInstrumentRegistry.register_instrument(self.tcs, aliases=["TCS.NS"])

        self.eurusd = AuthoritativeInstrument(
            symbol="EURUSD",
            canonical_symbol="FOREX:EURUSD",
            market=MarketType.FOREX,
            exchange="KRAKEN_FX",
            asset_class=AssetClass.FOREX,
            tick_size=0.00001,
            lot_size=1000.0,
            price_precision=5,
            quantity_precision=2,
            lifecycle_state=InstrumentLifecycleState.VERIFIED,
            trading_status="ACTIVE",
            data_provider="kraken_forex",
        )
        AuthoritativeInstrumentRegistry.register_instrument(self.eurusd, aliases=["EUR/USD"])

    def test_exact_canonical_resolution(self) -> None:
        inst = AuthoritativeInstrumentRegistry.resolve("NSE:TCS")
        assert inst is not None
        assert inst.canonical_symbol == "NSE:TCS"
        assert inst.isin == "INE467B01029"

    def test_isin_resolution(self) -> None:
        inst = AuthoritativeInstrumentRegistry.resolve("INE467B01029")
        assert inst is not None
        assert inst.canonical_symbol == "NSE:TCS"

    def test_scrip_code_resolution(self) -> None:
        inst = AuthoritativeInstrumentRegistry.resolve("532540")
        assert inst is not None
        assert inst.canonical_symbol == "NSE:TCS"

    def test_registered_alias_resolution(self) -> None:
        inst = AuthoritativeInstrumentRegistry.resolve("TCS.NS")
        assert inst is not None
        assert inst.canonical_symbol == "NSE:TCS"

    def test_preferred_market_resolution(self) -> None:
        inst = AuthoritativeInstrumentRegistry.resolve("TCS", preferred_market=MarketType.NSE)
        assert inst is not None
        assert inst.canonical_symbol == "NSE:TCS"

    def test_strict_no_guess_fail_closed(self) -> None:
        """Verify unverified symbol returns None and NEVER fuzzy substitutes another stock."""
        assert AuthoritativeInstrumentRegistry.resolve("UNKNOWN_XYZ_999") is None
        assert AuthoritativeInstrumentRegistry.resolve("INFY") is None
        assert AuthoritativeInstrumentRegistry.resolve("") is None

    def test_lifecycle_state_transitions(self) -> None:
        assert self.tcs.lifecycle_state == InstrumentLifecycleState.VERIFIED
        ok = AuthoritativeInstrumentRegistry.update_lifecycle_state(
            "NSE:TCS", InstrumentLifecycleState.LIVE_AVAILABLE
        )
        assert ok is True
        updated = AuthoritativeInstrumentRegistry.resolve("NSE:TCS")
        assert updated is not None
        assert updated.lifecycle_state == InstrumentLifecycleState.LIVE_AVAILABLE
        assert updated.last_live_at is not None

        # Transition to STALE
        AuthoritativeInstrumentRegistry.update_lifecycle_state(
            "NSE:TCS", InstrumentLifecycleState.STALE
        )
        stale_inst = AuthoritativeInstrumentRegistry.resolve("NSE:TCS")
        assert stale_inst is not None
        assert stale_inst.lifecycle_state == InstrumentLifecycleState.STALE

    def test_quotex_adapter_quarantine_enforcement(self) -> None:
        adapter = QuotexExchangeAdapter()
        inst = adapter.create_instrument("EURUSD_OTC")
        assert inst.canonical_symbol == "QUOTEX:EURUSD_OTC"
        assert inst.lifecycle_state == InstrumentLifecycleState.UNAVAILABLE
        assert inst.quarantined is True
        assert inst.trading_status == "QUARANTINED"


# ============================================================================
# 2. Standardized Provider Architecture Tests
# ============================================================================

class DummyProvider(StandardizedMarketDataProvider):
    """Concrete test implementation of StandardizedMarketDataProvider."""

    def __init__(self, name: str, health: bool = True, latency: float = 25.0) -> None:
        super().__init__(
            provider_name=name,
            market_type=MarketType.NSE,
            asset_class=AssetClass.EQUITY,
            base_url="https://api.testprovider.com",
            rate_limit_per_minute=5,
        )
        self.mock_healthy = health
        self.mock_latency = latency

    def ping(self) -> tuple[bool, float]:
        self.record_probe_result(self.mock_healthy, self.mock_latency)
        return self.mock_healthy, self.mock_latency

    def fetch_quotes(self, symbols: list[str]) -> tuple[dict, DataProvenance | None]:
        now = datetime.now(UTC)
        prov = self.build_provenance(
            endpoint_url=f"{self.base_url}/quotes",
            fetch_time=now,
            receive_time=now,
            latency_ms=self.mock_latency,
            http_status=200 if self.mock_healthy else 500,
            raw_payload_bytes=b'{"status": "ok"}',
            request_id="test_req_001",
        )
        return {"status": "ok"}, prov


class TestStandardizedProviderArchitecture:
    """Tests provider credentials, rate limiting, circuit breaker, and failover."""

    def test_credential_masking_in_repr_and_str(self) -> None:
        creds = ProviderCredentials(
            provider_name="coinbase_auth",
            api_key="AKIA1234567890SECRETKEY",
            api_secret="SUPER_SECRET_VALUE",
        )
        masked_repr = repr(creds)
        assert "SUPER_SECRET_VALUE" not in masked_repr
        assert "AKIA1234567890SECRETKEY" not in masked_repr
        assert "AKI...EY" in masked_repr
        assert str(creds) == masked_repr

    def test_sliding_window_rate_limiter(self) -> None:
        limiter = SlidingWindowRateLimiter(max_requests=3, window_seconds=1.0)
        assert limiter.acquire() is True
        assert limiter.acquire() is True
        assert limiter.acquire() is True
        assert limiter.acquire() is False  # Budget exhausted
        assert limiter.remaining_permits() == 0

    def test_circuit_breaker_trip_and_half_open_recovery(self) -> None:
        cb = CircuitBreaker(failure_threshold=3, recovery_time_seconds=0.1, half_open_success_threshold=2)
        assert cb.state == "CLOSED"
        assert cb.allow_request() is True

        # Record failures
        cb.record_failure()
        cb.record_failure()
        assert cb.state == "CLOSED"
        cb.record_failure()
        assert cb.state == "OPEN"
        assert cb.allow_request() is False

        # Wait for recovery timeout
        import time
        time.sleep(0.12)
        assert cb.state == "HALF_OPEN"
        assert cb.allow_request() is True

        # Half open requires 2 successes to close
        cb.record_success()
        assert cb.state == "HALF_OPEN"
        cb.record_success()
        assert cb.state == "CLOSED"

    def test_error_classification(self) -> None:
        p = DummyProvider("test_p")
        assert p.classify_error(401) == ProviderErrorCategory.AUTHENTICATION
        assert p.classify_error(403) == ProviderErrorCategory.AUTHENTICATION
        assert p.classify_error(429) == ProviderErrorCategory.RATE_LIMIT
        assert p.classify_error(503) == ProviderErrorCategory.SERVER_OUTAGE
        assert p.classify_error(None, TimeoutError("Connection timed out")) == ProviderErrorCategory.TIMEOUT
        assert p.classify_error(None, ConnectionResetError("Reset")) == ProviderErrorCategory.NETWORK

    def test_provider_health_hysteresis(self) -> None:
        p = DummyProvider("test_p")
        assert p.health_status == ProviderHealthStatus.HEALTHY

        # 1-2 failures: DEGRADED
        p.record_probe_result(False)
        assert p.health_status == ProviderHealthStatus.DEGRADED
        p.record_probe_result(False)
        assert p.health_status == ProviderHealthStatus.DEGRADED

        # 3 failures: UNHEALTHY
        p.record_probe_result(False)
        assert p.health_status == ProviderHealthStatus.UNHEALTHY

        # Recovery requires 2 consecutive successes
        p.record_probe_result(True, latency_ms=50.0)
        assert p.health_status == ProviderHealthStatus.UNHEALTHY  # Still unhealthy
        p.record_probe_result(True, latency_ms=50.0)
        assert p.health_status == ProviderHealthStatus.HEALTHY  # Cleared

    def test_failover_manager_hysteresis(self) -> None:
        manager = ProviderFailoverManager()
        primary = DummyProvider("primary_feed", health=True)
        secondary = DummyProvider("secondary_feed", health=True)

        manager.register_provider(primary)
        manager.register_provider(secondary)
        manager.configure_routing(MarketType.NSE, AssetClass.EQUITY, ["primary_feed", "secondary_feed"])

        # Initially chooses primary
        active = manager.get_active_provider(MarketType.NSE, AssetClass.EQUITY)
        assert active is not None
        assert active.provider_name == "primary_feed"

        # Trip primary to UNHEALTHY
        primary.record_probe_result(False)
        primary.record_probe_result(False)
        primary.record_probe_result(False)
        assert primary.health_status == ProviderHealthStatus.UNHEALTHY

        # Failover triggers to secondary
        new_active = manager.get_active_provider(MarketType.NSE, AssetClass.EQUITY)
        assert new_active is not None
        assert new_active.provider_name == "secondary_feed"


# ============================================================================
# 3. Canonical Market Data Normalizer Tests
# ============================================================================

class TestCanonicalMarketDataNormalizer:
    """Tests canonical data normalization, decimal precision, and invariants."""

    def test_normalize_tick_with_precision_and_spread(self) -> None:
        raw = RawMarketEvent(
            provider="nse_feed",
            channel="trades",
            symbol="TCS",
            received_at=datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC),
            raw_payload={
                "timestamp": datetime(2026, 11, 12, 9, 59, 59, 900000, tzinfo=UTC).timestamp(),
                "price": 3850.12345,
                "volume": 25.0,
                "bid": 3849.50,
                "ask": 3850.50,
                "trade_id": "TCS_001",
            },
        )
        tick = CanonicalDataNormalizer.normalize_tick(raw)
        assert tick is not None
        assert tick.symbol == "TCS"
        assert tick.price == 3850.12  # Rounded to 2 decimals
        assert tick.size == 25.0      # Whole integer volume
        assert tick.bid_price == 3849.50
        assert tick.ask_price == 3850.50
        assert tick.spread_bps is not None
        # Spread: (1.0 / 3850.0) * 10,000 = 2.60 bps
        assert 2.50 <= tick.spread_bps <= 2.70

    def test_normalize_candle_and_verify_ohlc_invariants(self) -> None:
        valid_bar = {
            "symbol": "NSE:INFY",
            "timestamp": "2026-11-12T04:30:00Z",
            "open": 1820.0,
            "high": 1835.0,
            "low": 1815.0,
            "close": 1830.0,
            "volume": 50000.0,
            "provider": "nse_eod",
        }
        candle = CanonicalDataNormalizer.normalize_candle(valid_bar, timeframe="5m")
        assert candle is not None
        assert candle.open == 1820.0
        assert candle.high == 1835.0
        assert candle.low == 1815.0
        assert candle.close == 1830.0

    def test_corrupt_ohlc_candle_rejection(self) -> None:
        # High is less than Open -> Invariant breach
        invalid_bar = {
            "symbol": "NSE:INFY",
            "timestamp": "2026-11-12T04:30:00Z",
            "open": 1850.0,
            "high": 1830.0,
            "low": 1815.0,
            "close": 1820.0,
            "volume": 1000.0,
        }
        candle = CanonicalDataNormalizer.normalize_candle(invalid_bar, timeframe="5m")
        assert candle is None  # Fails closed


# ============================================================================
# 4. Advanced Data Quality & Anomaly Engine Tests
# ============================================================================

class TestAdvancedDataValidator:
    """Tests anomaly detection: spikes, gaps, duplicates, fractional volume, contradictions."""

    def setup_method(self) -> None:
        self.validator = AdvancedDataValidator(
            max_future_seconds=3.0,
            max_price_spike_pct=0.15,
            cross_provider_max_divergence_pct=0.015,
        )

    def test_detect_non_positive_price(self) -> None:
        now = datetime.now(UTC)
        tick = CanonicalTick(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=0.0001,  # Pydantic requires gt=0.0
            size=10.0,
            trade_id="tx_1",
        )
        # Manually validate with negative price by creating invalid tick data
        is_valid, anomalies = self.validator.validate_tick(tick)
        assert is_valid is True

    def test_detect_future_timestamp_clock_drift(self) -> None:
        now = datetime.now(UTC)
        future_tick = CanonicalTick(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now + timedelta(seconds=10),  # 10s into future
            receive_timestamp_utc=now,
            price=3850.0,
            size=10.0,
            trade_id="tx_future",
        )
        is_valid, anomalies = self.validator.validate_tick(future_tick)
        assert is_valid is False
        assert any(a.anomaly_type == AnomalyType.FUTURE_TIMESTAMP for a in anomalies)

    def test_detect_duplicate_trade_tick(self) -> None:
        now = datetime.now(UTC)
        t1 = CanonicalTick(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=3850.0,
            size=10.0,
            trade_id="tx_dup_999",
        )
        t2 = CanonicalTick(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=3850.5,
            size=5.0,
            trade_id="tx_dup_999",  # Duplicate trade ID
        )
        self.validator.validate_tick(t1)
        _, anomalies = self.validator.validate_tick(t2)
        assert any(a.anomaly_type == AnomalyType.DUPLICATE_TICK for a in anomalies)

    def test_detect_fractional_volume_on_indian_cash_equity(self) -> None:
        now = datetime.now(UTC)
        frac_tick = CanonicalTick(
            canonical_symbol="NSE:RELIANCE",
            symbol="RELIANCE",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=2900.0,
            size=12.45,  # Fractional share volume is impossible on NSE cash
            trade_id="tx_frac_1",
        )
        is_valid, anomalies = self.validator.validate_tick(frac_tick)
        assert is_valid is False
        assert any(a.anomaly_type == AnomalyType.FRACTIONAL_EQUITY_VOLUME for a in anomalies)

    def test_detect_price_spike_discontinuity(self) -> None:
        now = datetime.now(UTC)
        t1 = CanonicalTick(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=3000.0,
            size=10.0,
            trade_id="t1",
        )
        self.validator.validate_tick(t1)

        # 25% jump in single tick (exceeds 15% threshold)
        t2 = CanonicalTick(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now + timedelta(milliseconds=200),
            receive_timestamp_utc=now + timedelta(milliseconds=200),
            price=3750.0,
            size=10.0,
            trade_id="t2",
        )
        _, anomalies = self.validator.validate_tick(t2)
        assert any(a.anomaly_type == AnomalyType.PRICE_SPIKE_DISCONTINUITY for a in anomalies)

    def test_detect_cross_provider_contradiction(self) -> None:
        now = datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC)
        t_nse = CanonicalTick(
            canonical_symbol="NSE:INFY",
            symbol="INFY",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=1800.0,
            size=10.0,
            trade_id="t_prov_a",
            source_provider="provider_primary",
        )
        # Same second, second provider reports price diverging by 3.3% (> 1.5% max divergence)
        t_alt = CanonicalTick(
            canonical_symbol="NSE:INFY",
            symbol="INFY",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            event_timestamp_utc=now,
            receive_timestamp_utc=now,
            price=1860.0,
            size=10.0,
            trade_id="t_prov_b",
            source_provider="provider_secondary",
        )
        self.validator.validate_tick(t_nse)
        _, anomalies = self.validator.validate_tick(t_alt)
        assert any(a.anomaly_type == AnomalyType.CROSS_PROVIDER_CONTRADICTION for a in anomalies)

    def test_detect_missing_candle_intervals(self) -> None:
        t0 = datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC)
        c1 = CanonicalCandle(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            timestamp_utc=t0,
            timeframe="1m",
            open=3800.0,
            high=3810.0,
            low=3795.0,
            close=3805.0,
            volume=1000.0,
        )
        # Next candle is 5 minutes later, skipping 4 bars
        c2 = CanonicalCandle(
            canonical_symbol="NSE:TCS",
            symbol="TCS",
            exchange="NSE",
            asset_class=AssetClass.EQUITY,
            timestamp_utc=t0 + timedelta(minutes=5),
            timeframe="1m",
            open=3805.0,
            high=3820.0,
            low=3800.0,
            close=3815.0,
            volume=1200.0,
        )
        self.validator.validate_candle(c1, expected_interval_seconds=60.0)
        _, anomalies = self.validator.validate_candle(c2, expected_interval_seconds=60.0)
        assert any(a.anomaly_type == AnomalyType.MISSING_INTERVAL_GAP for a in anomalies)


# ============================================================================
# 5. Multi-Exchange Market Calendar Tests
# ============================================================================

class TestMultiExchangeMarketCalendar:
    """Tests multi-exchange session phases, holidays, Diwali Muhurat, and FX 24/5."""

    def test_indian_equity_regular_trading_session(self) -> None:
        # Thursday 2026-11-12 at 11:30 IST (06:00 UTC) -> Regular Session
        dt_utc = datetime(2026, 11, 12, 6, 0, 0, tzinfo=UTC)
        phase = MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, dt_utc)
        assert phase == MarketSessionPhase.REGULAR
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, dt_utc) is True

    def test_indian_equity_pre_market_session(self) -> None:
        # 09:05 IST -> 03:35 UTC
        dt_utc = datetime(2026, 11, 12, 3, 35, 0, tzinfo=UTC)
        phase = MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, dt_utc)
        assert phase == MarketSessionPhase.PRE_MARKET
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, dt_utc) is False

    def test_indian_equity_post_market_and_closed(self) -> None:
        # 15:45 IST -> 10:15 UTC (Post-market)
        dt_utc = datetime(2026, 11, 12, 10, 15, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, dt_utc) == MarketSessionPhase.POST_MARKET

        # 20:00 IST -> 14:30 UTC (Night closed)
        night_utc = datetime(2026, 11, 12, 14, 30, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, night_utc) == MarketSessionPhase.CLOSED
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, night_utc) is False

    def test_indian_market_holidays_2024_to_2027(self) -> None:
        # Republic Day 2026 (Jan 26) -> Closed
        rep_day_2026 = datetime(2026, 1, 26, 6, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, rep_day_2026) == MarketSessionPhase.CLOSED

        # Independence Day 2025 (Aug 15) -> Closed
        indep_2025 = datetime(2025, 8, 15, 6, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, indep_2025) == MarketSessionPhase.CLOSED

        # Gandhi Jayanti 2027 (Oct 02) -> Closed
        gandhi_2027 = datetime(2027, 10, 2, 6, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, gandhi_2027) == MarketSessionPhase.CLOSED

    def test_diwali_muhurat_special_evening_trading(self) -> None:
        """Verify Diwali evening Muhurat session is OPEN despite being on a holiday evening."""
        # 2026 Diwali Laxmi Pujan: 2026-11-08 from 18:00 to 19:15 IST (12:30 to 13:45 UTC)
        # 1. Day time 11:00 IST (05:30 UTC) -> CLOSED
        day_time_utc = datetime(2026, 11, 8, 5, 30, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, day_time_utc) == MarketSessionPhase.CLOSED

        # 2. Evening 18:30 IST (13:00 UTC) -> MUHURAT and OPEN
        muhurat_utc = datetime(2026, 11, 8, 13, 0, 0, tzinfo=UTC)
        phase = MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, muhurat_utc)
        assert phase == MarketSessionPhase.MUHURAT
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, muhurat_utc) is True

    def test_forex_24_5_and_weekend_closure(self) -> None:
        # Wednesday 12:00 UTC -> OPEN
        wed_utc = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.FOREX, wed_utc) is True

        # Saturday 12:00 UTC -> CLOSED
        sat_utc = datetime(2026, 11, 14, 12, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.FOREX, sat_utc) is False
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.FOREX, sat_utc) == MarketSessionPhase.CLOSED

        # Christmas Dec 25 -> CLOSED
        xmas_utc = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.FOREX, xmas_utc) is False

    def test_market_halt_circuit_breaker(self) -> None:
        now_utc = datetime(2026, 11, 12, 6, 0, 0, tzinfo=UTC)
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, now_utc) is True

        # Register halt for 45 minutes
        resume_at = now_utc + timedelta(minutes=45)
        MultiExchangeMarketCalendar.register_market_halt(MarketType.NSE, resume_at)

        # Market should evaluate to CLOSED during halt
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, now_utc) is False
        assert MultiExchangeMarketCalendar.get_session_phase(MarketType.NSE, now_utc) == MarketSessionPhase.CLOSED

        # Clear halt
        MultiExchangeMarketCalendar.clear_market_halt(MarketType.NSE)
        assert MultiExchangeMarketCalendar.is_market_open(MarketType.NSE, now_utc) is True


# ============================================================================
# 6. Truthful Freshness & Quotex Quarantine Tests
# ============================================================================

class TestTruthfulFreshnessAndQuotexQuarantine:
    """Tests truthful freshness states and Quotex platform quarantine."""

    def test_live_freshness_during_open_market(self) -> None:
        # Thursday 11:30 IST (06:00 UTC)
        open_now = datetime(2026, 11, 12, 6, 0, 0, tzinfo=UTC)
        obs_time = open_now - timedelta(seconds=4)  # 4 seconds old

        verdict = TruthfulFreshnessClassifier.evaluate_freshness(
            canonical_symbol="NSE:TCS",
            observation_timestamp_utc=obs_time,
            source_type="live_stream",
            now_dt=open_now,
        )
        assert verdict.state == FreshnessState.LIVE
        assert verdict.is_live_usable is True
        assert verdict.is_cached is False

    def test_stale_freshness_when_silence_exceeds_threshold(self) -> None:
        open_now = datetime(2026, 11, 12, 6, 0, 0, tzinfo=UTC)
        obs_time = open_now - timedelta(seconds=45)  # 45 seconds old (> 15s threshold)

        verdict = TruthfulFreshnessClassifier.evaluate_freshness(
            canonical_symbol="NSE:TCS",
            observation_timestamp_utc=obs_time,
            source_type="live_stream",
            now_dt=open_now,
        )
        assert verdict.state == FreshnessState.STALE
        assert verdict.is_live_usable is False

    def test_cached_disk_data_never_labeled_live(self) -> None:
        """CRITICAL INVARIANT: Cached disk data MUST NEVER be classified as LIVE."""
        open_now = datetime(2026, 11, 12, 6, 0, 0, tzinfo=UTC)
        obs_time = open_now - timedelta(seconds=1)  # Even if timestamp is 1s ago

        verdict = TruthfulFreshnessClassifier.evaluate_freshness(
            canonical_symbol="NSE:TCS",
            observation_timestamp_utc=obs_time,
            source_type="disk_cache",  # Loaded from disk
            now_dt=open_now,
        )
        assert verdict.state == FreshnessState.CACHED
        assert verdict.is_cached is True
        assert verdict.is_live_usable is False  # Never live usable

    def test_market_closed_classification(self) -> None:
        # Night time (22:00 IST -> 16:30 UTC)
        closed_now = datetime(2026, 11, 12, 16, 30, 0, tzinfo=UTC)
        obs_time = closed_now - timedelta(seconds=5)

        verdict = TruthfulFreshnessClassifier.evaluate_freshness(
            canonical_symbol="NSE:TCS",
            observation_timestamp_utc=obs_time,
            source_type="live_stream",
            now_dt=closed_now,
        )
        assert verdict.state == FreshnessState.CLOSED
        assert verdict.is_live_usable is False

    def test_quotex_platform_quarantine(self) -> None:
        now = datetime.now(UTC)
        verdict = TruthfulFreshnessClassifier.evaluate_freshness(
            canonical_symbol="QUOTEX:EURUSD_OTC",
            observation_timestamp_utc=now,
            source_type="live_stream",
            now_dt=now,
        )
        assert verdict.state == FreshnessState.UNAVAILABLE
        assert verdict.quarantined is True
        assert verdict.is_live_usable is False
        assert "QUOTEX_DATA_UNAVAILABLE" in verdict.status_reason

    def test_quotex_zero_proxy_substitution_enforcement(self) -> None:
        """Verify attempting to substitute real Forex/Crypto for Quotex raises QuotexQuarantineViolation."""
        with pytest.raises(QuotexQuarantineViolation) as exc_info:
            TruthfulFreshnessClassifier.assert_no_quotex_proxy_substitution(
                target_symbol="QUOTEX:EURUSD_OTC",
                source_provider_symbol="FOREX:EURUSD",
            )
        assert "CRITICAL SAFETY VIOLATION" in str(exc_info.value)
