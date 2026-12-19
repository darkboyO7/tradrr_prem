# JARVIS Phase NI-02 — Leakage Remediation & Validation Report

**Directive Phase:** `JARVIS-NI-02` (Sections 2.2, 2.3, 2.4, 2.5, 2.6, 2.8)  
**Validation Verdict:** **`PASS`**

---

## 1. Leakage Controls Verified (`VERIFIED`)

| Leakage Vector | Root Cause Identified in NI-01 | V2 Architectural Prevention & Test Evidence |
| :--- | :--- | :--- |
| **Warmup Backfill (`.bfill()`)** | V1 indicators & datasets used `.shift(k).bfill()` copying bar `k..N` backwards onto indices `0..k-1`. | [`IncrementalFeatureV2Engine.step`](file:///d:/ant/neural_intelligence/features_v2.py#L93-L335) leaves all indicators prior to `min_warmup_bars` as `NaN` (`is_valid_warmup=False`) and discards the initial `49` bars (`WARMUP_BARS_V2=50`). Proven by `test_07_zero_bfill_and_causal_future_perturbation_invariance`: mutating `t > T` by `+35%` produces `< 1e-12` difference on all bars `<= T`. |
| **Batch vs Incremental Parity Drift** | V1 `FeaturePipeline` (`116` cols, `macd_line`, `atr14/atr100`) diverged from `IncrementalFeatureCalculator` (`42` updated cols merged to `124` keys leaving `70+` cols frozen, `1`-bar `vol_ratio`, no `bb_bw_hist`). | Both V2 paths invoke the identical `IncrementalFeatureV2Engine`. Verified max absolute difference **`0.0`** across all core+volume features in synthetic checks (`test_02`) AND empirical checks on live `CRYPTO:BTCUSDT 1h`, `FX:EURUSD 1h`, and `NSE:TCS 5m`. |
| **Unclosed Tip Bar Consumption** | V1 `MarketStateService` stripped `is_closed` and `signals/fusion.py` overwrote bar close with tick prices. | `FeaturePipelineV2.compute_batch` (`allow_unclosed=False`) fails closed (`ValueError`) on `is_closed=False` (`test_06`), and `ni02_build_verified_corpora.py` filters `ts <= now - tf_sec`. |
| **Session-Less Cumulative VWAP** | [`learning/dataset.py#L606-L608`](file:///d:/ant/learning/dataset.py#L606-L608) accumulated VWAP across multi-day boundaries. | [`_market_session_key`](file:///d:/ant/neural_intelligence/features_v2.py#L38-L47) resets cumulative `TP*V` and `V` daily at `Asia/Kolkata` (`NSE/BSE`), `America/New_York 17:00` rollover (`FOREX`), or `UTC` midnight (`CRYPTO`). |
| **Higher-Timeframe Lookahead** | Naive merge joins expose open HTF bar close prior to bar completion. | [`FeaturePipelineV2.merge_htf_features_v2`](file:///d:/ant/neural_intelligence/features_v2.py#L388-L410) shifts HTF `available_at = timestamp + tf_minutes` and runs `pd.merge_asof(..., direction="backward")`. Verified by `test_15`. |
| **Split Boundary Horizon Overlap** | V1 `ChronologicalPartitionSplitter` skipped Val->Holdout horizon purge and fell back unpurged if `<50%` remained. | [`ChronologicalPurgedSplitterV2.split`](file:///d:/ant/neural_intelligence/leakage_and_splits.py#L204-L281) enforces `ends < cutoff_ts` and `ts < cutoff_ts` across **both** `Train -> Val` AND `Val -> Holdout` plus `embargo_bars`, raising `LeakageGuardError` instead of unpurged fallback (`test_08`). Observed real purges: `crypto_1h_h4` (`13` + `12`), `forex_1h_h4` (`29` + `32`), `nse_5m_h3` (`28` + `28`). |
| **Normalizer Fit Leakage** | V1 had zero scalers and risking global normalization across datasets. | [`FeaturePreprocessorV2.fit`](file:///d:/ant/neural_intelligence/preprocessing.py#L46-L108) raises `PermissionError` unless `split_name="train"`, serializes parameters non-executably to JSON with SHA-256 verification (`test_09`). |
| **Cross-Market / Scale Leakage & Quotex** | V1 trainers ran with `enforce_market_isolation=False`, pooled `QUOTEX (32 rows)`, and mixed raw INR/USD/BTC prices. | [`IsolatedResearchDataBuilder`](file:///d:/ant/neural_intelligence/data_pipeline.py#L54-L176) blocks `QUOTEX`/`_OTC` (`test_11`), excludes raw nominal prices (`close`, `atr_14`, `ema_*` — verified by `test_01` & `test_17`), segregates each market track into its own Parquet dataset, and isolates sequences per symbol and gap cadence (`test_10`). |
| **Timeframe / Interval Spoofing** | V1 `nse.py` stamped `1d` fallback bars as `"5m"`. | Builder enforces exact uniform `timeframe` column and interval delta lower bound `>= 0.90 * tf_sec` (`test_11`). |
| **Reachable Regime Classification** | V1 `MarketRegimeDetector` made `RANGING` unreachable unless `close == ema_20`. | `classify_regime_v2` reaches `RANGING` whenever `ADX < 20` and volatility is non-extreme (`test_07`), yielding genuine regime diversity across empirical datasets (`24,349` Crypto, `47,270` FX, `10,904` NSE 5m ranging bars). |
| **Inverted Class Indices** | `ml_classifier` (`0=SELL`) vs `calibration_evaluator` (`0=BUY`). | Versioned `ClassMappingAdapter` explicitly converts labels and probability matrices with full validation (`test_04`), keeping V1 tests green (`53 passed`). |

---

## 2. Empirical Parity Verification on Real Market Feeds (`VERIFIED`)

| Track | Symbol Sample Tested | Prefix Warmup Bars | Tail Stepped Bars | Features Checked | Max Absolute Deviation vs Tolerance | Verdict |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **`crypto_1h_h4`** | `CRYPTO:BTCUSDT` (`1h`) | `120` | `480` | All `35` (core + volume) | **`0.0`** (`<= 1e-12..1e-5`) | **PASS** |
| **`forex_1h_h4`** | `FX:EURUSD` (`1h`) | `120` | `380` | `32` core (no vol) | **`0.0`** (`<= 1e-12..1e-5`) | **PASS** |
| **`nse_5m_h3`** | `NSE:TCS` (`5m`) | `120` | `380` | All `35` (core + volume) | **`0.0`** (`<= 1e-12..1e-5`) | **PASS** |
