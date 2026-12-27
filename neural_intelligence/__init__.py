"""JARVIS Neural Intelligence Subsystem (Phase NI-02+).

Strictly versioned V2 contracts, point-in-time feature pipelines, leakage-free
chronological splitting, train-only preprocessing, governed model registry
extensions, and isolated shadow inference components.

Preserves all existing V1 JARVIS pipelines, classes, and production boundaries.
"""

from neural_intelligence.candidate_lifecycle import (
    CANDIDATE_STATUS_ELIGIBLE,
    CANDIDATE_STATUS_REJECTED_INSUFFICIENT,
    CANDIDATE_STATUS_REJECTED_NEG_EDGE,
    CANDIDATE_STATUS_REJECTED_SCHEMA,
    CANDIDATE_STATUS_RETIRED,
    FEATURE_PROVENANCE_CONTRACT_VERSION,
    assemble_chronological_splits,
    build_feature_provenance_record,
    evaluate_real_research_neural_candidate,
    get_neural_candidate_lifecycle_summary,
    prepare_eligible_neural_dataset,
    record_candidate_outcome_feedback,
    register_and_evaluate_candidate,
    retire_neural_candidate,
    rollback_neural_candidate,
    validate_feature_provenance_record,
)
from neural_intelligence.contracts import (
    CLASS_MAPPING_LEGACY_EVALUATOR,
    CLASS_MAPPING_V1_LIGHTGBM,
    CLASS_MAPPING_V2_NEURAL,
    FEATURES_V2_CORE_NAMES,
    FEATURES_V2_OPTIONAL_VOLUME_NAMES,
    FEATURES_V2_SPEC,
    FEATURE_SCHEMA_V2_VERSION,
    NEURAL_CONTRACT_VERSION,
    PARITY_TOLERANCES_V2,
    V1_TO_V2_COMPATIBILITY_MAP,
    ClassMappingAdapter,
    FeatureSpec,
    FeatureValidationReport,
    FeatureValidationStatus,
)
from neural_intelligence.inference_numpy import PureNumPyNeuralModel, apply_linear_calibrator
from neural_intelligence.prediction_contract import (
    AbstentionReason,
    DirectionalProbabilities,
    NeuralPredictionContractV1,
    conformal_prediction_sets,
    evaluate_abstention_gate,
    jensen_shannon_divergence_normalized,
    shannon_entropy_normalized,
)
from neural_intelligence.registry import (
    LoadedNeuralBundle,
    NeuralModelLifecycleState,
    NeuralModelMetadata,
    NeuralModelRegistry,
)
from neural_intelligence.shadow_runner import NeuralShadowRunner, observe_neural_shadow_hook

__all__ = [
    "FEATURE_SCHEMA_V2_VERSION",
    "NEURAL_CONTRACT_VERSION",
    "CLASS_MAPPING_V1_LIGHTGBM",
    "CLASS_MAPPING_LEGACY_EVALUATOR",
    "CLASS_MAPPING_V2_NEURAL",
    "FEATURES_V2_SPEC",
    "FEATURES_V2_CORE_NAMES",
    "FEATURES_V2_OPTIONAL_VOLUME_NAMES",
    "PARITY_TOLERANCES_V2",
    "V1_TO_V2_COMPATIBILITY_MAP",
    "FeatureSpec",
    "FeatureValidationStatus",
    "FeatureValidationReport",
    "ClassMappingAdapter",
    "AbstentionReason",
    "DirectionalProbabilities",
    "NeuralPredictionContractV1",
    "conformal_prediction_sets",
    "evaluate_abstention_gate",
    "jensen_shannon_divergence_normalized",
    "shannon_entropy_normalized",
    "PureNumPyNeuralModel",
    "apply_linear_calibrator",
    "NeuralModelLifecycleState",
    "NeuralModelMetadata",
    "LoadedNeuralBundle",
    "NeuralModelRegistry",
    "NeuralShadowRunner",
    "observe_neural_shadow_hook",
    "CANDIDATE_STATUS_ELIGIBLE",
    "CANDIDATE_STATUS_REJECTED_NEG_EDGE",
    "CANDIDATE_STATUS_REJECTED_SCHEMA",
    "CANDIDATE_STATUS_REJECTED_INSUFFICIENT",
    "CANDIDATE_STATUS_RETIRED",
    "FEATURE_PROVENANCE_CONTRACT_VERSION",
    "build_feature_provenance_record",
    "validate_feature_provenance_record",
    "prepare_eligible_neural_dataset",
    "assemble_chronological_splits",
    "register_and_evaluate_candidate",
    "record_candidate_outcome_feedback",
    "retire_neural_candidate",
    "rollback_neural_candidate",
    "evaluate_real_research_neural_candidate",
    "get_neural_candidate_lifecycle_summary",
]
