"""Asynchronous QThread Background Coordinator for JARVIS Quotex Intelligence (Phase 5).

Keeps the PySide6 Desktop UI responsive while running compute-heavy or multi-stage
Quotex research tasks off the main GUI thread:
- Single-flight deduplication per job key (prevents duplicate concurrent training jobs)
- Progress reporting, failure capture & result dispatch via Qt signals
- Cooperative cancellation & deterministic close-time thread shutdown
- Strict safety verification inside every worker (no production ledger/risk mutations)
"""

from __future__ import annotations

from datetime import UTC, datetime
import inspect
import logging
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal

logger = logging.getLogger("desktop.quotex_async_worker")


class QuotexBackgroundWorker(QThread):
    """Single-task QThread wrapper executing a callable cleanly with cancellation & progress hooks."""

    started_job = Signal(str)
    progress_updated = Signal(str, int, str)
    finished_with_result = Signal(str, object)
    failed = Signal(str, str)
    cancelled = Signal(str)

    def __init__(
        self,
        job_key: str,
        func: Callable[..., Any],
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.job_key = str(job_key)
        self.func = func
        self.args = args
        self.kwargs = dict(kwargs or {})
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal cooperative cancellation to worker execution."""
        self._cancel_event.set()
        self.requestInterruption()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def _emit_progress(self, pct: int, message: str) -> None:
        if not self.is_cancelled():
            self.progress_updated.emit(self.job_key, max(0, min(100, int(pct))), str(message))

    def run(self) -> None:
        if self.is_cancelled():
            self.cancelled.emit(self.job_key)
            return

        self.started_job.emit(self.job_key)
        self._emit_progress(5, f"Running {self.job_key}...")

        try:
            # Verify permanent safety invariants before starting background research
            from core.config import settings

            if settings.ENABLE_LIVE_TRADING:
                raise PermissionError("Quotex background workers refuse execution while ENABLE_LIVE_TRADING=True.")
            if settings.ENABLE_MODEL_AUTO_PROMOTION:
                raise PermissionError("Quotex background workers refuse execution while ENABLE_MODEL_AUTO_PROMOTION=True.")

            call_kwargs = dict(self.kwargs)
            try:
                sig = inspect.signature(self.func)
                if "progress_cb" in sig.parameters and "progress_cb" not in call_kwargs:
                    call_kwargs["progress_cb"] = self._emit_progress
                if "cancel_check" in sig.parameters and "cancel_check" not in call_kwargs:
                    call_kwargs["cancel_check"] = self.is_cancelled
            except Exception:
                pass

            res = self.func(*self.args, **call_kwargs)
            if self.is_cancelled():
                self.cancelled.emit(self.job_key)
                return

            self._emit_progress(100, f"Completed {self.job_key}")
            self.finished_with_result.emit(self.job_key, res)
        except Exception as exc:
            if self.is_cancelled():
                self.cancelled.emit(self.job_key)
                return
            logger.error("Quotex async worker error (%s): %s", self.job_key, exc)
            self.failed.emit(self.job_key, str(exc))


class QuotexTaskCoordinator(QObject):
    """Thread-safe coordinator managing non-overlapping Quotex background jobs & safe shutdown."""

    job_started = Signal(str)
    job_progress = Signal(str, int, str)
    job_finished = Signal(str, object)
    job_failed = Signal(str, str)
    job_cancelled = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.RLock()
        self._active: dict[str, QuotexBackgroundWorker] = {}
        self._retired: list[QuotexBackgroundWorker] = []
        self._completed_count = 0
        self._failed_count = 0
        self._cancelled_count = 0
        self._last_event_utc: str | None = None
        self._last_message: str = "Idle"

    def is_running(self, job_key: str) -> bool:
        with self._lock:
            w = self._active.get(str(job_key))
            return bool(w is not None and w.isRunning())

    def active_job_keys(self) -> list[str]:
        with self._lock:
            return [k for k, w in self._active.items() if w.isRunning()]

    def submit(
        self,
        job_key: str,
        func: Callable[..., Any],
        *args: Any,
        allow_if_running: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Launch a single-flight background QThread worker; prevents duplicate jobs per key."""
        key = str(job_key or "quotex_task")
        with self._lock:
            existing = self._active.get(key)
            if existing is not None and existing.isRunning():
                if not allow_if_running:
                    return {
                        "submitted": False,
                        "already_running": True,
                        "job_key": key,
                        "reason": f"Task '{key}' is already running cleanly in background.",
                    }
                existing.cancel()

            worker = QuotexBackgroundWorker(key, func, args=args, kwargs=kwargs, parent=self)
            worker.started_job.connect(self._on_worker_started)
            worker.progress_updated.connect(self._on_worker_progress)
            worker.finished_with_result.connect(self._on_worker_finished)
            worker.failed.connect(self._on_worker_failed)
            worker.cancelled.connect(self._on_worker_cancelled)
            worker.finished.connect(lambda k=key, w=worker: self._cleanup_worker(k, w))

            self._active[key] = worker
            self._last_message = f"Queued {key}"
            worker.start()
            return {"submitted": True, "already_running": False, "job_key": key}

    def cancel_job(self, job_key: str) -> bool:
        with self._lock:
            w = self._active.get(str(job_key))
            if w is None or not w.isRunning():
                return False
            w.cancel()
            return True

    def shutdown_all(self, timeout_ms: int = 2500) -> int:
        """Cooperatively cancel and await all running Quotex background workers cleanly."""
        with self._lock:
            workers = list(self._active.values()) + list(self._retired)
        stopped = 0
        for w in workers:
            if w.isRunning():
                w.cancel()
                if w.wait(timeout_ms):
                    stopped += 1
        return stopped

    def _on_worker_started(self, key: str) -> None:
        self._last_message = f"Running {key}..."
        self.job_started.emit(key)

    def _on_worker_progress(self, key: str, pct: int, msg: str) -> None:
        self._last_message = f"[{key}] {pct}% - {msg}"
        self.job_progress.emit(key, pct, msg)

    def _on_worker_finished(self, key: str, res: object) -> None:
        with self._lock:
            self._completed_count += 1
            self._last_event_utc = datetime.now(UTC).isoformat()
            self._last_message = f"Completed {key}"
        self.job_finished.emit(key, res)

    def _on_worker_failed(self, key: str, err: str) -> None:
        with self._lock:
            self._failed_count += 1
            self._last_event_utc = datetime.now(UTC).isoformat()
            self._last_message = f"Failed {key}: {err}"
        self.job_failed.emit(key, err)

    def _on_worker_cancelled(self, key: str) -> None:
        with self._lock:
            self._cancelled_count += 1
            self._last_event_utc = datetime.now(UTC).isoformat()
            self._last_message = f"Cancelled {key}"
        self.job_cancelled.emit(key)

    def _cleanup_worker(self, key: str, worker: QuotexBackgroundWorker) -> None:
        with self._lock:
            if self._active.get(key) is worker:
                self._active.pop(key, None)
            self._retired = [w for w in self._retired if w.isRunning()]
            if worker.isRunning():
                self._retired.append(worker)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            active_keys = [k for k, w in self._active.items() if w.isRunning()]
            return {
                "active_jobs": active_keys,
                "active_count": len(active_keys),
                "completed_count": self._completed_count,
                "failed_count": self._failed_count,
                "cancelled_count": self._cancelled_count,
                "last_event_utc": self._last_event_utc,
                "last_message": self._last_message,
            }
