# JARVIS Neural Intelligence — Standardized Benchmarking Design (NI-01)

**Report:** 5 of 8 (`NI01_BENCHMARKING_DESIGN.md`)  
**Scope:** Directive Section 6 (Experimental Design Only — Zero Training or Artifact Generation Performed in NI-01)

---

## 1. Benchmark Design Principles (`VERIFIED` Baseline Context)

Current JARVIS evaluations cannot support fair model comparison because:
- [`ContinuousLearningController`](file:///d:/ant/learning/controller.py#L1387) and [`AutonomousLearningOrchestrator`](file:///d:/ant/learning/orchestrator.py#L602) evaluate on mixed-market, mixed-horizon ledger rows (`300s–86400s`), where candidate runs refit an unpurged 70/30 split ([`orchestrator.py#L675-L693`](file:///d:/ant/learning/orchestrator.py#L675-L693)).
- [`InstitutionalModelEvaluator`](file:///d:/ant/learning/accuracy_evaluator.py#L400) enforces an unachievable `target_accuracy = 0.95` while [`ProbabilityCalibrationEvaluator`](file:///d:/ant/learning/calibration_evaluator.py#L100) uses an inverted class mapping (`["BUY", "SELL", "HOLD"]` vs `[0=SELL, 1=NEUTRAL, 2=BUY]`).
- [`DualMindImpactExperiment.run_comparative_study`](file:///d:/ant/learning/dualmind_impact_experiment.py#L94-L227) returns hardcoded static benchmark numbers (`56.80%`, `63.20%`, `64.10%`).

Every NI-04 / NI-05 experiment MUST follow the standardized fair comparison protocol below.

---

## 2. Experimental Parity Controls (Identical Conditions Across All Models)

Every evaluated model must run over the **exact same frozen dataset bundle** (per market track):

| Dimension | Enforced Parity Standard |
| :--- | :--- |
| **Candidate Models Benchmarked** | 1. **Production Baseline (`UniformRandomBaselineModel`, `MajorityClassBaselineModel`, `StatisticalBaselineModel`)**<br>2. **Existing Champion & Retrained Tabular Champion (`LightGBMPredictor` with NI-02 features & val calibration)**<br>3. **XGBoost Tabular Challenger** (`xgboost==3.4.1` already installed in `.venv`)<br>4. **ResMLP** (NI-04 Priority 1)<br>5. **Causal 1D TCN** (NI-04 Priority 2)<br>6. **GRU / LSTM** (NI-04/05 conditional on contiguous `>=50k` bar corpus)<br>7. **Transformer-lite** (NI-05 conditional on `>=100k` clean bar corpus)<br>8. **DAE Anomaly Gate** (tested as an uncertainty/abstention filter atop identical directional signals!) |
| **Isolated Market Tracks** | **Track A (India Equities):** Approved liquid NSE/BSE cash universe (explicit point-in-time constituent list).<br>**Track B (Liquid Forex):** Strictly 7-pair `APPROVED_FX_SYMBOLS` (`EURUSD, GBPUSD, USDCHF, AUDUSD, USDCAD, EURGBP, EURCHF`, [`forex_contract.py#L24-L26`](file:///d:/ant/data/contracts/forex_contract.py#L24-L26)).<br>**Track C (Spot Crypto):** Liquid USD/USDT pairs (BTC/ETH majors).<br>**Track D (Quotex Research-Only Sandbox):** Isolated imported CSV/JSON datasets ONLY (never merged into Tracks A–C; zero execution modeling). |
| **Canonical Labels & Horizons** | Fixed bar cadence & horizon per track (e.g., `5m` bars -> `15m` (`+3` bars) intraday NSE; `1h` bars -> `4h`/`1d` FX). Standardized class contract: **`0 = SELL, 1 = NEUTRAL, 2 = BUY`**, labeled via cost-adjusted volatility-scaled barriers (`+/- k * NATR_14`, deadzone absorbing round-trip friction). |
| **Identical Feature Timestamps & Schema** | Every bar `t` uses strictly `is_closed=True` OHLCV up to close time `t` plus backward `asof`-completed HTF indicators (`t_htf_close <= t`). All models consume the exact same stationarized `v2.0.0` feature matrix (sequence models take `X[t-T+1 : t]` per single instrument; tabular/tree models take `X[t]` + lagged summary cols — optional ablation separates feature-history vs sequence architecture gain). |
| **Split, Purge & Embargo Protocol** | Expanding/Rolling Purged Walk-Forward CV (`K >= 5` chronological folds) inside `Train+Val`, plus a **single locked Untouched Holdout Test Period** at the tail. Every fold boundary enforces: `purge >= max_label_horizon` AND `embargo >= max(horizon, 0.01 * N)` AND per-fold `Train`-only scaler + `Val`-only post-hoc calibrator fitting. |
| **Transaction Cost & Execution Assumptions** | **Track A (NSE):** `INDIAN_EQUITY_TRANSACTION_COST_BPS = 6.0` bps per side ([`accuracy_evaluator.py#L47`](file:///d:/ant/learning/accuracy_evaluator.py#L47)) = `12.0 bps` round-trip slippage/brokerage/STT proxy.<br>**Track B (Forex):** Simulated Bid/Ask half-spread + slippage + `$3.00 / lot / side` commission ([`forex/paper/execution.py`](file:///d:/ant/forex/paper/execution.py)). Trades triggered only at `bar[t+1].open` (or executable Bid/Ask after signal close), never `bar[t].close` if intrabar lookahead exists. |

---

## 3. Comprehensive Evaluation Metrics Suite

**Core Rule:** **Raw accuracy MUST NEVER be used as the primary selection metric.** On skewed financial datasets (`e.g., manifest_491A664D4E28` `64.8%` SELL / `6.0%` BUY), trivial majority-class collapse yields inflated accuracy while failing risk/calibration checks.

### 6.A Predictive & Calibration Metrics (All Evaluated on Untouched Holdout + Walk-Forward OOS)

| Metric | Definition & Computation Standard | Gate / Diagnostic Purpose |
| :--- | :--- | :--- |
| **Log Loss (Cross-Entropy)** | $-\frac{1}{N}\sum_i \log(\hat{p}_{i, y_i})$ using true `[0=SELL,1=NEUTRAL,2=BUY]` | Proper strictly scoring rule penalizing overconfident errors; primary optimization & comparative test target. |
| **Multiclass Brier Score** | $\frac{1}{N}\sum_i \sum_{c=0}^{2} (\hat{p}_{i,c} - \mathbb{1}_{y_i=c})^2$ vs empirical prior & LightGBM champion | Joint calibration + refinement accuracy; required by [`paper_trading/evaluator.py`](file:///d:/ant/paper_trading/evaluator.py). |
| **Expected & Max Calibration Error (ECE / MCE)** | Weighted bin gap across `[1/3, 1.0]` confidence intervals (`10` equal-mass / adaptive bins) | Proves predicted probability matches empirical hit rate (`ECE <= 0.05` target calibration). |
| **Balanced Accuracy & Macro-F1** | Mean per-class recall & unweighted mean F1 across `{SELL, NEUTRAL, BUY}` | Exposes class collapse (`e.g., predicting NEUTRAL or SELL 95% of bars`). |
| **Per-Class Precision / Recall** | Computed separately for `BUY`, `SELL`, and `NEUTRAL` + active directional coverage `%` | Verifies actionable trade signals remain profitable after abstention thresholds. |
| **One-vs-Rest ROC-AUC & PR-AUC** | OvR AUC for `BUY vs rest` and `SELL vs rest`, plus Precision-Recall AUC | Measures ranking discrimination invariant to decision thresholds. |
| **Standard Multiclass Accuracy (with 95% Wilson CI)** | Reference continuity metric with [`calculate_wilson_confidence_interval`](file:///d:/ant/learning/accuracy_evaluator.py#L50-L75) | Reported with CI alongside Balanced Accuracy; never used alone. |

### 6.B Trading-Relevant Economic Metrics (After Costs & Spreads)

| Metric | Definition & Breakdown Rules |
| :--- | :--- |
| **Net Expectancy per Trade (bps / %)** | Mean net realized return across non-`NO_TRADE` executed decisions minus round-trip costs (`bps` and `%`). Must be strictly positive (`> 0`) after costs AND beat random/majority timing. |
| **Profit Factor** | $\frac{\sum \max(0, r_{\text{net}})}{\sum |\min(0, r_{\text{net}})|}$ over executed signals (with bootstrap CI). |
| **Maximum Drawdown (%)** | Peak-to-trough equity drawdown over sequential chronological trade & portfolio curve. |
| **Sharpe & Sortino Ratios (Cost-Adjusted)** | Annualized mean excess return / std dev (Sharpe) and / downside deviation (Sortino) computed strictly on uniform-calendar net portfolio return series (NOT per-trade count!). |
| **Turnover & Trade Frequency** | Total entries/exits per trading day, average holding duration, and `%` active `BUY`/`SELL` vs `NO_TRADE` abstention rate. High turnover that gets wiped out at `2x` friction sensitivity fails. |
| **Win/Loss Distribution** | Win rate %, mean win vs mean loss payoff ratio, 5th/95th percentile tail losses, MFE/MAE ratio. |
| **Stratified Slicing (Mandatory)** | Every metric above MUST be reported disaggregated by: **(1) Individual Instrument** (to ensure 1 volatile stock/pair does not mask systemic failure) and **(2) Market Regime** (`CanonicalMarketRegime` / corrected `MarketRegimeDetector` trend & volatility bins). |

### 6.C Reliability, Stability & Operational Metrics

| Metric | Definition & Measurement Protocol |
| :--- | :--- |
| **Inference Latency (`p50 / p95 / p99`)** | Single-instrument bar inference and `50`-symbol market scan CPU execution time on `Ryzen 5 5600H` (must preserve desktop UI smoothness: `< 10 ms` per instrument target for active champions). |
| **Memory & VRAM Footprint** | Host RSS RAM delta during inference (target `< 250 MB` additional over base desktop process) and training peak VRAM (`< 3,500 MiB` on `RTX 3050 4096 MiB`). |
| **CPU / GPU Utilization** | Sustained worker CPU `%` during periodic inference loops; thread-count pinning (`intra_op` / `inter_op`). |
| **Failure & Abstention Telemetry** | Runtime exception count, NaN/Inf schema rejection rate, missing-history fallback count (`must = 0` for silent fallback!), valid prediction availability `%`. |
| **Calibration Stability** | Rolling 14-day / fold-to-fold standard deviation of ECE, Brier Score, and net expectancy across walk-forward splits. |
| **Drift Sensitivity** | Rate of PSI (`>= 0.20`) / KS feature drift alerts ([`drift_governance.py`](file:///d:/ant/learning/drift_governance.py)) and reconstruction-error spike sensitivity vs realized OOS performance decay. |

---

## 4. Statistical Significance & Anti-False-Discovery Rules

1. **Clustered Stationary Block Bootstrap ([`accuracy_evaluator.py#L78-L100`](file:///d:/ant/learning/accuracy_evaluator.py#L78-L100)):** Compute 95% confidence intervals for mean LogLoss difference $\Delta \mathcal{L} = \mathcal{L}_{\text{neural}} - \mathcal{L}_{\text{champion}}$, Brier difference $\Delta \text{Brier}$, and net expectancy difference $\Delta \mathbb{E}[r_{\text{net}}]$ by resampling **complete timestamp clusters** to preserve both cross-sectional market correlation and temporal autocorrelation.
2. **Paired Differential Testing (Diebold-Mariano / Wilcoxon on Daily Fold Losses):** A neural model beats the existing tabular baseline ONLY if $\Delta \text{Brier} < 0$ or $\Delta \text{LogLoss} < 0$ is statistically significant at two-sided $\alpha \le 0.05$ across holdout/walk-forward clusters **and** survives `1.5x` transaction-cost stress without negative net expectancy.
3. **Multiple-Hypothesis Correction (`Deflated Sharpe / Benjamini-Hochberg`):** Record total architecture/hyperparameter trial count $M$ explored during NI-04/NI-05; discount nominal Sharpe / p-values for multiple testing across all tried architectures before any model advances from `EXPERIMENTAL` to `VALIDATED`.
