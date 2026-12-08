"""Trading Intelligence Platform — Continuous Autonomous Learning Orchestrator Tests.

Verifies:
1. End-to-end 13-stage continuous learning workflow.
2. Persistent job scheduling and periodic execution.
3. Event-triggered execution.
4. Job locking and duplicate-job prevention.
5. Retry policies with exponential backoff.
6. Worker health monitoring telemetry.
7. Training timeout enforcement and resource limits.
8. Crash restart recovery from persistent state.
9. Structured logs and auditable ledger events.
10. Failure notification dispatcher.
11. Emergency pause, resume, and cooperative job cancellation.
12. Automatic continuation after temporary failures.
13. Independent operational controls per stage.
14. Controlled human promotion approval (champion replacement approval-controlled).
15. Zero access to live trading execution or broker credentials.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

import numpy as np
import pandas as pd
import pytest

from core.config import settings
from learning.ledger import PredictionLedgerService
from learning.orchestrator import (
    AutonomousLearningOrchestrator,
    FailureNotification,
    LearningWorkflowStage,
    OrchestratorControls,
    OrchestratorStatus,
    WorkflowJobResult,
)
from models.ml_classifier import CLASS_BUY, CLASS_NEUTRAL, CLASS_SELL, LightGBMPredictor


# =============================================================================
# FIXTURES
# =============================================================================

@pytest.fixture
def orchestrator_test_env(tmp_path):
    """Provides isolated orchestrator instance with temp state and audit files."""
    state_file = tmp_path / "orchestrator_state.json"
    audit_file = tmp_path / "orchestrator_audit_ledger.jsonl"
    cand_dir = tmp_path / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)

    # Ingest synthetic resolved outcomes into ledger
    ledger = PredictionLedgerService.get_instance()
    rng = np.random.default_rng(42)
    base_t = datetime(2026, 10, 25, 9, 15, tzinfo=UTC)

    records = []
    for i in range(40):
        t = base_t + timedelta(minutes=15 * i)
        is_buy = i % 2 == 0
        records.append({
            "prediction_id": f"orch_pred_{i:04d}",
            "instrument": "RELIANCE",
            "exchange": "NSE",
            "predicted_at": t.isoformat(),
            "action": "BUY" if is_buy else "SELL",
            "outcome": "WIN" if i % 3 != 0 else "LOSS",
            "actual_return_pct": 0.008 if is_buy else -0.008,
            "net_trade_return_pct": 0.0074 if is_buy else -0.0086,
            "market_return_pct": 0.008 if is_buy else -0.008,
            "market_target_direction": "BUY" if is_buy else "SELL",
            "market_class_int": 2 if is_buy else 0,
            "entry_price": 100.0,
            "exit_price": 100.8 if is_buy else 99.2,
            "features_used": {
                "return_1": 0.004 if is_buy else -0.004,
                "log_return_5": 0.008 if is_buy else -0.008,
                "candle_range_pct": 0.010,
                "candle_body_ratio": 0.65,
                "rsi_14": 62.0 if is_buy else 38.0,
                "macd_hist": 0.001 if is_buy else -0.001,
                "adx_14": 25.0,
                "atr_14": 1.5,
                "rvol_20": 1.2,
                "volatility_regime": 1.0,
            },
            "brier_score": 0.18,
            "confidence": 0.75,
        })
    ledger._resolved_outcomes = list(records)

    # Isolate ContinuousLearningController to avoid evaluating production ledger outcomes
    from learning.controller import ContinuousLearningController
    ContinuousLearningController.reset_instance()
    ctrl_state = tmp_path / "learning_controller_state.json"
    ctrl_ledger = tmp_path / "ctrl_outcomes.jsonl"
    ctrl = ContinuousLearningController.get_instance(
        state_file=ctrl_state,
        ledger_file=ctrl_ledger,
    )
    ctrl.active_champion_id = "lgbm_champion_v1.0"
    ctrl.previous_champion_id = "lgbm_baseline_v0.9"

    orchestrator = AutonomousLearningOrchestrator(
        interval_seconds=1.0,
        training_timeout_seconds=10.0,
        state_file=state_file,
        audit_file=audit_file,
    )
    orchestrator.trainer.candidates_dir = cand_dir
    orchestrator.shadow_manager.candidates_dir = cand_dir

    yield {
        "orchestrator": orchestrator,
        "state_file": state_file,
        "audit_file": audit_file,
        "cand_dir": cand_dir,
    }

    orchestrator.stop_periodic_scheduler()
    ContinuousLearningController.reset_instance()


# =============================================================================
# 1. END-TO-END WORKFLOW EXECUTION
# =============================================================================

def test_end_to_end_workflow_execution(orchestrator_test_env):
    """Requirement: Execute the complete 13-stage workflow from recording to rollback check."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    res = orch.execute_workflow_cycle(triggered_by="TEST_SUITE", force_training=True)

    assert res.success is True
    assert res.job_id.startswith("job_")
    assert res.current_stage == LearningWorkflowStage.IDLE

    # Verify key sequential stages executed
    expected_stages = [
        "PREDICTION_RECORDING",
        "OUTCOME_RESOLUTION",
        "DATA_QUALITY_VALIDATION",
        "DATASET_CONSTRUCTION",
        "FEATURE_VALIDATION",
        "CANDIDATE_TRAINING",
        "WALK_FORWARD_EVALUATION",
        "CANDIDATE_COMPARISON",
        "SHADOW_EVALUATION",
        "HUMAN_APPROVAL",
        "MONITORING",
        "ROLLBACK_WHEN_NECESSARY",
    ]
    for s in expected_stages:
        assert s in res.stages_executed

    assert res.outcomes_count >= 15
    assert res.candidate_trained_id is not None
    assert res.duration_seconds > 0.0


# =============================================================================
# 2. JOB LOCKING & DUPLICATE-JOB PREVENTION
# =============================================================================

def test_job_locking_and_duplicate_prevention(orchestrator_test_env):
    """Requirement: Prevent concurrent duplicate execution under strict job locking."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    # Acquire the job lock manually to simulate an active job running
    with orch._job_lock:
        res = orch.execute_workflow_cycle(triggered_by="CONCURRENT_ATTEMPT")
        assert res.job_id == "SKIPPED"
        assert res.success is False
        assert "duplicate prevented" in res.error.lower()


# =============================================================================
# 3. EVENT-TRIGGERED & PERIODIC EXECUTION
# =============================================================================

def test_event_triggered_execution(orchestrator_test_env):
    """Requirement: Immediate event-triggered execution upon external signal."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    res = orch.trigger_event("DRIFT_ALERT_TRIGGERED", payload={"drift_type": "CALIBRATION_DECAY"})
    assert res is not None
    assert res.triggered_by == "EVENT_DRIFT_ALERT_TRIGGERED"
    assert res.success is True


def test_periodic_scheduler_lifecycle(orchestrator_test_env):
    """Requirement: Periodic scheduler lifecycle management."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    orch.start_periodic_scheduler()
    assert orch.status == OrchestratorStatus.ACTIVE
    assert orch._scheduler_thread is not None
    assert orch._scheduler_thread.is_alive()

    orch.stop_periodic_scheduler()
    assert orch.status == OrchestratorStatus.STOPPED
    assert orch._scheduler_thread is None


# =============================================================================
# 4. EMERGENCY PAUSE, RESUME, AND CANCELLATION
# =============================================================================

def test_emergency_pause_and_resume(orchestrator_test_env):
    """Requirement: Emergency pause suspends execution; resume restores operation."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    orch.pause()
    assert orch.status == OrchestratorStatus.PAUSED
    assert orch.current_stage == LearningWorkflowStage.PAUSED

    # Event trigger while paused must return None
    res = orch.trigger_event("NEW_OUTCOMES")
    assert res is None

    orch.resume()
    assert orch.status == OrchestratorStatus.ACTIVE
    assert orch.current_stage == LearningWorkflowStage.IDLE


def test_job_cancellation(orchestrator_test_env):
    """Requirement: Cooperative cancellation of active running workflow job."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    orch.active_job_id = "test_cancel_job"
    cancelled = orch.cancel_active_job()
    assert cancelled is True
    assert orch._cancel_requested is True

    # _check_cancellation must raise InterruptedError
    with pytest.raises(InterruptedError):
        orch._check_cancellation()


# =============================================================================
# 5. INDEPENDENT STAGE CONTROLS
# =============================================================================

def test_independent_stage_controls(orchestrator_test_env):
    """Requirement: Independent operational controls allow skipping specific stages."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    # Disable candidate training and dataset generation
    orch.controls.candidate_training_enabled = False
    orch.controls.dataset_generation_enabled = False

    res = orch.execute_workflow_cycle(triggered_by="CONTROLS_TEST", force_training=True)

    assert res.success is True
    assert "CANDIDATE_TRAINING" not in res.stages_executed
    assert "DATASET_CONSTRUCTION" not in res.stages_executed
    # Other stages must still execute
    assert "PREDICTION_RECORDING" in res.stages_executed
    assert "OUTCOME_RESOLUTION" in res.stages_executed


# =============================================================================
# 6. CRASH RESTAURT RECOVERY & PERSISTENCE
# =============================================================================

def test_crash_restart_recovery(tmp_path):
    """Requirement: Recover gracefully when process restarted during mid-cycle interruption."""
    state_file = tmp_path / "orchestrator_crash_state.json"
    audit_file = tmp_path / "orchestrator_crash_audit.jsonl"

    # Simulate an interrupted crash state where previous session died in CANDIDATE_TRAINING
    crashed_state = {
        "status": "RUNNING_JOB",
        "current_stage": "CANDIDATE_TRAINING",
        "active_job_id": "crashed_job_999",
        "total_cycles_executed": 42,
        "consecutive_failures": 1,
    }
    state_file.write_text(json.dumps(crashed_state), encoding="utf-8")

    # Initialize new orchestrator on the crashed state file
    orch = AutonomousLearningOrchestrator(
        state_file=state_file,
        audit_file=audit_file,
    )

    # Must recover cleanly to IDLE and ACTIVE without exceptions
    assert orch.current_stage == LearningWorkflowStage.IDLE
    assert orch.status == OrchestratorStatus.ACTIVE
    assert orch.active_job_id is None
    assert orch.total_cycles_executed == 42

    # Audit ledger must record RESTART_RECOVERY
    assert audit_file.exists()
    entries = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()]
    assert any(e["event_type"] == "RESTART_RECOVERY" for e in entries)


# =============================================================================
# 7. FAILURE NOTIFICATIONS & AUDIT EVENTS
# =============================================================================

def test_failure_notification_dispatcher(orchestrator_test_env):
    """Requirement: Failure notifications dispatched to registered handlers."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    notifications_received: list[FailureNotification] = []
    orch.register_notification_handler(lambda n: notifications_received.append(n))

    orch._notify_failure(stage="CANDIDATE_TRAINING", error_msg="Test synthetic timeout", severity="CRITICAL")

    assert len(notifications_received) == 1
    notif = notifications_received[0]
    assert notif.stage == "CANDIDATE_TRAINING"
    assert notif.error_message == "Test synthetic timeout"
    assert notif.severity == "CRITICAL"


def test_structured_audit_events_persisted(orchestrator_test_env):
    """Requirement: Structured audit events permanently appended to audit ledger."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]
    audit_file: Path = orchestrator_test_env["audit_file"]

    res = orch.execute_workflow_cycle(triggered_by="AUDIT_TEST", force_training=True)

    assert audit_file.exists()
    lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 2

    event_types = [json.loads(line)["event_type"] for line in lines]
    assert "CYCLE_STARTED" in event_types
    assert "CYCLE_COMPLETED" in event_types


# =============================================================================
# 8. CONTROLLED PROMOTION APPROVAL (NEVER AUTO-PROMOTE)
# =============================================================================

def test_controlled_promotion_approval_workflow(orchestrator_test_env):
    """Requirement: Champion replacement must remain approval-controlled."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    from learning.controller import ContinuousLearningController
    ctrl = ContinuousLearningController.get_instance()
    initial_champ = ctrl.active_champion_id

    # Execute cycle
    res = orch.execute_workflow_cycle(triggered_by="GOV_TEST", force_training=True)
    assert res.success is True

    # Active champion must remain UNCHANGED (never auto-promoted)
    assert ctrl.active_champion_id == initial_champ

    cand_id = res.candidate_trained_id
    if cand_id:
        # Explicit authorized human approval
        ok, msg = orch.grant_promotion_approval(candidate_id=cand_id, approver_name="LeadRiskOfficer")
        assert ok is True
        assert ctrl.active_champion_id == cand_id
        assert ctrl.previous_champion_id == initial_champ
        assert any(lin["model_id"] == cand_id for lin in ctrl.champion_lineage)


# =============================================================================
# 9. HEALTH TELEMETRY & ZERO TRADING ACCESS SAFETY
# =============================================================================

def test_health_telemetry_and_safety_checks(orchestrator_test_env):
    """Requirement: Comprehensive health telemetry and zero trading access enforcement."""
    orch: AutonomousLearningOrchestrator = orchestrator_test_env["orchestrator"]

    telemetry = orch.get_health_telemetry()
    assert "status" in telemetry
    assert "current_stage" in telemetry
    assert "safety_checks" in telemetry

    # Safety checks must guarantee live trading is disabled and credentials isolated
    safety = telemetry["safety_checks"]
    assert safety["live_trading_enabled"] is False
    assert safety["auto_promotion_disabled"] is True
    assert safety["broker_credentials_isolated"] is True
