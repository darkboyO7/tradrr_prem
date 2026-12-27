"""JARVIS Trading Intelligence Platform — Windows Setup Installer (Trading Intelligence Platform Setup.exe).

Installs/upgrades cleanly while preserving existing user data:
- TradingIntelligencePlatform.exe Desktop Application
- Versioned runtime configuration & enforced paper/research-only safety defaults
- Authoritative NSE/BSE/Quotex universe master reference files (copied only if absent)
- Required writable runtime directories (never overwriting existing data)
- Windows Desktop & Start-Menu shortcuts (unless --no-shortcuts is supplied)
"""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

try:
    from core.config import APP_VERSION
except Exception:
    APP_VERSION = "2.3.0"

_REQUIRED_RUNTIME_DIRS = (
    "data/ledger",
    "data/paper_trading",
    "data/learning/datasets",
    "data/learning/reports",
    "data/universe/quotex/candles",
    "logs",
    "models_store",
)

_SEED_UNIVERSE_FILES = (
    "nse_equity_l.csv",
    "nse_instruments.csv",
    "bse_instruments.csv",
    "india_isin_sector_master.json",
)

_ENFORCED_SAFETY_DEFAULTS = {
    "ENABLE_LIVE_TRADING": False,
    "ENABLE_AUTONOMOUS_PAPER_TRADING": False,
    "ENABLE_NEURAL_SHADOW": False,
    "ENABLE_MODEL_AUTO_PROMOTION": False,
    "ENFORCE_RISK_TOKENS": True,
    "ENABLE_LOCAL_BRIDGE": False,
}


def _ps_escape(val: Path | str) -> str:
    return str(val).replace("'", "''")


def _create_windows_shortcut(
    shortcut_path: Path,
    target_exe: Path,
    working_dir: Path,
    icon_path: Path,
    description: str,
) -> bool:
    """Create a native Windows .lnk shortcut using PowerShell / WScript.Shell COM."""
    try:
        shortcut_path.parent.mkdir(parents=True, exist_ok=True)
        ps_script = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$s = $ws.CreateShortcut('{_ps_escape(shortcut_path)}'); "
            f"$s.TargetPath = '{_ps_escape(target_exe)}'; "
            f"$s.WorkingDirectory = '{_ps_escape(working_dir)}'; "
            f"$s.IconLocation = '{_ps_escape(icon_path)}'; "
            f"$s.Description = '{_ps_escape(description)}'; "
            "$s.Save()"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            check=True,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        return shortcut_path.exists()
    except Exception:
        return False


def _resolve_icon_source(source_root: Path) -> Path | None:
    candidates: list[Path] = [source_root / "desktop" / "assets" / "app_icon.ico"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, Path(meipass) / "desktop" / "assets" / "app_icon.ico")
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def perform_installation(
    source_root: Path | None = None,
    install_dir: Path | None = None,
    create_shortcuts: bool = True,
) -> dict[str, object]:
    """Install or upgrade the JARVIS Windows Desktop Application without overwriting user data."""
    if source_root is None:
        if getattr(sys, "frozen", False):
            exe_parent = Path(sys.executable).resolve().parent
            if (exe_parent / "desktop" / "app.py").exists():
                source_root = exe_parent
            elif (exe_parent.parent / "desktop" / "app.py").exists():
                source_root = exe_parent.parent
            else:
                source_root = exe_parent
        else:
            source_root = Path(__file__).resolve().parent.parent

    if install_dir is None:
        local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        install_dir = local_appdata / "Programs" / "TradingIntelligencePlatform"

    install_dir.mkdir(parents=True, exist_ok=True)
    for rel in _REQUIRED_RUNTIME_DIRS:
        (install_dir / rel).mkdir(parents=True, exist_ok=True)

    # 1. Copy TradingIntelligencePlatform.exe (preserving all user data directories)
    built_exe_candidates = [
        source_root / "dist" / "TradingIntelligencePlatform.exe",
        source_root / "dist" / "TradingIntelligencePlatform" / "TradingIntelligencePlatform.exe",
        source_root / "TradingIntelligencePlatform.exe",
    ]
    target_exe = install_dir / "TradingIntelligencePlatform.exe"
    exe_copied = False
    for cand in built_exe_candidates:
        if cand.exists() and cand.resolve() != target_exe.resolve():
            shutil.copy2(cand, target_exe)
            exe_copied = True
            break

    # 2. Copy Icon & seed universe reference files only if absent (never overwrite user data)
    icon_src = _resolve_icon_source(source_root)
    icon_dst = install_dir / "app_icon.ico"
    if icon_src is not None and icon_src.resolve() != icon_dst.resolve():
        shutil.copy2(icon_src, icon_dst)

    seeded_files: list[str] = []
    if source_root.resolve() != install_dir.resolve():
        for fname in _SEED_UNIVERSE_FILES:
            src_f = source_root / "data" / "universe" / fname
            dst_f = install_dir / "data" / "universe" / fname
            if src_f.exists() and not dst_f.exists():
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst_f)
                seeded_files.append(fname)

    # Only record runtime source path inside install_dir (never mutate the source checkout)
    has_dev_backend = (source_root / "desktop" / "app.py").exists()
    if has_dev_backend:
        (install_dir / "tip_runtime_path.txt").write_text(str(source_root.resolve()), encoding="utf-8")

    # 3. Merge & write versioned application configuration manifest (preserve custom user keys)
    cfg_path = install_dir / "desktop_config.json"
    existing_cfg: dict[str, object] = {}
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_cfg = loaded
        except Exception:
            existing_cfg = {}

    config_manifest: dict[str, object] = {
        **existing_cfg,
        "application_name": "JARVIS — Trading Intelligence Platform",
        "edition": "Windows Desktop Edition",
        "version": APP_VERSION,
        "backend_root": str(source_root.resolve()) if has_dev_backend else str(install_dir.resolve()),
        "install_dir": str(install_dir.resolve()),
        "executable": str(target_exe.resolve()),
        "auto_start_services": bool(existing_cfg.get("auto_start_services", True)),
        "markets_enabled": ["NSE", "BSE", "QUOTEX", "FOREX", "CRYPTO"],
        "quotex_mode": "IMPORT_AND_RESEARCH_ONLY",
        "features": [
            "desktop_ui",
            "unified_command_center",
            "quotex_subtab9",
            "external_market_intelligence",
            "orthogonal_expert_fusion",
            "three_pillar_integration",
            "realized_outcome_calibration",
            "directional_integrity",
            "unified_decision_governance",
            "risk_governance",
            "operator_paper_risk_recovery",
            "independent_standalone_runtime",
        ],
        "safety_defaults": dict(_ENFORCED_SAFETY_DEFAULTS),
    }
    cfg_path.write_text(json.dumps(config_manifest, indent=2), encoding="utf-8")

    # 4. Create Desktop Shortcut & Start Menu Shortcut
    desktop_dir = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    desktop_lnk = desktop_dir / "Trading Intelligence Platform.lnk"

    appdata_dir = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    start_menu_dir = appdata_dir / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    start_menu_lnk = start_menu_dir / "Trading Intelligence Platform.lnk"

    exe_for_shortcut = target_exe if target_exe.exists() else (source_root / "TradingIntelligencePlatform.exe")
    ico_for_shortcut = icon_dst if icon_dst.exists() else exe_for_shortcut
    shortcut_workdir = source_root if has_dev_backend else install_dir

    desktop_ok = False
    start_menu_ok = False
    if create_shortcuts:
        desktop_ok = _create_windows_shortcut(
            shortcut_path=desktop_lnk,
            target_exe=exe_for_shortcut,
            working_dir=shortcut_workdir,
            icon_path=ico_for_shortcut,
            description=f"JARVIS Trading Intelligence Platform v{APP_VERSION} — Windows Desktop Application",
        )
        start_menu_ok = _create_windows_shortcut(
            shortcut_path=start_menu_lnk,
            target_exe=exe_for_shortcut,
            working_dir=shortcut_workdir,
            icon_path=ico_for_shortcut,
            description=f"JARVIS Trading Intelligence Platform v{APP_VERSION} — Windows Desktop Application",
        )

    return {
        "installed": True,
        "version": APP_VERSION,
        "exe_copied": exe_copied,
        "install_dir": str(install_dir),
        "executable": str(exe_for_shortcut),
        "config_path": str(cfg_path),
        "seeded_reference_files": seeded_files,
        "safety_defaults": dict(_ENFORCED_SAFETY_DEFAULTS),
        "desktop_shortcut": str(desktop_lnk),
        "desktop_shortcut_created": desktop_ok,
        "start_menu_shortcut": str(start_menu_lnk),
        "start_menu_shortcut_created": start_menu_ok,
    }


def _default_install_dir() -> Path:
    local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return local_appdata / "Programs" / "TradingIntelligencePlatform"


def _shortcut_paths() -> tuple[Path, Path]:
    desktop_dir = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    desktop_lnk = desktop_dir / "Trading Intelligence Platform.lnk"
    appdata_dir = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    start_menu_dir = appdata_dir / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    start_menu_lnk = start_menu_dir / "Trading Intelligence Platform.lnk"
    return desktop_lnk, start_menu_lnk


_UNINSTALL_REMOVE_FILES = (
    "TradingIntelligencePlatform.exe",
    "app_icon.ico",
    "tip_runtime_path.txt",
)

_UNINSTALL_PRESERVED_ITEMS = (
    "data",
    "models_store",
    "logs",
    "desktop_config.json",
)


def uninstall_application(
    *,
    install_dir: Path | None = None,
    remove_shortcuts: bool = True,
) -> dict[str, object]:
    """Safely uninstall application binaries & shortcuts while preserving all user data.

    Removes ONLY:
    - TradingIntelligencePlatform.exe
    - app_icon.ico
    - tip_runtime_path.txt
    - Desktop and Start-Menu shortcuts (when remove_shortcuts=True)

    Explicitly preserves:
    - data/
    - models_store/
    - logs/
    - desktop_config.json
    """
    target_dir = install_dir if install_dir is not None else _default_install_dir()
    install_dir_existed = target_dir.exists()

    removed_files: list[str] = []
    removed_shortcuts: list[str] = []
    preserved_paths: list[str] = []
    errors: list[str] = []

    if install_dir_existed:
        for fname in _UNINSTALL_REMOVE_FILES:
            fpath = target_dir / fname
            if fpath.exists() or fpath.is_symlink():
                try:
                    fpath.unlink()
                    removed_files.append(str(fpath))
                except OSError as exc:
                    errors.append(f"Failed to remove {fpath}: {exc}")

        for rel in _UNINSTALL_PRESERVED_ITEMS:
            ppath = target_dir / rel
            if ppath.exists():
                preserved_paths.append(str(ppath))

    if remove_shortcuts:
        desktop_lnk, start_menu_lnk = _shortcut_paths()
        for lnk in (desktop_lnk, start_menu_lnk):
            if lnk.exists() or lnk.is_symlink():
                try:
                    lnk.unlink()
                    removed_shortcuts.append(str(lnk))
                except OSError as exc:
                    errors.append(f"Failed to remove shortcut {lnk}: {exc}")

    record: dict[str, object] = {
        "uninstalled": len(errors) == 0,
        "version": APP_VERSION,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "install_dir": str(target_dir),
        "install_dir_existed": install_dir_existed,
        "removed_files": removed_files,
        "removed_shortcuts": removed_shortcuts,
        "preserved_paths": preserved_paths,
        "preserved_items_policy": list(_UNINSTALL_PRESERVED_ITEMS),
        "errors": errors,
        "note": "User data (data/, models_store/, logs/, desktop_config.json) was intentionally preserved.",
    }

    record_path = target_dir / "uninstall_record.json"
    if install_dir_existed:
        try:
            record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
            record["uninstall_record_path"] = str(record_path)
        except OSError as exc:
            errors.append(f"Failed to write {record_path}: {exc}")
            record["uninstalled"] = False
            record["errors"] = errors

    return record


def _should_show_dialogs(silent: bool) -> bool:
    if silent or sys.platform != "win32":
        return False
    return os.environ.get("QT_QPA_PLATFORM", "").strip().lower() != "offscreen"


def main() -> int:
    parser = argparse.ArgumentParser(description=f"JARVIS Trading Intelligence Platform Setup v{APP_VERSION}")
    parser.add_argument("--silent", action="store_true", help="Run silently without message boxes or auto-launch.")
    parser.add_argument("--no-shortcuts", action="store_true", help="Skip creating/removing Desktop/Start Menu shortcuts.")
    parser.add_argument("--install-dir", type=Path, default=None, help="Target installation directory.")
    parser.add_argument("--source-root", type=Path, default=None, help="Override source root containing binaries/assets.")
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Uninstall binaries and shortcuts while preserving data/, models_store/, logs/, and desktop_config.json.",
    )
    args, _ = parser.parse_known_args()

    if args.uninstall:
        result = uninstall_application(
            install_dir=args.install_dir,
            remove_shortcuts=not args.no_shortcuts,
        )
        if _should_show_dialogs(args.silent):
            status_word = "completed" if result["uninstalled"] else "completed with errors"
            preserved_text = "\n".join(str(p) for p in result["preserved_paths"]) or "(none present)"
            msg = (
                f"JARVIS Trading Intelligence Platform v{APP_VERSION} uninstall {status_word}.\n\n"
                f"Removed files: {len(result['removed_files'])}\n"
                f"Removed shortcuts: {len(result['removed_shortcuts'])}\n\n"
                f"Preserved user data:\n{preserved_text}"
            )
            ctypes.windll.user32.MessageBoxW(
                0,
                msg,
                f"JARVIS Trading Intelligence Platform Uninstall v{APP_VERSION}",
                0x00000040 if result["uninstalled"] else 0x00000030,
            )
        return 0 if result["uninstalled"] else 1

    result = perform_installation(
        source_root=args.source_root,
        install_dir=args.install_dir,
        create_shortcuts=not args.no_shortcuts,
    )

    if _should_show_dialogs(args.silent):
        msg = (
            f"JARVIS Trading Intelligence Platform v{APP_VERSION} has been installed.\n\n"
            f"Executable:\n{result['executable']}\n\n"
            f"Desktop Shortcut:\n{result['desktop_shortcut']}\n\n"
            f"Start Menu Shortcut:\n{result['start_menu_shortcut']}\n\n"
            "Safety Mode: Paper/Research Only (Live Trading Disabled).\n\n"
            "Click OK to launch JARVIS."
        )
        ctypes.windll.user32.MessageBoxW(
            0,
            msg,
            f"JARVIS Trading Intelligence Platform Setup v{APP_VERSION}",
            0x00000040,  # MB_ICONINFORMATION
        )
        exe_path = Path(str(result["executable"]))
        if exe_path.exists():
            subprocess.Popen([str(exe_path)], creationflags=0x08000000)

    return 0


if __name__ == "__main__":
    sys.exit(main())
