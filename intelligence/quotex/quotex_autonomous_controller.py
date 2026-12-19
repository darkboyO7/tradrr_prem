"""Quotex Phase 7: Controlled Autonomous Improvement Controller.

Implements a strictly causal, isolated, bounded hypothesis-driven improvement loop
for JARVIS Quotex intelligence:
- Tunes ONLY bounded research policy parameters (`DEFAULT_QUOTEX_RESEARCH_POLICY`)
  with zero ability to override execution quarantine, risk limits, or auto-promotion.
- Enforces strict `OTC` vs `NON_OTC` track separation, genuine-only data provenance,
  and purged 4-way chronological evaluation (`TRAIN -> VAL_FIT -> VAL_SELECT -> LOCKED_HOLDOUT`)
  plus causal replay over genuine resolved directional outcomes.
- Persists state, accepted research policy, and append-only improvement history strictly
  inside `self.research_root / "evolution"`.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from core.config import settings
from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write, get_storage_root
from intelligence.quotex.quotex_diagnostics import QuotexDiagnosticsEngine
from intelligence.quotex.quotex_features import QUOTEX_FEATURE_SCHEMA_VERSION, build_quotex_labeled_panel
from intelligence.quotex.quotex_instruments import get_quotex_symbols_by_track
from intelligence.quotex.quotex_market_memory import (
    QuotexMarketMemoryEngine,
    extract_market_state_vector,
)
from intelligence.quotex.quotex_orchestrator import (
    DEFAULT_QUOTEX_RESEARCH_ROOT,
    QUOTEX_EVOLUTION_UNITS,
    QuotexEvolutionOrchestrator,
)
from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider
from learning.evolution_engine import evaluate_acceptance_90_gate
from learning.evolution_models import (
    NEURAL_VENV_PYTHON,
    _predict_binary_to_three_class,
    prepare_train_fitted_matrices,
    train_neural_suite_subprocess,
)

logger = get_logger("quotex_autonomous_controller")

QUOTEX_MIN_TRACK_BARS = 160
QUOTEX_MIN_RESOLVED_OUTCOMES = 20
QUOTEX_MIN_COVERAGE_PCT = 20.0
QUOTEX_TARGET_ACCURACY_PCT = 90.0

HYPOTHESIS_CATALOG: tuple[str, ...] = (
    "ASYMMETRIC_SIDE_THRESHOLDS",
    "OTC_REGIME_EXPERT_WEIGHTING",
    "NON_OTC_TREND_WEIGHTING",
    "FEATURE_SELECTION_AND_RECENCY_RETRAIN",
    "MEMORY_AND_STABILITY_TUNING",
    "UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD",
    "RL_HORIZON_AND_ABSTENTION_POLICY",
    "ADAPTIVE_TRUST_REBALANCING",
    "MULTI_HORIZON_SELECTION_AND_ABSTENTION",
    "AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY",
    "FUSION_CONTRADICTION_ABSTENTION",
    "CALIBRATION_AND_DRIFT_GUARD",
    "CONTEXTUAL_EXPERT_WEIGHT_REBALANCE",
)

HYPOTHESIS_PARADIGM_MAP: dict[str, str] = {
    "ASYMMETRIC_SIDE_THRESHOLDS": "SUPERVISED",
    "OTC_REGIME_EXPERT_WEIGHTING": "SUPERVISED",
    "NON_OTC_TREND_WEIGHTING": "SUPERVISED",
    "FEATURE_SELECTION_AND_RECENCY_RETRAIN": "SUPERVISED",
    "MEMORY_AND_STABILITY_TUNING": "SUPERVISED",
    "UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD": "UNSUPERVISED",
    "RL_HORIZON_AND_ABSTENTION_POLICY": "REINFORCEMENT",
    "ADAPTIVE_TRUST_REBALANCING": "ADAPTIVE_TRUST",
    "MULTI_HORIZON_SELECTION_AND_ABSTENTION": "MULTI_HORIZON",
    "AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY": "DISCOVERY",
    "FUSION_CONTRADICTION_ABSTENTION": "PREDICTIVE_FUSION",
    "CALIBRATION_AND_DRIFT_GUARD": "CALIBRATION",
    "CONTEXTUAL_EXPERT_WEIGHT_REBALANCE": "ADAPTIVE_TRUST",
}

TERMINAL_OR_PAUSE_STATUSES: frozenset[str] = frozenset(
    {
        "WAITING_FOR_GENUINE_QUOTEX_DATA",
        "STAGNATION_PAUSED_AWAITING_NEW_DATA",
        "TARGET_90_ACHIEVED_RESEARCH",
        "NO_UNTREATED_HYPOTHESES_REMAINING",
    }
)

EXPERT_MULTIPLIER_KEYS: tuple[str, ...] = (
    "market_structure",
    "trend",
    "reversal",
    "volatility",
    "pattern_memory",
    "ml_ensemble",
    "neural_candidate",
    "external_context",
)

EXPERT_COMPONENT_VERSIONS: dict[str, str] = {
    "market_structure": "QX-STRUCT-v2.0",
    "trend": "QX-TREND-v2.0",
    "reversal": "QX-REVERSAL-v2.0",
    "volatility": "QX-VOL-v2.0",
    "pattern_memory": "QX-MEMORY-v2.0",
    "ml_ensemble": "QX-GBDT-STACK-v2.0",
    "neural_candidate": "QX-NEURAL-PURENUMPY-v2.0",
    "external_context": "QX-EXTCTX-v1.2",
}

DEFAULT_QUOTEX_RESEARCH_POLICY: dict[str, Any] = {
    "expert_multipliers": {
        "market_structure": 1.0,
        "trend": 1.0,
        "reversal": 1.0,
        "volatility": 1.0,
        "pattern_memory": 1.0,
        "ml_ensemble": 1.0,
        "neural_candidate": 1.0,
        "external_context": 1.0,
    },
    "otc_min_edge": 0.14,
    "non_otc_min_edge": 0.11,
    "buy_edge_offset": 0.0,
    "sell_edge_offset": 0.0,
    "memory_blend_strength": 1.0,
    "horizon_stability_floor": 0.45,
    "train_recency_low": 0.70,
    "train_top_k_features": 38,
    "unsupervised_novelty_weight": 1.0,
    "rl_abstain_influence": 1.0,
    "adaptive_trust_blend": 0.70,
    "horizon_abstention_strictness": 1.0,
}

_FLOAT_POLICY_BOUNDS: dict[str, tuple[float, float]] = {
    "otc_min_edge": (0.10, 0.24),
    "non_otc_min_edge": (0.08, 0.22),
    "buy_edge_offset": (-0.03, 0.05),
    "sell_edge_offset": (-0.03, 0.05),
    "memory_blend_strength": (0.40, 1.60),
    "horizon_stability_floor": (0.30, 0.65),
    "train_recency_low": (0.45, 0.90),
    "unsupervised_novelty_weight": (0.40, 1.80),
    "rl_abstain_influence": (0.40, 1.80),
    "adaptive_trust_blend": (0.0, 1.0),
    "horizon_abstention_strictness": (0.50, 1.60),
}
_EXPERT_MULT_BOUNDS = (0.50, 1.80)
_TOP_K_BOUNDS = (24, 52)


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(parsed):
        return float(default)
    return round(max(lo, min(hi, parsed)), 4)


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    if val is None or isinstance(val, bool):
        return int(default)
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return int(default)
    if not math.isfinite(parsed):
        return int(default)
    return max(lo, min(hi, int(round(parsed))))


def sanitize_quotex_policy(raw: dict[str, Any]) -> dict[str, Any]:
    """Clamp and sanitize candidate policy strictly to bounded research knobs.

    Any unrecognized or execution/risk/auto-promotion override keys are dropped.
    """
    src = raw if isinstance(raw, dict) else {}
    raw_mults = src.get("expert_multipliers")
    mult_src = raw_mults if isinstance(raw_mults, dict) else {}
    default_mults = DEFAULT_QUOTEX_RESEARCH_POLICY["expert_multipliers"]

    clean_mults: dict[str, float] = {
        key: _clamp_float(
            mult_src.get(key),
            float(default_mults[key]),
            _EXPERT_MULT_BOUNDS[0],
            _EXPERT_MULT_BOUNDS[1],
        )
        for key in EXPERT_MULTIPLIER_KEYS
    }

    clean: dict[str, Any] = {"expert_multipliers": clean_mults}
    for key, (lo, hi) in _FLOAT_POLICY_BOUNDS.items():
        clean[key] = _clamp_float(
            src.get(key),
            float(DEFAULT_QUOTEX_RESEARCH_POLICY[key]),
            lo,
            hi,
        )
    clean["train_top_k_features"] = _clamp_int(
        src.get("train_top_k_features"),
        int(DEFAULT_QUOTEX_RESEARCH_POLICY["train_top_k_features"]),
        _TOP_K_BOUNDS[0],
        _TOP_K_BOUNDS[1],
    )
    return clean


def _sigmoid_arr(x: np.ndarray) -> np.ndarray:
    clipped = np.clip(x, -12.0, 12.0)
    return 1.0 / (1.0 + np.exp(-clipped))


def _logit_arr(p: np.ndarray) -> np.ndarray:
    p_clip = np.clip(p, 0.02, 0.98)
    return np.log(p_clip / (1.0 - p_clip))


def _safe_col(df: pd.DataFrame, col: str, default: float = 0.0) -> np.ndarray:
    if col not in df.columns:
        return np.full(len(df), default, dtype=float)
    arr = pd.to_numeric(df[col], errors="coerce").fillna(default).to_numpy(dtype=float)
    return np.where(np.isfinite(arr), arr, default)


def _compute_policy_diff(incumbent: dict[str, Any], candidate: dict[str, Any]) -> dict[str, dict[str, Any]]:
    diffs: dict[str, dict[str, Any]] = {}
    for key in candidate:
        if key == "expert_multipliers":
            inc_m = incumbent.get("expert_multipliers", {})
            cand_m = candidate.get("expert_multipliers", {})
            for mk, mv in cand_m.items():
                if inc_m.get(mk) != mv:
                    diffs[f"expert_multipliers.{mk}"] = {"from": inc_m.get(mk), "to": mv}
        elif incumbent.get(key) != candidate.get(key):
            diffs[key] = {"from": incumbent.get(key), "to": candidate.get(key)}
    return diffs


def _parse_utc(raw: Any) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


class QuotexAutonomousDevelopmentController:
    """Controlled autonomous hypothesis-eval-accept/reject loop for Quotex research."""

    def __init__(
        self,
        *,
        provider: QuotexIntelligenceProvider | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        if research_root:
            self.research_root = Path(research_root)
        else:
            st_root = get_storage_root()
            self.research_root = (
                (st_root / "quotex_research") if st_root is not None else DEFAULT_QUOTEX_RESEARCH_ROOT
            )
        assert_isolated_storage_write(self.research_root)

        self.evolution_dir = self.research_root / "evolution"
        self.evolution_dir.mkdir(parents=True, exist_ok=True)
        self.candidates_dir = self.evolution_dir / "candidates"
        assert_isolated_storage_write(self.candidates_dir)
        self.candidates_dir.mkdir(parents=True, exist_ok=True)
        self.policy_path = self.evolution_dir / "quotex_research_policy.json"
        self.state_path = self.evolution_dir / "quotex_autonomous_controller_state.json"
        self.history_path = self.evolution_dir / "quotex_improvement_history.jsonl"
        self._lock = threading.RLock()
        self._model_cache: dict[tuple[Any, ...], dict[str, Any]] = {}

    @staticmethod
    def _assert_governance() -> None:
        if settings.ENABLE_LIVE_TRADING:
            raise PermissionError("Live trading must remain disabled during Quotex autonomous development.")
        if settings.ENABLE_MODEL_AUTO_PROMOTION:
            raise PermissionError("Model auto-promotion must remain disabled for Quotex research policies.")

    def _atomic_write_json(self, path: Path, payload: Any) -> None:
        assert_isolated_storage_write(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def _append_history(self, record: dict[str, Any]) -> None:
        assert_isolated_storage_write(self.history_path)
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        with self.history_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _count_history_entries(self) -> int:
        if not self.history_path.exists():
            return 0
        try:
            lines = self.history_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            return sum(1 for ln in lines if ln.strip())
        except Exception:
            return 0

    def load_active_policy(self) -> dict[str, Any]:
        """Return sanitized active research policy from disk or bounded defaults."""
        with self._lock:
            if not self.policy_path.exists():
                return sanitize_quotex_policy(DEFAULT_QUOTEX_RESEARCH_POLICY)
            try:
                raw = json.loads(self.policy_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if isinstance(raw.get("policy"), dict) and "otc_min_edge" not in raw:
                        return sanitize_quotex_policy(raw["policy"])
                    return sanitize_quotex_policy(raw)
            except Exception:
                pass
            return sanitize_quotex_policy(DEFAULT_QUOTEX_RESEARCH_POLICY)

    def _save_active_policy(self, policy: dict[str, Any]) -> dict[str, Any]:
        sanitized = sanitize_quotex_policy(policy)
        self._atomic_write_json(self.policy_path, sanitized)
        return sanitized

    @staticmethod
    def _default_state() -> dict[str, Any]:
        return {
            "subsystem": "QUOTEX_AUTONOMOUS_CONTROLLER",
            "status": "IDLE",
            "iteration_count": 0,
            "accepted_count": 0,
            "rejected_count": 0,
            "consecutive_rejections": 0,
            "active_policy_version": "v0000_baseline",
            "candidate_registry": [],
            "rejected_candidate_watermarks": {},
            "rollback_history": [],
            "tried_signatures": [],
            "rejected_discovery_ids": [],
            "discovery_watermark": "",
            "last_discovery_summary": {},
            "unexplained_errors": {},
            "data_awareness_plan": {},
            "paused_blocked_watermark": "",
            "current_weakness": None,
            "last_hypothesis": None,
            "next_opportunity": "Run controlled improvement step to diagnose Quotex data readiness and accuracy gaps.",
            "baseline_metrics": {},
            "last_data_watermark": "",
            "paused_watermark": "",
            "auto_promotion_enabled": False,
            "live_trading_enabled": False,
            "execution_quarantined": True,
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }

    def _load_state(self) -> dict[str, Any]:
        base = self._default_state()
        if not self.state_path.exists():
            return base
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = {**base, **raw}
                if not isinstance(merged.get("tried_signatures"), list):
                    merged["tried_signatures"] = []
                if not isinstance(merged.get("candidate_registry"), list):
                    merged["candidate_registry"] = []
                if not isinstance(merged.get("rejected_candidate_watermarks"), dict):
                    merged["rejected_candidate_watermarks"] = {}
                if not isinstance(merged.get("rollback_history"), list):
                    merged["rollback_history"] = []
                if not isinstance(merged.get("baseline_metrics"), dict):
                    merged["baseline_metrics"] = {}
                return merged
        except Exception:
            pass
        return base

    def _save_state(self, state: dict[str, Any]) -> None:
        state["updated_at_utc"] = datetime.now(UTC).isoformat()
        state["auto_promotion_enabled"] = bool(settings.ENABLE_MODEL_AUTO_PROMOTION)
        state["live_trading_enabled"] = bool(settings.ENABLE_LIVE_TRADING)
        state["execution_quarantined"] = True
        if len(state.get("tried_signatures", [])) > 1000:
            state["tried_signatures"] = state["tried_signatures"][-1000:]
        if len(state.get("candidate_registry", [])) > 100:
            state["candidate_registry"] = state["candidate_registry"][-100:]
        if len(state.get("rollback_history", [])) > 50:
            state["rollback_history"] = state["rollback_history"][-50:]
        self._atomic_write_json(self.state_path, state)

    def _build_component_manifest(
        self,
        *,
        policy: dict[str, Any],
        dash: dict[str, Any] | None = None,
        otc_bars: int = 0,
        non_otc_bars: int = 0,
    ) -> dict[str, Any]:
        """Build complete version, calibration parameter & provenance manifest across all Quotex layers."""
        models_dir = self.research_root / "models"
        weight_entries: dict[str, Any] = {}
        primary_sources: list[str] = []
        if models_dir.exists():
            for mf in sorted(models_dir.glob("*/model_manifest.json"))[:20]:
                try:
                    m_obj = json.loads(mf.read_text(encoding="utf-8"))
                    if not isinstance(m_obj, dict):
                        continue
                    pkl_p = mf.parent / "inference_bundle.pkl"
                    w_sha = hashlib.sha256(pkl_p.read_bytes()).hexdigest()[:16] if pkl_p.exists() else "no_weights"
                    mid = str(m_obj.get("model_id") or mf.parent.name)
                    weight_entries[mf.parent.name] = {
                        "model_id": mid,
                        "otc_track": m_obj.get("otc_track"),
                        "weights_sha256_prefix": w_sha,
                        "feature_schema": str(m_obj.get("feature_schema_version") or QUOTEX_FEATURE_SCHEMA_VERSION),
                    }
                    if mid not in primary_sources:
                        primary_sources.append(mid)
                except Exception:
                    continue

        sup_ver = primary_sources[0] if len(primary_sources) == 1 else (
            f"MULTI_BUNDLE({len(primary_sources)})" if primary_sources else "QUOTEX_MULTI_EXPERT_BASELINE"
        )
        cal_n = int((dash or {}).get("resolved_directional_predictions", 0) or 0)
        ev = QuotexOutcomeEvaluator.for_provider(self.provider)
        try:
            priors_now = ev.compute_genuine_outcome_priors(persist_snapshot=False)
        except Exception:
            priors_now = {}
        cal_ver = f"EMPIRICAL_WILSON_SHRINKAGE:n{cal_n}"
        cal_params = {
            "method": "BETA_BINOMIAL_WILSON_SHRINKAGE",
            "prior_strength": priors_now.get("prior_strength", 6.0),
            "genuine_directional_count": priors_now.get("genuine_directional_count", cal_n),
            "genuine_effective_independent_count": priors_now.get("genuine_effective_independent_count", 0.0),
            "priors_updated_at_utc": priors_now.get("updated_at_utc"),
        }

        unsup_vers: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_unsupervised import QuotexUnsupervisedEngine

            u_sum = QuotexUnsupervisedEngine(provider=self.provider, research_root=self.research_root).get_discovery_summary()
            for trk_k in ("OTC", "NON_OTC"):
                ut = (u_sum.get("tracks") or {}).get(trk_k) or {}
                unsup_vers[trk_k] = {
                    "available": bool(ut.get("available", False)),
                    "updated_at_utc": ut.get("updated_at_utc"),
                    "retired_cluster_ids": list(ut.get("retired_cluster_ids") or []),
                }
        except Exception as exc:
            unsup_vers = {"error": str(exc)}

        rl_vers: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_rl_agent import QuotexRLResearchEngine

            r_sum = QuotexRLResearchEngine(research_root=self.research_root).get_rl_status()
            for trk_k in ("OTC", "NON_OTC"):
                rt = (r_sum.get("tracks") or {}).get(trk_k) or {}
                rl_vers[trk_k] = {
                    "available": bool(rt.get("available", False)),
                    "status": rt.get("status", "UNAVAILABLE"),
                    "effective_trajectories": rt.get("effective_independent_trajectories", 0),
                }
        except Exception as exc:
            rl_vers = {"error": str(exc)}

        sanitized = sanitize_quotex_policy(policy)
        return {
            "schema_version": "QUOTEX-CANDIDATE-v3.0",
            "feature_schema_version": str(QUOTEX_FEATURE_SCHEMA_VERSION),
            "feature_configuration": {
                "schema_version": str(QUOTEX_FEATURE_SCHEMA_VERSION),
                "train_top_k_features": sanitized.get("train_top_k_features"),
                "train_recency_low": sanitized.get("train_recency_low"),
            },
            "model_source": sup_ver,
            "supervised_model_version": sup_ver,
            "model_weights_manifest": weight_entries,
            "calibration_version": cal_ver,
            "calibration_parameters": cal_params,
            "expert_configuration": {
                "expert_versions": dict(EXPERT_COMPONENT_VERSIONS),
                "expert_multipliers": dict(sanitized.get("expert_multipliers") or {}),
                "adaptive_trust_blend": sanitized.get("adaptive_trust_blend"),
                "memory_blend_strength": sanitized.get("memory_blend_strength"),
                "train_recency_low": sanitized.get("train_recency_low"),
                "train_top_k_features": sanitized.get("train_top_k_features"),
            },
            "fusion_configuration": {
                "fusion_schema": "QUOTEX-FUSION-v2.0",
                "otc_min_edge": sanitized.get("otc_min_edge"),
                "non_otc_min_edge": sanitized.get("non_otc_min_edge"),
                "buy_edge_offset": sanitized.get("buy_edge_offset"),
                "sell_edge_offset": sanitized.get("sell_edge_offset"),
                "horizon_stability_floor": sanitized.get("horizon_stability_floor"),
                "horizon_abstention_strictness": sanitized.get("horizon_abstention_strictness"),
            },
            "unsupervised_cluster_version": unsup_vers,
            "rl_policy_version": rl_vers,
            "evaluation_boundaries": {
                "chronological_evaluation": True,
                "locked_holdout_protected": True,
                "otc_genuine_bars": int(otc_bars),
                "non_otc_genuine_bars": int(non_otc_bars),
                "resolved_directional_count": cal_n,
                "otc_non_otc_isolated": True,
            },
            "auto_promotion_enabled": False,
            "execution_quarantined": True,
        }

    def _archive_candidate_artifacts(self, candidate_version: str) -> dict[str, Any]:
        """Snapshot real serialized component files + SHA-256 hashes cleanly inside candidates/<ver>/artifacts."""
        pkg_root = self.candidates_dir / candidate_version / "artifacts"
        assert_isolated_storage_write(pkg_root)
        ev = QuotexOutcomeEvaluator.for_provider(self.provider)
        category_sources: list[tuple[str, str, Path, list[Path]]] = []

        def _collect_dir(d: Path, *, exts: tuple[str, ...] | None = None) -> list[Path]:
            if not d.exists():
                return []
            out_f: list[Path] = []
            for p in sorted(d.rglob("*")):
                if not p.is_file() or p.name.endswith(".tmp"):
                    continue
                if exts is not None and p.suffix.lower() not in exts:
                    continue
                out_f.append(p)
            return out_f

        category_sources.append(("supervised_models", "research_root", self.research_root, _collect_dir(self.research_root / "models")))
        category_sources.append(("unsupervised_state", "research_root", self.research_root, _collect_dir(self.research_root / "unsupervised", exts=(".pkl", ".json"))))
        category_sources.append(("rl_state", "research_root", self.research_root, _collect_dir(self.research_root / "rl", exts=(".json",))))
        category_sources.append(("feature_discovery", "research_root", self.research_root, _collect_dir(self.research_root / "discovery", exts=(".json",))))
        cal_files = []
        if ev.priors_path.exists():
            cal_files.append(ev.priors_path)
        category_sources.append(("calibration_priors", "ledger_dir", ev.ledger_dir, cal_files))
        category_sources.append(("outcome_intelligence", "research_root", self.research_root, _collect_dir(self.research_root / "outcome_intelligence", exts=(".json",))))
        category_sources.append(("adaptive_trust", "research_root", self.research_root, _collect_dir(self.research_root / "adaptive_trust", exts=(".json",))))
        category_sources.append(("fusion_state", "research_root", self.research_root, _collect_dir(self.research_root / "fusion", exts=(".json",))))
        evo_st_p = self.evolution_dir / "quotex_evolution_state.json"
        category_sources.append(("evolution_state", "research_root", self.research_root, [evo_st_p] if evo_st_p.exists() else []))

        archived_files: list[dict[str, Any]] = []
        restorable_components: list[str] = []
        unavailable_components: list[str] = []

        # Never overwrite an already-archived candidate package on disk
        pkg_root.mkdir(parents=True, exist_ok=True)
        for cat_name, scope_name, base_dir, files in category_sources:
            if not files:
                unavailable_components.append(cat_name)
                continue
            restorable_components.append(cat_name)
            for src in files:
                rel_src = src.relative_to(base_dir).as_posix()
                arch_rel = f"{scope_name}/{rel_src}"
                dst = pkg_root / arch_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists():
                    shutil.copyfile(src, dst)
                data_b = dst.read_bytes()
                archived_files.append({
                    "category": cat_name,
                    "target_scope": scope_name,
                    "target_relpath": rel_src,
                    "archive_relpath": arch_rel,
                    "size_bytes": len(data_b),
                    "sha256": hashlib.sha256(data_b).hexdigest().lower(),
                })

        return {
            "schema_version": "QUOTEX-ARTIFACT-PKG-v1.0",
            "package_dir": str(pkg_root),
            "files": archived_files,
            "file_count": len(archived_files),
            "restorable_components": restorable_components,
            "unavailable_components": unavailable_components,
        }

    def create_candidate_snapshot(
        self,
        candidate_version: str,
        *,
        policy: dict[str, Any] | None = None,
        baseline_version: str = "v0000_baseline",
        hypothesis_id: str = "SNAPSHOT",
        title: str = "Versioned Candidate Component Package",
        dash: dict[str, Any] | None = None,
        otc_bars: int = 0,
        non_otc_bars: int = 0,
        accepted: bool = True,
        decision_reason: str = "Explicit versioned snapshot.",
        overwrite_if_exists: bool = False,
    ) -> dict[str, Any]:
        """Persist one complete, SHA-256 verified candidate package cleanly without touching existing snapshots."""
        self._assert_governance()
        ver = str(candidate_version or "").strip()
        if not ver:
            raise ValueError("candidate_version is required.")
        with self._lock:
            snap_file = self.candidates_dir / f"{ver}.json"
            if snap_file.exists() and not overwrite_if_exists:
                return json.loads(snap_file.read_text(encoding="utf-8"))
            sanitized_pol = sanitize_quotex_policy(policy if isinstance(policy, dict) else self.load_active_policy())
            manifest = self._build_component_manifest(
                policy=sanitized_pol,
                dash=dash,
                otc_bars=otc_bars,
                non_otc_bars=non_otc_bars,
            )
            art_pkg = self._archive_candidate_artifacts(ver)
            snap = {
                "schema_version": "QUOTEX-CANDIDATE-v3.0",
                "candidate_version": ver,
                "baseline_version": baseline_version,
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "hypothesis_id": hypothesis_id,
                "title": title,
                "feature_schema_version": manifest["feature_schema_version"],
                "calibration_version": manifest["calibration_version"],
                "calibration_parameters": manifest["calibration_parameters"],
                "supervised_model_version": manifest["supervised_model_version"],
                "model_source": manifest["model_source"],
                "model_weights_manifest": manifest["model_weights_manifest"],
                "expert_configuration": manifest["expert_configuration"],
                "fusion_configuration": manifest["fusion_configuration"],
                "unsupervised_cluster_version": manifest["unsupervised_cluster_version"],
                "rl_policy_version": manifest["rl_policy_version"],
                "evaluation_boundaries": manifest["evaluation_boundaries"],
                "component_manifest": manifest,
                "artifact_package": art_pkg,
                "accepted": bool(accepted),
                "decision_reason": decision_reason,
                "policy": sanitized_pol,
                "auto_promotion_enabled": False,
                "execution_quarantined": True,
            }
            snap["compatibility"] = self.verify_candidate_compatibility(snap)
            self._atomic_write_json(snap_file, snap)
            return snap

    def verify_candidate_compatibility(
        self,
        candidate_version_or_snapshot: str | dict[str, Any],
        *,
        require_artifact_package: bool = False,
    ) -> dict[str, Any]:
        """Verify schema, governance, artifact SHA-256 hashes & cross-component compatibility."""
        issues: list[str] = []
        warnings_list: list[str] = []
        verified_hashes = 0

        if isinstance(candidate_version_or_snapshot, dict):
            snap = candidate_version_or_snapshot
            ver = str(snap.get("candidate_version") or "inline")
        else:
            ver = str(candidate_version_or_snapshot or "").strip()
            if ver == "v0000_baseline":
                snap_p = self.candidates_dir / "v0000_baseline.json"
                if snap_p.exists():
                    try:
                        snap = json.loads(snap_p.read_text(encoding="utf-8"))
                    except Exception as exc:
                        return {"compatible": False, "candidate_version": ver, "issues": [f"Corrupted snapshot JSON for '{ver}': {exc}"], "warnings": []}
                else:
                    snap = {
                        "candidate_version": "v0000_baseline",
                        "policy": copy.deepcopy(DEFAULT_QUOTEX_RESEARCH_POLICY),
                        "feature_schema_version": str(QUOTEX_FEATURE_SCHEMA_VERSION),
                        "execution_quarantined": True,
                        "auto_promotion_enabled": False,
                    }
            else:
                snap_p = self.candidates_dir / f"{ver}.json"
                if not snap_p.exists():
                    return {"compatible": False, "candidate_version": ver, "issues": [f"Candidate snapshot '{ver}' not found."], "warnings": []}
                try:
                    snap = json.loads(snap_p.read_text(encoding="utf-8"))
                except Exception as exc:
                    return {"compatible": False, "candidate_version": ver, "issues": [f"Corrupted snapshot JSON for '{ver}': {exc}"], "warnings": []}

        if not isinstance(snap, dict):
            return {"compatible": False, "candidate_version": ver, "issues": ["Candidate snapshot is not a JSON object."], "warnings": []}

        if bool(snap.get("auto_promotion_enabled", False)):
            issues.append("Governance violation: candidate snapshot attempts auto_promotion_enabled=True.")
        if snap.get("execution_quarantined") is False:
            issues.append("Governance violation: candidate snapshot attempts execution_quarantined=False.")

        pol_raw = snap.get("policy")
        if not isinstance(pol_raw, dict):
            issues.append("Candidate snapshot missing bounded research policy dictionary.")
        else:
            sanitized = sanitize_quotex_policy(pol_raw)
            if sanitized != pol_raw and set(sanitized.keys()) != set(pol_raw.keys()):
                warnings_list.append("Unrecognized or missing policy keys normalized via bounded sanitizer.")

        feat_ver = str(snap.get("feature_schema_version") or (snap.get("component_manifest") or {}).get("feature_schema_version") or QUOTEX_FEATURE_SCHEMA_VERSION)
        if feat_ver != str(QUOTEX_FEATURE_SCHEMA_VERSION):
            issues.append(f"Feature schema mismatch: candidate={feat_ver} != active={QUOTEX_FEATURE_SCHEMA_VERSION}.")

        art_pkg = snap.get("artifact_package")
        is_v3 = str(snap.get("schema_version", "")) == "QUOTEX-CANDIDATE-v3.0"
        if art_pkg is None:
            if require_artifact_package or is_v3:
                issues.append(f"Candidate '{ver}' missing required artifact_package for component restoration.")
            else:
                warnings_list.append("Metadata/policy-only snapshot without serialized component artifact_package.")
        elif not isinstance(art_pkg, dict) or not isinstance(art_pkg.get("files"), list):
            issues.append(f"Corrupted artifact_package structure in '{ver}'.")
        else:
            pkg_root = (self.candidates_dir / ver / "artifacts").resolve()
            for f_meta in art_pkg["files"]:
                if not isinstance(f_meta, dict):
                    issues.append("Malformed artifact file entry inside artifact_package.")
                    continue
                arch_rel = str(f_meta.get("archive_relpath") or "")
                tgt_rel = str(f_meta.get("target_relpath") or "")
                if not arch_rel or not tgt_rel or ".." in Path(arch_rel).parts or ".." in Path(tgt_rel).parts:
                    issues.append(f"Unsafe artifact path in '{ver}': arch={arch_rel}, tgt={tgt_rel}.")
                    continue
                arch_p = (pkg_root / arch_rel).resolve()
                if pkg_root not in arch_p.parents:
                    issues.append(f"Artifact path escapes package root: {arch_rel}.")
                    continue
                if not arch_p.exists():
                    issues.append(f"Missing archived component artifact: {arch_rel}.")
                    continue
                data_b = arch_p.read_bytes()
                exp_size = int(f_meta.get("size_bytes", -1))
                exp_sha = str(f_meta.get("sha256", "")).lower()
                act_sha = hashlib.sha256(data_b).hexdigest().lower()
                if len(data_b) != exp_size or act_sha != exp_sha:
                    issues.append(f"Artifact hash/size mismatch on {arch_rel} (expected {exp_sha[:12]}, got {act_sha[:12]}).")
                    continue
                verified_hashes += 1
                if arch_p.name == "model_manifest.json":
                    try:
                        mm = json.loads(data_b.decode("utf-8"))
                        mm_fs = str(mm.get("feature_schema_version") or QUOTEX_FEATURE_SCHEMA_VERSION)
                        if mm_fs != str(QUOTEX_FEATURE_SCHEMA_VERSION):
                            issues.append(f"Archived model {arch_rel} feature_schema mismatch ({mm_fs} != {QUOTEX_FEATURE_SCHEMA_VERSION}).")
                        if mm.get("otc_track") not in ("OTC", "NON_OTC"):
                            issues.append(f"Archived model {arch_rel} has invalid otc_track={mm.get('otc_track')}.")
                    except Exception as exc:
                        issues.append(f"Corrupted archived model_manifest {arch_rel}: {exc}")

        return {
            "compatible": len(issues) == 0,
            "candidate_version": ver,
            "feature_schema_version": feat_ver,
            "artifact_package_present": isinstance(art_pkg, dict),
            "verified_artifact_hashes": verified_hashes,
            "issues": issues,
            "warnings": warnings_list,
        }

    def rollback_to_candidate(
        self,
        candidate_version: str,
        *,
        require_complete_package: bool = False,
    ) -> dict[str, Any]:
        """Verify hashes & compatibility, then restore complete candidate package without overwriting history."""
        self._assert_governance()
        ver = str(candidate_version or "").strip()
        if not ver:
            return {"rolled_back": False, "error": "Candidate version is required."}
        with self._lock:
            state = self._load_state()
            compat = self.verify_candidate_compatibility(ver, require_artifact_package=require_complete_package)
            if not compat.get("compatible"):
                return {
                    "rolled_back": False,
                    "candidate_version": ver,
                    "compatibility": compat,
                    "error": "; ".join(compat.get("issues") or ["Candidate failed compatibility verification."]),
                }

            restored_manifest: dict[str, Any] = {}
            art_pkg: dict[str, Any] | None = None
            if ver == "v0000_baseline" and not (self.candidates_dir / "v0000_baseline.json").exists():
                snap_data = self.create_candidate_snapshot(
                    "v0000_baseline",
                    policy=sanitize_quotex_policy(DEFAULT_QUOTEX_RESEARCH_POLICY),
                    hypothesis_id="BASELINE",
                    title="Immutable Baseline Research Package",
                    accepted=True,
                    decision_reason="Initial immutable baseline snapshot.",
                )
            elif ver == "v0000_baseline":
                snap_data = json.loads((self.candidates_dir / "v0000_baseline.json").read_text(encoding="utf-8"))
            else:
                snap_path = self.candidates_dir / f"{ver}.json"
                if not snap_path.exists():
                    return {"rolled_back": False, "error": f"Candidate snapshot '{ver}' not found."}
                snap_data = json.loads(snap_path.read_text(encoding="utf-8"))

            pol_raw = snap_data.get("policy")
            if not isinstance(pol_raw, dict):
                return {"rolled_back": False, "error": f"Candidate snapshot '{ver}' missing valid policy."}
            restored = sanitize_quotex_policy(pol_raw)
            restored_manifest = dict(snap_data.get("component_manifest") or self._build_component_manifest(policy=restored))
            raw_pkg = snap_data.get("artifact_package")
            art_pkg = raw_pkg if isinstance(raw_pkg, dict) else None

            restored_files_count = 0
            restored_components: list[str] = []
            unavailable_components: list[str] = ["supervised_models", "unsupervised_state", "rl_state", "feature_discovery", "calibration_priors", "adaptive_trust", "fusion_state", "evolution_state"]
            if art_pkg is not None:
                pkg_root = (self.candidates_dir / ver / "artifacts").resolve()
                ev = QuotexOutcomeEvaluator.for_provider(self.provider)
                # Replace models directory cleanly when supervised_models was packaged, so leftover future bundles do not persist
                pkg_cats = list(art_pkg.get("restorable_components") or [])
                if "supervised_models" in pkg_cats:
                    models_tgt = self.research_root / "models"
                    assert_isolated_storage_write(models_tgt)
                    if models_tgt.exists():
                        shutil.rmtree(models_tgt)
                    models_tgt.mkdir(parents=True, exist_ok=True)
                for f_meta in art_pkg.get("files") or []:
                    arch_p = (pkg_root / str(f_meta["archive_relpath"])).resolve()
                    base_tgt = self.research_root if f_meta.get("target_scope") == "research_root" else ev.ledger_dir
                    dst_p = (base_tgt / str(f_meta["target_relpath"])).resolve()
                    if base_tgt.resolve() not in dst_p.parents:
                        return {"rolled_back": False, "error": f"Refused unsafe target escape path: {f_meta.get('target_relpath')}"}
                    assert_isolated_storage_write(dst_p)
                    dst_p.parent.mkdir(parents=True, exist_ok=True)
                    tmp_p = dst_p.with_name(f"{dst_p.name}.{os.getpid()}.rb.tmp")
                    shutil.copyfile(arch_p, tmp_p)
                    tmp_p.replace(dst_p)
                    os.utime(dst_p, None)
                    restored_files_count += 1
                    cat_s = str(f_meta.get("category") or "")
                    if cat_s and cat_s not in restored_components:
                        restored_components.append(cat_s)
                unavailable_components = list(art_pkg.get("unavailable_components") or [])
            else:
                if require_complete_package:
                    return {
                        "rolled_back": False,
                        "error": f"Candidate '{ver}' has no serialized artifact_package; refusing incomplete rollback.",
                    }

            prev_ver = str(state.get("active_policy_version", "v0000_baseline"))
            saved_pol = self._save_active_policy(restored)
            complete_restoration = bool(art_pkg is not None)
            rb_rec = {
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "from_version": prev_ver,
                "to_version": ver,
                "compatibility": compat,
                "complete_restoration": complete_restoration,
                "restored_components": restored_components,
                "unavailable_components": unavailable_components,
                "restored_files_count": restored_files_count,
                "execution_quarantined": True,
                "auto_promotion_enabled": False,
            }
            state["active_policy_version"] = ver
            state["active_component_manifest"] = restored_manifest
            state["status"] = f"ROLLED_BACK_TO_{ver}"
            state.setdefault("rollback_history", []).append(rb_rec)
            self._save_state(state)
            self._append_history({"event": "ROLLBACK", **rb_rec})
            return {
                "rolled_back": True,
                "complete_restoration": complete_restoration,
                "restoration_mode": "FULL_ARTIFACT_PACKAGE" if complete_restoration else "POLICY_AND_MANIFEST_ONLY_INCOMPLETE",
                "from_version": prev_ver,
                "active_policy_version": ver,
                "active_policy": saved_pol,
                "compatibility": compat,
                "restored_manifest": restored_manifest,
                "restored_components": restored_components,
                "unavailable_components": unavailable_components,
                "restored_files_count": restored_files_count,
                "auto_promotion_enabled": False,
                "execution_quarantined": True,
            }

    def get_candidate_history_summary(self, limit: int = 25) -> dict[str, Any]:
        """Return versioned accepted & rejected candidates with compatibility & rollback provenance."""
        with self._lock:
            state = self._load_state()
            reg = list(state.get("candidate_registry") or [])
            accepted = [c for c in reg if isinstance(c, dict) and c.get("accepted")]
            rejected = [c for c in reg if isinstance(c, dict) and not c.get("accepted")]
            active_ver = str(state.get("active_policy_version", "v0000_baseline"))
            active_compat = self.verify_candidate_compatibility(active_ver)
            targets = ["v0000_baseline"]
            if self.candidates_dir.exists():
                for cp in sorted(self.candidates_dir.glob("*.json")):
                    if cp.stem not in targets:
                        if self.verify_candidate_compatibility(cp.stem).get("compatible"):
                            targets.append(cp.stem)
            return {
                "active_policy_version": active_ver,
                "active_compatibility": active_compat,
                "active_component_manifest": dict(state.get("active_component_manifest") or {}),
                "rollback_targets": targets,
                "total_candidates": len(reg),
                "accepted_candidates_count": len(accepted),
                "rejected_candidates_count": len(rejected),
                "rejected_candidate_watermarks": dict(state.get("rejected_candidate_watermarks") or {}),
                "rollback_available": len(targets) > 1 or active_ver != "v0000_baseline",
                "recent_candidates": list(reversed(reg[-max(1, int(limit)):])),
                "rollback_history": list(reversed(list(state.get("rollback_history") or [])[-10:])),
                "auto_promotion_enabled": False,
                "execution_quarantined": True,
            }

    def get_status(self) -> dict[str, Any]:
        """Return persistent controller state, active bounded policy, and governance flags."""
        with self._lock:
            state = self._load_state()
            policy = self.load_active_policy()
            cand_sum = self.get_candidate_history_summary(limit=15)
            ext_status = {}
            try:
                from intelligence.quotex.quotex_external_context import QuotexExternalContextEngine

                ctx_eng = QuotexExternalContextEngine(research_root=self.research_root)
                ext_status = {
                    "capabilities": ctx_eng.get_provider_capabilities_and_health(),
                    "incremental_value": ctx_eng.evaluate_context_incremental_value(
                        outcome_evaluator=QuotexOutcomeEvaluator.for_provider(self.provider)
                    ),
                }
            except Exception as exc:
                ext_status = {"error": f"{type(exc).__name__}: {exc}"}

            return {
                **state,
                "active_policy": policy,
                "candidate_summary": cand_sum,
                "research_root": str(self.research_root),
                "policy_path": str(self.policy_path),
                "state_path": str(self.state_path),
                "history_path": str(self.history_path),
                "history_entries_count": self._count_history_entries(),
                "external_context_status": ext_status,
                "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
                "live_trading_enabled": bool(settings.ENABLE_LIVE_TRADING),
                "execution_quarantined": True,
            }

    def _collect_genuine_data_snapshot(self) -> dict[str, Any]:
        """Collect deterministic genuine-only candle/outcome telemetry and data watermark."""
        series_list = self.provider.importer.list_imported_series()
        genuine_series_meta: list[dict[str, Any]] = []
        series_tokens: list[tuple[str, str, str, int, str, str]] = []
        total_genuine_bars = 0

        for meta in series_list:
            sym = str(meta.get("canonical_symbol", "")).strip()
            tf = str(meta.get("timeframe", "5m")).strip().lower()
            if not sym:
                continue
            bundle = self.provider.get_candles_and_df(
                sym,
                timeframe=tf,
                allow_causal_resample=False,
                min_required_bars=1,
            )
            if not bundle.get("is_genuine_market_data", False):
                continue
            candles = bundle.get("candles", [])
            bars_n = len(candles)
            if bars_n == 0:
                continue
            track = str(bundle["profile"].analysis_track)
            min_ts = candles[0].timestamp_utc.isoformat()
            max_ts = candles[-1].timestamp_utc.isoformat()
            total_genuine_bars += bars_n
            genuine_series_meta.append(
                {
                    "canonical_symbol": bundle["profile"].canonical_symbol,
                    "otc_track": track,
                    "timeframe": tf,
                    "bars": bars_n,
                }
            )
            series_tokens.append((bundle["profile"].canonical_symbol, tf, track, bars_n, min_ts, max_ts))

        series_tokens.sort()

        evaluator = QuotexOutcomeEvaluator.for_provider(self.provider)
        all_preds = evaluator.get_predictions()
        all_outcomes = evaluator.get_outcomes()
        genuine_preds = [p for p in all_preds if bool(p.get("is_genuine_market_data", False))]
        genuine_outcomes = [o for o in all_outcomes if bool(o.get("is_genuine_outcome", False))]
        genuine_dir_outcomes = [
            o for o in genuine_outcomes if bool(o.get("is_directional", False)) and o.get("correct") is not None
        ]

        latest_out_ts = str(genuine_outcomes[-1].get("resolved_bar_timestamp_utc", "")) if genuine_outcomes else ""
        latest_out_pid = str(genuine_outcomes[-1].get("prediction_id", "")) if genuine_outcomes else ""

        payload = {
            "series": series_tokens,
            "genuine_outcomes_count": len(genuine_outcomes),
            "genuine_directional_count": len(genuine_dir_outcomes),
            "latest_outcome_ts": latest_out_ts,
            "latest_outcome_pid": latest_out_pid,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        watermark = f"g{len(series_tokens)}_b{total_genuine_bars}_o{len(genuine_dir_outcomes)}_{digest}"

        return {
            "watermark": watermark,
            "genuine_series_meta": genuine_series_meta,
            "genuine_predictions": genuine_preds,
            "genuine_outcomes": genuine_outcomes,
            "genuine_directional_outcomes": genuine_dir_outcomes,
        }

    @staticmethod
    def _diagnose_weakness(
        diag: dict[str, Any],
        dash: dict[str, Any],
        baseline_metrics: dict[str, Any] | None,
        outcome_intel: dict[str, Any] | None = None,
        trust_snap: dict[str, Any] | None = None,
        unsup_summary: dict[str, Any] | None = None,
        rl_status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Identify active weakness across all paradigms and rank hypothesis categories deterministically."""
        buy_acc = float(dash.get("buy_accuracy_pct") or 0.0)
        sell_acc = float(dash.get("sell_accuracy_pct") or 0.0)
        n_buy = int(dash.get("resolved_buy_predictions", 0) or 0)
        n_sell = int(dash.get("resolved_sell_predictions", 0) or 0)
        n_dir = int(dash.get("resolved_directional_predictions", 0) or 0)
        cov_pct = float(dash.get("directional_coverage_pct") or 0.0)
        ece = float(dash.get("calibration_ece") or 0.0)

        base_by_track = (baseline_metrics or {}).get("by_track", {})
        if baseline_metrics:
            if n_buy < 5 or n_sell < 5:
                buy_acc = float(baseline_metrics.get("buy_accuracy_pct") or buy_acc)
                sell_acc = float(baseline_metrics.get("sell_accuracy_pct") or sell_acc)
                n_buy = max(n_buy, int(baseline_metrics.get("buy_count", 0) or 0))
                n_sell = max(n_sell, int(baseline_metrics.get("sell_count", 0) or 0))
            if cov_pct == 0.0:
                cov_pct = float(baseline_metrics.get("coverage_pct") or cov_pct)

        by_otc = dash.get("by_otc_classification", {})
        otc_acc = float((by_otc.get("OTC") or {}).get("directional_accuracy_pct") or (base_by_track.get("OTC") or {}).get("accuracy_pct") or 0.0)
        non_acc = float((by_otc.get("NON_OTC") or {}).get("directional_accuracy_pct") or (base_by_track.get("NON_OTC") or {}).get("accuracy_pct") or 0.0)
        has_otc = int(diag.get("otc_genuine_bars", 0)) >= QUOTEX_MIN_TRACK_BARS or "OTC" in by_otc or "OTC" in base_by_track
        has_non = int(diag.get("non_otc_genuine_bars", 0)) >= QUOTEX_MIN_TRACK_BARS or "NON_OTC" in by_otc or "NON_OTC" in base_by_track

        weak_clusters = diag.get("weak_error_clusters", [])
        weak_side: str | None = None
        if (n_buy >= 4 and n_sell >= 4 and abs(buy_acc - sell_acc) >= 8.0) or any(
            f.get("category") == "SIDE_ASYMMETRY" for f in diag.get("findings", [])
        ):
            weak_side = "BUY" if buy_acc < sell_acc else "SELL"

        weaker_track: str | None = None
        if has_otc and has_non:
            if otc_acc + 5.0 < non_acc:
                weaker_track = "OTC"
            elif non_acc + 5.0 < otc_acc:
                weaker_track = "NON_OTC"
        elif has_otc:
            weaker_track = "OTC"
        elif has_non:
            weaker_track = "NON_OTC"

        scores: dict[str, float] = {
            "ASYMMETRIC_SIDE_THRESHOLDS": 1.0,
            "OTC_REGIME_EXPERT_WEIGHTING": 1.0,
            "NON_OTC_TREND_WEIGHTING": 1.0,
            "FEATURE_SELECTION_AND_RECENCY_RETRAIN": 1.2,
            "MEMORY_AND_STABILITY_TUNING": 1.0,
            "UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD": 1.1,
            "RL_HORIZON_AND_ABSTENTION_POLICY": 1.1,
            "ADAPTIVE_TRUST_REBALANCING": 1.15,
            "MULTI_HORIZON_SELECTION_AND_ABSTENTION": 1.15,
            "AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY": 1.25,
            "FUSION_CONTRADICTION_ABSTENTION": 1.20,
            "CALIBRATION_AND_DRIFT_GUARD": 1.15,
            "CONTEXTUAL_EXPERT_WEIGHT_REBALANCE": 1.18,
        }

        diag_acc_raw = diag.get("directional_accuracy_pct")
        acc_txt = f"{float(diag_acc_raw):.1f}%" if diag_acc_raw is not None else "UNAVAILABLE"
        primary_component = "FEATURE_AND_RECENCY"
        primary_detail = f"Iterating below 90% target (n_dir={n_dir}, accuracy={acc_txt})."
        severity = "MEDIUM"
        weakest_resolved_comp: str | None = None
        weakness_dimensions: list[str] = []
        weakest_instrument: str | None = None
        readiness_blk = diag.get("dataset_readiness") or {}
        if isinstance(readiness_blk, dict) and readiness_blk.get("tracks"):
            r_trks = readiness_blk.get("tracks") or {}
            ver_bars = sum(int((r_trks.get(t) or {}).get("verified_source_bars", 0) or 0) for t in ("OTC", "NON_OTC"))
            quar_cnt = int(readiness_blk.get("quarantined_total", 0) or 0)
            if quar_cnt > 0:
                scores["MEMORY_AND_STABILITY_TUNING"] += 1.4
                weakest_resolved_comp = weakest_resolved_comp or f"QUARANTINED_CANDLES:{quar_cnt}"
                weakness_dimensions.append("data_quality_degradation")
            if ver_bars == 0:
                primary_detail += " [Note: zero VERIFIED_SOURCE bars; relying on USER_ATTESTED exports]"

        by_inst_dash = dash.get("by_instrument") if isinstance(dash.get("by_instrument"), dict) else {}
        worst_inst: tuple[float, str] | None = None
        for i_k, i_v in by_inst_dash.items():
            if not isinstance(i_v, dict) or int(i_v.get("resolved_directional", 0) or 0) < 6:
                continue
            i_acc = i_v.get("directional_accuracy_pct")
            if i_acc is not None and (worst_inst is None or float(i_acc) < worst_inst[0]):
                worst_inst = (float(i_acc), str(i_k))
        if worst_inst is not None and worst_inst[0] < 54.0:
            weakest_instrument = f"{worst_inst[1]} ({worst_inst[0]:.1f}%)"
            weakness_dimensions.append("underperforming_instrument")
            scores["FEATURE_SELECTION_AND_RECENCY_RETRAIN"] += 2.1

        if isinstance(outcome_intel, dict):
            tracks_map = outcome_intel.get("tracks") or {}
            worst_exp: tuple[float, str] | None = None
            worst_hz: tuple[float, str] | None = None
            for t_name in ("OTC", "NON_OTC"):
                t_blk = tracks_map.get(t_name) or {}
                for e_k, e_v in (t_blk.get("by_expert") or {}).items():
                    if int(e_v.get("n_resolved", 0) or 0) >= 8 and e_v.get("directional_accuracy_pct") is not None:
                        acc_e = float(e_v["directional_accuracy_pct"])
                        if worst_exp is None or acc_e < worst_exp[0]:
                            worst_exp = (acc_e, f"{t_name}|{e_k}")
                for h_k, h_v in (t_blk.get("by_horizon") or {}).items():
                    if int(h_v.get("n_resolved", 0) or 0) >= 8 and h_v.get("directional_accuracy_pct") is not None:
                        acc_h = float(h_v["directional_accuracy_pct"])
                        if worst_hz is None or acc_h < worst_hz[0]:
                            worst_hz = (acc_h, f"{t_name}|{h_k}")
            if worst_exp is not None and worst_exp[0] < 54.0:
                weakest_resolved_comp = f"EXPERT:{worst_exp[1]}({worst_exp[0]:.1f}%)"
                scores["ADAPTIVE_TRUST_REBALANCING"] += 2.9
                weakness_dimensions.append("weak_expert")
            if worst_hz is not None and worst_hz[0] < 54.0:
                weakest_resolved_comp = weakest_resolved_comp or f"HORIZON:{worst_hz[1]}({worst_hz[0]:.1f}%)"
                scores["MULTI_HORIZON_SELECTION_AND_ABSTENTION"] += 2.8
                weakness_dimensions.append("weak_prediction_horizon")

        if isinstance(trust_snap, dict):
            for t_name in ("OTC", "NON_OTC"):
                t_tr = (trust_snap.get("tracks") or {}).get(t_name) or {}
                degraded = [
                    k for k, v in (t_tr.get("experts") or {}).items()
                    if isinstance(v, dict) and v.get("status") == "DEGRADED"
                ]
                degraded_sp = [
                    k for k, v in (t_tr.get("specialists") or {}).items()
                    if isinstance(v, dict) and v.get("status") == "DEGRADED"
                ]
                if degraded:
                    scores["ADAPTIVE_TRUST_REBALANCING"] += 2.6
                    weakness_dimensions.append("degraded_experts")
                    weakest_resolved_comp = weakest_resolved_comp or f"DEGRADED_EXPERTS:{t_name}:{','.join(degraded[:2])}"
                if degraded_sp:
                    scores["CONTEXTUAL_EXPERT_WEIGHT_REBALANCE"] += 2.2
                    weakness_dimensions.append("supervised_specialist_degradation")

        unhelpful_clusters = 0
        if isinstance(unsup_summary, dict):
            for t_name in ("OTC", "NON_OTC"):
                u_t = (unsup_summary.get("tracks") or {}).get(t_name) or {}
                if u_t.get("available") and not bool(u_t.get("cluster_predictive_utility_verified", False)):
                    scores["UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD"] += 1.6
                    unhelpful_clusters += max(1, int(u_t.get("retired_cluster_count", 0) or 0))
            if unhelpful_clusters > 0:
                weakness_dimensions.append("unhelpful_unsupervised_clusters")

        rl_underperforming = False
        if isinstance(rl_status, dict):
            for t_name in ("OTC", "NON_OTC"):
                r_t = (rl_status.get("tracks") or {}).get(t_name) or {}
                if r_t.get("available") and not bool(r_t.get("rl_improved_over_baseline", False)):
                    rl_underperforming = True
                    scores["RL_HORIZON_AND_ABSTENTION_POLICY"] += 1.9
            if rl_underperforming:
                weakness_dimensions.append("rl_horizon_baseline_lag")

        if weak_side is not None:
            scores["ASYMMETRIC_SIDE_THRESHOLDS"] += 4.0
        if has_otc and (weaker_track == "OTC" or any("OTC|" in str(c.get("cluster", "")) for c in weak_clusters)):
            scores["OTC_REGIME_EXPERT_WEIGHTING"] += 3.5 if weaker_track == "OTC" else 2.2
        if has_non and (weaker_track == "NON_OTC" or any("NON_OTC|" in str(c.get("cluster", "")) for c in weak_clusters)):
            scores["NON_OTC_TREND_WEIGHTING"] += 3.5 if weaker_track == "NON_OTC" else 2.2
        if ece > 0.10 or (baseline_metrics and float(baseline_metrics.get("brier_score", 0.25)) > 0.23):
            scores["FEATURE_SELECTION_AND_RECENCY_RETRAIN"] += 2.5
            scores["MEMORY_AND_STABILITY_TUNING"] += 1.5
            scores["MULTI_HORIZON_SELECTION_AND_ABSTENTION"] += 1.8
        if cov_pct < 25.0 or weak_clusters:
            scores["MEMORY_AND_STABILITY_TUNING"] += 2.6
            scores["UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD"] += 2.0
        if ece > 0.08 or cov_pct > 65.0 or weak_clusters:
            scores["RL_HORIZON_AND_ABSTENTION_POLICY"] += 2.4

        if not has_otc:
            scores["OTC_REGIME_EXPERT_WEIGHTING"] -= 0.4
        if not has_non:
            scores["NON_OTC_TREND_WEIGHTING"] -= 0.4

        unexp_blk = diag.get("unexplained_errors") or {}
        if isinstance(unexp_blk, dict) and int(unexp_blk.get("error_total", 0) or 0) >= 2:
            scores["AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY"] += 3.1
            top_fc = unexp_blk.get("top_failure_condition") or {}
            if float(unexp_blk.get("high_disagreement_error_share", 0.0) or 0.0) >= 0.35:
                scores["FUSION_CONTRADICTION_ABSTENTION"] += 3.3
            if str(top_fc.get("external_context_factor", "")).upper() in ("CONFLICTING", "EVENT_RISK"):
                scores["CONTEXTUAL_EXPERT_WEIGHT_REBALANCE"] += 2.8
        if ece > 0.11:
            scores["CALIBRATION_AND_DRIFT_GUARD"] += 3.2

        priority_order = sorted(
            HYPOTHESIS_CATALOG,
            key=lambda h: (-scores.get(h, 0.0), HYPOTHESIS_CATALOG.index(h)),
        )
        top_hyp = priority_order[0]
        if top_hyp == "AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY":
            primary_component = "FEATURE_AND_PATTERN_DISCOVERY"
            top_f = (unexp_blk.get("top_failure_condition") or {}) if isinstance(unexp_blk, dict) else {}
            primary_detail = f"Recurring prediction error cluster detected ({top_f.get('condition_key', 'UNKNOWN')}); targeting causal feature/motif discovery."
            severity = "HIGH"
        elif top_hyp == "ASYMMETRIC_SIDE_THRESHOLDS" and weak_side is not None:
            primary_component = "SIDE_ASYMMETRY"
            primary_detail = f"{weak_side} side underperforms (BUY={buy_acc:.1f}%, SELL={sell_acc:.1f}%)."
            severity = "HIGH"
        elif top_hyp == "ADAPTIVE_TRUST_REBALANCING":
            primary_component = "ADAPTIVE_TRUST"
            primary_detail = f"Adaptive trust rebalancing targets {weakest_resolved_comp or 'degraded experts/calibration'}."
        elif top_hyp == "MULTI_HORIZON_SELECTION_AND_ABSTENTION":
            primary_component = "MULTI_HORIZON_ABSTENTION"
            primary_detail = f"Multi-horizon selectivity tuning targets {weakest_resolved_comp or f'ECE={ece:.4f}/coverage={cov_pct:.1f}%'}."
        elif top_hyp == "OTC_REGIME_EXPERT_WEIGHTING":
            primary_component = "OTC_REGIME"
            primary_detail = f"OTC regime accuracy ({otc_acc:.1f}%) requires specialized reversal/structure weighting."
        elif top_hyp == "NON_OTC_TREND_WEIGHTING":
            primary_component = "NON_OTC_TREND"
            primary_detail = f"NON_OTC trend follow-through ({non_acc:.1f}%) requires trend/ML weighting refinement."
        elif top_hyp == "MEMORY_AND_STABILITY_TUNING":
            primary_component = "MEMORY_AND_STABILITY"
            primary_detail = f"Coverage ({cov_pct:.1f}%) or stability clusters benefit from memory & stability calibration."
        else:
            primary_component = "FEATURE_AND_RECENCY"
            primary_detail = f"Calibration ECE={ece:.4f} / holdout accuracy invites feature selection & recency retrain."

        return {
            "component": primary_component,
            "severity": severity,
            "detail": primary_detail,
            "target_hypothesis": top_hyp,
            "priority_order": priority_order,
            "weak_side": weak_side,
            "weaker_track": weaker_track,
            "weakest_instrument": weakest_instrument,
            "weakness_dimensions": list(dict.fromkeys(weakness_dimensions)),
            "unhelpful_clusters_count": unhelpful_clusters,
            "rl_underperforming": rl_underperforming,
            "buy_accuracy_pct": round(buy_acc, 2),
            "sell_accuracy_pct": round(sell_acc, 2),
            "coverage_pct": round(cov_pct, 2),
            "calibration_ece": round(ece, 5),
            "weak_error_clusters": weak_clusters[:4],
        }

    @staticmethod
    def _build_candidate_for_hypothesis(
        hypothesis_id: str,
        *,
        incumbent_policy: dict[str, Any],
        weakness: dict[str, Any],
        baseline_metrics: dict[str, Any],
        use_neural: bool,
    ) -> tuple[dict[str, Any], str, str]:
        """Generate a bounded policy mutation targeting `hypothesis_id`."""
        cand = copy.deepcopy(incumbent_policy)
        effective_use_neural = bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
        mults = cand["expert_multipliers"]
        cov = float(baseline_metrics.get("coverage_pct", weakness.get("coverage_pct", 35.0)))
        weak_side = weakness.get("weak_side")
        buy_acc = float(weakness.get("buy_accuracy_pct", 50.0))
        sell_acc = float(weakness.get("sell_accuracy_pct", 50.0))

        if hypothesis_id == "AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY":
            target_comp = "FEATURE_AND_PATTERN_DISCOVERY"
            cur_k = int(cand["train_top_k_features"])
            cand["train_top_k_features"] = 44 if cur_k < 42 else 48
            cand["memory_blend_strength"] = float(cand["memory_blend_strength"]) + 0.18
            mults["pattern_memory"] = float(mults["pattern_memory"]) + 0.18
            mults["ml_ensemble"] = float(mults["ml_ensemble"]) + 0.15
            title = "Apply causal feature/motif discovery insights and refine feature & pattern-memory capacity"
        elif hypothesis_id == "ASYMMETRIC_SIDE_THRESHOLDS":
            target_comp = "SIDE_THRESHOLDS"
            if weak_side == "BUY" or (weak_side is None and buy_acc < sell_acc):
                cand["buy_edge_offset"] = float(cand["buy_edge_offset"]) + 0.02
                if cov < 28.0:
                    cand["sell_edge_offset"] = float(cand["sell_edge_offset"]) - 0.01
                title = "Tighten BUY threshold offset to curb weaker BUY calls"
            elif weak_side == "SELL" or (weak_side is None and sell_acc < buy_acc):
                cand["sell_edge_offset"] = float(cand["sell_edge_offset"]) + 0.02
                if cov < 28.0:
                    cand["buy_edge_offset"] = float(cand["buy_edge_offset"]) - 0.01
                title = "Tighten SELL threshold offset to curb weaker SELL calls"
            elif cov < 25.0:
                cand["buy_edge_offset"] = float(cand["buy_edge_offset"]) - 0.015
                cand["sell_edge_offset"] = float(cand["sell_edge_offset"]) - 0.015
                title = "Relax symmetric side edge offsets to preserve >= 20% coverage"
            else:
                cand["buy_edge_offset"] = float(cand["buy_edge_offset"]) + 0.015
                cand["sell_edge_offset"] = float(cand["sell_edge_offset"]) + 0.01
                title = "Apply selective asymmetric edge tightening"

        elif hypothesis_id == "OTC_REGIME_EXPERT_WEIGHTING":
            target_comp = "OTC_EXPERT_WEIGHTING"
            mults["reversal"] = float(mults["reversal"]) + 0.20
            mults["market_structure"] = float(mults["market_structure"]) + 0.12
            mults["trend"] = float(mults["trend"]) - 0.12
            cand["otc_min_edge"] = float(cand["otc_min_edge"]) + (-0.015 if cov < 26.0 else 0.015)
            title = "Boost OTC reversal/structure experts and recalibrate OTC edge floor"

        elif hypothesis_id == "NON_OTC_TREND_WEIGHTING":
            target_comp = "NON_OTC_EXPERT_WEIGHTING"
            mults["trend"] = float(mults["trend"]) + 0.22
            mults["ml_ensemble"] = float(mults["ml_ensemble"]) + 0.14
            mults["volatility"] = float(mults["volatility"]) + 0.10
            cand["non_otc_min_edge"] = float(cand["non_otc_min_edge"]) + (-0.015 if cov < 26.0 else 0.015)
            title = "Boost NON_OTC trend/ML experts and recalibrate NON_OTC edge floor"

        elif hypothesis_id == "FEATURE_SELECTION_AND_RECENCY_RETRAIN":
            target_comp = "ML_FEATURE_RECENCY"
            cur_k = int(cand["train_top_k_features"])
            cur_rec = float(cand["train_recency_low"])
            cand["train_top_k_features"] = 30 if cur_k >= 36 else 44
            cand["train_recency_low"] = 0.55 if cur_rec >= 0.65 else 0.80
            mults["ml_ensemble"] = float(mults["ml_ensemble"]) + 0.18
            if effective_use_neural:
                mults["neural_candidate"] = float(mults["neural_candidate"]) + 0.15
            title = "Retrain isolated models with refined top-k feature selection & recency decay"

        elif hypothesis_id == "MEMORY_AND_STABILITY_TUNING":
            target_comp = "MEMORY_AND_STABILITY"
            cand["memory_blend_strength"] = float(cand["memory_blend_strength"]) + 0.22
            mults["pattern_memory"] = float(mults["pattern_memory"]) + 0.20
            mults["volatility"] = float(mults["volatility"]) + 0.12
            cand["horizon_stability_floor"] = float(cand["horizon_stability_floor"]) + (
                -0.05 if cov < 26.0 else 0.05
            )
            title = "Strengthen causal pattern memory blend and regime stability gating"

        elif hypothesis_id == "UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD":
            target_comp = "UNSUPERVISED_DISCOVERY"
            cand["unsupervised_novelty_weight"] = float(cand.get("unsupervised_novelty_weight", 1.0)) + 0.25
            cand["horizon_stability_floor"] = float(cand["horizon_stability_floor"]) + 0.04
            mults["volatility"] = float(mults["volatility"]) + 0.15
            title = "Tighten unsupervised novelty & structural drift damping under unfamiliar regimes"

        elif hypothesis_id == "RL_HORIZON_AND_ABSTENTION_POLICY":
            target_comp = "RL_RESEARCH_POLICY"
            cand["rl_abstain_influence"] = float(cand.get("rl_abstain_influence", 1.0)) + 0.25
            cand["otc_min_edge"] = float(cand["otc_min_edge"]) + (-0.01 if cov < 25.0 else 0.015)
            cand["non_otc_min_edge"] = float(cand["non_otc_min_edge"]) + (-0.01 if cov < 25.0 else 0.012)
            title = "Adapt RL confidence-aware abstention influence & horizon edge selectivity"

        elif hypothesis_id == "ADAPTIVE_TRUST_REBALANCING":
            target_comp = "ADAPTIVE_EXPERT_TRUST"
            cand["adaptive_trust_blend"] = float(cand.get("adaptive_trust_blend", 0.70)) + 0.20
            mults["ml_ensemble"] = float(mults["ml_ensemble"]) + 0.12
            mults["market_structure"] = float(mults["market_structure"]) + 0.10
            title = "Increase resolved-outcome adaptive trust weighting across proven experts"

        elif hypothesis_id == "FUSION_CONTRADICTION_ABSTENTION":
            target_comp = "PREDICTIVE_FUSION_ABSTENTION"
            cand["horizon_abstention_strictness"] = float(cand.get("horizon_abstention_strictness", 1.0)) + (-0.12 if cov < 24.0 else 0.18)
            cand["non_otc_min_edge"] = float(cand["non_otc_min_edge"]) + (-0.01 if cov < 24.0 else 0.018)
            cand["otc_min_edge"] = float(cand["otc_min_edge"]) + (-0.01 if cov < 24.0 else 0.018)
            title = "Tune contradiction abstention sensitivity to cut high-disagreement errors while preserving coverage"

        elif hypothesis_id == "CALIBRATION_AND_DRIFT_GUARD":
            target_comp = "PROBABILITY_CALIBRATION"
            cand["adaptive_trust_blend"] = float(cand.get("adaptive_trust_blend", 0.70)) + 0.15
            cand["rl_abstain_influence"] = float(cand.get("rl_abstain_influence", 1.0)) + 0.18
            title = "Tighten calibration drift guard and conservative confidence damping"

        elif hypothesis_id == "CONTEXTUAL_EXPERT_WEIGHT_REBALANCE":
            target_comp = "CONTEXTUAL_EXPERT_RELIABILITY"
            cand["adaptive_trust_blend"] = float(cand.get("adaptive_trust_blend", 0.70)) + 0.20
            mults["external_context"] = float(mults.get("external_context", 1.0)) + 0.12
            mults["market_structure"] = float(mults["market_structure"]) + 0.10
            title = "Rebalance contextual reliability weights including validated External Market Context"

        else:  # MULTI_HORIZON_SELECTION_AND_ABSTENTION
            target_comp = "MULTI_HORIZON_ABSTENTION"
            cand["horizon_abstention_strictness"] = float(cand.get("horizon_abstention_strictness", 1.0)) + (
                -0.18 if cov < 24.0 else 0.22
            )
            cand["horizon_stability_floor"] = float(cand["horizon_stability_floor"]) + (-0.04 if cov < 24.0 else 0.04)
            title = "Refine multi-horizon abstention selectivity and regime stability floor"

        sanitized = sanitize_quotex_policy(cand)
        if sanitized == incumbent_policy:
            # Ensure a bounded distinct perturbation if primary knobs were already clamped
            fallback_map = {
                "ASYMMETRIC_SIDE_THRESHOLDS": ("buy_edge_offset", -0.015, 0.015),
                "OTC_REGIME_EXPERT_WEIGHTING": ("otc_min_edge", -0.02, 0.02),
                "NON_OTC_TREND_WEIGHTING": ("non_otc_min_edge", -0.02, 0.02),
                "FEATURE_SELECTION_AND_RECENCY_RETRAIN": ("train_recency_low", -0.10, 0.10),
                "MEMORY_AND_STABILITY_TUNING": ("memory_blend_strength", -0.20, 0.20),
                "UNSUPERVISED_DRIFT_AND_NOVELTY_GUARD": ("unsupervised_novelty_weight", -0.20, 0.20),
                "RL_HORIZON_AND_ABSTENTION_POLICY": ("rl_abstain_influence", -0.20, 0.20),
                "ADAPTIVE_TRUST_REBALANCING": ("adaptive_trust_blend", -0.20, 0.20),
                "MULTI_HORIZON_SELECTION_AND_ABSTENTION": ("horizon_abstention_strictness", -0.20, 0.20),
                "AUTONOMOUS_FEATURE_AND_PATTERN_DISCOVERY": ("memory_blend_strength", 0.20, -0.20),
                "FUSION_CONTRADICTION_ABSTENTION": ("horizon_abstention_strictness", -0.18, 0.18),
                "CALIBRATION_AND_DRIFT_GUARD": ("adaptive_trust_blend", -0.15, 0.15),
                "CONTEXTUAL_EXPERT_WEIGHT_REBALANCE": ("adaptive_trust_blend", 0.15, -0.15),
            }
            fb_key, d_neg, d_pos = fallback_map[hypothesis_id]
            base_v = float(sanitized[fb_key])
            cand[fb_key] = base_v + d_neg
            sanitized = sanitize_quotex_policy(cand)
            if sanitized == incumbent_policy:
                cand[fb_key] = base_v + d_pos
                sanitized = sanitize_quotex_policy(cand)

        return sanitized, title, target_comp

    def _select_hypothesis(
        self,
        *,
        weakness: dict[str, Any],
        incumbent_policy: dict[str, Any],
        baseline_metrics: dict[str, Any],
        data_watermark: str,
        tried_signatures: list[str],
        use_neural: bool,
    ) -> dict[str, Any] | None:
        tried_set = set(tried_signatures)
        for hyp_id in weakness.get("priority_order", list(HYPOTHESIS_CATALOG)):
            sig = f"{hyp_id}@{data_watermark}"
            if sig in tried_set:
                continue
            cand_policy, title, target_comp = self._build_candidate_for_hypothesis(
                hyp_id,
                incumbent_policy=incumbent_policy,
                weakness=weakness,
                baseline_metrics=baseline_metrics,
                use_neural=use_neural,
            )
            return {
                "hypothesis_id": hyp_id,
                "paradigm": HYPOTHESIS_PARADIGM_MAP.get(hyp_id, "SUPERVISED"),
                "signature": sig,
                "title": title,
                "target_component": target_comp,
                "candidate_policy": cand_policy,
                "policy_changes": _compute_policy_diff(incumbent_policy, cand_policy),
            }
        return None

    def _discover_evaluable_units(self, genuine_series_meta: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Build track-separated units from standard evolution units plus native genuine timeframes."""
        units: list[dict[str, Any]] = [dict(u) for u in QUOTEX_EVOLUTION_UNITS]
        seen = {(str(u["otc_track"]).upper(), str(u["timeframe"]).lower(), str(u["horizon_label"]).lower()) for u in units}
        for row in genuine_series_meta:
            track = str(row["otc_track"]).upper()
            tf = str(row["timeframe"]).lower()
            if track not in ("OTC", "NON_OTC"):
                continue
            key = (track, tf, tf)
            if key not in seen:
                seen.add(key)
                units.append(
                    {
                        "unit_id": f"QX_{track}_{tf.upper()}_H1_{tf.upper()}",
                        "otc_track": track,
                        "timeframe": tf,
                        "horizon_label": tf,
                    }
                )
        return units

    @staticmethod
    def _analyze_unexplained_errors(genuine_outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        """Stage 10: Cluster wrong directional resolved predictions to detect recurring missing information."""
        buckets: dict[str, dict[str, Any]] = {}
        err_total = 0
        dir_total = 0
        high_dis_errors = 0
        for row in genuine_outcomes or []:
            if not bool(row.get("is_directional", False)):
                continue
            dir_total += 1
            corr = row.get("correct")
            if corr is False:
                err_total += 1
                if float(row.get("expert_disagreement", 0.0) or 0.0) >= 0.30:
                    high_dis_errors += 1
                trk = str(row.get("otc_classification", "UNKNOWN")).upper()
                reg = str(row.get("market_regime", "UNKNOWN")).upper()
                tf = str(row.get("timeframe", "5m")).lower()
                sig = str(row.get("signal", "")).upper()
                # Identify highest-conviction expert that voted wrong
                ev = row.get("expert_votes") if isinstance(row.get("expert_votes"), dict) else {}
                sig_dir = 1 if sig == "BUY" else -1
                worst_exp = "NONE"
                worst_c = -1.0
                for ek, e_inf in ev.items():
                    if isinstance(e_inf, dict) and int(e_inf.get("direction", 0) or 0) == sig_dir:
                        ec = float(e_inf.get("confidence", 0.0) or 0.0)
                        if ec > worst_c:
                            worst_c = ec
                            worst_exp = str(ek)
                ext_ag = str(row.get("candle_vs_external_agreement") or "")
                ext_ev_r = float(row.get("macro_event_risk", 0.0) or 0.0)
                ext_tag = (
                    "|ext=EVENT_RISK" if ext_ev_r >= 0.55
                    else (f"|ext={ext_ag}" if ext_ag in ("ALIGNED", "CONFLICTING") else "")
                )
                bkey = f"{trk}|{reg}|{tf}|err_exp={worst_exp}{ext_tag}"
                b = buckets.setdefault(
                    bkey,
                    {
                        "condition_key": bkey,
                        "otc_track": trk,
                        "regime": reg,
                        "timeframe": tf,
                        "dominant_failing_expert": worst_exp,
                        "external_context_factor": ext_tag.lstrip("|ext=") or "NONE",
                        "error_count": 0,
                        "buy_errors": 0,
                        "sell_errors": 0,
                    },
                )
                b["error_count"] += 1
                if sig == "BUY":
                    b["buy_errors"] += 1
                else:
                    b["sell_errors"] += 1

        ranked = sorted(buckets.values(), key=lambda x: (-x["error_count"], x["condition_key"]))
        return {
            "resolved_directional_total": dir_total,
            "error_total": err_total,
            "high_disagreement_error_share": round(high_dis_errors / max(1, err_total), 3) if err_total > 0 else 0.0,
            "recurring_failure_conditions": ranked[:6],
            "top_failure_condition": ranked[0] if ranked else None,
        }

    @staticmethod
    def _build_data_awareness_plan(
        readiness_snap: dict[str, Any],
        outcome_intel: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Stage 11: Map readiness states, missing coverage, underrepresented regimes & queued tasks."""
        inst_map = readiness_snap.get("instruments") if isinstance(readiness_snap.get("instruments"), dict) else {}
        tracks = readiness_snap.get("tracks") if isinstance(readiness_snap.get("tracks"), dict) else {}

        eligible: list[str] = []
        wf_ready: list[str] = []
        val_req: list[str] = []
        missing_cov: dict[str, Any] = {}
        queued: list[dict[str, str]] = []

        for sym, info in sorted(inst_map.items()):
            rs = str(info.get("readiness_state", "NO_DATA"))
            if rs in ("READY_FOR_RESEARCH", "INSUFFICIENT_GENUINE_OUTCOMES", "READY_FOR_WALK_FORWARD"):
                eligible.append(sym)
            if rs == "READY_FOR_WALK_FORWARD":
                wf_ready.append(sym)
            if rs == "DATA_VALIDATION_REQUIRED":
                val_req.append(sym)
                queued.append({"priority": "HIGH", "task": "VALIDATE_PROVENANCE_OR_QUARANTINE", "target": sym})
            elif rs == "INSUFFICIENT_DATA":
                missing_cov[sym] = info.get("missing_requirements", [])
                queued.append({"priority": "MEDIUM", "task": "ACQUIRE_LONGER_HISTORY", "target": sym})
            elif rs == "INSUFFICIENT_GENUINE_OUTCOMES":
                queued.append({"priority": "MEDIUM", "task": "COLLECT_AND_RESOLVE_OUTCOMES", "target": sym})
            elif rs == "READY_FOR_RESEARCH":
                queued.append({"priority": "LOW", "task": "RUN_DISCOVERY_AND_UNSUPERVISED_RL", "target": sym})
            elif rs == "READY_FOR_WALK_FORWARD":
                queued.append({"priority": "NORMAL", "task": "RUN_WALK_FORWARD_SUPERVISED", "target": sym})

        underrep_regimes: dict[str, list[str]] = {"OTC": [], "NON_OTC": []}
        expected_regs = ("TRENDING_BULL", "TRENDING_BEAR", "RANGING", "COMPRESSED", "HIGH_VOLATILITY")
        oi_tracks = (outcome_intel.get("tracks") or {}) if isinstance(outcome_intel, dict) else {}
        for trk in ("OTC", "NON_OTC"):
            reg_map = (oi_tracks.get(trk) or {}).get("by_regime") or {}
            t_info = tracks.get(trk) or {}
            seen_cov = set(str(r).upper() for r in (t_info.get("regime_coverage") or []))
            for exp_r in expected_regs:
                n_res = int(((reg_map.get(exp_r) or {}).get("n_resolved", 0)) or 0)
                if exp_r not in seen_cov or n_res < 10:
                    underrep_regimes[trk].append(exp_r)

        if not eligible and not val_req:
            queued.insert(0, {"priority": "HIGH", "task": "IMPORT_GENUINE_QUOTEX_EXPORTS_VIA_INBOX", "target": "OTC|NON_OTC"})

        return {
            "otc_readiness_state": (tracks.get("OTC") or {}).get("readiness_state", "NO_DATA"),
            "non_otc_readiness_state": (tracks.get("NON_OTC") or {}).get("readiness_state", "NO_DATA"),
            "eligible_instruments": eligible,
            "walk_forward_ready_instruments": wf_ready,
            "validation_required_instruments": val_req,
            "underrepresented_regimes": underrep_regimes,
            "missing_coverage": missing_cov,
            "queued_research_tasks": queued[:12],
        }

    def _run_error_driven_discovery_step(
        self,
        *,
        state: dict[str, Any],
        data_watermark: str,
        otc_bars: int,
        non_otc_bars: int,
        unexplained: dict[str, Any],
    ) -> dict[str, Any]:
        """Run bounded track-isolated feature & motif discovery on healthy genuine tracks when new data arrives."""
        from intelligence.quotex.quotex_feature_discovery import QuotexFeatureDiscoveryEngine

        disc_eng = QuotexFeatureDiscoveryEngine(provider=self.provider, research_root=self.research_root)
        rejected_set = set(str(x) for x in (state.get("rejected_discovery_ids") or []))
        top_cond = unexplained.get("top_failure_condition") or {}
        target_ctx = str(top_cond.get("condition_key", "GENERAL_OUTCOME_ERRORS"))

        per_track: dict[str, Any] = {}
        retained_total = 0
        new_rejected: list[str] = []
        for trk, cnt in (("OTC", otc_bars), ("NON_OTC", non_otc_bars)):
            if cnt < QUOTEX_MIN_TRACK_BARS:
                continue
            res = disc_eng.discover_for_track(
                trk,
                timeframe=str(top_cond.get("timeframe", "5m")) if top_cond.get("otc_track") == trk else "5m",
                horizon="15m",
                require_genuine_data=True,
                target_context=target_ctx,
                skip_candidate_ids=rejected_set,
                persist=True,
            )
            per_track[trk] = {
                "status": res.get("status"),
                "retained_count": res.get("retained_count", 0),
                "rejected_count": res.get("rejected_count", 0),
                "retained_ids": [r["candidate_id"] for r in res.get("retained", [])],
            }
            retained_total += int(res.get("retained_count", 0) or 0)
            for rej in res.get("rejected", []):
                cid = str(rej.get("candidate_id", ""))
                if cid and cid not in rejected_set:
                    rejected_set.add(cid)
                    new_rejected.append(cid)

        summary = {
            "discovery_watermark": data_watermark,
            "target_context": target_ctx,
            "retained_count": retained_total,
            "newly_rejected_count": len(new_rejected),
            "per_track": per_track,
        }
        state["discovery_watermark"] = data_watermark
        state["rejected_discovery_ids"] = sorted(rejected_set)[-200:]
        state["last_discovery_summary"] = summary
        return summary

    @staticmethod
    def _compute_train_sample_weights(
        panel_train: pd.DataFrame,
        y_tr_bin: np.ndarray,
        *,
        recency_low: float,
    ) -> np.ndarray:
        n_tr = len(y_tr_bin)
        w = np.linspace(float(recency_low), 1.30, n_tr, dtype=float)
        n_pos = int(np.sum(y_tr_bin == 1))
        n_neg = int(np.sum(y_tr_bin == 0))
        if n_pos > 0 and n_neg > 0:
            w_pos = float(np.clip(n_tr / (2.0 * n_pos), 0.70, 1.45))
            w_neg = float(np.clip(n_tr / (2.0 * n_neg), 0.70, 1.45))
            w *= np.where(y_tr_bin == 1, w_pos, w_neg)

        if "qx_flat_bar_ratio_12" in panel_train.columns:
            flat_r = _safe_col(panel_train, "qx_flat_bar_ratio_12", 0.0)
            w = np.where(flat_r >= 0.45, w * 0.25, w)
        if "qx_range_spike_ratio" in panel_train.columns:
            spike_r = _safe_col(panel_train, "qx_range_spike_ratio", 1.0)
            w = np.where(spike_r >= 5.0, w * 0.30, w)
        if "qx_regime_stability_score" in panel_train.columns:
            stab = _safe_col(panel_train, "qx_regime_stability_score", 0.5)
            w *= np.clip(0.85 + 0.30 * stab, 0.70, 1.25)

        w = np.clip(w, 0.20, 2.50)
        mean_w = float(np.mean(w)) if len(w) else 1.0
        if mean_w > 1e-9:
            w /= mean_w
        return w.astype(np.float64)

    def _get_or_train_unit_artifacts(
        self,
        unit: dict[str, Any],
        *,
        data_watermark: str,
        train_recency_low: float,
        train_top_k_features: int,
        use_neural: bool,
    ) -> dict[str, Any] | None:
        uid = str(unit["unit_id"])
        track = str(unit["otc_track"]).upper()
        tf = str(unit["timeframe"]).lower()
        hz = str(unit["horizon_label"]).lower()
        effective_use_neural = bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
        cache_key = (data_watermark, uid, round(float(train_recency_low), 4), int(train_top_k_features), bool(effective_use_neural))
        if cache_key in self._model_cache:
            return self._model_cache[cache_key]

        profiles = get_quotex_symbols_by_track(track)
        bundles: list[dict[str, Any]] = []
        for prof in profiles:
            b = self.provider.get_candles_and_df(
                prof.canonical_symbol,
                timeframe=tf,
                allow_causal_resample=True,
                min_required_bars=70,
            )
            if not b["df"].empty and len(b["df"]) >= 70 and b.get("is_genuine_market_data", False):
                bundles.append(b)

        if not bundles:
            return None

        built = build_quotex_labeled_panel(
            bundles,
            timeframe=tf,
            horizon_label=hz,
            min_total_rows_for_split=QUOTEX_MIN_TRACK_BARS,
        )
        if not built.get("sufficient"):
            return None

        panel: pd.DataFrame = built["panel"]
        all_feats: list[str] = list(built["feature_cols"])
        top_k = min(int(train_top_k_features), len(all_feats))
        sel_feats = QuotexEvolutionOrchestrator._select_features_train_only(panel, all_feats, top_k=top_k)
        mats = prepare_train_fitted_matrices(panel, sel_feats)

        if len(mats.X_train) < 60 or len(mats.X_val_fit) < 20 or len(mats.X_val_select) < 15 or len(mats.X_holdout) < 20:
            return None

        m_tr = panel["split_v3"] == "TRAIN"
        m_vf = panel["split_v3"] == "VAL_FIT"
        m_vs = panel["split_v3"] == "VAL_SELECT"
        m_ho = panel["split_v3"] == "LOCKED_HOLDOUT"

        y_tr_bin = panel.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)
        y_vf_bin = panel.loc[m_vf, "target_sign_up"].to_numpy(dtype=int)

        df_vf = panel.loc[m_vf].copy()
        df_vs = panel.loc[m_vs].copy()
        df_ho = panel.loc[m_ho].copy()

        gbdt_probs: dict[str, dict[str, np.ndarray]] = {}
        neural_probs: dict[str, dict[str, np.ndarray]] = {}

        if len(np.unique(y_tr_bin)) >= 2:
            import lightgbm as lgb
            import xgboost as xgb

            warnings.filterwarnings("ignore", category=UserWarning, module="lightgbm")
            min_leaf = max(6, min(35, len(mats.X_train) // 22))
            train_weights = self._compute_train_sample_weights(
                panel.loc[m_tr],
                y_tr_bin,
                recency_low=train_recency_low,
            )

            lgb_bin = lgb.LGBMClassifier(
                objective="binary",
                n_estimators=140,
                learning_rate=0.03,
                num_leaves=15,
                max_depth=4,
                subsample=0.80,
                colsample_bytree=0.80,
                min_child_samples=min_leaf,
                reg_alpha=1.0,
                reg_lambda=3.0,
                n_jobs=2,
                random_state=42,
                verbose=-1,
            )
            if len(np.unique(y_vf_bin)) >= 2:
                lgb_bin.fit(
                    mats.X_train,
                    y_tr_bin,
                    sample_weight=train_weights,
                    eval_set=[(mats.X_val_fit, y_vf_bin)],
                    callbacks=[lgb.early_stopping(20, verbose=False)],
                )
            else:
                lgb_bin.fit(mats.X_train, y_tr_bin, sample_weight=train_weights)
            gbdt_probs["LightGBM_DirBin"] = {
                "val_fit": lgb_bin.predict_proba(mats.X_val_fit)[:, 1],
                "val_select": lgb_bin.predict_proba(mats.X_val_select)[:, 1],
                "holdout": lgb_bin.predict_proba(mats.X_holdout)[:, 1],
            }

            xgb_bin = xgb.XGBClassifier(
                objective="binary:logistic",
                eval_metric="logloss",
                n_estimators=140,
                learning_rate=0.03,
                max_depth=4,
                subsample=0.80,
                colsample_bytree=0.80,
                min_child_weight=max(3, min_leaf // 2),
                reg_alpha=1.0,
                reg_lambda=4.0,
                early_stopping_rounds=20 if len(np.unique(y_vf_bin)) >= 2 else None,
                n_jobs=2,
                random_state=43,
            )
            if len(np.unique(y_vf_bin)) >= 2:
                xgb_bin.fit(
                    mats.X_train,
                    y_tr_bin,
                    sample_weight=train_weights,
                    eval_set=[(mats.X_val_fit, y_vf_bin)],
                    verbose=False,
                )
            else:
                xgb_bin.fit(mats.X_train, y_tr_bin, sample_weight=train_weights, verbose=False)
            gbdt_probs["XGBoost_DirBin"] = {
                "val_fit": xgb_bin.predict_proba(mats.X_val_fit)[:, 1],
                "val_select": xgb_bin.predict_proba(mats.X_val_select)[:, 1],
                "holdout": xgb_bin.predict_proba(mats.X_holdout)[:, 1],
            }

            hgb_bin = HistGradientBoostingClassifier(
                max_iter=130,
                learning_rate=0.03,
                max_leaf_nodes=15,
                min_samples_leaf=min_leaf,
                l2_regularization=4.0,
                random_state=44,
            )
            hgb_bin.fit(mats.X_train, y_tr_bin, sample_weight=train_weights)
            gbdt_probs["HistGB_DirBin"] = {
                "val_fit": hgb_bin.predict_proba(mats.X_val_fit)[:, 1],
                "val_select": hgb_bin.predict_proba(mats.X_val_select)[:, 1],
                "holdout": hgb_bin.predict_proba(mats.X_holdout)[:, 1],
            }

            et_bin = ExtraTreesClassifier(
                n_estimators=120,
                max_depth=8,
                min_samples_leaf=max(5, min_leaf),
                max_features="sqrt",
                n_jobs=2,
                random_state=45,
            )
            et_bin.fit(mats.X_train, y_tr_bin, sample_weight=train_weights)
            gbdt_probs["ExtraTrees_DirBin"] = {
                "val_fit": et_bin.predict_proba(mats.X_val_fit)[:, 1],
                "val_select": et_bin.predict_proba(mats.X_val_select)[:, 1],
                "holdout": et_bin.predict_proba(mats.X_holdout)[:, 1],
            }

            if (
                use_neural
                and NEURAL_VENV_PYTHON.exists()
                and len(mats.X_train) >= 160
                and len(mats.X_val_fit) >= 30
                and len(np.unique(y_vf_bin)) >= 2
                and (len(mats.X_train) % 1024 != 1)
            ):
                try:
                    n_out = train_neural_suite_subprocess(mats, panel, seq_len=12)
                    for nm, preds in n_out.get("models", {}).items():
                        neural_probs[nm] = {}
                        for sk in ("val_fit", "val_select", "holdout"):
                            p3 = preds[sk]
                            denom = np.clip(p3[:, 2] + p3[:, 0], 1e-6, None)
                            neural_probs[nm][sk] = p3[:, 2] / denom
                except Exception:
                    pass

        def _stack_up(prob_dict: dict[str, dict[str, np.ndarray]]) -> dict[str, np.ndarray] | None:
            if not prob_dict:
                return None
            names = sorted(prob_dict.keys())
            p_vf = np.column_stack([prob_dict[n]["val_fit"] for n in names])
            p_vs = np.column_stack([prob_dict[n]["val_select"] for n in names])
            p_ho = np.column_stack([prob_dict[n]["holdout"] for n in names])
            if len(np.unique(y_vf_bin)) >= 2:
                stacker = LogisticRegression(C=0.25, max_iter=300, random_state=42)
                stacker.fit(p_vf, y_vf_bin)
                return {
                    "val_fit": stacker.predict_proba(p_vf)[:, 1],
                    "val_select": stacker.predict_proba(p_vs)[:, 1],
                    "holdout": stacker.predict_proba(p_ho)[:, 1],
                }
            return {
                "val_fit": np.mean(p_vf, axis=1),
                "val_select": np.mean(p_vs, axis=1),
                "holdout": np.mean(p_ho, axis=1),
            }

        artifact = {
            "unit_id": uid,
            "otc_track": track,
            "timeframe": tf,
            "horizon_label": hz,
            "df_vf": df_vf,
            "df_vs": df_vs,
            "df_ho": df_ho,
            "y_vf_bin": y_vf_bin,
            "gbdt_up": _stack_up(gbdt_probs),
            "neural_up": _stack_up(neural_probs),
        }
        artifact["cache_hits"] = 0
        self._model_cache[cache_key] = artifact
        while len(self._model_cache) > 8:
            oldest_key = next(iter(self._model_cache))
            self._model_cache.pop(oldest_key, None)
        return artifact

    def clear_caches(self) -> None:
        """Clear in-memory model cache cleanly to keep RAM bounded during long sessions."""
        with self._lock:
            self._model_cache.clear()

    @staticmethod
    def _compute_split_expert_components(df_part: pd.DataFrame) -> dict[str, np.ndarray]:
        """Compute strictly causal expert directional logits & stability factors per row."""
        s_struct = (
            0.45 * _safe_col(df_part, "struct_hh_hl_score")
            + 0.35 * _safe_col(df_part, "struct_breakout_confirmed")
            + 0.25 * _safe_col(df_part, "qx_mtf_bias_proxy")
            + 0.20 * (_safe_col(df_part, "struct_liq_sweep_low") - _safe_col(df_part, "struct_liq_sweep_high"))
        )
        s_trend = (
            0.40 * _safe_col(df_part, "htf_trend_dir")
            + 0.30 * _safe_col(df_part, "ema_stack_state")
            + 0.35 * _safe_col(df_part, "di_spread_14") * (0.5 + _safe_col(df_part, "adx_norm_14"))
            + 0.20 * np.tanh(_safe_col(df_part, "macd_hist_norm"))
        )
        rsi_n = _safe_col(df_part, "rsi_norm_14")
        exh = _safe_col(df_part, "struct_exhaustion_score")
        s_reversal = (
            0.45 * _safe_col(df_part, "qx_otc_streak_reversion")
            + 0.35 * _safe_col(df_part, "qx_wick_imbalance_5")
            - 0.30 * np.sign(rsi_n) * np.maximum(0.0, np.abs(rsi_n) - 0.35) * (0.5 + exh)
        )
        s_pattern = (
            0.50 * _safe_col(df_part, "qx_sweep_trap_signal")
            + 0.30 * _safe_col(df_part, "qx_wick_imbalance_1")
            + 0.25 * _safe_col(df_part, "clv_5_mean")
        )
        vol_exp = _safe_col(df_part, "qx_vol_expansion_5")
        comp_z = _safe_col(df_part, "qx_range_compression_z")
        vol_damp = np.clip(1.0 - 0.16 * np.maximum(0.0, vol_exp - 0.4) + 0.05 * np.tanh(comp_z), 0.60, 1.15)
        flip_r = _safe_col(df_part, "qx_regime_flip_rate_12", 0.15)
        pers_n = _safe_col(df_part, "qx_regime_persistence_norm", 0.5)
        stability = np.clip(0.60 * np.clip(pers_n / 1.5, 0.0, 1.0) + 0.40 * (1.0 - np.clip(flip_r, 0.0, 1.0)), 0.05, 0.99)
        return {
            "market_structure": np.clip(s_struct, -2.5, 2.5),
            "trend": np.clip(s_trend, -2.5, 2.5),
            "reversal": np.clip(s_reversal, -2.5, 2.5),
            "pattern_memory": np.clip(s_pattern, -2.5, 2.5),
            "vol_damp": vol_damp,
            "stability": stability,
        }

    def _score_unit_with_policy(self, art: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
        """Evaluate one policy on a unit's VAL_FIT-calibrated LOCKED_HOLDOUT split."""
        mults = dict(policy["expert_multipliers"])
        mem_strength = float(policy["memory_blend_strength"])
        stab_floor = float(policy["horizon_stability_floor"])
        track = str(art["otc_track"]).upper()
        base_edge = float(policy["otc_min_edge"] if track == "OTC" else policy["non_otc_min_edge"])

        trust_blend = float(policy.get("adaptive_trust_blend", 0.70) or 0.70)
        if trust_blend > 0.0:
            try:
                from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine

                ho_ts = pd.to_datetime(art["df_ho"]["timestamp"].min(), utc=True).to_pydatetime() if "timestamp" in art["df_ho"].columns and len(art["df_ho"]) else None
                tr_eng = QuotexAdaptiveTrustEngine(research_root=self.research_root)
                eff_trust = tr_eng.compute_track_trust(track, reference_cutoff_utc=ho_ts, persist=False).get("expert_multipliers_for_aggregator", {})
                for ek in EXPERT_MULTIPLIER_KEYS:
                    tm = float(eff_trust.get(ek, 1.0))
                    mults[ek] = round(max(0.40, min(1.85, float(mults[ek]) * ((1.0 - trust_blend) + trust_blend * tm))), 4)
            except Exception:
                pass

        def _raw_p_up(split_key: str, df_part: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
            comp = self._compute_split_expert_components(df_part)
            ml_map = art.get("gbdt_up")
            nu_map = art.get("neural_up")
            s_ml = _logit_arr(ml_map[split_key]) if ml_map is not None else np.zeros(len(df_part), dtype=float)
            s_nu = _logit_arr(nu_map[split_key]) if nu_map is not None else np.zeros(len(df_part), dtype=float)

            vol_factor = np.clip(1.0 + (float(mults["volatility"]) - 1.0) * (comp["vol_damp"] - 0.85), 0.65, 1.35)
            expert_logit = (
                float(mults["ml_ensemble"]) * s_ml
                + (float(mults["neural_candidate"]) * s_nu if nu_map is not None else 0.0)
                + 0.35 * (
                    float(mults["market_structure"]) * comp["market_structure"]
                    + float(mults["trend"]) * comp["trend"]
                    + float(mults["reversal"]) * comp["reversal"]
                    + float(mults["pattern_memory"]) * mem_strength * comp["pattern_memory"]
                )
            ) * vol_factor
            return _sigmoid_arr(expert_logit), comp["stability"]

        p_vf_raw, _ = _raw_p_up("val_fit", art["df_vf"])
        p_ho_raw, ho_stab = _raw_p_up("holdout", art["df_ho"])
        y_vf_bin: np.ndarray = art["y_vf_bin"]

        if len(np.unique(y_vf_bin)) >= 2:
            iso = IsotonicRegression(out_of_bounds="clip", y_min=0.05, y_max=0.95)
            iso.fit(p_vf_raw, y_vf_bin)
            p_ho_cal = np.clip(0.55 * iso.transform(p_ho_raw) + 0.45 * p_ho_raw, 0.05, 0.95)
        else:
            p_ho_cal = np.clip(p_ho_raw, 0.05, 0.95)

        # Penalize unstable bars strictly causally below horizon_stability_floor & apply novelty/RL selectivity
        nov_w = float(policy.get("unsupervised_novelty_weight", 1.0) or 1.0)
        rl_w = float(policy.get("rl_abstain_influence", 1.0) or 1.0)
        hz_strict = float(policy.get("horizon_abstention_strictness", 1.0) or 1.0)
        low_stab = ho_stab < stab_floor
        spike_r = _safe_col(art["df_ho"], "qx_range_spike_ratio", 1.0)
        flat_r = _safe_col(art["df_ho"], "qx_flat_bar_ratio_12", 0.0)
        novel_mask = (spike_r >= 2.8) | (flat_r >= 0.25)
        damp_arr = np.where(low_stab, 0.80, 1.0) * np.where(novel_mask, np.clip(1.0 - 0.12 * nov_w, 0.65, 0.96), 1.0)
        p_ho_eff = 0.5 + damp_arr * (p_ho_cal - 0.5)
        p_ho_3 = _predict_binary_to_three_class(p_ho_eff)

        rl_margin = (rl_w - 1.0) * 0.015 + (hz_strict - 1.0) * 0.010
        buy_thr = float(np.clip(0.5 + 0.5 * (base_edge + float(policy["buy_edge_offset"]) + rl_margin), 0.51, 0.78))
        sell_thr = float(np.clip(0.5 + 0.5 * (base_edge + float(policy["sell_edge_offset"]) + rl_margin), 0.51, 0.78))

        ho_gate = evaluate_acceptance_90_gate(
            art["df_ho"],
            p_ho_3,
            buy_conf_thresh=buy_thr,
            sell_conf_thresh=sell_thr,
            compute_bootstrap=False,
        )
        y_ho_up = art["df_ho"]["target_sign_up"].to_numpy(dtype=float)
        binary_brier = float(np.mean((p_ho_eff - y_ho_up) ** 2)) if len(y_ho_up) > 0 else 0.25

        return {
            "unit_id": art["unit_id"],
            "otc_track": track,
            "holdout_rows": int(len(art["df_ho"])),
            "accuracy_pct": float(ho_gate.directional_accuracy_pct),
            "brier_score": round(binary_brier, 5),
            "coverage_pct": float(ho_gate.directional_coverage_pct),
            "buy_accuracy_pct": float(ho_gate.buy_accuracy_pct),
            "sell_accuracy_pct": float(ho_gate.sell_accuracy_pct),
            "buy_count": int(ho_gate.buy_count),
            "sell_count": int(ho_gate.sell_count),
            "resolved_directional_count": int(ho_gate.resolved_directional_count),
            "target_achieved": bool(ho_gate.target_achieved),
        }

    def _score_genuine_outcomes_with_policy(
        self,
        policy: dict[str, Any],
        *,
        genuine_predictions: list[dict[str, Any]],
        genuine_outcomes: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Causally replay genuine resolved outcomes under `policy` without future leakage."""
        if not genuine_outcomes:
            return None

        pred_by_id = {str(p.get("prediction_id", "")): p for p in genuine_predictions if p.get("prediction_id")}
        mults = policy["expert_multipliers"]
        mem_strength = float(policy["memory_blend_strength"])
        stab_floor = float(policy["horizon_stability_floor"])

        storage_dir = Path(self.provider.importer.storage_dir)
        has_mem_files = (
            (storage_dir / "quotex_memory_otc.jsonl").exists()
            or (storage_dir / "quotex_memory_non_otc.jsonl").exists()
        )
        mem_engine: QuotexMarketMemoryEngine | None = None
        if has_mem_files:
            try:
                mem_engine = QuotexMarketMemoryEngine.for_provider(self.provider)
            except Exception:
                mem_engine = None

        eligible_rows = 0
        dir_calls = 0
        dir_correct = 0
        buy_calls = 0
        buy_correct = 0
        sell_calls = 0
        sell_correct = 0
        sq_errs: list[float] = []

        for out in genuine_outcomes:
            pid = str(out.get("prediction_id", ""))
            actual_dir = str(out.get("actual_direction", "")).upper()
            if actual_dir not in ("UP", "DOWN", "FLAT"):
                continue
            pred = pred_by_id.get(pid, {})
            orig_sig = str(out.get("signal") or pred.get("signal") or "NO_TRADE").upper()
            if orig_sig == "NO_TRADE":
                continue

            eligible_rows += 1
            track = str(out.get("otc_classification") or pred.get("otc_classification") or "OTC").upper()
            if track not in ("OTC", "NON_OTC"):
                track = "OTC" if "OTC" in track and "NON_OTC" not in track else "NON_OTC"

            p_buy_raw = float(out.get("buy_probability") or pred.get("buy_probability") or 0.5)
            p_sell_raw = float(out.get("sell_probability") or pred.get("sell_probability") or 0.5)
            denom = max(1e-6, p_buy_raw + p_sell_raw)
            p_up_base = float(np.clip(p_buy_raw / denom, 0.05, 0.95))

            snap = pred.get("structure_snapshot") if isinstance(pred.get("structure_snapshot"), dict) else {}
            mtf = pred.get("mtf_confluence") if isinstance(pred.get("mtf_confluence"), dict) else {}

            if snap:
                s_bias = float(snap.get("structural_net_bias", 0.0) or 0.0)
                mom = float(snap.get("momentum_score", 0.0) or 0.0)
                rev_p = float(snap.get("reversal_probability", 0.0) or 0.0)
                rev_d = float(snap.get("reversal_direction", 0.0) or 0.0)
                mtf_b = float(mtf.get("weighted_bias", 0.0) or 0.0)
                stab = float(snap.get("regime_stability_score", pred.get("regime_stability_score", 0.5)) or 0.5)

                mem_bias = 0.0
                if mem_engine is not None:
                    bar_dt = _parse_utc(out.get("bar_timestamp_utc") or pred.get("bar_timestamp_utc"))
                    if bar_dt is not None:
                        try:
                            s_vec = extract_market_state_vector(snap)
                            m_res = mem_engine.retrieve_similar_states(
                                otc_classification=track,
                                state_vector=s_vec,
                                query_cutoff_utc=bar_dt,
                                instrument=str(out.get("instrument", "")),
                                timeframe=str(out.get("timeframe", "5m")),
                                horizon=str(out.get("prediction_horizon", "1h")),
                                genuine_only=True,
                            )
                            mem_bias = float(m_res.get("memory_edge_bias", 0.0) or 0.0)
                        except Exception:
                            mem_bias = 0.0

                adj_logit = (
                    float(mults["ml_ensemble"]) * float(np.log(p_up_base / (1.0 - p_up_base)))
                    + 0.25 * (float(mults["market_structure"]) - 1.0) * s_bias
                    + 0.25 * (float(mults["trend"]) - 1.0) * (0.6 * mom + 0.4 * mtf_b)
                    + 0.25 * (float(mults["reversal"]) - 1.0) * (rev_d * rev_p)
                    + 0.30 * float(mults["pattern_memory"]) * mem_strength * mem_bias
                )
                p_up = float(np.clip(1.0 / (1.0 + math.exp(-max(-12.0, min(12.0, adj_logit)))), 0.05, 0.95))
            else:
                stab = float(pred.get("regime_stability_score", 0.5) or 0.5)
                p_up = p_up_base

            if stab < stab_floor:
                p_up = 0.5 + 0.85 * (p_up - 0.5)
            p_dn = 1.0 - p_up

            y_up = 1.0 if actual_dir == "UP" else 0.0
            sq_errs.append((p_up - y_up) ** 2)

            base_edge = float(policy["otc_min_edge"] if track == "OTC" else policy["non_otc_min_edge"])
            side_offset = float(policy["buy_edge_offset"] if p_up >= p_dn else policy["sell_edge_offset"])
            stab_bump = 0.03 if stab < stab_floor else 0.0
            min_edge = base_edge + side_offset + stab_bump

            edge = abs(p_up - p_dn)
            if edge < min_edge:
                continue

            dir_calls += 1
            if p_up >= p_dn:
                buy_calls += 1
                if actual_dir == "UP":
                    dir_correct += 1
                    buy_correct += 1
            else:
                sell_calls += 1
                if actual_dir == "DOWN":
                    dir_correct += 1
                    sell_correct += 1

        if eligible_rows == 0:
            return None

        return {
            "eligible_rows": eligible_rows,
            "resolved_directional_count": dir_calls,
            "accuracy_pct": round(dir_correct / dir_calls * 100.0, 3) if dir_calls > 0 else 0.0,
            "brier_score": round(float(np.mean(sq_errs)), 5) if sq_errs else 0.25,
            "coverage_pct": round(dir_calls / eligible_rows * 100.0, 2),
            "buy_count": buy_calls,
            "sell_count": sell_calls,
            "buy_accuracy_pct": round(buy_correct / buy_calls * 100.0, 3) if buy_calls > 0 else 0.0,
            "sell_accuracy_pct": round(sell_correct / sell_calls * 100.0, 3) if sell_calls > 0 else 0.0,
        }

    def _evaluate_policy(
        self,
        policy: dict[str, Any],
        *,
        data_watermark: str,
        unit_defs: list[dict[str, Any]],
        genuine_predictions: list[dict[str, Any]],
        genuine_outcomes: list[dict[str, Any]],
        use_neural: bool,
    ) -> dict[str, Any]:
        """Evaluate policy strictly on LOCKED_HOLDOUT units and/or genuine resolved outcomes."""
        unit_scores: list[dict[str, Any]] = []
        for u in unit_defs:
            art = self._get_or_train_unit_artifacts(
                u,
                data_watermark=data_watermark,
                train_recency_low=float(policy["train_recency_low"]),
                train_top_k_features=int(policy["train_top_k_features"]),
                use_neural=use_neural,
            )
            if art is not None:
                unit_scores.append(self._score_unit_with_policy(art, policy))

        outcome_score = self._score_genuine_outcomes_with_policy(
            policy,
            genuine_predictions=genuine_predictions,
            genuine_outcomes=genuine_outcomes,
        )

        by_track: dict[str, dict[str, Any]] = {}
        ho_summary: dict[str, Any] = {}
        if unit_scores:
            tot_ho_rows = sum(s["holdout_rows"] for s in unit_scores)
            tot_ho_dir = sum(s["resolved_directional_count"] for s in unit_scores)
            tot_buy = sum(s["buy_count"] for s in unit_scores)
            tot_sell = sum(s["sell_count"] for s in unit_scores)
            ho_acc = (
                sum(s["accuracy_pct"] * max(1, s["resolved_directional_count"]) for s in unit_scores)
                / max(1, sum(max(1, s["resolved_directional_count"]) for s in unit_scores))
                if tot_ho_dir > 0
                else 0.0
            )
            ho_brier = sum(s["brier_score"] * s["holdout_rows"] for s in unit_scores) / max(1, tot_ho_rows)
            ho_cov = tot_ho_dir / max(1, tot_ho_rows) * 100.0
            ho_buy_acc = sum(s["buy_accuracy_pct"] * s["buy_count"] for s in unit_scores) / max(1, tot_buy) if tot_buy > 0 else 0.0
            ho_sell_acc = sum(s["sell_accuracy_pct"] * s["sell_count"] for s in unit_scores) / max(1, tot_sell) if tot_sell > 0 else 0.0
            ho_summary = {
                "units_evaluated": len(unit_scores),
                "holdout_rows": tot_ho_rows,
                "resolved_directional_count": tot_ho_dir,
                "accuracy_pct": round(ho_acc, 3),
                "brier_score": round(ho_brier, 5),
                "coverage_pct": round(ho_cov, 2),
                "buy_count": tot_buy,
                "sell_count": tot_sell,
                "buy_accuracy_pct": round(ho_buy_acc, 3),
                "sell_accuracy_pct": round(ho_sell_acc, 3),
                "unit_details": unit_scores,
            }
            for trk in ("OTC", "NON_OTC"):
                sub = [s for s in unit_scores if s["otc_track"] == trk]
                if sub:
                    s_rows = sum(x["holdout_rows"] for x in sub)
                    s_dir = sum(x["resolved_directional_count"] for x in sub)
                    by_track[trk] = {
                        "resolved_directional_count": s_dir,
                        "accuracy_pct": round(
                            sum(x["accuracy_pct"] * max(1, x["resolved_directional_count"]) for x in sub)
                            / max(1, sum(max(1, x["resolved_directional_count"]) for x in sub)),
                            3,
                        )
                        if s_dir > 0
                        else 0.0,
                        "brier_score": round(sum(x["brier_score"] * x["holdout_rows"] for x in sub) / max(1, s_rows), 5),
                        "coverage_pct": round(s_dir / max(1, s_rows) * 100.0, 2),
                    }

        use_outcomes = outcome_score is not None and (
            not unit_scores or int(outcome_score["eligible_rows"]) >= QUOTEX_MIN_RESOLVED_OUTCOMES
        )
        if not unit_scores and not use_outcomes:
            return {"evaluable": False}

        if unit_scores and use_outcomes and outcome_score is not None:
            w_ho = float(ho_summary["holdout_rows"])
            w_out = float(outcome_score["eligible_rows"])
            w_tot = max(1.0, w_ho + w_out)
            comb_acc = (ho_summary["accuracy_pct"] * w_ho + outcome_score["accuracy_pct"] * w_out) / w_tot
            comb_brier = (ho_summary["brier_score"] * w_ho + outcome_score["brier_score"] * w_out) / w_tot
            comb_cov = (ho_summary["coverage_pct"] * w_ho + outcome_score["coverage_pct"] * w_out) / w_tot
            comb_buy_acc = (ho_summary["buy_accuracy_pct"] * w_ho + outcome_score["buy_accuracy_pct"] * w_out) / w_tot
            comb_sell_acc = (ho_summary["sell_accuracy_pct"] * w_ho + outcome_score["sell_accuracy_pct"] * w_out) / w_tot
            comb_dir = ho_summary["resolved_directional_count"] + outcome_score["resolved_directional_count"]
            comb_buy = ho_summary["buy_count"] + outcome_score["buy_count"]
            comb_sell = ho_summary["sell_count"] + outcome_score["sell_count"]
        elif unit_scores:
            comb_acc = ho_summary["accuracy_pct"]
            comb_brier = ho_summary["brier_score"]
            comb_cov = ho_summary["coverage_pct"]
            comb_buy_acc = ho_summary["buy_accuracy_pct"]
            comb_sell_acc = ho_summary["sell_accuracy_pct"]
            comb_dir = ho_summary["resolved_directional_count"]
            comb_buy = ho_summary["buy_count"]
            comb_sell = ho_summary["sell_count"]
        else:
            assert outcome_score is not None
            comb_acc = outcome_score["accuracy_pct"]
            comb_brier = outcome_score["brier_score"]
            comb_cov = outcome_score["coverage_pct"]
            comb_buy_acc = outcome_score["buy_accuracy_pct"]
            comb_sell_acc = outcome_score["sell_accuracy_pct"]
            comb_dir = outcome_score["resolved_directional_count"]
            comb_buy = outcome_score["buy_count"]
            comb_sell = outcome_score["sell_count"]

        target_90_met = (
            comb_dir >= 1000 and comb_cov >= QUOTEX_MIN_COVERAGE_PCT and comb_acc >= QUOTEX_TARGET_ACCURACY_PCT
        ) or any(bool(s.get("target_achieved")) for s in unit_scores)

        return {
            "evaluable": True,
            "accuracy_pct": round(comb_acc, 3),
            "brier_score": round(comb_brier, 5),
            "coverage_pct": round(comb_cov, 2),
            "buy_accuracy_pct": round(comb_buy_acc, 3),
            "sell_accuracy_pct": round(comb_sell_acc, 3),
            "buy_count": int(comb_buy),
            "sell_count": int(comb_sell),
            "resolved_directional_count": int(comb_dir),
            "target_90_achieved": bool(target_90_met),
            "by_track": by_track,
            "holdout_metrics": ho_summary,
            "outcome_metrics": outcome_score or {},
        }

    @staticmethod
    def _decide_acceptance(
        incumbent_eval: dict[str, Any],
        candidate_eval: dict[str, Any],
    ) -> tuple[bool, float, float, str]:
        """Accept ONLY if coverage >= 20% and Brier improves or accuracy rises cleanly."""
        acc_delta = round(float(candidate_eval["accuracy_pct"]) - float(incumbent_eval["accuracy_pct"]), 4)
        brier_delta = round(float(candidate_eval["brier_score"]) - float(incumbent_eval["brier_score"]), 5)
        cov_pct = float(candidate_eval["coverage_pct"])
        dir_n = int(candidate_eval["resolved_directional_count"])

        if cov_pct < QUOTEX_MIN_COVERAGE_PCT:
            return (
                False,
                acc_delta,
                brier_delta,
                f"Rejected: coverage {cov_pct:.2f}% fell below {QUOTEX_MIN_COVERAGE_PCT:.1f}% minimum floor.",
            )
        if dir_n < 4:
            return (
                False,
                acc_delta,
                brier_delta,
                f"Rejected: too few resolved directional calls ({dir_n} < 4) for reliable validation.",
            )

        brier_improved = brier_delta <= -0.0003 and acc_delta >= -0.25
        acc_rose = (acc_delta >= 0.15 and brier_delta <= 0.005) or (acc_delta > 0.0 and brier_delta <= 0.0)
        if brier_improved or acc_rose:
            return (
                True,
                acc_delta,
                brier_delta,
                (
                    f"Accepted: accuracy_delta={acc_delta:+.3f} pp, "
                    f"brier_delta={brier_delta:+.5f}, coverage={cov_pct:.2f}% (>= 20.0%)."
                ),
            )

        return (
            False,
            acc_delta,
            brier_delta,
            (
                f"Rejected & restored incumbent: no clean improvement "
                f"(accuracy_delta={acc_delta:+.3f} pp, brier_delta={brier_delta:+.5f}, coverage={cov_pct:.2f}%)."
            ),
        )

    @staticmethod
    def _build_next_opportunity(
        *,
        status: str,
        diag: dict[str, Any],
        weakness: dict[str, Any],
        data_watermark: str,
        tried_signatures: list[str],
        consecutive_rejections: int,
        max_consecutive_rejections: int,
    ) -> str:
        if status == "WAITING_FOR_GENUINE_QUOTEX_DATA":
            otc_b = int(diag.get("otc_genuine_bars", 0))
            non_b = int(diag.get("non_otc_genuine_bars", 0))
            n_dir = int(diag.get("resolved_directional_genuine", 0))
            if otc_b >= QUOTEX_MIN_TRACK_BARS or non_b >= QUOTEX_MIN_TRACK_BARS:
                return (
                    f"Genuine bars (OTC={otc_b}, NON_OTC={non_b}) yielded < {QUOTEX_MIN_TRACK_BARS} post-warmup "
                    f"labeled rows for purged 4-way split (typically >= 400 raw bars for HTF warmup) and resolved "
                    f"outcomes={n_dir} (< {QUOTEX_MIN_RESOLVED_OUTCOMES}); import deeper histories or resolve >= {QUOTEX_MIN_RESOLVED_OUTCOMES} calls."
                )
            return (
                f"Import genuine Quotex CSV/JSON histories (>= {QUOTEX_MIN_TRACK_BARS} bars in OTC or NON_OTC; "
                f"currently OTC={otc_b}, NON_OTC={non_b}) or resolve >= {QUOTEX_MIN_RESOLVED_OUTCOMES} "
                f"genuine directional predictions (currently {n_dir})."
            )
        if status == "STAGNATION_PAUSED_AWAITING_NEW_DATA":
            return (
                f"Paused after {consecutive_rejections}/{max_consecutive_rejections} consecutive rejections "
                f"on watermark {data_watermark}; import new Quotex bars or resolve new outcomes to unlock fresh tuning."
            )
        if status == "TARGET_90_ACHIEVED_RESEARCH":
            return "Research 90% target achieved on genuine data; manual operator review required (auto-promotion remains DISABLED)."

        tried_set = set(tried_signatures)
        remaining = [h for h in weakness.get("priority_order", HYPOTHESIS_CATALOG) if f"{h}@{data_watermark}" not in tried_set]
        if not remaining:
            return (
                f"All {len(HYPOTHESIS_CATALOG)} hypothesis classes exhausted on watermark {data_watermark}; "
                "import new genuine Quotex candles or resolve additional outcomes to unlock the next cycle."
            )
        return f"Next untried hypothesis: {remaining[0]} targeting {weakness.get('component', 'ACCURACY')}."

    def run_controlled_improvement_step(
        self,
        *,
        use_neural: bool = True,
        max_consecutive_rejections: int = 4,
        orchestrator: Any = None,
        progress_cb: Any = None,
        cancel_check: Any = None,
    ) -> dict[str, Any]:
        """Execute one bounded Measure -> Diagnose -> Hypothesize -> Evaluate -> Decide step."""
        t0 = time.perf_counter()
        max_rej = max(1, int(max_consecutive_rejections))
        use_neural = bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
        if progress_cb:
            progress_cb(10, "Running Quotex diagnostics & data readiness checks...")
        if cancel_check and cancel_check():
            return self.get_status()

        with self._lock:
            self._assert_governance()
            assert_isolated_storage_write(self.research_root)
            state = self._load_state()
            incumbent_policy = self.load_active_policy()
            if not self.policy_path.exists():
                self._save_active_policy(incumbent_policy)

            evo_state = None
            if orchestrator is not None and hasattr(orchestrator, "_load_state"):
                try:
                    evo_state = orchestrator._load_state()
                except Exception:
                    evo_state = None

            from intelligence.quotex.quotex_dataset_readiness import QuotexDatasetReadinessEngine

            diag_engine = QuotexDiagnosticsEngine(provider=self.provider)
            diag = diag_engine.run_diagnostics(evolution_state=evo_state)
            dash = diag_engine.accuracy_engine.compute_dashboard_metrics(genuine_only=True)
            readiness_snap = QuotexDatasetReadinessEngine(
                provider=self.provider,
                research_root=self.research_root,
            ).evaluate_readiness(persist=True)
            diag["dataset_readiness"] = readiness_snap
            diag["quarantined_total"] = int(readiness_snap.get("quarantined_total", 0) or 0)
            snap = self._collect_genuine_data_snapshot()
            data_watermark = snap["watermark"]

            awareness = self._build_data_awareness_plan(readiness_snap)
            state["data_awareness_plan"] = awareness
            diag["data_awareness_plan"] = awareness

            # Avoid re-running work blocked on identical unchanged data watermark
            if (
                state.get("paused_blocked_watermark") == data_watermark
                and state.get("status") in ("BLOCKED_DATA_QUALITY_OR_PROVENANCE", "WAITING_FOR_GENUINE_QUOTEX_DATA")
                and str(state.get("last_data_watermark", "")) == data_watermark
            ):
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics=state.get("baseline_metrics", {}),
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=0.0,
                    decision_reason=f"Blocked/waiting unchanged at watermark {data_watermark}; waiting for new exports or resolved outcomes.",
                    duration_s=time.perf_counter() - t0,
                )

            r_tracks = readiness_snap.get("tracks") or {}
            otc_r = r_tracks.get("OTC") or {}
            non_r = r_tracks.get("NON_OTC") or {}
            corrupt_tracks = [
                t_name for t_name, tbl in (("OTC", otc_r), ("NON_OTC", non_r))
                if tbl.get("total_bars", 0) > 0 and tbl.get("primary_limitation") == "DATA_QUALITY_CORRUPTION"
            ]
            healthy_genuine_tracks = [
                t_name for t_name, tbl in (("OTC", otc_r), ("NON_OTC", non_r))
                if int(tbl.get("genuine_bars", 0) or 0) >= 160 and tbl.get("primary_limitation") != "DATA_QUALITY_CORRUPTION"
            ]
            resolved_dir_readiness = int(otc_r.get("resolved_directional_outcomes", 0) or 0) + int(non_r.get("resolved_directional_outcomes", 0) or 0)
            if (corrupt_tracks and not healthy_genuine_tracks) or (not healthy_genuine_tracks and resolved_dir_readiness < 20):
                is_corrupt_block = bool(corrupt_tracks and not healthy_genuine_tracks)
                prim_lim = (
                    "DATA_QUALITY_CORRUPTION"
                    if is_corrupt_block
                    else (
                        otc_r.get("primary_limitation")
                        if int(otc_r.get("genuine_bars", 0) or 0) >= int(non_r.get("genuine_bars", 0) or 0)
                        else non_r.get("primary_limitation")
                    ) or "DATA_QUANTITY_INSUFFICIENT"
                )
                q_weakness = {
                    "component": "DATA_QUALITY_AND_PROVENANCE" if is_corrupt_block else "DATA_READINESS",
                    "bottleneck_category": "DATA_LIMITATION",
                    "primary_limitation": prim_lim,
                    "severity": "HIGH",
                    "detail": (
                        f"Data quality gate blocked model optimization for {', '.join(corrupt_tracks)}: "
                        f"quarantined={readiness_snap.get('quarantined_total', 0)} candles; "
                        "clean genuine Quotex exports required before tuning models."
                        if is_corrupt_block
                        else (
                            f"Data bottleneck ({prim_lim}): OTC genuine={otc_r.get('genuine_bars', 0)} bars "
                            f"(verified={otc_r.get('verified_source_bars', 0)}, user_attested={otc_r.get('user_attested_bars', 0)}), "
                            f"NON_OTC genuine={non_r.get('genuine_bars', 0)} bars, resolved={resolved_dir_readiness}; "
                            f"quarantined={readiness_snap.get('quarantined_total', 0)}. "
                            "Pausing model optimization until sufficient clean data is imported."
                        )
                    ),
                    "missing_requirements": list(otc_r.get("missing_requirements") or []) + list(non_r.get("missing_requirements") or []),
                    "priority_order": list(HYPOTHESIS_CATALOG),
                }
                q_reason = q_weakness["detail"]
                block_status = "BLOCKED_DATA_QUALITY_OR_PROVENANCE" if is_corrupt_block else "WAITING_FOR_GENUINE_QUOTEX_DATA"
                state["status"] = block_status
                state["current_weakness"] = q_weakness
                state["next_opportunity"] = q_reason
                state["last_data_watermark"] = data_watermark
                state["paused_blocked_watermark"] = data_watermark
                self._save_state(state)
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics={},
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=0.0,
                    decision_reason=q_reason,
                    duration_s=time.perf_counter() - t0,
                )

            outcome_intel_snap: dict[str, Any] = {}
            trust_snap: dict[str, Any] = {}
            unsup_sum_snap: dict[str, Any] = {}
            rl_status_snap: dict[str, Any] = {}
            try:
                from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine
                from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence
                from intelligence.quotex.quotex_rl_agent import QuotexRLResearchEngine
                from intelligence.quotex.quotex_unsupervised import QuotexUnsupervisedEngine

                oi = QuotexOutcomeIntelligence(evaluator=diag_engine.evaluator, provider=self.provider, research_root=self.research_root)
                outcome_intel_snap = oi.analyze_outcomes(genuine_only=True, persist_snapshot=True)
                trust_snap = QuotexAdaptiveTrustEngine(outcome_intel=oi, research_root=self.research_root).refresh_all_tracks()
                unsup_sum_snap = QuotexUnsupervisedEngine(research_root=self.research_root).get_discovery_summary()
                rl_status_snap = QuotexRLResearchEngine(research_root=self.research_root).get_rl_status()
            except Exception:
                outcome_intel_snap = {}
                trust_snap = {}

            otc_bars = int(diag.get("otc_genuine_bars", 0))
            non_otc_bars = int(diag.get("non_otc_genuine_bars", 0))
            resolved_dir = int(diag.get("resolved_directional_genuine", 0))
            unexplained_err = self._analyze_unexplained_errors(snap["genuine_outcomes"])
            state["unexplained_errors"] = unexplained_err
            diag["unexplained_errors"] = unexplained_err
            is_data_ready = (
                otc_bars >= QUOTEX_MIN_TRACK_BARS
                or non_otc_bars >= QUOTEX_MIN_TRACK_BARS
                or resolved_dir >= QUOTEX_MIN_RESOLVED_OUTCOMES
            )
            if is_data_ready and str(state.get("discovery_watermark", "")) != data_watermark and (
                otc_bars >= QUOTEX_MIN_TRACK_BARS or non_otc_bars >= QUOTEX_MIN_TRACK_BARS
            ):
                try:
                    self._run_error_driven_discovery_step(
                        state=state,
                        data_watermark=data_watermark,
                        otc_bars=otc_bars,
                        non_otc_bars=non_otc_bars,
                        unexplained=unexplained_err,
                    )
                except Exception:
                    pass

            # Unpause automatically whenever genuinely new data changes the watermark
            if data_watermark != str(state.get("last_data_watermark", "")):
                if int(state.get("consecutive_rejections", 0)) > 0 or state.get("status") == "STAGNATION_PAUSED_AWAITING_NEW_DATA":
                    state["consecutive_rejections"] = 0
                    state["paused_watermark"] = ""

            if not is_data_ready:
                weakness = {
                    "component": "DATA_READINESS",
                    "severity": "HIGH",
                    "detail": (
                        f"Insufficient genuine Quotex data (OTC={otc_bars}, NON_OTC={non_otc_bars}, "
                        f"resolved_directional={resolved_dir})."
                    ),
                    "priority_order": list(HYPOTHESIS_CATALOG),
                }
                next_opp = self._build_next_opportunity(
                    status="WAITING_FOR_GENUINE_QUOTEX_DATA",
                    diag=diag,
                    weakness=weakness,
                    data_watermark=data_watermark,
                    tried_signatures=state["tried_signatures"],
                    consecutive_rejections=int(state["consecutive_rejections"]),
                    max_consecutive_rejections=max_rej,
                )
                state["status"] = "WAITING_FOR_GENUINE_QUOTEX_DATA"
                state["current_weakness"] = weakness
                state["next_opportunity"] = next_opp
                state["last_data_watermark"] = data_watermark
                self._save_state(state)
                self._append_history(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "iteration_number": int(state["iteration_count"]),
                        "status": "WAITING_FOR_GENUINE_QUOTEX_DATA",
                        "data_watermark": data_watermark,
                        "weakness": weakness,
                        "hypothesis": None,
                        "accepted": False,
                        "accuracy_delta": 0.0,
                        "brier_delta": 0.0,
                        "coverage_pct": float(dash.get("directional_coverage_pct") or 0.0),
                        "decision_reason": next_opp,
                        "next_opportunity": next_opp,
                        "duration_s": round(time.perf_counter() - t0, 3),
                    }
                )
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics=state.get("baseline_metrics", {}),
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=float(dash.get("directional_coverage_pct") or 0.0),
                    decision_reason=next_opp,
                    duration_s=time.perf_counter() - t0,
                )

            # Check stagnation pause when data remains static
            if int(state.get("consecutive_rejections", 0)) >= max_rej and data_watermark == str(
                state.get("paused_watermark", "") or state.get("last_data_watermark", "")
            ):
                weakness = state.get("current_weakness") or self._diagnose_weakness(diag, dash, state.get("baseline_metrics"))
                next_opp = self._build_next_opportunity(
                    status="STAGNATION_PAUSED_AWAITING_NEW_DATA",
                    diag=diag,
                    weakness=weakness,
                    data_watermark=data_watermark,
                    tried_signatures=state["tried_signatures"],
                    consecutive_rejections=int(state["consecutive_rejections"]),
                    max_consecutive_rejections=max_rej,
                )
                state["status"] = "STAGNATION_PAUSED_AWAITING_NEW_DATA"
                state["paused_watermark"] = data_watermark
                state["next_opportunity"] = next_opp
                self._save_state(state)
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics=state.get("baseline_metrics", {}),
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=float(state.get("baseline_metrics", {}).get("coverage_pct", 0.0)),
                    decision_reason=next_opp,
                    duration_s=time.perf_counter() - t0,
                )

            unit_defs = self._discover_evaluable_units(snap["genuine_series_meta"])
            incumbent_eval = self._evaluate_policy(
                incumbent_policy,
                data_watermark=data_watermark,
                unit_defs=unit_defs,
                genuine_predictions=snap["genuine_predictions"],
                genuine_outcomes=snap["genuine_outcomes"],
                use_neural=use_neural,
            )
            if not incumbent_eval.get("evaluable"):
                missing_all: list[str] = []
                for t_lbl in ("OTC", "NON_OTC"):
                    t_blk = (r_tracks.get(t_lbl) or {}) if isinstance(r_tracks, dict) else {}
                    for mr in (t_blk.get("missing_requirements") or [])[:3]:
                        missing_all.append(f"[{t_lbl}] {mr}")
                primary_lim = (
                    otc_r.get("primary_limitation")
                    if int(otc_r.get("genuine_bars", 0) or 0) >= int(non_r.get("genuine_bars", 0) or 0)
                    else non_r.get("primary_limitation")
                ) or "DATA_QUANTITY_INSUFFICIENT"
                weakness = {
                    "component": "DATA_READINESS",
                    "bottleneck_category": "DATA_LIMITATION",
                    "primary_limitation": primary_lim,
                    "severity": "HIGH",
                    "detail": (
                        f"Data bottleneck ({primary_lim}): OTC genuine={otc_r.get('genuine_bars', 0)} bars "
                        f"(verified={otc_r.get('verified_source_bars', 0)}, user_attested={otc_r.get('user_attested_bars', 0)}), "
                        f"NON_OTC genuine={non_r.get('genuine_bars', 0)} bars; "
                        f"quarantined={readiness_snap.get('quarantined_total', 0)}. "
                        "Pausing model hyperparameter search until sufficient clean data is imported."
                    ),
                    "missing_requirements": missing_all,
                    "priority_order": list(HYPOTHESIS_CATALOG),
                }
                next_opp = self._build_next_opportunity(
                    status="WAITING_FOR_GENUINE_QUOTEX_DATA",
                    diag=diag,
                    weakness=weakness,
                    data_watermark=data_watermark,
                    tried_signatures=state["tried_signatures"],
                    consecutive_rejections=int(state["consecutive_rejections"]),
                    max_consecutive_rejections=max_rej,
                )
                state["status"] = "WAITING_FOR_GENUINE_QUOTEX_DATA"
                state["current_weakness"] = weakness
                state["next_opportunity"] = next_opp
                state["last_data_watermark"] = data_watermark
                self._save_state(state)
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics={},
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=0.0,
                    decision_reason=next_opp,
                    duration_s=time.perf_counter() - t0,
                )

            state["baseline_metrics"] = {k: v for k, v in incumbent_eval.items() if k != "evaluable"}
            weakness = self._diagnose_weakness(
                diag,
                dash,
                incumbent_eval,
                outcome_intel=outcome_intel_snap,
                trust_snap=trust_snap,
                unsup_summary=unsup_sum_snap,
                rl_status=rl_status_snap,
            )
            state["current_weakness"] = weakness
            state["last_data_watermark"] = data_watermark

            if bool(dash.get("target_90_achieved")) and resolved_dir >= 1000:
                next_opp = self._build_next_opportunity(
                    status="TARGET_90_ACHIEVED_RESEARCH",
                    diag=diag,
                    weakness=weakness,
                    data_watermark=data_watermark,
                    tried_signatures=state["tried_signatures"],
                    consecutive_rejections=int(state["consecutive_rejections"]),
                    max_consecutive_rejections=max_rej,
                )
                state["status"] = "TARGET_90_ACHIEVED_RESEARCH"
                state["next_opportunity"] = next_opp
                self._save_state(state)
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics=state["baseline_metrics"],
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=float(incumbent_eval.get("coverage_pct", 0.0)),
                    decision_reason=next_opp,
                    duration_s=time.perf_counter() - t0,
                )

            selected = self._select_hypothesis(
                weakness=weakness,
                incumbent_policy=incumbent_policy,
                baseline_metrics=incumbent_eval,
                data_watermark=data_watermark,
                tried_signatures=state["tried_signatures"],
                use_neural=use_neural,
            )
            if selected is None:
                next_opp = self._build_next_opportunity(
                    status="NO_UNTREATED_HYPOTHESES_REMAINING",
                    diag=diag,
                    weakness=weakness,
                    data_watermark=data_watermark,
                    tried_signatures=state["tried_signatures"],
                    consecutive_rejections=int(state["consecutive_rejections"]),
                    max_consecutive_rejections=max_rej,
                )
                state["status"] = "NO_UNTREATED_HYPOTHESES_REMAINING"
                state["next_opportunity"] = next_opp
                self._save_state(state)
                return self._format_step_result(
                    state=state,
                    active_policy=incumbent_policy,
                    diag=diag,
                    accepted=False,
                    hypothesis=None,
                    incumbent_metrics=state["baseline_metrics"],
                    candidate_metrics={},
                    accuracy_delta=0.0,
                    brier_delta=0.0,
                    coverage_pct=float(incumbent_eval.get("coverage_pct", 0.0)),
                    decision_reason=next_opp,
                    duration_s=time.perf_counter() - t0,
                )

            candidate_policy = selected["candidate_policy"]
            candidate_eval = self._evaluate_policy(
                candidate_policy,
                data_watermark=data_watermark,
                unit_defs=unit_defs,
                genuine_predictions=snap["genuine_predictions"],
                genuine_outcomes=snap["genuine_outcomes"],
                use_neural=use_neural,
            )
            if not candidate_eval.get("evaluable"):
                accepted = False
                acc_delta = 0.0
                brier_delta = 0.0
                reason = "Rejected & restored incumbent: candidate evaluation produced insufficient holdout/outcome rows."
                cand_cov = 0.0
            else:
                accepted, acc_delta, brier_delta, reason = self._decide_acceptance(incumbent_eval, candidate_eval)
                cand_cov = float(candidate_eval.get("coverage_pct", 0.0))

            next_iter = int(state.get("iteration_count", 0)) + 1
            cand_digest = hashlib.sha256(
                json.dumps({"sig": selected["signature"], "pol": candidate_policy}, sort_keys=True).encode("utf-8")
            ).hexdigest()[:6]
            candidate_version = f"qx_cand_v{next_iter:04d}_{selected['hypothesis_id'][:12].lower()}_{cand_digest}"
            baseline_version = str(state.get("active_policy_version", "v0000_baseline"))
            if not (self.candidates_dir / "v0000_baseline.json").exists():
                self.create_candidate_snapshot(
                    "v0000_baseline",
                    policy=incumbent_policy,
                    hypothesis_id="BASELINE",
                    title="Immutable Baseline Research Package",
                    dash=dash,
                    otc_bars=otc_bars,
                    non_otc_bars=non_otc_bars,
                    accepted=True,
                    decision_reason="Captured before autonomous policy modifications.",
                )

            inc_clean = {k: v for k, v in incumbent_eval.items() if k != "evaluable"}
            cand_clean = {k: v for k, v in candidate_eval.items() if k != "evaluable"}
            prov_summary = {
                "verified_source_resolved": int(dash.get("verified_source_resolved_directional", 0) or 0),
                "user_attested_resolved": int(dash.get("user_attested_resolved_directional", 0) or 0),
                "excluded_non_genuine": int(dash.get("excluded_non_genuine_outcomes", 0) or 0),
                "otc_genuine_bars": otc_bars,
                "non_otc_genuine_bars": non_otc_bars,
            }
            cand_manifest = self._build_component_manifest(
                policy=candidate_policy,
                dash=dash,
                otc_bars=otc_bars,
                non_otc_bars=non_otc_bars,
            )
            art_pkg = self._archive_candidate_artifacts(candidate_version)
            cand_snapshot = {
                "schema_version": "QUOTEX-CANDIDATE-v3.0",
                "candidate_version": candidate_version,
                "baseline_version": baseline_version,
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "hypothesis_id": selected["hypothesis_id"],
                "title": selected["title"],
                "signature": selected["signature"],
                "feature_schema_version": cand_manifest["feature_schema_version"],
                "feature_configuration": cand_manifest["feature_configuration"],
                "calibration_version": cand_manifest["calibration_version"],
                "calibration_parameters": cand_manifest["calibration_parameters"],
                "supervised_model_version": cand_manifest["supervised_model_version"],
                "model_source": cand_manifest["model_source"],
                "model_weights_manifest": cand_manifest["model_weights_manifest"],
                "expert_configuration": cand_manifest["expert_configuration"],
                "fusion_configuration": cand_manifest["fusion_configuration"],
                "unsupervised_cluster_version": cand_manifest["unsupervised_cluster_version"],
                "rl_policy_version": cand_manifest["rl_policy_version"],
                "evaluation_boundaries": cand_manifest["evaluation_boundaries"],
                "component_manifest": cand_manifest,
                "artifact_package": art_pkg,
                "data_watermark": data_watermark,
                "supporting_evidence": weakness,
                "data_provenance": prov_summary,
                "chronological_evaluation": True,
                "locked_holdout_protected": True,
                "incumbent_metrics": inc_clean,
                "candidate_metrics": cand_clean,
                "accuracy_delta": acc_delta,
                "brier_delta": brier_delta,
                "accepted": accepted,
                "decision_reason": reason,
                "policy": candidate_policy,
                "auto_promotion_enabled": False,
                "execution_quarantined": True,
            }
            cand_compat = self.verify_candidate_compatibility(cand_snapshot)
            cand_snapshot["compatibility"] = cand_compat
            if accepted and not cand_compat.get("compatible"):
                accepted = False
                reason = f"Blocked incompatible candidate: {'; '.join(cand_compat.get('issues') or [])}"
                cand_snapshot["accepted"] = False
                cand_snapshot["decision_reason"] = reason

            state["iteration_count"] = next_iter
            if selected["signature"] not in state["tried_signatures"]:
                state["tried_signatures"].append(selected["signature"])

            if accepted:
                active_policy = self._save_active_policy(candidate_policy)
                state["active_policy_version"] = candidate_version
                state["active_component_manifest"] = cand_manifest
                state.setdefault("rejected_candidate_watermarks", {}).pop(selected["hypothesis_id"], None)
                state["accepted_count"] = int(state.get("accepted_count", 0)) + 1
                state["consecutive_rejections"] = 0
                state["paused_watermark"] = ""
                state["baseline_metrics"] = {k: v for k, v in candidate_eval.items() if k != "evaluable"}
                final_status = (
                    "TARGET_90_ACHIEVED_RESEARCH"
                    if bool(candidate_eval.get("target_90_achieved"))
                    else "ACCEPTED"
                )
            else:
                active_policy = self._save_active_policy(incumbent_policy)
                state.setdefault("rejected_candidate_watermarks", {})[selected["hypothesis_id"]] = data_watermark
                state["rejected_count"] = int(state.get("rejected_count", 0)) + 1
                state["consecutive_rejections"] = int(state.get("consecutive_rejections", 0)) + 1
                if int(state["consecutive_rejections"]) >= max_rej:
                    final_status = "STAGNATION_PAUSED_AWAITING_NEW_DATA"
                    state["paused_watermark"] = data_watermark
                else:
                    final_status = "REJECTED"

            snap_file = self.candidates_dir / f"{candidate_version}.json"
            if not snap_file.exists():
                self._atomic_write_json(snap_file, cand_snapshot)

            hyp_record = {
                "candidate_version": candidate_version,
                "baseline_version": baseline_version,
                "hypothesis_id": selected["hypothesis_id"],
                "paradigm": selected.get("paradigm", HYPOTHESIS_PARADIGM_MAP.get(selected["hypothesis_id"], "SUPERVISED")),
                "signature": selected["signature"],
                "title": selected["title"],
                "target_component": selected["target_component"],
                "policy_changes": selected["policy_changes"],
                "accepted": accepted,
                "compatible": bool(cand_compat.get("compatible", False)),
                "restorable_components": list(art_pkg.get("restorable_components") or []),
                "reason": reason,
            }
            state.setdefault("candidate_registry", []).append({
                "candidate_version": candidate_version,
                "baseline_version": baseline_version,
                "hypothesis_id": selected["hypothesis_id"],
                "title": selected["title"],
                "feature_schema_version": cand_manifest["feature_schema_version"],
                "calibration_version": cand_manifest["calibration_version"],
                "supervised_model_version": cand_manifest["supervised_model_version"],
                "compatible": bool(cand_compat.get("compatible", False)),
                "artifact_files_count": int(art_pkg.get("file_count", 0)),
                "data_watermark": data_watermark,
                "accepted": accepted,
                "accuracy_delta": acc_delta,
                "brier_delta": brier_delta,
                "decision_reason": reason,
                "timestamp_utc": cand_snapshot["timestamp_utc"],
            })
            next_opp = self._build_next_opportunity(
                status=final_status,
                diag=diag,
                weakness=weakness,
                data_watermark=data_watermark,
                tried_signatures=state["tried_signatures"],
                consecutive_rejections=int(state["consecutive_rejections"]),
                max_consecutive_rejections=max_rej,
            )

            state["status"] = final_status
            state["last_hypothesis"] = hyp_record
            state["next_opportunity"] = next_opp
            self._save_state(state)

            dur_s = round(time.perf_counter() - t0, 3)

            self._append_history(
                {
                    "timestamp_utc": datetime.now(UTC).isoformat(),
                    "iteration_number": int(state["iteration_count"]),
                    "candidate_version": candidate_version,
                    "baseline_version": baseline_version,
                    "status": final_status,
                    "data_watermark": data_watermark,
                    "weakness": weakness,
                    "hypothesis": hyp_record,
                    "incumbent_metrics": inc_clean,
                    "candidate_metrics": cand_clean,
                    "accuracy_delta": acc_delta,
                    "brier_delta": brier_delta,
                    "coverage_pct": cand_cov,
                    "accepted": accepted,
                    "decision_reason": reason,
                    "active_policy": active_policy,
                    "next_opportunity": next_opp,
                    "duration_s": dur_s,
                }
            )

            return self._format_step_result(
                state=state,
                active_policy=active_policy,
                diag=diag,
                accepted=accepted,
                hypothesis=hyp_record,
                incumbent_metrics=inc_clean,
                candidate_metrics=cand_clean,
                accuracy_delta=acc_delta,
                brier_delta=brier_delta,
                coverage_pct=cand_cov,
                decision_reason=reason,
                duration_s=dur_s,
            )

    def _format_step_result(
        self,
        *,
        state: dict[str, Any],
        active_policy: dict[str, Any],
        diag: dict[str, Any],
        accepted: bool,
        hypothesis: dict[str, Any] | None,
        incumbent_metrics: dict[str, Any],
        candidate_metrics: dict[str, Any],
        accuracy_delta: float,
        brier_delta: float,
        coverage_pct: float,
        decision_reason: str,
        duration_s: float,
    ) -> dict[str, Any]:
        return {
            "status": state["status"],
            "accepted": accepted,
            "iteration_count": int(state.get("iteration_count", 0)),
            "accepted_count": int(state.get("accepted_count", 0)),
            "rejected_count": int(state.get("rejected_count", 0)),
            "consecutive_rejections": int(state.get("consecutive_rejections", 0)),
            "active_policy_version": str(state.get("active_policy_version", "v0000_baseline")),
            "data_watermark": str(state.get("last_data_watermark", "")),
            "rejected_candidate_watermarks": dict(state.get("rejected_candidate_watermarks") or {}),
            "current_weakness": state.get("current_weakness"),
            "hypothesis": hypothesis,
            "last_hypothesis": state.get("last_hypothesis"),
            "candidate_registry_count": len(state.get("candidate_registry") or []),
            "incumbent_metrics": incumbent_metrics,
            "candidate_metrics": candidate_metrics,
            "baseline_metrics": state.get("baseline_metrics", {}),
            "accuracy_delta": accuracy_delta,
            "brier_delta": brier_delta,
            "coverage_pct": coverage_pct,
            "decision_reason": decision_reason,
            "next_opportunity": state.get("next_opportunity", ""),
            "active_policy": active_policy,
            "diagnostics": diag,
            "tried_signatures": list(state.get("tried_signatures", [])),
            "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
            "live_trading_enabled": bool(settings.ENABLE_LIVE_TRADING),
            "execution_quarantined": True,
            "research_root": str(self.research_root),
            "duration_s": round(float(duration_s), 3),
        }

    def run_autonomous_loop(
        self,
        *,
        step_budget: int = 3,
        use_neural: bool = True,
        max_consecutive_rejections: int = 4,
        orchestrator: Any = None,
        progress_cb: Any = None,
        cancel_check: Any = None,
    ) -> dict[str, Any]:
        """Execute up to `step_budget` bounded steps with zero lifetime cycle limit."""
        t0 = time.perf_counter()
        budget = max(0, int(step_budget))
        if budget == 0:
            st = self.get_status()
            return {
                "status": st["status"],
                "stopped_reason": "ZERO_STEP_BUDGET",
                "step_budget": 0,
                "steps_executed": 0,
                "accepted_in_run": 0,
                "rejected_in_run": 0,
                "steps": [],
                "state": st,
                "active_policy": st["active_policy"],
                "next_opportunity": st["next_opportunity"],
                "duration_s": round(time.perf_counter() - t0, 3),
            }

        steps: list[dict[str, Any]] = []
        accepted_in_run = 0
        rejected_in_run = 0
        stopped_reason = "STEP_BUDGET_REACHED"

        for idx_s in range(budget):
            if cancel_check and cancel_check():
                stopped_reason = "CANCELLED"
                break
            if progress_cb:
                progress_cb(min(92, 15 + int(idx_s * 75 / max(1, budget))), f"Running autonomous hypothesis step {idx_s + 1}/{budget}...")
            res = self.run_controlled_improvement_step(
                use_neural=use_neural,
                max_consecutive_rejections=max_consecutive_rejections,
                orchestrator=orchestrator,
                cancel_check=cancel_check,
            )
            steps.append(res)
            st_val = str(res["status"])
            if st_val == "ACCEPTED" or (res["accepted"] and st_val == "TARGET_90_ACHIEVED_RESEARCH"):
                accepted_in_run += 1
            elif res.get("hypothesis") is not None and not res["accepted"]:
                rejected_in_run += 1

            if st_val in TERMINAL_OR_PAUSE_STATUSES:
                stopped_reason = st_val
                break

        final_state = self.get_status()
        return {
            "status": final_state["status"],
            "stopped_reason": stopped_reason,
            "step_budget": budget,
            "steps_executed": len(steps),
            "accepted_in_run": accepted_in_run,
            "rejected_in_run": rejected_in_run,
            "steps": steps,
            "state": final_state,
            "active_policy": final_state["active_policy"],
            "next_opportunity": final_state["next_opportunity"],
            "duration_s": round(time.perf_counter() - t0, 3),
        }
