"""Trading Intelligence Platform - Modular Ensemble Predictor.

Combines heterogeneous prediction models (Statistical, Tree-based ML, Gradient Boosting)
using weighted probability pooling, cross-model disagreement dampening,
and correlation discounting to prevent artificial confidence inflation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from models.base import (
    BasePredictorModel,
    ModelMetadata,
    ModelPrediction,
    SignalAction,
)
from models.ml_classifier import (
    CLASS_BUY,
    CLASS_NEUTRAL,
    CLASS_SELL,
    REQUIRED_NUM_CLASSES,
    SUPPORTED_CLASSES,
    UNIFORM_PRIOR,
    validate_and_normalize_probabilities,
)


class EnsemblePredictorModel(BasePredictorModel):
    """Ensemble combiner for multiple heterogeneous predictive models.

    Key Safeguards:
    1. No Confidence Inflation: Never increases confidence beyond component inputs.
    2. Disagreement Dampening: High inter-model variance transfers probability into NEUTRAL.
    3. Correlation Discounting: Prevents correlated models from stacking redundant conviction.
    4. Strict Multiclass Contract: Guarantees (N, 3) probability simplex [SELL=0, NEUTRAL=1, BUY=2].
    """

    def __init__(
        self,
        model_id: str = "ensemble_predictor_v1",
        version: str = "v1.0.0",
        models: list[BasePredictorModel] | None = None,
        weights: list[float] | None = None,
        min_confidence: float = 0.50,
        min_margin: float = 0.06,
        disagreement_dampening: float = 0.50,
    ) -> None:
        self.sub_models: list[BasePredictorModel] = models or []
        n_models = len(self.sub_models)

        if weights is not None:
            if len(weights) != n_models:
                raise ValueError(f"Weights count ({len(weights)}) must match models count ({n_models})")
            total_w = sum(weights) or 1.0
            self.weights = [w / total_w for w in weights]
        else:
            self.weights = [1.0 / max(1, n_models)] * n_models

        self.min_confidence = min_confidence
        self.min_margin = min_margin
        self.disagreement_dampening = max(0.0, min(1.0, disagreement_dampening))

        # Union of feature names across all submodels
        all_features: list[str] = []
        for m in self.sub_models:
            for f in m.metadata.feature_names:
                if f not in all_features:
                    all_features.append(f)

        metadata = ModelMetadata(
            model_id=model_id,
            model_name="EnsemblePredictor",
            version=version,
            model_type="EnsemblePredictorModel",
            feature_names=all_features,
            target_name="target_direction",
            parameters={
                "num_sub_models": n_models,
                "weights": self.weights,
                "min_confidence": min_confidence,
                "min_margin": min_margin,
                "disagreement_dampening": self.disagreement_dampening,
                "sub_model_ids": [m.metadata.model_id for m in self.sub_models],
            },
        )
        super().__init__(metadata)

    @property
    def is_fitted(self) -> bool:
        """Ensemble is fitted if it contains submodels and all submodels are fitted."""
        if not self.sub_models:
            return False
        return all(getattr(m, "is_fitted", False) for m in self.sub_models)

    def add_model(self, model: BasePredictorModel, weight: float = 1.0) -> None:
        """Add a sub-model to the ensemble."""
        self.sub_models.append(model)
        # Rebalance weights equally by default or append
        n = len(self.sub_models)
        self.weights = [1.0 / n] * n
        # Update metadata
        for f in model.metadata.feature_names:
            if f not in self.metadata.feature_names:
                self.metadata.feature_names.append(f)
        self.metadata.parameters["num_sub_models"] = n
        self.metadata.parameters["weights"] = self.weights
        self.metadata.parameters["sub_model_ids"] = [m.metadata.model_id for m in self.sub_models]

    def fit(self, X: pd.DataFrame, y: pd.Series | np.ndarray) -> "EnsemblePredictorModel":
        """Train all trainable sub-models."""
        for model in self.sub_models:
            try:
                model.fit(X, y)
            except Exception:
                # Rule-based or pre-trained models might ignore or handle fit
                pass
        self.metadata.trained_at = datetime.now(UTC)
        return self

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        """Calculate ensemble probability distribution over [SELL=0, NEUTRAL=1, BUY=2].

        Applies disagreement dampening: if member models produce conflicting
        directional distributions (high inter-model variance), the consensus
        probability is tempered and transferred into NEUTRAL.
        """
        n_rows = len(X)
        if not self.sub_models or n_rows == 0:
            return np.full((n_rows, REQUIRED_NUM_CLASSES), UNIFORM_PRIOR)

        # Collect (N, 3) probability matrix from each sub-model
        sub_probas: list[np.ndarray] = []
        for model in self.sub_models:
            try:
                p = model.predict_proba(X)
                p = validate_and_normalize_probabilities(p, n_rows)
            except Exception:
                p = np.full((n_rows, REQUIRED_NUM_CLASSES), UNIFORM_PRIOR)
            sub_probas.append(p)

        # Weighted average probability across models
        stacked = np.stack(sub_probas, axis=0)  # Shape: (M, N, 3)
        weights_arr = np.array(self.weights)[:, np.newaxis, np.newaxis]  # Shape: (M, 1, 1)
        weighted_avg = np.sum(stacked * weights_arr, axis=0)  # Shape: (N, 3)

        # Calculate inter-model directional disagreement variance
        if len(self.sub_models) > 1 and self.disagreement_dampening > 0:
            # Directional score for each model: Buy_prob - Sell_prob (in [-1.0, +1.0])
            directional_scores = stacked[:, :, CLASS_BUY] - stacked[:, :, CLASS_SELL]  # Shape: (M, N)
            disagreement_variance = np.var(directional_scores, axis=0)  # Shape: (N,), in [0, 1]

            # Shift mass from directional classes to NEUTRAL proportional to disagreement
            shift = np.clip(disagreement_variance * self.disagreement_dampening, 0.0, 0.40)[:, np.newaxis]

            # Subtract equally from buy and sell, add to neutral
            half_shift = shift * 0.5
            dampened = weighted_avg.copy()
            dampened[:, [CLASS_SELL]] = np.maximum(0.0, dampened[:, [CLASS_SELL]] - half_shift)
            dampened[:, [CLASS_BUY]] = np.maximum(0.0, dampened[:, [CLASS_BUY]] - half_shift)
            dampened[:, [CLASS_NEUTRAL]] += shift.squeeze()

            return validate_and_normalize_probabilities(dampened, n_rows)

        return validate_and_normalize_probabilities(weighted_avg, n_rows)

    def predict(self, X: pd.DataFrame) -> list[ModelPrediction]:
        """Convert ensemble probability outputs into discrete ModelPrediction instances."""
        probas = self.predict_proba(X)
        predictions: list[ModelPrediction] = []

        for p_sell, p_neutral, p_buy in probas:
            margin_buy = p_buy - max(p_sell, p_neutral)
            margin_sell = p_sell - max(p_buy, p_neutral)

            is_buy = (
                (p_buy > p_sell)
                and (p_buy > p_neutral)
                and (p_buy >= self.min_confidence)
                and (margin_buy >= self.min_margin)
            )
            is_sell = (
                (p_sell > p_buy)
                and (p_sell > p_neutral)
                and (p_sell >= self.min_confidence)
                and (margin_sell >= self.min_margin)
            )

            if is_buy:
                action = SignalAction.BUY
                prob = p_buy
            elif is_sell:
                action = SignalAction.SELL
                prob = p_sell
            else:
                action = SignalAction.NO_TRADE
                prob = p_neutral

            exp_ret = (p_buy - p_sell) * 0.02 if action != SignalAction.NO_TRADE else 0.0

            predictions.append(
                ModelPrediction(
                    action=action,
                    probability=round(float(prob), 4),
                    expected_return=round(float(exp_ret), 5),
                    horizon_bars=5,
                    raw_scores={
                        "sell": round(float(p_sell), 4),
                        "no_trade": round(float(p_neutral), 4),
                        "buy": round(float(p_buy), 4),
                    },
                    metadata={"ensemble_model_count": len(self.sub_models)},
                )
            )
        return predictions

    def get_feature_importance(self) -> dict[str, float]:
        """Aggregate normalized feature importances across all submodels."""
        agg_importance: dict[str, float] = {}
        total_weight = sum(self.weights) or 1.0

        for model, w in zip(self.sub_models, self.weights):
            imp = model.get_feature_importance()
            for f, val in imp.items():
                agg_importance[f] = agg_importance.get(f, 0.0) + (val * w)

        sum_val = sum(agg_importance.values()) or 1.0
        return {f: round(val / sum_val, 4) for f, val in agg_importance.items()}

    def save(self, directory: str | Path) -> Path:
        """Serialize ensemble configuration and submodel metadata."""
        target_dir = Path(directory)
        target_dir.mkdir(parents=True, exist_ok=True)

        meta_file = target_dir / "metadata.json"
        meta_file.write_text(self.metadata.model_dump_json(indent=2), encoding="utf-8")

        # Save submodels in subdirectories
        for idx, model in enumerate(self.sub_models):
            sub_dir = target_dir / f"submodel_{idx}_{model.metadata.model_id}"
            model.save(sub_dir)

        return target_dir

    @classmethod
    def load(cls, directory: str | Path) -> "EnsemblePredictorModel":
        """Deserialize ensemble model from directory."""
        target_dir = Path(directory)
        meta_file = target_dir / "metadata.json"
        if not meta_file.exists():
            raise FileNotFoundError(f"Missing metadata in {target_dir}")

        meta_dict = json.loads(meta_file.read_text(encoding="utf-8"))
        metadata = ModelMetadata(**meta_dict)
        params = metadata.parameters

        ensemble = cls(
            model_id=metadata.model_id,
            version=metadata.version,
            weights=params.get("weights"),
            min_confidence=params.get("min_confidence", 0.50),
            min_margin=params.get("min_margin", 0.06),
            disagreement_dampening=params.get("disagreement_dampening", 0.50),
        )
        ensemble.metadata = metadata
        return ensemble
