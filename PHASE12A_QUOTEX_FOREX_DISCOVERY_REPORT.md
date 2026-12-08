# PHASE 12A — QUOTEX + FOREX INTEGRATION: READ-ONLY DISCOVERY REPORT
## Comprehensive Architectural Audit, Provider Legitimacy & Integration Matrix

**Milestone:** Phase 12A — Quotex & Forex Read-Only Discovery  
**Execution Agent:** Antigravity  
**Date:** November 20, 2026  
**Primary Repository:** `D:\ant` (JARVIS)  
**Secondary Repository:** `D:\DualMind` (DualMind — inspected for cross-dependencies)  
**Execution Mode:** STRICT READ-ONLY INVESTIGATION (Zero source edits, zero state mutations, zero network requests to unofficial broker endpoints)  
**Status:** **DISCOVERY COMPLETE — READY FOR ARCHITECTURAL REVIEW**

---

## 1. EXECUTIVE SUMMARY AND BOUNDARIES

### 1.1 Objective
The purpose of Phase 12A is to conduct an authoritative, read-only architectural discovery of JARVIS's existing Forex and Quotex capabilities, establishing:
1. What components are genuinely implemented versus stubs, mocks, or placeholders.
2. The legitimacy and safety of all external market data interfaces.
3. How Quotex is currently modeled, whether it is safely quarantined, and whether any prohibited scraping/browser automation exists.
4. Schema compatibility between specialized Forex contracts and the institutional canonical market data pipeline.
5. The complete integration impact across the 10 core JARVIS trading intelligence subsystems.

### 1.2 Permanent Boundaries & Regulatory Guardrails
In strict compliance with directive constraints:
- **`D:\jweb` & `JARVIS LIVE`:** Permanently excluded from scope; unaccessed.
- **Execution Quarantine:** Real-money trading is strictly disabled (`ENABLE_LIVE_TRADING = False`). No broker order submission or unattended autonomous execution exists.
- **Quotex Quarantine:** Quotex is maintained in a 100% data-quarantine mode. Real-money execution or automated trade placement on Quotex is strictly prohibited and architecturally blocked.
- **No Unofficial APIs or Scraping:** No code in JARVIS relies on reverse-engineered private WebSocket endpoints, browser automation (Selenium/Playwright/Puppeteer), account password storage, or session cookie extraction.
- **Process & State Preservation:** Running background GUI instances (`pythonw.exe -m desktop.app`, PIDs 22100 & 29096) were strictly preserved without termination or disruption.

---

## 2. EXISTING FOREX ARCHITECTURE & IMPLEMENTATION STATUS

JARVIS currently possesses two parallel Forex implementations:
1. **Core Data Ingestion Layer (`data/ingestion/forex.py` & `clean_forex_provider.py`):** Integrates with the legacy `MarketDataProvider` hierarchy, `paper_trading/worker.py`, and `signals/scanner.py`.
2. **Dedicated Institutional Forex Subsystem (`forex/`):** A comprehensive 10-module ecosystem created for multi-provider routing, pip/margin risk geometry, pattern analysis, specialized paper trading, and the Desktop Forex Tab (`desktop/forex_tab.py`).

### 2.1 Provider Adapters (Implemented vs Placeholder)

| Provider Adapter | Module Location | Implementation Type | Live Quotes | Historical Candles | Status |
| :--- | :--- | :--- | :---: | :---: | :---: |
| **Kraken FX Direct** | `forex/providers/kraken_provider.py` & `data/ingestion/forex.py:274` | **GENUINE / ACTIVE** (Public REST API) | YES (Bid/Ask/Last) | YES (5m OHLC) | **VERIFIED** |
| **ECB SDMX Official** | `forex/providers/ecb_provider.py` & `data/ingestion/clean_forex_provider.py` | **GENUINE / ACTIVE** (Official ECB API & Frankfurter) | Reference Fixing | YES (Daily 1d Reference) | **VERIFIED** |
| **TradingView Scanner** | `forex/providers/tradingview_provider.py` & `data/ingestion/forex.py:324` | **GENUINE / ACTIVE** (Public Scanner API) | YES (Snapshot Quote) | NO (Summary Bar only) | **VERIFIED** |
| **OANDA v20 REST** | `forex/providers/configurable_adapters.py:85` & `research/forex_phase11/oanda_client.py` | **GENUINE / CONFIGURABLE** (Requires API Key & Account ID) | Implemented (Requires Key) | Implemented (Requires Key) | **PARTIALLY VERIFIED** (Unconfigured) |
| **AlphaVantage FX** | `forex/providers/configurable_adapters.py:165` | **GENUINE / CONFIGURABLE** (Requires API Key) | Implemented (Requires Key) | Implemented (Requires Key) | **PARTIALLY VERIFIED** (Unconfigured) |
| **Forex Memory / Disk Cache** | `forex/market_data/cache.py` & `data/ingestion/forex.py:457` | **GENUINE / LOCAL** (`data/universe/clean_fx_*.json`) | Replay Cache | YES (Offline Fallback) | **VERIFIED** |

### 2.2 Currency-Pair Universe and Symbol Resolver
- **Registry Specification:** Located in `forex/registry.py`. Fully specifies **50 currency pairs**:
  - **7 Majors:** `EURUSD`, `GBPUSD`, `USDJPY`, `USDCHF`, `AUDUSD`, `USDCAD`, `NZDUSD`.
  - **19 Minors & Crosses:** `EURGBP`, `EURJPY`, `EURCHF`, `GBPJPY`, `GBPCHF`, `EURAUD`, `EURCAD`, `EURNZD`, `GBPAUD`, `GBPCAD`, `GBPNZD`, `AUDJPY`, `CHFJPY`, `CADJPY`, `NZDJPY`, `AUDCAD`, `AUDCHF`, `AUDNZD`, `CADCHF`.
  - **24 Emerging & Exotics:** `USDINR`, `EURINR`, `GBPINR`, `JPYINR`, `USDSGD`, `USDZAR`, `USDTRY`, `EURTRY`, `USDMXN`, `EURMXN`, `USDHKD`, `USDSEK`, `EURSEK`, `USDNOK`, `EURNOK`, `NZDCAD`, `NZDCHF`, `SGDJPY`, `USDCNH`, `EURPLN`, `USDHUF`, `USDCZK`, `USDILS`, `USDKRW`.
- **Pip & Tick Geometry:**
  - JPY Pairs: Pip size = `0.01`, Tick size = `0.001`, Precision = `3` decimals.
  - Non-JPY Pairs: Pip size = `0.0001`, Tick size = `0.00001` (fractional pipette), Precision = `5` decimals.
  - INR Pairs: Pip size = `0.01`, Tick size = `0.0025`, Precision = `4` decimals.
  - HUF/KRW Pairs: Pip size = `0.01`, Tick size = `0.01`, Precision = `2` decimals.
- **Canonical Symbol Resolution:** `core/symbol_resolver.py` and `forex/registry.py` resolve raw tokens (`EURUSD`, `EUR/USD`, `FX:EURUSD`, `FX_IDC:EURUSD`) to canonical `FX:<PAIR>`.

### 2.3 Market Sessions & Timezone Handling
- **24/5 Operating Schedule:** Defined in `data/ingestion/forex.py:181` and `forex/registry.py:42`. Evaluated against Eastern Time (`America/New_York`):
  - Opens: Sunday 17:00 EST (22:00 UTC winter / 21:00 UTC summer).
  - Closes: Friday 17:00 EST.
  - Saturday: Market strictly `CLOSED`.
- **Global Interbank Centers:** Modeled in `forex/registry.py:53`:
  - Sydney: 21:00 – 06:00 UTC.
  - Tokyo: 00:00 – 09:00 UTC.
  - London: 07:00 – 16:00 UTC.
  - New York: 12:00 – 21:00 UTC.
  - Overlap tracking (London/New York overlap 12:00–16:00 UTC) is utilized for peak liquidity scoring.

### 2.4 Historical Candle Ingestion and Timeframe Aggregation
- **Strict Interval Separation:** Established in `data/ingestion/clean_forex_provider.py` and `forex/market_data/candle_engine.py`:
  - Daily Reference Rates (ECB) are strictly native `1d` observations. Downsampling daily rates into intraday bars is mathematically prohibited (`ValueError`).
  - Intraday bars are ingested natively at `5m` from Kraken FX.
  - Timeframe Aggregation (`ForexCandleEngine.aggregate_candles`): Resamples from native `5m` base bars to `15m` (factor 3), `30m` (factor 6), `1h` (factor 12), `4h` (factor 48), and `1d` (factor 288).
  - Gap Policy: Incomplete chunks or missing intervals remain explicit documented gaps; zero synthetic bar fabrication.

### 2.5 Bid/Ask Spread and Slippage Handling
- **Discrete Top-of-Book Pricing:** Standardized via `ForexQuote` (`forex/providers/base.py:46`):
  - Captures discrete `bid`, `ask`, `mid = (bid + ask) / 2.0`, raw `spread = ask - bid`, and `spread_pips`.
- **Execution Simulation:** Modeled in `forex/paper/execution.py`:
  - BUY fills at `Ask + Slippage` (default `0.2` pips).
  - SELL fills at `Bid - Slippage` (default `0.2` pips).
  - Commission: Deducts `$3.00` per standard lot per side (`$6.00` round-turn).

### 2.6 Data Freshness and Stale-Data Detection
- **Watchdog Monitoring:** `MarketDataProvider.start_watchdog()` enforces a `15.0s` staleness threshold.
- **State Classification:** `core/events.py` tags quotes with `DataSourceState`:
  - `LIVE_VERIFIED`: Real-time quote received within freshness window during active session.
  - `CACHED`: Historical observation served from disk.
  - `DELAYED`: Stream flagged with provider delay.
  - `STALE`: Silence threshold exceeded during active market hours.
  - `UNAVAILABLE`: Feed offline or rejected.

### 2.7 Forex Paper-Trading Integration
- **Virtual Margin Accounting:** Managed in `forex/paper/account.py` (`ForexVirtualAccount`):
  - Default initial capital: `$100,000 USD` (or `₹10,000,000 INR`).
  - Standard retail leverage: `30:1`.
  - Computes `Margin Used = (Lots * Contract Size * Entry Price) / Leverage`.
  - Floating Equity = `Balance + Unrealized P&L`.
  - Margin Level % = `(Equity / Margin Used) * 100`.
  - Safety Barriers: Margin Call at `100%`, Forced Liquidation / Stop-Out at `50%`.
- **Persistent State:** Logged to `data/paper_trading/forex_account_state.json` and `data/paper_trading/forex_paper_ledger.jsonl`.

### 2.8 UI and Monitoring Connections
- **Desktop Subtab:** `desktop/forex_tab.py` houses a dedicated 7-subtab GUI (`ForexEcosystemWidget`):
  - Live Watchlist with interactive session clock.
  - Technical Candlestick Charts (EMA, Bollinger Bands, RSI, MACD, Pivot Points).
  - Pair Prediction and Explainability cards.
  - Multi-pair Market Scanner with category filtering.
  - Paper Trading blotter with margin calculator.
  - Learning and accuracy governance tab.
  - Provider health monitor.

---

## 3. EXISTING QUOTEX ARCHITECTURE & IMPLEMENTATION STATUS

### 3.1 Adapter Status (`data/ingestion/quotex.py`)
- **Implementation Reality:** `QuotexMarketDataAdapter` is a **strict fail-closed stub**:
  - `is_live_data_available()` returns `False`.
  - `connect()` sets provider state to `DISCONNECTED`.
  - `fetch_live_quote_sync()` returns `None`.
  - `fetch_historical_candles_sync()` returns `[]`.
  - `fetch_multi_timeframe_candles_sync()` returns empty series `{tf: []}`.
  - `push_mock_tick_for_test()` allows isolated unit testing with explicit `"source_state": "SYNTHETIC_TEST_FIXTURE"`.

### 3.2 Legitimacy Assessment & Interface Reality
- **Zero Official API:** Quotex does **not** offer an authorized, institutional public REST or WebSocket API for external software.
- **Prohibited Methods Avoided:** The codebase was forensically audited for scraping:
  - Zero Selenium, Playwright, or Puppeteer automation.
  - Zero reverse-engineered WebSocket connections (`wss://ws2.quotex.com` or similar endpoints do not exist in the code).
  - Zero account password requests or credential harvesting.
  - Zero session cookie extraction or Cloudflare bypass mechanisms.
- **Conclusion:** The current Quotex implementation adheres strictly to ethical and regulatory boundaries by refusing to perform unauthorized scraping.

### 3.3 Instrument Mapping and Underlying Proxies (`core/universe.py`)
`QuotexInstrumentAdapter` defines 39 Quotex instruments categorized into four distinct classes:

| Quotex Category | Count | Example Symbols | Underlying Instrument | Market Data Source Classification | Live Data Status |
| :--- | :---: | :--- | :--- | :--- | :---: |
| **FX Spot Proxies** | 20 | `QUOTEX:EURUSD`, `QUOTEX:GBPUSD` | `FX:EURUSD`, `FX:GBPUSD` | `UNDERLYING_FX_SPOT_PROXY` | `DIRECT_FEED_UNAVAILABLE` |
| **FX OTC Proxies** | 12 | `QUOTEX:EURUSD_OTC`, `QUOTEX:GBPJPY_OTC` | `FX:EURUSD`, `FX:GBPJPY` | `UNDERLYING_FX_OTC_PROXY` | `DIRECT_FEED_UNAVAILABLE` |
| **Crypto Proxies** | 2 | `QUOTEX:BTCUSD_QX`, `QUOTEX:ETHUSD_QX` | `CRYPTO:BTC-USD`, `CRYPTO:ETH-USD` | `UNDERLYING_CRYPTO_SPOT_PROXY` | `DIRECT_FEED_UNAVAILABLE` |
| **Proprietary Synthetic OTC** | 5 | `QUOTEX:MSFT_OTC`, `QUOTEX:AAPL_OTC` | `SYNTHETIC_OTC:MSFT_OTC` | `UNAVAILABLE_PROPRIETARY_BROKER_RNG` | `LIVE_DATA_UNAVAILABLE` |

### 3.4 Quarantine and Accidental Execution Prevention
- **Desktop UI Badge:** Prominently displays `QUOTEX: QUARANTINED` in the top header and Monitoring tab (`desktop/main_window.py:675, 982`).
- **Service Controller Guard:** In `desktop/service_controller.py:840`, Quotex instruments return:
  ```json
  {"badge": "QUOTEX DATA UNAVAILABLE", "message": "Direct Quotex platform feed is unavailable (proxy substitution prohibited)"}
  ```
- **Prediction Pipeline Gating:** In `signals/fusion.py:789-826`, when an instrument is marked `QUOTEX` and `live_data_available=False`:
  - The pipeline immediately halts with status `QUOTEX_LIVE_DATA_UNAVAILABLE`.
  - Outputs decision `NO_TRADE` with `confidence = 0.0` and `no_trade_probability = 1.0`.
  - Zero synthetic signals or forecasts are emitted.
- **Paper Trading Rejection:** In `paper_trading/worker.py:424`, proprietary OTC assets are blocked:
  ```python
  if market == "QUOTEX" and clean_sym.endswith("_OTC"):
      status_entry["reason"] = f"QUOTEX_DATA_UNAVAILABLE: Synthetic broker OTC instrument {symbol} has no authorized feed."
  ```

---

## 4. PROVIDER AND INTERFACE LEGITIMACY ASSESSMENT

| Provider / Interface | Data Type Provided | Transport & Protocol | Authorization & Legitimacy | Credentials Required | Terms Compliance | Operational Reliability |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Kraken Public API** | Top-of-book quotes & 5m OHLC | HTTPS REST (`api.kraken.com/0/public/`) | **LEGITIMATE** (Public exchange endpoint) | None (Public) | Compliant | High (Rate limit: 1-2 req/s) |
| **ECB SDMX Official** | Daily Reference Fixing | HTTPS REST (`data-api.ecb.europa.eu`) | **LEGITIMATE** (Official central bank portal) | None (Public) | Compliant | Very High (Published daily ~16:00 CET) |
| **TradingView Scanner** | Multi-pair snapshot quote | HTTPS POST (`scanner.tradingview.com/forex/scan`) | **LEGITIMATE / PUBLIC** | None (Public) | Compliant | High (Rate limited) |
| **OANDA v20 REST** | Real-time pricing & institutional candles | HTTPS REST (`api-fxpractice.oanda.com/v3`) | **LEGITIMATE / OFFICIAL** (Licensed broker API) | API Bearer Token + Account ID | Fully Compliant | Very High (Institutional SLA) |
| **AlphaVantage FX** | Currency rates & daily candles | HTTPS REST (`alphavantage.co/query`) | **LEGITIMATE / COMMERCIAL** | API Key | Fully Compliant | Medium (Free tier: 5 req/min) |
| **Quotex Broker Feed** | Binary options payout & platform ticks | N/A (No public API) | **UNAUTHORIZED / NON-EXISTENT** | None (Account login only) | N/A | **BLOCKED / UNAVAILABLE** |

---

## 5. FILE-BY-FILE COMPONENT INVENTORY

### 5.1 Forex Subsystem Files (`D:\ant\forex\`)

| Relative File Path | Primary Responsibility | Key Classes / Functions | Verification Status |
| :--- | :--- | :--- | :---: |
| `forex/registry.py` | 50-pair currency registry, pip/tick geometry, 24/5 sessions | `ForexRegistry`, `ForexPairSpecification`, `FOREX_SESSIONS` | **VERIFIED** |
| `forex/providers/base.py` | Abstract provider interface, rate limiting, quote dataclass | `BaseForexProvider`, `ForexQuote`, `ProviderCapability` | **VERIFIED** |
| `forex/providers/manager.py` | Multi-provider orchestration, failover, discrepancy check | `ForexProviderManager` | **VERIFIED** |
| `forex/providers/kraken_provider.py` | Live quotes and 5m candles via Kraken public API | `KrakenForexProvider` | **VERIFIED** |
| `forex/providers/ecb_provider.py` | Official ECB daily reference fixing rates | `ECBSDMXProvider` | **VERIFIED** |
| `forex/providers/tradingview_provider.py` | Secondary multi-pair scanning via TradingView | `TradingViewForexScannerProvider` | **VERIFIED** |
| `forex/providers/configurable_adapters.py`| OANDA v20 and AlphaVantage configurable broker adapters | `OandaForexProvider`, `AlphaVantageForexProvider` | **VERIFIED** (Unconfigured) |
| `forex/market_data/candle_engine.py` | Multi-timeframe resampling from 5m to 15m/1h/4h/1d | `ForexCandleEngine` | **VERIFIED** |
| `forex/market_data/cache.py` | Forensic clean cache storage and retrieval | `ForexCacheManager` | **VERIFIED** |
| `forex/analysis/indicators.py` | Technical indicators: EMA, Bollinger, RSI, MACD, ATR, Pivots | `ForexTechnicalIndicators` | **VERIFIED** |
| `forex/analysis/patterns.py` | Candle pattern detection (Pin Bar, Engulfing, Inside Bar) | `ForexPatternDetector` | **VERIFIED** |
| `forex/analysis/regimes.py` | Volatility and trend regime classification | `ForexRegimeDetector`, `ForexTrendRegime` | **VERIFIED** |
| `forex/prediction/engine.py` | Probabilistic directional forecasting and trade geometry | `ForexPredictionEngine`, `ForexPredictionResult` | **VERIFIED** |
| `forex/prediction/features.py` | 20-feature normalized vector extraction | `ForexFeatureExtractor` | **VERIFIED** |
| `forex/risk/pip_calculator.py` | Account-currency-denominated pip value calculation | `ForexPipCalculator` | **VERIFIED** |
| `forex/risk/position_sizing.py` | Risk-based lot sizing (1-2% equity risk ceiling) | `ForexPositionSizer` | **VERIFIED** |
| `forex/paper/account.py` | Multi-currency virtual account and margin accounting | `ForexVirtualAccount` | **VERIFIED** |
| `forex/paper/execution.py` | Bid/ask execution, slippage, commission, MTM P&L | `ForexPaperTradingEngine`, `ForexPaperPosition` | **VERIFIED** |
| `forex/scanner/engine.py` | Ranked opportunity matrix and category filtering | `ForexScannerService` | **VERIFIED** |
| `forex/learning/lifecycle.py` | Prediction resolution, Brier score, calibration ledger | `ForexLearningLifecycle` | **VERIFIED** |
| `forex/services/background_worker.py` | Background daemon polling quotes and updating positions | `ForexBackgroundWorker` | **VERIFIED** |

### 5.2 Core Ingestion & Quotex Files (`D:\ant\data\` and `D:\ant\core\`)

| Relative File Path | Primary Responsibility | Key Classes / Functions | Verification Status |
| :--- | :--- | :--- | :---: |
| `data/ingestion/forex.py` | Legacy `MarketDataProvider` FX adapter with session check | `ForexDataProvider`, `validate_forex_candle` | **VERIFIED** |
| `data/ingestion/clean_forex_provider.py` | Clean-room isolated ingestion under POL-GOV-2026-001 | `NormalizedCandleRecord`, `validate_normalized_record` | **VERIFIED** |
| `data/ingestion/quotex.py` | Fail-closed Quotex adapter refusing data fabrication | `QuotexMarketDataAdapter` | **VERIFIED** |
| `data/contracts/forex_contract.py` | Immutable schema contract `FX-DATA-CONTRACT-v1.0.0` | `ForexCandleContractV1`, `PriceBasis` | **VERIFIED** |
| `data/canonical_market_data.py` | Institutional canonical tick and candle models | `CanonicalTick`, `CanonicalCandle`, `DataQualityFlag` | **VERIFIED** |
| `core/universe.py` | Quotex 39-instrument discovery and underlying proxy mapping | `QuotexInstrumentAdapter`, `QuotexInstrumentRecord` | **VERIFIED** |
| `core/diagnostics/quotex_audit.py` | 10-stage end-to-end Quotex diagnostic CLI | `run_quotex_pipeline_audit` | **VERIFIED** |
| `desktop/forex_tab.py` | Desktop UI 7-subtab Forex trading and analysis workspace | `ForexEcosystemWidget`, `ForexWorkerThread` | **VERIFIED** |

---

## 6. CANONICAL MARKET-DATA CONTRACT COMPATIBILITY MATRIX

A field-by-field audit was conducted comparing `data/canonical_market_data.py` (`CanonicalTick`, `CanonicalCandle`) against the specialized Forex contracts (`ForexCandleContractV1`, `ForexQuote`, and `events.Candle`):

| Contract Requirement | Canonical Model (`data/canonical_market_data.py`) | Forex Contract (`data/contracts/forex_contract.py`) | Core Event (`core/events.py`) | Compatibility Status |
| :--- | :--- | :--- | :--- | :---: |
| **Instrument Identity** | `canonical_symbol`, `symbol`, `exchange`, `asset_class` | `symbol` (e.g. "EURUSD") | `symbol` | **COMPATIBLE** |
| **Provider Attribution**| `source_provider: str`, `provenance: DataProvenance` | `provider: str`, `source_record_id: str` | `source_provider: str` | **COMPATIBLE** |
| **Top-of-Book Pricing** | `bid_price`, `ask_price`, `price` (mid/last), `spread_bps` | Discrete `bid_close`, `ask_close`, `spread` | `open`, `high`, `low`, `close` only | **PARTIALLY COMPATIBLE** (Core `Candle` lacks discrete bid/ask) |
| **OHLCV Integrity** | `open, high, low, close > 0`, `volume >= 0`, `turnover` | `open, high, low, close > 0`, `volume >= 0` | Verified via `verify_ohlc_invariants()` | **100% COMPATIBLE** |
| **Timestamps** | Microsecond `event_timestamp_utc`, `receive_timestamp_utc` | `timestamp_utc: str`, `retrieved_at_utc: str` | `timestamp: datetime`, `retrieved_at: datetime` | **COMPATIBLE** (ISO strings vs datetime objects) |
| **Native Timeframe** | `timeframe: str` ('1m', '5m', '15m', '1h', '1d') | `native_interval: str` | `timeframe: str`, `source_interval: str` | **100% COMPATIBLE** |
| **Session Phase** | `MarketSessionPhase` (`REGULAR`, `CLOSED`, `PRE_MARKET`) | Missing (Modeled in `forex/registry.py`) | Missing | **SCHEMA MISMATCH** (Forex contract lacks `session_phase`) |
| **Feed / Quality State**| `DataQualityFlag` (`PRISTINE`, `DELAYED`, `CACHED`, `STALE`) | Missing (Implicit in contract) | `DataSourceState` & `FeedState` | **SCHEMA MISMATCH** (Enum names differ between modules) |

### Key Schema Gaps Identified:
1. `events.Candle` in `core/events.py` does not store discrete `bid_close` and `ask_close` prices. In Forex, calculating spread at candle close is critical for slippage and exit modeling.
2. `ForexCandleContractV1` uses ISO 8601 strings for timestamps (`timestamp_utc`), whereas `CanonicalCandle` uses timezone-aware Python `datetime` objects.
3. Quality flags are split across three enums: `DataQualityFlag` in `canonical_market_data.py`, `DataSourceState` in `events.py`, and `PriceBasis` in `forex_contract.py`.

---

## 7. INSTRUMENT AND TIMEFRAME COVERAGE

### 7.1 Forex Coverage
- **Supported Pairs:** 50 currency pairs specified in `forex/registry.py` (Majors, Minors, Crosses, Exotics).
- **Active Live Quote Feeds:**
  - Majors (`EURUSD`, `GBPUSD`, `USDJPY`, `USDCHF`, `AUDUSD`, `USDCAD`): Ingested live via Kraken public ticker API with sub-second latency.
  - Full Universe (50 pairs): Ingested via TradingView Forex Scanner snapshot API.
- **Supported Timeframes:**
  - Native 1d Daily Reference: Supported for all EUR-based pairs via ECB SDMX.
  - Native 5m Intraday: Supported for Kraken pairs.
  - Resampled Multi-Timeframe: `15m`, `30m`, `1h`, `4h`, `1d`.

### 7.2 Quotex Coverage
- **39 Discovered Platform Instruments:**
  - 20 Forex Spot pairs.
  - 12 Forex OTC pairs.
  - 2 Crypto Spot pairs (`BTCUSD_QX`, `ETHUSD_QX`).
  - 5 Proprietary Synthetic OTC Equities (`MSFT_OTC`, `AAPL_OTC`, `INTC_OTC`, `BA_OTC`, `MCD_OTC`).
- **Live Feed Reality:**
  - `DIRECT_FEED_UNAVAILABLE`: 100% of direct Quotex platform feeds are unavailable due to absence of public APIs.
  - Underlying Proxy: In research mode, FX and Crypto underlying pairs are evaluated via Kraken/Coinbase proxies, while broker-proprietary OTC pairs are strictly rejected.

---

## 8. MISSING CAPABILITIES, Gaps, AND DEFECTS

1. **Subsystem Duplication (Architectural Debt):**  
   JARVIS currently maintains two separate Forex data pipelines: `data/ingestion/forex.py` and `forex/providers/manager.py`. `paper_trading/worker.py` uses the former, while `desktop/forex_tab.py` uses the latter. These must be unified into a single provider pipeline.
2. **Absence of Real-Time WebSocket Streaming for Forex:**  
   Forex quotes are currently fetched via HTTP REST polling (Kraken ticker or TradingView scanner) on a 1-second to 5-second interval. There is no active WebSocket connection for live tick-by-tick Forex price streaming (unlike Binance and Coinbase crypto).
3. **Quotex Feed Impossibility:**  
   Because Quotex provides no public API and its OTC instruments are generated by internal proprietary broker RNGs, direct Quotex market data cannot be legitimately ingested. Any attempt to fabricate Quotex quotes violates institutional data integrity.
4. **Cache File Fragmentation:**  
   Forex candles are cached across three disparate files:
   - `data/universe/fx_candles_cache.json` (Legacy)
   - `data/universe/clean_fx_daily_reference_cache.json` (ECB Daily)
   - `data/universe/fx_candles_5m_cache.json` (Kraken Intraday)
   These should be unified under a structured cache directory.
5. **Commercial Broker Credentials Unconfigured:**  
   While `OandaForexProvider` and `AlphaVantageForexProvider` are implemented with authentic REST client logic, they remain in `UNCONFIGURED` state because no external API keys are configured in `data/config/forex_credentials.json` or `.env`.

---

## 9. SECURITY, AUTHENTICATION & CREDENTIAL REQUIREMENTS

1. **Secure Credential Storage:**  
   - Handled via `forex/providers/configurable_adapters.py:load_forex_credentials()`.
   - Credentials (`OANDA_API_KEY`, `OANDA_ACCOUNT_ID`, `ALPHAVANTAGE_API_KEY`) are read from environment variables or `data/config/forex_credentials.json`.
   - Sensitive keys are registered with the logging scrubber (`core/logging.py`) and are never written to unencrypted logs or stdout.
2. **Loopback & Zero Remote Leakage:**  
   - All desktop IPC and bridge services bind exclusively to `127.0.0.1`.
   - No external ports are opened.
3. **Strict Quotex Boundary:**  
   - No Quotex username, password, 2FA token, or session cookie is ever requested, stored, or accepted by the platform.

---

## 10. RECOMMENDED TARGET ARCHITECTURE (UNIFICATION & REUSE)

```
                       ┌─────────────────────────────────────────────────────────┐
                       │               EXTERNAL DATA VENUES                      │
                       │  ┌──────────────┐  ┌──────────────┐  ┌───────────────┐  │
                       │  │  Kraken FX   │  │   ECB SDMX   │  │  TradingView  │  │
                       │  │ (Live Quote  │  │(Daily Macro  │  │(Multi-Pair    │  │
                       │  │  & 5m OHLC)  │  │  Reference)  │  │   Scanner)    │  │
                       │  └──────┬───────┘  └──────┬───────┘  └───────┬───────┘  │
                       └─────────┼─────────────────┼──────────────────┼──────────┘
                                 │                 │                  │
                                 ▼                 ▼                  ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                        UNIFIED FOREX INGESTION GATEWAY                                 │
│  ┌──────────────────────────────────────────────────────────────────────────────────┐  │
│  │                    ForexProviderManager (forex/providers/manager.py)              │  │
│  │   • Automatic venue failover & latency tracking                                  │  │
│  │   • Cross-venue price discrepancy detection (> 5 pips)                           │  │
│  │   • Optional OANDA v20 / AlphaVantage pluggable adapters                         │  │
│  └─────────────────────────────────────────┬────────────────────────────────────────┘  │
│                                            │                                           │
│                                            ▼                                           │
│  ┌──────────────────────────────────────────────────────────────────────────────────┐  │
│  │             Canonical Data Normalizer (data/canonical_market_data.py)             │  │
│  │   • Converts to CanonicalTick / CanonicalCandle                                  │  │
│  │   • Enforces OHLC invariants, pip rounding, UTC timestamps, & DataQualityFlag    │  │
│  └─────────────────────────────────────────┬────────────────────────────────────────┘  │
└────────────────────────────────────────────┼───────────────────────────────────────────┘
                                             │
             ┌───────────────────────────────┴───────────────────────────────┐
             │                                                               │
             ▼                                                               ▼
┌─────────────────────────┐                                     ┌─────────────────────────┐
│     FOREX WORKSPACE     │                                     │  QUOTEX QUARANTINE TAB  │
│ (desktop/forex_tab.py)  │                                     │ (desktop/main_window.py)│
│                         │                                     │                         │
│ • 50-Pair Live Quotes   │                                     │ • 39 Platform Records   │
│ • Multi-TF Resampling   │                                     │ • Underlying Proxy Map  │
│ • Margin Paper Trading  │                                     │ • Synthetic OTC Blocked │
│ • Technical Indicators  │                                     │ • Execution: DISABLED   │
│ • Model Forecasting     │                                     │ • Direct Feed: UNAVAIL  │
└─────────────────────────┘                                     └─────────────────────────┘
```

---

## 11. PHASED IMPLEMENTATION SEQUENCE & TESTING STRATEGY

### Phase 12B Implementation Plan:
1. **Stage 1 — Subsystem Unification:** Refactor `data/ingestion/forex.py` to route through `ForexProviderManager`, eliminating duplicated HTTP fetch logic while preserving backward compatibility with `MarketDataProvider`.
2. **Stage 2 — Canonical Schema Harmonization:** Add discrete `bid_close`, `ask_close`, and `spread` to `CanonicalCandle`, and harmonize `DataQualityFlag` across the codebase.
3. **Stage 3 — Formalize Quotex Underlying Proxy Pipeline:** Formalize the separation between Quotex platform contracts and underlying spot market data, ensuring that synthetic OTC equities are permanently locked in `QUOTEX_DATA_UNAVAILABLE`.
4. **Stage 4 — Live Kraken FX WebSocket Integration (Optional Enhancement):** Upgrade Kraken integration from HTTP polling to official Kraken WebSocket v2 (`wss://ws.kraken.com/v2`) for real-time sub-100ms FX tick streaming.
5. **Stage 5 — Comprehensive Test Harness:** Execute full regression across `tests/test_forex_ecosystem.py`, `tests/test_clean_forex_provider.py`, `tests/test_quotex_pipeline.py`, and `tests/test_multi_market_paper_worker.py`.

---

## 12. EXACT FILES LIKELY TO REQUIRE MODIFICATION

| File Path | Component | Rationale for Modification in Phase 12B |
| :--- | :--- | :--- |
| `data/ingestion/forex.py` | Core Data Ingestion | Replace internal HTTP requests with calls to `ForexProviderManager`, unifying the two Forex engines. |
| `data/canonical_market_data.py` | Canonical Data Contracts | Add discrete `bid_close`, `ask_close`, and `spread` fields to `CanonicalCandle`. |
| `data/contracts/forex_contract.py` | Forex Contract | Harmonize with `CanonicalCandle` and add `session_phase` attribute. |
| `paper_trading/worker.py` | Paper Trading Worker | Use unified Forex quote routing for paper fill evaluation. |
| `core/universe.py` | Universe Service | Ensure all 39 Quotex instrument definitions are synchronized with the unified proxy mapper. |
| `desktop/service_controller.py` | UI Service Layer | Route Forex requests through `ForexProviderManager` singleton. |

---

## 13. DEPENDENCIES & EXTERNAL PROVIDER REQUIREMENTS

1. **Python Dependencies:**  
   - `requests` (>= 2.31.0) and `httpx` (>= 0.27.0) for REST ingestion.
   - `pydantic` (>= 2.0) for schema contract enforcement.
   - `zoneinfo` for `America/New_York` session timezone conversions.
2. **External Network Endpoints (Outbound HTTPS only):**  
   - `api.kraken.com` (Kraken Ticker & OHLC REST API) — Public, No Auth.
   - `data-api.ecb.europa.eu` (European Central Bank SDMX API) — Public, No Auth.
   - `api.frankfurter.dev` (Frankfurter ECB Mirror) — Public, No Auth.
   - `scanner.tradingview.com` (TradingView Scanner API) — Public, No Auth.
   - `api-fxpractice.oanda.com` (OANDA v20 REST API) — Optional, Requires Bearer Token.

---

## 14. RISKS, EXCLUSIONS & APPROVAL GATES

### 14.1 Risk Assessment

| Risk Category | Risk Description | Severity | Mitigation Strategy |
| :--- | :--- | :---: | :--- |
| **Data Integrity Risk** | Using underlying interbank FX quotes as exact Quotex OTC broker quotes. | **HIGH** | Strict UI labeling: Quotex instruments must clearly display `PROXY (UNDERLYING FX)` and never claim to be direct broker quotes. |
| **Legal / Compliance Risk** | Attempting unauthorized web scraping or reverse engineering of Quotex. | **CRITICAL** | Zero scraping. Direct Quotex feeds remain strictly `UNAVAILABLE` and fail-closed. |
| **Financial Execution Risk** | Accidental order placement on live broker accounts. | **CRITICAL** | Real-money execution permanently disabled (`ENABLE_LIVE_TRADING = False`). |
| **Staleness / Latency Risk** | Public REST endpoints rate-limited during high-volatility events. | **MEDIUM** | Token-bucket rate limiting, automatic failover from Kraken to TradingView, and 15s watchdog stale flagging. |

### 14.2 Mandatory Approval Gates
Prior to commencing any code implementation in Phase 12B:
- [ ] **Gate 1:** User approval of this Phase 12A Discovery Report.
- [ ] **Gate 2:** User explicit confirmation of the Quotex Data-Only Quarantine Policy (no scraping, underlying proxies only).
- [ ] **Gate 3:** Explicit directive authorizing Phase 12B surgical implementation.

---

**Report completed and submitted under Phase 12A Read-Only Directive.**  
**Execution stopped. Awaiting user review and authorization.**
