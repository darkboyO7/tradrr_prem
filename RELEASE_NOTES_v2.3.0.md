# JARVIS — Trading Intelligence Platform v2.3.0 Release Notes

**Version:** `2.3.0` (upgraded from `2.2.0`; historical `v2.2.0` notes preserved at [`RELEASE_NOTES_v2.2.0.md`](file:///D:/ant/RELEASE_NOTES_v2.2.0.md))  
**Release Date:** 2026-12-27  
**Branch:** `safe-release-baseline`  
**Architecture:** Independent Standalone Windows Desktop Application (**DualMind-Free**)  
**Safety Mode:** Paper / Research Only — Real-Money Live Trading Permanently Disabled  
**Source & LFS Commits:** Published sequentially on `origin/safe-release-baseline` (see `git log` / release push record)  
**Independent Verification:** **PASS** (Stage 33 `#50` + Stage 34 `#65` + Stage 35/`v2.3.0` `#83`; zero blockers)

---

## 1. What's New in v2.3.0 (Stages 33–35)

### 1.1 Operational Market Data, Failover, Reliability Scoring & Real Gap Recovery (`intelligence/data_sources.py`)
- **Bounded Retry & Error Classification:** Added `_fetch_json_with_retry()`, honoring HTTP `429 Retry-After` with jittered exponential backoff and classifying network/timeout/rate-limit/4xx/invalid-JSON errors honestly (never silently swallowing failures).
- **Multi-Provider Failover & Honest Status Metadata:** Added `_fetch_crypto_klines_with_failover()` (`BINANCE_VISION_SPOT` → `KRAKEN_PUBLIC_OHLC`, leaving absent taker-buy fields `NaN`, never fabricated) and `_fetch_forex_candles_with_failover()` (`KRAKEN_FX_DIRECT` → `ECB_SDMX_OFFICIAL` daily reference marked `DELAYED`/`MARKET_CLOSED`), logging failovers to `provider_failover_events.jsonl`.
- **OHLCV Gap Detection & Safe Real Backfill:** Added `detect_missing_intervals()` (strict UTC dedup, skips FX weekend closures separately while flagging crypto 24/7 outages and FX mid-week gaps) and single-flight `recover_missing_market_data_gaps()` (strictly excludes `QUOTEX`/`NSE`/`BSE`, keeps `snapshot_is_continuous_history=False`, filters FX backfill inside detected gap windows, logs `unrecoverable_reason` counts to `gap_recovery_log.json`).
  - **Real Bounded Recovery Run (`D:\ant_neural_research`):** Recovered **`3` genuine bars** from `KRAKEN_FX_DIRECT` (`FX_EURGBP_1d: +1` -> `733` rows, `FX_EURUSD_1d: +2` -> `721` rows), reducing `missing_intervals_total` from **`23 -> 20`** and `missing_bars_total` from **`24 -> 21`** (`16` `NSE_*.parquet` files explicitly excluded and hash-unchanged; remaining gaps classified honestly as `FX_HOLIDAY_OR_CLOSED_SESSION` / `PROVIDER_NO_DATA_FOR_WINDOW`).
- **Transparent Provider Reliability Scoring & Per-Instrument Availability:** Added deterministic `overall_reliability_score` (`51.2/100.0` on real host; `0.0` on empty clean host; `QUOTEX_L2` excluded), `availability_by_instrument` (`12` entries including isolated `QUOTEX` with `proxies_used=False`, `data_status="IMPORT_ONLY_ISOLATED"`), and `positioning_readiness` (`506/3000 = 16.9%`, `~103.9d`, `ACCUMULATING`).
- **Critical Windows Bug Fix:** Fixed `_pid_is_alive()` which previously called `os.kill(pid, 0)` on Windows (sending `CTRL_C_EVENT` to the console process group); replaced Windows branch with `kernel32.OpenProcess` + `GetExitCodeProcess` (`STILL_ACTIVE=259`).

### 1.2 Feature-Provenance Contract & Governed Neural Candidate Lifecycle (`neural_intelligence/candidate_lifecycle.py`)
- **Canonical Feature-Provenance Contract (`FEAT-PROV-v1.0`):** Built on `FEATURES-v2.0.0` (`FEATURES_V2_CORE_NAMES`) with deterministic `feature_vector_id` (`fv_*`), `feature_vector_sha256`, strict point-in-time enforcement (`feature_timestamp_utc <= observation_timestamp_utc`), and rejection of NaN/Inf, missing core features, schema mismatches, and tampered hashes.
- **Chronological Splits, Lineage & Safe Retirement:** Added `assemble_chronological_splits()` (strict embargoed `train < validation < holdout`), `dataset_lineage` recording inside `register_and_evaluate_candidate()`, non-destructive `retire_neural_candidate()` (`retired_candidates.json` + `lifecycle_audit.jsonl`, zero `models_store/` mutations), and hash-verified fail-closed `rollback_neural_candidate()`.
- **Nested Ledger Compatibility:** `prepare_eligible_neural_dataset()` natively reads both flat canonical and nested `realized_outcomes_ledger.jsonl` records (`prediction_time.*`, `realized_outcome.*`), cleanly separating `legacy_unversioned_rows` from `v2_linked_rows` (`completeness_pct=0.0` on legacy-only data).
- **Real Stage 34 Research Candidate Persisted (`D:\ant_neural_research\neural_candidates`):**
  - `s34_ni_crypto_resmlp_1h_v1_0_0` (`ni_crypto_resmlp_1h` / `v1.0.0` / `RESMLPNET(HID=64,BLOCKS=2)`, `artifact_sha256=f681169cd098ed65843e5a1468cc3c50f72b7c4bdae073955de61eeeb2efaaf6`, `FEATURES-v2.0.0`, `status="EXPERIMENTAL_SHADOW_ELIGIBLE"`, **marked `reference_only`**).
  - **Honest Small-Sample Caveat:** `624` post-holdout rows, **`15` actionable observations** (`13` unique timestamps, `97.44%` abstained, `n_eff=25.0`, `accuracy=0.495192`, `brier_score=0.625849`, `net_expectancy_bps=28.4081` at `12 bps` RT cost, `all_rows=0.6829 bps`). **Insufficient for production promotion**; `ENABLE_NEURAL_SHADOW=False`, `ENABLE_MODEL_AUTO_PROMOTION=False`, `production_models_modified=False`.

### 1.3 Feature-Schema Ledger Linkage, Economic Edge Attribution & Failure Diagnostics (`intelligence/market_experts.py`)
- **Non-Destructive Ledger Linkage:** Added atomic deduplicated companion store writer `_append_feature_vector_record()` (`feature_vectors_store.jsonl`) and upgraded `_append_realized_outcomes_ledger()`, `_append_unified_decisions_ledger()`, and `evaluate_decision_to_outcome_intelligence()` to propagate `FEAT-PROV-v1.0` / `FEATURES-v2.0.0` provenance on **new** appended rows with fail-closed point-in-time validation.
  - **All `240` historical rows in `realized_outcomes_ledger.jsonl` remain untouched byte-for-byte** (`185,397` bytes, SHA-256 prefix `7e1f99600d0718a3`). Read-only `get_feature_linkage_quality_summary()` reports `LEGACY_ONLY_NO_V2_RECORDS` (`legacy_unversioned_rows=240`, `v2_linked_rows=0`, `completeness_pct=0.0`).
- **Stage 33–35 Honest Analytical Diagnostics:** Added `compute_multi_timeframe_alignment()`, `evaluate_economic_viability_matrix()` (`1x/1.5x/2x` slippage stress, CVaR proxy, `n_eff` reliability tier), `evaluate_cluster_lifecycle()` (`RETIRED_NON_PREDICTIVE`, `alpha_weight=0.0`), `evaluate_rl_advisory_economics()` (risk-adjusted hypothetical advisory reward `+99.67 bps`, `advisory_only=True`), `build_research_edge_attribution()` (`viable_subgroups_count=0`, `dominant_drag_source=COST_DOMINATED`), `diagnose_prediction_failure_categories()` (`COST=2 • CAL_FB=1 • COLLAPSE=1`, zero threshold/label relaxation), upgraded 10-stage `build_pipeline_stage_health()` (`blocker_code`, `remediation_hint`, `ready_for_inference`), and orchestrated `run_operational_intelligence_pipeline()` (`training_triggered=False`, `execution_permitted=False`).

### 1.4 Controller Orchestration & Command Center Evolution (`desktop/service_controller.py`, `desktop/main_window.py`)
- **Shared Single-Flight Guard:** `self._data_op_lock` prevents overlapping `run_microstructure_tick_now()`, `recover_market_data_gaps()`, and `run_operational_pipeline_cycle()` (returning `SKIPPED_ALREADY_RUNNING` immediately without blocking Qt UI).
- **Backward-Compatible Snapshot Expansion:** Added `pipeline_health`, `pipeline_readiness`, `multi_timeframe_alignment`, `economic_viability`, `edge_attribution`, `failure_diagnostics`, `cluster_lifecycle`, `rl_advisory_economics`, `neural_lifecycle` (`18` keys), `provider_reliability`, `feature_linkage`, and deduplicated `system_warnings`.
- **Unified Command Center UI (`v2.3.0`):** Dynamic `INSTITUTIONAL v{APP_VERSION}` badge, 10-stage color-coded pipeline health pill grid (with `BlockerCode` / `Remediation` tooltips), 5 diagnostic cards, dynamic `System Warnings` bar, **`Recover Gaps`** and **`Run Pipeline Cycle`** async buttons (`8` buttons aligned above the fold, `HBAR_MAX=0`, `VBAR_MAX=0`), `Rel=51.2`, `Pos1h=506/3000 (16.9%, ~103.9d)`, `Feat=FEATURES-v2.0.0 V2=0/240 (Legacy=240) • LEGACY_ONLY_NO_V2_RECORDS`, `COST=2 • CAL_FB=1 • COLLAPSE=1`, and `QUARANTINED_ISOLATED` unclipped.

---

## 2. Authoritative Whole-System Completion Tracker (24 Capabilities)

Honest status taxonomy: `COMPLETE` | `IMPLEMENTED — NEEDS INTEGRATION` | `PARTIAL` | `BLOCKED` | `NOT IMPLEMENTED`.

| # | Capability | Status | Evidence / Honest Scope & Notes |
| :---: | :--- | :--- | :--- |
| 1 | Independent DualMind-Free Runtime Architecture | **COMPLETE** | `bridge/` & `dualmind_adapter.py` deleted; zero active runtime/UI/API/worker coupling across Stage 31–35 scans. *(External host note: `D:\DualMind` was observed absent externally after Stage 32, unrelated to `D:\ant`.)* |
| 2 | Core Config & 6 Safety Flag Invariants | **COMPLETE** | `core/config.py` `APP_VERSION="2.3.0"`; `ENABLE_LOCAL_BRIDGE=False` & `ENFORCE_RISK_TOKENS=True` fail-closed validators; remaining 4 flags default `False` & enforced on install/upgrade. |
| 3 | Isolated Storage & Production Asset Guards | **COMPLETE** | `core/storage_paths.py` strict write isolation, `ProcessFileLock`, and Stage 33 Windows `_pid_is_alive()` `OpenProcess`/`GetExitCodeProcess` fix. |
| 4 | NSE/BSE Equity Universe & Master Reference Files | **COMPLETE** | Authoritative CSV/JSON master files bundled as seed-only installer assets (never overwritten on upgrade). |
| 5 | External Forex & Crypto Research Data Acquisition | **PARTIAL** | Retry/failover/recovery resilience is **COMPLETE** (bounded retry/429 backoff/failover/reliability scoring `51.2` + `3` real Kraken FX bars recovered `23->20` intervals, `24->21` bars; remaining `20` gaps are holiday/window; positioning `506/3000` = `16.9%`, `~103.9d`); live feed stays `STALE` while collector is stopped. |
| 6 | Microstructure Collector Service & Freshness Tracking | **COMPLETE** | Single-flight `_data_op_lock` guards `Collect Tick`, `Recover Gaps`, and `Run Pipeline Cycle`; honest `LIVE`/`CACHED`/`DELAYED`/`STALE`/`MARKET_CLOSED`/`UNAVAILABLE` reporting. |
| 7 | Quotex Import-Only Pipeline & Provenance Isolation | **COMPLETE** | `quotex_isolated=True`, `proxies_used=False`, `IMPORT_ONLY_ISOLATED` in `availability_by_instrument`; zero FX/crypto proxy leakage into Quotex. |
| 8 | Quotex Live OTC / L2 Order-Book Feed | **BLOCKED** | `UNAVAILABLE_NO_OFFICIAL_INTERFACE`; no official Quotex OTC/L2 API exists; fails closed with zero fabrication. |
| 9 | Quantitative Feature Engine & Signal Fusion | **COMPLETE** | Native feature/fusion stack + Stage 33 MTF alignment (`EXTERNAL_FOREX=CONFLICTING_SIGNALS`, `EXTERNAL_CRYPTO=ALIGNED_BEARISH`) + cluster retirement (`RETIRED_NON_PREDICTIVE`, `alpha_weight=0.0`). |
| 10 | Neural Intelligence Shadow Pipeline (`neural_intelligence`) | **PARTIAL** | 11-module stack incl. `candidate_lifecycle.py` (`FEAT-PROV-v1.0`, chronological embargo splits, retirement, fail-closed rollback) + real candidate `s34_ni_crypto_resmlp_1h_v1_0_0` (`reference_only`: `15` actionable / `n_eff=25.0` insufficient for production); `ENABLE_NEURAL_SHADOW=False`. |
| 11 | External Research Models & Economic Edge (Stage 20–35) | **PARTIAL** | Cycle #40 pipeline executes end-to-end, but `NO_VIABLE_UNITS` (`0/4`), `viable_subgroups_count=0`, `dominant_drag_source=COST_DOMINATED` (`COST=2 • CAL_FB=1 • COLLAPSE=1`), negative post-cost expectancy across all 4 units. |
| 12 | Realized Decision-to-Outcome Intelligence (Stage 30–35) | **COMPLETE** | `240` historical rows preserved byte-for-byte (`185397`B / `7e1f99600d0718a3`); new V2-linked writer + `feature_vectors_store.jsonl` + point-in-time check E2E verified in isolation; real ledger honestly reports `LEGACY_ONLY_NO_V2_RECORDS` (`0/240`). |
| 13 | Three-Pillar Advisory Feedback (Sup / Unsup / RL) | **COMPLETE** | `rl_advisory_economics` (`+99.67 bps` risk-adjusted hypothetical reward, `advisory_only=True`), `RETIRED_NON_PREDICTIVE` clusters (`w=0.0`), `auto_retrain_enabled=False`, `auto_promotion_enabled=False`. |
| 14 | Unified Decision Governance Ledger | **COMPLETE** | `STAGE29-UNIFIED-v1.1` with Stage 35 V2 provenance propagation on new entries and `execution_permitted=False`. |
| 15 | Model Governance & Automated Promotion Gate | **BLOCKED** | Gated by `POL-GOV-2026-001` (`ENABLE_MODEL_AUTO_PROMOTION=False`, human sign-off required, `lineage_ready=False` on real host until V2 records accumulate, negative Cycle #40 edge). |
| 16 | Centralized Paper-Risk Halt Diagnostics | **COMPLETE** | Read-only `get_paper_risk_halt_diagnostics()` flags INR/USD `OVER_LIMIT_HALTED` accurately without mutating `paper_risk_state.json`. |
| 17 | Explicit Operator Paper-Risk Recovery Workflow | **COMPLETE** | Guarded `authorize_paper_risk_recovery()` + `PaperRiskRecoveryDialog` with exact phrase, reason `>=8` chars, headroom check, and immutable JSONL audit trail. |
| 18 | Risk Token Enforcement & Replay Protection | **COMPLETE** | `ENFORCE_RISK_TOKENS=True` locked via Pydantic validator; replay DB & secret key excluded from Git/packaging. |
| 19 | Controlled Autonomous Paper Trading | **BLOCKED** | `ENABLE_AUTONOMOUS_PAPER_TRADING=False` by default and `paper_risk_state.json` remains `OVER_LIMIT_HALTED` for INR/USD. |
| 20 | Real-Money Live Broker Execution | **NOT IMPLEMENTED** | Permanently disabled (`ENABLE_LIVE_TRADING=False`, `execution_permitted=False`) — paper/research platform only. |
| 21 | Native PySide6 Unified Command Center UI | **COMPLETE** | Stage 35 Command Center verified offscreen (`HBAR_MAX=0`, `VBAR_MAX=0`, 10 pipeline pills w/ tooltips, 5 diagnostic cards, `Run Pipeline Cycle` + `Recover Gaps`, Feature Linkage, `Pos1h` `%`, dynamic `v2.3.0`). |
| 22 | Quotex Workspace (Subtab 9) UI Alignment | **COMPLETE** | Consistent terminology (`Running=`, `ProviderHealth=`, `ExecPerm=False (BLOCKED)`, `HYPOTHETICAL — NOT EXECUTION P&L`, `auto_retrain=False`), strictly isolated. |
| 23 | Clean-Host Degradation & Missing-Provider Resilience | **COMPLETE** | Verified on empty `JARVIS_STORAGE_ROOT` + nonexistent `JARVIS_NEURAL_RESEARCH_ROOT` (`overall_reliability_score=0.0`, `progress_pct=0.0`, `linkage_status=UNAVAILABLE`, zero files created). |
| 24 | Windows Packaging, Checksums, Safe Uninstall & LFS Release | **COMPLETE** | `v2.3.0` PyInstaller v6.22.3 build exited `0`, `_APP_HIDDEN_IMPORTS` (`23` entries incl. `neural_intelligence.candidate_lifecycle`), `.spec` files `0` DualMind/bridge hits, `dist/SHA256SUMS.txt` matches `dist/` & repo-root LFS copies, isolated `Setup.exe` install/upgrade/`--uninstall` passed preserving user data, self-contained frozen exe `--verify-and-exit` exited `0`, published to `origin/safe-release-baseline`. |

*(Status summary at release: **`17 COMPLETE`, `0 IMPLEMENTED — NEEDS INTEGRATION`, `3 PARTIAL`, `3 BLOCKED`, `1 NOT IMPLEMENTED`** — total **`24`** capabilities.)*

---

## 3. Verified Build Checksums & Verification Results

### 3.1 `dist/SHA256SUMS.txt`
```text
e270f596e2389b4e2d2262c8eedcc02a0d6c7e59aa01cd4eaf57e27305932166  TradingIntelligencePlatform.exe
2e998169f48a80b75bd2b6d99452c143427965dea2486f64b6be75124ca320ad  Trading Intelligence Platform Setup.exe
5e9027ee5896e08cc02603657d2d7e4f514e953aad7568e7777b5e504e9da13d  desktop/assets/app_icon.ico
```

Artifact sizes: `TradingIntelligencePlatform.exe` (`177,834,447` bytes), `Trading Intelligence Platform Setup.exe` (`32,724,243` bytes), `desktop/assets/app_icon.ico` (`14,295` bytes).

### 3.2 Verification Summary
- **Stage 33 Independent Verification (`#50`):** **PASS** (56/56 focused pytest, 6/6 `py_compile`, clean-host + UI verified).
- **Stage 34 Independent Verification (`#65`):** **PASS** (56/56 focused pytest, 6/6 `py_compile`, parquet integrity `733`/`721` rows verified, `s34_ni_crypto_resmlp_1h_v1_0_0` SHA-256 integrity verified, single-flight lock verified).
- **Stage 35 + `v2.3.0` Release Verification (`#83`):** **PASS** (`9/9 py_compile`, `56/56` focused pytest, `dist/SHA256SUMS.txt` matches `dist/` & repo-root LFS copies, `0` DualMind/bridge `.spec` hits, all 4 core modules bundled, isolated `Setup.exe` install/upgrade/`--uninstall` `rc=0`, self-contained frozen exe `--verify-and-exit` `rc=0`, clean-host `v2.3.0` verified, all 5 protected assets intact).
- **GitHub Push (`origin/safe-release-baseline`):** Published in two non-force commits (Commit 1: source/packaging/docs; Commit 2: Git LFS `.exe` artifacts). See `git log` / remote branch history for exact SHAs.

---

## 4. Known Limitations & Transparent Notes

- Real-money execution is permanently disabled (`ENABLE_LIVE_TRADING=False`, `execution_permitted=False`).
- External Forex and Crypto models currently have negative post-cost expectancy in Cycle #40 (`NO_VIABLE_UNITS`); `s34_ni_crypto_resmlp_1h_v1_0_0` has only `15` actionable observations (`n_eff=25.0`) and is strictly `reference_only`.
- Realized outcome ledger (`240` legacy rows) remains `LEGACY_ONLY_NO_V2_RECORDS` until new V2-linked cycles append genuine `FEAT-PROV-v1.0` records.
- Quotex live OTC / L2 feeds remain `UNAVAILABLE_NO_OFFICIAL_INTERFACE`.
- Executables are unsigned (Windows SmartScreen may prompt on first run).
- Host note: external `D:\DualMind` was observed absent on host after Stage 32 (`#50`/`#65`); JARVIS has zero runtime dependency on it and never touched it.
