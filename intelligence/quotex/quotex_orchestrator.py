"""Quotex Autonomous ML, Neural Intelligence & Evolution Orchestrator (Section 7).

Enforces strictly:
- Zero mixing of Quotex OTC data with Quotex Non-OTC or conventional Forex/Crypto data.
- Zero external FX/Crypto data substitution or fake candle generation.
- Purged 4-way chronological evaluation (TRAIN -> VAL_FIT -> VAL_SELECT -> LOCKED_HOLDOUT).
- Train-only feature selection & scaling; ValFit-only calibration; ValSelect-only thresholds.
- Independent BUY vs SELL accuracy comparison and failure diagnosis.
- Research candidate persistence inside isolated D:\\ant_neural_research\\quotex\\ with
  ENABLE_MODEL_AUTO_PROMOTION=False enforced (never mutates production champions).
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
import pickle
import shutil
import tempfile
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
from core.storage_paths import get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_accuracy_engine import QuotexAccuracyEngine
from intelligence.quotex.quotex_diagnostics import QuotexDiagnosticsEngine
from intelligence.quotex.quotex_features import build_quotex_labeled_panel, parse_quotex_horizon_bars
from intelligence.quotex.quotex_dataset_readiness import QuotexDatasetReadinessEngine
from intelligence.quotex.quotex_instruments import classify_quotex_instrument, get_quotex_symbols_by_track
from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider
from intelligence.quotex.quotex_resource_manager import QuotexResourceManager
from learning.evolution_engine import (
    AcceptanceGateResult,
    VAL_SELECT_COVERAGE_FLOOR,
    evaluate_acceptance_90_gate,
    optimize_thresholds_on_val_select,
)
from learning.evolution_models import (
    NEURAL_VENV_PYTHON,
    _predict_binary_to_three_class,
    fit_meta_stacker_and_correctness_filter,
    prepare_train_fitted_matrices,
    train_neural_suite_subprocess,
)

logger = get_logger("quotex_orchestrator")

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"

QUOTEX_EVOLUTION_UNITS: tuple[dict[str, Any], ...] = (
    {"unit_id": "QX_OTC_5M_H1_5M", "otc_track": "OTC", "timeframe": "5m", "horizon_label": "5m"},
    {"unit_id": "QX_OTC_5M_H3_15M", "otc_track": "OTC", "timeframe": "5m", "horizon_label": "15m"},
    {"unit_id": "QX_OTC_5M_H12_1H", "otc_track": "OTC", "timeframe": "5m", "horizon_label": "1h"},
    {"unit_id": "QX_OTC_15M_H2_30M", "otc_track": "OTC", "timeframe": "15m", "horizon_label": "30m"},
    {"unit_id": "QX_NON_OTC_5M_H3_15M", "otc_track": "NON_OTC", "timeframe": "5m", "horizon_label": "15m"},
    {"unit_id": "QX_NON_OTC_15M_H4_1H", "otc_track": "NON_OTC", "timeframe": "15m", "horizon_label": "1h"},
)


class QuotexEvolutionOrchestrator:
    """Persistent research evolution coordinator for Quotex intelligence."""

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
        self.evolution_dir = self.research_root / "evolution"
        self.models_dir = self.research_root / "models"
        self.evolution_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.evolution_dir / "quotex_evolution_state.json"
        self.audit_path = self.evolution_dir / "quotex_evolution_audit.jsonl"
        self._lock = threading.RLock()

    @staticmethod
    def _assert_governance() -> None:
        if settings.ENABLE_LIVE_TRADING:
            raise PermissionError("Live trading must remain disabled during Quotex evolution.")
        if settings.ENABLE_MODEL_AUTO_PROMOTION:
            raise PermissionError("Model auto-promotion must remain disabled for Quotex candidates.")

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {
                "subsystem": "QUOTEX_AUTONOMOUS_EVOLUTION",
                "status": "IDLE",
                "cycle_count": 0,
                "target_accuracy_pct": 90.0,
                "min_resolved_directional": 1000,
                "target_90_achieved": False,
                "best_candidate": None,
                "units": {},
                "cycles": [],
                "latest_diagnosis": {},
                "next_improvement_plan": "Collect/import Quotex candles and run evolution cycle.",
                "updated_at_utc": datetime.now(UTC).isoformat(),
            }
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {"status": "ERROR", "cycles": [], "units": {}}

    def _save_state(self, state: dict[str, Any]) -> None:
        state["updated_at_utc"] = datetime.now(UTC).isoformat()
        state["auto_promotion_enabled"] = bool(settings.ENABLE_MODEL_AUTO_PROMOTION)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def _append_audit(self, event: str, data: dict[str, Any]) -> None:
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts_utc": datetime.now(UTC).isoformat(), "event": event, "data": data}) + "\n")

    def diagnose_accuracy_gaps(self, state_override: dict[str, Any] | None = None) -> dict[str, Any]:
        """Step 1-3: Analyze Quotex outcome errors across BUY/SELL, OTC/Non-OTC, regimes & horizons."""
        ev = QuotexOutcomeEvaluator.for_provider(self.provider)
        acc = QuotexAccuracyEngine(ev)
        dash = acc.compute_dashboard_metrics()
        cur_state = state_override if state_override is not None else self._load_state()
        full_diag = QuotexDiagnosticsEngine(provider=self.provider, evaluator=ev).run_diagnostics(
            evolution_state=cur_state,
        )

        gaps: list[str] = []
        recommendations: list[str] = []
        n_dir = int(dash.get("resolved_directional_predictions", 0) or 0)
        raw_buy_acc = dash.get("buy_accuracy_pct")
        raw_sell_acc = dash.get("sell_accuracy_pct")
        buy_acc = float(raw_buy_acc) if raw_buy_acc is not None else None
        sell_acc = float(raw_sell_acc) if raw_sell_acc is not None else None

        if n_dir == 0:
            gaps.append("Zero resolved genuine predictions in immutable ledger yet; rely on chronological holdout backtest across imported files.")
            recommendations.append("Run historical Quotex walk-forward evolution across OTC and NON_OTC imported files.")
        else:
            if buy_acc is not None and sell_acc is not None and abs(buy_acc - sell_acc) > 12.0:
                weak_side = "BUY" if buy_acc < sell_acc else "SELL"
                gaps.append(f"Directional asymmetry: BUY={buy_acc:.1f}% vs SELL={sell_acc:.1f}% ({weak_side} underperforming).")
                recommendations.append(f"Tighten VAL_SELECT threshold specifically on {weak_side} side.")
            if n_dir < 1000:
                gaps.append(f"Sample count ({n_dir}) below 1,000 resolved prediction threshold for statistical 90% acceptance.")
                recommendations.append("Continue accumulating & resolving genuine imported historical/chronological predictions.")

        by_reg = dash.get("by_market_regime", {})
        weak_regimes = [
            k for k, v in by_reg.items()
            if v.get("resolved_directional", 0) >= 5 and v.get("directional_accuracy_pct") is not None and float(v.get("directional_accuracy_pct")) < 55.0
        ]
        if weak_regimes:
            gaps.append(f"Regime weakness observed in: {', '.join(weak_regimes)}")
            recommendations.append("Weight regime stability and reversal exhaustion features higher in GBDT/neural split.")

        for rec_txt in full_diag.get("prioritized_recommendations", []):
            if rec_txt and rec_txt not in recommendations:
                recommendations.append(str(rec_txt))
        for f_item in full_diag.get("findings", []):
            f_txt = f"[{f_item.get('severity', 'INFO')}/{f_item.get('category', 'GEN')}] {f_item.get('detail', '')}"
            if f_txt not in gaps:
                gaps.append(f_txt)

        return {
            "ledger_summary": {
                "resolved_directional": n_dir,
                "directional_accuracy_pct": dash.get("directional_accuracy_pct"),
                "buy_accuracy_pct": buy_acc,
                "sell_accuracy_pct": sell_acc,
                "coverage_pct": dash.get("directional_coverage_pct"),
            },
            "readiness_tier": full_diag.get("readiness_tier", "NO_GENUINE_DATA"),
            "genuine_series_count": full_diag.get("genuine_series_count", 0),
            "excluded_fixture_series_count": full_diag.get("excluded_fixture_series_count", 0),
            "otc_genuine_bars": full_diag.get("otc_genuine_bars", 0),
            "non_otc_genuine_bars": full_diag.get("non_otc_genuine_bars", 0),
            "unreliable_blocks_count": full_diag.get("unreliable_blocks_count", 0),
            "lifecycle_summary": full_diag.get("lifecycle_summary", {}),
            "weak_error_clusters": full_diag.get("weak_error_clusters", []),
            "market_memory_stats": full_diag.get("market_memory_stats", {}),
            "findings": full_diag.get("findings", []),
            "prioritized_recommendations": full_diag.get("prioritized_recommendations", []),
            "identified_gaps": gaps,
            "recommended_actions": recommendations,
        }

    @staticmethod
    def _compute_train_sample_weights(
        panel_train: pd.DataFrame,
        y_tr_bin: np.ndarray,
        *,
        recency_low: float = 0.70,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Compute strictly chronological TRAIN-only sample weights (recency + reliability + class balance)."""
        n_tr = len(y_tr_bin)
        w = np.linspace(float(recency_low), 1.30, n_tr, dtype=float)

        # Class balancing strictly from TRAIN counts
        n_pos = int(np.sum(y_tr_bin == 1))
        n_neg = int(np.sum(y_tr_bin == 0))
        if n_pos > 0 and n_neg > 0:
            w_pos = float(np.clip(n_tr / (2.0 * n_pos), 0.70, 1.45))
            w_neg = float(np.clip(n_tr / (2.0 * n_neg), 0.70, 1.45))
            cls_w = np.where(y_tr_bin == 1, w_pos, w_neg)
            w *= cls_w

        # Downweight flat/frozen or spike-distorted rows, boost stable regimes
        downweighted = 0
        if "qx_flat_bar_ratio_12" in panel_train.columns:
            flat_r = pd.to_numeric(panel_train["qx_flat_bar_ratio_12"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            bad_flat = flat_r >= 0.45
            downweighted += int(np.sum(bad_flat))
            w = np.where(bad_flat, w * 0.25, w)
        if "qx_range_spike_ratio" in panel_train.columns:
            spike_r = pd.to_numeric(panel_train["qx_range_spike_ratio"], errors="coerce").fillna(1.0).to_numpy(dtype=float)
            bad_spike = spike_r >= 5.0
            downweighted += int(np.sum(bad_spike))
            w = np.where(bad_spike, w * 0.30, w)
        if "qx_regime_stability_score" in panel_train.columns:
            stab = pd.to_numeric(panel_train["qx_regime_stability_score"], errors="coerce").fillna(0.5).to_numpy(dtype=float)
            w *= np.clip(0.85 + 0.30 * stab, 0.70, 1.25)

        w = np.clip(w, 0.20, 2.50)
        mean_w = float(np.mean(w)) if len(w) else 1.0
        if mean_w > 1e-9:
            w = w / mean_w
        stats = {
            "train_rows": n_tr,
            "downweighted_unreliable_rows": int(downweighted),
            "min_weight": round(float(np.min(w)), 4) if len(w) else 1.0,
            "max_weight": round(float(np.max(w)), 4) if len(w) else 1.0,
        }
        return w.astype(np.float64), stats

    @staticmethod
    def _select_features_train_only(panel: pd.DataFrame, feature_cols: list[str], top_k: int = 38) -> list[str]:
        m_tr = panel["split_v3"] == "TRAIN"
        df_tr = panel.loc[m_tr]
        y_tr = df_tr["target_sign_up"].to_numpy(dtype=float)
        scored: list[tuple[float, str]] = []
        for col in feature_cols:
            arr = df_tr[col].to_numpy(dtype=float)
            valid = np.isfinite(arr)
            if valid.sum() < 40 or np.std(arr[valid]) < 1e-12:
                continue
            corr = abs(float(np.corrcoef(arr[valid], y_tr[valid])[0, 1]))
            if np.isfinite(corr):
                scored.append((corr, col))
        scored.sort(reverse=True)
        selected = [c for _, c in scored[:top_k]]
        return selected if len(selected) >= 12 else feature_cols[: min(top_k, len(feature_cols))]

    def _train_single_unit(
        self,
        unit: dict[str, Any],
        *,
        use_neural: bool = True,
        require_genuine_data: bool = True,
        require_verified_source: bool = False,
        random_state: int = 42,
    ) -> dict[str, Any]:
        """Train and evaluate one isolated (otc_track, timeframe, horizon) research candidate."""
        t0 = time.perf_counter()
        track = str(unit["otc_track"]).upper()
        tf = str(unit["timeframe"]).lower()
        hz = str(unit["horizon_label"]).lower()
        uid = str(unit["unit_id"])
        target_symbol = str(unit.get("canonical_symbol", "") or "").strip()

        readiness_gate = QuotexDatasetReadinessEngine(
            provider=self.provider,
            research_root=self.research_root,
        ).is_track_ready_for_task(
            track,
            task_type="supervised_training",
            require_genuine_data=require_genuine_data,
            require_verified_source=require_verified_source,
        )
        if not readiness_gate.get("ready") and readiness_gate.get("primary_limitation") in (
            "INDEPENDENT_VERIFIED_SOURCE_MISSING",
            "DATA_QUALITY_CORRUPTION",
            "PROVENANCE_UNVERIFIED",
        ):
            return {
                "unit_id": uid,
                "otc_track": track,
                "timeframe": tf,
                "horizon_label": hz,
                "status": "BLOCKED_DATASET_READINESS",
                "primary_limitation": readiness_gate.get("primary_limitation"),
                "reason": readiness_gate.get("reason"),
                "dataset_readiness": readiness_gate,
                "duration_s": round(time.perf_counter() - t0, 3),
            }

        if target_symbol:
            profiles = [classify_quotex_instrument(target_symbol, allow_unregistered=False)]
        else:
            profiles = get_quotex_symbols_by_track(track)
        bundles: list[dict[str, Any]] = []
        skipped_non_genuine = 0
        for prof in profiles:
            b = self.provider.get_candles_and_df(
                prof.canonical_symbol,
                timeframe=tf,
                allow_causal_resample=True,
                min_required_bars=70,
            )
            if not b["df"].empty and len(b["df"]) >= 70:
                if require_genuine_data and not b.get("is_genuine_market_data", False):
                    skipped_non_genuine += 1
                    continue
                if require_verified_source and not b.get("is_independently_verified", False):
                    skipped_non_genuine += 1
                    continue
                bundles.append(b)

        if not bundles:
            reason_msg = (
                f"No VERIFIED_SOURCE / USER_ATTESTED {track} Quotex datasets with >= 70 bars for [{tf}] "
                f"(excluded {skipped_non_genuine} unverified/non-genuine/test-fixture series)."
                if skipped_non_genuine > 0
                else f"No imported {track} Quotex datasets with >= 70 bars for [{tf}]."
            )
            return {
                "unit_id": uid,
                "otc_track": track,
                "timeframe": tf,
                "horizon_label": hz,
                "status": "INSUFFICIENT_GENUINE_DATA",
                "reason": reason_msg,
                "duration_s": round(time.perf_counter() - t0, 3),
            }

        built = build_quotex_labeled_panel(bundles, timeframe=tf, horizon_label=hz, min_total_rows_for_split=160)
        if not built["sufficient"]:
            return {
                "unit_id": uid,
                "otc_track": track,
                "timeframe": tf,
                "horizon_label": hz,
                "status": "INSUFFICIENT_GENUINE_DATA",
                "reason": built.get("reason", "Insufficient dataset rows."),
                "duration_s": round(time.perf_counter() - t0, 3),
            }

        panel: pd.DataFrame = built["panel"]
        all_feats: list[str] = built["feature_cols"]
        try:
            from intelligence.quotex.quotex_autonomous_controller import QuotexAutonomousDevelopmentController

            active_policy = QuotexAutonomousDevelopmentController(
                provider=self.provider,
                research_root=self.research_root,
            ).load_active_policy()
        except Exception:
            active_policy = {}
        top_k_cfg = int(active_policy.get("train_top_k_features", 38) or 38)
        recency_low_cfg = float(active_policy.get("train_recency_low", 0.70) or 0.70)

        sel_feats = self._select_features_train_only(panel, all_feats, top_k=min(top_k_cfg, len(all_feats)))
        mats = prepare_train_fitted_matrices(panel, sel_feats)

        m_tr = panel["split_v3"] == "TRAIN"
        m_vf = panel["split_v3"] == "VAL_FIT"
        m_vs = panel["split_v3"] == "VAL_SELECT"
        m_ho = panel["split_v3"] == "LOCKED_HOLDOUT"

        y_tr_bin = panel.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)
        y_vf_bin = panel.loc[m_vf, "target_sign_up"].to_numpy(dtype=int)

        if len(mats.X_train) < 60 or len(mats.X_val_fit) < 20 or len(mats.X_val_select) < 15 or len(mats.X_holdout) < 20:
            return {
                "unit_id": uid,
                "otc_track": track,
                "timeframe": tf,
                "horizon_label": hz,
                "status": "INSUFFICIENT_GENUINE_DATA",
                "reason": "Purged chronological partitions too small for unbiased calibration/holdout verification.",
                "split_counts": built["split_counts"],
                "duration_s": round(time.perf_counter() - t0, 3),
            }
        if len(np.unique(y_tr_bin)) < 2 or len(np.unique(y_vf_bin)) < 2:
            return {
                "unit_id": uid,
                "otc_track": track,
                "timeframe": tf,
                "horizon_label": hz,
                "status": "SINGLE_CLASS_SPLIT_ABORTED",
                "reason": "TRAIN or VAL_FIT lacked both UP and DOWN observations.",
                "duration_s": round(time.perf_counter() - t0, 3),
            }

        import lightgbm as lgb
        import xgboost as xgb

        warnings.filterwarnings("ignore", category=UserWarning, module="lightgbm")
        min_leaf = max(6, min(35, len(mats.X_train) // 22))
        train_weights, weight_stats = self._compute_train_sample_weights(
            panel.loc[m_tr],
            y_tr_bin,
            recency_low=recency_low_cfg,
        )

        fitted_models: dict[str, Any] = {}
        model_outputs: dict[str, dict[str, np.ndarray]] = {}

        lgb_bin = lgb.LGBMClassifier(
            objective="binary",
            n_estimators=180,
            learning_rate=0.03,
            num_leaves=15,
            max_depth=4,
            subsample=0.80,
            colsample_bytree=0.80,
            min_child_samples=min_leaf,
            reg_alpha=1.0,
            reg_lambda=3.0,
            n_jobs=2,
            random_state=random_state,
            verbose=-1,
        )
        lgb_bin.fit(
            mats.X_train,
            y_tr_bin,
            sample_weight=train_weights,
            eval_X=mats.X_val_fit,
            eval_y=y_vf_bin,
            callbacks=[lgb.early_stopping(25, verbose=False)],
        )
        fitted_models["LightGBM_DirBin"] = lgb_bin
        model_outputs["LightGBM_DirBin"] = {
            "val_fit": _predict_binary_to_three_class(lgb_bin.predict_proba(mats.X_val_fit)[:, 1]),
            "val_select": _predict_binary_to_three_class(lgb_bin.predict_proba(mats.X_val_select)[:, 1]),
            "holdout": _predict_binary_to_three_class(lgb_bin.predict_proba(mats.X_holdout)[:, 1]),
        }

        xgb_bin = xgb.XGBClassifier(
            objective="binary:logistic",
            eval_metric="logloss",
            n_estimators=180,
            learning_rate=0.03,
            max_depth=4,
            subsample=0.80,
            colsample_bytree=0.80,
            min_child_weight=max(3, min_leaf // 2),
            reg_alpha=1.0,
            reg_lambda=4.0,
            early_stopping_rounds=25,
            n_jobs=2,
            random_state=random_state + 1,
        )
        xgb_bin.fit(
            mats.X_train,
            y_tr_bin,
            sample_weight=train_weights,
            eval_set=[(mats.X_val_fit, y_vf_bin)],
            verbose=False,
        )
        fitted_models["XGBoost_DirBin"] = xgb_bin
        model_outputs["XGBoost_DirBin"] = {
            "val_fit": _predict_binary_to_three_class(xgb_bin.predict_proba(mats.X_val_fit)[:, 1]),
            "val_select": _predict_binary_to_three_class(xgb_bin.predict_proba(mats.X_val_select)[:, 1]),
            "holdout": _predict_binary_to_three_class(xgb_bin.predict_proba(mats.X_holdout)[:, 1]),
        }

        hgb_bin = HistGradientBoostingClassifier(
            max_iter=160,
            learning_rate=0.03,
            max_leaf_nodes=15,
            min_samples_leaf=min_leaf,
            l2_regularization=4.0,
            random_state=random_state + 2,
        )
        hgb_bin.fit(mats.X_train, y_tr_bin, sample_weight=train_weights)
        fitted_models["HistGB_DirBin"] = hgb_bin
        model_outputs["HistGB_DirBin"] = {
            "val_fit": _predict_binary_to_three_class(hgb_bin.predict_proba(mats.X_val_fit)[:, 1]),
            "val_select": _predict_binary_to_three_class(hgb_bin.predict_proba(mats.X_val_select)[:, 1]),
            "holdout": _predict_binary_to_three_class(hgb_bin.predict_proba(mats.X_holdout)[:, 1]),
        }

        et_bin = ExtraTreesClassifier(
            n_estimators=140,
            max_depth=8,
            min_samples_leaf=max(5, min_leaf),
            max_features="sqrt",
            n_jobs=2,
            random_state=random_state + 3,
        )
        et_bin.fit(mats.X_train, y_tr_bin, sample_weight=train_weights)
        fitted_models["ExtraTrees_DirBin"] = et_bin
        model_outputs["ExtraTrees_DirBin"] = {
            "val_fit": _predict_binary_to_three_class(et_bin.predict_proba(mats.X_val_fit)[:, 1]),
            "val_select": _predict_binary_to_three_class(et_bin.predict_proba(mats.X_val_select)[:, 1]),
            "holdout": _predict_binary_to_three_class(et_bin.predict_proba(mats.X_holdout)[:, 1]),
        }

        # Compute baseline GBDT-only OOS performance cleanly BEFORE optional neural blending
        gbdt_names = sorted(fitted_models.keys())
        P_vf_gbdt = np.column_stack([fitted_models[nm].predict_proba(mats.X_val_fit)[:, 1] for nm in gbdt_names])
        P_vs_gbdt = np.column_stack([fitted_models[nm].predict_proba(mats.X_val_select)[:, 1] for nm in gbdt_names])
        P_ho_gbdt = np.column_stack([fitted_models[nm].predict_proba(mats.X_holdout)[:, 1] for nm in gbdt_names])
        gbdt_stacker = LogisticRegression(C=0.25, max_iter=400, random_state=random_state)
        gbdt_stacker.fit(P_vf_gbdt, y_vf_bin)
        gbdt_raw_vf = gbdt_stacker.predict_proba(P_vf_gbdt)[:, 1]
        gbdt_raw_vs = gbdt_stacker.predict_proba(P_vs_gbdt)[:, 1]
        gbdt_raw_ho = gbdt_stacker.predict_proba(P_ho_gbdt)[:, 1]
        gbdt_iso = IsotonicRegression(out_of_bounds="clip", y_min=0.05, y_max=0.95)
        gbdt_half = len(gbdt_raw_vf) // 2
        if gbdt_half >= 12 and len(np.unique(y_vf_bin[:gbdt_half])) == 2:
            gbdt_iso.fit(gbdt_raw_vf[:gbdt_half], y_vf_bin[:gbdt_half])
        else:
            gbdt_iso.fit(gbdt_raw_vf, y_vf_bin)
        df_vs = panel.loc[m_vs].copy()
        df_ho = panel.loc[m_ho].copy()
        gbdt_thresh_cfg, _ = optimize_thresholds_on_val_select(
            df_vs,
            _predict_binary_to_three_class(gbdt_iso.transform(gbdt_raw_vs)),
            min_cov_floor=VAL_SELECT_COVERAGE_FLOOR,
        )
        gbdt_ho_gate = evaluate_acceptance_90_gate(
            df_ho,
            _predict_binary_to_three_class(gbdt_iso.transform(gbdt_raw_ho)),
            buy_conf_thresh=gbdt_thresh_cfg["buy_thr"],
            sell_conf_thresh=gbdt_thresh_cfg["sell_thr"],
            compute_bootstrap=False,
        )

        neural_status = "SKIPPED_SMALL_SAMPLE_OR_DISABLED"
        global_neural_enabled = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
        effective_use_neural = bool(use_neural) and global_neural_enabled
        neural_export_tmp: tempfile.TemporaryDirectory[str] | None = None
        neural_exported_dir: Path | None = None
        res_mgr = QuotexResourceManager(research_root=self.research_root)
        hw_plan = res_mgr.plan_workload(
            otc_track=track,
            bar_count=int(sum(len(b["df"]) for b in bundles)),
            post_warmup_rows=int(len(panel)),
            genuinely_verified=all(bool(b.get("is_genuine_market_data", False)) for b in bundles),
            data_watermark="",
            force_retrain=True,
            requested_use_neural=effective_use_neural,
            require_genuine_data=require_genuine_data,
        )
        if not global_neural_enabled:
            neural_status = "DISABLED_BY_GLOBAL_ENABLE_NEURAL_SHADOW"
        if hw_plan.get("allow_neural") and NEURAL_VENV_PYTHON.exists() and len(mats.X_train) >= 160 and len(mats.X_val_fit) >= 30 and (len(mats.X_train) % 1024 != 1):
            try:
                neural_export_tmp = tempfile.TemporaryDirectory(prefix="qx_neural_weights_", ignore_cleanup_errors=True)
                neural_exported_dir = Path(neural_export_tmp.name)
                neural_out = train_neural_suite_subprocess(
                    mats,
                    panel,
                    seq_len=12,
                    export_weights_dir=neural_exported_dir,
                    sample_weight=train_weights,
                )
                for nm, preds in neural_out["models"].items():
                    model_outputs[nm] = preds
                neural_status = "TRAINED_RESMLP_TCN_GRU_DAE"
            except Exception as exc:
                neural_status = f"NEURAL_SKIPPED_ERROR: {str(exc)[:120]}"
                if neural_export_tmp is not None:
                    neural_export_tmp.cleanup()
                neural_export_tmp = None
                neural_exported_dir = None

        # Fit ValFit stacker & Isotonic calibrator across all evaluated candidate models
        model_names = sorted(model_outputs.keys())

        def _p_up_mat(sk: str) -> np.ndarray:
            cols = []
            for nm in model_names:
                p = model_outputs[nm][sk]
                denom = np.clip(p[:, 2] + p[:, 0], 1e-6, None)
                cols.append(p[:, 2] / denom)
            return np.column_stack(cols)

        P_vf = _p_up_mat("val_fit")
        P_vs = _p_up_mat("val_select")
        P_ho = _p_up_mat("holdout")

        stacker = LogisticRegression(C=0.25, max_iter=400, random_state=random_state)
        stacker.fit(P_vf, y_vf_bin)
        raw_vf = stacker.predict_proba(P_vf)[:, 1]
        raw_vs = stacker.predict_proba(P_vs)[:, 1]
        raw_ho = stacker.predict_proba(P_ho)[:, 1]

        half = len(raw_vf) // 2
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.05, y_max=0.95)
        if half >= 12 and len(np.unique(y_vf_bin[:half])) == 2:
            iso.fit(raw_vf[:half], y_vf_bin[:half])
        else:
            iso.fit(raw_vf, y_vf_bin)

        p_vs_cal = _predict_binary_to_three_class(iso.transform(raw_vs))
        p_ho_cal = _predict_binary_to_three_class(iso.transform(raw_ho))

        thresh_cfg, vs_gate = optimize_thresholds_on_val_select(
            df_vs, p_vs_cal, min_cov_floor=VAL_SELECT_COVERAGE_FLOOR
        )
        ho_gate: AcceptanceGateResult = evaluate_acceptance_90_gate(
            df_ho,
            p_ho_cal,
            buy_conf_thresh=thresh_cfg["buy_thr"],
            sell_conf_thresh=thresh_cfg["sell_thr"],
            compute_bootstrap=len(df_ho) >= 25,
        )

        # Gate Neural runtime adoption STRICTLY on verified out-of-sample LOCKED_HOLDOUT improvement over GBDT baseline
        neural_improved_oos = False
        if neural_status == "TRAINED_RESMLP_TCN_GRU_DAE":
            brier_improved = ho_gate.brier_score < (gbdt_ho_gate.brier_score - 0.0005) and ho_gate.directional_accuracy_pct >= (gbdt_ho_gate.directional_accuracy_pct - 0.25)
            acc_improved = ho_gate.directional_accuracy_pct > (gbdt_ho_gate.directional_accuracy_pct + 0.25) and ho_gate.brier_score <= (gbdt_ho_gate.brier_score + 0.002)
            neural_improved_oos = bool((brier_improved or acc_improved) and ho_gate.directional_coverage_pct >= 20.0)

        neural_comparison = {
            "gbdt_only_holdout_acc_pct": gbdt_ho_gate.directional_accuracy_pct,
            "gbdt_only_brier": gbdt_ho_gate.brier_score,
            "gbdt_neural_holdout_acc_pct": ho_gate.directional_accuracy_pct,
            "gbdt_neural_brier": ho_gate.brier_score,
            "neural_trained": neural_status == "TRAINED_RESMLP_TCN_GRU_DAE",
            "neural_improved_oos": neural_improved_oos,
            "selected_runtime_mode": "GBDT_PLUS_NUMPY_NEURAL" if neural_improved_oos else "GBDT_ONLY",
        }

        if target_symbol:
            sym_slug = "".join(ch if ch.isalnum() else "_" for ch in target_symbol).strip("_").lower()
            out_dir = self.models_dir / f"inst_{sym_slug}_{tf}_{hz}".lower()
        else:
            out_dir = self.models_dir / f"{track}_{tf}_{hz}".lower()
        out_dir.mkdir(parents=True, exist_ok=True)
        neural_dst = out_dir / "neural"
        if neural_improved_oos and neural_exported_dir is not None and neural_exported_dir.exists():
            if neural_dst.exists():
                shutil.rmtree(neural_dst, ignore_errors=True)
            shutil.copytree(neural_exported_dir, neural_dst)
            np.savez_compressed(
                neural_dst / "scaler_params.npz",
                medians=np.asarray(mats.medians, dtype=np.float32),
                center=np.asarray(getattr(mats.scaler, "center_", mats.medians), dtype=np.float32),
                scale=np.asarray(getattr(mats.scaler, "scale_", np.ones_like(mats.medians)), dtype=np.float32),
            )
            (neural_dst / "feature_names.json").write_text(
                json.dumps({"feature_names": sel_feats, "seq_len": 12}, indent=2),
                encoding="utf-8",
            )
        elif neural_dst.exists():
            shutil.rmtree(neural_dst, ignore_errors=True)

        if neural_export_tmp is not None:
            neural_export_tmp.cleanup()

        if target_symbol:
            sym_slug = "".join(ch if ch.isalnum() else "_" for ch in target_symbol).strip("_").lower()
            model_id = f"qx_inst_{sym_slug}_{tf}_{hz}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
        else:
            model_id = f"qx_{track.lower()}_{tf}_{hz}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"

        with (out_dir / "inference_bundle.pkl").open("wb") as fh:
            pickle.dump(
                {
                    "model_id": model_id,
                    "feature_names": sel_feats,
                    "medians": mats.medians,
                    "scaler": mats.scaler,
                    "models": fitted_models,
                    "stacker": gbdt_stacker,
                    "calibrator": gbdt_iso,
                },
                fh,
            )

        manifest = {
            "model_id": model_id,
            "quotex_track": True,
            "otc_track": track,
            "canonical_symbol": target_symbol or None,
            "specialist_scope": "INSTRUMENT" if target_symbol else "TRACK",
            "timeframe": tf,
            "horizon_label": hz,
            "models_evaluated": model_names,
            "neural_status": neural_status,
            "neural_improved_oos": neural_improved_oos,
            "neural_comparison": neural_comparison,
            "feature_count": len(sel_feats),
            "threshold_policy": thresh_cfg,
            "holdout_accuracy_pct": ho_gate.directional_accuracy_pct if neural_improved_oos else gbdt_ho_gate.directional_accuracy_pct,
            "holdout_buy_accuracy_pct": ho_gate.buy_accuracy_pct if neural_improved_oos else gbdt_ho_gate.buy_accuracy_pct,
            "holdout_sell_accuracy_pct": ho_gate.sell_accuracy_pct if neural_improved_oos else gbdt_ho_gate.sell_accuracy_pct,
            "holdout_resolved_directional": ho_gate.resolved_directional_count if neural_improved_oos else gbdt_ho_gate.resolved_directional_count,
            "holdout_coverage_pct": ho_gate.directional_coverage_pct if neural_improved_oos else gbdt_ho_gate.directional_coverage_pct,
            "target_achieved": ho_gate.target_achieved if neural_improved_oos else gbdt_ho_gate.target_achieved,
            "promotion_status": "RESEARCH_CANDIDATE_ONLY_AUTO_PROMOTION_DISABLED",
            "created_at_utc": datetime.now(UTC).isoformat(),
        }
        (out_dir / "model_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        final_ho_gate = ho_gate if neural_improved_oos else gbdt_ho_gate
        dur_s = round(time.perf_counter() - t0, 3)
        res_mgr.record_task_telemetry(
            task_name=f"train_{uid.lower()}",
            compute_tier=str(hw_plan.get("compute_tier", "UNKNOWN")),
            duration_s=dur_s,
            skipped_cached=False,
            details={"neural_status": neural_status, "specialist": bool(target_symbol)},
        )
        return {
            "unit_id": uid,
            "otc_track": track,
            "canonical_symbol": target_symbol or None,
            "specialist_scope": "INSTRUMENT" if target_symbol else "TRACK",
            "timeframe": tf,
            "horizon_label": hz,
            "resource_tier": hw_plan.get("compute_tier", "UNKNOWN"),
            "status": "TARGET_90_ACHIEVED" if final_ho_gate.target_achieved else "COMPLETED_BELOW_90",
            "model_id": model_id,
            "symbols_included": sorted(panel["canonical_symbol"].unique().tolist()),
            "total_rows": int(len(panel)),
            "split_counts": built["split_counts"],
            "models_trained": model_names,
            "neural_status": neural_status,
            "neural_improved_oos": neural_improved_oos,
            "neural_comparison": neural_comparison,
            "selected_features": sel_feats,
            "sample_weighting": weight_stats,
            "val_select_accuracy_pct": vs_gate.directional_accuracy_pct,
            "holdout_accuracy_pct": final_ho_gate.directional_accuracy_pct,
            "buy_accuracy_pct": final_ho_gate.buy_accuracy_pct,
            "sell_accuracy_pct": final_ho_gate.sell_accuracy_pct,
            "buy_count": final_ho_gate.buy_count,
            "sell_count": final_ho_gate.sell_count,
            "hold_no_trade_count": final_ho_gate.hold_no_trade_count,
            "resolved_directional": final_ho_gate.resolved_directional_count,
            "coverage_pct": final_ho_gate.directional_coverage_pct,
            "ece": final_ho_gate.ece_directional,
            "brier": final_ho_gate.brier_score,
            "wilson_ci_95_pct": final_ho_gate.wilson_ci_95_pct,
            "failed_gates": final_ho_gate.failed_gates,
            "target_achieved": final_ho_gate.target_achieved,
            "promotion_status": "RESEARCH_CANDIDATE_ONLY_AUTO_PROMOTION_DISABLED",
            "duration_s": round(time.perf_counter() - t0, 3),
        }

    def run_evolution_cycle(
        self,
        *,
        use_neural: bool = True,
        require_genuine_data: bool = True,
        units: tuple[dict[str, Any], ...] | list[dict[str, Any]] = QUOTEX_EVOLUTION_UNITS,
    ) -> dict[str, Any]:
        """Run a full MEASURE -> DIAGNOSE -> TRAIN -> EVALUATE -> PERSIST cycle across OTC and NON_OTC tracks."""
        with self._lock:
            self._assert_governance()
            effective_use_neural = bool(use_neural) and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
            state = self._load_state()
            state["status"] = "RUNNING"
            cycle_num = int(state.get("cycle_count", 0)) + 1
            diagnosis = self.diagnose_accuracy_gaps()
            self._save_state(state)

            unit_results: list[dict[str, Any]] = []
            for idx, u in enumerate(units):
                res = self._train_single_unit(
                    u,
                    use_neural=effective_use_neural,
                    require_genuine_data=require_genuine_data,
                    random_state=42 + cycle_num * 10 + idx,
                )
                unit_results.append(res)
                state.setdefault("units", {})[res["unit_id"]] = res

            trained = [r for r in unit_results if r.get("status") in ("COMPLETED_BELOW_90", "TARGET_90_ACHIEVED")]
            best_unit = max(trained, key=lambda r: float(r.get("holdout_accuracy_pct", 0.0))) if trained else None
            any_achieved = any(bool(r.get("target_achieved")) for r in trained)

            ev_priors = QuotexOutcomeEvaluator.for_provider(self.provider).compute_genuine_outcome_priors(persist_snapshot=True)
            post_diagnosis = self.diagnose_accuracy_gaps(state_override=state)

            cycle_summary = {
                "cycle_number": cycle_num,
                "completed_at_utc": datetime.now(UTC).isoformat(),
                "diagnosis": post_diagnosis,
                "units_attempted": len(unit_results),
                "units_trained": len(trained),
                "best_unit_id": best_unit.get("unit_id") if best_unit else None,
                "best_holdout_accuracy_pct": best_unit.get("holdout_accuracy_pct") if best_unit else 0.0,
                "target_achieved": any_achieved,
                "unit_results": unit_results,
            }
            state["cycle_count"] = cycle_num
            state.setdefault("cycles", []).append(cycle_summary)
            state["cycles"] = state["cycles"][-25:]
            state["best_candidate"] = best_unit
            state["latest_diagnosis"] = post_diagnosis
            state["genuine_outcome_priors_summary"] = {
                "genuine_directional_count": ev_priors.get("genuine_directional_count", 0),
                "updated_at_utc": ev_priors.get("updated_at_utc", ""),
                "track_regime_buckets": len(ev_priors.get("by_track_regime", {})),
            }
            state["target_90_achieved"] = any_achieved

            if any_achieved:
                state["status"] = "TARGET_90_ACHIEVED_RESEARCH"
                state["next_improvement_plan"] = "Target met in isolated research; manual operator promotion review required."
            elif trained:
                best_acc = float(best_unit["holdout_accuracy_pct"])
                state["status"] = "CONTINUE_EVOLUTION_BELOW_90"
                state["next_improvement_plan"] = (
                    f"Best isolated holdout accuracy {best_acc:.2f}% (< 90.0%); continue collecting resolved Quotex observations, "
                    "separating weak OTC regimes, and refining directional confidence thresholds."
                )
            else:
                state["status"] = "WAITING_FOR_GENUINE_QUOTEX_DATA" if require_genuine_data else "WAITING_FOR_IMPORTED_QUOTEX_DATA"
                state["next_improvement_plan"] = (
                    "Insufficient VERIFIED_SOURCE or USER_ATTESTED Quotex imported candles (>= 160 post-warmup rows per OTC / NON_OTC track); "
                    "import real user CSV/JSON Quotex exports (unattested/synthetic test fixtures are excluded)."
                )

            self._append_audit("QUOTEX_EVOLUTION_CYCLE", {
                "cycle_number": cycle_num,
                "status": state["status"],
                "best_accuracy_pct": state["best_candidate"].get("holdout_accuracy_pct", 0.0) if best_unit else 0.0,
            })
            self._save_state(state)
            return state

    def get_telemetry(self) -> dict[str, Any]:
        """Return live state + immutable outcome accuracy metrics + intelligent diagnostics without running training."""
        state = self._load_state()
        ev = QuotexOutcomeEvaluator.for_provider(self.provider)
        acc = QuotexAccuracyEngine(ev)
        dash = acc.compute_dashboard_metrics()
        diag = self.diagnose_accuracy_gaps(state_override=state)
        auto_status: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_autonomous_controller import QuotexAutonomousDevelopmentController

            auto_status = QuotexAutonomousDevelopmentController(
                provider=self.provider,
                research_root=self.research_root,
            ).get_status()
        except Exception:
            auto_status = {}
        return {
            **state,
            "latest_diagnosis": diag,
            "diagnostics": diag,
            "autonomous_controller": auto_status,
            "accuracy_summary": {
                "total_predictions": dash["total_predictions"],
                "resolved_directional_predictions": dash["resolved_directional_predictions"],
                "directional_accuracy_pct": dash["directional_accuracy_pct"],
                "buy_accuracy_pct": dash["buy_accuracy_pct"],
                "sell_accuracy_pct": dash["sell_accuracy_pct"],
                "directional_coverage_pct": dash["directional_coverage_pct"],
                "qualification_status": dash["qualification_status"],
            },
            "research_root": str(self.research_root),
            "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
        }
