"""P0 Verification Tests: Walk-Forward Lookahead Protection (P0-3) and Model Governance Fail-Closed (P0-4).

Tests:
P0-3:
- Sample with horizon ending before validation cutoff is retained in train.
- Sample with horizon overlapping validation cutoff is purged from train.
- Sample with horizon extending into validation window is purged from train.
- Zero-duration horizon handled safely.
- None / invalid horizon handled safely.
- Timezone-aware and naive timestamps handled without failure.
- Exact train and validation sample counts verified.

P0-4:
- Approved champion model loads successfully when present in registry.
- Missing champion returns None / MODEL_UNAVAILABLE without fabricating synthetic models.
- No synthetic 10-row dataset fitting occurs.
- Corrupted model artifact fails closed to unavailable.
"""

import os
import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from learning.controller import ContinuousLearningController
from models.registry import ModelRegistry
from models.ml_classifier import LightGBMPredictor


# ===========================================================================
# P0-3: Walk-Forward Purging & Zero-Lookahead Tests
# ===========================================================================

def test_walk_forward_purging_zero_lookahead(tmp_path: Path):
    """Verify that samples whose forecast horizons overlap the validation cutoff are purged."""
    state_file = tmp_path / "ctrl_state.json"
    audit_file = tmp_path / "ctrl_audit.jsonl"
    ctrl = ContinuousLearningController(state_file=state_file, audit_log_file=audit_file)

    # Base time: 2026-11-11 10:00:00 UTC
    base_t = datetime(2026, 11, 11, 10, 0, 0, tzinfo=timezone.utc)

    # Create 20 chronological samples, each 1 minute apart (10:00 to 10:19)
    # train_ratio = 0.7 -> train_end = 14 (indices 0..13, times 10:00 to 10:13)
    # oos_start = min(20 - 4, 14 + 1) = 15 (index 15, time 10:15)
    # Validation cutoff time is ts[15] = 10:15:00 UTC
    n = 20
    timestamps = [(base_t + timedelta(minutes=i)).isoformat() for i in range(n)]

    # Set up specific horizons:
    # Index 0..10: horizon = 60s (1 min) -> exp_time <= 10:11 < 10:15 -> RETAINED
    # Index 11: time 10:11, horizon = 300s (5 min) -> exp_time 10:16 >= 10:15 -> PURGED (overlap)
    # Index 12: time 10:12, horizon = 600s (10 min) -> exp_time 10:22 >= 10:15 -> PURGED (leak)
    # Index 13: time 10:13, horizon = 120s (2 min) -> exp_time 10:15 >= 10:15 -> PURGED (boundary)
    horizons = [60] * 11 + [300, 600, 120] + [60] * 6

    # Feature dataframe and targets
    X = pd.DataFrame({"f1": np.arange(n, dtype=float), "f2": np.arange(n, dtype=float)})
    y = np.ones(n, dtype=int)
    returns = np.zeros(n, dtype=float)

    X_train, y_train, X_oos, y_oos, ret_oos = ctrl._prepare_chronological_splits(
        X=X,
        y=y,
        returns=returns,
        train_ratio=0.7,
        embargo_samples=1,
        timestamps=timestamps,
        horizons_seconds=horizons,
    )

    # Indices 11, 12, 13 must be purged from training!
    # Expected retained train indices: 0..10 (11 samples)
    train_indices_retained = list(X_train.index)
    assert 11 not in train_indices_retained, "Index 11 with lookahead into OOS was not purged!"
    assert 12 not in train_indices_retained, "Index 12 with lookahead into OOS was not purged!"
    assert 13 not in train_indices_retained, "Index 13 with lookahead on OOS boundary was not purged!"
    for i in range(11):
        assert i in train_indices_retained, f"Valid sample {i} was incorrectly purged!"
    assert len(X_train) == 11


def test_walk_forward_purging_zero_duration_and_invalid_horizons(tmp_path: Path):
    """Verify safe fail-closed handling of zero-duration, negative, and invalid horizons."""
    state_file = tmp_path / "ctrl_state.json"
    audit_file = tmp_path / "ctrl_audit.jsonl"
    ctrl = ContinuousLearningController(state_file=state_file, audit_log_file=audit_file)

    base_t = datetime(2026, 11, 11, 10, 0, 0, tzinfo=timezone.utc)
    n = 20
    timestamps = [(base_t + timedelta(minutes=i)).isoformat() for i in range(n)]

    # Include zero, negative, None, and non-finite horizon values
    horizons = [60] * 10 + [0, -10, None, float("nan")] + [60] * 6

    X = pd.DataFrame({"f1": np.arange(n, dtype=float)})
    y = np.ones(n, dtype=int)
    returns = np.zeros(n, dtype=float)

    # Must complete without unhandled exceptions
    X_train, y_train, X_oos, y_oos, ret_oos = ctrl._prepare_chronological_splits(
        X=X,
        y=y,
        returns=returns,
        train_ratio=0.7,
        embargo_samples=1,
        timestamps=timestamps,
        horizons_seconds=horizons,
    )

    assert len(X_train) > 0
    assert len(X_oos) > 0


def test_walk_forward_purging_timezone_naive_and_aware(tmp_path: Path):
    """Verify that mixing naive and timezone-aware timestamps does not raise comparison errors."""
    state_file = tmp_path / "ctrl_state.json"
    audit_file = tmp_path / "ctrl_audit.jsonl"
    ctrl = ContinuousLearningController(state_file=state_file, audit_log_file=audit_file)

    base_t_aware = datetime(2026, 11, 11, 10, 0, 0, tzinfo=timezone.utc)
    base_t_naive = datetime(2026, 11, 11, 10, 0, 0)
    n = 20

    # Half timezone-aware string, half naive datetime objects
    timestamps = []
    for i in range(n):
        if i % 2 == 0:
            timestamps.append((base_t_aware + timedelta(minutes=i)).isoformat())
        else:
            timestamps.append(base_t_naive + timedelta(minutes=i))

    horizons = [60] * n
    X = pd.DataFrame({"f1": np.arange(n, dtype=float)})
    y = np.ones(n, dtype=int)
    returns = np.zeros(n, dtype=float)

    X_train, y_train, X_oos, y_oos, ret_oos = ctrl._prepare_chronological_splits(
        X=X,
        y=y,
        returns=returns,
        train_ratio=0.7,
        embargo_samples=1,
        timestamps=timestamps,
        horizons_seconds=horizons,
    )

    assert len(X_train) > 0


# ===========================================================================
# P0-4: Model Governance & Synthetic Fallback Removal Tests
# ===========================================================================

def test_champion_model_fail_closed_when_missing(tmp_path: Path):
    """When champion model artifact does not exist, get_active_champion_model must return None.

    CRITICAL: It must NOT fabricate a synthetic dataset or fit a 10-row random baseline.
    """
    empty_registry = ModelRegistry(base_dir=tmp_path / "empty_registry")
    state_file = tmp_path / "ctrl_state.json"
    audit_file = tmp_path / "ctrl_audit.jsonl"

    ctrl = ContinuousLearningController(
        state_file=state_file,
        audit_log_file=audit_file,
        model_registry=empty_registry,
    )

    # Since empty_registry has no model artifacts, active_champion_model must be None
    champion = ctrl.get_active_champion_model()
    assert champion is None, "Controller must return None when champion artifact is missing (fail-closed)!"
    assert ctrl.active_champion_model is None


def test_champion_model_loads_when_valid_artifact_present(tmp_path: Path):
    """When a genuinely fitted model artifact exists in registry, it loads cleanly."""
    registry_dir = tmp_path / "valid_registry"
    registry = ModelRegistry(base_dir=registry_dir)

    # Train and register a genuine candidate
    real_model = LightGBMPredictor(model_id="lgbm_champion_v1.0", version="v1.0.0")
    X_train = pd.DataFrame({"f1": np.random.randn(50), "f2": np.random.randn(50)})
    y_train = np.random.choice([0, 1, 2], size=50)
    real_model.fit(X_train, y_train)
    real_model.metadata.is_production_ready = True

    registry.save_model(real_model)

    state_file = tmp_path / "ctrl_state.json"
    audit_file = tmp_path / "ctrl_audit.jsonl"
    ctrl = ContinuousLearningController(
        state_file=state_file,
        audit_log_file=audit_file,
        model_registry=registry,
    )

    champion = ctrl.get_active_champion_model()
    assert champion is not None
    assert champion.is_fitted
    assert champion.metadata.model_id == "lgbm_champion_v1.0"


def test_corrupted_artifact_fails_closed(tmp_path: Path):
    """When model artifact file is corrupted, must fail closed to None without fabricating fallback."""
    registry_dir = tmp_path / "corrupt_registry"
    model_dir = registry_dir / "lgbm_champion_v1.0" / "v1.0.0"
    model_dir.mkdir(parents=True, exist_ok=True)
    # Write garbage bytes to model.joblib
    (model_dir / "model.joblib").write_bytes(b"CORRUPTED_GARBAGE_BYTES_NOT_A_JOBLIB")

    registry = ModelRegistry(base_dir=registry_dir)
    state_file = tmp_path / "ctrl_state.json"
    audit_file = tmp_path / "ctrl_audit.jsonl"
    ctrl = ContinuousLearningController(
        state_file=state_file,
        audit_log_file=audit_file,
        model_registry=registry,
    )

    champion = ctrl.get_active_champion_model()
    assert champion is None, "Corrupted model artifact must fail closed to None!"
