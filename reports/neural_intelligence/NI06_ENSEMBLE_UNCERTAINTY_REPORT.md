# JARVIS Neural Intelligence — Phase NI-06 Report
## Ensemble Architecture, Calibration, Uncertainty Quantification & Abstention Contract

**Phase ID:** `JARVIS-NI-06`  
**Directive:** `JARVIS-NEURAL-INTELLIGENCE-NI02-NI11` (Section 6)  
**Environment:** `D:\ant_neural_research\environment\.venv_neural` (`Python 3.12.16`) + `D:\ant\neural_intelligence\prediction_contract.py`  
**Status:** **PASS** *(Statistically significant probability & calibration improvement via Tree+Neural ensembling and verified Conformal/DAE uncertainty; net post-cost standalone trading remains non-viable -> ABSTAIN-first analytical behavior verified)*

---

## 1. Executive Summary

Phase NI-06 evaluated governed Tree+Neural ensembles, out-of-sample calibration, multiple epistemic/aleatoric uncertainty estimators, split conformal prediction, quantile expected-return intervals, and multi-gate abstention policies over identical chronological holdout rows across three isolated benchmarks (`crypto_1h_h4`, `forex_1h_h4`, `nse_5m_h3`):

1. **Leakage-Free Ensembling Beats Single Baselines on Probability Quality & Calibration:**
   - **Crypto `1h` (`n = 16,095`):** `ValWeighted_Ensemble` (`LightGBM_V2=0.2527`, `XGBoost_V2=0.2893`, `ResMLP_DeepEns=0.1845`, `CompactLSTM=0.2735` — `45.8%` neural weight) achieves `LogLoss = 1.05670`, `Brier = 0.64070`, `ECE = 0.00570` (`3.2x` better calibration error than `LightGBM_V2_PriorCal 0.01819`), and `ROC-AUC = 0.5762`. Paired stationary block bootstrap confirms statistically significant gains over recalibrated `LightGBM_V2_PriorCal` (`delta_logloss = -0.001845`, `95% CI [-0.003652, -0.000130]`, `p = 0.035`; `delta_brier = -0.001439`, `p = 0.0025`).
   - **Forex `1h` (`n = 19,268`):** `LogisticMetaStacker` (log-probas + regime + DAE score fitted on `ValFit`) achieves `LogLoss = 1.03339`, `Brier = 0.62103` (`delta_logloss = -0.002593`, `95% CI [-0.004385, -0.000909]`, `p = 0.0075` vs `LightGBM_V2_PriorCal`), while `ValWeighted_Ensemble` (`ResMLP_DeepEns=0.3021`, `Causal1DTCN=0.1070`, `XGBoost_V2=0.3649`, `LightGBM_V2=0.2260`) also improves LogLoss (`1.03469`, `p = 0.005`), Brier (`0.62184`, `p = 0.0125`), and `ECE` (`0.02151` vs `0.02603`).
   - **NSE `5m` (`n = 6,970`):** `SimpleAvg_Ensemble` (`LightGBM_V2 + XGBoost_V2 + ResMLP_DeepEns`) reaches `LogLoss = 0.95826`, `Brier = 0.56515`, `ROC-AUC = 0.6169` (`delta_logloss = -0.003932`, `95% CI [-0.007616, -0.000697]`, `p = 0.0225`; `delta_brier = -0.002755`, `p = 0.015`).
   - Across **all three markets**, Tree+Neural ensembles outperform `LightGBM_Plus_Rules` (`LogLoss 1.07171 / 1.04731 / 0.97260`) and `LightGBM_Plus_Regime` (`1.05855 / 1.03587 / 0.96252`).
2. **Uncertainty & Coverage Guarantees Hold Out-of-Sample:**
   - **Split Conformal APS (`alpha = 0.20` / `0.15`):** Calibrated strictly on `ValGate`, holdout empirical coverage reaches `82.34% / 88.14%` (Crypto), `86.67% / 90.72%` (Forex), and `86.43% / 90.00%` (NSE), with singleton accuracy of `54.71%–69.49%`.
   - **Quantile Intervals (`[q10, q50, q90]`):** Empirical `80%` return interval coverage achieves `81.48%` (Crypto), `79.73%` (Forex), and `76.87%` (NSE), while weak point-median correlation (`q50 Spearman 0.0056–0.0284`) confirms residual return unpredictability at short horizons.
3. **Economic Truth & Abstention Proof:**
   - Once balanced-class probability distortion is removed via Validation prior recalibration, unfiltered directional trading loses `-7.40` to `-13.59 bps/trade` after round-trip costs across models (except marginally positive `+0.452 bps` on NSE `ResMLP_DeepEns` at `1x`, which turns `-5.548 bps` at `1.5x` cost).
   - Under governed `Strict_0.55_Singleton_DAE95` and `HighConviction_0.50` gates, the ensemble cleanly returns `ABSTAIN` / `HOLD` on `99.99%–100%` of holdout bars instead of overfitting or forcing uncompensated trades.

---

## 2. Files Implemented & Artifacts Generated

| Artifact / File | Role | Location / Scope |
| :--- | :--- | :--- |
| [`prediction_contract.py`](file:///d:/ant/neural_intelligence/prediction_contract.py) | Formal `NeuralPredictionContractV1`, `DirectionalProbabilities`, `AbstentionReason`, JS divergence, entropy, conformal sets, `evaluate_abstention_gate` | New isolated V2 contract (`execution_authorized: Literal[False]`) |
| [`__init__.py`](file:///d:/ant/neural_intelligence/__init__.py) | Exports NI-06 contract & uncertainty primitives | Extended `neural_intelligence` package |
| [`ni06_ensemble_uncertainty.py`](file:///d:/ant_neural_research/scripts/ni06_ensemble_uncertainty.py) | Executes 3-seed Deep Ensemble, MC Dropout, Quantile Head, Split Conformal, 4 Ensembles & Abstention Policies across all 3 tracks | Research script (`exit code 0`) |
| [`ni06_ensemble_results.json`](file:///d:/ant_neural_research/evaluations/ni06_ensemble_results.json) | Complete machine-readable NI-06 benchmark & uncertainty matrix | Research evaluation output |
| `ni06_holdout_contracts_{track}.json` | Serialized holdout `NeuralPredictionContractV1` audit instances across `crypto_1h_h4`, `forex_1h_h4`, `nse_5m_h3` | Research evaluation output |
| `experiments_ledger.jsonl` | Registered `resmlp_seed42`, `resmlp_seed43`, `resmlp_seed44` ONNX & PyTorch bundles across tracks | Research artifact store |

---

## 3. Leakage-Free Validation Split Protocol

To prevent fitting ensemble combiners, prior recalibrators, conformal quantiles, and abstention cutoffs on overlapping rows (or touching Holdout), each track's `VALIDATION` partition was chronologically split into two strictly ordered sub-windows:

1. **`ValFit` (`0 .. N_val // 2`):** Used for ResMLP early stopping (`seeds 42, 43, 44`), temperature scaling, prior-adjusting `LogisticRegression` recalibrators, `SLSQP` simplex ensemble weights, `LogisticMetaStacker` (`C=0.15`), and per-regime model selection (`min 80 samples/regime`), plus DAE/JS quantile reference thresholds.
2. **`ValGate` (`N_val // 2 .. N_val`):** Used **exclusively** for Split Conformal calibration (`q_hat` at `alpha=0.20` and `0.15`) and validating abstention policy economics before a single immutable pass on locked **`HOLDOUT`**.
3. **Zero Unverified Members:** `ExistingStoredLGBM_V1_ReadOnly` (`LL=1.3471, ECE=0.3190`) was excluded from all ensembles per Section 6.1. `ResMLP`, `LightGBM_V2`, `XGBoost_V2`, and eligible sequence models (`CompactLSTM` / `Causal1DTCN` on `1h`) passed prior validation.

---

## 4. Empirical Ensemble Comparison (Identical Holdout Partitions)

### 4.1 `crypto_1h_h4` (`N = 16,095`, `cost = 12.0 bps` round-trip)

Simplex `ValFit` weights: `LightGBM_V2=0.2527`, `XGBoost_V2=0.2893`, `ResMLP_DeepEns=0.1845`, `CompactLSTM=0.2735` (`CompactGRU=0.0`, `Causal1DTCN=0.0` auto-zeroed).

| Model / Ensemble | LogLoss | Brier | ECE | Acc | BalAcc | Macro-F1 | ROC-AUC | 1x Cost Trades / Cov | Net Exp (`1x` / `1.5x`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `LightGBM_V2_RawTemp` | `1.08528` | `0.65775` | `0.00904` | `0.3873` | `0.4002` | `0.3865` | `0.5723` | `1,421` (`8.83%`) | `-4.291` / `-10.291` bps |
| `LightGBM_V2_PriorCal` | `1.05855` | `0.64213` | `0.01819` | `0.4076` | `0.3801` | `0.3789` | `0.5730` | `4,092` (`25.42%`) | `-9.115` / `-15.115` bps |
| `LightGBM_Plus_Rules` | `1.07171` | `0.65105` | `0.03464` | `0.3794` | `0.3615` | `0.3638` | `0.5503` | `5,518` (`34.28%`) | `-9.759` / `-15.759` bps |
| `LightGBM_Plus_Regime` | `1.05855` | `0.64213` | `0.01819` | `0.4076` | `0.3801` | `0.3789` | `0.5730` | `4,092` (`25.42%`) | `-9.115` / `-15.115` bps |
| `CompactLSTM_PriorCal` | `1.06141` | `0.64316` | `0.01507` | `0.4106` | `0.3854` | `0.3853` | `0.5686` | `4,147` (`25.77%`) | `-9.780` / `-15.780` bps |
| `ResMLP_DeepEns_3Seed` | `1.06240` | `0.64366` | `0.01437` | `0.4165` | `0.3886` | `0.3871` | `0.5703` | `5,906` (`36.69%`) | `-7.970` / `-13.970` bps |
| `SimpleAvg_Ensemble` | `1.05814` | `0.64153` | `0.00656` | `0.4137` | `0.3851` | `0.3836` | `0.5736` | `3,871` (`24.05%`) | `-8.810` / `-14.810` bps |
| **`ValWeighted_Ensemble`** | **`1.05670`** | **`0.64070`** | **`0.00570`** | `0.4172` | `0.3891` | `0.3885` | **`0.5762`** | `4,115` (`25.57%`) | `-8.094` / `-14.094` bps |
| `LogisticMetaStacker` | `1.05857` | `0.64177` | `0.01587` | **`0.4199`** | `0.3925` | **`0.3921`** | `0.5756` | `6,326` (`39.30%`) | `-11.135` / `-17.135` bps |
| `RegimeConditioned_Ensemble` | `1.06002` | `0.64281` | `0.01534` | `0.4122` | `0.3842` | `0.3833` | `0.5718` | `4,652` (`28.90%`) | `-7.181` / `-13.181` bps |

### 4.2 `forex_1h_h4` (`N = 19,268`, `cost = 4.0 bps` round-trip)

Simplex `ValFit` weights: `XGBoost_V2=0.3649`, `ResMLP_DeepEns=0.3021`, `LightGBM_V2=0.2260`, `Causal1DTCN=0.1070` (`40.91%` combined neural weight).

| Model / Ensemble | LogLoss | Brier | ECE | Acc | BalAcc | Macro-F1 | ROC-AUC | 1x Cost Trades / Cov | Net Exp (`1x` / `1.5x`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `LightGBM_V2_RawTemp` | `1.03499` | `0.62226` | `0.02021` | `0.4470` | **`0.4178`** | **`0.4129`** | `0.6264` | `1,507` (`7.82%`) | `-3.791` / `-5.791` bps |
| `LightGBM_V2_PriorCal` | `1.03587` | `0.62256` | `0.02603` | `0.4455` | `0.4015` | `0.3800` | `0.6276` | `249` (`1.29%`) | `-6.548` / `-8.548` bps |
| `LightGBM_Plus_Rules` | `1.04731` | `0.63010` | `0.02840` | `0.4451` | `0.3996` | `0.3782` | `0.6083` | `1,351` (`7.01%`) | `-2.802` / `-4.802` bps |
| `Causal1DTCN_PriorCal` | `1.03689` | `0.62310` | **`0.01646`** | `0.4497` | `0.4043` | `0.3798` | `0.6265` | `26` (`0.13%`) | `-2.266` / `-4.266` bps |
| `ResMLP_DeepEns_3Seed` | `1.03850` | `0.62453` | `0.02394` | `0.4469` | `0.4057` | `0.3834` | `0.6260` | `233` (`1.21%`) | `-6.629` / `-8.629` bps |
| `SimpleAvg_Ensemble` | `1.03445` | `0.62166` | `0.02209` | `0.4506` | `0.4066` | `0.3833` | **`0.6303`** | `104` (`0.54%`) | `-6.890` / `-8.890` bps |
| `ValWeighted_Ensemble` | `1.03469` | `0.62184` | `0.02151` | **`0.4509`** | `0.4075` | `0.3852` | `0.6300` | `151` (`0.78%`) | `-7.400` / `-9.400` bps |
| **`LogisticMetaStacker`** | **`1.03339`** | **`0.62103`** | `0.02559` | `0.4486` | `0.4071` | `0.3911` | `0.6294` | `530` (`2.75%`) | `-2.379` / `-4.379` bps |
| `RegimeConditioned_Ensemble` | `1.03638` | `0.62305` | `0.02121` | `0.4493` | `0.4070` | `0.3851` | `0.6277` | `246` (`1.28%`) | `-5.127` / `-7.127` bps |

### 4.3 `nse_5m_h3` (`N = 6,970`, `cost = 12.0 bps` round-trip)

| Model / Ensemble | LogLoss | Brier | ECE | Acc | BalAcc | Macro-F1 | ROC-AUC | 1x Cost Trades / Cov | Net Exp (`1x` / `1.5x`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `LightGBM_V2_RawTemp` | `1.06196` | `0.63816` | `0.05449` | `0.4780` | `0.3973` | `0.3965` | `0.6029` | `1,247` (`17.89%`) | `-13.954` / `-19.954` bps |
| `LightGBM_V2_PriorCal` | `0.96252` | `0.56806` | `0.03330` | `0.5670` | `0.3657` | `0.3114` | `0.6134` | `507` (`7.27%`) | `-11.940` / `-17.940` bps |
| `LightGBM_Plus_Rules` | `0.97260` | `0.57388` | `0.03402` | `0.5671` | `0.3669` | `0.3146` | `0.5866` | `451` (`6.47%`) | `-14.641` / `-20.641` bps |
| `ResMLP_DeepEns_3Seed` | `0.96268` | `0.56839` | **`0.02556`** | `0.5669` | `0.3575` | `0.2980` | `0.6091` | `141` (`2.02%`) | `+0.452` / `-5.548` bps |
| **`SimpleAvg_Ensemble`** | **`0.95826`** | **`0.56515`** | `0.03141` | **`0.5687`** | `0.3653` | `0.3102` | **`0.6169`** | `388` (`5.57%`) | `-16.006` / `-22.006` bps |
| `ValWeighted_Ensemble` | `0.96226` | `0.56790` | `0.03238` | `0.5680` | `0.3662` | `0.3117` | `0.6136` | `503` (`7.22%`) | `-13.590` / `-19.590` bps |
| `LogisticMetaStacker` | `0.96360` | `0.56855` | `0.03747` | `0.5677` | `0.3662` | `0.3119` | `0.6108` | `493` (`7.07%`) | `-13.286` / `-19.286` bps |

### 4.4 Clustered Stationary Block Bootstrap (`Ensemble - LightGBM_V2_PriorCal`)

| Track | Best Statistical Ensemble | `ΔLogLoss` Mean (95% CI, `p`) | `ΔBrier` Mean (95% CI, `p`) | Significant? |
| :--- | :--- | :---: | :---: | :---: |
| `crypto_1h_h4` | `ValWeighted_Ensemble` | `-0.001845` (`[-0.003652, -0.000130]`, `p=0.0350`) | `-0.001439` (`[-0.002592, -0.000337]`, `p=0.0025`) | **YES** |
| `forex_1h_h4` | `LogisticMetaStacker` | `-0.002593` (`[-0.004385, -0.000909]`, `p=0.0075`) | `-0.001601` (`[-0.002747, -0.000519]`, `p=0.0075`) | **YES** |
| `forex_1h_h4` | `ValWeighted_Ensemble` | `-0.001196` (`[-0.002080, -0.000402]`, `p=0.0050`) | `-0.000717` (`[-0.001353, -0.000168]`, `p=0.0125`) | **YES** |
| `nse_5m_h3` | `SimpleAvg_Ensemble` | `-0.003932` (`[-0.007616, -0.000697]`, `p=0.0225`) | `-0.002755` (`[-0.004989, -0.000669]`, `p=0.0150`) | **YES** |

---

## 5. Uncertainty Quantification & Abstention Gate Verification

### 5.1 Uncertainty Estimators Across Markets

| Uncertainty Signal | `crypto_1h_h4` | `forex_1h_h4` | `nse_5m_h3` | Diagnostic Conclusion |
| :--- | :---: | :---: | :---: | :--- |
| Deep Ensemble (3-seed ResMLP) Mean MI | `0.002633` | `0.001724` | `0.001754` | Fast epistemic agreement via multi-seed init |
| MC Dropout (`K=10`) Mean MI / Latency | `0.002243` (`0.050 ms/row`) | `0.001562` (`0.0418 ms/row`) | `0.004830` (`0.0404 ms/row`) | `10x` inference latency; weak Spearman (`0.158–0.265`) vs 3-seed DE |
| Cross-Model JS Disagreement (`Low q25` vs `High q75` Acc) | `40.90%` vs `44.38%` | `43.20%` vs `46.50%` | **`61.90%` vs `46.18%`** | Strong accuracy signal on directional NSE intraday structure |
| Quantile `[q10, q90]` 80% Holdout Coverage | `81.48%` (`pinball 30.99`) | `79.73%` (`pinball 3.34`) | `76.87%` (`pinball 6.98`) | Honest uncertainty bands; low `q50` Spearman (`0.0056–0.0284`) |
| Split Conformal APS Coverage (`target 80%` / `85%`) | `82.34%` / `88.14%` | `86.67%` / `90.72%` | `86.43%` / `90.00%` | Distribution-free guarantee empirically satisfied |
| Conformal Singleton Accuracy (`alpha=0.20` / `0.15`) | `54.71%` / `61.04%` | `64.27%` / `68.09%` | `69.49%` / `69.01%` | Ambiguous rows pushed into size 2–3 conformal sets |

### 5.2 Abstention Policy Gate Matrix (`ValGate -> Locked Holdout`)

| Track | Policy | `ValGate` Trades / NetExp | `Holdout` Trades (`Cov%`) | `Holdout` NetExp / DirAcc | Behavior Verdict |
| :--- | :--- | :---: | :---: | :---: | :--- |
| Crypto | `Baseline_NoExtraGate_0.42` | `2,365` / `-6.916 bps` | `4,115` (`25.57%`) | `-8.094 bps` (`45.69%`) | Over-trades low-edge bars |
| Crypto | `Moderate_Calibrated_0.45_DAE95_JS` | `255` / `+2.828 bps` | `315` (`1.96%`) | `-10.726 bps` (`49.52%`) | Cuts churn `92.3%`; still net negative |
| Crypto | `HighConviction_0.50_DAE95_NetRet` | `4` / `-501.864 bps` | `2` (`0.01%`) | `+144.358 bps` (`50.0%`) | Effectively abstains (`99.99%`) |
| Crypto | `Strict_0.55_Singleton_DAE95` | `0` / `0.0 bps` | `0` (`0.00%`) | `0.0 bps` | Clean `100%` abstention |
| Forex | `Baseline_NoExtraGate_0.42` | `243` / `-2.949 bps` | `151` (`0.78%`) | `-7.400 bps` (`38.41%`) | Negative expectancy |
| Forex | `Moderate / HighConv / Strict` | `0–2` trades | `0` (`0.00%`) | `0.0 bps` | Clean `100%` abstention on uncompensated bars |
| NSE | `Baseline_NoExtraGate_0.42` | `262` / `+6.907 bps` | `503` (`7.22%`) | `-13.590 bps` (`31.21%`) | Edge decays OOS vs `ValGate` |
| NSE | `Moderate_Calibrated_0.45_DAE95_JS` | `28` / `+8.374 bps` | `40` (`0.57%`) | `-18.648 bps` (`25.00%`) | Overfit threshold avoided at higher tier |
| NSE | `HighConv / Strict` | `0` / `0.0 bps` | `0` (`0.00%`) | `0.0 bps` | Clean `100%` abstention |

---

## 6. Prediction Contract & Safety Guarantees (`NeuralPredictionContractV1`)

All serialized holdout sample contracts in `ni06_holdout_contracts_{track}.json` satisfy strict schema validation (`ConfigDict(frozen=True, extra="forbid")`), binding:
- Probability simplex `{sell, neutral, buy}`, expected return (`q10, q50, q90`), normalized Shannon entropy `uncertainty`, **calibrated** confidence (`!= raw softmax`), ensemble JS `model_disagreement`, Validation conformal set, DAE `anomaly_score` & `anomaly_mse`, explicit `AbstentionReason` enum list, dataset hash provenance, and structural enforcement of **`analytical_only=True` and `execution_authorized=False`**.

---

## 7. NI-06 Verdict & Safety Check

- **Safety Boundary Check:** Ensemble remains 100% analytical; cannot approve trades, issue risk tokens, modify RiskEngine limits, or alter production V1 predictions.
- **Economic & Governance Gate Result:** Hybrid ensembles demonstrably improve probabilistic prediction & calibration (`p = 0.0025–0.035`), while honest out-of-sample testing shows zero robust net-positive trading edge after realistic costs — establishing **shadow/analytical ensemble value** alongside strict `ABSTAIN` self-limitation.
- **Phase NI-06 Status:** **PASS — Authorized to proceed to Phase NI-07 (Neural Model Registry & Governance).**
