# JARVIS Neural Intelligence — Phase NI-10 Performance & Resource Audit

**Phase ID:** `JARVIS-NI-10`  
**Host Hardware Measured:** `12` logical CPUs, CPU-first `torch=2.15.0+cpu` + pure-NumPy host inference (`Python 3.14.7`, GPU unnecessary for compact `<=64`-dim tabular/sequence weights)

---

## 1. Latency & Compute Telemetry

| Workload / Path | Measurement Scope | `p50` | `p95` | `p99` | Budget / SLA | Status |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Isolated Model Forward (`ONNXRuntime`, single sample, NI-04/05) | `ResMLP`, `Causal1DTCN`, `GRU`, `LSTM`, `DAE` | `0.0158 – 0.072 ms` | `< 0.15 ms` | `< 0.25 ms` | `< 5.0 ms` | **VERIFIED** |
| End-to-End Shadow Pipeline (`CRYPTO:BTCUSDT` `1h`, NI-09 `350` bars) | `90/120`-bar `FeaturePipelineV2.compute_batch` + `ResMLP` + `LSTM` + `DAE` + Contract + JSONL log (`Python 3.12`) | `29.759 ms` | `34.409 ms` | — | `< 250.0 ms` | **VERIFIED** |
| End-to-End Shadow Pipeline (`FX:EURUSD` `1h`, NI-09 `350` bars) | Feature build + `ResMLP` + `Causal1DTCN` + `DAE` + JSONL | `25.178 ms` | `27.603 ms` | — | `< 250.0 ms` | **VERIFIED** |
| End-to-End Shadow Pipeline (`NSE:RELIANCE` `5m`, NI-09 `350` bars) | Feature build + `ResMLP` + Contract + JSONL | `23.359 ms` | `25.636 ms` | — | `< 250.0 ms` | **VERIFIED** |
| Overall Pooled `1,050`-Bar Live Shadow Replay (`ni09_acceptance_results.json`) | Multi-market pure-NumPy host stack | **`25.279 ms`** | **`31.484 ms`** | **`36.619 ms`** | `< 250.0 ms` | **VERIFIED** |
| Host Contended Latency (`test_ni10_security_reliability.py`, parallel CPU train saturation) | Measured while NI-09 background training used 4 CPU threads | — | `203.77 ms` (contended) | — | `< 250.0 ms` (`timeout_ms`) | **VERIFIED** |

---

## 2. Memory, Training Footprint & Desktop Impact

| Dimension | Measured Result | Assessment | Status |
| :--- | :--- | :--- | :---: |
| Training Peak RSS (Research `Python 3.12`, 4 pinned threads) | `589.4 MB` (`DAE`) to `1,408.8 MB` (`CompactLSTM` on 120k rows) | Comfortably below `3,584 MB` process cap and `15.34 GB` host RAM | **VERIFIED** |
| Runtime Host Shadow Loop RSS Growth (`120` consecutive calls, `test_ni10`) | `< 60.0 MB` delta & `< 64 MB` `tracemalloc` peak under Python `3.14.7` | No unbounded object/tensor retention leak | **VERIFIED** |
| Host `.venv` Disk / Dependency Impact | `0` new binary/GPU packages installed in `D:\ant\.venv` | Pure-NumPy engine keeps host environment light & clean | **VERIFIED** |
| Bottleneck Analysis | `> 95%` of the `~25 ms` shadow latency comes from recomputing full `120`-row `FeaturePipelineV2.compute_batch` Python loop per tick | Already `7.9x` faster than `250 ms` desktop SLA; future optimization (streaming cached `IncrementalFeatureV2Engine` per symbol) is optional & trivial | **VERIFIED** |

---

## 3. Verdict on Performance Readiness

Under uncontested CPU (`p50 = 25.279 ms`, `p95 = 31.484 ms`) AND bounded-timeout fallback (`250 ms` hard thread timeout), pure-NumPy neural shadow inference adds negligible desktop overhead and cannot starve UI responsiveness or V1 signal latency.
