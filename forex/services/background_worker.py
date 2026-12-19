"""Forex Continuous Background Polling and Automation Worker.

Coordinates:
1. High-frequency live quote acquisition for active Forex pairs.
2. Continuous SL/TP order monitoring for open paper positions.
3. Automated outcome resolution for matured prediction horizons.
4. Periodic scanner opportunity discovery.
5. Reconnection, backoff, and thread-safe shutdown.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

from forex.learning.lifecycle import ForexLearningLifecycle
from forex.paper.execution import ForexPaperTradingEngine
from forex.providers.manager import ForexProviderManager
from forex.registry import ForexRegistry
from forex.scanner.engine import ForexScannerService

logger = logging.getLogger("forex.services.worker")


class ForexBackgroundWorker:
    """Multi-threaded background worker for the Forex ecosystem."""

    _instance: ForexBackgroundWorker | None = None

    def __init__(self) -> None:
        self._running: bool = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._provider_mgr = ForexProviderManager.get_instance()
        self._paper_engine = ForexPaperTradingEngine.get_instance()
        self._scanner = ForexScannerService.get_instance()
        self._learning = ForexLearningLifecycle.get_instance()

        self.last_tick_time: float = 0.0
        self.last_scanner_time: float = 0.0
        self.last_outcome_time: float = 0.0
        self.consecutive_errors: int = 0
        self.total_cycles: int = 0

    @classmethod
    def get_instance(cls) -> ForexBackgroundWorker:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def stop_if_initialized(cls, timeout: float = 3.0) -> None:
        """Stop the shared background worker only if an instance was already created."""
        if cls._instance is not None:
            cls._instance.stop(timeout=timeout)

    def start(self) -> bool:
        """Starts the background worker thread safely."""
        if self._running:
            return True
        self._stop_event.clear()
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="Tradrr-ForexWorker")
        self._thread.start()
        logger.info("Forex background automation worker started")
        return True

    def stop(self, timeout: float = 3.0) -> None:
        """Signals stop and cleanly waits for worker thread to exit."""
        if not self._running:
            return
        self._stop_event.set()
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        logger.info("Forex background automation worker stopped cleanly")

    @property
    def is_running(self) -> bool:
        return self._running and bool(self._thread and self._thread.is_alive())

    def _run_loop(self) -> None:
        """Continuous execution loop performing non-blocking periodic cycles."""
        while not self._stop_event.is_set():
            t_now = time.time()
            self.total_cycles += 1

            try:
                # 1. Evaluate open paper positions for SL/TP hits (every 2.5 seconds)
                if t_now - self.last_tick_time >= 2.5:
                    if self._paper_engine.positions:
                        self._paper_engine.update_ticks()
                    self.last_tick_time = t_now

                # 2. Refresh Forex scanner opportunity table (every 20 seconds)
                if t_now - self.last_scanner_time >= 20.0:
                    self._scanner.scan_forex_market(category_filter="ALL", limit=20)
                    self.last_scanner_time = t_now

                # 3. Resolve matured prediction outcomes (every 30 seconds)
                if t_now - self.last_outcome_time >= 30.0:
                    self._learning.resolve_pending_predictions()
                    self.last_outcome_time = t_now

                self.consecutive_errors = 0
            except Exception as exc:
                self.consecutive_errors += 1
                logger.error("Error in Forex background loop: %s", exc)
                self._stop_event.wait(timeout=min(10.0, 1.0 * self.consecutive_errors))

            # Sleep short quantum to allow responsive shutdown
            self._stop_event.wait(timeout=1.0)

    def get_service_health(self) -> dict[str, Any]:
        """Telemetry on background service health."""
        return {
            "is_running": self.is_running,
            "total_cycles": self.total_cycles,
            "consecutive_errors": self.consecutive_errors,
            "active_positions_count": len(self._paper_engine.positions),
            "account_equity": self._paper_engine.account.equity,
            "account_currency": self._paper_engine.account.currency,
            "provider_status": self._provider_mgr.get_all_health_statuses(),
            "timestamp_utc": datetime.now(UTC).isoformat(),
        }
