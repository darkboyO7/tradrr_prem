# JARVIS — SEPARATED MULTI-HORIZON PREDICTION ARCHITECTURE & RESULTS

**Module:** [`D:\ant\intelligence\market_experts.py`](file:///D:/ant/intelligence/market_experts.py) (`MULTI_HORIZON_EXPERIMENTS`, `evaluate_separated_market_horizon_unit`)  

In strict compliance with Directive Section 5, **incompatible markets and horizons are never pooled into one combined accuracy score**. Each `(Market, BarTimeframe, Horizon)` cell trains its own scaler, Train-only feature selector, Markov state-transition matrix, Quantile regressors (`Q20`, `Q50`, `Q80`), tree/neural stack, `VAL_FIT` calibrator/meta-labeler, and `VAL_SELECT` threshold policy, producing an independent contract (`BUY/SELL/NO_TRADE`, `expected_return_bps`, `[Q20, Q80]` bounds, `market_regime`, `expiry`, `data_quality`) evaluated once on `LOCKED_HOLDOUT`.

---

## 1. Complete Separated Multi-Horizon Performance Matrix (`LOCKED_HOLDOUT`)

| Unit ID | Market / TF → Horizon | Stage | ValSelect (Research) | Holdout Acc % | BUY Acc % (`N`) | SELL Acc % (`N`) | `HOLD` | Resolved (`Cov %`) | Non-Overlap Acc (`N`) | Net Win % | Net Exp (bps) | Gate `N>=1k & Cov>=20%` |
|---|---|---:|---:|---:|---|---|---:|---|---:|---:|---:|---|
| `CRYPTO_15M_H4_1H` | CRYPTO `15m → 1h` | S1 | 55.18% | **50.631%** | 49.78% (1,131) | 51.17% (1,802) | 4,780 | 2,933 (38.03%) | 52.72% (404) | 41.19% | -15.95 | PASS (`Acc < 90%`) |
| `CRYPTO_15M_H4_1H` | CRYPTO `15m → 1h` | S2 | 55.61% | **48.742%** | 48.08% (1,460) | 49.27% (1,839) | 4,414 | 3,299 (42.77%) | 47.26% (438) | 39.53% | -16.70 | PASS (`Acc < 90%`) |
| `CRYPTO_1H_H4_4H` | CRYPTO `1h → 4h` | S1 | 54.37% | **52.297%** | 49.76% (1,465) | 52.96% (5,566) | 9,109 | 7,031 (43.56%) | 51.89% (2,482) | 44.80% | -11.47 | PASS (`Acc < 90%`) |
| **`CRYPTO_1H_H4_4H`** | CRYPTO `1h → 4h` | **S2** | 54.44% | **54.165%** | 48.73% (1,615) | **57.47%** (2,659) | 11,866 | **4,274 (26.48%)** | **53.23% (1,747)** | 47.40% | -7.05 | **BEST QUALIFIED** |
| `CRYPTO_4H_H3_12H` | CRYPTO `4h → 12h` | S1 | 47.26% | **49.471%** | 49.47% (3,972) | — (0) | 0 | 3,972 (100.0%) | 49.47% (3,972) | 45.52% | -20.67 | S1 SELL Collapse |
| `CRYPTO_4H_H3_12H` | CRYPTO `4h → 12h` | S2 | 53.12% | **52.577%** | 52.06% (947) | 56.67% (120) | 2,905 | 1,067 (26.86%) | 52.58% (1,067) | 48.74% | -23.39 | PASS (`Acc < 90%`) |
| `CRYPTO_1D_H3_3D` | CRYPTO `1d → 3d` | S1 | 57.14% | **42.336%** | 34.00% (100) | 64.87% (37) | 406 | 137 (25.23%) | 37.50% (72) | 41.61% | -163.09 | Small Sample (`N<1k`) |
| `CRYPTO_1D_H3_3D` | CRYPTO `1d → 3d` | S2 | 64.71% | **51.440%** | 30.00% (30) | 54.46% (213) | 300 | 243 (44.75%) | 47.75% (111) | 50.21% | **+46.68** | Small Sample (`N<1k`) |
| `FOREX_1H_H4_4H` | FOREX `1h → 4h` | S1 | 53.21% | **54.687%** | 55.59% (2,459) | 52.48% (1,008) | 19,824 | 3,467 (14.89%) | 55.37% (1,416) | 34.73% | -3.14 | Below 20% Cov |
| `FOREX_1H_H4_4H` | FOREX `1h → 4h` | S2 | 54.87% | **52.330%** | 52.06% (3,834) | 53.08% (1,381) | 18,076 | 5,215 (22.39%) | 51.83% (2,354) | 33.96% | -3.69 | PASS (`Acc < 90%`) |
| `FOREX_4H_H3_12H` | FOREX `4h → 12h` | S1 | 51.75% | **52.293%** | 51.55% (1,715) | 59.34% (182) | 4,137 | 1,897 (31.44%) | 52.29% (1,897) | 41.75% | -3.55 | PASS (`Acc < 90%`) |
| `FOREX_4H_H3_12H` | FOREX `4h → 12h` | S2 | 49.21% | **50.422%** | 49.97% (1,433) | 53.30% (227) | 4,374 | 1,660 (27.51%) | 50.42% (1,660) | 40.60% | -4.49 | PASS (`Acc < 90%`) |
| `FOREX_1D_H3_3D` | FOREX `1d → 3d` | S1 | 77.39% | **78.591%** | 78.79% (231) | 78.26% (138) | 1,143 | 369 (24.40%) | 78.57% (266) | 76.69% | +35.78 | Small Sample (`N<1k`) |
| **`FOREX_1D_H3_3D`** | FOREX `1d → 3d` | **S2** | 76.67% | **78.592%** | **79.75%** (158) | **77.67%** (197) | 1,157 | **355 (23.48%)** | **80.39% (260)** | **76.90%** | **+37.30** | **PEAK ACC (`N<1k`)** |
| `NSE_5M_H3_15M` | NSE `5m → 15m` | S1 | 55.55% | **48.604%** | 47.89% (3,036) | 56.92% (260) | 2,945 | 3,296 (52.81%) | 48.35% (1,274) | 25.12% | -11.71 | PASS (`Acc < 90%`) |
| `NSE_5M_H3_15M` | NSE `5m → 15m` | S2 | 57.17% | **50.924%** | 48.93% (1,686) | 55.76% (694) | 3,861 | 2,380 (38.13%) | 52.18% (1,010) | 27.19% | -10.81 | PASS (`Acc < 90%`) |
| `NSE_15M_H4_1H` | NSE `15m → 1h` | S1 | 49.64% | **44.846%** | 44.75% (2,036) | 63.64% (11) | 2 | 2,047 (99.90%) | 43.75% (176) | 35.42% | -13.15 | Unselective Fallback |
| `NSE_15M_H4_1H` | NSE `15m → 1h` | S2 | 49.59% | **44.902%** | 44.76% (2,031) | 77.78% (9) | 9 | 2,040 (99.56%) | 43.75% (176) | 35.44% | -13.10 | Unselective Fallback |
| `NSE_1H_H4_4H` | NSE `1h → 4h` | S1 | 70.59% | **49.462%** | 36.36% (11) | 51.22% (82) | 347 | 93 (21.14%) | 54.10% (61) | 46.24% | -11.78 | Small Sample (`N<1k`) |
| `NSE_1H_H4_4H` | NSE `1h → 4h` | S2 | 61.54% | **59.859%** | 33.33% (21) | 64.46% (121) | 298 | 142 (32.27%) | **61.77% (68)** | **53.52%** | **+9.73** | Small Sample (`N<1k`) |
| `NSE_1D_H3_3D` | NSE `1d → 3d` | S1 | 53.39% | **48.598%** | 42.32% (241) | 51.06% (615) | 824 | 856 (50.95%) | 50.84% (476) | 46.96% | -31.53 | Small Sample (`N<1k`) |
| `NSE_1D_H3_3D` | NSE `1d → 3d` | S2 | 56.08% | **48.107%** | 40.39% (52) | 49.12% (397) | 1,231 | 449 (26.73%) | 50.92% (271) | 46.99% | -33.18 | Small Sample (`N<1k`) |

---

## 2. Supported vs Unsupported Horizons Audit

- **Supported Today:**
  - `CRYPTO`: `15m -> 1h` (Spot+Perp order flow), `1h -> 4h`, `4h -> 12h`, `1d -> 3d`.
  - `FOREX`: `1h -> 4h`, `4h -> 12h`, `1d -> 3d`.
  - `NSE`: `5m -> 15m`, `15m -> 1h`, `1h -> 4h`, `1d -> 3d`.
- **Currently Unsupported (Explicitly Excluded):**
  - `1m` candles (absent from verified historical repositories), Forex tick/L2 depth history, NSE `5m` multi-year (>60-day) backfill (public intraday archives truncate at 60 days, keeping resampled `NSE 1h -> 4h` at 440 holdout rows).
