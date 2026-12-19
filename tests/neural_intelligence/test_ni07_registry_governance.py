"""NI-07 Neural Model Registry, Integrity, Zero-Pickle, & Governance Tests.

Runs natively under BOTH host D:/ant/.venv (Python 3.14.7, zero PyTorch)
and research Python 3.12 against completely isolated temp storage.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import numpy as np
import pytest

from core.storage_paths import PROD_MODELS_DIR
from neural_intelligence.contracts import CLASS_MAPPING_V2_NEURAL, FEATURE_SCHEMA_V2_VERSION, FEATURES_V2_CORE_NAMES
from neural_intelligence.inference_numpy import PureNumPyNeuralModel
from neural_intelligence.preprocessing import FeaturePreprocessorV2
from neural_intelligence.registry import (
    NeuralModelLifecycleState,
    NeuralModelRegistry,
)


def _make_dummy_bundle_files(tmp_dir: Path, in_dim: int = 32) -> tuple[Path, Path, dict, dict]:
    import pandas as pd

    rng = np.random.default_rng(7)
    cols = list(FEATURES_V2_CORE_NAMES[:in_dim])
    df_tr = pd.DataFrame(rng.normal(0, 1, size=(60, in_dim)), columns=cols)
    prep = FeaturePreprocessorV2(feature_names=cols).fit(df_tr, split_name="train")
    prep_path = tmp_dir / "prep.json"
    prep.save_json(prep_path)

    weights = {
        "in_proj.0.weight": rng.normal(0, 0.1, size=(16, in_dim)).astype(np.float32),
        "in_proj.0.bias": np.zeros(16, dtype=np.float32),
        "blocks.0.norm.weight": np.ones(16, dtype=np.float32),
        "blocks.0.norm.bias": np.zeros(16, dtype=np.float32),
        "blocks.0.fc1.weight": rng.normal(0, 0.1, size=(16, 16)).astype(np.float32),
        "blocks.0.fc1.bias": np.zeros(16, dtype=np.float32),
        "blocks.0.fc2.weight": rng.normal(0, 0.1, size=(16, 16)).astype(np.float32),
        "blocks.0.fc2.bias": np.zeros(16, dtype=np.float32),
        "out_norm.weight": np.ones(16, dtype=np.float32),
        "out_norm.bias": np.zeros(16, dtype=np.float32),
        "cls_head.weight": rng.normal(0, 0.1, size=(3, 16)).astype(np.float32),
        "cls_head.bias": np.zeros(3, dtype=np.float32),
    }
    w_path = tmp_dir / "weights.npz"
    np.savez_compressed(w_path, **weights)

    cfg = {"numpy_architecture": "RESMLP", "input_dim": in_dim, "hidden_dim": 16, "num_blocks": 1, "temperature": 1.1}
    meta_draft = {
        "model_id": "test_resmlp",
        "architecture": "ResMLPNet(hid=16,blocks=1)",
        "model_version": "v1.0.0",
        "artifact_hash": "",
        "component_hashes": {},
        "training_dataset_id": "ds_test_v1",
        "dataset_manifest_hash": "abc123",
        "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
        "class_mapping_version": CLASS_MAPPING_V2_NEURAL,
        "training_period": {"start": "2025-01-01", "end": "2025-06-01"},
        "validation_period": {"start": "2025-06-02", "end": "2025-09-01"},
        "holdout_period": {"start": "2025-09-02", "end": "2025-12-01"},
        "framework_version": "numpy_test",
        "hyperparameters": cfg,
        "random_seeds": [42],
        "hardware": {"device": "cpu"},
        "training_duration_seconds": 1.2,
        "predictive_metrics": {"log_loss": 1.05},
        "economic_metrics": {"net_expectancy_bps": 0.0},
        "calibration_metrics": {"ece": 0.01},
        "latency": {"p50_ms": 0.02},
        "resource_consumption": {"peak_rss_mb": 100.0},
        "known_limitations": ["Unit fixture"],
    }
    return w_path, prep_path, cfg, meta_draft


def test_refuses_production_models_store() -> None:
    with pytest.raises(PermissionError, match="ISOLATION VIOLATION"):
        NeuralModelRegistry(base_dir=PROD_MODELS_DIR)
    with pytest.raises(PermissionError, match="ISOLATION VIOLATION"):
        NeuralModelRegistry(base_dir=PROD_MODELS_DIR / "nested_neural")


def test_register_integrity_and_overwrite_protection(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    reg = NeuralModelRegistry(base_dir=tmp_path / "reg")
    w_path, p_path, cfg, draft = _make_dummy_bundle_files(src)

    meta = reg.register_model(
        metadata_draft=draft,
        weights_npz_path=w_path,
        preprocessor_json_path=p_path,
        model_config=cfg,
    )
    assert meta.approval_state == NeuralModelLifecycleState.TRAINED
    assert meta.deployment_state == "INACTIVE"
    assert len(meta.artifact_hash) == 64

    # No overwriting previous version
    with pytest.raises(FileExistsError, match="IMMUTABLE ARTIFACT VIOLATION"):
        reg.register_model(
            metadata_draft=draft,
            weights_npz_path=w_path,
            preprocessor_json_path=p_path,
            model_config=cfg,
        )

    # Pure-NumPy inference works natively without PyTorch
    loaded = reg.load_safe_predictor("test_resmlp", "v1.0.0")
    x = np.ones((4, 32), dtype=np.float32)
    probs = loaded.predictor.predict_proba(x)
    assert probs.shape == (4, 3)
    assert np.allclose(probs.sum(axis=1), 1.0, atol=1e-6)


def test_tamper_pickle_and_schema_rejection(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    reg = NeuralModelRegistry(base_dir=tmp_path / "reg")
    w_path, p_path, cfg, draft = _make_dummy_bundle_files(src)
    reg.register_model(metadata_draft=draft, weights_npz_path=w_path, preprocessor_json_path=p_path, model_config=cfg)

    vdir = tmp_path / "reg" / "test_resmlp" / "v1.0.0"

    # 1. Inject forbidden pickle file
    bad_pkl = vdir / "evil.pkl"
    bad_pkl.write_bytes(b"pickle_payload")
    with pytest.raises(PermissionError, match="UNSAFE SERIALIZATION BLOCKED"):
        reg.verify_bundle_integrity("test_resmlp", "v1.0.0")
    bad_pkl.unlink()

    # 2. Tamper weights.npz bytes -> SHA mismatch
    orig = (vdir / "weights.npz").read_bytes()
    (vdir / "weights.npz").write_bytes(orig[:-2] + b"XX")
    with pytest.raises(PermissionError, match="ARTIFACT INTEGRITY FAILURE"):
        reg.load_safe_predictor("test_resmlp", "v1.0.0")
    (vdir / "weights.npz").write_bytes(orig)

    # 3. Wrong schema rejection on registration
    bad_draft = dict(draft, model_version="v1.0.1", feature_schema_version="FEATURES-v0.9.9")
    with pytest.raises(ValueError, match="Incompatible feature schema"):
        reg.register_model(metadata_draft=bad_draft, weights_npz_path=w_path, preprocessor_json_path=p_path, model_config=cfg)


def test_governance_no_auto_promotion_and_rollback(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    reg = NeuralModelRegistry(base_dir=tmp_path / "reg")
    w_path, p_path, cfg, draft = _make_dummy_bundle_files(src)

    reg.register_model(metadata_draft=draft, weights_npz_path=w_path, preprocessor_json_path=p_path, model_config=cfg)
    draft_v2 = dict(draft, model_version="v1.0.1")
    reg.register_model(metadata_draft=draft_v2, weights_npz_path=w_path, preprocessor_json_path=p_path, model_config=cfg)

    # Self / auto promotion blocked
    with pytest.raises(PermissionError, match="GOVERNANCE VIOLATION"):
        reg.transition_state("test_resmlp", "v1.0.0", to_state=NeuralModelLifecycleState.VALIDATED, actor="AUTO", reason="auto")

    # Skipping states blocked (TRAINED -> APPROVED forbidden)
    with pytest.raises(PermissionError, match="DISALLOWED TRANSITION"):
        reg.transition_state("test_resmlp", "v1.0.0", to_state=NeuralModelLifecycleState.APPROVED, actor="human_reviewer", reason="skip")

    # Valid path up to REVIEW_REQUIRED, then APPROVED blocked without explicit_authorization=True
    for v in ("v1.0.0", "v1.0.1"):
        reg.transition_state("test_resmlp", v, to_state=NeuralModelLifecycleState.VALIDATED, actor="reviewer", reason="val passed")
        reg.transition_state("test_resmlp", v, to_state=NeuralModelLifecycleState.SHADOW_ELIGIBLE, actor="reviewer", reason="shadow ok")
        reg.transition_state("test_resmlp", v, to_state=NeuralModelLifecycleState.SHADOW, actor="reviewer", reason="start shadow")
        reg.transition_state("test_resmlp", v, to_state=NeuralModelLifecycleState.REVIEW_REQUIRED, actor="reviewer", reason="review ready")

    with pytest.raises(PermissionError, match="AUTHORIZATION REQUIRED"):
        reg.transition_state("test_resmlp", "v1.0.0", to_state=NeuralModelLifecycleState.APPROVED, actor="reviewer", reason="no flag")

    # Non-destructive pointer activation & rollback
    reg.set_active_shadow_pointer("test_resmlp", "v1.0.0", actor="operator", reason="initial shadow activation")
    reg.set_active_shadow_pointer("test_resmlp", "v1.0.1", actor="operator", reason="candidate shadow upgrade")
    ptr = reg.set_active_shadow_pointer("test_resmlp", "v1.0.0", actor="operator", reason="rollback to v1.0.0")
    assert ptr["active_version"] == "v1.0.0"
    assert ptr["previous_version"] == "v1.0.1"

    hist = (tmp_path / "reg" / "test_resmlp" / "pointer_history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(hist) == 3
    # Both immutable artifact directories remain intact
    reg.verify_bundle_integrity("test_resmlp", "v1.0.0")
    reg.verify_bundle_integrity("test_resmlp", "v1.0.1")


def test_path_traversal_blocked(tmp_path: Path) -> None:
    reg = NeuralModelRegistry(base_dir=tmp_path / "reg")
    with pytest.raises(ValueError, match="Unsafe"):
        reg.verify_bundle_integrity("../escape", "v1.0.0")


def test_host_python_loads_real_ni07_bundles_if_present() -> None:
    reg_root = Path(r"D:\ant_neural_research\artifacts\registered_neural_models")
    if not reg_root.exists():
        pytest.skip("Real registered research bundles not present in environment")
    reg = NeuralModelRegistry(base_dir=reg_root)
    for mid in ("ni_crypto_resmlp_1h", "ni_crypto_lstm_1h", "ni_crypto_dae_1h", "ni_forex_resmlp_1h", "ni_forex_tcn_1h", "ni_forex_dae_1h", "ni_nse_resmlp_5m"):
        bundle = reg.load_safe_predictor(mid, "v1.0.0")
        assert bundle.metadata.approval_state == NeuralModelLifecycleState.SHADOW_ELIGIBLE
        assert bundle.metadata.deployment_state == "INACTIVE"
        in_dim = len(bundle.preprocessor.feature_names)
        if bundle.predictor.architecture in ("LSTM", "CAUSAL_TCN"):
            x = np.zeros((2, 24, in_dim), dtype=np.float32)
            out = bundle.predictor.predict_proba(x)
            assert out.shape == (2, 3) and np.allclose(out.sum(axis=1), 1.0)
        elif bundle.predictor.architecture == "DAE":
            x = np.zeros((2, in_dim), dtype=np.float32)
            mse = bundle.predictor.score_anomaly(x)
            assert mse.shape == (2,) and np.all(np.isfinite(mse))
        else:
            x = np.zeros((2, in_dim), dtype=np.float32)
            out = bundle.predictor.predict_proba(x)
            assert out.shape == (2, 3) and np.allclose(out.sum(axis=1), 1.0)
