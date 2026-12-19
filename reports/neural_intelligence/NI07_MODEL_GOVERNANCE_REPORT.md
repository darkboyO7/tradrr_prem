# JARVIS Neural Intelligence — Phase NI-07 Report
## Neural Model Registry, Cryptographic Integrity & Zero-Pickle Runtime Governance

**Phase ID:** `JARVIS-NI-07`  
**Directive:** `JARVIS-NEURAL-INTELLIGENCE-NI02-NI11` (Section 7)  
**Runtimes Verified:** `Python 3.12.16` (`.venv_neural`) & `Python 3.14.7` (`D:\ant\.venv`)  
**Status:** **PASS** *(Standalone NeuralModelRegistry implemented alongside V1 ModelRegistry; zero-pickle pure-NumPy inference verified `< 2e-6` vs PyTorch/ONNX; 6/6 host Python 3.14 governance tests pass)*

---

## 1. Design Decision: Standalone Governed Registry + Zero-Pickle Pure-NumPy Portability

Following Section 7 guidance (*"evaluate a separate neural registry or a safe, backward-compatible extension"*), `NeuralModelRegistry` was implemented as a **clean standalone registry inside `D:\ant\neural_intelligence\registry.py`** backed by a zero-pickle pure-NumPy forward engine (`D:\ant\neural_intelligence\inference_numpy.py`):

- **Why Separate From `models/registry.py`:** `D:\ant\models\registry.py` (`ModelRegistry`) hardcodes 4 V1 artifact types (`LightGBMPredictor`, `StatisticalBaselineModel`, `MajorityClassBaselineModel`, `UniformRandomBaselineModel`) via `joblib` under `models_store/`. Leaving `ModelRegistry` untouched preserves 100% V1 byte-for-byte behavior and guarantees zero interference with existing V1 champions.
- **Why Zero-Pickle `.npz` + JSON + Pure NumPy:** Production `D:\ant\.venv` runs `Python 3.14.7` without PyTorch or ONNXRuntime. By exporting verified research weights to unpickled `.npz` float32 archives (`allow_pickle=False`) paired with pure-NumPy exact implementations (`ResMLP`, `CausalTCN`, `GRU`, `LSTM`, `DAE`), JARVIS loads and executes neural artifacts on **both** `Python 3.12.16` and `Python 3.14.7` within `<= 1.91e-6` max logit discrepancy relative to PyTorch/ONNXRuntime while permanently banning `.pkl`, `.joblib`, `.pt`, and `.dill` from registered bundles.

---

## 2. Files Implemented & Verification Artifacts

| Artifact / File | Purpose | Notes / Scope |
| :--- | :--- | :--- |
| [`inference_numpy.py`](file:///d:/ant/neural_intelligence/inference_numpy.py) | `PureNumPyNeuralModel` (`RESMLP`, `CAUSAL_TCN`, `GRU`, `LSTM`, `DAE`) + `apply_linear_calibrator` (`allow_pickle=False`) | New isolated runtime module (`D:\ant\neural_intelligence`) |
| [`registry.py`](file:///d:/ant/neural_intelligence/registry.py) | `NeuralModelRegistry`, `NeuralModelLifecycleState`, `NeuralModelMetadata`, SHA-256 verification, immutable storage, rollback pointer history | New isolated governance module |
| [`__init__.py`](file:///d:/ant/neural_intelligence/__init__.py) | Exports registry & NumPy inference API cleanly | Updated (`neural_intelligence` package only) |
| [`ni07_register_bundles.py`](file:///d:/ant_neural_research/scripts/ni07_register_bundles.py) | Exports real NI-04/NI-05 PyTorch artifacts, verifies PyTorch & ONNX parity, fits `ValFit` PriorCalibrator, registers `v1.0.0` bundles | Research exporter (`exit code 0`) |
| `D:\ant_neural_research\artifacts\registered_neural_models\` | Seven immutable SHA-256 verified `SHADOW_ELIGIBLE` neural bundles (`INACTIVE` deployment state) | Isolated research artifacts (`models_store/` untouched) |
| [`ni07_registration_summary.json`](file:///d:/ant_neural_research/evaluations/ni07_registration_summary.json) | Complete artifact hashes and parity differentials | Research verification log |
| [`test_ni07_registry_governance.py`](file:///d:/ant/tests/neural_intelligence/test_ni07_registry_governance.py) | Isolated Python 3.14.7 pytest suite covering tampering, pickle rejection, overwrite block, no auto-promotion, rollback, and real bundle loading | Host pytest suite (`6 passed in 4.77s`) |

---

## 3. Registered Neural Artifacts & Cross-Runtime Parity (`Python 3.12 PyTorch/ONNX <-> Python 3.14 Pure NumPy`)

All seven real NI-04/NI-05 bundles were registered cleanly into `D:\ant_neural_research\artifacts\registered_neural_models\`, verified for exact numerical equivalence, and advanced strictly to **`SHADOW_ELIGIBLE`** with `deployment_state="INACTIVE"`:

| Registered Model ID | Version | NumPy Arch | State / Deploy | Root SHA-256 Prefix | Max Diff vs PyTorch | Max Diff vs ONNX |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `ni_crypto_resmlp_1h` | `v1.0.0` | `RESMLP` | `SHADOW_ELIGIBLE` / `INACTIVE` | `f681169cd098` | `2.98e-07` | `3.58e-07` |
| `ni_crypto_lstm_1h` | `v1.0.0` | `LSTM` | `SHADOW_ELIGIBLE` / `INACTIVE` | `b184f9e9404f` | `1.79e-07` | `1.79e-07` |
| `ni_crypto_dae_1h` | `v1.0.0` | `DAE` | `SHADOW_ELIGIBLE` / `INACTIVE` | `3b7be9581dc7` | `1.67e-06` | `1.91e-06` |
| `ni_forex_resmlp_1h` | `v1.0.0` | `RESMLP` | `SHADOW_ELIGIBLE` / `INACTIVE` | `a45efe1acd15` | `2.38e-07` | `1.79e-07` |
| `ni_forex_tcn_1h` | `v1.0.0` | `CAUSAL_TCN` | `SHADOW_ELIGIBLE` / `INACTIVE` | `39fcc39b2762` | `1.83e-07` | `2.38e-07` |
| `ni_forex_dae_1h` | `v1.0.0` | `DAE` | `SHADOW_ELIGIBLE` / `INACTIVE` | `b162235b5aa6` | `1.19e-06` | `1.73e-06` |
| `ni_nse_resmlp_5m` | `v1.0.0` | `RESMLP` | `SHADOW_ELIGIBLE` / `INACTIVE` | `79259b3fb4c3` | `2.87e-07` | `3.13e-07` |

*(Every classifier bundle also stores its `ValFit`-only `multinomial_log_prior_calibrator` inside `calibrator.json`, and DAE bundles store `tau_95_val`, `tau_99_val`, and `val_mse_quantiles_101`.)*

---

## 4. Governance & Integrity Controls Verified (`test_ni07_registry_governance.py`)

Command executed under **host Python `3.14.7`** (`D:\ant\.venv\Scripts\python.exe -B -m pytest D:\ant\tests\neural_intelligence\test_ni07_registry_governance.py -v`):
- **Result:** `6 passed in 4.77s`, exit code `0`, `0` skips, `0` warnings.

| Security / Governance Test | Mechanism Verified | Result |
| :--- | :--- | :---: |
| `test_refuses_production_models_store` | Blocks `D:\ant\models_store` and nested paths (`PermissionError: ISOLATION VIOLATION`) | **PASS** |
| `test_register_integrity_and_overwrite_protection` | Enforces 64-char root SHA-256, `FileExistsError` on overwrite, and pure-NumPy inference on Python 3.14.7 | **PASS** |
| `test_tamper_pickle_and_schema_rejection` | Rejects injected `.pkl` files (`UNSAFE SERIALIZATION BLOCKED`), detects 2-byte weight tampering (`ARTIFACT INTEGRITY FAILURE`), rejects bad `feature_schema_version` | **PASS** |
| `test_governance_no_auto_promotion_and_rollback` | Blocks `actor="AUTO"`, blocks skipped transitions (`TRAINED -> APPROVED`), requires `explicit_authorization=True`, preserves immutable artifacts & append-only `pointer_history.jsonl` across upgrades and rollback | **PASS** |
| `test_path_traversal_blocked` | Rejects `../escape` identifiers (`ValueError`) | **PASS** |
| `test_host_python_loads_real_ni07_bundles_if_present` | Loads and runs all 7 real registered neural bundles natively under `Python 3.14.7` | **PASS** |

---

## 5. Production Integrity & NI-07 Verdict

- `D:\ant\models_store\` and `D:\ant\models\registry.py` remain byte-exact untouched.
- No neural model has been promoted or marked `APPROVED` or `PRODUCTION_ELIGIBLE`.
- **Phase NI-07 Verdict:** **PASS — Authorized to proceed to Phase NI-08 (Shadow Inference Integration).**
