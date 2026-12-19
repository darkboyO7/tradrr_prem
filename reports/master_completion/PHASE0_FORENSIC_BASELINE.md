# JARVIS MASTER COMPLETION — PHASE 0 FORENSIC BASELINE REPORT

**Directive ID:** `JARVIS-MASTER-COMPLETION-01`  
**Audit Date:** `2026-12-12 IST`  
**Scope:** Strict Read-Only Forensic Baseline across `D:\ant` (Primary) and `D:\DualMind` (Advisory Companion)  
**Boundary Confirmation:** `D:\jweb` and JARVIS LIVE were NOT inspected or accessed. Zero source files or production ledgers were mutated during Phase 0.

---

## 1. Repository, Git, Process & Environment Baseline

| Property | `D:\ant` (JARVIS) | `D:\DualMind` (Advisory Companion) |
| :--- | :--- | :--- |
| **Repository Root** | `D:\ant` | `D:\DualMind` |
| **Branch** | `safe-release-baseline` | `main` |
| **HEAD Commit** | `d9a8597712ded387e914cf57ad17856d1fbccd1b` | `c5ea3a192a689ae14a59167ee7f254566d68ff84` |
| **Tracked Modifications** | `core/config.py`, `signals/fusion.py`, `reports/phase10_measured_metrics.json`, `data/ledger/pending_predictions.jsonl`, `data/ledger/prediction_outcomes.jsonl`, `data/universe/equity_candles_cache.json`, `data/universe/universe_sync_log.jsonl` | 10 modified tracked files (`self_evolution/*` and `tests/test_self_evolution_m3..m5.py`) |
| **Active App Processes** | None running (`0` active JARVIS trading/API/desktop processes) | None running |

### Runtime Flags Confirmed (`D:\ant\core\config.py`)
- `ENVIRONMENT = 'development'`
- `ENABLE_LIVE_TRADING = False`
- `ENABLE_AUTONOMOUS_PAPER_TRADING = False`
- `ENABLE_NEURAL_SHADOW = False`
- `ENABLE_SIMULATED_EXECUTION = True`
- `ENFORCE_RISK_TOKENS = True`
- `ENABLE_LOCAL_BRIDGE = False`
- `ENABLE_BACKGROUND_OUTCOME_RESOLVER = False`
- `ENABLE_LEARNING_CYCLE = False`
- `REQUIRE_API_KEY = False`

### Hardware & Dependency Baseline (Measured)
- **OS / Python:** `Windows-11-10.0.26300-SP0`, Python `3.14.7`
- **CPU / RAM:** `12` logical CPUs, `15.34 GB` total RAM (`8.13 GB` available at measurement)
- **GPU:** `NVIDIA GeForce RTX 3050 Laptop GPU` (`4,293,918,720 B` VRAM, driver `32.0.16.1091`) + `AMD Radeon(TM) Graphics`
- **Installed Core Packages (`.venv`):** `numpy 2.5.3`, `pandas 3.0.6`, `scipy 1.18.1`, `scikit-learn 1.9.1`, `lightgbm 4.7.0`, `PySide6 6.12.0`, `fastapi 0.142.2`, `sqlalchemy 2.1.3`, `uvicorn 0.54.0`, `pydantic 2.13.5`, `httpx 0.28.1`
- **Not Installed in JARVIS `.venv`:** `torch`, `onnxruntime`, `tensorflow`, `yfinance`, `psutil`

---

## 2. Production-Storage Integrity Manifest (Pre-Edit Baseline)

All hashes captured read-only prior to any Phase 1–15 source modifications; isolated pytest execution (`task-24917`) confirmed **0 byte mutations**:

| Protected Path | Size (Bytes) | Last Write Time | SHA-256 |
| :--- | ---: | :--- | :--- |
| `D:\ant\data\ledger\prediction_outcomes.jsonl` | `169,640,844` | `2026-12-11 11:16:20` | `D0B15C1D1D1EB76EF49B903D657CC3D55FD25B659DAB079F320EBD5486B83B65` |
| `D:\ant\data\ledger\pending_predictions.jsonl` | `74,521,989` | `2026-12-11 11:16:34` | `BBCE9081E4969C261FF20706AA6F6E40DBC401C4C712B6E0333F7DE9E74371DB` |
| `D:\ant\data\learning\learning_controller_state.json` | `171,728` | `2026-10-31 06:24:18` | `83BABBB9DAF7E5B1F18BA36EB9660258DE67CF4374F87AC1856BA0B2AD2DF02E` |
| `D:\ant\models_store\lgbm_candidate_v20261004_121403\v20261004_121403\model.joblib` | `88,796` | `2026-10-04 17:44:03` | `1D39261652AA5F3AF44A6886423D1BD2870FB51A6A87C6E5BE04B1A1BA3B21E1` |
| `D:\ant\models_store\lgbm_candidate_v20261020_044046\v20261020_044046\model.joblib` | `39,636` | `2026-10-20 10:10:46` | `D955BE760504E9F690B6D6D21D9707FB7AD56A39C3BA5F03FE7AEBB833AC45C2` |
| `D:\ant\data\paper_trading\token_replay.db` | `335,872` | `2026-11-29 20:05:51` | `56CEE4A43E7A5DDB58439386730306C3B0591084774139E376D5D51689037B5E` |
| `D:\ant\data\paper_trading\paper_risk_state.json` | `479` | `2026-12-11 09:34:38` | `B635EA3744A383929230812512AB1A1FD3A465716111D0CFE3F8D4B0BAA4BBF7` |
| `D:\ant\data\paper_trading\paper_session_state.json` | `646` | `2026-12-11 09:34:38` | `435D003F9519613494C1988E5716B645C6031F402A52B25B9529DE512C0DAC6C` |
| `D:\ant\data\paper_trading\paper_order_ledger.jsonl` | `115,925` | `2026-11-28 10:57:10` | `BC9F4E3CB050AE4A3E054DAE4380A75C49EF53E15E83607E527106D7280EB46A` |
| `D:\ant\data\paper_trading\paper_positions.jsonl` | `73,867` | `2026-11-29 12:53:47` | `0B51443C5F6B3F7D19C689F0E0D5609E5CFF451966CCDCE1428FEEBB12E79D2A` |
| `D:\ant\data\paper_trading\forex_account_state.json` | `436` | `2026-11-10 09:13:40` | `4118245883A7E640CD3975C2658AE49B6F7F11CD5F939A201D5423C453AD7582` |
| `D:\ant\data\paper_trading\forex_paper_ledger.jsonl` | `21,733` | `2026-11-10 09:13:40` | `C34BCC03B925E680614D99A56EA2893BB1B6BFF994C31D0E78080D50ADF245D3` |
| `D:\ant\data\universe\equity_candles_cache.json` | `1,326,513` | `2026-12-11 09:52:24` | `6853A3F2EA42A225BA5BE6A26B6EA7BC0C55BC16E1F0CC13C57DBA116123E2F0` |
| `D:\ant\data\universe\universe_sync_log.jsonl` | `526,926` | `2026-11-10 09:54:45` | `1465A796FC4AA621CE0FFE5F6568A4306DABD4C8079E3F9B92C97C42108A166E` |
| `D:\DualMind\data\dualmind.db` | `331,776` | `2026-12-07 10:52:31` | `796DEF87AF9C70563F6D2E98E3765F64CCA4EF3B30BDA2B97687111A6279B6F0` |

Directory totals: `models_store/` (`101` files), `data/learning/` (`68` files), `data/ledger/` (`6` files), `data/paper_trading/` (`16` files), `data/universe/` (`11` files), `logs/` (`23` files).

---

## 3. Isolated Test Suite Baselines

| Repository | Command | Result | Exact Failures / Skips |
| :--- | :--- | :--- | :--- |
| **`D:\ant` (`task-25041` / `task-24917`)** | `pytest D:\ant\tests -p no:cacheprovider --tb=short -q` (with `JARVIS_ENFORCE_ISOLATED_STORAGE=1`, `PYTHONDONTWRITEBYTECODE=1`) | **Exit `1`** (`1,306` collected across `174` files; `1,293` progress dots + `4` `F` + `1` `s` before teardown `ValueError: I/O operation on closed file`) | **4 Failed:** `test_learning_system.py::test_14_production_ledger_integrity`, `test_stage3_feature_prediction.py::test_protected_production_artifacts_unmodified`, `test_stage4_decision_risk.py::test_protected_production_artifacts_unmodified`, `test_stage5_backtest_governance.py::test_protected_production_ledger_immutability`. **1 Skipped:** `test_instrument_loading_lifecycle.py:385` (`JARVIS_RUN_LIVE_NETWORK_TESTS != 1`). |
| **`D:\DualMind` (`task-24946`)** | `D:\DualMind\.venv\Scripts\python.exe -B -m pytest D:\DualMind\tests -p no:cacheprovider --tb=short -q` | **Exit `0`** (`150` collected: `149 passed, 1 skipped in 115.39s`) | **1 Skipped:** `test_integration_live.py` (cloud live credentials unset). |

---

## 4. Component Completion Matrix (Initial Phase 0 Inventory)

| Subsystem | Key Modules Inspected / Inventoried | Initial Phase 0 Status | Deep Audit Target Phases |
| :--- | :--- | :--- | :--- |
| **Core & Lifecycle** | `core/config.py`, `core/database.py`, `core/storage_paths.py`, `core/system_lock.py`, `core/logging.py`, `api/main.py` | Operational with thread/worker teardown defect in Desktop UI/pytest | Phase 1 |
| **Market Data & Provenance** | `data/market_state.py`, `data/ingestion/*`, `core/universe.py`, `core/symbol_resolver.py` | Strict 9-state freshness; clock-dependent NSE pre-market fixture defect (`NI12-TEST-01`) | Phase 2 |
| **ML & Learning** | `models/*`, `learning/ledger.py`, `learning/controller.py`, `learning/canonical_outcome_resolver.py`, `models_store/` | Functional; `PredictionLedgerService.get_instance()` triggers sync walk-forward/self-dev on empty stores | Phase 3 |
| **Neural Intelligence** | `neural_intelligence/*`, `D:\ant_neural_research\`, `tests/neural_intelligence/` | Disabled-by-default shadow (`ENABLE_NEURAL_SHADOW=False`); `NI12-DATA-01` `NaT` gap open | Phase 4 |
| **Quant & Prediction** | `analysis/*`, `signals/fusion.py`, `signals/scanner.py`, `signals/prediction_engine.py` | Operational; requires full signal/cost/parity verification | Phases 5–6 |
| **Risk & Execution Auth** | `core/tokens.py`, `risk/engine.py`, `execution/algo.py`, `execution/router.py` | HMAC keyring + SQLite `BEGIN IMMEDIATE` anti-replay + `ENFORCE_RISK_TOKENS` validator | Phase 7 |
| **Paper Trading & Forex** | `paper_trading/engine.py`, `paper_trading/fsm.py`, `paper_trading/worker.py`, `forex/*` | Multi-currency + 9-state FSM present; 24h soak previously incomplete (`PHASE14_6`) | Phases 7–8, 14 |
| **Quotex Quarantine** | `market_data/providers/quotex/*`, `desktop/quotex_tab.py` | Historical CSV/JSON mode active; live mode honestly `UNAVAILABLE`; execution quarantined | Phase 8 |
| **DualMind & Bridge** | `bridge/*`, `D:\DualMind\integrations\jarvis_client.py`, `D:\DualMind\intelligence\*` | Advisory-only loopback bridge + DPAPI/token scoping (`149 passed, 1 skipped`) | Phase 9 |
| **Desktop UI** | `desktop/app.py`, `desktop/main_window.py`, `desktop/service_controller.py`, `desktop/forex_tab.py`, `desktop/quotex_tab.py` | `CandidateDetailsDialog` contains fabricated default metric fallbacks; `QThread` close wait timeout too short | Phase 11 |

---

## 5. Initial Source-Grounded Defect Register

| Finding ID | Severity | File & Symbol / Range | Observed Behavior | Expected Behavior | Reproduction / Evidence | Required Correction & Verification |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **DEF-001** | **HIGH** | `desktop/main_window.py` (`4053-4093`, `MarketScannerWorker` `549-573`), `learning/ledger.py` (`541-551`) | `closeEvent` / `_tray_exit_app` waits at most `2000 ms` on `_scanner_worker`; `signals/scanner.py:818 -> PredictionLedgerService.get_instance()` triggers sync `evaluate_walk_forward_on_real_candles()` and `run_self_development_cycle()` when empty, leaving worker alive past test teardown (`ValueError: I/O operation on closed file`). | Cancellable scanner loop, bounded non-hanging worker shutdown, and no unrequested synchronous heavy self-dev side-effects on read-only scan/empty store initialization. | Observed directly in `task-24917` & `task-24972` tracebacks at `desktop/main_window.py:557`. | Add cooperative cancellation inside scanner/controller + deterministic worker teardown & test fixture cleanup; verify zero closed-stream tracebacks in isolated suite. |
| **DEF-002** | **HIGH** | `tests/test_learning_system.py` (`60-64`), `tests/test_stage3_feature_prediction.py` (`60-61`), `tests/test_stage4_decision_risk.py` (`30-31`), `tests/test_stage5_backtest_governance.py` (`395`) | Assert `data/ledger/prediction_outcomes.jsonl` equals legacy SHA-256 `08055293...`, which predates legitimate Dec 11 `11:16 AM` production appends (`169.64 MB`, `D0B15C1D...`). | Tests must verify **session/test immutability** (before vs after hash unchanged during test run + model checkpoint hash intact) and fixture reconciliation without demanding obsolete frozen file size. | Observed in `task-24917`: 4 `FAILED` assertions while production ledger remained byte-exact across entire run. | Refactor production-immutability tests to verify pre-run vs post-run ledger immutability + structural JSONL validity while preserving `PROTECTED_MODEL_SHA256` checks. |
| **DEF-003** (`NI12-DATA-01`) | **MEDIUM** | `neural_intelligence/features_v2.py` (`123`) | `IncrementalFeatureV2Engine.step()` lacks an immediate `pd.isna(timestamp_utc)` guard, so `pd.NaT` fails downstream or silently misses monotonic comparison (`pd.NaT <= last_ts` is `False`) when `include_volume=False`. | Immediately reject `None` / `pd.NaT` timestamps with `ValueError` regardless of `include_volume`. | Inspected `features_v2.py:121-141` & NI-12 report. | Add `pd.isna(timestamp_utc)` check at `features_v2.py:123` + regression test in `tests/neural_intelligence/test_ni02_data_governance.py`. |
| **DEF-004** (`NI12-TEST-01`) | **MEDIUM** | `tests/test_bridge_phase1.py` (`640-715`) & `data/market_state.py` (`238-243`) | Time-dependent fixture fails during weekday `09:00-09:15 IST` because `classify_data_freshness()` returns `PRE_MARKET` before `CACHED` when `now` is unpinned. | Bridge provenance test must deterministically control clock / `now` without weakening production `PRE_MARKET` classification. | Inspected `market_state.py:238-248` & `test_bridge_phase1.py:640-696`. | Deterministically mock/pin clock outside pre-market window AND test `09:05 IST` pre-market precedence explicitly. |
| **DEF-005** | **HIGH** | `desktop/main_window.py` (`CandidateDetailsDialog`, `311-321`, `338-348`) | Uses hardcoded optimistic fallback numbers (`accuracy=0.595`, `balanced_accuracy=0.570`, `sharpe=1.62`, `max_drawdown=7.2`, `brier_score=0.19`) and fake hyperparameters when keys are absent from `candidate_data`. | Display explicit `UNAVAILABLE` / `—` (fail-closed honest UI) whenever evaluation metrics or hyperparameters are absent. | Directly read at `desktop/main_window.py:311-348`. | Replace fabricated metric/hyperparameter fallbacks with honest `UNAVAILABLE` indicators across UI dialogs/tabs (expanded UI audit in Phase 11). |
| **DEF-006** | **OPEN GATE** | `scratch/phase14_6/run_soak_phase14_6.py` & `reports/phase14_6/PHASE14_6_FINAL_ACCEPTANCE.md` | Prior uninterrupted 24h (`86,400 s`) soak attempts terminated early at `5.01 h` and `0.50 h`; current environment lacks an active 24h continuous wait within this interactive session. | Complete or honestly report exact measured runtime soak bounds without overstating duration. | Directly read in `PHASE14_6_FINAL_ACCEPTANCE.md:154-173`. | Re-verify automated soak harness cleanly over bounded isolated execution and explicitly preserve honest conditional boundary on 86,400 s runtime unless run uninterrupted. |

---

## 6. Prior-Report Discrepancy Register

1. **Test Suite Count (`1,270` -> `1,306`):** `PHASE14_6_FINAL_ACCEPTANCE.md` reported `1270 passed, 1 skipped`; current repository contains `1,306` tests across `174` files (including `28` Neural Intelligence tests across 4 `tests/neural_intelligence/` files plus post-14.6 additions).
2. **Production Ledger Baseline Growth:** External/pre-session activity on `2026-12-11 09:34–11:16 AM IST` grew `prediction_outcomes.jsonl` (`169.64 MB`), `pending_predictions.jsonl` (`74.52 MB`), and `equity_candles_cache.json` (`1.33 MB`), breaking legacy hardcoded hash assertions in `test_learning_system.py` and `test_stage3..5` tests while leaving protected model weights (`1D392616...`) and post-12:46 baseline hashes unchanged.
3. **Hidden Teardown Defect in Desktop UI Tests:** Prior `1270 passed` logs did not flag the background `MarketScannerWorker` / `ValueError: I/O operation on closed file` stderr emission (`DEF-001`) occurring when `TradingIntelligenceDesktopWindow(controller)` launches scanner workers inside pytest modules and exits before scan completion.
