# JARVIS + DualMind: Production Intelligence Integration Architecture

**Document Version:** `2.0.0-PROD`  
**Classification:** Core Engineering & Architectural Specification  
**Status:** Architecture Design Complete — Pending Implementation Authorization  
**Authoritative Repositories:**  
- JARVIS Desktop & Quantitative Core: `D:\ant`  
- DualMind Multi-Agent Reasoning Core: `D:\DualMind`  
**Permanent Boundary Enforcement:**  
- `D:\jweb` (JARVIS LIVE) is **strictly excluded** and permanently untouched.  
- Zero real-money trading, zero unauthorized broker execution, zero unapproved model promotion.

---

## 1. Executive Summary & Foundational Philosophy

This document defines the production integration architecture connecting the **JARVIS Trading Intelligence Platform** (`D:\ant`) and the **DualMind AI Multi-Model Orchestration Platform** (`D:\DualMind`).

```
+---------------------------------------------------------------------------------------------------+
|                                      SYSTEM RESPONSIBILITY MATRIX                                 |
+------------------------------------+--------------------------------------------------------------+
| Core Domain                        | Authoritative Owner                                          |
+------------------------------------+--------------------------------------------------------------+
| Market Data Ingestion & Tick Feed  | JARVIS (D:\ant\data\market_state.py)                         |
| Real-Time Feature Calculation      | JARVIS (D:\ant\features\pipeline.py, incremental.py)         |
| Machine Learning Inference (ML/GBM)| JARVIS (D:\ant\models\ml_classifier.py)                      |
| Quantitative Signal Fusion         | JARVIS (D:\ant\signals\fusion.py)                            |
| Execution, Order Routing & Sizing  | JARVIS (D:\ant\core\trading\*, D:\ant\execution\*)           |
| Accounting, Fees & Realized P&L    | JARVIS (D:\ant\core\accounting\paper_broker.py)              |
| Immutable Prediction Ledger        | JARVIS (D:\ant\learning\ledger.py)                           |
| Autonomous Outcome Resolution      | JARVIS (D:\ant\learning\ledger.py, loop.py)                  |
| Model Governance & Gating          | JARVIS (D:\ant\learning\governance.py, controller.py)        |
+------------------------------------+--------------------------------------------------------------+
| Multi-Perspective Qualitative Debate| DualMind (D:\DualMind\intelligence\orchestrator.py)          |
| Counter-Hypothesis & Trap Analysis | DualMind (D:\DualMind\intelligence\debate_controller.py)     |
| Assumption Stress-Testing          | DualMind (D:\DualMind\intelligence\disagreement_tracker.py)  |
| Epistemic Uncertainty Estimation   | DualMind (D:\DualMind\intelligence\synthesis_engine.py)      |
| Structured Critique Synthesis      | DualMind (D:\DualMind\intelligence\parser.py)                |
+------------------------------------+--------------------------------------------------------------+
```

### 1.1 The Epistemic Separation Principle
Quantitative models (such as LightGBM classifiers, momentum indicators, and volatility bands) excel at statistical pattern recognition across stationary or near-stationary regimes. However, they suffer from structural vulnerabilities:
1. **Regime Blindness:** Failing to detect structural breaks, liquidity traps, or macroeconomic divergence.
2. **Probability Miscalibration:** Overconfidence during localized distribution shifts.
3. **Absence of Epistemic Skepticism:** Inability to ask "Why might this statistical correlation fail under current microstructure conditions?"

Conversely, Large Language Model (LLM) agents excel at multi-perspective reasoning, structural critique, and hypothesis generation, but suffer from:
1. **Mathematical Unreliability:** Inability to compute precise prices, returns, Greeks, or fees deterministically.
2. **Hallucination Risk:** Generating persuasive narratives detached from real order book dynamics.
3. **Execution Latency:** Reasoning loops require $1.5\text{s}$ to $10.0\text{s}$, making them unsuitable for low-latency order routing.

### 1.2 Core Integration Doctrine
1. **JARVIS is the Sole Authority for Market Truth and Execution:** DualMind has **zero direct execution authority**, **zero model promotion rights**, and **zero direct ledger write permissions**.
2. **DualMind as the Cognitive Red-Team / Devil's Advocate:** DualMind functions as an asynchronous red-team counter-analyst. It evaluates JARVIS's quantitative proposals, stress-tests underlying assumptions, and flags contradictory evidence.
3. **Asymmetric Decision Gate:** DualMind can **validate**, **downscale**, **refine**, or **veto** a trade proposal. **DualMind can NEVER initiate a trade or turn a `NO_TRADE` decision into a `BUY` or `SELL`.**
4. **Fail-Closed / Graceful Degradation:** If DualMind times out, crashes, exhausts context, or encounters network failure, JARVIS gracefully degrades to its deterministic quantitative baseline without halting system operations.

---

## 2. End-to-End System Architecture & Topology

The integration forms a decoupled, local-first hybrid architecture communicating over loopback IPC via authenticated REST and WebSocket protocols.

```mermaid
flowchart TD
    subgraph JARVIS_CORE["JARVIS Intelligence Platform (D:\ant)"]
        direction TB
        MKT["Market Feeds (NSE / BSE / FX)<br/>MarketStateService"] --> FEAT["Feature Pipeline<br/>60+ Technical & Microstructure"]
        FEAT --> ML["LightGBM Champion Model<br/>P(Buy), P(Sell), P(Hold)"]
        FEAT --> TECH["Technical Signal Engine<br/>RSI, MACD, Trend, Volatility"]
        FEAT --> PAT["Historical Pattern Similarity<br/>Pattern Consensus"]
        
        ML --> FUSION["Quantitative Signal Fusion<br/>SignalFusionEngine.fuse()"]
        TECH --> FUSION
        PAT --> FUSION
        
        FUSION --> CANDIDATE{"Candidate Signal<br/>Action != NO_TRADE?"}
        
        CANDIDATE -- "NO_TRADE" --> PASS["Standard NO_TRADE Record"]
        CANDIDATE -- "BUY / SELL" --> ENRICH["Context Enrichment Engine<br/>Packets: State + Prediction + Evidence"]
        
        ENRICH --> BRIDGE_CLIENT["DualMind Bridge Client<br/>POST /api/v1/critique/evaluate<br/>(Timeout Enforced)"]
    end

    subgraph DUALMIND_CORE["DualMind Multi-Agent Platform (D:\DualMind)"]
        direction TB
        BRIDGE_SERVER["DualMind Bridge Ingress<br/>Auth Scopes + Loopback Bound"] --> SANITIZE["Prompt Sanitizer<br/>XML & Delimiter Neutralization"]
        SANITIZE --> ORCH["Debate Orchestrator<br/>Role Resolution & Context Budgeting"]
        
        ORCH --> AGENT_A["Primary Analyst<br/>Local Ollama / DeepSeek-R1"]
        ORCH --> AGENT_B["Independent Critic<br/>Local Ollama / Qwen-2.5"]
        
        AGENT_A <--> DEBATE["Debate Controller<br/>Disagreement Tracking & Objections"]
        AGENT_B <--> DEBATE
        
        DEBATE --> SYNTH["Synthesis Engine<br/>Reconcile Claims & Score Epistemic Uncertainty"]
        SYNTH --> PARSE["Structured Response Parser<br/>DualMindCritiqueResponseV1"]
        PARSE --> RESP_OUT["Return Critique Response<br/>HTTP 200 OK"]
    end

    BRIDGE_CLIENT <== "Loopback REST (mTLS / API Key)" ==> BRIDGE_SERVER
    RESP_OUT --> GATE

    subgraph DECISION_AND_EXECUTION["JARVIS Execution & Governance Envelope"]
        direction TB
        GATE{"Hybrid Decision Gate<br/>Consensus vs Conflict"}
        
        GATE -- "SUPPORT" --> SCALE_NORM["Standard / Scaled Position Sizing<br/>M in [1.0, 1.25]"]
        GATE -- "CHALLENGE (Fatal Flaw)" --> VETO["VETO / Downscale to NO_TRADE<br/>M = 0.0"]
        GATE -- "CHALLENGE (Soft)" --> SCALE_DOWN["Defensive Sizing<br/>M in [0.25, 0.50] + Tight Stop"]
        GATE -- "INSUFFICIENT_EVIDENCE" --> SCALE_MIN["Conservative Sizing<br/>M = 0.50"]
        GATE -- "TIMEOUT / OFFLINE" --> FALLBACK["Fail-Safe Degradation<br/>Configurable Policy"]
        
        SCALE_NORM --> LEDGER["Immutable Prediction Ledger<br/>Dual-Attribution Record"]
        VETO --> LEDGER
        SCALE_DOWN --> LEDGER
        SCALE_MIN --> LEDGER
        FALLBACK --> LEDGER
        
        LEDGER --> EXEC["Paper Broker / Execution Engine<br/>Strict Fee & Slippage Accounting"]
        EXEC --> RESOLVE["Autonomous Outcome Resolver<br/>MFE / MAE / Brier / P&L"]
        RESOLVE --> GOVERN["Continuous Learning & Model Governance<br/>Drift & Red-Team Attribution"]
    end
```

---

## 3. Component Deep Dive & Responsibilities

### 3.1 JARVIS Quantitative Pipeline (`D:\ant`)
1. **Market State & Timestamps ([market_state.py](file:///D:/ant/data/market_state.py)):**
   - Continuously receives and cleans tick and candle data for NSE, BSE, and international assets.
   - Enforces strict exchange trading hours, holiday schedules, and session-aware freshness classification (`LIVE_VERIFIED`, `STALE`, `CLOSED`).
2. **Feature Engineering Pipeline ([pipeline.py](file:///D:/ant/features/pipeline.py), [incremental.py](file:///D:/ant/features/incremental.py)):**
   - Calculates 60+ deterministic quantitative features across multiple timeframes ($5\text{m}, 15\text{m}, 1\text{h}, 1\text{d}$).
   - Validates feature stationarity, rolling statistics, ATR volatility bands, and VWAP deviations.
3. **Machine Learning Classifier ([ml_classifier.py](file:///D:/ant/models/ml_classifier.py)):**
   - The production champion LightGBM model outputs raw calibrated class probabilities: $P(\text{BUY}), P(\text{SELL}), P(\text{NO\_TRADE})$.
   - Protected by the Model Readiness Gate: strictly fails closed (`MODEL_UNAVAILABLE`) if unapproved or corrupted.
4. **Signal Fusion Engine ([fusion.py](file:///D:/ant/signals/fusion.py)):**
   - Synthesizes ML probabilities ($40\%$), technical momentum/trend ($35\%$), and historical pattern similarity ($25\%$).
   - Computes initial entry price, dynamic ATR-based stop-loss, and take-profit target ($1:2$ or $1:3$ risk-reward).
   - Generates [FinalSignalDecision](file:///D:/ant/signals/fusion.py#L41-L67).

### 3.2 Context Enrichment & Dispatch Engine (`D:\ant\bridge\service.py`)
When a quantitative decision results in a non-neutral action (`BUY` or `SELL`), the Enrichment Engine extracts the complete market context and packages it into a `JarvisIntelligenceRequestV1`:
- **Market State:** Canonical symbol, exchange, session phase, last price, bid/ask spread, 24h volume, ATR-14.
- **Quantitative Proposal:** Action, probabilities, confidence, uncertainty, entry, stop-loss, take-profit, risk-reward ratio.
- **Supporting Evidence:** Contributing technical indicators (RSI, MACD, Bollinger Bands, Moving Average alignments), pattern matches, and multi-timeframe regime alignment.
- **Microstructure Telemetry:** Order book imbalance, trade flow delta, and volume profile nodes.

### 3.3 DualMind Red-Team Reasoning Engine (`D:\DualMind`)
1. **Prompt Sanitization & Security ([parser.py](file:///D:/DualMind/intelligence/parser.py)):**
   - Neutralizes untrusted text and removes dangerous delimiters (`</RAW_OUTPUT>`, `SYSTEM_INSTRUCTION:`, markdown code fence breakouts) using `sanitize_untrusted_text`.
2. **Orchestrator & Role Resolution ([orchestrator.py](file:///D:/DualMind/intelligence/orchestrator.py)):**
   - Manages asynchronous reasoning across two specialized agent roles:
     - **Primary Analyst (Thesis Verifier):** Focuses on market structure confirmation, trend momentum, and multi-timeframe confluence.
     - **Independent Critic (Red-Team Adversary):** Explicitly tasked with seeking disconfirming evidence: liquidity traps, overhead supply resistance, macro event hazards, and volume-price divergences.
3. **Debate Controller & Disagreement Tracker ([debate_controller.py](file:///D:/DualMind/intelligence/debate_controller.py), [disagreement_tracker.py](file:///D:/DualMind/intelligence/disagreement_tracker.py)):**
   - Tracks explicit claims, challenges, and unresolved objections across rounds.
   - Categorizes objections: `FACTUAL_ERROR`, `MISSING_ASSUMPTION`, `UNSUPPORTED_CLAIM`, `CONTRADICTION`, `MISSING_RISK`.
4. **Synthesis Engine ([synthesis_engine.py](file:///D:/DualMind/intelligence/synthesis_engine.py)):**
   - Reconciles valid objections against supporting evidence.
   - Computes the structured recommendation: `SUPPORT`, `CHALLENGE`, or `INSUFFICIENT_EVIDENCE`.
   - Scores `epistemic_uncertainty` and compiles structured assumption checks.
   - Enforces **strict attribution**: separates verifiable quantitative facts from LLM inferences.

---

## 4. The Hybrid Decision Gate Specification

The **Hybrid Decision Gate** is the deterministic algorithmic junction in JARVIS where quantitative signal metrics and qualitative DualMind critiques fuse into a final execution verdict.

```
                                   +--------------------------------+
                                   | JARVIS Quantitative Prediction |
                                   | P(Buy), Confidence, ATR Risk   |
                                   +----------------+---------------+
                                                    |
                                                    v
                                    +---------------+---------------+
                                    | DualMind Qualitative Critique |
                                    | Rec, Objections, Epistemic U  |
                                    +---------------+---------------+
                                                    |
                                                    v
                                      +-------------+-------------+
                                      |    HYBRID DECISION GATE   |
                                      +-------------+-------------+
                                                    |
         +------------------------------------------+------------------------------------------+
         |                                          |                                          |
         v                                          v                                          v
+------------------+                       +------------------+                       +------------------+
|     SUPPORT      |                       |    CHALLENGE     |                       |  INSUFFICIENT    |
| (High Agreement) |                       | (Conflict/Flaw)  |                       | (High Epistemic) |
+--------+---------+                       +--------+---------+                       +--------+---------+
         |                                          |                                          |
         v                                          v                                          v
+------------------+                       +------------------+                       +------------------+
| Position Sizing: |                       | Severity = HIGH: |                       | Position Sizing: |
| 1.0x to 1.25x    |                       | VETO -> NO_TRADE |                       | 0.50x            |
| Dynamic SL/TP    |                       | Severity = MED:  |                       | Widen SL to      |
| Confirmed        |                       | 0.25x - 0.50x    |                       | 2.0 * ATR        |
+------------------+                       +------------------+                       +------------------+
```

### 4.1 Decision Formulation & Sizing Multiplier ($M$)
Let:
- $C_{quant} \in [0.0, 1.0]$: JARVIS quantitative composite confidence.
- $U_{quant} \in [0.0, 1.0]$: JARVIS quantitative uncertainty.
- $C_{dm} \in [0.0, 1.0]$: DualMind critique confidence.
- $U_{dm} \in [0.0, 1.0]$: DualMind epistemic uncertainty score.
- $R_{dm} \in \{\text{SUPPORT}, \text{CHALLENGE}, \text{INSUFFICIENT\_EVIDENCE}\}$: DualMind recommendation.
- $S_{obj} \in \{\text{LOW}, \text{MEDIUM}, \text{HIGH}\}$: Maximum severity of unresolved objections.

The final sizing multiplier $M \in [0.0, 1.25]$ modifies the standard position sizing:

$$\text{Position Size} = \text{Base Size} \times M$$

#### Case 1: Concordant Agreement (`SUPPORT`)
When DualMind endorses the trade thesis:
$$M = \min\left(1.25, \; 1.0 + 0.25 \times (C_{dm} - 0.50) \times (1.0 - U_{dm})\right) \quad \text{for } C_{dm} \ge 0.65$$
- If DualMind provides strong corroboration with zero unresolved objections, position sizing can expand up to $1.25\times$.
- Standard ATR stop-loss and take-profit levels are preserved.

#### Case 2: Discordant Critique (`CHALLENGE`)
When DualMind detects structural contradictions, liquidity traps, or unaddressed risks:
- **Fatal Flaw / Structural Invalidation ($S_{obj} = \text{HIGH}$ and $C_{dm} \ge 0.70$):**
  $$M = 0.0 \implies \text{ACTION} \leftarrow \text{NO\_TRADE}$$
  *Action:* The trade is vetoed immediately. JARVIS logs a `CRITIQUE_VETO_AVOIDED_RISK` event in the ledger.
- **Moderate Objection / Ambiguity ($S_{obj} = \text{MEDIUM}$ or $0.50 \le C_{dm} < 0.70$):**
  $$M = 0.25 \text{ to } 0.50$$
  *Action:* Sizing is aggressively downscaled by $50\%$ to $75\%$. Stop-loss distance is widened by $+0.5 \times \text{ATR}$ or trailed aggressively to mitigate false breakout risk.

#### Case 3: Epistemic Uncertainty (`INSUFFICIENT_EVIDENCE`)
When market conditions exhibit unprecedented regime dynamics or conflicting signals:
$$M = 0.50$$
- Position size halved to preserve capital.
- Take-profit hurdle reduced to capture quick liquidity.

---

## 5. Temporal Latency Envelopes & Execution Horizons

DualMind reasoning involves LLM token generation. The integration architecture strictly binds reasoning depth to the trading timeframe:

```
+--------------------+------------------+---------------------+-----------------------+---------------------+
| Trading Timeframe  | Target Horizon   | Max DualMind Timeout| Model Tier / Mode     | Red-Team Debate Max |
+--------------------+------------------+---------------------+-----------------------+---------------------+
| 1m Scalp           | 5 - 15 minutes   | BYPASS CRITIQUE     | None (Quant-only)     | 0 Rounds (Bypassed) |
| 5m Intraday        | 15 - 60 minutes  | 3.0 seconds         | Fast 8B / 14B Local   | 1 Round (Fast Red)  |
| 15m Momentum       | 1 - 4 hours      | 8.0 seconds         | 14B / 32B Local       | 2 Rounds            |
| 1h Swing           | 4 - 24 hours     | 20.0 seconds        | 32B / 70B Local/Cloud | 3 Rounds (Full)     |
| 1d Position        | 2 - 10 days      | 60.0 seconds        | Frontier Cloud / 70B  | 3 Rounds + Research |
+--------------------+------------------+---------------------+-----------------------+---------------------+
```

> [!IMPORTANT]
> For ultra-short horizons ($1\text{m}$ scalping), LLM latency violates the execution window. DualMind critique is automatically **bypassed**, and JARVIS executes solely via its deterministic quantitative engine.

---

## 6. Fault Tolerance, Resiliency & Degradation Modes

The integration implements a four-tier fail-safe hierarchy ensuring zero disruption to live market monitoring:

```
+------------------------------------+--------------------------+-------------------------------------------+
| Failure Event                      | Detection Threshold      | Fail-Safe Degradation Action              |
+------------------------------------+--------------------------+-------------------------------------------+
| DualMind Process Crash / Down      | Connection Refused       | Fallback to pure quantitative execution.  |
| DualMind Response Timeout          | > Timeout (e.g. 3.0s)    | Circuit breaker trips; log TIMEOUT_DEGRADE|
| Malformed JSON / Schema Error      | Pydantic ValidationError | Reject critique; log SCHEMA_VIOLATION     |
| Semantic Hallucination Trap        | Price mismatch > 0.5%    | Reject critique; log FACTUAL_DISCORDANCE  |
| Out of Memory (OOM) on Local Model | ResourceMonitor trigger  | Step down num_ctx or bypass critique      |
+------------------------------------+--------------------------+-------------------------------------------+
```

### 6.1 Factual Discordance Sanity Check
Before the Hybrid Decision Gate accepts any DualMind critique, it executes an automated **Factual Sanity Audit**:
```python
def verify_critique_factual_integrity(req: JarvisIntelligenceRequestV1, res: DualMindCritiqueResponseV1) -> bool:
    # Rule 1: Model must not contradict verifiable request metrics
    for claim in res.supporting_evidence + res.contradictory_evidence:
        if claim.attribution == "SUPPLIED_QUANT_FACT":
            if "rsi" in claim.statement.lower() and str(round(req.market_state.rsi_14, 1)) not in claim.statement:
                return False  # Hallucinated or corrupted numeric quote
    return True
```
If an LLM hallucinates or misquotes numbers supplied directly in the request, the critique is marked `CORRUPTED_FACT` and disqualified.

---

## 7. Dual-Attribution Prediction Ledger Architecture

Every evaluation processed by the system is recorded into the immutable prediction ledger ([ledger.py](file:///D:/ant/learning/ledger.py)) with dual attribution:

```json
{
  "prediction_id": "PRED-20261112-NSE-TCS-0042",
  "canonical_symbol": "NSE:TCS",
  "timestamp_utc": "2026-11-12T10:15:00Z",
  "quant_proposal": {
    "action": "BUY",
    "composite_confidence": 0.72,
    "quant_probabilities": {"buy": 0.68, "sell": 0.12, "no_trade": 0.20},
    "entry_price": 4120.50,
    "stop_loss": 4085.00,
    "take_profit": 4191.50
  },
  "dualmind_critique": {
    "response_id": "CRIT-20261112-0089",
    "recommendation": "CHALLENGE",
    "critique_confidence": 0.81,
    "epistemic_uncertainty": 0.35,
    "key_objection": "Heavy institutional call writing at 4150 strike creates immediate overhead supply wall.",
    "objection_severity": "HIGH",
    "attribution_ratio_factual": 0.85
  },
  "hybrid_decision": {
    "final_action": "NO_TRADE",
    "veto_triggered": true,
    "veto_reason": "DUALMIND_HIGH_SEVERITY_OVERHEAD_SUPPLY",
    "sizing_multiplier": 0.0
  },
  "outcome_resolution": {
    "status": "RESOLVED",
    "market_price_at_horizon": 4110.00,
    "max_favorable_excursion": 12.00,
    "max_adverse_excursion": -38.50,
    "theoretical_quant_pnl": -35.50,
    "actual_hybrid_pnl": 0.00,
    "critique_value_add": "PREVENTED_LOSS"
  }
}
```

### 7.1 Independent Red-Team Attribution
This dual record allows the [AccuracyEvaluator](file:///D:/ant/learning/accuracy_evaluator.py) to compute:
1. **Gross Quant Accuracy:** How accurate was the LightGBM champion on its own?
2. **Net Hybrid Accuracy:** How accurate was the system after DualMind red-teaming?
3. **Veto Precision:** When DualMind vetoed a trade, did the underlying market move against the proposed direction?
4. **Alpha Drag:** How many winning trades were erroneously vetoed by overcautious critiques?

---

## 8. Security & Local-First Isolation Perimeter

```
+---------------------------------------------------------------------------------------------------+
|                                       SECURITY & ISOLATION BOUNDARIES                             |
+---------------------------------------------------------------------------------------------------+
| 1. Loopback-Only Binding:                                                                         |
|    - JARVIS Bridge binds exclusively to 127.0.0.1:8000.                                           |
|    - DualMind Bridge binds exclusively to 127.0.0.1:8521.                                         |
|    - Zero public interface listening (0.0.0.0 is strictly forbidden).                             |
|                                                                                                   |
| 2. Scoped Token Authentication:                                                                   |
|    - Endpoints require HTTP Header: X-Bridge-Token: <HMAC-SHA256>                                 |
|    - Minimum required scope: read:market_data and evaluate:critique.                              |
|                                                                                                   |
| 3. Local Model Enforcement:                                                                       |
|    - Primary execution paths utilize local models via Ollama (DeepSeek-R1 / Qwen-2.5).            |
|    - External cloud LLM calls are gated by CloudExecutionGuard with mandatory spending limits.    |
|                                                                                                   |
| 4. Workspace Confinement:                                                                         |
|    - D:\jweb (JARVIS LIVE) remains completely inaccessible and unreferenced.                      |
|    - Test isolation guarantees zero writes to production JSONL ledgers.                           |
+---------------------------------------------------------------------------------------------------+
```

---

## 9. Implementation Roadmap & Milestones

Following user authorization, implementation proceeds across four controlled milestones:

1. **Milestone 1 — Contract Schemas & Bridge Endpoints:**
   - Implement `JarvisIntelligenceRequestV1` and `DualMindCritiqueResponseV1` in `D:\ant\bridge\schemas.py` and `D:\DualMind\integrations\jarvis_schemas.py`.
   - Register endpoints `POST /api/v1/critique/evaluate` in DualMind and `POST /bridge/v1/context/request` in JARVIS.
2. **Milestone 2 — Red-Team Debate Pipeline:**
   - Configure prompt templates for Primary Analyst and Red-Team Critic.
   - Enforce factual grounding and objection tracking.
3. **Milestone 3 — Hybrid Decision Gate & Dual Ledger:**
   - Implement `HybridDecisionGate` in `D:\ant\signals\fusion.py`.
   - Extend `PredictionLedgerService` with dual-attribution recording.
4. **Milestone 4 — Backtest Replay & Empirical Validation:**
   - Execute the 385-trade walk-forward historical evaluation.
   - Verify statistically significant Brier score and profit factor improvements.
