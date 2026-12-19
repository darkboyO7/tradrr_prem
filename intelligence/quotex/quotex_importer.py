"""Quotex Extended Importer Wrapper Preserving Full Section 3 Metadata.

Builds directly on `market_data.providers.quotex.importer.QuotexDataImporter` without
duplicating parser internals, while guaranteeing:
- Explicit provenance retention (`USER_IMPORTED` / `HISTORICAL` / source TZ / import time).
- Support for CSV, JSON, and 1m/5m/15m/30m/1h/4h/1d intervals.
- Isolated test/research storage override safety (never writes to production if isolated path specified).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from market_data.providers.quotex.importer import QuotexDataImporter, _TIMEFRAME_SECONDS
from market_data.providers.quotex.models import QuotexCandle
from intelligence.quotex.quotex_data_validator import (
    QuotexDataQualityReport,
    classify_series_provenance,
    validate_quotex_candles,
)
from intelligence.quotex.quotex_instruments import QuotexInstrumentProfile, classify_quotex_instrument


@dataclass(frozen=True)
class QuotexImportEnvelope:
    """Enriched import response preserving Quotex market/OTC/provenance/quality metadata."""

    import_id: str
    canonical_symbol: str
    otc_classification: str
    market_classification: str
    timeframe: str
    source_class: str
    freshness_state: str
    import_timestamp_utc: str
    imported_count: int
    total_stored: int
    has_genuine_volume: bool
    is_live_verified: bool
    execution_prohibited: bool
    provenance_tier: str
    is_genuine_market_data: bool
    quality_report: dict[str, Any]
    raw_audit_record: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def import_quotex_dataset(
    *,
    importer: QuotexDataImporter,
    symbol: str | None = None,
    timeframe: str | None = None,
    file_path: Path | str | None = None,
    content: str | None = None,
    fmt: str = "csv",
    filename: str = "<memory>",
    skip_invalid_rows: bool = True,
    attest_genuine_export: bool = False,
    source_timezone: str | None = None,
    source_evidence: str | None = None,
) -> QuotexImportEnvelope:
    """Import CSV or JSON historical Quotex candles and return complete provenance & audit metadata."""
    tf_opt = str(timeframe).strip().lower() if timeframe else None
    if tf_opt and tf_opt not in _TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported Quotex timeframe '{timeframe}'. Allowed: {sorted(_TIMEFRAME_SECONDS)}")

    if file_path is not None:
        raw_rec = importer.import_file(
            file_path=file_path,
            symbol=symbol,
            timeframe=tf_opt,
            skip_invalid_rows=skip_invalid_rows,
            attest_genuine_export=attest_genuine_export,
            source_timezone=source_timezone,
            source_evidence=source_evidence,
        )
    elif content is not None:
        raw_rec = importer.import_content_audited(
            content=content,
            fmt=fmt,
            symbol=symbol,
            timeframe=tf_opt,
            filename=filename,
            skip_invalid_rows=skip_invalid_rows,
            source_timezone=source_timezone,
            source_evidence=source_evidence,
        )
    else:
        raise ValueError("Either file_path or content must be provided.")

    resolved_sym = str(raw_rec.get("canonical_symbol") or symbol or "")
    resolved_tf = str(raw_rec.get("timeframe") or tf_opt or "5m").lower()
    profile: QuotexInstrumentProfile = classify_quotex_instrument(resolved_sym, allow_unregistered=False)

    candles: list[QuotexCandle] = importer.get_candles(profile.canonical_symbol, timeframe=resolved_tf)
    hist = importer.get_import_history(symbol=profile.canonical_symbol, limit=250)
    p_info = classify_series_provenance(
        candles, canonical_symbol=profile.canonical_symbol, import_history=hist
    )
    q_report: QuotexDataQualityReport = validate_quotex_candles(
        candles,
        canonical_symbol=profile.canonical_symbol,
        timeframe=resolved_tf,
        source_class="USER_IMPORTED",
        freshness_state="HISTORICAL",
        min_required_bars=1,
        provenance_info=p_info,
        storage_dir=importer.storage_dir,
    )

    return QuotexImportEnvelope(
        import_id=str(raw_rec.get("import_id", "")),
        canonical_symbol=profile.canonical_symbol,
        otc_classification=profile.otc_classification.value,
        market_classification=profile.market_classification,
        timeframe=resolved_tf,
        source_class="USER_IMPORTED",
        freshness_state="HISTORICAL",
        import_timestamp_utc=str(raw_rec.get("timestamp_utc", datetime.now(UTC).isoformat())),
        imported_count=int(raw_rec.get("imported_count", 0)),
        total_stored=int(raw_rec.get("total_stored", len(candles))),
        has_genuine_volume=bool(raw_rec.get("has_volume", False)),
        is_live_verified=False,
        execution_prohibited=True,
        provenance_tier=str(p_info["provenance_tier"]),
        is_genuine_market_data=bool(p_info["is_genuine_market_data"]),
        quality_report=q_report.to_dict(),
        raw_audit_record=raw_rec,
    )
