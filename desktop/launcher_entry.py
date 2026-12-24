"""Trading Intelligence Platform — Standalone Windows Executable Entrypoint (TradingIntelligencePlatform.exe).

Allows double-clicking TradingIntelligencePlatform.exe from Windows Explorer, Desktop shortcut,
or Start Menu shortcut to start the complete JARVIS Trading Intelligence Platform Desktop Application
with zero browser and zero manual Python configuration.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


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


def main() -> int:
    root, py_exe = _find_project_and_python()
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


if __name__ == "__main__":
    sys.exit(main())
