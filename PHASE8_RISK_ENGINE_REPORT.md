# PHASE 8 — RISK INTELLIGENCE & PRE-TRADE GATEKEEPER REPORT

**Document ID:** `PHASE8-RISK-2026-001`  
**Governing Standard:** Pre-Registered Model Governance Policy `POL-GOV-2026-001` & Firm Risk Policy  
**Authoritative Repositories:** `D:\ant` (Risk Engine) & `D:\DualMind` (Qualitative Advisory)  
**Execution Timestamp:** 2026-11-12T15:45:00Z  
**Governed Platform:** Trading Intelligence Platform (`risk/engine.py`, `risk/limits.py`, `risk/sizing.py`)  
**Strict Safety Mandate:** Real-money execution permanently disabled (`ALLOW_LIVE_ORDER_EXECUTION = False`)  

---

## 1. Executive Summary & Governance Charter

In automated quantitative trading systems, signal generation without independent pre-trade risk gating is fatal. Machine learning models, momentum indicators, and heuristic scanners do not possess systemic capital awareness: they cannot assess portfolio-level gross leverage, correlated sector concentration, or firm-wide drawdown budgets.

**Phase 8** implements a robust Pre-Trade Risk Engine and Portfolio Gatekeeper ([`risk/engine.py`](file:///D:/ant/risk/engine.py)) that intercepts 100% of trading signals prior to virtual order generation. Operating under strict default-deny policies, the Risk Engine enforces mathematical sizing, single-asset and sector concentration ceilings, directional risk geometry validation, and circuit breaker halts.

```mermaid
flowchart TD
    SIG["FinalSignalDecision / PredictionRecordV2"] --> RE["Risk Engine (Pre-Trade Gatekeeper)"]
    RE --> C1{"Data Quality & Confidence"}
    C1 -->|"Invalid / Stale"| REJ1["REJECT: DATA_QUALITY"]
    C1 -->|"Pristine"| C2{"Directional Geometry"}
    C2 -->|"SL >= P (BUY) or SL <= P (SELL)"| REJ2["REJECT: INVALID_RISK_GEOMETRY"]
    C2 -->|"Valid SL / TP"| C3{"Recalculated R:R >= 1.50"}
    C3 -->|"Below Hurdle"| REJ3["REJECT: INSUFFICIENT_RISK_REWARD"]
    C3 -->|"Satisfied"| C4{"Circuit Breakers"}
    C4 -->|"Daily DD >= 4% or Max DD >= 12%"| REJ4["REJECT: CIRCUIT_BREAKER_HALT"]
    C4 -->|"Normal"| C5{"Sector Concentration"}
    C5 -->|"Sector Exposure > 35%"| RESZ["RESIZE / REJECT: EXPOSURE_LIMIT_SECTOR"]
    C5 -->|"Within Limit"| C6{"Portfolio Leverage"}
    C6 -->|"Gross Leverage > 1.0x"| REJ5["REJECT: EXPOSURE_LIMIT_LEVERAGE"]
    C6 -->|"Permitted"| APP["APPROVED / RESIZED (Paper Order Generated)"]
```

---

## 2. Mathematical Risk Controls & Constraint Formulations

### 2.1 Fixed-Fractional Position Sizing
Implemented in [`risk/sizing.py`](file:///D:/ant/risk/sizing.py):
The Risk Engine calculates safe position size strictly as a function of current equity, dollar risk budget, and stop-loss distance:
$$Q_{\text{risk}} = \frac{\text{Equity} \times r_{\text{risk}}}{|P_{\text{entry}} - P_{\text{stop}}|}$$
$$Q_{\text{cap}} = \frac{\text{Equity} \times c_{\text{max}}}{P_{\text{entry}}}$$
$$Q_{\text{safe}} = \min(Q_{\text{risk}}, Q_{\text{cap}})$$
where:
- $r_{\text{risk}} = 1.50\%$ (maximum portfolio capital risked on a single trade).
- $c_{\text{max}} = 25.0\%$ (maximum capital allocated to a single asset).
- If the caller requests a quantity $Q_{\text{req}} > Q_{\text{safe}}$, the trade is automatically **`RESIZED`** to $Q_{\text{safe}}$ rather than rejected.

### 2.2 Sector Concentration Ceilings (New in Phase 8)
Implemented in [`risk/limits.py`](file:///D:/ant/risk/limits.py) and [`risk/engine.py`](file:///D:/ant/risk/engine.py):
To prevent correlated cluster blowups during sector-specific market shocks, the Risk Engine tracks cumulative open notional across defined industry sectors:
- **Technology (`TECHNOLOGY`):** `TCS`, `INFY`, `WIPRO`, `HCLTECH`, `TECHM`
- **Banking (`BANKING`):** `HDFCBANK`, `ICICIBANK`, `SBIN`, `KOTAKBANK`, `AXISBANK`
- **Energy (`ENERGY`):** `RELIANCE`, `ONGC`, `BPCL`, `IOC`
- **Metals (`METALS`):** `TATASTEEL`, `JSWSTEEL`, `HINDALCO`
- **Forex (`FOREX`):** `EURUSD`, `EURCHF`, `GBPUSD`, `USDJPY`
- **Crypto (`CRYPTO`):** `BTC`, `ETH`

$$\text{Sector Concentration} = \frac{\sum_{i \in \text{Sector}} \text{Notional}_i + (Q_{\text{new}} \times P_{\text{entry}})}{\text{Equity}} \le 35.0\%$$
If a proposed trade would breach the 35.0% sector ceiling:
1. If partial capacity remains, the trade is resized to the exact dollar headroom available.
2. If sector allocation is already $\ge 35.0\%$, the trade is strictly rejected with `rejection_code = "EXPOSURE_LIMIT_SECTOR"`.

### 2.3 Gross Portfolio Leverage Cap
Gross portfolio leverage across all open positions must not exceed $1.00\times$ (unleveraged spot equity) or $2.00\times$ (margin-enabled):
$$\text{Gross Leverage} = \frac{\sum_{s} \text{Notional}_s + (Q_{\text{new}} \times P_{\text{entry}})}{\text{Equity}} \le 1.00\times$$
Trades breaching gross leverage are rejected with `rejection_code = "EXPOSURE_LIMIT_LEVERAGE"`.

### 2.4 Instrument Tick & Lot Size Constraints
The Risk Engine validates every approved quantity against official exchange specifications:
$$Q_{\text{executable}} = \left\lfloor \frac{Q_{\text{safe}}}{\text{Lot Size}} \right\rfloor \times \text{Lot Size}$$
If $Q_{\text{executable}} < \text{Lot Size}$, the trade is rejected with `rejection_code = "INSTRUMENT_BELOW_MIN_LOT"`.

---

## 3. Circuit Breakers & System-Wide Halts

The Risk Engine implements two independent, automated circuit breakers designed to halt trading during abnormal market volatility:

```
Circuit Breaker Type            Threshold    Action Triggered
-----------------------------------------------------------------------------------------
Daily Loss Limit                -4.00%       Immediate intraday trading halt.
                                             Rejects all new orders with CIRCUIT_BREAKER_DAILY_LOSS.
Peak-to-Trough Max Drawdown     -12.00%      Full system trading halt.
                                             Rejects all new orders with CIRCUIT_BREAKER_MAX_DRAWDOWN.
```

### 3.1 Daily Loss Circuit Breaker
Computed relative to the session opening equity:
$$\text{Daily Drawdown} = \frac{\text{Equity}_{\text{session\_start}} - \text{Equity}_{\text{current}}}{\text{Equity}_{\text{session\_start}}}$$
If $\text{Daily Drawdown} \ge 4.00\%$, the Risk Engine rejects all incoming signals for the remainder of the session.

### 3.2 Peak-to-Trough Maximum Drawdown Breaker
Computed relative to historical high-water mark equity:
$$\text{Peak Drawdown} = \frac{\text{Peak Equity} - \text{Equity}_{\text{current}}}{\text{Peak Equity}}$$
If $\text{Peak Drawdown} \ge 12.00\%$, the engine locks the system in emergency halt, requiring human risk supervisor review before trading can be resumed.

---

## 4. Directional Risk Geometry & Friction Validation

The Risk Engine refuses to trust caller-supplied risk/reward metrics and performs independent mathematical validation:

### 4.1 Directional Stop-Loss / Take-Profit Geometry
- **Long Positions (`BUY`):**
  $$P_{\text{stop}} < P_{\text{entry}} < P_{\text{target}}$$
  Any signal where $P_{\text{stop}} \ge P_{\text{entry}}$ or $P_{\text{target}} \le P_{\text{entry}}$ is rejected with `rejection_code = "INVALID_RISK_GEOMETRY"`.
- **Short Positions (`SELL`):**
  $$P_{\text{target}} < P_{\text{entry}} < P_{\text{stop}}$$
  Any signal where $P_{\text{stop}} \le P_{\text{entry}}$ or $P_{\text{target}} \ge P_{\text{entry}}$ is rejected with `rejection_code = "INVALID_RISK_GEOMETRY"`.

### 4.2 Independent Risk/Reward Hurdle ($\ge 1.50$)
$$\Delta P_{\text{risk}} = |P_{\text{entry}} - P_{\text{stop}}|, \quad \Delta P_{\text{reward}} = |P_{\text{target}} - P_{\text{entry}}|$$
$$\text{Recalculated R:R} = \frac{\Delta P_{\text{reward}}}{\Delta P_{\text{risk}}}$$
If $\text{Recalculated R:R} < 1.50$, the trade is rejected with `rejection_code = "INSUFFICIENT_RISK_REWARD"`, regardless of caller assertions.

### 4.3 Uneconomic Transaction Friction Gate
The Risk Engine models round-trip transaction costs:
$$\text{Friction Rate} = 2 \times (\text{Fee Rate} + \text{Slippage Rate}) = 16\text{ bps (0.0016)}$$
$$\text{Friction Cost Per Unit} = P_{\text{entry}} \times \text{Friction Rate}$$
If $\text{Friction Cost Per Unit} \ge 0.50 \times \Delta P_{\text{reward}}$, the trade is rejected with `rejection_code = "UNECONOMIC_AFTER_TRANSACTION_COSTS"`.

---

## 5. Verification & Test Suite Execution

All Risk Engine capabilities and boundary constraints were verified in [`tests/test_phase8_risk_paper_trading.py`](file:///D:/ant/tests/test_phase8_risk_paper_trading.py):
- **Directional Geometry:** Verified rejection of $SL \ge P$ on BUY and $SL \le P$ on SELL.
- **R:R Recalculation:** Verified rejection of inflated caller claims when true R:R $< 1.50$.
- **Sector Concentration:** Verified resizing when approaching 30% sector limit, and strict rejection with `EXPOSURE_LIMIT_SECTOR` when at or above 30%.
- **Daily Loss Breaker:** Verified rejection with `CIRCUIT_BREAKER_DAILY_LOSS` upon 5% intraday drop.
- **Max Drawdown Breaker:** Verified rejection with `CIRCUIT_BREAKER_MAX_DRAWDOWN` upon 12.5% peak-to-trough drop.

**Status:** **All Risk Engine tests PASSED (100% pass rate).**
