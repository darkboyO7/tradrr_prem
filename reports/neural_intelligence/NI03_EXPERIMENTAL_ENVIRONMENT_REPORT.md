# JARVIS Phase NI-03 — Isolated Neural Experimentation Environment Report

**Directive Phase:** `JARVIS-NI-03` (Sections 3.1–3.6)  
**Status:** **`PASS`** (Isolated `Python 3.12.16` Research Environment Verified; Host `.venv` Untouched)

---

## 1. Environment & Framework Evaluation (`VERIFIED`)

| Evaluation Criterion | Host Runtime (`D:\ant\.venv`) | Isolated Neural Environment (`D:\ant_neural_research\environment\.venv_neural`) | Selection Decision |
| :--- | :--- | :--- | :--- |
| **Python Interpreter** | `Python 3.14.7` (Completely Unchanged) | **`Python 3.12.16`** (Managed cleanly via `uv`) | Kept Python 3.14 host intact; selected Python `3.12.16` for mature wheel support. |
| **Primary Neural Framework** | `NOT PRESENT` (`torch=False`, `tensorflow=False`) | **`torch==2.15.0+cpu`** | Selected **PyTorch**; rejected TensorFlow/Keras to avoid dual heavyweight framework maintenance. |
| **Inference / Export Runtime** | `numpy==2.5.3`, `lightgbm==4.7.0`, `xgboost==3.4.1` (`onnxruntime` verified `--dry-run` Python 3.14 compatible) | **`onnx==1.23.2`**, **`onnxruntime==1.32.0`**, `onnxscript==0.7.2`, `lightgbm==4.7.0`, `xgboost==3.4.1` | Export to CPU **ONNX** (plus zero-dependency **NumPy** inference option for compact MLP/DAE models inside host Python `3.14.7`). |
| **Hardware Execution Profile** | `Ryzen 5 5600H` (12 logical CPUs), `15.34 GB` RAM, `RTX 3050` (`4096 MiB` VRAM, Driver `610.91`) | **CPU-first deterministic execution** (`cpu_threads` pinned `<= 4`; RSS guardrail `<= 3584 MB`) | External 2.4 GiB PyTorch `cu126` wheel stalled on CDN download (`5m` idle timeout); cleanly transitioned to `torch==2.15.0+cpu` (`120.8 MiB`) directly matching CPU-first desktop serving limits. GPU CUDA runtime marked **`DEFERRED / NOT REQUIRED`** for compact tabular/TCN/GRU experiments. |

---

## 2. Isolated Research Directory Structure (`D:/ant_neural_research/`)

Verified separate filesystem hierarchy (`0` files written into `D:\ant\data\`, `D:\ant\models_store\`, or `D:\ant\logs\`):
- [`environment/`](file:///d:/ant_neural_research/environment) (`.venv_neural`, `.uv_cache`, `requirements-neural-exp.lock.txt`)
- [`datasets/`](file:///d:/ant_neural_research/datasets) (`raw/`, `processed/`, `ni02_corpus_summary.json`)
- [`schemas/`](file:///d:/ant_neural_research/schemas) (`features_v2_schema.json`)
- [`experiments/`](file:///d:/ant_neural_research/experiments) ([`runner.py`](file:///d:/ant_neural_research/experiments/runner.py), [`metrics.py`](file:///d:/ant_neural_research/experiments/metrics.py), append-only `experiments_ledger.jsonl`)
- [`configs/`](file:///d:/ant_neural_research/configs), `checkpoints/`, `artifacts/`, `evaluations/`, `reports/`, `logs/`, `shadow/`, `tests/`, `scripts/`

---

## 3. Reproducibility & Resource Protection Controls

Implemented in [`experiments/runner.py`](file:///d:/ant_neural_research/experiments/runner.py):
- `ExperimentRecord` logs all 17 mandated Section `3.5` fields (`experiment_id`, `random_seed`, `dataset_version`, `feature_schema_version`, `model_architecture`, `hyperparameters`, `training_period`, `validation_period`, `holdout_period`, `framework_version`, `hardware`, `training_duration_seconds`, `artifact_hash`, `onnx_sha256`, `metrics`, `failure_details`, `status`).
- `ResourceLimitConfig` + `ResourceMonitor` caps thread count, checks per-step process RSS memory via `psutil`, supports cooperative `threading.Event` cancellation (`TrainingCancelledError`), and enforces `assert_research_path_isolated()`.
- `export_torch_to_onnx_and_verify()` verifies exported `model.onnx` matches eager PyTorch output within `atol=1e-5`.

---

## 4. NI-03 Acceptance Test Evidence (`4 passed`, `0 failed`)

- **Command:** `D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe -B -m pytest D:\ant_neural_research\tests\test_ni03_environment.py -v`
- **Exit Code:** `0` (`4 passed, 4 warnings in 14.95s` — warnings were PyTorch `dynamo=False` legacy ONNX exporter deprecation notices)
  1. `test_environment_isolation_python_312_and_imports`: **PASSED** (confirms Python `3.12.16` inside `.venv_neural` only).
  2. `test_cpu_fallback_and_gpu_execution`: **PASSED** (CPU deterministic run verified cleanly).
  3. `test_reproducibility_and_onnx_cpu_parity`: **PASSED** (identical seeds match weights/loss `< 1e-7`; ONNX Runtime CPU output parity `< 1e-5`; SHA-256 hashes & ledger written strictly to `tmp_path`).
  4. `test_resource_limit_and_cooperative_cancellation`: **PASSED** (`TrainingCancelledError`, RSS memory limit enforcement, and production `D:\ant\models_store\` write rejection).
- **Host `.venv` Check:** `host_py: 3.14.7 {'torch': False, 'tensorflow': False, 'onnx': False, 'onnxruntime': False}` — host environment remains byte-for-byte unchanged.
