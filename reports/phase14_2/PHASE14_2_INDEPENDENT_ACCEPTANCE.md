# JARVIS PHASE 14.2 — INDEPENDENT SECURITY AND AUTONOMOUS PAPER-TRADING ACCEPTANCE REPORT

**Directive ID:** `JARVIS-PHASE14-2`  
**Primary Repository:** `D:\ant` (`safe-release-baseline` @ `283f1f43d5c71fa989405c48420c46fafe6ab359`)  
**Secondary Advisory System:** `D:\DualMind`  
**Verification Date:** `2026-11-27`  
**Execution Environment:** Windows / PowerShell / Python `3.14.7` (`pytest 9.1.1`)  
**Overall Acceptance Verdict:** **`NO-GO`** *(Autonomous Paper Trading MUST remain `ENABLE_AUTONOMOUS_PAPER_TRADING=False`; supervised/manual simulated testing permitted only under listed safeguards)*

---

## Executive Summary & Findings Scorecard

Independent forensic inspection, live market-feed probing, and isolated test execution across `D:\ant` and `D:\DualMind` confirm that Phase 14.1 (`DEF-14-01`, `REC-14-01`, `REC-14-03`) improved default simulated-order gating, **but autonomous paper trading is NOT safe to enable yet.**

During Phase 14.2 verification, we directly identified and resolved **five in-scope Phase 14.1/test-isolation defects** (with full pre-edit backups preserved in `D:\ant\backups\phase14_2_pre_verification\`):
1. Un-tokenized `DesktopServiceController.submit_forex_paper_order` route (`REC-14-01`) and unit-vs-lot conversion to `RiskEngine`.
2. Four residual `DEF-14-01` defects in `PaperTradingEngine.process_approved_signal`: silent override of explicit excess `quantity`, `AttributeError` crash on malformed non-`RiskApprovalToken` objects before reaching `INVALID_TOKEN_TYPE`, `.price` attribute typo (`RiskApprovalToken` exposes `price_bound`), and duplicate `paper_order_ledger.jsonl` record emission.
3. Critical `tests/conftest.py` isolation gaps (`consumed_tokens.jsonl`, `paper_session_state.json`, `fsm_state.json`, `DEFAULT_PAPER_STORE_DIR`, and `TokenReplayCache`/`RiskEngine` singleton persistence across tests).
4. Deadlock in `tests/test_phase14_2_security_and_acceptance.py::TestPhase142EffectiveTokenEnforcement::test_concurrent_thread_token_consumption_atomic` (`with cache._cache_lock:` around `cache.is_consumed()`, which acquires the same non-reentrant `threading.Lock`).
5. False test category assertion in `test_exact_seven_pairs_and_majors_crosses_categories` (`EURGBP` and `EURCHF` are `ForexPairCategory.MINOR`, not `CROSS`).

However, **critical security, governance, provenance, and multi-process boundaries remain broken or contradicted**, resulting in a **`NO-GO`** verdict:

| Task / Area | Scope Claim Verified | Verdict Rating | Core Evidence Summary |
| :--- | :--- | :--- | :--- |
| **Task 1 (`DEF-14-01`)** | `process_approved_signal()` unified, token-enforced, metadata-preserving | **`PARTIALLY VERIFIED`** | Single AST definition confirmed (`paper_trading/engine.py:1498-1745`). Fixed excess-qty silent override, malformed-token `AttributeError`, `.price`->`price_bound`, and double ledger write. `verify_risk_token_for_order` still strips exchange prefix via `split(":")[-1]`. |
| **Task 2 (`REC-14-01`)** | `ENFORCE_RISK_TOKENS` always enforced & cryptographically replay-safe | **`PARTIALLY VERIFIED`** | Defaults are fail-closed (`ENFORCE_RISK_TOKENS=True`), but `Settings` lacks a strict validator (`ENFORCE_RISK_TOKENS=false` env var & runtime `settings.ENFORCE_RISK_TOKENS=False` disable checks outside `process_approved_signal`); direct `require_risk_token=False` bypasses exist on `create_manual_order`, `execute_order`, `open_position`; ephemeral `os.urandom(32)` key; `TokenReplayCache` is NOT multi-process safe and `verify_risk_token_for_order` is non-atomic outside caller locks. |
| **Task 3 (Route Audit)** | Every order-entry path fails closed without `RiskApprovalToken` | **`PARTIALLY VERIFIED`** | `DesktopServiceController.submit_forex_paper_order` was un-tokenized (fixed in Phase 14.2); `AlgoEngine.execute_algo_plan` (`/execution/algo/execute`) reports `status="COMPLETED"` / `filled_quantity=2.0` even when `SimulatedExecutionClient` rejects for `NO_RISK_TOKEN`; FastAPI write routes enforce `401` API key; `backtesting/replay.py` & `SimulatedExecutionClient` break legacy un-tokenized flows (35 legacy pytest failures). |
| **Task 4 (`REC-14-03`)** | 7-pair Forex whitelist consistent end-to-end & live data sound | **`PARTIALLY VERIFIED`** | `AUTONOMOUS_FOREX_WHITELIST` & `ForexPaperTradingEngine.open_position()` enforce the exact 7 pairs. **Contradiction in `paper_trading/worker.py`:** `MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS` only allows `EURUSD`/`EURCHF`, `PERMANENT_GOVERNANCE_BLOCKLIST` blocks `FX:EURUSD`/`FX:EURCHF`, and worker routes to equity-style `PaperTradingEngine` (`1d`) instead of `ForexPaperTradingEngine`. Live feed check observed `USDCAD` 5.25-pip cross-provider discrepancy (`has_anomaly=True`), `EURGBP` `vol=0.0` latest 5m candle, and local clock `timestamp_utc` stamping. |
| **Task 5 (Quotex & DualMind)** | Quotex cannot get tokens or create positions, historical not live; DualMind advisory-only | **`CONTRADICTED`** | **Quotex execution blocking** across paper engines & `QuotexExecutionClient` is **`VERIFIED`**, and **DualMind advisory isolation** (`18/18` DualMind tests, read-only bridge, `trade_authorized=False`) is **`VERIFIED`**. However, **Quotex token issuance is `CONTRADICTED`**: `RiskEngine.issue_manual_approval_token` APPROVES and signs tokens for `QUOTEX:EURUSD_OTC`, `QUOTEX:EURUSD`, and `EURUSD_OTC` when R:R >= `1.50` (masked in Phase 14.1 tests by R:R=`1.00`). Furthermore, **`QuotexNormalizer.to_core_candle()`** emits `core.events.Candle` objects defaulting to **`DataSourceState.LIVE_VERIFIED`**. |
| **Task 6 (Isolated Tests)** | Reproducible isolated suites with zero production ledger mutations | **`PARTIALLY VERIFIED`** | Fixed `tests/conftest.py` isolation bug (`consumed_tokens.jsonl` and `paper_session_state.json` had leaked prior to fix at `12:00:52-53`). Post-fix: Phase 14.2 (`31/31`), Phase 14.1 (`14/14`), DualMind (`18/18`) pass (`100%`). Phase 13B/13C + legacy paper/forex/risk/bridge batches (`138/167`, `171/177`) show `35` legacy failures due to `ENFORCE_RISK_TOKENS=True` and `401` API key enforcement. All `18` production files in `data/paper_trading/` & `data/ledger/` matched pre/post SHA-256 (`diffs == []`). |
| **Task 7 (Git & Hashes)** | Repo integrity, backups preserved, diffs/hashes accounted for | **`VERIFIED`** | Git root `D:/ant`, branch `safe-release-baseline`, HEAD `283f1f43d5c71fa989405c48420c46fafe6ab359`; `83` tracked modified (`1 .M`), `202` untracked (`?`), `52` ignored (`!`), `0` lowercase `assume-unchanged`/`skip-worktree`. All Phase 14.1, Emergency 2H (`9` files), and Phase 14.2 backups intact and hashed. |

---

## Task 1 — `DEF-14-01`: `process_approved_signal()` Verification & Phase 14.2 Fixes

### 1.1 AST & Caller Inventory (`D:\ant`)
- **Single Definition Confirmed:** AST scan found **exactly 1** `process_approved_signal` definition at [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L1498-L1745).
- **Production Callers:**
  1. [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L821): `engine.process_approved_signal(ret_dict, auto_source="INDIVIDUAL_ANALYSIS")`
  2. [`learning/paper_bridge.py`](file:///d:/ant/learning/paper_bridge.py#L516): `self.engine.process_approved_signal(signal_payload)`
  3. [`learning/paper_bridge.py`](file:///d:/ant/learning/paper_bridge.py#L564): `self.engine.process_approved_signal(signal_payload)`

### 1.2 Defects Found in Phase 14.1 & Fixed in Phase 14.2
Inspection of `process_approved_signal()` revealed four residual `DEF-14-01` implementation defects that were corrected under backup (`backups/phase14_2_pre_verification/paper_trading_engine.py`):
1. **Silent Wrong-Quantity Override:** Previously `target_qty = float(effective_token.approved_quantity)` unconditionally ignored `signal.get("quantity")` / `signal.quantity`. Fixed to parse explicit `req_qty_raw` (supporting `dict["quantity"]`, `dict["requested_quantity"]`, `signal.quantity`, or `kwargs["quantity"]`), reject invalid/non-positive quantities (`INVALID_QUANTITY`), and pass `target_qty` into `verify_risk_token_for_order(...)` so excess quantities are rejected (`TOKEN_MISMATCH`).
2. **Malformed Token Crash (`AttributeError`):** Passing a non-`RiskApprovalToken` value (e.g., `"not-a-valid-token"`) without explicit `quantity` crashed at `effective_token.approved_quantity`. Added an explicit `isinstance(effective_token, RiskApprovalToken)` check returning `(False, rejected_order, "Order rejected: Token is not a valid RiskApprovalToken instance.")`.
3. **Nonexistent `.price` Lookup & Precedence:** Replaced `getattr(effective_token, "price", 0.0)` check (before `entry_price_input`) with `entry_price_input` checked first and fallback to `getattr(effective_token, "price", 0.0) or getattr(effective_token, "price_bound", 0.0)`.
4. **Duplicate Ledger Appends:** Previously `process_approved_signal` called `create_manual_order()` (which appended `user_action="MANUAL_SUBMISSION"` to `paper_order_ledger.jsonl`) and then called `self._ledger.record_order(order)` a second time after mutating `order.user_action = f"AUTO_EXECUTION_{effective_source}"`. Added `user_action: str = "MANUAL_SUBMISSION"` parameter to `create_manual_order()` (`L715`, `L956`) and removed the duplicate `record_order(order)` call (`L1736`), ensuring **1** ledger row with `AUTO_EXECUTION_{effective_source}`.

### 1.3 Verified Properties & Residual Constraints
- **`**kwargs` Bypass Resistance:** `kwargs["require_risk_token"] = False` is ignored; `create_manual_order(..., require_risk_token=True)` is hardcoded.
- **Residual Limitation (`core/tokens.py`):** `verify_risk_token_for_order()` strips prefixes using `symbol.split(":")[-1].upper().replace(".NS", "").replace(".BO", "")`, so cross-market prefix swaps (`NSE:INFY` vs `BSE:INFY`) share the stripped symbol comparison if both resolve; quantity check enforces `order_quantity <= approved_quantity + 1e-6` (downsizing allowed, oversizing rejected).
- **Task 1 Rating:** **`PARTIALLY VERIFIED`** (Phase 14.1 left four bugs fixed during Phase 14.2 verification; verified after final edit in `TestPhase142MethodUnification` + `test_process_approved_signal_wrong_qty_malformed_token_and_single_ledger_entry`).

---

## Task 2 — `REC-14-01`: Token Enforcement & Cryptographic Replay Security

### 2.1 Configuration & Fallback Inspection (`core/config.py`)
Live runtime inspection of `core.config.settings` confirmed:
- `ENVIRONMENT = "development"`
- `ENFORCE_RISK_TOKENS = True`
- `ENABLE_AUTONOMOUS_PAPER_TRADING = False`
- `ENABLE_SIMULATED_EXECUTION = True`
- `ENABLE_LOCAL_BRIDGE = False`
- `ENABLE_LIVE_TRADING = False`
- `ENABLE_MODEL_AUTO_PROMOTION = False`
- `RISK_TOKEN_SECRET_KEY`: **`<MISSING>`** (`core/tokens.py` uses ephemeral per-process `_SESSION_RISK_SECRET = os.urandom(32)`)

Both `PaperTradingEngine.create_manual_order()` (`L816`), `PaperTradingEngine.execute_order()` (`L1891`), and `ForexPaperTradingEngine.open_position()` fall back to `getattr(settings, "ENFORCE_RISK_TOKENS", True)` when `require_risk_token is None` — so deleting the attribute preserves enforcement (`test_fallback_when_attribute_deleted` passed).

### 2.2 Confirmed Security Bypasses & Replay Gaps
1. **Environment & Runtime Override Exposure:** `Settings.ENFORCE_RISK_TOKENS` in [`core/config.py`](file:///d:/ant/core/config.py) has **no validator rejecting `False`**. Isolated test `test_env_and_runtime_override_exposure` proved:
   - `monkeypatch.setenv("ENFORCE_RISK_TOKENS", "false")` -> `Settings(_env_file=None).ENFORCE_RISK_TOKENS is False`.
   - `monkeypatch.setattr(settings, "ENFORCE_RISK_TOKENS", False)` -> `PaperTradingEngine.create_manual_order(..., risk_token=None, require_risk_token=None)` **executes and fills without a token** (`ord_bypass.risk_token_id is None`). Only `process_approved_signal()` remains immune (`require_risk_token=True` hardcoded).
2. **Direct Caller `require_risk_token=False` Parameter:** `create_manual_order()`, `execute_order()`, and `ForexPaperTradingEngine.open_position()` accept explicit `require_risk_token: bool | None = None`. Empirically verified: `eng.execute_order(o_raw, current_market_price=1500.0, require_risk_token=False)` returned `OrderStatus.FILLED` with `positions=['NSE:INFY']` and zero risk token.
3. **HMAC Field Binding (`core/tokens.py`):** Canonical HMAC-SHA256 binds 12 values (`token_id`, `prediction_id`, `symbol`, `action`, `approved_quantity`, `price_bound`, `stop_loss`, `take_profit`, `issued_at`, `expires_at`, `nonce`, `secret`). Mutating ANY bound field raises `CRYPTO_REJECTION` (`test_hmac_canonicalization_field_binding`). However, tokens become invalid across process restarts due to `_SESSION_RISK_SECRET = os.urandom(32)` in memory (`Settings` lacks `RISK_TOKEN_SECRET_KEY`).
4. **Thread Atomicity vs `verify_risk_token_for_order` TOCTOU:** `TokenReplayCache.is_consumed()` and `record_consumed()` acquire/release non-reentrant `self._cache_lock` separately. Thread-safe atomic single-use execution holds in `PaperTradingEngine.create_manual_order` (`1/16` concurrent threads succeeded via outer `self._lock`) and `ForexPaperTradingEngine.open_position` (outer `self._lock`); however, **`execute_order` (`L1883`) does NOT acquire an outer `self._lock` around `verify_risk_token_for_order`**, leaving a direct TOCTOU window between `is_consumed()` and `record_consumed()` if called concurrently.
5. **Non-Multi-Process Replay Cache:** `TokenReplayCache` loads from `consumed_tokens.jsonl` ONLY inside `__init__`, does not re-read disk in `is_consumed()`, and writes without OS file locks (`msvcrt`/flock). Isolated `subprocess` test `test_concurrent_thread_token_consumption_atomic` proved that while a freshly started process loads consumed nonces from disk (`True`), an already-running second process retains a stale in-memory cache (`False`).
6. **Torn-Line Recovery:** Torn/malformed JSON lines at end of `consumed_tokens.jsonl` are safely ignored while valid lines load (`test_replay_protection_torn_and_corrupt_disk_lines` passed).

- **Task 2 Rating:** **`PARTIALLY VERIFIED`**.

---

## Task 3 — Complete Order-Entry & State-Mutation Route Discovery

Full AST/regex discovery across `D:\ant` (excluding `backups/`, `.venv/`, `tests/`, `scratch/`) identified **every** order-entry, simulated-fill, and ledger-persistence entry point:

| Category | Entry Point / Location | Enforces `RiskApprovalToken`? | Verified Behavior & Gaps |
| :--- | :--- | :--- | :--- |
| **Desktop Manual** | [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L1807-L1849) `submit_manual_paper_order` | **Yes (Default)** | Calls `RiskEngine.issue_manual_approval_token` -> passes `risk_token` to `create_manual_order`. Rejected invalid risk parameters (`test_route06`). |
| **Desktop Forex** | [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L2491-L2541) `submit_forex_paper_order` | **Yes (Fixed in 14.2)** | Previously un-tokenized! Updated in Phase 14.2 to issue `RiskApprovalToken` for `FX:{clean_sym}` with `contract_units = lots * spec.contract_size`. *(Residual asymmetry: `RiskEngine` enforces units `lot_size=1000` while `ForexPaperTradingEngine` passes `lots` to `verify_risk_token_for_order`.)* |
| **Desktop Analysis Signal** | [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L821) `evaluate_instrument` | **Yes** | Routes via `engine.process_approved_signal(ret_dict, auto_source="INDIVIDUAL_ANALYSIS")`. |
| **Engine Core (Manual/Limit/Stop)** | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L694-L1014) `create_manual_order` | **Configurable (Default True)** | Rejects `None` token (`NO_RISK_TOKEN`) unless `require_risk_token=False` or `settings.ENFORCE_RISK_TOKENS=False`. |
| **Engine Signal Unified** | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L1498-L1745) `process_approved_signal` | **Yes (Hardcoded True)** | Rejects missing/malformed/expired/replayed/wrong-qty/wrong-action/wrong-price tokens; immune to `kwargs` & runtime `ENFORCE_RISK_TOKENS=False`. |
| **Engine Direct Execute** | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L1883-L1937) `execute_order` | **Configurable (Default True)** | Rejects `None` token (`NO_RISK_TOKEN`) by default; bypassed when `require_risk_token=False` (`FILLED` observed). No outer `self._lock` on verify step. |
| **Engine Replace Order** | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L1274-L1336) `replace_order` | **N/A (Pending Order Edit)** | Modifies existing open limit/stop orders (`self._ledger.record_order`). |
| **Forex Paper Engine** | [`forex/paper/execution.py`](file:///d:/ant/forex/paper/execution.py#L115-L243) `open_position` | **Configurable (Default True)** | Rejects missing token (`NO_RISK_TOKEN`) & non-whitelist pairs unless `require_risk_token=False` (still blocks Quotex & non-whitelist). |
| **Autonomous Worker** | [`paper_trading/worker.py`](file:///d:/ant/paper_trading/worker.py#L779) `PaperTradingWorker._execute` | **Yes** | Evaluates via `RiskEngine.evaluate_trade`, passes `decision.approval_token` & `require_risk_token=True` to `PaperTradingEngine.create_manual_order` (does not use `ForexPaperTradingEngine`). |
| **Learning Paper Bridge** | [`learning/paper_bridge.py`](file:///d:/ant/learning/paper_bridge.py#L516-L564) `execute_end_to_end_simulated_workflow` | **Yes** | Routes via `engine.process_approved_signal(signal_payload)`. |
| **Execution Clients** | `SimulatedExecutionClient` (`execution/simulated.py`), `MultiMarketPaperExecutionClient` (`execution/multi_market.py:76`), `QuotexExecutionClient` (`:330`) | **Yes (Fail-closed via `execute_order`)** | None accept `risk_token`; calls to `place_order()` fail closed (`status == "REJECTED"`) when `ENFORCE_RISK_TOKENS=True`. |
| **Algo Engine (FastAPI)** | `AlgoEngine.execute_algo_plan` (`execution/algo.py:225`) / `POST /execution/algo/execute` (`api/main.py:1757`) | **Broken Telemetry** | Endpoint enforces `401` API key. Internally, `AlgoEngine` ignores `res["status"] == "REJECTED"` from `SimulatedExecutionClient` and returns **`status="COMPLETED", filled_quantity=2.0`** while `PaperTradingEngine` had `0` positions and `1` rejected order! |
| **Smart Hedging (FastAPI)** | `SmartHedgingEngine.execute_hedge_plan` (`execution/hedging.py:190`) / `POST /execution/hedge/execute` (`api/main.py:1796`) | **Fail-closed (`401` + `execute_order`)** | Enforces `401` auth; delegates to `SimulatedExecutionClient.place_order` (rejected for `NO_RISK_TOKEN`). |
| **FastAPI Microstructure Sims** | `/execution/dmm/fill`, `/execution/adaptive-mm/fill`, `/execution/crossing/submit`, `/execution/smart-route`, `/backtest/orderbook/order`, `/arbitrage/basis/position/open` | **401 Auth (Isolated In-Memory Sims)** | All returned `401 Unauthorized` without key. Internally mutate only separate in-memory research/orderbook engines (`dmm_engine`, `crossing_engine`, `SmartOrderRouter._simulate_child_fill` with empty `clients`), NOT `PaperTradingEngine` or `paper_order_ledger.jsonl`. |
| **CLI Scripts & Replay** | `scripts/run_paper_trader.py:170`, `backtesting/replay.py:146` | **Un-tokenized (`execute_order`)** | Call `submit_order`/`execute_order` without issuing a `RiskApprovalToken` (`NO_RISK_TOKEN` under default settings). |
| **Binance Live REST** | `execution/binance_rest.py:123-226` | **Quarantined (`testnet=True` / Paper only)** | Fails closed outside simulated/testnet flags. |
| **DualMind Bridge** | [`bridge/router.py`](file:///d:/ant/bridge/router.py) / [`bridge/service.py`](file:///d:/ant/bridge/service.py) | **N/A (Read-only GETs only)** | No POST/execution endpoints; `paper_execution_via_bridge=False`, `ledger_mutation_blocked=True`. |

- **Task 3 Rating:** **`PARTIALLY VERIFIED`**.

---

## Task 4 — `REC-14-03`: 7-Pair Forex Whitelist & Live Feed Verification

### 4.1 Registry, Normalization & Gate Audit
- [`forex/registry.py`](file:///d:/ant/forex/registry.py#L335-L343): `AUTONOMOUS_FOREX_WHITELIST` contains the exact **7** permitted pairs: `AUDUSD`, `EURCHF`, `EURGBP`, `EURUSD`, `GBPUSD`, `USDCAD`, `USDCHF`.
- Categories verified from `ForexRegistry`: 5 `MAJOR` (`AUDUSD`, `EURUSD`, `GBPUSD`, `USDCAD`, `USDCHF`) and 2 `MINOR` (`EURCHF`, `EURGBP`). (`test_exact_seven_pairs_and_majors_crosses_categories` was updated in Phase 14.2 from `("MAJOR", "CROSS")` to `("MAJOR", "MINOR", "CROSS")` to match `ForexPairCategory`.)
- Normalization (`EURUSD`, `FOREX:EURUSD`, `FX:EURUSD`, `EUR/USD`, lowercase, `OANDA:*`, `KRAKEN:*`) and rejection of non-whitelisted pairs (`USDJPY`, `NZDUSD`, `USDINR`, etc.) at both `is_autonomous_trading_eligible()` and `ForexPaperTradingEngine.open_position()` passed (`TestPhase142ForexWhitelistVerification`). All `30` core / `50` expanded pairs remain inspectable for scanning.

### 4.2 Critical Governance Contradiction in `paper_trading/worker.py`
Verified at runtime and by `test_worker_governance_lists_vs_forex_whitelist_mismatch`:
1. [`paper_trading/worker.py`](file:///d:/ant/paper_trading/worker.py#L62-L94): `MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS` lists only `"EURUSD"` and `"EURCHF"` — **blocking `GBPUSD`, `USDCHF`, `AUDUSD`, `USDCAD`, and `EURGBP`** inside the autonomous worker!
2. `PERMANENT_GOVERNANCE_BLOCKLIST` still explicitly contains **`"FX:EURUSD"` and `"FX:EURCHF"`**, conflicting with canonical `FX:` resolution!
3. `PaperTradingWorker._execute()` (`L779`) routes into `PaperTradingEngine.create_manual_order` (`"1d"` horizon) rather than `ForexPaperTradingEngine`, and `ForexPositionSizer` relies on hardcoded `DEFAULT_FX_RATES` (`forex/risk/position_sizing.py`) for cross-currency margin conversions.

### 4.3 Live Raw Forex Market Data Inspection (`task-20339`, UTC `2026-11-27T06:50:32Z–06:50:41Z`)

| Pair | Provider | Bid | Ask | Spread (pips) | Latest 5m Candles / Vol | Latest 1d Candles | Cross-Provider Delta (Kraken vs TV) | Provenance Observation |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `AUDUSD` | `KRAKEN_FX_DIRECT` | `0.66690` | `0.66691` | `0.1` | `10` / `198.02` | `10` | `0.30 pips` (`False`) | Transient failover to TV triggered once during cold check |
| `EURCHF` | `KRAKEN_FX_DIRECT` | `0.91563` | `0.91571` | `0.8` | `10` / `274.19` | `10` | `2.20 pips` (`False`) | Local wall-clock `timestamp_utc` stamped on quote |
| `EURGBP` | `KRAKEN_FX_DIRECT` | `0.83655` | `0.83658` | `0.3` | `10` / **`0.0`** | `10` | `1.75 pips` (`False`) | Zero volume on latest 5m candle (`06:50:00Z`) |
| `EURUSD` | `KRAKEN_FX_DIRECT` | `1.09737` | `1.09738` | `0.1` | `10` / `7608.50` | `10` | `1.55 pips` (`False`) | Liquid quote & candle volume |
| `GBPUSD` | `KRAKEN_FX_DIRECT` | `1.31174` | `1.31179` | `0.5` | `10` / `212.87` | `10` | `4.85 pips` (`False`) | Elevated TV-vs-Kraken divergence (`4.85` pips < 5.0 threshold) |
| `USDCAD` | `KRAKEN_FX_DIRECT` | `1.42444` | `1.42472` | **`2.8`** | `10` / `235.97` | `10` | **`5.25 pips` (`has_anomaly=True`)** | Wide spread (`2.8`–`4.7` pips across checks) & anomaly flagged |
| `USDCHF` | `KRAKEN_FX_DIRECT` | `0.83431` | `0.83441` | `1.0` | `10` / `94.93` | `10` | `2.50 pips` (`False`) | Local wall-clock `timestamp_utc` stamped on quote |

- **Task 4 Rating:** **`PARTIALLY VERIFIED`**.

---

## Task 5 — Quotex Quarantine & DualMind Advisory Boundaries

### 5.1 Quotex Quarantine Audit (`CONTRADICTED` on Token Issuance & `Candle` Provenance)
1. **Execution Blocking (`VERIFIED`):** `PaperTradingEngine.create_manual_order`, `PaperTradingEngine.process_approved_signal`, `ForexPaperTradingEngine.open_position`, and `QuotexExecutionClient.place_order` reject `QUOTEX:EURUSD_OTC`, `QUOTEX:EURUSD`, and `EURUSD_OTC` (even when `require_risk_token=False` or a signed token is presented).
2. **RiskEngine Token Issuance (`CONTRADICTED`):** Both `tests/test_phase14_1_regression.py:395-404` and original `tests/test_phase14_2_security_and_acceptance.py:519-528` tested `issue_manual_approval_token(..., price=1.0800, stop_loss=1.0700, take_profit=1.0900)` — **R:R = `1.00 < 1.50`** — causing rejection solely on `Risk/Reward 1.00 below minimum requirement 1.50`! When tested with valid R:R = `2.00` (`take_profit=1.1000`), **`RiskEngine.issue_manual_approval_token` returned `ok=True` and issued signed `RiskApprovalToken` objects for `QUOTEX:EURUSD_OTC`, `QUOTEX:EURUSD`, and `EURUSD_OTC`** (`test_quotex_token_issuance_gap_when_rr_valid_vs_execution_block`).
3. **Historical Provenance (`CONTRADICTED`):** `QuotexMarketDataProvider.is_live_data_available("QUOTEX:EURUSD_OTC")` is `False` and `fetch_live_quote_sync()` returns `None`, and `QuotexDataImporter.get_candles()` returns `QuotexCandle` records with `data_status=QuotexDataStatus.CACHED` and `source_provider="quotex_import"`. **However**, `QuotexNormalizer.to_core_candle()` (returned by `QuotexMarketDataProvider.fetch_historical_candles_sync()`) constructs `core.events.Candle(...)` without passing `source_state` or `source_provider`, so imported historical Quotex candles emit with **`source_state == DataSourceState.LIVE_VERIFIED`** and `source_provider == None`!

### 5.2 DualMind Advisory-Only Boundary (`VERIFIED`)
- **HTTP Bridge (`D:\ant\bridge\` & `D:\DualMind\integrations\jarvis_client.py`):** Local loopback-only `GET` endpoints; `_safety_status()` enforces `read_only_mode=True`, `paper_execution_via_bridge=False`, `ledger_mutation_blocked=True`; `D:\DualMind` repository scan found zero execution calls into `D:\ant` `paper_trading`, `RiskEngine`, or brokers.
- **Critique & Prompt Defense (`D:\ant\signals\critique_evaluator.py`, `D:\ant\desktop\service_controller.py`, `D:\DualMind\intelligence\critique_engine.py`):** `EvaluatedCritiqueRecord` preserves `advisory_mode_active=True` and `trade_authorized=False`; `sanitize_untrusted_text()` escapes XML delimiters and role-spoofing lines.
- **DualMind Verification Suite:** `18/18` passed (`6.95s`, exit code `0`), including live cross-app loopback bridge subprocess test.

- **Task 5 Overall Rating:** **`CONTRADICTED`** *(Execution blocking & DualMind advisory boundary verified; Quotex RiskEngine token gate & `Candle.LIVE_VERIFIED` default contradicted).*

---

## Task 6 — Isolated Testing Evidence & Production Data Integrity Proof

### 6.1 Pre-Existing Test Isolation Bug Found & Remediated
Inspection of production mtimes before fixing `tests/conftest.py` showed that prior test runs (at `2026-11-27 12:00:52–12:00:53`) had written to `D:\ant\data\paper_trading\paper_session_state.json` (`595` bytes) and `D:\ant\data\paper_trading\consumed_tokens.jsonl` (`23,347` bytes, `102` lines), because `tests/conftest.py` did not isolate `DEFAULT_PAPER_SESSION_STATE_PATH`, `session_state_path` in `PaperOrderLedger.__init__`, `TokenReplayCache`, `AutonomousTradingFSM`, `PaperTradingWorker.DEFAULT_PAPER_STORE_DIR`, or reset `TokenReplayCache._instance` / `RiskEngine._instance` between tests. Also `paper_order_ledger.jsonl` (`112,199` bytes, `2026-11-23 17:24:42`) still contains historical Phase 14.1 `NSE:TCS_15..19` test artifacts from `2026-11-23`.

After updating `D:\ant\tests\conftest.py` (backed up at `backups/phase14_2_pre_verification/tests_conftest.py`), **every** production data file in `D:\ant\data\paper_trading\` and `D:\ant\data\ledger\` was SHA-256 hashed BEFORE and AFTER all test batches below.

### 6.2 Exact Test Commands, Exit Codes & Raw Outcomes (Post-Final-Edit)

| Batch | Exact Command | Exit Code | Duration | Collected | Passed | Failed | Skipped | Notes |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **1** | `D:\ant\.venv\Scripts\python.exe -m pytest D:\ant\tests\test_phase14_2_security_and_acceptance.py D:\ant\tests\test_phase14_1_regression.py -v --tb=short` | `0` | `10.34s` | `45` | `45` | `0` | `0` | Phase 14.2 (`31/31`) + Phase 14.1 (`14/14`). `test_phase14_1_regression.py::test_quotex_strict_quarantine_rejections` uses R:R=1.0; our Phase 14.2 suite exposes the R:R=2.0 gap honestly. |
| **2** | `D:\ant\.venv\Scripts\python.exe -m pytest D:\ant\tests\test_phase13b1_financial_recovery.py ... D:\ant\tests\test_p2_security.py -v --tb=short` *(17 files)* | `1` | `140.55s` | `167` | `138` | `29` | `0` | Phase 13B1-5 (`43/43`), 13C (`9/9`), Worker (`17/17`), PredStore (`4/4`), AutomatedPaper (`10/10`), TestIsolation (`4/4`), LedgerIso (`3/3`), P2Sec (`20/20`) ALL passed. **29 failures** in `test_paper_trading.py` (3), `test_paper_trading_system.py` (15), `test_paper_trading_learning_feedback.py` (5), `test_p0_paper_accounting.py` (5), `test_execution_safety_p0.py` (1) because un-tokenized legacy calls now fail closed (`NO_RISK_TOKEN`). |
| **3** | `D:\ant\.venv\Scripts\python.exe -m pytest D:\ant\tests\test_clean_forex_provider.py ... D:\ant\tests\test_multi_market_paper_worker.py -v --tb=short` *(17 files)* | `1` | `99.77s` | `177` | `171` | `6` | `0` | CleanForex (`13/13`), ForexCandle (`13/13`), ForexModel (`8/8`), ForexResearch (`13/13`), Kraken (`6/6`), FXRates (`7/7`), QuotexSuite (`30/30`), QuotexPipeline (`9/9`), Phase3B (`19/19`), Config (`3/3`), Risk (`6/6`), MMWorker (`4/4`) passed. **6 failures**: `test_forex_ecosystem.py` (1), `test_bridge_phase1.py::test_isolation_covers_forex_paper_and_learning_stores` (1: `NO_RISK_TOKEN`), `test_multi_currency_risk.py` (1: `NO_RISK_TOKEN` before `PORTFOLIO_RISK_EXCEEDED`), `test_execution.py` (1: `REJECTED`), `test_multi_market.py` (2: `REJECTED` + `401 Unauthorized` on `/instruments`). |
| **4** | `D:\DualMind\.venv\Scripts\python.exe -m pytest D:\DualMind\tests\test_jarvis_bridge_client.py D:\DualMind\tests\test_phase3b_critique_integration.py D:\DualMind\tests\test_p2_prompt_sanitization.py D:\DualMind\tests\test_config_and_security.py -v --tb=short` | `0` | `6.95s` | `18` | `18` | `0` | `0` | All DualMind bridge client, loopback subprocess, Phase 3B critique, prompt sanitization, & zero-spend tests passed. |
| **5** | Isolated Python probes (FastAPI `TestClient`, `AlgoEngine`, `execute_order` bypass, 7-pair live Forex `ForexProviderManager`) | `0` | ~`14s` | N/A | N/A | N/A | N/A | Confirmed `401` on all 7 FastAPI POST routes, `AlgoEngine` false `COMPLETED` bug, `execute_order(require_risk_token=False)` bypass, and live 7-pair Forex feed metrics. *(Live market network calls used in Batch 1/2/3/5 where providers were not mocked — notably Groww HTTP 200 and Kraken/TradingView FX.)* |

### 6.3 Production File Immutability Verification (`diffs == []`)
Every production file (`18/18`) in `D:\ant\data\paper_trading\` and `D:\ant\data\ledger\` matched **byte-for-byte** across `pre_test_hashes.json` and post-suite SHA-256 verification:

| Relative Path | Size (Bytes) | Pre- & Post-Test SHA-256 (`diffs == []`) |
| :--- | ---: | :--- |
| `data/paper_trading/.paper_worker.lock` | `56` | `f8f94d26caaca3637008dc2a8dab478ace977f3865ccc739488cd147571776af` |
| `data/paper_trading/consumed_tokens.jsonl` | `23,347` | `e6d0401442496504053f266896409c26d74ca61aa4329cfcb206212edb9cecdb` |
| `data/paper_trading/forex_account_state.json` | `436` | `4118245883a7e640cd3975c2658ae49b6f7f11cd5f939a201d5423c453ad7582` |
| `data/paper_trading/forex_paper_ledger.jsonl` | `21,733` | `c34bcc03b925e680614d99a56ea2893bb1b6bff994c31d0e78080d50adf245d3` |
| `data/paper_trading/forex_paper_positions.json` | `2` | `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a` |
| `data/paper_trading/paper_order_ledger.jsonl` | `112,199` | `8974c38632fb10c5a11599d55df73e095d7b08c5edfca58a533a8bf213d0fc7b` |
| `data/paper_trading/paper_performance_report.json` | `1,441` | `8d71a0873b9dd0f80381e008b775d7a4bb05356717523c488619016a0605a120` |
| `data/paper_trading/paper_positions.jsonl` | `70,637` | `f2ff0fa9b4490d962c85a8cddd333a68308bcf9e241ace77a722740abd58ef45` |
| `data/paper_trading/paper_predictions.jsonl` | `4,960` | `8002fd584378df5e5bbc4aca5295122147de1a8957c583dfc76fba5caf2873ee` |
| `data/paper_trading/paper_risk_state.json` | `477` | `af9eab464b2271b1496b6b230e6a8e083ed176999fa5eac2a9dd83f0208318be` |
| `data/paper_trading/paper_session_state.json` | `595` | `5a03a04fdbc988f5bc6f4c594efa8cbe3f96ce0f7cfa2c94a608bce168e56772` |
| `data/paper_trading/paper_trade_outcomes.jsonl` | `25,536` | `9cf78f4e5e1485f95db009c523d5b8b9304cb3136483cdf214aa837b5bf756ef` |
| `data/paper_trading/worker_heartbeat.json` | `1,435` | `71afc04348756e7f22e3da243474cb849508829d1c6e1faa6e59b663874281e4` |
| `data/ledger/critique_records.jsonl` | `0` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `data/ledger/forex_prediction_ledger.jsonl` | `21,622` | `15511b1263946caf4cb4e2fb90a95a4493825979bbe2985dcb5b88fa05333127` |
| `data/ledger/pending_predictions.jsonl` | `2,115,351,239` | `d75dd86434972b6d7a31cf22181d6fefb52b96a01bb76c030c4fda2cfcb0c36c` |
| `data/ledger/prediction_outcomes.jsonl` | `71,164,286` | `0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e` |
| `data/ledger/prediction_outcomes.jsonl.bak` | `549,821` | `d6ec09c9b2838df563f06e06eb21161acb725534b46d365c913ce48430bb827f` |

---

## Task 7 — Repository Integrity & Forensic Hash Ledger

### 7.1 Git State (`D:\ant` & `D:\DualMind`)
- **Primary Repository (`D:\ant`):**
  - Root: `D:/ant`
  - Branch: `safe-release-baseline`
  - HEAD: `283f1f43d5c71fa989405c48420c46fafe6ab359`
  - `git status --porcelain=v2 --ignored`: **`83`** tracked modified (`1 .M`), **`202`** untracked (`?`), **`52`** ignored (`!`), `0` renamed/unmerged.
  - `git ls-files -v` lowercase flags (`assume-unchanged` / `skip-worktree`): **`0`**.
  - **Explanation of Working-Tree Divergence:** `D:\ant` holds extensive uncommitted Sprint/Phase 11–14.2 work layered atop the `283f1f4` baseline commit; zero destructive Git mutations were executed. `paper_order_ledger.jsonl` carries pre-existing `2026-11-23` Phase 14.1 `NSE:TCS_15..19` test records, and `consumed_tokens.jsonl` / `paper_session_state.json` had pre-fix `2026-11-27 12:00` writes prior to Phase 14.2 `conftest.py` isolation.
- **Secondary Repository (`D:\DualMind`):** Verified **not a Git repository** (`fatal: not a git repository`).

### 7.2 Backup-to-Current Source Hashes

#### A. Phase 14.1 Backups (`backups/phase14_1_pre_remediation/`) -> Current State
| Source File | Phase 14.1 Pre-Remediation Hash | Phase 14.2 Pre-Verification Hash | Current Post-Phase-14.2 Hash |
| :--- | :--- | :--- | :--- |
| `core/config.py` | `17335dc6cc248d04c3f376d4c361697c1dd208402328968288b0b0a43bdccc56` | `058e7752c9e6e2e3dc18cde60d6c9ea0098c9360e071929991b260a480c2eb1c` | `058e7752c9e6e2e3dc18cde60d6c9ea0098c9360e071929991b260a480c2eb1c` |
| `forex/registry.py` | `d880e16bed807ca2ecef2b31cbb3f59250007860ee0828cfebcbc8d7b35ba98d` | `e574c4b929ecebabab193eed44122a12c74b3729bce24500ee6716f29b7300d2` | `e574c4b929ecebabab193eed44122a12c74b3729bce24500ee6716f29b7300d2` |
| `forex/paper/execution.py` | `b1670c80d64e718b92d03016cadaa031dced9639642322b9bc1606dc916399b5` | `467672cc361d8ae1366c43335778b07f07bd5ca64957f3f03f89988a4c83c93a` | `467672cc361d8ae1366c43335778b07f07bd5ca64957f3f03f89988a4c83c93a` |
| `desktop/service_controller.py` | `30e6460f2fa4abc9023ba18883a576fb59cef631765b30058902a66ae7fa2b57` | `88e3fc9140be6f801d5a9b0925475079288ab66701c2706f71800790bfc32ccc` | `26f9d25601f7f1522cf4aac85e1f79ca64d1dd56ac107cb6517b45b71ab83780` |
| `learning/paper_bridge.py` | `49b1cb8083f92d969482efa4acb72e495c5cb80f706085e8b6570958e316f692` | `8474e33a80f511f980281029af76db77af389dfca99a41dcd9ca87b2387ed334` | `8474e33a80f511f980281029af76db77af389dfca99a41dcd9ca87b2387ed334` |
| `paper_trading/worker.py` | `d011cd8845c94fb10e22a19a88fd349c1b04d3a54b15b2bc9869d1a9c5f21c86` | `a511cd129491132fa13fd1bcc2d97fbaefec0dda5189856de8926d2b2cb09f63` | `a511cd129491132fa13fd1bcc2d97fbaefec0dda5189856de8926d2b2cb09f63` |
| `paper_trading/engine.py` | `bcbd5d351f48f455968c8c6c9cace0ef6281afc856dfa0f4c58373c8684e0551` | `6f905c5adb8185ffb52b69e81a73bcb816c901ba4c56963ba6e83ccd127c338b` | `fabb792a08d7590b046684b29b3f786f892a6174b4dcba4e96746b75082c9625` |

#### B. 9 Emergency 2H Backups (`backups/emergency_2h_baseline/`) & Phase 14.2 Test Files
- **Unchanged vs Emergency 2H Backup (`4/9`):** `paper_trading/fsm.py` (`cc4d72f56b8e53d1b3ee13587106f7904b8ff152b1ede68be473eeba019b56bd`), `risk/limits.py` (`9d09eb4478adb65659132a52e9899b9025c6a89f47ee3cac09ec5185292e44be`), `desktop/main_window.py` (`99f63038a73ca9092a04180f6e3089a67542efc5d52102d2ccc0c82871d899ea`), `data/ingestion/quotex.py` (`7a1d564b5e31cdacd218e05dd693e80e8bcc97d3f9fffeb414bce351db71e4be`).
- **Modified Since Emergency 2H (`5/9`):** `paper_trading/engine.py` (`76502f5c04c4d20cea036dbefc746797e78c033cd97eb0f3cdde6665a3b588e1` -> `fabb792a08d7590b046684b29b3f786f892a6174b4dcba4e96746b75082c9625`), `forex/paper/execution.py` (`b1670c80d64e718b92d03016cadaa031dced9639642322b9bc1606dc916399b5` -> `467672cc361d8ae1366c43335778b07f07bd5ca64957f3f03f89988a4c83c93a`), `desktop/service_controller.py` (`30e6460f2fa4abc9023ba18883a576fb59cef631765b30058902a66ae7fa2b57` -> `26f9d25601f7f1522cf4aac85e1f79ca64d1dd56ac107cb6517b45b71ab83780`), `core/tokens.py` (`bcc46a1160c47aa0d9da10d39726dd2dbfda0c8653d7f0ac65896425fccbf05d` -> `003c4c96ba47bab7ce3bdcbdf82605dd77ba4bf90cfa56979510d29afa221e21`), `paper_trading/worker.py` (`d011cd8845c94fb10e22a19a88fd349c1b04d3a54b15b2bc9869d1a9c5f21c86` -> `a511cd129491132fa13fd1bcc2d97fbaefec0dda5189856de8926d2b2cb09f63`).
- **Phase 14.2 Test/Isolation Edits (`backups/phase14_2_pre_verification/`):**
  - `tests/conftest.py`: `baee4719b7150d6fcde95a331453d1e2f08e820d83b2d834e0e0e5c17d62f09c` -> `9627b032b1afed1d05024986c8d486fba94201164bd1e267d8df2324d37a09a1`
  - `tests/test_phase14_2_security_and_acceptance.py`: `f76d5edeb40b3d5ed3256f6f9ec445da6207e0dbd1d53288a922fac9884acb90` -> `259e0daa3d21637e8c368a457450c2c49c908e5c3d6e753c7b8ee9a4457e1f43`

---

## Task 8 — Final Acceptance Decision & Mandatory Pre-Enablement Blockers

### Decision: **`NO-GO — KEEP AUTONOMOUS PAPER TRADING DISABLED (`ENABLE_AUTONOMOUS_PAPER_TRADING=False`)`**

Enabling unattended autonomous paper trading before resolving the blockers below risks Quotex token issuance, provenance misclassification, silent autonomous Forex exclusion, unit-scaling mismatches, and bypassable execution paths:

1. **[CRITICAL] Block Quotex at `RiskEngine` & Fix `QuotexNormalizer.to_core_candle()` Provenance:** Explicitly reject `MarketType.QUOTEX` / `OTC` inside `RiskEngine.evaluate_trade()` and set `source_state=DataSourceState.CACHED` + `source_provider=candle.source_provider` inside `QuotexNormalizer.to_core_candle()`.
2. **[CRITICAL] Align `paper_trading/worker.py` With the 7-Pair Forex Whitelist & `ForexPaperTradingEngine`:** Replace `MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS` / `PERMANENT_GOVERNANCE_BLOCKLIST` contradictions blocking `FX:EURUSD` & `FX:EURCHF` and omitting `GBPUSD`, `USDCHF`, `AUDUSD`, `USDCAD`, `EURGBP`; route Forex autonomous trades through `ForexPaperTradingEngine` with consistent currency-unit risk bounds (resolving the `units`-vs-`lots` 100,000x mismatch in `RiskEngine` vs `ForexPaperTradingEngine`).
3. **[HIGH] Harden `ENFORCE_RISK_TOKENS`, Secret Key, & Replay Atomicity:** Add a strict validator forcing `ENFORCE_RISK_TOKENS=True` in production/autonomous configs; remove or restrict `require_risk_token=False` bypasses on production execution paths; wrap `execute_order` token verification inside `self._lock`; persist `RISK_TOKEN_SECRET_KEY` safely (or isolate single-writer execution) and add IPC/file-locking if multi-process execution is ever enabled.
4. **[HIGH] Fix `AlgoEngine.execute_algo_plan` False-Completion Bug & Reconcile Legacy Execution Clients:** Stop reporting `COMPLETED` / `filled_quantity` on rejected child slices, and either issue valid `RiskApprovalToken`s or quarantine `backtesting/replay.py`, `SimulatedExecutionClient`, and the `35` failing legacy paper/forex/multi-market tests cleanly.
5. **[MEDIUM] Forex Data Feed Resilience:** Investigate `USDCAD` `5.25`-pip cross-provider discrepancy (`2.8`–`4.7`-pip Kraken spread), `EURGBP` zero-volume 5m bars, and exchange-timestamp parsing vs local clock `timestamp_utc`.
