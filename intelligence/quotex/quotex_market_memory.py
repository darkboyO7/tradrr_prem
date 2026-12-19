"""Persistent Historical Market Memory Engine for JARVIS Quotex (Phase 2).

Maintains strictly track-isolated, append-only JSONL memories for OTC vs NON_OTC
Quotex markets and provides strictly causal, burst-deduplicated k-NN state
retrieval and empirical pattern telemetry:
- Zero cross-track leakage: `quotex_memory_otc.jsonl` vs `quotex_memory_non_otc.jsonl`.
- Zero future information leakage: strictly requires BOTH `bar_timestamp_utc <= query_cutoff_utc`
  and `resolved_at_utc <= query_cutoff_utc`.
- Temporal + vector cluster deduplication (`1 / sqrt(cluster_count)` weight decay and
  `<= 0.25` single-cluster cap) with Kish Effective Sample Size `ESS = (sum w)^2 / sum(w^2)`.
- Honest genuine-only filtering by default (`genuine_only=True`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any

from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_quotex_import_dir,
    resolve_storage_path,
)
from intelligence.quotex.quotex_instruments import QuotexOTCClassification, _strip_quotex_prefix
from market_data.providers.quotex.importer import _TIMEFRAME_SECONDS

if TYPE_CHECKING:
    from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider

MEMORY_VECTOR_FEATURES: tuple[str, ...] = (
    "rsi_norm",
    "adx_strength_norm",
    "momentum_score",
    "structural_net_bias",
    "volatility_ratio_norm",
    "bb_position_norm",
    "channel_position_norm",
    "range_compression_norm",
    "pullback_depth_norm",
    "clv_last",
    "streak_norm",
    "signed_reversal_pressure",
    "regime_stability_norm",
    "pattern_bias_norm",
)

_MAX_CLUSTER_REP_VECS = 24
_BURST_COSINE_THRESHOLD = 0.996
_MAX_SINGLE_CLUSTER_WEIGHT_SHARE = 0.25

_BULLISH_PATTERN_MARKERS: tuple[str, ...] = (
    "BULL",
    "BUY",
    "LONG",
    "HAMMER",
    "MORNING",
    "SOLDIER",
    "DOUBLE_BOTTOM",
    "CUP_AND_HANDLE",
    "DEMAND",
    "PIERCING",
    "ASCENDING",
    "SUPPORT_BOUNCE",
    "GOLDEN_CROSS",
    "INVERSE_HEAD",
)
_BEARISH_PATTERN_MARKERS: tuple[str, ...] = (
    "BEAR",
    "SELL",
    "SHORT",
    "SHOOTING",
    "EVENING",
    "HANGING",
    "CROWS",
    "DARK_CLOUD",
    "DOUBLE_TOP",
    "SUPPLY",
    "DESCENDING",
    "RESISTANCE_REJECT",
    "DEATH_CROSS",
)


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Parse value to finite float, returning default for None/bool/non-finite values."""
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _clip(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _parse_utc(value: datetime | str | None) -> datetime | None:
    """Parse ISO-8601 string or datetime into timezone-aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _normalize_track(otc_classification: QuotexOTCClassification | str) -> str:
    """Validate and normalize Quotex track strictly to 'OTC' or 'NON_OTC'."""
    if isinstance(otc_classification, QuotexOTCClassification):
        val = otc_classification.value
    else:
        val = str(otc_classification or "").strip().upper()
    if val not in ("OTC", "NON_OTC"):
        raise ValueError(
            f"Unsupported otc_classification '{otc_classification}': must be strictly 'OTC' or 'NON_OTC'."
        )
    return val


def _extract_pattern_bias(pattern_summary: dict[str, Any] | None) -> float:
    """Extract bounded signed directional bias [-1, 1] from an optional pattern summary."""
    if not isinstance(pattern_summary, dict) or not pattern_summary:
        return 0.0

    for key in (
        "pattern_net_bias",
        "net_pattern_bias",
        "net_bias",
        "composite_bias",
        "directional_bias",
        "bias",
        "net_score",
    ):
        if key in pattern_summary and pattern_summary[key] is not None:
            val = _safe_float(pattern_summary[key], float("nan"))
            if math.isfinite(val):
                return _clip(val, -1.0, 1.0)

    if "bullish_score" in pattern_summary or "bearish_score" in pattern_summary:
        bull = _safe_float(pattern_summary.get("bullish_score"), 0.0)
        bear = _safe_float(pattern_summary.get("bearish_score"), 0.0)
        return _clip(bull - bear, -1.0, 1.0)

    if "bullish_strength" in pattern_summary or "bearish_strength" in pattern_summary:
        bull = _safe_float(pattern_summary.get("bullish_strength"), 0.0)
        bear = _safe_float(pattern_summary.get("bearish_strength"), 0.0)
        return _clip(bull - bear, -1.0, 1.0)

    dom_dir_raw = pattern_summary.get("dominant_direction", pattern_summary.get("direction"))
    if dom_dir_raw is not None:
        dir_sign = 0.0
        if isinstance(dom_dir_raw, (int, float)) and not isinstance(dom_dir_raw, bool):
            dir_sign = 1.0 if dom_dir_raw > 0 else (-1.0 if dom_dir_raw < 0 else 0.0)
        else:
            s_dir = str(dom_dir_raw).strip().upper()
            if s_dir in ("BULL", "BULLISH", "BUY", "UP", "LONG"):
                dir_sign = 1.0
            elif s_dir in ("BEAR", "BEARISH", "SELL", "DOWN", "SHORT"):
                dir_sign = -1.0
        if dir_sign != 0.0:
            strength = _safe_float(
                pattern_summary.get(
                    "dominant_strength",
                    pattern_summary.get("strength", pattern_summary.get("confidence", 0.5)),
                ),
                0.5,
            )
            return _clip(dir_sign * _clip(abs(strength), 0.0, 1.0), -1.0, 1.0)

    if "bullish_count" in pattern_summary or "bearish_count" in pattern_summary:
        bull_c = max(0.0, _safe_float(pattern_summary.get("bullish_count"), 0.0))
        bear_c = max(0.0, _safe_float(pattern_summary.get("bearish_count"), 0.0))
        total_c = bull_c + bear_c
        return _clip((bull_c - bear_c) / total_c, -1.0, 1.0) if total_c > 0.0 else 0.0

    return 0.0


def extract_market_state_vector(
    structure_snapshot: dict[str, Any],
    pattern_summary: dict[str, Any] | None = None,
) -> list[float]:
    """Build the 14-dimensional scale-invariant, bounded market state vector in [-1.0, 1.0]."""
    snap = structure_snapshot if isinstance(structure_snapshot, dict) else {}

    rsi = _safe_float(snap.get("rsi_14"), 50.0)
    adx = _safe_float(snap.get("adx_14"), 20.0)
    momentum = _safe_float(snap.get("momentum_score"), 0.0)
    net_bias = _safe_float(snap.get("structural_net_bias"), 0.0)
    vol_ratio = _safe_float(snap.get("volatility_ratio_14_50"), 1.0)
    bb_pct_b = _safe_float(snap.get("bb_pct_b"), 0.5)
    channel_pos = _safe_float(snap.get("range_in_channel"), 0.5)
    range_comp = _safe_float(snap.get("range_compression_10_40"), 0.5)
    pullback_atr = _safe_float(snap.get("pullback_depth_atr"), 0.0)
    clv_last = _safe_float(snap.get("clv_last"), 0.0)
    streak = _safe_float(snap.get("consecutive_streak"), 0.0)
    rev_prob = _clip(_safe_float(snap.get("reversal_probability"), 0.0), 0.0, 1.0)
    rev_dir = _clip(_safe_float(snap.get("reversal_direction"), 0.0), -1.0, 1.0)
    stability = _clip(_safe_float(snap.get("regime_stability_score"), 0.5), 0.0, 1.0)
    pat_bias = _extract_pattern_bias(pattern_summary)

    raw_vec = (
        _clip((rsi - 50.0) / 50.0, -1.0, 1.0),
        _clip((adx - 20.0) / 30.0, -1.0, 1.0),
        _clip(momentum, -1.0, 1.0),
        _clip(net_bias, -1.0, 1.0),
        _clip(math.tanh((vol_ratio - 1.0) * 1.5), -1.0, 1.0),
        _clip((bb_pct_b - 0.5) * 2.0, -1.0, 1.0),
        _clip((channel_pos - 0.5) * 2.0, -1.0, 1.0),
        _clip((range_comp - 0.5) * 2.0, -1.0, 1.0),
        _clip(pullback_atr / 3.0, -1.0, 1.0),
        _clip(clv_last, -1.0, 1.0),
        _clip(streak / 5.0, -1.0, 1.0),
        _clip(rev_dir * rev_prob, -1.0, 1.0),
        _clip((stability - 0.5) * 2.0, -1.0, 1.0),
        _clip(pat_bias, -1.0, 1.0),
    )
    return [round(v, 6) for v in raw_vec]


def _clean_state_vector(state_vector: Sequence[float]) -> list[float]:
    """Validate and sanitize a state vector into finite floats."""
    if not isinstance(state_vector, Sequence) or isinstance(state_vector, (str, bytes)):
        raise ValueError("state_vector must be a non-empty sequence of numbers.")
    cleaned = [round(_safe_float(v, 0.0), 6) for v in state_vector]
    if not cleaned:
        raise ValueError("state_vector must not be empty.")
    return cleaned


def _unit_vector(vec: Sequence[float]) -> tuple[float, ...] | None:
    """Return L2-normalized tuple or None when norm is effectively zero."""
    sq_sum = 0.0
    vals: list[float] = []
    for raw in vec:
        v = _safe_float(raw, 0.0)
        vals.append(v)
        sq_sum += v * v
    norm = math.sqrt(sq_sum)
    if norm <= 1e-12 or not math.isfinite(norm):
        return None
    inv = 1.0 / norm
    return tuple(v * inv for v in vals)


def _cosine_similarity_unit(u1: tuple[float, ...] | None, u2: tuple[float, ...] | None) -> float:
    """Compute bounded cosine similarity between pre-normalized unit vectors."""
    if u1 is None or u2 is None or len(u1) != len(u2):
        return 0.0
    dot = sum(a * b for a, b in zip(u1, u2))
    return _clip(dot, -1.0, 1.0)


def _infer_pattern_polarity(pattern_id: str) -> int:
    """Infer directional polarity (+1 bullish, -1 bearish, 0 neutral) from pattern identifier."""
    p_up = str(pattern_id or "").strip().upper()
    if not p_up:
        return 0
    is_bull = any(tok in p_up for tok in _BULLISH_PATTERN_MARKERS)
    is_bear = any(tok in p_up for tok in _BEARISH_PATTERN_MARKERS)
    if is_bull and not is_bear:
        return 1
    if is_bear and not is_bull:
        return -1
    return 0


def _aggregate_pattern_stats(
    rows: list[dict[str, Any]],
    *,
    consensus_direction: int = 0,
) -> dict[str, dict[str, Any]]:
    """Aggregate empirical outcome telemetry per dominant_pattern_id."""
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "up_count": 0, "down_count": 0, "flat_count": 0, "ret_sum": 0.0}
    )

    for row in rows:
        raw_pats = row.get("dominant_pattern_ids") or []
        if not isinstance(raw_pats, list):
            continue
        seen_in_row: set[str] = set()
        out_dir = int(row.get("outcome_direction", 0) or 0)
        ret_pct = _safe_float(row.get("forward_return_pct"), 0.0)
        for p in raw_pats:
            pid = str(p or "").strip()
            if not pid or pid in seen_in_row:
                continue
            seen_in_row.add(pid)
            bucket = grouped[pid]
            bucket["n"] += 1
            bucket["ret_sum"] += ret_pct
            if out_dir > 0:
                bucket["up_count"] += 1
            elif out_dir < 0:
                bucket["down_count"] += 1
            else:
                bucket["flat_count"] += 1

    stats: dict[str, dict[str, Any]] = {}
    for pid in sorted(grouped.keys()):
        b = grouped[pid]
        n = b["n"]
        up_c = b["up_count"]
        dn_c = b["down_count"]
        fl_c = b["flat_count"]

        polarity = _infer_pattern_polarity(pid)
        if polarity != 0:
            eff_dir = polarity
        elif consensus_direction != 0:
            eff_dir = consensus_direction
        else:
            eff_dir = 1 if up_c > dn_c else (-1 if dn_c > up_c else 0)

        if eff_dir > 0:
            wins = up_c
        elif eff_dir < 0:
            wins = dn_c
        else:
            wins = max(up_c, dn_c)

        emp_wr = (wins / n) if n > 0 else 0.0
        post_wr = (wins + 2.0) / (n + 4.0)
        stats[pid] = {
            "n": n,
            "wins": wins,
            "losses": n - wins,
            "up_count": up_c,
            "down_count": dn_c,
            "flat_count": fl_c,
            "expected_direction": eff_dir,
            "empirical_win_rate": round(emp_wr, 4),
            "posterior_win_rate": round(post_wr, 4),
            "mean_forward_return_pct": round(b["ret_sum"] / n, 5) if n > 0 else 0.0,
        }
    return stats


def _instruments_match(row_instrument: str, filter_instrument: str) -> bool:
    """Compare canonical or unprefixed Quotex symbols without cross-track coercion."""
    r_u = str(row_instrument or "").strip().upper()
    f_u = str(filter_instrument or "").strip().upper()
    if r_u == f_u:
        return True
    return _strip_quotex_prefix(r_u) == _strip_quotex_prefix(f_u)


def _cluster_candidates(candidates: list[dict[str, Any]]) -> None:
    """Assign transitive temporal+vector cluster IDs in-place (sorted by similarity DESC)."""
    clusters: list[dict[str, Any]] = []
    parent: list[int] = []

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> int:
        ra, rb = _find(a), _find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        parent[rb] = ra
        return ra

    for cand in candidates:
        c_inst = cand["_inst_key"]
        c_epoch = cand["_bar_epoch"]
        c_tf_sec = cand["_tf_sec"]
        c_unit = cand["_unit_vec"]

        matched_roots: list[int] = []
        for idx, cl in enumerate(clusters):
            if _find(idx) != idx:
                continue
            # Check cluster and any merged child buckets via active root membership
            is_match = False
            inst_times = cl["inst_times"].get(c_inst)
            if inst_times:
                for m_epoch, m_tf_sec in inst_times:
                    if abs(c_epoch - m_epoch) <= 2.0 * max(c_tf_sec, m_tf_sec):
                        is_match = True
                        break
            if not is_match and c_unit is not None:
                for rep_u in cl["rep_units"]:
                    if _cosine_similarity_unit(c_unit, rep_u) > _BURST_COSINE_THRESHOLD:
                        is_match = True
                        break
            if is_match:
                matched_roots.append(idx)

        if not matched_roots:
            new_cid = len(clusters)
            parent.append(new_cid)
            clusters.append(
                {
                    "inst_times": {c_inst: [(c_epoch, c_tf_sec)]},
                    "rep_units": [c_unit] if c_unit is not None else [],
                }
            )
            cand["_raw_cid"] = new_cid
        else:
            root = matched_roots[0]
            for other in matched_roots[1:]:
                prev_root, other_root = _find(root), _find(other)
                merged_root = _union(prev_root, other_root)
                donor = other_root if merged_root == prev_root else prev_root
                if donor != merged_root:
                    for inst_k, times in clusters[donor]["inst_times"].items():
                        clusters[merged_root]["inst_times"].setdefault(inst_k, []).extend(times)
                    for ru in clusters[donor]["rep_units"]:
                        if len(clusters[merged_root]["rep_units"]) < _MAX_CLUSTER_REP_VECS:
                            clusters[merged_root]["rep_units"].append(ru)
                    clusters[donor]["inst_times"].clear()
                    clusters[donor]["rep_units"].clear()
                root = merged_root

            root = _find(root)
            clusters[root]["inst_times"].setdefault(c_inst, []).append((c_epoch, c_tf_sec))
            if c_unit is not None and len(clusters[root]["rep_units"]) < _MAX_CLUSTER_REP_VECS:
                if all(_cosine_similarity_unit(c_unit, ru) <= 0.999 for ru in clusters[root]["rep_units"]):
                    clusters[root]["rep_units"].append(c_unit)
            cand["_raw_cid"] = root

    for cand in candidates:
        cand["cluster_id"] = _find(cand["_raw_cid"])


def _apply_cluster_weight_cap(selected: list[dict[str, Any]]) -> None:
    """Apply 1/sqrt(k_c) decay and <= 0.25 single-cluster share cap in-place."""
    cluster_members: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in selected:
        cluster_members[item["cluster_id"]].append(item)

    for members in cluster_members.values():
        k_c = len(members)
        decay = 1.0 / math.sqrt(k_c)
        for m in members:
            m["cluster_size"] = k_c
            m["weight"] = max(0.0, m["similarity"]) * decay

    cluster_weights: dict[int, float] = {
        cid: sum(m["weight"] for m in members) for cid, members in cluster_members.items()
    }
    total_weight = sum(cluster_weights.values())
    if total_weight <= 0.0:
        return

    n_clusters = len(cluster_weights)
    if n_clusters >= 4:
        capped_ids: set[int] = set()
        while True:
            uncapped_sum = sum(w for cid, w in cluster_weights.items() if cid not in capped_ids)
            denom = 1.0 - _MAX_SINGLE_CLUSTER_WEIGHT_SHARE * len(capped_ids)
            if denom <= 1e-9 or uncapped_sum <= 0.0:
                break
            cap_limit = _MAX_SINGLE_CLUSTER_WEIGHT_SHARE * (uncapped_sum / denom)
            newly_capped = [
                cid
                for cid, cw in cluster_weights.items()
                if cid not in capped_ids and cw > cap_limit + 1e-12
            ]
            if not newly_capped:
                break
            capped_ids.update(newly_capped)

        if capped_ids:
            uncapped_sum = sum(w for cid, w in cluster_weights.items() if cid not in capped_ids)
            denom = 1.0 - _MAX_SINGLE_CLUSTER_WEIGHT_SHARE * len(capped_ids)
            cap_limit = _MAX_SINGLE_CLUSTER_WEIGHT_SHARE * (uncapped_sum / max(denom, 1e-9))
            for cid in capped_ids:
                cw = cluster_weights[cid]
                if cw > 1e-12:
                    scale = cap_limit / cw
                    for m in cluster_members[cid]:
                        m["weight"] *= scale
    elif n_clusters in (2, 3):
        cap_limit = _MAX_SINGLE_CLUSTER_WEIGHT_SHARE * total_weight
        for cid, cw in cluster_weights.items():
            if cw > cap_limit + 1e-12:
                scale = cap_limit / cw
                for m in cluster_members[cid]:
                    m["weight"] *= scale


class QuotexMarketMemoryEngine:
    """Thread-safe, track-isolated persistent historical market memory engine."""

    def __init__(self, memory_dir: Path | str | None = None) -> None:
        self.memory_dir = resolve_storage_path(
            memory_dir,
            repo_default_path=PROD_DATA_DIR / "universe" / "quotex",
            priority_env_file_vars=("JARVIS_QUOTEX_IMPORT_DIR",),
            env_dir_resolver=get_quotex_import_dir,
        )
        assert_isolated_storage_write(self.memory_dir)
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.otc_memory_path = self.memory_dir / "quotex_memory_otc.jsonl"
        self.non_otc_memory_path = self.memory_dir / "quotex_memory_non_otc.jsonl"
        self._lock = threading.RLock()
        self._cache: dict[Path, tuple[tuple[int, int], list[dict[str, Any]], dict[str, dict[str, Any]]]] = {}

    @classmethod
    def for_provider(cls, provider: QuotexIntelligenceProvider) -> QuotexMarketMemoryEngine:
        return cls(memory_dir=provider.importer.storage_dir)

    def _track_path(self, track: str) -> Path:
        return self.otc_memory_path if track == "OTC" else self.non_otc_memory_path

    def _load_track_rows(self, path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Load JSONL track ledger with stat-validated caching under RLock."""
        with self._lock:
            if not path.exists():
                self._cache.pop(path, None)
                return [], {}
            st = path.stat()
            sig = (int(st.st_size), int(st.st_mtime_ns))
            cached = self._cache.get(path)
            if cached is not None and cached[0] == sig:
                return list(cached[1]), cached[2]

            rows: list[dict[str, Any]] = []
            by_id: dict[str, dict[str, Any]] = {}
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                mid = str(obj.get("memory_id") or "").strip()
                if not mid or mid in by_id:
                    continue
                r_vec = obj.get("state_vector")
                if isinstance(r_vec, list) and len(r_vec) == len(MEMORY_VECTOR_FEATURES):
                    obj["_unit_vec_cached"] = _unit_vector(r_vec)
                by_id[mid] = obj
                rows.append(obj)

            self._cache[path] = (sig, rows, by_id)
            return list(rows), by_id

    def record_resolved_observation(
        self,
        *,
        memory_id: str,
        instrument: str,
        otc_classification: QuotexOTCClassification | str,
        timeframe: str,
        horizon: str,
        regime: str,
        bar_timestamp_utc: str,
        resolved_at_utc: str,
        entry_price: float,
        exit_price: float,
        forward_return_pct: float,
        outcome_direction: int,
        state_vector: list[float],
        dominant_pattern_ids: list[str] | None = None,
        is_genuine_market_data: bool = False,
        provenance_tier: str = "UNKNOWN_PROVENANCE",
        volatility_state: str = "",
        liquidity_state: str = "",
        structure_state: str = "",
        mtf_confluence_state: str = "",
        multi_horizon_outcomes: dict[str, int] | None = None,
        regime_transition_state: str = "",
        expert_votes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Idempotently append a resolved observation strictly to its OTC or NON_OTC ledger."""
        mem_id = str(memory_id or "").strip()
        if not mem_id:
            raise ValueError("memory_id must be a non-empty string.")
        track = _normalize_track(otc_classification)
        target_path = self._track_path(track)
        assert_isolated_storage_write(target_path)

        inst_clean = str(instrument or "").strip().upper()
        if not inst_clean:
            raise ValueError("instrument must be a non-empty string.")
        bar_dt = _parse_utc(bar_timestamp_utc)
        res_dt = _parse_utc(resolved_at_utc)
        if bar_dt is None or res_dt is None:
            raise ValueError("bar_timestamp_utc and resolved_at_utc must be valid ISO-8601 timestamps.")

        entry_px = float(entry_price)
        exit_px = float(exit_price)
        fwd_ret = float(forward_return_pct)
        if not (math.isfinite(entry_px) and entry_px > 0.0 and math.isfinite(exit_px) and exit_px > 0.0):
            raise ValueError("entry_price and exit_price must be finite positive numbers.")
        if not math.isfinite(fwd_ret):
            raise ValueError("forward_return_pct must be finite.")

        out_dir = 1 if int(outcome_direction) > 0 else (-1 if int(outcome_direction) < 0 else 0)
        vec_clean = _clean_state_vector(state_vector)

        pat_ids: list[str] = []
        seen_pats: set[str] = set()
        for raw_p in dominant_pattern_ids or []:
            p_str = str(raw_p or "").strip()
            if p_str and p_str not in seen_pats:
                seen_pats.add(p_str)
                pat_ids.append(p_str)

        prov_clean = str(provenance_tier or "UNKNOWN_PROVENANCE").strip() or "UNKNOWN_PROVENANCE"
        if prov_clean in ("TEST_FIXTURE", "UNKNOWN_PROVENANCE"):
            is_gen_clean = False
        else:
            is_gen_clean = bool(is_genuine_market_data)

        record: dict[str, Any] = {
            "memory_id": mem_id,
            "instrument": inst_clean,
            "otc_classification": track,
            "timeframe": str(timeframe or "5m").strip().lower(),
            "horizon": str(horizon or "1h").strip().lower(),
            "regime": str(regime or "UNKNOWN").strip().upper(),
            "volatility_state": str(volatility_state or "").strip().upper(),
            "liquidity_state": str(liquidity_state or "").strip().upper(),
            "structure_state": str(structure_state or "").strip().upper(),
            "mtf_confluence_state": str(mtf_confluence_state or "").strip().upper(),
            "regime_transition_state": str(regime_transition_state or "").strip().upper(),
            "bar_timestamp_utc": bar_dt.isoformat(),
            "resolved_at_utc": res_dt.isoformat(),
            "entry_price": round(entry_px, 8),
            "exit_price": round(exit_px, 8),
            "forward_return_pct": round(fwd_ret, 6),
            "outcome_direction": out_dir,
            "multi_horizon_outcomes": dict(multi_horizon_outcomes or {}),
            "expert_votes": dict(expert_votes or {}),
            "state_vector": vec_clean,
            "dominant_pattern_ids": pat_ids,
            "is_genuine_market_data": is_gen_clean,
            "provenance_tier": prov_clean,
            "authenticity_tier": prov_clean,
        }

        with self._lock:
            rows, by_id = self._load_track_rows(target_path)
            existing = by_id.get(mem_id)
            if existing is not None:
                return dict(existing)

            self.memory_dir.mkdir(parents=True, exist_ok=True)
            with target_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

            record_mem = dict(record)
            record_mem["_unit_vec_cached"] = _unit_vector(vec_clean)
            rows.append(record_mem)
            by_id[mem_id] = record_mem
            st = target_path.stat()
            self._cache[target_path] = ((int(st.st_size), int(st.st_mtime_ns)), rows, by_id)

        return dict(record)

    def retrieve_similar_states(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        state_vector: list[float],
        query_cutoff_utc: datetime,
        instrument: str | None = None,
        timeframe: str | None = None,
        horizon: str | None = None,
        regime: str | None = None,
        volatility_state: str | None = None,
        liquidity_state: str | None = None,
        mtf_confluence_state: str | None = None,
        top_k: int = 12,
        min_similarity: float = 0.72,
        genuine_only: bool = True,
    ) -> dict[str, Any]:
        """Retrieve strictly causal, burst-deduplicated historical states matching query vector."""
        track = _normalize_track(otc_classification)
        cutoff_dt = _parse_utc(query_cutoff_utc)
        if cutoff_dt is None:
            raise ValueError("query_cutoff_utc must be a valid datetime.")

        q_vec = _clean_state_vector(state_vector)
        q_unit = _unit_vector(q_vec)
        q_dim = len(q_vec)

        empty_result: dict[str, Any] = {
            "otc_classification": track,
            "query_cutoff_utc": cutoff_dt.isoformat(),
            "match_count": 0,
            "total_candidates_matched": 0,
            "cluster_count": 0,
            "effective_sample_size": 0.0,
            "up_prob": 0.0,
            "down_prob": 0.0,
            "flat_prob": 0.0,
            "mean_forward_return_pct": 0.0,
            "memory_edge_bias": 0.0,
            "memory_confidence": 0.0,
            "profitable_patterns": [],
            "unsuccessful_patterns": [],
            "pattern_win_rates": {},
            "top_matches": [],
        }

        if top_k <= 0 or q_unit is None:
            return empty_result

        tf_filter = str(timeframe).strip().lower() if timeframe else None
        hz_filter = str(horizon).strip().lower() if horizon else None
        reg_filter = str(regime).strip().upper() if regime else None
        inst_filter = str(instrument).strip().upper() if instrument else None

        vol_filter = str(volatility_state).strip().upper() if volatility_state else None
        liq_filter = str(liquidity_state).strip().upper() if liquidity_state else None
        mtf_filter = str(mtf_confluence_state).strip().upper() if mtf_confluence_state else None

        rows, _ = self._load_track_rows(self._track_path(track))
        passing: list[dict[str, Any]] = []

        for row in rows:
            if genuine_only and (
                not bool(row.get("is_genuine_market_data", False))
                or str(row.get("provenance_tier", "UNKNOWN_PROVENANCE")) in ("TEST_FIXTURE", "UNKNOWN_PROVENANCE")
            ):
                continue

            # Strict track check inside file as defense-in-depth
            if str(row.get("otc_classification", "")).strip().upper() != track:
                continue

            # Zero future information leakage: BOTH bar formation and resolution <= cutoff
            bar_dt = _parse_utc(row.get("bar_timestamp_utc"))
            res_dt = _parse_utc(row.get("resolved_at_utc"))
            if bar_dt is None or res_dt is None or bar_dt > cutoff_dt or res_dt > cutoff_dt:
                continue

            row_inst = str(row.get("instrument", "")).strip().upper()
            if inst_filter and not _instruments_match(row_inst, inst_filter):
                continue
            row_tf = str(row.get("timeframe", "")).strip().lower()
            if tf_filter and row_tf != tf_filter:
                continue
            row_hz = str(row.get("horizon", "")).strip().lower()
            if hz_filter and row_hz != hz_filter:
                continue
            row_reg = str(row.get("regime", "")).strip().upper()
            if reg_filter and row_reg != reg_filter:
                continue

            r_unit = row.get("_unit_vec_cached")
            if r_unit is None:
                r_vec = row.get("state_vector")
                if not isinstance(r_vec, list) or len(r_vec) != q_dim:
                    continue
                r_unit = _unit_vector(r_vec)
            raw_sim = _cosine_similarity_unit(q_unit, r_unit)
            if raw_sim < min_similarity:
                continue

            # Bounded context-alignment adjustments (+<= 0.03 total)
            ctx_bonus = 0.0
            if vol_filter and str(row.get("volatility_state", "")).upper() == vol_filter:
                ctx_bonus += 0.01
            if liq_filter and str(row.get("liquidity_state", "")).upper() == liq_filter:
                ctx_bonus += 0.01
            if mtf_filter and str(row.get("mtf_confluence_state", "")).upper() == mtf_filter:
                ctx_bonus += 0.01
            sim = min(1.0, raw_sim + ctx_bonus)

            passing.append(
                {
                    "row": row,
                    "similarity": sim,
                    "_inst_key": _strip_quotex_prefix(row_inst),
                    "_bar_epoch": bar_dt.timestamp(),
                    "_tf_sec": float(_TIMEFRAME_SECONDS.get(row_tf, 300)),
                    "_unit_vec": r_unit,
                }
            )

        if not passing:
            return empty_result

        passing.sort(key=lambda c: (-c["similarity"], -c["_bar_epoch"], str(c["row"].get("memory_id", ""))))
        _cluster_candidates(passing)

        # Rank progressively by similarity / sqrt(rank_in_cluster) so bursts cannot crowd out diverse clusters
        cluster_rank: dict[int, int] = defaultdict(int)
        for cand in passing:
            cid = cand["cluster_id"]
            cluster_rank[cid] += 1
            cand["_rank_score"] = cand["similarity"] / math.sqrt(cluster_rank[cid])

        passing.sort(
            key=lambda c: (-c["_rank_score"], -c["similarity"], -c["_bar_epoch"], str(c["row"].get("memory_id", "")))
        )
        selected = passing[:top_k]
        _apply_cluster_weight_cap(selected)

        sum_w = sum(m["weight"] for m in selected)
        sum_w2 = sum(m["weight"] * m["weight"] for m in selected)
        ess = (sum_w * sum_w / sum_w2) if sum_w2 > 1e-18 else 0.0

        if sum_w > 1e-18:
            up_w = sum(m["weight"] for m in selected if int(m["row"].get("outcome_direction", 0) or 0) > 0)
            dn_w = sum(m["weight"] for m in selected if int(m["row"].get("outcome_direction", 0) or 0) < 0)
            fl_w = sum(m["weight"] for m in selected if int(m["row"].get("outcome_direction", 0) or 0) == 0)
            up_prob = up_w / sum_w
            dn_prob = dn_w / sum_w
            fl_prob = fl_w / sum_w
            mean_ret = sum(m["weight"] * _safe_float(m["row"].get("forward_return_pct"), 0.0) for m in selected) / sum_w
            mean_sim = sum(m["weight"] * m["similarity"] for m in selected) / sum_w
        else:
            up_prob = dn_prob = fl_prob = mean_ret = mean_sim = 0.0

        edge_bias = up_prob - dn_prob
        ess_factor = ess / (ess + 4.0)
        sim_factor = _clip(mean_sim, 0.0, 1.0)
        mem_conf = _clip(ess_factor * sim_factor * (0.35 + 0.65 * abs(edge_bias)), 0.0, 1.0)

        consensus_dir = 1 if up_prob > dn_prob + 1e-6 else (-1 if dn_prob > up_prob + 1e-6 else 0)
        selected_rows = [m["row"] for m in selected]
        pat_stats = _aggregate_pattern_stats(selected_rows, consensus_direction=consensus_dir)
        pattern_win_rates = {pid: st["empirical_win_rate"] for pid, st in pat_stats.items()}
        profitable_patterns = [
            pid for pid, st in pat_stats.items() if st["n"] >= 2 and st["empirical_win_rate"] > 0.55
        ]
        unsuccessful_patterns = [
            pid for pid, st in pat_stats.items() if st["n"] >= 2 and st["empirical_win_rate"] < 0.45
        ]

        top_matches: list[dict[str, Any]] = []
        for m in selected:
            r = m["row"]
            top_matches.append(
                {
                    "memory_id": r["memory_id"],
                    "instrument": r["instrument"],
                    "timeframe": r["timeframe"],
                    "horizon": r["horizon"],
                    "regime": r["regime"],
                    "bar_timestamp_utc": r["bar_timestamp_utc"],
                    "resolved_at_utc": r["resolved_at_utc"],
                    "similarity": round(m["similarity"], 4),
                    "weight": round(m["weight"], 6),
                    "cluster_id": m["cluster_id"],
                    "cluster_size": m["cluster_size"],
                    "outcome_direction": int(r["outcome_direction"]),
                    "forward_return_pct": float(r["forward_return_pct"]),
                    "dominant_pattern_ids": list(r.get("dominant_pattern_ids") or []),
                    "is_genuine_market_data": bool(r.get("is_genuine_market_data", False)),
                    "provenance_tier": str(r.get("provenance_tier", "UNKNOWN_PROVENANCE")),
                }
            )

        # Stage 10 Behavioral Memory: track transition distribution & per-expert conditional accuracy
        trans_counts: dict[str, int] = defaultdict(int)
        expert_acc_buckets: dict[str, list[int]] = defaultdict(list)
        for m in selected:
            r = m["row"]
            rt = str(r.get("regime_transition_state") or "UNSPECIFIED").upper()
            trans_counts[rt] += 1
            actual_dir = int(r.get("outcome_direction", 0) or 0)
            ev_map = r.get("expert_votes")
            if isinstance(ev_map, dict) and actual_dir != 0:
                for ek, ev_info in ev_map.items():
                    if not isinstance(ev_info, dict):
                        continue
                    ed = int(ev_info.get("direction", 0) or 0)
                    if ed != 0:
                        expert_acc_buckets[str(ek)].append(1 if ed == actual_dir else 0)

        expert_perf_summary: dict[str, dict[str, Any]] = {}
        for ek, hits in sorted(expert_acc_buckets.items()):
            nh = len(hits)
            ch = int(sum(hits))
            expert_perf_summary[ek] = {
                "n": nh,
                "correct": ch,
                "accuracy_pct": round(100.0 * ch / nh, 2) if nh > 0 else 0.0,
                "smoothed_accuracy": round((ch + 2.0) / (nh + 4.0), 4),
            }

        distinct_clusters = len({m["cluster_id"] for m in selected})
        return {
            "otc_classification": track,
            "query_cutoff_utc": cutoff_dt.isoformat(),
            "match_count": len(selected),
            "total_candidates_matched": len(passing),
            "cluster_count": distinct_clusters,
            "effective_sample_size": round(ess, 4),
            "up_prob": round(up_prob, 4),
            "down_prob": round(dn_prob, 4),
            "flat_prob": round(fl_prob, 4),
            "mean_forward_return_pct": round(mean_ret, 5),
            "memory_edge_bias": round(edge_bias, 4),
            "memory_confidence": round(mem_conf, 4),
            "profitable_patterns": profitable_patterns,
            "unsuccessful_patterns": unsuccessful_patterns,
            "pattern_win_rates": pattern_win_rates,
            "regime_transition_distribution": dict(trans_counts),
            "expert_performance_summary": expert_perf_summary,
            "top_matches": top_matches,
        }

    def get_pattern_empirical_stats(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        query_cutoff_utc: datetime | None = None,
        genuine_only: bool = True,
    ) -> dict[str, dict[str, Any]]:
        """Return empirical per-pattern statistics strictly isolated to OTC or NON_OTC track."""
        track = _normalize_track(otc_classification)
        cutoff_dt = _parse_utc(query_cutoff_utc) if query_cutoff_utc is not None else None
        rows, _ = self._load_track_rows(self._track_path(track))

        filtered: list[dict[str, Any]] = []
        for row in rows:
            if genuine_only and not bool(row.get("is_genuine_market_data", False)):
                continue
            if str(row.get("otc_classification", "")).strip().upper() != track:
                continue
            if cutoff_dt is not None:
                bar_dt = _parse_utc(row.get("bar_timestamp_utc"))
                res_dt = _parse_utc(row.get("resolved_at_utc"))
                if bar_dt is None or res_dt is None or bar_dt > cutoff_dt or res_dt > cutoff_dt:
                    continue
            filtered.append(row)

        return _aggregate_pattern_stats(filtered, consensus_direction=0)

    def _summarize_track(self, track: str) -> dict[str, Any]:
        rows, _ = self._load_track_rows(self._track_path(track))
        genuine = 0
        up_c = 0
        dn_c = 0
        fl_c = 0
        instruments: set[str] = set()
        timeframes: set[str] = set()
        regimes: set[str] = set()
        min_bar: datetime | None = None
        max_bar: datetime | None = None

        for row in rows:
            if bool(row.get("is_genuine_market_data", False)):
                genuine += 1
            d = int(row.get("outcome_direction", 0) or 0)
            if d > 0:
                up_c += 1
            elif d < 0:
                dn_c += 1
            else:
                fl_c += 1
            if row.get("instrument"):
                instruments.add(str(row["instrument"]))
            if row.get("timeframe"):
                timeframes.add(str(row["timeframe"]))
            if row.get("regime"):
                regimes.add(str(row["regime"]))
            b_dt = _parse_utc(row.get("bar_timestamp_utc"))
            if b_dt is not None:
                if min_bar is None or b_dt < min_bar:
                    min_bar = b_dt
                if max_bar is None or b_dt > max_bar:
                    max_bar = b_dt

        return {
            "total": len(rows),
            "genuine": genuine,
            "non_genuine": len(rows) - genuine,
            "instruments": sorted(instruments),
            "instrument_count": len(instruments),
            "timeframes": sorted(timeframes),
            "regimes": sorted(regimes),
            "up_count": up_c,
            "down_count": dn_c,
            "flat_count": fl_c,
            "earliest_bar_utc": min_bar.isoformat() if min_bar else None,
            "latest_bar_utc": max_bar.isoformat() if max_bar else None,
        }

    def get_memory_stats(self) -> dict[str, Any]:
        """Return track-separated memory storage statistics without cross-track mixing."""
        with self._lock:
            otc_stats = self._summarize_track("OTC")
            non_otc_stats = self._summarize_track("NON_OTC")
        return {
            "memory_dir": str(self.memory_dir),
            "otc_file": str(self.otc_memory_path),
            "non_otc_file": str(self.non_otc_memory_path),
            "total_observations": otc_stats["total"] + non_otc_stats["total"],
            "total_genuine_observations": otc_stats["genuine"] + non_otc_stats["genuine"],
            "otc": otc_stats,
            "non_otc": non_otc_stats,
        }

    def seed_from_genuine_bundle(
        self,
        *,
        profile: Any,
        df: Any,
        timeframe: str = "5m",
        horizon: str = "15m",
        provenance_tier: str = "UNKNOWN_PROVENANCE",
        is_genuine_market_data: bool = False,
        step_bars: int | None = None,
        max_new: int = 60,
    ) -> dict[str, Any]:
        """Causally extract non-overlapping genuine historical states into separated track memory.

        Never seeds non-genuine/test-fixture datasets. Every seeded memory stamps
        `resolved_at_utc` as the exact closed exit bar timestamp so later causal cutoff
        queries (`query_cutoff_utc < resolved_at_utc`) remain 100% leak-free.
        """
        if not bool(is_genuine_market_data):
            return {"seeded": 0, "skipped_existing": 0, "reason": "NON_GENUINE_DATA_REJECTED"}
        if df is None or len(df) < 40:
            return {"seeded": 0, "skipped_existing": 0, "reason": "INSUFFICIENT_BARS"}

        from datetime import timedelta
        from intelligence.quotex.quotex_features import parse_quotex_horizon_bars
        from intelligence.quotex.quotex_market_structure import analyze_quotex_market_structure
        from intelligence.quotex.quotex_pattern_engine import QuotexPatternEngine
        from market_data.providers.quotex.importer import _TIMEFRAME_SECONDS

        track = _normalize_track(getattr(profile, "otc_classification", "NON_OTC"))
        tf_clean = str(timeframe or "5m").strip().lower()
        hz_clean = str(horizon or "15m").strip().lower()
        hz_bars, _ = parse_quotex_horizon_bars(hz_clean, tf_clean)
        tf_sec = _TIMEFRAME_SECONDS.get(tf_clean, 300)
        stride = max(hz_bars + 1, int(step_bars or 4))

        target_path = self._track_path(track)
        with self._lock:
            _, by_id = self._load_track_rows(target_path)
            existing_ids = set(by_id.keys())

        pat_engine = QuotexPatternEngine()
        start_idx = max(30, len(df) - max_new * stride - hz_bars)
        seeded = 0
        skipped_existing = 0

        for idx in range(start_idx, len(df) - hz_bars, stride):
            df_slice = df.iloc[max(0, idx - 110) : idx + 1]
            bar_ts_raw = df_slice["timestamp"].iloc[-1]
            bar_ts_iso = bar_ts_raw.isoformat() if hasattr(bar_ts_raw, "isoformat") else str(bar_ts_raw)
            mem_id = f"qx_seed_{profile.canonical_symbol}_{tf_clean}_{hz_clean}_{bar_ts_iso}"
            if mem_id in existing_ids:
                skipped_existing += 1
                continue

            struct = analyze_quotex_market_structure(
                df_slice,
                otc_classification=profile.otc_classification,
            )
            if not struct.get("sufficient_data") or struct.get("is_market_unreliable"):
                continue

            pats = pat_engine.analyze_patterns(
                df_slice,
                instrument=profile.canonical_symbol,
                timeframe=tf_clean,
                otc_classification=profile.otc_classification,
                provenance_tier=provenance_tier,
                structure_snapshot=struct,
            )
            vec = extract_market_state_vector(struct, pats)
            entry_px = float(df_slice["close"].iloc[-1])
            exit_idx = idx + hz_bars
            exit_row = df.iloc[exit_idx]
            exit_px = float(exit_row["close"])
            if entry_px <= 0.0 or exit_px <= 0.0:
                continue

            exit_ts_raw = exit_row["timestamp"]
            exit_dt = _parse_utc(exit_ts_raw.isoformat() if hasattr(exit_ts_raw, "isoformat") else str(exit_ts_raw))
            if exit_dt is None:
                continue
            resolved_utc = (exit_dt + timedelta(seconds=tf_sec)).isoformat()
            fwd_ret = (exit_px - entry_px) / entry_px * 100.0
            out_dir = 1 if exit_px > entry_px else (-1 if exit_px < entry_px else 0)

            mh_outcomes: dict[str, int] = {}
            for cand_hz in ("5m", "15m", "30m", "1h"):
                cb_bars, _ = parse_quotex_horizon_bars(cand_hz, tf_clean)
                if idx + cb_bars < len(df):
                    c_ex = float(df.iloc[idx + cb_bars]["close"])
                    if c_ex > 0.0:
                        mh_outcomes[cand_hz] = 1 if c_ex > entry_px else (-1 if c_ex < entry_px else 0)

            self.record_resolved_observation(
                memory_id=mem_id,
                instrument=profile.canonical_symbol,
                otc_classification=track,
                timeframe=tf_clean,
                horizon=hz_clean,
                regime=str(struct.get("regime", "RANGING")),
                bar_timestamp_utc=bar_ts_iso,
                resolved_at_utc=resolved_utc,
                entry_price=entry_px,
                exit_price=exit_px,
                forward_return_pct=fwd_ret,
                outcome_direction=out_dir,
                state_vector=vec,
                dominant_pattern_ids=list(pats.get("dominant_pattern_ids") or []),
                is_genuine_market_data=True,
                provenance_tier=provenance_tier,
                volatility_state=str(struct.get("volatility_transition", "")),
                liquidity_state=str(struct.get("liquidity_state", "")),
                structure_state=str(struct.get("breakout_state", "")),
                regime_transition_state=str(struct.get("regime_transition_state", "")),
                multi_horizon_outcomes=mh_outcomes,
            )
            existing_ids.add(mem_id)
            seeded += 1
            if seeded >= max_new:
                break

        return {
            "seeded": seeded,
            "skipped_existing": skipped_existing,
            "track": track,
            "horizon": hz_clean,
            "reason": "OK" if seeded > 0 else "NO_NEW_CAUSAL_WINDOWS",
        }
