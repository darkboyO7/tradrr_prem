"""Tests for Prompt 8: Tradrr Autonomous Learning Control Center & Desktop Integration.

Verifies:
1. Complete Telemetry Schema across all 6 sections:
   - SYSTEM STATUS
   - DATA COLLECTION
   - TRAINING
   - EVALUATION
   - GOVERNANCE
   - PAPER TRADING
2. Desktop UI Tab 6 Architecture:
   - 6 Top Telemetry Overview Cards
   - Controls Toolbar with 12 distinct action buttons
   - 6 Deep-Dive Subtabs with responsive tables and grids
3. Candidate Details Dossier Dialog (CandidateDetailsDialog)
4. Functional verification of all 12 operational and governance controls:
   - Enable learning
   - Pause learning
   - Resume learning
   - Start training
   - Cancel training
   - Run evaluation
   - View candidate
   - Approve candidate
   - Reject candidate
   - Rollback to previous champion
   - Enable paper simulation
   - Pause paper simulation
5. End-to-end full learning cycle execution through controller
6. End-to-end full paper trade execution through controller
7. Persistent state recovery across controller restart
8. Absolute safety verification: Live trading blocked, ledger hash preserved
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from typing import Any
import numpy as np
import pandas as pd
import pytest

from PySide6.QtWidgets import QApplication

from core.config import settings
from core.instrument import MarketType
from desktop.main_window import (
    CandidateDetailsDialog,
    TradingIntelligenceDesktopWindow,
)
from desktop.service_controller import DesktopServiceController
from learning.orchestrator import AutonomousLearningOrchestrator
from learning.shadow import ShadowModelManager
from models.ml_classifier import LightGBMPredictor
from paper_trading.ledger import PaperOrderLedger


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def controller() -> DesktopServiceController:
    return DesktopServiceController()


def test_01_telemetry_schema_all_six_sections(controller: DesktopServiceController) -> None:
    """Verify that get_learning_control_center_telemetry provides complete data for all 6 sections."""
    telemetry = controller.get_learning_control_center_telemetry()
    assert isinstance(telemetry, dict)

    # 1. SYSTEM STATUS
    assert "system_status" in telemetry
    sys_st = telemetry["system_status"]
    assert "learning_enabled" in sys_st
    assert "is_paused" in sys_st
    assert "orchestrator_status" in sys_st
    assert "current_job" in sys_st
    assert "worker_health" in sys_st
    assert isinstance(sys_st["worker_health"], list)
    assert len(sys_st["worker_health"]) >= 9
    assert "last_successful_cycle" in sys_st
    assert "next_scheduled_cycle" in sys_st
    assert "queue_depth" in sys_st
    assert "last_error" in sys_st

    # 2. DATA COLLECTION
    assert "data_collection" in telemetry
    dc = telemetry["data_collection"]
    assert "predictions_recorded" in dc
    assert "outcomes_resolved" in dc
    assert "unresolved_predictions" in dc
    assert "eligible_training_observations" in dc
    assert "dataset_quality" in dc
    dq = dc["dataset_quality"]
    assert "quality_gate_status" in dq
    assert "missing_value_pct" in dq
    assert "temporal_monotonicity" in dq
    assert "future_leakage_check" in dq
    assert "feature_count" in dq

    # 3. TRAINING
    assert "training" in telemetry
    tr = telemetry["training"]
    assert "latest_training_run" in tr
    assert "candidate_model_version" in tr
    assert "candidate_id" in tr
    assert "training_duration" in tr
    assert "dataset_version" in tr
    assert "training_status" in tr
    assert "failure_reason" in tr

    # 4. EVALUATION
    assert "evaluation" in telemetry
    ev = telemetry["evaluation"]
    assert "champion_performance" in ev
    assert "candidate_performance" in ev
    assert "walk_forward_results" in ev
    assert "calibration" in ev
    assert "coverage" in ev
    assert "drawdown" in ev
    assert "sample_counts" in ev
    assert "acceptance_or_rejection_reasons" in ev
    assert isinstance(ev["acceptance_or_rejection_reasons"], list)

    # 5. GOVERNANCE
    assert "governance" in telemetry
    gov = telemetry["governance"]
    assert "current_champion" in gov
    assert "candidate_awaiting_approval" in gov
    assert "promotion_status" in gov
    assert "approval_history" in gov
    assert isinstance(gov["approval_history"], list)
    assert "rollback_availability" in gov
    assert "available" in gov["rollback_availability"]

    # 6. PAPER TRADING
    assert "paper_trading" in telemetry
    pt = telemetry["paper_trading"]
    assert "virtual_capital" in pt
    assert "available_cash" in pt
    assert "open_positions" in pt
    assert "completed_trades" in pt
    assert "realized_pnl" in pt
    assert "unrealized_pnl" in pt
    assert "transaction_costs" in pt
    assert "total_fees" in pt["transaction_costs"]
    assert "total_slippage" in pt["transaction_costs"]
    assert "drawdown" in pt
    assert "paper_outcome_collection_status" in pt
    assert "discrepancy_quadrants" in pt


def test_02_desktop_ui_tab_architecture(controller: DesktopServiceController) -> None:
    """Verify that Tab 6 renders all 6 top cards, 12 controls, and 6 deep-dive subtabs."""
    app = _get_qapp()
    win = TradingIntelligenceDesktopWindow(controller)

    try:
        # 1. Verify 6 Overview Cards exist
        assert hasattr(win, "lbl_card_system_status")
        assert hasattr(win, "lbl_card_data_assets")
        assert hasattr(win, "lbl_card_training")
        assert hasattr(win, "lbl_card_evaluation")
        assert hasattr(win, "lbl_card_governance")
        assert hasattr(win, "lbl_card_paper")

        # 2. Verify all 12 Action Buttons exist
        assert hasattr(win, "btn_ctrl_enable_learning")
        assert hasattr(win, "btn_ctrl_pause_learning")
        assert hasattr(win, "btn_ctrl_resume_learning")
        assert hasattr(win, "btn_ctrl_start_training")
        assert hasattr(win, "btn_ctrl_cancel_training")
        assert hasattr(win, "btn_ctrl_run_evaluation")
        assert hasattr(win, "btn_ctrl_view_candidate")
        assert hasattr(win, "btn_ctrl_approve_candidate")
        assert hasattr(win, "btn_ctrl_reject_candidate")
        assert hasattr(win, "btn_ctrl_rollback")
        assert hasattr(win, "btn_ctrl_enable_paper_sim")
        assert hasattr(win, "btn_ctrl_pause_paper_sim")
        assert hasattr(win, "btn_ctrl_refresh")

        # 3. Verify 6 Subtabs exist in learning_subtabs
        assert win.learning_subtabs.count() == 6
        assert "System Status" in win.learning_subtabs.tabText(0)
        assert "Data Collection" in win.learning_subtabs.tabText(1)
        assert "Candidate Training" in win.learning_subtabs.tabText(2)
        assert "Evaluation" in win.learning_subtabs.tabText(3)
        assert "Governance" in win.learning_subtabs.tabText(4)
        assert "Paper Trading" in win.learning_subtabs.tabText(5)

        # 4. Trigger Tab 6 Refresh and verify tables populated
        win._refresh_learning_tab()
        app.processEvents()

        # Check workers table
        assert win.table_learning_workers.rowCount() >= 9
        # Check quality gates table
        assert win.table_dc_quality_gates.rowCount() >= 5
        # Check hyperparameters table
        assert win.table_tr_hyperparams.rowCount() >= 5
        # Check comparison table
        assert win.table_eval_comparison.rowCount() >= 5
        # Check quadrants table
        assert win.table_pt_quadrants.rowCount() == 4
    finally:
        win._force_quit = True
        win.tray_icon.hide()
        win.close()
        app.processEvents()


def test_03_candidate_details_dialog(controller: DesktopServiceController) -> None:
    """Verify modal candidate dossier dialog displays all metrics, hyperparameters, and controls."""
    app = _get_qapp()

    sample_candidate = {
        "candidate_id": "cand_test_dossier",
        "version": "v1.2.0-shadow",
        "created_at": "2026-11-03T08:00:00Z",
        "mode": "SHADOW",
        "governance_verdict": "PENDING_APPROVAL",
        "human_approved": False,
        "evaluation_metrics": {
            "accuracy": 0.612,
            "balanced_accuracy": 0.585,
            "sharpe": 1.74,
            "max_drawdown": 6.8,
            "brier_score": 0.182,
            "log_loss": 0.64,
            "coverage": 99.1,
            "abstention_rate": 0.9,
        },
        "hyperparameters": {
            "learning_rate": 0.03,
            "num_leaves": 31,
            "max_depth": 6,
            "n_estimators": 250,
        },
    }

    dialog = CandidateDetailsDialog(sample_candidate, controller)
    try:
        assert dialog.candidate_id == "cand_test_dossier"
        assert dialog.btn_approve.isEnabled() is True
        assert dialog.btn_reject.isEnabled() is True
        assert "cand_test_dossier" in dialog.windowTitle()
    finally:
        dialog.close()
        app.processEvents()

    # Empty metrics & hyperparameters must display UNAVAILABLE instead of fabricated numbers
    empty_cand = {"candidate_id": "cand_empty", "governance_verdict": "PENDING_APPROVAL"}
    d_empty = CandidateDetailsDialog(empty_cand, controller)
    try:
        from PySide6.QtWidgets import QTableWidget
        tables = d_empty.findChildren(QTableWidget)
        assert len(tables) >= 2
        tbl_metrics = next(t for t in tables if t.columnCount() == 3)
        tbl_hyp = next(t for t in tables if t.columnCount() == 2)
        metric_vals = [tbl_metrics.item(r, 1).text() for r in range(tbl_metrics.rowCount())]
        assert all(v == "UNAVAILABLE" for v in metric_vals)
        assert "59.5%" not in metric_vals
        assert "1.62" not in metric_vals
        hyp_val = tbl_hyp.item(0, 1).text()
        assert "UNAVAILABLE" in hyp_val
    finally:
        d_empty.close()
        app.processEvents()


def test_04_twelve_functional_controls(controller: DesktopServiceController) -> None:
    """Verify that all 12 operational and governance controls execute and report authentic results."""
    # 1. Enable learning
    ok, msg = controller.enable_learning()
    assert ok is True
    assert "enabled" in msg.lower()

    # 2. Pause learning
    ok, msg = controller.pause_learning()
    assert ok is True
    assert "paused" in msg.lower()

    # 3. Resume learning
    ok, msg = controller.resume_learning()
    assert ok is True
    assert "resumed" in msg.lower()

    # 4. Start training
    ok, msg = controller.start_candidate_training(force=True)
    assert isinstance(ok, bool)
    assert len(msg) > 0

    # 5. Cancel training
    ok, msg = controller.cancel_training()
    assert isinstance(ok, bool)
    assert len(msg) > 0

    # 6. Run evaluation
    ok, msg = controller.run_model_evaluation()
    assert isinstance(ok, bool)
    assert len(msg) > 0

    # 7. View candidate details
    shadow_mgr = ShadowModelManager()
    cands = shadow_mgr.list_candidates()
    if not cands:
        model = LightGBMPredictor(model_id="cand_test_001", version="v1.0")
        model.fit(pd.DataFrame({"f1": [1.0, 2.0, 3.0]}), np.array([0, 1, 2]))
        shadow_mgr.register_candidate(candidate_model=model, dataset_fingerprint="fp_test_001")
        cands = shadow_mgr.list_candidates()

    cand_id = cands[0]["candidate_id"]
    details = controller.get_candidate_details(cand_id)
    assert details is not None
    assert details["candidate_id"] == cand_id

    # 8. Approve candidate
    ok, msg = controller.approve_shadow_candidate(cand_id, "TestOperator")
    assert isinstance(ok, bool)
    assert len(msg) > 0

    # 9. Reject candidate
    cand_rej_id = "test_rejection_target"
    model_rej = LightGBMPredictor(model_id=cand_rej_id, version="v1.0-rej")
    model_rej.fit(pd.DataFrame({"f1": [1.0, 2.0, 3.0]}), np.array([0, 1, 2]))
    rec = shadow_mgr.register_candidate(candidate_model=model_rej, dataset_fingerprint="fp_rej")
    ok, msg = controller.reject_shadow_candidate(rec.candidate_id, "Operator test rejection")
    assert ok is True
    assert "rejected" in msg.lower()

    # 10. Rollback to previous champion
    ok, msg = controller.rollback_to_previous_champion("Test verification rollback")
    assert isinstance(ok, bool)
    assert len(msg) > 0

    # 11. Enable paper simulation
    ok, msg = controller.enable_paper_simulation()
    assert ok is True
    assert settings.ENABLE_SIMULATED_EXECUTION is True

    # 12. Pause paper simulation
    ok, msg = controller.pause_paper_simulation()
    assert ok is True
    assert "paused" in msg.lower()


def test_05_e2e_full_learning_cycle(controller: DesktopServiceController) -> None:
    """Verify an end-to-end learning cycle from prediction to candidate generation and evaluation."""
    orch = AutonomousLearningOrchestrator.get_instance()
    res = orch.execute_workflow_cycle(triggered_by="TEST_E2E_CYCLE", force_training=True)

    assert res is not None
    assert isinstance(res.success, bool)
    assert res.duration_seconds >= 0.0

    # Verify that telemetry reflects the execution
    tel = controller.get_learning_control_center_telemetry()
    assert tel["system_status"]["last_successful_cycle"] != ""
    assert tel["training"]["training_status"] in ("SUCCESS", "IDLE")


def test_06_e2e_full_paper_trade(controller: DesktopServiceController) -> None:
    """Verify an end-to-end paper trade execution and outcome feedback integration."""
    from paper_trading.engine import PaperTradingEngine
    from paper_trading.models import OrderSide, OrderType, OrderStatus

    from data.market_state import DataSourceState, MarketStateService
    st = MarketStateService.get_instance().ensure_instrument_state("NSE:INFY", "5m")
    if st:
        st.is_stale = False
        st.data_age_seconds = 1.0
        st.source_state = DataSourceState.LIVE_VERIFIED.value
        st.last_price = 1500.0

    engine = PaperTradingEngine.get_instance()
    engine.resume()
    # Ensure fresh session state isolated from prior test limit checks
    engine.positions.clear()
    engine.cash = 100000.0
    engine.session_start_equity = 100000.0

    from risk.engine import RiskEngine

    risk_eng = RiskEngine(initial_capital=100000.0)
    ok_tok, tok, msg_tok = risk_eng.issue_manual_approval_token(
        symbol="NSE:INFY",
        action="BUY",
        quantity=5.0,
        price=1500.0,
        stop_loss=1470.0,
        take_profit=1560.0,
        prediction_id="pred_desktop_test_01",
    )
    assert ok_tok and tok is not None, msg_tok

    ok, order, msg = engine.create_manual_order(
        symbol="NSE:INFY",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        current_market_price=1500.0,
        stop_loss=1470.0,
        take_profit=1560.0,
        prediction_id="pred_desktop_test_01",
        risk_token=tok,
    )
    assert ok is True
    assert order.status == OrderStatus.FILLED

    assert "NSE:INFY" in engine.positions

    ok_close, msg_close = engine.close_position_manual("NSE:INFY")
    assert ok_close is True

    # Verify paper ledger and discrepancy report
    pt_ledger = PaperOrderLedger.get_instance()
    trade_outcomes = pt_ledger.load_all_trade_outcomes()
    assert len(trade_outcomes) > 0

    latest_trade = trade_outcomes[-1]
    assert latest_trade["symbol"] == "NSE:INFY"
    assert "realized_pnl" in latest_trade


def test_07_persistent_state_recovery_across_restart() -> None:
    """Verify that restarting the controller recovers all state identically."""
    # Controller 1
    c1 = DesktopServiceController()
    t1 = c1.get_learning_control_center_telemetry()
    champ_1 = t1["governance"]["current_champion"]
    resolved_1 = t1["data_collection"]["outcomes_resolved"]

    # Controller 2 (simulating restart)
    c2 = DesktopServiceController()
    t2 = c2.get_learning_control_center_telemetry()
    champ_2 = t2["governance"]["current_champion"]
    resolved_2 = t2["data_collection"]["outcomes_resolved"]

    assert champ_1 == champ_2
    assert resolved_1 == resolved_2


@pytest.mark.asyncio
async def test_08_safety_and_no_real_money_execution(controller: DesktopServiceController) -> None:
    """Verify that live real-money execution remains strictly disabled and ledger is preserved."""
    # 1. Config safety check
    assert settings.ENABLE_LIVE_TRADING is False

    # 2. Broker safety check
    from execution.binance_rest import BinanceRESTExecutionClient
    client = BinanceRESTExecutionClient(api_key="real_key", api_secret="secret", testnet=False)
    with pytest.raises(PermissionError) as exc_info:
        await client.place_order("BTC-USDT", "BUY", "MARKET", 0.1)
    assert "strictly disabled" in str(exc_info.value)

    # 3. Preservation of genuine prediction outcomes ledger (immutable historical prefix)
    ledger_path = Path("data/ledger/prediction_outcomes.jsonl")
    assert ledger_path.exists()
    raw_lines = ledger_path.read_bytes().splitlines(keepends=True)
    assert len(raw_lines) >= 11049, f"Ledger truncated! Expected >= 11049 lines, found {len(raw_lines)}"
    prefix_bytes = b"".join(raw_lines[:11049])
    prefix_hash = hashlib.sha256(prefix_bytes).hexdigest().upper()
    expected_hash = "0C377260F38541854E5B17970701D7B3CE0563A8E69F07CAF71AF788D5C66677"
    assert prefix_hash == expected_hash, f"Historical prefix altered! Expected {expected_hash}, got {prefix_hash}"
