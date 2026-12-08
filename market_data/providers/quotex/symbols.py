"""Quotex Instrument and Symbol Registry.

Adheres to Directive Section 7:
- Maps 39 Quotex instruments cleanly.
- Strict separation of Spot Proxies vs Proprietary OTC.
- Enforces quarantine on broker OTC and synthetic equities.
- Rejects unverified symbols.
- Permanently blocks execution flag (`is_executable = False`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

from market_data.providers.quotex.exceptions import QuotexSymbolUnsupportedError
from market_data.providers.quotex.models import QuotexAssetType, QuotexSymbolMapping, QuotexSymbolStatus


class QuotexSymbolRegistry:
    """Authoritative registry for Quotex instruments and underlying asset mappings."""

    _registry: ClassVar[dict[str, QuotexSymbolMapping]] = {}

    @classmethod
    def _initialize_registry(cls) -> None:
        if cls._registry:
            return

        now = datetime.now(UTC)

        # 1. 20 Forex Spot Proxies
        fx_spot_symbols = [
            ("EURUSD", "EUR/USD", "FX:EURUSD"),
            ("EURCHF", "EUR/CHF", "FX:EURCHF"),
            ("GBPUSD", "GBP/USD", "FX:GBPUSD"),
            ("USDJPY", "USD/JPY", "FX:USDJPY"),
            ("USDCHF", "USD/CHF", "FX:USDCHF"),
            ("AUDUSD", "AUD/USD", "FX:AUDUSD"),
            ("USDCAD", "USD/CAD", "FX:USDCAD"),
            ("NZDUSD", "NZD/USD", "FX:NZDUSD"),
            ("EURGBP", "EUR/GBP", "FX:EURGBP"),
            ("EURJPY", "EUR/JPY", "FX:EURJPY"),
            ("GBPJPY", "GBP/JPY", "FX:GBPJPY"),
            ("AUDJPY", "AUD/JPY", "FX:AUDJPY"),
            ("CADJPY", "CAD/JPY", "FX:CADJPY"),
            ("CHFJPY", "CHF/JPY", "FX:CHFJPY"),
            ("EURAUD", "EUR/AUD", "FX:EURAUD"),
            ("EURCAD", "EUR/CAD", "FX:EURCAD"),
            ("GBPCHF", "GBP/CHF", "FX:GBPCHF"),
            ("AUDCAD", "AUD/CAD", "FX:AUDCAD"),
            ("AUDNZD", "AUD/NZD", "FX:AUDNZD"),
            ("NZDJPY", "NZD/JPY", "FX:NZDJPY"),
        ]
        for sym, name, underlying in fx_spot_symbols:
            canon = f"QUOTEX:{sym}"
            cls._registry[canon] = QuotexSymbolMapping(
                provider_symbol=sym,
                canonical_symbol=canon,
                instrument_name=name,
                asset_type=QuotexAssetType.SPOT_PROXY,
                underlying_instrument=underlying,
                market_data_source="UNDERLYING_FX_SPOT_PROXY",
                status=QuotexSymbolStatus.SUPPORTED,
                mapping_confidence=0.95,
                is_otc=False,
                is_executable=False,
                last_verified_utc=now,
            )

        # 2. 12 Forex OTC Proxies (Proprietary broker pricing, strictly quarantined)
        fx_otc_symbols = [
            ("EURUSD_OTC", "EUR/USD (OTC)", "FX:EURUSD"),
            ("GBPUSD_OTC", "GBP/USD (OTC)", "FX:GBPUSD"),
            ("USDJPY_OTC", "USD/JPY (OTC)", "FX:USDJPY"),
            ("USDCHF_OTC", "USD/CHF (OTC)", "FX:USDCHF"),
            ("AUDUSD_OTC", "AUD/USD (OTC)", "FX:AUDUSD"),
            ("USDCAD_OTC", "USD/CAD (OTC)", "FX:USDCAD"),
            ("NZDUSD_OTC", "NZD/USD (OTC)", "FX:NZDUSD"),
            ("EURGBP_OTC", "EUR/GBP (OTC)", "FX:EURGBP"),
            ("EURJPY_OTC", "EUR/JPY (OTC)", "FX:EURJPY"),
            ("GBPJPY_OTC", "GBP/JPY (OTC)", "FX:GBPJPY"),
            ("AUDJPY_OTC", "AUD/JPY (OTC)", "FX:AUDJPY"),
            ("USDINR_OTC", "USD/INR (OTC)", "FX:USDINR"),
        ]
        for sym, name, underlying in fx_otc_symbols:
            canon = f"QUOTEX:{sym}"
            cls._registry[canon] = QuotexSymbolMapping(
                provider_symbol=sym,
                canonical_symbol=canon,
                instrument_name=name,
                asset_type=QuotexAssetType.OTC_PROXY,
                underlying_instrument=underlying,
                market_data_source="UNDERLYING_FX_OTC_PROXY",
                status=QuotexSymbolStatus.QUARANTINED,
                mapping_confidence=0.50,
                is_otc=True,
                is_executable=False,
                last_verified_utc=now,
            )

        # 3. 2 Crypto Spot Proxies
        crypto_symbols = [
            ("BTCUSD_QX", "Bitcoin (Quotex)", "CRYPTO:BTC-USD"),
            ("ETHUSD_QX", "Ethereum (Quotex)", "CRYPTO:ETH-USD"),
        ]
        for sym, name, underlying in crypto_symbols:
            canon = f"QUOTEX:{sym}"
            cls._registry[canon] = QuotexSymbolMapping(
                provider_symbol=sym,
                canonical_symbol=canon,
                instrument_name=name,
                asset_type=QuotexAssetType.CRYPTO_PROXY,
                underlying_instrument=underlying,
                market_data_source="UNDERLYING_CRYPTO_SPOT_PROXY",
                status=QuotexSymbolStatus.SUPPORTED,
                mapping_confidence=0.90,
                is_otc=False,
                is_executable=False,
                last_verified_utc=now,
            )

        # 4. 5 Proprietary Synthetic OTC Equities (No external exchange feed, strictly quarantined)
        synthetic_equities = [
            ("MSFT_OTC", "Microsoft (OTC)", "SYNTHETIC_OTC:MSFT_OTC"),
            ("AAPL_OTC", "Apple (OTC)", "SYNTHETIC_OTC:AAPL_OTC"),
            ("INTC_OTC", "Intel (OTC)", "SYNTHETIC_OTC:INTC_OTC"),
            ("BA_OTC", "Boeing (OTC)", "SYNTHETIC_OTC:BA_OTC"),
            ("MCD_OTC", "McDonald's (OTC)", "SYNTHETIC_OTC:MCD_OTC"),
        ]
        for sym, name, underlying in synthetic_equities:
            canon = f"QUOTEX:{sym}"
            cls._registry[canon] = QuotexSymbolMapping(
                provider_symbol=sym,
                canonical_symbol=canon,
                instrument_name=name,
                asset_type=QuotexAssetType.PROPRIETARY_OTC,
                underlying_instrument=underlying,
                market_data_source="UNAVAILABLE_PROPRIETARY_BROKER_RNG",
                status=QuotexSymbolStatus.QUARANTINED,
                mapping_confidence=0.0,
                is_otc=True,
                is_executable=False,
                last_verified_utc=now,
            )

    @classmethod
    def get_all_mappings(cls) -> list[QuotexSymbolMapping]:
        """Return all 39 mapped instruments."""
        cls._initialize_registry()
        return list(cls._registry.values())

    @classmethod
    def get_mapping(cls, symbol: str) -> QuotexSymbolMapping | None:
        """Resolve a raw or canonical symbol to its mapping."""
        cls._initialize_registry()
        clean = symbol.strip().upper()
        if not clean.startswith("QUOTEX:"):
            clean = f"QUOTEX:{clean}"
        return cls._registry.get(clean)

    @classmethod
    def resolve_symbol(cls, symbol: str) -> QuotexSymbolMapping:
        """Resolve a symbol or raise QuotexSymbolUnsupportedError."""
        mapping = cls.get_mapping(symbol)
        if mapping is None:
            raise QuotexSymbolUnsupportedError(f"Symbol '{symbol}' is not registered or verified in Quotex registry.")
        return mapping

    @classmethod
    def is_quarantined(cls, symbol: str) -> bool:
        """Determine if the instrument is quarantined from execution or standard modeling."""
        mapping = cls.get_mapping(symbol)
        if mapping is None:
            return True
        return mapping.status == QuotexSymbolStatus.QUARANTINED or mapping.is_otc

    @classmethod
    def is_executable(cls, symbol: str) -> bool:
        """Always returns False: Quotex execution is permanently prohibited."""
        return False
