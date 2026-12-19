# JARVIS Neural Intelligence — NI-12 Independent Acceptance Audit
## Deliverable 6: Root-Cause Analysis of Reported Bridge Regression Failure

**Directive:** `JARVIS-NI12-INDEPENDENT-ACCEPTANCE` (Section 6)  
**Target Test:** `tests/test_bridge_phase1.py::test_stale_holiday_disconnected_and_unavailable_propagation`  
**Mode:** Read-Only Forensic Investigation *(Zero Source Edits Made)*

---

## 1. Empirical Reproduction Across Wall-Clock Windows

The exact single test was re-executed with **zero source changes**:

| Execution Timestamp (`IST` / `UTC`) | NSE Market Clock Window | Result | Observed Failure / Output |
| :--- | :--- | :---: | :--- |
| `2026-12-10 22:54 IST` (`17:24 UTC`) | After hours (`CLOSED`) | **PASS** | `18/18` passed in `test_bridge_phase1.py` |
| **`2026-12-11 09:02:54 IST`** (`03:32:54 UTC`) | **`09:00–09:15 IST` NSE Pre-Market** | **FAIL** | `AssertionError: assert 'PRE-MARKET' == 'CACHED'` at [`test_bridge_phase1.py:694`](file:///d:/ant/tests/test_bridge_phase1.py#L694) |
| **`2026-12-11 09:16:15 IST`** (`03:46:15 UTC`) | **Regular Open (`>= 09:15 IST`)** | **PASS** | `1 passed, 17 deselected in 4.35s`; full `66`-test run `66 passed in 46.99s` (`18/18` in `test_bridge_phase1.py`) |

---

## 2. Exact Line-Level Technical Root Cause

1. **Test Fixture Setup ([`tests/test_bridge_phase1.py:650-694`](file:///d:/ant/tests/test_bridge_phase1.py#L650-L694)):**
   - Seeds `NSE:TCS` with a fixed historical holiday timestamp (`holiday_quote_ts = 2026-11-09 10:29:52Z`) and explicitly forces `st_tcs.session_open = True`, asserting `m_tcs.provenance.data_freshness_status == "CACHED"`.
   - **Crucially, the test never mocks/freezes wall-clock `datetime.now()`** inside `MarketStateService` or `classify_data_freshness`.
2. **Production Freshness Precedence ([`D:\ant\data\market_state.py:211-273`](file:///d:/ant/data/market_state.py#L211-L273)):**
   - `now_dt = now or datetime.now(UTC)` (`line 211`).
   - **Priority Step `#5` (`lines 238-243`):** Checks live local clock for Indian Equities:
     `if market in (MarketType.NSE, MarketType.BSE) and kolkata_now.weekday() in (0,1,2,3,4) and time(9, 0) <= kolkata_now.time() < time(9, 15): return DataFreshnessStatus.PRE_MARKET`
   - **Priority Step `#11` (`lines 270-273`):** Evaluates timestamp staleness (`if age_sec > stale_threshold_seconds: return DataFreshnessStatus.CACHED`).
3. **Why Failure Triggered Strictly Between `09:00:00` and `09:14:59 IST`:**
   - Because Priority `#5` runs *before* Priority `#11`, running this unmocked test during Monday–Friday `09:00–09:15 IST` causes `classify_data_freshness()` to return `"PRE-MARKET"` regardless of the injected November holiday quote being days/months old (`age_sec >> 36,000s`). Once host time crossed `09:15:00 IST`, Step `#5` no longer matched and Step `#11` returned `"CACHED"`, passing `18/18` immediately without changing a single byte of code!

---

## 3. Classification & Proposed Non-Invasive Remediation

- **Root Cause Classification:** **Time-dependent test fixture + subtle production freshness precedence interaction** (NOT a Neural Intelligence regression; `test_bridge_phase1.py` and `market_state.py` were not modified during `NI-01`–`NI-11`).
- **Recommended Fixes (When Future Changes Are Authorized):**
  1. **Test Fixture Fix (`tests/test_bridge_phase1.py:640-696`):** Monkeypatch/freeze wall-clock time (`datetime.now`) in `data.market_state` to `2026-11-10 04:30:00Z` (`10:00:00 IST`, the exact simulated holiday mid-session hour described in the test docstring) so the test is 100% deterministic at every minute of the day.
  2. **Optional Domain Guard (`data/market_state.py:238-243`):** Optionally consider checking whether multi-day/critical staleness (e.g., previous-holiday quote `> 12h` old) should still yield `CACHED`/`STALE` rather than masking holiday staleness under `PRE-MARKET` during `09:00–09:15 IST`.
