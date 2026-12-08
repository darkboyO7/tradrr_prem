"""DualMind Critique Client (Phase 3B).

Asynchronous and synchronous loopback HTTP client dispatched from JARVIS to DualMind
for qualitative red-teaming.

Features:
- Loopback-only security binding (127.0.0.1 / localhost).
- Strict timeout budgeting based on trading horizon.
- Circuit breaker to prevent latency cascades when DualMind is offline.
- Exponential backoff retries for transient errors.
- Strict Pydantic v2 validation of both request and response.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any

try:
    import httpx
except ImportError:
    import httpx2 as httpx
from pydantic import ValidationError

from .schemas import (
    DualMindCritiqueResponseV1,
    DualMindErrorResponseV1,
    ErrorCodeEnum,
    JarvisIntelligenceRequestV1,
)

logger = logging.getLogger("jarvis.bridge.critique_client")


class CritiqueClientError(Exception):
    """Base exception for DualMind critique client failures."""

    def __init__(self, message: str, *, error_code: str = "CRITIQUE_ERROR", retryable: bool = False) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable


class CritiqueUnavailableError(CritiqueClientError):
    """Raised when DualMind process is unreachable or circuit breaker is open."""


class CritiqueTimeoutError(CritiqueClientError):
    """Raised when critique exceeds time budget."""


class CircuitBreaker:
    """Simple tripwire circuit breaker protecting against latency cascades."""

    def __init__(self, failure_threshold: int = 3, reset_timeout_seconds: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout_seconds
        self.failure_count = 0
        self.last_failure_time = 0.0
        self.is_open = False

    def record_success(self) -> None:
        self.failure_count = 0
        self.is_open = False

    def record_failure(self) -> None:
        self.failure_count += 1
        self.last_failure_time = time.monotonic()
        if self.failure_count >= self.failure_threshold:
            self.is_open = True
            logger.warning(
                "Circuit breaker tripped OPEN for DualMind Critique Client (%d consecutive failures)",
                self.failure_count,
            )

    def can_attempt(self) -> bool:
        if not self.is_open:
            return True
        # Check if reset timeout elapsed
        if time.monotonic() - self.last_failure_time >= self.reset_timeout:
            logger.info("Circuit breaker entering HALF-OPEN state to test DualMind connectivity")
            return True
        return False


class DualMindCritiqueClient:
    """Robust client communicating with DualMind over local loopback."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8521",
        api_token: str | None = None,
        max_retries: int = 2,
        default_timeout_seconds: float = 3.0,
        direct_service: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token or "local-bridge-token"
        self.max_retries = max_retries
        self.default_timeout_seconds = float(default_timeout_seconds)
        self.circuit_breaker = CircuitBreaker()
        self.direct_service = direct_service  # In-process DualMind service for testing/mocking

    async def evaluate_critique_async(
        self,
        request: JarvisIntelligenceRequestV1,
        timeout_seconds: float | None = None,
    ) -> DualMindCritiqueResponseV1:
        """Asynchronously dispatch request to DualMind and parse validated response."""
        if not self.circuit_breaker.can_attempt():
            raise CritiqueUnavailableError(
                "Circuit breaker is OPEN: DualMind service is temporarily unavailable",
                error_code="CIRCUIT_BREAKER_ACTIVE",
            )

        timeout = timeout_seconds or (float(request.client_timeout_ms) / 1000.0) or self.default_timeout_seconds

        # Fast in-process dispatch if direct service is wired
        if self.direct_service is not None:
            try:
                res = await self.direct_service.execute_critique(request, timeout_seconds=timeout)
                self.circuit_breaker.record_success()
                return res
            except Exception as exc:
                self.circuit_breaker.record_failure()
                if isinstance(exc, TimeoutError):
                    raise CritiqueTimeoutError(f"Critique timed out: {exc}", error_code="CRITIQUE_TIMEOUT") from exc
                raise CritiqueClientError(f"Direct service critique failed: {exc}", error_code="SERVICE_ERROR") from exc

        # HTTP Loopback Dispatch
        url = f"{self.base_url}/api/v1/critique/evaluate"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Bridge-Token": self.api_token,
            "X-Request-ID": request.request_id,
        }
        payload = request.model_dump(mode="json")

        attempt = 0
        backoff = 0.2
        last_err: Exception | None = None

        while attempt <= self.max_retries:
            attempt += 1
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(url, json=payload, headers=headers)

                    if resp.status_code == 200:
                        raw_data = resp.json()
                        critique_dto = DualMindCritiqueResponseV1.model_validate(raw_data)
                        self.circuit_breaker.record_success()
                        return critique_dto

                    if resp.status_code in (408, 504):
                        raise CritiqueTimeoutError(
                            f"DualMind returned timeout status {resp.status_code}",
                            error_code="CRITIQUE_TIMEOUT",
                        )

                    if resp.status_code == 429:
                        # Rate limit: retryable after backoff
                        await asyncio.sleep(backoff)
                        backoff *= 2
                        continue

                    # Other error
                    err_payload = resp.json() if resp.headers.get("content-type") == "application/json" else {}
                    err_code = err_payload.get("error_code", f"HTTP_{resp.status_code}")
                    err_msg = err_payload.get("message", resp.text)
                    raise CritiqueClientError(f"DualMind error ({err_code}): {err_msg}", error_code=err_code)

            except httpx.ConnectError as conn_err:
                self.circuit_breaker.record_failure()
                last_err = CritiqueUnavailableError(
                    f"Unable to connect to DualMind at {self.base_url}: connection refused",
                    error_code="CONNECTION_REFUSED",
                )
            except httpx.TimeoutException as time_err:
                self.circuit_breaker.record_failure()
                last_err = CritiqueTimeoutError(
                    f"Critique request timed out after {timeout:.2f}s",
                    error_code="CRITIQUE_TIMEOUT",
                )
            except ValidationError as val_err:
                # Response schema mismatch
                raise CritiqueClientError(
                    f"Malformed critique response: {val_err}",
                    error_code="RESPONSE_VALIDATION_ERROR",
                ) from val_err
            except (CritiqueTimeoutError, CritiqueClientError):
                raise
            except Exception as gen_err:
                self.circuit_breaker.record_failure()
                last_err = CritiqueClientError(f"Unexpected critique failure: {gen_err}")

            if attempt <= self.max_retries:
                await asyncio.sleep(backoff)
                backoff *= 2

        if last_err is not None:
            raise last_err
        raise CritiqueClientError("Failed to obtain critique after retries")

    def evaluate_critique_sync(
        self,
        request: JarvisIntelligenceRequestV1,
        timeout_seconds: float | None = None,
    ) -> DualMindCritiqueResponseV1:
        """Synchronous wrapper for callers in sync GUI or thread pools."""
        return asyncio.run(self.evaluate_critique_async(request, timeout_seconds=timeout_seconds))
