"""Neural Model Registry & Governance Subsystem (NI-07+).

Provides versioned, cryptographically hashed, zero-pickle model artifacts,
explicit human-gated lifecycle transitions, schema compatibility enforcement,
and non-destructive rollback history without altering existing V1 champions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
import hashlib
import json
from pathlib import Path
import shutil
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from core.storage_paths import PROD_MODELS_DIR, is_subpath_of
from neural_intelligence.contracts import CLASS_MAPPING_V2_NEURAL, FEATURE_SCHEMA_V2_VERSION
from neural_intelligence.data_pipeline import DEFAULT_RESEARCH_ROOT, assert_research_path_isolated
from neural_intelligence.inference_numpy import PureNumPyNeuralModel
from neural_intelligence.preprocessing import FeaturePreprocessorV2


class NeuralModelLifecycleState(str, Enum):
    """Strict NI-07 lifecycle states matching Section 7.2."""

    EXPERIMENTAL = "EXPERIMENTAL"
    TRAINED = "TRAINED"
    VALIDATED = "VALIDATED"
    SHADOW_ELIGIBLE = "SHADOW_ELIGIBLE"
    SHADOW = "SHADOW"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    PRODUCTION_ELIGIBLE = "PRODUCTION_ELIGIBLE"
    RETIRED = "RETIRED"
    REJECTED = "REJECTED"


_ALLOWED_TRANSITIONS: dict[NeuralModelLifecycleState, frozenset[NeuralModelLifecycleState]] = {
    NeuralModelLifecycleState.EXPERIMENTAL: frozenset({NeuralModelLifecycleState.TRAINED, NeuralModelLifecycleState.REJECTED}),
    NeuralModelLifecycleState.TRAINED: frozenset({NeuralModelLifecycleState.VALIDATED, NeuralModelLifecycleState.REJECTED}),
    NeuralModelLifecycleState.VALIDATED: frozenset({NeuralModelLifecycleState.SHADOW_ELIGIBLE, NeuralModelLifecycleState.REJECTED, NeuralModelLifecycleState.RETIRED}),
    NeuralModelLifecycleState.SHADOW_ELIGIBLE: frozenset({NeuralModelLifecycleState.SHADOW, NeuralModelLifecycleState.VALIDATED, NeuralModelLifecycleState.REJECTED}),
    NeuralModelLifecycleState.SHADOW: frozenset({NeuralModelLifecycleState.REVIEW_REQUIRED, NeuralModelLifecycleState.RETIRED, NeuralModelLifecycleState.REJECTED}),
    NeuralModelLifecycleState.REVIEW_REQUIRED: frozenset({NeuralModelLifecycleState.APPROVED, NeuralModelLifecycleState.SHADOW, NeuralModelLifecycleState.REJECTED}),
    NeuralModelLifecycleState.APPROVED: frozenset({NeuralModelLifecycleState.PRODUCTION_ELIGIBLE, NeuralModelLifecycleState.RETIRED, NeuralModelLifecycleState.REJECTED}),
    NeuralModelLifecycleState.PRODUCTION_ELIGIBLE: frozenset({NeuralModelLifecycleState.RETIRED}),
    NeuralModelLifecycleState.RETIRED: frozenset(),
    NeuralModelLifecycleState.REJECTED: frozenset(),
}

_DISALLOWED_SELF_ACTORS = frozenset({"AUTO", "SELF", "MODEL", "AUTO_PROMOTE", "AUTONOMOUS_AGENT", "DAEMON", "CRON"})
_FORBIDDEN_PICKLE_EXTS = frozenset({".pkl", ".pickle", ".joblib", ".dill", ".pt", ".pth", ".bin"})


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_bundle_root_hash(component_hashes: dict[str, str], config_hash: str) -> str:
    payload = json.dumps({"components": component_hashes, "config_hash": config_hash}, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class AuditEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timestamp_utc: str
    from_state: str
    to_state: str
    actor: str
    reason: str
    evidence_ref: str = ""


class NeuralModelMetadata(BaseModel):
    """Complete immutable provenance & governance metadata matching Section 7.1."""

    model_config = ConfigDict(extra="forbid")

    model_id: str
    architecture: str
    model_version: str
    artifact_hash: str
    component_hashes: dict[str, str]
    training_dataset_id: str
    dataset_manifest_hash: str
    feature_schema_version: str = FEATURE_SCHEMA_V2_VERSION
    class_mapping_version: str = CLASS_MAPPING_V2_NEURAL
    training_period: dict[str, str]
    validation_period: dict[str, str]
    holdout_period: dict[str, str]
    framework_version: str
    hyperparameters: dict[str, Any]
    random_seeds: list[int]
    hardware: dict[str, Any]
    training_duration_seconds: float
    predictive_metrics: dict[str, Any]
    economic_metrics: dict[str, Any]
    calibration_metrics: dict[str, Any]
    latency: dict[str, Any]
    resource_consumption: dict[str, Any]
    known_limitations: list[str] = Field(default_factory=list)
    approval_state: NeuralModelLifecycleState = NeuralModelLifecycleState.TRAINED
    deployment_state: str = "INACTIVE"  # INACTIVE | SHADOW_ONLY | RETIRED
    rollback_reference: str | None = None
    audit_history: list[AuditEvent] = Field(default_factory=list)


@dataclass
class LoadedNeuralBundle:
    metadata: NeuralModelMetadata
    predictor: PureNumPyNeuralModel
    preprocessor: FeaturePreprocessorV2
    calibrator: dict[str, Any] | None
    model_dir: Path


class NeuralModelRegistry:
    """Isolated governed registry for Neural Intelligence artifacts (zero production champion override)."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        target = Path(base_dir) if base_dir is not None else (DEFAULT_RESEARCH_ROOT / "artifacts" / "registered_neural_models")
        if is_subpath_of(target, PROD_MODELS_DIR):
            raise PermissionError(
                f"ISOLATION VIOLATION: NeuralModelRegistry refuses production directory '{PROD_MODELS_DIR}'."
            )
        self.base_dir = assert_research_path_isolated(target)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_identifier(val: str, label: str) -> str:
        s = str(val).strip()
        if not s or ".." in s or "/" in s or "\\" in s or any(ord(c) < 32 for c in s):
            raise ValueError(f"Unsafe or invalid {label}: '{val}'")
        return s

    def _version_dir(self, model_id: str, model_version: str) -> Path:
        mid = self._validate_identifier(model_id, "model_id")
        ver = self._validate_identifier(model_version, "model_version")
        return self.base_dir / mid / ver

    def register_model(
        self,
        *,
        metadata_draft: dict[str, Any],
        weights_npz_path: Path | str,
        preprocessor_json_path: Path | str,
        model_config: dict[str, Any],
        calibrator_dict: dict[str, Any] | None = None,
        onnx_path: Path | str | None = None,
    ) -> NeuralModelMetadata:
        """Persist immutable SHA-256 verified zero-pickle bundle. Never overwrites existing versions."""
        mid = self._validate_identifier(metadata_draft["model_id"], "model_id")
        ver = self._validate_identifier(metadata_draft["model_version"], "model_version")
        vdir = self._version_dir(mid, ver)
        if vdir.exists():
            raise FileExistsError(f"IMMUTABLE ARTIFACT VIOLATION: '{mid}/{ver}' already exists; overwriting is disallowed.")

        if metadata_draft.get("feature_schema_version") != FEATURE_SCHEMA_V2_VERSION:
            raise ValueError(f"Incompatible feature schema version: {metadata_draft.get('feature_schema_version')}")

        w_src = Path(weights_npz_path)
        p_src = Path(preprocessor_json_path)
        if not w_src.exists() or w_src.suffix.lower() != ".npz":
            raise ValueError(f"Neural weights must be a valid .npz archive, got: {w_src}")
        if not p_src.exists() or p_src.suffix.lower() != ".json":
            raise ValueError(f"Preprocessor must be a valid .json file, got: {p_src}")

        # Verify zero pickle content before persisting
        with np.load(w_src, allow_pickle=False) as chk:
            _ = list(chk.files)

        vdir.mkdir(parents=True, exist_ok=False)
        component_hashes: dict[str, str] = {}

        w_dst = vdir / "weights.npz"
        shutil.copy2(w_src, w_dst)
        component_hashes["weights.npz"] = _sha256_file(w_dst)

        p_dst = vdir / "preprocessor.json"
        shutil.copy2(p_src, p_dst)
        component_hashes["preprocessor.json"] = _sha256_file(p_dst)

        cfg_dst = vdir / "model_config.json"
        cfg_dst.write_text(json.dumps(model_config, indent=2, sort_keys=True), encoding="utf-8")
        component_hashes["model_config.json"] = _sha256_file(cfg_dst)

        if calibrator_dict is not None:
            cal_dst = vdir / "calibrator.json"
            cal_dst.write_text(json.dumps(calibrator_dict, indent=2, sort_keys=True), encoding="utf-8")
            component_hashes["calibrator.json"] = _sha256_file(cal_dst)

        if onnx_path is not None and Path(onnx_path).exists():
            onnx_src = Path(onnx_path)
            if onnx_src.suffix.lower() != ".onnx":
                raise ValueError("Auxiliary export must end in .onnx")
            onnx_dst = vdir / "model.onnx"
            shutil.copy2(onnx_src, onnx_dst)
            component_hashes["model.onnx"] = _sha256_file(onnx_dst)

        cfg_hash = component_hashes["model_config.json"]
        root_hash = _compute_bundle_root_hash(component_hashes, cfg_hash)

        full_meta = dict(metadata_draft)
        full_meta["artifact_hash"] = root_hash
        full_meta["component_hashes"] = component_hashes
        full_meta.setdefault("approval_state", NeuralModelLifecycleState.TRAINED.value)
        full_meta.setdefault("deployment_state", "INACTIVE")
        full_meta.setdefault(
            "audit_history",
            [
                AuditEvent(
                    timestamp_utc=datetime.now(UTC).isoformat(),
                    from_state="NEW",
                    to_state=str(full_meta["approval_state"]),
                    actor="registered_builder",
                    reason="Initial immutable zero-pickle registration",
                    evidence_ref=str(full_meta.get("training_dataset_id", "")),
                ).model_dump()
            ],
        )

        meta_obj = NeuralModelMetadata.model_validate(full_meta)
        (vdir / "metadata.json").write_text(meta_obj.model_dump_json(indent=2), encoding="utf-8")
        return meta_obj

    def verify_bundle_integrity(self, model_id: str, model_version: str) -> NeuralModelMetadata:
        """Fail-closed SHA-256, serialization safety, and schema verification."""
        vdir = self._version_dir(model_id, model_version)
        meta_path = vdir / "metadata.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"Neural model metadata missing at '{meta_path}'")

        # Reject forbidden pickle-bearing formats inside bundle directory
        for child in vdir.iterdir():
            if child.suffix.lower() in _FORBIDDEN_PICKLE_EXTS:
                raise PermissionError(f"UNSAFE SERIALIZATION BLOCKED: Forbidden file '{child.name}' in neural bundle.")

        meta = NeuralModelMetadata.model_validate_json(meta_path.read_text(encoding="utf-8"))
        if meta.feature_schema_version != FEATURE_SCHEMA_V2_VERSION:
            raise ValueError(f"Feature schema mismatch: '{meta.feature_schema_version}' != '{FEATURE_SCHEMA_V2_VERSION}'")
        if meta.class_mapping_version != CLASS_MAPPING_V2_NEURAL:
            raise ValueError(f"Class mapping mismatch: '{meta.class_mapping_version}' != '{CLASS_MAPPING_V2_NEURAL}'")

        for rel_name, expected_hash in meta.component_hashes.items():
            fp = (vdir / rel_name).resolve()
            if not is_subpath_of(fp, vdir) or not fp.exists():
                raise FileNotFoundError(f"Bundle missing or escaped component '{rel_name}'")
            actual_hash = _sha256_file(fp)
            if actual_hash != expected_hash:
                raise PermissionError(
                    f"ARTIFACT INTEGRITY FAILURE for '{model_id}/{model_version}/{rel_name}': "
                    f"expected SHA-256 {expected_hash}, got {actual_hash}."
                )

        expected_root = _compute_bundle_root_hash(meta.component_hashes, meta.component_hashes["model_config.json"])
        if meta.artifact_hash != expected_root:
            raise PermissionError("Root bundle SHA-256 mismatch.")
        return meta

    def transition_state(
        self,
        model_id: str,
        model_version: str,
        *,
        to_state: NeuralModelLifecycleState,
        actor: str,
        reason: str,
        evidence_ref: str = "",
        explicit_authorization: bool = False,
    ) -> NeuralModelMetadata:
        """Execute governed lifecycle state transition; blocks self-promotion & unverified approval."""
        actor_clean = str(actor).strip()
        if not actor_clean or actor_clean.upper() in _DISALLOWED_SELF_ACTORS:
            raise PermissionError(f"GOVERNANCE VIOLATION: Actor '{actor}' cannot self-promote or automatically transition models.")
        if not str(reason).strip():
            raise ValueError("Lifecycle transition requires a non-empty rationale.")

        meta = self.verify_bundle_integrity(model_id, model_version)
        cur = meta.approval_state
        if to_state not in _ALLOWED_TRANSITIONS.get(cur, frozenset()):
            raise PermissionError(f"DISALLOWED TRANSITION: '{cur.value}' -> '{to_state.value}' is prohibited.")

        if to_state in (NeuralModelLifecycleState.APPROVED, NeuralModelLifecycleState.PRODUCTION_ELIGIBLE):
            if not explicit_authorization:
                raise PermissionError(
                    f"AUTHORIZATION REQUIRED: Transition to '{to_state.value}' requires explicit_authorization=True."
                )

        if to_state == NeuralModelLifecycleState.SHADOW:
            dep_state = "SHADOW_ONLY"
        elif to_state == NeuralModelLifecycleState.RETIRED:
            dep_state = "RETIRED"
        else:
            dep_state = meta.deployment_state

        new_event = AuditEvent(
            timestamp_utc=datetime.now(UTC).isoformat(),
            from_state=cur.value,
            to_state=to_state.value,
            actor=actor_clean,
            reason=reason.strip(),
            evidence_ref=evidence_ref,
        )
        updated = meta.model_copy(
            update={
                "approval_state": to_state,
                "deployment_state": dep_state,
                "audit_history": [*meta.audit_history, new_event],
            }
        )
        vdir = self._version_dir(model_id, model_version)
        (vdir / "metadata.json").write_text(updated.model_dump_json(indent=2), encoding="utf-8")
        return updated

    def set_active_shadow_pointer(
        self,
        model_id: str,
        model_version: str,
        *,
        actor: str,
        reason: str,
    ) -> dict[str, Any]:
        """Set or roll back active shadow pointer non-destructively (retains full history)."""
        actor_clean = str(actor).strip()
        if not actor_clean or actor_clean.upper() in _DISALLOWED_SELF_ACTORS:
            raise PermissionError(f"Actor '{actor}' cannot alter registry pointers automatically.")
        meta = self.verify_bundle_integrity(model_id, model_version)
        if meta.approval_state not in (
            NeuralModelLifecycleState.SHADOW_ELIGIBLE,
            NeuralModelLifecycleState.SHADOW,
            NeuralModelLifecycleState.REVIEW_REQUIRED,
            NeuralModelLifecycleState.APPROVED,
            NeuralModelLifecycleState.PRODUCTION_ELIGIBLE,
        ):
            raise PermissionError(f"Version '{model_version}' in state '{meta.approval_state.value}' is not eligible for pointer activation.")

        mdir = self.base_dir / self._validate_identifier(model_id, "model_id")
        ptr_path = mdir / "active_pointer.json"
        prev_version = None
        if ptr_path.exists():
            prev_version = json.loads(ptr_path.read_text(encoding="utf-8")).get("active_version")

        entry = {
            "model_id": model_id,
            "active_version": model_version,
            "previous_version": prev_version,
            "artifact_hash": meta.artifact_hash,
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "actor": actor_clean,
            "reason": reason.strip(),
        }
        ptr_path.write_text(json.dumps(entry, indent=2), encoding="utf-8")
        with (mdir / "pointer_history.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        return entry

    def load_safe_predictor(self, model_id: str, model_version: str) -> LoadedNeuralBundle:
        """Verify hashes & schema then instantiate pure-NumPy predictor and preprocessor."""
        meta = self.verify_bundle_integrity(model_id, model_version)
        vdir = self._version_dir(model_id, model_version)
        cfg = json.loads((vdir / "model_config.json").read_text(encoding="utf-8"))
        prep = FeaturePreprocessorV2.load_json(vdir / "preprocessor.json")
        if prep.schema_version != FEATURE_SCHEMA_V2_VERSION:
            raise ValueError(f"Preprocessor schema mismatch: {prep.schema_version}")

        cal_path = vdir / "calibrator.json"
        cal = json.loads(cal_path.read_text(encoding="utf-8")) if cal_path.exists() else None
        predictor = PureNumPyNeuralModel.from_npz(
            architecture=cfg["numpy_architecture"],
            weights_path=vdir / "weights.npz",
            config=cfg,
        )
        return LoadedNeuralBundle(metadata=meta, predictor=predictor, preprocessor=prep, calibrator=cal, model_dir=vdir)
