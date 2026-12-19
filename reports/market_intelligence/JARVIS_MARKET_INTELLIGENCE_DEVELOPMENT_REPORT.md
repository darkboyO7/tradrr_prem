# JARVIS — NEXT-GENERATION MARKET INTELLIGENCE DEVELOPMENT REPORT

**Directive ID:** `JARVIS-MARKET-INTELLIGENCE-02`  
**Status Summary:** Architecture, multi-source pipelines, market-specific models, separated multi-horizon evaluation, Evolution Engine V2 upgrade, and Desktop telemetry integration completed and verified (`22` Stage-1/Stage-2 evaluations). Target `>= 90.0%` out-of-sample directional accuracy at `>= 1,000` resolved predictions remains **UNMET** (`54.165%` best qualified unit; `78.592%` / `80.385%` non-overlapping on smaller `n=355` / `n=260` `FOREX 1d -> 3d` unit). Development remains active under automated evolution checkpoints.  
**Execution Date (UTC):** `2026-12-15`  

---

## 1. Executive Summary & What Was Built

Instead of repeating the prior 8 OHLCV-only cycles (`53.77%` baseline), `JARVIS-MARKET-INTELLIGENCE-02` implemented a complete **Next-Generation Market Intelligence (`V4`) Architecture** under [`D:\ant\intelligence\`](file:///D:/ant/intelligence/__init__.py) paired with isolated research storage under `D:\ant_neural_research\intelligence\`:

1. **[`D:\ant\intelligence\data_sources.py`](file:///D:/ant/intelligence/data_sources.py):** Legitimate multi-source data acquisition with strict point-in-time `available_at_utc` provenance and zero synthetic depth:
   - Historical Spot + Perpetual Order-Flow & Funding (`27,062` `1h` bars + `13,019` `15m` bars x 3 Crypto pairs, `3,383` 8h funding prints each) via Binance Vision (`data-api.binance.vision`) & Binance Futures (`fapi.binance.com`).
   - Live Multi-Venue L2 Order Book snapshots (`Binance Vision`, `Coinbase Exchange`, `Kraken` + `Binance FAPI` OI/Taker/Long-Short) updating `OrderBookL2.compute_metrics()`.
   - Strictly publication-lagged FRED macroeconomic panel (`3,765` rows covering 18 yield curve, inflation breakeven, volatility, dollar, oil, FX cross-rates, Fed Funds, CPI, and unemployment series).
   - Live Economic Calendar feed (`nfs.faireconomy.media/ff_calendar_thisweek.json`, `131` events) plus deterministic macro release flags (`evt_is_nfp_friday`, `evt_hours_since_rate_shift`).
   - Timestamped Financial & Central-Bank RSS feeds (`FED_MONETARY`, `ECB_PRESS`, `FXSTREET_NEWS`, `COINTELEGRAPH`, `91` articles joined strictly with `published_at_utc <= bar_close_utc`).
2. **[`D:\ant\intelligence\market_structure.py`](file:///D:/ant/intelligence/market_structure.py):** Quantitative price-action, causal S/R pivot zones (`pivot_wing=5` lag-revealed), liquidity sweeps/stop-hunts, HH/HL transitions, range compression, exhaustion climax, causal Roll effective spread, Spot/Perp VPIN & funding crowding (`of_*`), NSE overnight gap & 30m Opening Range Breakout (`nse_*`), and Forex 6-currency strength decomposition (`fx_base_strength_*`, `fx_strength_spread_*`, `fx_pair_residual_4`).
3. **[`D:\ant\intelligence\market_experts.py`](file:///D:/ant/intelligence/market_experts.py):** Dedicated separated `(Market, Timeframe, Horizon)` intelligence trainer (`11` independent Market x Horizon units) combining `Train`-only feature selection, Markov Regime-Transition priors, Conditional Quantile Regressors (`Q20`, `Q50`, `Q80`), diverse GBDTs + PyTorch `ResMLP`/`Causal1DTCN`/`GRU`/`DAE`, Stage-2 cross-asset lead-lag + magnitude-weighted training, `VAL_FIT` isotonic stacking & correctness meta-labeling, and `VAL_SELECT` conformal thresholding.
4. **[`D:\ant\learning\evolution_engine.py`](file:///D:/ant/learning/evolution_engine.py):** Extended `AutonomousEvolutionEngine` with `run_market_intelligence_v2_programme()` & `mi_v2_state.json` checkpointing, integrated into [`D:\ant\learning\orchestrator.py`](file:///D:/ant/learning/orchestrator.py), [`D:\ant\desktop\service_controller.py`](file:///D:/ant/desktop/service_controller.py), and [`D:\ant\desktop\main_window.py`](file:///D:/ant/desktop/main_window.py) (Tab 6 Subtab 7 live Market x Horizon table).

---

## 2. Headline Empirical Outcomes (`LOCKED_HOLDOUT`)

| Benchmark Category | Best Unit | Holdout Accuracy % | BUY / SELL Acc % | Resolved (`BUY+SELL`) | Coverage % | Net Expectancy |
|---|---|---:|---:|---:|---:|---:|
| Prior OHLCV Baseline (Cycle 8) | `C8_PER_TRACK_CALIBRATED` | **53.770%** | 54.05% / 53.51% | 14,763 | 36.09% | `-4.51 bps` |
| **MI-V2 Best Qualified (`>= 1,000` resolved)** | `CRYPTO_1H_H4_4H` (Stage 2) | **54.165%** | 48.73% / 57.47% | 4,274 | 26.48% | `-7.05 bps` |
| **MI-V2 Best Overall Unit (Small N)** | `FOREX_1D_H3_3D` (Stage 2) | **78.592%** (`80.385%` non-overlap) | 79.75% / 77.67% | 355 (`260` non-overlap) | 23.48% | **`+37.30 bps`** |
| **MI-V2 Largest Stage-2 Gain** | `NSE_1H_H4_4H` (Stage 2) | **59.859%** (`+10.40 pp` vs S1) | 33.33% / 64.46% | 142 | 32.27% | **`+9.73 bps`** |

---

## 3. Governance & Preservation Verification

- **Safety Flags Unchanged:** `ENABLE_LIVE_TRADING=False`, `ENABLE_AUTONOMOUS_PAPER_TRADING=False`, `ENABLE_NEURAL_SHADOW=False`, `ENABLE_MODEL_AUTO_PROMOTION=False`, `ENFORCE_RISK_TOKENS=True`, `ENABLE_LOCAL_BRIDGE=False`.
- **Protected Storage Integrity (`PROTECTED_MATCH: True`):** All 8 protected production ledgers, risk state, token replay DB, and `D:\DualMind\data\dualmind.db` verified unchanged post-execution.
- **Backups Created (`D:\ant\backups\market_intelligence_02\`):** Pre-edit snapshots of `evolution_engine.py`, `service_controller.py`, and `main_window.py` preserved.
