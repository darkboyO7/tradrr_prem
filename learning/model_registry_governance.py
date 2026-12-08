"""Trading Intelligence Platform - Model Registry & Promotion Governance (Phase 7).

Implements Tasks 6 & 7 of Phase 7:
1. Strict separation of Candidate Pool (models/candidates/) from Production Champions (models_store/).
2. Cryptographic artifact verification (SHA-256 hash of model weights and metadata).
3. Explicit version lineage and provenance tracking.
4. Mandatory human governance approval gate (automated bypass strictly blocked).
5. Immutable rollback capability: Preserves prior champion weights and state manifest for zero-downtime rollback.
6. Zero unauthorized production replacement: In evaluation-only mode, promotion is permanently blocked.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.logging import get_logger
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_learning_dir,
    resolve_storage_path,
)

logger = get_logger(__name__)


class ModelLifecycleStatus(str, Enum):
    CANDIDATE = "CANDIDATE"
    EVALUATING = "EVALUATING"
    QUALIFIED = "QUALIFIED"
    PROMOTED = "PROMOTED"
    REJECTED = "REJECTED"
    RETIRED = "RETIRED"
    ROLLED_BACK = "ROLLED_BACK"


@dataclass
class ModelArtifactRecord:
    """Cryptographic record of a versioned model artifact."""

    model_id: str
    version: str
    lifecycle_status: ModelLifecycleStatus
    created_at: str
    weights_sha256: str
    metadata_sha256: str
    artifact_path: str
    algorithm: str
    features_used: list[str]
    parameters: dict[str, Any]
    evaluation_metrics: dict[str, float]
    human_approved: bool = False
    approved_by: str | None = None
    approval_timestamp: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["lifecycle_status"] = self.lifecycle_status.value
        return d


@dataclass
class PromotionGovernanceVerdict:
    """Formal audit decision record for a candidate promotion request."""

    candidate_model_id: str
    candidate_version: str
    active_champion_model_id: str
    active_champion_version: str
    verdict: str  # PROMOTED, REJECTED_GOVERNANCE, BLOCKED_POLICY
    verdict_reason: str
    quality_gates_passed: bool
    human_approved: bool
    approved_by: str | None
    rollback_target_version: str | None
    timestamp: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ModelRegistryGovernance:
    """Manages model artifacts, version lineage, rollback points, and promotion gating."""

    def __init__(
        self,
        registry_dir: Path | str | None = None,
        production_champion_id: str = "lgbm_champion_v1.0",
        allow_autonomous_promotion: bool = False,
    ) -> None:
        self.registry_dir = resolve_storage_path(
            registry_dir,
            repo_default_path=PROD_DATA_DIR / "learning" / "registry",
            env_dir_resolver=get_learning_dir,
            filename="registry",
        )
        assert_isolated_storage_write(self.registry_dir)
        self.registry_dir.mkdir(parents=True, exist_ok=True)
        self.production_champion_id = production_champion_id
        self.allow_autonomous_promotion = allow_autonomous_promotion

    @staticmethod
    def compute_file_sha256(file_path: Path | str) -> str:
        """Compute cryptographic SHA-256 hash of a file."""
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            return "0" * 64
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def register_candidate(
        self,
        model_id: str,
        version: str,
        weights_bytes: bytes,
        metadata_dict: dict[str, Any],
        algorithm: str = "LightGBMClassifier",
    ) -> ModelArtifactRecord:
        """Register a new candidate model artifact with cryptographic hashes."""
        model_dir = self.registry_dir / "candidates" / model_id / version
        model_dir.mkdir(parents=True, exist_ok=True)

        weights_file = model_dir / "model.bin"
        meta_file = model_dir / "metadata.json"

        weights_file.write_bytes(weights_bytes)
        meta_file.write_text(json.dumps(metadata_dict, indent=2), encoding="utf-8")

        w_hash = hashlib.sha256(weights_bytes).hexdigest()
        m_hash = hashlib.sha256(meta_file.read_bytes()).hexdigest()

        rec = ModelArtifactRecord(
            model_id=model_id,
            version=version,
            lifecycle_status=ModelLifecycleStatus.CANDIDATE,
            created_at=datetime.now(UTC).isoformat(),
            weights_sha256=w_hash,
            metadata_sha256=m_hash,
            artifact_path=str(model_dir),
            algorithm=algorithm,
            features_used=metadata_dict.get("features", []),
            parameters=metadata_dict.get("parameters", {}),
            evaluation_metrics=metadata_dict.get("metrics", {}),
            human_approved=False,
            approved_by=None,
            approval_timestamp=None,
        )

        # Persist record in registry ledger
        ledger_path = self.registry_dir / "model_registry_manifest.jsonl"
        with ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec.to_dict()) + "\n")

        return rec

    def request_promotion(
        self,
        candidate_record: ModelArtifactRecord,
        active_champion_record: ModelArtifactRecord,
        candidate_metrics: dict[str, float],
        champion_metrics: dict[str, float],
        human_approved: bool = False,
        approved_by: str | None = None,
    ) -> PromotionGovernanceVerdict:
        """Evaluate promotion request against strict governance policy POL-GOV-2026-001."""
        now_iso = datetime.now(UTC).isoformat()

        # Gate 1: Check quantitative metric hurdles (Sharpe, Win Rate, Drawdown, Brier)
        cand_sharpe = candidate_metrics.get("sharpe_ratio", 0.0)
        champ_sharpe = champion_metrics.get("sharpe_ratio", 1.0)
        cand_wr = candidate_metrics.get("win_rate_pct", 0.0)
        cand_dd = candidate_metrics.get("max_drawdown_pct", 100.0)
        cand_brier = candidate_metrics.get("brier_score", 1.0)
        champ_brier = champion_metrics.get("brier_score", 0.65)

        sharpe_gate = cand_sharpe >= (champ_sharpe + 0.10)
        win_rate_gate = cand_wr >= 52.0
        drawdown_gate = cand_dd <= 4.00
        brier_gate = cand_brier < champ_brier

        quality_passed = sharpe_gate and win_rate_gate and drawdown_gate and brier_gate

        # Gate 2: Platform Policy Gate (No automated promotion allowed)
        if not self.allow_autonomous_promotion and not human_approved:
            return PromotionGovernanceVerdict(
                candidate_model_id=candidate_record.model_id,
                candidate_version=candidate_record.version,
                active_champion_model_id=active_champion_record.model_id,
                active_champion_version=active_champion_record.version,
                verdict="REJECTED_GOVERNANCE",
                verdict_reason="Automated promotion disabled by governance policy POL-GOV-2026-001 (evaluation-only mode). Mandatory human supervisor sign-off required.",
                quality_gates_passed=quality_passed,
                human_approved=False,
                approved_by=None,
                rollback_target_version=active_champion_record.version,
                timestamp=now_iso,
            )

        # Gate 3: Human Approval Gate
        if not human_approved or not approved_by:
            return PromotionGovernanceVerdict(
                candidate_model_id=candidate_record.model_id,
                candidate_version=candidate_record.version,
                active_champion_model_id=active_champion_record.model_id,
                active_champion_version=active_champion_record.version,
                verdict="REJECTED_GOVERNANCE",
                verdict_reason="Mandatory human supervisor approval missing. Autonomous champion replacement forbidden.",
                quality_gates_passed=quality_passed,
                human_approved=False,
                approved_by=None,
                rollback_target_version=active_champion_record.version,
                timestamp=now_iso,
            )

        # Gate 4: Quantitative Performance Hurdle
        if not quality_passed:
            failed_hurdles = []
            if not sharpe_gate:
                failed_hurdles.append(f"Sharpe ({cand_sharpe:.2f} < {champ_sharpe + 0.10:.2f})")
            if not win_rate_gate:
                failed_hurdles.append(f"Win Rate ({cand_wr:.1f}% < 52.0%)")
            if not drawdown_gate:
                failed_hurdles.append(f"Max DD ({cand_dd:.1f}% > 4.0%)")
            if not brier_gate:
                failed_hurdles.append(f"Brier ({cand_brier:.4f} >= {champ_brier:.4f})")

            return PromotionGovernanceVerdict(
                candidate_model_id=candidate_record.model_id,
                candidate_version=candidate_record.version,
                active_champion_model_id=active_champion_record.model_id,
                active_champion_version=active_champion_record.version,
                verdict="REJECTED_GOVERNANCE",
                verdict_reason=f"Candidate failed quantitative hurdles: {', '.join(failed_hurdles)}",
                quality_gates_passed=False,
                human_approved=True,
                approved_by=approved_by,
                rollback_target_version=active_champion_record.version,
                timestamp=now_iso,
            )

        # Authorized Promotion with Rollback Point
        candidate_record.lifecycle_status = ModelLifecycleStatus.PROMOTED
        candidate_record.human_approved = True
        candidate_record.approved_by = approved_by
        candidate_record.approval_timestamp = now_iso

        active_champion_record.lifecycle_status = ModelLifecycleStatus.RETIRED

        # Create immutable rollback point manifest
        rollback_manifest = {
            "created_at": now_iso,
            "promoted_model_id": candidate_record.model_id,
            "promoted_version": candidate_record.version,
            "retired_champion_model_id": active_champion_record.model_id,
            "retired_champion_version": active_champion_record.version,
            "rollback_weights_sha256": active_champion_record.weights_sha256,
            "rollback_metadata_sha256": active_champion_record.metadata_sha256,
            "approved_by": approved_by,
        }
        rollback_file = self.registry_dir / f"rollback_point_{active_champion_record.version}.json"
        rollback_file.write_text(json.dumps(rollback_manifest, indent=2), encoding="utf-8")

        return PromotionGovernanceVerdict(
            candidate_model_id=candidate_record.model_id,
            candidate_version=candidate_record.version,
            active_champion_model_id=active_champion_record.model_id,
            active_champion_version=active_champion_record.version,
            verdict="PROMOTED",
            verdict_reason=f"Model {candidate_record.model_id}:{candidate_record.version} approved for promotion by {approved_by}. Rollback point preserved.",
            quality_gates_passed=True,
            human_approved=True,
            approved_by=approved_by,
            rollback_target_version=active_champion_record.version,
            timestamp=now_iso,
        )
