# JARVIS + DualMind: Accuracy & Impact Evaluation Experiment Plan

**Experiment Protocol Version:** `1.0.0-PROD`  
**Classification:** Scientific Verification & Statistical Validation Framework  
**Status:** Protocol Formally Defined — Pending Execution Authorization  
**Authoritative Repositories:**  
- Test Harness & Ledgers (JARVIS): `D:\ant\learning\accuracy_evaluator.py`, `D:\ant\learning\ledger.py`  
- Model Orchestration (DualMind): `D:\DualMind\intelligence\orchestrator.py`  
**Execution Sandbox:** Strictly Isolated from Live Trading (`D:\jweb` Permanently Excluded)

---

## 1. Executive Summary & Research Objectives

The purpose of this scientific verification experiment is to rigorously quantify the incremental value, calibration accuracy, risk-reduction efficiency, and financial impact of integrating **DualMind AI Multi-Agent Red-Teaming** into the **JARVIS Trading Platform**.

```
+---------------------------------------------------------------------------------------------------+
|                                       CORE SCIENTIFIC QUESTION                                    |
|                                                                                                   |
| Does incorporating an independent, qualitative multi-agent critique layer (DualMind) into a       |
| quantitative trading pipeline (JARVIS) significantly improve net expectancy and reduce false-     |
| positive trade entries without imposing unacceptable alpha drag or execution latency?             |
+---------------------------------------------------------------------------------------------------+
```

### 1.1 Formal Statistical Hypotheses
Let:
- $\mu_{\text{Baseline}}$ denote the mean trade net expectancy of the pure quantitative JARVIS engine.
- $\mu_{\text{Hybrid}}$ denote the mean trade net expectancy of the JARVIS + DualMind hybrid architecture.
- $BS_{\text{Baseline}}$ and $BS_{\text{Hybrid}}$ denote the multiclass Brier scores.
- $FPR$ denote the false positive rate (entering losing trades).

```
+---------------------------------------------------------------------------------------------------+
| HYPOTHESIS TESTING FRAMEWORK                                                                      |
+---------------------------------------------------------------------------------------------------+
| Null Hypothesis (H0):                                                                             |
| The DualMind qualitative critique layer provides no statistically significant improvement         |
| to trade expectancy or calibration accuracy:                                                      |
|       H0: mu_Hybrid <= mu_Baseline  AND  BS_Hybrid >= BS_Baseline                                 |
|                                                                                                   |
| Alternative Hypothesis (H1):                                                                      |
| The DualMind critique layer significantly reduces false positives and improves risk-adjusted      |
| expectancy while lowering the Brier score at the alpha = 0.01 significance level:                  |
|       H1: mu_Hybrid > mu_Baseline   AND  BS_Hybrid < BS_Baseline   (p < 0.01)                     |
+---------------------------------------------------------------------------------------------------+
```

---

## 2. Experimental Design & Methodology

The validation study is structured as a **Two-Arm Matched-Pair Controlled Experiment** executed over identical market data streams.

```mermaid
flowchart TD
    DATA["Synchronized Market Feed<br/>(10 Liquid NSE Equities: RELIANCE, TCS, INFY, etc.)"] --> FEAT["JARVIS Feature Pipeline<br/>(60+ Stationary Features)"]
    FEAT --> QUANT["LightGBM Champion Model + Signal Fusion<br/>P(Buy), P(Sell), Risk Envelope"]
    
    QUANT --> SPLIT{"Identical Signal Stream"}
    
    subgraph ARM_A["Control Arm (Baseline: Pure JARVIS)"]
        direction TB
        EXEC_A["Direct Execution Gate<br/>No Qualitative Veto"] --> PAPER_A["Paper Broker Simulation A<br/>Full Position Sizing (1.0x)<br/>6 bps Friction & Slippage"]
        PAPER_A --> LEDGER_A["Baseline Ledger Record"]
    end
    
    subgraph ARM_B["Treatment Arm (Hybrid: JARVIS + DualMind)"]
        direction TB
        DISPATCH["DualMind Bridge Dispatch<br/>JarvisIntelligenceRequestV1"] --> DEBATE["Multi-Agent Debate<br/>Primary Analyst vs Critic"]
        DEBATE --> CRITIQUE["Structured Critique<br/>DualMindCritiqueResponseV1"]
        CRITIQUE --> GATE["Hybrid Decision Gate<br/>Sizing Multiplier: 0.0x to 1.25x"]
        GATE --> PAPER_B["Paper Broker Simulation B<br/>Dynamic Sizing & Veto Applied<br/>6 bps Friction & Slippage"]
        PAPER_B --> LEDGER_B["Hybrid Ledger Record"]
    end
    
    SPLIT --> ARM_A
    SPLIT --> ARM_B
    
    LEDGER_A --> EVAL["Autonomous Outcome Resolution (MFE / MAE / Brier)"]
    LEDGER_B --> EVAL
    
    EVAL --> STATS["Statistical Significance Tests<br/>McNemar's Chi-Square + Wilcoxon Signed-Rank"]
```

### 2.1 Study Phases

#### Phase 1: Walk-Forward Historical Replay (In-Sample / Out-of-Sample)
- **Dataset:** 12 months of high-resolution 5-minute OHLCV tick-reconstructed candle data across 10 liquid NSE equities.
- **Leakage Prevention:** Strict walk-forward temporal isolation adhering to P0 lookahead boundaries; zero future data leakage.
- **Debate Mode:** Offline batch orchestration via local models with deterministic seeds.

#### Phase 2: Prospective Shadow Paper Trading (Live Validation)
- **Dataset:** Forward testing on live NSE market hours ($09:15 - 15:30\text{ IST}$) for 20 consecutive trading days.
- **Accounting Invariants:** Entry and exit fees charged exactly once; realistic slippage model ($0.05\%$ or spread-based); cash balance tracked strictly via [paper_broker.py](file:///D:/ant/core/accounting/paper_broker.py).
- **Latency Monitoring:** Exact millisecond round-trip profiling for all DualMind bridge interactions.

---

## 3. Sample Size Determination & Statistical Power

To guarantee high scientific validity and avoid statistical noise, sample size requirements are derived via power analysis for paired proportion comparisons.

### 3.1 Power Analysis Parameters
- **Type I Error Rate ($\alpha$):** $0.01$ ($99\%$ confidence level).
- **Statistical Power ($1 - \beta$):** $0.90$ ($90\%$ probability of detecting true effect).
- **Baseline Win Rate:** $52.0\%$.
- **Target Treatment Win Rate:** $57.0\%$ ($+5.0\%$ absolute win rate improvement via false positive filtering).
- **Expected Discordant Pair Ratio ($p_{12} / p_{21}$):** $1.75$.

$$\text{Minimum Sample Size } N \ge \frac{\left( Z_{\alpha/2} \sqrt{2 \bar{p}(1-\bar{p})} + Z_{\beta} \sqrt{p_1(1-p_1) + p_2(1-p_2)} \right)^2}{(p_1 - p_2)^2} \approx 385 \text{ closed trades}$$

> [!IMPORTANT]
> The evaluation suite must record a minimum of **$N = 400$ evaluated trades** per arm before drawing final conclusions. An experiment with fewer than 385 outcomes is considered **statistically underpowered** and cannot be used for production promotion.

---

## 4. Comprehensive Evaluation Metrics

The experimental harness in [accuracy_evaluator.py](file:///D:/ant/learning/accuracy_evaluator.py) must compute the following metrics across both arms:

```
+------------------------------------+--------------------------------------------------------------+
| Metric Category                    | Exact Mathematical Formulation                               |
+------------------------------------+--------------------------------------------------------------+
| Directional Accuracy (Win Rate)    | WR = (Total Winning Trades) / (Total Closed Trades)          |
| Multiclass Brier Score             | BS = (1/N) * sum_i sum_k (p_{i,k} - y_{i,k})^2               |
| Signal Precision (BUY)             | Precision = TP / (TP + FP)                                   |
| Signal Recall (BUY)                | Recall = TP / (TP + FN)                                      |
| Signal F1-Score                    | F1 = 2 * (Precision * Recall) / (Precision + Recall)         |
| False Positive Veto Efficiency     | FP_Veto% = (Losing Trades Vetoed) / (Total Baseline Losers)  |
| Alpha Drag Rate (Erroneous Veto)   | Drag% = (Winning Trades Vetoed) / (Total Baseline Winners)   |
| Profit Factor                      | PF = (Gross Profits) / (Gross Losses)                        |
| Net Expectancy per Trade           | E = (WR * Avg_Win) - ((1 - WR) * Avg_Loss) - Friction        |
| Maximum Drawdown (MDD)             | MDD = max_{t} [(Peak_t - Valley_t) / Peak_t]                 |
| Sharpe Ratio (Annualized)          | Sharpe = sqrt(252) * [Mean(R_daily) - R_f] / Std(R_daily)    |
+------------------------------------+--------------------------------------------------------------+
```

### 4.1 Brier Score Calibration Detail
The Brier score measures the accuracy of probabilistic forecasts:
$$BS = \frac{1}{N} \sum_{i=1}^N \left( (p_{i,\text{BUY}} - y_{i,\text{BUY}})^2 + (p_{i,\text{SELL}} - y_{i,\text{SELL}})^2 + (p_{i,\text{HOLD}} - y_{i,\text{HOLD}})^2 \right)$$
where $y_{i,k} \in \{0, 1\}$ represents the ground-truth outcome determined at the resolution deadline. A lower Brier score represents superior probability calibration.

### 4.2 False Positive Reduction vs. Alpha Drag Trade-Off
A core danger of any red-team critique engine is **over-cautiousness** (alpha drag):
- **Desired Outcome (Veto Specificity):** DualMind identifies a bull trap or liquidity vacuum and vetos a trade that would have hit its stop-loss.
- **Pathological Outcome (Alpha Drag):** DualMind raises generic, vague concerns and vetos a trade that would have reached its profit target.

```
                                  +---------------------------------------+
                                  |         BASELINE OUTCOME              |
                                  |      (What pure JARVIS did)           |
                                  +-------------------+-------------------+
                                                      |
                         +----------------------------+----------------------------+
                         |                                                         |
                         v                                                         v
                +-----------------+                                       +-----------------+
                |   LOSING TRADE  |                                       |  WINNING TRADE  |
                +--------+--------+                                       +--------+--------+
                         |                                                         |
        +----------------+----------------+                       +----------------+----------------+
        |                                 |                       |                                 |
        v                                 v                       v                                 v
+---------------+                 +---------------+       +---------------+                 +---------------+
|   DUALMIND    |                 |   DUALMIND    |       |   DUALMIND    |                 |   DUALMIND    |
|   SUPPORT     |                 |   CHALLENGE   |       |   SUPPORT     |                 |   CHALLENGE   |
| (Loss Taken)  |                 | (VETO -> SAVE)|       | (Win Captured)|                 | (ALPHA DRAG)  |
+---------------+                 +---------------+       +---------------+                 +---------------+
  Neutral Impact                   HIGH POSITIVE            HIGH POSITIVE                     HIGH NEGATIVE
                                   (Saved Capital)          (Captured Profit)                 (Missed Winner)
```

The experiment enforces the **Alpha Drag Ratio Invariant**:
$$\text{Veto Efficacy Ratio} = \frac{\text{Capital Saved from Valid Vetoes}}{\text{Gains Missed from Erroneous Vetoes}} \ge 2.50$$
DualMind must save at least **\$2.50 in losses for every \$1.00 of missed profit** to justify its deployment.

---

## 5. Multi-Dimensional Stratification Analysis

Aggregated metrics can obscure performance degradation in specific environments. All outcomes must be stratified across three primary axes:

### 5.1 Axis A: Market Regime Stratification
1. **Bullish Trending:** 50-period EMA > 200-period EMA; ADX > 25.
2. **Bearish Trending:** 50-period EMA < 200-period EMA; ADX > 25.
3. **High Volatility Choppy:** ATR-14 in top decile; frequent bar reversals; ADX < 18.
4. **Low Volatility Ranging:** Bollinger Band width in lowest decile; price oscillating near VWAP.

*Anticipated Result:* DualMind is expected to deliver its highest alpha in **High Volatility Choppy** regimes by vetoing false breakout signals.

### 5.2 Axis B: Intraday Session Phase Stratification
1. **Morning Open Drive ($09:15 - 10:15\text{ IST}$):** Extreme volume, price discovery, high spread volatility.
2. **Mid-Day Consolidation ($10:15 - 14:00\text{ IST}$):** Lower liquidity, institutional drift, false continuations.
3. **Afternoon Closing Run ($14:00 - 15:30\text{ IST}$):** Intraday square-offs, momentum acceleration.

### 5.3 Axis C: Asset Volatility Quartile
- **Quartile 1 (Low Beta):** TCS, HDFCBANK, ITC.
- **Quartile 4 (High Beta):** RELIANCE, ICICIBANK, BHARTIARTL.

---

## 6. Statistical Significance Testing Protocol

To eliminate random variance, two formal non-parametric statistical tests must be applied to the paired outcome distribution:

### 6.1 McNemar’s Test for Paired Binary Classifications
Evaluates whether the difference in win/loss classifications between Baseline and Hybrid is statistically significant.

Construct the $2 \times 2$ Contingency Table:
```
                       Hybrid Arm (Treatment B)
                      | Win (1)          | Loss (0)
----------------------+------------------+------------------
Baseline Arm  Win (1) | a (Both Won)     | b (Baseline Won)
(Control A)   Loss (0)| c (Hybrid Won)   | d (Both Lost)
```

Compute the continuity-corrected Chi-Square statistic:
$$\chi^2 = \frac{(|b - c| - 1)^2}{b + c}, \quad \text{degrees of freedom } df = 1$$

- **Rejection Criterion:** If $\chi^2 > 6.635$ ($p < 0.01$), reject $H_0$ and conclude that the performance difference is statistically significant at the $99\%$ confidence level.

### 6.2 Wilcoxon Signed-Rank Test for Paired P&L Differences
Evaluates whether the continuous trade-by-trade P&L distribution of the Hybrid arm stochastically dominates the Baseline arm without assuming normally distributed returns.

Let $d_i = \text{PnL}_{\text{Hybrid}, i} - \text{PnL}_{\text{Baseline}, i}$.
1. Exclude all pairs where $d_i = 0$.
2. Rank absolute differences $|d_i|$ in ascending order from $1$ to $N_r$.
3. Assign signed ranks and calculate test statistic $W$:
$$W = \sum_{i=1}^{N_r} \left[ \text{sgn}(d_i) \cdot \text{Rank}(|d_i|) \right]$$
- **Rejection Criterion:** If asymptotic two-tailed $p$-value $< 0.01$, reject $H_0$.

---

## 7. Computational Resource Budgeting & Latency Profile

The experiment must monitor system overhead to verify operational viability.

```
+------------------------------------+--------------------------+-------------------------------------------+
| Hardware / Execution Metric        | Budget / Ceiling         | Expected Benchmark (Ollama 14B Q4_K_M)    |
+------------------------------------+--------------------------+-------------------------------------------+
| Dedicated GPU VRAM Footprint       | <= 12.0 GB               | 8.8 GB (DeepSeek-R1-14B)                  |
| System RAM Consumption             | <= 16.0 GB               | 6.2 GB total system footprint             |
| Tokens Generated per Evaluation    | <= 2,500 tokens          | ~1,650 tokens (2 rounds debate + synth)   |
| Total Critique Latency (Intraday)  | <= 3,000 ms              | 1,850 ms - 2,400 ms                       |
| CPU Utilization Spike              | <= 40% on 8-core CPU     | 18% - 24%                                 |
| Cloud API Cost per 1,000 Trades    | $0.00 (Local First)      | $0.00 (Zero cloud egress)                 |
+------------------------------------+--------------------------+-------------------------------------------+
```

---

## 8. Go / No-Go Production Acceptance Thresholds

The integration architecture will be approved for production deployment **only** if all seven gates are met:

```
+----+------------------------------------+-----------------------------+-------------------------------+
| ID | Decision Metric                    | Minimum Acceptance Standard | Critical Fail-Closed Condition|
+----+------------------------------------+-----------------------------+-------------------------------+
| G1 | Sample Size Completeness           | N >= 400 closed trades      | Reject if N < 385 trades      |
| G2 | Net Win Rate Delta                 | Delta WR >= +3.0%           | Reject if Delta WR <= 0.0%    |
| G3 | Multiclass Brier Score Improvement | Delta BS <= -0.020          | Reject if Delta BS >= 0.000   |
| G4 | Veto Efficacy Ratio                | Ratio >= 2.50x              | Reject if Ratio < 2.00x       |
| G5 | Statistical Significance           | p < 0.01 (McNemar & Wilcoxon)| Reject if p >= 0.05          |
| G6 | Intraday P95 Latency               | P95 <= 3,000 ms             | Reject if P95 > 4,500 ms      |
| G7 | System Degradation Recovery        | 100% graceful fallback      | Reject if unhandled exception |
+----+------------------------------------+-----------------------------+-------------------------------+
```

---

## 9. Execution Schedule & Deliverable Milestones

1. **Step 1: Test Suite Harness Setup:**
   - Configure `tests/test_hybrid_experiment_harness.py` to record parallel ledger streams.
2. **Step 2: Historical Walk-Forward Simulation (Days 1–3):**
   - Execute 400 simulated trades across the 10-stock NSE test universe.
3. **Step 3: Prospective Live Paper Replay (Days 4–24):**
   - Collect 20 trading days of real-time shadow execution.
4. **Step 4: Statistical Audit & Final Verdict:**
   - Generate automated report `JARVIS_DUALMIND_EXPERIMENT_RESULTS.md` with contingency tables, $p$-values, and go/no-go recommendation.
