# JARVIS Phase NI-02 — Remeasured Dataset Volume & Readiness Report

**Directive Phase:** `JARVIS-NI-02` (Section 2.7 & 2.9)  
**Summary Artifact:** [`D:/ant_neural_research/datasets/ni02_corpus_summary.json`](file:///d:/ant_neural_research/datasets/ni02_corpus_summary.json)

---

## 1. Remeasurement of Existing Pre-Program Assets (`VERIFIED`)

Before constructing clean corpora, existing assets inside `D:\ant` were remeasured without mutation:
- [`data/learning/datasets/`](file:///d:/ant/data/learning/datasets): `9` JSON manifests (up to `8,581–8,859` usable samples spanning `26` days) and **`0` Parquet files**.
- [`data/universe/equity_candles_cache.json`](file:///d:/ant/data/universe/equity_candles_cache.json): `27` keys, `~180` `5m` bars each (`4,681` bars total across `~10` trading days).
- [`data/universe/fx_candles_cache.json`](file:///d:/ant/data/universe/fx_candles_cache.json): `4` keys (`EURUSD, EURCHF` + permanently blocked `EURAUD, EURCAD`), `360` `1d` bars each (`1,440` bars with constant placeholder volumes `100k`/`120k`).
- [`data/ledger/prediction_outcomes.jsonl`](file:///d:/ant/data/ledger/prediction_outcomes.jsonl): `14,395` rows -> `11,723` `RESOLVED` (`NSE=11,563`, `FOREX=89`, `CRYPTO=33`, `QUOTEX=32`, `BSE=6`; mixed horizons `300s–86400s`, mostly concentrated on `NSE:IDEA=6,866` & `NSE:TATAGOLD=2,858`). As noted in Section 2.7, irregular asynchronous outcome snapshots **cannot** serve as contiguous candle history.

---

## 2. Isolated Multi-Market OHLCV Corpus Built in NI-02 (`D:/ant_neural_research/datasets/processed/`)

Clean closed historical OHLCV datasets were retrieved into isolated storage (`assert_research_path_isolated`), filtered (`is_closed=True`, zero `.bfill()`, Quotex excluded), featurized (`FEATURES-v2.0.0`), labeled (`CLASS_MAPPING_V2_NEURAL`), and purged across splits:

| Dataset Track | Provenance | Symbols | Calendar Days | Total Rows (`Train / Val / Holdout`) | Purged (`TV / VH`) | Class Dist (`SELL / NEUTRAL / BUY`) | Regimes Covered | Panel `DEFF` & `N_eff` | Strict Time-Block Bound `N_nonoverlap` |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`crypto_1h_h4`** | Binance Public Klines (`1h`) | `3` (`BTC, ETH, SOL`) | **`1,122.71`** (~3.07y) | **`80,838`** (`48,489 / 16,156 / 16,164`) | `13 / 12` | `31,130 / 17,507 / 32,201` | All `5` (`Bull=24k, Bear=27.5k, Range=24.3k, Comp=4.5k, HighVol=476`) | `DEFF=16.85`, **`N_eff=4,798.6`** | `~6,736` non-overlapping `4h` timestamps |
| **`forex_1h_h4`** | Yahoo FX Public OHLC (`1h`) | `7` Approved Pairs | **`1,017.38`** (~2.79y) | **`120,746`** (`72,418 / 24,117 / 24,146`) | `29 / 32` | `37,321 / 45,276 / 38,149` | All `5` (`Bull=34.7k, Bear=38.1k, Range=47.3k, Comp=526, HighVol=125`) | `DEFF=3.21`*, **`N_eff=37,623.7`** (*cross-panel lag underestimate — see note) | `~4,333` non-overlapping `4h` market timestamps |
| **`forex_1d_h3`** | Yahoo FX Public OHLC (`1d`) | `7` Approved Pairs | **`1,751.00`** (~4.8y) | **`8,501`** (`5,077 / 1,678 / 1,698`) | `23 / 22` | `3,317 / 1,850 / 3,334` | `5` (`HighVol=17, Comp=15` very scarce) | `DEFF=2.98`, **`N_eff=2,857.4`** | `~400` non-overlapping `3d` market blocks |
| **`nse_5m_h3`** | Yahoo NSE OHLCV (`5m`) | `8` Nifty Large Caps | **`90.08`** (~60 trade days) | **`34,867`** (`20,892 / 6,945 / 6,970`) | `28 / 28` | `7,607 / 19,973 / 7,287` | `5` (`Bull=11.8k, Bear=10.9k, Range=10.9k`) | `DEFF=25.26`, **`N_eff=1,380.5`** | `~1,450` non-overlapping `15m` blocks over 60d only |
| **`nse_1d_h3`** | Yahoo NSE OHLCV (`1d`) | `8` Nifty Large Caps | **`1,750.00`** (~4.8y) | **`9,456`** (`5,648 / 1,860 / 1,889`) | `25 / 31` | `3,664 / 1,818 / 3,974` | `5` (`Comp=22, HighVol=6` scarce) | `DEFF=26.35`, **`N_eff=358.9`** | `~400` non-overlapping `3d` market blocks |

> **Methodological Precision Note on `forex_1h_h4` vs `crypto_1h_h4`:** On `forex_1h_h4`, panel sorting interleaves `7` correlated USD/EUR pairs at each timestamp, muting adjacent-row lag-1 autocorrelation (`panel DEFF=3.21 -> N_eff=37,623.7`). Conservatively dividing unique `1h` timestamps (`17,332`) by `4h` horizon gives `~4,333` genuinely independent non-overlapping 4h market windows (still `> 40x` larger than `POL-GOV-2026-001`'s 100-observation baseline, and spanning `2.79` years!). Both metrics are used transparently so Transformers are NOT falsely justified by inflated panel row counts.

---

## 3. Architecture Eligibility Matrix & Final NI-02 Decision

| Track | MLP (`ResMLP`) | Sequence (`1D TCN`, `GRU`, `LSTM`) | Transformer (`NI-05`) | Autoencoder (`DAE` OOD) | Multi-Timeframe & Calibration Reliability |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`crypto_1h_h4`** | **READY** | **READY (`1D TCN`, `GRU` / cautious `LSTM`)** | **DEFER / STRICTLY CONDITIONAL** (`N_eff=4,798.6 < 10k` strict threshold) | **READY** (`48.5k` clean train rows across 3 regimes) | **Reliable** (`16,156` Val + `16,164` Holdout across `~16` months unseen `2025-09`–`2026-12`) |
| **`forex_1h_h4`** | **READY** | **READY (`1D TCN`, `GRU`)** | **DEFER / CAUTIOUS COMPACT BENCH ONLY** (`~4,333` non-overlapping market blocks) | **READY** (`72.4k` clean train rows) | **Reliable** (`24,117` Val + `24,146` Holdout; zero volume features cleanly masked) |
| **`nse_5m_h3`** | **READY (Tabular)** | **DEFER (`90d` span < `180d`)** | **DEFER / NOT READY** | **LIMITED (short 60-day macro span)** | Intraday patterns testable vs NSE baseline; macro regime generalization capped by 60-day Yahoo intraday limit |
| **`forex_1d_h3`** | **PARTIALLY READY** | **DEFER** | **REJECT** | **INSUFFICIENT** | `8.5k` rows -> noisy holdout power (`~1.7k` rows across correlated FX) |
| **`nse_1d_h3`** | **INSUFFICIENT (`N_eff=358.9`)** | **NOT READY** | **REJECT** | **NOT READY** | Explicitly excluded from primary neural model training |

### Formal Phase NI-02 Verdict

> ### **`READY FOR EXPERIMENTATION`** *(Scoped specifically to isolated `V2` Parquet corpora: primary tracks **`crypto_1h_h4`** & **`forex_1h_h4`**, plus compact tabular cross-check on **`nse_5m_h3`**, with Transformers deferred/strictly gated and `nse_1d_h3` / Quotex excluded).*

All NI-02 data-governance acceptance gates pass. Authorizing transition to **Phase NI-03 (Isolated Neural Experimentation Environment)**.
