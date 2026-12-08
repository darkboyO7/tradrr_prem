"""Trading Intelligence Platform - Standardized Domain Exceptions.

Establishes a unified, structured exception hierarchy across data acquisition,
normalization, validation, feature engineering, prediction, risk, and execution.
"""

from typing import Any


class PlatformError(Exception):
    """Base exception for all domain errors within the Trading Intelligence Platform."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_type": self.__class__.__name__,
            "message": self.message,
            "details": self.details,
        }


# --- Configuration & Initialization Exceptions ---


class ConfigurationError(PlatformError):
    """Raised when configuration parameters or environment variables fail validation."""
    pass


# --- Data Integrity & Validation Exceptions ---


class DataIntegrityError(PlatformError):
    """Raised when market data invariants, temporal causality, or schemas are violated."""
    pass


class InvalidPriceError(DataIntegrityError):
    """Raised when a price is non-positive, NaN, infinite, or physically malformed."""
    pass


class InvalidQuantityError(DataIntegrityError):
    """Raised when an order or trade quantity is non-positive, NaN, or infinite."""
    pass


class InvalidTimestampError(DataIntegrityError):
    """Raised on future clock drift, lookahead bias, or chronological inversion."""
    pass


class OHLCIntegrityError(DataIntegrityError):
    """Raised when candle High is less than Open/Close or Low is greater than Open/Close."""
    pass


class DataProvenanceError(DataIntegrityError):
    """Raised when data provenance is unverified, mismatched, or claims false live origin."""
    pass


# --- Market & Provider Exceptions ---


class MarketUnavailableError(PlatformError):
    """Raised when a market is closed, uncontactable, or under regulatory/synthetic quarantine."""
    pass


class QuotexQuarantineError(MarketUnavailableError):
    """Raised when proprietary synthetic OTC assets without authorized public feeds are requested."""
    pass


# --- Model & Prediction Contract Exceptions ---


class ModelContractError(PlatformError):
    """Raised when a model prediction violates probability simplex, schemas, or contracts."""
    pass


# --- Risk & Portfolio Exceptions ---


class RiskViolationError(PlatformError):
    """Raised when pre-trade limits, drawdowns, exposure, or risk geometries are breached."""
    pass


class InvertedRiskGeometryError(RiskViolationError):
    """Raised when BUY stop-loss is >= entry price or SELL stop-loss is <= entry price."""
    pass
