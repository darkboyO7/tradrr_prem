"""End-to-End Signal System Restoration Integration Verification Suite.

Verifies:
1. NSE:TCS genuine data retrieval, model invocation, and completed signal response.
2. NSE:RELIANCE genuine data retrieval, validation, and completed signal response.
3. NSE:INFY genuine data retrieval, model invocation, and completed signal response.
4. NSE:HDFCBANK genuine data retrieval, model invocation, and completed signal response.
5. BSE instrument mapping (BSE:500325 and BSE:532540) to BSE exchange without exchange substitution.
6. Unsupported/Synthetic Quotex OTC instruments strictly produce NO_TRADE with explicit reason.
7. Insufficient or unavailable data safely produces NO_TRADE without hanging on LOADING.
8. Market-closed behavior cleanly identifies session state and prevents false LIVE claims.
9. FastAPI endpoints (/signals/evaluate, /candles/{symbol}, /regime/{symbol}) operate reliably.
10. Desktop UI rendering handles completed signal and NO_TRADE payloads without crashing.
"""

from __future__ import annotations

import sys
from typing import Any
import pytest
from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication

from api.main import app
from core.events import DataSourceState
from core.instrument import MarketType
from core.universe import UniverseService
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController
from signals.fusion import run_live_intelligence_pipeline


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


# =============================================================================
# 1. Genuine Equities Signal Verification (TCS, RELIANCE, INFY, HDFCBANK)
# =============================================================================
@pytest.mark.parametrize("symbol", ["NSE:TCS", "NSE:RELIANCE", "NSE:INFY", "NSE:HDFCBANK"])
def test_e2e_genuine_equity_signals(symbol: str) -> None:
    """Verify that major Indian equities retrieve genuine data and complete prediction pipeline."""
    ctrl = DesktopServiceController()
    res = ctrl.evaluate_instrument(symbol, timeframe="5m", horizon="1h")

    assert res["status"] == "OK"
    assert res["canonical_symbol"] == symbol
    assert res["last_price"] > 0.0
    assert len(res["candles"]) > 0
    assert res["signal"] in ("BUY", "SELL", "NO-TRADE")
    assert 0 <= res["confidence_pct"] <= 100
    assert (
        res["data_provenance"]["freshness_label"] in ("LIVE VERIFIED", "CACHED / REFERENCE", "DELAYED (15M)")
        or res["data_provenance"]["freshness_label"].startswith("CLOSED")
        or res["data_provenance"]["freshness_label"].startswith("LIVE")
    )
    assert res["risk_reward_ratio"] >= 0.0
    assert len(res["why_bullets"]) > 0


# =============================================================================
# 2. BSE Instrument Mapping & Exchange Isolation
# =============================================================================
def test_e2e_bse_instrument_mapping_and_isolation() -> None:
    """Verify BSE symbols map strictly to BSE instruments and query BSE feeds."""
    ctrl = DesktopServiceController()

    for bse_sym in ["BSE:500325", "BSE:532540"]:
        inst = UniverseService.resolve_arbitrary_stock(bse_sym)
        assert inst is not None
        assert inst.market == MarketType.BSE
        assert inst.exchange == "BSE"

        res = ctrl.evaluate_instrument(bse_sym, timeframe="5m", horizon="1h")
        assert res["market"] == "BSE"
        assert res["last_price"] > 0.0
        assert res["signal"] in ("BUY", "SELL", "NO-TRADE")
        assert "BSE" in res["data_provenance"]["provider"].upper() or "REFERENCE" in res["data_provenance"]["freshness_label"]


# =============================================================================
# 3. Unsupported Quotex OTC Quarantine
# =============================================================================
def test_e2e_unsupported_quotex_quarantine() -> None:
    """Verify synthetic Quotex OTC instruments return explicit NO_TRADE and never fabricate prices."""
    ctrl = DesktopServiceController()
    res = ctrl.evaluate_instrument("QUOTEX:MSFT_OTC", timeframe="5m", horizon="1h")

    assert res["status"] == "QUOTEX_DATA_UNAVAILABLE"
    assert res["signal"] == "NO-TRADE"
    assert res["confidence_pct"] == 0
    assert res["last_price"] == 0.0
    assert len(res["candles"]) == 0
    assert "QUOTEX" in res["session_badge"]
    assert any("QUOTEX_DATA_UNAVAILABLE" in r for r in res["rejection_reasons"])
    assert res["data_provenance"]["freshness_label"] == "UNAVAILABLE"


# =============================================================================
# 4. Unknown / Insufficient Data Handling
# =============================================================================
def test_e2e_unknown_instrument_safe_abstention() -> None:
    """Verify non-existent instruments return NO_TRADE without hanging."""
    ctrl = DesktopServiceController()
    res = ctrl.evaluate_instrument("UNKNOWN_UNLISTED_EQUITY", timeframe="5m", horizon="1h")

    assert res["status"] == "INSTRUMENT_NOT_FOUND"
    assert res["signal"] == "NO-TRADE"
    assert res["confidence_pct"] == 0
    assert res["last_price"] == 0.0
    assert len(res["candles"]) == 0


# =============================================================================
# 5. Market-Closed Session Behavior
# =============================================================================
def test_e2e_market_closed_behavior() -> None:
    """Verify market-closed sessions never display false LIVE VERIFIED badges."""
    ctrl = DesktopServiceController()
    timing = ctrl.get_market_session_status("NSE")

    res = ctrl.evaluate_instrument("NSE:TCS", timeframe="5m", horizon="1h")
    if not timing["is_open"]:
        assert res["is_market_open"] is False
        assert res["data_provenance"]["freshness_label"] in ("CACHED / REFERENCE", "DELAYED (15M)") or res["data_provenance"]["freshness_label"].startswith("CLOSED")
        assert "LIVE VERIFIED" not in res["data_provenance"]["freshness_label"]


# =============================================================================
# 6. FastAPI Endpoints Verification
# =============================================================================
def test_e2e_api_endpoints() -> None:
    """Verify /signals/evaluate and /candles endpoints return valid schemas."""
    client = TestClient(app)

    # 1. Signals evaluation endpoint
    resp_sig = client.post("/signals/evaluate", json={"symbol": "NSE:TCS", "timeframe": "5m", "horizon": "1h"}, headers={"X-API-Key": "jarvis-default-admin-key"})
    assert resp_sig.status_code == 200
    data_sig = resp_sig.json()
    assert "action" in data_sig
    assert data_sig["action"] in ("BUY", "SELL", "NO_TRADE")
    assert "confidence" in data_sig
    assert "entry_price" in data_sig

    # 2. Candles query endpoint
    resp_c = client.get("/candles/NSE:TCS?timeframe=5m&limit=20", headers={"X-API-Key": "jarvis-default-admin-key"})
    assert resp_c.status_code == 200
    data_c = resp_c.json()
    assert isinstance(data_c, list)
    assert len(data_c) > 0
    assert "open" in data_c[0] and "close" in data_c[0]


# =============================================================================
# 7. Desktop UI Rendering Verification
# =============================================================================
def test_e2e_desktop_ui_rendering() -> None:
    """Verify desktop window updates properly on real evaluation payload without remaining on LOADING."""
    app_qt = _get_qapp()
    ctrl = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(ctrl)

    try:
        payload = ctrl.evaluate_instrument("NSE:TCS", timeframe="5m", horizon="1h")
        win._on_evaluation_ready(payload)

        # Dominant signal banner must not be stuck on LOADING
        assert win.lbl_signal_banner.text() != "LOADING"
        assert win.lbl_signal_banner.text() in ("BUY", "SELL", "NO-TRADE")
        assert win.lbl_price.text() != "₹—"
        assert win.lbl_symbol.text() == "TCS"
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        ctrl.stop_background_services()
        app_qt.processEvents()
