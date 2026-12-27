# JARVIS — Trading Intelligence Platform v2.3.0 Packaging Manifest

**Release Version:** `2.3.0` (`core.config.APP_VERSION` / `pyproject.toml` `[project].version`)  
**Previous Release:** `2.2.0` (preserved at [`docs/PACKAGING_MANIFEST_v2.2.0.md`](file:///D:/ant/docs/PACKAGING_MANIFEST_v2.2.0.md))  
**Architecture:** Independent Standalone Windows Desktop Application (**DualMind-Free**)  
**Safety Posture:** Paper / Research Only — Real-Money Live Trading Permanently Disabled  
**Target Platform:** Native Windows 10/11 (x64)  
**Repository Branch:** `safe-release-baseline`  
**Build Toolchain Verified:** Python `3.14.7` (`.venv`, `requires-python >= 3.12`), PyInstaller `6.22.3`  
**Status:** Build & Independent Verification **PASS** (Stage 35 / `v2.3.0`) — Ready for Git LFS Publication

---

## 1. Packaged Artifacts & Distribution Layout

| Artifact | Build Output Path | Repo Root Copy (Git LFS) | Purpose |
| :--- | :--- | :--- | :--- |
| Main Desktop Launcher | `dist/TradingIntelligencePlatform.exe` | `TradingIntelligencePlatform.exe` | PyInstaller `--onefile --windowed` desktop launcher (`desktop/launcher_entry.py`). |
| Windows Setup & Uninstaller | `dist/Trading Intelligence Platform Setup.exe` | `Trading Intelligence Platform Setup.exe` | PyInstaller `--onefile --windowed` installer / upgrader / safe uninstaller (`desktop/setup_installer.py`). |
| Multi-size Windows Icon | `desktop/assets/app_icon.ico` | `desktop/assets/app_icon.ico` | Generated 16/32/48/64/128/256 px `.ico` bundled via `--icon` and `--add-data`. |
| Artifact Checksum Manifest | `dist/SHA256SUMS.txt` | *(generated at build time)* | Lowercase hex SHA-256 digests for both `.exe` files and `desktop/assets/app_icon.ico`. |

Build command (non-installing release build):

```powershell
D:\ant\.venv\Scripts\python.exe D:\ant\desktop\build_windows_package.py --no-install
```

*(Omit `--no-install` only when installing onto the local operator workstation.)*

---

## 2. Explicit Source Packages Included (`pyproject.toml`)

Included under `[tool.setuptools.packages.find].include`:

- `core*`, `data*`, `features*`, `analysis*`, `models*`, `signals*`, `risk*`
- `backtesting*`, `paper_trading*`, `execution*`, `learning*`, `monitoring*`
- `api*`, `desktop*`, `intelligence*`, `neural_intelligence*`, `market_data*`
- `forex*`, `compliance*`, `policies*`, `research*`

**Explicitly Absent / Removed:**

- `bridge*` — **REMOVED** (entire directory deleted in Stage 31; backed up in `backups/stage31_dualmind_removal/`).
- `neural_intelligence.dualmind_adapter` — **REMOVED**.
- `signals.critique_evaluator` — **REMOVED**.
- `learning.critique_shadow_evaluator`, `learning.critique_store`, `learning.dualmind_impact_experiment` — **REMOVED**.

---

## 3. PyInstaller Configuration (`desktop/build_windows_package.py`)

### 3.1 `TradingIntelligencePlatform.exe`

- **Entrypoint:** `desktop/launcher_entry.py`
- **Flags:** `--noconfirm --clean --onefile --windowed --name TradingIntelligencePlatform --icon desktop/assets/app_icon.ico --paths <repo_root>`
- **Bundled Data (`--add-data`):** `desktop/assets/app_icon.ico;desktop/assets`
- **Submodule Collection (`--collect-submodules`):**
  - `intelligence` (`33` modules: top-level `data_sources`, `market_experts`, `market_structure`, `__init__` + `29` `intelligence.quotex.*` modules)
  - `neural_intelligence` (`11` modules: `candidate_lifecycle`, `contracts`, `data_pipeline`, `features_v2`, `inference_numpy`, `leakage_and_splits`, `prediction_contract`, `preprocessing`, `registry`, `shadow_runner`, `__init__`)
- **Explicit Hidden Imports (`_APP_HIDDEN_IMPORTS` — `23` entries):**
  - `core.config`, `core.storage_paths`, `core.system_lock`
  - `desktop.app`, `desktop.main_window`, `desktop.service_controller`, `desktop.quotex_tab`, `desktop.quotex_async_worker`, `desktop.forex_tab`, `desktop.chart_widget`, `desktop.theme`
  - `learning.evolution_engine`, `learning.evolution_features`, `learning.evolution_models`
  - `risk`, `risk.limits`, `risk.operator_recovery`
  - `intelligence.market_experts`, `intelligence.data_sources`
  - `neural_intelligence.candidate_lifecycle` *(added in v2.3.0)*
  - `signals.fusion`, `signals.prediction_engine`
  - `market_data.providers.quotex.provider`
- **Forbidden Imports Verified Absent:** Zero `bridge`, `dualmind`, `dualmind_adapter`, `critique_client`, `critique_evaluator`, `critique_store`, or `critique_shadow_evaluator` references. *(Unrelated `learning.paper_bridge`, `tzdata\zoneinfo\America\Cambridge_Bay`, and `pyarrow\include\arrow\c\bridge.h` are legitimate non-DualMind modules.)*
- **Launcher Hardening:**
  - Zero hardcoded `D:\ant` or `D:\DualMind` paths.
  - Resolves root dynamically via `JARVIS_APP_ROOT`, `tip_runtime_path.txt`, executable ancestors, or `%LOCALAPPDATA%\Programs\TradingIntelligencePlatform`.
  - Unexpected startup failures write structured tracebacks to `logs/launcher_error.log` (honoring `JARVIS_STORAGE_ROOT` when isolated) and show a native Windows `MessageBoxW` error dialog (skipped under `--verify-and-exit` or `QT_QPA_PLATFORM=offscreen`).

### 3.2 `Trading Intelligence Platform Setup.exe`

- **Entrypoint:** `desktop/setup_installer.py`
- **Flags:** `--noconfirm --clean --onefile --windowed --name "Trading Intelligence Platform Setup" --icon desktop/assets/app_icon.ico --paths <repo_root>`
- **Bundled Data (`--add-data`):** `desktop/assets/app_icon.ico;desktop/assets`
- **Hidden Import:** `core.config`
- **Fallback Version:** `APP_VERSION = "2.3.0"`

---

## 4. Core Runtime Dependencies (`pyproject.toml` / `requirements.txt`)

- **GUI & Plotting:** `PySide6==6.12.0` (`>=6.7.0`), `matplotlib==3.11.2` (`>=3.8.0`), `pillow==12.3.0` (`>=10.0.0`)
- **Configuration & Contracts:** `pydantic==2.13.5`, `pydantic-settings==2.15.0`, `python-dotenv==1.2.4`, `PyYAML==6.0.3`
- **Quantitative & ML Stack:** `numpy==2.5.3`, `pandas==3.0.6`, `scipy==1.18.1`, `pyarrow==25.0.1`, `joblib==1.6.0`, `scikit-learn==1.9.1`, `lightgbm==4.7.0`, `xgboost==3.4.1`
- **API, Async & Transport:** `fastapi==0.142.2`, `uvicorn==0.54.0`, `websockets==17.2`, `httpx==0.28.1`, `requests==2.34.2`, `aiohttp==3.14.3`, `prometheus_client==0.26.0`
- **Persistence:** `SQLAlchemy==2.1.3`, `aiosqlite==0.22.1`, `asyncpg==0.31.0`, `alembic==1.20.0`, `redis==8.1.0`
- **Packaging / Dev (optional):** `pyinstaller==6.22.3`, `pytest==9.1.1`, `pytest-asyncio==1.4.0`, `ruff==0.16.10`, `mypy==2.4.0`, `mlflow==3.16.1`

Full exact pinned dependency lock: [`requirements.txt`](file:///D:/ant/requirements.txt).

---

## 5. Seed Reference Universe Resources (Copied Only If Absent)

When `perform_installation()` runs with a source root different from `install_dir`, the following read-only reference master files under `data/universe/` are seeded **only if the destination file does not already exist**:

| File | Current Size (bytes) | Overwrite on Upgrade? |
| :--- | ---: | :--- |
| `data/universe/nse_equity_l.csv` | `183,561` | **NO** (seeded if absent only) |
| `data/universe/nse_instruments.csv` | `686,739` | **NO** (seeded if absent only) |
| `data/universe/bse_instruments.csv` | `783,123` | **NO** (seeded if absent only) |
| `data/universe/india_isin_sector_master.json` | `1,360,265` | **NO** (seeded if absent only) |

---

## 6. Excluded Secrets, Private Data & Non-Packaged Paths

The following MUST NEVER be bundled inside executables, committed to Git, or published in release artifacts:

- Environment & secret material: `.env`, `.env.local`, `.env.*.local`, `*.key`, `*.pem`, `*.cert`, `credentials.json`, `secrets/`, `data/security/`
- Private operational ledgers & trading state: `data/ledger/*.jsonl`, `data/paper_trading/`, `data/universe/quotex/`, `data/bridge/token_registry.json`, `*.db`, `*.sqlite`, `*.sqlite3`
- Private research / learning / evaluation ledgers & stores: `data/learning/resolved_learning_outcomes.jsonl`, `data/learning/model_evaluations_ledger.jsonl`, `data/learning/orchestrator_audit_ledger.jsonl`, `data/learning/orchestrator_state.json`, `data/learning/shadow_candidates.json`, external `feature_vectors_store.jsonl`, `realized_outcomes_ledger.jsonl`, `neural_candidates/`
- Model binaries, backups, logs & scratch workspaces: `models_store/`, `backups/`, `logs/`, `*.log`, `*.lock`, `scratch/`, `build/`, `dist/`
- Historical reports untouched by release staging: `reports/phase10_measured_metrics.json`

---

## 7. Enforced Safety Defaults (Immutable at Packaging & Install Time)

Both `core/config.py` (`Settings`) and `desktop/setup_installer.py` (`_ENFORCED_SAFETY_DEFAULTS`) enforce:

| Flag | Default / Enforced Value | Enforcement Mechanism |
| :--- | :--- | :--- |
| `ENABLE_LIVE_TRADING` | `False` | Default `False` in `Settings`; forced `False` on install/upgrade in `desktop_config.json`. |
| `ENABLE_AUTONOMOUS_PAPER_TRADING` | `False` | Default `False` in `Settings`; forced `False` on install/upgrade in `desktop_config.json`. |
| `ENABLE_NEURAL_SHADOW` | `False` | Default `False` in `Settings`; forced `False` on install/upgrade in `desktop_config.json`. |
| `ENABLE_MODEL_AUTO_PROMOTION` | `False` | Default `False` in `Settings`; forced `False` on install/upgrade in `desktop_config.json`. |
| `ENFORCE_RISK_TOKENS` | `True` | Fail-closed Pydantic `@field_validator` (raises `ValueError` if set `False`); forced `True` on install/upgrade. |
| `ENABLE_LOCAL_BRIDGE` | `False` | Fail-closed Pydantic `@field_validator` (raises `ValueError` if set `True`); runtime removed; forced `False` on install/upgrade. |

---

## 8. Install, Upgrade & Safe Uninstall Semantics

- **Install / Upgrade (`perform_installation`)**: Default `%LOCALAPPDATA%\Programs\TradingIntelligencePlatform` (override via `--install-dir`); creates required runtime directories without overwriting user data; seeds universe CSV/JSON files only if absent; merges `desktop_config.json` preserving custom user keys while bumping `version = "2.3.0"` and resetting `safety_defaults` to `_ENFORCED_SAFETY_DEFAULTS`; writes `tip_runtime_path.txt` only inside `install_dir` when source contains `desktop/app.py`; creates Desktop & Start Menu shortcuts unless `--no-shortcuts`.
- **Safe Uninstall (`uninstall_application` / `--uninstall`)**: Removes **ONLY** `TradingIntelligencePlatform.exe`, `app_icon.ico`, `tip_runtime_path.txt`, and shortcuts (when `remove_shortcuts=True`). Explicitly preserves `data/`, `models_store/`, `logs/`, and `desktop_config.json`, writing `uninstall_record.json`.
- **Process Locking (Stage 33 Fix)**: Windows `_pid_is_alive()` uses `kernel32.OpenProcess` + `GetExitCodeProcess` (`STILL_ACTIVE=259`) instead of `os.kill(pid, 0)` (which sends `CTRL_C_EVENT` on Windows).

---

## 9. Verified Build Artifact Checksums (`dist/SHA256SUMS.txt`)

| Artifact | SHA-256 | Size (bytes) |
| :--- | :--- | ---: |
| `TradingIntelligencePlatform.exe` | `e270f596e2389b4e2d2262c8eedcc02a0d6c7e59aa01cd4eaf57e27305932166` | `177,834,447` |
| `Trading Intelligence Platform Setup.exe` | `2e998169f48a80b75bd2b6d99452c143427965dea2486f64b6be75124ca320ad` | `32,724,243` |
| `desktop/assets/app_icon.ico` | `5e9027ee5896e08cc02603657d2d7e4f514e953aad7568e7777b5e504e9da13d` | `14,295` |

Verified independently in Stage 35 (`#83`): `dist/` copies match repo-root Git LFS artifacts byte-for-byte, both `.spec` files contain `0` hits for `dualmind|dual_mind|bridge|critique|jarvis_client`, app `Analysis-00.toc` bundles `candidate_lifecycle.py`, `operator_recovery.py`, `market_experts.py`, and `data_sources.py`, isolated `Setup.exe` install/upgrade/`--uninstall` passed preserving `data/`, `models_store/`, `logs/`, and `desktop_config.json`, and self-contained frozen `TradingIntelligencePlatform.exe --verify-and-exit` exited `0`.
