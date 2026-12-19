# QUOTEX PREDICTION ENGINE REPORT

**Directive ID:** `JARVIS-QUOTEX-IMMEDIATE-03`  
**Module:** `D:\ant\intelligence\quotex\quotex_prediction.py` (`QuotexPredictionEngine`, `QuotexPredictionOutput`)

## 1. Complete 15-Field Prediction Contract & Decision Output

Every call to `QuotexPredictionEngine.predict(symbol, timeframe=..., horizon=...)` produces one of **`BUY`**, **`SELL`**, **`HOLD`**, or **`NO_TRADE`**, together with all 15 mandated fields:

1. `instrument` (`QUOTEX:...`)
2. `data_source` (`USER_IMPORTED (5m)` / `(resampled:5m->30m)`)
3. `otc_classification` (`OTC` | `NON_OTC` | `UNKNOWN`)
4. `market_status` (`IMPORTED_HISTORICAL` | `UNAVAILABLE` | `STALE` | `INSUFFICIENT_DATA`)
5. `prediction_timestamp_utc`
6. `prediction_horizon` (`1m`/`5m`/`15m`/`30m`/`1h`/`4h`/`1d`) & `horizon_bars`
7. `expected_expiry_utc` (anchored cleanly to candle timestamp + `horizon_seconds`)
8. `buy_probability`
9. `sell_probability`
10. `confidence` & `confidence_tier` (`HIGH`, `MODERATE`, `LOW`, `INSUFFICIENT`)
11. `market_regime`
12. `supporting_signals`
13. `contradictory_signals`
14. `data_quality`
15. `prediction_explanation`

## 2. Fail-Closed Guarantees & Verified Edge States

- **Quarantine Lock:** `is_live_verified=False`, `execution_prohibited=True`, and `actionable_execution="NO-TRADE (QUARANTINED)"` on all predictions.
- **Unavailable Instrument (`QUOTEX:MSFT_OTC` with no imports):** returned `NO_TRADE / UNAVAILABLE`.
- **Insufficient Bars (`QUOTEX:USDJPY_OTC`, `10` bars < `20` minimum):** returned `NO_TRADE / INSUFFICIENT_DATA`.
- **Stale Series (`stale_after_seconds=60`):** returned `NO_TRADE / STALE`.
- **Valid Historical Series (pre-model & post-model):** `QUOTEX:EURUSD_OTC` returned `HOLD` (40% LOW confidence with conflicting HTF bias) before research bundle loading, and `BUY` (`execution_prohibited=True`, `model_source="qx_otc_5m_15m_20261215T120037Z"`) with an isolated research candidate loaded.
- **Conflicting / Low-Edge Regimes:** automatically downgrade directional signals to `HOLD` without inflating confidence.
