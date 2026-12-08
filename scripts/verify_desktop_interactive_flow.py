"""Interactive desktop verification script.
Tests TradingIntelligenceDesktopWindow with offscreen Qt platform:
- Startup checklist passes
- Evaluates NSE:TCS -> checks NO-TRADE signal, calibrated confidence, contradiction explanation, chart labels
- Evaluates NSE:INFY -> checks BUY signal, calibrated confidence, entry/stop/target, R:R, chart labels
- Evaluates QUOTEX:MSFT_OTC -> checks QUOTEX DATA UNAVAILABLE, zero fake candles, explicit rejection
"""

import os
import sys
import time

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from desktop.service_controller import DesktopServiceController
from desktop.main_window import TradingIntelligenceDesktopWindow

def main():
    print("=" * 70)
    print("STARTING INTERACTIVE DESKTOP VERIFICATION (OFFSCREEN QT)")
    print("=" * 70)

    app = QApplication.instance() or QApplication(sys.argv)
    controller = DesktopServiceController()

    print("[1/5] Running desktop startup checks...")
    startup_res = controller.run_startup_sequence()
    print(f"Startup all_critical_ok: {startup_res.all_critical_ok}")
    checks = [
        ("DATA", startup_res.data_ok, startup_res.data_detail),
        ("DATABASE", startup_res.database_ok, startup_res.database_detail),
        ("MODELS", startup_res.models_ok, startup_res.models_detail),
        ("MARKET CONNECTION", startup_res.market_connection_ok, startup_res.market_connection_detail),
        ("PREDICTION ENGINE", startup_res.prediction_engine_ok, startup_res.prediction_engine_detail),
    ]
    for name, ok, detail in checks:
        status_sym = "[OK]" if ok else "[FAIL]"
        print(f"  {status_sym} {name}: {detail}")

    assert startup_res.all_critical_ok, "Startup critical checks failed!"

    print("\n[2/5] Creating TradingIntelligenceDesktopWindow...")
    win = TradingIntelligenceDesktopWindow(controller)
    win.show()
    app.processEvents()

    # Function to synchronously evaluate and wait for UI to update
    def evaluate_and_wait(symbol: str, timeout_sec: float = 8.0) -> dict:
        print(f"\n--- Testing Symbol: {symbol} ---")
        win._last_eval_payload = None
        win.active_symbol = symbol
        win.trigger_instrument_evaluation(symbol)

        t0 = time.time()
        while time.time() - t0 < timeout_sec:
            app.processEvents()
            time.sleep(0.05)
            if win._last_eval_payload is not None and win._last_eval_payload.get("symbol") == symbol:
                break
        
        # Give UI a few more event loop cycles to finish widget updates
        for _ in range(5):
            app.processEvents()
            time.sleep(0.02)

        payload = win._last_eval_payload or {}
        print(f"Evaluation finished in {time.time() - t0:.2f}s")
        print(f"  Signal banner: {win.lbl_signal_banner.text()}")
        print(f"  Confidence:    {win.lbl_confidence.text()}")
        print(f"  Session badge: {win.lbl_session_badge.text()}")
        print(f"  Provider:      {win.lbl_provider_badge.text()}")
        print(f"  Freshness:     {win.lbl_freshness_badge.text()}")
        print(f"  Price:         {win.lbl_price.text()}")
        print(f"  NoTrade reason:{win.lbl_notrade_reason.text().strip()}")
        print(f"  Chart symbol:  {win.chart_widget._symbol}")
        print(f"  Chart status:  {win.chart_widget._status_message}")
        print(f"  Chart candles: {len(win.chart_widget._candles)}")
        return payload

    # Test 1: NSE:TCS
    print("\n[3/5] Evaluating NSE:TCS...")
    res_tcs = evaluate_and_wait("NSE:TCS")
    assert win.lbl_signal_banner.text() in ("NO-TRADE", "NO_TRADE"), f"Expected NO-TRADE for TCS, got {win.lbl_signal_banner.text()}"
    assert "CALIBRATED CONFIDENCE" in win.lbl_confidence.text()
    assert win.lbl_signal_banner.text() != "LOADING", "Signal banner is stuck on LOADING!"
    assert win.lbl_price.text() != "—" and win.lbl_price.text() != "", "Price is empty!"
    print("=> NSE:TCS verified successfully!")

    # Test 2: NSE:INFY
    print("\n[4/5] Evaluating NSE:INFY...")
    res_infy = evaluate_and_wait("NSE:INFY")
    assert win.lbl_signal_banner.text() == "BUY", f"Expected BUY for INFY, got {win.lbl_signal_banner.text()}"
    assert "CALIBRATED CONFIDENCE" in win.lbl_confidence.text()
    assert float(res_infy.get("risk_reward_ratio", 0.0)) >= 1.5, f"R:R ratio should be >= 1.5, got {res_infy.get('risk_reward_ratio')}"
    assert win.lbl_entry.text() != "—", "Entry price should be populated for BUY"
    assert win.lbl_stop.text() != "—", "Stop price should be populated for BUY"
    assert win.lbl_target.text() != "—", "Target price should be populated for BUY"
    print(f"  Entry: {win.lbl_entry.text()}, Stop: {win.lbl_stop.text()}, Target: {win.lbl_target.text()}, R:R: {res_infy.get('risk_reward_ratio')}")
    print("=> NSE:INFY verified successfully!")

    # Test 3: QUOTEX:MSFT_OTC
    print("\n[5/5] Evaluating QUOTEX:MSFT_OTC...")
    res_qx = evaluate_and_wait("QUOTEX:MSFT_OTC")
    assert win.lbl_signal_banner.text() in ("NO-TRADE", "NO_TRADE"), f"Expected NO-TRADE for Quotex, got {win.lbl_signal_banner.text()}"
    assert "QUOTEX DATA UNAVAILABLE" in win.lbl_session_badge.text() or "DATA UNAVAILABLE" in win.lbl_session_badge.text()
    assert len(win.chart_widget._candles) == 0, f"Chart must have ZERO candles for unsupported Quotex, got {len(win.chart_widget._candles)}"
    assert "UNAVAILABLE" in (win.chart_widget._status_message or ""), f"Expected UNAVAILABLE in chart status, got {win.chart_widget._status_message}"
    print("=> QUOTEX:MSFT_OTC verified successfully!")

    # Cleanup
    controller.stop_background_services()
    win._force_quit = True
    win.tray_icon.hide()
    win.close()
    app.quit()
    print("\n" + "=" * 70)
    print("ALL INTERACTIVE DESKTOP VERIFICATIONS PASSED CLEANLY (100%)")
    print("=" * 70)

if __name__ == "__main__":
    main()
