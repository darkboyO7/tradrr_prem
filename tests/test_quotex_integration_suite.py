"""Quotex Integration Master Test Suite.

Verifies all 28 required test scenarios from Directive Section 12:
1. Provider disabled by default.
2. Authorized provider initialization.
3. Missing credentials.
4. Invalid credentials.
5. Unsupported API.
6. Network failure.
7. Timeout.
8. Rate-limit response.
9. Malformed JSON or response structure.
10. Invalid OHLC values.
11. Duplicate candles.
12. Out-of-order candles.
13. Missing intervals.
14. Invalid timestamps.
15. Timezone conversion.
16. Stale-data detection.
17. Provider disconnection.
18. Reconnection.
19. Symbol mapping.
20. Unverified symbol rejection.
21. OTC classification.
22. Data provenance retention.
23. No synthetic fallback.
24. No unauthorized account operations.
25. No Quotex order execution.
26. No Quotex route into the binary-options execution engine.
27. UI status accuracy.
28. Shutdown and cleanup.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import pytest

from core.events import ProviderState
from desktop.service_controller import DesktopServiceController
from forex.paper.execution import ForexPaperTradingEngine
from market_data.providers.quotex.config import QuotexProviderConfig
from market_data.providers.quotex.exceptions import (
    QuotexAuthFailedError,
    QuotexAuthorizationRequiredError,
    QuotexConnectionFailedError,
    QuotexErrorCode,
    QuotexInvalidResponseError,
    QuotexRateLimitedError,
    QuotexSymbolUnsupportedError,
    QuotexUnsupportedAPIError,
)
from market_data.providers.quotex.health import QuotexProviderHealth
from market_data.providers.quotex.importer import QuotexDataImporter
from market_data.providers.quotex.models import QuotexDataStatus, QuotexSymbolStatus
from market_data.providers.quotex.normalizer import QuotexNormalizer
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from market_data.providers.quotex.symbols import QuotexSymbolRegistry
from paper_trading.engine import PaperTradingEngine


# ============================================================================
# 1. Provider Disabled By Default
# ============================================================================
def test_01_provider_disabled_by_default():
    cfg = QuotexProviderConfig.from_env()
    assert cfg.enabled is False, "Quotex provider must be disabled by default."
    provider = QuotexMarketDataProvider()
    assert provider.config.enabled is False
    assert provider.state == ProviderState.DISCONNECTED


# ============================================================================
# 2. Authorized Provider Initialization
# ============================================================================
@pytest.mark.asyncio
async def test_02_authorized_provider_initialization():
    cfg = QuotexProviderConfig(enabled=True, data_mode="IMPORT")
    provider = QuotexMarketDataProvider(config=cfg)
    await provider.connect(allow_direct=False)
    assert provider.state == ProviderState.CONNECTED
    assert "IMPORT MODE" in provider.health.connection_status
    await provider.disconnect()


# ============================================================================
# 3. Missing Credentials Handling
# ============================================================================
def test_03_missing_credentials_handling():
    err = QuotexAuthorizationRequiredError()
    assert err.code == QuotexErrorCode.QUOTEX_AUTHORIZATION_REQUIRED
    assert "Authorization credentials are required" in str(err)


# ============================================================================
# 4. Invalid Credentials Handling
# ============================================================================
def test_04_invalid_credentials_handling():
    err = QuotexAuthFailedError()
    assert err.code == QuotexErrorCode.QUOTEX_AUTH_FAILED
    assert "Quotex authorization or credential validation failed" in str(err)


# ============================================================================
# 5. Unsupported API (Direct Connect Rejected)
# ============================================================================
@pytest.mark.asyncio
async def test_05_unsupported_api_direct_connect_rejected():
    cfg = QuotexProviderConfig(enabled=True)
    provider = QuotexMarketDataProvider(config=cfg)
    with pytest.raises(QuotexUnsupportedAPIError) as exc_info:
        await provider.connect(allow_direct=True)
    assert exc_info.value.code == QuotexErrorCode.QUOTEX_UNSUPPORTED_API
    assert provider.state == ProviderState.DISCONNECTED
    assert provider.health.connection_status == "UNSUPPORTED"


# ============================================================================
# 6. Network Failure Handling
# ============================================================================
def test_06_network_failure_handling():
    health = QuotexProviderHealth()
    err = QuotexConnectionFailedError("Socket timeout connecting to server.")
    health.record_error(err.code.value, err.message)
    assert health.consecutive_failures == 1
    snap = health.get_telemetry_snapshot()
    assert snap["last_error_code"] == "QUOTEX_CONNECTION_FAILED"


# ============================================================================
# 7. Timeout Handling
# ============================================================================
def test_07_timeout_handling():
    provider = QuotexMarketDataProvider()
    # Query non-existent data with timeout
    candles = provider.fetch_historical_candles_sync("QUOTEX:EURUSD", timeframe="5m", limit=10, timeout=0.1)
    assert candles == []


# ============================================================================
# 8. Rate Limit Response Handling
# ============================================================================
def test_08_rate_limit_response_handling():
    health = QuotexProviderHealth()
    err = QuotexRateLimitedError("HTTP 429 Too Many Requests", retry_after_s=60.0)
    health.record_error(err.code.value, err.message)
    snap = health.get_telemetry_snapshot()
    assert snap["rate_limit_events"] == 1
    assert snap["last_error_code"] == "QUOTEX_RATE_LIMITED"


# ============================================================================
# 9. Malformed JSON Response Structure
# ============================================================================
def test_09_malformed_json_response_rejected():
    importer = QuotexDataImporter()
    with pytest.raises(QuotexInvalidResponseError) as exc_info:
        importer.parse_json_content("INVALID_JSON{bad", symbol="QUOTEX:EURUSD")
    assert "Malformed JSON" in str(exc_info.value)

    with pytest.raises(QuotexInvalidResponseError) as exc_info2:
        importer.parse_json_content('{"unknown_root": 123}', symbol="QUOTEX:EURUSD")
    assert "must contain 'candles' or 'data'" in str(exc_info2.value)


# ============================================================================
# 10. Invalid OHLC Values Rejected
# ============================================================================
def test_10_invalid_ohlc_values_rejected():
    now = datetime.now(UTC)

    # 1. Negative price
    with pytest.raises(QuotexInvalidResponseError) as exc1:
        QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, -1.0, 1.2, 0.9, 1.0)
    assert "strictly positive" in str(exc1.value)

    # 2. High below Low
    with pytest.raises(QuotexInvalidResponseError) as exc2:
        QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.0, 0.8, 1.1, 1.0)
    assert "exceeds High" in str(exc2.value)

    # 3. Open outside [Low, High]
    with pytest.raises(QuotexInvalidResponseError) as exc3:
        QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.5, 1.2, 0.9, 1.0)
    assert "Open (1.5) outside" in str(exc3.value)

    # 4. Close outside [Low, High]
    with pytest.raises(QuotexInvalidResponseError) as exc4:
        QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.0, 1.2, 0.9, 0.5)
    assert "Close (0.5) outside" in str(exc4.value)


# ============================================================================
# 11. Duplicate Candles Detection
# ============================================================================
def test_11_duplicate_candles_detection():
    now = datetime.now(UTC) - timedelta(hours=1)
    c1 = QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.05, 1.10, 1.00, 1.08)
    c2 = QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.05, 1.10, 1.00, 1.08)

    audit = QuotexNormalizer.validate_series_sequence([c1, c2])
    assert audit["has_duplicates"] is True
    assert audit["duplicate_count"] == 1


# ============================================================================
# 12. Out-of-Order Candles Detection
# ============================================================================
def test_12_out_of_order_candles_detection():
    now = datetime.now(UTC) - timedelta(hours=2)
    c1 = QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now + timedelta(minutes=10), 1.05, 1.10, 1.00, 1.08)
    c2 = QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.05, 1.10, 1.00, 1.08)

    audit = QuotexNormalizer.validate_series_sequence([c1, c2])
    assert audit["is_monotonic"] is False
    assert audit["out_of_order_count"] == 1


# ============================================================================
# 13. Missing Intervals (Gap Detection)
# ============================================================================
def test_13_missing_intervals_gap_detection():
    now = datetime.now(UTC) - timedelta(hours=3)
    # Expected 5m (300s), but gap is 30m (1800s)
    c1 = QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now, 1.05, 1.10, 1.00, 1.08)
    c2 = QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", now + timedelta(minutes=30), 1.05, 1.10, 1.00, 1.08)

    audit = QuotexNormalizer.validate_series_sequence([c1, c2], expected_interval_seconds=300)
    assert audit["gap_count"] == 1
    assert audit["gaps"][0][3] == 1800.0


# ============================================================================
# 14. Invalid Timestamps Rejected
# ============================================================================
def test_14_invalid_timestamps_rejected():
    # Unparseable
    with pytest.raises(ValueError):
        QuotexNormalizer.parse_timestamp_to_utc("NOT_A_DATE")

    # Future beyond 60s tolerance
    far_future = datetime.now(UTC) + timedelta(days=5)
    with pytest.raises(QuotexInvalidResponseError) as exc:
        QuotexNormalizer.validate_and_create_candle("QUOTEX:EURUSD", "5m", far_future, 1.05, 1.10, 1.00, 1.08)
    assert "in the future" in str(exc.value)


# ============================================================================
# 15. Timezone Conversion to UTC
# ============================================================================
def test_15_timezone_conversion_to_utc():
    # IST (+05:30) timestamp string
    raw_ist = "2026-11-20 15:30:00+05:30"
    dt_utc, _ = QuotexNormalizer.parse_timestamp_to_utc(raw_ist)
    assert dt_utc.tzinfo == UTC
    assert dt_utc.hour == 10
    assert dt_utc.minute == 0


# ============================================================================
# 16. Stale-Data Detection
# ============================================================================
def test_16_stale_data_detection():
    health = QuotexProviderHealth(freshness_threshold_seconds=5.0)
    health.record_success(count=1)
    assert health.is_stale is False

    # Simulate stale by backdating last valid record
    health._last_valid_record = datetime.now(UTC) - timedelta(seconds=10.0)
    assert health.is_stale is True


# ============================================================================
# 17. Provider Disconnection
# ============================================================================
@pytest.mark.asyncio
async def test_17_provider_disconnection():
    provider = QuotexMarketDataProvider(QuotexProviderConfig(enabled=True))
    await provider.connect(allow_direct=False)
    assert provider.state == ProviderState.CONNECTED
    await provider.disconnect()
    assert provider.state == ProviderState.DISCONNECTED
    assert provider.health.connection_status == "DISCONNECTED"


# ============================================================================
# 18. Reconnection Backoff
# ============================================================================
def test_18_reconnection_backoff():
    health = QuotexProviderHealth(min_backoff_seconds=2.0, max_backoff_seconds=30.0, backoff_multiplier=2.0, jitter_pct=0.0)
    health.record_error("TEST_ERR", "Failure 1")
    b1 = health.compute_next_backoff()
    assert 2.0 <= b1 <= 5.0

    health.record_error("TEST_ERR", "Failure 2")
    b2 = health.compute_next_backoff()
    assert b2 >= b1


# ============================================================================
# 19. Symbol Mapping
# ============================================================================
def test_19_symbol_mapping():
    m = QuotexSymbolRegistry.resolve_symbol("EURUSD")
    assert m.canonical_symbol == "QUOTEX:EURUSD"
    assert m.underlying_instrument == "FX:EURUSD"
    assert m.is_otc is False
    assert m.is_executable is False


# ============================================================================
# 20. Unverified Symbol Rejection
# ============================================================================
def test_20_unverified_symbol_rejection():
    with pytest.raises(QuotexSymbolUnsupportedError):
        QuotexSymbolRegistry.resolve_symbol("QUOTEX:UNREGISTERED_COIN")


# ============================================================================
# 21. OTC Classification
# ============================================================================
def test_21_otc_classification():
    m_otc = QuotexSymbolRegistry.resolve_symbol("QUOTEX:EURUSD_OTC")
    assert m_otc.is_otc is True
    assert m_otc.status == QuotexSymbolStatus.QUARANTINED

    m_synth = QuotexSymbolRegistry.resolve_symbol("QUOTEX:MSFT_OTC")
    assert m_synth.is_otc is True
    assert m_synth.status == QuotexSymbolStatus.QUARANTINED
    assert m_synth.market_data_source == "UNAVAILABLE_PROPRIETARY_BROKER_RNG"


# ============================================================================
# 22. Data Provenance Retention
# ============================================================================
def test_22_data_provenance_retention():
    now_str = "2026-11-20T10:00:00Z"
    c = QuotexNormalizer.validate_and_create_candle(
        symbol="QUOTEX:EURUSD",
        timeframe="5m",
        raw_ts=now_str,
        open_val=1.05,
        high_val=1.08,
        low_val=1.02,
        close_val=1.06,
        provenance_id="audit_test_file.csv",
    )
    assert c.provenance_id == "audit_test_file.csv"
    assert c.source_provider == "quotex_import"
    assert c.source_timestamp_raw == now_str

    can_c = QuotexNormalizer.to_canonical_candle(c)
    assert can_c.canonical_symbol == "QUOTEX:EURUSD"
    assert can_c.exchange == "QUOTEX"


# ============================================================================
# 23. No Synthetic Fallback
# ============================================================================
def test_23_no_synthetic_fallback():
    provider = QuotexMarketDataProvider()
    # Live quote must be None, never synthetic price
    q = provider.fetch_live_quote_sync("QUOTEX:EURUSD")
    assert q is None

    # Historical candles for unimported symbol must be empty list
    candles = provider.fetch_historical_candles_sync("QUOTEX:EURUSD")
    assert candles == []


# ============================================================================
# 24. No Unauthorized Account Operations
# ============================================================================
def test_24_no_unauthorized_account_operations():
    # Verify no login, session, or credential methods exist in QuotexMarketDataProvider
    provider = QuotexMarketDataProvider()
    assert not hasattr(provider, "login")
    assert not hasattr(provider, "authenticate_account")
    assert not hasattr(provider, "place_broker_order")
    assert not hasattr(provider, "bypass_captcha")


# ============================================================================
# 25. No Quotex Order Execution (Paper Trading Engine Quarantine)
# ============================================================================
def test_25_no_quotex_order_execution():
    engine = PaperTradingEngine.get_instance()
    # Place simulated order for Quotex instrument
    success, order, msg = engine.create_manual_order(
        symbol="QUOTEX:EURUSD",
        side="BUY",
        order_type="MARKET",
        quantity=1.0,
        current_market_price=1.05,
    )
    assert success is False
    assert order.status.value == "REJECTED"
    assert "QUOTEX_EXECUTION_PROHIBITED" in order.rejection_reason or "quarantined" in order.rejection_reason


# ============================================================================
# 26. No Quotex Route into Binary Options Engine (Forex Paper Engine Quarantine)
# ============================================================================
def test_26_no_quotex_route_into_binary_options_engine():
    forex_engine = ForexPaperTradingEngine.get_instance()
    success, pos, msg = forex_engine.open_position(
        symbol="QUOTEX:EURUSD",
        side="BUY",
        lots=0.1,
    )
    assert success is False
    assert pos is None
    assert "quarantined" in msg.lower()


# ============================================================================
# 27. UI Status Accuracy
# ============================================================================
def test_27_ui_status_accuracy():
    ctrl = DesktopServiceController()
    telemetry = ctrl.get_quotex_provider_telemetry()
    assert telemetry["provider_name"] == "Quotex"
    assert telemetry["direct_api_availability"] == "UNSUPPORTED"
    assert telemetry["data_mode"] == "DATA IMPORT MODE"
    assert telemetry["execution_allowed"] is False
    assert telemetry["supported_instruments_count"] == 39


# ============================================================================
# 28. Shutdown and Cleanup
# ============================================================================
def test_28_shutdown_and_cleanup():
    provider = QuotexMarketDataProvider()
    provider.shutdown()
    assert provider.state == ProviderState.DISCONNECTED
    assert provider.health.connection_status == "DISCONNECTED"


# ============================================================================
# 29. CSV Import End-to-End Workflow
# ============================================================================
def test_29_csv_import_end_to_end():
    provider = QuotexMarketDataProvider()
    csv_data = """timestamp,open,high,low,close,volume
2026-11-20 10:00:00,1.0500,1.0550,1.0490,1.0520,100
2026-11-20 10:05:00,1.0520,1.0580,1.0510,1.0560,150
2026-11-20 10:10:00,1.0560,1.0600,1.0550,1.0590,200
"""
    count = provider.import_csv_data(csv_data, symbol="QUOTEX:EURUSD", timeframe="5m")
    assert count == 3
    candles = provider.fetch_historical_candles_sync("QUOTEX:EURUSD", timeframe="5m")
    assert len(candles) == 3
    assert candles[0].open == 1.0500
    assert candles[-1].close == 1.0590


# ============================================================================
# 30. JSON Import End-to-End Workflow
# ============================================================================
def test_30_json_import_end_to_end():
    provider = QuotexMarketDataProvider()
    json_data = """[
        {"timestamp": "2026-11-20T10:00:00Z", "open": 100.0, "high": 105.0, "low": 99.0, "close": 104.0, "volume": 50},
        {"timestamp": "2026-11-20T10:05:00Z", "open": 104.0, "high": 107.0, "low": 103.0, "close": 106.0, "volume": 80}
    ]"""
    count = provider.import_json_data(json_data, symbol="QUOTEX:BTCUSD_QX", timeframe="5m")
    assert count == 2
    candles = provider.fetch_historical_candles_sync("QUOTEX:BTCUSD_QX", timeframe="5m")
    assert len(candles) == 2
    assert candles[0].high == 105.0


@pytest.mark.asyncio
async def test_31_all_routers_and_rest_clients_quarantine_quotex():
    from data.orderbook.consolidated import ConsolidatedOrderBook
    from execution.binance_rest import BinanceRESTExecutionClient
    from execution.router import ChildOrderSlice, RoutingPlan, RoutingPolicy, SmartOrderRouter
    from execution.synthetic_sor import SyntheticSmartOrderRouter

    b_client = BinanceRESTExecutionClient(api_key="", api_secret="", testnet=True)
    for bad_sym in ("QUOTEX:EURUSD_OTC", "QUOTEX:BTCUSD_QX", "OTC:GBPUSD"):
        with pytest.raises(PermissionError, match="QUOTEX_EXECUTION_QUARANTINED"):
            await b_client.place_order(symbol=bad_sym, side="BUY", order_type="MARKET", quantity=1.0, price=1.10)

    sor = SmartOrderRouter(consolidated_book=ConsolidatedOrderBook("QUOTEX:EURUSD_OTC"))
    with pytest.raises(PermissionError, match="QUOTEX_EXECUTION_QUARANTINED"):
        sor.plan_order(symbol="QUOTEX:EURUSD_OTC", side="BUY", quantity=1.0)
    with pytest.raises(PermissionError, match="QUOTEX_EXECUTION_QUARANTINED"):
        await sor.execute_plan(
            RoutingPlan(
                symbol="QUOTEX:EURUSD_OTC",
                side="BUY",
                parent_quantity=1.0,
                policy=RoutingPolicy.BEST_PRICE,
                slices=[
                    ChildOrderSlice(
                        venue="simulated",
                        symbol="QUOTEX:EURUSD_OTC",
                        side="BUY",
                        quantity=1.0,
                        expected_price=1.08,
                        expected_fee=0.0,
                    )
                ],
            )
        )

    syn_sor = SyntheticSmartOrderRouter()
    with pytest.raises(PermissionError, match="QUOTEX_EXECUTION_QUARANTINED"):
        syn_sor.plan_liquidity_split(symbol="QUOTEX:BTCUSD_QX", side="BUY", parent_quantity=1.0)

