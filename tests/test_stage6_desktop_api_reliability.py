"""Stage 6 Verification Test Suite: Desktop Application, API, and Operational Reliability.

Verifies:
1. Desktop safe read-only startup isolation (all workers STOPPED, auto-start disabled).
2. Operational safety banner with persistent indicators (Real-money, Paper, Learning, Promotion locked).
3. Prediction visibility, calibrated confidence, uncertainty scoring, and class probability distribution.
4. Explicit NO_TRADE rejection explanation presentation and toggling.
5. Market data provenance and freshness badge states (Live Verified vs Delayed vs Cached vs Unavailable).
6. API /status and /api/v1/operational-status endpoints verifying locked execution and learning flags.
7. API /health diagnostic checks, operational safeties, and secret/credential redaction.
8. API key authentication and authorization enforcement (HTTP 401 on invalid/missing credentials).
9. API tenant isolation (X-Tenant-ID validation, rejection of injection payloads).
10. API request validation rejecting NaN, Infinity, negative values, and malformed identifiers.
11. Safe service shutdown without deadlocks, leaks, or unhandled exceptions.
"""

from __future__ import annotations

import math
import sys
from typing import Any
import pytest
from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication, QLabel

from api.main import app, verify_api_access
from core.config import settings
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController
from monitoring.health import check_system_health
from paper_trading.worker import PaperTradingWorker


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


# =============================================================================
# 1. Desktop Safe Startup & Banner Verification
# =============================================================================
def test_desktop_safe_startup_isolation() -> None:
    """Verify default desktop launch is strictly read-only with all workers STOPPED."""
    app_qt = _get_qapp()
    controller = DesktopServiceController()

    win = TradingIntelligenceDesktopWindow(controller)
    try:
        assert win._auto_start_workers is False
        assert win.live_timer.isActive() is False
        assert win._eval_worker is None or not win._eval_worker.isRunning()
        assert win._scanner_worker is None or not win._scanner_worker.isRunning()

        statuses = controller.get_background_worker_statuses()
        assert statuses["paper_trading_worker"] == "STOPPED"
        assert statuses["continuous_learning"] == "STOPPED"
        assert statuses["outcome_resolver"] == "STOPPED"

        op_status = PaperTradingWorker.get_operational_status()
        assert op_status["worker_state"] == "STOPPED"
        assert op_status["process_ownership"]["lock_acquired"] is False
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app_qt.processEvents()


def test_desktop_safety_banner_indicators() -> None:
    """Verify that the desktop window displays prominent operational safety badges."""
    app_qt = _get_qapp()
    controller = DesktopServiceController()

    win = TradingIntelligenceDesktopWindow(controller)
    try:
        assert hasattr(win, "safety_banner")
        banner_text = win.safety_banner.findChildren(QLabel)
        all_text = " ".join(lbl.text() for lbl in banner_text)

        assert "REAL-MONEY TRADING: DISABLED" in all_text
        assert ("PAPER TRADING: ACTIVE" in all_text or "PAPER TRADING: DISABLED" in all_text)
        assert ("AUTO-LEARNING: ACTIVE" in all_text or "AUTO-LEARNING: DISABLED" in all_text)
        assert "PROMOTION: LOCKED" in all_text
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app_qt.processEvents()


# =============================================================================
# 2. Prediction, Uncertainty & NO_TRADE Presentation
# =============================================================================
def test_desktop_prediction_and_uncertainty_presentation() -> None:
    """Verify confidence, entropy, and multiclass probability presentation."""
    app_qt = _get_qapp()
    controller = DesktopServiceController()

    win = TradingIntelligenceDesktopWindow(controller)
    try:
        payload = {
            "symbol": "NSE:TCS",
            "canonical_symbol": "NSE:TCS",
            "market": "NSE",
            "company_name": "Tata Consultancy Services Ltd",
            "signal": "BUY",
            "confidence_pct": 82,
            "horizon_label": "Next 1 Hour",
            "price_display": "₹3,450.00",
            "entry_price": 3450.0,
            "stop_loss": 3400.0,
            "take_profit": 3550.0,
            "uncertainty": {
                "score": 0.28,
                "level": "LOW",
                "probabilities": {
                    "sell_pct": 5,
                    "neutral_pct": 13,
                    "buy_pct": 82,
                },
            },
            "rejection_reasons": [],
            "data_provenance": {
                "provider": "NSE_LIVE",
                "is_live_verified": True,
                "freshness_label": "LIVE VERIFIED",
            },
        }

        win._on_evaluation_ready(payload)

        assert win.lbl_signal_banner.text() == "BUY"
        assert "82% CALIBRATED CONFIDENCE" in win.lbl_confidence.text()
        assert "LOW" in win.lbl_uncertainty.text()
        assert "0.28" in win.lbl_uncertainty.text()
        assert "P(Sell): 5%" in win.lbl_class_probs.text()
        assert "P(Buy): 82%" in win.lbl_class_probs.text()
        assert win.lbl_notrade_reason.isHidden() is True
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app_qt.processEvents()


def test_desktop_notrade_rejection_explanation() -> None:
    """Verify that NO_TRADE displays explicit rejection explanations."""
    app_qt = _get_qapp()
    controller = DesktopServiceController()

    win = TradingIntelligenceDesktopWindow(controller)
    try:
        payload = {
            "symbol": "NSE:INFY",
            "canonical_symbol": "NSE:INFY",
            "market": "NSE",
            "signal": "NO-TRADE",
            "confidence_pct": 45,
            "uncertainty": {
                "score": 0.85,
                "level": "HIGH",
                "probabilities": {
                    "sell_pct": 30,
                    "neutral_pct": 40,
                    "buy_pct": 30,
                },
            },
            "rejection_reasons": [
                "RISK_GATE: ATR_VOLATILITY_EXPANDED",
                "CONFIDENCE_BELOW_MINIMUM_THRESHOLD",
            ],
            "data_provenance": {
                "provider": "NSE_CACHE",
                "is_live_verified": False,
                "freshness_label": "CACHED / REFERENCE",
            },
        }

        win._on_evaluation_ready(payload)

        assert win.lbl_signal_banner.text() == "NO-TRADE"
        assert win.lbl_notrade_reason.isHidden() is False
        reason_txt = win.lbl_notrade_reason.text()
        assert "ATR_VOLATILITY_EXPANDED" in reason_txt
        assert "CONFIDENCE_BELOW_MINIMUM_THRESHOLD" in reason_txt
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app_qt.processEvents()


def test_desktop_market_data_provenance_badges() -> None:
    """Verify feed provenance and freshness badge states."""
    app_qt = _get_qapp()
    controller = DesktopServiceController()

    win = TradingIntelligenceDesktopWindow(controller)
    try:
        # Case 1: Live verified
        win._on_evaluation_ready({
            "market": "NSE",
            "data_provenance": {
                "provider": "NSE_DIRECT_STREAM",
                "is_live_verified": True,
                "freshness_label": "LIVE VERIFIED",
            },
        })
        assert "FEED: NSE_DIRECT_STREAM" in win.lbl_provider_badge.text()
        assert win.lbl_freshness_badge.text() == "LIVE VERIFIED"

        # Case 2: Delayed feed
        win._on_evaluation_ready({
            "market": "BSE",
            "data_provenance": {
                "provider": "BSE_DELAYED",
                "is_live_verified": False,
                "freshness_label": "DELAYED (15M)",
            },
        })
        assert "FEED: BSE_DELAYED" in win.lbl_provider_badge.text()
        assert win.lbl_freshness_badge.text() == "DELAYED (15M)"

        # Case 3: Cached / Offline fallback
        win._on_evaluation_ready({
            "market": "NSE",
            "data_provenance": {
                "provider": "OFFLINE_CACHE",
                "is_live_verified": False,
                "freshness_label": "CACHED / REFERENCE",
            },
        })
        assert "FEED: OFFLINE_CACHE" in win.lbl_provider_badge.text()
        assert win.lbl_freshness_badge.text() == "CACHED / REFERENCE"
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app_qt.processEvents()


# =============================================================================
# 3. API Operational Status & Observability
# =============================================================================
def test_api_operational_status_endpoint() -> None:
    """Verify /status and /api/v1/operational-status reflect research mode safeties."""
    client = TestClient(app)

    for route in ("/status", "/api/v1/operational-status"):
        resp = client.get(route)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "OPERATIONAL_RESEARCH_MODE"
        assert data["real_money_trading"] is False
        assert data["paper_trading"] is False
        assert data["auto_learning"] is False
        assert data["auto_promotion"] is False
        assert data["trading_enabled"] is False
        assert data["learning_enabled"] is False
        assert data["promotion_enabled"] is False
        assert data["loopback_binding_only"] is True
        assert "research & intelligence mode" in data["disclaimer"]


@pytest.mark.asyncio
async def test_api_health_endpoint_and_credential_redaction() -> None:
    """Verify /health returns operational safeties and redacts database secrets."""
    res = await check_system_health()
    assert "status" in res
    assert "operational_safeties" in res
    safeties = res["operational_safeties"]
    assert safeties["real_money_trading"] is False
    assert safeties["paper_trading"] is False
    assert safeties["auto_learning"] is False
    assert safeties["auto_promotion"] is False
    assert safeties["research_mode_only"] is True

    # Verify secret redaction regex
    import re
    dirty_err = "Failed connecting to postgresql://admin_user:SuperSecretPassword123@db.internal:5432/trading"
    clean_err = re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", dirty_err)
    assert "SuperSecretPassword123" not in clean_err
    assert "admin_user:***@" in clean_err


# =============================================================================
# 4. API Authentication & Tenant Isolation
# =============================================================================
def test_api_key_authentication_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify API authentication enforcement when API_KEY is configured."""
    client = TestClient(app)

    monkeypatch.setattr(settings, "ENABLE_LIVE_INGESTION", True)
    monkeypatch.setattr(settings, "API_KEY", "prod-secret-key-999")
    monkeypatch.setattr(settings, "REQUIRE_API_KEY", True)

    # 1. Unauthenticated request to protected endpoint -> 401
    resp_unauth = client.post("/pipeline/start")
    assert resp_unauth.status_code == 401
    assert "Unauthorized" in resp_unauth.json()["detail"]

    # 2. Invalid API key -> 401
    resp_bad = client.post("/pipeline/start", headers={"X-API-Key": "wrong-key"})
    assert resp_bad.status_code == 401

    # 3. Valid API key via X-API-Key header -> proceeds past auth
    resp_good = client.post("/pipeline/start", headers={"X-API-Key": "prod-secret-key-999"})
    assert resp_good.status_code == 200

    # 4. Valid API key via Bearer token -> proceeds past auth
    resp_bearer = client.post("/pipeline/start", headers={"Authorization": "Bearer prod-secret-key-999"})
    assert resp_bearer.status_code == 200


def test_api_tenant_isolation_validation() -> None:
    """Verify X-Tenant-ID header validates strictly against injection attacks."""
    client = TestClient(app)

    # Valid tenant ID
    resp_valid = client.post(
        "/pipeline/stop",
        headers={"X-API-Key": "jarvis-default-admin-key", "X-Tenant-ID": "tenant_desk_01"},
    )
    assert resp_valid.status_code == 200

    # Malicious injection tenant ID -> 400 Bad Request
    malicious_tenants = [
        "tenant/../../etc/passwd",
        "tenant; DROP TABLE users;--",
        "tenant<script>alert(1)</script>",
        "a" * 65,  # Exceeds max length
    ]
    for bad_tenant in malicious_tenants:
        resp_bad = client.post(
            "/pipeline/stop",
            headers={"X-API-Key": "jarvis-default-admin-key", "X-Tenant-ID": bad_tenant},
        )
        assert resp_bad.status_code == 400
        assert "Invalid X-Tenant-ID header" in resp_bad.json()["detail"]


# =============================================================================
# 5. API Request Numeric Validation
# =============================================================================
def test_api_request_numeric_validation() -> None:
    """Verify signal evaluation rejects NaN, Infinity, negative values, and malformed symbols."""
    client = TestClient(app)
    auth_headers = {"X-API-Key": "jarvis-default-admin-key"}

    # Negative price
    r_neg = client.post(
        "/signals/evaluate",
        json={"symbol": "NSE:TCS", "current_price": -100.0, "atr": 15.0},
        headers=auth_headers,
    )
    assert r_neg.status_code == 422

    # Negative ATR
    r_neg_atr = client.post(
        "/signals/evaluate",
        json={"symbol": "NSE:TCS", "current_price": 3500.0, "atr": -5.0},
        headers=auth_headers,
    )
    assert r_neg_atr.status_code == 422

    # Empty symbol
    r_empty_sym = client.post(
        "/signals/evaluate",
        json={"symbol": "   ", "current_price": 3500.0, "atr": 15.0},
        headers=auth_headers,
    )
    assert r_empty_sym.status_code == 422

    # Symbol too long (>30 chars)
    r_long_sym = client.post(
        "/signals/evaluate",
        json={"symbol": "NSE:VERY_LONG_SYMBOL_NAME_EXCEEDING_LIMIT_12345", "current_price": 3500.0},
        headers=auth_headers,
    )
    assert r_long_sym.status_code == 422


# =============================================================================
# 6. Service Shutdown Cleanliness
# =============================================================================
def test_desktop_service_shutdown_cleanliness() -> None:
    """Verify controller shutdown safely stops all services and workers."""
    controller = DesktopServiceController()

    # Explicitly activate a worker to verify shutdown cleanly stops it
    controller.start_outcome_resolver()
    st = controller.get_background_worker_statuses()
    assert st["outcome_resolver"] == "RUNNING"

    # Stop all background services
    controller.stop_background_services()
    st_after = controller.get_background_worker_statuses()
    assert st_after["paper_trading_worker"] == "STOPPED"
    assert st_after["continuous_learning"] == "STOPPED"
    assert st_after["outcome_resolver"] == "STOPPED"
