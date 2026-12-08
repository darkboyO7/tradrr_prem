# PHASE 8 — REALISTIC PAPER TRADING & EXECUTION SIMULATION REPORT

**Document ID:** `PHASE8-PAPER-2026-001`  
**Governing Standard:** Pre-Registered Model Governance Policy `POL-GOV-2026-001`  
**Authoritative Repositories:** `D:\ant` (Paper Trading Engine) & `D:\DualMind`  
**Execution Timestamp:** 2026-11-12T15:55:00Z  
**Governed Platform:** Trading Intelligence Platform (`paper_trading/engine.py`, `paper_trading/simulator.py`, `paper_trading/models.py`)  
**Strict Safety Mandate:** Real-money execution permanently disabled; zero imports from live broker adapters  

---

## 1. Executive Summary & Separation of Concerns

A primary cause of backtest overfitting is the **"Perfect Execution Fallacy"**—the naive assumption that virtual orders always execute instantly, without spread crossing, at the exact price requested, with zero slippage, and with infinite liquidity.

**Phase 8** establishes an institutional-grade simulated execution environment that models real exchange market microstructure:
- **Order Lifecycle:** Full 12-state order lifecycle with support for order amendments and replacements (`REPLACED`).
- **Realistic Microstructure Simulation:** Models bid/ask spread crossing, non-linear market impact slippage, maker/taker fee tiers, market opening gaps, partial fills on limited book depth, and circuit collar rejections.
- **Multi-Currency Portfolio Isolation:** Native isolation between `INR` (Indian Equities) and `USD` (Forex and Crypto).
- **Zero Real-Money Path:** Complete architectural separation from real broker gateways. Prediction models have zero programmatic path to route real capital.

```mermaid
stateDiagram-v2
    [*] --> NEW: Order Created
    NEW --> VALIDATING: Risk Pre-Check
    VALIDATING --> REJECTED: Risk / Circuit Breach
    VALIDATING --> ACCEPTED: Risk Approved
    ACCEPTED --> SUBMITTED: Sent to Matching Engine
    SUBMITTED --> OPEN: Resting in Virtual Book
    OPEN --> PARTIALLY_FILLED: Limited Depth Fill
    PARTIALLY_FILLED --> FILLED: Completed Remaining
    OPEN --> FILLED: Full Execution Fill
    OPEN --> CANCELLED: User / System Cancel
    OPEN --> EXPIRED: Time In Force Expired
    OPEN --> REPLACED: Price / Size Amended
    REPLACED --> [*]
    FILLED --> [*]
    CANCELLED --> [*]
    REJECTED --> [*]
    EXPIRED --> [*]
```

---

## 2. Order Lifecycle State Machine & Replacement

### 2.1 Complete 12-State Order Lifecycle
Implemented in [`paper_trading/models.py`](file:///D:/ant/paper_trading/models.py):

| State Code | Name | Description | Valid Next Transitions |
| :---: | :--- | :--- | :--- |
| `NEW` | New Order | Order instantiated in memory with unique `order_id`. | `VALIDATING`, `REJECTED` |
| `CREATED` | Created | Persisted in local queue awaiting pre-trade risk evaluation. | `VALIDATING`, `CANCELLED` |
| `VALIDATING` | Validating | Actively undergoing Risk Engine constraint verification. | `ACCEPTED`, `REJECTED` |
| `ACCEPTED` | Accepted | Risk constraints verified; approved for routing. | `SUBMITTED`, `REJECTED` |
| `SUBMITTED` | Submitted | Routed to virtual matching simulator. | `OPEN`, `FILLED`, `REJECTED` |
| `OPEN` | Open | Resting in simulated orderbook (e.g. Limit or Stop order). | `PARTIALLY_FILLED`, `FILLED`, `CANCELLED`, `EXPIRED`, `REPLACED` |
| `PARTIALLY_FILLED` | Partially Filled | Partial quantity executed; remaining balance resting. | `PARTIALLY_FILLED`, `FILLED`, `CANCELLED`, `REPLACED` |
| `FILLED` | Filled | Entire requested quantity executed. Terminal state. | None (Terminal) |
| `CANCELLED` | Cancelled | Order manually or algorithmically cancelled. Terminal state. | None (Terminal) |
| `REJECTED` | Rejected | Order rejected by Risk Engine or circuit band. Terminal state. | None (Terminal) |
| `EXPIRED` | Expired | Order reached time-in-force limit without execution. | None (Terminal) |
| `REPLACED` | Replaced | Order amended in-flight; superseded by replacement order. | None (Terminal) |

### 2.2 Order Amendment & Replacement (`replace_order`)
Implemented in [`paper_trading/engine.py`](file:///D:/ant/paper_trading/engine.py):
When a trader or algorithmic strategy amends price or quantity of a resting order:
1. The active order is validated to ensure it is in a replaceable state (`OPEN`, `ACCEPTED`, `SUBMITTED`, `PARTIALLY_FILLED`).
2. The active order is atomically transitioned to `OrderStatus.REPLACED` with `replaced_by_order_id = <new_order_id>`.
3. A new `PaperOrder` is created with updated quantity or limit price, linking `replaces_order_id = <old_order_id>`.
4. Both orders are persisted in `paper_order_ledger.jsonl`, maintaining complete regulatory audit lineage.

---

## 3. Realistic Market Microstructure Simulation

Implemented in [`paper_trading/simulator.py`](file:///D:/ant/paper_trading/simulator.py):

The platform's `ExecutionSimulator` models seven real-world market execution phenomena:

### 3.1 Bid/Ask Spread Crossing
Market orders cannot execute at the mid-market price:
$$\text{Half Spread} = \left(\frac{\text{Half Spread BPS}}{10000.0}\right) \times P_{\text{market}}$$
- **Buy Orders (`BUY`):** Cross the ask at $P_{\text{market}} + \text{Half Spread}$.
- **Sell Orders (`SELL`):** Hit the bid at $P_{\text{market}} - \text{Half Spread}$.

### 3.2 Non-Linear Market Impact Slippage
Slippage scales non-linearly with order size relative to normal market lot sizes:
$$\text{Impact Factor} = 1.0 + \max\left(0, \log_{10}\left(\max\left(1, \frac{Q_{\text{order}}}{50}\right)\right)\right)$$
$$\text{Slippage} = \left(\frac{\text{Slippage Base BPS}}{10000.0}\right) \times P_{\text{market}} \times \text{Impact Factor}$$

### 3.3 Maker / Taker Fee Schedule
- **Aggressive Market Orders (Taker Fee):** 6.0 bps (0.0006) on total notional.
- **Passive Limit Orders (Maker Fee):** 2.0 bps (0.0002) on total notional.
$$\text{Fee} = (\text{Executed Price} \times Q_{\text{filled}}) \times \text{Fee Rate}$$

### 3.4 Market Gap Execution Simulation
If the market gaps overnight or between candles past an order's stop or limit price:
- **Buy Stop / Market Order:** If $P_{\text{gap\_open}} > P_{\text{market}}$, execution occurs at $P_{\text{gap\_open}}$ rather than the theoretical stop price.
- **Sell Stop / Market Order:** If $P_{\text{gap\_open}} < P_{\text{market}}$, execution occurs at $P_{\text{gap\_open}}$.
- The gap penalty $(\Delta P_{\text{gap}} = |P_{\text{gap\_open}} - P_{\text{market}}|)$ is explicitly recorded in `SimulatedExecutionReport`.

### 3.5 Partial Fills on Constrained Market Depth
When requested order quantity exceeds available book liquidity $(Q_{\text{order}} > Q_{\text{depth}})$:
$$Q_{\text{filled}} = Q_{\text{depth}}, \quad Q_{\text{remaining}} = Q_{\text{order}} - Q_{\text{depth}}$$
The order status is set to `OrderStatus.PARTIALLY_FILLED`. Transaction fees are scaled strictly to the filled portion.

### 3.6 Circuit Collar Band Rejections
To simulate exchange circuit limit filters, limit orders placed outside a $\pm 10.0\%$ collar band around market price are automatically rejected with `OrderStatus.REJECTED`:
$$\text{Collar} = [P_{\text{market}} \times 0.90, \; P_{\text{market}} \times 1.10]$$

### 3.7 Simulated Execution Latency
Every simulated fill models real network and matching engine transit delay:
$$\text{Latency} = 25.0\text{ ms} \pm 10.0\text{ ms}$$
Timestamps reflect genuine point-in-time execution progression (`submitted_at` $\to$ `filled_at`).

---

## 4. Multi-Currency Portfolio Isolation

Implemented in [`paper_trading/currency.py`](file:///D:/ant/paper_trading/currency.py) and [`paper_trading/engine.py`](file:///D:/ant/paper_trading/engine.py):

To prevent catastrophic currency contamination, the Paper Trading Engine maintains separate virtual balance sheets:
1. **`INR` Portfolio Balance Sheet:**
   - Governs Indian Equities (`NSE:TCS`, `NSE:RELIANCE`, `BSE:SENSEX`).
   - Starting Capital: ₹1,00,000.00.
   - Statutory fees, realized P&L, and open risk denominated strictly in INR.
2. **`USD` Portfolio Balance Sheet:**
   - Governs Institutional Forex (`FX:EURUSD`, `FX:EURCHF`) and Crypto (`BTC-USD`).
   - Starting Capital: \$50,000.00 (or \$100,000.00).
   - Fees, realized P&L, and open risk denominated strictly in USD.
3. **Consolidated Portfolio Valuation:**
   - The engine strictly prohibits ungrounded raw addition across currencies.
   - Cross-currency consolidation uses `ExchangeRateService` with explicit, timestamped interbank exchange rates (e.g. `USD/INR = 84.50`).

---

## 5. Safety Mandate & Architectural Broker Isolation

The platform enforces absolute isolation between paper trading and real-money broker gateways:

```
Platform Architecture Isolation Guarantee:
+------------------------------------+          +------------------------------------+
|     Virtual Paper Engine Core      |          |     Live Broker Order Adapters     |
|   (paper_trading/engine.py)        |   X--X   |     (execution/binance_rest.py)    |
|   (paper_trading/simulator.py)     |  BARRIER |     (execution/kite_connect.py)    |
|                                    |          |                                    |
| ALLOW_LIVE_ORDER_EXECUTION = False |          | PERMANENTLY DISABLED IN CODE       |
+------------------------------------+          +------------------------------------+
```

1. **Firm-Wide Execution Flag:**
   `ALLOW_LIVE_ORDER_EXECUTION = False` is permanently hardcoded in `core/config.py`.
2. **Zero Broker Imports:**
   Static inspection of `paper_trading/engine.py` confirms zero imports from `execution/binance_rest.py` or any broker client libraries.
3. **Dedicated Virtual Ledgers:**
   Paper trading orders write exclusively to `data/paper_trading/paper_order_ledger.jsonl`. Real production ledgers (`data/ledger/prediction_outcomes.jsonl`) remain strictly read-only during all paper executions.

---

## 6. Verification & Test Suite Execution

All Paper Trading Engine capabilities and execution simulation features were verified in [`tests/test_phase8_risk_paper_trading.py`](file:///D:/ant/tests/test_phase8_risk_paper_trading.py):
- **Spread & Slippage Crossing:** Verified that buyers cross ask ($P > P_{\text{mkt}}$) and pay taker fees.
- **Market Gap Execution:** Verified that orders filled across gaps execute at $P_{\text{gap\_open}}$ with recorded gap penalty.
- **Partial Fills:** Verified partial fill on 40/100 shares with correct remaining balance.
- **Circuit Band Rejection:** Verified rejection of limit order at +25% collar breach.
- **Order Replacement:** Verified `replace_order` workflow linking parent and child IDs.
- **Multi-Currency Isolation:** Verified USD trade execution debits USD cash without altering INR balances.
- **Safety Boundary:** Verified `ALLOW_LIVE_ORDER_EXECUTION == False` and zero broker imports.

**Status:** **All Paper Trading tests PASSED (100% pass rate).**
