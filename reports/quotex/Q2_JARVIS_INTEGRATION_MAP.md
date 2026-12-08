# PHASE Q2 — JARVIS ARCHITECTURE DISCOVERY & INTEGRATION MAP
## Comprehensive Mapping of Market Data Pipelines, Contracts, and Quarantine Boundaries

**Directive ID:** JARVIS-QUOTEX-INTEGRATION-01  
**Milestone:** Phase Q2 Architecture Discovery  
**Execution Agent:** Antigravity  
**Date:** November 23, 2026  
**Repository:** `D:\ant` (JARVIS Quantitative Trading Intelligence Platform)  
**Status:** **DISCOVERY COMPLETE — INTEGRATION MAP ESTABLISHED**

---

## 1. EXISTING MODULES AND RESPONSIBILITIES

| Subsystem / Layer | Module Path | Core Responsibilities | Interaction with Quotex |
| :--- | :--- | :--- | :--- |
| **Provider Hierarchy** | `data/ingestion/base.py` | Abstract `MarketDataProvider`, state machine (`ProviderState`), stale watchdog, latency metrics. | Base class implemented by `QuotexMarketDataAdapter`. |
| **Quotex Provider Adapter** | `data/ingestion/quotex.py` | Ingestion adapter interface for Quotex instruments. Currently fail-closed stub. | Needs enhancement: explicit error taxonomy, file import engine, and health reporting. |
| **Canonical Data Model** | `data/canonical_market_data.py` | `CanonicalTick`, `CanonicalCandle`, `DataQualityFlag`, and `CanonicalDataNormalizer`. | Contract into which all imported or observed records must be transformed. |
| **Instrument Universe** | `core/universe.py` | `QuotexInstrumentAdapter`, `QuotexInstrumentRecord`, 39 platform instruments. | Resolves platform instruments into canonical symbols (`QUOTEX:<SYM>`). |
| **Symbol Resolver** | `core/symbol_resolver.py` | Canonical symbol resolution, exchange routing, asset class mapping. | Routes `QUOTEX` market symbols to appropriate ingestion and metadata handlers. |
| **Market State Engine** | `data/market_state.py` | Live tick and bar cache, feature generation triggers, data freshness. | Maintains instrument-level state; marks unavailable feeds without synthesizing prices. |
| **Intelligence Pipeline** | `signals/fusion.py` | Signal aggregation, regime filtering, decision issuance (`SignalDecision`). | Halts pipeline on unavailable Quotex feeds (`QUOTEX_DATA_UNAVAILABLE` -> `NO_TRADE`). |
| **Market Scanner** | `signals/scanner.py` | Multi-market opportunity ranking, batch quote ingestion. | Scans 39 Quotex instruments, reporting honest `NO_TRADE` and `UNAVAILABLE`. |
| **Desktop Service Layer**| `desktop/service_controller.py` | IPC bridge between GUI widgets and trading engines. | Surfaces Quotex section rows, session badges, and telemetry to desktop tabs. |
| **Desktop Main Window** | `desktop/main_window.py` | PySide6 UI views, header status badges, monitoring tab. | Displays `QUOTEX: QUARANTINED` badge, provider health deck, and honest data states. |
| **Paper Trading Engine** | `paper_trading/engine.py` | Intraday simulated order matching, portfolio accounting. | **QUARANTINED**: Binary options execution is strictly prohibited. |
| **Diagnostic Audit CLI** | `core/diagnostics/quotex_audit.py` | 10-stage end-to-end pipeline health check. | Tests discovery, feeds, scanner, fusion, and ledger logging. |

---

## 2. EXISTING DATA CONTRACTS & NORMALIZATION BOUNDARIES

JARVIS enforces strict data contracts:
1. **`CanonicalCandle` (`data/canonical_market_data.py`):**
   - Fields: `canonical_symbol`, `symbol`, `exchange`, `asset_class`, `timestamp_utc`, `timeframe`, `open`, `high`, `low`, `close`, `volume`, `turnover`, `trades_count`, `source_provider`, `session_phase`, `quality_flag`, `provenance`.
   - Invariants: `low <= open <= high`, `low <= close <= high`, `low <= high`, `open, high, low, close > 0`, `volume >= 0`.
2. **`CanonicalTick` (`data/canonical_market_data.py`):**
   - Fields: `canonical_symbol`, `symbol`, `exchange`, `asset_class`, `event_timestamp_utc`, `receive_timestamp_utc`, `latency_ms`, `price`, `size`, `trade_id`, `bid_price`, `ask_price`, `spread_bps`, `quality_flag`, `provenance`.
3. **`RawMarketEvent` (`core/events.py`):**
   - Untyped ingestion event capturing provider name, symbol, channel, receive timestamp, and raw JSON payload.
4. **`Candle` (`core/events.py`):**
   - Standard event bar used across internal analytics pipelines.

---

## 3. PROPOSED INTEGRATION ARCHITECTURE

Since direct programmatic connection to Quotex is unsupported and prohibited (Phase Q1), the integration implements:

1. **Compliant File-Based Market-Data Import Engine (`QuotexDataImportAdapter` / `market_data/providers/quotex/`):**
   - Ingests legitimately exported CSV/JSON historical files.
   - Enforces timezone conversion to UTC, duplicate detection, monotonic sequence ordering, and OHLC invariant verification.
2. **Canonical Provider Adapter (`QuotexMarketDataProvider`):**
   - Implements `MarketDataProvider`.
   - Connect attempts return honest `QUOTEX_UNSUPPORTED_API` for direct streaming, while providing seamless historical bar loading from imported stores.
   - Supports explicit provider states: `DISCONNECTED`, `CONNECTED` (when import store loaded), `STALE`, `ERROR`.
   - Explicit error classifications matching Directive Section 5.3.
3. **Symbol & Instrument Registry Alignment:**
   - 39 platform instruments in `core/universe.py` categorized into Spot Proxies, OTC Proxies, Crypto Proxies, and Proprietary Synthetic Equities.
   - Distinct classification of broker RNG feeds (`SYNTHETIC_OTC`) versus underlying exchange instruments.
4. **Execution Quarantine Interlock:**
   - Simulated binary options execution remains blocked.
   - `paper_trading/engine.py` and `forex/paper/execution.py` reject any order originating with market `QUOTEX`.

---

## 4. DATA-FLOW DIAGRAM

```mermaid
flowchart TD
    subgraph External["External Input Layer"]
        A1["Quotex Platform Export (CSV/JSON)"]
        A2["Direct API Request (Unsupported)"]
    end

    subgraph Adapter["Quotex Provider Subsystem"]
        B1["QuotexMarketDataAdapter (base.py interface)"]
        B2["QuotexDataImportEngine"]
        B3["Error Classifier (11 Strict Codes)"]
        B4["Data Quality & Invariant Validator"]
        B5["UTC Normalizer & Timezone Align"]
    end

    subgraph CanonicalCore["Canonical Market Data Core"]
        C1["CanonicalCandle / CanonicalTick"]
        C2["DataQualityFlag (PRISTINE, CACHED, STALE, SUSPECT)"]
        C3["Instrument Universe (39 Registered Symbols)"]
        C4["MarketStateService"]
    end

    subgraph Analytics["Approved Analytical Consumers"]
        D1["ForexTechnicalIndicators"]
        D2["Multi-Timeframe Analysis"]
        D3["Market Scanner (honest NO_TRADE)"]
        D4["Desktop UI Telemetry Deck"]
    end

    subgraph Quarantine["Strict Execution Quarantine Boundary"]
        E1["PaperTradingEngine"]
        E2["Live Broker Order Submission"]
    end

    A1 --> B2
    A2 -->|Fail-Closed: QUOTEX_UNSUPPORTED_API| B3
    B2 --> B4
    B4 --> B5
    B5 --> C1
    B3 --> B1
    B1 --> C4
    C1 --> C4
    C3 --> C4
    C4 --> D1
    C4 --> D2
    C4 --> D3
    C4 --> D4

    C4 -.->|BLOCKED BY GATE Q6| Quarantine
    style Quarantine fill:#ffe6e6,stroke:#ff0000,stroke-width:2px;
    style Adapter fill:#e6f3ff,stroke:#0066cc,stroke-width:2px;
```

---

## 5. FILES REQUIRING ADDITIONS / ENHANCEMENTS

1. `data/ingestion/quotex.py` or `market_data/providers/quotex/`:
   - Enhance with explicit error codes: `QUOTEX_NOT_CONFIGURED`, `QUOTEX_UNSUPPORTED_API`, `QUOTEX_AUTHORIZATION_REQUIRED`, `QUOTEX_AUTH_FAILED`, `QUOTEX_RATE_LIMITED`, `QUOTEX_CONNECTION_FAILED`, `QUOTEX_DATA_UNAVAILABLE`, `QUOTEX_INVALID_RESPONSE`, `QUOTEX_STALE_DATA`, `QUOTEX_SYMBOL_UNSUPPORTED`, `QUOTEX_PERMISSION_DENIED`.
   - Add historical CSV/JSON data import and parsing engine.
   - Normalization into `CanonicalCandle` and `events.Candle`.
   - Health tracking, latency tracking, and reconnection backoff.
2. `desktop/service_controller.py`:
   - Expose provider status, data mode (`DATA IMPORT MODE` / `UNSUPPORTED`), verified instruments count, and error telemetry.
3. `desktop/main_window.py`:
   - Ensure honest status badging in UI headers and provider panels.
4. `tests/test_quotex_integration_suite.py`:
   - Implement the complete 28-case test suite covering initialization, failure injection, data validation, symbol mapping, execution blocking, and UI fidelity.

---

## 6. GATE Q2 EVALUATION

| Gate Criterion | Verification Result | Verdict |
| :--- | :--- | :---: |
| **Gate Q2 — Architecture** | Integration strictly adheres to canonical JARVIS `MarketDataProvider` base class and `CanonicalCandle` data contracts. No competing architectures introduced. | **PASSED** |
