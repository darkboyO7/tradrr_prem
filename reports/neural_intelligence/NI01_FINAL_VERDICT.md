# JARVIS Neural Intelligence — Phase NI-01 Final Verdict & Decisions

**Report:** 8 of 8 (`NI01_FINAL_VERDICT.md`)  
**Scope:** Directive Section 16 (Answers to Questions 1–10 & Formal Gate Decision)

---

## 1. Point-by-Point Verification Answers (Directive Section 16)

### 1. Is JARVIS currently ready to support neural experimentation?
**NO (`VERIFIED`).** Neither the software runtime nor the ML data/contract layer is ready for meaningful neural experiments today. Deep learning libraries (`torch`, `tensorflow`, `keras`, `onnxruntime`) are **`NOT PRESENT`** in `D:\ant\.venv` (`Python 3.14.7`), zero `.parquet` datasets exist under `data/learning/datasets/`, and current dataset/trainer pipelines violate foundational leakage, stationarity, and schema invariants. Once Phase NI-02 resolves data governance defects and Phase NI-03 creates an isolated `Python 3.11/3.12` experimentation environment, JARVIS's existing `BasePredictorModel` + `ModelRegistry` + `PaperTradingEvaluator` design can cleanly anchor offline neural benchmarks.

### 2. Which existing components can be reused?
- **Reusable With Minimal/No Modification (`VERIFIED`):**
  - Pre-trade risk & execution boundary: [`RiskEngine`](file:///d:/ant/risk/engine.py), [`core/tokens.py`](file:///d:/ant/core/tokens.py) (`RiskApprovalToken`, `TokenReplayCache`), [`PaperTradingEngine`](file:///d:/ant/paper_trading/engine.py), [`ForexPaperTradingEngine`](file:///d:/ant/forex/paper/execution.py), and Quotex execution quarantine ([`market_data/providers/quotex/provider.py`](file:///d:/ant/market_data/providers/quotex/provider.py)).
  - DualMind read-only HTTP GET bridge & prompt sanitization: [`bridge/router.py`](file:///d:/ant/bridge/router.py), [`bridge/security.py`](file:///d:/ant/bridge/security.py), [`signals/critique_evaluator.py`](file:///d:/ant/signals/critique_evaluator.py), [`D:/DualMind/intelligence/critique_engine.py`](file:///D:/DualMind/intelligence/critique_engine.py).
  - Higher-timeframe causal join: [`FeaturePipeline.merge_multi_timeframe_features`](file:///d:/ant/features/pipeline.py#L100-L166) (`asof` completed HTF merge).
  - Prospective paper evaluation & bootstrap math: [`PaperTradingEvaluator`](file:///d:/ant/paper_trading/evaluator.py#L32-L100) (`compute_ece`, `stationary_block_bootstrap`, `POL-GOV-2026-001` checks) and [`InstitutionalModelEvaluator`](file:///d:/ant/learning/accuracy_evaluator.py#L50-L100) (`calculate_wilson_confidence_interval`, `stationary_block_bootstrap_mean_ci`), plus `ForexCandleContractV1` and `ForexFeatureExtractor` ([`forex/prediction/features.py`](file:///d:/ant/forex/prediction/features.py)).
- **Reusable Only After Remediation (`VERIFIED`):**
  - [`BasePredictorModel`](file:///d:/ant/models/base.py), [`ModelRegistry`](file:///d:/ant/models/registry.py), [`EnsemblePredictorModel`](file:///d:/ant/models/ensemble.py) (broken `load()`), [`SignalFusionEngine`](file:///d:/ant/signals/fusion.py) (`FinalSignalDecision` lineage fix), `learning/dataset.py` + `trainer.py` + `controller.py` + `orchestrator.py` (data/purge/bypass fixes), and `analysis/regime.py` (`RANGING` unreachability fix).

### 3. Which architectures offer the best initial experimental candidates?
1. **Residual MLP (`ResMLP`):** Highest compatibility with engineered tabular + `asof` MTF features, supports joint 3-class calibrated classification + return quantile heads, sub-millisecond CPU inference, and robust deep-ensemble uncertainty on `10k–50k`-row post-NI-02 datasets.
2. **Causal 1D Temporal Convolutional Network (`1D TCN`):** Best sequential candidate once multi-year contiguous fixed-cadence bars (`>= 15k–50k` per market) exist; structurally guarantees zero future leakage when strictly left-padded, trains cleanly on RTX 3050 (`4 GiB` VRAM), and runs `< 1 ms` per bar on CPU/ONNX.
3. **Compact Denoising Autoencoder (`DAE`):** Adopted strictly as an out-of-distribution / regime-shift / data-fault `anomaly_score` gate (`NO_TRADE` abstention helper), never as a standalone directional signal.

### 4. Which architectures are unjustified or premature?
- **Transformer Networks:** **Rejected for initial experimentation / Deferred to NI-05+** ONLY if `>= 100,000` clean contiguous fixed-interval bars per market become available and ResMLP/TCN gains warrant testing compact `<=2`-block causal variants. On current `~8.6k`-sample / `26`-day corpora, self-attention carries extreme overfitting risk, complex non-uniform gap positional encoding issues, VRAM constraints, and desktop scan latency penalties.
- **LSTM & Variational Autoencoders (`VAE`):** **Deferred / Rejected initially.** LSTMs require large (`>= 50k–200k` clean contiguous bars) and underperform compact GRUs/TCNs in parameter/latency efficiency; VAEs introduce posterior collapse risk with zero demonstrated advantage over a compact DAE for low-dimensional (`~30`-feature) tabular anomaly gating. Compact **GRU** stays deferred behind TCN until NI-02 contiguous candle stores exist.

### 5. Are existing datasets sufficient?
**NO (`VERIFIED`).** On-disk `data/learning/datasets/` contains **`9` JSON manifests and `0` `.parquet` files**, with built manifests holding at most `8,581–8,859` mixed-market ledger observations spanning `~26` calendar days (`2026-10-07..2026-11-02`), heavily skewed (`64.8%` SELL vs `6.0%` BUY in `manifest_491A664D4E28`), pooled with `QUOTEX (32 rows)` and sparse `FOREX`/`CRYPTO`, and only `1` file in `data/historical_candles/`. Existing records are wholly insufficient for sequence or deep tabular neural generalization.

### 6. What leakage and validation defects must be resolved first?
Before ANY neural training (Phase NI-02):
1. Eliminate `.bfill()` warmup lookahead across 8 feature modules (`features/*`, `learning/dataset.py`, `controller.py`, `ledger.py`, `fusion.py`) and session-less cumulative VWAP ([`dataset.py#L606-L608`](file:///d:/ant/learning/dataset.py#L606-L608)).
2. Enforce `enforce_market_isolation=True` (fixing `False` overrides at `controller.py:1387`, `orchestrator.py:602`, `trainer.py:797`), filter `QUOTEX` / `_OTC` completely, and replace nominal raw prices (`close`, `ema_*`, `atr_14`) with stationarized ratios.
3. Align the 5 incompatible feature definitions (`macd` vs `macd_line`, `volatility_ratio`, `bb_squeeze`, `rvol_20`, market-specific session clocks) and mandate `strict=True` feature schemas (disallowing silent zero-fill in `LightGBMPredictor._prepare_features`).
4. Fix `NSEDataProvider` stamping `1d` bars as `"5m"` ([`nse.py#L579-L625`](file:///d:/ant/data/ingestion/nse.py#L579-L625)), `MarketStateService.on_candle` stripping `is_closed`/`source_interval`, and `get_candles_snapshot` silently substituting `1m`/`5m` buffers.
5. Unify label indices globally (`0=SELL, 1=NEUTRAL, 2=BUY`, fixing `calibration_evaluator.py:100` and `canonical_outcome_resolver.py:325-332`), add Val->Holdout horizon purging, remove the `<50%` purge skip ([`trainer.py#L405-L406`](file:///d:/ant/learning/trainer.py#L405-L406)) and `_enrich_with_walk_forward_candles` length mismatch, and add **Train-only feature scalers** + **Val-only post-hoc calibrators**.
6. Close governance/lineage defects: `force=True` bypass (`controller.py:1433`), optional `sha256_hash` check (`ml_classifier.py:445`), unpurged Stage 7/8 refit (`orchestrator.py:675-693`), in-memory-only human promotion (`orchestrator.py:874`), and `FinalSignalDecision` dropping `prediction_id`/`model_id` prior to token signing (`risk/engine.py:660`).

### 7. What hardware and framework constraints exist?
- **Hardware (`VERIFIED`):** `AMD Ryzen 5 5600H` (`12` logical threads), `15.34 GB` RAM (`5.91 GB` free at sample time), `NVIDIA GeForce RTX 3050 Laptop GPU` (`4096 MiB` VRAM, Driver `610.91`, CUDA `13.3`). Cannot hold large Transformers or eager-load the `2.20 GB` `pending_predictions.jsonl`.
- **Framework/Runtime (`VERIFIED`):** Production runs on `Python 3.14.7` (`numpy 2.5.3`, `pandas 3.0.6`, `lightgbm 4.7.0`, `xgboost 3.4.1`, `pyside6 6.12.0`), with **zero DL packages installed** (`mlflow` listed in `pyproject.toml:52` is also absent). Research training (NI-03..NI-06) must use a dedicated **Python `3.11`/`3.12` isolated virtualenv**, exporting compact CPU-first artifacts (`ONNX` / pure NumPy weights) capped at `< 10 ms/bar` latency to protect desktop UI responsiveness.

### 8. How should neural models integrate without disrupting current ML?
Via a strictly decoupled adapter (`NeuralModelAdapter` inside `models/registry.py`) emitting `NeuralPredictionContractV1` (standard `[0=SELL, 1=NEUTRAL, 2=BUY]` calibrated probabilities + decomposition of epistemic/aleatoric uncertainty + DAE anomaly score). Initial deployment (NI-08) runs strictly in isolated **Shadow Mode** (`NeuralShadowRunner`, zero signal/order/risk impact), with `RiskEngine`, `core/tokens.py`, `PaperTradingEngine`, `ForexPaperTradingEngine`, Quotex quarantine, and DualMind advisory-only enforcement (`extra="forbid"` coordinated `BridgeV2` schema) remaining untouched gatekeepers.

### 9. How will improvement be demonstrated statistically?
By beating retrained LightGBM & statistical baselines over **identical frozen out-of-sample & prospective shadow samples** (tracked separately per market track, minimum `>= 100` observations and `>= 60` calendar days scaled upward by measured autocorrelation Design Effect $\text{DEFF}$ and multi-regime coverage):
- **Primary scoring rules:** Strictly lower Multiclass LogLoss and Brier Score at $\alpha \le 0.05$ under clustered **Stationary Block Bootstrap** (preserving cross-asset & serial correlation) with `ECE <= 0.05`.
- **Economic & robustness hurdles:** Strictly positive net expectancy after `1.0x` and `1.5x` transaction/spread costs, lower or non-worse max drawdown, positive Sharpe/Sortino, no single-instrument reliance, no class collapse (Macro-F1/Balanced Accuracy validated), and stability across >=2 market regimes.

### 10. What is the safest implementation sequence?
Strictly follow the 11-phase gated sequence in [**`NI01_IMPLEMENTATION_ROADMAP.md`**](file:///d:/ant/reports/neural_intelligence/NI01_IMPLEMENTATION_ROADMAP.md):
`NI-01 (Read-Only Audit)` -> **`NI-02 (Data/Feature/Leakage/Contract Remediation — FIRST CODING STEP)`** -> `NI-03 (Isolated Neural Env & Bench Harness)` -> `NI-04 (ResMLP & 1D TCN Bench)` -> `NI-05 (DAE Anomaly & Conditional Sequence)` -> `NI-06 (Calibration, UQ & Ensemble)` -> `NI-07 (Registry/SHA-256/Governance Hardening)` -> `NI-08 (Shadow Inference + BridgeV2)` -> `NI-09 (>=60-Day Power-Sized Shadow Proof)` -> `NI-10 (Independent Security/24h Soak Audit)` -> `NI-11 (Explicit Human Sign-Off)`.

---

## 2. Formal Phase NI-01 Decision

> ### **FINAL VERDICT: `READY AFTER DATA GOVERNANCE REMEDIATION`**

**Justification Summary:**
- JARVIS is **NOT** blocked by fundamental architectural incompatibility (`BasePredictorModel`, `ModelRegistry`, `RiskEngine`, `core/tokens.py`, `PaperTradingEvaluator`, and DualMind's `BridgeBaseModel` provide strong modular foundations — hence not `NOT READY — ARCHITECTURAL BLOCKERS` — and complete direct codebase + dataset inspection leaves zero lack of evidence — hence not `INSUFFICIENT EVIDENCE`).
- However, launching neural experiments directly on JARVIS's current ledger, `enforce_market_isolation=False` trainers, `.bfill()` feature pipelines, `macd` vs `macd_line` skew, inverted calibration class indices, missing train-only scalers, and `8.6k`-row/26-day un-persisted manifests would guarantee false discoveries and silent runtime skew (`NOT` `READY FOR EXPERIMENTAL DESIGN`).
- Authorizing **Phase NI-02 (Data Governance & Feature/Split Remediation)** first establishes trustworthy, stationarized, leakage-free `.parquet` benchmarks on which Phase NI-03/04 ResMLP, 1D TCN, and DAE experiments can generate valid scientific evidence.

---

## 3. NI-01 Preservation & Compliance Attestation

- Zero files in `D:\ant` or `D:\DualMind` outside `D:\ant\reports\neural_intelligence\` were created or modified.
- Zero packages were installed or upgraded; no models were trained; no database schemas, ledgers, configs, or `D:\jweb` paths were modified or accessed.
- `ENABLE_AUTONOMOUS_PAPER_TRADING=False` and `ENABLE_LIVE_TRADING=False` remain untouched.
- **Phase NI-01 stops here**, delivering the 8 forensic audit reports for independent review and separate authorization before any NI-02 implementation begins.
