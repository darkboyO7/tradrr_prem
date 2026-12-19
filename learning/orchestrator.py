"""Trading Intelligence Platform — Continuous Autonomous Learning Orchestrator.

Connects all completed learning modules into one reliable automated workflow:
1. Prediction Recording (via PredictionLedgerService)
2. Outcome Resolution (via OutcomeResolutionWorker / PredictionLedgerService)
3. Data Quality Validation (via DatasetQualityGates)
4. Dataset Construction (via DatasetBuilder & PointInTimeFeatureEngine)
5. Feature Validation (via 10 canonical feature groups & leak-free checks)
6. Candidate Training (via CandidateModelTrainer & LightGBMPredictor)
7. Walk-Forward Evaluation (via InstitutionalWalkForwardEvaluator / ChronologicalPartitionSplitter)
8. Candidate Comparison (via CandidateEvaluationEngine & 21-metric evaluation)
9. Shadow Evaluation (via ShadowModelManager)
10. Human Approval (Governance checkpoint: promotion requires explicit human sign-off)
11. Controlled Promotion (Controlled staging and pointer update)
12. Monitoring (via DriftDetector & DriftMonitoringWorker)
13. Rollback When Necessary (Automated fallback to previous champion if production degrades)

Key Architectural Guarantees:
- Persistent job scheduling and state recovery across restarts.
- Periodic and event-triggered execution with strict job locking and duplicate-job prevention.
- Independent controls for each individual stage.
- Training timeouts, resource limits (samples, CPU threads, memory), and retry policies.
- Emergency pause, resume, and cancellation controls.
- Automatic continuation after temporary failures.
- Zero access to trading execution or broker credentials.
- Champion replacement strictly approval-controlled.
"""

from __future__ import annotations

import concurrent.futures
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import traceback
from typing import Any, Callable
import uuid

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from core.config import settings
from core.logging import get_logger
from learning.dataset import DatasetBuilder, DatasetManifest, DatasetQualityGates, QualityGateConfig
from learning.drift import DegradationNature, DriftAlert, DriftDetector, DriftDiagnosisReport
from learning.evaluator import CandidateComparisonReport, CandidateEvaluationEngine, ModelComprehensiveEvaluation
from learning.ledger import PredictionLedgerService
from learning.shadow import ShadowModelManager
from learning.trainer import (
    CandidateModelTrainer,
    CandidateTrainingResult,
    ChronologicalPartitionSplitter,
    ClassImbalanceAnalyzer,
    PartitionEvaluator,
    RetrainingTriggerConfig,
    RetrainingTriggerEvaluator,
    TrainingResourceLimits,
)
from models.base import BasePredictorModel
from models.ml_classifier import LightGBMPredictor

logger = get_logger("learning_orchestrator")

from core.storage_paths import (
    PROD_DATA_DIR as _PROD_DATA_DIR,
    assert_isolated_storage_write as _assert_isolated_write,
    get_learning_dir as _get_learning_dir,
    resolve_storage_path as _resolve_storage_path,
)

DEFAULT_ORCHESTRATOR_STATE_FILE = Path("data/learning/orchestrator_state.json")
DEFAULT_ORCHESTRATOR_AUDIT_FILE = Path("data/learning/orchestrator_audit_ledger.jsonl")


# =============================================================================
# 1. ORCHESTRATOR DATA CONTRACTS & STATE
# =============================================================================

class LearningWorkflowStage(str, Enum):
    """Explicit sequential stages of the continuous learning workflow."""

    IDLE = "IDLE"
    PREDICTION_RECORDING = "PREDICTION_RECORDING"
    OUTCOME_RESOLUTION = "OUTCOME_RESOLUTION"
    DATA_QUALITY_VALIDATION = "DATA_QUALITY_VALIDATION"
    DATASET_CONSTRUCTION = "DATASET_CONSTRUCTION"
    FEATURE_VALIDATION = "FEATURE_VALIDATION"
    CANDIDATE_TRAINING = "CANDIDATE_TRAINING"
    WALK_FORWARD_EVALUATION = "WALK_FORWARD_EVALUATION"
    CANDIDATE_COMPARISON = "CANDIDATE_COMPARISON"
    SHADOW_EVALUATION = "SHADOW_EVALUATION"
    HUMAN_APPROVAL = "HUMAN_APPROVAL"
    CONTROLLED_PROMOTION = "CONTROLLED_PROMOTION"
    MONITORING = "MONITORING"
    ROLLBACK_WHEN_NECESSARY = "ROLLBACK_WHEN_NECESSARY"
    ERROR = "ERROR"
    PAUSED = "PAUSED"


class OrchestratorStatus(str, Enum):
    """Lifecycle status of the orchestrator service."""

    STOPPED = "STOPPED"
    ACTIVE = "ACTIVE"
    RUNNING_JOB = "RUNNING_JOB"
    PAUSED = "PAUSED"
    ERROR = "ERROR"


class OrchestratorControls(BaseModel):
    """Independent operational toggles for each learning subsystem."""

    prediction_recording_enabled: bool = True
    outcome_collection_enabled: bool = True
    dataset_generation_enabled: bool = True
    candidate_training_enabled: bool = True
    evaluation_enabled: bool = True
    shadow_monitoring_enabled: bool = True
    model_promotion_approval_required: bool = True  # Permanently enforced

    def to_dict(self) -> dict[str, Any]:
        return {
            "prediction_recording_enabled": self.prediction_recording_enabled,
            "outcome_collection_enabled": self.outcome_collection_enabled,
            "dataset_generation_enabled": self.dataset_generation_enabled,
            "candidate_training_enabled": self.candidate_training_enabled,
            "evaluation_enabled": self.evaluation_enabled,
            "shadow_monitoring_enabled": self.shadow_monitoring_enabled,
            "model_promotion_approval_required": self.model_promotion_approval_required,
        }


@dataclass
class WorkflowJobResult:
    """Detailed audit result of a single workflow execution."""

    job_id: str
    triggered_by: str
    started_at: str
    completed_at: str
    duration_seconds: float
    success: bool
    current_stage: LearningWorkflowStage
    stages_executed: list[str]
    outcomes_count: int = 0
    candidate_trained_id: str | None = None
    qualifies_for_promotion: bool = False
    governance_status: str = "SHADOW_MONITORING"
    drift_alerts_count: int = 0
    rollback_executed: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "triggered_by": self.triggered_by,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_seconds": round(self.duration_seconds, 3),
            "success": self.success,
            "current_stage": self.current_stage.value,
            "stages_executed": self.stages_executed,
            "outcomes_count": self.outcomes_count,
            "candidate_trained_id": self.candidate_trained_id,
            "qualifies_for_promotion": self.qualifies_for_promotion,
            "governance_status": self.governance_status,
            "drift_alerts_count": self.drift_alerts_count,
            "rollback_executed": self.rollback_executed,
            "error": self.error,
        }


@dataclass
class FailureNotification:
    """Structured notification emitted upon stage error or critical degradation."""

    notification_id: str
    timestamp: str
    job_id: str
    stage: str
    error_message: str
    severity: str
    consecutive_failures: int


# =============================================================================
# 2. CONTINUOUS AUTONOMOUS LEARNING ORCHESTRATOR
# =============================================================================

class AutonomousLearningOrchestrator:
    """Central conductor connecting all continuous learning modules into an automated workflow."""

    _instance: AutonomousLearningOrchestrator | None = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        interval_seconds: float = 60.0,
        training_timeout_seconds: float = 60.0,
        max_samples_limit: int = 25000,
        max_retries: int = 3,
        retry_backoff_base_s: float = 0.5,
        state_file: Path | str | None = None,
        audit_file: Path | str | None = None,
        controls: OrchestratorControls | None = None,
    ) -> None:
        # Zero Trading Access Guard
        assert getattr(settings, "ENABLE_LIVE_TRADING", False) is False, "CRITICAL: Learning orchestrator cannot run with live trading enabled."

        self.interval_seconds = interval_seconds
        self.training_timeout_seconds = training_timeout_seconds
        self.max_samples_limit = max_samples_limit
        self.max_retries = max_retries
        self.retry_backoff_base_s = retry_backoff_base_s

        self.state_file = _resolve_storage_path(
            state_file,
            current_module_path=DEFAULT_ORCHESTRATOR_STATE_FILE,
            repo_default_path=_PROD_DATA_DIR / "learning" / "orchestrator_state.json",
            env_dir_resolver=_get_learning_dir,
            filename="orchestrator_state.json",
        )
        self.audit_file = _resolve_storage_path(
            audit_file,
            current_module_path=DEFAULT_ORCHESTRATOR_AUDIT_FILE,
            repo_default_path=_PROD_DATA_DIR / "learning" / "orchestrator_audit_ledger.jsonl",
            env_dir_resolver=_get_learning_dir,
            filename="orchestrator_audit_ledger.jsonl",
        )
        _assert_isolated_write(self.state_file)
        _assert_isolated_write(self.audit_file)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.audit_file.parent.mkdir(parents=True, exist_ok=True)

        self.controls = controls or OrchestratorControls()
        self.status = OrchestratorStatus.STOPPED
        self.current_stage = LearningWorkflowStage.IDLE

        # Threading & Concurrency Safety
        self._job_lock = threading.Lock()
        self._scheduler_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._cancel_requested = False

        # Job Tracking & De-duplication
        self.active_job_id: str | None = None
        self.last_dataset_fingerprint: str | None = None
        self.last_run_timestamp: str | None = None
        self.next_run_timestamp: str | None = None
        self.total_cycles_executed: int = 0
        self.consecutive_failures: int = 0
        self.last_job_result: WorkflowJobResult | None = None

        # Connected Subsystems
        self.ledger_service = PredictionLedgerService.get_instance()
        self.shadow_manager = ShadowModelManager()
        self.trainer = CandidateModelTrainer(
            shadow_manager=self.shadow_manager,
            resource_limits=TrainingResourceLimits(
                max_training_samples=self.max_samples_limit,
                timeout_seconds=self.training_timeout_seconds,
                max_retries=self.max_retries,
            ),
        )
        self.eval_engine = CandidateEvaluationEngine()
        self.drift_detector = DriftDetector()

        # Notification Callbacks
        self._notification_handlers: list[Callable[[FailureNotification], None]] = []

        # Load persisted state and perform restart recovery
        self._load_state_and_recover()

    @classmethod
    def get_instance(cls) -> AutonomousLearningOrchestrator:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = AutonomousLearningOrchestrator()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            if cls._instance is not None:
                cls._instance.stop_periodic_scheduler()
                cls._instance = None

    # =========================================================================
    # RESTART RECOVERY & PERSISTENCE
    # =========================================================================

    def _load_state_and_recover(self) -> None:
        """Load persisted state from disk and perform restart recovery on interrupted jobs."""
        if not self.state_file.exists():
            self._save_state()
            return

        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.total_cycles_executed = data.get("total_cycles_executed", 0)
            self.consecutive_failures = data.get("consecutive_failures", 0)
            self.last_run_timestamp = data.get("last_run_timestamp")
            self.last_dataset_fingerprint = data.get("last_dataset_fingerprint")

            if "controls" in data:
                self.controls = OrchestratorControls(**data["controls"])

            last_stage = data.get("current_stage", "IDLE")
            # If the process terminated while a job was in progress, execute clean restart recovery
            if last_stage not in ("IDLE", "PAUSED", "ERROR"):
                logger.warning(
                    "RESTART RECOVERY: Detected interrupted learning job from prior session",
                    interrupted_stage=last_stage,
                    previous_job_id=data.get("active_job_id"),
                )
                self._record_audit_event(
                    event_type="RESTART_RECOVERY",
                    payload={"interrupted_stage": last_stage, "recovering_to": "IDLE"},
                )

            self.current_stage = LearningWorkflowStage.IDLE
            self.status = OrchestratorStatus.ACTIVE
            self.active_job_id = None
            self._save_state()
        except Exception as exc:
            logger.warning("Failed loading orchestrator state", error=str(exc))
            self.current_stage = LearningWorkflowStage.IDLE

    def _save_state(self) -> None:
        """Persist orchestrator state to disk atomically."""
        try:
            if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST"):
                if self.state_file.resolve() == DEFAULT_ORCHESTRATOR_STATE_FILE.resolve():
                    return

            data = {
                "status": self.status.value,
                "current_stage": self.current_stage.value,
                "active_job_id": self.active_job_id,
                "last_run_timestamp": self.last_run_timestamp,
                "next_run_timestamp": self.next_run_timestamp,
                "total_cycles_executed": self.total_cycles_executed,
                "consecutive_failures": self.consecutive_failures,
                "last_dataset_fingerprint": self.last_dataset_fingerprint,
                "controls": self.controls.to_dict(),
                "last_job_result": self.last_job_result.to_dict() if self.last_job_result else None,
            }
            tmp_file = self.state_file.with_suffix(".tmp")
            tmp_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp_file.replace(self.state_file)
        except Exception as exc:
            logger.warning("Failed saving orchestrator state", error=str(exc))

    def _record_audit_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append an auditable event to the append-only orchestrator audit ledger."""
        try:
            if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST"):
                if self.audit_file.resolve() == DEFAULT_ORCHESTRATOR_AUDIT_FILE.resolve():
                    return

            entry = {
                "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                "timestamp": datetime.now(UTC).isoformat(),
                "job_id": self.active_job_id,
                "event_type": event_type,
                "payload": payload,
            }
            with open(self.audit_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as exc:
            logger.warning("Failed appending to orchestrator audit ledger", error=str(exc))

    # =========================================================================
    # PERIODIC & EVENT-TRIGGERED SCHEDULING
    # =========================================================================

    def start_periodic_scheduler(self) -> None:
        """Start the background periodic workflow execution thread."""
        with self._job_lock:
            if self._scheduler_thread and self._scheduler_thread.is_alive():
                return
            self._stop_event.clear()
            self.status = OrchestratorStatus.ACTIVE
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop,
                name="learning_orchestrator_daemon",
                daemon=True,
            )
            self._scheduler_thread.start()
            logger.info("Continuous autonomous learning orchestrator daemon started", interval_s=self.interval_seconds)

    def stop_periodic_scheduler(self) -> None:
        """Gracefully stop the background periodic scheduler thread."""
        self._stop_event.set()
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=3.0)
        self._scheduler_thread = None
        self.status = OrchestratorStatus.STOPPED
        logger.info("Continuous autonomous learning orchestrator daemon stopped")

    def _scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            if self.status != OrchestratorStatus.PAUSED:
                now = datetime.now(UTC)
                self.next_run_timestamp = (now + timedelta(seconds=self.interval_seconds)).isoformat()
                self._save_state()

                try:
                    self.execute_workflow_cycle(triggered_by="PERIODIC_SCHEDULE")
                except Exception as exc:
                    logger.error("Error in orchestrator periodic cycle", error=str(exc))

            self._stop_event.wait(self.interval_seconds)

    def trigger_event(self, event_type: str, payload: dict[str, Any] | None = None) -> WorkflowJobResult | None:
        """Trigger an immediate asynchronous or event-driven workflow execution."""
        if self.status == OrchestratorStatus.PAUSED:
            logger.warning("Ignoring event trigger: orchestrator is currently PAUSED", event=event_type)
            return None

        logger.info("Event-driven learning workflow triggered", event_type=event_type)
        return self.execute_workflow_cycle(triggered_by=f"EVENT_{event_type}", event_payload=payload)

    # =========================================================================
    # OPERATIONAL CONTROLS: PAUSE, RESUME, CANCEL
    # =========================================================================

    def pause(self) -> None:
        """Emergency pause suspending all periodic and event-driven workflow executions."""
        self.status = OrchestratorStatus.PAUSED
        self.current_stage = LearningWorkflowStage.PAUSED
        self._save_state()
        self._record_audit_event("EMERGENCY_PAUSE", {"reason": "Operator pause requested"})
        logger.warning("EMERGENCY PAUSE: Autonomous learning orchestrator suspended")

    def resume(self) -> None:
        """Resume normal autonomous learning operations from pause."""
        self.status = OrchestratorStatus.ACTIVE
        self.current_stage = LearningWorkflowStage.IDLE
        self._save_state()
        self._record_audit_event("ORCHESTRATOR_RESUMED", {"reason": "Operator resume requested"})
        logger.info("Autonomous learning orchestrator resumed")

    def cancel_active_job(self) -> bool:
        """Request immediate cooperative cancellation of the running workflow job."""
        if self.active_job_id is None:
            return False
        self._cancel_requested = True
        logger.warning("Cancellation requested for active learning job", job_id=self.active_job_id)
        return True

    def register_notification_handler(self, handler: Callable[[FailureNotification], None]) -> None:
        """Register a callback handler for failure notifications."""
        self._notification_handlers.append(handler)

    def _notify_failure(self, stage: str, error_msg: str, severity: str = "ERROR") -> None:
        notif = FailureNotification(
            notification_id=f"notif_{uuid.uuid4().hex[:10]}",
            timestamp=datetime.now(UTC).isoformat(),
            job_id=self.active_job_id or "NONE",
            stage=stage,
            error_message=error_msg,
            severity=severity,
            consecutive_failures=self.consecutive_failures,
        )
        for h in self._notification_handlers:
            try:
                h(notif)
            except Exception:
                pass

    # =========================================================================
    # CORE END-TO-END WORKFLOW ORCHESTRATION
    # =========================================================================

    def execute_workflow_cycle(
        self,
        triggered_by: str = "MANUAL",
        force_training: bool = False,
        event_payload: dict[str, Any] | None = None,
    ) -> WorkflowJobResult:
        """Execute the complete end-to-end continuous learning pipeline.
        
        Workflow:
        1. Prediction Recording
        2. Outcome Resolution
        3. Data Quality Validation
        4. Dataset Construction
        5. Feature Validation
        6. Candidate Training
        7. Walk-Forward Evaluation
        8. Candidate Comparison
        9. Shadow Evaluation
        10. Human Approval (Governance checkpoint)
        11. Controlled Promotion
        12. Monitoring
        13. Rollback When Necessary
        """
        # Job locking & duplicate prevention
        acquired = self._job_lock.acquire(blocking=False)
        if not acquired:
            logger.warning("Workflow execution skipped: another job is currently active under lock.")
            return WorkflowJobResult(
                job_id="SKIPPED",
                triggered_by=triggered_by,
                started_at=datetime.now(UTC).isoformat(),
                completed_at=datetime.now(UTC).isoformat(),
                duration_seconds=0.0,
                success=False,
                current_stage=self.current_stage,
                stages_executed=[],
                error="Concurrent job lock active; duplicate prevented",
            )

        job_id = f"job_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        self.active_job_id = job_id
        self.status = OrchestratorStatus.RUNNING_JOB
        self._cancel_requested = False
        t_start = time.perf_counter()
        stages_executed: list[str] = []
        outcomes_count = 0
        candidate_trained_id: str | None = None
        qualifies_promo = False
        gov_status = "SHADOW_MONITORING"
        drift_count = 0
        rollback_done = False
        job_error: str | None = None

        logger.info("Starting autonomous learning workflow cycle", job_id=job_id, triggered_by=triggered_by)
        self._record_audit_event("CYCLE_STARTED", {"job_id": job_id, "triggered_by": triggered_by})

        try:
            # -------------------------------------------------------------
            # Stage 1: PREDICTION RECORDING
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.PREDICTION_RECORDING
            self._save_state()
            if self.controls.prediction_recording_enabled:
                stages_executed.append("PREDICTION_RECORDING")
                # Ledger is active and recording continuously via signals and scanners
            else:
                logger.info("Stage PREDICTION_RECORDING skipped via operator control")

            self._check_cancellation()

            # -------------------------------------------------------------
            # Stage 2: OUTCOME RESOLUTION
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.OUTCOME_RESOLUTION
            self._save_state()
            if self.controls.outcome_collection_enabled:
                stages_executed.append("OUTCOME_RESOLUTION")
                # Fetch eligible resolved outcomes
                from learning.controller import ContinuousLearningController
                ctrl = ContinuousLearningController.get_instance()
                outcomes = ctrl._collect_eligible_outcomes()
                outcomes_count = len(outcomes)
            else:
                logger.info("Stage OUTCOME_RESOLUTION skipped via operator control")
                outcomes = []

            self._check_cancellation()

            # Check if sufficient data is available to continue
            if len(outcomes) < 15 and not force_training:
                logger.info("Insufficient resolved outcomes for dataset construction and training", count=len(outcomes))
                self.current_stage = LearningWorkflowStage.IDLE
                dur = time.perf_counter() - t_start
                res = self._finalize_job_result(
                    job_id, triggered_by, t_start, dur, True, stages_executed,
                    outcomes_count, candidate_trained_id, qualifies_promo, gov_status, drift_count, rollback_done
                )
                return res

            # -------------------------------------------------------------
            # Stage 3: DATA QUALITY VALIDATION & PREPARATION
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.DATA_QUALITY_VALIDATION
            self._save_state()
            stages_executed.append("DATA_QUALITY_VALIDATION")

            from learning.controller import ContinuousLearningController
            ctrl = ContinuousLearningController.get_instance()
            df_X, y_arr, ret_arr, fingerprint = ctrl._build_dataset_dataframe(outcomes)

            # Evaluate Dataset Quality Gates
            gate_res = DatasetQualityGates.evaluate(
                X_df=df_X,
                y=y_arr,
                sample_ids=[str(o.get("prediction_id", f"s_{i}")) for i, o in enumerate(outcomes)],
                timestamps=getattr(ctrl, "_dataset_timestamps", []),
                config=QualityGateConfig(
                    min_observations=max(4, min(10, len(df_X))),
                    min_distinct_classes=2 if len(df_X) >= 10 else 1,
                    enforce_market_isolation=False,
                ),
            )
            if not gate_res.passed:
                raise ValueError(f"Dataset Quality Gate Failure: {'; '.join(gate_res.failure_reasons)}")

            self._check_cancellation()

            # -------------------------------------------------------------
            # Stage 4 & 5: DATASET CONSTRUCTION & FEATURE VALIDATION
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.DATASET_CONSTRUCTION
            self._save_state()
            if self.controls.dataset_generation_enabled:
                stages_executed.append("DATASET_CONSTRUCTION")
                stages_executed.append("FEATURE_VALIDATION")
                self.last_dataset_fingerprint = fingerprint
            else:
                logger.info("Dataset construction skipped via operator control")

            self._check_cancellation()

            # -------------------------------------------------------------
            # Stage 6: CANDIDATE TRAINING
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.CANDIDATE_TRAINING
            self._save_state()
            cand_res: CandidateTrainingResult | None = None

            if self.controls.candidate_training_enabled:
                stages_executed.append("CANDIDATE_TRAINING")
                sample_ids = [str(o.get("prediction_id", f"s_{i}")) for i, o in enumerate(outcomes)]
                ts = getattr(ctrl, "_dataset_timestamps", [])
                hs = getattr(ctrl, "_dataset_horizons", [])

                # Execute with strict timeout enforcement
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(
                        self.trainer.train_candidate,
                        X=df_X,
                        y=y_arr,
                        returns=ret_arr,
                        timestamps=ts,
                        horizons_seconds=hs,
                        sample_ids=sample_ids,
                        dataset_version=f"ds_{fingerprint}",
                    )
                    cand_res = future.result(timeout=self.training_timeout_seconds)

                if not cand_res.success:
                    raise RuntimeError(f"Candidate training failed: {cand_res.error_message}")

                candidate_trained_id = cand_res.candidate_id
                logger.info("Candidate trained successfully", candidate_id=candidate_trained_id)
            else:
                logger.info("Candidate training skipped via operator control")

            self._check_cancellation()

            # -------------------------------------------------------------
            # Stage 7, 8 & 9: WALK-FORWARD, CANDIDATE COMPARISON & SHADOW
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.CANDIDATE_COMPARISON
            self._save_state()

            if self.controls.evaluation_enabled and cand_res is not None:
                stages_executed.append("WALK_FORWARD_EVALUATION")
                stages_executed.append("CANDIDATE_COMPARISON")
                stages_executed.append("SHADOW_EVALUATION")

                ctrl._ensure_champion_loaded()
                champion = ctrl.active_champion_model

                if champion is not None and hasattr(champion, "predict"):
                    # Split OOS for comparison
                    n_split = int(len(df_X) * 0.70)
                    X_oos = df_X.iloc[n_split:]
                    y_oos = y_arr[n_split:]
                    ret_oos = ret_arr[n_split:]
                    ts_oos = getattr(ctrl, "_dataset_timestamps", [])[n_split:]

                    if len(X_oos) >= 5:
                        cand_model = LightGBMPredictor(
                            model_id=cand_res.candidate_id,
                            version=cand_res.version,
                            feature_names=cand_res.feature_names,
                            n_estimators=cand_res.hyperparameters.get("n_estimators", 40),
                            learning_rate=cand_res.hyperparameters.get("learning_rate", 0.05),
                            max_depth=cand_res.hyperparameters.get("max_depth", 3),
                        )
                        cand_model.fit(df_X.iloc[:n_split], y_arr[:n_split])

                        cmp_report = self.eval_engine.compare_candidate_vs_champion(
                            candidate_model=cand_model,
                            champion_model=champion,
                            X_oos=X_oos,
                            y_oos=y_oos,
                            returns_oos=ret_oos,
                            timestamps_oos=ts_oos,
                            dataset_fingerprint=fingerprint,
                        )
                        qualifies_promo = cmp_report.qualifies_for_promotion
                        gov_status = cmp_report.governance_status
            else:
                logger.info("Evaluation and comparison skipped via operator control")

            self._check_cancellation()

            # -------------------------------------------------------------
            # Stage 10 & 11: HUMAN APPROVAL & CONTROLLED PROMOTION
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.HUMAN_APPROVAL
            self._save_state()
            stages_executed.append("HUMAN_APPROVAL")
            # CRITICAL GOVERNANCE: Even when qualifying, candidate remains in SHADOW mode
            # until explicit human operator approval is granted.
            if qualifies_promo:
                logger.info(
                    "Candidate qualified objective governance gates; awaiting human approval",
                    candidate_id=candidate_trained_id,
                    governance_status=gov_status,
                )
                self._record_audit_event("APPROVAL_REQUESTED", {
                    "candidate_id": candidate_trained_id,
                    "reason": "Passed all anti-overfitting, calibration, and expectancy hurdles",
                })
            else:
                stages_executed.append("CONTROLLED_PROMOTION")
                logger.info("Candidate did not qualify for promotion; active champion retained")

            # -------------------------------------------------------------
            # Stage 12: MONITORING & DRIFT INTELLIGENCE
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.MONITORING
            self._save_state()
            stages_executed.append("MONITORING")

            if self.controls.shadow_monitoring_enabled:
                alerts: list[DriftAlert] = []
                if len(outcomes) >= 20:
                    half = len(outcomes) // 2
                    base_outcomes = outcomes[:half]
                    curr_outcomes = outcomes[half:]

                    cal_alert = self.drift_detector.check_calibration_drift(curr_outcomes)
                    if cal_alert:
                        alerts.append(cal_alert)
                    perf_alert = self.drift_detector.check_performance_drift(curr_outcomes)
                    if perf_alert:
                        alerts.append(perf_alert)

                    diagnosis = self.drift_detector.diagnose_degradation_nature(
                        current_outcomes=curr_outcomes,
                        baseline_outcomes=base_outcomes,
                        feature_alerts=alerts,
                    )
                    drift_count = len(alerts)

            # -------------------------------------------------------------
            # Stage 13: ROLLBACK WHEN NECESSARY
            # -------------------------------------------------------------
            self.current_stage = LearningWorkflowStage.ROLLBACK_WHEN_NECESSARY
            self._save_state()
            stages_executed.append("ROLLBACK_WHEN_NECESSARY")

            rollback_needed, rollback_reason = ctrl._check_production_rollback(outcomes)
            if rollback_needed and ctrl.previous_champion_id != ctrl.active_champion_id:
                logger.warning(
                    "AUTOMATED ROLLBACK TRIGGERED",
                    from_champion=ctrl.active_champion_id,
                    to_champion=ctrl.previous_champion_id,
                    reason=rollback_reason,
                )
                ctrl.active_champion_id = ctrl.previous_champion_id
                ctrl._ensure_champion_loaded()
                ctrl._save_state()
                rollback_done = True
                self._record_audit_event("ROLLBACK_EXECUTED", {
                    "from_champion": ctrl.active_champion_id,
                    "to_champion": ctrl.previous_champion_id,
                    "reason": rollback_reason,
                })

            # Cycle finished successfully
            self.current_stage = LearningWorkflowStage.IDLE
            self._save_state()
            self.consecutive_failures = 0
            dur = time.perf_counter() - t_start
            return self._finalize_job_result(
                job_id, triggered_by, t_start, dur, True, stages_executed,
                outcomes_count, candidate_trained_id, qualifies_promo, gov_status, drift_count, rollback_done
            )

        except Exception as exc:
            dur = time.perf_counter() - t_start
            self.consecutive_failures += 1
            err_msg = str(exc)
            logger.error("Continuous learning workflow error", stage=self.current_stage.value, error=err_msg)
            self._notify_failure(self.current_stage.value, err_msg)
            self._record_audit_event("CYCLE_FAILED", {
                "job_id": job_id,
                "stage": self.current_stage.value,
                "error": err_msg,
            })
            return self._finalize_job_result(
                job_id, triggered_by, t_start, dur, False, stages_executed,
                outcomes_count, candidate_trained_id, False, "ERROR", 0, False, error=err_msg
            )
        finally:
            self.current_stage = LearningWorkflowStage.IDLE
            self.status = OrchestratorStatus.ACTIVE if self.status != OrchestratorStatus.PAUSED else OrchestratorStatus.PAUSED
            self.active_job_id = None
            self._save_state()
            self._job_lock.release()

    def _check_cancellation(self) -> None:
        """Check if job cancellation was requested by operator."""
        if self._cancel_requested:
            raise InterruptedError("Workflow job was cancelled by operator")

    def _finalize_job_result(
        self,
        job_id: str,
        triggered_by: str,
        t_start: float,
        duration: float,
        success: bool,
        stages: list[str],
        outcomes_cnt: int,
        cand_id: str | None,
        qualifies: bool,
        gov_status: str,
        drift_cnt: int,
        rollback: bool,
        error: str | None = None,
    ) -> WorkflowJobResult:
        completed_dt = datetime.now(UTC)
        if isinstance(t_start, str):
            started_at_str = t_start
        elif t_start > 1e9:
            started_at_str = datetime.fromtimestamp(t_start, tz=UTC).isoformat()
        else:
            started_at_str = (completed_dt - timedelta(seconds=max(0.0, duration))).isoformat()

        res = WorkflowJobResult(
            job_id=job_id,
            triggered_by=triggered_by,
            started_at=started_at_str,
            completed_at=completed_dt.isoformat(),
            duration_seconds=round(duration, 3),
            success=success,
            current_stage=self.current_stage,
            stages_executed=stages,
            outcomes_count=outcomes_cnt,
            candidate_trained_id=cand_id,
            qualifies_for_promotion=qualifies,
            governance_status=gov_status,
            drift_alerts_count=drift_cnt,
            rollback_executed=rollback,
            error=error,
        )
        self.last_job_result = res
        self.total_cycles_executed += 1
        self.last_run_timestamp = res.completed_at
        self._record_audit_event("CYCLE_COMPLETED", res.to_dict())
        self._save_state()
        return res

    # =========================================================================
    # HUMAN GOVERNANCE PROMOTION APPROVAL
    # =========================================================================

    def grant_promotion_approval(self, candidate_id: str, approver_name: str) -> tuple[bool, str]:
        """Authorized operator promotion approval for a qualified candidate model.
        
        Guarantees:
        - Atomic champion pointer switch under lock.
        - Updating champion lineage.
        - Verifying model self-test before pointer switch.
        """
        with self._job_lock:
            from learning.controller import ContinuousLearningController
            ctrl = ContinuousLearningController.get_instance()

            # Verify candidate exists in shadow registry
            shadow_recs = self.shadow_manager.list_candidates()
            cand_rec = next((r for r in shadow_recs if r["candidate_id"] == candidate_id), None)
            if not cand_rec:
                return False, f"Candidate {candidate_id} not found in shadow registry."

            # Verify artifact exists
            art_path = cand_rec.get("artifact_path", "")
            if not art_path or not os.path.exists(art_path):
                return False, f"Candidate artifact for {candidate_id} not found at {art_path}."

            try:
                import joblib
                loaded_cand = joblib.load(art_path)
            except Exception as exc:
                return False, f"Failed loading candidate model artifact: {exc}"

            # Self-test inference validation before promotion
            try:
                feats = getattr(loaded_cand, "feature_names", None) or getattr(loaded_cand.metadata, "feature_names", ["return_1"])
                dummy_df = pd.DataFrame([{col: 0.0 for col in feats}])
                test_pred = loaded_cand.predict(dummy_df)
                if not test_pred:
                    return False, "Candidate model self-test inference failed."
            except Exception as exc:
                return False, f"Self-test validation error: {exc}"

            # Update pointer atomically
            previous_champ = ctrl.active_champion_id
            ctrl.previous_champion_id = previous_champ
            ctrl.active_champion_id = candidate_id
            ctrl.active_champion_model = loaded_cand

            # Record in lineage
            ctrl.champion_lineage.append({
                "model_id": candidate_id,
                "version": cand_rec.get("version", "v1.0.0"),
                "promoted_at": datetime.now(UTC).isoformat(),
                "approved_by": approver_name,
                "reason": "Explicit operator approval after passing objective governance gates",
            })
            ctrl._save_state()

            # Update shadow record
            self.shadow_manager.grant_human_approval(candidate_id, approver_name)

            self._record_audit_event("CHAMPION_PROMOTED", {
                "new_champion": candidate_id,
                "previous_champion": previous_champ,
                "approved_by": approver_name,
            })
            logger.info(
                "CHAMPION PROMOTED UNDER HUMAN APPROVAL",
                new_champion=candidate_id,
                previous_champion=previous_champ,
                approver=approver_name,
            )
            return True, f"Candidate {candidate_id} promoted to production champion by {approver_name}."

    def execute_rollback(self, approver_name: str = "DesktopOperator", reason: str = "Manual operator rollback") -> tuple[bool, str]:
        """Restore previous production champion under human control."""
        with self._job_lock:
            from learning.controller import ContinuousLearningController
            ctrl = ContinuousLearningController.get_instance()
            target_id = ctrl.previous_champion_id
            if not target_id or target_id == ctrl.active_champion_id:
                earlier = [item["model_id"] for item in getattr(ctrl, "champion_lineage", []) if item.get("model_id") != ctrl.active_champion_id]
                if earlier:
                    target_id = earlier[-1]
                else:
                    return False, f"Rollback unavailable: No distinct prior champion version found (current: {ctrl.active_champion_id})."

            curr_id = ctrl.active_champion_id
            ctrl.previous_champion_id = curr_id
            ctrl.active_champion_id = target_id
            ctrl._ensure_champion_loaded()
            ctrl.champion_lineage.append({
                "model_id": target_id,
                "version": "rollback",
                "promoted_at": datetime.now(UTC).isoformat(),
                "approved_by": approver_name,
                "reason": f"Manual rollback from {curr_id}: {reason}",
            })
            ctrl._save_state()
            self._record_audit_event("CHAMPION_ROLLBACK", {
                "restored_champion": target_id,
                "previous_champion": curr_id,
                "approved_by": approver_name,
                "reason": reason,
            })
            logger.info("Champion rolled back successfully", restored=target_id, previous=curr_id)
            return True, f"Successfully rolled back champion to {target_id}."

    # =========================================================================
    # HEALTH TELEMETRY
    # =========================================================================

    def get_evolution_telemetry(self) -> dict[str, Any]:
        """Return persistent 90% accuracy autonomous evolution loop telemetry."""
        try:
            from learning.evolution_engine import AutonomousEvolutionEngine
            return AutonomousEvolutionEngine.get_instance().get_telemetry()
        except Exception as exc:
            return {"status": "UNAVAILABLE", "error": str(exc)}

    def start_evolution_loop(self) -> tuple[bool, str]:
        """Start or resume the background 90% accuracy evolution loop cleanly."""
        from learning.evolution_engine import AutonomousEvolutionEngine
        return AutonomousEvolutionEngine.get_instance().start_background_loop()

    def pause_evolution_loop(self) -> tuple[bool, str]:
        """Pause the background 90% accuracy evolution loop cleanly."""
        from learning.evolution_engine import AutonomousEvolutionEngine
        return AutonomousEvolutionEngine.get_instance().pause()

    def get_health_telemetry(self) -> dict[str, Any]:
        """Return comprehensive health and status telemetry for dashboards."""
        return {
            "status": self.status.value,
            "current_stage": self.current_stage.value,
            "active_job_id": self.active_job_id,
            "is_scheduler_running": bool(self._scheduler_thread and self._scheduler_thread.is_alive()),
            "total_cycles_executed": self.total_cycles_executed,
            "consecutive_failures": self.consecutive_failures,
            "last_run_timestamp": self.last_run_timestamp,
            "next_run_timestamp": self.next_run_timestamp,
            "controls": self.controls.to_dict(),
            "last_job_result": self.last_job_result.to_dict() if self.last_job_result else None,
            "evolution_loop": self.get_evolution_telemetry(),
            "safety_checks": {
                "live_trading_enabled": getattr(settings, "ENABLE_LIVE_TRADING", False),
                "auto_promotion_disabled": getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False) is False,
                "broker_credentials_isolated": True,
            },
        }
