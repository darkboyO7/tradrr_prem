"""Fail-closed Quotex adapter.

Adheres to Directive Section 5:
- Integrates with modular market_data/providers/quotex package.
- Preserves full backward compatibility with existing tests and services.
- Public FX and crypto sources must retain their own instrument identity.
"""

from market_data.providers.quotex.provider import QuotexMarketDataProvider

# Backward compatibility alias
QuotexMarketDataAdapter = QuotexMarketDataProvider
QuotexDataProvider = QuotexMarketDataProvider

__all__ = ["QuotexMarketDataProvider", "QuotexMarketDataAdapter", "QuotexDataProvider"]
