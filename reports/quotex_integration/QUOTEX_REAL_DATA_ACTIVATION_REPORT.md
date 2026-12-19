# QUOTEX REAL-DATA ACTIVATION REPORT

**Directive ID:** `JARVIS-QUOTEX-ACTIVATION-04`  
**Target Repository:** `D:\ant`  
**Date:** `2026-12-15`

## 1. Executive Real-Data Audit (Read-Only Store Inspection)

Inspected every existing file inside `D:\ant\data\universe\quotex\` and verified across the workspace (`D:\ant`, `D:\ant_neural_research`, `Downloads`) whether any genuine user-exported Quotex market data exists:

| Asset / File | Bar Count | Provenance Origin (`import_history.jsonl`) | Authenticated Tier | Market-Data Status & Pipeline Eligibility |
|---|---:|---|---|---|
| [QUOTEX_EURUSD__5m.json](file:///D:/ant/data/universe/quotex/candles/QUOTEX_EURUSD__5m.json) | `3` | `qx_imp_31bcfd7af1` (`filename="inline_csv.csv"`, `2026-11-29T12:28:50Z`) | `TEST_FIXTURE` (`is_genuine_market_data=False`) | Non-genuine inline test import; returns `NO_TRADE / INSUFFICIENT_DATA` (need `>= 20` bars for prediction). Excluded from genuine accuracy & model training. |
| [QUOTEX_BTCUSD_QX__5m.json](file:///D:/ant/data/universe/quotex/candles/QUOTEX_BTCUSD_QX__5m.json) | `2` | `qx_imp_ae0ce010b4` (`filename="inline_json.json"`, close `106.0`, `2026-11-29T12:28:50Z`) | `TEST_FIXTURE` (`is_genuine_market_data=False`) | Non-genuine inline smoke fixture (`$100–$106` BTC); returns `NO_TRADE / INSUFFICIENT_DATA`. Excluded from genuine accuracy & model training. |
| `QUOTEX:EURUSD_OTC` & remaining `37` catalog symbols | `0` | None | `UNAVAILABLE` | `QUOTEX DATA UNAVAILABLE` — awaiting genuine user CSV/JSON export imports. |

**Finding:** Zero genuine real-world Quotex user CSV/JSON exports currently reside in `D:\ant\data\universe\quotex\`. Both existing files are small inline unit-test artifacts from `2026-11-29`, preserved untouched on disk.

## 2. Live Connectivity Verdict

Official public Quotex REST/WebSocket API status remains strictly `UNAVAILABLE` (`official_api_documented=False`, `authorized=False`, `api_endpoint=None`). No reverse-engineered protocols, browser automation, scraping, cookie extraction, or external Forex/Crypto proxy substitution is permitted. Historical CSV/JSON file import mode is active and operational.

## 3. Provenance Authentication & Real-Data Operational Remediation

Implemented direct connections and fixes across `D:\ant\intelligence\quotex\` and the Desktop application (backups saved in `D:\ant\backups\quotex_activation_04\`):

1. **Provenance Tier Authenticator ([quotex_data_validator.py](file:///D:/ant/intelligence/quotex/quotex_data_validator.py), [quotex_importer.py](file:///D:/ant/intelligence/quotex/quotex_importer.py), [quotex_provider.py](file:///D:/ant/intelligence/quotex/quotex_provider.py)):**
   - Added `classify_series_provenance()` classifying every loaded series into `VERIFIED_GENUINE`, `TEST_FIXTURE`, or `UNKNOWN_PROVENANCE` using `import_history.jsonl` filename/ID verification and instrument price-scale sanity checks.
   - Higher timeframes derived via causal resampling inherit the exact provenance tier of their underlying base Quotex import file.
2. **Genuine-Only Learning & Accuracy Gating ([quotex_prediction.py](file:///D:/ant/intelligence/quotex/quotex_prediction.py), [quotex_outcome_evaluator.py](file:///D:/ant/intelligence/quotex/quotex_outcome_evaluator.py), [quotex_accuracy_engine.py](file:///D:/ant/intelligence/quotex/quotex_accuracy_engine.py), [quotex_orchestrator.py](file:///D:/ant/intelligence/quotex/quotex_orchestrator.py)):**
   - Predictions record `provenance_tier`, `is_genuine_market_data`, and `provenance_detail` without altering quarantine (`execution_prohibited=True`).
   - Outcomes resolve strictly against subsequent matching Quotex bars and record `is_genuine_outcome`.
   - `QuotexAccuracyEngine.compute_dashboard_metrics(genuine_only=True)` excludes non-genuine test fixtures from accuracy KPIs while transparently displaying excluded fixture counts.
   - `QuotexEvolutionOrchestrator.run_evolution_cycle(require_genuine_data=True)` trains only on `VERIFIED_GENUINE` histories (`>= 160` bars per `OTC`/`NON_OTC` track) and isolates environment state via `JARVIS_STORAGE_ROOT`.
3. **Desktop UI & Controller Fixes ([service_controller.py](file:///D:/ant/desktop/service_controller.py), [quotex_tab.py](file:///D:/ant/desktop/quotex_tab.py), [main_window.py](file:///D:/ant/desktop/main_window.py)):**
   - Fixed Desktop ledger auto-spam: symbol/timeframe/horizon changes and workspace refreshes run `run_analysis(persist=False)` for preview only; clicking **Generate Quotex Prediction** executes `persist=True`.
   - Added automatic resolution of pending predictions when subsequent Quotex candles are imported (`import_quotex_file()`).
   - Upgraded `get_quotex_section_rows()` and removed stale `"live underlying feeds"` copy from `main_window.py` Data Monitor Quotex subtab.

## 4. Verification Evidence (`verify_activation_04.py`, exit code `0`)

Verified in [verify_activation_04.py](file:///D:/ant_neural_research/quotex/verify_activation_04.py) (`task-26455`, isolated sandbox for write checks + read-only audit of production store):

- **Production Store Audit:** `QUOTEX_EURUSD__5m.json` and `QUOTEX_BTCUSD_QX__5m.json` authenticated as `TEST_FIXTURE` and returned `NO_TRADE / INSUFFICIENT_DATA`. All `5` protected baseline files retained exact SHA-256 matches (`all_match: true`).
- **Isolated Workflow Simulation:** Verified CSV batch 1 (`45` bars -> `VERIFIED_GENUINE`), zero ledger creation on UI browsing/refresh/horizon switching (`total_predictions=0`), explicit prediction generation (`HOLD`, `40%`, `expected_expiry_utc` persisted, while synthetic `QUOTEX:USDCAD` inline import flagged `TEST_FIXTURE` and excluded from genuine KPIs), subsequent CSV batch 2 import (`+15` bars -> `total_stored=60`, **`auto_resolved=1`**), grouped `OTC` & instrument accuracy telemetry, `WAITING_FOR_GENUINE_QUOTEX_DATA` evolution stop (`< 160` bars), and `RiskEngine` `QUOTEX_EXECUTION_QUARANTINED`.

## 5. Exact Missing Genuine Inputs Required From Operator

Because Quotex provides no official public live API and no genuine user-exported Quotex history exists on disk yet, genuine operational prediction/learning requires the user to import CSV or JSON OHLC exports via the **Quotex Workspace → Import CSV / JSON...** button:
- **Minimum for Prediction (`BUY`/`SELL`/`HOLD`):** `>= 20` (preferably `>= 30`) closed OHLC candles per target Quotex symbol and timeframe (`1m`, `5m`, `15m`, `30m`, `1h`).
- **Minimum for Outcome Learning & Isolated Evolution:** Subsequent closed Quotex candles covering `expected_expiry_utc` for live outcome resolution, and `>= 160` closed genuine bars per `OTC` or `NON_OTC` track for isolated model training.
