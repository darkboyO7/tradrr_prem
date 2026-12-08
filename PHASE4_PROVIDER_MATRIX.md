# PHASE 4 — MARKET DATA PROVIDER MATRIX

**System:** JARVIS Multi-Asset Trading Intelligence Platform  
**Target Repositories:** `D:\ant` and `D:\DualMind`  
**Phase:** Phase 4 — Provider Reliability & Matrix Specification  
**Date:** 2026-11-12  

---

## 1. Multi-Venue Provider Capability Matrix

This matrix documents all integrated and supported market data providers across Indian cash equities (NSE, BSE), Foreign Exchange (Forex), Cryptocurrency, and the quarantined Quotex binary options feed.

| Provider Name | Venue / Exchange | Asset Classes | Protocols | Authentication | Rate Limit | P50 / P95 Latency | Priority | Failover Route | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :---: | :--- | :---: |
| **`nse_pulse`** | National Stock Exchange of India (NSE) | Cash Equity, Equity Indices | REST HTTP/2, Snapshot Polling | Public Session Cookies / Headers | 120 req / min | 120ms / 350ms | **Primary** | Failover to `bse_feed` on 3 consecutive errors | **ACTIVE** |
| **`bse_feed`** | Bombay Stock Exchange (BSE) | Cash Equity, Scrip Securities | REST HTTP/2 | Public Open Headers | 60 req / min | 180ms / 480ms | **Secondary** | Backup for Indian Equities | **ACTIVE** |
| **`kraken_forex`** | Foreign Exchange OTC ECN | Major & Minor FX Pairs (EURUSD, GBPUSD, USDJPY, etc.) | WebSocket, REST v1 | Public Market API / Optional HMAC-SHA512 | 180 req / min | 45ms / 150ms | **Primary** | Failover to `clean_forex_provider` | **ACTIVE** |
| **`clean_forex_provider`** | Clean Forex Aggregate | Forex Reference Rates | REST HTTPS | Bearer Token / API Key | 60 req / min | 250ms / 600ms | **Secondary** | Fallback for daily FX settlement | **ACTIVE** |
| **`coinbase_public`** | Coinbase Spot | Major Crypto Pairs (BTC-USD, ETH-USD, SOL-USD) | WebSocket (ticker, matches), REST | Public WebSocket Feed | Unlimited WS / 100 req/sec | 35ms / 110ms | **Primary** | Failover to `binance_public` | **ACTIVE** |
| **`binance_public`** | Binance Spot | USDT Pairs (BTCUSDT, ETHUSDT) | REST HTTPS (api.binance.com) | Public Open Endpoints | 1,200 weight/min | 65ms / 190ms | **Secondary** | Secondary Crypto spot feed | **ACTIVE** |
| **`quotex_platform`** | Quotex OTC Platform | Proprietary Synthetic Binary Options | Proprietary WS / Reverse Engineer | Non-Existent / Blocked API | 0 (Blocked) | N/A | **QUARANTINED** | **NO FAILOVER PERMITTED** (Fails closed) | **QUARANTINED** |

---

## 2. Detailed Venue Specifications & Ingestion Contracts

### 2.1 National Stock Exchange of India (`nse_pulse`)
- **Venue Identifier:** `NSE`
- **Operating Timezone:** `Asia/Kolkata` (IST, UTC+05:30)
- **Primary Instruments:** Largecap & Midcap Cash Equities (`NSE:TCS`, `NSE:RELIANCE`, `NSE:INFY`, `NSE:HDFCBANK`) and Benchmarks (`NSE:NIFTY50`, `NSE:NIFTYBANK`).
- **Tick & Lot Rules:**
  - Standard Tick Size: ₹0.05
  - Minimum Lot Size: 1.0 (Strictly integer share quantities, no fractional shares permitted).
  - Price Precision: 2 decimal places.
  - Settlement Cycle: $T+1$ rolling settlement.
- **Resilience Policy:**
  - Sliding-window budget: 120 requests per rolling 60 seconds.
  - Connection timeout: 4.0s; Read timeout: 6.0s.
  - Backoff: Exponential with full jitter ($0.2\text{s}$ base, $3.0\text{s}$ cap).
  - Circuit Breaker: 4 consecutive 5xx/timeout errors trip breaker to `OPEN` for 20 seconds.
- **Failover Trigger:** If `nse_pulse` health degrades to `UNHEALTHY` (3 consecutive probe failures), the Failover Manager automatically re-routes cash equity quotes to `bse_feed`.

### 2.2 Bombay Stock Exchange (`bse_feed`)
- **Venue Identifier:** `BSE`
- **Operating Timezone:** `Asia/Kolkata` (IST, UTC+05:30)
- **Primary Instruments:** Indian Cash Equities with 6-digit Scrip Codes (`BSE:532540`, `BSE:500325`).
- **Tick & Lot Rules:**
  - Standard Tick Size: ₹0.05 (₹0.01 for sub-₹10 penny stocks).
  - Minimum Lot Size: 1.0 (Whole integer shares).
  - Price Precision: 2 decimal places.
  - Settlement Cycle: $T+1$ rolling settlement.
- **Failover Role:** Acts as secondary / warm-standby for dual-listed Indian equities if NSE stream experiences outages or severe latency degradation.

### 2.3 Foreign Exchange ECN (`kraken_forex`)
- **Venue Identifier:** `KRAKEN_FX` / `FOREX`
- **Operating Timezone:** `UTC` (Operates 24 hours / 5 days a week: Sunday 22:00 UTC to Friday 22:00 UTC).
- **Primary Instruments:** `FOREX:EURUSD`, `FOREX:GBPUSD`, `FOREX:USDJPY`, `FOREX:AUDUSD`, `FOREX:USDCHF`.
- **Tick & Lot Rules:**
  - Standard Currency Pairs: Tick size 0.00001 (5 decimal places).
  - JPY Pairs: Tick size 0.001 (3 decimal places).
  - Standard Lot Size: 1,000 units (micro-lot standard).
  - Settlement: $T+2$ value date.
- **Spread Monitoring:** Real-time bid/ask spread tracking in basis points. Crossed market quotes ($\text{Bid} > \text{Ask}$) are immediately dropped and flagged as `SUSPECT`.

### 2.4 Crypto Spot Markets (`coinbase_public` & `binance_public`)
- **Venue Identifier:** `COINBASE` / `BINANCE`
- **Operating Timezone:** `UTC` (Continuous 24/7/365 trading; no weekends or holidays).
- **Primary Instruments:** `CRYPTO:BTCUSD`, `CRYPTO:ETHUSD`, `CRYPTO:BTCUSDT`, `CRYPTO:ETHUSDT`.
- **Tick & Lot Rules:**
  - Tick Size: $0.01.
  - Price Precision: 2 decimals.
  - Quantity Precision: Up to 6-8 decimal places.
  - Settlement: Instantaneous on-chain / ledger settlement.
- **Resilience Policy:**
  - Primary streaming over Coinbase WebSocket channel `ticker` and `matches`.
  - Automatic reconnection watchdog: If no message is received for 10 seconds during an active connection, the stream watchdog marks the provider `STALE` and reconnects.

### 2.5 Quotex Binary Options Platform (`quotex_platform`) — QUARANTINED
- **Venue Identifier:** `QUOTEX`
- **Asset Class:** Binary Options / Synthetic OTC Contracts.
- **Operational Status:** **PERMANENTLY QUARANTINED & FAIL-CLOSED.**
- **Policy Invariants:**
  1. No live broker execution or automated order placement is allowed.
  2. Ingestion pipeline rejects all live streaming attempts with `QUOTEX_DATA_UNAVAILABLE`.
  3. **Zero Proxy Substitution:** It is strictly prohibited to map or forward real market Forex feeds (e.g. Kraken `EURUSD`) or Crypto feeds (e.g. Coinbase `BTCUSD`) into Quotex synthetic OTC asset slots (`QUOTEX:EURUSD_OTC`). Attempting proxy substitution raises `QuotexQuarantineViolation` and terminates the operation immediately.

---

## 3. Provider Failover & Anti-Flapping Matrix

```mermaid
stateDiagram-v2
    [*] --> HEALTHY: Initialize Primary Provider
    HEALTHY --> DEGRADED: 1 or 2 probe failures OR Latency > 1500ms
    DEGRADED --> HEALTHY: 2 consecutive probe successes (< 500ms)
    DEGRADED --> UNHEALTHY: 3 consecutive probe failures
    UNHEALTHY --> CIRCUIT_OPEN: Circuit Breaker trips (4 consecutive errors)
    CIRCUIT_OPEN --> HALF_OPEN: 20 seconds recovery time elapses
    HALF_OPEN --> HEALTHY: 2 consecutive test probe successes
    HALF_OPEN --> CIRCUIT_OPEN: Any test probe failure

    state FailoverRouting {
        UNHEALTHY --> RouteToSecondary: Failover Manager triggers switch
        CIRCUIT_OPEN --> RouteToSecondary: Divert traffic to Secondary
        RouteToSecondary --> RouteToPrimary: Primary restored to HEALTHY (Hysteresis)
    }
```

### Hysteresis Rules:
- **Flapping Prevention:** A single intermittent failure does **not** trigger a failover. Primary remains active in `DEGRADED` state.
- **Failover Threshold:** Only when the primary provider accumulates 3 consecutive failures or trips its circuit breaker does the Failover Manager transfer traffic to the secondary provider.
- **Reversion Requirement:** To switch back from secondary to primary, the primary provider must complete 2 consecutive successful health check probes and maintain average latency below 1,000ms.

---

## 4. Cost and Licensing Profile

| Provider | Access Model | API Key Required | Monetary Cost | Usage Scope |
| :--- | :--- | :---: | :---: | :--- |
| **`nse_pulse`** | Public Web / Unofficial Pulse | No | \$0.00 / Free | Development, research, paper trading |
| **`bse_feed`** | Public Web Scrip Feed | No | \$0.00 / Free | Fallback reference |
| **`kraken_forex`** | Public Market Data API | No (Optional) | \$0.00 / Free | Real-time Forex analysis |
| **`coinbase_public`**| Public WebSocket API | No | \$0.00 / Free | Real-time Crypto market data |
| **`binance_public`** | Public REST Spot API | No | \$0.00 / Free | Crypto secondary feed |
| **`quotex_platform`**| Quarantined Non-Existent API | N/A | \$0.00 | **QUARANTINED** (Zero execution) |

*Zero paid third-party market data subscriptions are required. The entire JARVIS market data infrastructure operates cleanly on public, authorized, zero-cost endpoints and local historical parquet stores.*
