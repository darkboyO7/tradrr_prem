"""Phase 4: Unified Learning Orchestrator (Supervised + Unsupervised + RL + Resource Manager).

Coordinates JARVIS Quotex's three complementary learning paradigms strictly under:
- Separated OTC vs NON_OTC tracks (zero cross-track leakage or proxy mixing)
- Resource-aware & dataset-size-aware compute gating (QuotexResourceManager)
- Watermark cache reuse (avoids redundant retraining/discovery)
- Empirical validation before trust (Unsupervised clusters used only when validated;
  RL policies flagged explicitly against baseline; weak systems capped cleanly)
- Permanent execution quarantine & zero auto-promotion
"""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable

import numpy as np
import pandas as pd

from core.config import settings
from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write, get_storage_root
from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine
from intelligence.quotex.quotex_acquisition import QuotexDataAcquisitionEngine
from intelligence.quotex.quotex_dataset_readiness import QuotexDatasetReadinessEngine
from intelligence.quotex.quotex_feature_discovery import QuotexFeatureDiscoveryEngine
from intelligence.quotex.quotex_features import build_quotex_labeled_panel
from intelligence.quotex.quotex_instruments import (
    QuotexInstrumentProfile,
    QuotexOTCClassification,
    get_quotex_symbols_by_track,
)
from intelligence.quotex.quotex_orchestrator import DEFAULT_QUOTEX_RESEARCH_ROOT, QuotexEvolutionOrchestrator
from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider
from intelligence.quotex.quotex_resource_manager import QuotexResourceManager
from intelligence.quotex.quotex_rl_agent import QuotexRLResearchEngine
from intelligence.quotex.quotex_unsupervised import QuotexUnsupervisedEngine

logger = get_logger("quotex_unified_orchestrator")


def _safe_sym_slug(canonical_symbol: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(canonical_symbol)).strip("_").lower()


class QuotexUnifiedLearningOrchestrator:
    """Coordinated multi-paradigm research orchestrator for JARVIS Quotex."""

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
            self.research_root = (st_root / "quotex_research") if st_root is not None else DEFAULT_QUOTEX_RESEARCH_ROOT
        assert_isolated_storage_write(self.research_root)

        self.evolution_dir = self.research_root / "evolution"
        self.evolution_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.evolution_dir / "quotex_unified_state.json"
        self.audit_path = self.evolution_dir / "quotex_unified_audit.jsonl"
        self.lifecycle_checkpoint_path = self.evolution_dir / "quotex_lifecycle_checkpoint.json"
        self._lock = threading.RLock()

        self.resource_mgr = QuotexResourceManager(research_root=self.research_root)
        self.supervised_orch = QuotexEvolutionOrchestrator(provider=self.provider, research_root=self.research_root)
        self.unsupervised = QuotexUnsupervisedEngine(provider=self.provider, research_root=self.research_root)
        self.rl_agent = QuotexRLResearchEngine(research_root=self.research_root)
        self.outcome_intel = QuotexOutcomeIntelligence(provider=self.provider, research_root=self.research_root)
        self.adaptive_trust = QuotexAdaptiveTrustEngine(outcome_intel=self.outcome_intel, research_root=self.research_root)
        self.readiness_engine = QuotexDatasetReadinessEngine(provider=self.provider, research_root=self.research_root)
        self.acquisition_engine = QuotexDataAcquisitionEngine(provider=self.provider)
        self.discovery_engine = QuotexFeatureDiscoveryEngine(provider=self.provider, research_root=self.research_root)

    @staticmethod
    def _assert_governance() -> None:
        if settings.ENABLE_LIVE_TRADING:
            raise PermissionError("Live trading must stay disabled during unified Quotex learning.")
        if settings.ENABLE_MODEL_AUTO_PROMOTION:
            raise PermissionError("Auto-promotion must stay disabled during unified Quotex learning.")

    def _load_state(self) -> dict[str, Any]:
        default = {
            "subsystem": "QUOTEX_UNIFIED_LEARNING",
            "status": "IDLE",
            "unified_cycle_count": 0,
            "tracks": {},
            "instrument_specialists": {},
            "paradigm_contributions": {},
            "condition_suitability": {},
            "auto_promotion_enabled": False,
            "live_trading_enabled": False,
            "execution_quarantined": True,
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }
        if not self.state_path.exists():
            return default
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {**default, **raw}
        except Exception:
            pass
        return default

    def _save_state(self, state: dict[str, Any]) -> None:
        assert_isolated_storage_write(self.state_path)
        state["updated_at_utc"] = datetime.now(UTC).isoformat()
        state["auto_promotion_enabled"] = bool(settings.ENABLE_MODEL_AUTO_PROMOTION)
        state["live_trading_enabled"] = bool(settings.ENABLE_LIVE_TRADING)
        state["execution_quarantined"] = True
        tmp = self.state_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def _append_audit(self, event: str, payload: dict[str, Any]) -> None:
        assert_isolated_storage_write(self.audit_path)
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts_utc": datetime.now(UTC).isoformat(), "event": event, "payload": payload}) + "\n")

    def _collect_track_bundles(
        self,
        track: str,
        timeframe: str,
        *,
        require_genuine_data: bool,
    ) -> tuple[list[dict[str, Any]], int, str]:
        profiles = get_quotex_symbols_by_track(track)
        bundles: list[dict[str, Any]] = []
        skipped_non_genuine = 0
        wm_tokens: list[tuple[str, int, str]] = []
        for prof in profiles:
            b = self.provider.get_candles_and_df(
                prof.canonical_symbol,
                timeframe=timeframe,
                allow_causal_resample=True,
                min_required_bars=40,
            )
            if not b["df"].empty and len(b["df"]) >= 40:
                if require_genuine_data and not b.get("is_genuine_market_data", False):
                    skipped_non_genuine += 1
                    continue
                bundles.append(b)
                wm_tokens.append((prof.canonical_symbol, len(b["df"]), str(b["df"]["timestamp"].iloc[-1])))
        wm_digest = hashlib.sha256(json.dumps(sorted(wm_tokens)).encode("utf-8")).hexdigest()[:12] if wm_tokens else "empty"
        return bundles, skipped_non_genuine, f"{track}_{timeframe}_{wm_digest}"

    @staticmethod
    def _derive_condition_suitability(
        sup_res: dict[str, Any] | None,
        unsup_res: dict[str, Any] | None,
        rl_res: dict[str, Any] | None,
        trust_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sup_ok = bool(sup_res and sup_res.get("status") in ("COMPLETED_BELOW_90", "TARGET_90_ACHIEVED"))
        sup_acc = float(sup_res.get("holdout_accuracy_pct", 0.0)) if sup_ok else 0.0
        sup_brier = float(sup_res.get("brier", 0.25)) if sup_ok else 0.25

        unsup_ok = bool(unsup_res and unsup_res.get("available"))
        unsup_util = bool(unsup_res and unsup_res.get("cluster_predictive_utility_verified"))
        drift = float(unsup_res.get("structural_drift_score", 0.0)) if unsup_ok else 0.0

        rl_ok = bool(rl_res and rl_res.get("available"))
        rl_imp = bool(rl_res and rl_res.get("rl_improved_over_baseline"))
        rl_rew = float(rl_res.get("eval_avg_reward", 0.0)) if rl_ok else 0.0

        # Dynamic adaptive trust caps driven by genuine proven outcomes when >= 12 resolved obs exist
        p_trust = (trust_data or {}).get("paradigm_trust") if isinstance(trust_data, dict) else {}
        base_sup_cap = round(min(1.0, max(0.25, sup_acc / 75.0)) if sup_ok else 0.20, 3)
        base_unsup_cap = 0.45 if unsup_util else (0.15 if unsup_ok else 0.0)
        base_rl_cap = 0.55 if rl_imp else (0.15 if rl_ok else 0.0)

        if isinstance(p_trust, dict) and int((p_trust.get("supervised") or {}).get("n_resolved", 0) or 0) >= 12:
            sup_cap = round(0.50 * base_sup_cap + 0.50 * float(p_trust["supervised"].get("trust_cap", base_sup_cap)), 3)
        else:
            sup_cap = base_sup_cap

        if isinstance(p_trust, dict) and int((p_trust.get("unsupervised") or {}).get("proven_cluster_count", 0) or 0) > 0:
            unsup_cap = round(min(0.60, max(base_unsup_cap, float(p_trust["unsupervised"].get("trust_cap", base_unsup_cap)))), 3)
        elif isinstance(p_trust, dict) and int((p_trust.get("unsupervised") or {}).get("degraded_cluster_count", 0) or 0) > 0:
            unsup_cap = round(min(base_unsup_cap, float(p_trust["unsupervised"].get("trust_cap", 0.12))), 3)
        else:
            unsup_cap = base_unsup_cap

        if isinstance(p_trust, dict) and (
            int((p_trust.get("rl") or {}).get("rl_abstained_count", 0) or 0) >= 12
            or int((p_trust.get("rl") or {}).get("rl_directional_n", 0) or 0) >= 12
        ):
            rl_cap = round(0.50 * base_rl_cap + 0.50 * float(p_trust["rl"].get("trust_cap", base_rl_cap)), 3)
        else:
            rl_cap = base_rl_cap

        trust_caps = {
            "supervised": sup_cap,
            "unsupervised": unsup_cap,
            "rl": rl_cap,
        }
        return {
            "trending_clear": ["SUPERVISED", "UNSUPERVISED" if unsup_util else "STRUCTURE_GUARD"],
            "ranging_or_choppy": ["RL_ABSTENTION" if rl_imp else "CONSERVATIVE_HOLD", "UNSUPERVISED" if unsup_ok else "PATTERN_MEMORY"],
            "high_volatility_or_drift": ["UNSUPERVISED_ANOMALY_GATE", "RL_ABSTENTION" if rl_imp else "FAIL_CLOSED_SHRINKAGE"],
            "trust_caps": trust_caps,
            "summary_metrics": {
                "supervised_holdout_acc_pct": round(sup_acc, 2),
                "supervised_brier": round(sup_brier, 5),
                "unsupervised_utility_verified": unsup_util,
                "unsupervised_drift_score": round(drift, 4),
                "rl_improved_over_baseline": rl_imp,
                "rl_eval_avg_reward": round(rl_rew, 4),
            },
        }

    def run_unified_cycle(
        self,
        *,
        timeframe: str = "5m",
        horizon: str = "15m",
        use_neural: bool = True,
        require_genuine_data: bool = True,
        require_verified_source: bool = False,
        force_retrain: bool = False,
        include_instrument_specialists: bool = True,
        progress_cb: Callable[[int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Coordinate Supervised + Unsupervised + RL research per OTC/NON_OTC track with resource budgeting."""
        t0 = time.perf_counter()
        with self._lock:
            self._assert_governance()
            state = self._load_state()
            cycle_num = int(state.get("unified_cycle_count", 0)) + 1
            tf_clean = str(timeframe or "5m").strip().lower()
            hz_clean = str(horizon or "15m").strip().lower()
            global_neural_enabled = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
            effective_use_neural = bool(use_neural) and global_neural_enabled

            if progress_cb:
                progress_cb(10, "Probing compute resources & Quotex dataset provenance/readiness...")

            self.resource_mgr.probe_hardware(probe_neural_cuda=False)
            readiness_snap = self.readiness_engine.evaluate_readiness(persist=True)
            trust_refresh = self.adaptive_trust.refresh_all_tracks()
            tracks_trust = trust_refresh.get("tracks") or {}
            tracks_out: dict[str, Any] = {}
            specialists_out: dict[str, Any] = dict(state.get("instrument_specialists") or {})
            paradigm_contrib: dict[str, Any] = {}
            cond_suit: dict[str, Any] = {}

            for idx_t, track in enumerate(("OTC", "NON_OTC")):
                if cancel_check and cancel_check():
                    state["status"] = "CANCELLED"
                    self._save_state(state)
                    return state

                base_pct = 20 + idx_t * 35
                if progress_cb:
                    progress_cb(base_pct, f"Analyzing {track} track data, quality & planning compute tier...")

                trk_ready_gate = self.readiness_engine.is_track_ready_for_task(
                    track,
                    task_type="supervised_training",
                    require_genuine_data=require_genuine_data,
                    require_verified_source=require_verified_source,
                )
                if not trk_ready_gate.get("ready") and trk_ready_gate.get("primary_limitation") in (
                    "INDEPENDENT_VERIFIED_SOURCE_MISSING",
                    "DATA_QUALITY_CORRUPTION",
                ):
                    tracks_out[track] = {
                        "track": track,
                        "status": "BLOCKED_DATASET_READINESS",
                        "primary_limitation": trk_ready_gate.get("primary_limitation"),
                        "reason": trk_ready_gate.get("reason"),
                        "raw_bars": 0,
                        "skipped_non_genuine": 0,
                        "dataset_readiness": (readiness_snap.get("tracks") or {}).get(track, trk_ready_gate),
                    }
                    continue

                bundles, skipped_non_gen, wm = self._collect_track_bundles(
                    track, tf_clean, require_genuine_data=require_genuine_data
                )
                if require_verified_source:
                    bundles = [b for b in bundles if bool(b.get("is_independently_verified", False))]
                raw_bars = sum(len(b["df"]) for b in bundles)
                all_gen = bool(bundles) and all(bool(b.get("is_genuine_market_data", False)) for b in bundles)
                last_wm = str((state.get("tracks") or {}).get(track, {}).get("data_watermark", ""))

                if not bundles:
                    tracks_out[track] = {
                        "track": track,
                        "status": "WAITING_FOR_GENUINE_QUOTEX_DATA" if require_genuine_data else "NO_IMPORTED_DATA",
                        "raw_bars": 0,
                        "skipped_non_genuine": skipped_non_gen,
                        "data_watermark": wm,
                        "dataset_readiness": (readiness_snap.get("tracks") or {}).get(track, {}),
                    }
                    continue

                built = build_quotex_labeled_panel(
                    bundles,
                    timeframe=tf_clean,
                    horizon_label=hz_clean,
                    min_total_rows_for_split=60,
                )
                panel: pd.DataFrame = built.get("panel", pd.DataFrame())
                feat_cols: list[str] = list(built.get("feature_cols") or [])
                post_rows = int(len(panel))

                plan = self.resource_mgr.plan_workload(
                    otc_track=track,
                    bar_count=raw_bars,
                    post_warmup_rows=post_rows,
                    genuinely_verified=all_gen,
                    data_watermark=wm,
                    last_cached_watermark=last_wm,
                    force_retrain=force_retrain,
                    requested_use_neural=effective_use_neural,
                    require_genuine_data=require_genuine_data,
                )

                if plan.get("skip_redundant_retrain"):
                    cached = dict((state.get("tracks") or {}).get(track, {}))
                    cached["cache_reused"] = True
                    cached["resource_plan"] = plan
                    tracks_out[track] = cached
                    self.resource_mgr.record_task_telemetry(
                        task_name=f"unified_{track.lower()}",
                        compute_tier="CACHED_REUSE",
                        duration_s=0.0,
                        skipped_cached=True,
                    )
                    continue

                t_track = time.perf_counter()
                sup_res: dict[str, Any] | None = None
                unsup_res: dict[str, Any] | None = None
                rl_res: dict[str, Any] | None = None

                # 1) Supervised (when >= 160 post-warmup rows)
                if plan.get("allow_gbdt") and post_rows >= 160:
                    if progress_cb:
                        progress_cb(base_pct + 10, f"Training {track} supervised GBDT/Neural ensemble...")
                    unit = {
                        "unit_id": f"QX_{track}_{tf_clean.upper()}_H_{hz_clean.upper()}",
                        "otc_track": track,
                        "timeframe": tf_clean,
                        "horizon_label": hz_clean,
                    }
                    sup_res = self.supervised_orch._train_single_unit(
                        unit,
                        use_neural=bool(plan.get("allow_neural", False)) and global_neural_enabled,
                        require_genuine_data=require_genuine_data,
                        random_state=42 + cycle_num,
                    )

                    # Optional Instrument-Specific Specialists when individual symbol has >= 180 post-warmup rows
                    if include_instrument_specialists:
                        for b in bundles:
                            sym = b["profile"].canonical_symbol
                            b_panel = build_quotex_labeled_panel(
                                [b],
                                timeframe=tf_clean,
                                horizon_label=hz_clean,
                                min_total_rows_for_split=180,
                            )
                            if b_panel.get("sufficient"):
                                sp_unit = {
                                    "unit_id": f"INST_{_safe_sym_slug(sym).upper()}_{tf_clean.upper()}_{hz_clean.upper()}",
                                    "otc_track": track,
                                    "canonical_symbol": sym,
                                    "timeframe": tf_clean,
                                    "horizon_label": hz_clean,
                                }
                                sp_res = self.supervised_orch._train_single_unit(
                                    sp_unit,
                                    use_neural=False,  # Keep specialist fast & bounded
                                    require_genuine_data=require_genuine_data,
                                    random_state=142 + cycle_num,
                                )
                                specialists_out[sp_unit["unit_id"]] = sp_res

                # 2) Unsupervised Discovery (when >= 60 post-warmup rows)
                if plan.get("allow_unsupervised") and not panel.empty and feat_cols:
                    if progress_cb:
                        progress_cb(base_pct + 20, f"Running {track} unsupervised clustering & drift discovery...")
                    try:
                        unsup_res = self.unsupervised.fit_and_discover(
                            otc_classification=track,
                            feature_df=panel,
                            feature_cols=feat_cols,
                            random_state=42 + cycle_num,
                        )
                        retire_res = self.unsupervised.retire_unhelpful_clusters(
                            otc_classification=track,
                            cluster_trust_map=(tracks_trust.get(track) or {}).get("clusters"),
                        )
                        if isinstance(unsup_res, dict) and retire_res.get("available"):
                            unsup_res["retired_cluster_ids"] = retire_res.get("retired_cluster_ids", [])
                            unsup_res["newly_retired_clusters"] = retire_res.get("newly_retired", [])
                    except Exception as exc:
                        unsup_res = {"available": False, "error": str(exc)}

                # 3) Reinforcement Learning Research (when >= 60 post-warmup rows)
                if plan.get("allow_rl") and not panel.empty:
                    if progress_cb:
                        progress_cb(base_pct + 28, f"Evaluating {track} RL LinUCB + Conservative Double-Q...")
                    try:
                        rl_res = self.rl_agent.train_and_evaluate(
                            otc_classification=track,
                            panel_df=panel,
                        )
                    except Exception as exc:
                        rl_res = {"available": False, "error": str(exc)}

                # 3B) Genuine Resolved-Outcome RL Trajectory Policy Update (zero synthetic trajectory fabrication)
                outcome_rl_res: dict[str, Any] | None = None
                try:
                    from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator

                    ev_outcomes = QuotexOutcomeEvaluator.for_provider(self.provider).get_outcomes()
                    outcome_rl_res = self.rl_agent.train_from_resolved_outcomes(
                        ev_outcomes,
                        otc_classification=track,
                        genuine_only=True,
                    )
                except Exception as exc:
                    outcome_rl_res = {"available": False, "error": str(exc)}

                # 4) Stage 10 Causal Feature & Pattern Motif Discovery
                disc_res: dict[str, Any] | None = None
                if plan.get("allow_unsupervised") and not panel.empty and feat_cols:
                    if progress_cb:
                        progress_cb(base_pct + 32, f"Discovering causal {track} interaction features & motifs...")
                    try:
                        disc_res = self.discovery_engine.discover_for_panel(
                            panel,
                            feat_cols,
                            otc_track=track,
                            target_context="UNIFIED_LEARNING_CYCLE",
                            persist=True,
                        )
                    except Exception as exc:
                        disc_res = {"status": "ERROR", "error": str(exc), "retained_count": 0}

                dur_t = round(time.perf_counter() - t_track, 3)
                self.resource_mgr.record_task_telemetry(
                    task_name=f"unified_{track.lower()}",
                    compute_tier=str(plan.get("compute_tier", "UNKNOWN")),
                    duration_s=dur_t,
                    skipped_cached=False,
                    details={"post_warmup_rows": post_rows, "allow_neural": bool(plan.get("allow_neural"))},
                )

                suit = self._derive_condition_suitability(sup_res, unsup_res, rl_res, trust_data=tracks_trust.get(track))
                paradigm_contrib[track] = suit["summary_metrics"]
                cond_suit[track] = suit

                tracks_out[track] = {
                    "track": track,
                    "status": "UNIFIED_COMPLETED" if (sup_res or unsup_res or rl_res) else "INSUFFICIENT_POST_WARMUP_ROWS",
                    "raw_bars": raw_bars,
                    "post_warmup_rows": post_rows,
                    "genuinely_verified": all_gen,
                    "data_watermark": wm,
                    "cache_reused": False,
                    "resource_plan": plan,
                    "supervised": sup_res,
                    "unsupervised": unsup_res,
                    "rl": rl_res,
                    "outcome_trajectory_rl": outcome_rl_res,
                    "discovery": disc_res,
                    "adaptive_trust": tracks_trust.get(track, {}),
                    "dataset_readiness": (readiness_snap.get("tracks") or {}).get(track, {}),
                    "pillar_readiness": ((readiness_snap.get("tracks") or {}).get(track) or {}).get("pillar_readiness", {}),
                    "suitability": suit,
                    "duration_s": dur_t,
                }

            active_tracks = [t for t in tracks_out.values() if t.get("status") == "UNIFIED_COMPLETED"]
            overall_status = (
                "UNIFIED_ACTIVE"
                if active_tracks
                else ("WAITING_FOR_GENUINE_QUOTEX_DATA" if require_genuine_data else "INSUFFICIENT_DATA")
            )

            state["unified_cycle_count"] = cycle_num
            state["status"] = overall_status
            state["tracks"] = tracks_out
            state["instrument_specialists"] = specialists_out
            state["paradigm_contributions"] = paradigm_contrib
            state["condition_suitability"] = cond_suit
            state["last_duration_s"] = round(time.perf_counter() - t0, 3)

            self._append_audit("UNIFIED_LEARNING_CYCLE", {
                "cycle": cycle_num,
                "status": overall_status,
                "tracks": {k: v.get("status") for k, v in tracks_out.items()},
                "duration_s": state["last_duration_s"],
            })
            self._save_state(state)
            if progress_cb:
                progress_cb(100, f"Unified learning cycle {cycle_num} complete ({overall_status}).")
            return state

    def evaluate_unified_inference(
        self,
        *,
        profile: QuotexInstrumentProfile,
        structure: dict[str, Any],
        feat_df: pd.DataFrame | None,
        pred_p_up: float,
        pred_edge: float,
        expert_disagreement: float,
        dae_anomaly_score: float | None = None,
        uncertainty_score: float | None = None,
        reference_cutoff_utc: datetime | None = None,
        external_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Lightweight causal read-only coordination of Unsupervised discovery + RL advice + Supervised odds."""
        track = profile.analysis_track
        sup_dir = "BUY" if pred_p_up > 0.5 else "SELL"

        trust_track = self.adaptive_trust.compute_track_trust(
            track,
            reference_cutoff_utc=reference_cutoff_utc,
            persist=False,
        )
        cluster_trust_map = trust_track.get("clusters") if isinstance(trust_track.get("clusters"), dict) else None

        unsup_snap: dict[str, Any] = {
            "available": False,
            "otc_track": track,
            "cluster_id": None,
            "is_unknown_market_condition": False,
            "isolation_anomaly_score": 0.0,
            "structural_drift_score": 0.0,
            "emerging_pattern_flag": False,
            "regime_transition_detected": False,
            "regime_transition_velocity": 0.0,
            "cluster_predictive_utility_verified": False,
            "current_cluster_validated": False,
            "confidence_penalty": 0.0,
            "unsupervised_caution_notes": [],
        }
        if feat_df is not None and not feat_df.empty:
            try:
                unsup_snap = self.unsupervised.score_current_state(
                    otc_classification=track,
                    feature_row_df=feat_df.tail(24),
                    dae_anomaly_score=dae_anomaly_score,
                    resolved_cluster_trust=cluster_trust_map,
                    external_context=external_context,
                )
            except Exception as exc:
                logger.warning("Unsupervised scoring failed during unified inference for %s: %s", profile.canonical_symbol, exc)

        ext_ev_risk = 0.0
        ext_unc = 0.0
        if isinstance(external_context, dict):
            ext_ev = external_context.get("economic_events") or {}
            ext_ev_risk = float(ext_ev.get("event_risk_score", 0.0) or 0.0)
            ext_unc = float(external_context.get("context_uncertainty", 0.0) or 0.0)

        is_unknown = bool(unsup_snap.get("is_unknown_market_condition", False))
        rl_ctx = {
            "trend_dir": float(structure.get("momentum_score", 0.0)),
            "edge": float(pred_edge),
            "stability": float(structure.get("regime_stability_score", 0.5)),
            "vol_norm": float(structure.get("natr_14_pct", 0.1)) / 0.5,
            "rsi_ext": (float(structure.get("rsi_14", 50.0)) - 50.0) / 50.0,
            "is_otc": 1.0 if profile.otc_classification == QuotexOTCClassification.OTC else 0.0,
            "unsup_novelty": 1.0 if is_unknown else float(unsup_snap.get("isolation_anomaly_score", 0.0)),
            "spread_norm": min(2.0, float(structure.get("roll_effective_spread_bps", 1.5)) / 5.0),
            "time_session_score": 1.0 if structure.get("liquidity_state") in ("PEAK_OVERLAP_LIQUID", "ACTIVE_LIQUID", "SYNTHETIC_BROKER_PRICING") else 0.5,
            "uncertainty": float(uncertainty_score if uncertainty_score is not None else structure.get("structural_uncertainty", 0.5)),
            "ext_event_risk": ext_ev_risk,
            "ext_uncertainty": ext_unc,
            "regime": str(structure.get("regime", "RANGING")),
            "is_unknown_regime": is_unknown,
        }
        rl_rec = self.rl_agent.recommend_action(otc_classification=track, context=rl_ctx)

        cautions: list[str] = list(unsup_snap.get("unsupervised_caution_notes") or [])
        rl_available = bool(rl_rec.get("available"))
        rl_abstain = bool(rl_rec.get("should_abstain", False)) if rl_available else False
        sup_directional = pred_edge >= (0.14 if track == "OTC" else 0.11)

        disagreement_flags: list[str] = []
        if rl_available and rl_abstain and sup_directional:
            disagreement_flags.append(f"RL_WAIT_VS_SUPERVISED_{sup_dir}")
        if is_unknown:
            disagreement_flags.append("UNSUPERVISED_UNKNOWN_MARKET_CONDITION")
            cautions.append("Unsupervised novelty detector flagged unfamiliar / HDBSCAN-noise market regime.")
        if bool(unsup_snap.get("regime_transition_detected")):
            disagreement_flags.append("UNSUPERVISED_CLUSTER_TRANSITION")
        if float(unsup_snap.get("structural_drift_score", 0.0)) >= 0.45:
            disagreement_flags.append("STRUCTURAL_DISTRIBUTION_DRIFT")
            cautions.append(
                f"Structural regime drift detected (drift={float(unsup_snap.get('structural_drift_score', 0.0)):.2f})."
            )

        n_flags = len(disagreement_flags)
        paradigm_agreement = round(max(0.0, 1.0 - 0.25 * n_flags - 0.40 * min(1.0, expert_disagreement)), 3)
        dominant_paradigm = (
            "RL_ABSTENTION_GUARD"
            if (rl_available and rl_abstain and rl_rec.get("rl_improved_over_baseline"))
            else ("UNSUPERVISED_ANOMALY_FILTER" if is_unknown else "SUPERVISED_ENSEMBLE")
        )

        return {
            "otc_track": track,
            "supervised": {
                "direction": sup_dir,
                "p_up": round(float(pred_p_up), 4),
                "edge": round(float(pred_edge), 4),
                "expert_disagreement": round(float(expert_disagreement), 4),
            },
            "unsupervised": unsup_snap,
            "rl": rl_rec,
            "adaptive_trust": trust_track.get("paradigm_trust", {}),
            "external_context_summary": (
                {
                    "overall_freshness": external_context.get("overall_freshness"),
                    "directional_bias_score": external_context.get("directional_bias_score"),
                    "candle_vs_external_agreement": external_context.get("candle_vs_external_agreement"),
                    "volatility_context": external_context.get("volatility_context"),
                    "provider_failure_count": external_context.get("provider_failure_count"),
                }
                if isinstance(external_context, dict) and external_context
                else {}
            ),
            "cluster_validated_for_nudge": bool(unsup_snap.get("current_cluster_validated", False)),
            "cross_paradigm_disagreement_flags": disagreement_flags,
            "paradigm_agreement_score": paradigm_agreement,
            "dominant_paradigm": dominant_paradigm,
            "unified_cautions": cautions,
            "execution_quarantined": True,
        }

    def get_unified_telemetry(self) -> dict[str, Any]:
        """Aggregate live status across all 3 learning paradigms, adaptive trust, outcomes & resources."""
        state = self._load_state()
        outcome_snap = self.outcome_intel.analyze_outcomes(genuine_only=True, persist_snapshot=False)
        otc_trust = self.adaptive_trust.compute_track_trust("OTC", persist=False, outcome_snapshot=outcome_snap)
        non_trust = self.adaptive_trust.compute_track_trust("NON_OTC", persist=False, outcome_snapshot=outcome_snap)
        ext_caps: dict[str, Any] = {}
        fusion_tel: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_external_context import QuotexExternalContextEngine
            from intelligence.quotex.quotex_fusion_engine import QuotexPredictiveFusionEngine

            ext_caps = QuotexExternalContextEngine(research_root=self.research_root).get_provider_capabilities_and_health()
            fusion_tel = QuotexPredictiveFusionEngine(trust_engine=self.adaptive_trust, research_root=self.research_root).get_fusion_telemetry()
        except Exception as exc:
            logger.warning("Failed to collect external/fusion telemetry for unified summary: %s", exc)
            ext_caps = {"error": str(exc)}
            fusion_tel = {"error": str(exc)}

        mon_snap: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_diagnostics import QuotexDiagnosticsEngine

            mon_snap = QuotexDiagnosticsEngine(provider=self.provider).run_diagnostics().get("intelligence_monitoring") or {}
        except Exception as exc:
            logger.warning("Failed to compute intelligence monitoring telemetry: %s", exc)
            mon_snap = {"deterioration_classification": "ERROR", "error": str(exc)}

        readiness_now = self.readiness_engine.evaluate_readiness(persist=False)
        unsup_sum = self.unsupervised.get_discovery_summary()
        rl_sum = self.rl_agent.get_rl_status()
        sup_tel = self.supervised_orch.get_telemetry()
        pillar_by_trk = readiness_now.get("pillar_readiness_by_track") or {}

        return {
            **state,
            "lifecycle_status": self.get_lifecycle_status(),
            "intelligence_monitoring": mon_snap,
            "external_context_capabilities": ext_caps,
            "fusion_telemetry": fusion_tel,
            "supervised_telemetry": sup_tel,
            "unsupervised_summary": unsup_sum,
            "rl_status": rl_sum,
            "resource_telemetry": self.resource_mgr.get_resource_telemetry(),
            "outcome_intelligence": outcome_snap,
            "dataset_readiness": readiness_now,
            "pillar_readiness": pillar_by_trk,
            "acquisition_status": self.acquisition_engine.get_acquisition_status(),
            "feature_discovery": self.discovery_engine.get_discovery_summary(),
            "adaptive_trust": {
                "genuine_only": True,
                "min_proven_observations": 12,
                "tracks": {
                    "OTC": otc_trust,
                    "NON_OTC": non_trust,
                },
            },
        }

    def _load_lifecycle_checkpoint(self) -> dict[str, Any]:
        default = {
            "schema_version": "QUOTEX-LIFECYCLE-v2.0",
            "status": "IDLE",
            "cycle_count": 0,
            "active_run_id": "",
            "active_run_completed_phases": [],
            "active_run_phase_results": {},
            "skipped_phases_on_recovery": [],
            "interrupted_recovery_count": 0,
            "resumed_from_interruption": False,
            "current_phase": "IDLE",
            "last_completed_phase": "NONE",
            "operational_health": "READY",
            "last_cycle_started_utc": None,
            "last_cycle_completed_utc": None,
            "last_duration_s": 0.0,
            "last_summary": {},
            "execution_quarantined": True,
            "auto_promotion_enabled": False,
        }
        if not self.lifecycle_checkpoint_path.exists():
            return default
        try:
            raw = json.loads(self.lifecycle_checkpoint_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = {**default, **raw}
                if not isinstance(merged.get("active_run_completed_phases"), list):
                    merged["active_run_completed_phases"] = []
                if not isinstance(merged.get("active_run_phase_results"), dict):
                    merged["active_run_phase_results"] = {}
                if not isinstance(merged.get("skipped_phases_on_recovery"), list):
                    merged["skipped_phases_on_recovery"] = []
                return merged
        except Exception:
            pass
        return default

    def _save_lifecycle_checkpoint(self, checkpoint: dict[str, Any]) -> None:
        assert_isolated_storage_write(self.lifecycle_checkpoint_path)
        checkpoint["updated_at_utc"] = datetime.now(UTC).isoformat()
        checkpoint["execution_quarantined"] = True
        checkpoint["auto_promotion_enabled"] = bool(settings.ENABLE_MODEL_AUTO_PROMOTION)
        tmp = self.lifecycle_checkpoint_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(checkpoint, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.lifecycle_checkpoint_path)

    def get_lifecycle_status(self) -> dict[str, Any]:
        """Return persistent continuous intelligence lifecycle checkpoint and operational health."""
        with self._lock:
            return self._load_lifecycle_checkpoint()

    def run_continuous_lifecycle_cycle(
        self,
        *,
        symbols: list[str] | None = None,
        timeframe: str = "5m",
        horizon: str = "15m",
        horizons: tuple[str, ...] = ("5m", "15m", "30m", "1h"),
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        use_neural: bool = True,
        require_genuine_data: bool = True,
        allow_prediction_persistence: bool = True,
        run_autonomous_step: bool = True,
        include_external_research: bool = True,
        refresh_external_public_data: bool = False,
        progress_cb: Callable[[int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Execute one phase-idempotent, crash-recoverable continuous intelligence lifecycle cycle."""
        t0 = time.perf_counter()
        _phase_order = (
            "ACQUISITION",
            "VALIDATION_AND_READINESS",
            "PREDICTION_AND_RECORDING",
            "OUTCOME_RESOLUTION",
            "THREE_PILLAR_LEARNING",
            "CANDIDATE_EVOLUTION",
        )
        with self._lock:
            self._assert_governance()
            cp = self._load_lifecycle_checkpoint()
            was_interrupted = cp.get("status") in ("IN_PROGRESS", "INTERRUPTED_ERROR")
            if was_interrupted:
                cp["interrupted_recovery_count"] = int(cp.get("interrupted_recovery_count", 0)) + 1
                self.acquisition_engine.recover_interrupted_acquisition()
                done_phases = set(str(x) for x in (cp.get("active_run_completed_phases") or []))
                last_done = str(cp.get("last_completed_phase", "NONE"))
                if not done_phases and last_done in _phase_order:
                    idx_d = _phase_order.index(last_done)
                    done_phases.update(_phase_order[: idx_d + 1])
                if not cp.get("active_run_id"):
                    cp["active_run_id"] = f"recovered_cycle_{int(cp.get('cycle_count', 0))}"
                if int(cp.get("cycle_count", 0) or 0) == 0:
                    cp["cycle_count"] = 1
            else:
                done_phases = set()
                cp["cycle_count"] = int(cp.get("cycle_count", 0)) + 1
                cp["active_run_id"] = f"cycle_{cp['cycle_count']}_{int(time.time())}"
                cp["active_run_completed_phases"] = []
                cp["active_run_phase_results"] = {}
                cp["last_completed_phase"] = "NONE"

            skipped_on_recovery: list[str] = []
            phase_cache: dict[str, Any] = dict(cp.get("active_run_phase_results") or {})
            cp["status"] = "IN_PROGRESS"
            cp["resumed_from_interruption"] = bool(was_interrupted)
            cp["last_cycle_started_utc"] = datetime.now(UTC).isoformat()
            cp["current_phase"] = "ACQUISITION"
            self._save_lifecycle_checkpoint(cp)

            def _cancelled(phase: str) -> dict[str, Any]:
                cp["status"] = "CANCELLED"
                cp["current_phase"] = phase
                cp["operational_health"] = "CANCELLED_SAFE"
                cp["last_duration_s"] = round(time.perf_counter() - t0, 3)
                self._save_lifecycle_checkpoint(cp)
                return dict(cp)

            def _mark_phase_done(p_name: str, summary_obj: Any) -> None:
                done_phases.add(p_name)
                comp = [x for x in _phase_order if x in done_phases]
                phase_cache[p_name] = summary_obj
                cp["active_run_completed_phases"] = comp
                cp["active_run_phase_results"] = phase_cache
                cp["last_completed_phase"] = p_name
                self._save_lifecycle_checkpoint(cp)

            try:
                # 1-3. Acquisition, validation, provenance & dataset readiness
                if "ACQUISITION" in done_phases:
                    skipped_on_recovery.append("ACQUISITION")
                    inbox_res = dict(phase_cache.get("ACQUISITION") or {"ingested_count": 0, "skipped_duplicate_count": 0, "skipped_on_recovery": True})
                else:
                    if progress_cb:
                        progress_cb(10, "Lifecycle [1/5]: Recovering & scanning Quotex acquisition inbox...")
                    inbox_res = self.acquisition_engine.scan_and_ingest_inbox(
                        attest_genuine_export=attest_genuine_export,
                        source_timezone=source_timezone,
                        cancel_check=cancel_check,
                    )
                    if cancel_check and cancel_check():
                        return _cancelled("ACQUISITION")
                    cp["current_phase"] = "VALIDATION_AND_READINESS"
                    _mark_phase_done("ACQUISITION", {
                        "ingested_count": int(inbox_res.get("ingested_count", 0) or 0),
                        "skipped_duplicate_count": int(inbox_res.get("skipped_duplicate_count", 0) or 0),
                    })

                if "VALIDATION_AND_READINESS" in done_phases and isinstance(phase_cache.get("VALIDATION_AND_READINESS"), dict):
                    skipped_on_recovery.append("VALIDATION_AND_READINESS")
                    readiness_snap = dict(phase_cache["VALIDATION_AND_READINESS"])
                else:
                    readiness_snap = self.readiness_engine.evaluate_readiness(persist=True)
                    _mark_phase_done("VALIDATION_AND_READINESS", {
                        "imported_instrument_count": int(readiness_snap.get("imported_instrument_count", 0) or 0),
                        "quarantined_total": int(readiness_snap.get("quarantined_total", 0) or 0),
                    })

                # 4-8. Structure, features, external context, fusion & multi-horizon predictions
                from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
                from intelligence.quotex.quotex_prediction import QuotexPredictionEngine

                tf_clean = str(timeframe or "5m").strip().lower()
                hz_clean = str(horizon or "15m").strip().lower()
                evaluator = QuotexOutcomeEvaluator.for_provider(self.provider)
                if "PREDICTION_AND_RECORDING" in done_phases:
                    skipped_on_recovery.append("PREDICTION_AND_RECORDING")
                    cached_p = phase_cache.get("PREDICTION_AND_RECORDING") or {}
                    preds_recorded = int(cached_p.get("predictions_recorded", 0) or 0)
                    preds_deduplicated = int(cached_p.get("predictions_deduplicated", 0) or 0)
                    per_symbol_signals = dict(cached_p.get("per_symbol_signals") or {})
                else:
                    if progress_cb:
                        progress_cb(30, "Lifecycle [2/5]: Generating & recording multi-horizon predictions...")
                    cp["current_phase"] = "PREDICTION_AND_RECORDING"
                    self._save_lifecycle_checkpoint(cp)

                    target_syms = list(symbols or []) or sorted({
                        str(m.get("canonical_symbol", ""))
                        for m in self.provider.importer.list_imported_series()
                        if m.get("canonical_symbol")
                    })
                    pred_engine = QuotexPredictionEngine(
                        provider=self.provider,
                        models_dir=self.research_root / "models",
                    )
                    preds_recorded = 0
                    preds_deduplicated = 0
                    per_symbol_signals = {}
                    try:
                        for sym in target_syms:
                            if cancel_check and cancel_check():
                                return _cancelled("PREDICTION_AND_RECORDING")
                            mh = pred_engine.predict_multi_horizon(
                                sym,
                                timeframe=tf_clean,
                                horizons=horizons,
                                record_telemetry=False,
                            )
                            p_map = mh.get("predictions_by_horizon") or {}
                            primary_p = p_map.get(hz_clean) or next(iter(p_map.values()), {})
                            if isinstance(primary_p, dict):
                                per_symbol_signals[sym] = str(primary_p.get("signal", "NO_TRADE"))
                            if not allow_prediction_persistence:
                                continue
                            for _hz_key, p_dict in p_map.items():
                                if not isinstance(p_dict, dict):
                                    continue
                                is_gen_p = bool(p_dict.get("is_genuine_market_data", False))
                                if require_genuine_data and not is_gen_p:
                                    continue
                                rec_p = evaluator.record_prediction(p_dict)
                                if rec_p.get("duplicate_prevented"):
                                    preds_deduplicated += 1
                                else:
                                    preds_recorded += 1
                    finally:
                        pred_engine.clear_caches()
                    _mark_phase_done("PREDICTION_AND_RECORDING", {
                        "predictions_recorded": preds_recorded,
                        "predictions_deduplicated": preds_deduplicated,
                        "per_symbol_signals": per_symbol_signals,
                    })

                # 9-10. Subsequent-candle outcome resolution & automatic intelligence refresh
                if "OUTCOME_RESOLUTION" in done_phases:
                    skipped_on_recovery.append("OUTCOME_RESOLUTION")
                    res_outcomes = dict(phase_cache.get("OUTCOME_RESOLUTION") or {"newly_resolved": 0, "still_pending": 0, "memory_recorded_count": 0, "memory_errors": [], "refresh_errors": [], "skipped_on_recovery": True})
                else:
                    if progress_cb:
                        progress_cb(52, "Lifecycle [3/5]: Resolving pending outcomes from closed bars...")
                    if cancel_check and cancel_check():
                        return _cancelled("OUTCOME_RESOLUTION")
                    cp["current_phase"] = "OUTCOME_RESOLUTION"
                    self._save_lifecycle_checkpoint(cp)
                    res_outcomes = evaluator.resolve_pending_outcomes(self.provider, refresh_intelligence=True)
                    _mark_phase_done("OUTCOME_RESOLUTION", {
                        "newly_resolved": int(res_outcomes.get("newly_resolved", 0) or 0),
                        "still_pending": int(res_outcomes.get("still_pending", 0) or 0),
                        "memory_recorded_count": int(res_outcomes.get("memory_recorded_count", 0) or 0),
                        "memory_errors": list(res_outcomes.get("memory_errors") or []),
                        "refresh_errors": list(res_outcomes.get("refresh_errors") or []),
                    })

                # 11. Unified 3-Pillar update + unhelpful cluster retirement
                if "THREE_PILLAR_LEARNING" in done_phases:
                    skipped_on_recovery.append("THREE_PILLAR_LEARNING")
                    uni_res = dict(phase_cache.get("THREE_PILLAR_LEARNING") or {"status": "SKIPPED_ON_RECOVERY"})
                else:
                    if progress_cb:
                        progress_cb(72, "Lifecycle [4/5]: Updating Supervised, Unsupervised & RL pillars...")
                    if cancel_check and cancel_check():
                        return _cancelled("THREE_PILLAR_LEARNING")
                    cp["current_phase"] = "THREE_PILLAR_LEARNING"
                    self._save_lifecycle_checkpoint(cp)

                    uni_res = self.run_unified_cycle(
                        timeframe=tf_clean,
                        horizon=hz_clean,
                        use_neural=bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)),
                        require_genuine_data=require_genuine_data,
                        cancel_check=cancel_check,
                    )
                    _mark_phase_done("THREE_PILLAR_LEARNING", {"status": uni_res.get("status", "UNKNOWN")})

                # 12-15. Evidence-driven candidate hypothesis evaluation & versioning
                evo_res: dict[str, Any] = {}
                if run_autonomous_step:
                    if "CANDIDATE_EVOLUTION" in done_phases:
                        skipped_on_recovery.append("CANDIDATE_EVOLUTION")
                        evo_res = dict(phase_cache.get("CANDIDATE_EVOLUTION") or {"status": "SKIPPED_ON_RECOVERY"})
                    else:
                        if progress_cb:
                            progress_cb(88, "Lifecycle [5/5]: Running evidence-driven candidate evolution...")
                        if cancel_check and cancel_check():
                            return _cancelled("CANDIDATE_EVOLUTION")
                        cp["current_phase"] = "CANDIDATE_EVOLUTION"
                        self._save_lifecycle_checkpoint(cp)

                        from intelligence.quotex.quotex_autonomous_controller import QuotexAutonomousDevelopmentController

                        auto_ctrl = QuotexAutonomousDevelopmentController(
                            provider=self.provider,
                            research_root=self.research_root,
                        )
                        try:
                            evo_res = auto_ctrl.run_controlled_improvement_step(
                                use_neural=bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)),
                                orchestrator=self.supervised_orch,
                                cancel_check=cancel_check,
                            )
                        finally:
                            auto_ctrl.clear_caches()
                        _mark_phase_done("CANDIDATE_EVOLUTION", {
                            "status": evo_res.get("status", "UNKNOWN"),
                            "active_policy_version": evo_res.get("active_policy_version"),
                            "hypothesis": evo_res.get("hypothesis"),
                        })

                mon_now: dict[str, Any] = {}
                try:
                    from intelligence.quotex.quotex_diagnostics import QuotexDiagnosticsEngine

                    mon_now = QuotexDiagnosticsEngine(provider=self.provider).run_diagnostics().get("intelligence_monitoring") or {}
                except Exception as exc:
                    logger.warning("Lifecycle diagnostics check failed cleanly: %s", exc)
                    mon_now = {"deterioration_classification": "ERROR", "error": str(exc)}

                res_mem_err = list(res_outcomes.get("memory_errors") or [])
                res_ref_err = list(res_outcomes.get("refresh_errors") or [])
                det_cls = str(mon_now.get("deterioration_classification", "HEALTHY"))
                if res_mem_err or res_ref_err:
                    op_health = "DEGRADED_PERSISTENCE_ERROR"
                elif det_cls in ("DATA_DEFECT_OR_OUTAGE", "MIXED_DATA_DEFECT_AND_MARKET_SHIFT"):
                    op_health = "DEGRADED_DATA_OR_OUTAGE"
                elif det_cls == "MARKET_SHIFT_OR_MODEL_DRIFT":
                    op_health = "CAUTION_DRIFT_DETECTED"
                else:
                    op_health = "HEALTHY"

                # 16. Isolated External Public Data Research (EXTERNAL_FOREX / EXTERNAL_CRYPTO only; never mixed with Quotex)
                ext_research_summary: dict[str, Any] = {"status": "SKIPPED_DISABLED"}
                if include_external_research:
                    try:
                        from intelligence.data_sources import get_datasets_raw_dir, get_intelligence_root
                        from intelligence.market_experts import run_external_continuous_research_cycle

                        raw_ext_dir = get_datasets_raw_dir()
                        has_ext_files = raw_ext_dir.exists() and (
                            any(raw_ext_dir.glob("FX_*.parquet")) or any(raw_ext_dir.glob("CRYPTO_*.parquet"))
                        )
                        if refresh_external_public_data or has_ext_files:
                            ext_out = run_external_continuous_research_cycle(
                                acquire_first=bool(refresh_external_public_data),
                                incremental=True,
                                use_neural=bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)),
                                cancel_check=cancel_check,
                            )
                            st_ext = ext_out.get("research_state") or {}
                            ext_research_summary = {
                                "status": st_ext.get("status", "UNKNOWN"),
                                "cycle_count": int(st_ext.get("cycle_count", 0) or 0),
                                "track_summaries": st_ext.get("track_summaries", {}),
                                "active_policy": (ext_out.get("active_policy") or {}).get("version_id"),
                                "quotex_isolated": True,
                            }
                        else:
                            ext_research_summary = {"status": "SKIPPED_NO_EXTERNAL_DATASETS_IN_STORE", "quotex_isolated": True}
                    except Exception as exc:
                        ext_research_summary = {"status": f"ERROR: {type(exc).__name__}", "error": str(exc), "quotex_isolated": True}

                dur_s = round(time.perf_counter() - t0, 3)
                r_tracks = (readiness_snap.get("tracks") or {}) if isinstance(readiness_snap, dict) else {}
                gen_bars_tot = int((r_tracks.get("OTC") or {}).get("genuine_bars", 0) or 0) + int(
                    (r_tracks.get("NON_OTC") or {}).get("genuine_bars", 0) or 0
                )
                genuine_data_status = "GENUINE_DATA_ACTIVE" if gen_bars_tot > 0 else "WAITING_FOR_GENUINE_QUOTEX_DATA"
                ext_reqs = {
                    "inbox_dir": str(self.acquisition_engine.inbox_dir),
                    "supported_formats": ["CSV", "JSON", "ZIP"],
                    "min_genuine_bars": {"memory": 45, "unsupervised": 280, "rl": 280, "supervised": 380},
                    "min_rl_effective_trajectories": 12,
                    "min_calibration_resolved_outcomes": 25,
                    "official_live_api_status": "UNAVAILABLE",
                }
                summary_blk = {
                    "resumed_from_interruption": bool(was_interrupted),
                    "skipped_phases_on_recovery": skipped_on_recovery,
                    "inbox_ingested": int(inbox_res.get("ingested_count", 0) or 0),
                    "inbox_skipped_duplicates": int(inbox_res.get("skipped_duplicate_count", 0) or 0),
                    "imported_instruments": int(readiness_snap.get("imported_instrument_count", 0) or 0),
                    "genuine_bars_total": gen_bars_tot,
                    "genuine_data_status": genuine_data_status,
                    "external_research_status": ext_research_summary.get("status", "UNKNOWN"),
                    "external_research_summary": ext_research_summary,
                    "predictions_recorded": preds_recorded,
                    "predictions_deduplicated": preds_deduplicated,
                    "per_symbol_signals": per_symbol_signals,
                    "outcomes_newly_resolved": int(res_outcomes.get("newly_resolved", 0) or 0),
                    "outcomes_still_pending": int(res_outcomes.get("still_pending", 0) or 0),
                    "memory_recorded_count": int(res_outcomes.get("memory_recorded_count", 0) or 0),
                    "resolution_errors": (res_mem_err + res_ref_err)[:5],
                    "unified_status": uni_res.get("status", "UNKNOWN"),
                    "evolution_status": evo_res.get("status", "SKIPPED"),
                    "candidate_version": (evo_res.get("hypothesis") or {}).get("candidate_version") if isinstance(evo_res, dict) else None,
                    "active_policy_version": evo_res.get("active_policy_version") if isinstance(evo_res, dict) else None,
                    "deterioration_classification": det_cls,
                    "conservative_abstention_recommended": bool(mon_now.get("conservative_abstention_recommended", False)),
                }
                cp["status"] = "COMPLETED"
                cp["current_phase"] = "IDLE"
                cp["active_run_id"] = ""
                cp["active_run_completed_phases"] = []
                cp["active_run_phase_results"] = {}
                cp["skipped_phases_on_recovery"] = skipped_on_recovery
                cp["last_completed_phase"] = "CANDIDATE_EVOLUTION" if run_autonomous_step else "THREE_PILLAR_LEARNING"
                cp["operational_health"] = op_health
                cp["genuine_data_status"] = genuine_data_status
                cp["external_data_requirements"] = ext_reqs
                cp["external_research"] = ext_research_summary
                cp["intelligence_monitoring"] = mon_now
                cp["last_cycle_completed_utc"] = datetime.now(UTC).isoformat()
                cp["last_duration_s"] = dur_s
                cp["last_summary"] = summary_blk
                self._save_lifecycle_checkpoint(cp)
                self._append_audit("CONTINUOUS_LIFECYCLE_CYCLE", summary_blk)
                if progress_cb:
                    progress_cb(100, f"Continuous lifecycle cycle #{cp['cycle_count']} finished ({dur_s:.2f}s, health={op_health}).")
                return {
                    "lifecycle": dict(cp),
                    "inbox": inbox_res,
                    "readiness": readiness_snap,
                    "outcomes": res_outcomes,
                    "unified": uni_res,
                    "evolution": evo_res,
                    "intelligence_monitoring": mon_now,
                    "genuine_data_status": genuine_data_status,
                    "external_data_requirements": ext_reqs,
                    "external_research": ext_research_summary,
                    "skipped_phases_on_recovery": skipped_on_recovery,
                    "execution_quarantined": True,
                    "auto_promotion_enabled": False,
                }
            except Exception as exc:
                cp["status"] = "INTERRUPTED_ERROR"
                cp["operational_health"] = f"ERROR: {type(exc).__name__}"
                cp["last_error"] = str(exc)
                cp["last_duration_s"] = round(time.perf_counter() - t0, 3)
                self._save_lifecycle_checkpoint(cp)
                raise
