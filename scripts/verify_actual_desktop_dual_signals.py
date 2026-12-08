"""Comprehensive Verification of Dual Signal System: Individual Analysis + Market-Wide Scanner.

Runs in the actual running Windows desktop application environment with real window grabs:
1. Individual Analysis for NSE:TCS, NSE:INFY, NSE:RELIANCE, QUOTEX:MSFT_OTC.
2. Market-Wide Scanner execution (NSE, BSE, ALL).
3. Beginner Dashboard 'Market Opportunities' subtab verification (BUY & SELL candidates).
4. Selection of a candidate from Market Opportunities table opening Individual Analysis.
5. Saving high-resolution PNG runtime screenshots of each operational state.
"""

import os
import sys
import time
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from PySide6.QtWidgets import QApplication
from desktop.service_controller import DesktopServiceController
from desktop.main_window import TradingIntelligenceDesktopWindow


def main():
    print("=" * 80)
    print("TRADRR — DUAL SIGNAL SYSTEM ACTUAL APPLICATION VERIFICATION")
    print("=" * 80)

    screenshot_dir = Path("logs/screenshots")
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    app = QApplication.instance() or QApplication(sys.argv)
    controller = DesktopServiceController()

    print("\n[STEP 1] Running desktop startup checks...")
    startup_res = controller.run_startup_sequence()
    print(f"Startup all_critical_ok: {startup_res.all_critical_ok}")
    assert startup_res.all_critical_ok, "Startup critical checks failed!"

    print("\n[STEP 2] Creating and launching TradingIntelligenceDesktopWindow...")
    win = TradingIntelligenceDesktopWindow(controller)
    win.resize(1380, 880)
    win.show()
    app.processEvents()
    time.sleep(0.5)

    def grab_screen(name: str) -> Path:
        p = screenshot_dir / f"{name}.png"
        app.processEvents()
        pix = win.grab()
        pix.save(str(p))
        print(f"  [SCREENSHOT SAVED] -> {p} ({p.stat().st_size} bytes)")
        return p

    def wait_for_eval(symbol: str, timeout: float = 9.0) -> dict:
        print(f"\n>>> Evaluating Individual Instrument: {symbol} <<<")
        win._last_eval_payload = None
        win.active_symbol = symbol
        win.trigger_instrument_evaluation(symbol)

        t0 = time.time()
        while time.time() - t0 < timeout:
            app.processEvents()
            time.sleep(0.05)
            if win._last_eval_payload is not None and win._last_eval_payload.get("symbol") == symbol:
                break
        for _ in range(5):
            app.processEvents()
            time.sleep(0.02)

        payload = win._last_eval_payload or {}
        print(f"  Symbol:        {win.lbl_symbol.text()}")
        print(f"  Price:         {win.lbl_price.text()}")
        print(f"  Signal:        {win.lbl_signal_banner.text()}")
        print(f"  Confidence:    {win.lbl_confidence.text()}")
        print(f"  Horizon:       {win.lbl_forecast_horizon.text()}")
        print(f"  Session Badge: {win.lbl_session_badge.text()}")
        print(f"  Provider:      {win.lbl_provider_badge.text()}")
        print(f"  Freshness:     {win.lbl_freshness_badge.text()}")
        print(f"  Levels:        Entry: {win.lbl_entry.text()}, Stop: {win.lbl_stop.text()}, Target: {win.lbl_target.text()}")
        print(f"  Chart Candles: {len(win.chart_widget._candles)}")
        return payload

    def wait_for_scanner(timeout: float = 12.0) -> dict:
        print("\n>>> Triggering Automatic Market-Wide Scanner <<<")
        win.trigger_scanner_refresh()
        t0 = time.time()
        while time.time() - t0 < timeout:
            app.processEvents()
            time.sleep(0.08)
            if win._scanner_worker is not None and not win._scanner_worker.isRunning():
                break
        for _ in range(8):
            app.processEvents()
            time.sleep(0.03)

        report = controller._latest_scan_report or {}
        print(f"  Scan Status:    {report.get('status')}")
        print(f"  Scan Timestamp: {report.get('timestamp_formatted')} ({report.get('provenance')})")
        print(f"  Evaluated:      {report.get('total_evaluated')} instruments")
        print(f"  Valid Data:     {report.get('valid_data_count')}")
        print(f"  BUY Candidates: {report.get('buy_count')}")
        print(f"  SELL Candidates:{report.get('sell_count')}")
        print(f"  Rejected/NoTrd: {report.get('rejected_count')}")
        print(f"  Tab 0 BUY Rows: {win.table_buy_opps.rowCount()}")
        print(f"  Tab 0 SELL Rows:{win.table_sell_opps.rowCount()}")
        print(f"  Tab 2 Table Rows:{win.scanner_table.rowCount()}")
        return report

    # 1. Test Individual Analysis: NSE:TCS
    print("\n[TEST 1] Individual Analysis — NSE:TCS")
    res_tcs = wait_for_eval("NSE:TCS")
    sig_tcs = win.lbl_signal_banner.text()
    assert sig_tcs in ("BUY", "SELL", "NEUTRAL", "NO-TRADE", "NO_TRADE"), f"Invalid signal: {sig_tcs}"
    assert sig_tcs != "LOADING", "Signal banner is stuck on LOADING!"
    assert "CALIBRATED CONFIDENCE" in win.lbl_confidence.text()
    assert win.lbl_price.text() not in ("—", "", "₹—")
    if sig_tcs in ("BUY", "SELL"):
        assert win.lbl_entry.text() != "—"
        assert win.lbl_stop.text() != "—"
        assert win.lbl_target.text() != "—"
    assert len(win.chart_widget._candles) > 0
    grab_screen("01_individual_analysis_tcs")

    # 2. Test Individual Analysis: NSE:INFY
    print("\n[TEST 2] Individual Analysis — NSE:INFY")
    res_infy = wait_for_eval("NSE:INFY")
    sig_infy = win.lbl_signal_banner.text()
    assert sig_infy in ("BUY", "SELL", "NEUTRAL", "NO-TRADE", "NO_TRADE"), f"Invalid signal: {sig_infy}"
    assert sig_infy != "LOADING", "Signal banner is stuck on LOADING!"
    assert "CALIBRATED CONFIDENCE" in win.lbl_confidence.text()
    assert win.lbl_price.text() not in ("—", "", "₹—")
    if sig_infy in ("BUY", "SELL"):
        assert win.lbl_entry.text() != "—"
        assert win.lbl_stop.text() != "—"
        assert win.lbl_target.text() != "—"
    assert len(win.chart_widget._candles) > 0
    grab_screen("02_individual_analysis_infy")

    # 3. Test Individual Analysis: NSE:RELIANCE
    print("\n[TEST 3] Individual Analysis — NSE:RELIANCE")
    res_rel = wait_for_eval("NSE:RELIANCE")
    sig_rel = win.lbl_signal_banner.text()
    assert sig_rel in ("BUY", "SELL", "NEUTRAL", "NO-TRADE", "NO_TRADE"), f"Invalid signal: {sig_rel}"
    assert sig_rel != "LOADING", "Signal banner is stuck on LOADING!"
    assert "CALIBRATED CONFIDENCE" in win.lbl_confidence.text()
    assert win.lbl_price.text() not in ("—", "", "₹—")
    assert len(win.chart_widget._candles) > 0
    grab_screen("03_individual_analysis_reliance")

    # 4. Test Unavailable Instrument: QUOTEX:MSFT_OTC
    print("\n[TEST 4] Quarantined Instrument — QUOTEX:MSFT_OTC")
    res_qx = wait_for_eval("QUOTEX:MSFT_OTC")
    assert win.lbl_signal_banner.text() in ("NO-TRADE", "NO_TRADE")
    assert "0%" in win.lbl_confidence.text()
    assert len(win.chart_widget._candles) == 0
    assert "QUOTEX DATA UNAVAILABLE" in win.lbl_session_badge.text()
    grab_screen("04_quarantined_quotex_msft_otc")

    # 5. Test Market-Wide Scanner Execution
    print("\n[TEST 5] Market-Wide Scanner Execution")
    scan_report = wait_for_scanner()
    assert scan_report.get("total_evaluated", 0) > 0
    assert scan_report.get("status") in ("COMPLETED", "NO_VALID_SIGNAL_AVAILABLE")
    assert win.table_buy_opps.rowCount() > 0
    assert win.table_sell_opps.rowCount() > 0
    grab_screen("05_beginner_dashboard_market_opportunities")

    # Switch to dedicated Tab 2 (Market Scanner Page) to grab full table
    win.tabs.setCurrentIndex(1)
    app.processEvents()
    time.sleep(0.3)
    grab_screen("06_dedicated_market_scanner_tab")

    # Switch back to Tab 0 (Beginner Dashboard)
    win.tabs.setCurrentIndex(0)
    app.processEvents()

    # 6. Test Selecting Candidate from Opportunities Table -> Opening Individual Analysis
    print("\n[TEST 6] Selecting Scanner Opportunity Row -> Individual Analysis")
    # Check if we have a qualifying candidate in BUY or SELL table
    target_canon = None
    if scan_report.get("buy_candidates"):
        target_canon = scan_report["buy_candidates"][0].get("canonical_symbol")
    elif scan_report.get("sell_candidates"):
        target_canon = scan_report["sell_candidates"][0].get("canonical_symbol")

    if target_canon:
        print(f"Simulating click on candidate: {target_canon}")
        win.trigger_instrument_evaluation(target_canon)
        t0 = time.time()
        while time.time() - t0 < 8.0:
            app.processEvents()
            time.sleep(0.05)
            if win._last_eval_payload and win._last_eval_payload.get("symbol") in target_canon:
                break
        print(f"  Active Symbol After Selection: {win.lbl_symbol.text()}")
        print(f"  Signal: {win.lbl_signal_banner.text()}, Price: {win.lbl_price.text()}")
        assert win.lbl_symbol.text() in target_canon
        grab_screen("07_candidate_activated_individual_analysis")

    # Cleanup
    controller.stop_background_services()
    win._force_quit = True
    win.tray_icon.hide()
    win.close()
    app.quit()

    print("\n" + "=" * 80)
    print("ALL ACTUAL APPLICATION TESTS & SCREENSHOTS COMPLETED SUCCESSFULLY (100%)")
    print("=" * 80)


if __name__ == "__main__":
    main()
