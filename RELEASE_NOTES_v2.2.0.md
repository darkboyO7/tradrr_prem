# JARVIS — Trading Intelligence Platform v2.2.0 Release Notes

**Version:** `2.2.0` (upgraded from `2.1.0`)  
**Release Date:** 2026-12-27  
**Branch:** `safe-release-baseline`  
**Architecture:** Independent Standalone Windows Desktop Application (**DualMind-Free**)  
**Safety Mode:** Paper / Research Only — Real-Money Live Trading Permanently Disabled  
**Source & LFS Commits:** Published sequentially on `origin/safe-release-baseline` (see `git log` / release push record)  
**Independent Verification:** **PASS** (Stage 31 + Stage 32 read-only verifier audits; zero blockers)

---

## 1. Release Highlights

1. **Complete DualMind & Local Bridge Removal (Stage 31):**
   - Permanently removed `bridge/`, `neural_intelligence/dualmind_adapter.py`, `signals/critique_evaluator.py`, `learning/critique_shadow_evaluator.py`, `learning/critique_store.py`, `learning/dualmind_impact_experiment.py`, and obsolete DualMind/bridge test files (all backed up under `backups/stage31_dualmind_removal/`).
   - Removed all DualMind/bridge UI widgets, debate/critique panels, background bridge controls, and runtime dependencies from `desktop/`, `api/main.py`, `intelligence/market_experts.py`, `signals/`, `learning/`, and `pyproject.toml`.
   - Retained `ENABLE_LOCAL_BRIDGE: bool = False` in `core/config.py` solely as a fail-closed Pydantic validator that raises `ValueError` if any configuration or environment variable attempts to enable it.
   - Zero active runtime, UI, API, or worker coupling to DualMind or `D:\DualMind`.

2. **Unified Command Center Desktop Experience (Stages 31–32):**
   - Replaced the retired DualMind tab (slot 4) with a native PySide6 **Command Center** (`tabs.count() == 13`, `nav_buttons == 12`, Forex = 11, Quotex Workspace = 12).
   - Displays normalized Multi-Market Intelligence (`NSE/BSE`, `FOREX`, `CRYPTO`, `QUOTEX`), Unified Decision Governance & Outcome Intelligence (with hypothetical counterfactuals explicitly tagged `HYPOTHETICAL — NOT EXECUTION P&L`), Risk Governance & Operator Recovery diagnostics, Background Collector controls, 5 native service states, and all 6 live safety flags.
   - Unified version display to single source of truth `core.config.APP_VERSION` (`2.2.0`) via `get_command_center_snapshot()["app_version"]`.

3. **Centralized Paper-Risk Halt Diagnostics & Explicit Operator Recovery (Stage 31):**
   - Added `risk/operator_recovery.py` with read-only `get_paper_risk_halt_diagnostics()` and guarded `authorize_paper_risk_recovery()`.
   - Enforces non-empty operator name, reason (`>= 8` chars), exact confirmation phrase `ACKNOWLEDGE_PAPER_RISK_RECOVERY`, `ENABLE_LIVE_TRADING=False`, `ENFORCE_RISK_TOKENS=True`, and rejects clearing any currency whose open risk still exceeds its limit.
   - Appends immutable JSONL audit entries (`paper_risk_recovery_audit.jsonl`) for both accepted and rejected attempts; never enables live trading or clears historical risk/equity/limit fields.

4. **Clean-Host Packaging, Launcher Hardening & Safe Uninstall (Stage 32):**
   - Consistent `v2.2.0` version bump across `core/config.py`, `pyproject.toml`, `launch_app.bat/.ps1`, `setup_environment.bat/.ps1`, and `desktop/setup_installer.py`.
   - Hardened `desktop/launcher_entry.py` with structured `logs/launcher_error.log` crash logging and native Windows `MessageBoxW` error reporting (suppressed under `--verify-and-exit` and `QT_QPA_PLATFORM=offscreen`).
   - Added safe `uninstall_application()` / `--uninstall` to `desktop/setup_installer.py`, removing only application binaries, icon, runtime path file, and shortcuts while preserving `data/`, `models_store/`, `logs/`, and `desktop_config.json` and writing `uninstall_record.json`.
   - Added `risk`, `risk.operator_recovery`, `intelligence.market_experts`, and `intelligence.data_sources` to `_APP_HIDDEN_IMPORTS` and automatic `dist/SHA256SUMS.txt` generation in `desktop/build_windows_package.py`.
   - Clean-host degradation verified with empty `JARVIS_STORAGE_ROOT`, nonexistent `JARVIS_NEURAL_RESEARCH_ROOT`, and blocked optional providers (`UNAVAILABLE` / fail-closed, zero crash).

5. **Realized-Outcome Intelligence & Strict Quotex Isolation:**
   - Added read-only `intelligence.market_experts.build_external_command_center_digest()` exposing Stage-29 unified governance and Stage-30 realized outcome intelligence without mutating ledgers.
   - Quotex OTC remains strictly isolated (`quotex_isolated=True`, `proxies_used=False`, `quotex_l2_status="UNAVAILABLE_NO_OFFICIAL_INTERFACE"`).
   - Counterfactual abstention stats are explicitly isolated from execution P&L (`counterfactual_is_hypothetical=True`, `mixed_with_execution_pnl=False`).

---

## 2. Authoritative Whole-System Completion Tracker (24 Capabilities)

Honest status taxonomy: `COMPLETE` | `IMPLEMENTED — NEEDS INTEGRATION` | `PARTIAL` | `BLOCKED` | `NOT IMPLEMENTED`.

| # | Capability | Status | Evidence / Honest Scope & Notes |
| :---: | :--- | :--- | :--- |
| 1 | Independent DualMind-Free Runtime Architecture | **COMPLETE** | `bridge/` & `dualmind_adapter.py` deleted; Stage 31 verifier scan confirmed zero active runtime/UI/API/worker coupling; `D:\DualMind` untouched. |
| 2 | Core Config & 6 Safety Flag Invariants | **COMPLETE** | `core/config.py` `APP_VERSION="2.2.0"`; `ENABLE_LOCAL_BRIDGE=False` & `ENFORCE_RISK_TOKENS=True` fail-closed validators; remaining 4 flags default `False` & enforced on install/upgrade (hard-lock validators optional future hardening). |
| 3 | Isolated Storage & Production Asset Guards | **COMPLETE** | `core/storage_paths.py` enforces strict temp-root writes when `JARVIS_ENFORCE_ISOLATED_STORAGE=1`, `PYTEST_CURRENT_TEST`, or root override is active; single-instance `ProcessFileLock` active. |
| 4 | NSE/BSE Equity Universe & Master Reference Files | **COMPLETE** | Authoritative CSV/JSON master files bundled as seed-only installer assets (never overwritten on upgrade). |
| 5 | External Forex & Crypto Research Data Acquisition | **PARTIAL** | Multi-provider acquisition & collector tracking implemented; Cycle #40 snapshot reports `freshness=STALE` with `missing_intervals=33` when collector is stopped (`UNAVAILABLE` on clean host). |
| 6 | Microstructure Collector Service & Freshness Tracking | **COMPLETE** | Single-flight collector lifecycle (`Start`/`Pause`/`Resume`/`Stop`/`Collect Tick`) wired through `DesktopServiceController` and Command Center with honest `LIVE`/`CACHED`/`DELAYED`/`STALE`/`UNAVAILABLE` reporting. |
| 7 | Quotex Import-Only Pipeline & Provenance Isolation | **COMPLETE** | `quotex_isolated=True`, `proxies_used=False`, import history & candle provenance verified; zero FX/crypto proxy leakage into Quotex quotes. |
| 8 | Quotex Live OTC / L2 Order-Book Feed | **BLOCKED** | `UNAVAILABLE_NO_OFFICIAL_INTERFACE`; no official Quotex OTC/L2 API exists; system fails closed with zero fabrication. |
| 9 | Quantitative Feature Engine & Signal Fusion | **COMPLETE** | Native quantitative engine, multi-expert fusion, and local `_compute_risk_veto_mask` (`HTF_TREND_CONFLICT`) operate independently without DualMind critique. |
| 10 | Neural Intelligence Shadow Pipeline (`neural_intelligence`) | **PARTIAL** | 10-module shadow inference/contracts/registry/runner stack present and tested; `ENABLE_NEURAL_SHADOW=False` by default and not enabled for live/paper trade authority. |
| 11 | External Research Models & Economic Edge (Stage 20–29) | **PARTIAL** | Cycle #40 pipeline executes end-to-end, but observed net expectancy remains negative (`EXTERNAL_FOREX`: `-3.949 bps`, `EXTERNAL_CRYPTO`: `-14.138 bps`) with directional integrity warnings (`FOREX_4H_H3_12H`, `CRYPTO_1H_H4_4H`) and calibration fallback (`CRYPTO_1H_H4_4H`). |
| 12 | Realized Decision-to-Outcome Intelligence (Stage 30) | **COMPLETE** | `outcome_intelligence_summary` / read-only evaluator reports `decisions=4, resolved=4, pending=0, unresolved=0`, strictly separating `HYPOTHETICAL — NOT EXECUTION P&L` counterfactuals. |
| 13 | Three-Pillar Advisory Feedback (Sup / Unsup / RL) | **COMPLETE** | Read-only advisory integration active with `auto_retrain_enabled=False`, `auto_promotion_enabled=False`, `rl.advisory_only=True`, `unsup.cluster_alpha_weight=0.0`. |
| 14 | Unified Decision Governance Ledger | **COMPLETE** | Stage 29 `STAGE29-UNIFIED-v1.1` summary surfaced read-only in Command Center and Subtab 9 with `execution_permitted=False`. |
| 15 | Model Governance & Automated Promotion Gate | **BLOCKED** | Promotion intentionally gated by `POL-GOV-2026-001` (`>=60` contiguous days, `>=100` forward obs, positive net return, `ENABLE_MODEL_AUTO_PROMOTION=False`, human sign-off required); current models are not production-ready. |
| 16 | Centralized Paper-Risk Halt Diagnostics | **COMPLETE** | `risk.operator_recovery.get_paper_risk_halt_diagnostics()` reads `paper_risk_state.json` strictly read-only, accurately flagging INR/USD `OVER_LIMIT_HALTED`. |
| 17 | Explicit Operator Paper-Risk Recovery Workflow | **COMPLETE** | `authorize_paper_risk_recovery()` + UI `PaperRiskRecoveryDialog` require operator name, reason `>=8` chars, exact confirmation phrase, headroom check, and immutable JSONL audit logging. |
| 18 | Risk Token Enforcement & Replay Protection | **COMPLETE** | `ENFORCE_RISK_TOKENS=True` locked via Pydantic validator; replay DB & secret key excluded from Git/packaging. |
| 19 | Controlled Autonomous Paper Trading | **BLOCKED** | Worker and FSM implemented, but `ENABLE_AUTONOMOUS_PAPER_TRADING=False` by default and live `paper_risk_state.json` remains `OVER_LIMIT_HALTED` for INR/USD. |
| 20 | Real-Money Live Broker Execution | **NOT IMPLEMENTED** | Permanently disabled by policy (`ENABLE_LIVE_TRADING=False`, `execution_permitted=False`) — paper/research platform only. |
| 21 | Native PySide6 Unified Command Center UI | **COMPLETE** | Implemented, wired, Stage 32 polished (`INSTITUTIONAL v2.2.0`, wrapped sidebar subtitle, unclipped `ExecPerm` header, 5 complete Regime rows, fake mock defaults replaced with honest states), and visually verified (`command_center.png`; 13 tabs, 12 nav buttons, zero DualMind widgets). |
| 22 | Quotex Workspace (Subtab 9) UI Alignment | **COMPLETE** | Wording harmonized with Command Center (`Running=`, `ProviderHealth=`, `ExecPerm=False (BLOCKED)`, `HYPOTHETICAL — NOT EXECUTION P&L`, `auto_retrain=False`). |
| 23 | Clean-Host Degradation & Missing-Provider Resilience | **COMPLETE** | Verified with empty `JARVIS_STORAGE_ROOT`, nonexistent `JARVIS_NEURAL_RESEARCH_ROOT`, and blocked optional modules — clean `UNAVAILABLE`/fail-closed responses without crash (note: `NSE/BSE` falls back read-only to bundled repo universe with `freshness=UNAVAILABLE`, `exec_perm=False`). |
| 24 | Windows Packaging, Checksums, Safe Uninstall & LFS Release | **COMPLETE** | PyInstaller v6.22.3 build exited `0`, `.spec` files clean (`0` DualMind/bridge hits), `dist/SHA256SUMS.txt` matches `dist/` and repo-root Git LFS copies, isolated `Setup.exe` install/upgrade/`--uninstall` passed preserving user data, self-contained frozen exe `--verify-and-exit` exited `0` (`5.21s`). |

*(Status summary at release: `17 COMPLETE`, `0 IMPLEMENTED — NEEDS INTEGRATION`, `3 PARTIAL`, `3 BLOCKED`, `1 NOT IMPLEMENTED` — total `24` capabilities.)*

---

## 3. Verified Build Checksums & Verification Results

### 3.1 `dist/SHA256SUMS.txt`
```text
b937b904aabb197476396430847aec1fbcb456461ae02ce995427bdd1b120359  TradingIntelligencePlatform.exe
55f5de0fe6172ea847e4bf6ea9741d25e7301dfbe970ee471a8c0b3d9b525e5f  Trading Intelligence Platform Setup.exe
5e9027ee5896e08cc02603657d2d7e4f514e953aad7568e7777b5e504e9da13d  desktop/assets/app_icon.ico
```

Artifact sizes: `TradingIntelligencePlatform.exe` (`177,678,223` bytes), `Trading Intelligence Platform Setup.exe` (`32,724,345` bytes), `desktop/assets/app_icon.ico` (`14,295` bytes).

### 3.2 Release Verification Status
- **Stage 31 Independent Verification:** **PASS** (165/165 focused pytest tests, zero active DualMind/bridge runtime coupling, all 5 protected assets intact).
- **Stage 32 Release Build & Independent Verification:** **PASS** (checksums match `dist/` & repo root, `.spec` files `0` DualMind/bridge hits, isolated `Setup.exe` install/upgrade/`--uninstall` passed preserving user data, launcher error log & offscreen/verify dialog guards passed, clean-host `v2.2.0` check passed, self-contained frozen exe `--verify-and-exit` exited `0` in `5.21s`, `#28` screenshot visually verified, all 5 protected assets intact).
- **GitHub Push (`origin/safe-release-baseline`):** Published in two non-force commits (Commit 1: source/removals/tests/packaging/docs; Commit 2: Git LFS `.exe` artifacts). See `git log` / remote branch history for exact SHAs.

---

## 4. Packaging & Upgrade Notes

- Full manifest of dependencies, hidden imports, excluded secrets, seed files, safety defaults, and install/upgrade/uninstall behavior: [`docs/PACKAGING_MANIFEST_v2.2.0.md`](file:///D:/ant/docs/PACKAGING_MANIFEST_v2.2.0.md).
- Upgrading from `v2.1.0` preserves `data/`, `models_store/`, `logs/`, and custom `desktop_config.json` keys while resetting `safety_defaults` to the enforced safe baseline.
- Uninstalling with `Trading Intelligence Platform Setup.exe --uninstall` removes only `TradingIntelligencePlatform.exe`, `app_icon.ico`, `tip_runtime_path.txt`, and shortcuts, preserving all user data and writing `uninstall_record.json`.
- Note on incident history: during Stage 31 development, one non-isolated verification call temporarily mutated `data/paper_trading/paper_risk_state.json`; it was archived under `backups/stage31_incident_audit/`, restored byte-for-byte (`479` bytes, SHA-256 prefix `369a17281cffc0f5`), and independently verified clean.

---

## 5. Known Limitations

- Real-money order execution is permanently disabled (`ENABLE_LIVE_TRADING=False`, `execution_permitted=False`).
- External Forex and Crypto research models currently exhibit negative post-cost net expectancy in Cycle #40; model promotion remains blocked pending positive forward performance and human review.
- Quotex live OTC feeds and Level-2 order-book data are unavailable due to lack of an official interface.
- `TradingIntelligencePlatform.exe` and `Trading Intelligence Platform Setup.exe` are unsigned Windows executables (Windows SmartScreen may prompt on first run).
- `desktop_config.json` enforces all 6 safety flags on install/upgrade, but `ENABLE_LIVE_TRADING`, `ENABLE_AUTONOMOUS_PAPER_TRADING`, `ENABLE_NEURAL_SHADOW`, and `ENABLE_MODEL_AUTO_PROMOTION` do not yet carry Pydantic hard-lock validators equivalent to `ENABLE_LOCAL_BRIDGE` and `ENFORCE_RISK_TOKENS`.
- Pre-import blocking of `market_data.providers.quotex.provider` raises `ModuleNotFoundError` via `data/ingestion/quotex.py:9` (module is bundled inside the packaged executable).
- Minor cosmetic truncation: Quotex Risk Gate cell displays `QUARANTINED_ISOLAT...` ellipses at default width.
