# JARVIS Neural Intelligence — 11-Phase Implementation Roadmap (NI-01)

**Report:** 7 of 8 (`NI01_IMPLEMENTATION_ROADMAP.md`)  
**Scope:** Directive Section 15 (Phases NI-01 through NI-11 — Planning Only; Do NOT Begin NI-02+ Without Separate Authorization)

---

## Phase Sequence Dependency Graph

```mermaid
flowchart LR
    NI01["NI-01: Read-Only Audit (DONE HERE)"] --> NI02["NI-02: Data & Leakage Governance Fix"]
    NI02 --> NI03["NI-03: Isolated Neural Experiment Env"]
    NI03 --> NI04["NI-04: MLP & 1D TCN Benchmark (+GRU if Data Met)"]
    NI04 --> NI05["NI-05: DAE Anomaly & Conditional Transformer/LSTM"]
    NI05 --> NI06["NI-06: Calibration, UQ & Versioned Ensemble"]
    NI06 --> NI07["NI-07: Multi-Artifact Model Registry & Governance"]
    NI07 --> NI08["NI-08: Isolated Shadow Inference & BridgeV2"]
    NI08 --> NI09["NI-09: Power-Sized OOS & Walk-Forward Shadow Acceptance"]
    NI09 --> NI10["NI-10: Independent Security, Reliability & UI Audit"]
    NI10 --> NI11["NI-11: Separate Production-Eligibility Sign-Off Gate"]
```

---

## Detailed Phase-by-Phase Execution Plan

> *Note on Effort Estimates:* Engineering estimates below represent single senior ML systems engineer focus assuming uninterrupted isolated development and exclude wall-clock waiting time for multi-week live prospective shadow data accumulation in `NI-09`.

### PHASE NI-01 — Read-Only Architecture Audit *(COMPLETED IN THIS REPORT SET)*
- **Scope:** Strictly read-only forensic inspection of `D:\ant` and `D:\DualMind`, producing the 8 deliverables under `reports/neural_intelligence/`.
- **Dependencies:** None.
- **Required Changes:** Zero code, model, dependency, or database modifications.
- **Files Expected Affected:** `reports/neural_intelligence/NI01_*.md` (8 report files only).
- **Test Requirements:** Read-only metadata & Git status cleanliness verification.
- **Acceptance Gates:** All 8 audit reports complete, source-grounded, answering Questions 1–10 with strict status tags and exact verdict.
- **Effort Estimate:** Complete (`~1–2 days`).
- **Rollback Plan:** Delete untracked `reports/neural_intelligence/` folder if desired (`zero` repo mutations).

---

### PHASE NI-02 — Data Quality, Feature Parity & Leakage-Readiness Remediation *(MANDATORY BLOCKER BEFORE ANY TRAINING)*
- **Scope:** Eliminate every P0/P1 data, feature, label, split, and calibration-contract blocker audited in `NI01_DATA_AND_LEAKAGE_AUDIT.md`, and assemble clean, market-isolated multi-year historical candle `.parquet` datasets.
- **Dependencies:** Independent sign-off on Phase NI-01 findings & separate authorization for NI-02.
- **Required Changes:**
  1. Remove all `.bfill()` calls in `features/*`, `learning/dataset.py`, `learning/controller.py`, `learning/ledger.py`, `signals/fusion.py`; enforce warmup `NaN` masking + clean head drop.
  2. Enforce strict interval fidelity (`nse.py` / `bse.py` must NOT stamp `1d` bars as `"5m"`; `MarketStateService.on_candle` must preserve `is_closed`, `source_provider`, `source_interval`, `source_state`; `get_candles_snapshot` must fail closed instead of swapping `1m`/`5m` buffers).
  3. Unify feature engine contract (`v2.0.0`): fix `macd` vs `macd_line` split, align `volatility_ratio`, `bb_squeeze`, and `rvol_20` between batch/incremental/dataset, ban raw nominal price columns (`close`, `ema_*`, `atr_14`) from cross-symbol models in favor of dimensionless stationary ratios, separate session clocks per market (`IST` vs `NY/London` vs `UTC`), and replace hardcoded `beta_to_market=1.0` & static `spread_bps`.
  4. Standardize global label mapping `{0: SELL, 1: NEUTRAL, 2: BUY}` across `calibration_evaluator.py`, `canonical_outcome_resolver.py`, `dataset.py`, `ml_classifier.py`, and fix `forecast.py` 3-class simplex preservation.
  5. Fix `ChronologicalPartitionSplitter` & `learning/controller.py` / `orchestrator.py`: force `enforce_market_isolation=True`, exclude `QUOTEX` & `_OTC` from trading datasets, purge across BOTH `Train->Val` and `Val->Holdout`, remove `<50%` purge skip, replace Stage 7/8 naive 70/30 refit with true candidate evaluation, add uniqueness sample weighting, and add strict **Train-only feature scaler** artifact support.
  6. Fix `MarketRegimeDetector` so `TrendRegime.RANGING` (`ADX < 20`) is reachable, and remove hardcoded mock table in `learning/dualmind_impact_experiment.py` & fake `"isotonic"` label in `desktop/main_window.py:347`.
  7. Ingest/archive >=1–3 years of validated `is_closed=True` historical OHLCV bars per target market into immutable versioned `.parquet` stores (`data/learning/datasets/*.parquet`).
- **Expected Affected Files (if authorized):**
  - `features/price.py`, `trend.py`, `momentum.py`, `volatility.py`, `volume.py`, `structure.py`, `incremental.py`, `pipeline.py`, `contracts.py`
  - `data/market_state.py`, `data/ingestion/nse.py`, `data/ingestion/bse.py`
  - `analysis/regime.py`
  - `learning/dataset.py`, `trainer.py`, `controller.py`, `orchestrator.py`, `calibration_evaluator.py`, `canonical_outcome_resolver.py`, `ledger.py`, `dualmind_impact_experiment.py`
  - `signals/fusion.py`, `signals/forecast.py`, `models/ml_classifier.py`, `models/statistical.py`, `desktop/main_window.py`
- **Test Requirements:** New leakage detection suite (zero `.bfill()`, Val->Holdout purge gap tests), train/serve feature-parity suite (`rtol <= 1e-6`), class-index consistency suite, regime reachability test, Parquet builder deterministic hash suite.
- **Acceptance Gates:** 100% parity tests passing; zero `.bfill()` matches; `enforce_market_isolation=True` enforced globally; multi-market Parquet datasets built with >=`50,000` clean equity/FX bars per market; zero regressions in Phase 14 security/financial tests.
- **Effort Estimate:** `7–12 engineering days` (plus historical bar acquisition time).
- **Rollback Plan:** File backups + feature-flag schema version (`v1.0.0` vs `v2.0.0`); revert modified modules cleanly via git-free per-file backup restoration if NI-02 gate fails.

---

### PHASE NI-03 — Isolated Neural Experimentation Environment & Benchmark Harness
- **Scope:** Create an isolated offline experimentation environment (separate Python `3.11`/`3.12` venv outside `D:\ant\.venv`), verify RTX 3050 CUDA acceleration + CPU ONNX export compatibility on host Python `3.14.7`, and implement the reproducible Section 6 benchmarking harness (`train-only` scaler, `val-only` calibrator, paired bootstrap significance tests, strict isolated artifact directory).
- **Dependencies:** Phase NI-02 accepted.
- **Required Changes:** New isolated experiment runner package/directory (e.g. `research/neural_bench/`) & isolated `.venv_neural` config; zero edits to live JARVIS serving code or `D:\ant\.venv`.
- **Expected Affected Files:** New `research/neural_bench/` scripts, `requirements-neural-exp.txt` (separate from `pyproject.toml`), `learning/accuracy_evaluator.py` (calibrated accuracy hurdle config fix).
- **Test Requirements:** Synthetic causal-leakage traps (verify neural runner achieves near-chance on randomized labels & fails on future leak injection); deterministic seed reproducibility test on CPU/GPU; latency/memory profiler test.
- **Acceptance Gates:** Verified CUDA training + CPU ONNX/NumPy export working with `< 10 ms` CPU inference per sample; benchmark harness reproduces retrained LightGBM, XGBoost, and statistical baseline metrics over frozen NI-02 Parquet datasets.
- **Effort Estimate:** `3–5 engineering days`.
- **Rollback Plan:** Delete isolated `.venv_neural` and `research/neural_bench/` directory; zero impact on JARVIS runtime.

---

### PHASE NI-04 — Primary Candidate Benchmarking: ResMLP, Causal 1D TCN (& GRU Conditionally)
- **Scope:** Execute standardized purged walk-forward & untouched holdout benchmarks comparing ResMLP and Causal 1D TCN against LightGBM Champion, XGBoost, and baselines over Track A (NSE Equities), Track B (7-pair FX), and Track C (Crypto), plus GRU ONLY on tracks where clean contiguous fixed-cadence bar count >= `50,000`.
- **Dependencies:** Phases NI-02 and NI-03 accepted.
- **Required Changes:** Experimental training scripts & model definitions inside `research/neural_bench/` ONLY; store results exclusively in isolated benchmark logs (`reports/` / isolated experiment outputs).
- **Expected Affected Files:** `research/neural_bench/` only (`zero` changes to `models/`, `risk/`, `paper_trading/`, `bridge/`).
- **Test Requirements:** Future perturbation invariance test ($\partial \hat{y}_t / \partial x_{t+1} = 0$ for TCN & GRU), strict per-symbol sequence boundary check, out-of-sample holdout Lockbox 1 evaluation.
- **Acceptance Gates:** Complete comparative scorecards reporting LogLoss, Brier, ECE, Balanced Acc, Net Expectancy (`1.0x` and `1.5x` costs), Drawdown, Instrument/Regime splits, p95 CPU latency, and Stationary Block Bootstrap CIs; explicit advance/reject decision per architecture before NI-05.
- **Effort Estimate:** `5–8 engineering days`.
- **Rollback Plan:** Archive/discard experimental checkpoints; production JARVIS remains completely untouched.

---

### PHASE NI-05 — Denoising Autoencoder (DAE) & Conditional LSTM / Transformer Experiments
- **Scope:** Train and benchmark Compact Denoising Autoencoder (DAE) strictly as an OOD/regime-anomaly detector (`anomaly_score` gating) against synthetic data faults + high-drawdown volatility periods. Run Transformer-lite and LSTM benchmarks **ONLY** on tracks surpassing `>= 100,000` (Transformer) / `>= 50,000` (LSTM) clean contiguous bars where NI-04 shows sequence architectures justify further capacity.
- **Dependencies:** Phase NI-04 verdict justifying continued architecture exploration.
- **Required Changes:** Experimental models & synthetic corruption/drawdown evaluation harness inside `research/neural_bench/`.
- **Expected Affected Files:** `research/neural_bench/` only.
- **Test Requirements:** Corruption sensitivity test (10x spread spike, frozen stale bars, Gaussian feature corruption, cross-market price shift), false-positive rate during high-vol benign sessions, causal mask check if Transformer tested.
- **Acceptance Gates:** DAE improves anomaly/drawdown suppression F1 / net Sharpe without excessive false-positive signal starvation (`> 50%` valid signals dropped invalidates gate); any sequence model beats NI-04 ResMLP/TCN with statistically significant $\Delta \text{LogLoss}$ & acceptable CPU latency.
- **Effort Estimate:** `4–7 engineering days`.
- **Rollback Plan:** Discard uncompetitive architectures cleanly (zero core repo edits).

---

### PHASE NI-06 — Uncertainty Quantification, Calibration & Versioned Neural Ensemble Evaluation
- **Scope:** Evaluate Temperature/Isotonic validation calibration, 3–5 seed Deep Ensembles, Quantile regression (`q10, q50, q90`), and Split Conformal Prediction (`APS/RAPS`), plus static weighted & OOF meta-logistic LightGBM + Neural + Regime ensembles vs standalone best models.
- **Dependencies:** Validated base neural candidates from NI-04 / NI-05.
- **Required Changes:** Offline calibration/UQ/ensemble research modules; formal validation of `NO_TRADE` abstention curves (accuracy/expectancy vs abstention rate).
- **Expected Affected Files:** `research/neural_bench/`, draft spec for `models/ensemble.py` repair.
- **Test Requirements:** Reliability diagram monotonicity checks, empirical conformal coverage test ($P(y \in \mathcal{C}(x)) \ge 1 - \alpha - \epsilon$), abstention monotonicity under synthetic noise, ensemble vs single-model bootstrap differential test.
- **Acceptance Gates:** Statistically significant Brier/LogLoss reduction (`alpha <= 0.05` clustered bootstrap) AND ECE `<= 0.05` AND positive net expectancy over cost stress AND ensemble outperforms single LightGBM baseline without instability across folds.
- **Effort Estimate:** `4–6 engineering days`.
- **Rollback Plan:** Retain single calibrated LightGBM / ResMLP; drop ensemble/conformal complexity if empirical gain does not survive multiple-testing adjustment.

---

### PHASE NI-07 — Neural Model Registry, Integrity & Governance Hardening
- **Scope:** Implement production-grade multi-file neural bundle support (`ONNX` / pure NumPy weights + `scaler.json` + `calibrator.json` + `architecture_config.json` + mandatory full-bundle SHA-256) in `models/`, fix `EnsemblePredictorModel.load()`, unify governance lifecycle (`EXPERIMENTAL -> VALIDATED -> SHADOW -> APPROVED -> PRODUCTION-ELIGIBLE`), close `force=True` bypass and `FinalSignalDecision` lineage drop (`prediction_id`, `model_id`).
- **Dependencies:** Phase NI-06 quantitative proof of viable neural/ensemble value.
- **Required Changes:** Core changes inside `models/` and `learning/` and `signals/fusion.py` (`FinalSignalDecision`). Keep `RiskEngine`, `core/tokens.py`, and Quotex isolation rules strictly preserved/unweakened.
- **Expected Affected Files:** `models/base.py`, `models/ml_classifier.py`, `models/ensemble.py`, `models/registry.py`, new `models/neural.py`, `learning/controller.py`, `learning/orchestrator.py`, `learning/model_registry_governance.py`, `signals/fusion.py`.
- **Test Requirements:** Full unit, tamper/corrupted-hash, lineage token propagation, `force=True` rejection, and backward compatibility tests for LightGBM & baselines inside isolated storage.
- **Acceptance Gates:** 100% hash-tamper negative tests fail closed; `EnsemblePredictorModel.save/load` round-trips identically; `FinalSignalDecision` preserves `prediction_id` & `model_id` into signed `RiskApprovalToken`; existing regression suite `100%` green.
- **Effort Estimate:** `5–7 engineering days`.
- **Rollback Plan:** Maintain separate `NeuralModelAdapter` registered in `ModelRegistry` behind config flag `ENABLE_NEURAL_SHADOW=False`; clean module revert restores pure LightGBM registry.

---

### PHASE NI-08 — Shadow Inference Integration & Coordinated BridgeV2 (DualMind Advisory)
- **Scope:** Wire `NeuralShadowRunner` into live/paper data ingestion (Strictly Shadow Mode: zero influence on live decisions, risk tokens, or sizing), add isolated `data/learning/shadow/neural_predictions.jsonl` persistence, add read-only Shadow UI telemetry tab/badges (replacing fake `"isotonic"` label!), and optionally roll out synchronized `BridgeV2` schema extension (`extra="forbid"`) exposing read-only neural probabilities/uncertainty/anomaly context to DualMind.
- **Dependencies:** Phase NI-07 accepted.
- **Required Changes:** Non-blocking shadow runner, isolated shadow outcome resolver, desktop monitoring view, optional coordinated schema bump in `D:\ant\bridge\schemas.py` & `D:\DualMind\integrations\jarvis_schemas.py`.
- **Expected Affected Files:** New `learning/neural_shadow.py`, `signals/fusion.py` (hook only), `desktop/service_controller.py`, `desktop/main_window.py`, `bridge/schemas.py`, `D:\DualMind\integrations\jarvis_schemas.py`.
- **Test Requirements:** Shadow isolation negative tests (neural crash / timeout / extreme garbage output must have **0%** effect on `FinalSignalDecision`, `RiskEngine`, or `PaperOrder`), UI responsiveness test, `BridgeV2` schema fuzz & prompt-injection test.
- **Acceptance Gates:** Live/paper worker runs >= 24h isolated soak with neural shadow enabled, `< 10 ms` p95 neural overhead, `0` UI freezes, `0` unhandled exceptions, and `0` mutations to production ledgers.
- **Effort Estimate:** `4–6 engineering days`.
- **Rollback Plan:** Toggle `ENABLE_NEURAL_SHADOW=False` & disable `BridgeV2` neural field emission immediately.

---

### PHASE NI-09 — Prospective Power-Sized Walk-Forward & Shadow Acceptance Window
- **Scope:** Accumulate real prospective market observations in `SHADOW` mode over live/paper closed-candle feeds until the statistically powered sample-size requirement $N_{\text{req}}$ (`>= 100` obs AND `>= 60` calendar days minimum under `POL-GOV-2026-001`, inflated by measured autocorrelation $\text{DEFF}$ and multi-regime coverage) is achieved against the active LightGBM/heuristic baseline on identical timestamps.
- **Dependencies:** Phase NI-08 running stably in production/paper shadow.
- **Required Changes:** Monitoring & periodic automated comparison reports only — **zero model retraining or threshold tweaking during active evaluation window!**
- **Expected Affected Files:** Report outputs under `reports/` only.
- **Test Requirements:** Automated daily integrity & drift audit (`drift_governance.py`), post-resolution outcome pairing verification, missing/stale shadow bar reconciliation.
- **Acceptance Gates:** Statistically significant improvement over champion baseline (`delta Brier < 0` or `delta LogLoss < 0`, `p <= 0.05` clustered block bootstrap), `ECE <= 0.05`, positive realized shadow expectancy after costs across >=2 regimes, zero failed operational/drift checks.
- **Effort Estimate:** `3–5 engineering monitoring days` + **`>= 60` calendar days** prospective market elapsed time.
- **Rollback Plan:** Retire candidate (`lifecycle_status = RETIRED`) if shadow metrics underperform champion or fail stability gates.

---

### PHASE NI-10 — Independent Security, Reliability, Financial & UI Verification Audit
- **Scope:** Full independent pre-production gate audit prior to any human promotion request: failure injection (model file tampering, corrupted scaler, ONNX crash, OOM/timeout simulation, concurrent workers), full Phase 14 regression + new 16-category neural safety suite, DualMind advisory restriction audit, Quotex isolation verification, and UI truthfulness inspection.
- **Dependencies:** Phase NI-09 prospective acceptance passed.
- **Required Changes:** Defect remediation only if audit exposes edge failures.
- **Expected Affected Files:** Verification test suites + audit report (`NI10_PRE_PROMOTION_AUDIT.md`).
- **Test Requirements:** Full 16-category neural test matrix + complete JARVIS & DualMind regression + 24h isolated paper-trading soak with neural inference enabled.
- **Acceptance Gates:** Zero CRITICAL/HIGH open defects; 100% security, token, risk-boundary, Quotex quarantine, and financial accounting invariants verified; 24h soak clean.
- **Effort Estimate:** `4–6 engineering days`.
- **Rollback Plan:** Reject production eligibility (`NO-GO`); keep neural models confined to read-only shadow telemetry.

---

### PHASE NI-11 — Separate Human Approval Decision for Any Production Eligibility
- **Scope:** Formal human operator review and cryptographic promotion sign-off (`APPROVED -> PRODUCTION-ELIGIBLE`) using `ModelRegistryGovernance` (`human_approved=True`, named approver, immutable rollback hash recorded to active champion prior). Keeps `ENABLE_LIVE_TRADING=False` and `ENABLE_AUTONOMOUS_PAPER_TRADING=False` unless separately authorized by the user outside Neural Intelligence governance.
- **Dependencies:** Phase NI-10 signed off.
- **Required Changes:** Registry promotion record update (`is_production_ready=True` on exact audited bundle hash) with single-click instant rollback to prior verified champion.
- **Expected Affected Files:** `models_store/{model_id}/{version}/metadata.json`, `data/learning/model_registry_manifest.jsonl`, `data/learning/learning_controller_state.json`.
- **Test Requirements:** Post-activation smoke test + verified instant rollback test back to `previous_champion_id`.
- **Acceptance Gates:** Explicit written user authorization, SHA-256 verification match on startup, verified rollback path tested.
- **Effort Estimate:** `1–2 engineering days`.
- **Rollback Plan:** `AutonomousLearningOrchestrator.execute_rollback()` / setting `is_production_ready=False` immediately restores previous LightGBM champion or fail-closed heuristic safety mode.
