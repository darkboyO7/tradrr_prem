"""Independent Unsupervised Market-Discovery Engine for JARVIS Quotex (Phase 2).

Discovers empirical latent market regimes, structural drift, and out-of-distribution
unknown market conditions independently for strictly partitioned `OTC` vs `NON_OTC`
Quotex tracks:
- Strictly causal fitting on `TRAIN` rows only (`split_v3 == "TRAIN"` when present,
  else first 65% chronological rows). Zero future or `LOCKED_HOLDOUT` leakage.
- Pipeline: `RobustScaler` -> `PCA(min(6, F))` -> `KMeans(k)` & BIC-selected
  `GaussianMixture(k in 3..6, covariance_type="diag")` + `HDBSCAN` (noise `-1`
  detects unknown regimes) + `IsolationForest(contamination=0.06)` + optional DAE
  reconstruction anomaly score telemetry.
- Structural Change / Drift Detector comparing late `TRAIN`/validation tail cluster
  distribution & PCA centroid distance against the early `TRAIN` baseline.
- Strict Chronological Predictive Utility & Stability Gate evaluated ONLY on
  validation rows (`VAL_FIT` / `VAL_SELECT`), never assuming clusters are profitable
  signals by default.
- Track-isolated persistence under `research_root / "unsupervised"` guarded by
  `assert_isolated_storage_write`. Permanent Quotex execution quarantine enforced.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
from pathlib import Path
import pickle
import threading
from typing import Any

import numpy as np
import pandas as pd
from sklearn.cluster import HDBSCAN, KMeans
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.metrics import silhouette_score
from sklearn.mixture import GaussianMixture
from sklearn.preprocessing import RobustScaler

from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_instruments import QuotexOTCClassification
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider

logger = get_logger("quotex_unsupervised")

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"

MIN_TRAIN_ROWS = 60
CLUSTER_K_CANDIDATES: tuple[int, ...] = (3, 4, 5, 6)
MAX_PCA_COMPONENTS = 6
ISOLATION_CONTAMINATION = 0.06
DRIFT_ALERT_THRESHOLD = 0.45
UTILITY_MIN_SILHOUETTE = 0.05
UTILITY_MIN_CLUSTER_DELTA = 0.08
UTILITY_MIN_CLUSTER_N = 8
UTILITY_MIN_VAL_ROWS = 16
_MAX_HDBSCAN_REF_POINTS = 2500


def _normalize_track(otc_classification: QuotexOTCClassification | str) -> str:
    """Validate and normalize Quotex track strictly to 'OTC' or 'NON_OTC'."""
    if isinstance(otc_classification, QuotexOTCClassification):
        val = otc_classification.value
    else:
        val = str(otc_classification or "").strip().upper()
    if val not in ("OTC", "NON_OTC"):
        raise ValueError(
            f"Unsupported otc_classification '{otc_classification}': must be strictly 'OTC' or 'NON_OTC'."
        )
    return val


def _validate_df_track_purity(df: pd.DataFrame, expected_track: str) -> None:
    """Fail closed if a DataFrame mixes or contradicts the expected OTC vs NON_OTC track."""
    if df is None or df.empty or "otc_classification" not in df.columns:
        return
    vals = df["otc_classification"].dropna().tolist()
    for raw in vals:
        norm = str(getattr(raw, "value", raw) or "").strip().upper()
        if norm != expected_track:
            raise ValueError(
                f"Cross-track isolation violation: expected '{expected_track}' rows, found '{norm}'."
            )


def _resolve_research_root(research_root: Path | str | None) -> Path:
    """Resolve isolated Quotex research root via argument, JARVIS_STORAGE_ROOT, or fallback."""
    if research_root is not None and str(research_root).strip():
        return Path(research_root)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "quotex_research"
    return DEFAULT_QUOTEX_RESEARCH_ROOT


def _atomic_write_json(path: Path, payload: Any) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _atomic_write_pickle(path: Path, payload: Any) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    assert_isolated_storage_write(tmp)
    with tmp.open("wb") as fh:
        pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(path)


def _extract_binary_target(series: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Convert directional target series into `(y_up_float, valid_mask)` without fabrication."""
    raw = pd.to_numeric(series, errors="coerce").to_numpy(dtype=float)
    valid = np.isfinite(raw)
    y_up = np.zeros(len(raw), dtype=float)
    if not valid.any():
        return y_up, valid
    v_vals = raw[valid]
    col_name = str(series.name or "").strip().lower()
    if col_name == "target_class" or (np.nanmin(v_vals) >= 0.0 and np.nanmax(v_vals) >= 1.5):
        y_up[valid] = (v_vals >= 1.5).astype(float)
    else:
        y_up[valid] = (v_vals > 0.5 if np.nanmin(v_vals) >= 0.0 else v_vals > 0.0).astype(float)
    return y_up, valid


def _safe_mean_from_candidates(
    df: pd.DataFrame,
    mask: np.ndarray,
    candidates: tuple[str, ...],
    *,
    scale_rsi_norm: bool = False,
) -> float | None:
    """Compute finite cluster mean from the first matching candidate column."""
    if not bool(mask.any()):
        return None
    for col in candidates:
        if col not in df.columns:
            continue
        vals = pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=float)[mask]
        finite = vals[np.isfinite(vals)]
        if finite.size == 0:
            continue
        mean_val = float(np.mean(finite))
        if scale_rsi_norm and "norm" in col.lower():
            mean_val = 50.0 + 50.0 * mean_val
        return round(mean_val, 4)
    return None


def _compute_jsd_base2(p: np.ndarray, q: np.ndarray) -> float:
    """Compute symmetric Jensen-Shannon divergence in [0, 1] using log base 2."""
    p_s = np.maximum(np.asarray(p, dtype=float), 0.0) + 1e-3
    q_s = np.maximum(np.asarray(q, dtype=float), 0.0) + 1e-3
    p_s /= np.sum(p_s)
    q_s /= np.sum(q_s)
    m = 0.5 * (p_s + q_s)
    kl_pm = float(np.sum(p_s * np.log2(p_s / m)))
    kl_qm = float(np.sum(q_s * np.log2(q_s / m)))
    return float(np.clip(0.5 * (kl_pm + kl_qm), 0.0, 1.0))


def _score_isolation_anomaly(
    decision_values: np.ndarray,
    pos_span: float,
    neg_span: float,
) -> np.ndarray:
    """Map IsolationForest decision_function (`<0` outlier) smoothly onto [0, 1]."""
    vals = np.asarray(decision_values, dtype=float)
    out = np.empty_like(vals, dtype=float)
    pos_mask = vals >= 0.0
    if pos_mask.any():
        out[pos_mask] = 0.65 * np.power(
            np.clip((pos_span - vals[pos_mask]) / max(pos_span, 1e-4), 0.0, 1.0),
            1.15,
        )
    if (~pos_mask).any():
        out[~pos_mask] = 0.65 + 0.35 * (1.0 - np.exp(vals[~pos_mask] / max(neg_span, 1e-4)))
    return np.clip(out, 0.0, 1.0)


def _build_hdbscan_reference(
    z_train: np.ndarray,
    labels: np.ndarray,
    *,
    min_samples: int,
    random_state: int,
) -> dict[str, Any]:
    """Build causal nearest-core-support reference for HDBSCAN label assignment."""
    unique_clusters = sorted(int(c) for c in np.unique(labels) if int(c) >= 0)
    if not unique_clusters:
        return {"clusters": {}, "points": np.empty((0, z_train.shape[1]), dtype=float), "point_labels": np.empty(0, dtype=int)}

    rng = np.random.default_rng(random_state)
    max_per_cluster = max(20, _MAX_HDBSCAN_REF_POINTS // max(len(unique_clusters), 1))
    ref_points: list[np.ndarray] = []
    ref_labels: list[np.ndarray] = []
    cluster_radii: dict[int, float] = {}

    for cid in unique_clusters:
        pts_all = z_train[labels == cid]
        if len(pts_all) > max_per_cluster:
            sel = np.sort(rng.choice(len(pts_all), size=max_per_cluster, replace=False))
            pts = pts_all[sel]
        else:
            pts = pts_all

        if len(pts) >= 2:
            diff = pts[:, None, :] - pts[None, :, :]
            dists = np.sqrt(np.sum(diff * diff, axis=-1))
            np.fill_diagonal(dists, np.inf)
            k_nn = min(max(1, min_samples), len(pts) - 1)
            kth = np.partition(dists, k_nn - 1, axis=1)[:, k_nn - 1]
            radius = max(float(np.quantile(kth, 0.95) * 1.25), 1e-4)
        else:
            radius = 1e-4
        cluster_radii[cid] = radius

        ref_points.append(pts)
        ref_labels.append(np.full(len(pts), cid, dtype=int))

    return {
        "clusters": cluster_radii,
        "points": np.vstack(ref_points).astype(float),
        "point_labels": np.concatenate(ref_labels).astype(int),
    }


def _assign_hdbscan_labels(z_points: np.ndarray, hdb_ref: dict[str, Any]) -> np.ndarray:
    """Assign HDBSCAN cluster ID or `-1` (unknown/noise) based on TRAIN cluster support."""
    n = len(z_points)
    if n == 0:
        return np.empty(0, dtype=int)
    clusters: dict[int, float] = hdb_ref.get("clusters") or {}
    ref_pts: np.ndarray = hdb_ref.get("points", np.empty((0, 0), dtype=float))
    ref_lbls: np.ndarray = hdb_ref.get("point_labels", np.empty(0, dtype=int))
    if not clusters or len(ref_pts) == 0:
        return np.full(n, -1, dtype=int)

    out = np.full(n, -1, dtype=int)
    cids = sorted(clusters.keys())
    best_ratio = np.full(n, np.inf, dtype=float)
    best_cid = np.full(n, -1, dtype=int)

    for cid in cids:
        c_pts = ref_pts[ref_lbls == cid]
        if len(c_pts) == 0:
            continue
        min_d_chunks: list[np.ndarray] = []
        for start in range(0, n, 256):
            chunk = z_points[start : start + 256]
            diff = chunk[:, None, :] - c_pts[None, :, :]
            min_d_chunks.append(np.sqrt(np.sum(diff * diff, axis=-1)).min(axis=1))
        min_d = np.concatenate(min_d_chunks)
        ratio = min_d / max(float(clusters[cid]), 1e-6)
        better = (ratio <= 1.0) & (ratio < best_ratio)
        best_ratio[better] = ratio[better]
        best_cid[better] = cid

    valid = best_cid >= 0
    out[valid] = best_cid[valid]
    return out


def _normalize_dae_values(values: np.ndarray, dae_ref: dict[str, Any] | None) -> np.ndarray:
    """Normalize raw DAE anomaly scores onto [0, 1] using TRAIN quantiles when fitted."""
    arr = np.asarray(values, dtype=float)
    if dae_ref and isinstance(dae_ref.get("quantiles_101"), list) and len(dae_ref["quantiles_101"]) >= 2:
        qs = np.asarray(dae_ref["quantiles_101"], dtype=float)
        if float(qs[-1] - qs[0]) > 1e-12:
            idx = np.searchsorted(qs, arr, side="right")
            return np.clip(idx.astype(float) / float(len(qs) - 1), 0.0, 1.0)
    # Already-bounded [0, 1] CDF vs unbounded positive MSE
    out = np.where((arr >= 0.0) & (arr <= 1.0), arr, 1.0 - np.exp(-np.maximum(arr, 0.0)))
    return np.clip(out, 0.0, 1.0)


class QuotexUnsupervisedEngine:
    """Track-isolated Phase 2 Unsupervised Market-Discovery Engine for Quotex."""

    def __init__(
        self,
        *,
        provider: QuotexIntelligenceProvider | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        self.research_root = _resolve_research_root(research_root)
        assert_isolated_storage_write(self.research_root)
        self.unsupervised_dir = self.research_root / "unsupervised"
        assert_isolated_storage_write(self.unsupervised_dir)
        self.unsupervised_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._bundle_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}

    def _bundle_path(self, track: str) -> Path:
        return self.unsupervised_dir / f"unsupervised_{track.lower()}_bundle.pkl"

    def _summary_path(self, track: str) -> Path:
        return self.unsupervised_dir / f"unsupervised_{track.lower()}_summary.json"

    def _load_bundle(self, track: str) -> dict[str, Any] | None:
        path = self._bundle_path(track)
        with self._lock:
            if not path.exists():
                self._bundle_cache.pop(track, None)
                return None
            try:
                st = path.stat()
                sig = (int(st.st_size), int(st.st_mtime_ns))
                cached = self._bundle_cache.get(track)
                if cached is not None and cached[0] == sig:
                    return cached[1]
                with path.open("rb") as fh:
                    bundle = pickle.load(fh)
                if not isinstance(bundle, dict):
                    return None
                self._bundle_cache[track] = (sig, bundle)
                return bundle
            except Exception as exc:
                logger.warning("Failed to load unsupervised bundle for %s: %s", track, exc)
                return None

    @staticmethod
    def _failure_summary(track: str, reason: str, *, train_rows: int = 0, val_rows: int = 0) -> dict[str, Any]:
        return {
            "available": False,
            "success": False,
            "otc_track": track,
            "reason": reason,
            "train_rows": int(train_rows),
            "val_rows": int(val_rows),
            "cluster_predictive_utility_verified": False,
            "structural_drift_score": 0.0,
            "structural_change_detected": False,
            "cluster_profiles": {},
            "execution_prohibited": True,
            "auto_promotion_enabled": False,
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }

    def fit_and_discover(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        feature_df: pd.DataFrame,
        feature_cols: list[str],
        split_col: str = "split_v3",
        target_col: str = "target_sign_up",
        dae_scores: np.ndarray | None = None,
        random_state: int = 42,
    ) -> dict[str, Any]:
        """Discover latent market regimes strictly on TRAIN and gate utility strictly on VAL."""
        track = _normalize_track(otc_classification)
        if feature_df is None or feature_df.empty:
            return self._failure_summary(track, "Empty feature_df supplied.")
        _validate_df_track_purity(feature_df, track)

        df = feature_df.reset_index(drop=True).copy()
        dae_arr: np.ndarray | None = None
        if dae_scores is not None:
            dae_arr = np.asarray(dae_scores, dtype=float).reshape(-1)
            if len(dae_arr) != len(df):
                raise ValueError(f"dae_scores length ({len(dae_arr)}) must match feature_df length ({len(df)}).")

        # Enforce strict chronological order without breaking dae_scores alignment
        if "timestamp" in df.columns:
            ts = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
            if ts.notna().all() and not ts.is_monotonic_increasing:
                order = np.argsort(ts.astype("int64").to_numpy(), kind="mergesort")
                df = df.iloc[order].reset_index(drop=True)
                if dae_arr is not None:
                    dae_arr = dae_arr[order]

        valid_cols: list[str] = []
        seen_cols: set[str] = set()
        for c in feature_cols:
            if c in df.columns and c not in seen_cols:
                seen_cols.add(c)
                valid_cols.append(c)
        if not valid_cols:
            return self._failure_summary(track, "No requested feature_cols present in feature_df.")

        if split_col in df.columns:
            split_vals = df[split_col].astype(str).str.strip().str.upper().to_numpy()
            train_idx = np.flatnonzero(split_vals == "TRAIN")
            val_idx = np.flatnonzero(np.isin(split_vals, ("VAL_FIT", "VAL_SELECT")))
            split_source = f"column:{split_col}"
        else:
            n_train = int(math.floor(0.65 * len(df)))
            train_idx = np.arange(0, n_train, dtype=int)
            val_idx = np.arange(n_train, len(df), dtype=int)
            split_source = "chronological_65_35"

        if len(train_idx) < MIN_TRAIN_ROWS:
            return self._failure_summary(
                track,
                f"Insufficient TRAIN rows ({len(train_idx)} < {MIN_TRAIN_ROWS}) for unsupervised discovery.",
                train_rows=len(train_idx),
                val_rows=len(val_idx),
            )

        # Strictly TRAIN-fitted preprocessing (zero future or holdout statistics)
        raw_mat = np.column_stack(
            [pd.to_numeric(df[c], errors="coerce").to_numpy(dtype=float) for c in valid_cols]
        )
        raw_mat = np.where(np.isfinite(raw_mat), raw_mat, np.nan)

        train_raw = raw_mat[train_idx]
        train_medians = np.zeros(len(valid_cols), dtype=float)
        for j in range(len(valid_cols)):
            col_vals = train_raw[:, j]
            finite_vals = col_vals[np.isfinite(col_vals)]
            train_medians[j] = float(np.median(finite_vals)) if finite_vals.size > 0 else 0.0

        def _impute(mat: np.ndarray) -> np.ndarray:
            filled = mat.copy()
            nan_r, nan_c = np.where(~np.isfinite(filled))
            if nan_r.size > 0:
                filled[nan_r, nan_c] = train_medians[nan_c]
            return filled

        x_train_imp = _impute(train_raw)
        scaler = RobustScaler()
        x_train_scaled = np.clip(scaler.fit_transform(x_train_imp), -12.0, 12.0)

        has_val = len(val_idx) > 0
        x_val_scaled = (
            np.clip(scaler.transform(_impute(raw_mat[val_idx])), -12.0, 12.0)
            if has_val
            else np.empty((0, len(valid_cols)), dtype=float)
        )

        # PCA projection strictly fitted on TRAIN
        n_pca = min(MAX_PCA_COMPONENTS, len(valid_cols))
        pca = PCA(n_components=n_pca, random_state=random_state)
        z_train = pca.fit_transform(x_train_scaled)
        z_val = pca.transform(x_val_scaled) if has_val else np.empty((0, n_pca), dtype=float)

        # Select k in 3..6 by lowest GMM BIC strictly on TRAIN
        bic_by_k: dict[str, float] = {}
        best_k = CLUSTER_K_CANDIDATES[0]
        best_bic = float("inf")
        best_gmm: GaussianMixture | None = None
        for k in CLUSTER_K_CANDIDATES:
            if k >= len(z_train):
                continue
            gmm_k = GaussianMixture(
                n_components=k,
                covariance_type="diag",
                reg_covar=1e-4,
                n_init=5,
                max_iter=300,
                random_state=random_state,
            )
            gmm_k.fit(z_train)
            bic_val = float(gmm_k.bic(z_train))
            bic_by_k[str(k)] = round(bic_val, 4)
            if bic_val < best_bic:
                best_bic = bic_val
                best_k = k
                best_gmm = gmm_k

        if best_gmm is None:
            return self._failure_summary(track, "Failed to fit GaussianMixture on TRAIN.", train_rows=len(train_idx))

        kmeans = KMeans(n_clusters=best_k, n_init=10, random_state=random_state)
        kmeans.fit(z_train)

        min_cluster_size = max(5, min(20, int(round(0.05 * len(z_train)))))
        min_samples = max(3, min(6, min_cluster_size // 2))
        hdbscan_model = HDBSCAN(
            min_cluster_size=min_cluster_size,
            min_samples=min_samples,
            copy=True,
        )
        hdb_train_labels = hdbscan_model.fit_predict(z_train).astype(int)
        hdb_ref = _build_hdbscan_reference(
            z_train,
            hdb_train_labels,
            min_samples=min_samples,
            random_state=random_state,
        )
        hdb_val_labels = _assign_hdbscan_labels(z_val, hdb_ref) if has_val else np.empty(0, dtype=int)

        iso = IsolationForest(
            contamination=ISOLATION_CONTAMINATION,
            n_estimators=200,
            random_state=random_state,
        )
        iso.fit(x_train_scaled)
        train_iso_df = iso.decision_function(x_train_scaled)
        iso_pos_span = max(float(np.quantile(train_iso_df, 0.95)), 0.05)
        iso_neg_span = max(float(-np.min(train_iso_df)), 0.05)
        train_iso_scores = _score_isolation_anomaly(train_iso_df, iso_pos_span, iso_neg_span)
        val_iso_df = iso.decision_function(x_val_scaled) if has_val else np.empty(0, dtype=float)
        val_iso_scores = _score_isolation_anomaly(val_iso_df, iso_pos_span, iso_neg_span) if has_val else np.empty(0, dtype=float)

        # Optional DAE telemetry calibrated strictly on TRAIN
        dae_ref: dict[str, Any] | None = None
        dae_train_clean: np.ndarray | None = None
        dae_val_clean: np.ndarray | None = None
        dae_train_norm: np.ndarray | None = None
        if dae_arr is not None:
            d_tr_raw = dae_arr[train_idx]
            d_fin = d_tr_raw[np.isfinite(d_tr_raw)]
            d_med = float(np.median(d_fin)) if d_fin.size > 0 else 0.0
            dae_train_clean = np.where(np.isfinite(d_tr_raw), d_tr_raw, d_med)
            dae_ref = {
                "median": d_med,
                "mean": float(np.mean(dae_train_clean)),
                "std": float(np.std(dae_train_clean)),
                "p90": float(np.quantile(dae_train_clean, 0.90)),
                "p95": float(np.quantile(dae_train_clean, 0.95)),
                "quantiles_101": [float(q) for q in np.quantile(dae_train_clean, np.linspace(0.0, 1.0, 101))],
            }
            dae_train_norm = _normalize_dae_values(dae_train_clean, dae_ref)
            if has_val:
                d_va_raw = dae_arr[val_idx]
                dae_val_clean = np.where(np.isfinite(d_va_raw), d_va_raw, d_med)

        # Structural Change / Drift Detector (early TRAIN baseline vs validation/late TRAIN tail)
        gmm_train_probs = best_gmm.predict_proba(z_train)
        gmm_train_labels = np.argmax(gmm_train_probs, axis=1).astype(int)
        gmm_val_probs = best_gmm.predict_proba(z_val) if has_val else np.empty((0, best_k), dtype=float)
        gmm_val_labels = np.argmax(gmm_val_probs, axis=1).astype(int) if has_val else np.empty(0, dtype=int)

        n_early = max(20, int(round(0.60 * len(z_train))))
        z_early = z_train[:n_early]
        p_early = np.mean(gmm_train_probs[:n_early], axis=0)
        mu_early = np.mean(z_early, axis=0)
        sigma_early = np.maximum(np.std(z_early, axis=0), 1e-3)

        if len(z_val) >= 15:
            tail_n = min(len(z_val), max(30, len(z_val) // 2)) if len(z_val) > 60 else len(z_val)
            z_tail = z_val[-tail_n:]
            p_tail = np.mean(gmm_val_probs[-tail_n:], axis=0)
            dae_tail_arr = dae_val_clean[-tail_n:] if dae_val_clean is not None else None
            drift_window_source = "validation_tail"
        else:
            z_tail = np.vstack([z_train[n_early:], z_val]) if has_val else z_train[n_early:]
            p_tail_probs = np.vstack([gmm_train_probs[n_early:], gmm_val_probs]) if has_val else gmm_train_probs[n_early:]
            p_tail = np.mean(p_tail_probs, axis=0)
            if dae_train_clean is not None:
                dae_tail_arr = (
                    np.concatenate([dae_train_clean[n_early:], dae_val_clean])
                    if dae_val_clean is not None
                    else dae_train_clean[n_early:]
                )
            else:
                dae_tail_arr = None
            drift_window_source = "late_train_plus_val_tail"

        jsd_cluster = _compute_jsd_base2(p_early, p_tail)
        z_centroid_shift = float(np.sqrt(np.mean(((np.mean(z_tail, axis=0) - mu_early) / sigma_early) ** 2)))
        centroid_drift = 1.0 - math.exp(-0.65 * z_centroid_shift)

        if dae_train_clean is not None and dae_tail_arr is not None and len(dae_tail_arr) > 0:
            dae_early = dae_train_clean[:n_early]
            d_iqr = max(
                float(np.quantile(dae_early, 0.75) - np.quantile(dae_early, 0.25)),
                float(np.std(dae_early)),
                1e-3,
            )
            dae_z = abs(float(np.median(dae_tail_arr) - np.median(dae_early))) / d_iqr
            dae_drift = 1.0 - math.exp(-0.50 * dae_z)
            structural_drift_score = float(np.clip(0.40 * jsd_cluster + 0.45 * centroid_drift + 0.15 * dae_drift, 0.0, 1.0))
        else:
            dae_drift = 0.0
            structural_drift_score = float(np.clip(0.45 * jsd_cluster + 0.55 * centroid_drift, 0.0, 1.0))
        structural_change_detected = bool(structural_drift_score >= DRIFT_ALERT_THRESHOLD)

        # Target extraction (never touches LOCKED_HOLDOUT)
        has_target = target_col in df.columns
        if has_target:
            y_all, y_valid_all = _extract_binary_target(df[target_col])
            y_train = y_all[train_idx]
            y_train_valid = y_valid_all[train_idx]
            y_val = y_all[val_idx] if has_val else np.empty(0, dtype=float)
            y_val_valid = y_valid_all[val_idx] if has_val else np.empty(0, dtype=bool)
        else:
            y_train = np.empty(len(train_idx), dtype=float)
            y_train_valid = np.zeros(len(train_idx), dtype=bool)
            y_val = np.empty(len(val_idx), dtype=float)
            y_val_valid = np.zeros(len(val_idx), dtype=bool)

        # Cluster Profiles on TRAIN (+ validation count/up_rate audit)
        df_train_view = df.iloc[train_idx]
        cluster_profiles: dict[str, dict[str, Any]] = {}
        for cid in range(best_k):
            m_tr = gmm_train_labels == cid
            n_tr_c = int(m_tr.sum())
            m_tr_y = m_tr & y_train_valid
            up_rate_tr = round(float(np.mean(y_train[m_tr_y])), 4) if bool(m_tr_y.any()) else None

            m_va = (gmm_val_labels == cid) if has_val else np.zeros(0, dtype=bool)
            n_va_c = int(m_va.sum()) if has_val else 0
            m_va_y = (m_va & y_val_valid) if has_val else np.zeros(0, dtype=bool)
            n_va_y_c = int(m_va_y.sum()) if has_val else 0
            up_rate_va = round(float(np.mean(y_val[m_va_y])), 4) if bool(m_va_y.any()) else None

            sign_consistent = (
                up_rate_tr is not None
                and up_rate_va is not None
                and ((up_rate_tr - 0.5) * (up_rate_va - 0.5) > 0.0)
            )
            individual_validated = bool(
                n_va_y_c >= 8
                and sign_consistent
                and up_rate_va is not None
                and abs(up_rate_va - 0.5) >= 0.05
            )

            profile_entry: dict[str, Any] = {
                "cluster_id": int(cid),
                "size_train": n_tr_c,
                "share_train": round(n_tr_c / max(len(train_idx), 1), 4),
                "size_val": n_va_c,
                "valid_val_n": n_va_y_c,
                "cluster_validated": individual_validated,
                "mean_rsi": _safe_mean_from_candidates(
                    df_train_view,
                    m_tr,
                    ("rsi_14", "rsi", "wilder_rsi_14", "rsi_norm_14", "rsi_norm"),
                    scale_rsi_norm=True,
                ),
                "mean_natr": _safe_mean_from_candidates(
                    df_train_view,
                    m_tr,
                    ("natr_14", "natr", "natr_pct", "volatility_ratio_norm"),
                ),
                "mean_momentum": _safe_mean_from_candidates(
                    df_train_view,
                    m_tr,
                    ("momentum_score", "momentum", "macd_norm", "log_return_5", "log_return_1", "ema9_slope_5"),
                ),
                "up_rate_train": up_rate_tr,
                "up_rate_val": up_rate_va,
                "centroid_pca": [round(float(v), 5) for v in best_gmm.means_[cid]],
            }
            if dae_train_clean is not None:
                profile_entry["mean_dae_score"] = round(float(np.mean(dae_train_clean[m_tr])), 4) if n_tr_c > 0 else None
            cluster_profiles[str(cid)] = profile_entry

        # Strict Chronological Predictive Utility & Stability Gate (VAL_FIT / VAL_SELECT ONLY)
        try:
            train_silhouette_gmm = (
                float(silhouette_score(z_train, gmm_train_labels))
                if len(np.unique(gmm_train_labels)) >= 2
                else -1.0
            )
        except Exception:
            train_silhouette_gmm = -1.0

        try:
            val_silhouette_gmm = (
                float(silhouette_score(z_val, gmm_val_labels))
                if len(z_val) >= UTILITY_MIN_VAL_ROWS
                and len(np.unique(gmm_val_labels)) >= 2
                and len(z_val) > len(np.unique(gmm_val_labels))
                else -1.0
            )
        except Exception:
            val_silhouette_gmm = -1.0

        non_tiny_val_rates: list[float] = []
        non_tiny_train_rates: list[float] = []
        non_tiny_counts: list[int] = []
        all_val_counts: list[int] = []
        for cid in range(best_k):
            m_va_y = (gmm_val_labels == cid) & y_val_valid if has_val else np.zeros(0, dtype=bool)
            n_va_y = int(m_va_y.sum())
            all_val_counts.append(n_va_y)
            m_tr_y = (gmm_train_labels == cid) & y_train_valid
            n_tr_y = int(m_tr_y.sum())
            if n_va_y >= UTILITY_MIN_CLUSTER_N and n_tr_y > 0:
                non_tiny_val_rates.append(float(np.mean(y_val[m_va_y])))
                non_tiny_train_rates.append(float(np.mean(y_train[m_tr_y])))
                non_tiny_counts.append(n_va_y)

        min_cluster_n_val = min(non_tiny_counts) if non_tiny_counts else (min(all_val_counts) if all_val_counts else 0)
        max_cluster_delta = (
            float(max(non_tiny_val_rates) - min(non_tiny_val_rates))
            if len(non_tiny_val_rates) >= 2
            else 0.0
        )
        train_max_cluster_delta = (
            float(max(non_tiny_train_rates) - min(non_tiny_train_rates))
            if len(non_tiny_train_rates) >= 2
            else 0.0
        )
        if len(non_tiny_val_rates) >= 2 and np.std(non_tiny_train_rates) > 1e-6 and np.std(non_tiny_val_rates) > 1e-6:
            train_val_rate_corr = float(np.corrcoef(non_tiny_train_rates, non_tiny_val_rates)[0, 1])
            if not math.isfinite(train_val_rate_corr):
                train_val_rate_corr = 0.0
        else:
            train_val_rate_corr = 0.0

        val_valid_n = int(y_val_valid.sum()) if has_val else 0
        utility_reasons: list[str] = []
        if not has_target or val_valid_n < UTILITY_MIN_VAL_ROWS:
            utility_reasons.append(f"Insufficient validation target rows ({val_valid_n} < {UTILITY_MIN_VAL_ROWS}).")
        if val_silhouette_gmm < UTILITY_MIN_SILHOUETTE:
            utility_reasons.append(f"Validation silhouette {val_silhouette_gmm:.4f} < {UTILITY_MIN_SILHOUETTE:.2f}.")
        if len(non_tiny_val_rates) < 2 or min_cluster_n_val < UTILITY_MIN_CLUSTER_N:
            utility_reasons.append(f"Fewer than 2 non-tiny validation clusters with n >= {UTILITY_MIN_CLUSTER_N}.")
        if max_cluster_delta < UTILITY_MIN_CLUSTER_DELTA:
            utility_reasons.append(f"Out-of-sample max_cluster_delta {max_cluster_delta:.4f} < {UTILITY_MIN_CLUSTER_DELTA:.2f}.")
        if train_max_cluster_delta < UTILITY_MIN_CLUSTER_DELTA:
            utility_reasons.append(
                f"In-sample TRAIN cluster delta {train_max_cluster_delta:.4f} < {UTILITY_MIN_CLUSTER_DELTA:.2f}."
            )
        if train_val_rate_corr < 0.25:
            utility_reasons.append(
                f"TRAIN-to-VAL cluster directional stability insufficient (corr={train_val_rate_corr:.3f} < 0.25)."
            )

        cluster_predictive_utility_verified = bool(len(utility_reasons) == 0)
        for cid_k, prof_e in cluster_profiles.items():
            prof_e["cluster_validated"] = bool(cluster_predictive_utility_verified and prof_e.get("cluster_validated", False))

        # Emerging / unknown regime telemetry
        train_hdb_noise = int((hdb_train_labels == -1).sum())
        val_hdb_noise = int((hdb_val_labels == -1).sum()) if has_val else 0
        train_iso_outliers = int((train_iso_df < 0.0).sum())
        val_iso_outliers = int((val_iso_df < 0.0).sum()) if has_val else 0
        train_unknown_mask = (hdb_train_labels == -1) | (train_iso_df < 0.0)
        val_unknown_mask = ((hdb_val_labels == -1) | (val_iso_df < 0.0)) if has_val else np.zeros(0, dtype=bool)
        if dae_train_norm is not None:
            dae_train_high = int((dae_train_norm >= 0.85).sum())
        else:
            dae_train_high = 0

        emerging_unknown_counts = {
            "hdbscan_n_clusters_train": len(hdb_ref["clusters"]),
            "hdbscan_noise_train": train_hdb_noise,
            "hdbscan_noise_ratio_train": round(train_hdb_noise / max(len(train_idx), 1), 4),
            "hdbscan_noise_val": val_hdb_noise,
            "isolation_outliers_train": train_iso_outliers,
            "isolation_outliers_val": val_iso_outliers,
            "combined_unknown_train": int(train_unknown_mask.sum()),
            "combined_unknown_val": int(val_unknown_mask.sum()) if has_val else 0,
            "dae_high_anomaly_train": dae_train_high,
        }

        summary: dict[str, Any] = {
            "available": True,
            "success": True,
            "otc_track": track,
            "split_source": split_source,
            "feature_cols": valid_cols,
            "feature_count": len(valid_cols),
            "pca_components": n_pca,
            "pca_explained_variance_ratio": [round(float(v), 5) for v in pca.explained_variance_ratio_],
            "train_rows": int(len(train_idx)),
            "val_rows": int(len(val_idx)),
            "selected_k": int(best_k),
            "gmm_bic_by_k": bic_by_k,
            "gmm_best_bic": round(best_bic, 4),
            "train_silhouette_gmm": round(train_silhouette_gmm, 4),
            "val_silhouette_gmm": round(val_silhouette_gmm, 4),
            "max_cluster_delta": round(max_cluster_delta, 4),
            "min_cluster_n_val": int(min_cluster_n_val),
            "train_val_rate_corr": round(train_val_rate_corr, 4),
            "cluster_predictive_utility_verified": cluster_predictive_utility_verified,
            "utility_gate_notes": (
                ["Cluster directional separation verified out-of-sample on validation rows."]
                if cluster_predictive_utility_verified
                else utility_reasons
            ),
            "structural_drift_score": round(structural_drift_score, 4),
            "structural_change_detected": structural_change_detected,
            "drift_telemetry": {
                "window_source": drift_window_source,
                "cluster_jsd_base2": round(jsd_cluster, 4),
                "pca_centroid_z_shift": round(z_centroid_shift, 4),
                "pca_centroid_drift": round(centroid_drift, 4),
                "dae_drift": round(dae_drift, 4),
            },
            "dae_integrated": dae_ref is not None,
            "cluster_profiles": cluster_profiles,
            "emerging_unknown_counts": emerging_unknown_counts,
            "execution_prohibited": True,
            "auto_promotion_enabled": False,
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }

        bundle: dict[str, Any] = {
            "otc_track": track,
            "feature_cols": valid_cols,
            "train_medians": train_medians,
            "scaler": scaler,
            "pca": pca,
            "best_k": int(best_k),
            "gmm": best_gmm,
            "kmeans": kmeans,
            "hdbscan_ref": hdb_ref,
            "iso": iso,
            "iso_pos_span": iso_pos_span,
            "iso_neg_span": iso_neg_span,
            "dae_ref": dae_ref,
            "train_pca_mean": np.mean(z_train, axis=0),
            "train_pca_std": np.maximum(np.std(z_train, axis=0), 1e-3),
            "train_cluster_dist": np.mean(gmm_train_probs, axis=0),
            "cluster_profiles": cluster_profiles,
            "structural_drift_score": float(structural_drift_score),
            "cluster_predictive_utility_verified": cluster_predictive_utility_verified,
            "utility_gate_notes": summary["utility_gate_notes"],
            "updated_at_utc": summary["updated_at_utc"],
        }

        bundle_path = self._bundle_path(track)
        summary_path = self._summary_path(track)
        with self._lock:
            _atomic_write_pickle(bundle_path, bundle)
            _atomic_write_json(summary_path, summary)
            st = bundle_path.stat()
            self._bundle_cache[track] = ((int(st.st_size), int(st.st_mtime_ns)), bundle)

        return summary

    def score_current_state(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        feature_row_df: pd.DataFrame,
        dae_anomaly_score: float | None = None,
        resolved_cluster_trust: dict[str, Any] | None = None,
        external_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Score the latest feature row causally using the track-isolated unsupervised bundle."""
        track = _normalize_track(otc_classification)
        if feature_row_df is not None and not feature_row_df.empty:
            _validate_df_track_purity(feature_row_df, track)

        def _unavailable(note: str) -> dict[str, Any]:
            return {
                "available": False,
                "otc_track": track,
                "cluster_id": None,
                "gmm_cluster_id": None,
                "gmm_entropy": None,
                "kmeans_cluster_id": None,
                "hdbscan_cluster_id": None,
                "is_unknown_market_condition": True,
                "isolation_anomaly_score": 0.0,
                "structural_drift_score": 0.0,
                "emerging_pattern_flag": False,
                "regime_transition_detected": False,
                "regime_transition_velocity": 0.0,
                "cluster_predictive_utility_verified": False,
                "current_cluster_validated": False,
                "confidence_penalty": 0.20,
                "cluster_prior_p_up": None,
                "cluster_sample_n": 0,
                "unsupervised_caution_notes": [note],
            }

        if feature_row_df is None or feature_row_df.empty:
            return _unavailable("Empty feature_row_df supplied for unsupervised inference.")

        bundle = self._load_bundle(track)
        if bundle is None:
            return _unavailable(f"No fitted unsupervised bundle available for track '{track}'.")

        feature_cols: list[str] = bundle["feature_cols"]
        train_medians: np.ndarray = bundle["train_medians"]
        df_in = feature_row_df.tail(30).reset_index(drop=True)

        missing_cols = [c for c in feature_cols if c not in df_in.columns]
        if len(missing_cols) >= max(1, math.ceil(0.5 * len(feature_cols))):
            return _unavailable(f"Too many missing feature columns ({len(missing_cols)}/{len(feature_cols)}).")

        mat = np.empty((len(df_in), len(feature_cols)), dtype=float)
        for j, col in enumerate(feature_cols):
            if col in df_in.columns:
                col_vals = pd.to_numeric(df_in[col], errors="coerce").to_numpy(dtype=float)
                col_vals = np.where(np.isfinite(col_vals), col_vals, np.nan)
            else:
                col_vals = np.full(len(df_in), np.nan, dtype=float)
            mat[:, j] = col_vals

        last_nan_count = int((~np.isfinite(mat[-1])).sum())
        if last_nan_count >= max(1, math.ceil(0.5 * len(feature_cols))):
            return _unavailable(f"Too many non-finite feature values on target row ({last_nan_count}/{len(feature_cols)}).")

        nan_r, nan_c = np.where(~np.isfinite(mat))
        if nan_r.size > 0:
            mat[nan_r, nan_c] = train_medians[nan_c]

        x_scaled = np.clip(bundle["scaler"].transform(mat), -12.0, 12.0)
        z_mat = bundle["pca"].transform(x_scaled)

        x_last_scaled = x_scaled[-1:]
        z_last = z_mat[-1:]

        gmm: GaussianMixture = bundle["gmm"]
        kmeans: KMeans = bundle["kmeans"]
        iso: IsolationForest = bundle["iso"]

        gmm_probs = gmm.predict_proba(z_last)[0]
        gmm_cluster_id = int(np.argmax(gmm_probs))
        gmm_ent_raw = float(-np.sum(gmm_probs * np.log(np.maximum(gmm_probs, 1e-12))))
        gmm_entropy = float(np.clip(gmm_ent_raw / max(math.log(max(len(gmm_probs), 2)), 1e-12), 0.0, 1.0))
        kmeans_cluster_id = int(kmeans.predict(z_last)[0])
        hdbscan_cluster_id = int(_assign_hdbscan_labels(z_last, bundle["hdbscan_ref"])[0])

        iso_df = float(iso.decision_function(x_last_scaled)[0])
        isolation_anomaly_score = float(
            _score_isolation_anomaly(
                np.array([iso_df], dtype=float),
                float(bundle["iso_pos_span"]),
                float(bundle["iso_neg_span"]),
            )[0]
        )

        dae_norm: float | None = None
        if dae_anomaly_score is not None and math.isfinite(float(dae_anomaly_score)):
            dae_norm = float(
                _normalize_dae_values(
                    np.array([float(dae_anomaly_score)], dtype=float),
                    bundle.get("dae_ref"),
                )[0]
            )

        # Live drift combining fitted structural drift with current window/row displacement
        fit_drift = float(bundle.get("structural_drift_score", 0.0))
        mu_tr: np.ndarray = bundle["train_pca_mean"]
        sig_tr: np.ndarray = bundle["train_pca_std"]
        if len(z_mat) >= 8:
            w_probs = np.mean(gmm.predict_proba(z_mat), axis=0)
            w_jsd = _compute_jsd_base2(bundle["train_cluster_dist"], w_probs)
            raw_z = float(np.sqrt(np.mean(((np.mean(z_mat, axis=0) - mu_tr) / sig_tr) ** 2)))
            adj_z = max(0.0, raw_z - 0.90 / math.sqrt(len(z_mat)))
            w_drift = float(np.clip(0.45 * w_jsd + 0.55 * (1.0 - math.exp(-0.65 * adj_z)), 0.0, 1.0))
            structural_drift_score = max(fit_drift, w_drift)
        else:
            row_z_rms = float(np.sqrt(np.mean(((z_last[0] - mu_tr) / sig_tr) ** 2)))
            point_drift = 1.0 - math.exp(-0.45 * max(0.0, row_z_rms - 2.2))
            structural_drift_score = float(np.clip(max(fit_drift, point_drift), 0.0, 1.0))

        is_unknown_market_condition = bool(
            hdbscan_cluster_id == -1
            or iso_df < 0.0
            or isolation_anomaly_score >= 0.70
            or (dae_norm is not None and dae_norm >= 0.85)
        )
        emerging_pattern_flag = bool(
            structural_drift_score >= DRIFT_ALERT_THRESHOLD
            or (
                is_unknown_market_condition
                and (
                    isolation_anomaly_score >= 0.65
                    or gmm_entropy >= 0.80
                    or (dae_norm is not None and dae_norm >= 0.80)
                )
            )
        )

        profiles: dict[str, dict[str, Any]] = bundle.get("cluster_profiles", {})
        c_prof = profiles.get(str(gmm_cluster_id), {})
        cluster_prior_p_up = c_prof.get("up_rate_train")
        cluster_sample_n = int(c_prof.get("size_train", 0))
        utility_verified = bool(bundle.get("cluster_predictive_utility_verified", False))
        retired_ids = {int(cid) for cid in (bundle.get("retired_cluster_ids") or [])}
        cluster_is_retired = bool(c_prof.get("retired", False)) or (int(gmm_cluster_id) in retired_ids)
        indiv_validated = bool(utility_verified and c_prof.get("cluster_validated", False) and not cluster_is_retired)

        # Transition velocity across recent supplied rows
        if len(z_mat) >= 3:
            gmm_mat = gmm.predict_proba(z_mat)
            seq_labels = np.argmax(gmm_mat, axis=1)
            trans_cnt = int(np.sum(seq_labels[1:] != seq_labels[:-1]))
            regime_transition_velocity = round(trans_cnt / max(1, len(seq_labels) - 1), 4)
            regime_transition_detected = bool((seq_labels[-1] != seq_labels[-2]) or regime_transition_velocity >= 0.35)
            # Distinguish isolated 1-bar anomaly noise from sustained unfamiliar regime
            hdb_tail = _assign_hdbscan_labels(z_mat[-min(5, len(z_mat)):], bundle["hdbscan_ref"])
            iso_tail = iso.decision_function(x_scaled[-min(5, len(x_scaled)):])
            unfamiliar_persistence_bars = 0
            for idx_u in range(len(hdb_tail) - 1, -1, -1):
                if int(hdb_tail[idx_u]) == -1 or float(iso_tail[idx_u]) < 0.0:
                    unfamiliar_persistence_bars += 1
                else:
                    break
        else:
            regime_transition_velocity = 0.0
            regime_transition_detected = False
            unfamiliar_persistence_bars = 1 if is_unknown_market_condition else 0

        if is_unknown_market_condition and unfamiliar_persistence_bars <= 1 and structural_drift_score < DRIFT_ALERT_THRESHOLD:
            unfamiliar_severity = "ISOLATED_ANOMALY_NOT_REGIME"
            regime_transition_assessment = "UNFAMILIAR_SPIKE_CONTAINED"
        elif is_unknown_market_condition or structural_drift_score >= DRIFT_ALERT_THRESHOLD:
            unfamiliar_severity = "PERSISTENT_UNFAMILIAR_REGIME"
            regime_transition_assessment = "UNFAMILIAR_REGIME_SHIFT"
        elif regime_transition_detected:
            unfamiliar_severity = "TRANSITIONING"
            regime_transition_assessment = "ACTIVE_CLUSTER_TRANSITION"
        else:
            unfamiliar_severity = "FAMILIAR"
            regime_transition_assessment = "STABLE_CLUSTER"

        # Outcome trust override for this specific cluster (cannot auto-promote, can demote on poor outcomes)
        outcome_cluster_status = "RETIRED" if cluster_is_retired else "UNTRACKED"
        if isinstance(resolved_cluster_trust, dict):
            c_trust = resolved_cluster_trust.get(f"cluster_{gmm_cluster_id}")
            if isinstance(c_trust, dict):
                outcome_cluster_status = str(c_trust.get("status", outcome_cluster_status))
                if outcome_cluster_status == "DEGRADED":
                    indiv_validated = False
        if cluster_is_retired:
            outcome_cluster_status = "RETIRED"
            indiv_validated = False

        caution_notes: list[str] = []
        external_anomaly_flag = False
        external_provider_degraded = False
        external_anomaly_classification = "NOT_SUPPLIED"
        ext_conf_pen = 0.0
        if isinstance(external_context, dict) and external_context:
            ext_fresh = str(external_context.get("overall_freshness", "OFFLINE_NO_DATA"))
            ext_fail_cnt = int(external_context.get("provider_failure_count", 0) or 0)
            ext_vol = str(external_context.get("volatility_context", "UNKNOWN"))
            ext_ag = str(external_context.get("candle_vs_external_agreement", ""))
            ext_ev = external_context.get("economic_events") or {}
            ev_near = bool(isinstance(ext_ev, dict) and ext_ev.get("high_impact_event_near"))

            if ext_fresh in ("STALE", "OFFLINE_NO_DATA") or ext_fail_cnt >= 2:
                external_provider_degraded = True
                external_anomaly_classification = f"EXTERNAL_PROVIDER_DEGRADATION({ext_fresh})"
                caution_notes.append(
                    f"External data degradation ({ext_fresh}, failures={ext_fail_cnt}); "
                    "distinguished cleanly from market anomaly."
                )
            elif ext_vol == "CRISIS_VOL_SHOCK" or (ev_near and ext_ag == "CONFLICTING"):
                external_anomaly_flag = True
                external_anomaly_classification = "GENUINE_CROSS_MARKET_ANOMALY"
                ext_conf_pen = 0.06
                caution_notes.append(
                    f"Cross-market anomaly context ({ext_vol}, agreement={ext_ag}, high_impact_event={ev_near})."
                )
            else:
                external_anomaly_classification = "CROSS_MARKET_NORMAL"

        confidence_penalty = round(
            min(
                0.45,
                (0.16 if is_unknown_market_condition else 0.0)
                + (0.12 if emerging_pattern_flag else 0.0)
                + (0.10 if regime_transition_detected else 0.0)
                + (0.08 if gmm_entropy >= 0.78 else 0.0)
                + ext_conf_pen,
            ),
            4,
        )
        if cluster_is_retired:
            caution_notes.append(
                f"Cluster {gmm_cluster_id} retired for directional nudging ({c_prof.get('retired_reason', 'non-predictive')}); historical records preserved."
            )
        elif not utility_verified or not indiv_validated:
            caution_notes.append(
                f"Cluster {gmm_cluster_id} utility not validated across chronological holdout (status={outcome_cluster_status}); cluster prior treated as descriptive only."
            )
        if regime_transition_detected:
            caution_notes.append(
                f"Cluster regime transition detected (velocity={regime_transition_velocity:.2f}; active cluster {gmm_cluster_id})."
            )
        if missing_cols or last_nan_count > 0:
            caution_notes.append(
                f"Partial TRAIN-median imputation applied (missing_cols={len(missing_cols)}, nan_cells={last_nan_count})."
            )
        if hdbscan_cluster_id == -1:
            caution_notes.append("HDBSCAN flagged current market state as noise / unknown regime (-1).")
        if iso_df < 0.0 or isolation_anomaly_score >= 0.65:
            caution_notes.append(f"IsolationForest anomaly score elevated ({isolation_anomaly_score:.3f}).")
        if dae_norm is not None and dae_norm >= 0.80:
            caution_notes.append(f"DAE reconstruction anomaly score elevated ({dae_norm:.3f}).")
        if structural_drift_score >= DRIFT_ALERT_THRESHOLD:
            caution_notes.append(f"Structural regime drift detected (score={structural_drift_score:.3f}).")
        if gmm_entropy >= 0.75:
            caution_notes.append(f"High GMM cluster boundary uncertainty (entropy={gmm_entropy:.3f}).")
        if cluster_sample_n < 15:
            caution_notes.append(f"Low historical TRAIN support in assigned cluster (n={cluster_sample_n}).")

        return {
            "available": True,
            "otc_track": track,
            "cluster_id": gmm_cluster_id,
            "gmm_cluster_id": gmm_cluster_id,
            "gmm_entropy": round(gmm_entropy, 4),
            "kmeans_cluster_id": kmeans_cluster_id,
            "hdbscan_cluster_id": hdbscan_cluster_id,
            "is_unknown_market_condition": is_unknown_market_condition,
            "isolation_anomaly_score": round(isolation_anomaly_score, 4),
            "dae_anomaly_score": round(dae_norm, 4) if dae_norm is not None else None,
            "structural_drift_score": round(structural_drift_score, 4),
            "emerging_pattern_flag": emerging_pattern_flag,
            "regime_transition_detected": regime_transition_detected,
            "regime_transition_velocity": regime_transition_velocity,
            "unfamiliar_persistence_bars": unfamiliar_persistence_bars,
            "unfamiliar_severity": unfamiliar_severity,
            "regime_transition_assessment": regime_transition_assessment,
            "cluster_predictive_utility_verified": utility_verified,
            "current_cluster_validated": indiv_validated,
            "outcome_cluster_status": outcome_cluster_status,
            "confidence_penalty": confidence_penalty,
            "external_anomaly_flag": external_anomaly_flag,
            "external_provider_degraded": external_provider_degraded,
            "external_anomaly_classification": external_anomaly_classification,
            "cluster_prior_p_up": round(float(cluster_prior_p_up), 4) if cluster_prior_p_up is not None else None,
            "cluster_sample_n": cluster_sample_n,
            "unsupervised_caution_notes": caution_notes,
        }

    def get_discovery_summary(self) -> dict[str, Any]:
        """Read saved OTC and NON_OTC unsupervised discovery JSON summaries cleanly."""
        summaries: dict[str, dict[str, Any]] = {}
        with self._lock:
            for track in ("OTC", "NON_OTC"):
                path = self._summary_path(track)
                if not path.exists():
                    summaries[track] = self._failure_summary(track, "Summary not yet generated.")
                    continue
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    summaries[track] = raw if isinstance(raw, dict) else self._failure_summary(track, "Invalid summary format.")
                except Exception as exc:
                    summaries[track] = self._failure_summary(track, f"Failed to read summary: {exc}")

        return {
            "subsystem": "QUOTEX_UNSUPERVISED_DISCOVERY",
            "unsupervised_dir": str(self.unsupervised_dir),
            "otc": summaries["OTC"],
            "non_otc": summaries["NON_OTC"],
            "tracks": summaries,
            "otc_available": bool(summaries["OTC"].get("available", False)),
            "non_otc_available": bool(summaries["NON_OTC"].get("available", False)),
            "execution_prohibited": True,
            "auto_promotion_enabled": False,
            "retrieved_at_utc": datetime.now(UTC).isoformat(),
        }

    def retire_unhelpful_clusters(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        cluster_trust_map: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Retire unhelpful or degraded clusters from advisory influence without deleting historical statistics."""
        track = _normalize_track(otc_classification)
        bundle_path = self._bundle_path(track)
        summary_path = self._summary_path(track)
        if not bundle_path.exists() or not summary_path.exists():
            return {"track": track, "available": False, "retired_cluster_ids": [], "newly_retired": []}

        with self._lock:
            try:
                bundle = self._load_bundle(track)
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except Exception as exc:
                return {"track": track, "available": False, "error": str(exc), "retired_cluster_ids": []}
            if not isinstance(bundle, dict) or not isinstance(summary, dict):
                return {"track": track, "available": False, "retired_cluster_ids": []}

            util_ok = bool(summary.get("cluster_predictive_utility_verified", False))
            profiles_b = bundle.get("cluster_profiles") if isinstance(bundle.get("cluster_profiles"), dict) else {}
            profiles_s = summary.get("cluster_profiles") if isinstance(summary.get("cluster_profiles"), dict) else {}
            retired_set: set[int] = {int(x) for x in (bundle.get("retired_cluster_ids") or [])}
            newly_retired: list[int] = []
            now_iso = datetime.now(UTC).isoformat()

            for cid_str, prof in profiles_b.items():
                if not isinstance(prof, dict):
                    continue
                try:
                    cid_int = int(cid_str)
                except (TypeError, ValueError):
                    continue
                retire_reason = ""
                if isinstance(cluster_trust_map, dict):
                    ct = cluster_trust_map.get(f"cluster_{cid_int}")
                    if isinstance(ct, dict) and ct.get("status") == "DEGRADED":
                        retire_reason = f"DEGRADED_GENUINE_OUTCOMES ({ct.get('reason', '')})"
                if not retire_reason and not prof.get("cluster_validated", False):
                    n_val_obs = int(prof.get("valid_val_n", prof.get("n_val", 0)) or 0)
                    val_rate_raw = prof.get("up_rate_val", prof.get("val_up_rate"))
                    val_rate = float(val_rate_raw) if val_rate_raw is not None else 0.5
                    if n_val_obs >= 8 and ((not util_ok) or abs(val_rate - 0.50) < 0.03):
                        retire_reason = f"UNVALIDATED_NON_PREDICTIVE_CLUSTER (val_rate={val_rate:.3f}, util_ok={util_ok})"
                if retire_reason and cid_int not in retired_set:
                    retired_set.add(cid_int)
                    newly_retired.append(cid_int)
                    for target_map in (profiles_b, profiles_s):
                        row = target_map.get(cid_str)
                        if isinstance(row, dict):
                            row["retired"] = True
                            row["retired_reason"] = retire_reason
                            row["retired_at_utc"] = now_iso
                            row["cluster_validated"] = False

            retired_list = sorted(retired_set)
            bundle["retired_cluster_ids"] = retired_list
            summary["retired_cluster_ids"] = retired_list
            summary["retired_cluster_count"] = len(retired_list)
            summary["cluster_retirement_updated_at_utc"] = now_iso
            if newly_retired or "retired_cluster_ids" not in bundle:
                _atomic_write_pickle(bundle_path, bundle)
                _atomic_write_json(summary_path, summary)
                self._bundle_cache.pop(track, None)

            return {
                "track": track,
                "available": True,
                "retired_cluster_ids": retired_list,
                "newly_retired": newly_retired,
                "retired_count": len(retired_list),
            }
