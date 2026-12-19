# JARVIS Neural Intelligence — Phase NI-09 Deliverable 2
## Locked Out-of-Sample & Prospective Pure-NumPy Shadow Replay Results

**Phase ID:** `JARVIS-NI-09`  
**Evidence Sources:** [`ni06_ensemble_results.json`](file:///d:/ant_neural_research/evaluations/ni06_ensemble_results.json), [`ni09_acceptance_results.json`](file:///d:/ant_neural_research/evaluations/ni09_acceptance_results.json)  
**Shadow Replay Root:** `D:\ant_neural_research\shadow\ni09_replay\` (`shadow_predictions.jsonl`, `shadow_outcomes.jsonl`)  
**Runtime:** Zero-pickle pure-NumPy registered NI-07 bundles executed via `NeuralShadowRunner`

---

## 1. Locked Untouched Holdout Evaluation (From NI-04/NI-06)

Single-pass evaluation against never-tuned `HOLDOUT` slices confirms calibrated Tree+Neural ensembles achieve superior log-loss and calibration stability across all three markets:

| Track (`Holdout N`) | Reference `LightGBM_V2_PriorCal` LL / Brier / ECE | Best Calibrated Ensemble | Ensemble LL / Brier / ECE / ROC-AUC | Standalone NetExp (`1x` Cost) |
| :--- | :---: | :--- | :---: | :---: |
| `crypto_1h_h4` (`16,095`) | `1.05855` / `0.64213` / `0.01819` | `ValWeighted_Ensemble` (`45.8%` neural) | **`1.05670`** / **`0.64070`** / **`0.00570`** / **`0.5762`** | `-8.094 bps` (`49.62%` WR) |
| `forex_1h_h4` (`19,268`) | `1.03587` / `0.62256` / `0.02603` | `LogisticMetaStacker` (+ `ValWeighted` `40.9%` neural) | **`1.03339`** / **`0.62103`** / `0.02559` / `0.6294` | `-2.379 bps` (`41.13%` WR) |
| `nse_5m_h3` (`6,970`) | `0.96252` / `0.56806` / `0.03330` | `SimpleAvg_Ensemble` (`33.3%` neural) | **`0.95826`** / **`0.56515`** / `0.03141` / **`0.6169`** | `-16.006 bps` (`31.70%` WR) |

---

## 2. Prospective End-to-End Live Shadow Pipeline Replay (`1,050` Bars)

To verify the actual deployed Python-native inference pipeline under NI-08 contracts (`NeuralModelRegistry` + `PureNumPyNeuralModel` + `FeaturePipelineV2` + `DAE` OOD gating + `NeuralPredictionContractV1` + idempotent `resolve_outcomes`), `NeuralShadowRunner` replayed `350` consecutive closed chronological bars per asset (`1,050` total live-like calls) using causal `120`-bar rolling windows:

| Instrument | Market / TF | Bars Replayed | Latency `p50` / `p95` | `ABSTAIN` | `HOLD` | `BUY` / `SELL` | DAE High-OOD (`>=0.95`) | Exec Auth? |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `CRYPTO:BTCUSDT` | `CRYPTO` / `1h` | `350` | `29.759 ms` / `34.409 ms` | `288` | `19` | `7` / `36` | `70` | **`False`** (`0` orders) |
| `FX:EURUSD` | `FOREX` / `1h` | `350` | `25.178 ms` / `27.603 ms` | `137` | `213` | `0` / `0` | `3` | **`False`** (`0` orders) |
| `NSE:RELIANCE` | `NSE` / `5m` | `350` | `23.359 ms` / `25.636 ms` | `13` | `334` | `3` / `0` | `N/A` (no NSE DAE) | **`False`** (`0` orders) |
| **ALL STREAMS TOTAL** | Multi-market | **`1,050`** | **`25.279 ms` / `31.484 ms`** (`p99 36.619 ms`) | **`438` (`41.7%`)** | **`566` (`53.9%`)** | `10` / `36` (`4.4%`) | `73` | **`False`** |

### Outcome Resolution & Recovery Proof

- **Total Shadow Predictions Recorded:** `1,050`
- **Total Outcomes Resolved (strictly after exit bar timestamp closed):** **`1,050` (`100%` resolved)**
- **Idempotence Verification:** Re-calling `resolve_outcomes()` yielded `newly_resolved = 0` (`total_resolved = 1,050`).
- **Realized Replay Predictive Calibration:** Overall `resolved_mean_log_loss = 0.98417`, `resolved_mean_brier = 0.59026`.
- **Desktop Responsiveness:** End-to-end latency (`p95 = 31.484 ms`, `p99 = 36.619 ms`) stays `6.8x–7.9x` below the `250.0 ms` shadow timeout ceiling.

---

## 3. Pooled Walk-Forward By-Regime Breakdown

Across the pooled `48,475`-bar Crypto walk-forward and `72,420`-bar Forex walk-forward:
- On **`CRYPTO`**, `HybridEnsemble` improves pooled calibration overall (`ECE 0.00747` vs `0.01181`) and lowers `Brier` across `COMPRESSED` (`0.6551` vs `0.6562`), `RANGING` (`0.6392` vs `0.6395`), and `TRENDING_BEAR` (`0.6410` vs `0.6417`), with positive directional expectancy only in rare `HIGH_VOLATILITY` (`+35.89 bps` across `53` trades).
- On **`FOREX`**, `HybridEnsemble` lowers `Brier` across every major liquidity regime (`RANGING 0.6286 vs 0.6289`, `TRENDING_BEAR 0.6240 vs 0.6245`, `TRENDING_BULL 0.6336 vs 0.6342`, `COMPRESSED 0.6597 vs 0.6729`), while keeping directional churning low (`4.08%` vs `5.03%` coverage) with `-3.264 bps` vs `-3.637 bps` pooled net cost impact.
