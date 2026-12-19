# JARVIS — NEW MARKET INTELLIGENCE DATA SOURCES CATALOG

**Directive ID:** `JARVIS-MARKET-INTELLIGENCE-02`  
**Module:** [`D:\ant\intelligence\data_sources.py`](file:///D:/ant/intelligence/data_sources.py)  
**Isolated Storage Root:** `D:\ant_neural_research\intelligence\`  

---

## 1. Successfully Integrated Public Sources (`HTTP 200` Verified)

| Domain | Source / Endpoint | Coverage & Volume Acquired | Derived Features / Contract Fields | Point-in-Time Provenance & Anti-Leak Rule |
|---|---|---|---|---|
| **Crypto Order Flow (Historical Spot + Perp)** | `https://data-api.binance.vision/api/v3/klines`<br>`https://fapi.binance.com/fapi/v1/klines` | `BTCUSDT`, `ETHUSDT`, `SOLUSDT`<br>`1h`: `27,062` bars/pair (`2023-11-13` → `2026-12-14`)<br>`15m`: `13,019` bars/pair (`2026-08-01` → `2026-12-14`) | `taker_buy_base`, `taker_buy_quote`, `num_trades`, `quote_volume`, `perp_close` → `of_taker_buy_ratio_1`, `of_imbalance_1/4/12`, `of_vpin_20`, `of_avg_trade_size_z24`, `of_trade_intensity_z24`, `of_perp_spot_basis_bps` | Unclosed current candle explicitly dropped; order-flow & perp basis strictly aligned to bar close time. |
| **Crypto Perpetual Funding (Historical)** | `https://fapi.binance.com/fapi/v1/fundingRate` | `3,383` 8-hourly prints/pair (`1h` track); `407` prints/pair (`15m` track) | `of_funding_rate_bps`, `of_funding_z72` | Causal `merge_asof(..., direction="backward")` enforcing `fundingTime <= bar_close_time`. |
| **Crypto Multi-Venue L2 Depth & Derivatives Live Book** | `data-api.binance.vision/api/v3/depth`<br>`api.exchange.coinbase.com/products/BTC-USD/book?level=2`<br>`api.kraken.com/0/public/Depth`<br>`fapi.binance.com/futures/data/{openInterestHist,takerlongshortRatio,globalLongShortAccountRatio}` | `8` live records per capture run (`live_l2_snapshots.jsonl`) | `best_bid`, `best_ask`, `mid_price`, `micro_price`, `spread_bps`, `obi_top5`, `obi_top20`, top-level concentration, `sum_open_interest`, `taker_buy_sell_ratio`, `global_long_short_ratio` | Real REST L2 depth only (`OrderBookL2.compute_metrics()`). Historical bars explicitly NEVER backfilled with synthetic L2 depth. |
| **Macroeconomic, Rates, Curve, Volatility, Commodities, FX** | St. Louis Fed FRED CSV (`fred.stlouisfed.org/graph/fredgraph.csv?id=...`) | `18` series joined into `3,765` timeline rows (`fred_macro_causal_panel.parquet`): `DGS10`, `DGS2`, `T10Y2Y`, `T10YIE`, `DFF`, `VIXCLS`, `DTWEXBGS`, `DCOILWTICO`, `DEXINUS`, `NIKKEI225`, `DEXUSEU`, `DEXUSUK`, `DEXSZUS`, `DEXCAUS`, `DEXUSAL`, `CPIAUCSL`, `UNRATE`, `FEDFUNDS` | `macro_real_rate_10y`, `macro_yield_curve_10_2`, `macro_yield_curve_5chg`, `macro_vix_level/5chg/z20`, `macro_dxy_ret1/5`, `macro_oil_ret1/5`, `macro_nikkei_ret1`, `macro_usdinr_ret1/5`, `macro_dff_chg20`, `val_CPIAUCSL_chg12m`, `val_UNRATE_chg12m` | Strict causal `available_at_utc`: US daily closes unlocked after `21:30 UTC`, `NIKKEI225` after `06:35 UTC`, monthly `CPI/UNRATE` lagged `+45d`, `FEDFUNDS` `+35d`. |
| **ECB Reference FX** | `https://data-api.ecb.europa.eu/service/data/EXR/...` | Verified `HTTP 200` official EUR reference API | Verified secondary EUR rate availability check | Official Eurosystem reference feed. |
| **Economic Calendar & Release Schedule** | `https://nfs.faireconomy.media/ff_calendar_thisweek.json` + Deterministic Schedule | `131` live calendar events (`21` High-Impact) + historical US NFP & Fed rate-step flags | `evt_is_nfp_friday`, `evt_is_turn_of_month`, `evt_is_monday`, `evt_is_friday`, `evt_hours_since_rate_shift` | Strictly deterministic calendar schedules and backward observed `DFF >= 8bps` rate step diffs. |
| **Timestamped Financial & Central Bank News** | `federalreserve.gov/feeds/press_monetary.xml`, `ecb.europa.eu/rss/press.html`, `fxstreet.com/rss/news`, `cointelegraph.com/rss` | `91` timestamped articles (`2026-07-09` → `2026-12-14` UTC) cached in `news_sentiment_ledger.parquet` | `news_24h_count`, `news_24h_sentiment`, `news_7d_hawkishness` | Cumulative binary search strictly enforcing `published_at_utc <= bar_close_utc`. Bars predating archive window honestly receive `0` count. |

---

## 2. Investigated Sources Unavailable / Rate-Limited (Honest Accounting)

- **Closed / Timeout Connections (`ConnectError: WinError 10054`):** `api.binance.com` (replaced cleanly by official mirror `data-api.binance.vision`), `query1/query2.finance.yahoo.com`, `api.gdeltproject.org`, `economictimes.indiatimes.com`, `nsearchives.nseindia.com` (closed on follow-up poll), and FRED licensed equity/credit CSV exports (`SP500`, `NASDAQCOM`, `BAMLH0A0HYM2`, `DEXJPUS`, `GOLDAMGBD228NLBM` HTTP 404).
- **Anti-Bot / Rate-Limit Refusals (Never Bypassed):** `stooq.com` returned HTML `<noscript>` challenge; `coindesk.com` RSS returned HTTP `429`.
- **Missing Multi-Year Historical Data Gaps:**
  - Unauthenticated RSS news archives cover only recent weeks/months (`2026-07` → `2026-12`), not full 2022–2025 history.
  - Economic Calendar JSON provides forward/current week (`131` events) rather than historical surprise values (`actual - forecast`) across 2022–2025.
  - NSE intraday tick / L2 market-by-price history and full multi-year options chain IV skew are unavailable from unauthenticated public feeds.
