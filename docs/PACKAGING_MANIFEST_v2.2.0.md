# JARVIS — Trading Intelligence Platform v2.2.0 Packaging Manifest

**Release Version:** `2.2.0` (`core.config.APP_VERSION` / `pyproject.toml` `[project].version`)  
**Architecture:** Independent Standalone Windows Desktop Application (**DualMind-Free**)  
**Safety Posture:** Paper / Research Only — Real-Money Live Trading Permanently Disabled  
**Target Platform:** Native Windows 10/11 (x64)  
**Repository Branch:** `safe-release-baseline`  
**Build Toolchain Verified:** Python `3.14.7` (`.venv`, `requires-python >= 3.12`), PyInstaller `6.22.3`  
**Status:** Build & Independent Verification **PASS** (Stage 32) — Ready for Git LFS Publication

---

## 1. Packaged Artifacts & Distribution Layout

| Artifact | Build Output Path | Repo Root Copy (Git LFS) | Purpose |
| :--- | :--- | :--- | :--- |
| Main Desktop Launcher | `dist/TradingIntelligencePlatform.exe` | `TradingIntelligencePlatform.exe` | PyInstaller `--onefile --windowed` desktop launcher (`desktop/launcher_entry.py`). |
| Windows Setup & Uninstaller | `dist/Trading Intelligence Platform Setup.exe` | `Trading Intelligence Platform Setup.exe` | PyInstaller `--onefile --windowed` installer / upgrader / safe uninstaller (`desktop/setup_installer.py`). |
| Multi-size Windows Icon | `desktop/assets/app_icon.ico` | `desktop/assets/app_icon.ico` | Generated 16/32/48/64/128/256 px `.ico` bundled via `--icon` and `--add-data`. |
| Artifact Checksum Manifest | `dist/SHA256SUMS.txt` | *(generated at build time)* | Lowercase hex SHA-256 digests for both `.exe` files and `desktop/assets/app_icon.ico`. |

Build command (release verification / non-installing build):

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
  - `intelligence` (33 modules: top-level `data_sources`, `market_experts`, `market_structure`, `__init__` + 29 `intelligence.quotex.*` modules)
  - `neural_intelligence` (10 modules: `contracts`, `data_pipeline`, `features_v2`, `inference_numpy`, `leakage_and_splits`, `prediction_contract`, `preprocessing`, `registry`, `shadow_runner`, `__init__`)
- **Explicit Hidden Imports (`_APP_HIDDEN_IMPORTS`):**
  - `core.config`, `core.storage_paths`, `core.system_lock`
  - `desktop.app`, `desktop.main_window`, `desktop.service_controller`, `desktop.quotex_tab`, `desktop.quotex_async_worker`, `desktop.forex_tab`, `desktop.chart_widget`, `desktop.theme`
  - `learning.evolution_engine`, `learning.evolution_features`, `learning.evolution_models`
  - `risk`, `risk.limits`, `risk.operator_recovery`
  - `intelligence.market_experts`, `intelligence.data_sources`
  - `signals.fusion`, `signals.prediction_engine`
  - `market_data.providers.quotex.provider`
- **Forbidden Imports Verified Absent:** Zero `bridge`, `dualmind`, `dualmind_adapter`, `critique_client`, `critique_evaluator`, `critique_store`, or `critique_shadow_evaluator` references.
- **Launcher Hardening:**
  - Zero hardcoded `D:\ant` or `D:\DualMind` paths.
  - Resolves root dynamically via `JARVIS_APP_ROOT`, `tip_runtime_path.txt`, executable ancestors, or `%LOCALAPPDATA%\Programs\TradingIntelligencePlatform`.
  - Unexpected startup failures write structured tracebacks to `logs/launcher_error.log` (honoring `JARVIS_STORAGE_ROOT` when isolated) and show a native Windows `MessageBoxW` error dialog (skipped when `--verify-and-exit` or `QT_QPA_PLATFORM=offscreen`).

### 3.2 `Trading Intelligence Platform Setup.exe`

- **Entrypoint:** `desktop/setup_installer.py`
- **Flags:** `--noconfirm --clean --onefile --windowed --name "Trading Intelligence Platform Setup" --icon desktop/assets/app_icon.ico --paths <repo_root>`
- **Bundled Data (`--add-data`):** `desktop/assets/app_icon.ico;desktop/assets`
- **Hidden Import:** `core.config`
- **Fallback Version:** `APP_VERSION = "2.2.0"`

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

The following MUST NEVER be bundled inside executables, committed to Git, or published in release artifacts (enforced via `.gitignore` and release staging policy):

- Environment & secret material: `.env`, `.env.local`, `.env.*.local`, `*.key`, `*.pem`, `*.cert`, `credentials.json`, `secrets/`, `data/security/`
- Private operational ledgers & trading state: `data/ledger/*.jsonl`, `data/paper_trading/`, `data/universe/quotex/`, `data/bridge/token_registry.json`, `*.db`, `*.sqlite`, `*.sqlite3`
- Private learning/evaluation ledgers: `data/learning/resolved_learning_outcomes.jsonl`, `data/learning/model_evaluations_ledger.jsonl`, `data/learning/orchestrator_audit_ledger.jsonl`, `data/learning/orchestrator_state.json`, `data/learning/shadow_candidates.json`
- Model binaries, backups, logs & scratch workspaces: `models_store/`, `backups/`, `logs/`, `*.log`, `*.lock`, `scratch/`, `build/`, `dist/`
- External sibling projects (never referenced or touched): `D:\DualMind`, `D:\jweb`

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

*(Note: `ENABLE_LIVE_TRADING`, `ENABLE_AUTONOMOUS_PAPER_TRADING`, `ENABLE_NEURAL_SHADOW`, and `ENABLE_MODEL_AUTO_PROMOTION` default `False` in `Settings` and are overwritten to `False` in `desktop_config.json` on install/upgrade; adding Pydantic hard-lock validators to those four remains a tracked future hardening option.)*

---

## 8. Install, Upgrade & Safe Uninstall Semantics

### 8.1 Install & Upgrade (`perform_installation`)

- Default install directory: `%LOCALAPPDATA%\Programs\TradingIntelligencePlatform` (overrideable via `--install-dir`).
- Creates writable runtime directories without overwriting existing files: `data/ledger`, `data/paper_trading`, `data/learning/datasets`, `data/learning/reports`, `data/universe/quotex/candles`, `logs`, `models_store`.
- Copies `TradingIntelligencePlatform.exe` and `app_icon.ico`.
- Seeds universe reference CSV/JSON files only if absent.
- Records `tip_runtime_path.txt` inside `install_dir` only when installing from a source checkout containing `desktop/app.py` (never mutates the source checkout).
- Merges existing `desktop_config.json` (preserving user-added keys such as `auto_start_services`) while updating `version = "2.2.0"`, `features`, and forcibly resetting `safety_defaults` to `_ENFORCED_SAFETY_DEFAULTS`.
- Creates Desktop and Start Menu `.lnk` shortcuts unless `--no-shortcuts` is passed.
- CLI flags: `--silent`, `--no-shortcuts`, `--install-dir <path>`, `--source-root <path>`.

### 8.2 Safe Uninstall (`uninstall_application` / `--uninstall`)

- Invoked via `Trading Intelligence Platform Setup.exe --uninstall` (supports `--silent`, `--no-shortcuts`, `--install-dir <path>`).
- **Removes ONLY:**
  - `<install_dir>\TradingIntelligencePlatform.exe`
  - `<install_dir>\app_icon.ico`
  - `<install_dir>\tip_runtime_path.txt`
  - Desktop & Start Menu `Trading Intelligence Platform.lnk` shortcuts (when `remove_shortcuts=True`)
- **Explicitly PRESERVES (never deleted):**
  - `<install_dir>\data\`
  - `<install_dir>\models_store\`
  - `<install_dir>\logs\`
  - `<install_dir>\desktop_config.json`
- Writes `<install_dir>\uninstall_record.json` documenting timestamp, version, removed files/shortcuts, preserved paths, and any OS errors (e.g., locked executable).

---

## 9. Verified Build Artifact Checksums (`dist/SHA256SUMS.txt`)

| Artifact | SHA-256 | Size (bytes) |
| :--- | :--- | ---: |
| `TradingIntelligencePlatform.exe` | `b937b904aabb197476396430847aec1fbcb456461ae02ce995427bdd1b120359` | `177,678,223` |
| `Trading Intelligence Platform Setup.exe` | `55f5de0fe6172ea847e4bf6ea9741d25e7301dfbe970ee471a8c0b3d9b525e5f` | `32,724,345` |
| `desktop/assets/app_icon.ico` | `5e9027ee5896e08cc02603657d2d7e4f514e953aad7568e7777b5e504e9da13d` | `14,295` |

Verified independently in Stage 32 (`#32`): `dist/` copies match repo-root Git LFS artifacts byte-for-byte, both `.spec` files contain `0` hits for `dualmind|dual_mind|bridge|critique|jarvis_client`, isolated `Setup.exe` install/upgrade/`--uninstall` passed preserving `data/`, `models_store/`, `logs/`, and `desktop_config.json`, and self-contained frozen `TradingIntelligencePlatform.exe --verify-and-exit` exited `0` (`5.21s`).
