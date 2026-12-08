# PHASE 5 — CANONICAL FEATURE DICTIONARY & SPECIFICATION

**System:** JARVIS Multi-Asset Trading Intelligence Platform  
**Target Repositories:** `D:\ant` and `D:\DualMind`  
**Feature Engine Version:** `v1.0.0`  
**Governance Standard:** POL-GOV-2026-001  
**Date:** 2026-11-12  

---

## 1. Feature Governance Standard & Architecture

This feature dictionary defines the authoritative, standardized feature matrix used across JARVIS machine learning predictors (LightGBM, CatBoost), technical signal generators, market scanners, and DualMind intelligence debate bridges.

### Core Governance Rules:
1. **Zero Future Lookahead:** Every feature calculation must reference only data available at or strictly before prediction observation timestamp $T$.
2. **Deterministic Computation:** Floating-point operations must use IEEE-754 compliant deterministic rounding with division-by-zero safeguards.
3. **No Silent NaN / Inf Suppression:** Non-finite values in production models trigger schema errors and fail closed.
4. **Explicit Warm-up Semantics:** Features requiring historical context must not be evaluated until their minimum required bar count is satisfied.

---

## 2. Category 1: Returns and Price Dynamics

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `return_1` | 1-bar simple price percentage return | `float64` | $(Close_t - Close_{t-1}) / Close_{t-1}$ | 2 bars | Computed at bar close $t$ | `v1.0.0` | **Zero Risk:** References only closed bars $t$ and $t-1$. |
| `log_return_1` | 1-bar continuously compounded log return | `float64` | $\ln(Close_t / Close_{t-1})$ | 2 bars | Computed at bar close $t$ | `v1.0.0` | **Zero Risk:** References only closed bars $t$ and $t-1$. |
| `return_5` | 5-bar cumulative simple return | `float64` | $(Close_t - Close_{t-5}) / Close_{t-5}$ | 6 bars | Computed at bar close $t$ | `v1.0.0` | **Zero Risk:** Rolling backward window of 5 closed bars. |
| `log_return_5` | 5-bar cumulative log return | `float64` | $\ln(Close_t / Close_{t-5})$ | 6 bars | Computed at bar close $t$ | `v1.0.0` | **Zero Risk:** Strictly backward-looking. |
| `return_20` | 20-bar cumulative simple return | `float64` | $(Close_t - Close_{t-20}) / Close_{t-20}$ | 21 bars | Computed at bar close $t$ | `v1.0.0` | **Zero Risk:** Strictly backward-looking. |
| `candle_range` | Absolute candle range in quote currency | `float64` | $High_t - Low_t$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Contained within bar $t$. |
| `candle_range_pct` | Relative candle range normalized by price | `float64` | $(High_t - Low_t) / Close_t$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Contained within bar $t$. |
| `candle_body` | Absolute candle real body size | `float64` | $\|Close_t - Open_t\|$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Contained within bar $t$. |
| `candle_body_ratio`| Ratio of body size to total candle range | `float64` | $\|Close_t - Open_t\| / (High_t - Low_t)$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Bound in $[0.0, 1.0]$. |
| `upper_wick_ratio` | Upper shadow length relative to total range | `float64` | $(High_t - \max(Open_t, Close_t)) / Range_t$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Bound in $[0.0, 1.0]$. |
| `lower_wick_ratio` | Lower shadow length relative to total range | `float64` | $(\min(Open_t, Close_t) - Low_t) / Range_t$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Bound in $[0.0, 1.0]$. |
| `candle_direction` | Directional bar polarity | `int64` | $+1$ if $C_t > O_t$, $-1$ if $C_t < O_t$, else $0$ | 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Contained within bar $t$. |
| `gap_pct` | Opening gap relative to previous bar close | `float64` | $(Open_t - Close_{t-1}) / Close_{t-1}$ | 2 bars | Bar open/close $t$ | `v1.0.0` | **Zero Risk:** Past close and current open only. |

---

## 3. Category 2: Trend and Moving Averages

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `sma_20` | 20-bar Simple Moving Average | `float64` | $\frac{1}{20} \sum_{i=0}^{19} Close_{t-i}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Past 20 closed prices. |
| `dist_sma_20_pct` | Percentage distance from 20-bar SMA | `float64` | $(Close_t - SMA20_t) / SMA20_t$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Point-in-time calculation. |
| `ema_9` | 9-period Exponential Moving Average | `float64` | $\alpha C_t + (1-\alpha) EMA_{t-1}, \alpha=\frac{2}{10}$ | 9 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Recursive past smoothing. |
| `ema_20` | 20-period Exponential Moving Average | `float64` | $\alpha C_t + (1-\alpha) EMA_{t-1}, \alpha=\frac{2}{21}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Recursive past smoothing. |
| `ema_50` | 50-period Exponential Moving Average | `float64` | $\alpha C_t + (1-\alpha) EMA_{t-1}, \alpha=\frac{2}{51}$ | 50 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Recursive past smoothing. |
| `ema_200` | 200-period Exponential Moving Average | `float64` | $\alpha C_t + (1-\alpha) EMA_{t-1}, \alpha=\frac{2}{201}$ | 200 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Recursive past smoothing. |
| `dist_ema_20_pct` | Percentage distance from 20-bar EMA | `float64` | $(Close_t - EMA20_t) / EMA20_t$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Point-in-time calculation. |
| `ema_bullish_stack`| Bullish moving average alignment indicator | `int64` | $1$ if $EMA_9 > EMA_{20} > EMA_{50}$ else $0$ | 50 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Current moving average states. |
| `ema_bearish_stack`| Bearish moving average alignment indicator | `int64` | $1$ if $EMA_9 < EMA_{20} < EMA_{50}$ else $0$ | 50 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Current moving average states. |
| `plus_di_14` | Positive Directional Indicator (14) | `float64` | $100 \times (+DM_{smooth} / TR_{smooth})$ | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Wilder past recurrence. |
| `minus_di_14` | Negative Directional Indicator (14) | `float64` | $100 \times (-DM_{smooth} / TR_{smooth})$ | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Wilder past recurrence. |
| `adx_14` | Average Directional Index (Trend Strength) | `float64` | Wilder smoothed DX over 14 bars | 28 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Strictly backward-looking. |

---

## 4. Category 3: Momentum and Oscillators

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `rsi_7` | 7-period Relative Strength Index | `float64` | $100 - (100 / (1 + RS_{7}))$ | 7 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Fast momentum oscillator. |
| `rsi_14` | 14-period Relative Strength Index | `float64` | $100 - (100 / (1 + RS_{14}))$ | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Standard momentum benchmark. Flatline safe (neutral 50). |
| `rsi_21` | 21-period Relative Strength Index | `float64` | $100 - (100 / (1 + RS_{21}))$ | 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Medium-term oscillator. |
| `macd_line` | MACD Fast minus Slow line | `float64` | $EMA_{12}(C) - EMA_{26}(C)$ | 26 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Dual EMA differential. |
| `macd_signal` | MACD Signal Line | `float64` | $EMA_9(MACD\_Line)$ | 35 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Smoothing of MACD line. |
| `macd_hist` | MACD Histogram (Momentum Velocity) | `float64` | $MACD\_Line - MACD\_Signal$ | 35 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Divergence velocity. |
| `macd_hist_slope_3`| 3-bar slope of MACD Histogram | `float64` | $MACD\_Hist_t - MACD\_Hist_{t-3}$ | 38 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Momentum acceleration metric. |
| `roc_5` | 5-bar Rate of Change % | `float64` | $((Close_t - Close_{t-5}) / Close_{t-5}) \times 100$ | 5 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Backward rolling momentum. |
| `roc_10` | 10-bar Rate of Change % | `float64` | $((Close_t - Close_{t-10}) / Close_{t-10}) \times 100$| 10 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Backward rolling momentum. |
| `roc_20` | 20-bar Rate of Change % | `float64` | $((Close_t - Close_{t-20}) / Close_{t-20}) \times 100$| 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Backward rolling momentum. |
| `stoch_k_14` | Stochastic Oscillator %K (14) | `float64` | $100 \times (C_t - L_{14}) / (H_{14} - L_{14})$ | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Bound in $[0.0, 100.0]$. |
| `stoch_d_14` | Stochastic Oscillator %D (3-bar SMA of %K)| `float64` | $\frac{1}{3} \sum_{i=0}^2 StochK_{t-i}$ | 17 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Smoothed stochastic. |
| `williams_r_14` | Williams %R (14) | `float64` | $-100 \times (H_{14} - C_t) / (H_{14} - L_{14})$ | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Bound in $[-100.0, 0.0]$. |

---

## 5. Category 4: Volatility and Bands

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `atr_14` | 14-period Average True Range | `float64` | Wilder smoothed True Range over 14 bars | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Strictly non-negative ($ATR \ge 0$). |
| `atr_28` | 28-period Average True Range | `float64` | Wilder smoothed True Range over 28 bars | 28 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Longer volatility baseline. |
| `natr_14` | Normalized ATR % | `float64` | $(ATR_{14} / Close_t) \times 100$ | 14 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Scale-invariant volatility metric. |
| `rolling_vol_20` | 20-bar Return Standard Deviation | `float64` | $\sigma(\text{returns}_{t-19 \dots t})$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Degrees of freedom $ddof=1$. |
| `parkinson_vol_20`| 20-bar Parkinson High-Low Volatility | `float64` | $\sqrt{\frac{1}{4 \ln 2} \frac{1}{20} \sum \ln(H/L)^2}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Intraday range volatility estimator. |
| `garman_klass_vol_20`| 20-bar Garman-Klass OHLC Volatility | `float64` | Extended OHLC discrete variance estimator | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Efficient micro-volatility estimator. |
| `bb_bandwidth_20` | Bollinger Bandwidth (20, 2) | `float64` | $(Upper_{20} - Lower_{20}) / Middle_{20}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Volatility spread indicator. |
| `bb_pct_b_20` | Bollinger %B (20, 2) | `float64` | $(Close_t - Lower_{20}) / (Upper_{20} - Lower_{20})$| 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Position relative to bands. |
| `bb_squeeze` | Bollinger Band Volatility Squeeze Flag | `int64` | $1$ if Bandwidth in lowest 20% quantile else $0$ | 50 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Squeeze indicator. |
| `volatility_ratio`| Short to Long ATR Ratio | `float64` | $ATR_{14} / ATR_{50}$ | 50 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Volatility expansion/contraction. |

---

## 6. Category 5: Volume and Liquidity

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `volume_sma_20` | 20-bar Simple Moving Average of Volume | `float64` | $\frac{1}{20} \sum_{i=0}^{19} Volume_{t-i}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Baseline liquidity volume. |
| `rvol_20` | Relative Volume vs 20-bar baseline | `float64` | $Volume_t / Volume\_SMA_{20}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Clamped denominator to prevent division by zero. |
| `volume_spike_2x` | 2x Relative Volume Spike Flag | `int64` | $1$ if $RVOL_{20} \ge 2.0$ else $0$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Binary liquidity surge flag. |
| `volume_spike_3x` | 3x Relative Volume Spike Flag | `int64` | $1$ if $RVOL_{20} \ge 3.0$ else $0$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Climax volume surge flag. |
| `volume_trend_5_20`| Ratio of short to medium volume SMA | `float64` | $Volume\_SMA_5 / Volume\_SMA_{20}$ | 20 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Volume trend acceleration. |
| `obv` | Cumulative On-Balance Volume | `float64` | Cumulative sum of $\text{sign}(\Delta Close) \times Volume$| 1 bar | Bar close $t$ | `v1.0.0` | **Zero Risk:** Point-in-time cumulative sum. |
| `obv_slope_5` | 5-bar Slope of On-Balance Volume | `float64` | $OBV_t - OBV_{t-5}$ | 6 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Institutional accumulation indicator. |
| `vwap` | Volume-Weighted Average Price | `float64` | $\sum (Typical\_Price \times Vol) / \sum Vol$ | Session start | Bar close $t$ | `v1.0.0` | **Zero Risk:** Session-anchored execution benchmark. |
| `vwap_dist_pct` | Percentage distance from session VWAP | `float64` | $(Close_t - VWAP_t) / VWAP_t \times 100$ | Session start | Bar close $t$ | `v1.0.0` | **Zero Risk:** Mean-reversion distance. |

---

## 7. Category 6: Market Structure

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `resistance_20` | 20-bar Rolling Structural Resistance | `float64` | $\max_{i=1 \dots 20} High_{t-i}$ | 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Shifted by 1 bar; excludes current bar. |
| `support_20` | 20-bar Rolling Structural Support | `float64` | $\min_{i=1 \dots 20} Low_{t-i}$ | 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Shifted by 1 bar; excludes current bar. |
| `dist_to_resistance_pct_20`| Percentage distance to resistance level | `float64` | $((Resistance - Close) / Close) \times 100$| 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Point-in-time calculation. |
| `dist_to_support_pct_20` | Percentage distance to support level | `float64` | $((Close - Support) / Close) \times 100$ | 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Point-in-time calculation. |
| `breakout_20` | 20-bar Structural Breakout Flag | `int64` | $1$ if $Close_t > Resistance_t$ else $0$ | 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Current close vs past resistance. |
| `breakdown_20` | 20-bar Structural Breakdown Flag | `int64` | $1$ if $Close_t < Support_t$ else $0$ | 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Current close vs past support. |
| `is_consolidating_20` | Range Compression Consolidation Flag | `int64` | $1$ if Range in lowest quartile else $0$ | 50 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Low-volatility range boundary. |
| `range_position_20` | Position within 20-bar Support/Resistance | `float64` | $(Close - Support) / (Resistance - Support)$| 21 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Bound strictly in $[0.0, 1.0]$. |
| `is_higher_high` | Current high exceeds prior swing high | `bool` | $High_{swing, curr} > High_{swing, prior}$ | 10 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** 5-bar swing comparison. |
| `is_higher_low` | Current low exceeds prior swing low | `bool` | $Low_{swing, curr} > Low_{swing, prior}$ | 10 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** 5-bar swing comparison. |
| `trend_structure_score`| Composite swing structure score | `int64` | $(HH + HL) - (LH + LL) \in [-2, +2]$ | 10 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Integer swing score. |

---

## 8. Category 7: Timeframe Relationships

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `htf_15m_rsi_14` | 15-minute Higher Timeframe RSI (14) | `float64` | $RSI_{14}$ of completed 15m candle bar | 14 HTF bars | Available at $T + 15\text{m}$ | `v1.0.0` | **Strict Zero Lookahead:** Merged backward via `merge_asof` on $t \ge T + 15\text{m}$. Unfinished 15m bars are completely inaccessible. |
| `htf_15m_adx_14` | 15-minute Higher Timeframe ADX (14) | `float64` | $ADX_{14}$ of completed 15m candle bar | 28 HTF bars | Available at $T + 15\text{m}$ | `v1.0.0` | **Strict Zero Lookahead.** |
| `htf_1h_ema_50` | 1-hour Higher Timeframe EMA (50) | `float64` | $EMA_{50}$ of completed 1h candle bar | 50 HTF bars | Available at $T + 60\text{m}$ | `v1.0.0` | **Strict Zero Lookahead.** |
| `htf_1h_trend_score`| 1-hour Swing Structure Score | `int64` | Trend structure score on completed 1h bars | 10 HTF bars | Available at $T + 60\text{m}$ | `v1.0.0` | **Strict Zero Lookahead.** |

---

## 9. Category 8: Session Phase & Exchange Time

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `session_phase` | Current trading session phase | `str` | `PRE_MARKET`, `REGULAR`, `POST_MARKET`, `MUHURAT`, `CLOSED` | 0 bars | Point-in-time UTC | `v1.0.0` | **Zero Risk:** Multi-exchange calendar mapping. |
| `minutes_from_open`| Elapsed minutes since market open | `int64` | $(Time_{curr} - Time_{open})$ in minutes | 0 bars | Point-in-time UTC | `v1.0.0` | **Zero Risk:** Deterministic time calculation. |
| `minutes_to_close` | Remaining minutes until market close | `int64` | $(Time_{close} - Time_{curr})$ in minutes | 0 bars | Point-in-time UTC | `v1.0.0` | **Zero Risk:** Deterministic time calculation. |

---

## 10. Category 9: Data Quality & Ingest Integrity

| Feature Name | Definition | Data Type | Calculation Formula | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `data_quality_flag`| Observational integrity flag | `str` | `PRISTINE`, `DELAYED`, `CACHED`, `STALE`, `SUSPECT` | 0 bars | Ingest time | `v1.0.0` | **Zero Risk:** Ingest metadata from Phase 4 validator. |
| `feed_latency_ms` | Ingestion delay in milliseconds | `float64` | $(Receive\_Time - Event\_Time) \times 1000$ | 0 bars | Ingest time | `v1.0.0` | **Zero Risk:** Network transit telemetry. |
| `data_age_seconds` | Observation silence age in seconds | `float64` | $Now_{UTC} - Event\_Time$ | 0 bars | Ingest time | `v1.0.0` | **Zero Risk:** Real-time freshness telemetry. |

---

## 11. Category 10: Canonical Market Regimes

| Feature Name | Definition | Data Type | Allowed Values | Warm-up | Timestamp Semantics | Version | Leakage Assessment |
| :--- | :--- | :---: | :--- | :---: | :--- | :---: | :--- |
| `market_regime` | Primary canonical market regime | `str` | `STRONG_BULLISH`, `WEAK_BULLISH`, `STRONG_BEARISH`, `WEAK_BEARISH`, `SIDEWAYS`, `HIGH_VOLATILITY`, `LOW_VOLATILITY`, `BREAKOUT`, `UNCERTAIN` | 35 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Derived strictly from point-in-time indicators. Fails closed to `UNCERTAIN` when warm-up $< 35$ bars. |
| `regime_confidence`| Classification confidence score | `float64` | Score in $[0.0, 1.0]$ | 35 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Rule-calibrated confidence score. |
| `regime_code` | 3D composite regime signature | `str` | Format: `{Trend}_{Volatility}_{Volume}` | 35 bars | Bar close $t$ | `v1.0.0` | **Zero Risk:** Deterministic tuple serialization. |
