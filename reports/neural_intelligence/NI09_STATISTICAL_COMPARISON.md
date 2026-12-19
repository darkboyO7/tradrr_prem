# JARVIS Neural Intelligence — Phase NI-09 Deliverable 3
## Statistical Comparison & Scientific Evidence Synthesis

**Phase ID:** `JARVIS-NI-09`  
**Statistical Method:** Clustered stationary block bootstrap (`expected_block_len = 5`, `n_resamples = 400`, grouped by UTC timestamp across concurrent assets to avoid multi-asset correlation inflation)  
**Final NI-09 Scientific Verdict:** **`COMPLEMENTARY VALUE DEMONSTRATED`**

---

## 1. Paired Hypothesis Tests (Hybrid Neural+Tree vs. Calibrated `LightGBM_V2`)

| Experiment / Dataset | Evaluation Sample | Estimator Compared | `ΔLogLoss` Mean (95% CI, `p_two_sided`) | `ΔBrier` Mean (95% CI, `p_two_sided`) | Significant Improvement? |
| :--- | :---: | :--- | :---: | :---: | :---: |
| NI-06 Holdout `crypto_1h_h4` | `16,095` | `ValWeighted_Ensemble` (`45.8%` neural) | **`-0.001845`** (`[-0.003652, -0.000130]`, **`p=0.0350`**) | **`-0.001439`** (`[-0.002592, -0.000337]`, **`p=0.0025`**) | **YES** |
| NI-06 Holdout `forex_1h_h4` | `19,268` | `LogisticMetaStacker` (Tree+Neural+DAE) | **`-0.002593`** (`[-0.004385, -0.000909]`, **`p=0.0075`**) | **`-0.001601`** (`[-0.002747, -0.000519]`, **`p=0.0075`**) | **YES** |
| NI-06 Holdout `forex_1h_h4` | `19,268` | `ValWeighted_Ensemble` (`40.9%` neural) | **`-0.001196`** (`[-0.002080, -0.000402]`, **`p=0.0050`**) | **`-0.000717`** (`[-0.001353, -0.000168]`, **`p=0.0125`**) | **YES** |
| NI-06 Holdout `nse_5m_h3` | `6,970` | `SimpleAvg_Ensemble` (Tree+ResMLP) | **`-0.003932`** (`[-0.007616, -0.000697]`, **`p=0.0225`**) | **`-0.002755`** (`[-0.004989, -0.000669]`, **`p=0.0150`**) | **YES** |
| NI-09 Walk-Forward Pooled `forex_1h_h4` (`5` folds) | `72,420` | `HybridEns` (`0.35/0.35/0.30`) | **`-0.000834`** (`[-0.001324, -0.000314]`, **`p=0.0025`**) | **`-0.000505`** (`[-0.000825, -0.000153]`, **`p=0.0025`**) | **YES (`4/5` folds)** |
| NI-09 Walk-Forward Pooled `crypto_1h_h4` (`5` folds) | `48,475` | `HybridEns` (`0.35/0.35/0.30`) | `-0.000248` (`[-0.000840, +0.000236]`, `p=0.3750`) | `-0.000296` (`[-0.000657, +0.000010]`, `p=0.0900`) | Directional / Calibration Gain (`ECE 0.00747` vs `0.01181`, `4/5` folds) |
| NI-09 Walk-Forward Pooled `nse_5m_h3` (`4` folds) | `20,904` | `HybridEns` (`0.35/0.35/0.30`) | `+0.000135` (`[-0.001179, +0.001538]`, `p=0.8325`) | `+0.000107` (`[-0.000778, +0.001012]`, `p=0.8050`) | **NULL (Insufficient 90d Span)** |

---

## 2. Calibration, OOD & Structural Contributions

1. **Calibration Quality:** Hybrid ensembles repeatedly reduce worst-bin calibration error (`MCE` on Forex walk-forward cut `3.0x` from `0.06365` to `0.02143`; Crypto walk-forward `ECE` cut `36.7%` from `0.01181` to `0.00747`; Crypto NI-06 holdout `ECE` cut `68.7%` to `0.00570`).
2. **Stand-Alone Neural vs. Trees:** Pure standalone neural models (`ResMLP` on 1h, `CompactLSTM` on FX) **do not consistently beat regularized gradient-boosted trees** in expanding walk-forward (`ResMLP` pooled LL `1.05974` vs `LGBM 1.05473` on Crypto, `1.04883` vs `1.04428` on FX). Their validated value emerges specifically when **enlisted as diverse ensemble partners (`ValWeighted` / `MetaStacker` / `SimpleAvg`)**, **OOD anomaly detectors (`DAE` `>= 0.99979` fault AUC)**, and **uncertainty/abstention signals** (Conformal APS + JS disagreement).
3. **Economic Restraint:** Neither existing V2 tree baselines nor hybrid neural ensembles sustain positive net post-cost expectancy across general directional trading after realistic transaction fees (`4–12 bps`).

---

## 3. Selection of Official NI-09 Verdict

| Candidate Verdict | Assessment | Decision |
| :--- | :--- | :---: |
| `IMPROVEMENT DEMONSTRATED` *(unqualified replacement)* | Standalone neural architectures do not justify replacing tree models, and net economic edge after costs is negative. | Rejected |
| **`COMPLEMENTARY VALUE DEMONSTRATED`** | **Tree+Neural hybrids yield statistically significant improvements (`p = 0.0025–0.035`) on LogLoss, Brier, ECE/MCE, plus verified Conformal coverage (`82–91%`) and DAE fault quarantine (`99.95–100%` recall), operating safely in shadow mode.** | **SELECTED VERDICT** |
| `NO SIGNIFICANT IMPROVEMENT` | Refuted by `p <= 0.035` improvements across all three holdout tracks and `p = 0.0025` across `72,420`-bar Forex 5-fold walk-forward. | Rejected |
| `INSUFFICIENT DATA` | Refuted for `crypto_1h_h4` (`1,122d`) and `forex_1h_h4` (`1,017d`); applies strictly to `nse_5m_h3` (`90d`). | Track-Specific Only (`nse_5m`) |

**Phase NI-09 Status:** **PASS (`COMPLEMENTARY VALUE DEMONSTRATED`) — Authorized to proceed to Phase NI-10 Independent Audit.**
