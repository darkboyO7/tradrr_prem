# JARVIS Neural Intelligence — NI-12 Independent Acceptance Audit
## Deliverable 2: Neural Model Correctness, Causality, Leakage & Parity Verification

**Directive:** `JARVIS-NI12-INDEPENDENT-ACCEPTANCE` (Section 2)  
**Mode:** Read-Only Independent Verification Script Execution (`Python 3.12.16` & `Python 3.14.7`)

---

## 1. Architectural Leakage, Causality & Statelessness Tests

Independent perturbation tests executed directly against source classes in [`models_torch.py`](file:///d:/ant_neural_research/experiments/models_torch.py):

| Architecture | Test Applied | Observed Max Discrepancy | Result |
| :--- | :--- | :---: | :---: |
| `CausalTCNNet` (`levels=3, kernel=3`) | Mutate sequence steps `t >= 20` by `+1000.0`; compare `forward_sequence_all_steps` at `t < 20` | `0.0e+00` | **PASS (Strictly Causal)** |
| `TransformerLiteNet` (`d=48, h=4, L=2`) | Mutate sequence steps `t >= 20` by `+1000.0` with `_causal_mask`; compare hidden encodings `t < 20` | `0.0e+00` | **PASS (Strictly Causal; Deferred per Data Gate)** |
| `SequenceRNNNet("GRU")` & `("LSTM")` | Perturb row `0` by `+500.0`; compare predictions on independent batch rows `1..3` | `0.0e+00` | **PASS (Stateless across Samples)** |
| `ResMLPNet` (`hidden=64, blocks=2`) | Deterministic tabular forward, LayerNorm + SiLU residuals, extreme `±8.0` bounded finite outputs | All finite (`no NaN/Inf`) | **PASS** |
| `DenoisingAutoencoderNet` (`24 -> 8 -> 24`) | Asymmetric noise injection strictly in train; deterministic clean `eval()` reconstruction `mse` | Finite & bounded | **PASS** |

*Note on Transformer Eligibility Decision:* Confirmed `DEFERRED` justification independently — non-overlapping 4h bars (`< 10,000` independent points on Crypto & FX, `90` calendar days on NSE 5m) and NI-04 sequence rankings (`Causal1DTCN`/`GRU`/`LSTM` failing to beat `XGBoost_V2` on FX) make Transformer capacity unjustified.

---

## 2. Independent Train-Only Preprocessing & Feature-Order Verification

Directly recomputed center/scale statistics from raw `TRAIN` rows of each Parquet corpus (`df[df["split"] == "TRAIN"]`) and compared against persisted JSON scalers (`D:\ant_neural_research\artifacts\prep_*.json`):

| Corpus | Train Rows Verified (`fit_sample_count`) | Manifest vs Preprocessor Feature Order Exact? | `max |center_err|` | `max |scale_err|` | Extremes `±8σ` Finite? |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `crypto_1h_h4` | `48,489` / `48,489` | Exact (`35` features) | `0.00e+00` | `0.00e+00` | Yes |
| `forex_1h_h4` | `72,418` / `72,418` | Exact (`32` features) | `0.00e+00` | `0.00e+00` | Yes |
| `nse_5m_h3` | `20,892` / `20,892` | Exact (`35` features) | `0.00e+00` | `0.00e+00` | Yes |

Confirms **zero validation/holdout/future statistics leaked into any normalizer**.

---

## 3. Registered Bundle Serialization Safety & Cross-Runtime Numerical Parity

Audited all `7` registered bundles inside `D:\ant_neural_research\artifacts\registered_neural_models\` (`NeuralModelRegistry.load_safe_predictor` enforces `allow_pickle=False`, zero `.pkl`/`.joblib`/`.pt` allowed, SHA-256 checked on every component):

| Bundle (`v1.0.0`) | NumPy Arch | Input Dim | ONNXRuntime vs PureNumPy Max Diff | Extreme `+8.0` Input Finite? |
| :--- | :---: | :---: | :---: | :---: |
| `ni_crypto_resmlp_1h` | `RESMLP` | `35` | `2.38e-07` | Yes |
| `ni_crypto_lstm_1h` | `LSTM` | `35` | `2.98e-07` | Yes |
| `ni_crypto_dae_1h` | `DAE` | `35` | `1.12e-06` | Yes |
| `ni_forex_resmlp_1h` | `RESMLP` | `32` | `1.79e-07` | Yes |
| `ni_forex_tcn_1h` | `CAUSAL_TCN` | `32` | `2.38e-07` | Yes |
| `ni_forex_dae_1h` | `DAE` | `32` | `1.13e-06` | Yes |
| `ni_nse_resmlp_5m` | `RESMLP` | `35` | `3.58e-07` | Yes |

Class mapping permutation integrity via `ClassMappingAdapter` between `v1_lgbm_sell_neutral_buy` (`{0:SELL, 1:NEUTRAL, 2:BUY}`), `v1_eval_buy_sell_hold` (`{0:BUY, 1:SELL, 2:HOLD}`), and `v2_neural_sell_neutral_buy` was independently verified exact (`np.allclose(..., atol=1e-12)`).

---

## 4. Latent Code Defect Identified During Section 2 / Section 4 Audit

- **Finding `NI12-DATA-01` (Low / Defensive Boundary Gap):** Inspecting [`features_v2.py`](file:///d:/ant/neural_intelligence/features_v2.py#L123-L141) showed `if st.last_timestamp_utc is not None and ts <= st.last_timestamp_utc:` evaluates `pd.NaT <= datetime` as `False`. When `FeaturePipelineV2.compute_batch(..., include_volume=False)` (e.g., Forex) receives a middle `pd.NaT` timestamp directly, it does not fail fast immediately inside `step()`. (When `include_volume=True`, `_market_session_key` raises on `NaT`, and runtime callers via [`shadow_runner._candles_to_frame`](file:///d:/ant/neural_intelligence/shadow_runner.py#L96-L97) raise `ValueError: Corrupted candle frame contains invalid/NaN timestamps` fail-closed before calling `FeaturePipelineV2`.)
- **Proposed Remediation (Post-Audit Fix):** Add explicit `if pd.isna(ts): raise ValueError(...)` inside `IncrementalFeatureV2Engine.step` (`features_v2.py:123`).

**Section 2 Finding:** **PASS (WITH MINOR `NI12-DATA-01` REMEDIATION NOTE)** — Architectures, train-only preprocessing, causality, class adapters, zero-pickle security, and ONNX/PyTorch/NumPy parity verified within `<= 1.13e-6`.
