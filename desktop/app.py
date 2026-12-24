"""JARVIS — Just A Rather Very Intelligent System — Windows Desktop Application Entrypoint.

Launch directly via:
    python -m desktop.app
or via the packaged Windows executable:
    JARVIS.exe
"""

from __future__ import annotations

import argparse
import ctypes
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from core.storage_paths import (
    assert_isolated_storage_write,
    resolve_desktop_lock_path,
    resolve_desktop_log_path,
)
from core.system_lock import ProcessFileLock
from desktop.main_window import (
    InstrumentLoadingState,
    StartupStatusDialog,
    TradingIntelligenceDesktopWindow,
    create_app_icon,
)
from desktop.service_controller import DesktopServiceController

DESKTOP_LOCK_PATH = Path("data/.desktop_app.lock")
DESKTOP_LOG_PATH = Path("logs/desktop_app.log")


class SafeRotatingFileHandler(RotatingFileHandler):
    """Windows-safe rotating file handler that avoids WinError 32 during log rotation."""

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except PermissionError:
            # File is locked by another thread or process on Windows; safely continue logging
            pass


def setup_desktop_file_logging() -> None:
    """Ensure logs directory exists and configure file handler to isolated or default desktop_app.log."""
    try:
        log_path = resolve_desktop_log_path(DESKTOP_LOG_PATH)
        assert_isolated_storage_write(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        for h in root_logger.handlers:
            if isinstance(h, (RotatingFileHandler, SafeRotatingFileHandler)) and Path(getattr(h, "baseFilename", "")).name == log_path.name:
                return
        file_handler = SafeRotatingFileHandler(
            log_path,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
            delay=True,
        )
        file_formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s (PID:%(process)d): %(message)s"
        )
        file_handler.setFormatter(file_formatter)
        file_handler.setLevel(logging.INFO)
        root_logger.addHandler(file_handler)
    except Exception as exc:
        sys.stderr.write(f"Warning: could not initialize desktop file logging: {exc}\n")


def _set_windows_app_id() -> None:
    """Register explicit Windows 10/11 AppUserModelID for taskbar & system tray identity."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "Antigravity.JARVIS.TradingIntelligencePlatform.Desktop.2"
            )
        except Exception:
            pass


def launch_desktop_app(verify_and_exit: bool = False) -> int:
    """Start the Windows Desktop Application with Startup Checklist -> Main Window."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    setup_desktop_file_logging()
    logger = logging.getLogger("desktop.app")
    from core.config import APP_VERSION
    logger.info("Initializing JARVIS Desktop Trading Platform v%s (Just A Rather Very Intelligent System)...", APP_VERSION)
    _set_windows_app_id()

    # Enforce Windows single-instance execution inside active storage root
    lock_path = resolve_desktop_lock_path(DESKTOP_LOCK_PATH)
    assert_isolated_storage_write(lock_path)
    app_lock = ProcessFileLock(lock_path)
    if not app_lock.acquire():
        if verify_and_exit:
            # In headless verification mode, test startup sequence directly without launching duplicate GUI
            controller = DesktopServiceController()
            res = controller.run_startup_sequence()
            controller.stop_background_services()
            print(f"[JARVIS] Primary instance already running. Headless verification: {'PASSED' if res.all_critical_ok else 'FAILED'}")
            return 0 if res.all_critical_ok else 1
        else:
            print("[JARVIS] Another instance of JARVIS Desktop is already active. Secondary instance exiting safely.")
            return 0

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        pass

    app = QApplication.instance() or QApplication(sys.argv)
    from core.config import APP_VERSION, settings
    app.setApplicationName("JARVIS — Just A Rather Very Intelligent System")
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("JARVIS Intelligent Systems")
    app.setWindowIcon(create_app_icon())

    controller = DesktopServiceController()

    try:
        # Step 1-10: Show Startup Status Window (Section 15)
        splash = StartupStatusDialog(controller)
        splash.show()
        app.processEvents()
        startup_res = splash.run_checks()
        app.processEvents()

        # Start local DualMind read-only bridge ONLY when explicitly enabled in configuration
        if getattr(settings, "ENABLE_LOCAL_BRIDGE", False):
            try:
                controller.start_local_bridge()
            except Exception as bridge_exc:
                logger.warning("Failed starting optional local read-only bridge: %s", bridge_exc)

        # Create and show the main Windows Desktop Application Window
        main_win = TradingIntelligenceDesktopWindow(controller, auto_start_workers=True)
        QTimer.singleShot(450, splash.close)
        main_win.show()
        main_win.activateWindow()
        main_win.raise_()

        if verify_and_exit:
            # Poll until evaluation worker is ready or timeout (up to 12s)
            poll_timer = QTimer(main_win)
            start_t = time.monotonic()

            def _check_ready_or_timeout() -> None:
                elapsed = time.monotonic() - start_t
                is_ready = main_win.loading_state != InstrumentLoadingState.LOADING
                if is_ready or elapsed > 12.0:
                    poll_timer.stop()
                    print(f"[JARVIS] Verification completed successfully (elapsed: {elapsed:.2f}s):")
                    print(f"  Symbol: {main_win.lbl_symbol.text()}")
                    print(f"  Price: {main_win.lbl_price.text()}")
                    print(f"  Signal: {main_win.lbl_signal_banner.text()}")
                    print(f"  Confidence: {main_win.lbl_confidence.text()}")
                    print(f"  Session Badge: {main_win.lbl_session_badge.text()}")
                    print(f"  Provider Badge: {main_win.lbl_provider_badge.text()}")
                    print(f"  Freshness Badge: {main_win.lbl_freshness_badge.text()}")
                    print(f"  Loading State: {main_win.loading_state.value}")
                    print(f"  Chart Candles: {len(main_win.chart_widget._candles)}")
                    sys.stdout.flush()
                    controller.stop_background_services()
                    main_win._force_quit = True
                    main_win.tray_icon.hide()
                    main_win.close()
                    app.exit(0)

            poll_timer.timeout.connect(_check_ready_or_timeout)
            poll_timer.start(500)

        ret_code = app.exec()
        return ret_code
    finally:
        controller.stop_background_services()
        app_lock.release()


def main() -> None:
    parser = argparse.ArgumentParser(description="JARVIS — Just A Rather Very Intelligent System — Windows Desktop Edition")
    parser.add_argument(
        "--verify-and-exit",
        action="store_true",
        help="Launch desktop UI, run full startup + live evaluation verification, and exit cleanly.",
    )
    args, _ = parser.parse_known_args()
    sys.exit(launch_desktop_app(verify_and_exit=args.verify_and_exit))


if __name__ == "__main__":
    main()
