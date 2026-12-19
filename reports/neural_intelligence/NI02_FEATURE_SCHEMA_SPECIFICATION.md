# JARVIS Phase NI-02 — Authoritative V2 Feature Schema Specification

**Directive Phase:** `JARVIS-NI-02` (Section 2.1, 2.2, 2.5, 2.6)  
**Authoritative Schema Version:** `FEATURES-v2.0.0` (`NEURAL-CONTRACT-v1.0.0`)  
**Schema Artifact:** [`D:/ant_neural_research/schemas/features_v2_schema.json`](file:///d:/ant_neural_research/schemas/features_v2_schema.json)  
**Source Modules:** [`neural_intelligence/contracts.py`](file:///d:/ant/neural_intelligence/contracts.py), [`neural_intelligence/features_v2.py`](file:///d:/ant/neural_intelligence/features_v2.py), [`neural_intelligence/preprocessing.py`](file:///d:/ant/neural_intelligence/preprocessing.py)

---

## 1. V1 Divergence Reconciliation & Preservation Policy

| Legacy / Existing Component | Observed Behavior (Preserved Untouched) | V2 Resolution Strategy |
| :--- | :--- | :--- |
| [`FeaturePipeline`](file:///d:/ant/features/pipeline.py#L36-L78) (`V1`) | Generates `116` columns emitting `macd_line` (no `macd`), uses `.fillna(0.0)`, mixes nominal `close`/`ema_*`/`atr_14`, and uses `50-bar q20` `bb_squeeze`. | Preserved untouched for V1 production/regression safety (`test_features.py` passing). |
| [`IncrementalFeatureCalculator`](file:///d:/ant/features/incremental.py#L185-L231) (`V1`) | Updates `42` active keys (extending penultimate `116` row to `124` keys while leaving `70+` V1 columns frozen from `N-2`), adds `8` keys (`macd`, `macd_fast`, `macd_slow`, smoothing intermediates), uses `atr_14 / prev_atr` 1-bar ratio. | Preserved untouched for V1 parity tests (`test_p1_feature_parity.py` passing). Replaced in V2 by unified `IncrementalFeatureV2Engine`. |
| [`ALL_CANONICAL_FEATURES`](file:///d:/ant/learning/dataset.py#L50-L161) (`51` cols) | Hardcodes `macd`, `beta_to_market=1.0`, static `spread_bps`, IST-only session clocks, 3-class `volatility_regime`, cumulative session-less VWAP. | Preserved untouched for V1 `DatasetBuilder` backwards compatibility; omitted from V2 neural training. |
| [`LightGBMPredictor._prepare_features`](file:///d:/ant/models/ml_classifier.py#L186-L194) (`V1`) | Defaults `strict=False`, silently zero-filling missing columns unless `strict=True` passed. | V2 pipeline validates `validate_v2_feature_dataframe(..., strict=True)` and emits explicit status enum (`FeatureValidationStatus`). |
| **Class Index Split (`V1`)** | `ml_classifier.py` uses `{0: SELL, 1: NEUTRAL, 2: BUY}`; `calibration_evaluator.py#L100` & `canonical_outcome_resolver.py#L325` use `{0: BUY, 1: SELL, 2: HOLD}`. | Both V1 mappings preserved; `ClassMappingAdapter` explicitly converts labels and `(N, 3)` probability matrices via versioned codecs (`v1_lgbm_sell_neutral_buy`, `v1_eval_buy_sell_hold`, `v2_neural_sell_neutral_buy`). |

---

## 2. Explicit Validation States & Rejection Semantics

All V2 feature consumers evaluate [`validate_v2_feature_dataframe`](file:///d:/ant/neural_intelligence/contracts.py#L287-L370) yielding one of:
- **`VALID`**: All required core features and optional applicable volume features present, finite, and within domain range bounds.
- **`MISSING_OPTIONAL`**: All `32` required core features present/valid; optional volume features omitted cleanly (e.g., Forex daily fixing where exchange volume is genuinely unavailable).
- **`MISSING_REQUIRED`**: Required feature missing -> **fail closed** (no silent zero-fill).
- **`INVALID`**: Non-numeric, `NaN`, `Inf`, negative price volatility, out-of-range oscillator/flag -> **fail closed**.
- **`STALE`**: `data_age_seconds > max_data_age_seconds` -> **fail closed**.
- **`SCHEMA_MISMATCH`**: Version string != `FEATURES-v2.0.0` -> **fail closed**.

---

## 3. Complete `FEATURES-v2.0.0` Feature Catalog & Parity Tolerances (`35` Features)

All `35` features share **one exact mathematical step engine** ([`IncrementalFeatureV2Engine`](file:///d:/ant/neural_intelligence/features_v2.py#L75-L335)) across batch historical processing and live tick-by-bar inference, **zero `.bfill()`** (first `49` warmup bars masked `is_valid_warmup=False` and dropped), and **zero nominal currency prices**.

| Feature Name | Type | Unit | Required | Markets | Warmup | Scaler Policy (`Train`-Only) | Parity Tolerance |
| :--- | :--- | :--- | :---: | :--- | :---: | :--- | :---: |
| `log_return_1` | `continuous_ratio` | `log_return` | Yes | All (`NSE,BSE,FX,CRYPTO`) | 2 | `standard` + Winsor | `1e-9` |
| `log_return_3` | `continuous_ratio` | `log_return` | Yes | All | 4 | `standard` + Winsor | `1e-9` |
| `log_return_5` | `continuous_ratio` | `log_return` | Yes | All | 6 | `standard` + Winsor | `1e-9` |
| `log_return_12` | `continuous_ratio` | `log_return` | Yes | All | 13 | `standard` + Winsor | `1e-9` |
| `log_return_24` | `continuous_ratio` | `log_return` | Yes | All | 25 | `standard` + Winsor | `1e-9` |
| `candle_range_pct` | `continuous_ratio` | `ratio` | Yes | All | 1 | `robust` + Winsor | `1e-9` |
| `candle_body_ratio` | `oscillator` | `ratio [0,1]` | Yes | All | 1 | `passthrough` | `1e-9` |
| `upper_wick_ratio` | `oscillator` | `ratio [0,1]` | Yes | All | 1 | `passthrough` | `1e-9` |
| `lower_wick_ratio` | `oscillator` | `ratio [0,1]` | Yes | All | 1 | `passthrough` | `1e-9` |
| `natr_14` | `volatility` | `pct_atr >=0` | Yes | All | 14 | `robust` + Winsor | `1e-6` |
| `volatility_ratio_14_50` | `volatility` | `ratio >=0` | Yes | All | 50 | `robust` + Winsor | `1e-6` |
| `parkinson_vol_20` | `volatility` | `std >=0` | Yes | All | 20 | `robust` + Winsor | `1e-8` |
| `garman_klass_vol_20` | `volatility` | `std >=0` | Yes | All | 20 | `robust` + Winsor | `1e-8` |
| `bb_bandwidth_20` | `volatility` | `ratio >=0` | Yes | All | 20 | `robust` + Winsor | `1e-7` |
| `dist_ema9_atr` | `continuous_ratio` | `atr_multiple` | Yes | All | 14 | `robust` + Winsor | `1e-6` |
| `dist_ema21_atr` | `continuous_ratio` | `atr_multiple` | Yes | All | 21 | `robust` + Winsor | `1e-6` |
| `dist_ema50_atr` | `continuous_ratio` | `atr_multiple` | Yes | All | 50 | `robust` + Winsor | `1e-6` |
| `ema9_slope_5` | `continuous_ratio` | `ratio` | Yes | All | 14 | `robust` + Winsor | `1e-6` |
| `ema21_slope_5` | `continuous_ratio` | `ratio` | Yes | All | 26 | `robust` + Winsor | `1e-6` |
| `adx_norm_14` | `oscillator` | `[0,1]` | Yes | All | 28 | `passthrough` | `1e-5` |
| `di_spread_14` | `oscillator` | `[-1,1]` | Yes | All | 14 | `passthrough` | `1e-5` |
| `ema_stack_state` | `flag` | `{-1,0,1}` | Yes | All | 50 | `passthrough` | `0.0` (exact) |
| `rsi_norm_14` | `oscillator` | `[-1,1]` | Yes | All | 15 | `passthrough` | `1e-5` |
| `macd_norm` | `continuous_ratio` | `atr_multiple` | Yes | All | 26 | `robust` + Winsor | `1e-6` |
| `macd_signal_norm` | `continuous_ratio` | `atr_multiple` | Yes | All | 35 | `robust` + Winsor | `1e-6` |
| `macd_hist_norm` | `continuous_ratio` | `atr_multiple` | Yes | All | 35 | `robust` + Winsor | `1e-6` |
| `bb_pct_b_20` | `oscillator` | `ratio` | Yes | All | 20 | `robust` + Winsor | `1e-7` |
| `bb_squeeze_20` | `flag` | `{0,1}` | Yes | All | 50 | `passthrough` | `0.0` (exact) |
| `hour_sin`, `hour_cos`, `dow_sin`, `dow_cos` | `cyclical_time` | `radians [-1,1]` | Yes | All | 1 | `passthrough` | `1e-12` |
| `rvol_20` | `continuous_ratio` | `ratio >=0` | Optional | `NSE,BSE,CRYPTO` | 21 | `robust` + Winsor | `1e-6` |
| `log_vol_ratio_5_20` | `continuous_ratio` | `log_ratio` | Optional | `NSE,BSE,CRYPTO` | 20 | `standard` + Winsor | `1e-6` |
| `session_vwap_dist_atr` | `continuous_ratio` | `atr_multiple` | Optional | `NSE,BSE,CRYPTO` | 14 | `robust` + Winsor | `1e-5` |

---

## 4. Compatibility Mapping & Scaling Governance

- **Legacy Compatibility:** Documented in [`V1_TO_V2_COMPATIBILITY_MAP`](file:///d:/ant/neural_intelligence/contracts.py#L168-L183); V1 feature callers continue using V1 pipelines untouched, while V2 models verify `FEATURES-v2.0.0` strictly.
- **Train-Only Scaling:** [`FeaturePreprocessorV2`](file:///d:/ant/neural_intelligence/preprocessing.py#L29-L176) fits median/IQR (`robust`) or mean/std (`standard`) with `z <= 8.0` Winsor clipping **only when `split_name="train"`** (`PermissionError` on validation/holdout), leaves bounded oscillators (`passthrough`) unshifted, and signs saved `preprocessor.json` artifacts with deterministic SHA-256 verification.
- **Session Clock & VWAP Fix:** [`_market_session_key`](file:///d:/ant/neural_intelligence/features_v2.py#L38-L47) resets VWAP at market-native boundaries (`Asia/Kolkata` for NSE/BSE, `America/New_York` 17:00 rollover for FX, UTC date for Crypto).
