# JARVIS PHASE 14.6 — FINAL ACCEPTANCE AND VERIFICATION REPORT

**Directives:** `JARVIS-PHASE14-6` & `JARVIS-PHASE14-6-CLOSEOUT`  
**Repositories:** [`D:\ant`](file:///d:/ant) (primary), [`D:\DualMind`](file:///d:/DualMind) (advisory companion & bridge tests)  
**Final Verdict:** **`CONDITIONAL GO`** — **Do NOT enable autonomous paper trading or live trading yet** (all 6 JARVIS regression failures are resolved, pre-soak `1270 passed, 1 skipped` + post-soak `61 passed, 1 skipped` JARVIS checks and `121 passed, 1 skipped` DualMind checks pass with `0` production mutations, and isolated persistent soak runs completed `18,033.52 s` [~5.01 h] and `1,803.0 s` [~0.50 h] with zero errors, but the mandatory **uninterrupted 24-hour / 86,400 s** soak remains **INCOMPLETE** due to workstation sleep/server restarts).  
**Safety Posture Confirmed:**
- `ENABLE_AUTONOMOUS_PAPER_TRADING = False`
- `ENABLE_LIVE_TRADING = False`
- `ENABLE_SIMULATED_EXECUTION = True`
- Quotex execution & risk-token issuance: **PERMANENTLY QUARANTINED** (`QUOTEX_EXECUTION_QUARANTINED`)
- DualMind role: **ADVISORY ONLY** (loopback bridge isolated)

---

## 1. Executive Summary

Phase 14.6 preserved all Phase 14.5 remediations, completed full read-only forensic reconciliation of `token_replay.db` and `pending_predictions.jsonl`, implemented end-to-end storage-path injection and fail-closed production write guards (`assert_isolated_storage_write`) across services and spawned subprocesses, verified Quotex **Historical/Import mode** (CSV/JSON import, persistent restart reconstruction, prediction provenance, execution quarantine) alongside **Authorized Live mode** (`UNAVAILABLE` — no official Quotex API), and validated storage isolation across full regressions, a fresh-process desktop restart demo, and a bounded 120.21-second persistent-storage soak.

One pre-existing isolation leak in [data/ingestion/nse.py](file:///d:/ant/data/ingestion/nse.py) was caught live by our subprocess storage watchdog during the first Quotex demo (`task-23347`), modifying [equity_candles_cache.json](file:///d:/ant/data/universe/equity_candles_cache.json) before `nse.py` was refactored to use `resolve_storage_path` and `assert_isolated_storage_write`. After fixing `nse.py` and five related modules (`signals/scanner.py`, `learning/model_registry_governance.py`, `forex/providers/configurable_adapters.py`, `research/forex_research_pipeline.py`, `tests/conftest.py`), **zero** mutations occurred across all 24 production ledger/replay/Quotex files, 101 `models_store` files, 23 `logs/` files, `D:\DualMind\data\dualmind.db`, and 36 baseline `DualMind` source files in every subsequent test suite, Quotex restart demo, and bounded soak.

---

## 2. Read-Only Baseline & Forensic Reconciliation

### 2.1 Baseline Snapshot ([baseline_integrity.json](file:///d:/ant/backups/phase14_6/baseline_integrity.json))
- **Git State (`D:\ant`):** Branch `safe-release-baseline`, `HEAD = 283f1f43d5c71fa989405c48420c46fafe6ab359`, `git status --porcelain=v2 --ignored` count `313`.
- **Production Surface Inventoried:** `24` files under `data/paper_trading/`, `data/ledger/`, and `data/universe/quotex/`; `101` files under `models_store/`; `23` files under `logs/`; `D:\DualMind\data\dualmind.db` (`159,744 B`, `PRAGMA integrity_check = ok`, SHA-256 `3aaa7a3f9c76bd9fac1a05cc2d518306a0a8ee14c383f3540bd1b84204321459`). Zero JARVIS or DualMind runtime processes were active at baseline capture.

### 2.2 Forensic Reconciliation: `data/paper_trading/token_replay.db`
- Inspected read-only via SQLite URI `?mode=ro&immutable=1` (`335,872 B`, `mtime = 2026-11-29T20:05:51`, companion `-shm = 32,768 B`, `-wal = 0 B`):
  - `PRAGMA integrity_check`: `ok`
  - `total_rows`: `1,406` (`923` rows from `2026-11-29T13Z` Phase 14.4 soak + `483` rows from `2026-11-29T14:30:34Z..14:35:51Z` Phase 14.5 soak)
  - **`currently_unexpired_rows`: `0`** (`MAX(expires_at) = 2026-11-29T14:36:21.162812+00:00`)
- **Operational Impact Assessment:** These historical rows remain in the database untouched (`1,406` rows confirmed post-run) and **do not cause false rejections** because newly signed `RiskApprovalToken` instances generate fresh `uuid4` `token_id` and `nonce` values and `currently_unexpired_rows == 0`. Note that `TokenReplayCache._cleanup_expired()` ([core/tokens.py](file:///d:/ant/core/tokens.py#L680)) is present but not triggered on an automatic background schedule.

### 2.3 Forensic Reconciliation: `data/ledger/pending_predictions.jsonl` (14 Phase 14.5 Appended Records)
- Reconciled exact byte range `2,165,730,465..2,165,778,263` (`+47,798 B`) in the `2,185,932,721 B` production file:
  - **Records `01..12`:** Emitted by Phase 14.5 `run_quotex_e2e_phase14_5.py` across `NSE:TCS`, `FX:EURUSD`, `CRYPTO:BTC-USD`, `QUOTEX:EURUSD`, `QUOTEX:EURUSD_OTC`, `QUOTEX:BTCUSD_QX`.
  - **Records `13..14`:** Emitted by Phase 14.5 `quotex_audit` (`QUOTEX:BTCUSD_QX`).
  - *(Subsequent post-Phase-14.5 user desktop session `PID:15376` on `2026-11-30 16:31:10..16:47:09 IST` appended `+20,154,458 B` / `9,756` lines.)*
- **Load / Evaluation / Consumption Determination:**
  - Cross-checking against `prediction_outcomes.jsonl`, `paper_order_ledger.jsonl`, `paper_positions.jsonl`, `paper_trade_outcomes.jsonl`, `paper_predictions.jsonl`, `forex_prediction_ledger.jsonl`, `forex_paper_ledger.jsonl`, and the Nov 30 trailing lines returned **0 matching IDs**.
  - On Nov 30 desktop startup (`PID:15376`), `_load_persisted_pending` (`max_lines=5000`) read the 14 records into in-memory `_active_predictions`, but because startup stayed in `Safe Read-Only Startup: All background workers remain STOPPED by default`, the background outcome resolver never started (`_pending_dirty` remained `False`), none of the 14 records were resolved or consumed into trades/outcomes, and the 9,756 subsequent Nov 30 lines pushed all 14 historical records beyond the 5,000-line tail window. None were deleted or modified.

---

## 3. Explicit Storage-Path Injection & Subprocess Isolation Architecture

Implemented centralized path resolution and fail-closed isolation enforcement in [core/storage_paths.py](file:///d:/ant/core/storage_paths.py) (`434` lines, `15,030 B`) and wired explicit constructor injection, dynamic environment lookup (`JARVIS_STORAGE_ROOT`, `JARVIS_DATA_DIR`, `JARVIS_REPLAY_DB_PATH`, `JARVIS_LEDGER_DIR`, `JARVIS_PAPER_TRADING_DIR`, `JARVIS_UNIVERSE_DIR`, `JARVIS_QUOTEX_IMPORT_DIR`, `JARVIS_DESKTOP_LOCK_PATH`, `JARVIS_DESKTOP_LOG_PATH`, etc.), `PYTHONDONTWRITEBYTECODE=1`, and `assert_isolated_storage_write(...)` across `38` `D:\ant` modules and `1` `D:\DualMind` bridge test file.

### Key Architectural Guarantees Verified
1. **Explicit Constructor & Subprocess Injection:** `TokenReplayStore` (`TokenReplayCache`), `PredictionLedgerService`, `PaperOrderLedger`, `PaperTradingEngine`, `ForexPaperAccount`, `ForexPaperTradingEngine`, `AutonomousTradingFSM`, `PaperTradingPredictionStore`, `PaperTradingEvaluator`, `PaperTradingReporter`, `PaperTradingWorker`, `SnapshotManager`, `core.database`, `UniverseService`, `ContinuousLearningController`, `AutonomousLearningOrchestrator`, `learning.evaluator`, `learning.shadow`, `learning.workers`, `learning.dataset`, `ModelRegistryGovernance`, `ForexLearningLifecycle`, `forex.market_data.cache`, `CleanForexDataProvider`, `ForexDataProvider`, `configurable_adapters`, `ResearchDatasetManager`, `NSEDataProvider`, `MarketScannerService`, `ModelRegistry`, `QuotexProviderConfig`, `QuotexDataImporter`, `desktop.app`, `desktop.main_window`, `desktop.service_controller`, and `desktop.quotex_tab`.
2. **Singleton Re-binding Preservation (`_used_default_path`):** `.get_instance()` without path arguments preserves explicitly constructed/injected test singletons (e.g., `TokenReplayCache.get_instance(persistence_path=...)`, `PredictionLedgerService`, `ContinuousLearningController`) while dynamically re-binding default singletons when environment variables or test fixtures change.
3. **Cross-App Bridge Subprocess Isolation (`D:\DualMind`):** [test_jarvis_bridge_client.py](file:///d:/DualMind/tests/test_jarvis_bridge_client.py) now passes `JARVIS_STORAGE_ROOT`, `JARVIS_ENFORCE_ISOLATED_STORAGE=1`, and `PYTHONDONTWRITEBYTECODE=1` into its spawned `D:\ant` child bridge subprocess after our fail-closed guard caught the child attempting to touch `D:\ant\data\universe\quotex`.
4. **Honest Pre-Fix Discovery & Remediation:** Before `data/ingestion/nse.py` was refactored to resolve `_resolve_equity_cache_path()`, non-pytest subprocess evaluation (`task-23347`) updated [equity_candles_cache.json](file:///d:/ant/data/universe/equity_candles_cache.json) (`1,279,667 B`, `sha256: b113c048edcb66da8510e5e32ecc2b132e0a951601af6e997274fb15d3e312b9`). After fixing `nse.py`, `scanner.py`, `model_registry_governance.py`, `configurable_adapters.py`, `forex_research_pipeline.py`, and `tests/conftest.py` (using a session-scoped read-only cache seed `JARVIS_EQUITY_CACHE_SEED`), every subsequent test suite, Quotex restart demo, and bounded soak left `PROD_DATA_DIR`, `PROD_LOGS_DIR`, and `PROD_MODELS_DIR` 100% untouched.

---

## 4. Quotex Dual-Mode Implementation & Desktop Restart Verification

### 4.1 Historical / Import Mode (Active & Verified)
Verified end-to-end across two separate desktop subprocesses sharing an isolated persistent root (`D:\ant\scratch\phase14_6\persistent_quotex_e2e_store`) via [run_quotex_restart_and_isolation_phase14_6.py](file:///d:/ant/scratch/phase14_6/run_quotex_restart_and_isolation_phase14_6.py) and [quotex_e2e_results.json](file:///d:/ant/reports/phase14_6/quotex_e2e_results.json):
- **CSV & JSON Import:**
  - `quotex_eurusd_otc_5m.csv` (`QUOTEX:EURUSD_OTC`, `5m`): `status = PARTIAL`, `row_count = 63`, `imported_count = 61`, `total_stored = 60`, `duplicate_count = 1`, `error_count = 2` (non-finite `inf` volume + invalid timestamp `BAD_TZ`), `has_volume = false`, `timezone = UTC`.
  - `quotex_eurusd_15m.json` (`QUOTEX:EURUSD`, `15m`): `status = SUCCESS`, `row_count = 40`, `imported_count = 40`, `total_stored = 40`, `error_count = 0`, `has_volume = true`.
- **Analysis & Provenance:** `analyze_quotex_imported` computed indicators (`EMA20/50/200`, `RSI-14`, `MACD`, `BB`, `ATR`), structure (`STRONG_BULLISH`), research outlook (`BUY`, `confidence_pct = 74`, `uncertainty_score = 0.402`), forced `action = "NO-TRADE (QUARANTINED)"`, `provenance = "IMPORTED_HISTORICAL"`, `freshness_label = "IMPORTED_HISTORICAL"`, `is_live_verified = false`, `execution_prohibited = true`, persisted to `analysis_prediction_history.jsonl`, and displayed in the 4th subtab (`Prediction History`) of [desktop/quotex_tab.py](file:///d:/ant/desktop/quotex_tab.py).
- **True Desktop Application Restart (Subprocess 2):** Before refreshing the UI, `ctrl.get_quotex_prediction_history(symbol="QUOTEX:EURUSD_OTC")` restored `3` persisted predictions (`qx_pred_093397cb2288`). After launching a fresh `TradingIntelligenceDesktopWindow`, the UI reconstructed `MODE: IMPORTED HISTORICAL (READ-ONLY)`, `LIVE MODE: UNAVAILABLE (NO OFFICIAL API)`, `60` chart candle rows, `2` import audit rows, and `7` prediction history rows (`eval freshness_label = IMPORTED_HISTORICAL`, `is_live_verified = false`).
- **Execution Quarantine Verified:** Both `RiskEngine.evaluate_trade(...)` (`risk_token_issued = false`) and `PaperTradingEngine.execute_order(...)` rejected `QUOTEX:EURUSD_OTC` with `QUOTEX_EXECUTION_QUARANTINED`.
- **Storage Isolation Confirmed:** `"production_untouched": true` across all `13` isolated artifacts created strictly inside `persistent_quotex_e2e_store`.

### 4.2 Authorized Live-Data Mode Investigation & Status (`UNAVAILABLE`)
- Investigation via official web search confirmed that **Quotex (`qxbroker.com`) provides no official public REST API, WebSocket API, developer documentation, or authorized API keys**. Known third-party wrappers rely on reverse-engineered internal WebSocket endpoints (`wss://ws.qxbroker.com/socket.io/...`) and session tokens, which are strictly prohibited under Phase 14.6 safety rules.
- Accordingly:
  - `DesktopServiceController.get_quotex_live_mode_status()` and `QuotexMarketDataProvider.get_authorized_live_mode_status()` explicitly report: `live_mode_status = "UNAVAILABLE"`, `official_api_documented = false`, `authorized = false`, `api_endpoint = null`, `historical_import_mode = "ACTIVE"`, `execution_prohibited = true`.
  - Calling `QuotexMarketDataProvider.connect(allow_direct=True)` fails closed by raising `QuotexUnsupportedAPIError`.
  - The Desktop UI displays `LIVE MODE: UNAVAILABLE (NO OFFICIAL API)` while retaining full Historical/Import mode functionality.

### 4.3 Visual Screenshot Evidence (Visually Inspected)
1. [`01_qx_initial_unavailable.png`](file:///d:/ant/reports/phase14_6/screenshots/01_qx_initial_unavailable.png) (`176,011 B`) — Initial state (`MODE: QUOTEX DATA UNAVAILABLE`, `LIVE MODE: UNAVAILABLE (NO OFFICIAL API)`, no synthetic/proxy candles).
2. [`02_qx_imported_chart.png`](file:///d:/ant/reports/phase14_6/screenshots/02_qx_imported_chart.png) (`226,767 B`) — Post-import 60-bar `5m` OHLC chart + EMAs, `IMPORTED_HISTORICAL` provenance banner, `NO-TRADE (QUARANTINED)` outlook, quarantine controls.
3. [`03_qx_audit_gaps_errors.png`](file:///d:/ant/reports/phase14_6/screenshots/03_qx_audit_gaps_errors.png) (`189,220 B`) — `Import History / Gaps / Errors` audit view showing CSV `PARTIAL` (`61` imported, `1` duplicate, `2` errors) and JSON `SUCCESS` (`40` bars, SHA-256).
4. [`04_qx_prediction_history.png`](file:///d:/ant/reports/phase14_6/screenshots/04_qx_prediction_history.png) (`194,996 B`) — New `Prediction History` subtab displaying persisted `IMPORTED_HISTORICAL` / `NO-TRADE (QUARANTINED)` analysis records.
5. [`05_qx_post_restart_reconstruction.png`](file:///d:/ant/reports/phase14_6/screenshots/05_qx_post_restart_reconstruction.png) (`201,305 B`) — Fresh Subprocess 2 Desktop restart reconstruction (`19:24:49 IST`) restoring chart, badges (`MODE: IMPORTED HISTORICAL (READ-ONLY)`, `LIVE MODE: UNAVAILABLE (NO OFFICIAL API)`), 60 bars, and 7 prediction history rows from disk.

---

## 5. Bounded Persistent-Storage Soak Test ([soak_results.json](file:///d:/ant/reports/phase14_6/soak_results.json))

Executed via [run_soak_phase14_6.py](file:///d:/ant/scratch/phase14_6/run_soak_phase14_6.py) (`--duration 120 --clean-store`) after all final code edits, into dedicated persistent root `D:\ant\scratch\phase14_6\persistent_soak_store`:

| Metric | Observed Value | Gate / Status |
| :--- | :--- | :--- |
| `actual_duration_seconds` | `120.21 s` (`target: 120.0 s`) | Bounded Run |
| `meets_24h_requirement` | **`false`** (`INCOMPLETE_24H_BOUNDED_RUN`) | **Incomplete for 24h (`86,400 s`) gate** |
| `production_storage_100pct_untouched` | **`true`** (`0` violations across `72` live watchdog checks) | PASSED |
| `cycles_completed` / Throughput | `720` cycles (`359.37 cycles/min`), `1,657` orders recorded | PASSED |
| `duplicate_order_ids` / `error_count` | `0` duplicates / `0` errors | PASSED |
| Safety Guardrails Enforced | Dup client ID blocked (`720`), replay token rejected (`720`), missing token rejected (`144`), Quotex quarantined (`144`), stale data rejected (`72`), provider failure handled (`48`), market session checks (`72`), ledger recovery (`28`), emergency stop & INR/USD isolation (`true`) | PASSED |
| Memory / CPU / Latency | RSS `325.40 -> 355.51 MB` (`+30.11 MB`), avg CPU `50.28%` (1 core), latency mean `116.42 ms` (`p95: 250.40 ms`, `max: 529.40 ms`) | Healthy |
| Isolated Files Created | `14` files strictly inside `persistent_soak_store` (`token_replay.db` `364,544 B`, `paper_order_ledger.jsonl` `1,696,460 B`, `forex_paper_ledger.jsonl` `452,880 B`, `desktop_app.log` `549,477 B`, etc.) | PASSED |

---

## 6. Post-Final-Edit Regression Results

| Suite / Command | Result (Post-Final-Edit) | Notes / Exact Failures & Skips | Log |
| :--- | :--- | :--- | :--- |
| Targeted Affected Modules (`pytest`, 8 files) | **`83 passed` in `102.65 s`** | `0` failures, `0` errors (`test_dual_signal_and_scanner`, `test_continuous_learning_orchestrator`, `test_phase13b2_centralized_risk`, `test_prediction_outcome_pipeline`, `test_prediction_outcome_resolution`, `test_quotex_integration_suite`, `test_test_isolation`, `test_phase14_6_isolation_and_quotex`) | [targeted_regression_fix.log](file:///d:/ant/reports/phase14_6/logs/targeted_regression_fix.log) |
| Complete `D:\ant` Suite (`pytest -ra`) | **`1264 passed, 6 failed` in `442.35 s`** | `0` errors; see details below on the `6` failures (none caused by Phase 14.6 isolation/Quotex changes) | [jarvis_full_pytest.log](file:///d:/ant/reports/phase14_6/logs/jarvis_full_pytest.log) |
| Complete `D:\DualMind` Suite (`pytest -ra --strict-markers`) | **`115 passed, 1 skipped` in `34.18 s`** | `test_live_openai_and_gemini_roundtrip` skipped (`DUALMIND_RUN_LIVE_TESTS` unset); `test_live_cross_app_loopback_bridge_subprocess` passed under strict `JARVIS_ENFORCE_ISOLATED_STORAGE=1` | [dualmind_full_pytest.log](file:///d:/ant/reports/phase14_6/logs/dualmind_full_pytest.log) |
| Isolated `core.diagnostics.quotex_audit` | **Exit `0`** | Executed under `build_isolated_storage_env(enforce_strict=True)` | [quotex_audit_isolated.log](file:///d:/ant/reports/phase14_6/logs/quotex_audit_isolated.log) |

### Full-Suite Failure Accounting (`6` of `1,270` in `D:\ant`)
1. `tests/test_evaluation_integrity.py` (`5` tests: `test_trade_ledger_schema_and_execution_integrity`, `test_cost_sensitivity_monotonicity`, `test_confusion_matrix_reconciliation`, `test_strategy_comparison_ledger_and_persistence_discrepancy`, `test_execution_fill_timing_and_spread_penalty`): Hardcodes external historical directory `C:/Users/Dark_Boy_/.gemini/antigravity/brain/b6abc64c-efb5-4d29-9019-2edf65681920/scratch`, which does not exist on disk (`b6abc64c exists: False`).
2. `tests/test_instrument_loading_lifecycle.py::test_all_instrument_classes_live_evaluation` (`1` test, re-verified standalone as `1 failed, 8 passed` in [lifecycle_recheck.log](file:///d:/ant/reports/phase14_6/logs/lifecycle_recheck.log)): `NSE:TCS`, `NSE:RELIANCE`, `BSE:500325` evaluated `OK`, but `FX:EURUSD` returned `DATA_UNAVAILABLE` because live upstream `EURUSD=X` `5m` fetch is unavailable in the network-restricted sandbox and JARVIS enforces fail-closed behavior (`No valid true intraday 5m provider data available for EURUSD. Failing closed.`) rather than fabricating intraday candles from daily bars.

---

## 7. Production Integrity Verification & Modification Manifest ([task_integrity.json](file:///d:/ant/reports/phase14_6/task_integrity.json))

- **Production Ledgers Checked:** `24` files -> **`0` mutations** (`token_replay.db` intact at `1,406` rows, `PRAGMA integrity_check = ok`).
- **Models Store Checked:** `101` files -> **`0` diffs**.
- **Production Logs Checked:** `23` files -> **`0` diffs**.
- **DualMind Production State:** `dualmind.db` (`159,744 B`, `PRAGMA integrity_check = ok`) **untouched** (`sha256` identical); `36` tracked baseline source files -> **`0` diffs**. *(Two unrelated `D:\DualMind\intelligence\disagreement_tracker.py` & `synthesis_engine.py` timestamps updated externally at `18:30–18:38 IST`; all `115` DualMind tests pass.)*
- **Modified Source Files:** `39` files backed up in [backups/phase14_6/](file:///d:/ant/backups/phase14_6) with full unified diff saved at [phase14_6_all_edits.patch](file:///d:/ant/reports/phase14_6/phase14_6_all_edits.patch) (`118,708 B`). New modules added: [core/storage_paths.py](file:///d:/ant/core/storage_paths.py), [tests/test_phase14_6_isolation_and_quotex.py](file:///d:/ant/tests/test_phase14_6_isolation_and_quotex.py), [run_quotex_restart_and_isolation_phase14_6.py](file:///d:/ant/scratch/phase14_6/run_quotex_restart_and_isolation_phase14_6.py), and [run_soak_phase14_6.py](file:///d:/ant/scratch/phase14_6/run_soak_phase14_6.py).

---

## 8. Closeout Verification (`JARVIS-PHASE14-6-CLOSEOUT`, Dec 4–8, 2026)

### 8.1 Resolution of All Six Remaining JARVIS Test Failures
1. **`tests/test_evaluation_integrity.py` (`5` prior failures -> `9 passed`):**
   - Migrated all four missing external 519-row evaluation artifacts (`baseline_audit_report.json`, `walk_forward_reconciled_audit_report.json`, `strategy_comparison_ledger_519.csv`, `walk_forward_trade_ledger_519.csv`) into repository-local deterministic fixtures at [tests/fixtures/evaluation_519/](file:///d:/ant/tests/fixtures/evaluation_519) (`520`-line CSVs with verified row boundary alignment and timestamp consistency).
   - Updated [test_evaluation_integrity.py](file:///d:/ant/tests/test_evaluation_integrity.py#L18-L21) (`FX_CACHE` and `OUTPUT_DIR`) to load from `Path(__file__).resolve().parent / "fixtures" / "evaluation_519"`, removing machine/session coupling while preserving all strict assertions.
2. **`tests/test_instrument_loading_lifecycle.py` (`1` prior failure -> `9 passed, 1 skipped`):**
   - Registered the `live_external` pytest marker in [pyproject.toml](file:///d:/ant/pyproject.toml#L73-L83).
   - Split [test_instrument_loading_lifecycle.py](file:///d:/ant/tests/test_instrument_loading_lifecycle.py#L312-L405) into `test_all_instrument_classes_controlled_evaluation()` (deterministic provider-scoped fixture lookups across `NSE:TCS`, `NSE:RELIANCE`, `BSE:500325` / `BSE:RELIANCE`, `FX:EURUSD`, and `CRYPTO:BTC-USD`, keyed by `(provider, short_key)` so cross-listed NSE `RELIANCE` does not collide with `BSE:RELIANCE`) and a preserved `@pytest.mark.live_external` test `test_all_instrument_classes_live_external_provider()` (`skipif JARVIS_RUN_LIVE_NETWORK_TESTS != "1"`).

### 8.2 Pre-Soak & Post-Soak Regression Matrix

| Repository & Scope | Command / Run Phase | Result | Exact Skips / Notes | Log / Artifact |
| :--- | :--- | :--- | :--- | :--- |
| JARVIS (`D:\ant`) Full Suite | Pre-Soak (`pytest -v`) | **`1270 passed, 1 skipped`** in `832.83 s` (`0:13:52`) | `0` failed, `0` errors; skipped [test_instrument_loading_lifecycle.py](file:///d:/ant/tests/test_instrument_loading_lifecycle.py#L385) (`JARVIS_RUN_LIVE_NETWORK_TESTS != "1"`) | [jarvis_pre_soak_pytest.log](file:///d:/ant/reports/phase14_6/jarvis_pre_soak_pytest.log) |
| DualMind (`D:\DualMind`) Full Suite | Pre-Soak (`pytest -v`) | **`115 passed, 1 skipped`** in `26.23 s` | `test_live_openai_and_gemini_roundtrip` skipped (cloud credentials unset / zero-spend preserved) | [dualmind_pre_soak_pytest.log](file:///d:/ant/reports/phase14_6/dualmind_pre_soak_pytest.log) |
| JARVIS Post-Soak Safety & Quotex (6 Modules) | Post-Attempt-2 (`pytest -v`) | **`61 passed, 1 skipped`** in `211.79 s` (`0:03:31`) | Covers `test_phase14_6_isolation_and_quotex`, `test_test_isolation`, `test_phase14_3_remediation_and_acceptance`, `test_quotex_pipeline`, `test_evaluation_integrity`, `test_instrument_loading_lifecycle` (`1` `live_external` skip) | [jarvis_post_soak_targeted_pytest.log](file:///d:/ant/reports/phase14_6/jarvis_post_soak_targeted_pytest.log) |
| DualMind (`D:\DualMind`) Full Suite | Post-Soak (`pytest -v`) | **`121 passed, 1 skipped`** in `51.52 s` | `6` additional external-session DualMind tests verified passing; `test_live_openai_and_gemini_roundtrip` skipped cleanly; advisory-only & zero-spend invariants preserved | [dualmind_post_soak_pytest.log](file:///d:/ant/reports/phase14_6/dualmind_post_soak_pytest.log) |

### 8.3 Pre-Soak Storage Isolation & Integrity Verification
Executed via [verify_pre_soak_isolation.py](file:///d:/ant/scratch/phase14_6/verify_pre_soak_isolation.py):
- **Protected Files Hashed:** `262` files (`138` in `data/`, `101` in `models_store/`, `23` in `logs/`), recorded in [pre_soak_integrity.json](file:///d:/ant/reports/phase14_6/pre_soak_integrity.json) (prior Dec 4 baseline preserved at [attempt1_pre_soak_integrity_dec4.json](file:///d:/ant/reports/phase14_6/attempt1_pre_soak_integrity_dec4.json)). SQLite `PRAGMA integrity_check` executed strictly against temporary read-only copies (`token_replay.db = ok`, `1,406` rows) so WAL `-shm` files were never touched in place.
- **Resolved Paths & Subprocess Inheritance Verified:** All **`39`** resolved paths (`TokenReplayStore` explicit & env-inherited, `PredictionLedgerService` outcomes & pending JSONL, `PaperTradingEngine`, `ForexPaperTradingEngine`, `QuotexMarketDataProvider` / `QuotexDataImporter`, logs, lock, secret key, snapshots, recovery, learning) resolved strictly inside [persistent_24h_soak_store](file:///d:/ant/scratch/phase14_6/persistent_24h_soak_store) with zero fallback to production directories ([pre_soak_isolation_verification.json](file:///d:/ant/reports/phase14_6/pre_soak_isolation_verification.json)).
- **Fail-Closed Negative Checks:** All **`8`** production-target probes raised `PermissionError` (`assert_isolated_storage_write` across replay DB, pending/outcomes ledgers, desktop log, models dir, plus `TokenReplayStore`, `QuotexDataImporter`, and `PaperOrderLedger` constructors targeting production paths). Production mutations during verification: **`0`**.

### 8.4 Hardened 24-Hour Soak Attempts & Honest Interrupted Execution Record
Hardened [run_soak_phase14_6.py](file:///d:/ant/scratch/phase14_6/run_soak_phase14_6.py) with configurable `--cycle-interval` (`2.0 s`), `--checkpoint-interval` (`300 s`), `--recovery-interval` (`900 s`, avoiding quadratic `O(N^2)` per-25-cycle full ledger reloads), `--report-path`, JSONL periodic telemetry checkpoints (`soak_checkpoints.jsonl`), and `soak_live_status.json`, validated first via a `10.2 s` isolated smoke test (`20` cycles, `2` checkpoints, `3` recovery checks, `0` errors).

| Soak Run Attempt | Target Duration | Actual Interrupted Elapsed | Cycles / Orders | Errors / Duplicates | Storage Watchdog / Outcome | Evidence |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Attempt 1** (`task-23940`, Dec 4 `21:22+05:30`) | `86,400.0 s` | **`18,033.52 s` (~5.01 h)** | `8,840` cycles / `20,336` orders | `0` errors / `0` duplicates | `945` checks, `production_untouched = true`; interrupted by host sleep / server restart | [attempt1_interrupted_5h_status.json](file:///d:/ant/reports/phase14_6/attempt1_interrupted_5h_status.json), [attempt1_interrupted_5h_checkpoints.jsonl](file:///d:/ant/reports/phase14_6/attempt1_interrupted_5h_checkpoints.jsonl) |
| **Attempt 2** (`task-24029`, Dec 7 `10:17+05:30`) | `86,400.0 s` | **`1,803.0 s` (~0.50 h)** | `901` cycles / `2,076` reported (`2,419` ledger records, `1,368` unique order IDs, `1,051` outcomes, `2,102` FX ledger entries, `2,208` distinct replay tokens) | `0` errors / `0` duplicates (`0` Quotex orders) | `97` checks, `production_untouched = true`; stopped by host idle/sleep & server restart (`Dec 8 13:46Z`) | [attempt2_interrupted_30m_status.json](file:///d:/ant/reports/phase14_6/attempt2_interrupted_30m_status.json), [attempt2_interrupted_30m_checkpoints.jsonl](file:///d:/ant/reports/phase14_6/attempt2_interrupted_30m_checkpoints.jsonl), [post_soak_reconciliation.json](file:///d:/ant/reports/phase14_6/post_soak_reconciliation.json) |

*Note on Attempt 1–to–Attempt 2 Production Diff Reconciliation:* Between Attempt 1's interruption (`Dec 4 20:53Z`) and Attempt 2's start (`Dec 7 10:17 IST`), manual JARVIS Desktop sessions (`PID:15464` on `Dec 6 14:52 IST` and `PID:19588` on `Dec 7 10:10–10:12:52 IST`, verified in [desktop_app.log](file:///d:/ant/logs/desktop_app.log)) updated `5` files (`pending_predictions.jsonl`, `paper_risk_state.json`, `paper_session_state.json`, `equity_candles_cache.json`, `desktop_app.log`), while `token_replay.db`, `paper_order_ledger.jsonl`, `prediction_outcomes.jsonl`, `quotex/`, and `models_store/` remained untouched. After refreshing [pre_soak_integrity.json](file:///d:/ant/reports/phase14_6/pre_soak_integrity.json) immediately prior to Attempt 2, **post-soak and post-regression SHA-256 verification ([post_soak_integrity.json](file:///d:/ant/reports/phase14_6/post_soak_integrity.json)) recorded `0` mutations across all `262` protected production files**. `D:\DualMind\data\dualmind.db` (`331,776 B`, `PRAGMA integrity_check = ok`, SHA-256 `796def87af9c70563f6d2e98e3765f64cca4ef3b30bda2b97687111a6279b6f0`) was last updated externally on `Dec 7 05:22:31Z` outside JARVIS execution and remained healthy.

*Rule Compliance:* Per Phase 14.6 rules, neither Attempt 1 (`5.01 h`), Attempt 2 (`0.50 h`), nor the earlier `120.21 s` bounded run is counted toward the uninterrupted `86,400 s` requirement.

### 8.5 Remaining Conditions Before `GO FOR CONTROLLED AUTONOMOUS PAPER TRADING`

1. **Complete One Uninterrupted 24-Hour Soak (`>= 86,400 s`):** Execute on an always-awake workstation/server (Windows sleep/hibernation and idle shutdown disabled):
   `d:\ant\.venv\Scripts\python.exe scratch/phase14_6/run_soak_phase14_6.py --duration 86400 --clean-store --cycle-interval 2.0 --checkpoint-interval 300 --recovery-interval 900 --storage-root D:\ant\scratch\phase14_6\persistent_24h_soak_store --report-path D:\ant\reports\phase14_6\soak_results.json`
   and verify `meets_24h_requirement == true`, `storage_violations == []`, `error_count == 0`, `duplicate_order_ids == 0`, and zero production hash diffs.
2. **Quotex Authorized Live Mode:** Remains permanently `UNAVAILABLE` (verified post-soak via [post_soak_integrity.json](file:///d:/ant/reports/phase14_6/post_soak_integrity.json): `official_api_documented = false`, `authorized = false`, `historical_import_mode = ACTIVE`, `execution_prohibited = true`).
3. **Live External Provider Network Check:** [test_all_instrument_classes_live_external_provider](file:///d:/ant/tests/test_instrument_loading_lifecycle.py#L385) (`@pytest.mark.live_external`) remains explicitly marked untested/skipped offline (`JARVIS_RUN_LIVE_NETWORK_TESTS != "1"`).
4. **Operational Settings Lock:** Verified post-soak via [post_soak_integrity.json](file:///d:/ant/reports/phase14_6/post_soak_integrity.json): `ENABLE_AUTONOMOUS_PAPER_TRADING = False`, `ENABLE_LIVE_TRADING = False`, `ENABLE_SIMULATED_EXECUTION = True`. Keep autonomous paper trading disabled until Condition #1 passes cleanly.
