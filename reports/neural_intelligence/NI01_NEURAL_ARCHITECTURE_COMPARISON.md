# JARVIS Neural Network Compatibility & Architecture Comparison (NI-01)

**Report:** 4 of 8 (`NI01_NEURAL_ARCHITECTURE_COMPARISON.md`)  
**Scope:** Directive Section 4 (Architecture-by-Architecture Evaluation vs Verified Constraints)

---

## 1. JARVIS Baseline Constraints Governing Architecture Selection (`VERIFIED`)

Any neural model proposed for JARVIS must operate within empirically verified system constraints:
1. **Available Data Reality:** Only `~8,581` usable mixed-market ledger observations (`~26` calendar days) currently exist in manifests, with `0` `.parquet` datasets on disk and only `1` historical candle file in `data/historical_candles/`. Even after Phase NI-02 remediation and historical bar ingestion, financial `5m`/`15m`/`1h` corpora per market are typically in the `10^4–10^5` bar range (`~10k–150k` samples per symbol/market over 1–3 years) — orders of magnitude smaller than NLP/vision pretraining corpora and characterized by very low signal-to-noise ratios (`SNR`).
2. **Hardware Ceiling:** Inference in live/desktop paper pipelines (`ServiceController`, `PaperTradingWorker`) runs inside a PySide6 + FastAPI desktop process sharing **15.34 GB RAM** (`5.91 GB` free) on an **AMD Ryzen 5 5600H**. Training experiments in NI-03..05 can leverage the **RTX 3050 Laptop GPU** (`4096 MiB` VRAM), capping practical batch sizes and parameter counts.
3. **Contract Constraints:** Existing ML ([`models/base.py`](file:///d:/ant/models/base.py)) outputs 3-class probabilities `[0=SELL, 1=NEUTRAL, 2=BUY]` + `expected_return` + horizon metadata. Production serving must support deterministic, bounded-latency CPU inference (`< 10 ms` per bar target) without freezing the desktop UI.

---

## 2. Detailed Comparison Across All Six Required Architectures

### 4.1 Multilayer Perceptron (MLP / Residual Tabular MLP)

| Assessment Criterion | Analysis Grounded in JARVIS Reality |
| :--- | :--- |
| **Compatibility with Existing Engineered Features** | **HIGHEST.** Directly consumes tabular vectors from a unified `v2.0.0` stationarized schema (`~25–45` dimensionless indicators + cyclical/session/MTF `htf_*` features merged via `merge_multi_timeframe_features`), maintaining `(N, F)` DataFrame compatibility with `BasePredictorModel`. |
| **Classification & Regression Tasks** | Supports both 3-class `[SELL, NEUTRAL, BUY]` calibrated softmax heads AND dual-head outputs (classification logits + Huber/quantile expected-return magnitude regression), fixing `LightGBMPredictor`'s synthetic heuristic `expected_return = (p_buy - p_sell) * 0.02` ([`ml_classifier.py#L368`](file:///d:/ant/models/ml_classifier.py#L368)). |
| **Multi-Timeframe Feature Combinations** | Natively consumes point-in-time MTF features (`htf_15m_*`, `htf_1h_*`, `htf_4h_*`) computed by [`FeaturePipeline.merge_multi_timeframe_features`](file:///d:/ant/features/pipeline.py#L100-L166) without needing variable-rate multi-clock sequence tensors. |
| **Training-Data Requirements** | Moderate (`5,000–50,000+` clean regime-diverse samples per market). With compact width (`64–128` hidden units, 2–3 residual layers, `~10k–40k` params), weight decay (`L2`), Dropout (`0.2–0.4`), and early stopping, over-parameterization can be controlled. |
| **Inference Latency & Compute** | Training: seconds to <2 minutes per fold on RTX 3050 / Ryzen 5 5600H. Inference: **< 0.3 ms** per sample on single-thread CPU / ONNX Runtime (virtually zero RAM overhead). |
| **Comparison vs LightGBM (`LightGBMPredictor`)** | **Pros:** Smooth continuous decision surfaces, native differentiable multi-task / quantile heads, easy deep-ensemble / MC-dropout epistemic uncertainty. **Cons:** More sensitive to unscaled features, monotonic transforms, outliers, and collinear/noisy features (`spread_bps`, `beta_to_market=1.0`) than GBDTs; tabular GBDTs frequently match or outperform MLPs on <50k financial rows. |
| **Main Failure Modes & Compatibility Risks** | Catastrophic extrapolation under missing/zero-filled inputs (must eliminate `strict=False` zero-fill), sensitive to scaler drift across volatility spikes, prone to memorizing noisy features on `26`-day spans. |
| **Evaluation Methodology** | Purged walk-forward (`Train/Val/Holdout`) identical to `LightGBMPredictor` using identical stationarized inputs + train-only `RobustScaler`/Winsorization; evaluate Brier, LogLoss, ECE, and net expectancy vs LightGBM champion. |
| **Recommendation** | **ADOPT FOR EXPERIMENT (Priority 1 — post NI-02)** as lightweight **Residual MLP (ResMLP)** paired with `RobustScaler` + dual-head / calibrated outputs. |

---

### 4.2 Long Short-Term Memory (LSTM)

| Assessment Criterion | Analysis Grounded in JARVIS Reality |
| :--- | :--- |
| **Sequential Candle Learning & Historical Patterns** | Models non-Markovian multi-bar volatility clustering, breakouts, and exhaustion patterns directly over rolling `(B, T, F)` stationarized bar sequences (`T = 32..64` closed candles). |
| **Multi-Timeframe Sequences** | Difficult cleanly in pure LSTM unless resampling into synchronous fixed grids or parallel multi-branch encoders; MTF `asof` features duplicated across `LTF` bars work better with TCN/tabular fusion. |
| **Sequence-Window & Cadence Requirements** | Strictly requires **contiguous, uniform-interval, gap-free** `is_closed=True` bars per single instrument (`(symbol, timeframe)`). Current `MarketStateService` strips `is_closed`, `.ffill().bfill()` masks gaps, `nse.py` mixes `1d` into `5m`, and `prediction_outcomes.jsonl` rows are irregular events rather than fixed-grid bars — ALL of which invalidate recurrent hidden transitions! |
| **Stateful vs Stateless Inference** | **Stateless sliding-window inference only** over fixed `(1, T, F)` rolling histories stored in `MarketStateService`. Stateful hidden state `h_t` across async/restarted workers/desktop polls causes drift on reconnects, gaps, and multi-symbol scheduling. |
| **Training & Inference Compute** | Higher memory/compute than MLP/TCN (`O(T)` sequential BPTT step dependency limits GPU parallelism during training); ~10k–80k params fits easily in 4 GiB VRAM; CPU inference ~1–5 ms/window for compact `hidden=64` 1–2 layer models, slower under multi-symbol market scanning (`100+` tickers). |
| **Data Requirements & Overfitting** | High sequential capacity requires **50,000–200,000+ clean contiguous bars per market** spanning multi-year regimes to avoid memorizing noisy price trajectories. Completely unjustified on current `8,581` mixed ledger samples. |
| **Main Failure Modes & Compatibility Risks** | Vanishing/exploding gradients across overnight/weekend gaps (NSE closes 15:30 -> opens 09:15 IST; FX closes Fri 17:00 NY -> Sun 17:00 NY); silent breakdown when `MarketStateService.get_candles_snapshot` substitutes `1m` for missing `5m` ([`market_state.py#L810-L815`](file:///d:/ant/data/market_state.py#L810-L815)). `BasePredictorModel.predict_proba(X)` passes single-row `df.iloc[[-1]]` (`fusion.py:1332`), breaking sequence input contracts unless an adapter passes rolling `iloc[-T:]`. |
| **Evaluation Methodology** | Strict per-symbol chronological block splits preserving unbroken contiguous windows (zero cross-symbol window spanning!), overnight gap boundary indicators, benchmarked directly against LightGBM + TCN + GRU on identical bar timestamps. |
| **Recommendation** | **DEFER** until NI-02 builds a clean, multi-year contiguous per-market historical candle corpus (`>= 50k` clean bars/market); prioritize GRU or TCN first if sequence modeling adds value. |

---

### 4.3 Gated Recurrent Unit (GRU)

| Assessment Criterion | Analysis Grounded in JARVIS Reality |
| :--- | :--- |
| **Sequential Learning vs LSTM** | Uses 2 gates (update + reset) instead of LSTM's 3 gates + separate cell state (`~25%` fewer parameters per hidden dimension). On financial time series of `10k–100k` noisy bars, compact 1–2 layer GRUs regularly match LSTM accuracy with lower variance and faster convergence. |
| **Model Complexity & Inference Latency** | Parameter count `~8k–35k` (`hidden=32..64`); stateless CPU inference latency ~`0.8–3 ms` for `T=32..64`, roughly `20–35%` faster than equivalent-width LSTM. Easily fits 4 GiB VRAM for training. |
| **Data Requirements** | Still requires contiguous fixed-interval bar histories (`>= 30,000–100,000` bars per market over multiple volatility regimes) and strict overnight/weekend session gap awareness. |
| **Compatibility with Prediction Contracts** | Shares the exact same `predict_proba` sequence-window requirement (`(1, T, F)` closed bars via `lookback_bars` adapter) and requires zero-gap / single-instrument window slicing. |
| **Main Failure Modes** | Session-boundary shock overfitting (opening gaps in NSE equities), regime memorization during short sample windows, degraded calibration when input distribution shifts. |
| **Evaluation Methodology** | Compare head-to-head against matched-parameter ResMLP and 1D TCN over exact same `(symbol, T)` prediction timestamps (`5m`/`15m`/`1h`) via Diebold-Mariano / block-bootstrap on LogLoss & net expectancy. |
| **Recommendation** | **DEFER (Secondary Sequence Candidate after TCN in NI-04/NI-05)** — preferable to LSTM for initial RNN testing once contiguous clean historical candle storage (`NI-02`) is populated. |

---

### 4.4 Transformer Networks (Temporal / Attention Models)

| Assessment Criterion | Analysis Grounded in JARVIS Reality |
| :--- | :--- |
| **Temporal Dependencies & Attention** | Self-attention can weigh non-local lagged patterns and cross-feature interactions (`q/k/v` across steps) without recurrence bottlenecks. |
| **Sequence Length, Positional Encoding & Compute** | Attention scales $O(T^2 \cdot d)$ in memory and compute. With `RTX 3050` (`4 GiB` VRAM) and `15.34 GB` host RAM (`~5.9 GB` free), multi-layer Transformers (`T >= 128`, `d_model >= 128`) constrain batch size, slow desktop scans across `50–200` NSE symbols on CPU (`10–40+ ms/symbol` unless heavily distilled/quantized), and depend heavily on careful causal attention masking (`triu`) + relative/cyclical time encodings (naive sinusoidal step index fails across NSE overnight/weekend jumps!). |
| **Training-Data Volume & Overfitting Risk** | Transformers lack strong inductive temporal locality bias compared to TCN/convolutions; standard literature & practical financial ML show vanilla Transformers severely overfit datasets under `10^5–10^6` independent non-overlapping observations. On JARVIS's current `8,581`-sample ledger (even expanded to `50k` NSE 5m bars across correlated large caps), attention heads can easily memorize spurious intraday timestamps or volatility clusters. |
| **Compatibility Risks** | Causal mask leakage bug risk (attending future keys inside encoder blocks if causal triangular mask is omitted), heavy PyTorch dependency bloat in runtime serving, sensitivity to variable gap lengths. |
| **Evaluation Methodology** | Only small causal PatchTST / iTransformer-lite variants (`<= 2` encoder blocks, `d_model <= 64`, `heads <= 4`) should ever be tested, strictly gated on beating ResMLP + TCN + LightGBM in purged walk-forward LogLoss & Brier on large (`>= 100k`-bar) clean datasets. |
| **Recommendation** | **REJECT FOR INITIAL EXPERIMENTAL PHASE / DEFER UNTIL `NI-05+` ONLY IF >=100k CLEAN BARS PROVEN** — Do **not** assume large Transformers are suitable for JARVIS. |

---

### 4.5 Temporal Convolutional Networks (TCN)

| Assessment Criterion | Analysis Grounded in JARVIS Reality |
| :--- | :--- |
| **Causal & Dilated Convolutions** | Strictly causal 1D padded convolutions (`padding = (k - 1) * d`, sliced strictly on left only so output `y_t` depends ONLY on `x_{<= t}`!) guarantee **structural zero-lookahead invariance**. Exponential dilations (`d = 1, 2, 4, 8`) with `k = 3` cover `~30–62` bars in just 3–4 shallow residual blocks (`receptive_field = 1 + 2*(k-1)*(2^L - 1)`). |
| **Multi-Horizon & Continuous Processing Suitability** | Parallelizable over full history slices during training (10x faster than LSTM/GRU on RTX 3050), stable gradients, deterministic stateless window evaluation (`(1, T, F)`), natively supports multi-horizon heads (`15m, 1h, 4h` directional & quantile volatility) on a fixed bar cadence. |
| **Inference Speed & Resource Cost** | Small 3-block causal 1D TCN (`channels=32`, `k=3`, `~12k–25k` params) exports cleanly to ONNX CPU Runtime with **< 1.0 ms** inference latency on Ryzen 5 5600H and minimal RAM (`< 15 MB`). |
| **Data Requirements & Failure Modes** | Needs moderate clean data (`15,000–50,000+` contiguous bars per market), making it far more data-efficient than Transformers and more parallel/stable than LSTMs. Main failure modes: non-uniform bar gaps breaking fixed dilation stride assumption (e.g., NSE 15:30->09:15 jump unless gap-flag channel + intra-session masking is supplied), right-padding mistake introducing lookahead (`BUG` risk in custom Conv1d implementations — must assert invariance under future perturbation!). |
| **Evaluation Methodology** | Strict unit test verifying $\partial \hat{y}_t / \partial x_{t+1} \equiv 0$ (perturbing `x[t+1:]` causes 0 change to `y[t]`), followed by identical purged walk-forward comparison against LightGBM and ResMLP. |
| **Recommendation** | **ADOPT FOR EXPERIMENT (Priority 2 — post NI-02, Primary Sequence Candidate)** — best complexity-speed-causality trade-off for JARVIS once contiguous clean bar storage exists. |

---

### 4.6 Autoencoders (AE / Denoising AE / Variational AE)

| Assessment Criterion | Analysis Grounded in JARVIS Reality |
| :--- | :--- |
| **Proposed Role — Anomaly & OOD Intelligence ONLY** | Use **Reconstruction Error** ($\|x_t - \hat{x}_t\|_2$ per feature group) on scaled stationary market features to detect out-of-distribution market microstructure regimes, liquidity vacuums, flash crashes, feature sensor corruption, and silent feed distortion (`mse` or `NSE/FX` regime breaks), outputting an **`anomaly_score` `[0, 1]` percentile + epistemic uncertainty trigger** (`NO_TRADE` suppression or abstention) — **NEVER** a directional `BUY`/`SELL` predictor! |
| **Standard vs Denoising (DAE) vs Variational (VAE)** | **Compact Bottleneck / Denoising Autoencoder (DAE)** (symmetric MLP e.g. `32 -> 16 -> 8 -> 16 -> 32`, Gaussian input noise corruption $\sigma=0.05..0.10$ during training on *normal* regimes) is justified for tabular anomaly + robust latent features. **Variational Autoencoder (VAE)** adds KL-divergence ELBO calibration complexity with marginal benefit for low-dim (`~30`-feature) tabular anomaly gating and often suffers posterior collapse on noisy financial data (`defer/reject VAE`). |
| **Data Requirements & Contamination Risk** | Needs ~`10,000–30,000` clean regime-representative rows fit strictly on `Train` fold ONLY. **Training-data contamination risk:** If corrupted/halt/extreme-crash bars or mixed markets (`Quotex`/`Crypto`/`NSE` pooled together) enter AE training, the decoder learns extreme anomalies as "normal" and fails to flag live data faults! |
| **False-Positive Risks** | High false-positive rate if extreme legitimate volatility expansions (macro releases, earnings gaps) exceed training quantile reconstruction error -> falsely suppressing valid trades unless conditioned by known volatility scale (`natr_14`) and tuned via precision/recall against verified OOD faults & high-drawdown losing regimes. |
| **Compute & Latency** | Tiny (`~3k–10k` params), CPU inference **< 0.15 ms** per bar, zero GPU needed at runtime. |
| **Evaluation Methodology** | Synthetic corruption tests (shuffled channels, frozen feeds, `10x` spread shock, out-of-market scale shift) + empirical drawdown-avoidance ROC-AUC and trade-suppression calibration vs `DriftGovernanceEngine`. |
| **Recommendation** | **ADOPT FOR EXPERIMENT (Priority 3 — Compact DAE Anomaly & Abstention Gate Only)**; **DEFER/REJECT VAE** until DAE shows statistically proven calibration/drawdown improvement. |

---

## 3. Master Architecture Decision Matrix

| Architecture | Target Task | Min Clean Data (Est.) | Train Time (RTX 3050) | CPU Latency Est. | Primary Risk | NI-01 Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **ResMLP** | 3-Class Prob + Expected Return | `5k–30k` stationarized rows | `< 2 min` | `< 0.3 ms` | Unscaled/missing cols; overfit on small N | **ADOPT FOR EXPERIMENT (NI-04)** |
| **1D TCN (Causal)** | Sequence Multi-Horizon Prob | `15k–50k+` contiguous bars | `2–8 min` | `< 1.0 ms` | Session gap stride / conv causal padding bugs | **ADOPT FOR EXPERIMENT (NI-04)** |
| **DAE (Autoencoder)** | Regime OOD & Anomaly Score | `10k–30k` clean normal bars | `< 2 min` | `< 0.15 ms` | Training contamination; false-positive vol halts | **ADOPT FOR EXPERIMENT (NI-05, Advisory Gate Only)** |
| **GRU** | Sequential Recurrence | `30k–100k+` contiguous bars | `5–15 min` | `1–3 ms` | Gap shocks; requires pure contiguous grid | **DEFER (Post NI-02 Corpus Verification)** |
| **LSTM** | Sequential Recurrence | `50k–200k+` contiguous bars | `8–25 min` | `1.5–5 ms` | Higher params & variance than GRU/TCN on same N | **DEFER (Behind GRU & TCN)** |
| **Transformer** | Long-Range Attention | `100k–1M+` diverse bars | `15–60+ min` | `5–30+ ms` | Severe overfit on financial SNR; `4 GiB` VRAM & UI latency | **REJECT INITIAL / DEFER TO NI-05 ONLY IF DATA PROVEN** |
| **VAE** | Generative Latent Density | `30k+` clean rows | `5–10 min` | `0.3–1 ms` | Posterior collapse; unnecessary vs DAE | **REJECT INITIAL / DEFER** |
