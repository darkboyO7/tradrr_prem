"""Quotex Market Data Provider Package."""

from market_data.providers.quotex.config import QuotexProviderConfig
from market_data.providers.quotex.exceptions import (
    QuotexAuthFailedError,
    QuotexAuthorizationRequiredError,
    QuotexConnectionFailedError,
    QuotexDataUnavailableError,
    QuotexErrorCode,
    QuotexIntegrationError,
    QuotexInvalidResponseError,
    QuotexNotConfiguredError,
    QuotexPermissionDeniedError,
    QuotexRateLimitedError,
    QuotexStaleDataError,
    QuotexSymbolUnsupportedError,
    QuotexUnsupportedAPIError,
)
from market_data.providers.quotex.health import QuotexProviderHealth
from market_data.providers.quotex.importer import QuotexDataImporter
from market_data.providers.quotex.models import (
    QuotexAssetType,
    QuotexCandle,
    QuotexDataStatus,
    QuotexSymbolMapping,
    QuotexSymbolStatus,
    QuotexTick,
)
from market_data.providers.quotex.normalizer import QuotexNormalizer
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from market_data.providers.quotex.symbols import QuotexSymbolRegistry

__all__ = [
    "QuotexProviderConfig",
    "QuotexErrorCode",
    "QuotexIntegrationError",
    "QuotexNotConfiguredError",
    "QuotexUnsupportedAPIError",
    "QuotexAuthorizationRequiredError",
    "QuotexAuthFailedError",
    "QuotexRateLimitedError",
    "QuotexConnectionFailedError",
    "QuotexDataUnavailableError",
    "QuotexInvalidResponseError",
    "QuotexStaleDataError",
    "QuotexSymbolUnsupportedError",
    "QuotexPermissionDeniedError",
    "QuotexProviderHealth",
    "QuotexDataImporter",
    "QuotexCandle",
    "QuotexTick",
    "QuotexDataStatus",
    "QuotexSymbolStatus",
    "QuotexAssetType",
    "QuotexSymbolMapping",
    "QuotexNormalizer",
    "QuotexMarketDataProvider",
    "QuotexSymbolRegistry",
]
