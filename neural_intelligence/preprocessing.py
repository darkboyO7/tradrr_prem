"""Governed Train-Only Feature Preprocessing & Scaling Specification (NI-02).

Guarantees zero validation/holdout/future normalization leakage, preserves unit
semantics via group-specific policies, persists JSON-serializable state with
SHA-256 integrity, and rejects missing/non-finite inputs at inference.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from neural_intelligence.contracts import (
    FEATURES_V2_BY_NAME,
    FEATURE_SCHEMA_V2_VERSION,
)


@dataclass(frozen=True)
class ColumnScalerParams:
    name: str
    policy: str  # robust | standard | passthrough
    center: float
    scale: float
    clip_low: float | None = None
    clip_high: float | None = None


class FeaturePreprocessorV2:
    """Strictly train-only scaler transforming tabular and sequence inputs uniformly."""

    def __init__(
        self,
        *,
        feature_names: list[str] | tuple[str, ...],
        schema_version: str = FEATURE_SCHEMA_V2_VERSION,
        winsor_z_clip: float = 8.0,
    ) -> None:
        self.feature_names = list(feature_names)
        self.schema_version = schema_version
        self.winsor_z_clip = float(winsor_z_clip)
        self.params: dict[str, ColumnScalerParams] = {}
        self.is_fitted: bool = False
        self.fit_sample_count: int = 0
        self.fit_split_tag: str = ""
        self.sha256_hash: str = ""

    def fit(self, X_train: pd.DataFrame, *, split_name: str = "train") -> FeaturePreprocessorV2:
        """Fit scalers strictly on the training partition (fails closed otherwise)."""
        if split_name.strip().lower() != "train":
            raise PermissionError(
                f"LEAKAGE BLOCKED: FeaturePreprocessorV2.fit() permitted only on 'train', got '{split_name}'."
            )
        if self.is_fitted:
            raise RuntimeError("FeaturePreprocessorV2 is already fitted; instantiate a fresh scaler per fold.")
        if X_train.empty:
            raise ValueError("Cannot fit FeaturePreprocessorV2 on empty training DataFrame.")
        missing = [c for c in self.feature_names if c not in X_train.columns]
        if missing:
            raise ValueError(f"Training frame missing required features: {missing}")

        fitted: dict[str, ColumnScalerParams] = {}
        for col in self.feature_names:
            arr = pd.to_numeric(X_train[col], errors="raise").to_numpy(dtype=float)
            if not np.isfinite(arr).all():
                raise ValueError(f"Training feature '{col}' contains non-finite values; clean before fitting.")
            spec = FEATURES_V2_BY_NAME.get(col)
            policy = spec.scaler_policy if spec is not None else "robust"

            if policy == "passthrough":
                fitted[col] = ColumnScalerParams(name=col, policy="passthrough", center=0.0, scale=1.0)
            elif policy == "standard":
                mu = float(np.mean(arr))
                sd = float(np.std(arr, ddof=0))
                scale = sd if sd > 1e-9 else 1.0
                fitted[col] = ColumnScalerParams(
                    name=col,
                    policy="standard",
                    center=mu,
                    scale=scale,
                    clip_low=-self.winsor_z_clip,
                    clip_high=self.winsor_z_clip,
                )
            else:
                med = float(np.median(arr))
                q75, q25 = float(np.percentile(arr, 75.0)), float(np.percentile(arr, 25.0))
                iqr = q75 - q25
                scale = (iqr / 1.34898) if iqr > 1e-9 else float(np.std(arr, ddof=0))
                if scale <= 1e-9:
                    scale = 1.0
                fitted[col] = ColumnScalerParams(
                    name=col,
                    policy="robust",
                    center=med,
                    scale=scale,
                    clip_low=-self.winsor_z_clip,
                    clip_high=self.winsor_z_clip,
                )

        self.params = fitted
        self.is_fitted = True
        self.fit_sample_count = int(len(X_train))
        self.fit_split_tag = "train"
        self.sha256_hash = self.compute_hash()
        return self

    def transform(self, X: pd.DataFrame) -> np.ndarray:
        """Transform input DataFrame into float32 numpy array (N, F) without NaN/Inf coercion."""
        if not self.is_fitted:
            raise RuntimeError("FeaturePreprocessorV2 must be fitted on training data before transform().")
        if X.empty:
            raise ValueError("Cannot transform empty DataFrame.")
        missing = [c for c in self.feature_names if c not in X.columns]
        if missing:
            raise ValueError(f"Inference input missing required scaled features: {missing}")

        cols_out: list[np.ndarray] = []
        for col in self.feature_names:
            arr = pd.to_numeric(X[col], errors="raise").to_numpy(dtype=np.float64)
            if not np.isfinite(arr).all():
                raise ValueError(f"Inference feature '{col}' contains NaN or Inf values; failing closed.")
            p = self.params[col]
            if p.policy == "passthrough":
                scaled = arr
            else:
                scaled = (arr - p.center) / p.scale
                if p.clip_low is not None and p.clip_high is not None:
                    scaled = np.clip(scaled, p.clip_low, p.clip_high)
            cols_out.append(scaled)
        return np.column_stack(cols_out).astype(np.float32)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "feature_names": self.feature_names,
            "winsor_z_clip": self.winsor_z_clip,
            "fit_sample_count": self.fit_sample_count,
            "fit_split_tag": self.fit_split_tag,
            "params": {
                k: {
                    "name": v.name,
                    "policy": v.policy,
                    "center": v.center,
                    "scale": v.scale,
                    "clip_low": v.clip_low,
                    "clip_high": v.clip_high,
                }
                for k, v in self.params.items()
            },
        }

    def compute_hash(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def save_json(self, path: Path | str) -> str:
        if not self.is_fitted:
            raise RuntimeError("Cannot save unfitted FeaturePreprocessorV2.")
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        data = self.to_dict()
        data["sha256_hash"] = self.compute_hash()
        out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.sha256_hash = data["sha256_hash"]
        return self.sha256_hash

    @classmethod
    def load_json(cls, path: Path | str) -> FeaturePreprocessorV2:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        expected_hash = str(raw.pop("sha256_hash", "") or "")
        if not expected_hash:
            raise ValueError("Preprocessor artifact missing mandatory 'sha256_hash'.")
        obj = cls(
            feature_names=raw["feature_names"],
            schema_version=raw["schema_version"],
            winsor_z_clip=float(raw["winsor_z_clip"]),
        )
        obj.fit_sample_count = int(raw["fit_sample_count"])
        obj.fit_split_tag = str(raw["fit_split_tag"])
        obj.params = {
            k: ColumnScalerParams(
                name=v["name"],
                policy=v["policy"],
                center=float(v["center"]),
                scale=float(v["scale"]),
                clip_low=v["clip_low"],
                clip_high=v["clip_high"],
            )
            for k, v in raw["params"].items()
        }
        obj.is_fitted = True
        actual_hash = obj.compute_hash()
        if actual_hash != expected_hash:
            raise ValueError(f"Preprocessor SHA-256 mismatch: expected {expected_hash}, got {actual_hash}")
        obj.sha256_hash = actual_hash
        return obj
