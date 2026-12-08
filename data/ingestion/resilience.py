"""Trading Intelligence Platform - Market Data Network Resilience Engine.

Provides fault-tolerant HTTP execution with exponential backoff, rate-limit awareness (HTTP 429),
timeout safety, and graceful degradation across market data providers.
Never bypasses provider access controls or credentials.
"""

import time
from typing import Any
import httpx

from core.exceptions import MarketUnavailableError
from core.logging import get_logger

logger = get_logger(__name__)


class ProviderResilienceClient:
    """Safe HTTP execution client with retries, exponential backoff, and rate-limit guardrails."""

    def __init__(
        self,
        default_timeout: float = 6.0,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.5,
    ) -> None:
        self.default_timeout = default_timeout
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds

    def safe_get(
        self,
        client: httpx.Client,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        provider_name: str = "generic_provider",
    ) -> httpx.Response | None:
        """Execute HTTP GET with rate-limit and transient error backoff.

        Returns None on persistent failure rather than raising unhandled network exceptions.
        """
        effective_timeout = timeout or self.default_timeout
        last_exception: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                resp = client.get(url, params=params, headers=headers, timeout=effective_timeout)

                # HTTP 429: Too Many Requests (Rate limit hit)
                if resp.status_code == 429:
                    retry_after = 1.0
                    header_val = resp.headers.get("Retry-After")
                    if header_val:
                        try:
                            retry_after = min(float(header_val), 5.0)
                        except ValueError:
                            pass
                    logger.warning(
                        "Provider rate limit exceeded (HTTP 429)",
                        provider=provider_name,
                        url=url,
                        attempt=attempt,
                        retry_after=retry_after,
                    )
                    if attempt < self.max_retries:
                        time.sleep(retry_after)
                        continue
                    return None

                # HTTP 5xx: Server Outage / Gateway Error
                if resp.status_code in (500, 502, 503, 504):
                    logger.warning(
                        "Provider server outage",
                        provider=provider_name,
                        status_code=resp.status_code,
                        attempt=attempt,
                    )
                    if attempt < self.max_retries:
                        time.sleep(self.base_backoff_seconds * (2 ** attempt))
                        continue
                    return None

                return resp

            except (httpx.TimeoutException, httpx.NetworkError, httpx.TransportError) as exc:
                last_exception = exc
                logger.debug(
                    "Provider request network error",
                    provider=provider_name,
                    error=str(exc),
                    attempt=attempt,
                )
                if attempt < self.max_retries:
                    time.sleep(self.base_backoff_seconds * (2 ** attempt))

        logger.warning(
            "Provider request failed after all retry attempts",
            provider=provider_name,
            url=url,
            last_error=str(last_exception),
        )
        return None

    def safe_post(
        self,
        client: httpx.Client,
        url: str,
        json_payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        provider_name: str = "generic_provider",
    ) -> httpx.Response | None:
        """Execute HTTP POST with rate-limit and transient error backoff."""
        effective_timeout = timeout or self.default_timeout
        last_exception: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                resp = client.post(url, json=json_payload, headers=headers, timeout=effective_timeout)

                if resp.status_code == 429:
                    retry_after = 1.0
                    header_val = resp.headers.get("Retry-After")
                    if header_val:
                        try:
                            retry_after = min(float(header_val), 5.0)
                        except ValueError:
                            pass
                    logger.warning(
                        "Provider rate limit exceeded (HTTP 429)",
                        provider=provider_name,
                        url=url,
                        attempt=attempt,
                        retry_after=retry_after,
                    )
                    if attempt < self.max_retries:
                        time.sleep(retry_after)
                        continue
                    return None

                if resp.status_code in (500, 502, 503, 504):
                    if attempt < self.max_retries:
                        time.sleep(self.base_backoff_seconds * (2 ** attempt))
                        continue
                    return None

                return resp

            except (httpx.TimeoutException, httpx.NetworkError, httpx.TransportError) as exc:
                last_exception = exc
                if attempt < self.max_retries:
                    time.sleep(self.base_backoff_seconds * (2 ** attempt))

        return None
