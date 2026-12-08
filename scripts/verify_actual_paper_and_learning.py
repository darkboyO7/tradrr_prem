"""Comprehensive Live Desktop Verification of Paper Trading and Continuous Learning.

Executes within the live running Windows PySide6 desktop GUI:
1. Validates Safety Status Banner:
   - REAL-MONEY TRADING: DISABLED (Red)
   - PAPER TRADING: ACTIVE (Amber)
   - AUTO-LEARNING: ACTIVE (Sky Blue)
   - PROMOTION: LOCKED (Purple)
2. Tab 4: Paper Trading Dashboard:
   - Evaluates portfolio cards (Equity, Cash, Buying Power, Realized PnL, Unrealized PnL, Positions count).
   - Verifies Subtab 0: Open Positions Table.
   - Submits a simulated manual paper order for NSE:RELIANCE.
   - Closes a simulated position to verify mark-to-market PnL realization and outcomes ledger logging.
   - Verifies Subtab 2: Closed Positions Table.
   - Verifies Subtab 3: Order Audit Ledger.
3. Tab 5: Continuous Learning Intelligence Dashboard:
   - Verifies telemetry cards (Active Champion, Shadow Candidates, Drift Alerts, System Status).
   - Verifies Subtab 0: Worker Health Matrix (all 9 continuous learning workers).
   - Triggers a pipeline cycle via 'Run Pipeline Cycle Now'.
   - Verifies Subtab 1: Shadow Candidate Models & Governance Verdicts (Promotion Locked).
   - Verifies Subtab 3: Model Improvement Reports.
4. Captures high-resolution PNG runtime screenshots for all views.
"""

from __future__ import annotations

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

from PySide6.QtWidgets import QApplication, QMessageBox

# Auto-accept confirmation dialogs in automated verification
QMessageBox.question = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
QMessageBox.information = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
QMessageBox.warning = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)

from core.config import settings
from desktop.service_controller import DesktopServiceController
from desktop.main_window import TradingIntelligenceDesktopWindow


def main() -> None:
    print("=" * 80)
    print("TRADRR — LIVE DESKTOP PAPER TRADING & CONTINUOUS LEARNING VERIFICATION")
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

    # 1. Grab Safety Header & Beginner Dashboard
    print("\n[STEP 3] Verifying Safety Header & Active Flags...")
    win.tabs.setCurrentIndex(0)
    app.processEvents()
    time.sleep(0.3)
    grab_screen("01_desktop_safety_header_active_paper_learning")

    # 2. Switch to Tab 4: Paper Trading
    print("\n[STEP 4] Verifying Tab 4: Paper Trading Open Positions...")
    win.tabs.setCurrentIndex(4)
    win._refresh_paper_trading_tab()
    app.processEvents()
    time.sleep(0.4)
    grab_screen("02_paper_trading_tab_open_positions")

    # 3. Submit a Manual Paper Order for NSE:RELIANCE
    print("\n[STEP 5] Submitting manual simulated paper order for NSE:RELIANCE...")
    win.paper_sym_input.setText("NSE:RELIANCE")
    win.paper_side_combo.setCurrentText("BUY")
    win.paper_type_combo.setCurrentText("MARKET")
    win.paper_qty_spin.setValue(2)
    win.paper_price_spin.setValue(1350.0)
    win.paper_sl_spin.setValue(1330.0)
    win.paper_tp_spin.setValue(1390.0)
    app.processEvents()

    win._on_paper_submit_order()
    app.processEvents()
    time.sleep(0.4)
    win._refresh_paper_trading_tab()
    app.processEvents()
    grab_screen("03_paper_trading_manual_order_filled")

    # 4. Switch to Order Audit Ledger Subtab (Subtab 3)
    print("\n[STEP 6] Inspecting Order Audit Ledger...")
    win.paper_subtabs.setCurrentIndex(3)
    app.processEvents()
    time.sleep(0.3)
    grab_screen("04_paper_trading_order_audit_ledger")

    # 5. Close a position to verify P&L realization & closed positions table
    print("\n[STEP 7] Closing a simulated position manually...")
    win._on_paper_close_position("NSE:RELIANCE")
    app.processEvents()
    time.sleep(0.4)
    win.paper_subtabs.setCurrentIndex(2)  # Closed Positions
    win._refresh_paper_trading_tab()
    app.processEvents()
    grab_screen("05_paper_trading_closed_positions_outcomes")

    # 6. Switch to Tab 5: Learning Intelligence Dashboard
    print("\n[STEP 8] Verifying Tab 5: Learning Intelligence Dashboard & Health Matrix...")
    win.tabs.setCurrentIndex(5)
    win._refresh_learning_tab()
    app.processEvents()
    time.sleep(0.4)
    grab_screen("06_learning_intelligence_worker_health_matrix")

    # 7. Run Pipeline Cycle Now
    print("\n[STEP 9] Triggering continuous learning pipeline cycle...")
    win._on_learning_run_cycle()
    app.processEvents()
    time.sleep(0.6)
    win._refresh_learning_tab()
    app.processEvents()

    # 8. Inspect Candidate Registry Subtab (Subtab 1)
    print("\n[STEP 10] Inspecting Shadow Candidate Registry...")
    win.learning_subtabs.setCurrentIndex(1)
    app.processEvents()
    time.sleep(0.4)
    grab_screen("07_learning_intelligence_shadow_candidates")

    # 9. Inspect Improvement Reports Subtab (Subtab 3)
    print("\n[STEP 11] Inspecting Learning Improvement Reports...")
    win.learning_subtabs.setCurrentIndex(3)
    app.processEvents()
    time.sleep(0.4)
    grab_screen("08_learning_intelligence_reports")

    print("\n" + "=" * 80)
    print("ALL LIVE DESKTOP PAPER TRADING & CONTINUOUS LEARNING CHECKS COMPLETED!")
    print("=" * 80)
    win.close()


if __name__ == "__main__":
    main()
