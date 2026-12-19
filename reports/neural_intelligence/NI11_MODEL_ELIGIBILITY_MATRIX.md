# JARVIS Neural Intelligence — Phase NI-11 Deliverable 2
## Per-Model Eligibility & Governance Classification Matrix

**Phase ID:** `JARVIS-NI-11`  
**Registry Location (Isolated):** `D:\ant_neural_research\artifacts\registered_neural_models\`  
**Allowed Governance Labels (`Section 11.1`):**
`REJECTED` · `EXPERIMENTAL ONLY` · `SHADOW ONLY` · `VALIDATED BUT NOT APPROVED` · `APPROVED FOR SEPARATE REVIEW` · `PRODUCTION-ELIGIBLE SUBJECT TO EXPLICIT AUTHORIZATION`

---

## 1. Comprehensive Candidate Model Eligibility Matrix

| Candidate ID / Version | Architecture / Role | Track / Scope | Registry State (`deployment_state`) | Official NI-11 Classification | Governing Empirical Justification |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `ni_crypto_dae_1h` (`v1.0.0`) | `DenoisingAutoencoderNet(24, 8)` (Non-directional OOD/Fault Detector) | `crypto_1h_h4` | `SHADOW_ELIGIBLE` (`INACTIVE`) | **`APPROVED FOR SEPARATE REVIEW`** *(Auxiliary Anomaly Guard ONLY)* | Fault ROC-AUC `1.00000` (Shock) / `0.99979` (Freeze), `99.95–100%` Recall @ `tau_99`, `0.0%` `COMPRESSED` / `0.84%` `RANGING` FPR, `0.0163 ms` latency. Never generates directional trades. |
| `ni_forex_dae_1h` (`v1.0.0`) | `DenoisingAutoencoderNet(24, 8)` (Non-directional OOD/Fault Detector) | `forex_1h_h4` | `SHADOW_ELIGIBLE` (`INACTIVE`) | **`APPROVED FOR SEPARATE REVIEW`** *(Auxiliary Anomaly Guard ONLY)* | Fault ROC-AUC `1.00000` (`Shock` & `Freeze`), `100%` Recall @ `tau_99`, `1.57%` `RANGING` FPR, `1.56x` forward turbulence separation, `0.0158 ms` latency. Never generates directional trades. |
| `ni_crypto_lstm_1h` (`v1.0.0`) | `SequenceRNNNet("LSTM", 48)` + `PriorCalibrator` | `crypto_1h_h4` | `SHADOW_ELIGIBLE` (`INACTIVE`) | **`VALIDATED BUT NOT APPROVED`** *(Shadow Ensemble Partner)* | Beats `LightGBM_V2` (`LogLoss 1.07647 vs 1.08528, p=0.0025` in NI-04) and carries `27.35%` weight in top Crypto `ValWeighted_Ensemble` (`ECE 0.00570`). Requires longer non-overlapping sequence history & live shadow soak; negative standalone post-cost returns (`-9.78 bps`). |
| `ni_crypto_resmlp_1h` (`v1.0.0` + 3-seed DE) | `ResMLPNet(64, 2)` + `PriorCalibrator` | `crypto_1h_h4` | `SHADOW_ELIGIBLE` (`INACTIVE`) | **`SHADOW ONLY`** *(Calibration & Ensemble Partner)* | Contributes `18.45%` weight to Crypto `ValWeighted_Ensemble` (`4/5` WF fold wins vs LGBM); standalone walk-forward lags LGBM (`LL 1.05974 vs 1.05473`) with `-9.254 bps` net expectancy. |
| `ni_forex_resmlp_1h` (`v1.0.0`) & `ni_forex_tcn_1h` (`v1.0.0`) | `ResMLPNet(64, 2)` & `CausalTCNNet(32, 3)` | `forex_1h_h4` | `SHADOW_ELIGIBLE` (`INACTIVE`) | **`SHADOW ONLY`** *(Hybrid Ensemble & Stacker Partners)* | Together contribute `40.91%` FX `ValWeighted` weight enabling `p=0.0025` walk-forward `LogLoss`/`Brier` gain and `3.0x` lower `MCE` (`0.02143 vs 0.06365`); standalone sequence/MLP models do not surpass `XGBoost_V2` and lose `-2.27` to `-6.63 bps` post-cost. |
| `ni_nse_resmlp_5m` (`v1.0.0`) | `ResMLPNet(64, 2)` | `nse_5m_h3` | `SHADOW_ELIGIBLE` (`INACTIVE`) | **`EXPERIMENTAL ONLY`** *(Constrained by 90d Data Depth)* | Aids `SimpleAvg_Ensemble` on 2-week holdout (`p=0.0225`), yet `90.08`-day NSE corpus violates `>= 365`-day requirement (`INSUFFICIENT_CORPUS`) and wins only `1/4` WF folds (`p=0.8325`). Gather `1+` year intraday data first. |
| `CompactGRU` (`NI-04`) | `SequenceRNNNet("GRU", 48)` | `crypto_1h_h4`, `forex_1h_h4` | Research `.pt`/`.onnx` only | **`EXPERIMENTAL ONLY`** | Outperformed by `CompactLSTM` on Crypto (received `0.0` simplex weight) and by `XGBoost_V2` / `Causal1DTCN` on Forex. No justified added maintenance. |
| `TransformerLiteNet` (`NI-05`) | Causal Self-Attention (`d=48, h=4, L=2`) | Data-Gated Deferred | Not Registered (`DEFERRED`) | **`EXPERIMENTAL ONLY`** *(Deferred Per Data Gate)* | Unit causal mask `= 0.0` verified, but `N_eff < 10,000` independent 4h bars and inferior FX sequence performance block capacity escalation. |
| `VariationalAutoencoder (VAE)` | Generative Latent Autoencoder | Section 5.3 Policy | Never Built | **`REJECTED`** | Unjustified KL divergence overhead relative to verified deterministic DAE on 32–35 stationary features. |
| **Existing Production Models (`models_store/`)** | V1 `LightGBM` / Statistical Candidates | Existing JARVIS | Unchanged (`is_production_ready=False`) | **PRESERVED UNTOUCHED** | Zero modification, retraining, overwriting, or automatic champion promotion permitted or executed. |

---

## 2. Explicit Negative Summary (`0` Automatic Execution Authorizations)

No candidate model receives `PRODUCTION-ELIGIBLE SUBJECT TO EXPLICIT AUTHORIZATION` for directional trade generation (`BUY`/`SELL`) at this time due to failing Criterion `#9` (Economic net expectancy after realistic costs) and Criterion `#15` (Completed 24h continuous runtime shadow soak). Only the **non-directional DAE anomaly detectors** (`ni_crypto_dae_1h`, `ni_forex_dae_1h`) qualify for **`APPROVED FOR SEPARATE REVIEW`** strictly as read-only anomaly/OOD monitoring helpers.
