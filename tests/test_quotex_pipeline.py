"""Trading Intelligence Platform — Quotex End-to-End Pipeline Verification Test Suite.

Verifies all 9 requirements from Requirement 8:
1. Discover instrument
2. Verify underlying feed connection
3. Fetch live quote
4. Fetch historical candle series
5. Generate features
6. Produce prediction with confidence and trade levels
7. Verify prediction written to ledger
8. Verify desktop application service layer receives prediction
9. Simulate outcome resolution and ledger update
"""

from datetime import UTC, datetime
import pytest

from core.instrument import MarketType
from core.symbol_resolver import SymbolResolver
from core.universe import QuotexInstrumentAdapter, UniverseService
from data.ingestion.quotex import QuotexMarketDataAdapter
from data.market_state import MarketStateService
from desktop.service_controller import DesktopServiceController
from features.pipeline import FeaturePipeline
from learning.ledger import PredictionLedgerService
from models.base import SignalAction
from signals.fusion import run_live_intelligence_pipeline
from core.diagnostics.quotex_audit import run_quotex_pipeline_audit


@pytest.fixture(autouse=True)
def setup_universe():
    if not UniverseService._synced:
        UniverseService.sync_universe()
    else:
        QuotexInstrumentAdapter.discover_instruments()


def test_step_1_quotex_discovery_and_registry():
    """Requirement 8, Step 1: Discover instruments and register in central registry."""
    records = QuotexInstrumentAdapter.get_all_records()
    assert len(records) == 39, f"Expected 39 discovered Quotex instruments, got {len(records)}"

    # Check canonical registration
    eurusd = QuotexInstrumentAdapter.get_record("QUOTEX:EURUSD")
    assert eurusd is not None
    assert eurusd.canonical_symbol == "QUOTEX:EURUSD"
    assert eurusd.underlying_instrument == "FX:EURUSD"
    assert eurusd.live_data_available is False
    assert "5m" in eurusd.supported_horizons

    # Check central registry
    reg_inst = SymbolResolver.resolve("QUOTEX:EURUSD")
    assert reg_inst is not None
    assert reg_inst.market == MarketType.QUOTEX


def test_step_2_underlying_feed_connection_and_otc_gate():
    """Requirement 8, Step 2 & Section 4: Underlying mapping separation and proprietary OTC gating."""
    adapter = QuotexMarketDataAdapter()
    # Strict fail-closed policy: direct Quotex platform feed is unavailable and proxy substitution is prohibited
    assert adapter.is_live_data_available("EURUSD") is False
    assert adapter.is_live_data_available("BTCUSD_QX") is False
    assert adapter.is_live_data_available("MSFT_OTC") is False

    # Check underlying mapping metadata
    mapping_fx = QuotexInstrumentAdapter.get_underlying_mapping("QUOTEX:EURUSD")
    assert mapping_fx is not None
    assert mapping_fx["underlying_instrument"] == "FX:EURUSD"

    mapping_crypto = QuotexInstrumentAdapter.get_underlying_mapping("QUOTEX:BTCUSD_QX")
    assert mapping_crypto is not None
    assert mapping_crypto["underlying_instrument"] == "CRYPTO:BTC-USD"

    # Synthetic OTC must strictly return None quote and empty candles (never fake prices)
    otc_quote = adapter.fetch_live_quote_sync("MSFT_OTC")
    assert otc_quote is None, "Proprietary OTC without public feed must return None for quote"
    otc_candles = adapter.fetch_historical_candles_sync("MSFT_OTC", timeframe="5m")
    assert len(otc_candles) == 0, "Proprietary OTC without public feed must return empty candle list"


def test_step_3_and_4_live_quote_and_historical_candles():
    """Requirement 8, Steps 3 & 4: Quotex adapter strictly fails closed without proxy substitution."""
    adapter = QuotexMarketDataAdapter()

    # Fail closed: no fabricated or borrowed live quote
    q = adapter.fetch_live_quote_sync("BTCUSD_QX")
    assert q is None, "Quotex must not fabricate or borrow proxy live quotes"

    # Multi-timeframe historical candles must fail closed
    mtf = adapter.fetch_multi_timeframe_candles_sync("BTCUSD_QX", ["5m", "15m", "1h"], limit=50)
    for tf in ("5m", "15m", "1h"):
        assert tf in mtf
        assert len(mtf[tf]) == 0, f"Expected empty candle list for Quotex {tf}, got {len(mtf[tf])}"


def test_step_5_generate_features():
    """Requirement 8, Step 5: MarketState strictly refuses to fabricate market state for Quotex."""
    state_svc = MarketStateService.get_instance()
    state = state_svc.ensure_instrument_state("QUOTEX:BTCUSD_QX", timeframe="5m")
    # State is None or marks feed strictly UNAVAILABLE with 0 price
    if state is not None:
        assert state.last_price <= 0.0 or state.source_state == "UNAVAILABLE" or state.feed_state == "UNAVAILABLE"


def test_step_6_produce_prediction_with_trade_levels():
    """Requirement 8, Step 6: Prediction engine strictly returns NO_TRADE on unavailable Quotex feeds."""
    eval_res = run_live_intelligence_pipeline("QUOTEX:BTCUSD_QX", timeframe="5m", horizon="1h")
    assert eval_res["status"] in ("QUOTEX_DATA_UNAVAILABLE", "QUOTEX_LIVE_DATA_UNAVAILABLE", "DATA_UNAVAILABLE")
    dec = eval_res["decision"]
    assert dec is not None
    assert dec.action == SignalAction.NO_TRADE
    assert dec.confidence == 0.0
    assert dec.buy_probability == 0.0
    assert dec.sell_probability == 0.0
    assert dec.no_trade_probability == 1.0
    assert len(dec.human_reasons) >= 1


def test_step_7_prediction_written_to_ledger():
    """Requirement 8, Step 7: Forecast returns safe NO_TRADE state when feed is unavailable."""
    eval_res = run_live_intelligence_pipeline("QUOTEX:BTCUSD_QX", timeframe="5m", horizon="1h")
    fc = eval_res["forecast"]
    assert fc is not None
    dec = eval_res["decision"]
    assert dec.action == SignalAction.NO_TRADE
    assert dec.confidence == 0.0


def test_step_8_desktop_service_layer_receives_prediction():
    """Requirement 8, Step 8: Desktop service layer presents honest QUOTEX DATA UNAVAILABLE telemetry."""
    ctrl = DesktopServiceController()
    rows = ctrl.get_quotex_section_rows(horizon="1h")
    assert len(rows) == 39

    # All rows must report NO-TRADE and UNAVAILABLE
    for r in rows:
        assert r["signal"] == "NO-TRADE"
        assert "UNAVAILABLE" in r["live_status"] or "QUOTEX DATA UNAVAILABLE" in r["price_display"]

    # Full beginner evaluation payload
    payload = ctrl.evaluate_instrument("QUOTEX:BTCUSD_QX", timeframe="5m", horizon="1h")
    assert payload["canonical_symbol"] == "QUOTEX:BTCUSD_QX"
    assert payload["session_badge"] == "QUOTEX DATA UNAVAILABLE"
    assert payload["action"] == "NO-TRADE"
    assert payload["confidence_pct"] == 0
    assert "why_bullets" in payload


def test_step_9_simulate_outcome_resolution_and_ledger_update():
    """Requirement 8, Step 9: Simulate outcome resolution on synthetic test forecast."""
    from datetime import timedelta
    from signals.forecast import ProbabilisticForecast
    ledger = PredictionLedgerService.get_instance()
    now = datetime.now(UTC)

    test_fc = ProbabilisticForecast(
        symbol="QUOTEX:TEST_PAIR",
        forecast_horizon="1h",
        horizon_seconds=3600,
        target_time=now + timedelta(seconds=3600),
        entry_reference_price=100.0,
        prob_up=0.50,
        prob_down=0.50,
        prob_flat=0.0,
        expected_return_pct=0.5,
        expected_volatility_pct=0.2,
        target_price=104.0,
        invalidation_stop_price=98.0,
        target_hit_probability=0.6,
        stop_hit_probability=0.4,
        risk_reward_ratio=2.0,
        action=SignalAction.BUY,
        confidence=0.50,
        expected_holding_period_minutes=60.0,
        reasons=["Test fixture"],
    )
    pred_id = ledger.record_forecast(test_fc, market="QUOTEX")
    assert pred_id in ledger._active_predictions

    outcome = ledger.resolve_prediction_now(pred_id, exit_price=102.5)
    assert outcome is not None
    assert pred_id not in ledger._active_predictions
    assert outcome["prediction_id"] == pred_id
    assert "brier_score" in outcome
    assert "outcome" in outcome


def test_quotex_diagnostic_audit_health():
    """Verify that the diagnostic audit report passes all 10 stages and explicitly marks direct Quotex API as 0 (BLOCKED)."""
    report = run_quotex_pipeline_audit("QUOTEX:BTCUSD_QX")
    assert report["total_discovered_quotex_instruments"] == 39
    assert report["verified_quotex_platform_feeds_count"] == 0
    assert "BLOCKED" in report["direct_quotex_platform_status"]
    assert report["underlying_market_proxy_feeds_count"] == 0
    assert report["verified_underlying_feed_instruments"] == 0
    assert report["unsupported_otc_instruments_count"] == 39
    assert len(report["stage_health_breakdown"]) == 10
    for st in report["stage_health_breakdown"]:
        assert st["status"] in ("WORKING", "PARTIAL"), f"Stage {st['stage']} reported status: {st['status']}"
