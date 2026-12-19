# JARVIS Existing ML, Data & Prediction Architecture Inventory (NI-01)

**Report:** 2 of 8 (`NI01_EXISTING_ML_ARCHITECTURE.md`)  
**Scope:** Directive Sections 3.A–3.G and 11 (Measured Environment & Codebase)

---

## 1. End-to-End Architecture Diagram (`VERIFIED`)

```mermaid
flowchart TD
    MD["Market Data Providers (NSE, BSE, Forex, Crypto, Quotex Import)"] --> MS["MarketStateService (data/market_state.py)"]
    MS --> DQ["9-Point Data Quality Gate (signals/fusion.py)"]
    DQ -->|Fail| NT1["Fail-Closed NO_TRADE"]
    DQ -->|Pass| FE["FeaturePipeline / Incremental (features/pipeline.py)"]
    FE --> PAT["Patterns & Similarity (analysis/patterns.py)"]
    FE --> REG["MarketRegimeDetector / QuantitativeEngine"]
    FE --> ML["ContinuousLearningController -> models_store/ (Currently None: is_production_ready=False)"]
    PAT --> FUS["SignalFusionEngine (ml=0.40, tech=0.35, pattern=0.25)"]
    REG --> FUS
    ML -.->|"None -> Uncalibrated Composite Only"| FUS
    FE --> TECH["TechnicalSignalGenerator"]
    TECH --> FUS
    FUS --> GATE["Stage 10.1 Session & Freshness Gate"]
    GATE --> FC["ProbabilisticForecastingEngine (signals/forecast.py)"]
    FC --> LED["PredictionLedgerService (pending_predictions.jsonl -> prediction_outcomes.jsonl)"]
    GATE --> RE["RiskEngine.evaluate_trade (risk/engine.py)"]
    RE -->|"Mints HMAC RiskApprovalToken (if NOT Quotex)"| PE["PaperTradingEngine / ForexPaperTradingEngine"]
    GATE -.->|"HTTP GET Read-Only Bridge (/api/v1/bridge/*)"| DM["DualMind Advisory (critique_engine.py - Never Approves Orders)"]
```

---

## 2. Subsystem Inventory (Directive Sections 3.A–3.G)

### 3.A Market-Data Infrastructure (`VERIFIED`)

| Component | File / Symbol | Observed Behavior & Gaps | Status |
| :--- | :--- | :--- | :---: |
| **Live State Cache & Normalizer** | [`MarketStateService`](file:///d:/ant/data/market_state.py#L695-L815) | `on_candle` (`L774-L782`) converts `Candle` objects into minimal 6-key dicts (`timestamp, open, high, low, close, volume`), stripping `is_closed`, `source_provider`, `source_interval`, `source_state`, and `retrieved_at`. `get_candles_snapshot` (`L810-L815`) silently substitutes `rolling_candles_5m` or `1m` if the requested timeframe buffer is empty. | **`VERIFIED`** |
| **NSE / BSE Historical Fetch** | [`NSEDataProvider.fetch_historical_candles_sync`](file:///d:/ant/data/ingestion/nse.py#L545-L639) | Attempts intraday interval (`5m`), then silently falls back to `("1y", 1440)` (`L579-L581`), tagging daily bars with `timeframe=timeframe` and `source_interval=timeframe` (`L613, L622`), mislabeling daily candles as intraday `"5m"`. | **`VERIFIED`** |
| **Forex Market Data Provider** | [`ForexDataProvider`](file:///d:/ant/data/ingestion/forex.py#L33-L100) | Enforces `validate_forex_candle` and `validate_candle_sequence` (`L60-L87`, strict monotonic UTC timestamps, `>=300s` for `5m` and `>=20h` for `1d`), separates ECB daily reference rates (`1d`) from `5m` intraday feeds, and fails closed on intraday outages (`L617-L656`). | **`VERIFIED`** |
| **Forex Data Contract** | [`ForexCandleContractV1`](file:///d:/ant/data/contracts/forex_contract.py#L21-L100) | Approves 7 pairs (`EURUSD, GBPUSD, USDCHF, AUDUSD, USDCAD, EURGBP, EURCHF`), permanently blocklists `EURAUD` and `EURCAD` (`L24-L27`), distinguishes `MID/BID/ASK/REFERENCE_FIXING` (`PriceBasis`, `L30-L35`). | **`VERIFIED`** |
| **Quotex Quarantine Adapter** | [`QuotexMarketDataProvider`](file:///d:/ant/market_data/providers/quotex/provider.py#L41-L90), [`data/ingestion/quotex.py`](file:///d:/ant/data/ingestion/quotex.py#L1-L15) | `is_live_data_available()` permanently returns `False` (`L87-L89`). `MarketStateService.derive_feed_state` (`L214-L219, L301-L306`) marks unimported Quotex as `UNAVAILABLE` and imported CSV/JSON as `CACHED`/`HISTORICAL` without proxy substitution. | **`VERIFIED`** |
| **On-Disk Candle History** | [`data/historical_candles/`](file:///d:/ant/data/historical_candles), [`data/universe/quotex/`](file:///d:/ant/data/universe/quotex) | Only `1` file exists in `data/historical_candles/`, `1` file in `data/research/`, and `candles/` + `import_history.jsonl` in `data/universe/quotex/`. Multi-year clean fixed-cadence OHLCV archives are `NOT PRESENT`. | **`VERIFIED`** |

---

### 3.B Feature Engineering Infrastructure (`VERIFIED`)

JARVIS maintains **five distinct, unaligned feature calculation paths** across training, live inference, tick updates, scanning, and Forex:

| Path | File / Line Ref | Feature Count & Mechanics | Parity / Normalization Issues |
| :--- | :--- | :--- | :--- |
| **1. Batch Pipeline** | [`FeaturePipeline.compute_all_features`](file:///d:/ant/features/pipeline.py#L36-L78) | Generates **`116` columns** across OHLCV + price, trend, momentum, volatility, volume, and structure; optional microstructure. `merge_multi_timeframe_features` (`L100-L166`) shifts HTF bars by `timeframe_minutes` via `pd.merge_asof(..., direction="backward")` for zero HTF lookahead. | Emits `"macd_line"` (`features/momentum.py:86`), **NOT** `"macd"`. Uses `.fillna(0.0)` post-concat (`L77`). Zero feature scaling/standardization. |
| **2. Incremental Tick Engine** | [`IncrementalFeatureCalculator.update_active_bar`](file:///d:/ant/features/incremental.py#L15-L200) | Sub-ms active-bar updates using penultimate bar state (`penultimate_row`). | `volatility_ratio` = `atr_14 / prev_atr` (`1-bar` ratio, `L82`) vs batch `atr_14 / atr_100` ([`volatility.py#L109-L111`](file:///d:/ant/features/volatility.py#L109-L111)); `bb_squeeze` uses `< 1.5*atr_14` (`L94`) vs 50-bar quantile 20% (`volatility.py:104-106`); cold-seeds `macd_fast`/`macd_slow` with `c_prev` (`L120-L121`); uses `shift(1).bfill()` in ADX warmup (`L156`). |
| **3. Training Dataset Engine** | [`PointInTimeFeatureEngine`](file:///d:/ant/learning/dataset.py#L50-L161) / [`compute_features`](file:///d:/ant/learning/dataset.py#L481-L708) | Defines **`51` features** (`ALL_CANONICAL_FEATURES`, schema `"v1.2.0"`). Computes OHLCV indicators directly inside `learning/dataset.py`. | Emits `"macd"` (`L544`); computes cumulative unreset VWAP across concatenated rows (`L606-L608`); computes 3-class `volatility_regime` `{0,1,2}` (`L630`) vs 4-class `{0,1,2,3}` in `volatility.py:114-118`; hardcodes IST hours for `session_phase` (`L663-L669`); hardcodes `beta_to_market = 1.0` (`L643`) & static `spread_bps` (`L598`); uses `.bfill()` (`L506-L556`). |
| **4. Live Fusion Snapshot & Typed Contract** | [`FEATURE_SCHEMA_V1`](file:///d:/ant/features/contracts.py#L341-L364) (`22` cols), [`feature_snapshot`](file:///d:/ant/signals/fusion.py#L1259-L1283) (`23` cols), [`MarketScannerService`](file:///d:/ant/signals/scanner.py#L728-L739) (`10` cols) | Typed `validate_feature_dataframe` / `validate_feature_dict` exist (`contracts.py:367-444`), but `LightGBMPredictor._prepare_features(strict=False)` ignores strict validation and silently zero-fills missing columns (`ml_classifier.py:186-194`). `scanner.py` fills missing values from single TradingView snapshots (`log_return_5 = chg_val/100`). | `signals/fusion.py:1267` calls `latest_row.get("macd", 0.0)` against `FeaturePipeline`'s `macd_line`, receiving `0.0`! `paper_trading/worker.py:633` manually patches `feat["macd"] = feat["macd_line"]`. |
| **5. Forex Feature Extractor** | [`ForexFeatureExtractor`](file:///d:/ant/forex/prediction/features.py#L20-L110) | Defines **`17` dimensionless/normalized FX features** (`log_ret_*`, `natr_14`, `rsi_norm`, `macd_norm`, `adx_norm`, `di_spread`, `dist_to_ema*`). | Well-designed scale invariance, yet completely disconnected from `models/` and `learning/`. |

**Normalization & Scaling (`NOT PRESENT`):** Neither `FeaturePipeline`, `PointInTimeFeatureEngine`, `LightGBMPredictor`, nor any pipeline saves or applies a train-fitted `StandardScaler` / `RobustScaler` / `QuantileTransformer`. Models in `models_store/lgbm_candidate_v20261020_044046` consume nominal unscaled INR/USD/FX price levels (`close, ema_9, ema_20, ema_50, atr_14`).

---

### 3.C Existing ML Models, Calibration & Registry (`VERIFIED`)

| Class / Asset | File Location | Architecture & Task | State & Verified Defects |
| :--- | :--- | :--- | :--- |
| **`BasePredictorModel` / `ModelMetadata`** | [`models/base.py`](file:///d:/ant/models/base.py) | Abstract contract (`fit`, `predict`, `predict_proba`, `get_feature_importance`, `save`, `load`); `ModelPrediction` (`action, probability, expected_return, horizon_bars, raw_scores, metadata`). | Expects tabular `pd.DataFrame` `(N, F)`; no `lookback_bars`, `scaler`, `calibrator`, `framework_version`, or sequence tensor interface. |
| **`LightGBMPredictor`** | [`models/ml_classifier.py`](file:///d:/ant/models/ml_classifier.py) | 3-class GBDT (`0=SELL, 1=NEUTRAL, 2=BUY`). Default `10` features (`L98-L101`); heuristic `expected_return = (p_buy - p_sell) * 0.02` (`L368`). `save/load` via `joblib` + SHA-256. | `_prepare_features(strict=False)` zero-fills missing features (`L193`); 2-class fit mixes uniform prior with `BAYESIAN_PRIOR_ALPHA=0.15` (`L312-L322`); `load()` skips SHA-256 check when `metadata.sha256_hash` is `None` (`L445`), which occurs with `train_multiclass_model.py` outputs using `"model_sha256"` (`metadata.json:30`). |
| **`EnsemblePredictorModel`** | [`models/ensemble.py`](file:///d:/ant/models/ensemble.py) | Weighted probability average + prediction variance dampening (`disagreement_dampening=0.50`, capped `0.40`, into `NEUTRAL`). | **Broken `load()` (`L251-L272`):** Loads `metadata.json` ONLY and sets `sub_models=[]`, leaving `is_fitted=False` and emitting uniform `[1/3, 1/3, 1/3]`! |
| **Statistical Baselines** | [`models/statistical.py`](file:///d:/ant/models/statistical.py) | `StatisticalBaselineModel` (4 rules, `fit` mutates input `X[feat]=0.0`), `MajorityClassBaselineModel` (`prior >= 0.55`), `UniformRandomBaselineModel` (`1/3`). | Last two do not implement `save()`/`load()`. Useful as null benchmarks after fixing `fit()` mutation. |
| **`ForexPredictionEngine`** | [`forex/prediction/engine.py`](file:///d:/ant/forex/prediction/engine.py) | Deterministic rule scorecard (`[-100, +100]`) -> sigmoid `1/(1 + exp(-score/25.0))` (`L183`). | Does NOT invoke any `models/` ML classifier. |
| **`ModelRegistry`** | [`models/registry.py`](file:///d:/ant/models/registry.py) | Saves/loads `models_store/{model_id}/{version}/` and logs to DB (`register_model_in_db`). | Hardcodes dispatch for ONLY 4 classes (`L76-L88`); raises `ValueError` on `EnsemblePredictorModel` or neural models; does NOT verify `is_production_ready` on load. |
| **Calibration Artifacts** | Entire `models/` & `learning/` trainers | **None in training/registry.** Only offline script `CalibratedClassifierCV` exists; `PaperTradingWorker` applies post-softmax log scaling `FROZEN_TEMPERATURE=1.9615` (`paper_trading/worker.py:64, 638-640`). | [`desktop/main_window.py#L347`](file:///d:/ant/desktop/main_window.py#L347) fallback UI displays `"calibration": "isotonic"` despite **zero** isotonic calibration existing (`NOT PRESENT`). |

**On-Disk Artifact Reality (`VERIFIED`):**
- `models_store/`: `48` subdirectories (`49` `metadata.json` files), **`0` production-ready (`is_production_ready: false` across all 49)**, `lgbm_champion_v1.0/v1.0.0/` is empty.
- `models_store/lgbm_multiclass_candidate/v20261022_012518/accuracy_evaluation_report.json`: `10` features, `train=1,493`, `oos=637`, `42.23%` 3-class OOS accuracy (`95%` Wilson CI `[38.45%, 46.10%]`), `walk_forward_metrics.mean_fold_accuracy_pct: 38.44%`, `std: 6.01%`, rejected against unrealistic `target_accuracy_hurdle: 0.95`.
- `models/candidates/`: `109` pickled `.joblib` files; latest candidate `lgbm_candidate_v20261104_170728_b2c93b` in `shadow_candidates.json` scored `30.64%` val accuracy (`Brier=0.9253, ECE=0.4699`) and `19.91%` untouched holdout accuracy (`Brier=0.8069, ECE=0.3313, PF=0.47`).

---

### 3.D Verified End-to-End Prediction Pipeline Call Trace (`VERIFIED`)

1. **Ingress (`desktop/` & `api/`):**
   - [`ServiceController.evaluate_instrument`](file:///d:/ant/desktop/service_controller.py#L440-L539) or [`POST /signals/evaluate`](file:///d:/ant/api/main.py#L1485) / `GET /forecast/{symbol}` (`L3779`) invokes [`run_live_intelligence_pipeline`](file:///d:/ant/signals/fusion.py#L707-L1540).
2. **Market State & Tip Mutation (`signals/fusion.py:1007-1106`):**
   - Calls `MarketStateService.ensure_instrument_state` and runs 9-point `DataQualityGate`.
   - Overwrites trailing bar close (`df.loc[df.index[-1], "close"] = price`, `L1053-L1055`) before computing features.
3. **Features, Similarity & Regime (`L1215-L1288`):**
   - Computes batch or incremental features (`L1084` / `L1223`), scans patterns (`L1224`), classifies regime (`L1227-L1230`), runs `HistoricalPatternSimilarityEngine` (`L1248-L1256`).
4. **ML Inference (`L1290-L1337`):**
   - Selects strategy name string (`INSTRUMENT_SPECIFIC` -> `GLOBAL_BASELINE`), then ignores it and calls `ContinuousLearningController.get_instance().get_active_champion_model()` (`L1322-L1323`). Fails closed (`ml_pred = None`) because no model is production-ready.
5. **Composite Fusion & Entropy Gate (`L440-L620, 1371-1434`):**
   - `SignalFusionEngine.fuse` sums weighted heuristics (`ml=0.40, tech=0.35, pattern=0.25`) + dev-day + MTF + regime + microstructure minus spread penalty.
   - Normalizes via `raw_nt = max(0.10, 1.0 - (raw_b + raw_s))` (`L519-L526`), computes normalized Shannon entropy (`L530-L533`), checks contradiction (`L542-L547`) and `Stage 10.1` session/feed gate (`L1397-L1434`).
6. **Multi-Horizon Forecast & Ledger Recording (`L1437-L1464`, [`signals/forecast.py#L207-L275`](file:///d:/ant/signals/forecast.py#L207-L275)):**
   - `ProbabilisticForecastingEngine` compresses `ml_prob_up` (`raw_scores["buy"]`) into binary `p_up`/`1 - p_up` adjustment (`L208-L210`), breaking 3-class calibration.
   - Logged via [`PredictionLedgerService.record_forecast`](file:///d:/ant/desktop/service_controller.py#L527) (excluding Quotex, `L512-L513`).
7. **Risk Boundary & Token Signing ([`risk/engine.py#L220-L743`](file:///d:/ant/risk/engine.py#L220-L743), [`core/tokens.py#L727-L785`](file:///d:/ant/core/tokens.py#L727-L785)):**
   - `RiskEngine.evaluate_trade` blocks Quotex/OTC/proxies (`L234`), checks drawdown/cooldown/spread/R:R/friction/USD FX sizing, asserts `assert_risk_token_policy_enforced()`, and signs HMAC-SHA256 `RiskApprovalToken`.
   - **Lineage Bug:** `FinalSignalDecision` ([`signals/fusion.py#L41-L66`](file:///d:/ant/signals/fusion.py#L41-L66)) omits `prediction_id`, `model_id`, `calibrated_confidence`, and `timeframe`, causing Pydantic `extra='ignore'` to discard `prediction_id` passed by `PaperTradingWorker` (`worker.py:846, 923`) and `issue_manual_approval_token` (`risk/engine.py:732`). Thus `token.prediction_id` (`risk/engine.py:660`) evaluates to `""`.
8. **Paper Execution & Outcome Evaluation:**
   - [`PaperTradingEngine.process_approved_signal`](file:///d:/ant/paper_trading/engine.py#L1751-L1850) and [`ForexPaperTradingEngine.open_position`](file:///d:/ant/forex/paper/execution.py#L236-L414) refuse execution if `require_risk_token=False` or token fails replay/canonical checks.
   - Independent parallel path [`PredictionIntelligenceEngine`](file:///d:/ant/signals/prediction_engine.py#L350-L551) outputs frozen `PredictionRecordV2` (used with `QuantitativeEngine`, not main live worker).

---

### 3.E Existing Market-Regime Intelligence (`VERIFIED`)

| Engine | Classes / States | Verified Defects |
| :--- | :--- | :--- |
| **`MarketRegimeDetector`** ([`analysis/regime.py#L18-L200`](file:///d:/ant/analysis/regime.py#L18-L200)) | 3-axis enum (`TrendRegime` 5 states x `VolatilityRegime` 4 states x `VolumeRegime` 4 states). | `elif close > ema_20: WEAK_BULL` and `elif close < ema_20: WEAK_BEAR` (`L75-L89, L144-L157`) make **`TrendRegime.RANGING` mathematically unreachable** unless `close == ema_20` exact float equality! Also maps `vol_ratio` from incompatible incremental/batch formulas. |
| **`QuantitativeEngine`** ([`analysis/quantitative_engine.py#L45-L343`](file:///d:/ant/analysis/quantitative_engine.py#L45-L343)) | 9-state `CanonicalMarketRegime` (`STRONG_BULLISH`..`UNCERTAIN`) with `MIN_WARMUP_BARS=35`, `FULL_WARMUP_BARS=200`. | Only used by `PredictionIntelligenceEngine`, not `SignalFusionEngine` or `CandidateModelTrainer`. |
| **Dataset Builder Regimes** ([`learning/dataset.py#L628-L635`](file:///d:/ant/learning/dataset.py#L628-L635)) | 3-value `volatility_regime` `{0,1,2}` and synthetic `regime_code = vol*10 + (trend+1)`. | Semantic collision with `analysis/regime.py`'s 4-state `volatility_regime` `{0,1,2,3}` and string `regime_code`. |

---

### 3.F Continuous Learning & Governance (`VERIFIED`)

- **Fragmentation across 4 modules:** [`ContinuousLearningController`](file:///d:/ant/learning/controller.py), [`AutonomousLearningOrchestrator`](file:///d:/ant/learning/orchestrator.py), [`ModelGovernor`](file:///d:/ant/learning/governance.py), and [`ModelRegistryGovernance`](file:///d:/ant/learning/model_registry_governance.py) manage disjoint state files (`learning_controller_state.json`, `shadow_candidates.json`, `model_evaluations_ledger.jsonl`, `model_registry_manifest.jsonl`, `models_store/`).
- **Critical bugs:**
  1. `controller.py:1433`: `if qualifies and not (getattr(self, "auto_promote", False) or force):` allows `force=True` to bypass governance and auto-promote.
  2. `orchestrator.py:675-693`: Stage 7/8 fits an ad-hoc unpurged 70/30 `LightGBMPredictor` to score comparison metrics instead of evaluating the `CandidateModelTrainer` candidate produced in Stage 6.
  3. `orchestrator.py:898-917`: `grant_promotion_approval` loads unhashed `joblib` pickling into memory (`ctrl.active_champion_model`) without persisting `is_production_ready=True` to `models_store/` (reverts on restart).
  4. `trainer.py:936`: Dumps full Python pickled `LightGBMPredictor` without SHA-256 hash verification.
  5. `accuracy_evaluator.py:400`: Sets `target_accuracy = 0.95` (95% multiclass market direction accuracy), which is statistically unrealistic in financial time series and blocks objective calibration-focused gate evaluation (`POL-GOV-2026-001` in `paper_trading/evaluator.py:1-10` vs `model_registry_governance.py:184-187`).

---

### 3.G DualMind Bridge Architecture (`VERIFIED`)

- **Transport & Security ([`bridge/router.py#L180-L199`](file:///d:/ant/bridge/router.py), [`bridge/security.py#L30-L39`](file:///d:/ant/bridge/security.py)):** Strictly loopback-bound (`127.0.0.1`/`localhost`/`::1`), HTTP `GET`-only middleware, bearer token scope enforcement blocking `trade:execute`, `order:submit`, `model:promote`, `learning:mutate`, `approval:grant`, `admin:*`.
- **Advisory Enforcement ([`signals/critique_evaluator.py#L135-L224`](file:///d:/ant/signals/critique_evaluator.py)):** Forces `effective_action = original_action`, `trade_authorized = False`, and runs deterministic regex factual integrity validation (`_audit_factual_integrity`).
- **DualMind Critique Engine ([`D:/DualMind/intelligence/critique_engine.py#L63-L341`](file:///d:/DualMind/intelligence/critique_engine.py)):** Sanitizes prompt-injection tags (`_DELIM_ESCAPE_RE`, `_SYSTEM_OVERRIDE_LINE_RE`), honestly tags heuristic fallback vs LLM execution (`provenance="HEURISTIC_CRITIQUE"`, `is_llm_execution=False` vs `LLM_CRITIQUE` when `tokens > 0`).
- **Strict Schema Boundary (`VERIFIED`):** Both [`D:/ant/bridge/schemas.py#L17`](file:///d:/ant/bridge/schemas.py) (`BridgeBaseModel`) and [`D:/DualMind/integrations/jarvis_schemas.py#L18`](file:///d:/DualMind/integrations/jarvis_schemas.py) (`JarvisBridgeBaseModel`) specify `ConfigDict(extra="forbid")`. Passing new neural fields without coordinated schema versioning (`V2`) will raise Pydantic validation errors!
- **Static Impact Benchmark Bug ([`learning/dualmind_impact_experiment.py#L94-L227`](file:///d:/ant/learning/dualmind_impact_experiment.py)):** `run_comparative_study()` ignores the empirical simulation on input `df` and returns hardcoded static accuracy figures (`56.80%`, `63.20%`, `64.10%`).
