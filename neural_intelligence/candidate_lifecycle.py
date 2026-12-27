"""Governed Neural Intelligence Candidate Lifecycle (Stage 33).

Connects the existing 10-module `neural_intelligence` stack into a fail-closed,
hash-verified, non-promoting candidate lifecycle:
- Strictly reuses existing contracts, data-pipeline isolation, leakage/sufficiency
  audits, prediction/uncertainty/abstention math, and NeuralModelRegistry.
- Zero duplicate neural inference or training engines.
- Never enables ENABLE_NEURAL_SHADOW or ENABLE_MODEL_AUTO_PROMOTION.
- Never writes to production models_store/, data/, or logs/.
- Never fabricates observations or reports PROMOTED_PRODUCTION while
  ENABLE_MODEL_AUTO_PROMOTION is False.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.config import settings
from core.storage_paths import (
    get_storage_root,
    resolve_default_research_root,
)
from neural_intelligence.contracts import (
    CLASS_MAPPING_V2_NEURAL,
    FEATURES_V2_CORE_NAMES,
    FEATURE_SCHEMA_V2_VERSION,
    validate_v2_feature_dataframe,
)
from neural_intelligence.data_pipeline import (
    QUARANTINED_MARKETS,
    assert_research_path_isolated,
)
from neural_intelligence.features_v2 import FeaturePipelineV2
from neural_intelligence.inference_numpy import apply_linear_calibrator
from neural_intelligence.leakage_and_splits import (
    ChronologicalPurgedSplitterV2,
    audit_dataset_sufficiency,
    build_cost_adjusted_targets_v2,
)
from neural_intelligence.prediction_contract import (
    DirectionalProbabilities,
    evaluate_abstention_gate,
    jensen_shannon_divergence_normalized,
    shannon_entropy_normalized,
)
from neural_intelligence.registry import NeuralModelRegistry

CANDIDATE_STATUS_ELIGIBLE = "EXPERIMENTAL_SHADOW_ELIGIBLE"
CANDIDATE_STATUS_REJECTED_NEG_EDGE = "REJECTED_NEGATIVE_EDGE"
CANDIDATE_STATUS_REJECTED_SCHEMA = "REJECTED_SCHEMA_MISMATCH"
CANDIDATE_STATUS_REJECTED_INSUFFICIENT = "REJECTED_INSUFFICIENT_DATA"
CANDIDATE_STATUS_RETIRED = "RETIRED"

FEATURE_PROVENANCE_CONTRACT_VERSION = "FEAT-PROV-v1.0"
_REFERENCE_CANDIDATE_ID = "s34_ni_crypto_resmlp_1h_v1_0_0"
_REFERENCE_CANDIDATE_NOTE = (
    "s34_ni_crypto_resmlp_1h_v1_0_0 is reference_only (15 actionable observations "
    "/ n_eff=25.0 insufficient for production promotion)."
)

FORBIDDEN_AUTO_PROMOTION_STATUS = "PROMOTED_PRODUCTION"

_CANDIDATES_DIRNAME = "candidates"
_RECORD_FILENAME = "candidate_record.json"
_MANIFEST_FILENAME = "artifact_manifest.json"
_POINTER_FILENAME = "active_shadow_pointer.json"
_FEEDBACK_FILENAME = "outcome_feedback.jsonl"
_ROLLBACK_AUDIT_FILENAME = "rollback_audit.jsonl"
_LIFECYCLE_AUDIT_FILENAME = "lifecycle_audit.jsonl"
_RETIRED_MAP_FILENAME = "retired_candidates.json"

_SYNTHETIC_MARKERS = frozenset(
    {
        "SYNTHETIC",
        "TEST",
        "MOCK",
        "FAKE",
        "DUMMY",
        "SIMULATED_TEST",
        "UNIT_TEST",
        "FIXTURE",
        "DEMO",
        "FABRICATED",
        "PLACEHOLDER",
    }
)
_UNRESOLVED_STATUSES = frozenset(
    {
        "",
        "PENDING",
        "OPEN",
        "UNRESOLVED",
        "EXPIRED_UNRESOLVED",
        "CANCELLED",
        "CANCELED",
        "INVALID",
        "ERROR",
        "QUARANTINED",
        "UNKNOWN",
    }
)
_RESOLVED_OK_STATUSES = frozenset(
    {
        "RESOLVED",
        "CLOSED",
        "COMPLETE",
        "COMPLETED",
        "FINAL",
        "FINALIZED",
        "SETTLED",
        "WIN",
        "LOSS",
        "BREAKEVEN",
        "HIT",
        "MISS",
        "CORRECT",
        "INCORRECT",
        "OK",
    }
)
_DEFAULT_ROUND_TRIP_COST_BPS = 12.0
_DEFAULT_ABSTENTION_MAX_DISAGREEMENT = 0.12
_DEFAULT_MIN_DIR_PROB = 0.45
_DEFAULT_MIN_MARGIN = 0.10


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_record_sha256(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    return _sha256_bytes(_canonical_json_bytes(body))


def _validate_identifier(val: str, label: str) -> str:
    s = str(val).strip()
    if not s or ".." in s or "/" in s or "\\" in s or ":" in s or any(ord(c) < 32 for c in s):
        raise ValueError(f"Unsafe or invalid {label}: '{val}'")
    return s


def _resolve_lifecycle_dir(lifecycle_dir: Path | str | None = None, *, for_write: bool) -> Path:
    """Resolve lifecycle directory honoring explicit override, research root, and JARVIS_STORAGE_ROOT.

    Precedence when `lifecycle_dir` is None:
    1. `JARVIS_NEURAL_RESEARCH_ROOT` env var -> `resolve_default_research_root() / "neural_candidates"`
    2. `JARVIS_STORAGE_ROOT` env var -> `<storage_root>/research/neural_candidates` (keeps isolated runs clean)
    3. Default -> `resolve_default_research_root() / "neural_candidates"`
    """
    if lifecycle_dir is not None:
        target = Path(lifecycle_dir)
    elif os.environ.get("JARVIS_NEURAL_RESEARCH_ROOT", "").strip():
        target = resolve_default_research_root() / "neural_candidates"
    else:
        storage_root = get_storage_root()
        if storage_root is not None:
            target = storage_root / "research" / "neural_candidates"
        else:
            target = resolve_default_research_root() / "neural_candidates"

    if for_write:
        target = assert_research_path_isolated(target)
    return target


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    assert_research_path_isolated(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp_path, path)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    assert_research_path_isolated(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def _read_jsonl_safe(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line_s = line.strip()
            if not line_s:
                continue
            obj = json.loads(line_s)
            if isinstance(obj, dict):
                rows.append(obj)
    except Exception:
        return rows
    return rows


def _parse_utc_timestamp(raw: Any) -> pd.Timestamp | None:
    if raw is None or (isinstance(raw, float) and not math.isfinite(raw)):
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        ts = pd.Timestamp(s)
    except Exception:
        return None
    if pd.isna(ts):
        return None
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def _extract_record_timestamp(row: dict[str, Any]) -> pd.Timestamp | None:
    for key in (
        "entry_timestamp_utc",
        "prediction_timestamp_utc",
        "timestamp",
        "resolved_at_utc",
        "realized_exit_timestamp_utc",
        "closed_at_utc",
    ):
        if key in row and row[key] is not None:
            ts = _parse_utc_timestamp(row[key])
            if ts is not None:
                return ts
    nc = row.get("neural_contract")
    if isinstance(nc, dict):
        ts = _parse_utc_timestamp(nc.get("prediction_timestamp_utc"))
        if ts is not None:
            return ts
    pt = row.get("prediction_time")
    if isinstance(pt, dict):
        ts = _parse_utc_timestamp(pt.get("timestamp_utc") or pt.get("entry_timestamp_utc"))
        if ts is not None:
            return ts
    return None


def _extract_schema_version(row: dict[str, Any]) -> str | None:
    for key in ("feature_schema_version", "schema_version"):
        val = row.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    prov = row.get("data_provenance")
    if isinstance(prov, dict):
        for key in ("feature_schema_version", "feature_schema", "schema_version"):
            val = prov.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
    nc = row.get("neural_contract")
    if isinstance(nc, dict):
        val = nc.get("feature_schema_version")
        if val is not None and str(val).strip():
            return str(val).strip()
        nc_prov = nc.get("data_provenance")
        if isinstance(nc_prov, dict):
            for key in ("feature_schema_version", "feature_schema", "schema_version"):
                val = nc_prov.get(key)
                if val is not None and str(val).strip():
                    return str(val).strip()
    return None


def _is_synthetic_row(row: dict[str, Any]) -> bool:
    for bool_key in ("is_synthetic", "synthetic", "is_test", "test_mode", "mock"):
        if row.get(bool_key) is True:
            return True

    text_candidates: list[str] = []
    for key in ("source", "provenance", "data_source", "environment", "origin", "data_status"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            text_candidates.append(val.strip().upper())
        elif isinstance(val, dict):
            for sub_k in ("source", "data_status", "origin", "environment"):
                sub_v = val.get(sub_k)
                if isinstance(sub_v, str) and sub_v.strip():
                    text_candidates.append(sub_v.strip().upper())
    nc = row.get("neural_contract")
    if isinstance(nc, dict):
        nc_prov = nc.get("data_provenance")
        if isinstance(nc_prov, dict):
            for sub_k in ("source", "data_status", "origin", "environment"):
                sub_v = nc_prov.get(sub_k)
                if isinstance(sub_v, str) and sub_v.strip():
                    text_candidates.append(sub_v.strip().upper())
            if nc_prov.get("is_synthetic") is True or nc_prov.get("is_test") is True:
                return True

    tags = row.get("tags")
    if isinstance(tags, (list, tuple, set)):
        text_candidates.extend(str(t).strip().upper() for t in tags if str(t).strip())

    for token in text_candidates:
        if token in _SYNTHETIC_MARKERS:
            return True
        if any(marker in token for marker in ("SYNTHETIC", "UNIT_TEST", "MOCK_DATA", "FIXTURE", "FABRICATED")):
            return True
    return False


def _is_quarantined_row(row: dict[str, Any]) -> bool:
    mkt = str(row.get("market") or row.get("data_class") or "").strip().upper()
    sym = str(row.get("symbol") or row.get("instrument") or row.get("canonical_symbol") or "").strip().upper()
    if not sym and isinstance(row.get("prediction_time"), dict):
        sym = str(row["prediction_time"].get("symbol") or "").strip().upper()
    if mkt in QUARANTINED_MARKETS or "QUOTEX" in mkt:
        return True
    if sym.startswith("QUOTEX:") or "_OTC" in sym or sym.endswith("_QX"):
        return True
    return False


def _parse_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except Exception:
        return None
    return f if math.isfinite(f) else None


def _extract_outcome_metrics(row: dict[str, Any]) -> tuple[float | None, bool]:
    """Return `(return_bps, already_net)` for a resolved row, or `(None, False)` if absent."""
    for key in ("realized_return_bps_net", "net_return_bps", "realized_net_bps"):
        v = _parse_finite_float(row.get(key))
        if v is not None:
            return v, True
    for key in ("realized_return_net", "fwd_return_net"):
        v = _parse_finite_float(row.get(key))
        if v is not None:
            return v * 10000.0, True
    for key in ("realized_return_bps_gross", "gross_return_bps", "realized_return_bps", "return_bps"):
        v = _parse_finite_float(row.get(key))
        if v is not None:
            return v, False
    for key in ("realized_return_gross", "fwd_return_gross", "realized_return"):
        v = _parse_finite_float(row.get(key))
        if v is not None:
            return v * 10000.0, False
    ro = row.get("realized_outcome")
    if isinstance(ro, dict):
        v_net = _parse_finite_float(ro.get("actual_net_bps"))
        if v_net is not None:
            return v_net, True
        v_gross = _parse_finite_float(ro.get("actual_gross_bps"))
        if v_gross is not None:
            return v_gross, False
    return None, False


def _extract_true_class(row: dict[str, Any], return_bps: float | None, neutral_band_bps: float) -> int | None:
    tc = row.get("true_class")
    if tc is None:
        tc = row.get("target_class")
    if tc is not None and not isinstance(tc, bool):
        try:
            tc_int = int(tc)
            if tc_int in (0, 1, 2):
                return tc_int
        except Exception:
            pass
    if return_bps is not None:
        if return_bps >= neutral_band_bps:
            return 2
        if return_bps <= -neutral_band_bps:
            return 0
        return 1
    return None


def _is_resolved_row(row: dict[str, Any]) -> bool:
    for bool_key in ("resolved", "is_resolved"):
        if bool_key in row and row[bool_key] is False:
            return False
    ro = row.get("realized_outcome")
    if isinstance(ro, dict) and ro.get("resolved") is False:
        return False

    for status_key in ("resolution_status", "outcome_status", "status"):
        if status_key in row and row[status_key] is not None:
            st = str(row[status_key]).strip().upper()
            if st in _UNRESOLVED_STATUSES:
                return False
            if st not in _RESOLVED_OK_STATUSES and status_key in ("resolution_status", "outcome_status"):
                return False

    ret_bps, _ = _extract_outcome_metrics(row)
    tc = row.get("true_class") if row.get("true_class") is not None else row.get("target_class")
    has_tc = False
    if tc is not None and not isinstance(tc, bool):
        try:
            has_tc = int(tc) in (0, 1, 2)
        except Exception:
            has_tc = False

    if ret_bps is None and not has_tc:
        return False
    return True


def _dedup_key(row: dict[str, Any], ts: pd.Timestamp) -> str:
    for key in ("prediction_id", "outcome_id", "record_id", "record_key", "event_id", "id"):
        val = row.get(key)
        if val is not None and str(val).strip():
            return f"id:{str(val).strip()}"
    sym = str(row.get("symbol") or row.get("instrument") or row.get("canonical_symbol") or "").strip().upper()
    tf = str(row.get("timeframe", "")).strip().lower()
    exit_ts = str(row.get("realized_exit_timestamp_utc") or row.get("resolved_at_utc") or "").strip()
    return f"tuple:{sym}|{tf}|{ts.isoformat()}|{exit_ts}"


def _canonical_feature_vector_payload(
    feature_values: dict[str, Any],
    feature_names: list[str] | tuple[str, ...],
) -> tuple[dict[str, float], str]:
    """Normalize feature vector to finite sorted floats and compute deterministic SHA-256."""
    normalized: dict[str, float] = {}
    for name in sorted(str(n) for n in feature_names):
        if name not in feature_values:
            raise ValueError(f"Missing feature value for '{name}'.")
        val = feature_values[name]
        if isinstance(val, bool) or val is None:
            raise ValueError(f"Invalid non-numeric value for feature '{name}'.")
        try:
            fval = float(val)
        except Exception as exc:
            raise ValueError(f"Non-numeric value for feature '{name}': {val!r}") from exc
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite value (NaN/Inf) for feature '{name}'.")
        # Round to 10 decimal places for cross-platform JSON hash stability
        normalized[name] = float(f"{fval:.10f}")
    digest = _sha256_bytes(_canonical_json_bytes(normalized))
    return normalized, digest


def build_feature_provenance_record(
    *,
    unit_id: str,
    symbol: str,
    timeframe: str,
    horizon_minutes: int,
    feature_timestamp_utc: str | datetime | pd.Timestamp,
    observation_timestamp_utc: str | datetime | pd.Timestamp,
    provenance: str,
    feature_values: dict[str, Any],
    feature_names: list[str] | tuple[str, ...] | None = None,
    feature_schema_version: str = FEATURE_SCHEMA_V2_VERSION,
    vector_store_ref: str | None = None,
) -> dict[str, Any]:
    """Build deterministic, point-in-time verified feature-provenance contract (`FEAT-PROV-v1.0`).

    Fails closed on:
    - Schema mismatch (`!= FEATURES-v2.0.0`)
    - Future-timestamp leakage (`feature_timestamp_utc > observation_timestamp_utc`)
    - Missing required `FEATURES_V2_CORE_NAMES`
    - NaN / Inf / non-numeric feature values
    """
    schema_ver = str(feature_schema_version).strip()
    if schema_ver != FEATURE_SCHEMA_V2_VERSION:
        raise ValueError(
            f"Incompatible feature schema version '{schema_ver}'; expected '{FEATURE_SCHEMA_V2_VERSION}'."
        )
    if not isinstance(feature_values, dict) or not feature_values:
        raise ValueError("feature_values must be a non-empty dict.")

    feat_ts = _parse_utc_timestamp(feature_timestamp_utc)
    obs_ts = _parse_utc_timestamp(observation_timestamp_utc)
    if feat_ts is None or obs_ts is None:
        raise ValueError("feature_timestamp_utc and observation_timestamp_utc must be valid timestamps.")
    if feat_ts > obs_ts:
        raise ValueError(
            f"POINT-IN-TIME LEAKAGE REJECTED: feature_timestamp_utc ({feat_ts.isoformat()}) "
            f"> observation_timestamp_utc ({obs_ts.isoformat()})."
        )

    unit_clean = str(unit_id).strip()
    sym_clean = str(symbol).strip().upper()
    tf_clean = str(timeframe).strip().lower()
    prov_clean = str(provenance).strip()
    if not unit_clean or not sym_clean or not tf_clean or not prov_clean:
        raise ValueError("unit_id, symbol, timeframe, and provenance must be non-empty.")
    horizon_i = int(horizon_minutes)
    if horizon_i <= 0:
        raise ValueError(f"horizon_minutes must be > 0, got {horizon_minutes}.")

    names_list = list(feature_names) if feature_names is not None else sorted(str(k) for k in feature_values.keys())
    missing_core = [c for c in FEATURES_V2_CORE_NAMES if c not in names_list or c not in feature_values]
    if missing_core:
        raise ValueError(
            f"Missing required {FEATURE_SCHEMA_V2_VERSION} core feature(s): {missing_core}"
        )

    norm_vec, vec_sha256 = _canonical_feature_vector_payload(feature_values, names_list)
    vrep = validate_v2_feature_dataframe(
        pd.DataFrame([norm_vec]),
        required_features=FEATURES_V2_CORE_NAMES,
        optional_features=(),
        strict=False,
        schema_version=schema_ver,
    )
    if not vrep.valid:
        raise ValueError(f"Feature validation failed for {FEATURE_SCHEMA_V2_VERSION}: {'; '.join(vrep.reasons)}")

    id_seed = f"{FEATURE_PROVENANCE_CONTRACT_VERSION}|{unit_clean}|{sym_clean}|{tf_clean}|{feat_ts.isoformat()}|{vec_sha256}"
    vector_id = f"fv_{_sha256_bytes(id_seed.encode('utf-8'))[:20]}"

    record: dict[str, Any] = {
        "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
        "feature_schema_version": schema_ver,
        "feature_vector_id": vector_id,
        "feature_vector_sha256": vec_sha256,
        "unit_id": unit_clean,
        "symbol": sym_clean,
        "timeframe": tf_clean,
        "horizon_minutes": horizon_i,
        "feature_timestamp_utc": feat_ts.isoformat(),
        "observation_timestamp_utc": obs_ts.isoformat(),
        "provenance": prov_clean,
        "feature_names": sorted(str(n) for n in names_list),
        "feature_count": len(names_list),
        "vector_store_ref": str(vector_store_ref) if vector_store_ref else None,
    }
    return record


def validate_feature_provenance_record(
    record: dict[str, Any],
    *,
    vector_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a feature-provenance contract record (schema, point-in-time ordering, optional vector hash)."""
    if not isinstance(record, dict):
        return {
            "ok": False,
            "reason": "Feature provenance record must be a dict.",
            "schema_compatible": False,
            "point_in_time_ok": False,
            "hash_ok": False,
            "feature_schema_version": None,
        }

    schema_ver = str(record.get("feature_schema_version") or "").strip() or None
    contract_ver = str(record.get("feature_contract_version") or "").strip()
    schema_ok = schema_ver == FEATURE_SCHEMA_V2_VERSION and contract_ver in (
        FEATURE_PROVENANCE_CONTRACT_VERSION,
        "",
    )
    if not schema_ok:
        return {
            "ok": False,
            "reason": (
                f"Incompatible schema/contract: schema='{schema_ver}' (expected '{FEATURE_SCHEMA_V2_VERSION}'), "
                f"contract='{contract_ver}' (expected '{FEATURE_PROVENANCE_CONTRACT_VERSION}')."
            ),
            "schema_compatible": False,
            "point_in_time_ok": False,
            "hash_ok": False,
            "feature_schema_version": schema_ver,
        }

    feat_ts = _parse_utc_timestamp(record.get("feature_timestamp_utc"))
    obs_ts = _parse_utc_timestamp(record.get("observation_timestamp_utc"))
    if feat_ts is None or obs_ts is None:
        return {
            "ok": False,
            "reason": "Missing or invalid feature_timestamp_utc / observation_timestamp_utc.",
            "schema_compatible": True,
            "point_in_time_ok": False,
            "hash_ok": False,
            "feature_schema_version": schema_ver,
        }
    if feat_ts > obs_ts:
        return {
            "ok": False,
            "reason": (
                f"POINT-IN-TIME LEAKAGE: feature_timestamp_utc ({feat_ts.isoformat()}) "
                f"> observation_timestamp_utc ({obs_ts.isoformat()})."
            ),
            "schema_compatible": True,
            "point_in_time_ok": False,
            "hash_ok": False,
            "feature_schema_version": schema_ver,
        }

    vec_id = str(record.get("feature_vector_id") or "").strip()
    expected_sha = str(record.get("feature_vector_sha256") or "").strip()
    feat_names = record.get("feature_names")
    if not vec_id or not expected_sha or not isinstance(feat_names, list) or not feat_names:
        return {
            "ok": False,
            "reason": "Missing feature_vector_id, feature_vector_sha256, or feature_names.",
            "schema_compatible": True,
            "point_in_time_ok": True,
            "hash_ok": False,
            "feature_schema_version": schema_ver,
        }

    missing_core = [c for c in FEATURES_V2_CORE_NAMES if c not in feat_names]
    if missing_core:
        return {
            "ok": False,
            "reason": f"Missing required core features in provenance record: {missing_core}",
            "schema_compatible": False,
            "point_in_time_ok": True,
            "hash_ok": False,
            "feature_schema_version": schema_ver,
        }

    hash_ok = True
    if vector_values is not None:
        try:
            norm_vec, actual_sha = _canonical_feature_vector_payload(vector_values, feat_names)
        except Exception as exc:
            return {
                "ok": False,
                "reason": f"Invalid feature vector values: {exc}",
                "schema_compatible": True,
                "point_in_time_ok": True,
                "hash_ok": False,
                "feature_schema_version": schema_ver,
            }
        vrep = validate_v2_feature_dataframe(
            pd.DataFrame([norm_vec]),
            required_features=FEATURES_V2_CORE_NAMES,
            optional_features=(),
            strict=False,
            schema_version=schema_ver,
        )
        if not vrep.valid:
            return {
                "ok": False,
                "reason": f"Feature vector failed V2 validation: {'; '.join(vrep.reasons)}",
                "schema_compatible": False,
                "point_in_time_ok": True,
                "hash_ok": False,
                "feature_schema_version": schema_ver,
            }
        if actual_sha != expected_sha:
            return {
                "ok": False,
                "reason": (
                    f"Feature vector SHA-256 mismatch (expected {expected_sha[:12]}, got {actual_sha[:12]})."
                ),
                "schema_compatible": True,
                "point_in_time_ok": True,
                "hash_ok": False,
                "feature_schema_version": schema_ver,
            }

    return {
        "ok": True,
        "reason": "VALID",
        "schema_compatible": True,
        "point_in_time_ok": True,
        "hash_ok": hash_ok,
        "feature_schema_version": schema_ver,
    }


def _extract_embedded_feature_provenance(row: dict[str, Any]) -> dict[str, Any] | None:
    fp = row.get("feature_provenance")
    if isinstance(fp, dict) and (
        fp.get("feature_vector_id")
        or fp.get("feature_vector_sha256")
        or fp.get("feature_contract_version")
    ):
        return fp
    if row.get("feature_vector_id") or row.get("feature_vector_sha256"):
        return {
            "feature_contract_version": row.get("feature_contract_version") or FEATURE_PROVENANCE_CONTRACT_VERSION,
            "feature_schema_version": _extract_schema_version(row),
            "feature_vector_id": row.get("feature_vector_id"),
            "feature_vector_sha256": row.get("feature_vector_sha256"),
            "feature_timestamp_utc": row.get("feature_timestamp_utc"),
            "observation_timestamp_utc": row.get("observation_timestamp_utc") or (
                _extract_record_timestamp(row).isoformat() if _extract_record_timestamp(row) is not None else None
            ),
            "feature_names": row.get("feature_names"),
            "vector_store_ref": row.get("vector_store_ref"),
        }
    return None


def _filter_and_order_resolved_records(
    raw_records: list[Any],
    *,
    expected_schema_version: str = FEATURE_SCHEMA_V2_VERSION,
    vector_lookup: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Validate, reject synthetic/quarantined/unresolved/schema-mismatched/leakage rows, deduplicate & sort."""
    accepted: list[tuple[pd.Timestamp, dict[str, Any]]] = []
    seen_keys: set[str] = set()
    counts = {
        "raw_rows_total": len(raw_records),
        "deduplicated_removed": 0,
        "rejected_synthetic": 0,
        "rejected_quarantined": 0,
        "rejected_unresolved": 0,
        "rejected_schema_mismatch": 0,
        "rejected_invalid": 0,
        "rejected_leakage": 0,
        "missing_schema_rows": 0,
        "legacy_unversioned_rows": 0,
        "v2_linked_rows": 0,
        "incompatible_schema_rows": 0,
        "malformed_rows": 0,
        "duplicate_rows": 0,
        "leakage_rejected_rows": 0,
        "unresolved_rows": 0,
        "synthetic_rows": 0,
        "quarantined_rows": 0,
    }
    schema_errors: list[str] = []
    prev_ts: pd.Timestamp | None = None
    input_was_chronological = True

    for item in raw_records:
        if not isinstance(item, dict):
            counts["rejected_invalid"] += 1
            counts["malformed_rows"] += 1
            continue
        if _is_synthetic_row(item):
            counts["rejected_synthetic"] += 1
            counts["synthetic_rows"] += 1
            continue
        if _is_quarantined_row(item):
            counts["rejected_quarantined"] += 1
            counts["quarantined_rows"] += 1
            continue
        if not _is_resolved_row(item):
            counts["rejected_unresolved"] += 1
            counts["unresolved_rows"] += 1
            continue

        ts = _extract_record_timestamp(item)
        if ts is None:
            counts["rejected_invalid"] += 1
            counts["malformed_rows"] += 1
            continue

        row_schema = _extract_schema_version(item)
        fp_rec = _extract_embedded_feature_provenance(item)
        if fp_rec is not None:
            vec_vals: dict[str, Any] | None = None
            if isinstance(item.get("feature_values"), dict):
                vec_vals = item["feature_values"]
            elif isinstance(item.get("features"), dict):
                vec_vals = item["features"]
            elif isinstance(fp_rec.get("feature_values"), dict):
                vec_vals = fp_rec["feature_values"]
            elif vector_lookup is not None and fp_rec.get("feature_vector_id"):
                vec_vals = vector_lookup(str(fp_rec["feature_vector_id"]))

            v_chk = validate_feature_provenance_record(fp_rec, vector_values=vec_vals)
            if not v_chk["ok"]:
                if not v_chk["point_in_time_ok"]:
                    counts["rejected_leakage"] += 1
                    counts["leakage_rejected_rows"] += 1
                elif not v_chk["schema_compatible"]:
                    counts["rejected_schema_mismatch"] += 1
                    counts["incompatible_schema_rows"] += 1
                else:
                    counts["rejected_invalid"] += 1
                    counts["malformed_rows"] += 1
                msg = f"Feature provenance rejected: {v_chk['reason']}"
                if msg not in schema_errors:
                    schema_errors.append(msg)
                continue
            counts["v2_linked_rows"] += 1
        elif row_schema is None:
            counts["missing_schema_rows"] += 1
            counts["legacy_unversioned_rows"] += 1
        elif row_schema != expected_schema_version:
            counts["rejected_schema_mismatch"] += 1
            counts["incompatible_schema_rows"] += 1
            msg = f"Row schema mismatch: got '{row_schema}', expected '{expected_schema_version}'"
            if msg not in schema_errors:
                schema_errors.append(msg)
            continue

        feat_dict = item.get("features")
        if fp_rec is None and isinstance(feat_dict, dict):
            feat_df = pd.DataFrame([feat_dict])
            vrep = validate_v2_feature_dataframe(
                feat_df,
                required_features=FEATURES_V2_CORE_NAMES,
                optional_features=(),
                strict=False,
                schema_version=row_schema or expected_schema_version,
            )
            if not vrep.valid:
                counts["rejected_schema_mismatch"] += 1
                counts["incompatible_schema_rows"] += 1
                msg = f"Row feature contract invalid: {'; '.join(vrep.reasons)}"
                if msg not in schema_errors:
                    schema_errors.append(msg)
                continue

        dkey = _dedup_key(item, ts)
        if dkey in seen_keys:
            counts["deduplicated_removed"] += 1
            counts["duplicate_rows"] += 1
            if fp_rec is not None:
                counts["v2_linked_rows"] = max(0, counts["v2_linked_rows"] - 1)
            continue
        seen_keys.add(dkey)

        if prev_ts is not None and ts < prev_ts:
            input_was_chronological = False
        prev_ts = ts

        row_copy = dict(item)
        row_copy["_normalized_timestamp_utc"] = ts.isoformat()
        row_copy["_dedup_key"] = dkey
        accepted.append((ts, row_copy))

    accepted.sort(key=lambda pair: (pair[0], pair[1]["_dedup_key"]))
    ordered_rows = [pair[1] for pair in accepted]
    return {
        "rows": ordered_rows,
        "counts": counts,
        "schema_errors": schema_errors,
        "input_was_chronological": input_was_chronological,
        "earliest_timestamp_utc": accepted[0][0].isoformat() if accepted else None,
        "latest_timestamp_utc": accepted[-1][0].isoformat() if accepted else None,
    }


def _load_records_from_path(path: Path) -> tuple[list[Any] | None, str | None]:
    if not path.exists():
        return None, f"Resolved outcomes file not found: '{path}'"
    try:
        suffix = path.suffix.lower()
        if suffix == ".jsonl":
            rows: list[Any] = []
            for line in path.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s:
                    rows.append(json.loads(s))
            return rows, None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            return payload, None
        if isinstance(payload, dict):
            for key in ("records", "outcomes", "rows", "data"):
                if isinstance(payload.get(key), list):
                    return payload[key], None
            return None, f"JSON file '{path}' does not contain a list of outcome records."
        return None, f"Unsupported JSON payload type in '{path}'."
    except Exception as exc:
        return None, f"Failed reading resolved outcomes '{path}': {exc}"


def _extract_row_probabilities(row: dict[str, Any]) -> np.ndarray | None:
    raw = row.get("directional_probabilities") or row.get("probabilities")
    if raw is None and isinstance(row.get("neural_contract"), dict):
        raw = row["neural_contract"].get("directional_probabilities")
    if isinstance(raw, dict):
        try:
            dp = DirectionalProbabilities(
                sell=float(raw["sell"]),
                neutral=float(raw["neutral"]),
                buy=float(raw["buy"]),
            )
            return dp.as_array()
        except Exception:
            return None
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        try:
            vals = np.asarray([float(raw[0]), float(raw[1]), float(raw[2])], dtype=float)
            if np.isfinite(vals).all() and np.all(vals >= 0.0) and abs(float(vals.sum()) - 1.0) <= 1e-3:
                return vals / float(vals.sum())
        except Exception:
            return None
    return None


def _extract_row_action(row: dict[str, Any], probs: np.ndarray | None) -> str:
    raw_action = row.get("neural_action") or row.get("action")
    if raw_action is None and isinstance(row.get("neural_contract"), dict):
        raw_action = row["neural_contract"].get("action")
    if raw_action is not None:
        a = str(raw_action).strip().upper()
        if a in ("BUY", "SELL", "HOLD", "ABSTAIN"):
            return a
        if a in ("NEUTRAL", "NO_TRADE", "NO-TRADE"):
            return "HOLD"
    if probs is not None:
        idx = int(np.argmax(probs))
        return {0: "SELL", 1: "HOLD", 2: "BUY"}[idx]
    return "ABSTAIN"


def _compute_oos_and_uncertainty_metrics(
    ordered_rows: list[dict[str, Any]],
    *,
    cost_bps: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute chronological OOS economic/predictive & uncertainty metrics reusing prediction_contract math."""
    probs_list: list[np.ndarray] = []
    entropies: list[float] = []
    disagreements: list[float] = []
    abstained_flags: list[bool] = []
    briers: list[float] = []
    log_losses: list[float] = []
    correct_flags: list[float] = []
    actionable_net_bps: list[float] = []
    all_rows_net_bps: list[float] = []
    neutral_band_bps = max(0.0, float(cost_bps))

    for row in ordered_rows:
        probs = _extract_row_probabilities(row)
        ret_bps, already_net = _extract_outcome_metrics(row)
        true_cls = _extract_true_class(row, ret_bps, neutral_band_bps)
        action = _extract_row_action(row, probs)

        # Disagreement: explicit value or JS divergence from ensemble member probabilities
        dis_val: float | None = None
        if "model_disagreement" in row:
            dis_val = _parse_finite_float(row.get("model_disagreement"))
        elif isinstance(row.get("neural_contract"), dict):
            dis_val = _parse_finite_float(row["neural_contract"].get("model_disagreement"))
        if dis_val is None and isinstance(row.get("member_probabilities"), list) and len(row["member_probabilities"]) >= 2:
            try:
                m_arr = np.asarray(row["member_probabilities"], dtype=float)
                if m_arr.ndim == 2 and m_arr.shape[1] == 3:
                    dis_val = float(jensen_shannon_divergence_normalized(m_arr[:, None, :])[0])
            except Exception:
                dis_val = None
        dis_clamped = float(np.clip(dis_val if dis_val is not None else 0.0, 0.0, 1.0))
        disagreements.append(dis_clamped)

        # Uncertainty & abstention gate (reuse neural_intelligence.prediction_contract helpers)
        explicit_abstained = row.get("abstained")
        if explicit_abstained is None and isinstance(row.get("neural_contract"), dict):
            explicit_abstained = row["neural_contract"].get("abstained")
        if probs is not None:
            probs_list.append(probs)
            ent = float(shannon_entropy_normalized(probs))
            entropies.append(ent)
            if explicit_abstained is None and action != "ABSTAIN":
                gate_actions, gate_reasons = evaluate_abstention_gate(
                    probas=probs[None, :],
                    disagreement=np.array([dis_clamped]),
                    max_disagreement=_DEFAULT_ABSTENTION_MAX_DISAGREEMENT,
                    min_dir_prob=_DEFAULT_MIN_DIR_PROB,
                    min_margin=_DEFAULT_MIN_MARGIN,
                )
                is_abs = bool(int(np.argmax(probs)) != 1 and gate_reasons[0])
                if is_abs:
                    action = "ABSTAIN"
                elif int(gate_actions[0]) == 2:
                    action = "BUY"
                elif int(gate_actions[0]) == 0:
                    action = "SELL"
            else:
                is_abs = bool(explicit_abstained is True or action == "ABSTAIN")
        else:
            ent = _parse_finite_float(row.get("uncertainty"))
            if ent is None and isinstance(row.get("neural_contract"), dict):
                ent = _parse_finite_float(row["neural_contract"].get("uncertainty"))
            if ent is not None:
                entropies.append(float(np.clip(ent, 0.0, 1.0)))
            is_abs = bool(explicit_abstained is True or action == "ABSTAIN")
        abstained_flags.append(is_abs)

        # Predictive scoring
        if probs is not None and true_cls is not None:
            one_hot = np.zeros(3, dtype=float)
            one_hot[true_cls] = 1.0
            briers.append(float(np.sum((probs - one_hot) ** 2)))
            p_true = float(np.clip(probs[true_cls], 1e-12, 1.0))
            log_losses.append(float(-math.log(p_true)))
            pred_cls = int(np.argmax(probs))
            correct_flags.append(1.0 if pred_cls == true_cls else 0.0)
        elif true_cls is not None and action in ("BUY", "SELL", "HOLD"):
            pred_cls = {"SELL": 0, "HOLD": 1, "BUY": 2}[action]
            correct_flags.append(1.0 if pred_cls == true_cls else 0.0)

        # Post-cost directional expectancy
        signed_net_bps = 0.0
        if not is_abs and action in ("BUY", "SELL") and ret_bps is not None:
            signed_raw = float(ret_bps) if action == "BUY" else -float(ret_bps)
            signed_net_bps = signed_raw if already_net else (signed_raw - float(cost_bps))
            actionable_net_bps.append(signed_net_bps)
        all_rows_net_bps.append(signed_net_bps)

    n = len(ordered_rows)
    mid = max(1, n // 2)
    first_half_bps = float(np.mean(all_rows_net_bps[:mid])) if all_rows_net_bps[:mid] else 0.0
    second_half_bps = float(np.mean(all_rows_net_bps[mid:])) if all_rows_net_bps[mid:] else first_half_bps

    oos_metrics = {
        "eval_rows": n,
        "actionable_count": len(actionable_net_bps),
        "accuracy": round(float(np.mean(correct_flags)), 6) if correct_flags else None,
        "brier_score": round(float(np.mean(briers)), 6) if briers else None,
        "log_loss": round(float(np.mean(log_losses)), 6) if log_losses else None,
        "round_trip_cost_bps": float(cost_bps),
        "net_expectancy_bps": round(float(np.mean(actionable_net_bps)), 4) if actionable_net_bps else 0.0,
        "net_expectancy_bps_all_rows": round(float(np.mean(all_rows_net_bps)), 4) if all_rows_net_bps else 0.0,
        "first_half_net_bps": round(first_half_bps, 4),
        "second_half_net_bps": round(second_half_bps, 4),
    }
    uncertainty_metrics = {
        "mean_entropy": round(float(np.mean(entropies)), 6) if entropies else None,
        "mean_disagreement": round(float(np.mean(disagreements)), 6) if disagreements else None,
        "abstention_rate": round(float(np.mean(abstained_flags)), 6) if abstained_flags else 0.0,
        "abstained_count": int(sum(1 for f in abstained_flags if f)),
        "probability_rows_count": len(probs_list),
    }
    return oos_metrics, uncertainty_metrics


def _build_sufficiency_summary(ordered_rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not ordered_rows:
        return {"raw_samples": 0, "effective_samples_n_eff": 0.0, "readiness": "NOT READY"}
    df_rows = []
    for r in ordered_rows:
        ret_bps, _ = _extract_outcome_metrics(r)
        df_rows.append(
            {
                "timestamp": r["_normalized_timestamp_utc"],
                "fwd_return_gross": (ret_bps / 10000.0) if ret_bps is not None else 0.0,
                "canonical_symbol": str(r.get("symbol") or r.get("instrument") or "SINGLE").upper(),
                "regime_v2": str(r.get("regime") or r.get("regime_v2") or "UNKNOWN").upper(),
                "target_class": _extract_true_class(r, ret_bps, _DEFAULT_ROUND_TRIP_COST_BPS) or 1,
            }
        )
    df = pd.DataFrame(df_rows)
    market = str(ordered_rows[0].get("market", "UNKNOWN")).upper()
    tf = str(ordered_rows[0].get("timeframe", "unknown")).lower()
    return audit_dataset_sufficiency(df, market=market, timeframe=tf)


def prepare_eligible_neural_dataset(
    resolved_outcomes_path: Path | str,
    *,
    min_rows: int = 30,
    vector_lookup: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Read deduplicated resolved outcomes safely (never fabricates rows) and report readiness."""
    path = Path(resolved_outcomes_path)
    min_req = max(1, int(min_rows))
    raw_rows, read_err = _load_records_from_path(path)
    if raw_rows is None:
        return {
            "ready": False,
            "status": "UNAVAILABLE",
            "source_path": str(path),
            "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
            "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
            "schema_consistent": False,
            "chronological_order_ok": False,
            "input_was_chronological": False,
            "min_rows_required": min_req,
            "raw_rows_total": 0,
            "accepted_rows_count": 0,
            "deduplicated_removed": 0,
            "rejected_synthetic": 0,
            "rejected_quarantined": 0,
            "rejected_unresolved": 0,
            "rejected_schema_mismatch": 0,
            "rejected_invalid": 0,
            "rejected_leakage": 0,
            "missing_schema_rows": 0,
            "legacy_unversioned_rows": 0,
            "v2_linked_rows": 0,
            "incompatible_schema_rows": 0,
            "malformed_rows": 0,
            "duplicate_rows": 0,
            "leakage_rejected_rows": 0,
            "unresolved_rows": 0,
            "synthetic_rows": 0,
            "quarantined_rows": 0,
            "completeness_pct": 0.0,
            "effective_samples_n_eff": 0.0,
            "earliest_timestamp_utc": None,
            "latest_timestamp_utc": None,
            "sufficiency": {"raw_samples": 0, "effective_samples_n_eff": 0.0, "readiness": "NOT READY"},
            "reasons": [read_err or "Resolved outcomes unavailable"],
            "eligible_records": [],
        }

    filtered = _filter_and_order_resolved_records(
        raw_rows,
        expected_schema_version=FEATURE_SCHEMA_V2_VERSION,
        vector_lookup=vector_lookup,
    )
    ordered = filtered["rows"]
    counts = filtered["counts"]
    schema_errors: list[str] = filtered["schema_errors"]
    accepted_n = len(ordered)
    schema_ok = counts["rejected_schema_mismatch"] == 0 and counts["rejected_leakage"] == 0
    sufficiency = _build_sufficiency_summary(ordered)
    denom = accepted_n + counts["incompatible_schema_rows"] + counts["malformed_rows"] + counts["leakage_rejected_rows"]
    completeness_pct = round((counts["v2_linked_rows"] / max(1, denom)) * 100.0, 2) if denom > 0 else 0.0

    reasons: list[str] = []
    if counts["rejected_synthetic"] > 0:
        reasons.append(f"Rejected {counts['rejected_synthetic']} synthetic/test row(s)")
    if counts["rejected_quarantined"] > 0:
        reasons.append(f"Rejected {counts['rejected_quarantined']} quarantined/Quotex/OTC row(s)")
    if counts["rejected_unresolved"] > 0:
        reasons.append(f"Rejected {counts['rejected_unresolved']} unresolved/pending row(s)")
    if counts["deduplicated_removed"] > 0:
        reasons.append(f"Removed {counts['deduplicated_removed']} duplicate outcome row(s)")
    if counts["rejected_leakage"] > 0:
        reasons.append(f"Rejected {counts['rejected_leakage']} point-in-time leakage row(s)")
    if not schema_ok:
        reasons.extend(schema_errors)
    if counts["missing_schema_rows"] > 0:
        reasons.append(f"{counts['missing_schema_rows']} row(s) lacked explicit feature_schema_version metadata")
    if accepted_n < min_req:
        reasons.append(f"Insufficient eligible resolved rows: {accepted_n} < {min_req}")

    if counts["rejected_leakage"] > 0 or counts["rejected_schema_mismatch"] > 0:
        status = "SCHEMA_MISMATCH"
        ready = False
    elif accepted_n < min_req:
        status = "INSUFFICIENT_DATA"
        ready = False
    else:
        status = "READY"
        ready = True

    return {
        "ready": ready,
        "status": status,
        "source_path": str(path),
        "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
        "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
        "schema_consistent": schema_ok,
        "chronological_order_ok": True,
        "input_was_chronological": bool(filtered["input_was_chronological"]),
        "min_rows_required": min_req,
        **counts,
        "completeness_pct": completeness_pct,
        "accepted_rows_count": accepted_n,
        "effective_samples_n_eff": float(sufficiency.get("effective_samples_n_eff", 0.0)),
        "earliest_timestamp_utc": filtered["earliest_timestamp_utc"],
        "latest_timestamp_utc": filtered["latest_timestamp_utc"],
        "sufficiency": sufficiency,
        "reasons": reasons,
        "eligible_records": ordered,
    }


def assemble_chronological_splits(
    eligible_rows: list[dict[str, Any]],
    *,
    train_ratio: float = 0.60,
    val_ratio: float = 0.20,
    embargo_bars: int = 4,
) -> dict[str, Any]:
    """Assemble strict chronological purged/embargoed Train/Validation/Holdout splits with zero leakage."""
    rows = [dict(r) for r in (eligible_rows or []) if isinstance(r, dict)]
    if not rows:
        return {
            "ok": False,
            "status": "INSUFFICIENT_DATA",
            "reason": "No eligible rows provided for chronological split.",
            "train": [],
            "validation": [],
            "holdout": [],
            "split_bounds": {},
            "n_eff": 0.0,
            "sufficiency": {"raw_samples": 0, "effective_samples_n_eff": 0.0, "readiness": "NOT READY"},
        }

    stamped: list[tuple[pd.Timestamp, pd.Timestamp, str, dict[str, Any]]] = []
    for r in rows:
        ts = _extract_record_timestamp(r)
        if ts is None:
            return {
                "ok": False,
                "status": "INVALID_TIMESTAMP",
                "reason": "Row missing valid timestamp for chronological split.",
                "train": [],
                "validation": [],
                "holdout": [],
                "split_bounds": {},
                "n_eff": 0.0,
                "sufficiency": {"raw_samples": 0, "effective_samples_n_eff": 0.0, "readiness": "NOT READY"},
            }
        end_ts = (
            _parse_utc_timestamp(r.get("realized_exit_timestamp_utc"))
            or _parse_utc_timestamp(r.get("label_end_timestamp"))
            or _parse_utc_timestamp(r.get("resolved_at_utc"))
            or ts
        )
        if end_ts < ts:
            end_ts = ts
        dkey = str(r.get("_dedup_key") or _dedup_key(r, ts))
        r_copy = dict(r)
        r_copy["_normalized_timestamp_utc"] = ts.isoformat()
        r_copy["_dedup_key"] = dkey
        stamped.append((ts, end_ts, dkey, r_copy))

    stamped.sort(key=lambda tup: (tup[0], tup[2]))
    ordered = [tup[3] for tup in stamped]
    suff = _build_sufficiency_summary(ordered)
    df_split = pd.DataFrame(
        {
            "timestamp": [tup[0] for tup in stamped],
            "label_end_timestamp": [tup[1] for tup in stamped],
        }
    )

    try:
        split = ChronologicalPurgedSplitterV2.split(
            df_split,
            train_ratio=float(train_ratio),
            val_ratio=float(val_ratio),
            embargo_bars=int(embargo_bars),
        )
    except Exception as exc:
        return {
            "ok": False,
            "status": "INSUFFICIENT_DATA",
            "reason": str(exc),
            "train": [],
            "validation": [],
            "holdout": [],
            "split_bounds": {},
            "n_eff": float(suff.get("effective_samples_n_eff", 0.0)),
            "sufficiency": suff,
        }

    train_rows = [ordered[int(i)] for i in split.train_idx]
    val_rows = [ordered[int(i)] for i in split.val_idx]
    holdout_rows = [ordered[int(i)] for i in split.holdout_idx]

    return {
        "ok": True,
        "status": "READY",
        "reason": "STRICT_CHRONOLOGICAL_PURGED_SPLIT",
        "train": train_rows,
        "validation": val_rows,
        "holdout": holdout_rows,
        "split_counts": {
            "train": len(train_rows),
            "validation": len(val_rows),
            "holdout": len(holdout_rows),
            "purged_train_val": int(split.purged_train_val),
            "purged_val_holdout": int(split.purged_val_holdout),
            "embargo_bars": int(embargo_bars),
        },
        "split_bounds": {
            "train_start_utc": train_rows[0]["_normalized_timestamp_utc"],
            "train_end_utc": train_rows[-1]["_normalized_timestamp_utc"],
            "val_start_utc": val_rows[0]["_normalized_timestamp_utc"],
            "val_end_utc": val_rows[-1]["_normalized_timestamp_utc"],
            "holdout_start_utc": holdout_rows[0]["_normalized_timestamp_utc"],
            "holdout_end_utc": holdout_rows[-1]["_normalized_timestamp_utc"],
            "cutoff_train_val_utc": split.cutoff_train_val_utc,
            "cutoff_val_holdout_utc": split.cutoff_val_holdout_utc,
        },
        "n_eff": float(suff.get("effective_samples_n_eff", 0.0)),
        "sufficiency": suff,
    }


def _read_pointer_safe(root: Path) -> dict[str, Any]:
    ptr_path = root / _POINTER_FILENAME
    if not ptr_path.exists():
        return {}
    try:
        data = json.loads(ptr_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _verify_candidate_integrity_internal(root: Path, candidate_id: str) -> dict[str, Any]:
    """Fail-closed integrity check for a stored candidate record, manifest, and optional artifact."""
    cid = _validate_identifier(candidate_id, "candidate_id")
    cdir = root / _CANDIDATES_DIRNAME / cid
    rec_path = cdir / _RECORD_FILENAME
    if not rec_path.exists():
        return {"ok": False, "status": "FAILED_MISSING_CANDIDATE", "error": f"Candidate '{cid}' record missing."}

    try:
        record = json.loads(rec_path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            return {"ok": False, "status": "FAILED_HASH_MISMATCH", "error": f"Candidate '{cid}' record invalid JSON."}
    except Exception as exc:
        return {"ok": False, "status": "FAILED_HASH_MISMATCH", "error": f"Candidate '{cid}' record unreadable: {exc}"}

    expected_rec_hash = str(record.get("record_sha256", ""))
    actual_rec_hash = _compute_record_sha256(record)
    if not expected_rec_hash or actual_rec_hash != expected_rec_hash:
        return {
            "ok": False,
            "status": "FAILED_HASH_MISMATCH",
            "error": f"Candidate '{cid}' record SHA-256 mismatch (expected {expected_rec_hash[:12]}, got {actual_rec_hash[:12]}).",
        }

    manifest_path = cdir / _MANIFEST_FILENAME
    if not manifest_path.exists():
        return {"ok": False, "status": "FAILED_MISSING_ARTIFACT", "error": f"Candidate '{cid}' manifest missing."}
    expected_manifest_hash = str(record.get("manifest_sha256", ""))
    actual_manifest_hash = _sha256_file(manifest_path)
    if not expected_manifest_hash or actual_manifest_hash != expected_manifest_hash:
        return {
            "ok": False,
            "status": "FAILED_HASH_MISMATCH",
            "error": f"Candidate '{cid}' manifest SHA-256 mismatch (tampering detected).",
        }

    artifact_path_raw = record.get("artifact_path")
    expected_artifact_hash = str(record.get("artifact_sha256", ""))
    if artifact_path_raw:
        ap = Path(str(artifact_path_raw))
        if not ap.exists():
            return {"ok": False, "status": "FAILED_MISSING_ARTIFACT", "error": f"Candidate '{cid}' artifact missing at '{ap}'."}
        actual_art_hash = _sha256_file(ap)
        if not expected_artifact_hash or actual_art_hash != expected_artifact_hash:
            return {
                "ok": False,
                "status": "FAILED_HASH_MISMATCH",
                "error": f"Candidate '{cid}' artifact SHA-256 mismatch (tampering detected).",
            }

    reg_dir_raw = record.get("registry_dir")
    reg_model_id = record.get("model_id")
    reg_model_ver = record.get("model_version")
    if reg_dir_raw and reg_model_id and reg_model_ver:
        try:
            reg = NeuralModelRegistry(base_dir=reg_dir_raw)
            meta = reg.verify_bundle_integrity(str(reg_model_id), str(reg_model_ver))
            if expected_artifact_hash and meta.artifact_hash != expected_artifact_hash:
                return {
                    "ok": False,
                    "status": "FAILED_HASH_MISMATCH",
                    "error": f"Registry bundle hash mismatch for '{reg_model_id}/{reg_model_ver}'.",
                }
        except FileNotFoundError as exc:
            return {"ok": False, "status": "FAILED_MISSING_ARTIFACT", "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "status": "FAILED_HASH_MISMATCH", "error": str(exc)}

    return {
        "ok": True,
        "status": "VERIFIED",
        "record": record,
        "verified_record_sha256": actual_rec_hash,
        "verified_manifest_sha256": actual_manifest_hash,
        "verified_artifact_sha256": expected_artifact_hash,
    }


def register_and_evaluate_candidate(
    candidate_spec: dict[str, Any],
    eval_records: list[dict[str, Any]],
    *,
    lifecycle_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create an immutable, hashed, governed neural candidate record (never auto-promotes to production)."""
    if not isinstance(candidate_spec, dict):
        raise TypeError("candidate_spec must be a dict.")

    cid = _validate_identifier(candidate_spec.get("candidate_id", ""), "candidate_id")
    market = str(candidate_spec.get("market", "UNKNOWN")).strip().upper()
    if market in QUARANTINED_MARKETS:
        raise PermissionError(f"QUARANTINED MARKET BLOCKED: Market '{market}' prohibited from neural candidate lifecycle.")

    root = _resolve_lifecycle_dir(lifecycle_dir, for_write=True)
    cdir = root / _CANDIDATES_DIRNAME / cid
    if cdir.exists():
        raise FileExistsError(f"IMMUTABLE CANDIDATE VIOLATION: '{cid}' already exists in '{root}'.")

    spec_schema = str(candidate_spec.get("feature_schema_version", "")).strip()
    min_eval_rows = max(1, int(candidate_spec.get("min_eval_rows", 30)))
    cost_bps = float(candidate_spec.get("round_trip_cost_bps", _DEFAULT_ROUND_TRIP_COST_BPS))
    model_id = str(candidate_spec.get("model_id", cid)).strip()
    model_version = str(candidate_spec.get("model_version", "v1.0.0")).strip()
    architecture = str(candidate_spec.get("architecture", "UNKNOWN")).strip().upper()
    timeframe = str(candidate_spec.get("timeframe", "1h")).strip().lower()
    provenance = dict(candidate_spec.get("provenance") or {})
    blockers: list[str] = []

    if not bool(settings.ENABLE_NEURAL_SHADOW):
        blockers.append("ENABLE_NEURAL_SHADOW=False (shadow execution remains disabled)")
    if not bool(settings.ENABLE_MODEL_AUTO_PROMOTION):
        blockers.append("ENABLE_MODEL_AUTO_PROMOTION=False (production promotion blocked)")
    if candidate_spec.get("auto_promote") or candidate_spec.get("requested_status") == FORBIDDEN_AUTO_PROMOTION_STATUS:
        blockers.append("Blocked attempt to promote candidate while ENABLE_MODEL_AUTO_PROMOTION=False")

    # Resolve optional artifact hash from registry bundle or explicit file path
    artifact_sha256 = ""
    artifact_hash_source = "manifest_only"
    artifact_path_str: str | None = None
    reg_dir_str: str | None = None

    if candidate_spec.get("registry_dir"):
        reg_dir_str = str(Path(candidate_spec["registry_dir"]).resolve())
        reg = NeuralModelRegistry(base_dir=reg_dir_str)
        meta = reg.verify_bundle_integrity(model_id, model_version)
        artifact_sha256 = meta.artifact_hash
        artifact_hash_source = "neural_model_registry"
    elif candidate_spec.get("artifact_path"):
        ap = Path(candidate_spec["artifact_path"]).resolve()
        if not ap.exists():
            raise FileNotFoundError(f"Candidate artifact file not found: '{ap}'")
        artifact_path_str = str(ap)
        artifact_sha256 = _sha256_file(ap)
        artifact_hash_source = "artifact_file"

    filtered = _filter_and_order_resolved_records(
        list(eval_records or []),
        expected_schema_version=FEATURE_SCHEMA_V2_VERSION,
    )
    ordered_rows = filtered["rows"]
    counts = filtered["counts"]
    schema_errors: list[str] = filtered["schema_errors"]

    oos_metrics, uncertainty_metrics = _compute_oos_and_uncertainty_metrics(ordered_rows, cost_bps=cost_bps)
    sufficiency = _build_sufficiency_summary(ordered_rows)
    record_keys_sorted = sorted(str(r.get("_dedup_key", "")) for r in ordered_rows)
    record_keys_sha256 = _sha256_bytes(json.dumps(record_keys_sorted, separators=(",", ":")).encode("utf-8"))
    split_preview = assemble_chronological_splits(ordered_rows)
    dataset_lineage = {
        "record_keys_sha256": record_keys_sha256,
        "record_count": len(record_keys_sorted),
        "feature_schema_version": spec_schema,
        "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
        "split_bounds": split_preview.get("split_bounds") or {},
        "n_eff": float(sufficiency.get("effective_samples_n_eff", 0.0)),
    }
    reference_only = (
        cid == _REFERENCE_CANDIDATE_ID
        or int(oos_metrics.get("actionable_count", 0)) < 30
        or float(sufficiency.get("effective_samples_n_eff", 0.0)) < 30.0
    )

    spec_schema_mismatch = spec_schema != FEATURE_SCHEMA_V2_VERSION
    row_schema_mismatch = counts["rejected_schema_mismatch"] > 0

    if spec_schema_mismatch or row_schema_mismatch:
        status = CANDIDATE_STATUS_REJECTED_SCHEMA
        if spec_schema_mismatch:
            blockers.append(f"Candidate schema mismatch: got '{spec_schema}', expected '{FEATURE_SCHEMA_V2_VERSION}'")
        blockers.extend(schema_errors)
    elif len(ordered_rows) < min_eval_rows:
        status = CANDIDATE_STATUS_REJECTED_INSUFFICIENT
        blockers.append(f"Insufficient eligible OOS eval rows: {len(ordered_rows)} < {min_eval_rows}")
    elif oos_metrics["actionable_count"] == 0 or float(oos_metrics["net_expectancy_bps"]) <= 0.0:
        status = CANDIDATE_STATUS_REJECTED_NEG_EDGE
        if oos_metrics["actionable_count"] == 0:
            blockers.append("Zero actionable directional signals after abstention gate")
        else:
            blockers.append(
                f"Non-positive post-cost net expectancy: {oos_metrics['net_expectancy_bps']:.4f} bps"
            )
    else:
        status = CANDIDATE_STATUS_ELIGIBLE

    # Hard safety invariant: NEVER emit PROMOTED_PRODUCTION while auto-promotion is False
    if status == FORBIDDEN_AUTO_PROMOTION_STATUS and not bool(settings.ENABLE_MODEL_AUTO_PROMOTION):
        status = CANDIDATE_STATUS_ELIGIBLE

    if cid == _REFERENCE_CANDIDATE_ID:
        blockers.append(_REFERENCE_CANDIDATE_NOTE)

    manifest_payload = {
        "candidate_id": cid,
        "model_id": model_id,
        "model_version": model_version,
        "architecture": architecture,
        "market": market,
        "timeframe": timeframe,
        "feature_schema_version": spec_schema,
        "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
        "expected_feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
        "class_mapping_version": CLASS_MAPPING_V2_NEURAL,
        "dataset_lineage": dataset_lineage,
        "reference_only": bool(reference_only),
        "provenance": provenance,
        "artifact_hash_source": artifact_hash_source,
        "artifact_path": artifact_path_str,
        "registry_dir": reg_dir_str,
        "created_at_utc": _utc_now_iso(),
        "eval_filter_counts": counts,
    }
    manifest_bytes = json.dumps(manifest_payload, indent=2, sort_keys=True).encode("utf-8")
    manifest_sha256 = _sha256_bytes(manifest_bytes)
    if not artifact_sha256:
        artifact_sha256 = manifest_sha256

    cdir.mkdir(parents=True, exist_ok=False)
    manifest_path = cdir / _MANIFEST_FILENAME
    assert_research_path_isolated(manifest_path)
    manifest_path.write_bytes(manifest_bytes)

    record: dict[str, Any] = {
        "candidate_id": cid,
        "model_id": model_id,
        "model_version": model_version,
        "architecture": architecture,
        "market": market,
        "timeframe": timeframe,
        "status": status,
        "reference_only": bool(reference_only),
        "created_at_utc": manifest_payload["created_at_utc"],
        "feature_schema_version": spec_schema,
        "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
        "class_mapping_version": CLASS_MAPPING_V2_NEURAL,
        "dataset_lineage": dataset_lineage,
        "provenance": provenance,
        "artifact_sha256": artifact_sha256,
        "artifact_hash_source": artifact_hash_source,
        "artifact_path": artifact_path_str,
        "registry_dir": reg_dir_str,
        "manifest_sha256": manifest_sha256,
        "oos_metrics": oos_metrics,
        "uncertainty_metrics": uncertainty_metrics,
        "sufficiency": sufficiency,
        "eval_filter_counts": counts,
        "earliest_eval_timestamp_utc": filtered["earliest_timestamp_utc"],
        "latest_eval_timestamp_utc": filtered["latest_timestamp_utc"],
        "blockers": blockers,
        "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
        "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
        "production_models_modified": False,
    }
    record["record_sha256"] = _compute_record_sha256(record)
    _atomic_write_json(cdir / _RECORD_FILENAME, record)

    # Initialize pointer ONLY on the first eligible candidate (never silently clobber active baseline)
    ptr = _read_pointer_safe(root)
    if status == CANDIDATE_STATUS_ELIGIBLE and not ptr.get("active_shadow_candidate_id"):
        new_ptr = {
            "active_shadow_candidate_id": cid,
            "baseline_candidate_id": cid,
            "active_record_sha256": record["record_sha256"],
            "active_artifact_sha256": artifact_sha256,
            "updated_at_utc": record["created_at_utc"],
            "reason": "initial_eligible_shadow_baseline",
            "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
            "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
            "production_models_modified": False,
        }
        _atomic_write_json(root / _POINTER_FILENAME, new_ptr)

    return {
        "ok": True,
        **record,
    }


def record_candidate_outcome_feedback(
    candidate_id: str,
    resolved_records: list[dict[str, Any]],
    *,
    lifecycle_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Append deduplicated genuine resolved outcome feedback for a candidate (zero auto-promotion)."""
    cid = _validate_identifier(candidate_id, "candidate_id")
    root = _resolve_lifecycle_dir(lifecycle_dir, for_write=True)
    check = _verify_candidate_integrity_internal(root, cid)
    if not check["ok"]:
        return {
            "ok": False,
            "candidate_id": cid,
            "status": check["status"],
            "error": check["error"],
            "appended_count": 0,
            "duplicate_skipped_count": 0,
            "auto_promotion_triggered": False,
            "production_models_modified": False,
        }

    feedback_path = root / _FEEDBACK_FILENAME
    existing = _read_jsonl_safe(feedback_path)
    seen_pairs: set[tuple[str, str]] = {
        (str(r.get("candidate_id", "")), str(r.get("outcome_dedup_key", "")))
        for r in existing
    }

    filtered = _filter_and_order_resolved_records(
        list(resolved_records or []),
        expected_schema_version=FEATURE_SCHEMA_V2_VERSION,
    )
    counts = filtered["counts"]
    cost_bps = float(check["record"].get("oos_metrics", {}).get("round_trip_cost_bps", _DEFAULT_ROUND_TRIP_COST_BPS))

    appended_count = 0
    duplicate_skipped = int(counts["deduplicated_removed"])
    now_iso = _utc_now_iso()

    for row in filtered["rows"]:
        dkey = str(row["_dedup_key"])
        pair = (cid, dkey)
        if pair in seen_pairs:
            duplicate_skipped += 1
            continue
        ret_bps, already_net = _extract_outcome_metrics(row)
        probs = _extract_row_probabilities(row)
        action = _extract_row_action(row, probs)
        true_cls = _extract_true_class(row, ret_bps, max(0.0, cost_bps))
        signed_net_bps = None
        if action in ("BUY", "SELL") and ret_bps is not None:
            raw_signed = float(ret_bps) if action == "BUY" else -float(ret_bps)
            signed_net_bps = round(raw_signed if already_net else (raw_signed - cost_bps), 4)

        entry = {
            "candidate_id": cid,
            "outcome_dedup_key": dkey,
            "recorded_at_utc": now_iso,
            "event_timestamp_utc": row["_normalized_timestamp_utc"],
            "symbol": str(row.get("symbol") or row.get("instrument") or "").upper(),
            "market": str(row.get("market") or "").upper(),
            "timeframe": str(row.get("timeframe") or "").lower(),
            "action": action,
            "true_class": true_cls,
            "signed_net_bps": signed_net_bps,
            "feature_schema_version": _extract_schema_version(row) or FEATURE_SCHEMA_V2_VERSION,
            "auto_promotion_triggered": False,
        }
        _append_jsonl(feedback_path, entry)
        seen_pairs.add(pair)
        existing.append(entry)
        appended_count += 1

    cand_rows = [r for r in existing if str(r.get("candidate_id")) == cid]
    correct_flags: list[float] = []
    net_bps_vals: list[float] = []
    for r in cand_rows:
        tc = r.get("true_class")
        act = str(r.get("action", "")).upper()
        if tc in (0, 1, 2) and act in ("BUY", "SELL", "HOLD"):
            pred = {"SELL": 0, "HOLD": 1, "BUY": 2}[act]
            correct_flags.append(1.0 if pred == int(tc) else 0.0)
        sbps = _parse_finite_float(r.get("signed_net_bps"))
        if sbps is not None:
            net_bps_vals.append(sbps)

    return {
        "ok": True,
        "candidate_id": cid,
        "appended_count": appended_count,
        "duplicate_skipped_count": duplicate_skipped,
        "rejected_synthetic_count": int(counts["rejected_synthetic"]),
        "rejected_quarantined_count": int(counts["rejected_quarantined"]),
        "rejected_unresolved_count": int(counts["rejected_unresolved"]),
        "rejected_schema_mismatch_count": int(counts["rejected_schema_mismatch"]),
        "rejected_invalid_count": int(counts["rejected_invalid"]),
        "candidate_feedback_total": len(cand_rows),
        "feedback_accuracy": round(float(np.mean(correct_flags)), 6) if correct_flags else None,
        "feedback_net_expectancy_bps": round(float(np.mean(net_bps_vals)), 4) if net_bps_vals else None,
        "auto_promotion_triggered": False,
        "production_models_modified": False,
    }


def rollback_neural_candidate(
    target_candidate_id: str,
    *,
    lifecycle_dir: Path | str | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Fail-closed, hash-verified rollback of the active shadow research candidate pointer."""
    root = _resolve_lifecycle_dir(lifecycle_dir, for_write=True)
    ptr = _read_pointer_safe(root)
    prev_active = ptr.get("active_shadow_candidate_id")
    baseline_id = ptr.get("baseline_candidate_id")
    audit_path = root / _ROLLBACK_AUDIT_FILENAME
    reason_clean = str(reason).strip() or "operator_rollback"

    try:
        cid = _validate_identifier(target_candidate_id, "target_candidate_id")
    except ValueError as exc:
        _append_jsonl(
            audit_path,
            {
                "timestamp_utc": _utc_now_iso(),
                "action": "ROLLBACK_ATTEMPT",
                "result": "FAILED_INVALID_ID",
                "previous_candidate_id": prev_active,
                "target_candidate_id": str(target_candidate_id),
                "reason": reason_clean,
                "error": str(exc),
                "production_models_modified": False,
            },
        )
        return {
            "ok": False,
            "rolled_back": False,
            "status": "FAILED_INVALID_ID",
            "target_candidate_id": str(target_candidate_id),
            "active_shadow_candidate_id": prev_active,
            "baseline_candidate_id": baseline_id,
            "error": str(exc),
            "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
            "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
            "production_models_modified": False,
        }

    check = _verify_candidate_integrity_internal(root, cid)
    failure_status: str | None = None
    failure_error: str | None = None
    if not check["ok"]:
        failure_status = check["status"]
        failure_error = check["error"]
    else:
        rec = check["record"]
        if rec.get("feature_schema_version") != FEATURE_SCHEMA_V2_VERSION:
            failure_status = "FAILED_SCHEMA_MISMATCH"
            failure_error = f"Target '{cid}' schema '{rec.get('feature_schema_version')}' != '{FEATURE_SCHEMA_V2_VERSION}'."
        elif rec.get("status") != CANDIDATE_STATUS_ELIGIBLE:
            failure_status = "FAILED_INELIGIBLE_CANDIDATE"
            failure_error = f"Target '{cid}' status '{rec.get('status')}' is not eligible for shadow rollback."

    if failure_status is not None:
        _append_jsonl(
            audit_path,
            {
                "timestamp_utc": _utc_now_iso(),
                "action": "ROLLBACK_ATTEMPT",
                "result": failure_status,
                "previous_candidate_id": prev_active,
                "target_candidate_id": cid,
                "reason": reason_clean,
                "error": failure_error,
                "production_models_modified": False,
            },
        )
        return {
            "ok": False,
            "rolled_back": False,
            "status": failure_status,
            "target_candidate_id": cid,
            "active_shadow_candidate_id": prev_active,
            "baseline_candidate_id": baseline_id,
            "error": failure_error,
            "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
            "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
            "production_models_modified": False,
        }

    preserved_baseline = baseline_id or prev_active or cid
    new_ptr = {
        "active_shadow_candidate_id": cid,
        "baseline_candidate_id": preserved_baseline,
        "active_record_sha256": check["verified_record_sha256"],
        "active_artifact_sha256": check["verified_artifact_sha256"],
        "updated_at_utc": _utc_now_iso(),
        "reason": reason_clean,
        "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
        "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
        "production_models_modified": False,
    }
    _atomic_write_json(root / _POINTER_FILENAME, new_ptr)
    _append_jsonl(
        audit_path,
        {
            "timestamp_utc": new_ptr["updated_at_utc"],
            "action": "ROLLBACK_EXECUTED",
            "result": "ROLLED_BACK",
            "previous_candidate_id": prev_active,
            "target_candidate_id": cid,
            "baseline_candidate_id": preserved_baseline,
            "verified_record_sha256": check["verified_record_sha256"],
            "verified_artifact_sha256": check["verified_artifact_sha256"],
            "reason": reason_clean,
            "production_models_modified": False,
        },
    )
    return {
        "ok": True,
        "rolled_back": True,
        "status": "ROLLED_BACK",
        "previous_candidate_id": prev_active,
        "active_shadow_candidate_id": cid,
        "baseline_candidate_id": preserved_baseline,
        "verified_record_sha256": check["verified_record_sha256"],
        "verified_artifact_sha256": check["verified_artifact_sha256"],
        "reason": reason_clean,
        "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
        "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
        "production_models_modified": False,
    }


def _read_retired_map_safe(root: Path) -> dict[str, Any]:
    path = root / _RETIRED_MAP_FILENAME
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def retire_neural_candidate(
    candidate_id: str,
    *,
    reason: str,
    lifecycle_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Governed non-destructive candidate retirement inside lifecycle state/audit log.

    Preserves the immutable candidate record & hash untouched and never modifies `models_store/`.
    """
    cid = _validate_identifier(candidate_id, "candidate_id")
    reason_clean = str(reason).strip()
    if not reason_clean:
        return {
            "ok": False,
            "status": "FAILED_INVALID_REASON",
            "candidate_id": cid,
            "error": "Retirement requires a non-empty reason.",
            "production_models_modified": False,
        }

    root = _resolve_lifecycle_dir(lifecycle_dir, for_write=True)
    check = _verify_candidate_integrity_internal(root, cid)
    if not check["ok"]:
        return {
            "ok": False,
            "status": check["status"],
            "candidate_id": cid,
            "error": check["error"],
            "production_models_modified": False,
        }

    retired_map = _read_retired_map_safe(root)
    now_iso = _utc_now_iso()
    prior_status = str(check["record"].get("status", ""))
    entry = {
        "candidate_id": cid,
        "status": CANDIDATE_STATUS_RETIRED,
        "prior_status": prior_status,
        "retired_at_utc": now_iso,
        "reason": reason_clean,
        "verified_record_sha256": check["verified_record_sha256"],
        "production_models_modified": False,
    }
    retired_map[cid] = entry
    _atomic_write_json(root / _RETIRED_MAP_FILENAME, retired_map)

    ptr = _read_pointer_safe(root)
    if ptr.get("active_shadow_candidate_id") == cid:
        updated_ptr = dict(ptr)
        updated_ptr["active_shadow_candidate_id"] = None
        updated_ptr["active_shadow_retired"] = True
        updated_ptr["updated_at_utc"] = now_iso
        updated_ptr["reason"] = f"retired:{reason_clean}"
        updated_ptr["production_models_modified"] = False
        _atomic_write_json(root / _POINTER_FILENAME, updated_ptr)

    _append_jsonl(
        root / _LIFECYCLE_AUDIT_FILENAME,
        {
            "timestamp_utc": now_iso,
            "action": "CANDIDATE_RETIRED",
            **entry,
        },
    )
    return {
        "ok": True,
        "retired": True,
        **entry,
        "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
        "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
    }


def get_neural_candidate_lifecycle_summary(
    *,
    lifecycle_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Strictly read-only summary of governed neural candidate lifecycle state (zero writes)."""
    shadow_enabled = bool(settings.ENABLE_NEURAL_SHADOW)
    auto_promo_enabled = bool(settings.ENABLE_MODEL_AUTO_PROMOTION)
    blockers: list[str] = []
    if not shadow_enabled:
        blockers.append("ENABLE_NEURAL_SHADOW=False (shadow inference disabled)")
    if not auto_promo_enabled:
        blockers.append("ENABLE_MODEL_AUTO_PROMOTION=False (auto-promotion disabled)")

    root = _resolve_lifecycle_dir(lifecycle_dir, for_write=False)
    cdir_root = root / _CANDIDATES_DIRNAME
    if not root.exists():
        blockers.append("Neural candidate lifecycle store not initialized")
        return {
            "neural_shadow_enabled": shadow_enabled,
            "auto_promotion_enabled": auto_promo_enabled,
            "production_models_modified": False,
            "available": False,
            "active_shadow_candidate_id": None,
            "baseline_candidate_id": None,
            "candidates_total": 0,
            "eligible_count": 0,
            "rejected_count": 0,
            "retired_count": 0,
            "feedback_records_total": 0,
            "rollbacks_total": 0,
            "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
            "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
            "lineage_ready": False,
            "reference_candidate_note": None,
            "latest_candidate_status": None,
            "blockers": blockers,
        }

    retired_map = _read_retired_map_safe(root)
    records: list[dict[str, Any]] = []
    if cdir_root.exists():
        for child in sorted(cdir_root.iterdir()):
            if not child.is_dir():
                continue
            rec_path = child / _RECORD_FILENAME
            if not rec_path.exists():
                continue
            try:
                rec = json.loads(rec_path.read_text(encoding="utf-8"))
                if not isinstance(rec, dict):
                    blockers.append(f"Invalid candidate record format: {child.name}")
                    continue
                expected_hash = str(rec.get("record_sha256", ""))
                actual_hash = _compute_record_sha256(rec)
                if expected_hash and actual_hash != expected_hash:
                    blockers.append(f"Candidate integrity mismatch detected: {child.name}")
                records.append(rec)
            except Exception:
                blockers.append(f"Unreadable candidate record: {child.name}")

    records.sort(key=lambda r: (str(r.get("created_at_utc", "")), str(r.get("candidate_id", ""))))
    retired_ids = {str(cid) for cid in retired_map.keys()}
    retired_count = sum(1 for r in records if str(r.get("candidate_id", "")) in retired_ids)
    eligible_count = sum(
        1
        for r in records
        if r.get("status") == CANDIDATE_STATUS_ELIGIBLE and str(r.get("candidate_id", "")) not in retired_ids
    )
    rejected_count = sum(
        1
        for r in records
        if str(r.get("status", "")).startswith("REJECTED_") and str(r.get("candidate_id", "")) not in retired_ids
    )
    latest_status: str | None = None
    if records:
        last_rec = records[-1]
        last_cid = str(last_rec.get("candidate_id", ""))
        latest_status = CANDIDATE_STATUS_RETIRED if last_cid in retired_ids else str(last_rec.get("status"))

    lineage_ready = any(
        isinstance(r.get("dataset_lineage"), dict) and bool(r["dataset_lineage"].get("record_keys_sha256"))
        for r in records
    )
    ref_note: str | None = None
    if any(str(r.get("candidate_id", "")) == _REFERENCE_CANDIDATE_ID for r in records):
        ref_note = _REFERENCE_CANDIDATE_NOTE

    ptr = _read_pointer_safe(root)
    feedback_rows = _read_jsonl_safe(root / _FEEDBACK_FILENAME)
    audit_rows = _read_jsonl_safe(root / _ROLLBACK_AUDIT_FILENAME)
    rollbacks_total = sum(1 for r in audit_rows if r.get("result") == "ROLLED_BACK")

    available = bool(records or ptr or feedback_rows or audit_rows)
    if not available:
        blockers.append("No neural candidates registered yet")
    elif eligible_count == 0:
        blockers.append("No eligible shadow neural candidates available")

    return {
        "neural_shadow_enabled": shadow_enabled,
        "auto_promotion_enabled": auto_promo_enabled,
        "production_models_modified": False,
        "available": available,
        "active_shadow_candidate_id": ptr.get("active_shadow_candidate_id"),
        "baseline_candidate_id": ptr.get("baseline_candidate_id"),
        "candidates_total": len(records),
        "eligible_count": eligible_count,
        "rejected_count": rejected_count,
        "retired_count": retired_count,
        "feedback_records_total": len(feedback_rows),
        "rollbacks_total": rollbacks_total,
        "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
        "feature_contract_version": FEATURE_PROVENANCE_CONTRACT_VERSION,
        "lineage_ready": lineage_ready,
        "reference_candidate_note": ref_note,
        "latest_candidate_status": latest_status,
        "blockers": blockers,
    }


def _compute_positioning_readiness(
    research_root: Path,
    *,
    target_train_rows: int = 3000,
) -> dict[str, Any]:
    """Read-only readiness check over persisted 1h positioning parquet files."""
    orderflow_dir = research_root / "intelligence" / "orderflow"
    if not orderflow_dir.exists():
        return {
            "readiness_status": "UNAVAILABLE",
            "current_1h_min_rows": None,
            "target_train_rows": int(target_train_rows),
            "estimated_days_to_train_window": None,
            "series_checked": 0,
            "rows_by_series": {},
        }

    files = sorted(orderflow_dir.glob("*_1h_positioning.parquet"))
    rows_by_series: dict[str, int] = {}
    for fp in files:
        try:
            df = pd.read_parquet(fp, columns=["timestamp"])
            rows_by_series[fp.stem] = int(len(df))
        except Exception:
            try:
                rows_by_series[fp.stem] = int(len(pd.read_parquet(fp)))
            except Exception:
                continue

    if not rows_by_series:
        return {
            "readiness_status": "UNAVAILABLE",
            "current_1h_min_rows": None,
            "target_train_rows": int(target_train_rows),
            "estimated_days_to_train_window": None,
            "series_checked": 0,
            "rows_by_series": {},
        }

    min_rows = min(rows_by_series.values())
    remaining = max(0, int(target_train_rows) - min_rows)
    est_days = round(remaining / 24.0, 1)
    status = "READY_FOR_TRAIN" if min_rows >= int(target_train_rows) else "ACCUMULATING"
    return {
        "readiness_status": status,
        "current_1h_min_rows": int(min_rows),
        "target_train_rows": int(target_train_rows),
        "estimated_days_to_train_window": est_days,
        "series_checked": len(rows_by_series),
        "rows_by_series": rows_by_series,
    }


def _resolve_research_roots(
    intelligence_root: Path | str | None = None,
    lifecycle_dir: Path | str | None = None,
) -> tuple[Path, Path]:
    """Resolve (research_root, intel_root) honoring explicit overrides and JARVIS_STORAGE_ROOT."""
    if intelligence_root is not None:
        intel_root = Path(intelligence_root)
        # Support passing either .../intelligence or .../intelligence/external_research
        if intel_root.name.lower() == "external_research" and intel_root.parent.name.lower() == "intelligence":
            research_root = intel_root.parent.parent
        elif intel_root.name.lower() == "intelligence":
            research_root = intel_root.parent
        else:
            research_root = intel_root
        return research_root, intel_root

    if lifecycle_dir is not None:
        ld = Path(lifecycle_dir)
        research_root = ld.parent if ld.name == "neural_candidates" else ld
        return research_root, research_root / "intelligence"

    if os.environ.get("JARVIS_NEURAL_RESEARCH_ROOT", "").strip():
        research_root = resolve_default_research_root()
        return research_root, research_root / "intelligence"

    storage_root = get_storage_root()
    if storage_root is not None:
        research_root = storage_root / "research"
        return research_root, research_root / "intelligence"

    research_root = resolve_default_research_root()
    return research_root, research_root / "intelligence"


def _find_realized_outcomes_path(
    intel_root: Path,
    research_root: Path,
    explicit_path: Path | str | None,
) -> Path:
    if explicit_path is not None:
        return Path(explicit_path)
    candidates = (
        intel_root / "external_research" / "realized_outcomes_ledger.jsonl",
        intel_root / "realized_outcomes_ledger.jsonl",
        research_root / "intelligence" / "external_research" / "realized_outcomes_ledger.jsonl",
    )
    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


def _inspect_realized_outcomes_schema_audit(path: Path) -> dict[str, Any]:
    """Read-only audit of realized_outcomes_ledger.jsonl schema compatibility with FEATURES-v2.0.0."""
    raw_rows, err = _load_records_from_path(path)
    if raw_rows is None:
        return {
            "exists": False,
            "path": str(path),
            "raw_rows": 0,
            "has_explicit_v2_schema_rows": 0,
            "has_feature_dict_rows": 0,
            "schema_compatible_v2": False,
            "reason": err or "Outcomes ledger missing",
        }
    v2_schema_rows = 0
    feat_rows = 0
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        if _extract_schema_version(r) == FEATURE_SCHEMA_V2_VERSION:
            v2_schema_rows += 1
        if isinstance(r.get("features"), dict) and r["features"]:
            feat_rows += 1
    compat = bool(raw_rows) and (v2_schema_rows == len(raw_rows))
    reason = (
        "All rows carry FEATURES-v2.0.0 schema metadata"
        if compat
        else (
            f"Ledger has {len(raw_rows)} row(s) but {v2_schema_rows} carry explicit "
            f"{FEATURE_SCHEMA_V2_VERSION} metadata and {feat_rows} carry V2 feature vectors"
        )
    )
    return {
        "exists": True,
        "path": str(path),
        "raw_rows": len(raw_rows),
        "has_explicit_v2_schema_rows": v2_schema_rows,
        "has_feature_dict_rows": feat_rows,
        "schema_compatible_v2": compat,
        "reason": reason,
    }


def _evaluate_raw_ohlcv_bundle_chronologically(
    *,
    research_root: Path,
    model_id: str = "ni_crypto_resmlp_1h",
    model_version: str = "v1.0.0",
    horizon_bars: int = 4,
    round_trip_cost_bps: float = _DEFAULT_ROUND_TRIP_COST_BPS,
    tail_bars_per_symbol: int = 1200,
) -> dict[str, Any]:
    """Compute genuine post-holdout chronological V2 eval records via existing FeaturePipelineV2 & NeuralModelRegistry."""
    reg_dir = research_root / "artifacts" / "registered_neural_models"
    raw_dir = research_root / "datasets" / "raw"
    if not reg_dir.exists() or not raw_dir.exists():
        return {"ok": False, "reason": "Registered neural models or datasets/raw directory unavailable."}

    parquet_files = sorted(raw_dir.glob("CRYPTO_*_1h.parquet"))
    if not parquet_files:
        return {"ok": False, "reason": "No genuine CRYPTO_*_1h.parquet series found in datasets/raw."}

    reg = NeuralModelRegistry(base_dir=reg_dir)
    bundle = reg.load_safe_predictor(model_id, model_version)
    meta_holdout_end = _parse_utc_timestamp((bundle.metadata.holdout_period or {}).get("end"))
    fcols = list(bundle.preprocessor.feature_names)
    cal = bundle.calibrator

    eval_records: list[dict[str, Any]] = []
    symbols_used: list[str] = []
    eval_window_mode = "STRICT_POST_MODEL_HOLDOUT"

    for fp in parquet_files:
        raw_df = pd.read_parquet(fp)
        if raw_df.empty or "timestamp" not in raw_df.columns:
            continue
        df_sym = raw_df.copy()
        df_sym["timestamp"] = pd.to_datetime(df_sym["timestamp"], utc=True)
        df_sym = df_sym.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)
        if "is_closed" in df_sym.columns:
            df_sym = df_sym[df_sym["is_closed"].astype(bool)].reset_index(drop=True)
        if len(df_sym) > tail_bars_per_symbol:
            df_sym = df_sym.iloc[-tail_bars_per_symbol:].reset_index(drop=True)
        if len(df_sym) < 80:
            continue

        sym_name = fp.stem.replace("CRYPTO_", "CRYPTO:").replace("_1h", "")
        if _is_quarantined_row({"market": "CRYPTO", "symbol": sym_name}):
            continue

        feat_df = FeaturePipelineV2.compute_batch(
            df_sym,
            market="CRYPTO",
            timeframe="1h",
            include_volume=True,
            drop_warmup=True,
            allow_unclosed=False,
        )
        if feat_df.empty or not all(c in feat_df.columns for c in fcols):
            continue

        labeled_df = build_cost_adjusted_targets_v2(
            df_sym,
            feat_df,
            horizon_bars=horizon_bars,
            round_trip_cost_bps=round_trip_cost_bps,
            natr_barrier_mult=0.25,
        )
        if labeled_df.empty:
            continue

        if meta_holdout_end is not None:
            oos_df = labeled_df[labeled_df["timestamp"] > meta_holdout_end].reset_index(drop=True)
            if len(oos_df) < 10:
                eval_window_mode = "CHRONOLOGICAL_PURGED_HOLDOUT"
                split = ChronologicalPurgedSplitterV2.split(labeled_df, train_ratio=0.60, val_ratio=0.20, embargo_bars=horizon_bars)
                oos_df = labeled_df.iloc[split.holdout_idx].reset_index(drop=True)
        else:
            eval_window_mode = "CHRONOLOGICAL_PURGED_HOLDOUT"
            split = ChronologicalPurgedSplitterV2.split(labeled_df, train_ratio=0.60, val_ratio=0.20, embargo_bars=horizon_bars)
            oos_df = labeled_df.iloc[split.holdout_idx].reset_index(drop=True)

        if oos_df.empty:
            continue

        x_mat = bundle.preprocessor.transform(oos_df[fcols])
        raw_p = bundle.predictor.predict_proba(x_mat)
        if cal and cal.get("type") == "multinomial_log_prior_calibrator":
            probs = apply_linear_calibrator(
                raw_p,
                coef=np.asarray(cal["coef"], dtype=float),
                intercept=np.asarray(cal["intercept"], dtype=float),
            )
        else:
            probs = raw_p

        symbols_used.append(sym_name)
        for idx in range(len(oos_df)):
            row = oos_df.iloc[idx]
            p_vec = np.clip(np.asarray(probs[idx], dtype=float), 0.0, 1.0)
            p_sum = float(p_vec.sum())
            if p_sum <= 0.0 or not math.isfinite(p_sum):
                continue
            p_vec = p_vec / p_sum
            ts_iso = pd.Timestamp(row["timestamp"]).tz_convert("UTC").isoformat()
            end_iso = pd.Timestamp(row["label_end_timestamp"]).tz_convert("UTC").isoformat()
            eval_records.append(
                {
                    "prediction_id": f"s34_{model_id}_{sym_name.replace(':', '_')}_{ts_iso}",
                    "symbol": sym_name,
                    "market": "CRYPTO",
                    "timeframe": "1h",
                    "entry_timestamp_utc": ts_iso,
                    "realized_exit_timestamp_utc": end_iso,
                    "resolved_at_utc": end_iso,
                    "status": "RESOLVED",
                    "resolved": True,
                    "source": "EXTERNAL_PUBLIC_OHLCV_HISTORICAL",
                    "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
                    "regime": str(row.get("regime_v2", "UNKNOWN")),
                    "directional_probabilities": {
                        "sell": round(float(p_vec[0]), 6),
                        "neutral": round(float(p_vec[1]), 6),
                        "buy": round(float(p_vec[2]), 6),
                    },
                    "model_disagreement": 0.0,
                    "realized_return_bps_gross": round(float(row["fwd_return_gross"]) * 10000.0, 4),
                    "true_class": int(row["target_class"]),
                }
            )

    eval_records.sort(key=lambda r: (r["entry_timestamp_utc"], r["prediction_id"]))
    if not eval_records:
        return {"ok": False, "reason": "No eligible post-holdout V2 rows remained after feature & target construction."}

    return {
        "ok": True,
        "registry_dir": str(reg_dir),
        "model_id": model_id,
        "model_version": model_version,
        "architecture": str(bundle.metadata.architecture),
        "artifact_hash": bundle.metadata.artifact_hash,
        "model_holdout_end_utc": meta_holdout_end.isoformat() if meta_holdout_end is not None else None,
        "eval_window_mode": eval_window_mode,
        "symbols_used": symbols_used,
        "eval_records": eval_records,
        "horizon_bars": int(horizon_bars),
        "round_trip_cost_bps": float(round_trip_cost_bps),
    }


def evaluate_real_research_neural_candidate(
    *,
    intelligence_root: Path | str | None = None,
    realized_outcomes_path: Path | str | None = None,
    lifecycle_dir: Path | str | None = None,
    min_rows: int = 30,
) -> dict[str, Any]:
    """Evaluate & register a real research neural candidate from genuine historical observations.

    Zero synthetic data, zero auto-promotion, zero production models_store/ writes.
    Uses `prepare_eligible_neural_dataset()` on the realized outcomes ledger first, and
    if that ledger lacks FEATURES-v2.0.0 metadata/features, computes genuine V2 features
    from real `datasets/raw/CRYPTO_*_1h.parquet` via `FeaturePipelineV2` and evaluates
    the registered `NeuralModelRegistry` bundle strictly out-of-sample (chronological,
    post-holdout where available). If neither source yields valid data, registers an
    honest rejected record (`REJECTED_SCHEMA_MISMATCH` or `REJECTED_INSUFFICIENT_DATA`).
    """
    min_req = max(1, int(min_rows))
    research_root, intel_root = _resolve_research_roots(intelligence_root, lifecycle_dir)
    outcomes_path = _find_realized_outcomes_path(intel_root, research_root, realized_outcomes_path)
    out_lifecycle_dir = Path(lifecycle_dir) if lifecycle_dir is not None else _resolve_lifecycle_dir(None, for_write=False)
    if lifecycle_dir is None and intelligence_root is not None:
        out_lifecycle_dir = research_root / "neural_candidates"
    out_lifecycle_dir = assert_research_path_isolated(out_lifecycle_dir)

    positioning_readiness = _compute_positioning_readiness(research_root, target_train_rows=3000)
    ledger_audit = _inspect_realized_outcomes_schema_audit(outcomes_path)
    ledger_prep = prepare_eligible_neural_dataset(outcomes_path, min_rows=min_req)

    source_mode = ""
    candidate_spec: dict[str, Any]
    eval_records: list[dict[str, Any]]
    extra_blockers: list[str] = []
    symbols_used: list[str] = []
    eval_window_mode = "LEDGER_REALIZED_OUTCOMES"

    if ledger_prep["ready"] and ledger_audit["schema_compatible_v2"]:
        source_mode = "REALIZED_OUTCOMES_LEDGER_V2"
        eval_records = list(ledger_prep["eligible_records"])
        cid_base = "s34_real_ledger_v2_candidate"
        candidate_spec = {
            "model_id": "real_outcomes_ledger_eval",
            "model_version": "stage34",
            "architecture": "LEDGER_V2_EVAL",
            "market": "CRYPTO",
            "timeframe": "1h",
            "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
            "min_eval_rows": min_req,
            "round_trip_cost_bps": _DEFAULT_ROUND_TRIP_COST_BPS,
            "provenance": {
                "source": source_mode,
                "outcomes_path": str(outcomes_path),
                "positioning_readiness": positioning_readiness,
            },
        }
    else:
        raw_eval = _evaluate_raw_ohlcv_bundle_chronologically(research_root=research_root)
        if raw_eval["ok"]:
            source_mode = "REAL_RAW_OHLCV_V2_REGISTERED_BUNDLE"
            eval_records = list(raw_eval["eval_records"])
            symbols_used = list(raw_eval["symbols_used"])
            eval_window_mode = str(raw_eval["eval_window_mode"])
            cid_base = f"s34_{raw_eval['model_id']}_{raw_eval['model_version'].replace('.', '_')}"
            extra_blockers.append(
                f"realized_outcomes_ledger.jsonl skipped: {ledger_audit['reason']}"
            )
            candidate_spec = {
                "model_id": raw_eval["model_id"],
                "model_version": raw_eval["model_version"],
                "registry_dir": raw_eval["registry_dir"],
                "architecture": raw_eval["architecture"],
                "market": "CRYPTO",
                "timeframe": "1h",
                "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
                "min_eval_rows": min_req,
                "round_trip_cost_bps": raw_eval["round_trip_cost_bps"],
                "provenance": {
                    "source": source_mode,
                    "eval_window_mode": eval_window_mode,
                    "model_holdout_end_utc": raw_eval["model_holdout_end_utc"],
                    "symbols_used": symbols_used,
                    "horizon_bars": raw_eval["horizon_bars"],
                    "ledger_schema_audit": ledger_audit,
                    "positioning_readiness": positioning_readiness,
                },
            }
        elif ledger_audit["exists"] and ledger_audit["raw_rows"] > 0 and not ledger_audit["schema_compatible_v2"]:
            source_mode = "REALIZED_OUTCOMES_LEDGER_SCHEMA_REJECTED"
            eval_records = []
            cid_base = "s34_real_ledger_schema_rejected"
            extra_blockers.append(ledger_audit["reason"])
            extra_blockers.append(f"Raw V2 fallback unavailable: {raw_eval['reason']}")
            candidate_spec = {
                "model_id": "real_outcomes_ledger_eval",
                "model_version": "stage34",
                "architecture": "NONE",
                "market": "CRYPTO",
                "timeframe": "1h",
                "feature_schema_version": "UNVERSIONED_OUTCOMES_LEDGER",
                "min_eval_rows": min_req,
                "round_trip_cost_bps": _DEFAULT_ROUND_TRIP_COST_BPS,
                "provenance": {
                    "source": source_mode,
                    "outcomes_path": str(outcomes_path),
                    "ledger_schema_audit": ledger_audit,
                    "positioning_readiness": positioning_readiness,
                },
            }
        else:
            source_mode = "INSUFFICIENT_REAL_DATA"
            eval_records = list(ledger_prep["eligible_records"])
            cid_base = "s34_real_data_insufficient"
            extra_blockers.append(ledger_audit["reason"])
            extra_blockers.append(f"Raw V2 fallback unavailable: {raw_eval['reason']}")
            candidate_spec = {
                "model_id": "real_research_candidate",
                "model_version": "stage34",
                "architecture": "NONE",
                "market": "CRYPTO",
                "timeframe": "1h",
                "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
                "min_eval_rows": min_req,
                "round_trip_cost_bps": _DEFAULT_ROUND_TRIP_COST_BPS,
                "provenance": {
                    "source": source_mode,
                    "outcomes_path": str(outcomes_path),
                    "ledger_schema_audit": ledger_audit,
                    "positioning_readiness": positioning_readiness,
                },
            }

    if positioning_readiness["readiness_status"] == "ACCUMULATING":
        extra_blockers.append(
            f"Positioning 1h accumulating: {positioning_readiness['current_1h_min_rows']}/"
            f"{positioning_readiness['target_train_rows']} rows (~{positioning_readiness['estimated_days_to_train_window']}d remaining)"
        )

    # Immutable candidate ID: append UTC timestamp slug only if base ID already exists
    cid = cid_base
    if (out_lifecycle_dir / _CANDIDATES_DIRNAME / cid).exists():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        cid = f"{cid_base}_{stamp}"
    suffix_idx = 2
    while (out_lifecycle_dir / _CANDIDATES_DIRNAME / cid).exists():
        cid = f"{cid_base}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{suffix_idx}"
        suffix_idx += 1

    candidate_spec["candidate_id"] = cid
    reg_result = register_and_evaluate_candidate(
        candidate_spec,
        eval_records,
        lifecycle_dir=out_lifecycle_dir,
    )

    # Attach positioning_readiness + ledger audit notes cleanly to returned view
    # (candidate_record.json already stores both inside immutable `provenance` and stays hash-valid)
    summary = get_neural_candidate_lifecycle_summary(lifecycle_dir=out_lifecycle_dir)
    combined_blockers = list(reg_result.get("blockers") or [])
    for b in extra_blockers:
        if b not in combined_blockers:
            combined_blockers.append(b)

    return {
        "ok": True,
        "candidate_id": reg_result["candidate_id"],
        "model_id": reg_result["model_id"],
        "model_version": reg_result["model_version"],
        "architecture": reg_result["architecture"],
        "status": reg_result["status"],
        "evaluation_source": source_mode,
        "eval_window_mode": eval_window_mode,
        "symbols_used": symbols_used,
        "feature_schema_version": reg_result["feature_schema_version"],
        "artifact_sha256": reg_result["artifact_sha256"],
        "artifact_hash_source": reg_result["artifact_hash_source"],
        "oos_metrics": reg_result["oos_metrics"],
        "uncertainty_metrics": reg_result["uncertainty_metrics"],
        "ledger_schema_audit": ledger_audit,
        "positioning_readiness": positioning_readiness,
        "lifecycle_dir": str(out_lifecycle_dir),
        "lifecycle_summary": summary,
        "blockers": combined_blockers,
        "neural_shadow_enabled": bool(settings.ENABLE_NEURAL_SHADOW),
        "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
        "production_models_modified": False,
    }
