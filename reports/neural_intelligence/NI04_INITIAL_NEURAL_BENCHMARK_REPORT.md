# JARVIS Phase NI-04 — Initial Neural Architecture Benchmark Report

**Directive Phase:** `JARVIS-NI-04` (Sections 4.1–4.7)  
**Benchmark Script:** [`D:/ant_neural_research/scripts/ni04_run_benchmarks.py`](file:///d:/ant_neural_research/scripts/ni04_run_benchmarks.py)  
**Raw Results Artifact:** [`D:/ant_neural_research/evaluations/ni04_benchmark_results.json`](file:///d:/ant_neural_research/evaluations/ni04_benchmark_results.json)  
**Status:** **`PASS`** (Reproducible, Zero-Leakage Multi-Market Benchmarks Completed; Evidence Honestly Reported Below)

---

## 1. Benchmark Parity Controls (`VERIFIED`)

- **Identical Splits & Cost Models:** Every baseline, gradient-boosted tree, and neural architecture within each track was evaluated over the **exact same intersected `HOLDOUT` timestamps**, `FEATURES-v2.0.0` columns, `Train`-only [`FeaturePreprocessorV2`](file:///d:/ant/neural_intelligence/preprocessing.py), validation-only scalar temperature scaling ([`fit_temperature_scaler`](file:///d:/ant_neural_research/experiments/models_torch.py#L194-L210)), and canonical `[0=SELL, 1=NEUTRAL, 2=BUY]` labels.
- **Sequence Boundary Integrity:** For `crypto_1h_h4` (`16,095` holdout windows) and `forex_1h_h4` (`19,268` holdout windows), `seq_len=24` (`max_gap=3600s`) excluded cross-instrument jumps and FX weekend closures before comparing tabular & sequence predictions on exact matching timestamps. `nse_5m_h3` (`6,970` holdout rows) tested tabular `ResMLP` vs GBDTs only (sequences deferred per NI-02 `90d` span gate).
- **Existing Model Store Probe (`Section 4.1`):** Probing `models_store/lgbm_multiclass_candidate/v20261022_012518` read-only via V2->V1 adapter confirmed `is_production_ready=False`, weak discrimination (`BalAcc = 0.3333–0.3388`), and severe miscalibration (`ECE = 0.195–0.319`, `LogLoss = 1.21–1.35`).

---

## 2. Out-of-Sample Unseen Holdout Leaderboard

### Track C: `crypto_1h_h4` (`Train=48,489`, `Val_eval=16,087`, `Holdout_eval=16,095`, Cost = `12 bps` round-trip)

| Model Family | LogLoss ↓ | Brier ↓ | ECE ↓ | BalAcc ↑ | Macro-F1 ↑ | ROC-AUC | Trades / Cov% | Net Exp (`1x` bps) | PF | Sharpe | ONNX p50 ms | Paired `ΔLogLoss` vs LightGBM (`p`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `UniformRandom` | `1.0986` | `0.6667` | `0.0496` | `0.3333` | `0.1846` | — | `0` | `0.0` | `1.00` | `0.00` | — | — |
| `EmpiricalPrior` | `1.0800` | `0.6547` | `0.0302` | `0.3333` | `0.1834` | — | `0` | `0.0` | `1.00` | `0.00` | — | — |
| `StatisticalRuleBaseline` | `1.2922` | `0.7873` | `0.2481` | `0.3264` | `0.3186` | — | `10,300` (`64.0%`) | `-10.281` | `0.775` | `-3.483` | — | `+0.2069` (`p=0.0025`, worse) |
| `ExistingStoredLGBM_V1` | `1.3471` | `0.8269` | `0.3190` | `0.3388` | `0.1618` | — | `472` (`2.9%`) | `-3.251` | `0.924` | `-0.279` | — | Read-only baseline |
| `LightGBM_V2` | `1.0853` | `0.6577` | **`0.0090`** | `0.4002` | `0.3865` | — | `1,421` (`8.8%`) | `-4.291` | `0.938` | `-0.387` | `0.550` (py) | Baseline |
| `XGBoost_V2` | `1.0847` | `0.6574` | `0.0096` | **`0.4020`** | `0.3874` | — | `1,481` (`9.2%`) | **`-0.856`** | `0.987` | `-0.078` | — | `-0.0006` (`p=0.298`, tie) |
| **`ResMLP`** (`19.6k` params) | `1.0844` | `0.6577` | `0.0222` | `0.3875` | `0.3695` | `0.5590` | `2,719` (`16.9%`) | `-7.011` | `0.879` | `-1.011` | **`0.024`** | `-0.0008` (`p=0.680`, tie) |
| `Causal1DTCN` (`20.3k` params) | `1.0907` | `0.6615` | `0.0143` | `0.3887` | `0.3781` | `0.5562` | `1,086` (`6.7%`) | `-15.383` | `0.744` | `-1.727` | `0.072` | `+0.0054` (`p=0.010`, worse) |
| `CompactGRU` (`12.5k` params) | `1.0829` | `0.6566` | `0.0241` | `0.3877` | `0.3837` | `0.5606` | `3,392` (`21.1%`) | `-10.544` | `0.822` | `-1.672` | `0.053` | `-0.0024` (`p=0.285`, tie) |
| **`CompactLSTM`** (`16.6k` params) | **`1.0765`** | **`0.6523`** | `0.0198` | `0.3942` | **`0.3937`** | **`0.5673`** | `3,794` (`23.6%`) | `-13.836` | `0.754` | `-2.519` | `0.070` | **`-0.0088` (`p=0.0025`, BETTER)** |

### Track B: `forex_1h_h4` (`Train=72,418`, `Val_eval=18,930`, `Holdout_eval=19,268`, Cost = `4 bps` round-trip)

| Model Family | LogLoss ↓ | Brier ↓ | ECE ↓ | BalAcc ↑ | Macro-F1 ↑ | ROC-AUC | Trades / Cov% | Net Exp (`1x` bps) | PF | ONNX p50 ms | Paired `ΔLogLoss` vs LightGBM (`p`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `EmpiricalPrior` | `1.0911` | `0.6615` | `0.0567` | `0.3333` | `0.1955` | — | `0` | `0.0` | `1.00` | — | — |
| `StatisticalRuleBaseline` | `1.2005` | `0.7373` | `0.2281` | `0.3349` | `0.3344` | — | `12,010` (`62.3%`) | `-4.015` | `0.442` | — | `+0.1655` (`p=0.0025`, worse) |
| `LightGBM_V2` | `1.0350` | `0.6223` | `0.0202` | `0.4178` | `0.4129` | — | `1,507` (`7.8%`) | `-3.791` | `0.624` | `0.528` (py) | Baseline |
| **`XGBoost_V2`** | **`1.0340`** | **`0.6216`** | **`0.0153`** | **`0.4218`** | **`0.4171`** | — | `1,403` (`7.3%`) | **`-3.718`** | `0.640` | — | **`-0.0010` (`p=0.0075`, BETTER)** |
| `ResMLP` (`19.4k` params) | `1.0395` | `0.6250` | `0.0171` | `0.4140` | `0.3930` | `0.6235` | `520` (`2.7%`) | `-5.979` | `0.497` | **`0.024`** | `+0.0045` (`p=0.0025`, worse) |
| `Causal1DTCN` (`18.8k` params) | `1.0374` | `0.6237` | `0.0185` | `0.4139` | `0.4064` | `0.6239` | `1,361` (`7.1%`) | `-5.186` | `0.527` | `0.066` | `+0.0027` (`p=0.138`, tie) |
| `CompactGRU` (`12.1k` params) | `1.0404` | `0.6256` | `0.0156` | `0.4123` | `0.4032` | — | `685` (`3.6%`) | `-4.963` | `0.587` | `0.052` | `+0.0056` (`p=0.0025`, worse) |
| `CompactLSTM` (`16.0k` params) | `1.0413` | `0.6264` | `0.0212` | `0.4037` | `0.3910` | — | `910` (`4.7%`) | `-4.420` | `0.601` | `0.053` | `+0.0067` (`p=0.0025`, worse) |

### Track A: `nse_5m_h3` (`Train=20,892`, `Val=6,945`, `Holdout=6,970`, Tabular Only — `12 bps` round-trip)

| Model Family | LogLoss ↓ | Brier ↓ | ECE ↓ | BalAcc ↑ | Macro-F1 ↑ | Trades / Cov% | Net Exp (`1x` bps) | ONNX p50 ms | Paired `ΔLogLoss` vs LightGBM (`p`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `EmpiricalPrior` (`57.3% NEUTRAL`) | **`0.9863`** | **`0.5864`** | **`0.0157`** | `0.3333` | `0.2407` | `0` | `0.0` | — | Flat prior benefits from class skew |
| `LightGBM_V2` | `1.0620` | `0.6382` | `0.0545` | `0.3973` | `0.3965` | `1,247` (`17.9%`) | `-13.954` | `0.457` (py) | Baseline |
| `XGBoost_V2` | `1.0607` | `0.6372` | `0.0533` | `0.3992` | `0.3986` | `1,336` (`19.2%`) | `-14.476` | — | `-0.0012` (`p=0.153`, tie) |
| **`ResMLP`** (`19.6k` params) | `1.0475` | `0.6298` | `0.0377` | **`0.4058`** | **`0.4034`** | `1,471` (`21.1%`) | `-10.551` | **`0.025`** | **`-0.0136` (`p=0.0025`, BETTER)** |

---

## 3. Walk-Forward Stability, Causality & Inference Performance (`VERIFIED`)

- **Causal1DTCN Structural Causality Proof:** `_check_tcn_causality()` measured **`0.0` (`max_abs_diff`)** across perturbed future sequence inputs on both Crypto and Forex tracks (`zero` lookahead leakage).
- **4-Fold Purged Walk-Forward CV (Dev Partitions):**
  - `crypto_1h_h4` Brier (`LightGBM` vs `ResMLP`): Fold 1 (`0.6593` vs `0.6615`), Fold 2 (`0.6612` vs `0.6632`), Fold 3 (`0.6556` vs `0.6570`), Fold 4 (`0.6603` vs **`0.6582`**) — tight fold-to-fold stability (`~0.656–0.663`).
  - `forex_1h_h4` Brier (`LightGBM` vs `ResMLP`): Fold 1 (`0.6476` vs **`0.6448`**), Fold 2 (`0.6404` vs `0.6444`), Fold 3 (`0.6272` vs `0.6305`), Fold 4 (`0.6306` vs `0.6316`).
- **ONNX Runtime CPU Parity & Latency (`Ryzen 5 5600H`):** Max diff PyTorch-vs-ONNX `1.49e-7 – 3.58e-7`; single-bar CPU inference p50 **`0.024–0.072 ms`** (p99 `0.055–0.517 ms`), **~7–20x faster than LightGBM Python `predict_proba` (`0.46–0.55 ms`)**, peak RSS `820–1,409 MB`.

---

## 4. Critical & Honest NI-04 Findings

1. **Neural Probability Skill Is Real in Specific Tracks, Not Universal:** `CompactLSTM` significantly beat `LightGBM_V2` (`p=0.0025`) and `EmpiricalPrior` on `crypto_1h_h4`, `ResMLP` beat `LightGBM_V2` (`p=0.0025`) on `nse_5m_h3` directional ranking (`BalAcc=0.4058`), and `Causal1DTCN` tied `LightGBM_V2` on `forex_1h_h4` (`p=0.138`) while `XGBoost_V2` led Forex overall.
2. **Naive Action Threshold (`0.42`, balanced training weights) Produces Negative Net Expectancy After Costs Across ALL Models:** Even where neural or tree probabilities beat random/prior calibration (`ROC-AUC 0.56–0.62`), entering frequent trades at `P >= 0.42` with balanced weighting loses `-0.86 to -15.38 bps/trade` after round-trip spread/fees. This reinforces Phase **NI-06**: strict **threshold optimization, uncertainty/conformal abstention, and DAE anomaly gating** must be tested to determine whether selective high-conviction subsets yield net positive expectancy or remain non-tradeable!
