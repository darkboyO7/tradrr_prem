"""Quotex Data Validation, Leakage Guards & Strict Source Provenance Verification.

Adheres strictly to Directive JARVIS-QUOTEX-IMMEDIATE-03 Sections 3 and 10:
- Enforces permitted provenance labels:
    Source classes: QUOTEX_OFFICIAL, USER_IMPORTED, EXTERNAL_PROVIDER
    Freshness states: HISTORICAL, LIVE, DELAYED, STALE, UNAVAILABLE
- Rejects NaN/Inf/negative prices, OHLC inversions, malformed timestamps, future dates.
- Detects duplicates, out-of-order rows, interval gaps, zero/absent volume, and staleness.
- Never fabricates volume or marks historical imported candles as LIVE.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
import math
from pathlib import Path
from typing import Any

from market_data.providers.quotex.importer import _TIMEFRAME_SECONDS
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus
from market_data.providers.quotex.normalizer import QuotexNormalizer

QUOTEX_SOURCE_CLASSES: frozenset[str] = frozenset({
    "QUOTEX_OFFICIAL",
    "USER_IMPORTED",
    "EXTERNAL_PROVIDER",
})

QUOTEX_FRESHNESS_STATES: frozenset[str] = frozenset({
    "HISTORICAL",
    "LIVE",
    "DELAYED",
    "STALE",
    "UNAVAILABLE",
})

QUOTEX_PROVENANCE_TIERS: frozenset[str] = frozenset({
    "VERIFIED_SOURCE",
    "USER_ATTESTED",
    "UNKNOWN_PROVENANCE",
    "TEST_FIXTURE",
})

QUOTEX_AUTHENTICITY_TIERS: frozenset[str] = QUOTEX_PROVENANCE_TIERS

_TEST_FILENAME_MARKERS: tuple[str, ...] = (
    "inline_csv",
    "inline_json",
    "<memory>",
    "fixture",
    "synthetic",
    "smoke",
    "mock",
    "dummy",
    "sample_test",
)

_SANDBOX_PATH_MARKERS: tuple[str, ...] = (
    "\\ant_neural_research\\",
    "sandbox",
    "\\appdata\\local\\temp\\",
    "\\temp\\",
    "\\tmp\\",
    "pytest",
    "\\fixtures\\",
    "\\test_",
    "\\tests\\",
)

_NON_GENUINE_ORIGINS: frozenset[str] = frozenset({
    "IN_MEMORY_CONTENT",
    "SYNTHETIC_SANDBOX_FILE",
    "SYNTHETIC_GENERATOR",
    "TEST_FIXTURE",
})

_UNVERIFIED_LOCAL_ORIGINS: frozenset[str] = frozenset({
    "UNATTESTED_LOCAL_FILE",
    "UNKNOWN",
    "",
})

_USER_ATTESTED_ORIGINS: frozenset[str] = frozenset({
    "OPERATOR_VERIFIED_EXPORT",
    "USER_ATTESTED_EXPORT",
})

_INDEPENDENT_VERIFIED_ORIGINS: frozenset[str] = frozenset({
    "AUTHORIZED_QUOTEX_PROVIDER",
    "CRYPTOGRAPHIC_PROVIDER_EXPORT",
})

_VERIFIED_ORIGINS: frozenset[str] = _USER_ATTESTED_ORIGINS | _INDEPENDENT_VERIFIED_ORIGINS


@dataclass(frozen=True)
class QuotexDataQualityReport:
    """Comprehensive audit summary of a validated Quotex candle dataset."""

    canonical_symbol: str
    timeframe: str
    source_class: str
    freshness_state: str
    data_quality: str  # PRISTINE_HISTORICAL | GOOD_WITH_GAPS | STALE | INSUFFICIENT | INVALID
    is_valid: bool
    is_live_verified: bool
    is_stale: bool
    candle_count: int
    valid_ohlcv_count: int
    duplicate_count: int
    out_of_order_count: int
    gap_count: int
    has_genuine_volume: bool
    timezone_normalized: str
    min_timestamp_utc: str
    max_timestamp_utc: str
    age_seconds: float | None
    provenance_summary: str
    provenance_tier: str = "UNKNOWN_PROVENANCE"
    authenticity_tier: str = "UNKNOWN_PROVENANCE"
    is_genuine_market_data: bool = False
    is_independently_verified: bool = False
    is_user_attested: bool = False
    provenance_detail: str = ""
    quality_score: float = 0.0
    missing_data_pct: float = 0.0
    quarantined_count: int = 0
    quality_findings: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_series_provenance(
    candles: list[QuotexCandle],
    *,
    canonical_symbol: str,
    import_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Authenticate stored Quotex candles across the 4 strict Stage 09 authenticity tiers.

    Tiers:
    - `VERIFIED_SOURCE`: Independent authorized provider / cryptographic proof only.
    - `USER_ATTESTED`: Explicitly attested user export passing audit + anti-fixture checks
      (never promoted to `VERIFIED_SOURCE` merely by passing validation).
    - `UNKNOWN_PROVENANCE`: Unattested files, legacy unverified entries, incomplete audits.
    - `TEST_FIXTURE`: Sandbox paths, fixture filenames, or synthetic price patterns.
    """
    if not candles:
        return {
            "provenance_tier": "UNKNOWN_PROVENANCE",
            "authenticity_tier": "UNKNOWN_PROVENANCE",
            "is_genuine_market_data": False,
            "is_independently_verified": False,
            "is_user_attested": False,
            "provenance_detail": "No candles present.",
            "filenames": [],
        }

    hist_by_id = {
        str(r.get("import_id")): r
        for r in (import_history or [])
        if isinstance(r, dict) and r.get("import_id")
    }
    prov_ids = list(dict.fromkeys(str(getattr(c, "provenance_id", "") or "") for c in candles))
    src_provs = list(dict.fromkeys(str(getattr(c, "source_provider", "") or "") for c in candles))

    filenames: list[str] = []
    synthetic_reasons: list[str] = []
    unmatched_ids: list[str] = []
    user_attested_seen = False
    verified_source_seen = False
    missing_provider_evidence: list[str] = []

    for sp in src_provs:
        spl = sp.lower()
        if any(m in spl for m in ("synthetic", "mock", "test_fixture")):
            synthetic_reasons.append(f"source_provider={sp}")

    for pid in prov_ids:
        rec = hist_by_id.get(pid)
        if rec is None:
            unmatched_ids.append(pid or "<empty>")
            continue
        fn = str(rec.get("filename", "") or "")
        src_path = str(rec.get("source_path", "") or "")
        src_origin = str(rec.get("source_origin", "") or "").strip().upper()
        src_evidence = str(rec.get("source_evidence", "") or "").strip()
        file_sha = str(rec.get("file_sha256", "") or "").strip()
        imp_ts = str(rec.get("timestamp_utc", "") or "").strip()
        if fn:
            filenames.append(fn)
        fn_low = fn.lower()
        path_low = src_path.replace("/", "\\").lower()
        if any(m in fn_low for m in _TEST_FILENAME_MARKERS):
            synthetic_reasons.append(f"filename={fn}")
        if src_origin in _NON_GENUINE_ORIGINS or any(k in src_origin.lower() for k in ("synthetic", "mock", "fixture", "sandbox")):
            synthetic_reasons.append(f"source_origin={src_origin}")
        elif path_low and any(m in path_low for m in _SANDBOX_PATH_MARKERS):
            synthetic_reasons.append(f"sandbox_source_path={src_path}")
        elif src_origin in _UNVERIFIED_LOCAL_ORIGINS or src_origin == "USER_EXPORT_FILE":
            # Path-based classification alone never establishes genuine Quotex authenticity
            unmatched_ids.append(f"{pid}:{src_origin or 'UNVERIFIED_ORIGIN'}_NEEDS_ATTESTATION")
        elif src_origin not in _VERIFIED_ORIGINS:
            unmatched_ids.append(f"{pid}:{src_origin}")
        elif not file_sha or not imp_ts:
            unmatched_ids.append(f"{pid}:INCOMPLETE_AUDIT_RECORD")
        elif src_origin in _INDEPENDENT_VERIFIED_ORIGINS:
            # Independent verification requires provider signature / cryptographic evidence (never just a filename or validation pass)
            if src_evidence and ("AUTHORIZED" in src_evidence.upper() or "SIG:" in src_evidence.upper() or "PROVIDER:" in src_evidence.upper()):
                verified_source_seen = True
            else:
                missing_provider_evidence.append(f"{pid}:MISSING_INDEPENDENT_EVIDENCE")
        else:
            user_attested_seen = True

    # Multi-bar content & structural authenticity guard (cannot be bypassed by path/checkbox)
    closes = [float(c.close) for c in candles]
    sym_u = str(canonical_symbol or "").upper()
    if sym_u == "QUOTEX:BTCUSD_QX" and max(closes) < 500.0:
        synthetic_reasons.append(f"unrealistic_btc_fixture_price={max(closes)}")
    elif sym_u == "QUOTEX:ETHUSD_QX" and max(closes) < 50.0:
        synthetic_reasons.append(f"unrealistic_eth_fixture_price={max(closes)}")
    if len(closes) >= 15 and (max(closes) - min(closes)) <= 1e-12:
        synthetic_reasons.append("zero_variance_flat_fixture")
    elif len(closes) >= 20:
        diffs = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        mean_d = sum(diffs) / len(diffs)
        var_d = sum((d - mean_d) ** 2 for d in diffs) / len(diffs)
        std_d = math.sqrt(max(0.0, var_d))
        zero_wick_bars = sum(
            1 for c in candles
            if abs(float(c.high) - max(float(c.open), float(c.close))) <= 1e-12
            and abs(min(float(c.open), float(c.close)) - float(c.low)) <= 1e-12
        )
        if abs(mean_d) > 0.0 and std_d <= 1e-10 and (zero_wick_bars / len(candles)) >= 0.90:
            synthetic_reasons.append("synthetic_linear_zero_wick_sequence")

    if synthetic_reasons:
        return {
            "provenance_tier": "TEST_FIXTURE",
            "authenticity_tier": "TEST_FIXTURE",
            "is_genuine_market_data": False,
            "is_independently_verified": False,
            "is_user_attested": False,
            "provenance_detail": f"Test/synthetic fixture ({', '.join(dict.fromkeys(synthetic_reasons))})",
            "filenames": filenames,
        }

    if unmatched_ids or missing_provider_evidence:
        detail_parts = unmatched_ids[:3] + missing_provider_evidence[:2]
        return {
            "provenance_tier": "UNKNOWN_PROVENANCE",
            "authenticity_tier": "UNKNOWN_PROVENANCE",
            "is_genuine_market_data": False,
            "is_independently_verified": False,
            "is_user_attested": False,
            "provenance_detail": f"Unverified/unattested provenance ({', '.join(detail_parts)}).",
            "filenames": filenames,
        }

    if verified_source_seen and not user_attested_seen:
        return {
            "provenance_tier": "VERIFIED_SOURCE",
            "authenticity_tier": "VERIFIED_SOURCE",
            "is_genuine_market_data": True,
            "is_independently_verified": True,
            "is_user_attested": False,
            "provenance_detail": f"Independently verified provider source ({', '.join(filenames[:3])})",
            "filenames": filenames,
        }

    return {
        "provenance_tier": "USER_ATTESTED",
        "authenticity_tier": "USER_ATTESTED",
        "is_genuine_market_data": True,
        "is_independently_verified": False,
        "is_user_attested": True,
        "provenance_detail": f"User-attested export ({', '.join(filenames[:3])}; not independently verified)",
        "filenames": filenames,
    }


def build_provenance_labels(
    *,
    source_class: str,
    freshness_state: str,
    source_detail: str = "",
) -> dict[str, Any]:
    """Validate and construct canonical Section 10 provenance tags."""
    sc = str(source_class or "").strip().upper()
    fs = str(freshness_state or "").strip().upper()
    if sc not in QUOTEX_SOURCE_CLASSES:
        raise ValueError(f"Invalid Quotex source_class '{source_class}'. Allowed: {sorted(QUOTEX_SOURCE_CLASSES)}")
    if fs not in QUOTEX_FRESHNESS_STATES:
        raise ValueError(f"Invalid Quotex freshness_state '{freshness_state}'. Allowed: {sorted(QUOTEX_FRESHNESS_STATES)}")

    # Hard truth rule: USER_IMPORTED historical exports or non-official providers can NEVER claim LIVE_VERIFIED Quotex quotes
    is_live_verified = sc == "QUOTEX_OFFICIAL" and fs == "LIVE"
    label = f"{sc} / {fs}" + (f" ({source_detail})" if source_detail else "")
    return {
        "source_class": sc,
        "freshness_state": fs,
        "is_live_verified": is_live_verified,
        "provenance_label": label,
    }


def validate_quotex_candles(
    candles: list[QuotexCandle],
    *,
    canonical_symbol: str,
    timeframe: str,
    source_class: str = "USER_IMPORTED",
    freshness_state: str = "HISTORICAL",
    min_required_bars: int = 30,
    stale_after_seconds: float | None = None,
    reference_now_utc: datetime | None = None,
    provenance_info: dict[str, Any] | None = None,
    storage_dir: Path | str | None = None,
) -> QuotexDataQualityReport:
    """Validate candle invariants, sequence monotonicity, gaps, volume truth, and staleness."""
    tf_clean = str(timeframe or "5m").strip().lower()
    exp_sec = _TIMEFRAME_SECONDS.get(tf_clean, 300)
    warnings: list[str] = []
    errors: list[str] = []

    prov = build_provenance_labels(
        source_class=source_class,
        freshness_state=freshness_state,
    )

    if not candles:
        return QuotexDataQualityReport(
            canonical_symbol=canonical_symbol,
            timeframe=tf_clean,
            source_class=prov["source_class"],
            freshness_state="UNAVAILABLE",
            data_quality="INSUFFICIENT",
            is_valid=False,
            is_live_verified=False,
            is_stale=True,
            candle_count=0,
            valid_ohlcv_count=0,
            duplicate_count=0,
            out_of_order_count=0,
            gap_count=0,
            has_genuine_volume=False,
            timezone_normalized="UTC",
            min_timestamp_utc="",
            max_timestamp_utc="",
            age_seconds=None,
            provenance_summary=f"{prov['source_class']} / UNAVAILABLE",
            warnings=[],
            errors=[f"No candles available for {canonical_symbol} [{tf_clean}]."],
        )

    valid_candles: list[QuotexCandle] = []
    for idx, c in enumerate(candles):
        ok, reason = c.verify_ohlc_invariants()
        if not ok:
            errors.append(f"Bar {idx}: {reason}")
            continue
        if not all(math.isfinite(x) for x in (c.open, c.high, c.low, c.close, c.volume)):
            errors.append(f"Bar {idx}: Non-finite OHLCV values.")
            continue
        if c.data_status == QuotexDataStatus.INVALID:
            errors.append(f"Bar {idx}: Marked INVALID.")
            continue
        valid_candles.append(c)

    if not valid_candles:
        return QuotexDataQualityReport(
            canonical_symbol=canonical_symbol,
            timeframe=tf_clean,
            source_class=prov["source_class"],
            freshness_state="UNAVAILABLE",
            data_quality="INVALID",
            is_valid=False,
            is_live_verified=False,
            is_stale=True,
            candle_count=len(candles),
            valid_ohlcv_count=0,
            duplicate_count=0,
            out_of_order_count=0,
            gap_count=0,
            has_genuine_volume=False,
            timezone_normalized="UTC",
            min_timestamp_utc="",
            max_timestamp_utc="",
            age_seconds=None,
            provenance_summary=f"{prov['source_class']} / INVALID",
            warnings=warnings,
            errors=errors[:25],
        )

    seq = QuotexNormalizer.validate_series_sequence(valid_candles, expected_interval_seconds=exp_sec)
    sorted_valid = sorted(valid_candles, key=lambda c: c.timestamp_utc)
    min_ts = sorted_valid[0].timestamp_utc
    max_ts = sorted_valid[-1].timestamp_utc
    has_vol = any(float(c.volume) > 0.0 for c in sorted_valid)

    now_utc = (reference_now_utc or datetime.now(UTC)).astimezone(UTC)
    age_sec = max(0.0, (now_utc - max_ts).total_seconds())
    is_stale = False
    eff_freshness = prov["freshness_state"]
    if stale_after_seconds is not None and stale_after_seconds > 0.0 and age_sec > stale_after_seconds:
        is_stale = True
        if eff_freshness in ("LIVE", "DELAYED"):
            eff_freshness = "STALE"
        warnings.append(
            f"Latest bar age ({age_sec:.0f}s) exceeds threshold ({stale_after_seconds:.0f}s)."
        )

    if seq["duplicate_count"] > 0:
        warnings.append(f"Detected {seq['duplicate_count']} duplicate timestamp(s).")
    if seq["out_of_order_count"] > 0:
        warnings.append(f"Detected {seq['out_of_order_count']} out-of-order candle(s) prior to sort.")
    if seq["gap_count"] > 0:
        warnings.append(f"Detected {seq['gap_count']} interval gap(s) exceeding 1.5x {tf_clean}.")
    if not has_vol:
        warnings.append("Genuine volume not supplied in import (volume=0 kept honestly without fabrication).")

    is_enough = len(sorted_valid) >= min_required_bars
    if not is_enough:
        warnings.append(f"Insufficient bars ({len(sorted_valid)} < {min_required_bars} required).")

    if errors and len(valid_candles) == 0:
        dq = "INVALID"
    elif not is_enough:
        dq = "INSUFFICIENT"
    elif is_stale and eff_freshness == "STALE":
        dq = "STALE"
    elif errors or seq["gap_count"] > 0 or seq["duplicate_count"] > 0:
        dq = "GOOD_WITH_GAPS"
    else:
        dq = "PRISTINE_HISTORICAL" if eff_freshness == "HISTORICAL" else "VERIFIED"

    is_valid = len(sorted_valid) > 0 and dq != "INVALID"
    p_info = provenance_info or {}
    p_tier = str(p_info.get("authenticity_tier") or p_info.get("provenance_tier") or "UNKNOWN_PROVENANCE")
    is_gen = bool(p_info.get("is_genuine_market_data", False))
    is_indep = bool(p_info.get("is_independently_verified", False))
    is_user_att = bool(p_info.get("is_user_attested", False))
    p_det = str(p_info.get("provenance_detail", ""))

    # Run Stage 09 structural/quality audit without deleting records
    from intelligence.quotex.quotex_data_quality import QuotexDataQualityEngine

    otc_track = "OTC" if ("_OTC" in str(canonical_symbol).upper() or "_QX" in str(canonical_symbol).upper()) else "NON_OTC"
    q_audit = QuotexDataQualityEngine(storage_dir=storage_dir).assess_candles(
        sorted_valid,
        canonical_symbol=canonical_symbol,
        timeframe=tf_clean,
        otc_classification=otc_track,
        duplicate_count=int(seq["duplicate_count"]),
        out_of_order_count=int(seq["out_of_order_count"]),
        persist_quarantine=False,
    )
    return QuotexDataQualityReport(
        canonical_symbol=canonical_symbol,
        timeframe=tf_clean,
        source_class=prov["source_class"],
        freshness_state=eff_freshness,
        data_quality=dq,
        is_valid=is_valid,
        is_live_verified=bool(prov["is_live_verified"]) and not is_stale,
        is_stale=is_stale,
        candle_count=len(candles),
        valid_ohlcv_count=len(sorted_valid),
        duplicate_count=int(seq["duplicate_count"]),
        out_of_order_count=int(seq["out_of_order_count"]),
        gap_count=int(seq["gap_count"]),
        has_genuine_volume=has_vol,
        timezone_normalized="UTC",
        min_timestamp_utc=min_ts.isoformat(),
        max_timestamp_utc=max_ts.isoformat(),
        age_seconds=round(age_sec, 1),
        provenance_summary=f"{prov['source_class']} / {eff_freshness} / {dq} [{p_tier}]",
        provenance_tier=p_tier,
        authenticity_tier=p_tier,
        is_genuine_market_data=is_gen,
        is_independently_verified=is_indep,
        is_user_attested=is_user_att,
        provenance_detail=p_det,
        quality_score=float(q_audit["quality_score"]),
        missing_data_pct=float(q_audit["missing_data_pct"]),
        quarantined_count=int(q_audit["quarantined_count"]),
        quality_findings=list(q_audit["findings"]),
        warnings=warnings,
        errors=errors[:25],
    )
