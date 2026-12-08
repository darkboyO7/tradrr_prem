"""Test suite for instrument-loading lifecycle, state transitions, and UI decoupling.

Verifies:
1. Instrument loading state machine (IDLE, LOADING, LIVE, DELAYED, CACHED, STALE, DISCONNECTED, ERROR, TIMEOUT).
2. Decoupling of chart and price rendering from prediction engine errors.
3. Symbol switching, cancellation, and sequence tracking (discarding obsolete payloads).
4. Watchdog timeout handling and bounded retry backoff.
5. Verification of all instrument classes: NSE, BSE, Forex, Crypto, and Quotex quarantine.
"""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
import pytest

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from core.events import Candle, DataSourceState, RawMarketEvent
from core.instrument import MarketType
from data.market_state import MarketStateService
from desktop.app import SafeRotatingFileHandler
from desktop.main_window import EvaluationWorker, InstrumentLoadingState, TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController
from models.base import SignalAction
from signals.fusion import FinalSignalDecision


@pytest.fixture(scope="session")
def qapp():
    """Ensure a single QApplication instance exists for Qt tests."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def mock_controller():
    """Create a mock DesktopServiceController for fast unit tests."""
    ctrl = MagicMock(spec=DesktopServiceController)
    ctrl.predictions_paused = False
    ctrl.format_price.side_effect = lambda p, c="INR", m="NSE": f"₹{p:,.2f}" if c == "INR" else f"${p:,.2f}"
    return ctrl


def test_instrument_loading_state_enum():
    """Ensure all 9 canonical states are defined and distinct."""
    expected_states = {
        "IDLE",
        "LOADING",
        "LIVE",
        "DELAYED",
        "CACHED",
        "STALE",
        "DISCONNECTED",
        "ERROR",
        "TIMEOUT",
    }
    actual_states = {s.value for s in InstrumentLoadingState}
    assert actual_states == expected_states


def test_initial_window_state(qapp, mock_controller):
    """Verify default initial state of the desktop window."""
    win = TradingIntelligenceDesktopWindow(mock_controller, auto_start_workers=False)
    assert win.loading_state == InstrumentLoadingState.IDLE
    assert win.lbl_symbol.text() in ("TCS", "NSE:TCS")
    assert win.lbl_price.text() == "₹—"
    assert win.lbl_signal_banner.text() == "LOADING"
    assert win.lbl_signal == win.lbl_signal_banner  # Verify alias
    win.close()


def test_trigger_instrument_evaluation_transitions_to_loading(qapp, mock_controller):
    """Verify triggering evaluation transitions immediately to LOADING and clears prior data."""
    win = TradingIntelligenceDesktopWindow(mock_controller, auto_start_workers=False)

    # Pre-populate with previous data
    win.lbl_price.setText("₹3,500.00")
    win.lbl_signal_banner.setText("BUY")

    # Trigger evaluation for a new symbol
    win.trigger_instrument_evaluation("NSE:RELIANCE")

    assert win.loading_state == InstrumentLoadingState.LOADING
    assert win.active_symbol == "NSE:RELIANCE"
    assert win.lbl_symbol.text() == "NSE:RELIANCE"
    assert win.lbl_price.text() == "—"
    assert win.lbl_session_badge.text() == "LOADING..."
    assert win.lbl_provider_badge.text() == "FEED: LOADING..."
    assert win.lbl_signal_banner.text() == "LOADING"
    assert win._eval_timeout_timer.isActive()

    # Clean up worker and timer
    if win._eval_worker and win._eval_worker.isRunning():
        win._eval_worker.cancel()
        win._eval_worker.wait(1000)
    win._eval_timeout_timer.stop()
    win.close()


def test_obsolete_payload_discarded(qapp, mock_controller):
    """Verify that if user switches symbol, the prior symbol's payload is discarded."""
    win = TradingIntelligenceDesktopWindow(mock_controller, auto_start_workers=False)

    win.trigger_instrument_evaluation("NSE:TCS")
    req_tcs = win._active_request_id

    win.trigger_instrument_evaluation("NSE:INFY")
    req_infy = win._active_request_id
    assert req_infy > req_tcs

    # Simulate an obsolete payload returning from TCS
    obsolete_payload = {
        "request_id": req_tcs,
        "symbol": "NSE:TCS",
        "canonical_symbol": "NSE:TCS",
        "status": "OK",
        "price_display": "₹2,500.00",
        "signal": "SELL",
        "session_badge": "LIVE",
    }
    win._on_evaluation_ready(obsolete_payload)

    # Verify that TCS payload was rejected and window stays on INFY
    assert win.active_symbol == "NSE:INFY"
    assert win.lbl_symbol.text() == "NSE:INFY"
    assert win.lbl_price.text() == "—"  # Not overwritten by TCS price!

    # Simulate current payload returning from INFY
    valid_payload = {
        "request_id": req_infy,
        "symbol": "NSE:INFY",
        "canonical_symbol": "NSE:INFY",
        "status": "OK",
        "price_display": "₹1,150.00",
        "signal": "BUY",
        "session_badge": "LIVE",
        "data_provenance": {"is_live_verified": True, "provider": "nse_provider", "freshness_label": "LIVE (1.2s)"},
        "candles": [{"open": 1145, "high": 1152, "low": 1140, "close": 1150, "volume": 1000}],
    }
    win._on_evaluation_ready(valid_payload)

    assert win.loading_state == InstrumentLoadingState.LIVE
    assert win.lbl_symbol.text() == "NSE:INFY"
    assert win.lbl_price.text() == "₹1,150.00"
    assert win.lbl_signal_banner.text() == "BUY"

    # Clean up
    if win._eval_worker and win._eval_worker.isRunning():
        win._eval_worker.cancel()
        win._eval_worker.wait(1000)
    win.close()


def test_watchdog_timeout_and_bounded_retry(qapp, mock_controller):
    """Verify watchdog timeout transitions to TIMEOUT and bounds retries to 3."""
    win = TradingIntelligenceDesktopWindow(mock_controller, auto_start_workers=False)

    win.trigger_instrument_evaluation("NSE:TCS")
    assert win.loading_state == InstrumentLoadingState.LOADING

    # Trigger watchdog timeout (Attempt 1)
    win._on_evaluation_timeout()
    assert win.loading_state == InstrumentLoadingState.TIMEOUT
    assert "RETRY 1/3" in win.lbl_session_badge.text()
    assert win._retry_counts["NSE:TCS"] == 1

    # Trigger timeout for Attempt 2
    win.loading_state = InstrumentLoadingState.LOADING
    win._on_evaluation_timeout()
    assert win.loading_state == InstrumentLoadingState.TIMEOUT
    assert "RETRY 2/3" in win.lbl_session_badge.text()
    assert win._retry_counts["NSE:TCS"] == 2

    # Trigger timeout for Attempt 3
    win.loading_state = InstrumentLoadingState.LOADING
    win._on_evaluation_timeout()
    assert win.loading_state == InstrumentLoadingState.TIMEOUT
    assert "RETRY 3/3" in win.lbl_session_badge.text()
    assert win._retry_counts["NSE:TCS"] == 3

    # Trigger terminal timeout (Attempt 4)
    win.loading_state = InstrumentLoadingState.LOADING
    win._on_evaluation_timeout()
    assert win.loading_state == InstrumentLoadingState.TIMEOUT
    assert win.lbl_session_badge.text() == "REQUEST TIMED OUT"
    assert win.lbl_signal_banner.text() == "NO-TRADE"
    assert "Request timed out after 3 retry attempts" in win.lbl_why_bullets.text()

    win.close()


def test_chart_price_decoupling_on_prediction_error():
    """Verify evaluate_instrument preserves candles and price even if prediction pipeline raises an error."""
    ctrl = DesktopServiceController()

    with patch("desktop.service_controller.run_live_intelligence_pipeline") as mock_pipeline:
        mock_pipeline.side_effect = RuntimeError("Prediction model inference failed!")

        res = ctrl.evaluate_instrument("NSE:TCS")

        # Market data should still be retrieved successfully
        assert res["symbol"] == "TCS"
        assert res["market"] in ("NSE", "BSE")
        assert res["last_price"] > 0
        assert res["price_display"].startswith("₹")
        assert len(res["candles"]) > 0
        assert res["signal"] == "NO-TRADE"
        assert "PREDICTION_ERROR" in str(res.get("rejection_reasons"))


def test_quotex_strict_quarantine():
    """Verify Quotex instruments are quarantined as QUOTEX DATA UNAVAILABLE with 0 fake data."""
    ctrl = DesktopServiceController()
    res = ctrl.evaluate_instrument("QUOTEX:EURUSD_otc")

    assert res["status"] == "QUOTEX_DATA_UNAVAILABLE"
    assert res["session_badge"] == "QUOTEX DATA UNAVAILABLE"
    assert res["price_display"] == "QUOTEX DATA UNAVAILABLE"
    assert res["last_price"] == 0.0
    assert len(res["candles"]) == 0
    assert res["signal"] == "NO-TRADE"
    assert res["data_provenance"]["is_live_verified"] is False


def test_safe_rotating_file_handler(tmp_path):
    """Verify SafeRotatingFileHandler handles WinError 32 permission errors during rotation."""
    log_file = tmp_path / "test.log"
    handler = SafeRotatingFileHandler(log_file, maxBytes=50, backupCount=2, delay=True)

    with patch.object(handler, "rotate", side_effect=PermissionError(32, "File in use by Windows process")):
        # Should not raise exception even when rollover encounters WinError 32
        handler.doRollover()

    handler.close()


def _build_controlled_fixture(symbol: str, base_price: float, provider: str, timeframe: str = "5m", count: int = 60):
    """Build deterministic OHLCV candles and a matching fresh live quote event."""
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    candles: list[Candle] = []
    price = float(base_price)
    for idx in range(count):
        ts = now - timedelta(minutes=5 * (count - idx))
        drift = math.sin(idx / 4.0) * (base_price * 0.0008) + (idx * base_price * 0.00005)
        o_p = round(price, 5)
        c_p = round(base_price + drift, 5)
        hi = round(max(o_p, c_p) * 1.0006, 5)
        lo = round(min(o_p, c_p) * 0.9994, 5)
        candles.append(
            Candle(
                symbol=symbol,
                timeframe=timeframe,
                timestamp=ts,
                open=o_p,
                high=hi,
                low=lo,
                close=c_p,
                volume=1200.0 + idx * 15.0,
                is_closed=True,
                source_provider=provider,
                source_interval=timeframe,
                retrieved_at=now,
                source_state=DataSourceState.LIVE_VERIFIED,
            )
        )
        price = c_p

    last_close = candles[-1].close
    half_spread = round(last_close * 0.00015, 6)
    quote_ts = datetime.now(UTC)
    if "coinbase" in provider:
        payload = {
            "type": "quote",
            "price": last_close,
            "bid": round(last_close - half_spread, 5),
            "ask": round(last_close + half_spread, 5),
            "mid": last_close,
            "volume": 2500.0,
            "timestamp": quote_ts.timestamp(),
            "event_timestamp": quote_ts.isoformat(),
            "exchange_timestamp": quote_ts.timestamp(),
            "source_state": DataSourceState.LIVE_VERIFIED.value,
        }
    else:
        payload = {
            "price": last_close,
            "bid": round(last_close - half_spread, 5),
            "ask": round(last_close + half_spread, 5),
            "bid_qty": 500.0,
            "ask_qty": 500.0,
            "volume": 25000.0,
            "timestamp": quote_ts.timestamp(),
            "source_state": DataSourceState.LIVE_VERIFIED.value,
        }

    raw_quote = RawMarketEvent(
        provider=provider,
        symbol=symbol,
        channel="quote",
        received_at=quote_ts,
        raw_payload=payload,
    )
    return candles, raw_quote


def test_all_instrument_classes_controlled_evaluation():
    """Verify full evaluation pipeline across NSE, BSE, Forex, and Crypto with deterministic controlled fixtures."""
    base_prices = {
        ("nse_provider", "TCS"): 3920.0,
        ("nse_provider", "RELIANCE"): 1310.0,
        ("bse_provider", "500325"): 1310.5,
        ("bse_provider", "RELIANCE"): 1310.5,
        ("forex_provider", "EURUSD"): 1.0845,
        ("coinbase_exchange_direct", "BTC-USD"): 67500.0,
    }
    fixtures: dict[tuple[str, str], tuple[list[Candle], RawMarketEvent]] = {}

    def _lookup(sym: str, expected_provider: str | None = None):
        key = sym.strip().upper()
        short_key = key.split(":", 1)[1] if ":" in key else key
        if expected_provider:
            prov = expected_provider
        elif key.startswith("BSE:") or (short_key.isdigit() and len(short_key) == 6):
            prov = "bse_provider"
        elif key.startswith("FX:"):
            prov = "forex_provider"
        elif key.startswith("CRYPTO:"):
            prov = "coinbase_exchange_direct"
        else:
            prov = "nse_provider"

        cache_key = (prov, short_key)
        if cache_key not in fixtures:
            fixture_symbol = f"BSE:{short_key}" if prov == "bse_provider" and not key.startswith("BSE:") else (sym if ":" in sym and prov == "bse_provider" else short_key)
            default_price = 1500.0 if prov == "bse_provider" else (1.10 if prov == "forex_provider" else (3000.0 if prov == "coinbase_exchange_direct" else 1650.0))
            price = base_prices.get(cache_key, default_price)
            fixtures[cache_key] = _build_controlled_fixture(fixture_symbol, price, prov)
        return fixtures[cache_key]

    ctrl = DesktopServiceController()
    state_svc = MarketStateService.get_instance()

    with (
        patch.object(state_svc._nse_provider, "is_market_open", return_value=True),
        patch.object(state_svc._nse_provider, "fetch_historical_candles_sync", side_effect=lambda s, **kw: list(_lookup(s, "nse_provider")[0])),
        patch.object(state_svc._nse_provider, "fetch_live_quote_sync", side_effect=lambda s, **kw: _lookup(s, "nse_provider")[1]),
        patch.object(state_svc._bse_provider, "is_market_open", return_value=True),
        patch.object(state_svc._bse_provider, "fetch_historical_candles_sync", side_effect=lambda s, **kw: list(_lookup(s, "bse_provider")[0])),
        patch.object(state_svc._bse_provider, "fetch_live_quote_sync", side_effect=lambda s, **kw: _lookup(s, "bse_provider")[1]),
        patch.object(state_svc._forex_provider, "is_market_open", return_value=True),
        patch.object(state_svc._forex_provider, "fetch_historical_candles_sync", side_effect=lambda s, **kw: list(_lookup(s, "forex_provider")[0])),
        patch.object(state_svc._forex_provider, "fetch_live_quote_sync", side_effect=lambda s, **kw: _lookup(s, "forex_provider")[1]),
        patch.object(state_svc, "_fetch_crypto_candles_and_quote", side_effect=lambda inst, **kw: (list(_lookup(inst.symbol, "coinbase_exchange_direct")[0]), _lookup(inst.symbol, "coinbase_exchange_direct")[1])),
        patch.object(
            DesktopServiceController,
            "get_market_session_status",
            return_value={"is_open": True, "is_pre_market": False, "badge": "SESSION OPEN", "message": "Controlled session open", "countdown_str": "Active"},
        ),
    ):
        symbols_to_test = [
            ("NSE:TCS", "INR", True),
            ("NSE:RELIANCE", "INR", True),
            ("BSE:500325", "INR", True),
            ("FX:EURUSD", "USD", True),
            ("CRYPTO:BTC-USD", "USD", True),
        ]

        for sym, curr, expect_candles in symbols_to_test:
            res = ctrl.evaluate_instrument(sym)
            assert res["status"] == "OK", f"Failed for {sym}: {res.get('status')}"
            assert res["currency"] == curr, f"Expected currency {curr} for {sym}, got {res.get('currency')}"
            assert res["last_price"] > 0, f"Expected positive price for {sym}"
            assert res["price_display"] != "—", f"Expected formatted price display for {sym}"
            assert res["session_badge"] in ("LIVE", "FEED DELAYED", "CACHED / REFERENCE", "MARKET CLOSED")
            if expect_candles:
                assert len(res["candles"]) >= 20, f"Expected >= 20 candles for {sym}"


@pytest.mark.live_external
@pytest.mark.skipif(
    os.getenv("JARVIS_RUN_LIVE_NETWORK_TESTS", "") != "1",
    reason="Live external provider test requires network access (set JARVIS_RUN_LIVE_NETWORK_TESTS=1)",
)
def test_all_instrument_classes_live_external_provider():
    """Verify live external-provider evaluation across NSE, BSE, Forex, and Crypto when network access is enabled."""
    ctrl = DesktopServiceController()

    symbols_to_test = [
        ("NSE:TCS", "INR", True),
        ("NSE:RELIANCE", "INR", True),
        ("BSE:500325", "INR", True),
        ("FX:EURUSD", "USD", True),
        ("CRYPTO:BTC-USD", "USD", True),
    ]

    for sym, curr, expect_candles in symbols_to_test:
        res = ctrl.evaluate_instrument(sym)
        assert res["status"] == "OK", f"Failed for {sym}: {res.get('status')}"
        assert res["last_price"] > 0, f"Expected positive price for {sym}"
        assert res["price_display"] != "—", f"Expected formatted price display for {sym}"
        assert res["session_badge"] in ("LIVE", "FEED DELAYED", "CACHED / REFERENCE", "MARKET CLOSED")
        if expect_candles:
            assert len(res["candles"]) > 0, f"Expected candles for {sym}"
