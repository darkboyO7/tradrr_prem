# JARVIS Neural Intelligence — NI-12 Independent Acceptance Audit
## Deliverable 4: Anomaly & OOD Detection Validation (`DAE`)

**Directive:** `JARVIS-NI12-INDEPENDENT-ACCEPTANCE` (Section 4)  
**Models Audited:** `ni_crypto_dae_1h/v1.0.0` (`tau_95 = 0.21225`, `tau_99 = 0.35924`) & `ni_forex_dae_1h/v1.0.0` (`tau_95 = 0.15599`, `tau_99 = 0.26007`) loaded strictly via zero-pickle `NeuralModelRegistry`

---

## 1. Synthetic Pipeline Faults vs. Sequence Corruption vs. Calm False Positives

To avoid mistaking stylized feature perturbation tests for complete pipeline resilience, both registered DAE bundles and upstream feature ingestion were independently tested across **seven failure scenarios**:

| Scenario Tested | Test Construction | `ni_crypto_dae_1h` Result | `ni_forex_dae_1h` Result | Audit Verdict |
| :--- | :--- | :---: | :---: | :--- |
| **1. Injected Feature Shocks** (`±6σ` on 3 channels on Holdout) | Corrupt standardized holdout vectors `[:, :3] ± 6.0` | `AUC = 1.00000`, `FNR@tau99 = 0.00%`, `Clean FPR@tau99 = 1.08%` | `AUC = 1.00000`, `FNR@tau99 = 0.00%`, `Clean FPR@tau99 = 0.30%` | **VERIFIED (Synthetic Fault)** |
| **2. Sequence-Level Frozen OHLC Feed** | Mutate final `15` raw candles to identical flat OHLC, pass through real `FeaturePipelineV2` + DAE | Mean MSE `= 0.26175 >= tau95 (True)` | Mean MSE `= 0.43915 >= tau99 (True)` | **VERIFIED (Real Sequence Freeze)** |
| **3. Sequence-Level Missing Bars (`12`-bar gap)** | Delete `12` consecutive raw hourly bars inside clean window, compute `FeaturePipelineV2` + DAE | Jump bar MSE `= 0.29392 >= tau95 (True)` | Jump bar MSE `= 0.05532 < tau95 (False)` | **LIMITATION IDENTIFIED:** Tabular DAE misses low-vol FX missing-bar gaps; structural timestamp gap checks must handle continuity! |
| **4. Duplicate Candles** | Insert duplicate timestamp into OHLCV sequence before `FeaturePipelineV2` | Hard `ValueError` rejected before inference | Hard `ValueError` rejected before inference | **VERIFIED (Pipeline Gate)** |
| **5. Timestamp `NaT` Corruption** | Inject `pd.NaT` row into raw sequence | Rejected by both `FeaturePipelineV2` & `_candles_to_frame` | Rejected by `_candles_to_frame`, but slipped `FeaturePipelineV2(include_volume=False)` (`NI12-DATA-01`) | **PARTIAL (`shadow_runner` Safe; Direct Call Defect Noted)** |
| **6. Calm `RANGING` Regime False-Positive Rate** | Clean Holdout `regime_v2 == "RANGING"` below median forward return | `FPR@tau95 = 0.38%` (`Clean overall 3.79%`) | `FPR@tau95 = 1.30%` (`Clean overall 2.56%`) | **VERIFIED (Low Alarm Fatigue)** |
| **7. Predictive Capture of Future Top-1% Moves** | Check `mse_t >= tau95` for bars that *subsequently* experience top-1% `|fwd_return|` | `20.99%` flagged | `8.68%` flagged | **HONEST LIMITATION:** DAE detects *present* dislocation, NOT future surprise news shocks |

---

## 2. Verification on Real Historical Holdout Extreme Events (May–Dec 2026)

Independently scanned untouched `HOLDOUT` candles (`16,164` Crypto `1h` bars, `24,146` Forex `1h` bars) for the largest genuine realized 1-hour price shocks (`|log_return_1|` in bps):

| Market | Actual Historical Instrument & UTC Bar | Realized 1h Move | Regime | Measured DAE MSE | Triggered Threshold |
| :--- | :--- | :---: | :--- | :---: | :---: |
| Crypto | `CRYPTO:ETHUSDT` @ `2026-12-05 12:00:00+00:00` | `730.3 bps` | `TRENDING_BEAR` | `0.75251` | **`>= tau_95` & `>= tau_99`** |
| Crypto | `CRYPTO:SOLUSDT` @ `2026-12-04 22:00:00+00:00` | `706.7 bps` | `TRENDING_BEAR` | `0.81648` | **`>= tau_95` & `>= tau_99`** |
| Crypto | `CRYPTO:ETHUSDT` @ `2026-12-04 22:00:00+00:00` | `657.0 bps` | `TRENDING_BEAR` | `0.42242` | **`>= tau_95` & `>= tau_99`** |
| Forex | `FX:USDCHF` @ `2026-09-16 18:00:00+00:00` | `84.6 bps` | `RANGING` | `0.31318` | **`>= tau_95` & `>= tau_99`** |
| Forex | `FX:USDCHF` @ `2026-07-30 13:00:00+00:00` | `80.2 bps` | `TRENDING_BEAR` | `0.25171` | **`>= tau_95`** (`< tau_99`) |
| Forex | `FX:AUDUSD` @ `2026-07-29 18:00:00+00:00` | `68.2 bps` | `RANGING` | `0.25941` | **`>= tau_95`** (`< tau_99`) |

## 3. Audit Distinction Summary

1. Synthetic validation (`Shock` AUC `1.0`) proves sensitivity to out-of-distribution numeric corruption and flat-feed freezes (`0.26–0.44` MSE), **not** universal fault coverage (`12`-bar FX gaps can look locally smooth).
2. Real-world historical shocks (`68–730 bps` 1h dislocations) reliably trigger `tau_95`/`tau_99` with `0.38%–1.30%` quiet `RANGING` FPR, validating the DAE strictly as a **real-time state-anomaly and turbulence flag**, never a directional trade signal or missing-candle substitute.
