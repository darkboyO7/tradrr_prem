"""Unit & integration test suite for the Dual Signal System:
1. Individual Stock Analysis Pipeline
2. Automatic NSE/BSE Market Scanner Pipeline
3. Beginner Dashboard Market Opportunities Integration
"""

import os
import sys
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from desktop.service_controller import DesktopServiceController
from desktop.main_window import TradingIntelligenceDesktopWindow


@pytest.fixture(scope="module")
def desktop_env():
    app = QApplication.instance() or QApplication(sys.argv)
    controller = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(controller)
    yield controller, win, app
    controller.stop_background_services()
    win._force_quit = True
    win.tray_icon.hide()
    win.close()


def test_01_desktop_startup_and_services(desktop_env):
    controller, win, app = desktop_env
    res = controller.run_startup_sequence()
    assert res.all_critical_ok is True
    assert res.prediction_engine_ok is True
    assert res.market_connection_ok is True


def test_02_individual_analysis_pipeline(desktop_env):
    controller, win, app = desktop_env
    # Evaluate NSE:TCS
    res = controller.evaluate_instrument("NSE:TCS", timeframe="5m", horizon="1h")
    assert res["status"] in ("OK", "STALE_DATA", "MARKET_CLOSED")
    assert res["signal"] in ("BUY", "SELL", "NO-TRADE", "NEUTRAL")
    assert "confidence_pct" in res
    assert "uncertainty" in res
    assert "price_display" in res
    assert "data_provenance" in res
    assert isinstance(res["candles"], list)


def test_03_individual_analysis_quotex_quarantine(desktop_env):
    controller, win, app = desktop_env
    res = controller.evaluate_instrument("QUOTEX:MSFT_OTC", timeframe="5m", horizon="1h")
    assert res["status"] == "QUOTEX_DATA_UNAVAILABLE"
    assert res["signal"] == "NO-TRADE"
    assert res["confidence_pct"] == 0
    assert len(res["candles"]) == 0
    assert "QUOTEX" in res["session_badge"]
    assert len(res["rejection_reasons"]) > 0


def test_04_market_scanner_report_generation(desktop_env):
    controller, win, app = desktop_env
    report = controller.scan_market_report(market="ALL", limit=20)
    assert report["status"] in ("COMPLETED", "NO_VALID_SIGNAL_AVAILABLE")
    assert report["total_evaluated"] > 0
    assert report["valid_data_count"] > 0
    assert "buy_candidates" in report
    assert "sell_candidates" in report
    assert "rejection_summary" in report
    assert "timestamp_formatted" in report


def test_05_beginner_dashboard_market_opportunities_integration(desktop_env):
    controller, win, app = desktop_env
    report = controller.scan_market_report(market="ALL", limit=20)
    win._populate_market_opportunities(report)
    app.processEvents()

    assert win.table_buy_opps.rowCount() > 0
    assert win.table_sell_opps.rowCount() > 0
    assert "Last Scan:" in win.lbl_opps_timestamp.text()
    assert "Status:" in win.lbl_opps_status.text()


def test_06_scanner_candidate_activation(desktop_env):
    controller, win, app = desktop_env
    # Simulate activating a symbol
    win._on_opp_row_clicked(win.table_buy_opps, 0)
    app.processEvents()
    # Ensure active symbol is set
    assert win.active_symbol is not None
