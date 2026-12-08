# JARVIS × DualMind — Phase 2 Architecture and Implementation Plan

**Document Status:** Planning Complete — Awaiting User Authorization (Zero Phase 2 Code Implemented)  
**Target Workspaces:**
- **JARVIS Desktop:** `D:\ant` (`safe-release-baseline` @ `283f1f43d5c71fa989405c48420c46fafe6ab359`)
- **DualMind AI Desktop:** `D:\DualMind`
- **Excluded Scope:** `D:\jweb` (JARVIS LIVE — strictly excluded, uninspected, untouched, and zero connections permitted)

**Baseline Reference:** `D:\ant\JARVIS_DUALMIND_PHASE1_REPORT.md`  
**Planning Date:** 2026-11-11

---

## 1. Current Architecture and Verified Baseline

### 1.1 Phase 1 Verified Foundation
Phase 1 (`JARVIS_DUALMIND_PHASE1_REPORT.md`) established the read-only local integration boundary between JARVIS (`D:\ant`) and DualMind (`D:\DualMind`) with **28** created/modified code and test files (`19` in `D:\ant`, `9` in `D:\DualMind`) and **0** references to `D:\jweb`:

| Subsystem | Verified Baseline State | Evidence / Key Modules |
|---|---|---|
| **JARVIS Core Settings** | Bridge disabled by default (`ENABLE_LOCAL_BRIDGE=False`), loopback host (`127.0.0.1`), auth required (`BRIDGE_REQUIRE_AUTH=True`), timeout `8.0s`, cap `1 MiB`, `60 RPM`, `ENABLE_LIVE_TRADING=False`, `ENABLE_MODEL_AUTO_PROMOTION=False` | `D:\ant\core\config.py:41-52`, `92-95` |
| **Bridge Transport & Security** | Standalone read-only FastAPI app (`create_bridge_app`) and router (`/api/v1/bridge`) with 5 `GET`-only routes (`/health`, `/universe/search`, `/market-state/{symbol:path}`, `/signals/evaluate`, `/forecast/{symbol:path}`), OpenAPI/docs disabled (`404`), Host allowlist + loopback check, SHA-256 token digests in Windows Credential Manager/DPAPI, `jvb_*` log redaction | `D:\ant\bridge\router.py:16-212`, `D:\ant\bridge\security.py`, `D:\ant\bridge\server.py`, `D:\ant\core\logging.py` |
| **Bridge DTOs & Facade** | Strict Pydantic v2 `extra="forbid"` schemas (`BRIDGE_SCHEMA_VERSION = "1.0.0"`), synchronous analytical service facade (`JarvisBridgeService`) invoking `UniverseService.sync_universe(persist_log=False)`, preserving `STALE`, `DISCONNECTED`, `UNAVAILABLE`, and `QUARANTINED` states verbatim | `D:\ant\bridge\schemas.py:10-204`, `D:\ant\bridge\service.py:92-360` |
| **Thread & Qt Boundary** | `SymbolResolver._lock` (`RLock`), shared `UniverseService._universe_lock`, `MarketStateService._lock`, `_CRYPTO_CACHE_LOCK`, `@_synchronized_state`, `_PIPELINE_CACHE_LOCK`; proven non-blocking under 100 concurrent HTTP requests + live Qt event loop | `D:\ant\core\symbol_resolver.py:21`, `D:\ant\core\universe.py`, `D:\ant\data\market_state.py:134-166`, `D:\ant\signals\fusion.py` |
| **DualMind Baseline** | Local-first Zero-Spend defaults (`execution_mode='local_only'`, `zero_spend_mode=True`, `allow_openai_cloud=False`, `allow_gemini_cloud=False`), `jarvis_bridge.enabled=False`, OS keyring token storage (`jarvis_bridge_token`), `JarvisBridgeClient` (`1 MiB` cap, HTTP loopback only, `follow_redirects=False`), `SessionManager.check_jarvis_bridge_connection()`, `SettingsScreen` test button | `D:\DualMind\app\config.py`, `D:\DualMind\integrations\jarvis_client.py:1-60`, `D:\DualMind\integrations\jarvis_schemas.py:10-242`, `D:\DualMind\app\session_manager.py:550-644`, `D:\DualMind\ui\screens\settings_screen.py` |
| **Production Data & DB Integrity** | **18/18** exact SHA-256 matches across production ledgers (`pending_predictions.jsonl` `1,022,989,725 B`, `prediction_outcomes.jsonl` `71,164,286 B`, `learning_audit_ledger.jsonl` `25,206,963 B`, `universe_sync_log.jsonl` `526,926 B`, `dualmind.db` `159,744 B`), live `dualmind.db` at `schema_migrations` version `2` (`local_first_v2`, 0 user rows), `D:\ant\data\bridge` absent | `D:\ant\JARVIS_DUALMIND_PHASE1_REPORT.md:118-147` |
| **Phase 1 Test Suite Baseline** | DualMind: `test_jarvis_bridge_client.py` **9/9 PASS**, `-m "not integration"` **93/93 PASS**; JARVIS: `test_bridge_phase1.py` **18/18 PASS**, mixed core suite **71/72 PASS** (1 failure due to NSE Diwali-Balipratipada holiday `2026-11-10` returning `DATA_STALE`) | `D:\ant\JARVIS_DUALMIND_PHASE1_REPORT.md:201-219` |

### 1.2 Architectural Data Flow (Phase 1 End State)
```
[External Market Feeds]                  [D:\ant Local Analytics]                 [D:\DualMind Desktop]
Groww/Moneycontrol (NSE/BSE)  ──┐
Kraken/TV/ECB (Forex)         ──┼─> MarketStateService ─> fusion/forecast ──> JarvisBridgeService (GET-only, OFF by default)
Coinbase/Kraken (Crypto)      ──┘                                                    │ (Loopback HTTP + Bearer Token)
                                                                                     ▼
                                                                             JarvisBridgeClient ──> SettingsScreen ("Test Connection" only)
                                                                             (Not yet wired into NewDiscussion / Orchestrator / DB)
```

---

## 2. Existing Defects and Unresolved Limitations

All defects below were directly observed in the current `D:\ant` and `D:\DualMind` codebases.

### 2.1 Exchange Calendar & Session Classification Defects
1. **Complete Absence of Holiday & Special-Session Calendars (`core/instrument.py:43-83`, `core/symbol_resolver.py:52-95`, `desktop/service_controller.py:803-916`):**
   - `TradingSession.is_open()` only inspects `weekday()` (`[0, 1, 2, 3, 4]`) and `HH:MM` wall clock bounds.
   - Neither `SymbolResolver` nor `DesktopServiceController.get_market_session_status()` models NSE/BSE statutory holidays, Muhurat trading, special weekend trading days (e.g., Union Budget Day), or unexpected exchange/circuit-breaker halts.
   - **Direct Impact Observed in Phase 1:** On `2026-11-10` (Diwali-Balipratipada exchange holiday), NSE/BSE reported `session_open=True` during `09:15–15:30 IST`, causing genuine `2026-11-09` closing quotes (`~64,760s` old) to trip `DATA_STALE` across **6** existing test suites (`test_all_instrument_classes_live_evaluation`, `test_market_feed_provides_genuine_price_and_preserves_provenance`, `test_desktop_startup_and_23_point_validation`, `test_market_scan_and_prediction_do_not_mutate_production_ledger`, `test_desktop_window_launch_and_worker_execution`, `test_live_data_developing_day_and_prediction_across_nse_bse_quotex`).
2. **Holiday `PRE-MARKET` False Positive (`data/market_state.py:235-240`):**
   - `MarketStateService.classify_data_freshness()` returns `DataFreshnessStatus.PRE_MARKET` whenever `weekday() in (0..4)` and `09:00 <= time < 09:15 IST`, regardless of whether the date is an exchange holiday or unexpected closure and without verifying any observation timestamp.
3. **Closed-Session Masking of Stale / Corrupted Quotes (`data/market_state.py:242-245`, `318-321`, `nse.py:263-264`, `bse.py:165-166`, `forex.py:293`):**
   - `derive_feed_state()` and NSE/BSE/Forex ingestion providers short-circuit `if not session_open: return FeedState.CACHED` / `DataSourceState.CACHED`, without checking whether the stored quote is an authentic most-recent session close vs multi-day stale/missing data. Conversely, `classify_data_freshness()` lines `269-270` collapse open-market stale quotes (`age_sec > stale_threshold_seconds`) into `DataFreshnessStatus.CACHED` because `DataFreshnessStatus` (`lines 55-66`) defines `FEED_STALLED` but omits an explicit `STALE` member, diverging from `FeedState.STALE` (`core/events.py:53`).
4. **Forex Market Clock Hardcoded to Weekday Window (`core/symbol_resolver.py:72-79`, `TradingSession.is_open`):**
   - `TradingSession(start_time="17:00", end_time="17:00", trading_days=[0..4])` handles `start_t <= end_t` with `17:00 <= cur_t <= 17:00` literally returning `True` ONLY at `17:00:xx` on Mon–Fri (requiring reliance on `ForexRegistry.is_market_open()` instead of `TradingSession`), creating inconsistent calendar behavior between `SymbolResolver.get_session()` and `ForexRegistry`.

### 2.2 Dynamic Instrument Universe & Quotex Quarantine Defects
5. **Hardcoded Crypto Asset Tables & 3-Coin Ceiling (`core/symbol_resolver.py:151-218`, `data/market_state.py:1207, 1292, 1369`):**
   - `SymbolResolver.initialize_defaults()` hardcodes 67 crypto tuples inline rather than refreshing from exchange product catalogs (`Coinbase /products`, `Kraken /AssetPairs`, `Binance /exchangeInfo`) into a verified cache.
   - `MarketStateService` hardcodes `pair_map = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}` (lines `1207`, `1369`) and `cg_map = {"BTC-USD": "bitcoin", "ETH-USD": "ethereum", "SOL-USD": "solana"}` (`line 1292`), defaulting unknown CoinGecko lookups silently to `"bitcoin"`! Any non-BTC/ETH/SOL crypto symbol fails slug resolution or risks wrong CoinGecko reference mapping.
6. **Hardcoded Corporate Rename Table & Missing Cache Checksum/TTL Governance (`core/symbol_resolver.py:25-50`, `core/universe.py`):**
   - `_historical_symbol_map` is static in code (`23` entries). Universe CSVs/JSONs (`nse_instruments.csv`, `bse_instruments.csv`, `india_isin_sector_master.json`, `nse_equity_l.csv`) have no recorded SHA-256 manifest, TTL expiry timestamp, incremental delta check, or atomic `.tmp` + `os.replace` refresh coordinator.
7. **Incomplete Quotex Fail-Closed Defaults (`core/universe.py:126-135`, `signals/scanner.py:132-139`, `desktop/service_controller.py:577-583, 1344-1370`):**
   - `QuotexInstrumentRecord.live_data_available` defaults to `True` (`core/universe.py:126`) and `trading_availability` defaults to `"AVAILABLE_AUTHORIZED_FEED"`.
   - `MarketScannerService._build_dynamic_exchange_tickers()` still branches on `rec.live_data_available` to pull `FX_IDC:*` / `COINBASE:*` proxies for Quotex queries (`signals/scanner.py:132-139`).
   - `DesktopServiceController` falls back to `"live_data_available": True` (`line 582`) and formats UI badges as `"PROXY (FX OTC INTERBANK)"` / `"PROXY (CRYPTO SPOT UNDERLYING)"` (`lines 1344-1369`), leaking proxy semantics into the Quotex workspace despite `PROVIDER_CAPABILITY_MATRIX` (`data/ingestion/capability_matrix.py:133-137`) explicitly declaring Quotex `DATA_UNAVAILABLE`.

### 2.3 Live-Data Reliability, Provider Bugs & Candle Integrity Defects
8. **Silent `NameError` in Moneycontrol Secondary NSE/BSE Feeds (`data/ingestion/nse.py:325`, `data/ingestion/bse.py:229`):**
   - Both files compute `ist_offset = timedelta(hours=5, minutes=30)` inside `try...except Exception: pass`, but `timedelta` is not imported (`from datetime import UTC, datetime` only in both files — wait: `nse.py`/`bse.py` fail with `NameError` on `timedelta`, discarding valid Moneycontrol timestamps silently!).
9. **WebSocket Provider Crash (`data/ingestion/kraken.py:157, 162`, `data/ingestion/binance.py:170`):**
   - Both streaming providers call `self.update_freshness()`, which does not exist on `MarketDataProvider` (the base method is `self.touch_event()`), raising `AttributeError` on every heartbeat/tick and forcing perpetual reconnect loops.
10. **Receive-Time Masquerading as Exchange Event-Time (`nse.py:292`, `bse.py:194`, `forex.py:309-311`, `signals/scanner.py:470-472`):**
    - `NSEDataProvider`, `BSEDataProvider` (when `lastTradeTime` is missing), `ForexDataProvider` (Kraken public FX `Ticker` omits server timestamp, so lines `309-311` stamp `now_dt`), and `MarketScannerService._parse_tv_row` (`lines 470-472`) populate `"timestamp"` and `"exchange_timestamp"` with local `now` while setting `DataSourceState.LIVE_VERIFIED`, violating event-time vs receive-time provenance separation.
11. **TradingView Scanner Telemetry Fabrications (`signals/scanner.py`):**
    - `SCAN_COLUMNS` (`lines 87-106`) does **not** request `"update_mode"` or `"time"` from TradingView; `_parse_tv_row` hardcodes `"data_age_seconds": 0.1` and `"is_stale": False` (`lines 515-516`) plus heuristic `"rvol_20": 1.35` (`line 511`).
    - When evaluating states from `MarketStateService` (`lines 576-592`), `scan_market` fabricates `"rsi_14": 55.0/45.0`, `"adx_14": 22.0`, `"plus_di_14": 24.0/16.0`, `"macd_hist": 0.1/-0.1`, `"ema_20": open_p`, and `"ema_50": open_p`.
    - When state candle history has `< 5` bars (`lines 693-699`), it synthesizes a fake 5-candle series `[ema_50, ema_20, open, (open+price)/2, price]`.
    - Line `679` passes unsupported field `data_is_stale=True` to Pydantic model `ScannedOpportunity` (`extra="forbid"` or ignored mismatch risk depending on model config, triggering validation failures on stale rows when `include_no_trade=True`).
12. **Forex Provider Fragmentation & Stale Cache Silos (`forex/providers/manager.py:110-112`, `data/ingestion/clean_forex_provider.py:37`):**
    - `ForexProviderManager.get_live_quote()` returns stale `_quote_cache[symbol][1]` on fetch failure without invalidating `is_live` or stamping cached age.
    - `CleanForexDataProvider` (`clean_forex_provider.py`) enforces clean ECB/intraday separation but is locked to `{"EURUSD", "EURCHF"}` and isolated from `ForexProviderManager` and `MarketStateService`.
13. **Synthetic Flat Bars & Broken Daily Candle Aggregation (`data/market_state.py:861, 874, 888, 1637-1645`):**
    - Lines `1637-1645` fabricate an artificial zero-volume flat candle (`open=high=low=close=p_now, volume=0.0`) whenever a new wall-clock minute bucket begins during open hours.
    - Lines `861, 874` build `rolling_candles_1d` via fixed `75`-bar positional chunks of `5m` candles rather than grouping by exchange trading date in the instrument's calendar timezone, producing misaligned multi-day bars after partial/holiday sessions. Line `888` mutates historical close of the tip bar without tracking forming-bar completion (`is_closed`).
14. **Masked Status & Wrong Market Clock in Desktop/Fusion Outputs (`signals/fusion.py:1532`, `desktop/service_controller.py:1185-1187`):**
    - `run_live_intelligence_pipeline()` always returns top-level `"status": "OK"` (`line 1532`) even when `decision.status` is `"DATA_STALE"`, `"MARKET_CLOSED"`, or `"UNAVAILABLE"`.
    - `DesktopServiceController` line `1185` queries `"NSE"` session clock whenever scanning non-Indian markets (`FOREX`, `CRYPTO`, `QUOTEX`), marking a Sunday/after-hours Crypto scan with NSE closed provenance (`"CACHED / REFERENCE"`).

### 2.4 JARVIS–DualMind Integration Gaps
15. **Bridge Not Wired into DualMind Discussion, Prompt, Orchestration, or Storage Paths (`D:\DualMind`):**
    - Phase 1 only connected `SettingsScreen` -> `SessionManager.check_jarvis_bridge_connection()`.
    - `NewDiscussionScreen` (`ui/screens/new_discussion_screen.py`), `LiveCollaborationScreen` (`ui/screens/live_collaboration_screen.py`), `TaskRouter` (`intelligence/task_router.py`), `PromptBuilder` (`intelligence/prompt_builder.py`), `DebateOrchestrator` (`intelligence/orchestrator.py`), and `DualMindRepository` (`database/repository.py`) have no market-intelligence context fetcher, prompt injection schema, critique audit trail, or bridge failure watchdog.
16. **Missing Bridge Endpoints for Phase 2 DualMind Workflows (`D:\ant\bridge\router.py`):**
    - No read-only bridge endpoints currently expose exchange session/holiday status (`/calendar/status`), ranked scanner opportunities with rejection attribution (`/scanner/opportunities`), or champion/calibration/learning status summary (`/learning/summary`).
17. **DualMind Database Version Skew (`D:\DualMind\data\dualmind.db` vs `database/migrations.py:576-582`):**
    - Inspected live `dualmind.db` is at schema version `2` (`local_first_v2`), whereas `migrations.py` already defines `v3`, `v4`, and `v5`. Any new Phase 2 integration tables must become additive `v6` and tolerate sequential `v2 -> v3 -> v4 -> v5 -> v6` upgrade on first launch with zero data loss.
18. **Dependency Declaration Drift in DualMind (`D:\DualMind\requirements.txt` vs `integrations/jarvis_client.py:12`):**
    - `jarvis_client.py` imports `httpx2 as httpx`, which is installed in `D:\DualMind\.venv` (`httpx2`), yet omitted from `D:\DualMind\requirements.txt` (`lines 1-11`).
19. **Small-Context Local Ollama Execution Constraint (`D:\DualMind\ui\screens\settings_screen.py:162-196`):**
    - DualMind targets 8 GB RAM / 4 GB VRAM hardware (`qwen3:4b`, `gemma3:4b`, `sequential_execution=True`, `unload_between_models=True`, default `num_ctx=4096`). Unbounded JSON payloads from JARVIS (e.g., 240 candles + 68 features) would exhaust local `num_ctx` and fail structured synthesis.

### 2.5 Prediction Intelligence, Calibration & Governance Defects
20. **Uncalibrated Probabilities & Simplex Violations (`signals/fusion.py:678`, `signals/forecast.py:208-219, 245-253`):**
    - `fusion.py` explicitly stamps `probability_calibration_status = "UNCALIBRATED_COMPOSITE_SCORE"`.
    - `forecast.py` lines `208-210` incorporate ML `ml_prob_up` using `p_down = (p_down * 0.55) + ((1.0 - ml_prob_up) * 0.45)` — ignoring 3-class `P(neutral)` (`class 1`) and conflating `P(flat) + P(down)` with `P(down)`.
    - `forecast.py` lines `217-219` clamp `p_up`, `p_down` (`[0.05, 0.90]`) and then `p_flat = max(0.05, min(0.60, 1.0 - p_up - p_down))`, violating `p_up + p_down + p_flat == 1.0` whenever `p_up + p_down < 0.40` or `> 0.95`.
    - `forecast.py` lines `245-253` synthesize `target_hit_probability = min(0.88, p_up * 1.1)` and `stop_hit_probability = max(0.12, p_down * 0.9)` via linear ad-hoc multipliers without empirical barrier calibration.
21. **Feature Schema Mismatch & Fake Champion Seed (`models/ml_classifier.py:94-97`, `signals/scanner.py:716-727`, `learning/controller.py:369-395`):**
    - `LightGBMPredictor` defaults to 10 hardcoded features (`models/ml_classifier.py:94-97`), `MarketScannerService` manually builds that 10-feature dataframe (`signals/scanner.py:716-727`), while `FeaturePipeline` / `controller.py` / `service_controller.py:2056` reference `23`/`68` features.
    - When no `v1.0.0` champion exists on disk, `ContinuousLearningController._ensure_champion_loaded()` (`learning/controller.py:369-395`) trains a synthetic 10-row `LightGBMPredictor` on dummy constants and serves it under `active_champion_model` without flagging `is_synthetic_seed=True` / `UNFITTED_BASELINE`.
22. **Governance Bypass via `force=True` (`learning/controller.py:1318-1320`):**
    - Line `1318` checks `if qualifies and not (getattr(self, "auto_promote", False) or force):`, allowing a caller passing `force=True` to mutate `active_champion_id` even when `Settings.ENABLE_MODEL_AUTO_PROMOTION=False` (`POL-GOV-2026-001`) and without a verified human-approval record.
23. **Hardcoded Placeholder UI Evaluation Telemetry (`desktop/service_controller.py:2060-2119`):**
    - When live champion/candidate telemetry objects are absent or incomplete, `get_learning_dashboard_summary()` injects static fake metrics (`accuracy: 0.582`, `sharpe: 1.45`, `max_drawdown: 8.5`, `brier_score: 0.21`, `log_loss: 0.72`, `folds_evaluated: 5`, `coverage_pct: 98.4`, `max_drawdown_pct: 7.2`, `profit_factor: 1.85`, hardcoded `Candidate balanced accuracy (30.90%) below 95% acceptance target`).

---

## 3. Proposed Architecture (Six Planning Areas)

### 3.1 Area 1 — Institutional Exchange Calendar (`core/exchange_calendar.py`)
Design an authoritative, immutable calendar engine queried identically by `SymbolResolver`, `NSEDataProvider`, `BSEDataProvider`, `ForexDataProvider`, `MarketStateService`, `MarketScannerService`, `DesktopServiceController`, and the DualMind Bridge:

- **Exchange Schedule Model (`ExchangeCalendarService` + JSON Schedule Data `data/calendars/exchange_calendars_v1.json`):**
  - **NSE & BSE (Asia/Kolkata, IST):**
    - `PRE_OPEN_ORDER_COLLECTION`: `09:00:00–09:08:00 IST` (random close in last 60s represented cleanly as pre-open state)
    - `PRE_OPEN_MATCHING`: `09:08:00–09:15:00 IST`
    - `CONTINUOUS`: `09:15:00–15:30:00 IST` (order entry & matching; strictly `session_open=True`)
    - `CLOSING_POST_MARKET`: `15:30:00–16:00:00 IST` (post-close / closing price session; `session_open=False`)
    - **Statutory Holiday Table (Year-partitioned 2025–2027+):** Full weekday holiday calendar (NSE Equity + BSE Equity overrides where distinct), checked **before** `PRE_MARKET` or `CONTINUOUS` checks so holidays return `is_holiday=True`, `holiday_name`, `session_phase="HOLIDAY"`, `session_open=False`, and `is_pre_market=False`.
    - **Special Trading Sessions:** Explicit whitelist table supporting weekend/off-hours sessions (e.g., Diwali Muhurat Trading windows like `18:00–19:00 IST`, Saturday Union Budget special sessions) overriding standard weekend closure cleanly with `special_session_name` and exact start/end UTC timestamps.
    - **Unexpected Closures / Trading Halts:** Runtime override registry (`HaltOverride(market, symbol_or_all, start_utc, end_utc, reason, source)`) for market-wide circuit breakers (`10%/15%/20%`), technical exchange halts, or unplanned closures, immediately setting `session_open=False`, `session_phase="HALTED"`, and blocking `LIVE` transitions.
  - **FOREX (24/5 Interbank):** Exact UTC rollover evaluation matching `ForexRegistry` (`Sun 22:00 UTC` / `17:00 America/New_York` DST-aware through `Fri 17:00 America/New_York`), plus major settlement/liquidity holiday flags (Dec 25 Christmas, Jan 1 New Year).
  - **CRYPTO (24/7):** Continuous `CONTINUOUS` session (`session_open=True`), subject only to venue-level maintenance/connectivity halts.
  - **QUOTEX:** Always `session_phase="UNAVAILABLE"`, `session_open=False` unless an explicitly verified direct platform API adapter is registered and enabled.
- **Session-Aware Freshness Invariant:**
  - **Never** mark an old quote as `LIVE` simply because a market is closed.
  - When `session_open=False`:
    - If `0 <= age_vs_last_session_close <= close_grace_window` and timestamp matches last scheduled session close day and `price > 0` -> classify as `MARKET_CLOSED` (with `previous_session_close_timestamp` & `FeedState.CACHED` / `DataSourceState.CACHED`), explicitly showing "Last verified close".
    - If `age` precedes the last completed trading session close (e.g., 5 days old) or originates from an offline archive -> classify as `HISTORICAL` / `STALE`, surfacing an explicit staleness warning rather than posing as today's close.

### 3.2 Area 2 — Dynamic Instrument Universe & Fail-Closed Quotex Quarantine
Upgrade `core/universe.py`, `core/symbol_resolver.py`, and universe storage without hardcoded symbol lists:

- **Provider-Backed Discovery & Refresh Pipeline:**
  - **NSE & BSE:** Primary automated sync from official exchange security master feeds / verified local mirror + `india_isin_sector_master.json`, indexing canonical `ISIN`, NSE symbol, BSE 6-digit scrip code, series (`EQ`, `BE`, `SM`, `ETF`, `INDEX`), lot/tick size, and active/suspended/delisted status. Preserve historical corporate rename table in data JSON (`data/universe/corporate_actions_renames.json`) rather than code-only constants.
  - **Forex:** Driven solely by `ForexRegistry` + verified provider pair intersection (Kraken `/0/public/AssetPairs`, TradingView `FX_IDC`, ECB daily reference) with explicit per-pair capability tags (`intraday_capable`, `reference_only`).
  - **Crypto:** Replace the hardcoded 67-tuple list in `core/symbol_resolver.py:151-218` and the **3-coin map** in `data/market_state.py:1207, 1292, 1369` with a dynamic `CryptoUniverseCatalog` synced from Coinbase Exchange (`/products`), Kraken (`/0/public/AssetPairs`), and Binance (`/api/v3/exchangeInfo`) public catalogs into `data/universe/crypto_instruments.json`. Map CoinGecko IDs via catalog metadata or exact `/coins/list` cached mapping (returning `None` instead of defaulting unknown coins to `"bitcoin"`!).
- **Integrity, Caching, TTL & Atomic Updates:**
  - Store universe manifest metadata (`data/universe/universe_manifest.json`) with per-dataset `fetched_at_utc`, `ttl_seconds` (default `86400s` equities, `21600s` crypto), `sha256`, `record_count`, and `source_url`.
  - Write updates atomically (`temp_file -> fsync -> os.replace`) only after non-empty schema validation passes; on upstream network failure or checksum/schema corruption, fail safe to last known good cache with `universe_stale=True` telemetry.
  - Keep compact delta logging in `universe_sync_log.jsonl` (record changes only on manual/TTL refresh, never on module import or read-only bridge queries, preserving `PYTEST_CURRENT_TEST` + `JARVIS_UNIVERSE_SYNC_LOG_PATH` isolation).
- **Quotex Quarantine Closure (`core/universe.py`, `signals/scanner.py`, `desktop/service_controller.py`):**
  - Change `QuotexInstrumentRecord.live_data_available: bool = False` and `trading_availability: str = "QUARANTINED_NO_DIRECT_FEED"`.
  - Remove proxy ticker substitution in `MarketScannerService._build_dynamic_exchange_tickers()` (`signals/scanner.py:132-139`) and `"PROXY (...)"` labels in `DesktopServiceController` (`lines 1344-1369`); replace with fail-closed `QUOTEX_LIVE_DATA_UNAVAILABLE` status across resolver, scanner, fusion, bridge, and desktop UI.

### 3.3 Area 3 — Live-Data Reliability & Unified Freshness State Machine
Unify ingestion contracts, timestamp provenance, candle aggregation, and multi-observation gating:

```
Raw Feed Observation
  ├── Corrupt/NaN/<=0/Bid>Ask/FutureSkew>15s ──────────────────> INVALID (FeedState.ERROR)
  ├── Market == QUOTEX or Provider Missing ───────────────────> UNAVAILABLE (FeedState.UNAVAILABLE)
  ├── Socket/REST Transport Failed ───────────────────────────> DISCONNECTED (FeedState.DISCONNECTED)
  ├── Exchange Calendar: Pre-Open Window ─────────────────────> PRE-MARKET (No trading signal; FeedState.DELAYED/CACHED)
  ├── Exchange Calendar: Holiday / Weekend / Halt / Closed ───> MARKET CLOSED (last close) or HISTORICAL (multi-session old)
  ├── Exchange Calendar: OPEN
  │     ├── No exchange event_timestamp (receive-clock only) ─> DELAYED / REFERENCE_ONLY (Never LIVE_VERIFIED)
  │     ├── Source is Archive / Bhavcopy / ECB Daily ─────────> HISTORICAL / DELAYED
  │     ├── Consecutive unchanged cycles >= N in liquid hrs ──> FEED_STALLED (FeedState.STALE)
  │     ├── event_age > threshold (open market) ──────────────> STALE (FeedState.STALE, DataFreshnessStatus.STALE)
  │     └── Advancing event_timestamp across >=2 obs (or ────> LIVE (FeedState.LIVE, DataSourceState.LIVE_VERIFIED)
  │         verified cross-provider delta within tolerance)
```

- **Unified State Enum Synchronization:**
  - Add `STALE = "STALE"` to `DataFreshnessStatus` (`data/market_state.py:55-66`) so open-market stale quotes are never mislabeled `CACHED` (`line 270`), establishing a strict 1-to-1 invariant mapping between `(FeedState, DataSourceState, DataFreshnessStatus)` verified by a central state transition function `resolve_provenance_states(...)`.
- **Event-Time vs Receive-Time Enforcement:**
  - Add `timestamp_source: Literal["EXCHANGE_EVENT", "PROVIDER_SERVER", "RECEIVE_CLOCK_NO_EVENT_TIME", "SYNTHESIZED_NONE"]` to `InstrumentMarketState`, `NormalizedQuoteEvent`, `RawMarketEvent` metadata, and `BridgeProvenance`.
  - **Mandatory Rule:** Whenever a feed omits an exchange event timestamp (e.g., Kraken REST FX `Ticker`, Moneycontrol fallback without `lastupd`, TradingView row without `"time"`), record `provider_event_timestamp = None`, `timestamp_source = "RECEIVE_CLOCK_NO_EVENT_TIME"`, and **cap** `source_state` at `DataSourceState.REFERENCE_ONLY` (`is_live_verified = False`).
- **Multi-Observation Live Verification:**
  - Track rolling per-symbol observation sequence `(obs_count, distinct_event_timestamps, cross_provider_price_delta_pct)` before granting `is_live_verified=True` (with explicit exception allowing instant verification only on streaming authenticated/sequence-numbered WebSocket trade/tick events with valid exchange timestamps; polled REST feeds require >=2 polls or cross-provider agreement unless single-shot diagnostic mode is explicitly flagged).
- **Direct Bug Remediations in Ingestion & State Engine:**
  - `data/ingestion/nse.py` & `data/ingestion/bse.py`: Import `timedelta`; fix Moneycontrol IST->UTC timestamp conversion; use `ExchangeCalendarService` in `is_market_open()`.
  - `data/ingestion/kraken.py` & `data/ingestion/binance.py`: Replace invalid `self.update_freshness()` calls with `self.touch_event()` and record `event_timestamp` from Kraken trade tuple element `[2]` / Binance `E` (event time) & `T` (trade time).
  - `signals/scanner.py`: Add `"update_mode"`, `"time"` to `SCAN_COLUMNS`; replace hardcoded `0.1s`/`False` staleness & `now` event timestamps; eliminate synthetic 5-candle / fake RSI / ADX fallbacks (`NO_CANDLE_HISTORY` -> `NO_TRADE` with insufficient-data attribution); fix `data_is_stale` invalid kwarg at `line 679`.
  - `forex/providers/manager.py` & `data/ingestion/clean_forex_provider.py`: Add explicit `max_stale_fallback=False` / mark cached quotes `is_live=False, source_state="CACHED"` if stale fallback used for UI display only; unify `CleanForexDataProvider` validation invariants across all `ForexRegistry` pairs (retaining separate ECB `1d` vs intraday `5m` streams).
  - `data/market_state.py`: Remove synthetic 0-volume flat candle insertion (`lines 1637-1645`); replace fixed `75`-bar daily chunking (`lines 861, 874`) with calendar-date grouping in instrument exchange TZ; mark incomplete tip candle explicitly with `is_closed=False` instead of overwriting closed bars.
  - `signals/fusion.py:1532` & `desktop/service_controller.py:1185`: Align top-level pipeline `"status"` with `decision.status` (`DATA_STALE`, `MARKET_CLOSED`, `QUARANTINED`, `UNAVAILABLE`, `OK`); query `ExchangeCalendarService` for the actual target market (`FOREX`, `CRYPTO`, `NSE`, `BSE`, `QUOTEX`) rather than defaulting non-India markets to `"NSE"`.

### 3.4 Area 4 — JARVIS × DualMind Bridge & Critique Architecture

```
+------------------------------------------+        Loopback HTTP 127.0.0.1:8765         +------------------------------------------+
|            D:\ant (JARVIS)               |        Bearer Token + Read-Only GETs         |          D:\DualMind (DualMind)          |
|                                          |  <=========================================> |                                          |
| bridge/router.py (v1.1.0, GET-only)      |  GET /health                                 | integrations/jarvis_client.py            |
|  - /health                               |  GET /universe/search                        |   + JarvisBridgeWatchdog (backoff)       |
|  - /universe/search                      |  GET /market-state/{sym}                     | intelligence/jarvis_context.py           |
|  - /market-state/{sym}                   |  GET /signals/evaluate                       |   + JarvisContextAssembler (<1200 tok)   |
|  - /signals/evaluate                     |  GET /forecast/{sym}                         |   + sanitize_untrusted_text()            |
|  - /forecast/{sym}                       |  GET /calendar/status              [NEW]     | intelligence/prompt_builder.py           |
|  - /calendar/status               [NEW]  |  GET /scanner/opportunities        [NEW]     |   + Market Signal Critique Template      |
|  - /scanner/opportunities         [NEW]  |  GET /learning/summary             [NEW]     | database/migrations.py (v6 additive)     |
|  - /learning/summary              [NEW]  |                                              |   - jarvis_context_snapshots             |
|                                          |  STRICTLY ZERO WRITES TO:                    |   - signal_critique_audits               |
|  Production Ledgers & Learning State     |  - pending_predictions.jsonl (1.02 GB)       | ui/screens/new_discussion_screen.py      |
|  (Read-only inspection only)             |  - paper_trading/*, learning_audit/*         |   + "Attach JARVIS Signal Context" panel |
+------------------------------------------+                                              +------------------------------------------+
```

- **Additive Read-Only Bridge Contracts (`BRIDGE_SCHEMA_VERSION = "1.1.0"`):**
  - Keep `1.x` major prefix (`D:\DualMind\integrations\jarvis_schemas.py` `_SUPPORTED_MAJOR_PREFIX = "1."`) and add optional fields with safe defaults or version-gated endpoints so Phase 1 clients remain unbroken while Phase 2 strict `extra="forbid"` mirror schemas synchronize atomically across both repos.
  - **Extended `BridgeProvenance` Fields:** Add `session_phase: str`, `timestamp_source: str`, `calendar_reason: str | None`, `feature_schema_version: str | None`.
  - **Three New Read-Only `GET` Endpoints (protected by `BRIDGE_REQUIRE_AUTH`, loopback Host allowlist, `1 MiB` byte cap, `8s` timeout, `60 RPM` rate limit, Zero-Spend/no-side-effect invariant):**
    1. `GET /api/v1/bridge/calendar/status?market=NSE` (`calendar:read` / `market:read`): Returns active session phase, `session_open`, holiday/special session/halt metadata, next open UTC/local.
    2. `GET /api/v1/bridge/scanner/opportunities?market=...&limit=10` (`signals:read`): Returns bounded top ranked opportunities + `no_trade_summary` + data quality/calibration status (capped strictly `limit <= 25` to protect `1 MiB` limit and Ollama token budgets).
    3. `GET /api/v1/bridge/learning/summary` (`learning:read` or `signals:read` — see Section 10 authorization item): Reads champion ID, calibration status, honest OOS metrics (without loading `1.02 GB` `pending_predictions.jsonl`; reads lightweight `learning_controller_state.json` / in-memory summary).
- **DualMind Context Assembly & Small-Model Budget Management:**
  - New `D:\DualMind\intelligence\jarvis_context.py`:
    - `JarvisContextAssembler`: Fetches `calendar/status`, `market-state`, `signals/evaluate`, and `forecast` concurrently (bounded `limit_candles=20`, summary OHLCV stats instead of raw candle arrays), verifies `safety.read_only_mode=True`, propagates provenance badges (`LIVE_VERIFIED`, `MARKET_CLOSED`, `DATA_STALE`, `QUOTEX_QUARANTINED`), and renders a compact deterministic brief (`<= 1,000` estimated tokens, respecting `effective_prompt_budget()` for `num_ctx=4096` local Ollama).
    - Passes all string fields (`reasons`, `human_reasons`, `name`, `calendar_reason`) through `sanitize_untrusted_text()` (`D:\DualMind\intelligence\prompt_builder.py:23-29`) and wraps in explicit `<JARVIS_TELEMETRY_DATA>` XML boundary tags to prevent prompt injection from external ticker/news strings.
- **DualMind Market Critique Workflow & UI:**
  - `NewDiscussionScreen`: Optional **"JARVIS Market Context (Read-Only)"** collapsible bar (hidden/inactive when `jarvis_bridge.enabled=False`), allowing the user to search/select a symbol (`NSE:TCS`, `CRYPTO:BTC-USD`, `FOREX:EURUSD`), preview real-time freshness/provenance badge + calendar state, and launch a structured **Market & Signal Critique** discussion where **Primary Analyst (`qwen3:4b`)** stress-tests the signal thesis & risk-reward and **Independent Critic (`gemma3:4b`)** hunts stale-data flags, regime contradictions, uncalibrated probabilities, and invalidation scenarios.
  - **Degraded Offline Mode & Watchdog:** `JarvisBridgeWatchdog` monitors consecutive timeouts/connection failures and gracefully degrades DualMind UI status to `BRIDGE_OFFLINE` without blocking the Qt UI loop or stalling non-JARVIS local discussions.
  - **DualMind Persistence (`v6` Additive Migration):** Add `jarvis_context_snapshots` (storing anonymized provenance, snapshot hash, symbol, freshness, action, confidence — zero secrets) and `signal_critique_audits` (linking `session_id` to DualMind critique verdict: `AGREE | CAUTION | DISSENT | INSUFFICIENT_DATA`) inside `dualmind.db` only.

### 3.5 Area 5 — Prediction Intelligence, Probability Calibration & Governance
Upgrade analytical trustworthiness without altering historical production records or enabling auto-trading:

- **Post-Hoc Probability Calibration (`learning/calibration.py`):**
  - Implement a dedicated calibrator wrapper (`MultiClassProbabilityCalibrator`) supporting chronological out-of-sample **Temperature Scaling** (default for small OOS N >= 50) and **Isotonic Regression + Dirichlet/Renormalization** (N >= 300) fit strictly on an isolated post-training OOS calibration split (`train -> calibration -> test`, zero lookahead).
  - Track empirical `ECE` (Expected Calibration Error), `MCE`, and 3-class `Brier Score`; persist calibrator artifact alongside `model.joblib` in `models/registry.py`.
  - Honest status propagation across `fusion.py`, `forecast.py`, `service_controller.py`, and `BridgeProvenance.probability_calibration_status`:
    - `CALIBRATED_ISOTONIC` / `CALIBRATED_TEMPERATURE` (only when calibrator artifact verified on OOS fold)
    - `RAW_UNRECALIBRATED` (when fitted ML model lacks OOS calibrator)
    - `UNFITTED_BASELINE` / `HEURISTIC_COMPOSITE` (when falling back to unweighted rules or un-trained baseline)
- **Coherent Multi-Factor 3-Class Forecast Math (`signals/forecast.py`):**
  - Replace lines `208-219` with true 3-class probability pooling (`[P_sell, P_flat, P_buy]`) where all shifts maintain non-negativity and project onto the exact probability simplex (`sum == 1.0` to `1e-9`), incorporating ML `P(sell)=probs[0]`, `P(flat)=probs[1]`, `P(buy)=probs[2]` accurately instead of `1 - ml_prob_up`.
  - Replace `min(0.88, p * 1.1)` (`lines 245, 252`) with empirical barrier-hit lookup from ATR-normalized historical outcomes or honest analytical proxy labeled `hit_probability_basis="BARRIER_ANALYTICAL_UNVERIFIED"` / `"EMPIRICAL_OOS"`.
- **Feature Contract Unification & Elimination of Fake Champion Seed:**
  - Define canonical `MODEL_FEATURE_SCHEMA_VERSION = "v2_68f"` / minimal core subset `FEATURE_COLUMNS_CORE` shared across `FeaturePipeline`, `models/ml_classifier.py`, `signals/scanner.py`, `learning/trainer.py`, and `learning/controller.py` so inference never silently degrades due to column mismatches.
  - Stop training a dummy 10-row synthetic `LightGBMPredictor` as an active champion (`learning/controller.py:369-395`). If no verified artifact exists in `models_store`, return `None` / explicit `UnfittedBaselineStatus` (`model_quality="NO_TRAINED_CHAMPION_RULE_FALLBACK"`) and abstain or mark ML component `UNAVAILABLE` transparently.
- **Governance & UI Truthfulness (`learning/controller.py:1318`, `desktop/service_controller.py:2060-2119`):**
  - Enforce `POL-GOV-2026-001` strictly: When `Settings.ENABLE_MODEL_AUTO_PROMOTION=False`, `controller.run_cycle(force=True)` **cannot** bypass governance gates unless `human_approved=True` with an explicit operator identifier (`approved_by != "AutomatedGovernanceEngine"`) and audit event logged to `learning_audit_ledger.jsonl`.
  - Strip all hardcoded fallback numbers (`0.582`, `1.45`, `8.5`, `98.4`, static rejection reason text) in `desktop/service_controller.py:2060-2119`, returning `None` / `"UNAVAILABLE"` with explicit `"No evaluated model run recorded"` explanations when absent.

### 3.6 Area 6 — Testing & Acceptance Framework
Adopt an objective 4-state verdict rubric across every Phase 2 suite:

| Verdict | Definition |
|---|---|
| **`PASS`** | Deterministic assertion succeeded on verified live or clean replay data with provenance intact and 0 production file mutations. |
| **`FAIL`** | Incorrect classification, contract breach, UI freeze, ungrounded fabrication, leakage, or hash mutation detected. |
| **`BLOCKED`** | External prerequisite unavailable at test execution time (e.g., NSE/BSE closed on weekend/holiday/after-hours; Ollama model not pulled; Bridge disabled by policy). **Never re-interpreted as `PASS` or weakened.** |
| **`NOT TESTED`** | Test explicitly omitted or not yet executed in scope. |

- **New Verification Suites:**
  1. **Exchange Calendar & Session Freshness Tests:** Parameterized boundary checks (`08:59`, `09:00`, `09:08`, `09:15`, `15:30`, `15:40`, `16:00` IST; weekends; statutory holiday like `2026-11-10`; Muhurat special session; emergency circuit halt; Forex Sun/Fri rollover; Crypto 24/7). Verify old quotes during closed sessions NEVER return `LIVE`, and weekday holidays NEVER return `PRE-MARKET`.
  2. **Replay vs Live Separation:** Convert hardware-independent logic tests to deterministic recorded exchange replay fixtures so `test_dynamic_universe_and_scanner` / fusion tests run reproducibly 24/7, while tagging live network probes under `@pytest.mark.live_market` that explicitly report `BLOCKED_MARKET_CLOSED` via `ExchangeCalendarService` outside trading hours instead of failing/faking live status.
  3. **Live-Data Reliability & Ingestion Tests:** Moneycontrol `timedelta` IST->UTC parsing, Kraken/Binance `touch_event()` WebSocket parsing, TV scanner `update_mode`/`time`, receive-time vs exchange event-time separation (`is_live_verified=False` when event-time absent), 0-volume synthetic candle rejection, session-date `1d` aggregation, Quotex fail-closed verification across all modules.
  4. **Prediction Calibration & Governance Tests:** Probability simplex `sum == 1.0`, chronological OOS calibration ECE improvement & leakage check, `force=True` rejection when `ENABLE_MODEL_AUTO_PROMOTION=False` without `human_approved=True`, UI zero-placeholder check.
  5. **Bridge v1.1 + DualMind E2E & Resource Tests:** DualMind `v2 -> v3 -> v4 -> v5 -> v6` disposable DB migration check on a copy of live `v2` schema, `JarvisContextAssembler` token budget `< 1200`, XML/prompt-injection fuzzing, offline/degraded watchdog recovery, 100-request Bridge concurrency under Qt, **18/18** production ledger/DB SHA-256 invariance proof.

---

## 4. Exact Files and Modules Expected to Change

### 4.1 `D:\ant` — Files to Create (7)
| File Path | Purpose |
|---|---|
| `D:\ant\core\exchange_calendar.py` | Authoritative `ExchangeCalendarService` (NSE/BSE holidays, pre-open/continuous/post-market phases, special sessions, halts, Forex 24/5, Crypto 24/7, Quotex unavailable). |
| `D:\ant\data\calendars\exchange_calendars_v1.json` | Versioned exchange holiday, special-session, and settlement schedule dataset with metadata/checksum. |
| `D:\ant\data\universe\corporate_actions_renames.json` | Data-driven historical corporate symbol rename catalog replacing hardcoded `_historical_symbol_map`. |
| `D:\ant\learning\calibration.py` | `MultiClassProbabilityCalibrator` (Temperature Scaling / Isotonic) + OOS ECE/Brier diagnostics + leakage checks. |
| `D:\ant\tests\test_exchange_calendar_phase2.py` | Comprehensive session, holiday, special session, halt, and closed-quote freshness tests. |
| `D:\ant\tests\test_calibration_and_governance_phase2.py` | Simplex, OOS calibration, unfitted baseline, governance `force` block, and UI honesty tests. |
| `D:\ant\tests\test_bridge_phase2.py` | Read-only `/calendar/status`, `/scanner/opportunities`, `/learning/summary`, byte caps, provenance & schema `1.1.0` contract tests. |

### 4.2 `D:\ant` — Files to Modify (24)
| File Path | Specific Planned Changes |
|---|---|
| `D:\ant\core\config.py` | Add Phase 2 calendar path, universe refresh TTL (`UNIVERSE_REFRESH_TTL_SECONDS`), and optional `BRIDGE_ENABLE_EXTENDED_READ_ENDPOINTS` / calibration config flags while preserving all safe defaults (`False`). |
| `D:\ant\core\instrument.py` | Delegate `TradingSession.is_open()` cleanly or add DST/overnight rollover fix (`Sun–Fri` Forex bug) and align session metadata with `ExchangeCalendarService`. |
| `D:\ant\core\symbol_resolver.py` | Delegate session queries to `ExchangeCalendarService`, replace hardcoded `crypto_pairs` / `_historical_symbol_map` with dynamic JSON/catalog loader. |
| `D:\ant\core\universe.py` | Add manifest SHA-256/TTL refresh manager, dynamic `CryptoUniverseCatalog` sync, atomic writes, and fix `QuotexInstrumentRecord.live_data_available: bool = False` (strict quarantine). |
| `D:\ant\data\ingestion\capability_matrix.py` | Add explicit `supports_exchange_event_timestamp`, `supports_holiday_calendar`, and `default_timestamp_source` fields to `ProviderCapability`. |
| `D:\ant\data\ingestion\nse.py` | Import `timedelta`; fix Moneycontrol IST offset bug; integrate `ExchangeCalendarService`; enforce event-time vs receive-time provenance cleanly. |
| `D:\ant\data\ingestion\bse.py` | Import `timedelta`; fix Moneycontrol IST offset bug; integrate `ExchangeCalendarService`; enforce BSE-only provenance cleanly. |
| `D:\ant\data\ingestion\forex.py` | Fix Kraken FX REST timestamp attribution (`timestamp_source="RECEIVE_CLOCK_NO_EVENT_TIME"` / `event_timestamp=None`); wire `ExchangeCalendarService`. |
| `D:\ant\data\ingestion\kraken.py` | Fix `self.update_freshness()` -> `self.touch_event()` crash; extract real Kraken trade event timestamps. |
| `D:\ant\data\ingestion\binance.py` | Fix `self.update_freshness()` -> `self.touch_event()` crash; extract Binance `E`/`T` event timestamps. |
| `D:\ant\data\ingestion\clean_forex_provider.py` | Generalize pair support via `ForexRegistry` instead of 2-pair cap while preserving strict ECB daily vs 5m separation. |
| `D:\ant\forex\providers\manager.py` | Fix stale `_quote_cache` fallback masking (`mark stale / fail-closed`) and integrate clean validation rules. |
| `D:\ant\data\market_state.py` | Add `DataFreshnessStatus.STALE`, fix holiday `PRE_MARKET` false positive, integrate dynamic crypto map (remove 3-coin limit), implement `resolve_provenance_states()`, remove synthetic 0-vol bar insertion (`1637-1645`), fix session-date `1d` aggregation & `is_closed` tip tracking, enforce multi-observation verification. |
| `D:\ant\signals\scanner.py` | Add `update_mode`/`time` to `SCAN_COLUMNS`; remove fabricated timestamps, `0.1s` age, fake RSI/ADX, and 5-bar synthetic candles; remove Quotex FX/Crypto proxy paths; fix `data_is_stale` kwarg (`line 679`); unify model feature vector. |
| `D:\ant\signals\forecast.py` | Fix 3-class `[P(sell), P(flat), P(buy)]` ML pooling & simplex normalization (`sum==1.0`); replace linear target-hit heuristic with calibrated/marked basis. |
| `D:\ant\signals\fusion.py` | Align top-level `"status"` (`line 1532`) with `decision.status`; attach calibrator metadata & structured explanation drivers. |
| `D:\ant\models\ml_classifier.py` | Align canonical feature schema across `FeaturePipeline`, scanner, trainer, and classifier defaults. |
| `D:\ant\models\registry.py` | Save/load companion OOS calibrator artifact & calibration metadata atomically, quarantining schema-mismatched legacy models. |
| `D:\ant\learning\controller.py` | Remove fake 10-row seed (`369-395`), integrate OOS calibrator fitting, close `force` auto-promote bypass (`line 1318`) unless verified `human_approved=True`. |
| `D:\ant\desktop\service_controller.py` | Use `ExchangeCalendarService` for target market clock (`line 1185`); remove Quotex `"PROXY (...)"` labels & `live_data_available=True` fallback (`582, 1344-1370`); replace fake placeholder evaluation metrics (`2060-2119`) with genuine `None`/`UNAVAILABLE`. |
| `D:\ant\bridge\schemas.py` | Update `BRIDGE_SCHEMA_VERSION` (`"1.1.0"`), extend `BridgeProvenance`, add response DTOs for calendar, scanner, and learning summary. |
| `D:\ant\bridge\service.py` | Implement read-only `get_calendar_status()`, `get_scanner_opportunities()`, and lightweight `get_learning_summary()` (never touching 1.02 GB ledger). |
| `D:\ant\bridge\router.py` | Expose read-only `GET` `/calendar/status`, `/scanner/opportunities`, and `/learning/summary` with scope, timeout, and 1 MiB byte-cap guards. |
| `D:\ant\tests\conftest.py` | Isolate new `exchange_calendar` / `universe_manifest` paths in temp test dir; provide session-aware replay fixtures cleanly without weakening assertions (plus gated updates to the 6 closed-market live-NSE tests if authorized in Section 10). |

### 4.3 `D:\DualMind` — Files to Create (4)
| File Path | Purpose |
|---|---|
| `D:\DualMind\intelligence\jarvis_context.py` | `JarvisContextAssembler` (concurrent bounded fetches, token-budget compaction `<1200` tokens, provenance validation, `sanitize_untrusted_text()`, XML `<JARVIS_TELEMETRY_DATA>` framing). |
| `D:\DualMind\integrations\bridge_watchdog.py` | Lightweight read-only bridge health & retry/degraded-state tracker protecting Qt UI responsiveness. |
| `D:\DualMind\ui\widgets\jarvis_context_panel.py` | Reusable UI widget in New Discussion / Live Collaboration showing instrument search, live/stale/closed/quarantined badges, calendar phase, and "Attach Context" control. |
| `D:\DualMind\tests\test_jarvis_phase2_integration.py` | End-to-end DualMind × JARVIS Phase 2 tests: `v2 -> v6` migration on disposable copy, prompt injection resistance, 1,200-token cap under `num_ctx=4096`, degraded offline fallback, sequential 1-model critique, read-only ledger preservation. |

### 4.4 `D:\DualMind` — Files to Modify (11)
| File Path | Specific Planned Changes |
|---|---|
| `D:\DualMind\requirements.txt` | Explicitly declare `httpx2>=2.16.0` (resolving existing packaging omission). |
| `D:\DualMind\integrations\jarvis_schemas.py` | Mirror JARVIS `BRIDGE_SCHEMA_VERSION = "1.1.0"` additive DTOs (`JarvisCalendarStatusResponse`, `JarvisScannerResponse`, `JarvisLearningSummaryResponse`, extended `JarvisProvenance` optional fields). |
| `D:\DualMind\integrations\jarvis_client.py` | Add bounded async methods: `get_calendar_status()`, `get_scanner_opportunities()`, `get_learning_summary()` reusing loopback + `1 MiB` + non-redirect + token-scrubbing controls. |
| `D:\DualMind\database\migrations.py` | Add additive `v6` migration (`jarvis_bridge_critique_v6`) creating `jarvis_context_snapshots` and `signal_critique_audits` tables with FK/index integrity, safely bridging live `v2 -> v3 -> v4 -> v5 -> v6`. |
| `D:\DualMind\database\repository.py` | Add transactional CRUD methods to persist/load `jarvis_context_snapshots` and `signal_critique_audits` (never storing tokens or secrets). |
| `D:\DualMind\intelligence\prompt_builder.py` | Extend `_DELIM_ESCAPE_RE` for `<JARVIS_TELEMETRY_DATA>` breakout escaping and inject compact sanitized JARVIS market context blocks when attached to a session. |
| `D:\DualMind\intelligence\orchestrator.py` | Record `jarvis_context_snapshot_id` and structured `signal_critique_audit` (`AGREE | CAUTION | DISSENT | INSUFFICIENT_DATA`) on synthesis completion while honoring Zero-Spend & `unload_between_models`. |
| `D:\DualMind\app\session_manager.py` | Helper APIs for fetching/validating attached JARVIS instrument snapshot via `JarvisContextAssembler`, graceful offline degradation, and Markdown export inclusion. |
| `D:\DualMind\ui\screens\new_discussion_screen.py` | Embed `JarvisContextPanel` (active only when Bridge enabled in Settings) to attach verified market/signal context and launch Market & Signal Critique sessions. |
| `D:\DualMind\ui\screens\live_collaboration_screen.py` | Display read-only provenance/freshness/session badge and live bridge watchdog status during active critiques. |
| `D:\DualMind\scripts\dualmind.spec` | Add `intelligence.jarvis_context`, `integrations.bridge_watchdog`, and `ui.widgets.jarvis_context_panel` to PyInstaller `hiddenimports`. |

---

## 5. Dependencies and Migration Risks

### 5.1 Environment & Library Dependencies
- **`D:\ant\.venv`:** Standard library `zoneinfo` (ensure `tzdata` present on Windows for `America/New_York` DST and `Asia/Kolkata`), existing `pydantic>=2`, `fastapi`, `uvicorn`, `httpx`, `lightgbm`, `scikit-learn` (verify exact installed `scikit-learn` `IsotonicRegression` availability in `D:\ant\.venv` before implementing `learning/calibration.py`), `numpy`, `pandas`, `PySide6`.
- **`D:\DualMind\.venv`:** Reconcile `requirements.txt` missing `httpx2` dependency (`httpx2==2.16.0` verified imported by `jarvis_client.py` & `ollama_adapter.py`). Keep PySide6 / `aiosqlite` / `keyring` unchanged; verify local Ollama (`qwen3:4b`, `gemma3:4b`) behavior via mocked provider tests + optional hardware smoke run without requiring internet downloads.

### 5.2 Migration & Data Compatibility Risks
| Risk | Impact | Mitigation |
|---|---|---|
| **`dualmind.db` `v2 -> v6` Multi-Step Upgrade** | Production `dualmind.db` (`159,744 B`) sits at `v2`, skipping `v3`–`v5` DDL since creation. A failing intermediate step could lock or partially migrate the user DB. | Create timestamped pre-migration SQLite backup (`.backup` API) before first Phase 2 boot; test `v2 -> v3 -> v4 -> v5 -> v6` directly on a disposable clone of `D:\DualMind\data\dualmind.db`; wrap every version step in explicit transaction + `PRAGMA foreign_key_check`. |
| **Bridge Schema `1.0.0 -> 1.1.0` with `extra="forbid"`** | Phase 1 Pydantic DTOs on both JARVIS and DualMind enforce `extra="forbid"`. Adding fields on JARVIS before DualMind updates breaks `JarvisBridgeClient` validation. | Deploy coordinated schema bump cleanly OR make Phase 2 endpoint fields additive on new endpoints (`/calendar/status`, `/scanner/opportunities`, `/learning/summary`) + synchronize `D:\ant\bridge\schemas.py` & `D:\DualMind\integrations\jarvis_schemas.py` together in Sub-phase `2E` with version-skew unit tests. |
| **Model Artifact Schema Drift (`10` vs `23/68` features)** | Existing candidate directories in `D:\ant\models_store\lgbm_candidate_*` were fit on earlier feature schemas. | Inspect `model.metadata.feature_names` on load (`models/registry.py`); reject/quarantine shape-mismatched artifacts cleanly into `SCHEMA_MISMATCH_INACTIVE` instead of indexing errors or fake fallbacks. |
| **Static Universe Cache Corruption on Interrupted Sync** | Partial write could corrupt `india_isin_sector_master.json` or `crypto_instruments.json`. | Always write to temp file, verify JSON parse + min record threshold + SHA-256, then `os.replace()` atomically. |

---

## 6. Implementation Order and Dependencies

Execute strictly in six dependency-ordered sub-phases, committing verification evidence after each gate before starting the next:

```mermaid
flowchart LR
    P2A["2A: Exchange Calendar<br/>(NSE/BSE/FX/Crypto/Quotex)"] --> P2B["2B: Live-Data Fixes<br/>& Freshness State Machine"]
    P2A --> P2C["2C: Dynamic Universe<br/>& Quotex Hardening"]
    P2B --> P2D["2D: Calibration, Forecast<br/>Math & Governance Fixes"]
    P2C --> P2D
    P2B --> P2E["2E: Bridge v1.1 & DualMind<br/>Context/Critique Integration"]
    P2D --> P2E
    P2E --> P2F["2F: Full Acceptance Gate,<br/>SHA-256 & Resource Tests"]
```

1. **Sub-phase `2A` — Exchange Calendar Foundation:**
   - Implement `core/exchange_calendar.py` + `data/calendars/exchange_calendars_v1.json`.
   - Wire into `TradingSession`, `SymbolResolver`, `NSEDataProvider`, `BSEDataProvider`, `ForexDataProvider`, `DesktopServiceController`.
   - Gate: `test_exchange_calendar_phase2.py` 100% PASS (pre-open, open, post-market, weekend, `2026-11-10` Diwali holiday, Muhurat special session, unexpected halt, Forex rollover).
2. **Sub-phase `2B` — Live-Data Reliability & Unified Freshness State Machine:**
   - Fix `nse.py`/`bse.py` `timedelta` `NameError`, `kraken.py`/`binance.py` `touch_event()`, TV scanner `SCAN_COLUMNS` + no synthetic 5-bar/RSI fabrications + `data_is_stale` fix, `ForexProviderManager` stale fallback, `market_state.py` 0-vol bar removal + session-date `1d` aggregation + `DataFreshnessStatus.STALE` + event-time vs receive-time + multi-observation confirmation, `fusion.py` top-level `status` alignment.
   - Gate: Live-data reliability unit & replay tests PASS; Quotex fails closed everywhere.
3. **Sub-phase `2C` — Dynamic Instrument Universe & Quotex Quarantine:**
   - Implement JSON/provider-backed crypto catalog (removing 67-tuple list and 3-coin limit), externalized corporate renames JSON, SHA-256 + TTL manifest refresh with atomic `os.replace`, `QuotexInstrumentRecord.live_data_available=False`, remove `PROXY` UI badges.
   - Gate: Dynamic discovery, ISIN cross-listing, offline cache resilience, and Quotex quarantine tests PASS.
4. **Sub-phase `2D` — Prediction Intelligence, Calibration & Governance Hardening:**
   - Implement `learning/calibration.py` + `models/registry.py` calibrator persistence, coherent 3-class simplex in `signals/forecast.py`, feature contract alignment, eliminate 10-row synthetic seed (`controller.py:369-395`), enforce human gate on `force=True` (`controller.py:1318`), replace UI fake placeholders (`service_controller.py:2060-2119`) with `None`/`UNAVAILABLE`.
   - Gate: `test_calibration_and_governance_phase2.py` + existing `test_learning_system.py` + `test_paper_trading_system.py` PASS with zero ledger mutation.
5. **Sub-phase `2E` — Bridge `1.1.0` Read-Only Extensions & DualMind Critique Workflow:**
   - Add `/calendar/status`, `/scanner/opportunities`, `/learning/summary` + updated `BridgeProvenance`; mirror in DualMind `jarvis_schemas.py` & `jarvis_client.py`; implement `DualMind` `v6` migration, `JarvisContextAssembler`, `BridgeWatchdog`, `JarvisContextPanel`, `NewDiscussionScreen`/`Orchestrator` critique wiring, and `requirements.txt` fix.
   - Gate: Cross-app subprocess E2E + `v2 -> v6` disposable DB upgrade + prompt injection + `<1200`-token budget tests PASS.
6. **Sub-phase `2F` — Full Acceptance, Concurrency & Production Preservation Gate:**
   - Execute full JARVIS & DualMind suites, 100-req Qt/Bridge concurrency test, DualMind 4 GB VRAM memory-budget simulation, static `D:\jweb` zero-reference AST/content scan, and **BEFORE/AFTER SHA-256** verification on all 18+ protected files.

---

## 7. Test and Acceptance Criteria for Every Sub-Phase

| Sub-Phase | Mandatory Test Suite(s) | Quantitative Acceptance Criteria |
|---|---|---|
| **`2A` Calendar** | `pytest tests/test_exchange_calendar_phase2.py` | 100% pass across 12+ boundary timestamps (holidays return `is_open=False`, `is_pre_market=False`, `session_phase="HOLIDAY"`; Muhurat special session `is_open=True`; halted session `is_open=False`, `session_phase="HALTED"`; closed old quotes never classified `LIVE`). |
| **`2B` Reliability** | `pytest tests/test_market_data_provenance.py tests/test_stale_detection.py` + Phase 2 replay suite | 0 `NameError`/`AttributeError` in NSE/BSE/Kraken/Binance providers; `timestamp_source == "RECEIVE_CLOCK_NO_EVENT_TIME"` forces `is_live_verified=False`; `len(candles)` shows 0 fabricated 0-vol rollover bars; `1d` bars align with exchange calendar dates; top-level `fusion["status"] == decision.status`. |
| **`2C` Universe** | `pytest tests/test_quotex_pipeline.py tests/test_dynamic_universe_and_scanner.py tests/test_instrument_loading_lifecycle.py` | 0 Quotex instruments report `live_data_available=True` or `PROXY` UI labels; non-BTC/ETH/SOL crypto pairs resolve natively via catalog without defaulting to Bitcoin; `universe_sync_log.jsonl` byte-identical after import + bridge + test runs. |
| **`2D` Intelligence** | `pytest tests/test_calibration_and_governance_phase2.py tests/test_learning_system.py` | `abs((prob_up + prob_down + prob_flat) - 1.0) < 1e-6` across all ML + rule combinations; OOS calibrator fit zero train-test overlap; `controller.run_cycle(force=True)` raises/blocks promotion when `auto_promote=False` and `human_approved=False`; UI learning summary contains 0 hardcoded metrics when unrun. |
| **`2E` Integration** | `D:\DualMind\.venv\Scripts\pytest.exe tests/test_jarvis_bridge_client.py tests/test_jarvis_phase2_integration.py` + `D:\ant` `test_bridge_phase2.py` | Disposable copy of `D:\DualMind\data\dualmind.db` upgrades cleanly `v2 -> v6` with `PRAGMA foreign_key_check == []`; bridge rejects `POST/PUT/DELETE` (`405`), >`1 MiB` (`413`), unauthenticated (`401`); DualMind assembled context <=`1,200` tokens; offline bridge triggers `BRIDGE_OFFLINE` cleanly without crashing discussion; `ENABLE_LOCAL_BRIDGE=False` & `jarvis_bridge.enabled=False` & `zero_spend_mode=True` preserved by default. |
| **`2F` Full Gate** | Full regression matrix (`D:\ant` + `D:\DualMind`) | **0** `FAIL` verdicts across offline/replay/security/isolation suites; live-market checks outside market hours explicitly tagged `BLOCKED` (never falsified); **18/18** exact BEFORE/AFTER SHA-256 matches on production ledgers/DBs; `0` hits for `jweb` across all changed files; Qt main loop max tick gap `< 250ms` under 100 concurrent bridge calls. |

---

## 8. Rollback and Production-Data Protection Strategy

1. **Pre-Implementation Snapshots (Before Any Phase 2 Edit):**
   - Record `git status` and `git diff` (do **not** commit, reset, stash, or discard existing baseline edits).
   - Snapshot all source files targeted for modification into `D:\ant\backups\phase2_pre_edit_<timestamp>\` and `D:\DualMind\backups\phase2_pre_edit_<timestamp>\` (excluding the `1.02 GB` `pending_predictions.jsonl` and large binary stores to avoid disk exhaustion).
   - Snapshot `D:\DualMind\data\dualmind.db` (`159,744 B`) via `sqlite3` `.backup` into `D:\DualMind\backups\phase2_pre_edit_<timestamp>\dualmind.db.bak`.
2. **Production File Mutation Guards:**
   - Maintain `PYTEST_CURRENT_TEST` write-guards across `core/universe.py` (`SYNC_LOG_PATH`), `learning/ledger.py`, `learning/controller.py`, `models/registry.py`, `paper_trading/`, and `forex/`.
   - Capture SHA-256 digests of all **18+** production files (`pending_predictions.jsonl`, `prediction_outcomes.jsonl`, `learning_audit_ledger.jsonl`, `universe_sync_log.jsonl`, `dualmind.db`, etc.) before and after every sub-phase test batch.
3. **Sub-Phase Rollback Protocol:**
   - Every sub-phase (`2A`–`2F`) touches bounded modules. If a sub-phase fails acceptance:
     - Restore modified `.py`/`.json` files cleanly from `phase2_pre_edit_<timestamp>\` without running `git checkout` / `git reset` against pre-existing user changes.
     - Restore `dualmind.db.bak` if any `v6` migration anomaly occurs.
     - Re-verify `test_bridge_phase1.py` (`18/18 PASS`) and `test_jarvis_bridge_client.py` (`9/9 PASS`) before proceeding.

---

## 9. Estimated Complexity and Major Technical Risks

| Workstream | Complexity | Estimated Scope | Principal Technical Risk |
|---|---|---|---|
| **2A. Exchange Calendar** | Medium | 1 new module + JSON + 5 callers | Maintaining accurate future NSE/BSE holidays & unexpected Muhurat/Budget exceptions without stale static drift; timezone/DST handling on Windows Python (`tzdata`). |
| **2B. Live-Data Reliability** | High | 8+ ingestion/state/scanner files | Subtle behavior shifts in existing unit tests that previously relied on `session_open=True` or permissive scanner candle synthesis; must keep all signal quality gates fail-closed. |
| **2C. Dynamic Universe** | Medium–High | Universe JSON/loaders + Quotex audit | External exchange catalog API rate limits/schema changes on Coinbase/Kraken/Binance/NSE; ensuring atomic fallback when offline. |
| **2D. Calibration & Governance** | High | 5 ML/learning/fusion/UI modules | Limited clean OOS sample volume (`LEARNING_MIN_OOS_SAMPLES=15`) can make Isotonic Regression overfit—must fall back cleanly to Temperature Scaling or honest `UNFITTED_BASELINE`/`RAW_UNRECALIBRATED` when sample count `< threshold`. |
| **2E. Bridge v1.1 & DualMind** | Medium–High | 4 JARVIS files + 15 DualMind files (`v6` SQLite) | `4 GB VRAM / 8 GB RAM` local Ollama (`num_ctx=4096`) truncation or structured JSON schema failures if JARVIS market narratives exceed ~1,200 tokens. |
| **2F. Acceptance Gate** | Medium | Replay fixtures + SHA-256 + Qt/concurrency | Running live-exchange integration assertions on holidays/weekends requires disciplined `BLOCKED_MARKET_CLOSED` verdict reporting vs deterministic replay suites. |

---

## 10. Explicit Items Requiring User Authorization

No Phase 2 code will be modified until explicit authorization is provided on these specific decisions and scope gates:

1. **Master Authorization to Begin Phase 2 Implementation:** Approval to start executing Sub-phases `2A -> 2F` inside `D:\ant` and `D:\DualMind` per Section 6 (maintaining absolute `D:\jweb` exclusion).
2. **DualMind Database Schema Upgrade (`v2 -> v3 -> v4 -> v5 -> v6`):** Live `D:\DualMind\data\dualmind.db` (`159,744 B`) currently sits at schema `v2`. Authorize backing up and upgrading it additively through existing `v3–v5` migrations and new `v6` (`jarvis_context_snapshots`, `signal_critique_audits`) during DualMind startup / test runs (disposable DB clones only during automated tests).
3. **Bridge Schema Bump (`1.0.0 -> 1.1.0`) & New Read-Only `GET` Endpoints:** Authorize adding `/api/v1/bridge/calendar/status`, `/api/v1/bridge/scanner/opportunities`, and `/api/v1/bridge/learning/summary`, plus extending `BridgeProvenance` (`session_phase`, `timestamp_source`, `calendar_reason`) synchronized across `D:\ant` and `D:\DualMind`.
4. **Learning Read Endpoint Scope (`learning:read` vs `signals:read`):** Confirm whether `/api/v1/bridge/learning/summary` should require a dedicated `learning:read` read-only token scope (default-deny for existing `signals:read` tokens unless re-issued) or share `signals:read`.
5. **Governance Policy on `learning/controller.py:1318` (`force=True`):** Authorize closing the `force=True` bypass in `run_cycle()` so model promotion requires both gate passage and an explicit `human_approved=True` / operator approval flow whenever `ENABLE_MODEL_AUTO_PROMOTION=False`.
6. **Quotex Permanent Fail-Closed Quarantine:** Confirm keeping Quotex strictly `QUOTEX_LIVE_DATA_UNAVAILABLE` (`live_data_available=False`, zero FX/Crypto proxy substitution) unless you supply an authorized direct Quotex market-data integration specification.
7. **Exchange Holiday Schedule Governance:** Confirm whether static JSON calendar updates (`data/calendars/exchange_calendars_v1.json`) for NSE/BSE 2026–2027 holidays should be supplemented by a manual local override file / optional NSE holiday circular sync (fail-closed if unavailable).
8. **`D:\DualMind\requirements.txt` Dependency Fix:** Authorize adding explicit `httpx2>=2.16.0` entry to `D:\DualMind\requirements.txt` matching the installed `.venv` package used by `integrations/jarvis_client.py` and `ollama_adapter.py`.
9. **Closed-Market Legacy Test Refactoring Policy:** Authorize refactoring the 6 Phase 1 live-NSE tests (which currently fail on exchange holidays/closed sessions because they hard-assert `status == "OK"` / `feed_state == "LIVE"`) to cleanly assert `BLOCKED` / `MARKET_CLOSED` / `DATA_STALE` against `ExchangeCalendarService` during closed hours alongside deterministic open-market replay suites—without weakening open-market assertions.
