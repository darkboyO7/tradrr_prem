"""Build script to generate Windows .ico asset, TradingIntelligencePlatform.exe, and Trading Intelligence Platform Setup.exe."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import APP_VERSION


_APP_HIDDEN_IMPORTS = (
    "core.config",
    "core.storage_paths",
    "core.system_lock",
    "desktop.app",
    "desktop.main_window",
    "desktop.service_controller",
    "desktop.quotex_tab",
    "desktop.quotex_async_worker",
    "desktop.forex_tab",
    "desktop.chart_widget",
    "desktop.theme",
    "learning.evolution_engine",
    "learning.evolution_features",
    "learning.evolution_models",
    "risk",
    "risk.limits",
    "risk.operator_recovery",
    "intelligence.market_experts",
    "intelligence.data_sources",
    "neural_intelligence.candidate_lifecycle",
    "signals.fusion",
    "signals.prediction_engine",
    "market_data.providers.quotex.provider",
)


def generate_windows_ico(target_ico: Path) -> None:
    """Render a multi-size Windows .ico icon for the desktop executable and installer."""
    target_ico.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark rounded background with emerald border
    draw.rounded_rectangle((12, 12, 244, 244), radius=48, fill=(15, 23, 42, 255), outline=(16, 185, 129, 255), width=6)

    # Three ascending candlestick bars
    draw.rounded_rectangle((56, 136, 88, 204), radius=8, fill=(56, 189, 248, 255))
    draw.line((72, 114, 72, 218), fill=(56, 189, 248, 255), width=6)

    draw.rounded_rectangle((112, 96, 144, 204), radius=8, fill=(16, 185, 129, 255))
    draw.line((128, 74, 128, 218), fill=(16, 185, 129, 255), width=6)

    draw.rounded_rectangle((168, 56, 200, 204), radius=8, fill=(52, 211, 153, 255))
    draw.line((184, 38, 184, 218), fill=(52, 211, 153, 255), width=6)

    img.save(
        target_ico,
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def _sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using streaming reads."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_sha256sums(dist_dir: Path, ico_path: Path) -> Path:
    """Write dist/SHA256SUMS.txt covering built executables and app_icon.ico."""
    entries: list[tuple[str, Path]] = [
        ("TradingIntelligencePlatform.exe", dist_dir / "TradingIntelligencePlatform.exe"),
        ("Trading Intelligence Platform Setup.exe", dist_dir / "Trading Intelligence Platform Setup.exe"),
        ("desktop/assets/app_icon.ico", ico_path),
    ]
    lines: list[str] = []
    for label, path in entries:
        if path.exists():
            lines.append(f"{_sha256_file(path)}  {label}")
        else:
            raise FileNotFoundError(f"Expected build artifact missing for SHA256SUMS.txt: {path}")
    checksum_path = dist_dir / "SHA256SUMS.txt"
    checksum_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return checksum_path


def build_executables(*, install: bool = True) -> None:
    root = ROOT
    ico_path = root / "desktop" / "assets" / "app_icon.ico"
    generate_windows_ico(ico_path)
    print(f"[1/4] Generated Windows Icon (v{APP_VERSION}): {ico_path}")

    pyinstaller_exe = root / ".venv" / "Scripts" / "pyinstaller.exe"
    dist_dir = root / "dist"
    build_dir = root / "build"
    data_sep = ";" if sys.platform == "win32" else ":"

    app_cmd = [
        str(pyinstaller_exe),
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "TradingIntelligencePlatform",
        "--icon",
        str(ico_path),
        "--paths",
        str(root),
        "--add-data",
        f"{ico_path}{data_sep}desktop/assets",
        "--collect-submodules",
        "intelligence",
        "--collect-submodules",
        "neural_intelligence",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir / "app"),
        "--specpath",
        str(build_dir),
    ]
    for mod in _APP_HIDDEN_IMPORTS:
        app_cmd.extend(["--hidden-import", mod])
    app_cmd.append(str(root / "desktop" / "launcher_entry.py"))

    # 1. Build TradingIntelligencePlatform.exe
    print(f"[2/4] Building TradingIntelligencePlatform.exe v{APP_VERSION}...")
    subprocess.run(app_cmd, cwd=str(root), check=True)

    app_exe = dist_dir / "TradingIntelligencePlatform.exe"
    if app_exe.exists():
        shutil.copy2(app_exe, root / "TradingIntelligencePlatform.exe")
        print(f"      -> Built: {app_exe} and {root / 'TradingIntelligencePlatform.exe'}")

    # 2. Build Trading Intelligence Platform Setup.exe
    print(f"[3/4] Building Trading Intelligence Platform Setup.exe v{APP_VERSION}...")
    subprocess.run(
        [
            str(pyinstaller_exe),
            "--noconfirm",
            "--clean",
            "--onefile",
            "--windowed",
            "--name",
            "Trading Intelligence Platform Setup",
            "--icon",
            str(ico_path),
            "--paths",
            str(root),
            "--add-data",
            f"{ico_path}{data_sep}desktop/assets",
            "--hidden-import",
            "core.config",
            "--distpath",
            str(dist_dir),
            "--workpath",
            str(build_dir / "setup"),
            "--specpath",
            str(build_dir),
            str(root / "desktop" / "setup_installer.py"),
        ],
        cwd=str(root),
        check=True,
    )

    setup_exe = dist_dir / "Trading Intelligence Platform Setup.exe"
    if setup_exe.exists():
        shutil.copy2(setup_exe, root / "Trading Intelligence Platform Setup.exe")
        print(f"      -> Built: {setup_exe} and {root / 'Trading Intelligence Platform Setup.exe'}")

    # 3. Write dist/SHA256SUMS.txt for all packaged release artifacts
    checksum_path = write_sha256sums(dist_dir, ico_path)
    print(f"      -> Wrote SHA-256 manifest: {checksum_path}")

    # 4. Execute silent installation when requested
    if install:
        print("[4/4] Installing Desktop Application and creating Windows Shortcuts...")
        subprocess.run([str(setup_exe), "--silent"], cwd=str(root), check=True)
        print("      -> Installation complete!")
    else:
        print("[4/4] Skipped host installation (--no-install).")


def main() -> None:
    parser = argparse.ArgumentParser(description=f"Build JARVIS Windows Desktop Package v{APP_VERSION}")
    parser.add_argument("--no-install", action="store_true", help="Build executables only without running setup installer.")
    args = parser.parse_args()
    build_executables(install=not args.no_install)


if __name__ == "__main__":
    main()
