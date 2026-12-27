"""Trading Intelligence Platform — Standalone Windows Executable Entrypoint (TradingIntelligencePlatform.exe).

Allows double-clicking TradingIntelligencePlatform.exe from Windows Explorer, Desktop shortcut,
or Start Menu shortcut to start the complete JARVIS Trading Intelligence Platform Desktop Application
with zero browser and zero manual Python configuration.
"""

from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import traceback


_RUNTIME_DIRS = (
    "data/ledger",
    "data/paper_trading",
    "data/learning/datasets",
    "data/learning/reports",
    "data/universe/quotex/candles",
    "logs",
    "models_store",
)


def _ensure_runtime_dirs(base_dir: Path) -> None:
    """Safely create required writable runtime directories without modifying existing files."""
    for rel in _RUNTIME_DIRS:
        try:
            (base_dir / rel).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass


def _find_project_and_python() -> tuple[Path, Path | None]:
    """Locate the application root and configured Python runtime without hardcoded dev paths."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        env_root = os.environ.get("JARVIS_APP_ROOT", "").strip()
        if env_root:
            candidates.append(Path(env_root))
        cfg_file = exe_dir / "tip_runtime_path.txt"
        if cfg_file.exists():
            try:
                saved = cfg_file.read_text(encoding="utf-8").strip()
                if saved:
                    candidates.append(Path(saved))
            except Exception:
                pass
        candidates.extend([exe_dir, exe_dir.parent, exe_dir.parent.parent])
        local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        candidates.append(local_appdata / "Programs" / "TradingIntelligencePlatform")
        fallback_root = exe_dir
    else:
        fallback_root = Path(__file__).resolve().parent.parent
        candidates.append(fallback_root)

    for root in candidates:
        venv_pyw = root / ".venv" / "Scripts" / "pythonw.exe"
        venv_py = root / ".venv" / "Scripts" / "python.exe"
        if (root / "desktop" / "app.py").exists():
            if "--verify-and-exit" in sys.argv and venv_py.exists():
                return root, venv_py
            if venv_pyw.exists():
                return root, venv_pyw
            if venv_py.exists():
                return root, venv_py

    return fallback_root, None


def _resolve_launcher_error_log(root: Path) -> Path:
    """Resolve launcher error log path, honoring JARVIS_STORAGE_ROOT when isolated."""
    env_storage = os.environ.get("JARVIS_STORAGE_ROOT", "").strip()
    log_base = Path(env_storage) if env_storage else root
    return log_base / "logs" / "launcher_error.log"


def _log_startup_error(root: Path, exc: BaseException, py_exe: Path | None) -> Path | None:
    """Write structured startup crash diagnostics to logs/launcher_error.log without raising."""
    log_path = _resolve_launcher_error_log(root)
    timestamp = datetime.now(timezone.utc).isoformat()
    entry = (
        f"\n[{timestamp}] LAUNCHER_STARTUP_ERROR\n"
        f"  frozen={getattr(sys, 'frozen', False)}\n"
        f"  executable={sys.executable}\n"
        f"  root={root}\n"
        f"  python={py_exe}\n"
        f"  argv={sys.argv}\n"
        f"  error={type(exc).__name__}: {exc}\n"
        f"{traceback.format_exc()}"
    )
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(entry)
        return log_path
    except Exception:
        try:
            local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
            fallback_log = local_appdata / "Programs" / "TradingIntelligencePlatform" / "logs" / "launcher_error.log"
            fallback_log.parent.mkdir(parents=True, exist_ok=True)
            with fallback_log.open("a", encoding="utf-8") as fh:
                fh.write(entry)
            return fallback_log
        except Exception:
            return None


def _should_show_error_dialog() -> bool:
    """Skip modal Windows error boxes in headless verification or offscreen Qt runs."""
    if sys.platform != "win32":
        return False
    if "--verify-and-exit" in sys.argv:
        return False
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        return False
    return True


def _show_startup_error_dialog(exc: BaseException, log_path: Path | None) -> None:
    """Display a clean native Windows error dialog if startup fails unexpectedly."""
    if not _should_show_error_dialog():
        return
    log_line = f"\n\nDetails logged to:\n{log_path}" if log_path is not None else ""
    msg = (
        "JARVIS Trading Intelligence Platform failed to start.\n\n"
        f"{type(exc).__name__}: {exc}"
        f"{log_line}"
    )
    try:
        ctypes.windll.user32.MessageBoxW(
            0,
            msg,
            "JARVIS Trading Intelligence Platform — Startup Error",
            0x00000010,  # MB_ICONERROR
        )
    except Exception:
        pass


def main() -> int:
    root, py_exe = _find_project_and_python()
    try:
        _ensure_runtime_dirs(root)

        # If running directly inside the full environment (not frozen), invoke launch_desktop_app in-process
        if not getattr(sys, "frozen", False):
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from desktop.app import launch_desktop_app

            verify = "--verify-and-exit" in sys.argv
            return launch_desktop_app(verify_and_exit=verify)

        # When running from compiled TradingIntelligencePlatform.exe alongside a configured .venv, launch cleanly
        if py_exe and py_exe.exists():
            args = [str(py_exe), "-m", "desktop.app", *sys.argv[1:]]
            creation_flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
            if "--verify-and-exit" in sys.argv:
                proc = subprocess.run(args, cwd=str(root), creationflags=creation_flags, check=False)
                return proc.returncode
            subprocess.Popen(args, cwd=str(root), creationflags=creation_flags)
            return 0

        # Self-contained frozen fallback (no external .venv or dev checkout required)
        os.chdir(str(root))
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass and str(meipass) not in sys.path:
            sys.path.insert(0, str(meipass))
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from desktop.app import launch_desktop_app

        return launch_desktop_app(verify_and_exit=("--verify-and-exit" in sys.argv))
    except Exception as exc:
        log_path = _log_startup_error(root, exc, py_exe)
        sys.stderr.write(f"[JARVIS] Startup failed: {type(exc).__name__}: {exc}\n")
        if log_path is not None:
            sys.stderr.write(f"[JARVIS] Error log written to: {log_path}\n")
        _show_startup_error_dialog(exc, log_path)
        return 1


if __name__ == "__main__":
    sys.exit(main())
