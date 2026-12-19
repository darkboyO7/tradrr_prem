# JARVIS Neural Intelligence — Phase NI-05 Report
## Transformer & Autoencoder Architecture Gate Evaluation

**Phase ID:** `JARVIS-NI-05`  
**Directive:** `JARVIS-NEURAL-INTELLIGENCE-NI02-NI11` (Section 5)  
**Environment:** `D:\ant_neural_research\environment\.venv_neural` (`Python 3.12.16`, `torch=2.15.0+cpu`, `onnxruntime=1.32.0`)  
**Status:** **PASS** *(Transformer DEFERRED per data gate; VAE REJECTED_INITIALLY per policy; Compact Denoising Autoencoder VERIFIED for OOD & anomaly gating only)*

---

## 1. Executive Summary

Phase NI-05 evaluated advanced neural architectures under strict data-sufficiency, causality, hardware, and false-positive discipline before allowing any candidate into Phase NI-06 ensemble experimentation:

1. **Temporal Transformer (`TransformerLiteNet`):** **DEFERRED** under the Section 5.1 eligibility gate. Although structural causal masking passes with exact zero future-token leakage (`max |diff| = 0.0` in `_verify_transformer_causal_mask_unit`), current non-overlapping sample counts (`~6,736` 4h bars on Crypto, `~4,333` 4h bars on Forex, `90.08` calendar days on NSE 5m) fall below the strict `N_eff >= 10,000` independent sequence budget, and NI-04 showed sequence architectures (`Causal1DTCN`, `CompactGRU`, `CompactLSTM`) did not outperform `XGBoost_V2` on Forex 1h.
2. **Variational Autoencoder (VAE):** **REJECTED_INITIALLY** per Section 5.3 policy. No independent hypothesis demonstrates generative latent sampling superiority over a symmetric bottleneck Denoising Autoencoder for 32–35-feature tabular OOD scoring.
3. **Compact Denoising Autoencoder (`DenoisingAutoencoderNet(hidden_dim=24, latent_dim=8, dropout=0.10)`):** **VERIFIED** on both `crypto_1h_h4` and `forex_1h_h4`. Trained strictly on non-`HIGH_VOLATILITY` training observations with validation-calibrated empirical thresholds (`tau_95`, `tau_99`), the DAE achieves `0.99979–1.00000` ROC-AUC (`99.95%–100.0%` recall at `tau_99`) on synthetic data-corruption faults (`Shock` channel spikes and `Freeze` flat-return/vol mismatch) while naturally concentrating `tau_95` market alerts on genuinely volatile regimes (`149.66 bps` vs `72.16 bps` forward move magnitude on Crypto; `14.29 bps` vs `9.18 bps` on Forex) and exporting to ONNX with `<= 1.25e-6` numerical discrepancy and `0.0158–0.0163 ms` CPU p50 latency.

> **Governance Rule:** Reconstruction error (`mse`, `score_val/ho`) is strictly an analytical anomaly and OOD safety indicator. It is **never** interpreted as a profitable directional trade opportunity and has zero order-execution authority.

---

## 2. Files Inspected and Executed (Zero Existing Source Modifications)

| Artifact / File | Role | Status |
| :--- | :--- | :--- |
| [`models_torch.py`](file:///d:/ant_neural_research/experiments/models_torch.py#L153-L205) | Defines `TransformerLiteNet` and `DenoisingAutoencoderNet` | Inspected / Isolated |
| [`ni05_run_advanced_experiments.py`](file:///d:/ant_neural_research/scripts/ni05_run_advanced_experiments.py) | Runs Section 5.1/5.2/5.3 gates, trains DAE, evaluates faults & regimes, exports ONNX & `.npz` scores | Executed (`exit code 0`) |
| [`ni05_advanced_results.json`](file:///d:/ant_neural_research/evaluations/ni05_advanced_results.json) | Complete machine-readable gate decisions and metrics | Generated |
| `D:\ant_neural_research\evaluations\ni05_dae_scores_crypto_1h_h4.npz` | Validation-calibrated DAE MSE and empirical CDF anomaly scores (`score_val`, `score_ho`) | Generated |
| `D:\ant_neural_research\evaluations\ni05_dae_scores_forex_1h_h4.npz` | Validation-calibrated DAE MSE and empirical CDF anomaly scores (`score_val`, `score_ho`) | Generated |
| [`experiments_ledger.jsonl`](file:///d:/ant_neural_research/experiments/experiments_ledger.jsonl#L10-L11) | Registered experiment lineage (`exp_dae_crypto_1h_h4_*`, `exp_dae_forex_1h_h4_*`) | Updated (Research Root Only) |

No files inside `D:\ant` runtime source (`models/`, `signals/`, `risk/`, `paper_trading/`, `models_store/`, `data/ledger/`) or `D:\ant\.venv` were modified.

---

## 3. Transformer & VAE Eligibility Gates (Sections 5.1 & 5.3)

### 3.1 Transformer Eligibility Gate Assessment (`TransformerLiteNet`)

| Criterion (Section 5.1) | Measured Evidence | Pass/Fail |
| :--- | :--- | :--- |
| Contiguous historical depth & independent `N_eff` | `crypto_1h_h4`: `N_eff = 4,798.6` (`~6,736` non-overlapping 4h bars); `forex_1h_h4`: `~4,333` non-overlapping 4h market timestamps; `nse_5m_h3`: `90.08` days (`< 365d` gate) | **FAIL (`< 10,000` independent bound)** |
| Research hypothesis beyond NI-04 TCN/GRU/LSTM | On `forex_1h_h4`, all three sequence architectures (`Causal1DTCN`, `CompactGRU`, `CompactLSTM`) failed to outperform `XGBoost_V2`; `CompactLSTM` already established sequence behavior on `crypto_1h_h4` | **FAIL (Hypothesis unsupported on FX; premature on Crypto)** |
| Architectural causality check | `TransformerLiteNet(in_features=32, d_model=48, nhead=4, num_layers=2)` verified against final-step perturbation: max hidden diff across prior steps `0..14` | **PASS (`0.0` leakage)** |
| Final Gate Decision | Preserve `TransformerLiteNet` causality unit test as dormant architectural baseline; do not train or promote | **DEFERRED** |

No synthetic bars or overlapping-window inflation were manufactured to force Transformer eligibility.

### 3.2 Variational Autoencoder (VAE) Policy Decision

| Criterion (Section 5.3) | Decision | Rationale |
| :--- | :--- | :--- |
| Variational Autoencoder (VAE) | **REJECTED_INITIALLY** | Feature vectors (`32–35` standardized stationary dims) already admit fast, deterministic reconstruction OOD scoring via a compact `24 → 8 → 24` bottleneck Denoising Autoencoder (`< 10s` train time, `~0.016 ms` inference). Prior-matching KL regularization adds calibration instability without a justified generative sampling requirement. |

---

## 4. Denoising Autoencoder (DAE) Evaluation (Section 5.2)

### 4.1 Governance & Leakage-Free Calibration Protocol

1. **Architecture:** `DenoisingAutoencoderNet(in_dim, hidden_dim=24, latent_dim=8, dropout=0.10)` using `SiLU` activations (`in_dim=35` for Crypto with exchange volume; `in_dim=32` for Forex without unverified tick volume).
2. **Scaling Provenance:** Reused exact NI-04 `TRAIN`-fitted `FeaturePreprocessorV2` (`prep_crypto_1h_h4.json`, `prep_forex_1h_h4.json`).
3. **Training Set Purity:** Trained for `18` epochs with additive Gaussian corruption (`noise_std=0.08`, MSE reconstruction objective against clean input `x`) strictly on `TRAIN` observations excluding `regime_v2 == "HIGH_VOLATILITY"` to avoid contaminating the normal-market manifold with tail crashes. Best weights selected on full `VALIDATION` MSE.
4. **Threshold Calibration:** Thresholds `tau_95` and `tau_99` (`95th` and `99th` percentiles of validation MSE) and normalized empirical CDF scores (`[0, 1]`) are computed **exclusively on `VALIDATION`**, then frozen before single-pass evaluation on untouched `HOLDOUT`.

### 4.2 Empirical Results Summary

| Metric | `crypto_1h_h4` (`exp_dae_crypto_1h_h4_20261210_170900_fd5043`) | `forex_1h_h4` (`exp_dae_forex_1h_h4_20261210_170910_adbab0`) |
| :--- | :--- | :--- |
| Dataset Manifest Hash | `7af4a1cbfdc75019` | `4e08fc9fa095bd34` |
| Validation `best_val_mse` | `0.096481` | `0.072072` |
| Calibrated `tau_95_val` / `tau_99_val` | `0.212254` / `0.359239` | `0.155987` / `0.260069` |
| Holdout `p95` / `p99` Flag Rate | `3.79%` / `1.08%` | `2.56%` / `0.30%` |
| Synthetic Channel Shock (`±6σ` on 3 dims) ROC-AUC | `1.00000` | `1.00000` |
| Synthetic Channel Shock Recall @ `tau_99` | `100.00%` | `100.00%` |
| Synthetic Return-Freeze Fault (`ret=0`, `vol=6.5σ`) ROC-AUC | `0.99979` | `1.00000` |
| Synthetic Return-Freeze Recall @ `tau_99` | `99.95%` | `100.00%` |
| Holdout `|fwd_return|` Mean (Flagged `>= tau_95` vs Normal `< tau_95`) | `149.66 bps` vs `72.16 bps` (`2.07x`) | `14.29 bps` vs `9.18 bps` (`1.56x`) |
| ONNX Parity Max Diff / CPU p50 Latency | `7.15e-7` / `0.0163 ms` | `1.25e-6` / `0.0158 ms` |
| Peak Process RSS / Train Wall Time | `589.4 MB` / `7.000 s` | `712.0 MB` / `9.462 s` |
| Artifact Hash (PyTorch SHA-256 / ONNX SHA-256) | `e0a5a10c...aa8f` / `9c092590...5285` | `e7423cd9...95f7` / `20ecb0a9...745e` |

### 4.3 Market Regime False-Positive & Anomaly Separation Analysis

To verify whether DAE anomalies reflect legitimate turbulent structure versus false calm-market alarms, holdout reconstruction MSE was audited per canonical `regime_v2` slice:

| Holdout Regime | `crypto_1h_h4` Count / Mean MSE / `p95` Flag Rate | `forex_1h_h4` Count / Mean MSE / `p95` Flag Rate |
| :--- | :--- | :--- |
| `COMPRESSED` | `1,003` / `0.05492` / **`0.00%`** | `54` / `0.10371` / `9.26%` *(low N=54 extreme squeeze)* |
| `RANGING` | `4,777` / `0.07827` / `0.84%` | `9,614` / `0.06252` / **`1.57%`** |
| `TRENDING_BULL` | `4,544` / `0.08812` / `3.21%` | `6,797` / `0.06394` / `2.80%` |
| `TRENDING_BEAR` | `5,719` / `0.10326` / `5.63%` | `7,679` / `0.06765` / `3.56%` |
| `HIGH_VOLATILITY` | `121` / **`0.44584`** / **`85.95%`** | `N < 5` (omitted from table) |

**Key Discrimination Findings:**
1. **Low False-Positive Burden in Quiet/Orderly Regimes:** Holdout `p95` alert rates remain below nominal `5%` (`3.79%` Crypto overall, `0.84%` in Crypto `RANGING`, `0.00%` in Crypto `COMPRESSED`, `1.57%` in FX `RANGING`), showing the `tau_95` calibration transfers cleanly without alarm fatigue.
2. **Clear Separation Between Pipeline Corruption and Turbulent Markets:** Mild/moderate real volatility shifts sit around `tau_95` (`mse ~ 0.15–0.45`, marking genuine turbulent episodes where realized absolute movement is `1.56x–2.07x` higher), whereas broken data pipelines (`Freeze` mismatch between flat momentum channels and `6.5σ` volatility, or `±6σ` scaling spikes) exceed `tau_99` with `99.95%–100.0%` detection recall and `>= 0.99979` ROC-AUC.
3. **Practical Fault vs. Rare-Regime Distinction:** In downstream NI-06/NI-08 governance:
   - `mse >= tau_99` AND extreme feature-contract violation flags an explicit **hard data-quality quarantine / abstention** (`ABSTAIN_ANOMALY_OOD`), whereas `tau_95 <= mse < tau_99` acts as an **advisory turbulence/caution modifier** reducing confidence or suppressing speculative entry unless ensemble agreement is exceptionally high.

---

## 5. Preservation, Isolation & NI-05 Gate Verdict

- **Storage & Source Isolation:** Verified. Every model bundle, ONNX binary, `.npz` score archive, JSON summary, and `experiments_ledger.jsonl` entry resides strictly inside `D:\ant_neural_research`.
- **Production Safety:** Verified. Zero changes to `D:\ant` models, configs, risk engine, paper ledgers, or live flags.

### Phase NI-05 Verdict: **PASS**
- **Transformer:** `DEFERRED` (honest data-sufficiency discipline + unit causality verified).
- **VAE:** `REJECTED_INITIALLY` (unsupported over simpler DAE).
- **DAE (`crypto_1h_h4`, `forex_1h_h4`):** `VERIFIED` and approved as an **auxiliary anomaly/OOD gating component** for Phase NI-06 ensemble, uncertainty, and abstention evaluation.
