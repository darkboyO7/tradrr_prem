# JARVIS Phase NI-02 — Data Governance & Preservation Report

**Directive Phase:** `JARVIS-NI-02`  
**Status:** **`PASS`** (All 14 Test Categories Verified; `17 passed`, V1 `53 passed` + `33 passed` Feature Baseline)  
**Primary Repository:** [`D:/ant`](file:///d:/ant)  
**Isolated Research Root:** [`D:/ant_neural_research`](file:///d:/ant_neural_research)

---

## 1. Phase Scope & Pre-Flight Baseline Compliance

Phase NI-02 implemented a strictly separated, versioned V2 neural data, feature, preprocessing, and leakage-governance subsystem inside [`neural_intelligence/`](file:///d:/ant/neural_intelligence/__init__.py) and [`D:/ant_neural_research/`](file:///d:/ant_neural_research), honoring all four mandatory execution corrections:
1. **Separate V2 Neural Feature Pipeline (`FEATURES-v2.0.0`):** Existing V1 [`features/pipeline.py`](file:///d:/ant/features/pipeline.py), [`features/incremental.py`](file:///d:/ant/features/incremental.py), `ALL_CANONICAL_FEATURES`, `learning/controller.py`, and existing models/weights were **preserved completely intact**.
2. **Surgical Zero-Leakage Guarantee Without Breaking V1 Missing-Data Handling:** V2 eliminates `.bfill()` warmup lookahead, nominal prices, unclosed tip candles, unreset VWAP, and cross-boundary leakage inside V2 modules while leaving V1 forward-fill tests intact.
3. **Versioned Class-Mapping Conversion Adapters:** [`ClassMappingAdapter`](file:///d:/ant/neural_intelligence/contracts.py#L186-L241) explicitly bridges `v1_lgbm_sell_neutral_buy`, `v1_eval_buy_sell_hold` (`learning/calibration_evaluator.py#L100`, `canonical_outcome_resolver.py#L325`), and `v2_neural_sell_neutral_buy` without altering any V1 model or evaluator indices.
4. **Documented Feature-Specific Numerical Tolerances:** [`PARITY_TOLERANCES_V2`](file:///d:/ant/neural_intelligence/contracts.py#L165) enforces explicit exact tolerances (`0.0`–`1e-5` across all `35` features) validated empirically at `0.0` max discrepancy on live Crypto `1h`, FX `1h`, and NSE `5m` series.

---

## 2. Files Created & Baseline Preservation Verification

| Asset / Artifact Path | Purpose | Production Mutation? |
| :--- | :--- | :---: |
| [`neural_intelligence/__init__.py`](file:///d:/ant/neural_intelligence/__init__.py) | Package exports & version constants | None (New V2 pkg) |
| [`neural_intelligence/contracts.py`](file:///d:/ant/neural_intelligence/contracts.py) | `FeatureSpec`, `FEATURES_V2_SPEC` (`35` features), `FeatureValidationStatus`, `ClassMappingAdapter` | None (New V2 pkg) |
| [`neural_intelligence/features_v2.py`](file:///d:/ant/neural_intelligence/features_v2.py) | Unified `IncrementalFeatureV2Engine` + `FeaturePipelineV2` + causal `merge_htf_features_v2` | None (New V2 pkg) |
| [`neural_intelligence/preprocessing.py`](file:///d:/ant/neural_intelligence/preprocessing.py) | `FeaturePreprocessorV2` (Train-only fit, JSON persistence + SHA-256) | None (New V2 pkg) |
| [`neural_intelligence/leakage_and_splits.py`](file:///d:/ant/neural_intelligence/leakage_and_splits.py) | Cost-adjusted target builder, `ChronologicalPurgedSplitterV2`, `PurgedWalkForwardSplitterV2`, `audit_dataset_sufficiency` | None (New V2 pkg) |
| [`neural_intelligence/data_pipeline.py`](file:///d:/ant/neural_intelligence/data_pipeline.py) | `IsolatedResearchDataBuilder` with `assert_research_path_isolated` + Quotex/OTC blocklist | None (New V2 pkg) |
| [`tests/neural_intelligence/test_ni02_data_governance.py`](file:///d:/ant/tests/neural_intelligence/test_ni02_data_governance.py) | `17` isolated tests covering all 14 mandated categories + HTF/V1-compat/cross-asset checks | None (Isolated `tmp_path`) |
| [`D:/ant_neural_research/`](file:///d:/ant_neural_research) | Isolated raw/processed Parquet stores, `schemas/features_v2_schema.json`, scripts & summary JSON | None (Separate drive tree) |

### Production Storage Integrity Check (`VERIFIED BYTE-EXACT`)

Comparing SHA-256 before vs after all NI-02 work:
- `data/ledger/prediction_outcomes.jsonl`: `71,164,286` B — `0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e` (**MATCH**)
- `data/learning/learning_controller_state.json`: `171,728` B — `83babbb9daf7e5b1f18ba36eb9660258de67cf4374f87ac1856ba0b2ad2df02e` (**MATCH**)
- `models_store/lgbm_candidate_v20261020_044046/.../model.joblib`: `39,636` B — `d955be760504e9f690b6d3c21d9707fb7ad56a39c3ba5f03fe7aebb833ac45c2` (**MATCH**)
- `data/paper_trading/token_replay.db`: `335,872` B — `56cee4a43e7a5ddb58439386730306c3b0591084774139e376d5d51689037b5e` (**MATCH**)
- `data/paper_trading/paper_risk_state.json`: `479` B — `916b6165c59413108727e64d8d6b94bb8505e543749370ce0ba13d4e3ab55bf5` (**MATCH**)

---

## 3. Isolated Test Results Summary

| Run / Scope | Command Context | Collected / Passed / Failed |
| :--- | :--- | :---: |
| **NI-02 Complete Governance Suite** | `JARVIS_ENFORCE_ISOLATED_STORAGE=1`, `tests/neural_intelligence/test_ni02_data_governance.py -v` | `17 collected` / **`17 passed`** / `0 failed` (`11.07s`) |
| **V1 Feature & Parity Preservation** | `tests/test_features.py` + `tests/test_p1_feature_parity.py` + `tests/test_regime.py` + `test_ni02` | `33 collected` / **`33 passed`** / `0 failed` (`22.03s`) |
| **V1 Learning, Calibration & Governance Preservation** | `test_p0_learning_governance.py`, `test_candidate_training_engine.py`, `test_phase6_prediction_engine.py`, `test_phase7_learning_governance.py`, `test_p1_model_integrity.py` | `53 collected` / **`53 passed`** / `0 failed` (`11.68s`) |
