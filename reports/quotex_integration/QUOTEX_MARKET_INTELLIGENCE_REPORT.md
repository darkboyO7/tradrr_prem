# QUOTEX MARKET INTELLIGENCE REPORT

**Directive ID:** `JARVIS-QUOTEX-IMMEDIATE-03`  
**Modules:** `quotex_market_structure.py`, `quotex_features.py`

## 1. Differentiated Quotex Market Structure (`analyze_quotex_market_structure`)

Quotex price-action analysis executes solely on verified imported/official Quotex OHLC(V) bars without fabricating unavailable L2 order-book depth (`has_orderbook_depth=False`) or fake volume:

1. **Separated Analysis Paths (`OTC` vs `NON_OTC`):**
   - `OTC` (`OTC_BEHAVIORAL_MEAN_REVERSION_AND_SWEEP`): models synthetic broker stretch/exhaustion mean-reversion tendencies, liquidity-sweep reversals, and elevated structural uncertainty priors (`+0.12`).
   - `NON_OTC` (`NON_OTC_TREND_AND_BREAKOUT`): weights directional momentum alignment (`EMA 9/20/50`, Wilder RSI/ADX/DI) and confirmed range breakouts higher.
2. **Causal Structure Components:**
   - Backward-lagged confirmed pivot Support/Resistance levels (`pivot_wing <= 4`; revealed strictly `w` bars after extrema).
   - Breakout & false-breakout/stop-hunt detection (`BULLISH_BREAKOUT_CONFIRMED`, `BEARISH_BREAKOUT_CONFIRMED`, `FALSE_BREAKOUT_BULLISH_SWEEP`, `FALSE_BREAKOUT_BEARISH_SWEEP`).
   - Candlestick structure taxonomy (`MARUBOZU`, `REJECTION_PINBAR`, `ENGULFING`, `DOJI_EQUILIBRIUM`, `INDECISION`), consecutive-bar streak exhaustion, reversal probability `[0.05, 0.95]`, and 5-state regime classification (`TRENDING_BULL`, `TRENDING_BEAR`, `RANGING`, `COMPRESSED`, `HIGH_VOLATILITY`).
3. **Causal Multi-Timeframe Confluence (`compute_quotex_mtf_confluence`):**
   - Aggregates available/causally closed timeframes across `1m`, `5m`, `15m`, `30m`, `1h` into `ALIGNED_BULLISH`, `ALIGNED_BEARISH`, `MOSTLY_BULLISH`, `MOSTLY_BEARISH`, `CONFLICTING_TIMEFRAMES`, or `NEUTRAL_NO_MTF_DIRECTION`.

## 2. Feature Contract & Zero-Leakage Verification (`QUOTEX-FEATURES-v1.0`)

`compute_quotex_feature_frame()` generates `70` strictly causal scale-invariant features combining `FEATURES_V2_CORE_NAMES` (32 OHLC features), V3 causal microstructure (15), causal HTF (5), causal structure (10), and 8 Quotex behavioral indicators (`qx_is_otc_flag`, `qx_wick_imbalance_1/5`, `qx_otc_streak_reversion`, `qx_sweep_trap_signal`, `qx_range_compression_z`, `qx_mtf_bias_proxy`, `qx_has_genuine_volume_flag`).

- **Truncation Leakage Check:** Removing the final 10 bars of the 720-bar fixture produced `truncation_leakage_max_diff = 0.0` across all `70` features.
- **OTC vs Non-OTC Differentiation Verified:** Same series evaluated under `OTC` vs `NON_OTC` paths triggered distinct behavioral paths (`OTC_BEHAVIORAL_MEAN_REVERSION_AND_SWEEP` vs `NON_OTC_TREND_AND_BREAKOUT`).
