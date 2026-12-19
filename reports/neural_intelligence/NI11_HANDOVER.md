# JARVIS Neural Intelligence — Phase NI-11 Deliverable 3
## Complete Programme Handover, Audit Trail & Reproduction Guide

**Programme:** `JARVIS-NEURAL-INTELLIGENCE-NI01` through `NI-11`  
**Repositories Inspected:** `D:\ant` (Primary, branch `safe-release-baseline` @ `d9a8597712ded387e914cf57ad17856d1fbccd1b`) & `D:\DualMind` (Advisory bridge)  
**Isolated Research Workspace:** `D:\ant_neural_research` (`Python 3.12.16` `.venv_neural`)  
**D:\jweb:** Strictly untouched & uninspected.

---

## 1. Deliverable & Artifact Inventory

### 1.1 Production-Safe Runtime Package (`D:\ant\neural_intelligence\`)

| File | Responsibility | Python 3.14 Host Safe? |
| :--- | :--- | :---: |
| [`__init__.py`](file:///d:/ant/neural_intelligence/__init__.py) | Clean public subsystem exports | YES |
| [`contracts.py`](file:///d:/ant/neural_intelligence/contracts.py) | `FEATURES-v2.0.0` (`32` core + `3` optional vol features), `ClassMappingAdapter`, `FeatureValidationStatus` (`no zero-fill`) | YES |
| [`features_v2.py`](file:///d:/ant/neural_intelligence/features_v2.py) | Unified causal recurrence `IncrementalFeatureV2Engine` + `FeaturePipelineV2` (`max_diff = 0.0`, session-reset VWAP, no `.bfill()`) | YES |
| [`preprocessing.py`](file:///d:/ant/neural_intelligence/preprocessing.py) | Train-only `FeaturePreprocessorV2` (`fit(split_name="train")`, JSON + SHA-256) | YES |
| [`leakage_and_splits.py`](file:///d:/ant/neural_intelligence/leakage_and_splits.py) | `ChronologicalPurgedSplitterV2`, `PurgedWalkForwardSplitterV2`, `build_sequence_windows`, `audit_dataset_sufficiency` | YES |
| [`data_pipeline.py`](file:///d:/ant/neural_intelligence/data_pipeline.py) | Isolated Parquet builder + hard Quotex/OTC block + `assert_research_path_isolated` | YES |
| [`prediction_contract.py`](file:///d:/ant/neural_intelligence/prediction_contract.py) | `NeuralPredictionContractV1` (`execution_authorized: Literal[False]`), `AbstentionReason`, JS divergence, conformal APS, `evaluate_abstention_gate` | YES |
| [`inference_numpy.py`](file:///d:/ant/neural_intelligence/inference_numpy.py) | `PureNumPyNeuralModel` (`RESMLP`, `CAUSAL_TCN`, `GRU`, `LSTM`, `DAE`), `apply_linear_calibrator` (`allow_pickle=False`, `< 2e-6` vs PyTorch/ONNX) | YES |
| [`registry.py`](file:///d:/ant/neural_intelligence/registry.py) | `NeuralModelRegistry`, `NeuralModelLifecycleState`, SHA-256 tamper & pickle prevention, immutable versions, pointer rollback | YES |
| [`shadow_runner.py`](file:///d:/ant/neural_intelligence/shadow_runner.py) | `NeuralShadowRunner` bounded timeout thread executor, isolated JSONL log, idempotent `resolve_outcomes`, fail-closed OHLC validation | YES |
| [`dualmind_adapter.py`](file:///d:/ant/neural_intelligence/dualmind_adapter.py) | Read-only `NeuralAdvisoryContext` (`extra="forbid"`, prompt-injection redaction, `trade_authorized=False`) | YES |

### 1.2 Pre-Existing Repo Modifications & Cryptographic Backup Ledger

Exactly **two** pre-existing files in `D:\ant` contain opt-in shadow wiring (`ENABLE_NEURAL_SHADOW=False` by default); both hold verified pre-edit backups inside [`D:\ant\backups\ni_programme\`](file:///d:/ant/backups/ni_programme/):

| Modified File | Pre-Edit SHA-256 (`*.pre_ni08.bak`) | Post-Edit SHA-256 | Diff Summary |
| :--- | :--- | :--- | :--- |
| [`D:\ant\core\config.py`](file:///d:/ant/core/config.py) | `DA1FD33FAAEDE7290C7165FA766623063CD673E6738ABBC32198E02F0F3A90DE` | `6FD8BC184DBD61777294E1B39CC8CB8296498876B34DFCD28D4978EC310D47FB` | Added `ENABLE_NEURAL_SHADOW=False`, `NEURAL_SHADOW_REGISTRY_DIR=""`, `NEURAL_SHADOW_OUTPUT_DIR=""`, `NEURAL_SHADOW_TIMEOUT_MS=250.0` |
| [`D:\ant\signals\fusion.py`](file:///d:/ant/signals/fusion.py) | `2DB6243FC0493589AD69B9ED8B344B2B871153C290E2D89FE8220A612278A89E` | `373DCE74E5A72E5B5108D228065216AE9A17D1E1C0661B7B00597F7AB762B370` | Added guarded post-decision `observe_neural_shadow_hook` attaching `out_payload["neural_shadow"]` ONLY when `ENABLE_NEURAL_SHADOW=True`; V1 `FinalSignalDecision` never mutated |

No files in `D:\DualMind\`, `D:\ant\models_store\`, `D:\ant\data\`, `D:\ant\risk\`, or `D:\ant\paper_trading\` were modified. `D:\ant\.venv` (`Python 3.14.7`) retains zero newly installed dependencies.

---

## 2. Production Asset Preservation Verification (Byte-Exact Matches)

| Protected Asset Path | Baseline & Post-NI-11 Size (B) | Baseline & Post-NI-11 SHA-256 | Match? |
| :--- | :---: | :--- | :---: |
| `D:\ant\data\ledger\prediction_outcomes.jsonl` | `71,164,286` | `0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e` | **EXACT MATCH** |
| `D:\ant\data\learning\learning_controller_state.json` | `171,728` | `83babbb9daf7e5b1f18ba36eb9660258de67cf4374f87ac1856ba0b2ad2df02e` | **EXACT MATCH** |
| `D:\ant\models_store\lgbm_candidate_v20261020_044046\v20261020_044046\model.joblib` | `39,636` | `d955be760504e9f690b6d3c21d9707fb7ad56a39c3ba5f03fe7aebb833ac45c2` | **EXACT MATCH** |
| `D:\ant\data\paper_trading\token_replay.db` | `335,872` | `56cee4a43e7a5ddb58439386730306c3b0591084774139e376d5d51689037b5e` | **EXACT MATCH** |
| `D:\ant\data\paper_trading\paper_risk_state.json` | `479` | `916b6165c59413108727e64d8d6b94bb8505e543749370ce0ba13d4e3ab55bf5` | **EXACT MATCH** |

Verified live runtime flags in host Python: `ENABLE_LIVE_TRADING=False`, `ENABLE_AUTONOMOUS_PAPER_TRADING=False`, `ENABLE_NEURAL_SHADOW=False`, `ENFORCE_RISK_TOKENS=True`, `ENABLE_SIMULATED_EXECUTION=True`.

---

## 3. Exact Reproduction Commands

### Isolated Research Training & Validation (`D:\ant_neural_research`, `Python 3.12.16`)
```powershell
$env:PYTHONDONTWRITEBYTECODE='1'; $env:JARVIS_ENFORCE_ISOLATED_STORAGE='1'
D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -B -m pytest D:\ant_neural_research\tests\test_ni03_environment.py -v
D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -B D:\ant_neural_research\scripts\ni04_run_benchmarks.py
D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -B D:\ant_neural_research\scripts\ni05_run_advanced_experiments.py
D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -B D:\ant_neural_research\scripts\ni06_ensemble_uncertainty.py
D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -B D:\ant_neural_research\scripts\ni07_register_bundles.py
D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -W ignore -B D:\ant_neural_research\scripts\ni09_walkforward_and_oos.py
```

### Host JARVIS (`D:\ant`, `Python 3.14.7`) & DualMind Verification
```powershell
$env:PYTHONDONTWRITEBYTECODE='1'; $env:JARVIS_ENFORCE_ISOLATED_STORAGE='1'
D:\ant\.venv\Scripts\python.exe -B -m pytest D:\ant\tests\neural_intelligence\ -v
D:\ant\.venv\Scripts\python.exe -B -m pytest D:\ant\tests\test_features.py D:\ant\tests\test_p1_feature_parity.py D:\ant\tests\test_regime.py D:\ant\tests\test_p1_model_integrity.py -v
D:\DualMind\.venv\Scripts\python.exe -B -m pytest D:\DualMind\tests -q
```

---

## 4. Phase-by-Phase Programme Summary & Final Handover State

| Phase | Outcome | Core Deliverable(s) |
| :--- | :---: | :--- |
| `NI-01` Architecture Audit | **PASS** | 8 forensic baseline & roadmap reports (`NI01_*.md`) |
| `NI-02` Data & Leakage Governance | **PASS** | V2 features/splits/preprocessing + multi-market Parquet corpora (`NI02_*.md`, `17/17` tests) |
| `NI-03` Isolated Environment | **PASS** | Dedicated `Python 3.12` CPU PyTorch/ONNX `.venv_neural` (`NI03_*.md`, `4/4` tests) |
| `NI-04` Initial Benchmarks | **PASS** | `ResMLP`, `Causal1DTCN`, `CompactGRU`, `CompactLSTM` vs `LightGBM_V2`/`XGBoost_V2` (`NI04_*.md`) |
| `NI-05` Advanced Architectures | **PASS** | `Transformer` deferred honestly; `VAE` rejected; `DAE` verified (`0.99979–1.0` fault AUC) (`NI05_*.md`) |
| `NI-06` Ensembles & Uncertainty | **PASS** | Significant `LogLoss`/`Brier` & `ECE` gains, Conformal (`82–91%`), `ABSTAIN` (`NI06_*.md`) |
| `NI-07` Registry & Governance | **PASS** | Zero-pickle pure-NumPy + SHA-256 `NeuralModelRegistry` running natively on `Python 3.14.7` (`NI07_*.md`, `6/6` tests) |
| `NI-08` Shadow Integration | **PASS** | Opt-in read-only hook (`ENABLE_NEURAL_SHADOW=False` default) + DualMind sanitization (`NI08_*.md`, `6/6` tests) |
| `NI-09` Walk-Forward & OOS | **PASS** | `COMPLEMENTARY VALUE DEMONSTRATED`: `14` expanding folds + `1,050`-bar `25.28 ms` live shadow replay (`NI09_*.md`) |
| `NI-10` Independent Security & Rel. | **CONDITIONAL PASS** | Security/isolation/perf verified (`35/35` NI, `23/23` V1, `121/122` DualMind [1 API skip], `174/175` safety [1 pre-existing 09:02 IST pre-market timezone fixture sensitivity]), 24h live runtime soak deferred |
| `NI-11` Final Eligibility Decision | **COMPLETE** | `NI11_*.md`: **No model promoted or enabled for autonomous/live execution**; DAE recommended for separate OOD overlay review; subsystem ready for optional shadowed telemetry |
