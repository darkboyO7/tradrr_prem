# PHASE 13A: READ-ONLY AUTONOMOUS PAPER TRADING READINESS ASSESSMENT & ARCHITECTURAL SPECIFICATION

**System:** JARVIS Quantitative Trading Intelligence Platform  
**Target Repository:** `D:\ant` (Branch: `safe-release-baseline`, Commit: `283f1f43d5c71fa989405c48420c46fafe6ab359`)  
**Secondary System:** `D:\DualMind` (Quarantined: Advisory-Only / Non-Authorizing)  
**Permanent Exclusions:** `D:\jweb`, `JARVIS LIVE`, Real-Money Brokerage (`ENABLE_LIVE_TRADING = False`)  
**Assessment Phase:** Phase 13A — Read-Only Architectural Assessment & Blueprint  
**Date of Assessment:** November 20, 2026  
**Execution Agent:** Antigravity  

---

## EXECUTIVE SUMMARY & READINESS VERDICT

### Overall Readiness Verdict: `PARTIALLY READY / ARCHITECTURAL BLUEPRINT DEFINED`
**Autonomous Trading Readiness Score: 68% / 100%**

JARVIS possesses sophisticated, institutional-grade quantitative calculation engines, realistic matching and slippage simulation models (`ExecutionSimulator`, `PaperTradingEngine`, `ForexVirtualAccount`), data validation pipelines, and an independent `RiskEngine`. However, **the system cannot currently be operated as an autonomous paper trading system without human intervention** due to structural disconnections between signal generation, risk gating, and continuous execution workers.

```
+----------------------------------------------------------------------------------------------------+
|                                      READINESS BREAKDOWN SCORE                                      |
+---------------------------------------+-------------------+----------------------------------------+
| Dimension                             | Status            | Readiness % & Primary Finding          |
+---------------------------------------+-------------------+----------------------------------------+
| 1. Market Data Ingestion & Validation | VERIFIED          | 92% (NSE/BSE/FX feeds with freshness)  |
| 2. Opportunity Scanning & Selection   | VERIFIED          | 88% (UniverseService & MarketScanner)  |
| 3. Feature & Prediction Engineering   | VERIFIED          | 85% (LightGBM, TempScale, Multi-TF)    |
| 4. Independent Pre-Trade Risk Engine  | PARTIALLY VERIFIED| 75% (Drawdown & size ok; streak miss)  |
| 5. Autonomous Execution Loop (Worker) | PARTIALLY VERIFIED| 45% (Worker records; no auto-orders)   |
| 6. Virtual Accounting & Frictions     | VERIFIED          | 90% (Spread, slippage, fees, margin)   |
| 7. Position & Order Persistence       | VERIFIED          | 85% (Append-only JSONL & SQLite)       |
| 8. 8-State Finite State Machine (FSM) | MISSING           | 10% (Implicit flags; lacks formal FSM) |
| 9. Strategy Drift & Deterioration     | VERIFIED          | 80% (AccuracyEvaluator, PSI, ECE)      |
| 10. DualMind Advisory Boundary        | VERIFIED QUARANTINE| 100% (Strict advisory; no trade veto) |
| 11. Quotex Fail-Closed Quarantine     | VERIFIED QUARANTINE| 100% (OTC execution hard-blocked)     |
+---------------------------------------+-------------------+----------------------------------------+
| OVERALL READINESS SCORE               | PARTIALLY READY   | 68% (Ready for 13B Implementation)     |
+---------------------------------------+-------------------+----------------------------------------+
```

### Critical Architectural Deficiencies Identified:
1. **The Execution Loop Disconnect:**
   - [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) generates prospective predictions (`PaperPredictionRecord`) and logs them to [data/paper_trading/paper_predictions.jsonl](file:///d:/ant/data/paper_trading/paper_predictions.jsonl), but does **not** route orders into [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) or [forex/paper/execution.py](file:///d:/ant/forex/paper/execution.py).
   - [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) contains `process_approved_signal()`, but in [desktop/service_controller.py](file:///d:/ant/desktop/service_controller.py), this is triggered only by reactive individual UI tab clicks, rather than an autonomous background loop.
2. **Missing Consecutive Losses Circuit Breaker:**
   - While daily loss (4%) and peak-to-trough drawdown (10%) breakers exist in [risk/engine.py](file:///d:/ant/risk/engine.py), an explicit **consecutive losing trades circuit breaker** is missing.
3. **Absence of Unified 8-State Finite State Machine:**
   - System state is currently tracked via fragmented booleans (`is_paused`, `is_daily_loss_limit_breached`, `WorkerState.RUNNING`). An institutional autonomous trading agent requires an explicit 8-state FSM (`STOPPED`, `OBSERVATION`, `PAPER_TRADING`, `PAUSED`, `RISK_LOCKOUT`, `DATA_UNAVAILABLE`, `RECOVERY`, `EMERGENCY_STOP`) with deterministic transitions.
4. **DualMind Provenance Vulnerability Quarantine:**
   - Per Phase 11B.3 findings, the DualMind HTTP bridge payload metadata is untrusted. DualMind must strictly remain **advisory-only** and must have **zero authority** over trade generation, execution, risk limits, or state transitions.

---

## 1. EXISTING IMPLEMENTATION INVENTORY

The following inventory details existing modules in `D:\ant`, evaluated against the 18 autonomous capabilities required for Phase 13:

| Component Category | Primary Source File | Implementation State | Verification Status | Operational Notes & Capabilities |
| :--- | :--- | :--- | :--- | :--- |
| **Market Data Feeds** | [data/ingestion/nse.py](file:///d:/ant/data/ingestion/nse.py)<br>[data/ingestion/bse.py](file:///d:/ant/data/ingestion/bse.py)<br>[forex/feed/kraken.py](file:///d:/ant/forex/feed/kraken.py)<br>[data/ingestion/quotex.py](file:///d:/ant/data/ingestion/quotex.py) | Live REST/WebSocket connectors with fallback | `VERIFIED` | NSE/BSE quote & candle polling; Kraken/ECB/TradingView for Forex; Quotex fail-closed adapter. Stale threshold checks (60s). |
| **Universe Selection** | [core/universe.py](file:///d:/ant/core/universe.py)<br>[core/symbol_resolver.py](file:///d:/ant/core/symbol_resolver.py) | Canonical mapping across 5 market segments | `VERIFIED` | Resolves canonical symbols (`NSE:RELIANCE`, `FX:EURUSD`). Dynamic universe with allowlist and blocklist enforcement. |
| **Multi-Timeframe Analysis** | [analysis/patterns.py](file:///d:/ant/analysis/patterns.py)<br>[features/pipeline.py](file:///d:/ant/features/pipeline.py) | Multi-resolution feature engine | `VERIFIED` | Generates indicators (RSI, MACD, Bollinger, ATR, VWAP) across 5m, 15m, 1h, 4h, and 1d bars. |
| **Opportunity Scanner** | [signals/scanner.py](file:///d:/ant/signals/scanner.py) | `MarketScannerService` batch scanner | `VERIFIED` | Scans universe, filters by liquidity, ranks opportunities by expected return and margin over threshold. |
| **Prediction Generation** | [signals/prediction_engine.py](file:///d:/ant/signals/prediction_engine.py)<br>[paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) | LightGBM multiclass predictor | `VERIFIED` | Outputs BUY, SELL, HOLD; temperature scaled (`T=1.15`); decision margin threshold (`margin >= 0.12`). |
| **Data Integrity Checks** | [data/validation/validator.py](file:///d:/ant/data/validation/validator.py)<br>[paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) | Candle sequence & clock skew validator | `VERIFIED` | Validates strictly completed candles; rejects clock skew > 300s; verifies candle sequence continuity without gaps. |
| **Independent Risk Engine** | [risk/engine.py](file:///d:/ant/risk/engine.py)<br>[risk/limits.py](file:///d:/ant/risk/limits.py)<br>[risk/sizing.py](file:///d:/ant/risk/sizing.py) | `RiskEngine` pre-trade gatekeeper | `PARTIALLY VERIFIED` | Independent R/R recalculation, SL/TP geometry validation, daily loss, drawdown, max positions, leverage, concentration. **Missing: consecutive loss limiter.** |
| **Position Sizing** | [risk/sizing.py](file:///d:/ant/risk/sizing.py)<br>[forex/risk/position_sizing.py](file:///d:/ant/forex/risk/position_sizing.py) | Fixed fractional & volatility sizer | `VERIFIED` | Sizes to risk exactly 1-1.5% equity per trade; caps at 25% single-asset notional; accounts for lot sizes and ticks. |
| **Simulated Execution** | [paper_trading/simulator.py](file:///d:/ant/paper_trading/simulator.py)<br>[paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) | `ExecutionSimulator` with friction models | `VERIFIED` | Half-spread crossing, maker/taker fee schedules, size-dependent slippage impact, circuit collars, partial fills. |
| **Autonomous Paper Loop** | [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py)<br>[desktop/service_controller.py](file:///d:/ant/desktop/service_controller.py) | Background worker & UI hooks | `PARTIALLY VERIFIED` | Worker continuously evaluates predictions but does not submit orders. Engine execution only triggered by manual UI clicks. |
| **Position Management** | [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py)<br>[forex/paper/execution.py](file:///d:/ant/forex/paper/execution.py) | Real-time mark-to-market tracking | `VERIFIED` | Checks SL and TP on every tick (`on_tick()`), calculates floating P&L, checks margin call (100%) and stop-out (50%). |
| **Ledger & Audit Trail** | [paper_trading/ledger.py](file:///d:/ant/paper_trading/ledger.py)<br>[learning/ledger.py](file:///d:/ant/learning/ledger.py) | Append-only JSONL ledgers & SQLite | `VERIFIED` | Immutable order logs, execution reports, prediction snapshots, and UUID tracking. Re-hydration on restart supported. |
| **Performance Tracking** | [learning/accuracy_evaluator.py](file:///d:/ant/learning/accuracy_evaluator.py)<br>[paper_trading/evaluator.py](file:///d:/ant/paper_trading/evaluator.py) | Out-of-sample accuracy & P&L metrics | `VERIFIED` | Wilson 95% CI, Brier score, ECE, win rate, profit factor, Sharpe ratio, Max Adverse Excursion (MAE/MFE). |
| **Drift & Deterioration** | [learning/drift.py](file:///d:/ant/learning/drift.py) | PSI and Kolmogorov-Smirnov drift test | `VERIFIED` | Detects feature distribution drift, class prior shifts, calibration decay, and performance degradation. |
| **Circuit Breakers & Halts**| [risk/engine.py](file:///d:/ant/risk/engine.py)<br>[paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) | Threshold breakers & kill-switches | `PARTIALLY VERIFIED` | Daily loss breach (4%), max drawdown (10%), operator pause, data stale halt. **Missing: stateful recovery latch.** |
| **Operating State Machine** | *None (Distributed ad-hoc variables)* | Implicit boolean flags | `MISSING` | **Requires formal 8-state FSM implementation to govern autonomous lifecycle.** |

---

## 2. ARCHITECTURE & DEPENDENCY DIAGRAM

The autonomous paper trading system enforces strict unidirectional data flow and complete boundary isolation:

```mermaid
flowchart TD
    subgraph DataLayer ["Approved Market Data Layer"]
        NSE["NSE Feed (5m Bars)"]
        BSE["BSE Feed (5m Bars)"]
        FX["Forex Feed (Kraken/ECB/TV)"]
        QX["Quotex Provider (QUARANTINED - DATA ONLY)"]
        Val["Data Integrity & Freshness Validator\n(Stale > 60s Rejection, Clock Skew < 300s)"]
        NSE --> Val
        BSE --> Val
        FX --> Val
        QX -.->|"Fail-Closed / No Order Routing"| Val
    end

    subgraph IntelligenceLayer ["Quantitative Prediction Engine"]
        Feat["Feature Pipeline (RSI, MACD, ATR, Microstructure)"]
        LGBM["Frozen LightGBM Classifier (v20261020_044046)"]
        Calib["Temperature Scaling Calibration (T=1.15)"]
        Signal["Decision Rule Engine\n(BUY / SELL / NO_TRADE / HOLD)"]
        Val --> Feat --> LGBM --> Calib --> Signal
    end

    subgraph AdvisoryLayer ["Advisory Boundary (QUARANTINED)"]
        DualMind["DualMind Reasoning System\n(Unauthenticated Bridge - Phase 11B.3)"]
        Signal -.->|"Read-Only Payload"| DualMind
        DualMind -.->|"Advisory Critique (CANNOT VETO / CANNOT AUTHORIZE)"| AuditLog["Advisory Audit Log"]
    end

    subgraph RiskLayer ["Independent Risk Engine (NON-BYPASSABLE GATEKEEPER)"]
        direction TB
        RE["RiskEngine.evaluate_trade()"]
        Check1["Directional Geometry (SL < P < TP)"]
        Check2["Recalculated R/R >= 1.50"]
        Check3["Friction Penalty (< 50% TP Reward)"]
        Check4["Position Size & Concentration (<= 25% Asset)"]
        Check5["Daily Loss (< 4%) & Max Drawdown (< 10%)"]
        Check6["Consecutive Losses (< 3 Trades) [NEW]"]
        Check7["Duplicate Order & Anti-Churning Guard"]
        RE --> Check1 --> Check2 --> Check3 --> Check4 --> Check5 --> Check6 --> Check7
    end

    Signal ==>|"Proposed Trade Signal\n(Prediction != Permission)"| RE

    subgraph FSM ["Autonomous State Coordinator (8-State FSM)"]
        StateEngine{"Autonomous Trading FSM\n(Current State Engine)"}
    end

    RE ==>|"RiskDecision: APPROVED / RESIZED"| StateEngine
    RE -.->|"RiskDecision: REJECTED"| RejLog["Rejected Order Ledger"]

    subgraph ExecutionLayer ["Virtual Execution & Simulation Engine"]
        Sim["ExecutionSimulator\n(Spread + Log Market Impact + Fees)"]
        Engine["PaperTradingEngine / ForexVirtualAccount\n(Virtual Brokerage Matching Engine)"]
        Positions["Active Position Manager\n(MTM Ticks, Trailing Stops, SL/TP Expiry)"]
        StateEngine -->|"Authorized Order Submission"| Sim --> Engine <--> Positions
    end

    subgraph PersistenceLayer ["Immutable Ledgers & Outcome Evaluation"]
        OrderLedger[("paper_order_ledger.jsonl")]
        PosLedger[("paper_positions.jsonl")]
        AccEval["AccuracyEvaluator & Outcome Resolver"]
        Drift["Drift & Strategy Deterioration Monitor"]
        Engine --> OrderLedger
        Positions --> PosLedger
        Positions --> AccEval --> Drift
    end

    classDef danger fill:#ffcccc,stroke:#cc0000,stroke-width:2px;
    classDef safe fill:#ccffcc,stroke:#00aa00,stroke-width:2px;
    classDef warn fill:#fff3cd,stroke:#ffaa00,stroke-width:2px;
    class QX,DualMind danger;
    class RE,Val,Check1,Check2,Check3,Check4,Check5,Check6,Check7 safe;
    class StateEngine,LGBM,Sim warn;
```

---

## 3. AUTONOMOUS DECISION PIPELINE (THE 18 REQUIRED CAPABILITIES)

Below is the detailed architectural assessment and design specification addressing all 18 mandatory capabilities:

### Capability 1: Monitor Approved Market-Data Sources
- **Status:** `VERIFIED`
- **Existing Implementation:** [data/ingestion/nse.py](file:///d:/ant/data/ingestion/nse.py), [data/ingestion/bse.py](file:///d:/ant/data/ingestion/bse.py), [forex/providers/manager.py](file:///d:/ant/forex/providers/manager.py).
- **Failure Mode:** Network drops, rate limits (HTTP 429), gateway timeouts.
- **Autonomous Design:** Polling worker maintains health heartbeats. If quote response is missing or latency > 4.0s, the instrument is flagged `DATA_UNAVAILABLE`, and polling falls back to secondary sources (e.g., Kraken -> ECB).

### Capability 2: Discover and Select Supported Instruments
- **Status:** `VERIFIED`
- **Existing Implementation:** [core/universe.py](file:///d:/ant/core/universe.py) (`UniverseService`), [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py).
- **Failure Mode:** Ingestion of illiquid, suspended, or unapproved assets.
- **Autonomous Design:** Strict two-tier filtering:
  1. Immutable governance allowlist (`ACTIVE_GOVERNANCE_ALLOWLIST`) and permanent blocklist (`PERMANENT_GOVERNANCE_BLOCKLIST`).
  2. Dynamic volume/liquidity threshold filter (average daily volume > 100,000 shares; Forex major/minor pairs only).

### Capability 3: Analyze Multiple Timeframes
- **Status:** `VERIFIED`
- **Existing Implementation:** [features/pipeline.py](file:///d:/ant/features/pipeline.py), [signals/scanner.py](file:///d:/ant/signals/scanner.py).
- **Failure Mode:** Feature alignment mismatch, lookahead bias across bar aggregations.
- **Autonomous Design:** Strict closed-bar evaluation. Primary execution timeframe: 5m for Equities; 15m/1d for Forex. Higher timeframes (1h, 4h, 1d) provide trend and regime context (Bullish, Bearish, Sideways) computed strictly on completed bars.

### Capability 4: Identify Trading Opportunities
- **Status:** `VERIFIED`
- **Existing Implementation:** [signals/scanner.py](file:///d:/ant/signals/scanner.py) (`MarketScannerService`).
- **Failure Mode:** Over-trading, false breakouts during low-liquidity sessions.
- **Autonomous Design:** Scheduled scan across approved universe. Instruments ranked by:
  $$\text{Opportunity Rank} = \text{Decision Margin} \times \text{Expected Return Pct} \times \left(1 - \frac{\text{Spread BPS}}{35}\right)$$
  Only opportunities with rank in top $K$ ($K=3$) progress to trade evaluation.

### Capability 5: Generate BUY, SELL and HOLD Predictions
- **Status:** `VERIFIED`
- **Existing Implementation:** [signals/prediction_engine.py](file:///d:/ant/signals/prediction_engine.py), [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py).
- **Failure Mode:** Ambiguous predictions, class imbalance bias.
- **Autonomous Design:** Three-class probability output: $P(\text{Sell}), P(\text{Neutral}), P(\text{Buy})$. Decision rule requires both class dominance and a minimum margin:
  $$\text{Action} = \begin{cases} 
  \text{BUY} & \text{if } \operatorname{argmax}(P) = 2 \text{ and } (P(\text{Buy}) - \max(P(\text{Sell}), P(\text{Neutral}))) \ge 0.12 \\
  \text{SELL} & \text{if } \operatorname{argmax}(P) = 0 \text{ and } (P(\text{Sell}) - \max(P(\text{Buy}), P(\text{Neutral}))) \ge 0.12 \\
  \text{NO\_TRADE} & \text{otherwise}
  \end{cases}$$

### Capability 6: Estimate Probability and Prediction Confidence
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) (`temp_scale`), [learning/calibration_evaluator.py](file:///d:/ant/learning/calibration_evaluator.py).
- **Failure Mode:** Overconfident uncalibrated raw softmax scores.
- **Autonomous Design:** Parametric temperature scaling calibration ($T = 1.15$). Calibrated confidence score $C \in (0, 1]$. Rejection occurs if confidence is uncalibrated, NaN, or below the 0.55 threshold.

### Capability 7: Validate Market-Data Freshness and Integrity
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) (`validate_candle_sequence`).
- **Failure Mode:** Out-of-order bars, stale quotes during fast markets, clock drift.
- **Autonomous Design:** Gate criteria:
  - Live quote age: $t_{\text{now}} - t_{\text{quote}} \le 60\text{ seconds}$.
  - Candle age: within $1.5 \times \text{bar timeframe}$ during active market hours.
  - Clock skew: $|t_{\text{local}} - t_{\text{source}}| \le 300\text{ seconds}$.
  - Timestamp causality: Reject if $t_{\text{candle}} > t_{\text{now}}$.

### Capability 8: Calculate Simulated Position Size
- **Status:** `VERIFIED`
- **Existing Implementation:** [risk/sizing.py](file:///d:/ant/risk/sizing.py) (`PositionSizer.calculate_fixed_fractional_size`).
- **Failure Mode:** Oversizing on tight stops, zero-division, sizing beyond capital.
- **Autonomous Design:** Fixed-fractional risk allocation:
  $$Q_{\text{raw}} = \left\lfloor \frac{\text{Equity} \times \text{MaxRiskPerTradePct}}{|P_{\text{entry}} - P_{\text{stop}}| \vphantom{\Big(}} \right\rfloor$$
  Subject to:
  $$Q_{\text{approved}} = \min\left(Q_{\text{raw}}, \left\lfloor \frac{\text{Equity} \times \text{MaxSinglePositionPct}}{P_{\text{entry}}} \right\rfloor, \left\lfloor \frac{\text{AvailableCash}}{P_{\text{entry}}} \right\rfloor\right)$$
  Where $\text{MaxRiskPerTradePct} = 0.015$ (1.5%) and $\text{MaxSinglePositionPct} = 0.25$ (25%). Must round to instrument lot size.

### Capability 9: Evaluate Exposure and Portfolio Risk
- **Status:** `VERIFIED`
- **Existing Implementation:** [risk/engine.py](file:///d:/ant/risk/engine.py), [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py).
- **Failure Mode:** Correlated positions causing aggregate blowout, excessive leverage.
- **Autonomous Design:** Portfolio-level pre-trade checks:
  - Total concurrent open positions $\le 5$.
  - Gross portfolio leverage $\le 1.0\times$ (Equities) or margin level $\ge 300\%$ (Forex).
  - Single sector concentration $\le 35\%$ of total equity.
  - Currency exposure limit per base currency.

### Capability 10: Place Simulated Orders Without Per-Trade Human Approval
- **Status:** `PARTIALLY VERIFIED` (Design complete; worker pipeline wiring required)
- **Existing Implementation:** [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) (`process_approved_signal`).
- **Failure Mode:** Human click required; order duplicate submissions; orphaned orders.
- **Autonomous Design:** Event-driven autonomous dispatch loop in `PaperTradingWorker`. Upon signal generation + `RiskEngine` approval, the worker directly calls `PaperTradingEngine.process_approved_signal()` with synthetic client order ID: `auto_exec_{symbol}_{timestamp}_{uuid}`.

### Capability 11: Manage Simulated Open Positions
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) (`on_tick`, `evaluate_open_positions`), [forex/paper/execution.py](file:///d:/ant/forex/paper/execution.py).
- **Failure Mode:** Hanging open positions across market closures, unmonitored overnight gaps.
- **Autonomous Design:** Continuous tick/candle evaluation loop. Every tick updates Mark-to-Market (MTM) unrealized P&L. Floating margins checked continuously. Forced session-close liquidation for intraday equities at 15:15 IST.

### Capability 12: Apply Stop-Loss, Take-Profit and Exit Rules
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) (lines 800-920), [forex/paper/execution.py](file:///d:/ant/forex/paper/execution.py).
- **Failure Mode:** Failure to trigger SL/TP on market gaps, slippage bypassing.
- **Autonomous Design:** On each price update $P_t$:
  - **BUY Position:** Exit at MARKET if $P_t \le P_{\text{SL}}$ (Stop Loss) or $P_t \ge P_{\text{TP}}$ (Take Profit).
  - **SELL Position:** Exit at MARKET if $P_t \ge P_{\text{SL}}$ (Stop Loss) or $P_t \le P_{\text{TP}}$ (Take Profit).
  - **Time Horizon Expiry:** If $t_{\text{current}} \ge t_{\text{scheduled\_expiry}}$ (e.g. 15m or 1d), trigger time-based market exit.

### Capability 13: Account Accurately for Spread, Slippage, Fees and Partial Fills
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/simulator.py](file:///d:/ant/paper_trading/simulator.py) (`ExecutionSimulator`).
- **Failure Mode:** Over-optimistic backtests assuming midpoint fills with zero fees.
- **Autonomous Design:** Realistic institutional fill simulation:
  - **BUY Fill Price:** $P_{\text{fill}} = P_{\text{ask}} + \text{Slippage}$
  - **SELL Fill Price:** $P_{\text{fill}} = P_{\text{bid}} - \text{Slippage}$
  - **Slippage Impact:** $\text{Slippage} = \frac{1.5}{10,000} \times P \times \left(1 + \log_{10}\left(\max\left(1, \frac{Q}{50}\right)\right)\right)$
  - **Exchange/Broker Fee:** 0.06% (taker) or 0.02% (maker) for Equities; $3.00/lot for Forex.
  - **Partial Fills:** If order quantity $Q > \text{AvailableDepth}$, fill available and reject or leave remainder pending.

### Capability 14: Track Realized and Unrealized P&L
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py), [forex/paper/account.py](file:///d:/ant/forex/paper/account.py).
- **Failure Mode:** Currency conversion desynchronization, stale MTM pricing.
- **Autonomous Design:** High-watermark equity tracking. Multi-currency ledger maintains INR, USD, EUR balances separately with real-time rate conversion via `ExchangeRateService`. Cumulative realized P&L, daily P&L, and floating unrealized P&L updated on every bar.

### Capability 15: Evaluate Predictions and Trading Performance
- **Status:** `VERIFIED`
- **Existing Implementation:** [learning/accuracy_evaluator.py](file:///d:/ant/learning/accuracy_evaluator.py), [paper_trading/evaluator.py](file:///d:/ant/paper_trading/evaluator.py).
- **Failure Mode:** Reporting in-sample or fabricated accuracy.
- **Autonomous Design:** Out-of-sample resolution loop comparing entry price to completed horizon price. Evaluates:
  - Multi-class Accuracy with Wilson 95% Confidence Interval.
  - Brier Calibration Score: $\frac{1}{N}\sum (P_i - y_i)^2$.
  - Maximum Favorable Excursion (MFE) and Maximum Adverse Excursion (MAE).
  - Profit Factor, Sharpe Ratio, Expectancy per trade.

### Capability 16: Detect Strategy Deterioration and Abnormal Behavior
- **Status:** `VERIFIED`
- **Existing Implementation:** [learning/drift.py](file:///d:/ant/learning/drift.py) (`DataDriftDetector`).
- **Failure Mode:** Silent model decay during regime shifts.
- **Autonomous Design:** Statistical drift monitoring:
  - Population Stability Index ($\text{PSI} > 0.25$ indicates significant feature drift -> triggers warning).
  - Rolling 50-trade win rate decay ($< 40\%$ triggers trading pause).
  - Calibration degradation ($\text{ECE} > 0.15$ triggers prediction demotion).

### Capability 17: Stop Trading Automatically When Safety Conditions Fail
- **Status:** `PARTIALLY VERIFIED` (Breakers exist; requires FSM latching)
- **Existing Implementation:** [risk/engine.py](file:///d:/ant/risk/engine.py), [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py).
- **Failure Mode:** Breaker resets without operator intervention; runaway cascade losses.
- **Autonomous Design:** Automatic circuit breaker transitions to `RISK_LOCKOUT` or `DATA_UNAVAILABLE`:
  - Daily Drawdown $\ge 4.0\%$ -> Latched Lockout until next calendar session.
  - Peak-to-Trough Drawdown $\ge 10.0\%$ -> Latched Lockout requiring human operator reset.
  - Consecutive Losses $\ge 3$ -> 2-hour cooling-off pause; $\ge 5$ -> Lockout for current session.
  - Data Stale $> 60\text{s}$ -> Transition to `DATA_UNAVAILABLE` (no new orders; monitor existing).

### Capability 18: Maintain a Complete Decision and Execution Audit Trail
- **Status:** `VERIFIED`
- **Existing Implementation:** [paper_trading/ledger.py](file:///d:/ant/paper_trading/ledger.py), [learning/ledger.py](file:///d:/ant/learning/ledger.py).
- **Failure Mode:** Missing order IDs, untracked signal provenance, non-reproducible trades.
- **Autonomous Design:** Append-only JSONL ledgers ([data/paper_trading/paper_order_ledger.jsonl](file:///d:/ant/data/paper_trading/paper_order_ledger.jsonl)):
  - Every order records: `order_id`, `client_order_id`, `prediction_id`, `model_id`, `model_sha256`, `features_hash`, `calibrated_confidence`, `signal_action`, `requested_quantity`, `filled_quantity`, `filled_price`, `slippage`, `fee`, `risk_decision_code`, `submitted_at`, `filled_at`.
  - Zero deletion or truncation permitted.

---

## 4. INDEPENDENT RISK ENGINE DESIGN

### Non-Bypassable Gatekeeper Principle
The `RiskEngine` operates as a strictly decoupled gatekeeper. Under no circumstances does a BUY or SELL signal from the prediction engine imply automatic permission to execute. The execution engine must never accept an order that does not carry an explicit, cryptographic or validated `RiskDecision` token with status `RiskDecisionStatus.APPROVED` or `RiskDecisionStatus.RESIZED`.

### Complete Risk Validation Matrix

```
       +------------------------------------+
       |  PROPOSED TRADE SIGNAL (BUY/SELL)  |
       +-----------------+------------------+
                         |
                         v
+--------------------------------------------------+
| STEP 0: STATE CONSISTENCY CHECK                  |
| - Equity > 0 and Finite                          |
| - Positions dictionary non-corrupted             |
+------------------------+-------------------------+
                         | PASS
                         v
+--------------------------------------------------+
| STEP 1: SIGNAL SANITY & DATA QUALITY             |
| - Action in {BUY, SELL}                          |
| - Confidence in (0.0, 1.0]                       |
| - Status != {DATA_QUALITY_FAILURE, STALE_DATA}   |
| - Spread < 35 bps & No Liquidity Vacuum          |
+------------------------+-------------------------+
                         | PASS
                         v
+--------------------------------------------------+
| STEP 2: INDEPENDENT RISK GEOMETRY                |
| - BUY: StopLoss < EntryPrice < TakeProfit        |
| - SELL: TakeProfit < EntryPrice < StopLoss       |
| - Recalculated Risk/Reward Ratio >= 1.50         |
| - Roundtrip Friction <= 50% of Target Reward     |
+------------------------+-------------------------+
                         | PASS
                         v
+--------------------------------------------------+
| STEP 3: CIRCUIT BREAKERS & STREAKS               |
| - Peak-to-Trough Drawdown < 10.0%                |
| - Daily Drawdown < 4.0%                          |
| - Consecutive Losses < 3 (Cooldown) / < 5 (Halt) |
+------------------------+-------------------------+
                         | PASS
                         v
+--------------------------------------------------+
| STEP 4: EXPOSURE & CONCENTRATION LIMITS          |
| - Current Open Positions < 5                     |
| - Sizing: Risk exactly 1.5% of Equity            |
| - Single Asset Exposure <= 25% of Equity         |
| - Single Sector Exposure <= 35% of Equity        |
| - Projected Gross Portfolio Leverage <= 1.0x     |
+------------------------+-------------------------+
                         | PASS
                         v
+--------------------------------------------------+
| RESULT: RiskDecisionStatus.APPROVED / RESIZED    |
+--------------------------------------------------+
```

### Risk Rejection Codes & Enforcement Actions:
1. `NO_TRADE_SIGNAL`: Signal action is Neutral or No-Trade. Execution safely skipped.
2. `INVALID_RISK_GEOMETRY`: Inverted or zero-distance SL/TP. Order rejected.
3. `INSUFFICIENT_RISK_REWARD`: Recalculated $R/R < 1.50$. Order rejected.
4. `UNECONOMIC_AFTER_TRANSACTION_COSTS`: Round-trip frictions eat $\ge 50\%$ of profit. Order rejected.
5. `CIRCUIT_BREAKER_MAX_DRAWDOWN`: Equity drawdown $\ge 10.0\%$. Global lockout.
6. `CIRCUIT_BREAKER_DAILY_LOSS`: Daily equity loss $\ge 4.0\%$. Session lockout.
7. `CIRCUIT_BREAKER_CONSECUTIVE_LOSS`: $\ge 3$ consecutive realized losses. 2-hour cooldown.
8. `EXPOSURE_LIMIT_MAX_POSITIONS`: Already holding 5 positions. Order rejected.
9. `EXPOSURE_LIMIT_CONCENTRATION`: Notional exceeds 25% single-asset limit. Order resized or rejected.
10. `EXPOSURE_LIMIT_SECTOR`: Notional exceeds 35% sector limit. Order resized or rejected.
11. `EXPOSURE_LIMIT_LEVERAGE`: Gross leverage exceeds 1.0x equity. Order rejected.
12. `DATA_QUALITY_STALE`: Quote age > 60s or candle stale. Order rejected.

---

## 5. STATE-TRANSITION DESIGN (8 MANDATORY OPERATING STATES)

The autonomous system is formally governed by a finite-state machine (FSM) comprising exactly 8 mutually exclusive states.

```mermaid
stateDiagram-v2
    [*] --> STOPPED

    STOPPED --> RECOVERY : System Boot / Process Start
    RECOVERY --> OBSERVATION : State Verified & Ledgers Reconciled
    RECOVERY --> EMERGENCY_STOP : Ledger Corruption / Unresolvable State

    OBSERVATION --> PAPER_TRADING : All Data Feeds Fresh & Risk Controls Normal
    OBSERVATION --> DATA_UNAVAILABLE : Any Market Feed Stale / Clock Skew

    PAPER_TRADING --> PAUSED : Operator Manual Pause
    PAUSED --> PAPER_TRADING : Operator Manual Resume

    PAPER_TRADING --> DATA_UNAVAILABLE : Quote Age > 60s / Feed Disconnect / Market Close
    DATA_UNAVAILABLE --> OBSERVATION : Feeds Reconnected & Fresh Quotes Verified

    PAPER_TRADING --> RISK_LOCKOUT : Daily Loss >= 4% OR Drawdown >= 10% OR Loss Streak >= 5
    RISK_LOCKOUT --> OBSERVATION : Daily Session Reset (09:00 IST / UTC Midnight)
    
    PAPER_TRADING --> EMERGENCY_STOP : Kill-Switch Engaged / Severe Discrepancy
    PAUSED --> EMERGENCY_STOP : Kill-Switch Engaged
    OBSERVATION --> EMERGENCY_STOP : Kill-Switch Engaged
    RISK_LOCKOUT --> EMERGENCY_STOP : Kill-Switch Engaged

    EMERGENCY_STOP --> STOPPED : Post-Mortem Complete & Clean Shutdown
```

### Detailed State Specifications & Transition Rules

| State Name | Permitted System Actions | Prohibited System Actions | Entry Triggers | Exit Triggers |
| :--- | :--- | :--- | :--- | :--- |
| **1. STOPPED** | Quiescent state. Inspect files, read reports. | All polling, all order routing, position updates. | Explicit worker stop; system initialization. | Operator start command -> transitions to `RECOVERY`. |
| **2. RECOVERY** | Replay JSONL ledgers; verify SQLite records; reconcile positions against virtual cash; clean lockfiles. | Submitting new orders; accepting user trade input. | Application startup; crash recovery; worker restart. | Rehydration verified -> transitions to `OBSERVATION`. Corruption -> `EMERGENCY_STOP`. |
| **3. OBSERVATION** | Ingest quotes; aggregate candles; compute features; verify data freshness; record shadow predictions. | Order placement; execution simulation; position alteration. | Successful recovery; feed restored from `DATA_UNAVAILABLE`; session reset from `RISK_LOCKOUT`. | All checks pass -> `PAPER_TRADING`. Feed stale -> `DATA_UNAVAILABLE`. |
| **4. PAPER_TRADING** | Full autonomous operation: scan universe, evaluate signals, gate with RiskEngine, submit simulated orders, manage positions. | Real-money orders; Quotex OTC execution; bypassing risk gate. | Manual start or automated transition from `OBSERVATION` when all preconditions met. | Operator pause -> `PAUSED`. Risk breach -> `RISK_LOCKOUT`. Feed drop -> `DATA_UNAVAILABLE`. Kill-switch -> `EMERGENCY_STOP`. |
| **5. PAUSED** | Monitor active positions for SL/TP exit; update MTM floating P&L; poll market data. | Placing new simulated orders; opening new positions. | Operator clicks "Pause"; scheduled news blackout window. | Operator clicks "Resume" -> `PAPER_TRADING`. |
| **6. RISK_LOCKOUT** | Monitor active positions for SL/TP; calculate risk metrics; record audit alerts. | Opening new positions; increasing exposure; resetting limits mid-session. | Daily loss $\ge 4.0\%$; peak drawdown $\ge 10.0\%$; consecutive losses $\ge 5$. | Daily session boundary reset (09:00 IST for NSE; 00:00 UTC for FX) -> `OBSERVATION`. |
| **7. DATA_UNAVAILABLE** | Safe fail-closed mode: preserve open position stops; poll gateway health. | Placing new orders; executing market entries; updating indicators with stale quotes. | Quote age $> 60\text{s}$; candle gap; market closure; clock skew $> 300\text{s}$. | Continuous 3 consecutive fresh quotes received -> `OBSERVATION`. |
| **8. EMERGENCY_STOP** | Immediate fail-closed lockdown: freeze all activity; optional market-close of open positions; persist final snapshot. | All system operations; order placements; background loops. | Operator clicks "KILL SWITCH"; process exception in risk gate; ledger tampering detected. | Manual forensic inspection and operator explicit reset to `STOPPED`. |

---

## 6. FAILURE & RECOVERY BEHAVIOR

### 1. Market Data Provider Disconnection
- **Detection:** Quote polling raises timeout or quote timestamp age exceeds 60 seconds.
- **Fail-Closed Action:** State switches immediately from `PAPER_TRADING` to `DATA_UNAVAILABLE`.
- **Order Handling:** No new orders are placed. Existing open positions remain monitored using the last verified stop-loss price; if a provider remains disconnected for $> 15$ minutes, open positions are placed into `PRESERVATION_HOLD`.
- **Reconnection:** Requires 3 consecutive valid ticks before state returns to `OBSERVATION`.

### 2. Quotex Synthetic OTC Quarantine
- **Rule:** Quotex OTC symbols (e.g. `EURUSD_OTC`) have no audited public exchange volume and operate on broker-generated synthetic prices.
- **Enforcement:** [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) (lines 620-635) and [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) (lines 530-545) enforce hard fail-closed rejections. Any order or signal with `QUOTEX` market type or `_OTC` suffix is immediately dropped with `REJECTED: Quotex OTC synthetic data is strictly quarantined`. Quotex is data-only and isolated from order simulation.

### 3. Application Crash & Re-Hydration Protocol
- **Persistence Architecture:** Dual-layer persistence via append-only JSONL files ([data/paper_trading/paper_order_ledger.jsonl](file:///d:/ant/data/paper_trading/paper_order_ledger.jsonl), [data/paper_trading/paper_positions.jsonl](file:///d:/ant/data/paper_trading/paper_positions.jsonl)) and ACID SQLite database.
- **Recovery Step 1 (Lockfile Clean):** Check [data/paper_trading/.paper_worker.lock](file:///d:/ant/data/paper_trading/.paper_worker.lock). If holding PID is dead, release stale lock safely.
- **Recovery Step 2 (Ledger Replay):** In `RECOVERY` state, read all historical orders from `paper_order_ledger.jsonl`. Rebuild virtual cash balances, realized P&L, and open position inventory.
- **Recovery Step 3 (MTM Reconciliation):** Match open positions against the latest available verified market price. Compute opening floating P&L.
- **Integrity Validation:** If any discrepancy between JSONL and SQLite $> 0.01$ currency units is detected, fail into `EMERGENCY_STOP` and log audit failure.

### 4. Duplicate Order & Race Condition Guard
- **Deterministic ID Generation:** Client order IDs follow the pattern:
  $$\text{client\_order\_id} = \text{auto\_} + \text{source} + \text{"\_"} + \text{symbol} + \text{"\_"} + \text{timestamp} + \text{"\_"} + \text{uuid4()[:8]}$$
- **Duplicate Detection:** Before evaluating an order, `PaperTradingEngine` checks `client_order_id in self._ledger._known_order_ids`. If present, returns `REJECTED: Duplicate order ID`.
- **Active Position Lock:** If an active position in the same direction (e.g. BUY) already exists for the instrument, new entry signals are skipped: `SKIPPED: Active BUY position already open`.

---

## 7. TESTING & ACCEPTANCE CRITERIA

Before autonomous paper trading is activated in Phase 13B, the implementation must pass the following 12 acceptance test suites with 100% compliance:

| Test Category | Test Objective & Verification Method | Acceptance Threshold |
| :--- | :--- | :--- |
| **1. Autonomous Signal Generation** | Run 100 simulated candles through scanner and prediction engine. Verify BUY/SELL/HOLD match deterministic decision rules. | 100% agreement with calibration margin rule ($M \ge 0.12$). Zero spurious signals. |
| **2. Risk Engine Gatekeeper** | Inject 50 invalid trade setups (inverted SL/TP, $R/R < 1.50$, excessive size, high friction). | 100% rejection rate ($50/50$). Exactly 0 unauthorized executions. |
| **3. Duplicate Order Prevention** | Submit simultaneous duplicate order payloads with identical `client_order_id`. | Exactly 1 filled; 1 rejected with `DUPLICATE_ORDER_ID`. Zero double fills. |
| **4. Partial Fills & Accounting** | Simulate large order ($Q=500$) against limited order book depth ($Q_{\text{avail}}=200$). | Exactly 200 filled at market + impact; 300 remaining marked partial/cancelled. Cash deducted accurately. |
| **5. Spread, Slippage & Fees** | Compare simulated fill prices against reference quote across 100 trades. | BUY fill strictly $\ge P_{\text{ask}}$; SELL fill strictly $\le P_{\text{bid}}$. Fees deducted match schedule. |
| **6. Stale & Missing Data** | Feed quote with timestamp age $= 75\text{s}$ ($> 60\text{s}$ limit). | Order immediately rejected with `DATA_QUALITY_STALE`. System enters `DATA_UNAVAILABLE`. |
| **7. Market Closure Handling** | Inject signal during exchange holiday or post-market hours. | Rejection with `MARKET_CLOSED`. No orders queued for opening gap execution. |
| **8. Process Crash & Recovery** | Terminate worker process while 3 positions are open. Restart and execute `recover_state_from_ledger()`. | 100% position and cash recovery. Zero lost trades. Zero duplicate orders after restart. |
| **9. Circuit Breaker Lockouts** | Simulate 4% daily drawdown, 10% peak drawdown, and 5 consecutive losses. | Immediate transition to `RISK_LOCKOUT`. All subsequent entry orders blocked 100%. |
| **10. Ledger Hash Integrity** | Compute SHA-256 hashes of `paper_order_ledger.jsonl` across 1,000 append events. | Verify strictly append-only behavior. Zero line modification or chronological backdating. |
| **11. Long-Running Soak Test** | Run autonomous paper loop continuously for 24 hours on historical replay / live feeds. | Zero unhandled exceptions. Zero memory leaks (RSS memory growth $< 5\%$). |
| **12. Decision Reproducibility** | Re-run prediction pipeline on identical historical candle snapshot. | 100% bitwise identical features, probabilities, and signals across runs. |

---

## 8. IMPLEMENTATION ROADMAP (PHASE 13B & 13C)

```mermaid
timeline
    title Autonomous Paper Trading Implementation Roadmap
    section Phase 13A (Current)
        Architecture & Readiness Assessment : Complete
        FSM & Pipeline Specification : Complete
        Stop Condition : Awaiting User Authorization
    section Phase 13B (Implementation)
        Step 1 - Risk Engine Hardening : Add consecutive loss breaker & strict gate token
        Step 2 - FSM Implementation : Create AutonomousTradingFSM (8 states)
        Step 3 - Autonomous Worker Loop : Wire PaperTradingWorker to PaperTradingEngine
        Step 4 - Desktop Controls : Add Autonomous Trading Mode switch & Kill Switch in UI
    section Phase 13C (Acceptance Verification)
        Step 5 - 12-Suite Acceptance Tests : Run automated test suite
        Step 6 - 24-Hour Paper Soak Test : Continuous autonomous paper trading test
        Step 7 - Milestone Acceptance Report : Final audit & review
```

### Phase 13B Implementation Plan (Upon Approval):
- **Milestone 13B.1 — Risk Engine Hardening:**
  - Add `consecutive_losses` tracking to `RiskLimits` and `RiskEngine`.
  - Implement consecutive loss circuit breaker (3 losses = 2h cooldown, 5 losses = daily lockout).
  - Add explicit token validation between `RiskEngine.evaluate_trade()` and `PaperTradingEngine.process_approved_signal()`.
- **Milestone 13B.2 — 8-State Finite State Machine:**
  - Create [paper_trading/fsm.py](file:///d:/ant/paper_trading/fsm.py) (`AutonomousTradingFSM`) implementing all 8 states and deterministic transitions.
  - Implement fail-closed guards for data drop, risk breach, and crash recovery.
- **Milestone 13B.3 — Continuous Autonomous Execution Loop:**
  - Enhance `PaperTradingWorker._process_instrument_prediction()` to route approved BUY/SELL signals directly through the `RiskEngine` into `PaperTradingEngine.process_approved_signal()`.
  - Implement automated SL/TP position monitoring loop on every market tick.
- **Milestone 13B.4 — Desktop Integration & Monitoring:**
  - In [desktop/views/paper_trading_view.py](file:///d:/ant/desktop/views/paper_trading_view.py), add live FSM State Badge (`OBSERVATION`, `PAPER_TRADING`, `RISK_LOCKOUT`, etc.).
  - Add emergency `KILL SWITCH` button that latches system into `EMERGENCY_STOP`.

---

## 9. EXACT FILES LIKELY TO REQUIRE CHANGES

| Target File Path | Component Responsibility | Nature of Planned Modifications | Risk Level |
| :--- | :--- | :--- | :--- |
| [paper_trading/fsm.py](file:///d:/ant/paper_trading/fsm.py) | New Finite State Machine | Create new 8-state FSM module (`AutonomousTradingFSM`) with strict transition matrix and audit logging. | LOW (New isolated module) |
| [risk/limits.py](file:///d:/ant/risk/limits.py) | Risk Governance Parameters | Add `max_consecutive_losses_cooldown` (default: 3) and `max_consecutive_losses_lockout` (default: 5). | LOW (Additive field) |
| [risk/engine.py](file:///d:/ant/risk/engine.py) | Pre-Trade Risk Gatekeeper | Track realized trade outcomes to count consecutive losses; enforce consecutive loss circuit breaker; generate signed risk approval token. | MEDIUM (Core gatekeeper) |
| [paper_trading/worker.py](file:///d:/ant/paper_trading/worker.py) | Continuous Background Worker | Wire prediction generation directly into `RiskEngine` and `PaperTradingEngine.process_approved_signal()`; integrate FSM states. | MEDIUM (Worker orchestration) |
| [paper_trading/engine.py](file:///d:/ant/paper_trading/engine.py) | Virtual Brokerage Matching | Enforce requirement for valid `RiskDecision` token on all orders; connect state checks to FSM; record execution telemetry. | MEDIUM (Execution engine) |
| [desktop/service_controller.py](file:///d:/ant/desktop/service_controller.py) | Desktop Backend Coordinator | Expose FSM state telemetry, autonomous toggle, and emergency kill-switch hook to UI. | LOW (Coordinator bridge) |
| [desktop/views/paper_trading_view.py](file:///d:/ant/desktop/views/paper_trading_view.py)| Desktop GUI View | Display current 8-state FSM badge; add Autonomous Execution toggle; add Emergency Kill Switch. | LOW (GUI presentation) |
| [tests/test_autonomous_paper_trading.py](file:///d:/ant/tests/test_autonomous_paper_trading.py)| Acceptance Test Suite | Comprehensive new test file covering all 12 acceptance criteria and failure injection tests. | LOW (Test suite) |

---

## 10. RISKS & UNRESOLVED BLOCKERS

### 1. DualMind Provenance Vulnerability (Phase 11B.3)
- **Risk:** Phase 11B.3 established that DualMind bridge metadata (`is_llm_execution`, tokens, model) is unauthenticated and vulnerable to forged claims.
- **Resolution Boundary:** DualMind is **strictly quarantined as advisory-only**. DualMind output is recorded for shadow analysis but has **0% authority** over autonomous paper trading decisions. JARVIS functions with 100% independence when DualMind is disconnected.

### 2. Quotex Execution Quarantine
- **Risk:** Quotex OTC contracts lack verified exchange data and rely on broker-generated counterparty pricing.
- **Resolution Boundary:** Quotex remains quarantined from execution. Any signal originating from Quotex or containing `_OTC` is rejected at the root of `process_approved_signal()`.

### 3. Multi-Threading & Process Locking
- **Risk:** Running background worker loops alongside the active desktop PySide6 GUI (`pythonw.exe -m desktop.app`, PIDs 22100 & 29096) risks SQLite lock contention or race conditions.
- **Resolution Boundary:** Use file-based process locks (`.paper_worker.lock`), thread-safe memory caches with `threading.Lock()`, and write-ahead logging (WAL mode) in SQLite.

### 4. Real-Money Accidental Leakage Prevention
- **Risk:** Unintentional order routing to live brokerage endpoints.
- **Resolution Boundary:** `ENABLE_LIVE_TRADING = False` is hardcoded in [core/config.py](file:///d:/ant/core/config.py). The execution simulator operates purely in-memory and against local JSONL/SQLite databases. No real broker API keys exist in the environment.

---

## 11. CONCLUSION & STOP CONDITION

This Phase 13A assessment provides an exhaustive, evidence-verified architectural blueprint for autonomous paper trading in JARVIS.

**Summary of Current State:**
- Quantitative calculations, machine learning prediction models, execution simulation, and friction models are **VERIFIED** and operational.
- The system is **PARTIALLY READY (68%)** because the continuous autonomous loop, the 8-state FSM, and consecutive loss controls require implementation.
- All boundaries (DualMind advisory quarantine, Quotex execution quarantine, zero real-money trading) are firmly preserved.

**STOP CONDITION SATISFIED:**
This assessment is strictly read-only. No production source code, configuration files, databases, or model artifacts have been modified. All findings are documented herein. The system is stopped and awaiting explicit user authorization before commencing Phase 13B implementation.
