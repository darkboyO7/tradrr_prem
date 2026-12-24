"""Stage 09 — Dataset Readiness & Learning Management Intelligence for JARVIS Quotex.

Determines objectively—per instrument, per OTC/NON_OTC track, and across all learning
paradigms—whether imported market data and resolved outcomes satisfy strict quantity,
provenance (`VERIFIED_SOURCE` vs `USER_ATTESTED`), quality, class-balance, regime-coverage,
and chronological evaluation requirements before launching expensive training.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import Any

from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_data_quality import QuotexDataQualityEngine
from intelligence.quotex.quotex_data_validator import classify_series_provenance
from intelligence.quotex.quotex_instruments import QuotexOTCClassification, classify_quotex_instrument
from intelligence.quotex.quotex_market_memory import QuotexMarketMemoryEngine
from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence
from intelligence.quotex.quotex_provider import QUOTEX_ANALYSIS_TIMEFRAMES, QuotexIntelligenceProvider

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"

MIN_MEMORY_BARS = 45
MIN_UNSUP_RAW_BARS = 280
MIN_RL_RAW_BARS = 280
MIN_SUPERVISED_RAW_BARS = 380
MIN_MULTI_HORIZON_BARS = 300
MIN_CALIBRATION_OUTCOMES = 25
MIN_QUALITY_SCORE = 55.0
MAX_MISSING_PCT = 25.0

QUOTEX_READINESS_STATES: tuple[str, ...] = (
    "NO_DATA",
    "INSUFFICIENT_DATA",
    "DATA_VALIDATION_REQUIRED",
    "READY_FOR_RESEARCH",
    "READY_FOR_WALK_FORWARD",
    "INSUFFICIENT_GENUINE_OUTCOMES",
)


def _resolve_research_root(research_root: Path | str | None) -> Path:
    if research_root is not None:
        return Path(research_root)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "quotex_research"
    res_dir = get_research_dir()
    if res_dir is not None:
        return res_dir / "quotex"
    return DEFAULT_QUOTEX_RESEARCH_ROOT


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class QuotexDatasetReadinessEngine:
    """Evaluates Quotex market-data readiness and gates learning tasks by evidence."""

    def __init__(
        self,
        *,
        provider: QuotexIntelligenceProvider | None = None,
        evaluator: QuotexOutcomeEvaluator | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        self.evaluator = evaluator or QuotexOutcomeEvaluator.for_provider(self.provider)
        self.research_root = _resolve_research_root(research_root)
        assert_isolated_storage_write(self.research_root)
        self.readiness_dir = self.research_root / "dataset_readiness"
        assert_isolated_storage_write(self.readiness_dir)
        self.readiness_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_path = self.readiness_dir / "quotex_dataset_readiness.json"
        self._lock = threading.RLock()

    @staticmethod
    def _build_suitability(
        *,
        genuine_bars: int,
        verified_source_bars: int,
        user_attested_bars: int,
        resolved_dir: int,
        quality_score: float,
        missing_pct: float,
        up_ratio: float | None,
        timeframe_count: int,
        regime_count: int,
    ) -> tuple[dict[str, Any], list[str], str]:
        missing_reqs: list[str] = []
        balanced_ok = up_ratio is None or (0.22 <= up_ratio <= 0.78)
        qual_ok = genuine_bars == 0 or (quality_score >= MIN_QUALITY_SCORE and missing_pct <= MAX_MISSING_PCT)

        mem_ok = genuine_bars >= MIN_MEMORY_BARS and quality_score >= 45.0
        unsup_ok = genuine_bars >= MIN_UNSUP_RAW_BARS and qual_ok
        rl_ok = genuine_bars >= MIN_RL_RAW_BARS and qual_ok
        sup_ok = genuine_bars >= MIN_SUPERVISED_RAW_BARS and qual_ok and balanced_ok and quality_score >= 60.0
        mh_ok = (genuine_bars >= MIN_MULTI_HORIZON_BARS or timeframe_count >= 2) and qual_ok
        cal_ok = resolved_dir >= MIN_CALIBRATION_OUTCOMES
        chron_ok = genuine_bars >= MIN_SUPERVISED_RAW_BARS and qual_ok

        if genuine_bars == 0:
            missing_reqs.append("No VERIFIED_SOURCE or USER_ATTESTED bars available (only fixtures/unattested imports or empty store).")
        elif not qual_ok:
            missing_reqs.append(f"Data quality gate not met (quality={quality_score:.1f} < {MIN_QUALITY_SCORE}, missing={missing_pct:.1f}% > {MAX_MISSING_PCT}%).")
        else:
            if genuine_bars < MIN_MEMORY_BARS:
                missing_reqs.append(f"Need >= {MIN_MEMORY_BARS} clean genuine bars for Market Memory (have {genuine_bars}).")
            if genuine_bars < MIN_UNSUP_RAW_BARS:
                missing_reqs.append(f"Need >= {MIN_UNSUP_RAW_BARS} raw bars (>= ~60 post-warmup rows) for Unsupervised/RL research (have {genuine_bars}).")
            if genuine_bars < MIN_SUPERVISED_RAW_BARS:
                missing_reqs.append(f"Need >= {MIN_SUPERVISED_RAW_BARS} continuous genuine bars for purged 4-way Supervised chronological evaluation (have {genuine_bars}).")
            if not balanced_ok and up_ratio is not None:
                missing_reqs.append(f"Extreme class skew (up_ratio={up_ratio:.2f} outside [0.22, 0.78]) limits supervised generalization.")
        if resolved_dir < MIN_CALIBRATION_OUTCOMES:
            missing_reqs.append(f"Need >= {MIN_CALIBRATION_OUTCOMES} genuine resolved directional outcomes for calibration & adaptive trust (have {resolved_dir}).")
        if verified_source_bars == 0 and user_attested_bars > 0:
            missing_reqs.append("Data is USER_ATTESTED only; zero independently verified VERIFIED_SOURCE bars present.")

        if genuine_bars == 0:
            bottleneck = "PROVENANCE_UNVERIFIED"
        elif not qual_ok:
            bottleneck = "DATA_QUALITY_CORRUPTION"
        elif not sup_ok and (genuine_bars < MIN_SUPERVISED_RAW_BARS):
            bottleneck = "DATA_QUANTITY_INSUFFICIENT"
        elif not balanced_ok or (regime_count < 2 and resolved_dir >= 10):
            bottleneck = "FEATURE_OR_REGIME_COVERAGE"
        elif not cal_ok:
            bottleneck = "RESOLVED_OUTCOMES_INSUFFICIENT"
        else:
            bottleneck = "READY_FOR_MODEL_AND_CALIBRATION"

        suitability = {
            "market_memory": mem_ok,
            "unsupervised_discovery": unsup_ok,
            "rl_research": rl_ok,
            "supervised_training": sup_ok,
            "multi_horizon_learning": mh_ok,
            "calibration": cal_ok,
            "chronological_out_of_sample_eval": chron_ok,
        }
        return suitability, missing_reqs, bottleneck

    @staticmethod
    def _build_three_pillar_readiness(
        *,
        track: str,
        genuine_bars: int,
        resolved_dir: int,
        eff_indep_outcomes: float,
        genuine_trajectories: int,
        eff_indep_trajectories: float,
        quality_score: float,
        missing_pct: float,
        up_ratio: float | None,
    ) -> dict[str, Any]:
        """Report independent availability and readiness across Supervised, Unsupervised, and RL pillars."""
        qual_ok = genuine_bars > 0 and quality_score >= MIN_QUALITY_SCORE and missing_pct <= MAX_MISSING_PCT
        balanced_ok = up_ratio is None or (0.22 <= up_ratio <= 0.78)

        sup_bars_ok = genuine_bars >= MIN_SUPERVISED_RAW_BARS and qual_ok and balanced_ok and quality_score >= 60.0
        sup_cal_ok = resolved_dir >= MIN_CALIBRATION_OUTCOMES
        if sup_bars_ok and sup_cal_ok:
            sup_status = "READY_WALK_FORWARD_AND_CALIBRATED"
        elif sup_bars_ok:
            sup_status = "READY_CHRONOLOGICAL_RESEARCH"
        elif genuine_bars > 0 and not (qual_ok and balanced_ok and quality_score >= 60.0):
            sup_status = "BLOCKED_DATA_QUALITY_OR_CLASS_BALANCE"
        else:
            sup_status = "INSUFFICIENT_GENUINE_BARS"

        unsup_ready = genuine_bars >= MIN_UNSUP_RAW_BARS and qual_ok
        if unsup_ready:
            unsup_status = "READY_FOR_DISCOVERY"
        elif genuine_bars > 0 and not qual_ok:
            unsup_status = "DATA_QUALITY_ISSUE_BLOCKED"
        else:
            unsup_status = "INSUFFICIENT_GENUINE_BARS"

        rl_ready = eff_indep_trajectories >= 12.0
        if eff_indep_trajectories >= 120.0:
            rl_status = "READY_FITTED_Q"
        elif rl_ready:
            rl_status = "READY_CONSERVATIVE_POLICY"
        else:
            rl_status = "INSUFFICIENT_INDEPENDENT_TRAJECTORIES"

        return {
            "supervised": {
                "otc_track": track,
                "ready": bool(sup_bars_ok),
                "status": sup_status,
                "walk_forward_split_ready": bool(genuine_bars >= MIN_SUPERVISED_RAW_BARS and qual_ok),
                "calibration_outcomes_ready": bool(sup_cal_ok),
                "genuine_bars": int(genuine_bars),
                "required_min_bars": MIN_SUPERVISED_RAW_BARS,
                "resolved_directional_outcomes": int(resolved_dir),
                "effective_independent_outcomes": round(float(eff_indep_outcomes), 2),
                "required_min_outcomes_for_calibration": MIN_CALIBRATION_OUTCOMES,
                "trains_on_unresolved": False,
                "tracks_separated": True,
                "reason": (
                    f"{track}: Supervised split ready (bars={genuine_bars}, resolved_dir={resolved_dir})."
                    if sup_bars_ok
                    else f"{track}: {sup_status} (genuine_bars={genuine_bars}/{MIN_SUPERVISED_RAW_BARS}, resolved_dir={resolved_dir})."
                ),
            },
            "unsupervised": {
                "otc_track": track,
                "ready": bool(unsup_ready),
                "status": unsup_status,
                "data_quality_distinction_ok": bool(qual_ok),
                "genuine_bars": int(genuine_bars),
                "required_min_bars": MIN_UNSUP_RAW_BARS,
                "clusters_require_predictive_validation": True,
                "reason": (
                    f"{track}: Unsupervised regime & anomaly discovery ready (bars={genuine_bars}, quality={quality_score:.1f}%)."
                    if unsup_ready
                    else f"{track}: {unsup_status} (bars={genuine_bars}/{MIN_UNSUP_RAW_BARS}, quality={quality_score:.1f}%)."
                ),
            },
            "rl": {
                "otc_track": track,
                "ready": bool(rl_ready),
                "research_panel_ready": bool(genuine_bars >= MIN_RL_RAW_BARS and qual_ok),
                "status": rl_status,
                "genuine_trajectory_count": int(genuine_trajectories),
                "effective_independent_trajectories": round(float(eff_indep_trajectories), 2),
                "required_min_trajectories": 12,
                "fitted_q_threshold": 120,
                "advisory_only": True,
                "execution_prohibited": True,
                "reason": (
                    f"{track}: RL trajectory policy ready (n_eff={eff_indep_trajectories:.1f} across {genuine_trajectories} genuine trajectories)."
                    if rl_ready
                    else f"{track}: Insufficient independent genuine RL trajectories (n_eff={eff_indep_trajectories:.1f} < 12.0 required)."
                ),
            },
        }

    @staticmethod
    def _classify_stage11_state(
        *,
        total_bars: int,
        genuine_bars: int,
        resolved_dir: int,
        quality_score: float,
        missing_pct: float,
        quarantined_count: int,
        continuity_score: float,
    ) -> tuple[str, dict[str, bool]]:
        """Derive explicit Stage 11 readiness state and per-pillar learning eligibility."""
        if total_bars <= 0:
            return "NO_DATA", {"supervised": False, "unsupervised": False, "rl": False, "discovery": False}
        qual_ok = quality_score >= MIN_QUALITY_SCORE and missing_pct <= MAX_MISSING_PCT
        if genuine_bars == 0 or not qual_ok or (quarantined_count > 0 and quality_score < 65.0):
            return "DATA_VALIDATION_REQUIRED", {"supervised": False, "unsupervised": False, "rl": False, "discovery": False}
        if genuine_bars < MIN_UNSUP_RAW_BARS or continuity_score < 0.65:
            return "INSUFFICIENT_DATA", {"supervised": False, "unsupervised": False, "rl": False, "discovery": False}
        if genuine_bars < MIN_SUPERVISED_RAW_BARS:
            return "READY_FOR_RESEARCH", {
                "supervised": False,
                "unsupervised": True,
                "rl": resolved_dir >= 12 or genuine_bars >= MIN_RL_RAW_BARS,
                "discovery": True,
            }
        if resolved_dir < MIN_CALIBRATION_OUTCOMES:
            return "INSUFFICIENT_GENUINE_OUTCOMES", {
                "supervised": True,
                "unsupervised": True,
                "rl": resolved_dir >= 12 or genuine_bars >= MIN_RL_RAW_BARS,
                "discovery": True,
            }
        return "READY_FOR_WALK_FORWARD", {
            "supervised": True,
            "unsupervised": True,
            "rl": True,
            "discovery": True,
        }

    def evaluate_readiness(
        self,
        *,
        symbol: str | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        """Compute complete instrument-level, track-level, and paradigm-level readiness metrics."""
        series_meta = self.provider.importer.list_imported_series()
        hist = self.provider.importer.get_import_history(symbol=symbol, limit=500)
        dq_engine = QuotexDataQualityEngine(storage_dir=self.provider.importer.storage_dir)
        oi = QuotexOutcomeIntelligence(evaluator=self.evaluator, provider=self.provider, research_root=self.research_root)
        oi_snap = oi.analyze_outcomes(genuine_only=True, symbol=symbol, persist_snapshot=False)
        lc_snap = self.evaluator.get_prediction_lifecycle(symbol=symbol, limit=2000)
        mem_stats = QuotexMarketMemoryEngine.for_provider(self.provider).get_memory_stats()
        all_outcomes = self.evaluator.get_outcomes(symbol=symbol)
        allowed_gen_tiers = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")
        rl_traj_by_trk: dict[str, int] = defaultdict(int)
        rl_eff_by_trk: dict[str, float] = defaultdict(float)
        for o_row in all_outcomes:
            if not bool(o_row.get("is_genuine_outcome", False)):
                continue
            if str(o_row.get("resolution_provenance_tier", "")) not in allowed_gen_tiers:
                continue
            if str(o_row.get("signal", "NO_TRADE")).upper() == "NO_TRADE":
                continue
            o_trk = str(o_row.get("otc_classification") or "NON_OTC").upper()
            if o_trk in ("OTC", "NON_OTC"):
                rl_traj_by_trk[o_trk] += 1
                rl_eff_by_trk[o_trk] += max(0.10, min(1.0, float(o_row.get("effective_independent_weight", 1.0) or 1.0)))

        pending_by_inst: dict[str, int] = defaultdict(int)
        expired_by_inst: dict[str, int] = defaultdict(int)
        resolved_by_inst_lc: dict[str, int] = defaultdict(int)
        pending_by_trk: dict[str, int] = defaultdict(int)
        expired_by_trk: dict[str, int] = defaultdict(int)
        for lc_rec in lc_snap.get("records") or []:
            l_inst = str(lc_rec.get("instrument") or lc_rec.get("canonical_symbol") or "").upper()
            l_trk = str(lc_rec.get("otc_classification") or "NON_OTC").upper()
            l_st = str(lc_rec.get("lifecycle_status") or "")
            if l_st == "PENDING_ACTIVE":
                pending_by_inst[l_inst] += 1
                pending_by_trk[l_trk] += 1
            elif l_st == "EXPIRED_AWAITING_BARS":
                expired_by_inst[l_inst] += 1
                expired_by_trk[l_trk] += 1
            elif l_st in ("RESOLVED_WIN", "RESOLVED_LOSS"):
                resolved_by_inst_lc[l_inst] += 1

        by_inst_raw: dict[str, dict[str, Any]] = {}
        track_acc: dict[str, dict[str, Any]] = {
            "OTC": {
                "total_bars": 0,
                "verified_source_bars": 0,
                "user_attested_bars": 0,
                "unknown_provenance_bars": 0,
                "test_fixture_bars": 0,
                "quality_scores": [],
                "missing_pcts": [],
                "quarantined_count": 0,
                "missing_intervals": 0,
                "duplicate_observations": 0,
                "timeframes": set(),
                "instruments": set(),
                "up_bars": 0,
                "dir_bars": 0,
            },
            "NON_OTC": {
                "total_bars": 0,
                "verified_source_bars": 0,
                "user_attested_bars": 0,
                "unknown_provenance_bars": 0,
                "test_fixture_bars": 0,
                "quality_scores": [],
                "missing_pcts": [],
                "quarantined_count": 0,
                "missing_intervals": 0,
                "duplicate_observations": 0,
                "timeframes": set(),
                "instruments": set(),
                "up_bars": 0,
                "dir_bars": 0,
            },
        }

        sym_filter_u = symbol.strip().upper() if symbol else None
        if sym_filter_u and not sym_filter_u.startswith("QUOTEX:"):
            sym_filter_u = f"QUOTEX:{sym_filter_u}"

        for meta in series_meta:
            canon = str(meta.get("canonical_symbol", "")).upper()
            tf = str(meta.get("timeframe", "5m")).lower()
            if not canon or (sym_filter_u and canon != sym_filter_u):
                continue
            try:
                profile = classify_quotex_instrument(canon, allow_unregistered=True)
                track = profile.analysis_track
            except Exception:
                track = "OTC" if ("_OTC" in canon or "_QX" in canon) else "NON_OTC"

            candles = self.provider.importer.get_candles(canon, timeframe=tf)
            n = len(candles)
            if n == 0:
                continue

            prov = classify_series_provenance(candles, canonical_symbol=canon, import_history=hist)
            tier = str(prov.get("authenticity_tier") or prov.get("provenance_tier") or "UNKNOWN_PROVENANCE")
            is_gen = bool(prov.get("is_genuine_market_data", False))
            qa = dq_engine.assess_candles(
                candles,
                canonical_symbol=canon,
                timeframe=tf,
                otc_classification=track,
                persist_quarantine=False,
            )

            # Simple causal return class balance across candles
            up_b = sum(1 for c in candles if float(c.close) > float(c.open))
            dn_b = sum(1 for c in candles if float(c.close) < float(c.open))
            dir_b = up_b + dn_b

            tb = track_acc[track]
            tb["total_bars"] += n
            if tier == "VERIFIED_SOURCE":
                tb["verified_source_bars"] += n
            elif tier in ("USER_ATTESTED", "VERIFIED_GENUINE"):
                tb["user_attested_bars"] += n
            elif tier == "TEST_FIXTURE":
                tb["test_fixture_bars"] += n
            else:
                tb["unknown_provenance_bars"] += n

            if is_gen:
                tb["quality_scores"].append((n, float(qa["quality_score"])))
                tb["missing_pcts"].append((n, float(qa["missing_data_pct"])))
                tb["up_bars"] += up_b
                tb["dir_bars"] += dir_b
            elif not tb["quality_scores"]:
                tb["quality_scores"].append((n, float(qa["quality_score"])))
                tb["missing_pcts"].append((n, float(qa["missing_data_pct"])))
            tb["quarantined_count"] += int(qa["quarantined_count"])
            tb["missing_intervals"] += int(qa.get("missing_bar_estimate", 0) or 0)
            tb["duplicate_observations"] += int(qa.get("duplicate_count", 0) or 0)
            tb["timeframes"].add(tf)
            tb["instruments"].add(canon)

            inst_rec = by_inst_raw.setdefault(
                canon,
                {
                    "canonical_symbol": canon,
                    "otc_classification": track,
                    "total_bars": 0,
                    "verified_source_bars": 0,
                    "user_attested_bars": 0,
                    "unknown_provenance_bars": 0,
                    "test_fixture_bars": 0,
                    "timeframes": set(),
                    "quality_scores": [],
                    "missing_pcts": [],
                    "quarantined_count": 0,
                    "missing_intervals": 0,
                    "duplicate_observations": 0,
                    "freshness_states": set(),
                    "up_bars": 0,
                    "dir_bars": 0,
                },
            )
            inst_rec["total_bars"] += n
            if tier == "VERIFIED_SOURCE":
                inst_rec["verified_source_bars"] += n
            elif tier in ("USER_ATTESTED", "VERIFIED_GENUINE"):
                inst_rec["user_attested_bars"] += n
            elif tier == "TEST_FIXTURE":
                inst_rec["test_fixture_bars"] += n
            else:
                inst_rec["unknown_provenance_bars"] += n
            inst_rec["timeframes"].add(tf)
            inst_rec["quality_scores"].append((n, float(qa["quality_score"])))
            inst_rec["missing_pcts"].append((n, float(qa["missing_data_pct"])))
            inst_rec["quarantined_count"] += int(qa["quarantined_count"])
            inst_rec["missing_intervals"] += int(qa.get("missing_bar_estimate", 0) or 0)
            inst_rec["duplicate_observations"] += int(qa.get("duplicate_count", 0) or 0)
            inst_rec["freshness_states"].add(str(prov.get("authenticity_tier", "HISTORICAL")))
            if is_gen:
                inst_rec["up_bars"] += up_b
                inst_rec["dir_bars"] += dn_b + up_b

        persisted_quarantine = dq_engine.get_quarantined_records(symbol=sym_filter_u, limit=5000)
        persisted_q_by_inst: dict[str, int] = defaultdict(int)
        persisted_q_by_track: dict[str, int] = defaultdict(int)
        for qr in persisted_quarantine:
            q_sym = str(qr.get("canonical_symbol", "") or "").upper()
            if q_sym:
                persisted_q_by_inst[q_sym] += 1
                try:
                    q_trk = classify_quotex_instrument(q_sym, allow_unregistered=True).analysis_track
                except Exception:
                    q_trk = "OTC" if ("_OTC" in q_sym or "_QX" in q_sym) else "NON_OTC"
                persisted_q_by_track[q_trk] += 1
        for canon, ir in by_inst_raw.items():
            ir["quarantined_count"] = max(int(ir["quarantined_count"]), int(persisted_q_by_inst.get(canon, 0)))
        for trk in ("OTC", "NON_OTC"):
            track_acc[trk]["quarantined_count"] = max(
                int(track_acc[trk]["quarantined_count"]),
                int(persisted_q_by_track.get(trk, 0)),
            )

        def _weighted_avg(pairs: list[tuple[int, float]], default: float = 0.0) -> float:
            if not pairs:
                return default
            w_tot = sum(w for w, _ in pairs)
            if w_tot <= 0:
                return default
            return round(sum(w * v for w, v in pairs) / w_tot, 2)

        instruments_out: dict[str, Any] = {}
        for canon, ir in sorted(by_inst_raw.items()):
            trk = ir["otc_classification"]
            trk_oi = (oi_snap.get("tracks") or {}).get(trk) or {}
            inst_oi = (trk_oi.get("by_instrument") or {}).get(canon) or {}
            res_dir = int(inst_oi.get("n_resolved", 0) or 0)
            gen_bars = ir["verified_source_bars"] + ir["user_attested_bars"]
            qs = _weighted_avg(ir["quality_scores"], 0.0)
            mp = _weighted_avg(ir["missing_pcts"], 100.0 if ir["total_bars"] == 0 else 0.0)
            up_r = round(ir["up_bars"] / ir["dir_bars"], 4) if ir["dir_bars"] > 0 else None
            # Count distinct regimes observed in genuine outcomes for instrument
            reg_cnt = len(trk_oi.get("by_regime") or {})
            suit, missing_reqs, bottleneck = self._build_suitability(
                genuine_bars=gen_bars,
                verified_source_bars=ir["verified_source_bars"],
                user_attested_bars=ir["user_attested_bars"],
                resolved_dir=res_dir,
                quality_score=qs,
                missing_pct=mp,
                up_ratio=up_r,
                timeframe_count=len(ir["timeframes"]),
                regime_count=reg_cnt,
            )
            cont_score = round(max(0.0, min(1.0, (100.0 - mp) / 100.0)), 3)
            tf_comp_pct = round(100.0 * min(4, len(ir["timeframes"])) / 4.0, 1)
            r_state, l_elig = self._classify_stage11_state(
                total_bars=ir["total_bars"],
                genuine_bars=gen_bars,
                resolved_dir=res_dir,
                quality_score=qs,
                missing_pct=mp,
                quarantined_count=int(ir["quarantined_count"]),
                continuity_score=cont_score,
            )
            instruments_out[canon] = {
                "canonical_symbol": canon,
                "otc_classification": trk,
                "total_bars": ir["total_bars"],
                "valid_bars": max(0, ir["total_bars"] - int(ir["quarantined_count"])),
                "invalid_or_quarantined_bars": int(ir["quarantined_count"]),
                "missing_intervals": int(ir["missing_intervals"]),
                "duplicate_observations": int(ir["duplicate_observations"]),
                "genuine_bars": gen_bars,
                "verified_source_bars": ir["verified_source_bars"],
                "user_attested_bars": ir["user_attested_bars"],
                "unknown_provenance_bars": ir["unknown_provenance_bars"],
                "test_fixture_bars": ir["test_fixture_bars"],
                "resolved_directional_outcomes": res_dir,
                "unresolved_pending_predictions": int(pending_by_inst.get(canon, 0)),
                "expired_awaiting_bars": int(expired_by_inst.get(canon, 0)),
                "class_balance_up_ratio": up_r,
                "timeframes": sorted(ir["timeframes"]),
                "timeframe_completeness_pct": tf_comp_pct,
                "chronological_continuity_score": cont_score,
                "freshness_state": "HISTORICAL_IMPORTED",
                "quality_score": qs,
                "missing_data_pct": mp,
                "quarantined_count": ir["quarantined_count"],
                "readiness_state": r_state,
                "learning_eligibility": l_elig,
                "primary_limitation": bottleneck,
                "suitability": suit,
                "missing_requirements": missing_reqs,
            }

        tracks_out: dict[str, Any] = {}
        for trk in ("OTC", "NON_OTC"):
            tb = track_acc[trk]
            trk_oi = (oi_snap.get("tracks") or {}).get(trk) or {}
            trk_overall = trk_oi.get("overall") or {}
            res_dir = int(trk_overall.get("n_resolved", 0) or 0)
            eff_indep_dir = float(trk_overall.get("n_effective_independent", 0.0) or 0.0)
            mem_trk = mem_stats.get("otc" if trk == "OTC" else "non_otc") or {}
            mem_regimes = set(mem_trk.get("regimes") or [])
            oi_regimes = set((trk_oi.get("by_regime") or {}).keys())
            reg_union = sorted(mem_regimes | oi_regimes)

            gen_bars = tb["verified_source_bars"] + tb["user_attested_bars"]
            qs = _weighted_avg(tb["quality_scores"], 0.0)
            mp = _weighted_avg(tb["missing_pcts"], 100.0 if tb["total_bars"] == 0 else 0.0)
            up_r = round(tb["up_bars"] / tb["dir_bars"], 4) if tb["dir_bars"] > 0 else None
            suit, missing_reqs, bottleneck = self._build_suitability(
                genuine_bars=gen_bars,
                verified_source_bars=tb["verified_source_bars"],
                user_attested_bars=tb["user_attested_bars"],
                resolved_dir=res_dir,
                quality_score=qs,
                missing_pct=mp,
                up_ratio=up_r,
                timeframe_count=len(tb["timeframes"]),
                regime_count=len(reg_union),
            )
            pillars = self._build_three_pillar_readiness(
                track=trk,
                genuine_bars=gen_bars,
                resolved_dir=res_dir,
                eff_indep_outcomes=eff_indep_dir,
                genuine_trajectories=int(rl_traj_by_trk.get(trk, 0)),
                eff_indep_trajectories=float(rl_eff_by_trk.get(trk, 0.0)),
                quality_score=qs,
                missing_pct=mp,
                up_ratio=up_r,
            )
            cont_score_t = round(max(0.0, min(1.0, (100.0 - mp) / 100.0)), 3)
            tf_comp_t = round(100.0 * min(4, len(tb["timeframes"])) / 4.0, 1)
            r_state_t, l_elig_t = self._classify_stage11_state(
                total_bars=tb["total_bars"],
                genuine_bars=gen_bars,
                resolved_dir=res_dir,
                quality_score=qs,
                missing_pct=mp,
                quarantined_count=int(tb["quarantined_count"]),
                continuity_score=cont_score_t,
            )
            tracks_out[trk] = {
                "otc_track": trk,
                "instrument_count": len(tb["instruments"]),
                "instruments": sorted(tb["instruments"]),
                "total_bars": tb["total_bars"],
                "valid_bars": max(0, tb["total_bars"] - int(tb["quarantined_count"])),
                "invalid_or_quarantined_bars": int(tb["quarantined_count"]),
                "missing_intervals": int(tb["missing_intervals"]),
                "duplicate_observations": int(tb["duplicate_observations"]),
                "genuine_bars": gen_bars,
                "verified_source_bars": tb["verified_source_bars"],
                "user_attested_bars": tb["user_attested_bars"],
                "unknown_provenance_bars": tb["unknown_provenance_bars"],
                "test_fixture_bars": tb["test_fixture_bars"],
                "resolved_directional_outcomes": res_dir,
                "effective_independent_outcomes": round(eff_indep_dir, 2),
                "unresolved_pending_predictions": int(pending_by_trk.get(trk, 0)),
                "expired_awaiting_bars": int(expired_by_trk.get(trk, 0)),
                "memory_genuine_count": int(mem_trk.get("genuine", 0) or 0),
                "regime_coverage": reg_union,
                "regime_count": len(reg_union),
                "timeframe_coverage": sorted(tb["timeframes"]),
                "timeframe_completeness_pct": tf_comp_t,
                "chronological_continuity_score": cont_score_t,
                "freshness_state": "HISTORICAL_IMPORTED" if tb["total_bars"] > 0 else "UNAVAILABLE",
                "class_balance_up_ratio": up_r,
                "quality_score": qs,
                "missing_data_pct": mp,
                "quarantined_count": tb["quarantined_count"],
                "readiness_state": r_state_t,
                "learning_eligibility": l_elig_t,
                "pillar_readiness": pillars,
                "primary_limitation": bottleneck,
                "suitability": suit,
                "missing_requirements": missing_reqs,
            }

        imported_instruments_all = sorted(
            {sym for trk in ("OTC", "NON_OTC") for sym in (tracks_out[trk].get("instruments") or [])}
        )
        snapshot = {
            "schema_version": "QUOTEX-DATASET-READINESS-v1.2",
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "storage_dir": str(self.provider.importer.storage_dir),
            "total_imported_series": len(series_meta),
            "imported_instrument_count": len(imported_instruments_all),
            "otc_instrument_count": int(tracks_out["OTC"]["instrument_count"]),
            "non_otc_instrument_count": int(tracks_out["NON_OTC"]["instrument_count"]),
            "verified_source_resolved_total": int(oi_snap.get("verified_source_resolved_total", 0) or 0),
            "user_attested_resolved_total": int(oi_snap.get("user_attested_resolved_total", 0) or 0),
            "genuine_effective_independent_total": round(
                float(tracks_out["OTC"]["effective_independent_outcomes"])
                + float(tracks_out["NON_OTC"]["effective_independent_outcomes"]),
                2,
            ),
            "pillar_readiness_by_track": {
                "OTC": tracks_out["OTC"]["pillar_readiness"],
                "NON_OTC": tracks_out["NON_OTC"]["pillar_readiness"],
            },
            "lifecycle_summary": lc_snap.get("summary", {}),
            "tracks": tracks_out,
            "instruments": instruments_out,
            "market_memory_stats": mem_stats,
            "quarantined_persisted_total": len(persisted_quarantine),
            "quarantined_total": max(
                sum(tracks_out[t]["quarantined_count"] for t in ("OTC", "NON_OTC")),
                len(persisted_quarantine),
            ),
            "execution_quarantined": True,
        }
        if persist:
            with self._lock:
                _atomic_write_json(self.snapshot_path, snapshot)
        return snapshot

    def is_track_ready_for_task(
        self,
        otc_classification: QuotexOTCClassification | str,
        *,
        task_type: str = "supervised_training",
        require_genuine_data: bool = True,
        require_verified_source: bool = False,
    ) -> dict[str, Any]:
        """Gate learning tasks against objective dataset quality, quantity & provenance criteria."""
        trk = otc_classification.value if isinstance(otc_classification, QuotexOTCClassification) else str(otc_classification).upper().replace("-", "_")
        if trk not in ("OTC", "NON_OTC"):
            return {"ready": False, "track": trk, "task_type": task_type, "reason": f"Invalid track '{otc_classification}'.", "missing_requirements": ["Valid track OTC or NON_OTC."]}

        snap = self.evaluate_readiness(persist=False)
        t_blk = (snap.get("tracks") or {}).get(trk) or {}
        if require_verified_source and int(t_blk.get("verified_source_bars", 0) or 0) == 0:
            return {
                "ready": False,
                "track": trk,
                "task_type": task_type,
                "primary_limitation": "INDEPENDENT_VERIFIED_SOURCE_MISSING",
                "reason": f"{trk}: require_verified_source=True blocked learning because only USER_ATTESTED/fixture data is present.",
                "missing_requirements": t_blk.get("missing_requirements", []),
            }

        if not require_genuine_data:
            # In isolated fixture research mode, still enforce quality sanity (not pure empty / extreme corruption)
            tot_b = int(t_blk.get("total_bars", 0) or 0)
            req_b = {
                "market_memory": MIN_MEMORY_BARS,
                "unsupervised_discovery": MIN_UNSUP_RAW_BARS,
                "rl_research": MIN_RL_RAW_BARS,
                "supervised_training": MIN_SUPERVISED_RAW_BARS,
            }.get(task_type, MIN_UNSUP_RAW_BARS)
            if tot_b < req_b:
                return {
                    "ready": False,
                    "track": trk,
                    "task_type": task_type,
                    "primary_limitation": "DATA_QUANTITY_INSUFFICIENT",
                    "reason": f"{trk}: {tot_b} total bars < {req_b} needed for {task_type}.",
                    "missing_requirements": [f"Need >= {req_b} bars (have {tot_b})."],
                }
            return {"ready": True, "track": trk, "task_type": task_type, "primary_limitation": "READY_RESEARCH_MODE", "reason": "Isolated research bars sufficient."}

        suit = t_blk.get("suitability") or {}
        is_ready = bool(suit.get(task_type, False))
        return {
            "ready": is_ready,
            "track": trk,
            "task_type": task_type,
            "primary_limitation": t_blk.get("primary_limitation", "UNKNOWN"),
            "reason": (
                f"{trk} satisfies {task_type} readiness."
                if is_ready
                else f"{trk} not ready for {task_type} ({t_blk.get('primary_limitation')}): {'; '.join(t_blk.get('missing_requirements', [])[:2])}"
            ),
            "missing_requirements": list(t_blk.get("missing_requirements") or []),
            "track_summary": t_blk,
        }
