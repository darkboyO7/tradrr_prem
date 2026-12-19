# JARVIS — ACCURACY PROGRESS & STATISTICAL DIAGNOSTIC AUDIT

**Evaluation Discipline:**
- Research Accuracy (`VAL_SELECT`), Locked Out-of-Sample Accuracy (`LOCKED_HOLDOUT`), Non-Overlapping Horizon-Thinned Accuracy, and Net After-Cost Profitability are strictly separated.
- `HOLD / NO_TRADE` calls are reported separately and NEVER counted as directional wins.
- `target_90_achieved = False` across all Stage 1 and Stage 2 runs (`COMPLETED_STAGE2_BELOW_90`).

---

## 1. Stage-over-Stage Progression vs Baseline (`LOCKED_HOLDOUT`)

| Benchmark | Baseline (Phase 1 Cycles 1–8) | MI-V2 Stage 1 (V4 Base + Macro/OrderFlow/Structure) | MI-V2 Stage 2 (+ Lead-Lag, Confluence, Magnitude Weighting) | Net Measured Delta |
|---|---:|---:|---:|---:|
| Best `>= 1,000` Resolved Directional Unit | 53.770% (`C8_PER_TRACK`) | 52.297% (`CRYPTO_1H_H4_4H`) | **54.165%** (`CRYPTO_1H_H4_4H`, `N=4,274`) | **+0.395 pp vs Phase-1 Best; +1.868 pp S1→S2** |
| `CRYPTO_4H_H3_12H` (`>= 1k` samples) | — | 49.471% (SELL collapse) | **52.577%** (`N=1,067`, SELL=56.67%) | **+3.106 pp S1→S2** |
| `NSE_5M_H3_15M` (`>= 1k` samples) | ~49.13% (`C2 NSE`) | 48.604% (`N=3,296`) | **50.924%** (`N=2,380`) | **+2.320 pp S1→S2** |
| `NSE_1H_H4_4H` (Small Sample `N=142`) | — | 49.462% (`N=93`) | **59.859%** (`61.77%` non-overlap, `+9.73 bps`) | **+10.397 pp S1→S2** |
| `FOREX_1D_H3_3D` (`N=355`, `260` non-overlap) | 76.57% Top-20% V3 | 78.591% (`N=369`) | **78.592%** (`80.385%` non-overlap, **`+37.30 bps`**) | **+2.02 pp vs V3 Top-20%** |

---

## 2. Diagnostic Breakdown of Failures & Market Friction

1. **Intraday Short-Horizon Noise Wall (`5m`, `15m`, `1h`):**
   - `NSE_5M_H3_15M` (`50.92%`), `CRYPTO_15M_H4_1H` (`50.63%`), and `FOREX_1H_H4_4H` (`54.69%` @ 14.9% cov; `52.33%` @ 22.4% cov) confirm that adding spot/perp order flow (`taker_buy_base`, `funding_rate`), causal support/resistance sweeps, and daily macro indicators yields real `+1.8 to +3.1 pp` lifts on Crypto `1h`/`4h` and NSE `5m`/`1h`, **but public bar microstructure remains far from deterministic 90% predictability**.
   - Even when `NSE_5M_H3_15M` reaches `55.76%` on `SELL` calls, `12 bps` round-trip equity costs drag 15-minute net win rate down to `27.19%` (`-10.81 bps` expectancy).
2. **Macro + Currency-Strength Signal Strength at Longer Horizons (`FOREX_1D_H3_3D`, `NSE_1H_H4_4H`):**
   - When prediction horizon expands relative to bar noise (`FOREX 1d -> 3d`), **Currency Strength Spread (`fx_quote_strength_24`), Macro Volatility (`macro_vix_5chg`), Real Yields (`macro_real_rate_10y`), Fed Policy Step Distance (`evt_hours_since_rate_shift`), and Price Exhaustion/Rejection Structure (`struct_exhaustion_score`, `upper_wick_ratio`)** lift out-of-sample holdout directional accuracy to **`78.592%` (`[74.03%, 82.54%]` Wilson 95% CI, `80.385%` non-overlapping)** and yield strong positive risk-adjusted expectancy (**`+37.304 bps`**, Profit Factor **`5.675`**, Max Drawdown **`2.732%`**, ECE **`0.01522`**).
   - However, it still falls **11.41 pp short of 90.0%** and contains `355` resolved calls (`< 1,000` sample minimum due to limited 5-year daily bar counts).
3. **Unselective Fallback Failure Mode (`NSE_15M_H4_1H`, `CRYPTO_4H_H3_12H` S1):**
   - On small/skewed `VAL_SELECT` partitions (`NSE_15M` has 253 `VAL_SELECT` bars), extreme `BUY/SELL` imbalance triggered the unselective fallback (`~99.6%` coverage at `44.9%` accuracy). Stage 2 solved the `CRYPTO_4H` collapse (`100%` → `26.86%` cov, `+3.11 pp`), while `NSE_15M` requires longer intraday history (`> 6` months).

---

## 3. Protected Integrity Confirmation

- Production ledgers (`prediction_outcomes.jsonl`, `pending_predictions.jsonl`, `paper_order_ledger.jsonl`), replay store (`token_replay.db`), risk state (`paper_risk_state.json`), and `D:\DualMind\data\dualmind.db` remained **100% byte-identical** (`PROTECTED_MATCH: True`).
