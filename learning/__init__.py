"""Trading Intelligence Platform - Learning & Continuous Adaptation Package."""

from learning.auditor import ModelAuditor, ModelAuditReport, ModelHealthStatus
from learning.controller import (
    ContinuousLearningController,
    LearningMetricsReport,
    LearningState,
    Target99Status,
)
from learning.drift import DegradationNature, DriftAlert, DriftDetector, DriftDiagnosisReport, DriftSeverity, DriftType
from learning.evaluator import (
    CandidateComparisonReport,
    CandidateEvaluationEngine,
    ModelComprehensiveEvaluation,
    ReliabilityBinData,
    SliceMetrics,
)
from learning.governance import ModelGovernor, PromotionStatus, PromotionVerdict
from learning.loop import ContinuousLearningCoordinator, LearningCycleResult
from learning.orchestrator import (
    AutonomousLearningOrchestrator,
    FailureNotification,
    LearningWorkflowStage,
    OrchestratorControls,
    OrchestratorStatus,
    WorkflowJobResult,
)
from learning.paper_bridge import (
    ExecutionOutcomeCategory,
    PaperExecutionAnalyticsReport,
    PaperExecutionComparison,
    PaperLearningFeedbackBridge,
)
from learning.tracker import ActivePrediction, OutcomeTracker, ResolvedOutcome
from learning.trainer import (
    CandidateModelTrainer,
    CandidateTrainingResult,
    ChronologicalPartitionSplitter,
    ClassImbalanceAnalyzer,
    ClassImbalanceReport,
    PartitionEvaluator,
    RetrainingTriggerConfig,
    RetrainingTriggerEvaluation,
    RetrainingTriggerEvaluator,
    RetrainingTriggerReason,
)

__all__ = [
    "ActivePrediction",
    "ResolvedOutcome",
    "OutcomeTracker",
    "ModelHealthStatus",
    "ModelAuditReport",
    "ModelAuditor",
    "PromotionStatus",
    "PromotionVerdict",
    "ModelGovernor",
    "ContinuousLearningCoordinator",
    "ContinuousLearningController",
    "LearningCycleResult",
    "LearningState",
    "Target99Status",
    "LearningMetricsReport",
    "CandidateModelTrainer",
    "CandidateTrainingResult",
    "RetrainingTriggerConfig",
    "RetrainingTriggerEvaluation",
    "RetrainingTriggerEvaluator",
    "RetrainingTriggerReason",
    "ClassImbalanceAnalyzer",
    "ClassImbalanceReport",
    "ChronologicalPartitionSplitter",
    "PartitionEvaluator",
    "CandidateEvaluationEngine",
    "CandidateComparisonReport",
    "ModelComprehensiveEvaluation",
    "SliceMetrics",
    "ReliabilityBinData",
    "DriftDetector",
    "DriftAlert",
    "DriftType",
    "DriftSeverity",
    "DegradationNature",
    "DriftDiagnosisReport",
    "AutonomousLearningOrchestrator",
    "LearningWorkflowStage",
    "OrchestratorStatus",
    "OrchestratorControls",
    "WorkflowJobResult",
    "FailureNotification",
    "PaperLearningFeedbackBridge",
    "ExecutionOutcomeCategory",
    "PaperExecutionComparison",
    "PaperExecutionAnalyticsReport",
]

