"""Base Provider Architecture for the Forex Ecosystem.

Defines:
- Provider capabilities and connection states.
- Standardized ForexQuote dataclass preserving source event timestamps.
- Abstract BaseForexProvider contract with retry, backoff, and rate-limit guardrails.
"""

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from data.contracts.forex_contract import ForexCandleContractV1

logger = logging.getLogger("forex.providers.base")


class ProviderCapability(str, Enum):
    LIVE_QUOTES = "LIVE_QUOTES"
    LIVE_TICKS = "LIVE_TICKS"
    INTRADAY_CANDLES = "INTRADAY_CANDLES"
    DAILY_CANDLES = "DAILY_CANDLES"
    HISTORICAL_ARCHIVE = "HISTORICAL_ARCHIVE"
    STREAMING_WEBSOCKET = "STREAMING_WEBSOCKET"
    REQUIRES_API_KEY = "REQUIRES_API_KEY"


class ProviderConnectionState(str, Enum):
    CONNECTED = "CONNECTED"
    CONNECTING = "CONNECTING"
    DISCONNECTED = "DISCONNECTED"
    DEGRADED = "DEGRADED"
    RATE_LIMITED = "RATE_LIMITED"
    ERROR = "ERROR"
    UNCONFIGURED = "UNCONFIGURED"


@dataclass(frozen=True)
class ForexQuote:
    """Standardized top-of-book Forex quote event."""

    symbol: str                     # e.g. "EURUSD"
    canonical_symbol: str           # e.g. "FX:EURUSD"
    provider: str                   # e.g. "KRAKEN_FX_DIRECT"
    timestamp_utc: str              # Exchange/provider event timestamp ISO 8601
    received_at_utc: str           # Local receipt timestamp ISO 8601
    bid: float
    ask: float
    mid: float
    spread: float                   # Raw spread in quote currency (ask - bid)
    spread_pips: float              # Spread in pips
    volume: float | None = None
    is_live: bool = True
    latency_ms: float = 0.0
    timestamp_source: str = "UNKNOWN"
    is_delayed: bool = False
    is_cached: bool = False
    cross_provider_discrepancy_pips: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BaseForexProvider(ABC):
    """Abstract base class for all Forex market data provider adapters."""

    def __init__(
        self,
        name: str,
        capabilities: set[ProviderCapability],
        rate_limit_per_second: float = 10.0,
        timeout: float = 5.0,
    ) -> None:
        self.name = name
        self.capabilities = capabilities
        self.rate_limit_per_second = rate_limit_per_second
        self.timeout = timeout
        self.connection_state: ProviderConnectionState = ProviderConnectionState.DISCONNECTED
        self.last_error: str = ""
        self.last_successful_fetch: datetime | None = None
        self.total_requests: int = 0
        self.failed_requests: int = 0
        self._last_request_time: float = 0.0
        self._min_interval: float = 1.0 / max(1.0, rate_limit_per_second)

    def _apply_rate_limit(self) -> None:
        """Token-bucket pacing to respect provider rate limits."""
        now = time.perf_counter()
        elapsed = now - self._last_request_time
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request_time = time.perf_counter()
        self.total_requests += 1

    @abstractmethod
    def test_connection(self) -> tuple[bool, str, float]:
        """Runs a genuine connection test against provider endpoint.

        Returns:
            Tuple of (success: bool, status_message: str, round_trip_latency_ms: float)
        """
        ...

    @abstractmethod
    def fetch_live_quote(self, symbol: str) -> ForexQuote | None:
        """Fetches top-of-book bid/ask/mid quote for the specified Forex symbol."""
        ...

    @abstractmethod
    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit: int = 240,
    ) -> list[ForexCandleContractV1]:
        """Fetches historical OHLC candles for the specified symbol and timeframe."""
        ...

    def get_health_status(self) -> dict[str, Any]:
        """Returns comprehensive telemetry regarding provider availability."""
        now = datetime.now(UTC)
        age_s = (now - self.last_successful_fetch).total_seconds() if self.last_successful_fetch else None
        return {
            "provider": self.name,
            "status": self.connection_state.value,
            "capabilities": [c.value for c in self.capabilities],
            "total_requests": self.total_requests,
            "failed_requests": self.failed_requests,
            "error_rate_pct": round((self.failed_requests / max(1, self.total_requests)) * 100, 2),
            "last_error": self.last_error,
            "last_success_timestamp": self.last_successful_fetch.isoformat() if self.last_successful_fetch else None,
            "data_age_seconds": round(age_s, 2) if age_s is not None else None,
        }
