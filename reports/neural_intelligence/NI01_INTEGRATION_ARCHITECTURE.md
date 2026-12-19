# JARVIS Neural Integration, Governance, Shadow & Testing Architecture (NI-01)

**Report:** 6 of 8 (`NI01_INTEGRATION_ARCHITECTURE.md`)  
**Scope:** Directive Sections 3.G, 7, 8, 9, 10, 11, 12, and 13

---

## 1. Proposed System Integration Architecture (`VERIFIED` Boundaries)

```mermaid
flowchart LR
    DATA["Validated Closed Candles (MarketStateService v2 - Fixed Cadence)"] --> FEAT["Unified Versioned Feature Engine v2.0 (Zero .bfill, Strict Schema)"]
    FEAT -->|"Single Row x_t"| LGBM["Approved LightGBM Champion (ModelRegistry)"]
    FEAT -->|"Rolling Closed Sequence X[t-T+1:t]"| NEURAL["Neural Subsystem (ResMLP / 1D TCN + Train-Fitted Scaler + Calibrator)"]
    FEAT -->|"Scaled x_t"| DAE["Denoising Autoencoder (Anomaly & OOD Gate Only)"]

    NEURAL -->|"Immutable Output"| SHADOW["NeuralShadowRunner -> data/learning/shadow/ (Zero Trade Influence)"]
    DAE -->|"anomaly_score in [0,1]"| SHADOW

    LGBM -->|"Optional Validated Blend (Post NI-09/NI-11 Only)"| ENSEMBLE["Governed Calibration-First Ensemble (Versioned Policy)"]
    NEURAL -.->|"Gated Only When APPROVED"| ENSEMBLE
    DAE -->|"High Anomaly -> NO_TRADE Abstention"| UQ["Uncertainty & Conformal Abstention Gate"]
    ENSEMBLE --> UQ

    UQ -->|"FinalSignalDecision + prediction_id + model_id"| RISK["RiskEngine (risk/engine.py - Sole Authority)"]
    RISK -->|"Mints HMAC RiskApprovalToken (Blocks Quotex)"| EXEC["PaperTradingEngine / ForexPaperTradingEngine (Simulated Only)"]
    UQ -.->|"BridgeV2 GET Read-Only (extra='forbid')"| DUAL["DualMind Advisory (Critique Only - Never Approves Orders)"]
```

---

## 2. Governed Neural Ensemble Design (Directive Section 7)

The existing [`EnsemblePredictorModel`](file:///d:/ant/models/ensemble.py#L35-L272) suffers from a broken `load()` implementation (`sub_models = []` at `L251-L272`) and uncalibrated probability averaging. A neural-capable JARVIS ensemble must obey five strict engineering invariants:

1. **Calibration Before Combination:** Raw neural softmax logits and tree leaf margins live on incomparable probability scales. Each base predictor $m_k$ (`LightGBM`, `ResMLP`, `TCN`) MUST first pass its own **validation-fitted post-hoc calibrator** (`temperature` / `Platt` / `isotonic`) producing calibrated distribution $\hat{p}^{(k)} = [p_{\text{SELL}}, p_{\text{NEUTRAL}}, p_{\text{BUY}}]$ before ensembling.
2. **Candidate Combining Strategies (Evaluated in NI-06):**
   - *Versioned Static Weighted Average:* Fixed weights $w_k \ge 0, \sum w_k = 1$ tuned solely on walk-forward validation LogLoss and frozen in versioned `ensemble_policy.json` (zero online adaptive weight mutation!).
   - *Out-of-Fold Regularized Meta-Stacker:* $L_2$-regularized multinomial Logistic Regression fitted strictly on out-of-fold calibrated submodel probabilities + explicit regime one-hot indicators (`STRONG_BULL`, `RANGING`, `HIGH_VOL`, etc.), audited against a simple equal/Brier-weighted baseline to prevent stacker overfit.
   - *Regime-Conditioned Selection Policy:* Hard lookup table parameterized by corrected `MarketRegimeDetector` / `QuantitativeEngine` state (after fixing `TrendRegime.RANGING` unreachability in [`analysis/regime.py#L75-L89`](file:///d:/ant/analysis/regime.py#L75-L89)), e.g., widening minimum confidence margin or upweighting DAE/mean-reversion signals during `RANGING` vs trend/TCN during `STRONG_BULL`/`STRONG_BEAR`.
3. **Disagreement & Anomaly Gating:**
   - Retain variance-based / Jensen-Shannon divergence disagreement penalty across submodels (`JS(p_1..p_K)`), shifting excess probability mass into `NO_TRADE` ([`ensemble.py#L149-L169`](file:///d:/ant/models/ensemble.py#L149-L169)) when models conflict (`e.g., BUY` vs `SELL`).
   - Add DAE reconstruction-error gate: if `anomaly_score >= tau_ood` (calibrated on validation 99th percentile or feed-fault precision curve), downgrade output confidence or force `NO_TRADE` abstention (`OOD_REGIME_ANOMALY`), never altering `RiskEngine` limits.
4. **Prohibition on Autonomous Weight Mutation:** Ensemble weights, stacker coefficients, and regime policies are immutable versioned artifacts governed identically to single models (`EXPERIMENTAL -> VALIDATED -> SHADOW -> APPROVED`).

---

## 3. Confidence, Uncertainty & Abstention Contract (Directive Section 8)

Softmax outputs $\text{softmax}(z)$ are uncalibrated exponents of log-odds that routinely exceed `0.90` on out-of-distribution inputs; **JARVIS MUST NEVER equate softmax probability with confidence.**

### Proposed Contract: `NeuralPredictionContractV1`

| Field | Type | Semantics & Source |
| :--- | :--- | :--- |
| `directional_probabilities` | `[float, float, float]` | Calibrated `[p_sell, p_neutral, p_buy]`, finite, non-negative, sum `1.0` (`[0=SELL, 1=NEUTRAL, 2=BUY]`). |
| `expected_return` | `float` | Cost-adjusted median/mean predicted return `q50` over `prediction_horizon`, plus optional `(q10, q90)` quantile bounds. |
| `prediction_horizon` | `str` | Explicit cadence-matched horizon (`e.g., "15m"`, `"1h"`, `"1d"`), aligned with training label target. |
| `calibrated_confidence` | `float` | Calibrated `max(directional_probabilities)` AFTER validation-fitted calibration (never raw softmax, never heuristic composite score). |
| `predictive_uncertainty` | `dict[str, float]` | Decomposed `{total_entropy_norm, aleatoric_entropy, epistemic_mi}` (total entropy `H / ln(3)` + ensemble/MC mutual information). |
| `model_disagreement` | `float` | Inter-model / deep-ensemble variance or Jensen-Shannon divergence across ensemble members `[0.0, 1.0]`. |
| `market_regime` | `str` | Canonical corrected regime code (`CanonicalMarketRegime` / unified `MarketRegimeState`). |
| `anomaly_score` | `float` | Normalized DAE reconstruction percentile `[0.0, 1.0]` (`None` if no DAE attached). |
| `model_identity` | `str` | Registered `model_id` (plus ensemble constituent IDs if composite). |
| `model_version` | `str` | Immutable version + artifact SHA-256 prefix. |
| `feature_schema_version` | `str` | Exact schema tag (`e.g., "FEATURES-v2.0.0-FX"`), checked strictly (`strict=True`). |
| `data_provenance` | `dict[str, str]` | Source provider, feed state, native interval, last closed bar timestamp UTC, `is_historical_only`. |
| `prediction_timestamp` | `datetime` | UTC ISO-8601 inference emission timestamp (`>= data_cutoff_timestamp_utc`). |

### Uncertainty & Calibration Methodology

1. **Post-Hoc Probability Calibration:** Fit single-parameter Temperature Scaling on raw pre-softmax logits (or `IsotonicRegression`/Platt on small validated folds ONLY) strictly on held-out **Validation** folds (never on Train, never hardcoded magic numbers outside model artifacts like [`paper_trading/worker.py#L64`](file:///d:/ant/paper_trading/worker.py#L64)).
2. **Epistemic Uncertainty Estimation:**
   - **Deep Ensembles (Recommended Primary, $M=3..5$ seeds):** Train $M$ compact ResMLP/TCN members from distinct random initializations + mini-batch shuffles. Measure Mutual Information $\text{MI} = H(\bar{p}) - \frac{1}{M}\sum H(p^{(m)})$ and Jensen-Shannon divergence. Reliable, well-calibrated, zero sampling variance at runtime.
   - **Monte Carlo Dropout (Secondary Experimental Only):** $K=10..20$ stochastic forward passes only inside NI-06 offline research; avoid in live single-thread CPU loops unless benchmarked within `< 10 ms` latency budget.
   - **Quantile Regression (`q10, q50, q90`) & Split Conformal Prediction:** Train auxiliary quantile loss head for downside/upside range; calibrate Split Conformal Prediction (`APS` / `RAPS`) on held-out calibration slice to output a conformal prediction set $\mathcal{C}(x) \subseteq \{\text{SELL, NEUTRAL, BUY}\}$ with finite-sample marginal coverage guarantee $1 - \alpha$.
3. **Mandatory Abstention Policy (`NO_TRADE`):** Force `action = NO_TRADE` and set explicit `PredictionAbstentionReason` whenever ANY holds:
   - Missing/non-finite/non-closed feature input (`strict=True` contract failure);
   - `calibrated_confidence < min_confidence` OR top-2 margin `< min_margin`;
   - Normalized predictive entropy `> max_entropy_threshold`;
   - `model_disagreement > max_disagreement_threshold` OR Conformal set contains conflicting directional labels (`{BUY, SELL} <= C(x)`);
   - `anomaly_score > max_ood_threshold`;
   - Session closed / feed stale / quarantined (`QUOTEX` or `_OTC`).

---

## 4. Neural Model Registry & Governance Design (Directive Section 9)

### Extended Bundle Manifest & Integrity Rules

Unify [`models/registry.py`](file:///d:/ant/models/registry.py) and [`learning/model_registry_governance.py`](file:///d:/ant/learning/model_registry_governance.py) to persist multi-file deterministic neural bundles (`models_store/{model_id}/{version}/`):

| Artifact File | Role & Serialization Standard | Integrity & Compatibility Rules |
| :--- | :--- | :--- |
| `weights.onnx` (and optional `checkpoint.pt` in isolated training store) | Weights-only export (`safetensors` / ONNX / `state_dict`, **NO arbitrary `pickle`/`joblib` of custom neural classes**) | `sha256` hash recorded in `manifest.json` |
| `scaler.json` / `scaler_params.npz` | Train-fold fitted feature means/medians/IQRs/clipping bounds + ordered `feature_names` | Parameter dictionary (JSON/NPZ, non-executable!), `sha256` verified |
| `calibrator.json` | Post-hoc validation temperature `T` / piecewise monotonic knots | `sha256` verified |
| `architecture_config.json` | Layer dims, `lookback_bars`, causal padding mode, dropout rate, activation, `framework_version` | Validated by Pydantic `extra="forbid"` |
| `metadata.json` | Extended `ModelMetadata` (`model_id, architecture, version, artifact_hash, dataset_version, feature_schema_version, train_period, val_period, test_period, hyperparameters, framework_version, evaluation_metrics, calibration_metrics, hardware_requirements, approval_state, deployment_state, rollback_reference, is_production_ready`) | **Mandatory verification in `load()`:** Missing `artifact_hash` or any mismatched subfile hash MUST raise `SecurityError` — fixing the optional-hash bypass at [`models/ml_classifier.py#L445`](file:///d:/ant/models/ml_classifier.py#L445)! |

### Strict 5-Stage Lifecycle State Machine

$$\text{EXPERIMENTAL} \xrightarrow{\text{NI-04/05 Purged CV + Calibration}} \text{VALIDATED} \xrightarrow{\text{Bundle Lock + Read-Only Attach}} \text{SHADOW} \xrightarrow{\text{Power-Sized Shadow + Human Audit}} \text{APPROVED} \xrightarrow{\text{Explicit Activation Release}} \text{PRODUCTION-ELIGIBLE}$$

- **Hard Governance Rules:**
  1. Remove `or force` approval bypass at [`learning/controller.py#L1433`](file:///d:/ant/learning/controller.py#L1433).
  2. Fix [`learning/orchestrator.py#L874-L943`](file:///d:/ant/learning/orchestrator.py#L874-L943) so `grant_promotion_approval` writes cryptographically verified promotion state to persistent registry storage (`is_production_ready=True` only on explicit authorized sign-off; default remains `False`), never memory-only updates.
  3. Existing LightGBM fallback/fail-closed behavior remains untouched and active champion models cannot be auto-replaced.

---

## 5. Shadow Inference & Statistical Evaluation Pipeline (Directive Section 10)

```mermaid
flowchart TD
    CLOSED["Closed Validated Candle (MarketStateService)"] --> CHAMP["Existing Champion Path (Unaffected Execution Input)"]
    CLOSED --> SHADOW_RUN["NeuralShadowRunner (Async/Bounded CPU Thread, Timeout Guarded)"]
    SHADOW_RUN --> S_LOG["Isolated Shadow Store: data/learning/shadow/neural_predictions.jsonl (assert_isolated_storage_write)"]
    S_LOG -->|"Wait >= horizon_seconds (Zero Premature Labeling)"| RESOLVER["Outcome Resolver (True Market Close Price Only, Standardized 0=SELL/1=NEUTRAL/2=BUY)"]
    RESOLVER --> PAIRED["Paired Comparator (Identical Timestamps & Symbols vs LightGBM Champion)"]
    PAIRED --> REPORT["Walk-Forward & Power Gate Report (POL-GOV-2026-001 + Paired Bootstrap)"]
```

- **Isolation Guarantees:** `NeuralShadowRunner` catches all inference/timeout exceptions gracefully, records failures to shadow health metrics, NEVER modifies `FinalSignalDecision`, NEVER calls `RiskEngine`, NEVER alters quantities or stops, and skips test/mocked runs unless `assert_isolated_storage_write()` confirms an isolated storage root.
- **Statistical Power & Sample-Size Methodology (Zero Arbitrary Thresholds):**
  - Baseline floor: Inherit `POL-GOV-2026-001` minimums (`>= 100` resolved non-`QUOTEX` predictions over `>= 60` calendar days, [`paper_trading/evaluator.py#L28-L29`](file:///d:/ant/paper_trading/evaluator.py#L28-L29)) solely as an administrative lower bound.
  - **Statistical Sizing via Effective Sample Size ($N_{\text{eff}}$):** Because sequential `5m`/`15m`/`1h` market predictions exhibit strong serial & cross-sectional correlation (design effect $\text{DEFF} \approx 1 + 2\sum_{k=1}^{L}\rho_k$, routinely `3x–10x` across correlated symbols on overlapping horizons), minimum required observations $N_{\text{req}}$ MUST satisfy:
    $$N_{\text{req}} \ge \text{DEFF} \cdot \frac{(z_{1-\alpha/2} + z_{1-\beta})^2 \cdot \sigma^2_{\Delta}}{\Delta_{\min}^2}$$
    for one-sided/two-sided $\alpha = 0.05$, power $1-\beta = 0.80$, measured paired variance $\sigma^2_{\Delta}$ of daily cluster Brier / LogLoss differences, and Minimum Detectable Effect $\Delta_{\min}$ (e.g., $\Delta_{\text{Brier}} \ge 0.015$ or $\Delta_{\text{LogLoss}} \ge 0.025$), PLUS explicit minimum observation quotas across at least **2 distinct volatility/trend regimes** and all approved symbols in that track. If intraday cluster correlation inflates $\text{DEFF}$, longer wall-clock shadow duration (not artificial extra symbols on the same bar) is required.

---

## 6. Hardware, Runtime & DualMind Integration Blueprint (Directive Sections 3.G, 11 & 12)

### Performance & Framework Strategy (`VERIFIED` Environment Constraints)

| Phase / Runtime | Hardware & Environment | Rationale Based on Measured Specs |
| :--- | :--- | :--- |
| **NI-03..NI-06 Offline Research & Training** | Separate **Python `3.11` or `3.12` isolated virtualenv** using `PyTorch` + CUDA (`RTX 3050 Laptop GPU` `4096 MiB` VRAM, Driver `610.91`, CUDA `13.3`) + `onnx` / `onnxscript` | `D:\ant\.venv` runs `Python 3.14.7`, which lacks PyTorch/ONNX wheel ecosystem maturity and contains zero DL libraries today. Keeping experiments outside `.venv` preserves 100% of current production dependencies (`numpy 2.5.3`, `lightgbm 4.7.0`, `pyside6 6.12.0`). |
| **NI-08+ Shadow / Production Serving Target** | **CPU-first deterministic inference** on `AMD Ryzen 5 5600H` (`12` logical cores) via **ONNX Runtime** (single/bounded thread `intra_op_num_threads=2`) exported from isolated PyTorch models — OR pure NumPy matrix weights (`W, b`) for ResMLP/DAE (`0` extra native runtime dependency needed!) | Protects host RAM (`5.91 GB` free of `15.34 GB`), eliminates CUDA runtime init (`~1.5 GB` VRAM/RAM overhead & driver hiccups inside PySide6 desktop GUI), enforces determinism, and keeps per-bar ResMLP/TCN/DAE latency well under `1–5 ms`. Validate Python `3.14` `onnxruntime` wheel availability explicitly during NI-03 before committing runtime dependencies. |

### Hard Safety & Authority Boundaries

| Subsystem Action | Allowed for Neural Intelligence? | Authoritative Enforcement Mechanism |
| :--- | :---: | :--- |
| Emit calibrated `[SELL, NEUTRAL, BUY]` probabilities, expected return quantiles, uncertainty, anomaly score | **YES** | Registered read-only inside `models/registry.py` (`ModelMetadata`) |
| Trigger `NO_TRADE` abstention when entropy, disagreement, or DAE anomaly is high | **YES** (Safe Fail-Closed Only) | Inside `SignalFusionEngine` / `PredictionIntelligenceEngine` |
| Bypass `RiskEngine.evaluate_trade`, modify risk limits, or mint `RiskApprovalToken` | **NEVER (`PROHIBITED`)** | [`risk/engine.py`](file:///d:/ant/risk/engine.py), [`core/tokens.py`](file:///d:/ant/core/tokens.py) (plus fix `FinalSignalDecision` lineage drop in `signals/fusion.py:41-66` so `prediction_id` & `model_id` propagate honestly into tokens) |
| Submit orders, trigger paper fills without token, override drawdown/cooldown locks, or touch Quotex execution | **NEVER (`PROHIBITED`)** | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py), [`forex/paper/execution.py`](file:///d:/ant/forex/paper/execution.py), [`risk/engine.py#L234`](file:///d:/ant/risk/engine.py#L234) |
| Expose neural predictions & anomaly telemetry read-only to DualMind | **YES (via Coordinated `BridgeV2` Schema Only)** | Both [`D:/ant/bridge/schemas.py#L17`](file:///d:/ant/bridge/schemas.py#L17) and [`D:/DualMind/integrations/jarvis_schemas.py#L18`](file:///d:/DualMind/integrations/jarvis_schemas.py#L18) enforce `ConfigDict(extra="forbid")`. Add optional `NeuralAdvisorySummary` block ONLY via synchronized minor schema bump over loopback GET routes; [`JarvisCritiqueEvaluator`](file:///d:/ant/signals/critique_evaluator.py#L135-L156) keeps `trade_authorized=False` and `effective_action=original_action` unconditionally. |
| Automatically promote neural model or replace champion LightGBM | **NEVER (`PROHIBITED`)** | Explicit human gate in `POL-GOV-2026-001` after removing `force=True` bypass |

---

## 7. Sixteen-Category Isolated Testing Strategy (Directive Section 13)

Future authorization (`NI-02` onward) must run tests strictly inside `pytest` temporary directories validated by `assert_isolated_storage_write`, **zero writes to `data/ledger/`, `data/learning/`, or `models_store/`**:

| # | Test Category | Deterministic Acceptance Verification |
| :- | :--- | :--- |
| 1 | **Unit Tests** | Shape checks `(B, F)` & `(B, T, F)`, probability normalization `(N, 3)` sum `= 1.0`, unified `[0=SELL, 1=NEUTRAL, 2=BUY]` contract. |
| 2 | **Dataset Integrity** | Parquet schema match, NaN/Inf rejection, timestamp UTC uniqueness per `(symbol, interval)`, zero `QUOTEX`/`_OTC` intrusion in trading datasets. |
| 3 | **Leakage Tests** | Zero `.bfill()` verification, zero scaler fit on Val/Holdout (assert fitted mean/std equals Train slice only), structural causal perturbation test ($\Delta \hat{y}_t = 0$ when $x_{t+1..}$ mutated), gap between `[t_obs_max + horizon]` and `val_start`/`holdout_start`. |
| 4 | **Feature-Parity Tests** | Exact numeric agreement (`rtol <= 1e-6`) between batch historical pipeline and live inference row calculation for `v2.0.0` (eliminating `macd` vs `macd_line` & `bb_squeeze` drift). |
| 5 | **Walk-Forward Validation** | Purged `K`-fold runner determinism, per-fold scaler/calibrator isolation, unbiased fold aggregation. |
| 6 | **Out-of-Sample Validation** | Holdout lockbox isolation guard (hash mismatch / unapproved lockbox access fails test). |
| 7 | **Reproducibility** | Fixed random seed yields identical initial weights, training loss curve (CPU) and identical saved SHA-256 export on repeated builds. |
| 8 | **Artifact Integrity** | Corrupted `weights`/`scaler.json`/`calibrator.json` triggers hard load failure (`sha256_hash` never skipped!). |
| 9 | **Inference Consistency** | Single-row live inference vs batched offline dataframe evaluation matches within `1e-5` floating-point tolerance (`eval()` mode, zero dropout at inference). |
| 10 | **Uncertainty Calibration** | Validation-calibrated ECE `< raw softmax ECE`, high-entropy / high-disagreement / high-DAE inputs trigger `NO_TRADE` abstention deterministically. |
| 11 | **Regime Performance** | Per-regime slicing metrics run without unreachable states (`TrendRegime.RANGING` non-empty on sideways data). |
| 12 | **Drift Detection** | Synthetic covariate shift / scaled price corruption triggers DAE `anomaly_score >= tau` and `DriftGovernanceEngine` alerts. |
| 13 | **Failure & Recovery** | Missing neural artifact / timeout / corrupted scaler fails closed to `ml_pred = None` (`NO_TRADE` or existing approved fallback) without crashing worker or UI. |
| 14 | **Shadow Isolation** | Negative test verifying `NeuralShadowRunner` raises/blocks if pointed near live risk engine or if prediction results alter `RiskApprovalToken` or `PaperOrder`. |
| 15 | **Resource Consumption** | Inference latency benchmark (`p95 < 10 ms/bar`), host memory bound test, desktop responsiveness non-blocking assertion. |
| 16 | **Security & Input Validation** | `NaN`/`Inf`/`None`/missing-column/extreme-outlier (`1e9`) inputs rejected cleanly before entering neural forward pass; `extra="forbid"` DualMind bridge contracts remain rejection-safe against prompt/payload injection. |
