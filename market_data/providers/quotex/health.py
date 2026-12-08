"""Quotex Provider Health Monitoring and Reconnection Engine.

Adheres to Directive Section 9 (Freshness, Health, and Reconnection):
- Tracks connection status, data age, error rates, consecutive failures, and rate limits.
- Implements bounded exponential backoff with jitter.
- Enforces truthful status reporting without fake LIVE labels.
"""

from __future__ import annotations

import random
import time
from datetime import UTC, datetime
from typing import Any

from core.logging import get_logger

logger = get_logger(__name__)


class QuotexProviderHealth:
    """Institutional health monitor and reconnection controller for Quotex."""

    def __init__(
        self,
        freshness_threshold_seconds: float = 30.0,
        min_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 60.0,
        backoff_multiplier: float = 2.0,
        jitter_pct: float = 0.15,
    ) -> None:
        self.freshness_threshold_seconds = freshness_threshold_seconds
        self.min_backoff_seconds = min_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.backoff_multiplier = backoff_multiplier
        self.jitter_pct = jitter_pct

        # Telemetry metrics
        self._connection_status: str = "DISCONNECTED"
        self._last_successful_retrieval: datetime | None = None
        self._last_valid_record: datetime | None = None
        self._total_requests: int = 0
        self._total_errors: int = 0
        self._consecutive_failures: int = 0
        self._rate_limit_events: int = 0
        self._reconnection_attempts: int = 0
        self._last_error_message: str | None = None
        self._last_error_code: str | None = None
        self._clock_drift_seconds: float = 0.0
        self._instrument_records_count: dict[str, int] = {}
        self._data_mode: str = "DATA IMPORT MODE"

    @property
    def connection_status(self) -> str:
        return self._connection_status

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    @property
    def data_age_seconds(self) -> float | None:
        """Compute seconds elapsed since last valid record."""
        if self._last_valid_record is None:
            return None
        return max(0.0, (datetime.now(UTC) - self._last_valid_record).total_seconds())

    @property
    def is_stale(self) -> bool:
        """Check if data age exceeds freshness threshold."""
        age = self.data_age_seconds
        if age is None:
            return False
        return age > self.freshness_threshold_seconds

    def set_connection_status(self, status: str) -> None:
        prev = self._connection_status
        self._connection_status = status
        logger.info(
            "Quotex connection status updated",
            previous=prev,
            current=status,
            data_mode=self._data_mode,
        )

    def record_success(self, count: int = 1, symbol: str | None = None) -> None:
        """Record successful data processing."""
        now = datetime.now(UTC)
        self._total_requests += 1
        self._consecutive_failures = 0
        self._last_successful_retrieval = now
        self._last_valid_record = now
        if symbol:
            self._instrument_records_count[symbol] = self._instrument_records_count.get(symbol, 0) + count

    def record_error(self, code: str, message: str) -> None:
        """Record an error event."""
        self._total_requests += 1
        self._total_errors += 1
        self._consecutive_failures += 1
        self._last_error_code = code
        self._last_error_message = message

        if code == "QUOTEX_RATE_LIMITED":
            self._rate_limit_events += 1

        logger.warning(
            "Quotex provider error recorded",
            code=code,
            message=message,
            consecutive_failures=self._consecutive_failures,
        )

    def compute_next_backoff(self) -> float:
        """Compute bounded exponential backoff with randomized jitter."""
        self._reconnection_attempts += 1
        raw_backoff = self.min_backoff_seconds * (self.backoff_multiplier ** min(self._consecutive_failures, 6))
        bounded = min(self.max_backoff_seconds, raw_backoff)
        jitter = bounded * self.jitter_pct * (2 * random.random() - 1)
        final_delay = max(self.min_backoff_seconds, bounded + jitter)
        return round(final_delay, 2)

    def reset_reconnection(self) -> None:
        """Reset reconnection counter upon successful connection."""
        self._reconnection_attempts = 0
        self._consecutive_failures = 0

    def get_telemetry_snapshot(self) -> dict[str, Any]:
        """Generate structured health telemetry snapshot."""
        age = self.data_age_seconds
        return {
            "provider_name": "quotex_provider",
            "connection_status": self._connection_status,
            "data_mode": self._data_mode,
            "direct_api_available": False,
            "is_stale": self.is_stale,
            "data_age_seconds": round(age, 1) if age is not None else None,
            "last_successful_update": self._last_successful_retrieval.isoformat() if self._last_successful_retrieval else None,
            "last_valid_record": self._last_valid_record.isoformat() if self._last_valid_record else None,
            "total_requests": self._total_requests,
            "total_errors": self._total_errors,
            "consecutive_failures": self._consecutive_failures,
            "rate_limit_events": self._rate_limit_events,
            "reconnection_attempts": self._reconnection_attempts,
            "last_error_code": self._last_error_code,
            "last_error_message": self._last_error_message,
            "instruments_with_data_count": len(self._instrument_records_count),
        }
