"""Quotex Phase 6: Intelligent Resource Management & Dataset-Size-Aware Planner.

Provides zero-external-dependency hardware probing, cached CUDA capability detection
for the isolated neural virtual environment, deterministic workload cost estimation,
dataset-size & memory-aware compute tier planning, and atomic telemetry persistence.

Enforces all JARVIS Quotex governance invariants:
- Strict `OTC` vs `NON_OTC` track separation (`QuotexOTCClassification`).
- Fail-closed genuine-data enforcement (`require_genuine_data=True` never authorizes
  neural or ML/RL training on unverified/non-genuine datasets).
- Storage isolation enforcement via `assert_isolated_storage_write`.
- Zero live execution or automatic production promotion authority.
"""

from __future__ import annotations

import ctypes
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import threading
import time
from typing import Any

from core.config import settings
from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write, get_storage_root, resolve_default_research_root
from learning.evolution_models import NEURAL_VENV_PYTHON

logger = get_logger("quotex_resource_manager")

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"

COMPUTE_TIERS: tuple[str, ...] = (
    "CACHED_REUSE",
    "LIGHT_STRUCTURE_ONLY",
    "DISCOVERY_AND_BANDIT_ONLY",
    "FAST_GBDT_UNSUP_RL",
    "FULL_UNIFIED_INCLUDING_NEURAL",
)

MIN_ROWS_FOR_DISCOVERY_RL = 60
MIN_ROWS_FOR_GBDT = 160
MIN_ROWS_FOR_NEURAL = 250
LOW_RAM_DOWNGRADE_MB = 900.0
CUDA_PROBE_CACHE_TTL_S = 1800.0
CUDA_PROBE_ERROR_TTL_S = 60.0
MAX_TELEMETRY_HISTORY = 200


class _MEMORYSTATUSEX(ctypes.Structure):
    """Win32 MEMORYSTATUSEX structure for zero-dependency RAM probing."""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    return parsed if math.isfinite(parsed) else float(default)


def _to_json_safe(value: Any) -> Any:
    """Convert arbitrary nested telemetry values into finite JSON-serializable objects."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_json_safe(v) for v in value]
    item_fn = getattr(value, "item", None)
    if callable(item_fn):
        try:
            return _to_json_safe(item_fn())
        except Exception:
            pass
    tolist_fn = getattr(value, "tolist", None)
    if callable(tolist_fn):
        try:
            return _to_json_safe(tolist_fn())
        except Exception:
            pass
    return str(value)


def _normalize_otc_track(otc_track: str) -> str:
    """Validate and normalize Quotex track strictly into 'OTC' or 'NON_OTC'."""
    s = str(otc_track or "").strip().upper()
    if s == "NON_OTC" or "NON_OTC" in s or "NON-OTC" in s:
        return "NON_OTC"
    if s == "OTC" or s.startswith("QUOTEX_OTC") or "_OTC" in s or "(OTC)" in s:
        return "OTC"
    raise ValueError(
        f"Invalid Quotex otc_track {otc_track!r}; strict track separation requires 'OTC' or 'NON_OTC'."
    )


def _probe_system_memory_mb() -> dict[str, Any]:
    """Query physical RAM without third-party dependencies via Win32 or POSIX fallbacks."""
    if sys.platform == "win32" and hasattr(ctypes, "windll"):
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_bytes = float(stat.ullTotalPhys)
                avail_bytes = float(stat.ullAvailPhys)
                total_mb = round(total_bytes / (1024.0 * 1024.0), 1)
                avail_mb = round(avail_bytes / (1024.0 * 1024.0), 1)
                used_pct = (
                    round(max(0.0, min(100.0, (1.0 - (avail_bytes / total_bytes)) * 100.0)), 1)
                    if total_bytes > 0.0
                    else round(float(stat.dwMemoryLoad), 1)
                )
                return {
                    "total_ram_mb": total_mb,
                    "available_ram_mb": avail_mb,
                    "ram_used_pct": used_pct,
                    "memory_probe_source": "GlobalMemoryStatusEx",
                    "ram_probe_ok": total_mb > 0.0,
                }
        except Exception:
            pass

    proc_meminfo = Path("/proc/meminfo")
    if proc_meminfo.exists():
        try:
            kv: dict[str, float] = {}
            for line in proc_meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if parts:
                    kv[key.strip()] = float(parts[0])
            total_kb = kv.get("MemTotal", 0.0)
            avail_kb = kv.get("MemAvailable")
            if avail_kb is None and total_kb > 0.0:
                avail_kb = kv.get("MemFree", 0.0) + kv.get("Buffers", 0.0) + kv.get("Cached", 0.0)
            if total_kb > 0.0 and avail_kb is not None:
                total_mb = round(total_kb / 1024.0, 1)
                avail_mb = round(max(0.0, avail_kb) / 1024.0, 1)
                used_pct = round(max(0.0, min(100.0, (1.0 - (avail_kb / total_kb)) * 100.0)), 1)
                return {
                    "total_ram_mb": total_mb,
                    "available_ram_mb": avail_mb,
                    "ram_used_pct": used_pct,
                    "memory_probe_source": "proc_meminfo",
                    "ram_probe_ok": True,
                }
        except Exception:
            pass

    if hasattr(os, "sysconf"):
        try:
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            phys_pages = int(os.sysconf("SC_PHYS_PAGES"))
            avail_pages = int(os.sysconf("SC_AVPHYS_PAGES"))
            if page_size > 0 and phys_pages > 0:
                total_bytes = float(page_size * phys_pages)
                avail_bytes = float(max(0, page_size * avail_pages))
                total_mb = round(total_bytes / (1024.0 * 1024.0), 1)
                avail_mb = round(avail_bytes / (1024.0 * 1024.0), 1)
                used_pct = round(max(0.0, min(100.0, (1.0 - (avail_bytes / total_bytes)) * 100.0)), 1)
                return {
                    "total_ram_mb": total_mb,
                    "available_ram_mb": avail_mb,
                    "ram_used_pct": used_pct,
                    "memory_probe_source": "os_sysconf",
                    "ram_probe_ok": True,
                }
        except Exception:
            pass

    return {
        "total_ram_mb": 0.0,
        "available_ram_mb": 0.0,
        "ram_used_pct": 0.0,
        "memory_probe_source": "UNAVAILABLE",
        "ram_probe_ok": False,
    }


class QuotexResourceManager:
    """Dataset-size, memory, and hardware-aware compute planner for Quotex research."""

    def __init__(self, *, research_root: Path | str | None = None) -> None:
        if research_root is not None and str(research_root).strip():
            self.research_root = Path(research_root)
        else:
            st_root = get_storage_root()
            self.research_root = (
                (st_root / "quotex_research") if st_root is not None else DEFAULT_QUOTEX_RESEARCH_ROOT
            )
        assert_isolated_storage_write(self.research_root)

        self.evolution_dir = self.research_root / "evolution"
        assert_isolated_storage_write(self.evolution_dir)
        self.evolution_dir.mkdir(parents=True, exist_ok=True)

        self.telemetry_path = self.evolution_dir / "quotex_resource_telemetry.json"
        assert_isolated_storage_write(self.telemetry_path)

        self._lock = threading.RLock()
        self._cuda_probe_cache: dict[str, Any] | None = None

    @staticmethod
    def _assert_governance() -> None:
        if settings.ENABLE_LIVE_TRADING:
            raise PermissionError("Live trading must remain disabled during Quotex resource planning.")
        if settings.ENABLE_MODEL_AUTO_PROMOTION:
            raise PermissionError("Model auto-promotion must remain disabled for Quotex research.")

    def _default_telemetry_state(self) -> dict[str, Any]:
        return {
            "subsystem": "QUOTEX_RESOURCE_MANAGER",
            "schema_version": "1.0",
            "research_root": str(self.research_root),
            "evolution_dir": str(self.evolution_dir),
            "cuda_probe": {},
            "last_workload_plan": None,
            "plans_by_track": {},
            "last_task": None,
            "summary": {
                "total_tasks_recorded": 0,
                "total_executed": 0,
                "total_skipped_cached": 0,
                "total_duration_s": 0.0,
                "tier_counts": {},
                "task_stats": {},
            },
            "recent_tasks": [],
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }

    def _load_telemetry_state(self) -> dict[str, Any]:
        default = self._default_telemetry_state()
        if not self.telemetry_path.exists():
            return default
        try:
            raw = json.loads(self.telemetry_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = dict(default)
                merged.update(raw)
                if not isinstance(merged.get("summary"), dict):
                    merged["summary"] = dict(default["summary"])
                if not isinstance(merged.get("recent_tasks"), list):
                    merged["recent_tasks"] = []
                if not isinstance(merged.get("plans_by_track"), dict):
                    merged["plans_by_track"] = {}
                if not isinstance(merged.get("cuda_probe"), dict):
                    merged["cuda_probe"] = {}
                return merged
        except Exception:
            pass
        return default

    def _atomic_write_json(self, path: Path, payload: dict[str, Any]) -> None:
        assert_isolated_storage_write(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _get_cached_cuda_probe(self, venv_path: Path, venv_exists: bool) -> dict[str, Any] | None:
        """Return valid cached CUDA probe from memory or telemetry store if unexpired."""
        venv_str = str(venv_path)
        now_mono = time.monotonic()
        if self._cuda_probe_cache is not None:
            c = self._cuda_probe_cache
            ttl = float(c.get("ttl_s", CUDA_PROBE_CACHE_TTL_S))
            if (
                c.get("neural_venv_python") == venv_str
                and bool(c.get("neural_venv_available")) == venv_exists
                and 0.0 <= (now_mono - float(c.get("mono_ts", -1e18))) <= ttl
            ):
                return dict(c)

        state = self._load_telemetry_state()
        disk_probe = state.get("cuda_probe")
        if isinstance(disk_probe, dict) and disk_probe.get("probed"):
            now_epoch = time.time()
            cached_epoch = _safe_float(disk_probe.get("probed_epoch_s"), -1.0)
            ttl = float(disk_probe.get("ttl_s", CUDA_PROBE_CACHE_TTL_S))
            if (
                disk_probe.get("neural_venv_python") == venv_str
                and bool(disk_probe.get("neural_venv_available")) == venv_exists
                and cached_epoch > 0.0
                and 0.0 <= (now_epoch - cached_epoch) <= ttl
            ):
                hydrated = dict(disk_probe)
                hydrated["mono_ts"] = now_mono - max(0.0, now_epoch - cached_epoch)
                self._cuda_probe_cache = hydrated
                return dict(hydrated)
        return None

    def _run_neural_cuda_probe(self, venv_path: Path, venv_exists: bool) -> dict[str, Any]:
        """Run a single bounded subprocess check for PyTorch CUDA inside NEURAL_VENV_PYTHON."""
        now_mono = time.monotonic()
        now_epoch = time.time()
        cuda_available = False
        cuda_device_name = ""
        probe_ok = False
        probe_error = ""

        if not venv_exists:
            probe_ok = True
        else:
            probe_code = (
                "import importlib, json; "
                "t = importlib.import_module('torch'); "
                "ok = bool(t.cuda.is_available()); "
                "name = str(t.cuda.get_device_name(0)) if ok else ''; "
                "print(json.dumps({'cuda_available': ok, 'cuda_device_name': name}))"
            )
            try:
                proc = subprocess.run(
                    [str(venv_path), "-c", probe_code],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                    for ln in reversed(lines):
                        try:
                            parsed = json.loads(ln)
                            if isinstance(parsed, dict) and "cuda_available" in parsed:
                                cuda_available = bool(parsed["cuda_available"])
                                cuda_device_name = str(parsed.get("cuda_device_name", "") or "")
                                probe_ok = True
                                break
                        except json.JSONDecodeError:
                            continue
                if not probe_ok:
                    stderr_tail = (proc.stderr or "").strip()[-240:]
                    probe_error = f"returncode={proc.returncode} {stderr_tail}".strip()
            except Exception as exc:
                probe_error = str(exc)

        ttl_s = CUDA_PROBE_CACHE_TTL_S if probe_ok else CUDA_PROBE_ERROR_TTL_S
        entry: dict[str, Any] = {
            "probed": True,
            "probe_ok": probe_ok,
            "cuda_available": cuda_available,
            "cuda_device_name": cuda_device_name,
            "neural_venv_python": str(venv_path),
            "neural_venv_available": venv_exists,
            "probe_error": probe_error,
            "ttl_s": ttl_s,
            "probed_epoch_s": round(now_epoch, 3),
            "probed_at_utc": datetime.now(UTC).isoformat(),
            "mono_ts": now_mono,
        }
        self._cuda_probe_cache = dict(entry)

        state = self._load_telemetry_state()
        state["cuda_probe"] = {k: v for k, v in entry.items() if k != "mono_ts"}
        state["updated_at_utc"] = entry["probed_at_utc"]
        self._atomic_write_json(self.telemetry_path, state)
        return entry

    def probe_hardware(self, *, probe_neural_cuda: bool = False) -> dict[str, Any]:
        """Collect zero-dependency CPU/RAM telemetry and optional cached neural CUDA status."""
        cpu_count = max(1, int(os.cpu_count() or 1))
        mem = _probe_system_memory_mb()
        avail_ram = float(mem["available_ram_mb"])
        ram_probe_ok = bool(mem["ram_probe_ok"])

        base_workers = max(1, min(8, cpu_count - 1 if cpu_count > 2 else cpu_count))
        if ram_probe_ok and avail_ram < LOW_RAM_DOWNGRADE_MB:
            recommended_workers = 1
        elif ram_probe_ok and avail_ram < (LOW_RAM_DOWNGRADE_MB * 2.0):
            recommended_workers = min(base_workers, 2)
        else:
            recommended_workers = base_workers

        venv_path = Path(NEURAL_VENV_PYTHON)
        venv_exists = venv_path.exists()

        with self._lock:
            cached_cuda = self._get_cached_cuda_probe(venv_path, venv_exists)
            if cached_cuda is not None:
                cuda_available = bool(cached_cuda["cuda_available"])
                cuda_device_name = str(cached_cuda.get("cuda_device_name", ""))
                cuda_probed = True
                cuda_probe_cached = True
            elif probe_neural_cuda:
                fresh_cuda = self._run_neural_cuda_probe(venv_path, venv_exists)
                cuda_available = bool(fresh_cuda["cuda_available"])
                cuda_device_name = str(fresh_cuda.get("cuda_device_name", ""))
                cuda_probed = True
                cuda_probe_cached = False
            else:
                cuda_available = False
                cuda_device_name = ""
                cuda_probed = False
                cuda_probe_cached = False

        device_target = "CUDA_GPU" if cuda_available else "CPU"
        return {
            "cpu_count": cpu_count,
            "recommended_worker_threads": recommended_workers,
            "total_ram_mb": mem["total_ram_mb"],
            "available_ram_mb": mem["available_ram_mb"],
            "ram_used_pct": mem["ram_used_pct"],
            "ram_probe_ok": ram_probe_ok,
            "memory_probe_source": mem["memory_probe_source"],
            "cuda_available": cuda_available,
            "cuda_device_name": cuda_device_name,
            "cuda_probed": cuda_probed,
            "cuda_probe_cached": cuda_probe_cached,
            "device_target": device_target,
            "neural_venv_available": venv_exists,
            "neural_venv_python": str(venv_path),
            "platform": platform.system(),
            "probed_at_utc": datetime.now(UTC).isoformat(),
        }

    def estimate_workload_cost(
        self,
        *,
        post_warmup_rows: int,
        n_features: int = 38,
        include_neural: bool = False,
        include_unsupervised: bool = True,
        include_rl: bool = True,
        include_gbdt: bool = True,
    ) -> dict[str, Any]:
        """Deterministically estimate execution time (seconds) and peak RAM (MB)."""
        rows = max(0, int(post_warmup_rows))
        feats = max(1, int(n_features))

        if rows == 0:
            return {
                "post_warmup_rows": 0,
                "n_features": feats,
                "include_gbdt": bool(include_gbdt),
                "include_unsupervised": bool(include_unsupervised),
                "include_rl": bool(include_rl),
                "include_neural": bool(include_neural),
                "estimated_duration_s": 0.0,
                "estimated_peak_ram_mb": 0.0,
                "components_duration_s": {
                    "preprocess": 0.0,
                    "gbdt": 0.0,
                    "unsupervised": 0.0,
                    "rl": 0.0,
                    "neural": 0.0,
                },
            }

        row_scale = rows / 250.0
        feat_scale = feats / 38.0
        work_units = row_scale * (0.65 + 0.35 * feat_scale)

        prep_dur = 0.08 + 0.12 * row_scale
        prep_ram = 64.0 + (rows * feats * 8.0 * 12.0) / (1024.0 * 1024.0)

        gbdt_dur = (1.20 + 1.15 * work_units) if include_gbdt else 0.0
        gbdt_ram = (140.0 + 22.0 * work_units) if include_gbdt else 0.0

        unsup_dur = (0.35 + 0.45 * work_units) if include_unsupervised else 0.0
        unsup_ram = (40.0 + 8.0 * work_units) if include_unsupervised else 0.0

        rl_dur = (0.20 + 0.25 * row_scale) if include_rl else 0.0
        rl_ram = (24.0 + 4.0 * row_scale) if include_rl else 0.0

        neural_dur = (3.50 + 3.20 * work_units) if include_neural else 0.0
        neural_ram = (520.0 + 45.0 * work_units) if include_neural else 0.0

        total_dur = round(prep_dur + gbdt_dur + unsup_dur + rl_dur + neural_dur, 3)
        total_ram = round(prep_ram + gbdt_ram + unsup_ram + rl_ram + neural_ram, 2)

        return {
            "post_warmup_rows": rows,
            "n_features": feats,
            "include_gbdt": bool(include_gbdt),
            "include_unsupervised": bool(include_unsupervised),
            "include_rl": bool(include_rl),
            "include_neural": bool(include_neural),
            "estimated_duration_s": total_dur,
            "estimated_peak_ram_mb": total_ram,
            "components_duration_s": {
                "preprocess": round(prep_dur, 3),
                "gbdt": round(gbdt_dur, 3),
                "unsupervised": round(unsup_dur, 3),
                "rl": round(rl_dur, 3),
                "neural": round(neural_dur, 3),
            },
        }

    def plan_workload(
        self,
        *,
        otc_track: str,
        bar_count: int,
        post_warmup_rows: int,
        genuinely_verified: bool,
        data_watermark: str,
        last_cached_watermark: str = "",
        force_retrain: bool = False,
        requested_use_neural: bool = True,
        require_genuine_data: bool = True,
    ) -> dict[str, Any]:
        """Compute dataset-size, provenance, watermark, and RAM-aware workload plan."""
        self._assert_governance()
        track = _normalize_otc_track(otc_track)

        clean_bars = max(0, int(bar_count))
        clean_rows = max(0, int(post_warmup_rows))
        wm = str(data_watermark or "").strip()
        last_wm = str(last_cached_watermark or "").strip()
        verified = bool(genuinely_verified)
        req_genuine = bool(require_genuine_data)
        global_neural_enabled = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
        req_neural = bool(requested_use_neural) and global_neural_enabled
        force = bool(force_retrain)

        if wm and wm == last_wm and not force:
            hw = self.probe_hardware(probe_neural_cuda=False)
            cost = self.estimate_workload_cost(
                post_warmup_rows=0,
                n_features=0,
                include_gbdt=False,
                include_unsupervised=False,
                include_rl=False,
                include_neural=False,
            )
            plan: dict[str, Any] = {
                "otc_track": track,
                "bar_count": clean_bars,
                "post_warmup_rows": clean_rows,
                "genuinely_verified": verified,
                "require_genuine_data": req_genuine,
                "data_watermark": wm,
                "last_cached_watermark": last_wm,
                "force_retrain": force,
                "requested_use_neural": bool(requested_use_neural),
                "global_enable_neural_shadow": global_neural_enabled,
                "effective_use_neural": req_neural,
                "skip_redundant_retrain": True,
                "compute_tier": "CACHED_REUSE",
                "allow_structure": False,
                "allow_gbdt": False,
                "allow_unsupervised": False,
                "allow_rl": False,
                "allow_neural": False,
                "recommended_worker_threads": hw["recommended_worker_threads"],
                "device_target": "CPU",
                "hardware_device_target": hw["device_target"],
                "cuda_available": hw["cuda_available"],
                "available_ram_mb": hw["available_ram_mb"],
                "total_ram_mb": hw["total_ram_mb"],
                "neural_venv_available": hw["neural_venv_available"],
                "estimated_duration_s": cost["estimated_duration_s"],
                "estimated_peak_ram_mb": cost["estimated_peak_ram_mb"],
                "cost_estimate": cost,
                "rationale": (
                    f"Cache hit on watermark '{wm}' for {track} track (force_retrain=False); "
                    "skipping redundant retrain and reusing cached artifacts."
                ),
                "planned_at_utc": datetime.now(UTC).isoformat(),
            }
            self._persist_plan(plan)
            return plan

        genuine_blocked = req_genuine and not verified
        should_probe_cuda = (
            not genuine_blocked
            and clean_rows >= MIN_ROWS_FOR_NEURAL
            and req_neural
        )
        hw = self.probe_hardware(probe_neural_cuda=should_probe_cuda)
        avail_ram = float(hw.get("available_ram_mb", 0.0))
        ram_probe_ok = bool(hw.get("ram_probe_ok", True))
        low_ram = (ram_probe_ok and avail_ram < LOW_RAM_DOWNGRADE_MB) or (0.0 < avail_ram < LOW_RAM_DOWNGRADE_MB)
        neural_venv_ok = bool(hw.get("neural_venv_available", True))

        if genuine_blocked:
            compute_tier = "LIGHT_STRUCTURE_ONLY"
            allow_gbdt = False
            allow_unsupervised = False
            allow_rl = False
            allow_neural = False
            rationale = (
                f"Dataset for {track} track is unverified/non-genuine while require_genuine_data=True; "
                "neural, GBDT, unsupervised, and RL training are blocked (LIGHT_STRUCTURE_ONLY)."
            )
        elif clean_rows < MIN_ROWS_FOR_DISCOVERY_RL:
            compute_tier = "LIGHT_STRUCTURE_ONLY"
            allow_gbdt = False
            allow_unsupervised = False
            allow_rl = False
            allow_neural = False
            rationale = (
                f"Small {track} sample (post_warmup_rows={clean_rows} < {MIN_ROWS_FOR_DISCOVERY_RL}, "
                f"bars={clean_bars}); restricting to LIGHT_STRUCTURE_ONLY."
            )
        elif clean_rows < MIN_ROWS_FOR_GBDT:
            compute_tier = "DISCOVERY_AND_BANDIT_ONLY"
            allow_gbdt = False
            allow_unsupervised = True
            allow_rl = True
            allow_neural = False
            rationale = (
                f"Limited {track} sample ({MIN_ROWS_FOR_DISCOVERY_RL} <= post_warmup_rows={clean_rows} < "
                f"{MIN_ROWS_FOR_GBDT}); selecting DISCOVERY_AND_BANDIT_ONLY (unsupervised + RL, no GBDT/neural)."
            )
        elif clean_rows < MIN_ROWS_FOR_NEURAL:
            compute_tier = "FAST_GBDT_UNSUP_RL"
            allow_gbdt = True
            allow_unsupervised = True
            allow_rl = True
            allow_neural = False
            rationale = (
                f"Moderate {track} sample ({MIN_ROWS_FOR_GBDT} <= post_warmup_rows={clean_rows} < "
                f"{MIN_ROWS_FOR_NEURAL}); selecting FAST_GBDT_UNSUP_RL "
                "(neural training not justified below 250 post-warmup rows)."
            )
        elif low_ram:
            compute_tier = "FAST_GBDT_UNSUP_RL"
            allow_gbdt = True
            allow_unsupervised = True
            allow_rl = True
            allow_neural = False
            rationale = (
                f"Available RAM ({avail_ram:.1f} MB < {LOW_RAM_DOWNGRADE_MB:.0f} MB) constrains {track} "
                f"workload (post_warmup_rows={clean_rows}); downgrading to FAST_GBDT_UNSUP_RL (neural disabled)."
            )
        elif req_neural and not neural_venv_ok:
            compute_tier = "FAST_GBDT_UNSUP_RL"
            allow_gbdt = True
            allow_unsupervised = True
            allow_rl = True
            allow_neural = False
            rationale = (
                f"Neural venv unavailable at '{NEURAL_VENV_PYTHON}' for {track} workload "
                f"(post_warmup_rows={clean_rows}); downgrading to FAST_GBDT_UNSUP_RL."
            )
        else:
            compute_tier = "FULL_UNIFIED_INCLUDING_NEURAL"
            allow_gbdt = True
            allow_unsupervised = True
            allow_rl = True
            allow_neural = bool(req_neural)
            if allow_neural:
                rationale = (
                    f"Verified {track} dataset (post_warmup_rows={clean_rows} >= {MIN_ROWS_FOR_NEURAL}) "
                    f"and available RAM ({avail_ram:.1f} MB); authorizing FULL_UNIFIED_INCLUDING_NEURAL "
                    f"on {hw['device_target']}."
                )
            else:
                rationale = (
                    f"Verified {track} dataset (post_warmup_rows={clean_rows} >= {MIN_ROWS_FOR_NEURAL}) "
                    f"and available RAM ({avail_ram:.1f} MB); FULL_UNIFIED_INCLUDING_NEURAL tier selected "
                    f"with allow_neural=False ({'ENABLE_NEURAL_SHADOW=False override' if (requested_use_neural and not global_neural_enabled) else 'requested_use_neural=False'})."
                )

        if not verified and not req_genuine:
            rationale = f"{rationale} [non-genuine override active: require_genuine_data=False]"

        cost = self.estimate_workload_cost(
            post_warmup_rows=clean_rows,
            n_features=38,
            include_gbdt=allow_gbdt,
            include_unsupervised=allow_unsupervised,
            include_rl=allow_rl,
            include_neural=allow_neural,
        )

        plan = {
            "otc_track": track,
            "bar_count": clean_bars,
            "post_warmup_rows": clean_rows,
            "genuinely_verified": verified,
            "require_genuine_data": req_genuine,
            "data_watermark": wm,
            "last_cached_watermark": last_wm,
            "force_retrain": force,
            "requested_use_neural": bool(requested_use_neural),
            "global_enable_neural_shadow": global_neural_enabled,
            "effective_use_neural": req_neural,
            "skip_redundant_retrain": False,
            "compute_tier": compute_tier,
            "allow_structure": True,
            "allow_gbdt": allow_gbdt,
            "allow_unsupervised": allow_unsupervised,
            "allow_rl": allow_rl,
            "allow_neural": allow_neural,
            "recommended_worker_threads": hw["recommended_worker_threads"],
            "device_target": hw["device_target"] if allow_neural else "CPU",
            "hardware_device_target": hw["device_target"],
            "cuda_available": hw["cuda_available"],
            "available_ram_mb": hw["available_ram_mb"],
            "total_ram_mb": hw["total_ram_mb"],
            "neural_venv_available": neural_venv_ok,
            "estimated_duration_s": cost["estimated_duration_s"],
            "estimated_peak_ram_mb": cost["estimated_peak_ram_mb"],
            "cost_estimate": cost,
            "rationale": rationale,
            "planned_at_utc": datetime.now(UTC).isoformat(),
        }
        self._persist_plan(plan)
        return plan

    def _persist_plan(self, plan: dict[str, Any]) -> None:
        with self._lock:
            state = self._load_telemetry_state()
            safe_plan = _to_json_safe(plan)
            state["last_workload_plan"] = safe_plan
            plans_by_track = state.setdefault("plans_by_track", {})
            plans_by_track[str(plan["otc_track"])] = safe_plan
            state["updated_at_utc"] = plan["planned_at_utc"]
            self._atomic_write_json(self.telemetry_path, state)

    def record_task_telemetry(
        self,
        *,
        task_name: str,
        compute_tier: str,
        duration_s: float,
        skipped_cached: bool = False,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist a completed or cache-skipped task execution record atomically."""
        clean_name = str(task_name or "unnamed_task").strip() or "unnamed_task"
        clean_tier = str(compute_tier or "UNKNOWN").strip().upper() or "UNKNOWN"
        clean_dur = round(max(0.0, _safe_float(duration_s, 0.0)), 4)
        clean_skipped = bool(skipped_cached)
        clean_details = _to_json_safe(details) if isinstance(details, dict) else {}
        now_iso = datetime.now(UTC).isoformat()

        entry: dict[str, Any] = {
            "task_name": clean_name,
            "compute_tier": clean_tier,
            "duration_s": clean_dur,
            "skipped_cached": clean_skipped,
            "details": clean_details,
            "recorded_at_utc": now_iso,
        }

        with self._lock:
            state = self._load_telemetry_state()
            summary = state["summary"]
            summary["total_tasks_recorded"] = int(summary.get("total_tasks_recorded", 0)) + 1
            if clean_skipped:
                summary["total_skipped_cached"] = int(summary.get("total_skipped_cached", 0)) + 1
            else:
                summary["total_executed"] = int(summary.get("total_executed", 0)) + 1
            summary["total_duration_s"] = round(float(summary.get("total_duration_s", 0.0)) + clean_dur, 4)

            tier_counts = summary.setdefault("tier_counts", {})
            tier_counts[clean_tier] = int(tier_counts.get(clean_tier, 0)) + 1

            task_stats = summary.setdefault("task_stats", {})
            prev = task_stats.get(clean_name, {})
            new_cnt = int(prev.get("count", 0)) + 1
            new_skip = int(prev.get("skipped_count", 0)) + (1 if clean_skipped else 0)
            new_tot_dur = round(float(prev.get("total_duration_s", 0.0)) + clean_dur, 4)
            task_stats[clean_name] = {
                "count": new_cnt,
                "skipped_count": new_skip,
                "total_duration_s": new_tot_dur,
                "avg_duration_s": round(new_tot_dur / new_cnt, 4),
                "last_duration_s": clean_dur,
                "last_compute_tier": clean_tier,
                "last_recorded_at_utc": now_iso,
            }

            recent = list(state.get("recent_tasks", []))
            recent.append(entry)
            if len(recent) > MAX_TELEMETRY_HISTORY:
                recent = recent[-MAX_TELEMETRY_HISTORY:]
            state["recent_tasks"] = recent
            state["last_task"] = entry
            state["updated_at_utc"] = now_iso
            self._atomic_write_json(self.telemetry_path, state)

            total_recorded = int(summary["total_tasks_recorded"])
            total_skipped = int(summary["total_skipped_cached"])

        return {
            **entry,
            "total_tasks_recorded": total_recorded,
            "total_skipped_cached": total_skipped,
        }

    def get_resource_telemetry(self) -> dict[str, Any]:
        """Return persisted resource telemetry combined with a live lightweight hardware probe."""
        hw = self.probe_hardware(probe_neural_cuda=False)
        with self._lock:
            state = self._load_telemetry_state()
        return {
            "subsystem": "QUOTEX_RESOURCE_MANAGER",
            "schema_version": str(state.get("schema_version", "1.0")),
            "research_root": str(self.research_root),
            "evolution_dir": str(self.evolution_dir),
            "telemetry_path": str(self.telemetry_path),
            "hardware": hw,
            "cuda_probe": state.get("cuda_probe", {}),
            "last_workload_plan": state.get("last_workload_plan"),
            "plans_by_track": state.get("plans_by_track", {}),
            "last_task": state.get("last_task"),
            "summary": state.get("summary", {}),
            "recent_tasks": state.get("recent_tasks", []),
            "governance": {
                "execution_quarantined": True,
                "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
                "live_trading_enabled": bool(settings.ENABLE_LIVE_TRADING),
                "strict_track_separation": True,
            },
            "updated_at_utc": state.get("updated_at_utc", hw["probed_at_utc"]),
        }


__all__ = [
    "COMPUTE_TIERS",
    "CUDA_PROBE_CACHE_TTL_S",
    "DEFAULT_QUOTEX_RESEARCH_ROOT",
    "LOW_RAM_DOWNGRADE_MB",
    "MAX_TELEMETRY_HISTORY",
    "MIN_ROWS_FOR_DISCOVERY_RL",
    "MIN_ROWS_FOR_GBDT",
    "MIN_ROWS_FOR_NEURAL",
    "QuotexResourceManager",
]
