"""Loopback-only embedded Uvicorn lifecycle manager for the JARVIS DualMind Bridge."""

from __future__ import annotations

import threading
import time
from typing import Any

import uvicorn

from core.config import settings
from core.logging import get_logger

from .router import create_bridge_app
from .security import BridgeTokenManager, SlidingWindowRateLimiter, get_bridge_token_manager, is_loopback_host
from .service import JarvisBridgeService

logger = get_logger(__name__)


class BridgeServerManager:
    """Manages an isolated loopback Uvicorn server hosting ONLY the read-only bridge app."""

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        service: JarvisBridgeService | None = None,
        token_manager: BridgeTokenManager | None = None,
        rate_limiter: SlidingWindowRateLimiter | None = None,
    ) -> None:
        self._lock = threading.RLock()
        target_host = (host or settings.BRIDGE_HOST).strip().lower()
        if target_host == "[::1]":
            target_host = "::1"
        if not is_loopback_host(target_host):
            raise ValueError(
                f"Refusing to bind JARVIS local bridge to non-loopback host {target_host!r}; "
                "only 127.0.0.1, localhost, or ::1 are allowed"
            )
        target_port = int(settings.BRIDGE_PORT if port is None else port)
        if target_port < 0 or target_port > 65535:
            raise ValueError(f"Invalid bridge port: {target_port}")

        self.host = target_host
        self.configured_port = target_port
        self.bound_port: int | None = None
        self.service = service or JarvisBridgeService()
        self.token_manager = token_manager or get_bridge_token_manager()
        self.rate_limiter = rate_limiter or SlidingWindowRateLimiter()
        self._app = create_bridge_app(
            service=self.service,
            token_manager=self.token_manager,
            rate_limiter=self.rate_limiter,
        )
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return (
                self._server is not None
                and self._thread is not None
                and self._thread.is_alive()
                and bool(getattr(self._server, "started", False))
            )

    @property
    def base_url(self) -> str:
        port = self.bound_port if self.bound_port is not None else self.configured_port
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host_fmt}:{port}"

    def start(self, timeout: float = 5.0) -> int:
        with self._lock:
            if not is_loopback_host(self.host):
                raise ValueError(f"Non-loopback bridge host refused: {self.host!r}")

            if self.is_running and self.bound_port is not None:
                return self.bound_port

            self._last_error = None
            config = uvicorn.Config(
                app=self._app,
                host=self.host,
                port=self.configured_port,
                access_log=False,
                log_level="warning",
                lifespan="off",
                ws="none",
            )
            server = uvicorn.Server(config)
            server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            self._server = server

            def _run_server() -> None:
                try:
                    server.run()
                except Exception as exc:
                    self._last_error = str(exc)
                    logger.error("Bridge server stopped unexpectedly", error=str(exc))

            thread = threading.Thread(target=_run_server, name="jarvis-dualmind-bridge", daemon=True)
            self._thread = thread
            thread.start()

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._last_error:
                raise RuntimeError(f"Failed starting bridge server: {self._last_error}")
            if getattr(server, "started", False):
                with self._lock:
                    actual_port = self.configured_port
                    servers_list = getattr(server, "servers", None) or []
                    if servers_list and getattr(servers_list[0], "sockets", None):
                        actual_port = int(servers_list[0].sockets[0].getsockname()[1])
                    self.bound_port = actual_port
                logger.info("JARVIS read-only local bridge started", host=self.host, port=actual_port)
                return actual_port
            if not thread.is_alive():
                raise RuntimeError("Bridge server thread exited prior to readiness")
            time.sleep(0.02)

        self.stop(timeout=2.0)
        raise TimeoutError(f"Timed out waiting {timeout:.1f}s for JARVIS bridge server startup")

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            if server is not None:
                server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
            if thread.is_alive() and server is not None:
                server.force_exit = True
                thread.join(timeout=min(2.0, timeout))
        with self._lock:
            self._server = None
            self._thread = None
            self.bound_port = None
        logger.info("JARVIS read-only local bridge stopped")

    def restart(self, timeout: float = 5.0) -> int:
        self.stop(timeout=timeout)
        return self.start(timeout=timeout)

    def status(self) -> dict[str, Any]:
        with self._lock:
            active_meta = self.token_manager.get_active_metadata()
            return {
                "enabled": bool(settings.ENABLE_LOCAL_BRIDGE),
                "running": self.is_running,
                "host": self.host,
                "port": self.bound_port if self.bound_port is not None else self.configured_port,
                "base_url": self.base_url,
                "read_only": True,
                "require_auth": bool(settings.BRIDGE_REQUIRE_AUTH),
                "has_active_token": active_meta is not None,
                "token_id": active_meta.token_id if active_meta else None,
                "token_scopes": list(active_meta.scopes) if active_meta else [],
                "last_error": self._last_error,
            }
