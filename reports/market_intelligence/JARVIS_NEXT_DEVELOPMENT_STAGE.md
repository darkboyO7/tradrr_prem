# JARVIS — NEXT AUTONOMOUS DEVELOPMENT STAGE ROADMAP

Given that Stage 1 & Stage 2 achieved verified out-of-sample lifts (`+1.87 pp` on `CRYPTO 1h->4h` to `54.17%`; `+10.40 pp` on `NSE 1h->4h` to `59.86%`; **`78.59%` / `80.39%` non-overlapping** and **`+37.30 bps`** expectancy on `FOREX 1d->3d`) while remaining below `90.0%`, future autonomous development cycles should pursue **genuinely higher-information signals rather than re-tuning OHLCV models**:

---

## Priority 1 — Expand High-Signal Daily/Multi-Day Currency & Global Yield Corpora (`Target: Resolve N < 1,000 Blocker on FOREX 1d`)
- **Gap Identified:** `FOREX_1D_H3_3D` achieved **78.59% (`80.39%` non-overlap)** with `76.90%` net win rate (`+37.30 bps`), but 5 years of Yahoo FX history gives only `1,512` holdout bars (`355` resolved calls < `1,000`).
- **Action:** Accumulate `15–25` years (`1999–2026`) of clean multi-pair FX OHLCV + expanded FRED FX daily rates (`DEXUSEU`, `DEXUSUK`, `DEXSZUS`, `DEXCAUS`, `DEXUSAL`) + sovereign 2Y/10Y yield differentials (`ECB` + `FRED` + `OECD`/BoE) to raise `FOREX_1D` holdout volume above `3,500+` bars (`> 1,000` resolved directional calls at `>= 25%` coverage).

## Priority 2 — Continuous Live L2 Order-Book & Futures Open-Interest Accumulation Pipeline
- **Gap Identified:** Historical multi-year Binance spot/perp archives do NOT provide archived L2 order-book depth (`obi_top5`, `obi_top20`, depth concentration) or archived >30-day Binance Futures OI/Long-Short ratios (`openInterestHist`, `globalLongShortAccountRatio`). We intentionally refused to simulate historical L2 depth.
- **Action:** Run the live collector (`intelligence.data_sources.acquire_live_l2_orderbook_snapshots()`) continuously on a lightweight non-trading background daemon so JARVIS builds a **genuine verified multi-venue (`Binance`, `Coinbase`, `Kraken`) L2 + Open-Interest historical archive** over subsequent weeks for true order-book alpha research (`MI-STAGE-3`).

## Priority 3 — Timestamped News Archive & Structured Economic Surprise History
- **Gap Identified:** Public unauthenticated RSS news feeds cover ~5 months (`91` articles) and live JSON Economic Calendar retains only the active week without full historical `(actual - consensus_forecast)` surprise tables.
- **Action:** Continuously persist daily snapshots of `acquire_timestamped_news_sentiment()` + `acquire_economic_calendar_and_events()`, OR connect an authorized news/calendar archive provider when approved by the operator, capturing real `(actual - forecast)` macroeconomic surprise shocks across FOMC, CPI, and NFP prints.

## Priority 4 — Fix Intraday NSE Historical Depth & Separate Market Calibrator Guards
- **Gap Identified:** `NSE_15M` and `NSE_1H` are bottlenecked by 60-day public `5m` lookback limits (`280–440` `VAL_SELECT`/`HOLDOUT` rows), causing unselective threshold fallback (`99.6%` cov).
- **Action:** Accumulate rolling closed `5m`/`15m` NSE equity bars persistently in isolated research storage (`>= 6–12` months) before re-training `NSE_15M`/`NSE_1H` models, paired with real Nifty/BankNifty/NiftyIT constituent index series once an authorized India index feed is configured.

## Permanent Governance Guardrail
- Keep `ENABLE_LIVE_TRADING=False`, `ENABLE_AUTONOMOUS_PAPER_TRADING=False`, `ENABLE_NEURAL_SHADOW=False`, `ENABLE_MODEL_AUTO_PROMOTION=False`, and `DualMind` advisory-only until genuine, calibrated, positive-expectancy performance satisfies both accuracy and statistical sample gates.
