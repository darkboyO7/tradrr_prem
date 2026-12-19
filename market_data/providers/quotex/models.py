"""Quotex Data Models and Status Classifications.

Strictly adheres to Directive Section 6 (Canonical Data Normalization) and Section 7 (Instrument Registry).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QuotexDataStatus(str, Enum):
    """Traceable market data status."""

    LIVE = "LIVE"
    CACHED = "CACHED"
    DELAYED = "DELAYED"
    STALE = "STALE"
    CLOSED = "CLOSED"
    UNAVAILABLE = "UNAVAILABLE"
    INVALID = "INVALID"


class QuotexSymbolStatus(str, Enum):
    """Explicit symbol verification status."""

    DISCOVERED = "DISCOVERED"
    MAPPED = "MAPPED"
    VERIFIED = "VERIFIED"
    SUPPORTED = "SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"
    QUARANTINED = "QUARANTINED"


class QuotexAssetType(str, Enum):
    """Asset class classification."""

    SPOT_PROXY = "SPOT_PROXY"
    OTC_PROXY = "OTC_PROXY"
    CRYPTO_PROXY = "CRYPTO_PROXY"
    PROPRIETARY_OTC = "PROPRIETARY_OTC"


class QuotexCandle(BaseModel):
    """Canonical normalized candle record for Quotex instruments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(..., description="Canonical Quotex symbol, e.g. 'QUOTEX:EURUSD'")
    timeframe: str = Field(default="5m", description="Bar interval: '1m', '5m', '15m', '30m', '1h', '1d'")
    timestamp_utc: datetime = Field(..., description="UTC start timestamp of the candle")
    open: float = Field(..., gt=0.0, description="Open price")
    high: float = Field(..., gt=0.0, description="High price")
    low: float = Field(..., gt=0.0, description="Low price")
    close: float = Field(..., gt=0.0, description="Close price")
    volume: float = Field(default=0.0, ge=0.0, description="Volume (ticks or quantity)")
    payout: float | None = Field(default=None, ge=0.0, le=1.0, description="Broker payout percentage if available")
    data_status: QuotexDataStatus = Field(default=QuotexDataStatus.CACHED)
    source_provider: str = Field(default="quotex_import")
    provenance_id: str = Field(default="quotex_file_import")
    retrieval_timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source_timestamp_raw: str | None = Field(default=None)

    @field_validator("timestamp_utc")
    @classmethod
    def validate_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Timestamp must be timezone-aware.")
        return v.astimezone(UTC)

    def verify_ohlc_invariants(self) -> tuple[bool, str]:
        """Verify mathematical OHLC invariants."""
        if self.open <= 0.0 or self.high <= 0.0 or self.low <= 0.0 or self.close <= 0.0:
            return False, "Prices must be positive non-zero."
        if self.low > self.high:
            return False, f"Low ({self.low}) exceeds High ({self.high})."
        if not (self.low <= self.open <= self.high):
            return False, f"Open ({self.open}) is outside [Low: {self.low}, High: {self.high}]."
        if not (self.low <= self.close <= self.high):
            return False, f"Close ({self.close}) is outside [Low: {self.low}, High: {self.high}]."
        return True, "OK"


class QuotexTick(BaseModel):
    """Normalized tick / quote snapshot for Quotex instruments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    price: float = Field(..., gt=0.0)
    timestamp_utc: datetime
    payout: float = Field(default=0.85, ge=0.0, le=1.0)
    data_status: QuotexDataStatus = Field(default=QuotexDataStatus.UNAVAILABLE)
    source_provider: str = Field(default="quotex_adapter")
    latency_ms: float = Field(default=0.0, ge=0.0)
    retrieval_timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class QuotexSymbolMapping(BaseModel):
    """Metadata record for a registered Quotex instrument."""

    model_config = ConfigDict(frozen=True)

    provider_symbol: str
    canonical_symbol: str
    instrument_name: str
    asset_type: QuotexAssetType
    underlying_instrument: str | None
    market_data_source: str
    supported_horizons: list[str] = Field(default_factory=lambda: ["1m", "5m", "15m", "30m", "1h", "1d"])
    status: QuotexSymbolStatus = QuotexSymbolStatus.DISCOVERED
    mapping_confidence: float = 1.0
    is_otc: bool = False
    is_executable: bool = False  # Always False for Quotex!
    last_verified_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))
