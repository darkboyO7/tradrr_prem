"""Quotex Instrument Registry Wrapper & Strict OTC vs Non-OTC Governance.

Enforces Directive JARVIS-QUOTEX-IMMEDIATE-03:
- Preserves separation between Quotex OTC instruments (`OTC_PROXY`, `PROPRIETARY_OTC`),
  Quotex Non-OTC Spot/Crypto proxies (`SPOT_PROXY`, `CRYPTO_PROXY`), and unverified symbols.
- Never silently coerces unknown Quotex instruments into ordinary Forex instruments.
- Never treats Quotex OTC pricing as equivalent to external Forex/Crypto data.
- Permanently locks `is_executable = False` and `execution_quarantined = True`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

from market_data.providers.quotex.exceptions import QuotexSymbolUnsupportedError
from market_data.providers.quotex.models import QuotexAssetType, QuotexSymbolMapping, QuotexSymbolStatus
from market_data.providers.quotex.symbols import QuotexSymbolRegistry


class QuotexOTCClassification(str, Enum):
    """Strict partition between OTC synthetic/broker pricing and Non-OTC underlying proxies."""

    OTC = "OTC"
    NON_OTC = "NON_OTC"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class QuotexInstrumentProfile:
    """Canonical Quotex instrument classification and governance metadata."""

    requested_symbol: str
    canonical_symbol: str
    provider_symbol: str
    instrument_name: str
    is_registered: bool
    otc_classification: QuotexOTCClassification
    asset_type: str
    market_classification: str
    analysis_track: str  # "OTC" | "NON_OTC" | "ISOLATED_UNVERIFIED"
    underlying_instrument: str | None
    status: str
    mapping_confidence: float
    is_otc: bool
    is_executable: bool
    execution_quarantined: bool
    isolation_reason: str

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["otc_classification"] = self.otc_classification.value
        return d


def _strip_quotex_prefix(symbol: str) -> str:
    s = str(symbol or "").strip().upper()
    if s.startswith("QUOTEX:"):
        return s.split(":", 1)[1].strip()
    if s.startswith("QUOTEX_CUSTOM:"):
        return s.split(":", 1)[1].strip()
    return s


def classify_quotex_instrument(symbol: str, *, allow_unregistered: bool = False) -> QuotexInstrumentProfile:
    """Classify a Quotex instrument without silent fallback to ordinary Forex pairs."""
    raw = str(symbol or "").strip()
    if not raw:
        raise QuotexSymbolUnsupportedError("Empty Quotex symbol supplied.")

    mapping: QuotexSymbolMapping | None = QuotexSymbolRegistry.get_mapping(raw)
    if mapping is None:
        # Strict isolation: NEVER convert an unknown symbol into FX:EURUSD or ordinary FX!
        if not allow_unregistered:
            raise QuotexSymbolUnsupportedError(
                f"Symbol '{raw}' is not registered in QuotexSymbolRegistry; "
                "refusing silent coercion into external Forex/Crypto pairs."
            )
        clean_base = _strip_quotex_prefix(raw)
        is_otc_name = "_OTC" in clean_base or "(OTC)" in clean_base
        otc_cls = QuotexOTCClassification.OTC if is_otc_name else QuotexOTCClassification.UNKNOWN
        return QuotexInstrumentProfile(
            requested_symbol=raw,
            canonical_symbol=f"QUOTEX_UNREGISTERED:{clean_base}",
            provider_symbol=clean_base,
            instrument_name=f"{clean_base} (Unregistered Quotex)",
            is_registered=False,
            otc_classification=otc_cls,
            asset_type="UNREGISTERED_QUOTEX",
            market_classification="QUOTEX_UNREGISTERED_OTC" if is_otc_name else "QUOTEX_UNREGISTERED",
            analysis_track="ISOLATED_UNVERIFIED",
            underlying_instrument=None,
            status=QuotexSymbolStatus.QUARANTINED.value,
            mapping_confidence=0.0,
            is_otc=is_otc_name,
            is_executable=False,
            execution_quarantined=True,
            isolation_reason="Unregistered Quotex symbol quarantined; no external Forex proxy coercion allowed.",
        )

    asset_type_val = mapping.asset_type.value
    if mapping.is_otc or mapping.asset_type in (QuotexAssetType.OTC_PROXY, QuotexAssetType.PROPRIETARY_OTC):
        otc_cls = QuotexOTCClassification.OTC
        mkt_cls = (
            "QUOTEX_OTC_SYNTHETIC_EQUITY"
            if mapping.asset_type == QuotexAssetType.PROPRIETARY_OTC
            else "QUOTEX_OTC_FX"
        )
        track = "OTC"
        reason = (
            "Quotex OTC / synthetic proprietary pricing: strictly separated from conventional Forex/Equity markets "
            "and permanently execution-quarantined."
        )
    else:
        otc_cls = QuotexOTCClassification.NON_OTC
        mkt_cls = (
            "QUOTEX_NON_OTC_CRYPTO_PROXY"
            if mapping.asset_type == QuotexAssetType.CRYPTO_PROXY
            else "QUOTEX_NON_OTC_FX_PROXY"
        )
        track = "NON_OTC"
        reason = (
            "Quotex non-OTC platform instrument: requires genuine Quotex imported/official data for outcomes "
            "and remains permanently execution-quarantined."
        )

    return QuotexInstrumentProfile(
        requested_symbol=raw,
        canonical_symbol=mapping.canonical_symbol,
        provider_symbol=mapping.provider_symbol,
        instrument_name=mapping.instrument_name,
        is_registered=True,
        otc_classification=otc_cls,
        asset_type=asset_type_val,
        market_classification=mkt_cls,
        analysis_track=track,
        underlying_instrument=mapping.underlying_instrument,
        status=mapping.status.value,
        mapping_confidence=float(mapping.mapping_confidence),
        is_otc=bool(mapping.is_otc),
        is_executable=False,
        execution_quarantined=True,
        isolation_reason=reason,
    )


def list_quotex_catalog_profiles() -> list[QuotexInstrumentProfile]:
    """Return structured classification profiles for all 39 registered Quotex instruments."""
    return [classify_quotex_instrument(m.canonical_symbol) for m in QuotexSymbolRegistry.get_all_mappings()]


def get_quotex_symbols_by_track(track: str) -> list[QuotexInstrumentProfile]:
    """Return registered Quotex instruments partitioned strictly by OTC vs NON_OTC track."""
    t_up = str(track or "").strip().upper()
    return [p for p in list_quotex_catalog_profiles() if p.analysis_track == t_up]


def assert_quotex_execution_quarantined(symbol: str) -> None:
    """Assert permanent execution prohibition for any Quotex symbol."""
    if QuotexSymbolRegistry.is_executable(symbol):
        raise AssertionError(f"CRITICAL SAFETY VIOLATION: Quotex symbol {symbol} reported is_executable=True")


def get_external_mapping_descriptor(symbol: str, *, allow_unregistered: bool = False) -> dict[str, Any]:
    """Return formal Stage 12 identity mapping between a Quotex symbol and external market providers."""
    from intelligence.quotex.quotex_external_context import resolve_quotex_external_mapping

    return resolve_quotex_external_mapping(symbol, allow_unregistered=allow_unregistered).to_dict()
