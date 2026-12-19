# JARVIS Neural Intelligence — NI-12 Independent Acceptance Audit
## Deliverable 3: Dataset Provenance & Independent Benchmark Reproduction

**Directive:** `JARVIS-NI12-INDEPENDENT-ACCEPTANCE` (Section 3)  
**Mode:** Direct Parquet + `.npz` + `.json` Independent Verification

---

## 1. Raw Provenance, Integrity & Chronological Split Verification

Verified every Parquet corpus against raw symbol files in `D:\ant_neural_research\datasets\`:

| Corpus | Total Rows | Split Counts (`TRAIN` / `VAL` / `HOLDOUT` / `PURGED`) | Duplicates `(sym, ts)` | Feature NaNs | Raw OHLC Violations | Chronological Split Order Violations | Forward Return Diff vs Raw `close_{t+H}/close_t - 1` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `crypto_1h_h4` | `80,838` | `48,489` / `16,156` / `16,164` / `29` | `0` | `0` | `0` | `0` | `<= 1.11e-16` (`BTCUSDT`, all rows) |
| `forex_1h_h4` | `120,746` | `72,418` / `24,117` / `24,146` / `65` | `0` | `0` | `0` | `0` | `0` diffs `> 1e-9` across `17,303` `FX:AUDUSD` rows |
| `nse_5m_h3` | `34,867` | `20,892` / `6,945` / `6,970` / `60` | `0` | `0` | `0` | `0` | `0` diffs `> 1e-9` across `4,356` `NSE:BHARTIARTL` rows |

**Closed-Candle & Leakage Controls Confirmed:** Target builder ([`leakage_and_splits.py:49-120`](file:///d:/ant/neural_intelligence/leakage_and_splits.py#L49-L120)) drops tail `horizon_bars` lacking future close bars rather than imputing, uses non-overlapping purging gaps (`29–65` bars) between splits, and enforces chronological `ValFit` / `ValGate` separation inside Validation so neither calibrators nor stackers touch Holdout.

---

## 2. Independent Reproduction of Holdout LogLoss & Transaction-Cost Economics

Re-calculated directly from persisted prediction arrays (`ni04_preds_{track}.npz`) without re-reading summary JSONs:
- **Predictive Metrics (`LogLoss`):** Every NI-04 reported holdout `log_loss` (`LightGBM_V2`, `XGBoost_V2`, `ResMLP`, `Causal1DTCN`, `CompactGRU`, `CompactLSTM`, `EmpiricalPrior`, `StatisticalRuleBaseline`, `UniformRandom`) matched independent `sklearn.metrics.log_loss` computation within `< 1e-4` across all three tracks.
- **Economic Expectancy After Costs (`1x` & `1.5x`):** Independently reproduced `LightGBM_V2` holdout expectancy after `round_trip_cost_bps` (`12.0` bps Crypto/NSE, `4.0` bps FX) at both `1.0x` and `1.5x` cost multipliers on every track within `< 0.01 bps` rounding tolerance. Both V2 tree baselines (`-4.291` / `-3.791` / `-13.954 bps` at `1x`) and ensembles lose money on unfiltered directional trading.

---

## 3. Multiple-Comparison Control (`Benjamini-Hochberg FDR` Analysis)

NI-06 and NI-09 evaluated `11` paired stationary block-bootstrap hypotheses (`expected_block_len=5`, grouped by UTC timestamp) comparing ensembles against recalibrated `LightGBM_V2`. Applying Benjamini-Hochberg False Discovery Rate (BH-FDR) control at $\alpha = 0.05$:

| Hypothesis Tested (`ΔLogLoss vs LightGBM_V2`) | Raw Two-Sided `p` | BH-FDR Adjusted `q` | Significant after FDR (`q <= 0.05`)? |
| :--- | :---: | :---: | :---: |
| `NI09_WF_forex_1h_h4_dLL` (`5` folds, `n=72,420`) | `0.0025` | **`0.0206`** | **YES** |
| `NI06_Forex_ValWeighted_dLL` (`n=19,268`) | `0.0050` | **`0.0206`** | **YES** |
| `NI06_Forex_MetaStacker_dLL` (`n=19,268`) | `0.0075` | **`0.0206`** | **YES** |
| `NI06_Forex_SimpleAvg_dLL` (`n=19,268`) | `0.0075` | **`0.0206`** | **YES** |
| `NI06_NSE_SimpleAvg_dLL` (`n=6,970`) | `0.0225` | **`0.0495`** | **YES** |
| `NI06_Crypto_ValWeighted_dLL` (`n=16,095`) | `0.0350` | `0.0642` | *Marginal (`q=0.064`; note `ΔBrier` raw `p=0.0025`)* |
| `NI09_WF_crypto_1h_h4_dLL` (`5` folds, `n=48,475`) | `0.3750` | `0.5893` | No (Calibration `ECE` improvement `0.00747 vs 0.01181`) |
| `NI06_NSE_ValWeighted_dLL` (`n=6,970`) | `0.5800` | `0.7975` | No |
| `NI06_Crypto_SimpleAvg_dLL` | `0.7300` | `0.8922` | No |
| `NI09_WF_nse_5m_h3_dLL` (`4` folds, `n=20,904`) | `0.8325` | `0.9158` | No (`90`-day sample insufficient) |
| `NI06_Crypto_MetaStacker_dLL` | `0.9900` | `0.9900` | No |

**Scientific Audit Takeaway:** Even after conservative BH-FDR multiple-comparison adjustment, Tree+Neural ensembles retain statistically verified probability-refinement improvements on Forex (`q = 0.0206` both holdout & 5-fold expanding walk-forward) and NSE holdout (`q = 0.0495`). As required by Section 3, improved LogLoss/Brier scores **do not** imply economic profitability — post-cost directional expectancy remains negative across markets.

**Section 3 Finding:** **PASS** — Datasets, chronological purges, forward returns, costs, and metrics reproduced independently with honest BH-FDR qualification.
