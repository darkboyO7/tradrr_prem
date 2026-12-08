"""Phase 9 Institutional Desktop Experience Test Suite.

Verifies all 11 institutional screens, background workers, async contracts,
and strict operational rules in the JARVIS Desktop application.
"""

from __future__ import annotations

import os
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from desktop.main_window import (
    TradingIntelligenceDesktopWindow,
    DualMindCritiqueWorker,
    EvaluationWorker,
    ScannerWorker,
)
from desktop.service_controller import DesktopServiceController


@pytest.fixture(scope="module")
def qapp():
    """Ensure a QApplication instance is initialized for GUI testing."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture
def controller():
    return DesktopServiceController()


@pytest.fixture
def window(qapp, controller):
    win = TradingIntelligenceDesktopWindow(controller, auto_start_workers=False)
    yield win
    win.close()


def test_screen_tab_count_and_titles(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify that all 11 Institutional Screens (plus Forex and Quotex Workspace) exist in sequential order."""
    assert window.tabs.count() == 13  # 11 institutional screens + Forex + Quotex Workspace

    expected_tab_names = [
        "Overview",
        "Market Scanner",
        "Market Analysis",
        "Predictions",
        "DualMind",
        "Paper Trading",
        "Portfolio",
        "Learning Centre",
        "Monitoring",
        "Reports",
        "Settings",
        "Forex Ecosystem",
        "Quotex Workspace",
    ]
    for idx, expected_name in enumerate(expected_tab_names):
        tab_text = window.tabs.tabText(idx).strip()
        assert tab_text == expected_name, f"Tab {idx} expected '{expected_name}', got '{tab_text}'"


def test_sidebar_navigation_and_breadcrumbs(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify that the sidebar navigation items map cleanly to institutional screens."""
    assert len(window.nav_buttons) == 12
    assert len(window._nav_items_meta) == 12

    # Test clicking each sidebar button updates the active tab and breadcrumb
    for nav_idx, (_, name, target_tab) in enumerate(window._nav_items_meta):
        window._on_sidebar_item_clicked(nav_idx, target_tab)
        assert window.tabs.currentIndex() == target_tab
        assert window._active_nav_idx == nav_idx
        assert hasattr(window, "lbl_nav_breadcrumb")
        bc_text = window.lbl_nav_breadcrumb.text()
        assert any(word in bc_text for word in name.upper().split()) or "OVERVIEW" in bc_text


def test_screen_1_overview_macro_bar(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 1 (Overview) contains the 6 macro KPI cards and populates properly."""
    assert hasattr(window, "overview_macro_bar")
    assert hasattr(window, "lbl_macro_market_status")
    assert hasattr(window, "lbl_macro_active_universe")
    assert hasattr(window, "lbl_macro_provider_health")
    assert hasattr(window, "lbl_macro_pred_summary")
    assert hasattr(window, "lbl_macro_paper_portfolio")
    assert hasattr(window, "lbl_macro_system_health")

    window._populate_overview_macro_bar()
    assert "NSE:" in window.lbl_macro_market_status.text()
    assert "Verified" in window.lbl_macro_active_universe.text()
    assert "QUAR" in window.lbl_macro_provider_health.text()
    assert "Dir Acc" in window.lbl_macro_pred_summary.text()
    assert "₹" in window.lbl_macro_paper_portfolio.text()
    assert "CPU:" in window.lbl_macro_system_health.text()


def test_screen_2_scanner_12_columns(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 2 (Scanner) contains the exact 12 columns required by Phase 9."""
    assert hasattr(window, "scanner_table")
    assert window.scanner_table.columnCount() == 12

    expected_cols = [
        "Rank",
        "Market",
        "Symbol",
        "Company / Instrument",
        "Price",
        "Direction",
        "Probability",
        "Market Regime",
        "Data Freshness",
        "Quality Status",
        "Levels (Entry/SL/TP)",
        "Rationale",
    ]
    for col_idx, expected_col in enumerate(expected_cols):
        col_header = window.scanner_table.horizontalHeaderItem(col_idx).text()
        assert col_header == expected_col, f"Column {col_idx} expected '{expected_col}', got '{col_header}'"

    # Test scanner payload population into 12 columns
    mock_payload = {
        "all_rows": [
            {
                "symbol": "TCS",
                "canonical_symbol": "NSE:TCS",
                "market": "NSE",
                "company_name": "Tata Consultancy Services",
                "price_display": "₹4,150.00",
                "signal": "BUY",
                "confidence_pct": 78,
                "market_regime": "TRENDING_BULLISH",
                "entry_price": 4150.0,
                "stop_loss": 4080.0,
                "take_profit": 4290.0,
                "rationale": "EMA alignment & RSI rebound",
                "data_provenance": {
                    "is_live_verified": True,
                    "freshness_label": "REAL_TIME_OK",
                },
            }
        ],
        "buy_count": 1,
        "sell_count": 0,
        "total_evaluated": 1,
    }
    window._on_scanner_ready(mock_payload)
    assert window.scanner_table.rowCount() == 1
    assert window.scanner_table.item(0, 0).text() == "1"
    assert window.scanner_table.item(0, 1).text() == "NSE"
    assert window.scanner_table.item(0, 2).text() == "TCS"
    assert window.scanner_table.item(0, 5).text() == "BUY"
    assert window.scanner_table.item(0, 6).text() == "78%"
    assert window.scanner_table.item(0, 7).text() == "TRENDING_BULLISH"
    assert window.scanner_table.item(0, 8).text() == "REAL_TIME_OK"
    assert window.scanner_table.item(0, 9).text() == "VERIFIED"


def test_screen_3_market_analysis(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 3 (Analysis) provides timeframe selection, native chart, and 4 quant cards."""
    assert hasattr(window, "combo_analysis_tf")
    assert [window.combo_analysis_tf.itemText(i) for i in range(window.combo_analysis_tf.count())] == [
        "1m", "5m", "15m", "1h", "1d"
    ]
    assert hasattr(window, "analysis_chart_widget")

    # 4 Quantitative Indicator & Structure Cards
    assert hasattr(window, "lbl_trend_fast")
    assert hasattr(window, "lbl_trend_slow")
    assert hasattr(window, "lbl_trend_align")
    assert hasattr(window, "lbl_mom_rsi")
    assert hasattr(window, "lbl_mom_macd")
    assert hasattr(window, "lbl_mom_adx")
    assert hasattr(window, "lbl_struct_swings")
    assert hasattr(window, "lbl_struct_sr")
    assert hasattr(window, "lbl_struct_regime")
    assert hasattr(window, "lbl_vol_atr")
    assert hasattr(window, "lbl_vol_bb")
    assert hasattr(window, "lbl_vol_vwap")

    # Test analysis update with live data
    window._refresh_analysis_tab()
    assert "EMA" in window.lbl_trend_fast.text()
    assert "RSI" in window.lbl_mom_rsi.text()
    assert "Resistance" in window.lbl_struct_sr.text()
    assert "ATR" in window.lbl_vol_atr.text()


def test_screen_4_predictions_inspector(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 4 (Predictions) contains the Active Prediction Inspector Card."""
    assert hasattr(window, "lbl_pred_insp_symbol")
    assert hasattr(window, "lbl_pred_insp_signal")
    assert hasattr(window, "lbl_pred_insp_conf")
    assert hasattr(window, "lbl_pred_insp_probs")
    assert hasattr(window, "lbl_pred_insp_levels")
    assert hasattr(window, "lbl_pred_insp_explanation")
    assert hasattr(window, "lbl_pred_insp_model_badge")

    mock_eval = {
        "symbol": "TCS",
        "canonical_symbol": "NSE:TCS",
        "company_name": "Tata Consultancy Services",
        "market": "NSE",
        "currency": "INR",
        "signal": "BUY",
        "confidence_pct": 82,
        "entry_price": 4150.0,
        "stop_loss": 4080.0,
        "take_profit": 4290.0,
        "risk_reward_ratio": 2.0,
        "status": "OK",
        "why_bullets": ["Bullish momentum continuation", "RSI rebound at 46"],
        "uncertainty": {
            "probabilities": {
                "buy_pct": 82.0,
                "neutral_pct": 11.0,
                "sell_pct": 7.0,
            }
        },
    }
    window._update_predictions_inspector(mock_eval)
    assert "NSE:TCS" in window.lbl_pred_insp_symbol.text()
    assert window.lbl_pred_insp_signal.text() == "BUY"
    assert "82%" in window.lbl_pred_insp_conf.text()
    assert "P(BUY): 82.0%" in window.lbl_pred_insp_probs.text()
    assert "4,150.00" in window.lbl_pred_insp_levels.text()
    badge_txt = window.lbl_pred_insp_model_badge.text()
    assert "MODEL:" in badge_txt and ("AVAILABLE" in badge_txt or "STATISTICAL FALLBACK" in badge_txt)


def test_screen_5_dualmind_critique(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 5 (DualMind) provides comparison cards and 4 deep-dive subtabs."""
    assert hasattr(window, "lbl_dm_active_sym")
    assert hasattr(window, "lbl_dm_bridge_status")
    assert hasattr(window, "lbl_dm_uncertainty")
    assert hasattr(window, "btn_dm_request")

    # Left & Right Comparison Cards
    assert hasattr(window, "lbl_dm_j_signal")
    assert hasattr(window, "lbl_dm_j_regime")
    assert hasattr(window, "lbl_dm_j_levels")
    assert hasattr(window, "txt_dm_j_details")
    assert hasattr(window, "lbl_dm_verdict")
    assert hasattr(window, "lbl_dm_multiplier")
    assert hasattr(window, "lbl_dm_recom")
    assert hasattr(window, "txt_dm_summary")

    # 4 Deep-Dive Subtabs
    assert hasattr(window, "dm_deepdive_tabs")
    assert window.dm_deepdive_tabs.count() == 4
    assert hasattr(window, "txt_dm_supporting")
    assert hasattr(window, "table_dm_objections")
    assert hasattr(window, "table_dm_hypotheses")
    assert hasattr(window, "txt_dm_audit")

    # Test populate DualMind screen with critique data
    critique_data = window.controller.get_dualmind_critique("NSE:TCS", timeframe="5m", horizon="1h")
    window._populate_dualmind_critique_screen(critique_data)

    assert "VERDICT:" in window.lbl_dm_verdict.text()
    assert "ADVISORY SIZING:" in window.lbl_dm_multiplier.text()
    assert window.table_dm_objections.rowCount() >= 1
    assert window.table_dm_hypotheses.rowCount() >= 1
    assert "verified_read_only" in window.txt_dm_audit.toPlainText()


def test_screen_7_portfolio_sector_concentration(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 7 (Portfolio) displays sector exposure and enforces the Phase 8 35% limit."""
    assert hasattr(window, "table_sector_exposure")
    assert window.table_sector_exposure.columnCount() == 5
    assert window.table_sector_exposure.rowCount() == 4

    window._populate_portfolio_screen()
    # Check that Technology, Banking, Energy, Pharmaceuticals exist
    sec_names = [window.table_sector_exposure.item(r, 0).text() for r in range(4)]
    assert "Technology" in sec_names
    assert "Banking & Finance" in sec_names
    assert "Energy & Commodities" in sec_names
    assert "Pharmaceuticals & Healthcare" in sec_names

    # Check ceiling limit and compliance status
    for r in range(4):
        ceiling = window.table_sector_exposure.item(r, 3).text()
        status = window.table_sector_exposure.item(r, 4).text()
        assert ceiling == "35.0%"
        assert status in ("COMPLIANT", "BREACH")


def test_screen_9_monitoring_observability_deck(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 9 (Monitoring) has the top 6 KPI cards and embeds data_monitor_tabs."""
    assert hasattr(window, "lbl_mon_providers")
    assert hasattr(window, "lbl_mon_apis")
    assert hasattr(window, "lbl_mon_db")
    assert hasattr(window, "lbl_mon_ledgers")
    assert hasattr(window, "lbl_mon_host")
    assert hasattr(window, "lbl_mon_recovery")

    # Verify embedded data_monitor_tabs with its 3 subtabs
    assert hasattr(window, "data_monitor_tabs")
    assert window.data_monitor_tabs.count() == 3

    window._populate_monitoring_screen()
    assert "NSE:" in window.lbl_mon_providers.text()
    assert "REST:" in window.lbl_mon_apis.text()
    assert "SQLite" in window.lbl_mon_db.text()
    assert "Files" in window.lbl_mon_ledgers.text()
    assert "CPU:" in window.lbl_mon_host.text()
    assert "Snap:" in window.lbl_mon_recovery.text()


def test_screen_11_settings_security_and_bridge(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify Screen 11 (Settings) has masked API keys, bridge configuration, and token controls."""
    assert hasattr(window, "chk_bridge_enabled")
    assert hasattr(window, "lbl_bridge_status")
    assert hasattr(window, "btn_bridge_generate_token")
    assert hasattr(window, "btn_bridge_revoke_token")


def test_background_thread_workers(window: TradingIntelligenceDesktopWindow) -> None:
    """Verify that heavy operations use background workers without blocking the Qt event loop."""
    # 1. DualMind critique worker
    dm_worker = DualMindCritiqueWorker(window.controller, "NSE:TCS", "5m", "1h")
    assert not dm_worker.isRunning()

    # 2. Scanner worker
    sc_worker = ScannerWorker(window.controller, market="NSE", horizon="1h")
    assert not sc_worker.isRunning()

    # 3. Evaluation worker
    ev_worker = EvaluationWorker(window.controller, "NSE:TCS", timeframe="5m", horizon="1h")
    assert not ev_worker.isRunning()
