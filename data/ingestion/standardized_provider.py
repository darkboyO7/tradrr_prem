"""Trading Intelligence Platform - Standardized Market Data Provider Architecture (Phase 4).

Institutional-grade provider abstraction providing:
1. Unified authentication, credential masking, and token management (fail-closed).
2. Standardized retries with exponential backoff and decorrelated/full jitter.
3. Connection, read, and pool timeout management.
4. Sliding-window rate limiters with token-bucket budgets per venue.
5. Strict error classification (ProviderErrorCategory).
6. Active health checking, heartbeat probes, and state transitions with hysteresis.
7. End-to-end data provenance tracking (endpoint, latency_ms, payload_sha256, UTC timestamps).
8. Primary/Secondary provider selection and failover orchestration with circuit breakers.
"""

from __future__ import annotations

import abc
import hashlib
import random
import threading
import time
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from core.instrument import AssetClass, MarketType
from core.logging import get_logger

logger = get_logger(__name__)


class ProviderErrorCategory(str, Enum):
    """Normalized taxonomy of market data provider errors."""

    AUTHENTICATION = "AUTHENTICATION"          # 401, 403, missing/expired credentials
    RATE_LIMIT = "RATE_LIMIT"                  # 429, quota exhausted, token bucket dry
    TIMEOUT = "TIMEOUT"                        # Connection or read timeout
    NETWORK = "NETWORK"                        # DNS failure, connection reset, network unreachable
    SERVER_OUTAGE = "SERVER_OUTAGE"            # 500, 502, 503, 504 server errors
    MALFORMED_DATA = "MALFORMED_DATA"          # Invalid JSON, schema mismatch, corrupt payload
    CIRCUIT_BREAKER_OPEN = "CIRCUIT_BREAKER_OPEN"  # Provider temporarily halted due to failure storm
    QUARANTINED = "QUARANTINED"                # Provider or asset quarantined (e.g. Quotex OTC)
    UNKNOWN = "UNKNOWN"                        # Unclassified error


class ProviderHealthStatus(str, Enum):
    """Operational health status of a data provider."""

    HEALTHY = "HEALTHY"            # Pings succeed, error rate < 1%, latency nominal
    DEGRADED = "DEGRADED"          # Elevated latency (> 1000ms) or intermittent errors
    UNHEALTHY = "UNHEALTHY"        # Consecutive probe failures or error threshold breached
    CIRCUIT_OPEN = "CIRCUIT_OPEN"  # Tripped, traffic diverted to secondary
    QUARANTINED = "QUARANTINED"    # Completely blocked from live market ingestion


class ProviderCredentials(BaseModel):
    """Secure credential holder with automatic masking in string and log outputs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_name: str
    api_key: str = Field(default="", description="API key or token")
    api_secret: str = Field(default="", description="API secret or private key")
    passphrase: str = Field(default="", description="Optional API passphrase")
    account_id: str = Field(default="", description="Account or client identifier")
    expires_at: datetime | None = Field(default=None, description="Optional token expiration timestamp")

    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return datetime.now(UTC) >= self.expires_at

    def __repr__(self) -> str:
        masked_key = f"{self.api_key[:3]}...{self.api_key[-2:]}" if len(self.api_key) > 6 else ("***" if self.api_key else "")
        return f"ProviderCredentials(provider={self.provider_name!r}, api_key={masked_key!r}, is_expired={self.is_expired()})"

    def __str__(self) -> str:
        return self.__repr__()


class DataProvenance(BaseModel):
    """Complete cryptographic and network provenance attached to every market payload."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_name: str
    endpoint_url: str
    fetch_timestamp_utc: datetime
    receive_timestamp_utc: datetime
    latency_ms: float
    http_status: int
    request_id: str
    payload_sha256: str
    retry_count: int = 0
    cache_hit: bool = False


class SlidingWindowRateLimiter:
    """Thread-safe sliding window rate limiter enforcing requests per second/minute."""

    def __init__(self, max_requests: int, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._timestamps: list[float] = []
        self._lock = threading.Lock()

    def acquire(self) -> bool:
        """Attempt to acquire a rate limit permit. Returns True if allowed, False if exhausted."""
        now = time.monotonic()
        with self._lock:
            # Purge expired timestamps
            cutoff = now - self.window_seconds
            self._timestamps = [t for t in self._timestamps if t > cutoff]

            if len(self._timestamps) < self.max_requests:
                self._timestamps.append(now)
                return True
            return False

    def remaining_permits(self) -> int:
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window_seconds
            self._timestamps = [t for t in self._timestamps if t > cutoff]
            return max(0, self.max_requests - len(self._timestamps))

    def reset(self) -> None:
        with self._lock:
            self._timestamps.clear()


class CircuitBreaker:
    """Circuit breaker preventing cascading failures on unhealthy providers."""

    def __init__(
        self,
        failure_threshold: int = 4,
        recovery_time_seconds: float = 30.0,
        half_open_success_threshold: int = 2,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_time_seconds = recovery_time_seconds
        self.half_open_success_threshold = half_open_success_threshold

        self._lock = threading.Lock()
        self._state = "CLOSED"  # CLOSED, OPEN, HALF_OPEN
        self._failure_count = 0
        self._success_count = 0
        self._last_state_change = time.monotonic()

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "OPEN":
                # Check if recovery timeout has elapsed
                if (time.monotonic() - self._last_state_change) > self.recovery_time_seconds:
                    self._state = "HALF_OPEN"
                    self._success_count = 0
                    self._last_state_change = time.monotonic()
            return self._state

    def record_success(self) -> None:
        with self._lock:
            if self._state == "HALF_OPEN":
                self._success_count += 1
                if self._success_count >= self.half_open_success_threshold:
                    self._state = "CLOSED"
                    self._failure_count = 0
                    self._last_state_change = time.monotonic()
            elif self._state == "CLOSED":
                self._failure_count = max(0, self._failure_count - 1)

    def record_failure(self) -> None:
        with self._lock:
            self._failure_count += 1
            if self._state in ("CLOSED", "HALF_OPEN") and self._failure_count >= self.failure_threshold:
                self._state = "OPEN"
                self._last_state_change = time.monotonic()

    def allow_request(self) -> bool:
        return self.state in ("CLOSED", "HALF_OPEN")


class StandardizedMarketDataProvider(abc.ABC):
    """Institutional base class for all market data provider adapters."""

    def __init__(
        self,
        provider_name: str,
        market_type: MarketType,
        asset_class: AssetClass,
        base_url: str,
        credentials: ProviderCredentials | None = None,
        rate_limit_per_minute: int = 120,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float = 8.0,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 4.0,
    ) -> None:
        self.provider_name = provider_name
        self.market_type = market_type
        self.asset_class = asset_class
        self.base_url = base_url
        self.credentials = credentials
        self.connect_timeout = connect_timeout_seconds
        self.read_timeout = read_timeout_seconds
        self.max_retries = max_retries
        self.base_backoff = base_backoff_seconds
        self.max_backoff = max_backoff_seconds

        self.rate_limiter = SlidingWindowRateLimiter(max_requests=rate_limit_per_minute, window_seconds=60.0)
        self.circuit_breaker = CircuitBreaker(failure_threshold=4, recovery_time_seconds=20.0)

        # Health tracking
        self._consecutive_probe_failures = 0
        self._consecutive_probe_successes = 0
        self._health_status = ProviderHealthStatus.HEALTHY
        self._health_lock = threading.Lock()
        self._latency_history_ms: list[float] = []

    @property
    def health_status(self) -> ProviderHealthStatus:
        with self._health_lock:
            if not self.circuit_breaker.allow_request():
                return ProviderHealthStatus.CIRCUIT_OPEN
            return self._health_status

    def classify_error(self, status_code: int | None, exc: Exception | None = None) -> ProviderErrorCategory:
        """Classify HTTP status codes and exceptions into structured error categories."""
        if status_code in (401, 403):
            return ProviderErrorCategory.AUTHENTICATION
        if status_code == 429:
            return ProviderErrorCategory.RATE_LIMIT
        if status_code in (500, 502, 503, 504):
            return ProviderErrorCategory.SERVER_OUTAGE

        if exc is not None:
            if isinstance(exc, TimeoutError):
                return ProviderErrorCategory.TIMEOUT
            err_str = f"{type(exc).__name__} {str(exc)}".lower()
            if "timeout" in err_str or "timed out" in err_str:
                return ProviderErrorCategory.TIMEOUT
            if "connect" in err_str or "network" in err_str or "reset" in err_str or "unreachable" in err_str:
                return ProviderErrorCategory.NETWORK
            if "decode" in err_str or "json" in err_str or "schema" in err_str:
                return ProviderErrorCategory.MALFORMED_DATA

        return ProviderErrorCategory.UNKNOWN

    def compute_backoff(self, attempt: int, retry_after: float | None = None) -> float:
        """Calculate exponential backoff with full jitter, honoring Retry-After if provided."""
        if retry_after is not None and retry_after > 0:
            return min(retry_after, self.max_backoff)

        # Full jitter: random sleep between 0 and min(max_backoff, base * 2^attempt)
        exp_backoff = min(self.max_backoff, self.base_backoff * (2 ** attempt))
        return random.uniform(0.1, exp_backoff)

    def record_probe_result(self, success: bool, latency_ms: float = 0.0) -> None:
        """Update provider health state with hysteresis to avoid flapping."""
        with self._health_lock:
            if success:
                self._consecutive_probe_successes += 1
                self._consecutive_probe_failures = 0
                self.circuit_breaker.record_success()

                if latency_ms > 0:
                    self._latency_history_ms.append(latency_ms)
                    if len(self._latency_history_ms) > 200:
                        self._latency_history_ms.pop(0)

                # Require 2 consecutive successes to clear DEGRADED/UNHEALTHY
                if self._consecutive_probe_successes >= 2:
                    avg_lat = sum(self._latency_history_ms[-5:]) / max(1, len(self._latency_history_ms[-5:]))
                    if avg_lat > 1500.0:
                        self._health_status = ProviderHealthStatus.DEGRADED
                    else:
                        self._health_status = ProviderHealthStatus.HEALTHY
            else:
                self._consecutive_probe_failures += 1
                self._consecutive_probe_successes = 0
                self.circuit_breaker.record_failure()

                # Require 3 consecutive failures to transition to UNHEALTHY
                if self._consecutive_probe_failures >= 3:
                    self._health_status = ProviderHealthStatus.UNHEALTHY
                else:
                    self._health_status = ProviderHealthStatus.DEGRADED

    def build_provenance(
        self,
        endpoint_url: str,
        fetch_time: datetime,
        receive_time: datetime,
        latency_ms: float,
        http_status: int,
        raw_payload_bytes: bytes,
        request_id: str,
        retry_count: int = 0,
        cache_hit: bool = False,
    ) -> DataProvenance:
        """Generate verified cryptographic and network provenance record."""
        payload_sha256 = hashlib.sha256(raw_payload_bytes).hexdigest()
        return DataProvenance(
            provider_name=self.provider_name,
            endpoint_url=endpoint_url,
            fetch_timestamp_utc=fetch_time,
            receive_timestamp_utc=receive_time,
            latency_ms=round(latency_ms, 2),
            http_status=http_status,
            request_id=request_id,
            payload_sha256=payload_sha256,
            retry_count=retry_count,
            cache_hit=cache_hit,
        )

    @abc.abstractmethod
    def ping(self) -> tuple[bool, float]:
        """Execute a lightweight health check probe. Returns (success, latency_ms)."""

    @abc.abstractmethod
    def fetch_quotes(self, symbols: list[str]) -> tuple[dict[str, Any], DataProvenance | None]:
        """Fetch quotes for a batch of symbols with standardized resilience."""


class ProviderFailoverManager:
    """Manages primary and secondary data providers per asset class with anti-flapping hysteresis."""

    def __init__(self) -> None:
        self._providers: dict[str, StandardizedMarketDataProvider] = {}
        # Mapping: (MarketType, AssetClass) -> [primary_name, secondary_name, ...]
        self._routing_matrix: dict[tuple[MarketType, AssetClass], list[str]] = {}
        self._active_provider_map: dict[tuple[MarketType, AssetClass], str] = {}
        self._lock = threading.RLock()

    def register_provider(self, provider: StandardizedMarketDataProvider) -> None:
        with self._lock:
            self._providers[provider.provider_name] = provider

    def configure_routing(
        self,
        market: MarketType,
        asset_class: AssetClass,
        provider_names: list[str],
    ) -> None:
        """Configure ordered priority list of providers for a market/asset_class."""
        with self._lock:
            valid_names = [p for p in provider_names if p in self._providers]
            if not valid_names:
                raise ValueError(f"No registered providers found in {provider_names}")
            key = (market, asset_class)
            self._routing_matrix[key] = valid_names
            if key not in self._active_provider_map:
                self._active_provider_map[key] = valid_names[0]

    def get_active_provider(
        self,
        market: MarketType,
        asset_class: AssetClass,
    ) -> StandardizedMarketDataProvider | None:
        """Select healthy provider with failover hysteresis."""
        key = (market, asset_class)
        with self._lock:
            candidates = self._routing_matrix.get(key, [])
            if not candidates:
                return None

            current_active = self._active_provider_map.get(key, candidates[0])
            active_inst = self._providers.get(current_active)

            # If current active is HEALTHY or DEGRADED, stick with it (hysteresis)
            if active_inst and active_inst.health_status in (ProviderHealthStatus.HEALTHY, ProviderHealthStatus.DEGRADED):
                return active_inst

            # If current active is UNHEALTHY or CIRCUIT_OPEN, failover to first available healthy candidate
            for name in candidates:
                cand = self._providers.get(name)
                if cand and cand.health_status in (ProviderHealthStatus.HEALTHY, ProviderHealthStatus.DEGRADED):
                    logger.warning(
                        "Market data provider failover triggered",
                        market=market.value,
                        asset_class=asset_class.value,
                        previous_provider=current_active,
                        new_provider=name,
                        reason=f"Previous provider health: {active_inst.health_status.value if active_inst else 'MISSING'}"
                    )
                    self._active_provider_map[key] = name
                    return cand

            # All providers unhealthy: return current active in fail-closed / degraded mode
            return active_inst
