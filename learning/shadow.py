"""Trading Intelligence Platform - Shadow Model Management & Safe Governance.

Manages candidate models in isolated SHADOW mode.
Strict rules:
1. Candidate models are NEVER deployed directly into production.
2. The production champion remains immutable until explicit human approval is granted.
3. Automated model promotion is strictly prohibited (ENABLE_MODEL_AUTO_PROMOTION = False).
4. Full audit trail of candidate training, out-of-sample evaluation, and human sign-offs.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from core.config import settings
from core.logging import get_logger
from core.storage_paths import PROD_DATA_DIR, get_learning_dir, resolve_storage_path
from models.base import BasePredictorModel

logger = get_logger("shadow_manager")

CANDIDATES_DIR = Path(getattr(settings, "LEARNING_CANDIDATES_DIR", "models/candidates"))
SHADOW_REGISTRY_FILE = Path("data/learning/shadow_candidates.json")


class ShadowModelRecord(BaseModel):
    """Metadata record for a model operating in isolated shadow evaluation."""

    candidate_id: str
    model_name: str
    version: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    mode: str = "SHADOW"
    dataset_fingerprint: str
    hyperparameters: dict[str, Any] = Field(default_factory=dict)
    resource_usage: dict[str, Any] = Field(default_factory=dict)
    evaluation_metrics: dict[str, Any] = Field(default_factory=dict)
    governance_verdict: str = "SHADOW_MONITORING"
    human_approved: bool = False
    approved_by: str | None = None
    approval_timestamp: str | None = None
    artifact_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "model_name": self.model_name,
            "version": self.version,
            "created_at": self.created_at.isoformat(),
            "mode": self.mode,
            "dataset_fingerprint": self.dataset_fingerprint,
            "hyperparameters": self.hyperparameters,
            "resource_usage": self.resource_usage,
            "evaluation_metrics": self.evaluation_metrics,
            "governance_verdict": self.governance_verdict,
            "human_approved": self.human_approved,
            "approved_by": self.approved_by,
            "approval_timestamp": self.approval_timestamp,
            "artifact_path": self.artifact_path,
        }


class ShadowModelManager:
    """Manages candidate models in shadow execution mode."""

    _default_instance: ShadowModelManager | None = None

    def __new__(cls, candidates_dir: Path | str | None = None, registry_file: Path | str | None = None) -> ShadowModelManager:
        if candidates_dir is None and registry_file is None:
            if cls._default_instance is None:
                cls._default_instance = super().__new__(cls)
                cls._default_instance._initialized = False
            return cls._default_instance
        return super().__new__(cls)

    def __init__(
        self,
        candidates_dir: Path | str | None = None,
        registry_file: Path | str | None = None,
    ) -> None:
        if getattr(self, "_initialized", False) and candidates_dir is None and registry_file is None:
            return
        self.candidates_dir = Path(candidates_dir or CANDIDATES_DIR)
        self.registry_file = resolve_storage_path(
            registry_file,
            current_module_path=SHADOW_REGISTRY_FILE,
            repo_default_path=PROD_DATA_DIR / "learning" / "shadow_candidates.json",
            env_dir_resolver=get_learning_dir,
            filename="shadow_candidates.json",
        )
        self.candidates_dir.mkdir(parents=True, exist_ok=True)
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        self._records: dict[str, ShadowModelRecord] = {}
        self._load_registry()
        self._initialized = True

    def _load_registry(self) -> None:
        if self.registry_file.exists():
            try:
                data = json.loads(self.registry_file.read_text(encoding="utf-8"))
                for item in data:
                    rec = ShadowModelRecord(**item)
                    self._records[rec.candidate_id] = rec
            except Exception as exc:
                logger.warning("Failed loading shadow candidates registry", error=str(exc))

    def _save_registry(self) -> None:
        try:
            # Check for pytest isolation guard
            if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST"):
                if self.registry_file.resolve() == SHADOW_REGISTRY_FILE.resolve():
                    return
            payload = [r.to_dict() for r in self._records.values()]
            with open(self.registry_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except Exception as exc:
            logger.warning("Failed saving shadow candidates registry", error=str(exc))

    def register_candidate(
        self,
        candidate_model: BasePredictorModel,
        dataset_fingerprint: str,
        hyperparameters: dict[str, Any] | None = None,
        resource_usage: dict[str, Any] | None = None,
        evaluation_metrics: dict[str, Any] | None = None,
    ) -> ShadowModelRecord:
        """Register a newly trained model strictly into SHADOW mode."""
        meta = getattr(candidate_model, "metadata", None)
        cid = getattr(meta, "model_id", None) or getattr(candidate_model, "model_id", None) or f"candidate_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}"
        v = getattr(meta, "version", None) or getattr(candidate_model, "version", None) or "v1.0.0" 

        # Isolated artifact path in models/candidates/
        art_path = str(self.candidates_dir / f"{cid}.joblib")
        try:
            import joblib
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                joblib.dump(candidate_model, art_path)
        except Exception as exc:
            logger.warning("Failed saving candidate artifact to candidates dir", error=str(exc))

        record = ShadowModelRecord(
            candidate_id=cid,
            model_name=getattr(candidate_model, "model_name", "PredictorCandidate"),
            version=v,
            mode="SHADOW",
            dataset_fingerprint=dataset_fingerprint,
            hyperparameters=hyperparameters or {},
            resource_usage=resource_usage or {},
            evaluation_metrics=evaluation_metrics or {},
            governance_verdict="SHADOW_MONITORING",
            human_approved=False,
            artifact_path=art_path,
        )

        self._records[cid] = record
        self._save_registry()
        logger.info("Registered model in SHADOW mode", candidate_id=cid, version=v)
        return record

    def update_evaluation(self, candidate_id: str, metrics: dict[str, Any], verdict: str) -> None:
        """Update evaluation findings for a candidate."""
        if candidate_id in self._records:
            rec = self._records[candidate_id]
            rec.evaluation_metrics.update(metrics)
            rec.governance_verdict = verdict
            self._save_registry()

    def grant_human_approval(self, candidate_id: str, approver_name: str) -> tuple[bool, str]:
        """Record explicit human approval for a candidate model."""
        if candidate_id not in self._records:
            return False, f"Candidate {candidate_id} not found."

        rec = self._records[candidate_id]
        if rec.governance_verdict == "REJECTED":
            return False, f"Candidate {candidate_id} was rejected by governance criteria."

        rec.human_approved = True
        rec.approved_by = approver_name
        rec.approval_timestamp = datetime.now(UTC).isoformat()
        rec.governance_verdict = "APPROVED_BY_OPERATOR"
        self._save_registry()
        logger.info("Human approval recorded for candidate model", candidate_id=candidate_id, approver=approver_name)
        return True, f"Candidate {candidate_id} successfully approved by {approver_name}."

    def get_candidate(self, candidate_id: str) -> dict[str, Any] | None:
        """Retrieve record for a specific shadow candidate."""
        rec = self._records.get(candidate_id)
        return rec.to_dict() if rec else None

    def reject_candidate(self, candidate_id: str, reason: str = "Operator rejection") -> tuple[bool, str]:
        """Record explicit operator rejection for a candidate model."""
        if candidate_id not in self._records:
            return False, f"Candidate {candidate_id} not found."
        rec = self._records[candidate_id]
        rec.governance_verdict = "REJECTED"
        rec.human_approved = False
        rec.evaluation_metrics["rejection_reason"] = reason
        self._save_registry()
        logger.info("Candidate rejected by operator", candidate_id=candidate_id, reason=reason)
        return True, f"Candidate {candidate_id} successfully rejected: {reason}"

    def list_candidates(self) -> list[dict[str, Any]]:
        """Return list of all registered shadow candidates."""
        return [r.to_dict() for r in self._records.values()]
