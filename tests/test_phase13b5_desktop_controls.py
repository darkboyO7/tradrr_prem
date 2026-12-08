"""Phase 13B.5 Desktop Controls and Real-Time Governance Monitoring Test Suite.

Verifies:
1. DesktopServiceController autonomous FSM integration and telemetry APIs.
2. Operator authorization toggle (Enable/Disable).
3. Emergency Kill Switch integration (transition to EMERGENCY_STOP, cancel orders, flatten positions).
4. Operator emergency reset back to STOPPED.
5. Real-time risk metric telemetry (Daily Loss %, Peak DD %, Consecutive Losses).
6. Headless PySide6 GUI control verification (badges, buttons, telemetry labels).
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController
from paper_trading.engine import PaperTradingEngine
from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
from paper_trading.models import PaperOrder, PaperPosition
from risk.engine import RiskEngine


@pytest.fixture(scope="module")
def qapp():
    """Ensure QApplication instance in headless/offscreen mode."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture(autouse=True)
def reset_singletons(isolate_test_environment):
    """Reset singletons before and after each test inside isolated sandbox."""
    fsm_path = Path(isolate_test_environment["paper_dir"]) / "fsm_state.json"
    if fsm_path.exists():
        fsm_path.unlink()
    AutonomousTradingFSM.reset_instance()
    RiskEngine._instance = None
    PaperTradingEngine._instance = None
    yield
    if fsm_path.exists():
        fsm_path.unlink()
    AutonomousTradingFSM.reset_instance()
    RiskEngine._instance = None
    PaperTradingEngine._instance = None


def test_service_controller_fsm_access():
    """Verify DesktopServiceController provides access to the AutonomousTradingFSM singleton."""
    ctrl = DesktopServiceController()
    fsm = ctrl.get_autonomous_fsm()
    assert isinstance(fsm, AutonomousTradingFSM)
    assert fsm.state == AutonomousState.STOPPED
    assert not fsm.operator_authorized


def test_service_controller_telemetry():
    """Verify get_autonomous_state_telemetry provides complete risk & FSM metrics."""
    ctrl = DesktopServiceController()
    telemetry = ctrl.get_autonomous_state_telemetry()

    assert "fsm_state" in telemetry
    assert telemetry["fsm_state"] == "STOPPED"
    assert telemetry["operator_authorized"] is False
    assert telemetry["is_trading_allowed"] is False
    assert telemetry["is_autonomous_active"] is False

    risk = telemetry["risk"]
    assert "daily_loss_pct" in risk
    assert "peak_drawdown_pct" in risk
    assert "consecutive_losses" in risk
    assert "max_consecutive_losses_cooldown" in risk
    assert "max_consecutive_losses_lockout" in risk
    assert risk["consecutive_losses"] == 0
    assert risk["max_consecutive_losses_cooldown"] == 3
    assert risk["max_consecutive_losses_lockout"] == 5


def test_service_controller_autonomous_toggle():
    """Verify operator toggle enables and disables autonomous trading."""
    ctrl = DesktopServiceController()
    fsm = ctrl.get_autonomous_fsm()

    # Enable
    success, msg = ctrl.set_autonomous_trading_enabled(True)
    assert success is True
    assert fsm.operator_authorized is True

    # Disable
    success, msg = ctrl.set_autonomous_trading_enabled(False)
    assert success is True
    assert fsm.operator_authorized is False


def test_service_controller_emergency_kill_switch_flattens_positions():
    """Verify Emergency Kill Switch transitions FSM to EMERGENCY_STOP and flattens positions."""
    ctrl = DesktopServiceController()
    engine = ctrl.get_paper_engine()
    fsm = ctrl.get_autonomous_fsm()

    # Create dummy position and order
    pos = PaperPosition(
        position_id="POS-TEST-1",
        symbol="NSE:TCS",
        canonical_symbol="NSE:TCS",
        side="BUY",
        quantity=10,
        entry_price=3500.0,
        current_price=3500.0,
        stop_loss=3400.0,
        take_profit=3600.0,
        entry_time="2026-11-20T10:00:00Z",
    )
    engine.positions["NSE:TCS"] = pos

    order = PaperOrder(
        order_id="ORD-TEST-1",
        symbol="NSE:INFY",
        canonical_symbol="NSE:INFY",
        side="BUY",
        order_type="LIMIT",
        quantity=5,
        price=1500.0,
    )
    engine.pending_orders["ORD-TEST-1"] = order

    assert len(engine.positions) == 1
    assert len(engine.pending_orders) == 1

    # Trigger emergency kill switch
    success, msg = ctrl.trigger_emergency_kill_switch("Test panic button")
    assert success is True
    assert "EMERGENCY KILL SWITCH ACTIVATED" in msg

    # Verify FSM state
    assert fsm.state == AutonomousState.EMERGENCY_STOP
    assert not fsm.operator_authorized
    assert not fsm.is_trading_allowed()

    # Verify positions flattened and pending orders canceled
    assert len(engine.pending_orders) == 0
    assert len(engine.positions) == 0


def test_service_controller_emergency_reset():
    """Verify operator can reset from EMERGENCY_STOP to STOPPED."""
    ctrl = DesktopServiceController()
    fsm = ctrl.get_autonomous_fsm()

    ctrl.trigger_emergency_kill_switch("Simulated emergency")
    assert fsm.state == AutonomousState.EMERGENCY_STOP

    success, msg = ctrl.reset_emergency_stop()
    assert success is True
    assert fsm.state == AutonomousState.STOPPED


def test_desktop_ui_controls_initialization(qapp):
    """Verify UI elements exist, initialize with correct text and styling."""
    ctrl = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(ctrl, auto_start_workers=False)

    try:
        # Check UI widgets exist
        assert hasattr(win, "lbl_fsm_badge")
        assert hasattr(win, "btn_autonomous_toggle")
        assert hasattr(win, "btn_emergency_kill")
        assert hasattr(win, "lbl_paper_peak_dd")
        assert hasattr(win, "lbl_paper_consec_losses")

        # Verify initial display values
        assert "STOPPED" in win.lbl_fsm_badge.text()
        assert win.btn_autonomous_toggle.text() == "Enable Autonomous Trading"
        assert "EMERGENCY KILL SWITCH" in win.btn_emergency_kill.text()
    finally:
        win.close()


def test_desktop_ui_toggle_and_kill_flow(qapp):
    """Verify UI interactions update FSM and UI badges."""
    ctrl = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(ctrl, auto_start_workers=False)

    try:
        fsm = ctrl.get_autonomous_fsm()

        # Mock user confirming QMessageBox for enable
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            win._on_toggle_autonomous_trading()

        assert fsm.operator_authorized is True
        assert win.btn_autonomous_toggle.text() == "Disable Autonomous Trading"

        # Mock user confirming Emergency Kill Switch QMessageBox
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
             patch.object(QMessageBox, "information"):
            win._on_emergency_kill_switch_clicked()

        assert fsm.state == AutonomousState.EMERGENCY_STOP
        assert "EMERGENCY_STOP" in win.lbl_fsm_badge.text()
    finally:
        win.close()
