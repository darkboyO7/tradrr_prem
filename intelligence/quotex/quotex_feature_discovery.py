"""Stage 10 — Autonomous Predictive Feature & Pattern Discovery Subsystem for JARVIS Quotex.

Explores nonlinear interactions, volatility-normalized relationships, temporal dependencies,
market-state transitions, multi-timeframe combinations, and unsupervised causal pattern motifs
strictly within an isolated discovery catalog (`research_root / "discovery"`).

Never silently alters production V1/V2/V3/QUOTEX-FEATURES-v1.1 training or inference schemas,
and rejects any candidate showing future-data leakage, redundancy (|corr| > 0.88), fold-sign
instability, insufficient validation sample size, or lack of out-of-sample incremental lift.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import Any, Callable

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss

from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_features import QUOTEX_ALL_FEATURE_NAMES, build_quotex_labeled_panel
from intelligence.quotex.quotex_instruments import (
    QuotexOTCClassification,
    classify_quotex_instrument,
    get_quotex_symbols_by_track,
)
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"
DISCOVERY_SCHEMA_VERSION = "QUOTEX-DISCOVERY-v1.0"
MAX_REDUNDANCY_CORR = 0.88
MIN_VALIDATION_ROWS = 28
MIN_HALF_FOLD_ROWS = 12
MIN_OOS_LOGLOSS_LIFT = 0.0008


def _resolve_research_root(research_root: Path | str | None) -> Path:
    if research_root is not None:
        return Path(research_root)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "quotex_research"
    res_dir = get_research_dir()
    if res_dir is not None:
        return res_dir / "quotex"
    return DEFAULT_QUOTEX_RESEARCH_ROOT


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _col(df: pd.DataFrame, name: str, default: float = 0.0) -> np.ndarray:
    if name not in df.columns:
        return np.full(len(df), default, dtype=np.float64)
    arr = pd.to_numeric(df[name], errors="coerce").fillna(default).to_numpy(dtype=np.float64)
    return np.where(np.isfinite(arr), arr, default)


def _candidate_generators() -> list[dict[str, Any]]:
    """Catalog of strictly causal, stationary mathematical & interaction candidate formulas."""
    return [
        {
            "candidate_id": "disc_wick_pressure_vol_norm",
            "category": "VOLATILITY_NORMALIZED_INTERACTION",
            "description": "5-bar wick imbalance scaled by exhaustion and damped by volatility expansion ratio.",
            "fn": lambda df: (_col(df, "qx_wick_imbalance_5") * (0.5 + _col(df, "struct_exhaustion_score")))
            / np.clip(1.0 + np.abs(_col(df, "qx_vol_expansion_5")), 0.6, 2.5),
        },
        {
            "candidate_id": "disc_range_comp_mtf_interact",
            "category": "MULTI_TIMEFRAME_INTERACTION",
            "description": "Range compression tightness multiplied by causal MTF bias alignment.",
            "fn": lambda df: np.clip(1.0 - _col(df, "struct_range_comp_10_40", 0.5), 0.0, 1.0)
            * _col(df, "qx_mtf_bias_proxy"),
        },
        {
            "candidate_id": "disc_streak_persist_tension",
            "category": "TEMPORAL_TRANSITION_INTERACTION",
            "description": "OTC/streak exhaustion weighted by trailing regime persistence stability.",
            "fn": lambda df: _col(df, "qx_otc_streak_reversion")
            * (0.4 + 0.6 * _col(df, "qx_regime_persistence_norm")),
        },
        {
            "candidate_id": "disc_sr_asymmetry_ratio",
            "category": "MARKET_STRUCTURE_GEOMETRY",
            "description": "Normalized S/R headroom asymmetry (distance to resistance minus support in ATR).",
            "fn": lambda df: (_col(df, "struct_dist_res_atr", 1.0) - _col(df, "struct_dist_sup_atr", 1.0))
            / np.maximum(0.4, _col(df, "struct_dist_res_atr", 1.0) + _col(df, "struct_dist_sup_atr", 1.0)),
        },
        {
            "candidate_id": "disc_transition_vol_gradient",
            "category": "REGIME_TRANSITION_NONLINEAR",
            "description": "ATR expansion gradient amplified near elevated regime flip rates.",
            "fn": lambda df: np.tanh(_col(df, "qx_vol_expansion_5"))
            * np.clip(_col(df, "qx_regime_flip_rate_12") - 0.15, -0.5, 0.8),
        },
        {
            "candidate_id": "disc_sweep_exhaustion_compound",
            "category": "PATTERN_CONTEXT_INTERACTION",
            "description": "False-breakout sweep polarity compounded with structural exhaustion.",
            "fn": lambda df: (_col(df, "struct_liq_sweep_low") - _col(df, "struct_liq_sweep_high"))
            * (0.5 + np.clip(_col(df, "struct_exhaustion_score"), 0.0, 1.0)),
        },
        {
            "candidate_id": "disc_ret_temporal_coherence",
            "category": "TEMPORAL_DEPENDENCY",
            "description": "Product of 1-bar return and 3-bar momentum sign gated by low flat-bar ratio.",
            "fn": lambda df: np.tanh(_col(df, "v2_ret_1", _col(df, "ret_1")) * 120.0)
            * np.tanh(_col(df, "v2_mom_3", _col(df, "v2_ret_3", 0.0)) * 80.0)
            * np.clip(1.0 - _col(df, "qx_flat_bar_ratio_12"), 0.1, 1.0),
        },
        {
            "candidate_id": "disc_htf_ltf_pullback_tension",
            "category": "MULTI_TIMEFRAME_INTERACTION",
            "description": "Signed divergence between HTF bias and immediate 1-bar wick closing pressure.",
            "fn": lambda df: np.tanh(_col(df, "qx_mtf_bias_proxy") * 2.0 - _col(df, "qx_wick_imbalance_1")),
        },
        {
            "candidate_id": "disc_round_level_break_tension",
            "category": "MARKET_STRUCTURE_GEOMETRY",
            "description": "Breakout confirmation damped near round psychological levels.",
            "fn": lambda df: _col(df, "struct_breakout_confirmed")
            * (1.0 - np.exp(-np.maximum(0.0, _col(df, "qx_round_level_prox_atr", 1.0)))),
        },
        {
            "candidate_id": "disc_hh_hl_stability_weighted",
            "category": "MARKET_STRUCTURE_GEOMETRY",
            "description": "Swing staircase slope gated by absence of rapid regime flips.",
            "fn": lambda df: _col(df, "struct_hh_hl_score") * np.clip(1.0 - 0.8 * _col(df, "qx_regime_flip_rate_12"), 0.15, 1.0),
        },
        {
            "candidate_id": "disc_ext_dxy_mtf_confluence",
            "category": "EXTERNAL_MACRO_CONTEXT_INTERACTION",
            "description": "Non-OTC causal currency-strength spread interacted with MTF directional confluence.",
            "fn": lambda df: np.where(
                np.astype(df["otc_classification"].astype(str) == "OTC", bool) if "otc_classification" in df.columns else False,
                0.0,
                np.tanh(_col(df, "ctx_pair_strength_spread") * 1.5) * (0.5 + 0.5 * np.abs(_col(df, "qx_mtf_bias_proxy"))),
            ),
        },
        {
            "candidate_id": "disc_ext_crypto_orderflow_basis",
            "category": "EXTERNAL_CRYPTO_CONTEXT_INTERACTION",
            "description": "Non-OTC crypto taker imbalance damped by extreme spot/perp basis divergence.",
            "fn": lambda df: np.where(
                np.astype(df["otc_classification"].astype(str) == "OTC", bool) if "otc_classification" in df.columns else False,
                0.0,
                _col(df, "ctx_crypto_taker_imb") / (1.0 + 0.04 * np.abs(_col(df, "ctx_crypto_spot_perp_basis_bps"))),
            ),
        },
        {
            "candidate_id": "disc_ext_event_vol_caution",
            "category": "EXTERNAL_MACRO_EVENT_REGIME",
            "description": "Macro VIX & NFP event window damping on high-leverage breakout signals.",
            "fn": lambda df: _col(df, "struct_breakout_confirmed")
            * (1.0 - 0.45 * np.clip(_col(df, "ctx_event_nfp_flag"), 0.0, 1.0))
            * np.clip(1.0 - np.maximum(0.0, _col(df, "ctx_vix_level") - 22.0) / 30.0, 0.25, 1.0),
        },
    ]


class QuotexFeatureDiscoveryEngine:
    """Isolated Stage 10 causal feature & pattern motif discovery subsystem."""

    def __init__(
        self,
        *,
        provider: QuotexIntelligenceProvider | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        self.research_root = _resolve_research_root(research_root)
        assert_isolated_storage_write(self.research_root)
        self.discovery_dir = self.research_root / "discovery"
        assert_isolated_storage_write(self.discovery_dir)
        self.discovery_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _catalog_path(self, track: str) -> Path:
        trk = "OTC" if str(track).upper() == "OTC" else "NON_OTC"
        return self.discovery_dir / f"discovered_{trk.lower()}.json"

    def _load_catalog(self, track: str) -> dict[str, Any]:
        p = self._catalog_path(track)
        default = {
            "schema_version": DISCOVERY_SCHEMA_VERSION,
            "otc_track": track,
            "production_schema_mutated": False,
            "auto_promoted": False,
            "retained_features": [],
            "rejected_features": [],
            "discovered_patterns": [],
            "history": [],
            "updated_at_utc": "",
        }
        if not p.exists():
            return default
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {**default, **raw}
        except Exception:
            pass
        return default

    @staticmethod
    def verify_formula_causality(
        panel: pd.DataFrame,
        fn: Callable[[pd.DataFrame], np.ndarray],
        *,
        feature_cols: list[str],
    ) -> tuple[bool, str]:
        """Perturb future rows strictly after midpoint cutoff and require exact invariance at <= cutoff."""
        if len(panel) < 20:
            return False, "INSUFFICIENT_ROWS_FOR_CAUSAL_TEST"
        mid = len(panel) // 2
        orig = np.asarray(fn(panel), dtype=np.float64)
        perturbed = panel.copy()
        rng = np.random.default_rng(12345)
        for c_name in feature_cols[: min(len(feature_cols), 32)]:
            if c_name in perturbed.columns and c_name != "otc_classification":
                vals = pd.to_numeric(perturbed[c_name], errors="coerce").fillna(0.0).to_numpy(dtype=np.float64, copy=True)
                vals[mid + 1 :] = vals[mid + 1 :] + rng.normal(0.0, 2.5, size=len(vals) - (mid + 1))
                perturbed[c_name] = vals
        alt = np.asarray(fn(perturbed), dtype=np.float64)
        pre_diff = np.nanmax(np.abs(np.nan_to_num(orig[: mid + 1]) - np.nan_to_num(alt[: mid + 1])))
        if not math.isfinite(float(pre_diff)) or float(pre_diff) > 1e-10:
            return False, f"CAUSAL_LEAKAGE_DETECTED(max_diff={pre_diff:.2e})"
        return True, "CAUSAL_INVARIANT"

    @staticmethod
    def _discover_unsupervised_cluster_motifs(
        df_tr: pd.DataFrame,
        df_val: pd.DataFrame,
        *,
        track: str,
    ) -> list[dict[str, Any]]:
        """Discover recurring multivariate latent motifs strictly on TRAIN and evaluate on VAL."""
        motif_cols = [
            c for c in (
                "qx_wick_imbalance_5",
                "qx_otc_streak_reversion",
                "qx_vol_expansion_5",
                "struct_exhaustion_score",
                "struct_range_comp_10_40",
                "qx_mtf_bias_proxy",
            )
            if c in df_tr.columns
        ]
        if len(motif_cols) < 3 or len(df_tr) < 50 or len(df_val) < 25:
            return []

        x_tr = df_tr[motif_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
        x_val = df_val[motif_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
        y_tr = df_tr["target_sign_up"].to_numpy(dtype=int)
        y_val = df_val["target_sign_up"].to_numpy(dtype=int)

        med = np.nanmedian(x_tr, axis=0)
        std = np.maximum(np.nanstd(x_tr, axis=0), 1e-6)
        z_tr = np.clip((x_tr - med) / std, -5.0, 5.0)
        z_val = np.clip((x_val - med) / std, -5.0, 5.0)

        k = min(4, max(2, len(df_tr) // 30))
        km = KMeans(n_clusters=k, n_init=8, random_state=42)
        c_tr = km.fit_predict(z_tr)
        c_val = km.predict(z_val)

        motifs: list[dict[str, Any]] = []
        base_val_up = float(np.mean(y_val))
        for cid in range(k):
            m_tr = c_tr == cid
            m_vl = c_val == cid
            n_tr_c = int(np.sum(m_tr))
            n_vl_c = int(np.sum(m_vl))
            if n_tr_c < 10 or n_vl_c < 6:
                continue
            up_tr = float(np.mean(y_tr[m_tr]))
            up_vl = float(np.mean(y_val[m_vl]))
            dir_tr = 1 if up_tr >= 0.52 else (-1 if up_tr <= 0.48 else 0)
            dir_vl = 1 if up_vl >= 0.52 else (-1 if up_vl <= 0.48 else 0)
            edge_vl = abs(up_vl - 0.5)
            consistent = dir_tr != 0 and dir_tr == dir_vl and edge_vl >= 0.04
            motifs.append({
                "pattern_id": f"DISC_MOTIF_{track}_C{cid}",
                "category": "UNSUPERVISED_CLUSTER_MOTIF",
                "otc_track": track,
                "direction": dir_tr,
                "train_n": n_tr_c,
                "val_n": n_vl_c,
                "train_up_rate": round(up_tr, 4),
                "val_up_rate": round(up_vl, 4),
                "baseline_val_up_rate": round(base_val_up, 4),
                "motif_cols": motif_cols,
                "status": "RETAINED_RESEARCH_MOTIF" if consistent else "DESCRIPTIVE_ONLY_NOT_PREDICTIVE",
                "auto_promoted": False,
            })
        return motifs

    def discover_for_panel(
        self,
        panel: pd.DataFrame,
        feature_cols: list[str],
        *,
        otc_track: str,
        target_context: str = "GENERAL",
        skip_candidate_ids: set[str] | None = None,
        custom_candidates: list[dict[str, Any]] | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Run leakage-free chronological discovery on an already built track-isolated panel."""
        track = "OTC" if str(otc_track).upper() == "OTC" else "NON_OTC"
        if panel is None or panel.empty or "split_v3" not in panel.columns:
            return {
                "status": "INSUFFICIENT_PANEL_DATA",
                "otc_track": track,
                "retained_count": 0,
                "rejected_count": 0,
                "retained": [],
                "rejected": [],
                "discovered_patterns": [],
                "production_schema_mutated": False,
            }

        df_tr = panel.loc[panel["split_v3"] == "TRAIN"].copy()
        df_val = panel.loc[panel["split_v3"].isin(["VAL_FIT", "VAL_SELECT"])].copy()
        df_ho = panel.loc[panel["split_v3"] == "LOCKED_HOLDOUT"].copy()

        if len(df_tr) < 50 or len(df_val) < MIN_VALIDATION_ROWS:
            return {
                "status": "INSUFFICIENT_VALIDATION_ROWS",
                "otc_track": track,
                "train_rows": int(len(df_tr)),
                "val_rows": int(len(df_val)),
                "retained_count": 0,
                "rejected_count": 0,
                "retained": [],
                "rejected": [],
                "discovered_patterns": [],
                "production_schema_mutated": False,
            }

        # Select top stationary baseline columns strictly on TRAIN (deterministic compact baseline)
        usable_cols = [c for c in feature_cols if c in df_tr.columns][:24]
        ext_causality_cols = [
            c for c in (
                "ctx_pair_strength_spread",
                "ctx_crypto_taker_imb",
                "ctx_crypto_spot_perp_basis_bps",
                "ctx_event_nfp_flag",
                "ctx_vix_level",
                "ctx_dxy_ret5",
                "ctx_news_24h_sentiment",
            )
            if c in panel.columns and c not in usable_cols
        ]
        causality_cols = usable_cols + ext_causality_cols
        y_tr = df_tr["target_sign_up"].to_numpy(dtype=int)
        y_val = df_val["target_sign_up"].to_numpy(dtype=int)
        if len(np.unique(y_tr)) < 2 or len(np.unique(y_val)) < 2:
            return {
                "status": "DEGENERATE_CLASS_BALANCE",
                "otc_track": track,
                "retained_count": 0,
                "rejected_count": 0,
                "retained": [],
                "rejected": [],
                "discovered_patterns": [],
                "production_schema_mutated": False,
            }

        x_base_tr = df_tr[usable_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
        x_base_val = df_val[usable_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
        mu = np.nanmean(x_base_tr, axis=0)
        sd = np.maximum(np.nanstd(x_base_tr, axis=0), 1e-6)
        z_base_tr = np.clip((x_base_tr - mu) / sd, -6.0, 6.0)
        z_base_val = np.clip((x_base_val - mu) / sd, -6.0, 6.0)

        base_clf = LogisticRegression(C=0.35, max_iter=300, random_state=42)
        base_clf.fit(z_base_tr, y_tr)
        base_p_val = np.clip(base_clf.predict_proba(z_base_val)[:, 1], 1e-5, 1.0 - 1e-5)
        base_ll = float(log_loss(y_val, base_p_val, labels=[0, 1]))
        base_acc = float(np.mean((base_p_val >= 0.5).astype(int) == y_val) * 100.0)

        skip_set = set(skip_candidate_ids or set())
        all_specs = _candidate_generators() + list(custom_candidates or [])

        retained: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        retained_train_vecs: list[np.ndarray] = []

        half_idx = len(df_val) // 2
        can_split_folds = half_idx >= MIN_HALF_FOLD_ROWS and (len(df_val) - half_idx) >= MIN_HALF_FOLD_ROWS

        for spec in all_specs:
            cid = str(spec["candidate_id"])
            if cid in skip_set:
                continue
            fn = spec["fn"]
            try:
                is_causal, causal_msg = self.verify_formula_causality(panel, fn, feature_cols=causality_cols)
            except Exception as exc:
                rejected.append({"candidate_id": cid, "status": "REJECTED", "reason": f"EVAL_ERROR:{exc}"})
                continue

            if not is_causal:
                rejected.append({"candidate_id": cid, "status": "REJECTED", "reason": causal_msg})
                continue

            v_tr = np.nan_to_num(np.asarray(fn(df_tr), dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
            v_val = np.nan_to_num(np.asarray(fn(df_val), dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
            sd_v = float(np.std(v_tr))
            if sd_v < 1e-9:
                rejected.append({"candidate_id": cid, "status": "REJECTED", "reason": "ZERO_VARIANCE_IN_TRAIN"})
                continue

            # Redundancy check vs baseline features & retained discovery vectors (TRAIN-only)
            max_corr = 0.0
            max_corr_with = ""
            for col_i, c_name in enumerate(usable_cols):
                b_vec = x_base_tr[:, col_i]
                if float(np.std(b_vec)) > 1e-9:
                    cc = abs(float(np.corrcoef(v_tr, b_vec)[0, 1]))
                    if math.isfinite(cc) and cc > max_corr:
                        max_corr = cc
                        max_corr_with = c_name
            for idx_r, r_vec in enumerate(retained_train_vecs):
                cc = abs(float(np.corrcoef(v_tr, r_vec)[0, 1]))
                if math.isfinite(cc) and cc > max_corr:
                    max_corr = cc
                    max_corr_with = f"retained_{idx_r}"

            if max_corr > MAX_REDUNDANCY_CORR:
                rejected.append({
                    "candidate_id": cid,
                    "category": spec.get("category", "DISCOVERY"),
                    "status": "REJECTED",
                    "reason": f"REDUNDANT_WITH:{max_corr_with}(corr={max_corr:.3f})",
                    "max_abs_corr": round(max_corr, 4),
                })
                continue

            # Fold-consistency IC check across chronological early/late VAL halves
            if can_split_folds:
                v_e, y_e = v_val[:half_idx], y_val[:half_idx]
                v_l, y_l = v_val[half_idx:], y_val[half_idx:]
                ic_e = float(np.corrcoef(v_e, y_e)[0, 1]) if np.std(v_e) > 1e-9 and len(np.unique(y_e)) >= 2 else 0.0
                ic_l = float(np.corrcoef(v_l, y_l)[0, 1]) if np.std(v_l) > 1e-9 and len(np.unique(y_l)) >= 2 else 0.0
                if abs(ic_e) >= 0.04 and abs(ic_l) >= 0.04 and (ic_e * ic_l < 0.0):
                    rejected.append({
                        "candidate_id": cid,
                        "category": spec.get("category", "DISCOVERY"),
                        "status": "REJECTED",
                        "reason": f"UNSTABLE_SIGN_FLIP(ic_early={ic_e:+.3f},ic_late={ic_l:+.3f})",
                    })
                    continue

            # Measure incremental out-of-sample LogLoss & accuracy delta
            mu_v = float(np.mean(v_tr))
            z_cand_tr = np.clip((v_tr - mu_v) / sd_v, -6.0, 6.0).reshape(-1, 1)
            z_cand_val = np.clip((v_val - mu_v) / sd_v, -6.0, 6.0).reshape(-1, 1)

            aug_tr = np.hstack([z_base_tr, z_cand_tr])
            aug_val = np.hstack([z_base_val, z_cand_val])
            aug_clf = LogisticRegression(C=0.35, max_iter=300, random_state=42)
            aug_clf.fit(aug_tr, y_tr)
            aug_p_val = np.clip(aug_clf.predict_proba(aug_val)[:, 1], 1e-5, 1.0 - 1e-5)
            aug_ll = float(log_loss(y_val, aug_p_val, labels=[0, 1]))
            aug_acc = float(np.mean((aug_p_val >= 0.5).astype(int) == y_val) * 100.0)

            ll_lift = round(base_ll - aug_ll, 6)
            acc_delta = round(aug_acc - base_acc, 3)

            if ll_lift >= MIN_OOS_LOGLOSS_LIFT and acc_delta >= -0.25:
                retained_train_vecs.append(v_tr)
                retained.append({
                    "candidate_id": cid,
                    "category": spec.get("category", "DISCOVERY"),
                    "description": spec.get("description", ""),
                    "otc_track": track,
                    "target_context": target_context,
                    "status": "RETAINED_RESEARCH_CANDIDATE",
                    "auto_promoted": False,
                    "causal_check": causal_msg,
                    "max_abs_corr_with_baseline": round(max_corr, 4),
                    "baseline_val_logloss": round(base_ll, 6),
                    "augmented_val_logloss": round(aug_ll, 6),
                    "oos_logloss_lift": ll_lift,
                    "val_accuracy_delta_pp": acc_delta,
                    "val_rows": int(len(df_val)),
                })
            else:
                rejected.append({
                    "candidate_id": cid,
                    "category": spec.get("category", "DISCOVERY"),
                    "status": "REJECTED",
                    "reason": f"NO_INCREMENTAL_OOS_LIFT(ll_lift={ll_lift:+.6f},acc_delta={acc_delta:+.2f}pp)",
                    "oos_logloss_lift": ll_lift,
                    "val_accuracy_delta_pp": acc_delta,
                })

        motifs = self._discover_unsupervised_cluster_motifs(df_tr, df_val, track=track)

        summary = {
            "schema_version": DISCOVERY_SCHEMA_VERSION,
            "otc_track": track,
            "target_context": target_context,
            "status": "DISCOVERY_COMPLETED",
            "production_schema_mutated": False,
            "auto_promoted": False,
            "baseline_val_logloss": round(base_ll, 6),
            "baseline_val_accuracy_pct": round(base_acc, 2),
            "train_rows": int(len(df_tr)),
            "val_rows": int(len(df_val)),
            "holdout_rows_preserved_untouched": int(len(df_ho)),
            "candidates_evaluated": len(retained) + len(rejected),
            "retained_count": len(retained),
            "rejected_count": len(rejected),
            "retained": retained,
            "rejected": rejected,
            "discovered_patterns": motifs,
            "discovered_at_utc": datetime.now(UTC).isoformat(),
        }

        if persist:
            with self._lock:
                cat = self._load_catalog(track)
                # Merge unique candidate IDs cleanly preserving latest metrics
                ret_map = {r["candidate_id"]: r for r in cat.get("retained_features", []) if isinstance(r, dict)}
                for r in retained:
                    ret_map[r["candidate_id"]] = r
                rej_map = {r["candidate_id"]: r for r in cat.get("rejected_features", []) if isinstance(r, dict)}
                for r in rejected:
                    if r["candidate_id"] not in ret_map:
                        rej_map[r["candidate_id"]] = r
                cat["retained_features"] = sorted(ret_map.values(), key=lambda x: -float(x.get("oos_logloss_lift", 0.0)))
                cat["rejected_features"] = list(rej_map.values())[-100:]
                cat["discovered_patterns"] = motifs
                cat["production_schema_mutated"] = False
                cat["auto_promoted"] = False
                cat["updated_at_utc"] = summary["discovered_at_utc"]
                hist = list(cat.get("history") or [])
                hist.append({
                    "ts_utc": summary["discovered_at_utc"],
                    "target_context": target_context,
                    "evaluated": summary["candidates_evaluated"],
                    "retained_count": summary["retained_count"],
                    "rejected_count": summary["rejected_count"],
                })
                cat["history"] = hist[-25:]
                _atomic_write_json(self._catalog_path(track), cat)

        return summary

    def discover_for_track(
        self,
        otc_classification: QuotexOTCClassification | str,
        *,
        timeframe: str = "5m",
        horizon: str = "15m",
        require_genuine_data: bool = True,
        target_context: str = "GENERAL",
        skip_candidate_ids: set[str] | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Collect isolated bundles strictly for one Quotex track and run causal feature discovery."""
        track = "OTC" if str(getattr(otc_classification, "value", otc_classification)).upper() == "OTC" else "NON_OTC"
        profiles = get_quotex_symbols_by_track(track)
        bundles: list[dict[str, Any]] = []
        for prof in profiles:
            b = self.provider.get_candles_and_df(
                prof.canonical_symbol,
                timeframe=timeframe,
                allow_causal_resample=True,
                min_required_bars=70,
            )
            if b["df"].empty or len(b["df"]) < 70:
                continue
            if require_genuine_data and not b.get("is_genuine_market_data", False):
                continue
            bundles.append(b)

        if not bundles:
            return {
                "schema_version": DISCOVERY_SCHEMA_VERSION,
                "otc_track": track,
                "status": "WAITING_FOR_GENUINE_QUOTEX_DATA" if require_genuine_data else "INSUFFICIENT_DATA",
                "retained_count": 0,
                "rejected_count": 0,
                "retained": [],
                "rejected": [],
                "discovered_patterns": [],
                "production_schema_mutated": False,
            }

        built = build_quotex_labeled_panel(
            bundles,
            timeframe=timeframe,
            horizon_label=horizon,
            min_total_rows_for_split=90,
        )
        if not built.get("sufficient"):
            return {
                "schema_version": DISCOVERY_SCHEMA_VERSION,
                "otc_track": track,
                "status": "INSUFFICIENT_LABELED_ROWS",
                "reason": built.get("reason", ""),
                "retained_count": 0,
                "rejected_count": 0,
                "retained": [],
                "rejected": [],
                "discovered_patterns": [],
                "production_schema_mutated": False,
            }

        panel_eval = built["panel"]
        try:
            from intelligence.quotex.quotex_external_context import QuotexExternalContextEngine

            ctx_eng = QuotexExternalContextEngine(research_root=self.research_root)
            sym_col = "canonical_symbol" if "canonical_symbol" in panel_eval.columns else ("symbol" if "symbol" in panel_eval.columns else None)
            if sym_col is not None:
                parts = []
                for sym_val, grp in panel_eval.groupby(sym_col, sort=False):
                    prof_s = classify_quotex_instrument(str(sym_val), allow_unregistered=True)
                    parts.append(ctx_eng.attach_causal_context_to_panel(grp, prof_s))
                if parts:
                    panel_eval = pd.concat(parts).sort_index()
        except Exception:
            pass

        return self.discover_for_panel(
            panel_eval,
            list(built["feature_cols"] or QUOTEX_ALL_FEATURE_NAMES),
            otc_track=track,
            target_context=target_context,
            skip_candidate_ids=skip_candidate_ids,
            persist=persist,
        )

    def get_discovery_summary(self) -> dict[str, Any]:
        """Return persisted OTC & NON_OTC discovery catalogs for telemetry and UI."""
        with self._lock:
            otc = self._load_catalog("OTC")
            non_otc = self._load_catalog("NON_OTC")
        return {
            "schema_version": DISCOVERY_SCHEMA_VERSION,
            "discovery_dir": str(self.discovery_dir),
            "production_schema_mutated": False,
            "auto_promotion_enabled": False,
            "otc": otc,
            "non_otc": non_otc,
            "total_retained": len(otc.get("retained_features") or []) + len(non_otc.get("retained_features") or []),
            "total_rejected": len(otc.get("rejected_features") or []) + len(non_otc.get("rejected_features") or []),
            "total_patterns": len(otc.get("discovered_patterns") or []) + len(non_otc.get("discovered_patterns") or []),
        }
