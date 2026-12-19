# JARVIS Neural Intelligence — Phase NI-09 Deliverable 1
## Expanding-Window Purged Walk-Forward Validation Report

**Phase ID:** `JARVIS-NI-09`  
**Directive:** `JARVIS-NEURAL-INTELLIGENCE-NI02-NI11` (Section 9)  
**Evaluation Script:** [`ni09_walkforward_and_oos.py`](file:///d:/ant_neural_research/scripts/ni09_walkforward_and_oos.py) (`exit code 0`)  
**Evidence Archive:** [`ni09_acceptance_results.json`](file:///d:/ant_neural_research/evaluations/ni09_acceptance_results.json)  
**Verdict:** **`COMPLEMENTARY VALUE DEMONSTRATED`**

---

## 1. Walk-Forward Design & Leakage Discipline

To validate temporal stability beyond a single train/val/holdout split, each verified market corpus was evaluated using chronological expanding-window purged walk-forward splitting (`PurgedWalkForwardSplitterV2`, `embargo_bars = horizon_bars + 1`):

- **Zero Preprocessing Leakage:** Within every fold $k$, a fresh `FeaturePreprocessorV2` was fitted strictly on fold $k$'s training rows (`split_name="train"`).
- **Zero Calibrator Leakage:** The final chronological `15%` slice inside fold $k$'s training window served exclusively for early stopping (`LightGBM_V2`, `XGBoost_V2`, `ResMLP`) and fitting per-model `LogisticRegression` prior recalibrators before single-pass inference on unseen future fold $k$.
- **Pooled Sample Counts:** `48,475` Crypto `1h` bars across `5` folds (`2025-02-04` to `2026-12-10`), `72,420` Forex `1h` bars across `5` folds (`2025-04-09` to `2026-12-10`), and `20,904` NSE `5m` bars across `4` folds (`2026-10-19` to `2026-12-10`).

---

## 2. Per-Fold Results

### 2.1 `crypto_1h_h4` — 5-Fold Expanding Purged Walk-Forward (`cost = 12.0 bps`, Win Rate: **`4 / 5`**)

| Fold | Train N | Test N | Purged | Test Period (UTC) | `LightGBM` LL | `ResMLP` LL | `HybridEns` LL | `LGBM` ECE | `HybridEns` ECE | `HybridEns` NetExp | Ens Beats LGBM? |
| :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | `32,328` | `9,695` | 7 | `2025-02-04` -> `2025-06-19` | `1.04396` | `1.04730` | **`1.04361`** | `0.00210` | `0.00563` | `-7.709 bps` | **YES** |
| 2 | `42,027` | `9,695` | 8 | `2025-06-19` -> `2025-11-01` | `1.05709` | `1.07138` | `1.05944` | `0.01922` | `0.02449` | `-8.714 bps` | NO |
| 3 | `51,726` | `9,695` | 9 | `2025-11-01` -> `2026-03-16` | `1.05066` | `1.05504` | **`1.04993`** | `0.01814` | **`0.01764`** | `-8.026 bps` | **YES** |
| 4 | `61,428` | `9,695` | 7 | `2026-03-16` -> `2026-07-28` | `1.06485` | `1.06631` | **`1.06316`** | `0.01826` | **`0.01113`** | `-9.510 bps` | **YES** |
| 5 | `71,127` | `9,695` | 8 | `2026-07-28` -> `2026-12-10` | `1.05709` | `1.05869` | **`1.05628`** | `0.00642` | `0.00790` | `-1.760 bps` | **YES** |

### 2.2 `forex_1h_h4` — 5-Fold Expanding Purged Walk-Forward (`cost = 4.0 bps`, Win Rate: **`4 / 5`**)

| Fold | Train N | Test N | Purged | Test Period (UTC) | `LightGBM` LL | `ResMLP` LL | `HybridEns` LL | `LGBM` ECE | `HybridEns` ECE | `HybridEns` NetExp | Ens Beats LGBM? |
| :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | `48,272` | `14,484` | 26 | `2025-04-09` -> `2025-08-08` | `1.06663` | `1.07031` | **`1.06520`** | `0.01856` | **`0.01564`** | `-3.060 bps` | **YES** |
| 2 | `62,764` | `14,484` | 23 | `2025-08-08` -> `2025-12-09` | `1.04697` | `1.05225` | **`1.04649`** | `0.00689` | `0.00925` | `-2.753 bps` | **YES** |
| 3 | `77,247` | `14,484` | 29 | `2025-12-09` -> `2026-04-10` | `1.05142` | `1.05172` | **`1.04902`** | `0.01085` | **`0.00834`** | `-2.677 bps` | **YES** |
| 4 | `91,742` | `14,484` | 23 | `2026-04-10` -> `2026-08-11` | `1.02276` | `1.02998` | `1.02357` | `0.02305` | **`0.01844`** | `-2.707 bps` | NO |
| 5 | `106,229` | `14,484` | 25 | `2026-08-11` -> `2026-12-10` | `1.03361` | `1.03987` | **`1.03288`** | `0.02125` | **`0.01892`** | `-4.413 bps` | **YES** |

### 2.3 `nse_5m_h3` — 4-Fold Expanding Purged Walk-Forward (`cost = 12.0 bps`, Win Rate: **`1 / 4`**)

| Fold | Train N | Test N | Purged | Test Period (UTC) | `LightGBM` LL | `ResMLP` LL | `HybridEns` LL | `LGBM` ECE | `HybridEns` ECE | `HybridEns` NetExp | Ens Beats LGBM? |
| :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | `13,925` | `5,226` | 21 | `2026-10-19` -> `2026-11-02` | `1.00512` | `1.01945` | `1.00552` | `0.03748` | **`0.03324`** | `-16.813 bps` | NO |
| 2 | `19,153` | `5,226` | 23 | `2026-11-02` -> `2026-11-16` | `0.97113` | `0.98343` | `0.97128` | `0.01778` | **`0.01689`** | `+221.618 bps` *(small N)* | NO |
| 3 | `24,380` | `5,226` | 26 | `2026-11-16` -> `2026-11-30` | `0.97911` | `0.98851` | **`0.97767`** | `0.03945` | **`0.03519`** | `+8.238 bps` | **YES** |
| 4 | `29,613` | `5,226` | 23 | `2026-11-30` -> `2026-12-10` | `0.93371` | `0.94731` | `0.93414` | `0.03263` | `0.03294` | `-40.293 bps` | NO |

---

## 3. Regime Stability & Economic Honesty

Across `14` out-of-sample expanding folds totaling **`141,799` prediction timestamps**:
- On **Crypto `1h`** and **Forex `1h`**, the Tree+Neural hybrid ensemble (`0.35 LGBM + 0.35 XGB + 0.30 ResMLP`) improves probability refinement over `LightGBM_V2` alone in `8 / 10` chronological market windows and lowers pooled calibration error across multiple regimes.
- On **NSE `5m`**, high fold-to-fold regime variance across only `90` total days (`-40.29` to `+221.62 bps` in 2-week blocks) confirms insufficient sample span for promotion beyond constrained research/shadow observation.
- Post-cost standalone directional expectancy stays negative on pooled `Crypto 1h` (`-8.000 bps`) and `Forex 1h` (`-3.264 bps`), confirming the `ABSTAIN`-first safety policy enforced in `NeuralShadowRunner`.
