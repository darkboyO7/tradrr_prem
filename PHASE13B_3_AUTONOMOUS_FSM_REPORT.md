# PHASE 13B.3 — AUTONOMOUS TRADING 9-STATE FSM & CIRCUIT BREAKERS REPORT
**Milestone:** Phase 13B.3 Verification & Internal Acceptance Gate C  
**Application:** JARVIS Quantitative Trading Intelligence Platform  
**Target Repository:** `D:\ant`  
**Execution Agent:** Antigravity  
**Date:** November 20, 2026  
**Status:** PASSED (Gate C Cleared)

---

## 1. Executive Summary

Phase 13B.3 establishes the institutional 9-state governance Finite State Machine (`paper_trading/fsm.py`) governing autonomous paper trading operations.

This architecture removes human friction while guaranteeing that the autonomous execution loop operates under strict, fail-closed safety interlocks. Under no circumstances can simulated orders be executed autonomously unless the system is in the `PAPER_TRADING` state with active operator authorization.

All critical emergency procedures, exchange operating hours, market data freshness guards, and circuit breaker trip conditions are automated with state persistence across application restarts.

---

## 2. Institutional 9-State Lifecycle Architecture

### A. Operational States (`paper_trading/fsm.py`)

| State | Role & Behavioral Specification |
| :--- | :--- |
| **`STOPPED`** | All autonomous background routines idle; no market connections active. |
| **`RECOVERY`** | Replaying immutable ledger, recovering cash balances, reconstructing positions. |
| **`OBSERVATION`** | Market feeds live, ML models generating predictions, scanner running; execution suppressed. |
| **`MARKET_CLOSED`** | Outside official exchange hours (e.g. NSE 09:15–15:30 IST); order routing suspended. |
| **`PAPER_TRADING`** | Active autonomous simulated execution; requires operator authorization & valid risk tokens. |
| **`PAUSED`** | Operator temporarily suspended autonomous order execution. |
| **`DATA_UNAVAILABLE`** | Market data feed disconnected, stale (>60s lag), or quarantined; orders blocked. |
| **`RISK_LOCKOUT`** | Intraday loss $\ge 2\%$, peak drawdown $\ge 10\%$, or 5 consecutive losses tripped. |
| **`EMERGENCY_STOP`** | Operator kill switch engaged; all pending orders cancelled, all open positions liquidated. |

### B. Valid State Transition Matrix

```mermaid
stateDiagram-v2
    [*] --> STOPPED
    STOPPED --> RECOVERY
    RECOVERY --> OBSERVATION
    RECOVERY --> STOPPED
    OBSERVATION --> PAPER_TRADING : Operator Authorized
    OBSERVATION --> MARKET_CLOSED
    OBSERVATION --> DATA_UNAVAILABLE
    OBSERVATION --> PAUSED
    OBSERVATION --> STOPPED
    PAPER_TRADING --> PAUSED
    PAPER_TRADING --> MARKET_CLOSED : Outside Trading Hours
    PAPER_TRADING --> DATA_UNAVAILABLE : Feed Stale (>60s)
    PAPER_TRADING --> RISK_LOCKOUT : Circuit Breaker Tripped
    PAPER_TRADING --> OBSERVATION : De-authorized
    PAPER_TRADING --> STOPPED
    PAUSED --> PAPER_TRADING : Operator Resume
    PAUSED --> OBSERVATION
    PAUSED --> STOPPED
    MARKET_CLOSED --> PAPER_TRADING : Market Open (Authorized)
    MARKET_CLOSED --> OBSERVATION : Market Open (Default)
    MARKET_CLOSED --> STOPPED
    DATA_UNAVAILABLE --> PAPER_TRADING : Feed Restored
    DATA_UNAVAILABLE --> OBSERVATION
    DATA_UNAVAILABLE --> STOPPED
    RISK_LOCKOUT --> OBSERVATION : Daily Rollover / Override
    RISK_LOCKOUT --> STOPPED
    ANY_STATE --> EMERGENCY_STOP : Kill Switch
    EMERGENCY_STOP --> STOPPED : Fail-Closed Liquidation
```

### C. Circuit Breaker & Safety Interlocks
1. **Level 1 (Per-Trade):** `RiskEngine` mathematical risk/reward $\ge 1.50$, friction ceiling $< 50\%$, single-asset exposure $\le 25\%$, and gross leverage $\le 1.0\times$.
2. **Level 2 (Consecutive Loss Cooldown):** 3 consecutive losses $\to$ automated 60-minute cooling-off period (`CONSECUTIVE_LOSS_COOLDOWN`).
3. **Level 3 (Intraday Session Lockout):** Intraday loss $\ge 2.0\%$ or 5 consecutive losses $\to$ automated transition to `RISK_LOCKOUT`.
4. **Level 4 (Peak Drawdown Lockout):** Peak-to-trough drawdown $\ge 10.0\%$ $\to$ automated transition to `RISK_LOCKOUT` requiring manual operator acknowledgment.
5. **Level 5 (Emergency Stop):** Instantaneous fail-closed liquidation closing 100% of open positions at market, cancelling 100% of pending orders, and halting in `STOPPED`.

---

## 3. Test Verification Suite (`tests/test_phase13b3_fsm.py`)

A comprehensive unit test suite was implemented and verified with zero mocking of state logic:

```
tests\test_phase13b3_fsm.py::test_all_9_states_and_valid_transitions PASSED
tests\test_phase13b3_fsm.py::test_invalid_transitions_rejected PASSED
tests\test_phase13b3_fsm.py::test_unauthorized_autonomous_trading_rejected PASSED
tests\test_phase13b3_fsm.py::test_auto_transition_on_market_open_close PASSED
tests\test_phase13b3_fsm.py::test_auto_transition_on_feed_disconnection_and_stale_data PASSED
tests\test_phase13b3_fsm.py::test_auto_transition_on_circuit_breaker_trip PASSED
tests\test_phase13b3_fsm.py::test_emergency_stop_fail_closed_liquidation PASSED
tests\test_phase13b3_fsm.py::test_recovery_from_lockout PASSED
tests\test_phase13b3_fsm.py::test_fsm_state_persistence_across_restarts PASSED
```

### Cumulative Regression Suite:
```
tests\test_phase13b1_financial_recovery.py: 8 passed
tests\test_phase13b2_centralized_risk.py: 8 passed
tests\test_phase13b3_fsm.py: 9 passed
Total: 25 passed in 5.59s (100% PASS, 0 failures, 0 regressions)
```

---

## 4. Acceptance Gate C Verdict

| Verification Criteria | Expected Result | Actual Result | Status |
| :--- | :--- | :--- | :--- |
| **9-State Lifecycle** | Full lifecycle traversable via valid transitions | All 9 states verified | **PASS** |
| **Invalid Transitions** | Illegal jumps rejected with state preserved | Rejected, state unchanged | **PASS** |
| **Operator Authorization** | Active trading blocked without explicit authorization | Transition blocked | **PASS** |
| **Exchange Hours Schedule** | Auto-transition to `MARKET_CLOSED` outside hours | Auto-transitioned | **PASS** |
| **Feed Freshness Guard** | Lag $>60$s auto-transitions to `DATA_UNAVAILABLE` | Auto-transitioned | **PASS** |
| **Circuit Breakers** | Daily loss / peak DD / 5 losses trips `RISK_LOCKOUT` | Auto-transitioned | **PASS** |
| **Emergency Stop Liquidation** | All orders cancelled, all positions closed | 0 orders, 0 open positions | **PASS** |
| **Lockout Recovery** | Unlatches only when risk limits clear | Unlocked safely | **PASS** |
| **State Persistence** | State survives process shutdown and restart | State restored from JSON | **PASS** |

**Internal Acceptance Gate C:** **PASSED**  
**Advancement:** Authorizing immediate transition to **Phase 13B.4: Autonomous Execution Loop**.
