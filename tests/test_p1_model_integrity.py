"""P1-2 Regression Suite: Champion Model Availability & Integrity.

Verifies:
1. Strict fail-closed behavior when champion model artifact is unavailable (returns None, status MODEL_UNAVAILABLE).
2. Elimination of undocumented on-the-fly local fitting fallback in signals/fusion.py.
3. Cryptographic SHA-256 integrity verification during model deserialization.
4. Fail-closed behavior on corrupted model artifacts (checksum mismatch).
"""

import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

from learning.controller import ContinuousLearningController
from models.base import SignalAction
from models.ml_classifier import (
    CLASS_BUY,
    CLASS_NEUTRAL,
    CLASS_SELL,
    LightGBMPredictor,
)
from models.registry import ModelRegistry
from signals.fusion import SignalFusionEngine


def test_champion_unavailable_fails_closed(tmp_path: Path):
    """When approved champion model artifact does not exist, controller fails closed to None."""
    reg = ModelRegistry(base_dir=tmp_path / "models_store")
    ctrl = ContinuousLearningController(
        state_file=tmp_path / "state.json",
        audit_log_file=tmp_path / "audit.jsonl",
        model_registry=reg,
    )
    ctrl.active_champion_id = "nonexistent_model_id"
    champ = ctrl.get_active_champion_model()
    assert champ is None
    assert ctrl.active_champion_model is None


def test_signal_fusion_with_none_ml_prediction():
    """Verify that fusion engine reports ML UNAVAILABLE when ml_prediction is None."""
    engine = SignalFusionEngine()
    from analysis.regime import MarketRegimeState, TrendRegime, VolatilityRegime

    regime = MarketRegimeState(
        trend=TrendRegime.RANGING,
        volatility=VolatilityRegime.NORMAL,
        regime_code="RANGING_NORMAL",
    )

    decision = engine.fuse(
        symbol="NSE:TEST",
        current_price=100.0,
        atr=1.5,
        regime=regime,
        technical_signals=[],
        ml_prediction=None,
    )

    assert decision.component_status.get("ML") == "UNAVAILABLE"
    assert decision.evidence.get("component_status", {}).get("ML") == "UNAVAILABLE"


def test_model_artifact_checksum_verification(tmp_path: Path):
    """Verify valid model artifact passes SHA-256 cryptographic checksum."""
    model_dir = tmp_path / "valid_model" / "v1.0.0"
    model = LightGBMPredictor(model_id="valid_model", version="v1.0.0", n_estimators=5)
    X = pd.DataFrame({
        f: np.random.normal(0, 1, 30) for f in model.metadata.feature_names
    })
    y = np.array([CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY] * 10)
    model.fit(X, y)

    saved_path = model.save(model_dir)
    assert (saved_path / "model.joblib").exists()
    assert (saved_path / "metadata.json").exists()

    # Load and verify
    loaded = LightGBMPredictor.load(saved_path)
    assert loaded.is_fitted is True
    assert loaded.metadata.sha256_hash == model.metadata.sha256_hash


def test_corrupted_model_artifact_fails_closed(tmp_path: Path):
    """Verify corrupted model artifact with checksum mismatch fails deserialization."""
    model_dir = tmp_path / "corrupt_model" / "v1.0.0"
    model = LightGBMPredictor(model_id="corrupt_model", version="v1.0.0", n_estimators=5)
    X = pd.DataFrame({
        f: np.random.normal(0, 1, 30) for f in model.metadata.feature_names
    })
    y = np.array([CLASS_SELL, CLASS_NEUTRAL, CLASS_BUY] * 10)
    model.fit(X, y)
    model.save(model_dir)

    # Tamper with model.joblib bytes to corrupt it
    model_file = model_dir / "model.joblib"
    content = bytearray(model_file.read_bytes())
    content[10] = (content[10] + 1) % 256  # Flip byte
    model_file.write_bytes(content)

    # Attempting to load must raise ValueError for integrity check failure
    with pytest.raises(ValueError, match="Model integrity check failed"):
        LightGBMPredictor.load(model_dir)
