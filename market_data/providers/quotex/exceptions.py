"""Quotex Market Data Provider — Explicit Error Classifications.

Strictly adheres to Directive Section 5.3:
Explicit error classifications without silent fallback to fabricated or synthetic market prices.
"""

from __future__ import annotations

from enum import Enum


class QuotexErrorCode(str, Enum):
    """The 11 mandatory Quotex integration error classifications."""

    QUOTEX_NOT_CONFIGURED = "QUOTEX_NOT_CONFIGURED"
    QUOTEX_UNSUPPORTED_API = "QUOTEX_UNSUPPORTED_API"
    QUOTEX_AUTHORIZATION_REQUIRED = "QUOTEX_AUTHORIZATION_REQUIRED"
    QUOTEX_AUTH_FAILED = "QUOTEX_AUTH_FAILED"
    QUOTEX_RATE_LIMITED = "QUOTEX_RATE_LIMITED"
    QUOTEX_CONNECTION_FAILED = "QUOTEX_CONNECTION_FAILED"
    QUOTEX_DATA_UNAVAILABLE = "QUOTEX_DATA_UNAVAILABLE"
    QUOTEX_INVALID_RESPONSE = "QUOTEX_INVALID_RESPONSE"
    QUOTEX_STALE_DATA = "QUOTEX_STALE_DATA"
    QUOTEX_SYMBOL_UNSUPPORTED = "QUOTEX_SYMBOL_UNSUPPORTED"
    QUOTEX_PERMISSION_DENIED = "QUOTEX_PERMISSION_DENIED"


class QuotexIntegrationError(Exception):
    """Base exception for all Quotex integration failures."""

    def __init__(self, code: QuotexErrorCode, message: str, details: dict | None = None) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"[{code.value}] {message}")


class QuotexNotConfiguredError(QuotexIntegrationError):
    def __init__(self, message: str = "Quotex provider is not configured or disabled by default.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_NOT_CONFIGURED, message)


class QuotexUnsupportedAPIError(QuotexIntegrationError):
    def __init__(self, message: str = "Quotex does not provide an authorized public programmatic API. Direct connection is unsupported.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_UNSUPPORTED_API, message)


class QuotexAuthorizationRequiredError(QuotexIntegrationError):
    def __init__(self, message: str = "Authorization credentials are required to access this resource.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_AUTHORIZATION_REQUIRED, message)


class QuotexAuthFailedError(QuotexIntegrationError):
    def __init__(self, message: str = "Quotex authorization or credential validation failed.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_AUTH_FAILED, message)


class QuotexRateLimitedError(QuotexIntegrationError):
    def __init__(self, message: str = "Quotex request was rate-limited by remote host or WAF.", retry_after_s: float | None = None) -> None:
        super().__init__(QuotexErrorCode.QUOTEX_RATE_LIMITED, message, {"retry_after_s": retry_after_s})


class QuotexConnectionFailedError(QuotexIntegrationError):
    def __init__(self, message: str = "Failed to establish network connection to Quotex resource.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_CONNECTION_FAILED, message)


class QuotexDataUnavailableError(QuotexIntegrationError):
    def __init__(self, message: str = "Quotex market data is unavailable for the requested instrument or interval.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_DATA_UNAVAILABLE, message)


class QuotexInvalidResponseError(QuotexIntegrationError):
    def __init__(self, message: str = "Malformed or invalid response received from Quotex data source.", details: dict | None = None) -> None:
        super().__init__(QuotexErrorCode.QUOTEX_INVALID_RESPONSE, message, details=details)


class QuotexClarificationRequiredError(QuotexInvalidResponseError):
    """Raised when instrument, timeframe, or timezone cannot be unambiguously identified."""

    def __init__(self, message: str, clarification: dict | None = None) -> None:
        self.clarification = dict(clarification or {})
        super().__init__(f"CLARIFICATION_REQUIRED: {message}", details=self.clarification)


class QuotexStaleDataError(QuotexIntegrationError):
    def __init__(self, message: str = "Quotex market data exceeded maximum freshness window and is stale.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_STALE_DATA, message)


class QuotexSymbolUnsupportedError(QuotexIntegrationError):
    def __init__(self, message: str = "The requested instrument is not supported or is unverified.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_SYMBOL_UNSUPPORTED, message)


class QuotexPermissionDeniedError(QuotexIntegrationError):
    def __init__(self, message: str = "Permission denied for the requested operation.") -> None:
        super().__init__(QuotexErrorCode.QUOTEX_PERMISSION_DENIED, message)
