# JARVIS — MARKET-SPECIFIC INTELLIGENCE DESIGN & PERFORMANCE

**Modules:** [`D:\ant\intelligence\market_structure.py`](file:///D:/ant/intelligence/market_structure.py), [`D:\ant\intelligence\market_experts.py`](file:///D:/ant/intelligence/market_experts.py)  

Instead of applying one uniform indicator vector across heterogeneous asset classes, JARVIS now trains isolated market-specific pipelines matching each market's microstructure, trading hours, and cost structure (`12 bps` Crypto/NSE, `4 bps` Forex).

---

## 1. CRYPTO INTELLIGENCE (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`)

- **Specific Mechanics Implemented:**
  - Continuous 24/7 aggressive order-flow imbalance (`of_taker_buy_ratio_1`, `of_imbalance_1/4/12`), Volume-Synchronized Probability of Toxicity (`of_vpin_20`), trade arrival velocity (`of_trade_intensity_z24`), institutional block-size proxy (`of_avg_trade_size_z24`), perpetual-vs-spot basis (`of_perp_spot_basis_bps`), and 8-hour funding rate crowding extremism (`of_funding_rate_bps`, `of_funding_z72`).
  - Stage-2 Cross-Asset Leadership & Contrarian Squeeze: `s2_btc_lead_ret_1`, `s2_btc_lead_of_imb4`, `s2_of_x_funding_squeeze`.
  - Global macro liquidity overlay: `macro_vix_*`, `macro_real_rate_10y`, `macro_dxy_*`, `macro_oil_*`.
- **Observed Best Out-of-Sample Result (`CRYPTO_1H_H4_4H` Stage 2):**
  - Top Stage-2 features selected: `macro_oil_ret5`, `macro_nikkei_ret1`, `log_return_24`, `consec_streak`, `mkt_ret_4`, `struct_dist_sup_atr`, `macro_yield_curve_5chg`, `macro_vix_z20`, `s2_btc_lead_ret_1`.
  - **Holdout Directional Accuracy:** **`54.165%`** (`+1.868 pp` gain over Stage 1 `52.297%`) across **`4,274`** resolved predictions (`26.48%` coverage; `SELL = 57.465%`, `BUY = 48.731%`; non-overlapping **`53.234%`** across `1,747` steps).
  - By instrument (Stage 2 `1h->4h`): `CRYPTO:BTCUSDT` **`55.79%`** (`1,434`), `CRYPTO:ETHUSDT` **`53.90%`** (`1,373`), `CRYPTO:SOLUSDT` **`52.83%`** (`1,467`).
  - By regime (Stage 2 `1h->4h`): `RANGING` **`57.52%`**, `COMPRESSED` **`56.49%`**, `TRENDING_BULL` **`53.80%`**, `TRENDING_BEAR` **`52.25%`**, `HIGH_VOLATILITY` **`49.06%`**.

---

## 2. FOREX INTELLIGENCE (`EURUSD`, `GBPUSD`, `USDCHF`, `AUDUSD`, `USDCAD`, `EURGBP`, `EURCHF`)

- **Specific Mechanics Implemented:**
  - Six-currency factor strength decomposition (`CS_USD`, `CS_EUR`, `CS_GBP`, `CS_CHF`, `CS_CAD`, `CS_AUD`) over `4`-bar & `24`-bar windows (`fx_base_strength_*`, `fx_quote_strength_*`, `fx_strength_spread_*`) plus pair-level factor residual dislocation (`fx_pair_residual_4`).
  - Macroeconomic & policy sensitivity: US Treasury `10Y-2Y` spread, `10Y` real yield, CBOE VIX regime (`macro_vix_5chg`), WTI Crude (`USDCAD`), `fx_london_ny_overlap` / `fx_tokyo_session`, NFP First-Friday & Fed rate-shift elapsed time (`evt_hours_since_rate_shift`).
  - Stage-2 Interaction Terms: `s2_fx_strength_vix_reg`, `s2_fx_strength_realrate`, `s2_fx_htf_confluence`.
- **Observed Out-of-Sample Result (`FOREX_1D_H3_3D` Stage 2 & `FOREX_1H_H4_4H` Stage 1):**
  - Top `FOREX_1D_H3_3D` Stage 2 features: `struct_exhaustion_score`, `upper_wick_ratio`, `htf_rsi_norm`, `fx_quote_strength_24`, `macro_vix_5chg`, `s2_fx_strength_vix_reg`, `macro_real_rate_10y`, `mkt_dispersion_4`, `evt_hours_since_rate_shift`.
  - **`FOREX_1D_H3_3D` Stage 2:** **`78.592%`** holdout accuracy (**`80.385%`** non-overlapping across `260` 3-day steps), `BUY = 79.747%`, `SELL = 77.665%`, **`76.901%`** net win rate, **`+37.304 bps`** net expectancy, ECE **`0.01522`** (`n=355`, `23.48%` cov — below `1,000` sample minimum due to 5y daily count).
  - By pair (`FOREX_1D_H3_3D` S2): `FX:EURGBP` **`84.44%`**, `FX:USDCAD` **`82.69%`**, `FX:EURUSD` **`81.40%`**, `FX:GBPUSD` **`80.70%`**, `FX:USDCHF` **`77.97%`**, `FX:EURCHF` **`75.00%`**, `FX:AUDUSD` **`66.67%`**.
  - By regime (`FOREX_1D_H3_3D` S2): `TRENDING_BEAR` **`82.24%`**, `TRENDING_BULL` **`78.22%`**, `RANGING` **`76.19%`**.
  - `FOREX_1H_H4_4H` Stage 1 hit `54.687%` (`14.89%` cov), while Stage 2 raised coverage to `22.39%` (`5,215` resolved) at `52.330%` accuracy.

---

## 3. NSE EQUITIES INTELLIGENCE (`BHARTIARTL`, `HDFCBANK`, `ICICIBANK`, `INFY`, `ITC`, `RELIANCE`, `SBIN`, `TCS`)

- **Specific Mechanics Implemented:**
  - Market-open & intraday session mechanics (`nse_overnight_gap_atr`, `nse_orb_pos` Opening 30-Minute Range in IST, `nse_intraday_progress`), cross-sectional equal-weighted basket breadth & relative-strength z-scores (`mkt_breadth_pos_1/4`, `rel_zscore_12`), plus causal Asia/Global spillover (`macro_nikkei_ret1`, `macro_dxy_ret5`, `macro_oil_ret1/5`, `macro_usdinr_ret5`).
  - Stage-2 Interaction Terms: `s2_nse_gap_x_breadth`, `s2_nse_orb_x_vol`, `s2_nse_inr_x_structure`.
- **Observed Out-of-Sample Result:**
  - `NSE_5M_H3_15M` Stage 2 improved `+2.320 pp` (`48.604%` → **`50.924%`**, `2,380` resolved, `38.13%` cov; `NSE:BHARTIARTL` `55.22%`, `NSE:RELIANCE` `52.26%`, `NSE:HDFCBANK` `51.48%`, `NSE:INFY` `51.23%`).
  - `NSE_1H_H4_4H` Stage 2 surged **`+10.397 pp`** (`49.462%` → **`59.859%`**, non-overlapping **`61.765%`**, **`+9.732 bps`** net expectancy, `n=142`, `32.27%` cov — top features: `macro_dxy_ret5`, `evt_hours_since_rate_shift`, `natr_14`, `chop_14`, `vol_z_50`, `macro_oil_ret1/5`). Insufficient 60-day intraday Yahoo history keeps `1h` holdout below `1,000` resolved calls.
