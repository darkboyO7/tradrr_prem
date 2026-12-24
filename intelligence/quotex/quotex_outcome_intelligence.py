"""Stage 08 — Persistent Resolved-Outcome Intelligence for JARVIS Quotex.

Tracks genuine, causally resolved predictive performance independently across:
- Instruments
- OTC vs NON_OTC tracks (strictly isolated)
- Timeframes
- Prediction horizons (5m, 15m, 30m, 1h)
- Market regimes & discovered unsupervised clusters
- Market pattern signals
- All seven predictive experts + regime-conditioned expert slices
- Instrument-specific supervised specialists
- RL policies & counterfactual abstention audit
- Unified prediction system

Strictly enforces provenance qualification: unresolved predictions never count
toward wins or losses, and synthetic/sandbox/unverified records are excluded from
genuine-only analytics and persisted snapshots.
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

import numpy as np

from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_accuracy_engine import _compute_ece
from intelligence.quotex.quotex_instruments import QuotexOTCClassification
from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider
from learning.accuracy_evaluator import calculate_wilson_confidence_interval

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return float(default)
    return parsed if math.isfinite(parsed) else float(default)


def _normalize_track(raw: QuotexOTCClassification | str) -> str:
    if isinstance(raw, QuotexOTCClassification):
        return raw.value
    s = str(raw or "UNKNOWN").strip().upper().replace("-", "_")
    if s in ("OTC", "NON_OTC"):
        return s
    return "UNKNOWN"


def _parse_utc(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo else raw.replace(tzinfo=UTC)
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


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


def compute_component_metrics(
    samples: list[dict[str, Any]],
    *,
    eligible_total: int | None = None,
    prior_alpha: float = 6.0,
    prior_beta: float = 6.0,
) -> dict[str, Any]:
    """Compute overlap-adjusted directional, calibration, stability, and recent-decay metrics."""
    if not samples:
        return {
            "n_resolved": 0,
            "n_effective_independent": 0.0,
            "n_wins": 0,
            "effective_wins": 0.0,
            "n_losses": 0,
            "directional_accuracy_pct": None,
            "weighted_accuracy_pct": None,
            "posterior_accuracy": 0.5,
            "wilson_ci_95_pct": None,
            "wilson_interval_status": "UNAVAILABLE_ZERO_GENUINE_OBSERVATIONS",
            "wilson_lower_bound": None,
            "brier_score": None,
            "calibration_ece": None,
            "net_expectancy_pct": None,
            "coverage_pct": 0.0 if eligible_total else None,
            "chronological_stability": 0.5,
            "recent_accuracy_pct": None,
            "historical_accuracy_pct": None,
            "recent_deterioration_pp": 0.0,
        }

    ordered = sorted(
        samples,
        key=lambda r: str(r.get("resolved_ts") or r.get("bar_ts") or ""),
    )
    n = len(ordered)
    corrs = [1.0 if bool(r.get("correct")) else 0.0 for r in ordered]
    weights = [
        max(0.10, min(1.0, _safe_float(r.get("effective_weight"), 1.0)))
        for r in ordered
    ]
    eff_n = float(sum(weights))
    eff_wins = float(sum(w * c for w, c in zip(weights, corrs)))
    wins = int(sum(corrs))
    losses = n - wins

    acc = wins / n
    w_acc = (eff_wins / eff_n) if eff_n > 1e-9 else acc
    # Overlap-protected Bayesian posterior & Wilson lower bound NEVER exceed independent equivalent sample count
    post_acc = (eff_wins + prior_alpha) / (eff_n + prior_alpha + prior_beta)
    wilson_n = max(1, int(math.floor(eff_n)))
    wilson_k = max(0, min(wilson_n, int(round(w_acc * wilson_n))))
    w_lo, w_hi = calculate_wilson_confidence_interval(k=wilson_k, n=wilson_n, confidence_level=0.95)

    p_buys = [max(0.01, min(0.99, _safe_float(r.get("p_buy"), 0.5))) for r in ordered]
    y_ups = [1.0 if bool(r.get("y_up")) else 0.0 for r in ordered]
    brier = float(sum(w * ((pb - yu) ** 2) for w, pb, yu in zip(weights, p_buys, y_ups)) / max(eff_n, 1e-9))
    confs = [max(pb, 1.0 - pb) for pb in p_buys]
    ece = _compute_ece(confs, corrs)

    # Chronological stability across up to 3 sequential slices
    chron_stability = 0.5
    if n >= 9:
        k_slices = 3 if n >= 15 else 2
        slice_accs: list[float] = []
        for idx in range(k_slices):
            lo = (idx * n) // k_slices
            hi = ((idx + 1) * n) // k_slices
            if hi > lo:
                sw = sum(weights[lo:hi])
                sc = sum(w * c for w, c in zip(weights[lo:hi], corrs[lo:hi])) / max(sw, 1e-9)
                slice_accs.append(float(sc))
        if len(slice_accs) >= 2:
            chron_stability = max(0.0, min(1.0, 1.0 - float(np.std(slice_accs)) / 0.35))

    # Recent deterioration vs prior historical accuracy (weighted)
    if n >= 10:
        recent_n = max(4, min(12, n // 4))
        hw = max(1e-9, sum(weights[:-recent_n]))
        rw = max(1e-9, sum(weights[-recent_n:]))
        hist_acc = float(sum(w * c for w, c in zip(weights[:-recent_n], corrs[:-recent_n])) / hw) * 100.0
        rec_acc = float(sum(w * c for w, c in zip(weights[-recent_n:], corrs[-recent_n:])) / rw) * 100.0
        det_pp = hist_acc - rec_acc
    else:
        hist_acc = w_acc * 100.0
        rec_acc = w_acc * 100.0
        det_pp = 0.0

    cov_pct = round(min(100.0, n / eligible_total * 100.0), 2) if eligible_total and eligible_total > 0 else None

    return {
        "n_resolved": n,
        "n_effective_independent": round(eff_n, 2),
        "n_wins": wins,
        "effective_wins": round(eff_wins, 2),
        "n_losses": losses,
        "directional_accuracy_pct": round(acc * 100.0, 2),
        "weighted_accuracy_pct": round(w_acc * 100.0, 2),
        "posterior_accuracy": round(float(post_acc), 4),
        "wilson_ci_95_pct": [round(float(w_lo) * 100.0, 2), round(float(w_hi) * 100.0, 2)],
        "wilson_lower_bound": round(float(w_lo), 4),
        "brier_score": round(brier, 5),
        "calibration_ece": round(float(ece), 5),
        "coverage_pct": cov_pct,
        "chronological_stability": round(float(chron_stability), 4),
        "recent_accuracy_pct": round(rec_acc, 2),
        "historical_accuracy_pct": round(hist_acc, 2),
        "recent_deterioration_pp": round(float(det_pp), 2),
    }


class QuotexOutcomeIntelligence:
    """Persistent Stage 08 performance tracker across Quotex specialists, experts, regimes, patterns & RL."""

    def __init__(
        self,
        *,
        evaluator: QuotexOutcomeEvaluator | None = None,
        provider: QuotexIntelligenceProvider | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        self.evaluator = evaluator or QuotexOutcomeEvaluator.for_provider(self.provider)
        self.research_root = _resolve_research_root(research_root)
        assert_isolated_storage_write(self.research_root)
        self.store_dir = self.research_root / "outcome_intelligence"
        assert_isolated_storage_write(self.store_dir)
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _snapshot_path(self, genuine_only: bool) -> Path:
        name = "outcome_intelligence_genuine.json" if genuine_only else "outcome_intelligence_research.json"
        return self.store_dir / name

    def analyze_outcomes(
        self,
        *,
        genuine_only: bool = True,
        symbol: str | None = None,
        reference_cutoff_utc: datetime | None = None,
        persist_snapshot: bool = False,
    ) -> dict[str, Any]:
        """Aggregate causal resolved-outcome histories separately by track and intelligence component."""
        preds = self.evaluator.get_predictions(symbol=symbol)
        outcomes = self.evaluator.get_outcomes(symbol=symbol)
        cutoff = reference_cutoff_utc.astimezone(UTC) if reference_cutoff_utc else None

        filtered_preds: list[dict[str, Any]] = []
        allowed_gen_tiers = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")
        for p in preds:
            if not isinstance(p, dict):
                continue
            if genuine_only:
                if not bool(p.get("is_genuine_market_data", False)):
                    continue
                if str(p.get("provenance_tier", "")) not in allowed_gen_tiers:
                    continue
            if cutoff is not None:
                bdt = _parse_utc(p.get("bar_timestamp_utc") or p.get("prediction_timestamp_utc"))
                if bdt is not None and bdt > cutoff:
                    continue
            filtered_preds.append(p)

        filtered_outcomes: list[dict[str, Any]] = []
        verified_source_dir_cnt = 0
        user_attested_dir_cnt = 0
        for o in outcomes:
            if not isinstance(o, dict):
                continue
            r_tier = str(o.get("resolution_provenance_tier", ""))
            pred_tier = str(o.get("prediction_provenance_tier") or r_tier)
            if genuine_only:
                if not bool(o.get("is_genuine_outcome", False)):
                    continue
                if r_tier not in allowed_gen_tiers or pred_tier not in allowed_gen_tiers:
                    continue
            if cutoff is not None:
                rdt = _parse_utc(o.get("resolved_bar_timestamp_utc"))
                if rdt is None or rdt > cutoff:
                    continue
            if bool(o.get("is_directional")) and o.get("correct") is not None:
                if r_tier == "VERIFIED_SOURCE" and pred_tier == "VERIFIED_SOURCE":
                    verified_source_dir_cnt += 1
                elif r_tier in ("USER_ATTESTED", "VERIFIED_GENUINE"):
                    user_attested_dir_cnt += 1
            filtered_outcomes.append(o)

        pred_by_id = {
            str(p.get("prediction_id")): p
            for p in filtered_preds
            if p.get("prediction_id")
        }

        # Eligible prediction counts for coverage calculations per (track, horizon) and track
        track_eligible: dict[str, int] = defaultdict(int)
        track_hz_eligible: dict[tuple[str, str], int] = defaultdict(int)
        for p in filtered_preds:
            sig_u = str(p.get("signal", "NO_TRADE")).upper()
            if sig_u == "NO_TRADE":
                continue
            trk = _normalize_track(p.get("otc_classification", "UNKNOWN"))
            if trk not in ("OTC", "NON_OTC"):
                continue
            hz = str(p.get("prediction_horizon", "")).strip().lower()
            track_eligible[trk] += 1
            if hz:
                track_hz_eligible[(trk, hz)] += 1

        def _empty_track_buckets() -> dict[str, Any]:
            return {
                "overall_dir": [],
                "hold_resolved": [],
                "by_instrument": defaultdict(list),
                "by_timeframe": defaultdict(list),
                "by_horizon": defaultdict(list),
                "by_tf_horizon": defaultdict(list),
                "by_regime": defaultdict(list),
                "by_volatility_condition": defaultdict(list),
                "by_session_window": defaultdict(list),
                "by_direction": defaultdict(list),
                "by_provenance_tier": defaultdict(list),
                "by_cluster": defaultdict(list),
                "by_pattern": defaultdict(list),
                "by_expert": defaultdict(list),
                "by_regime_expert": defaultdict(list),
                "by_context_expert": defaultdict(list),
                "by_specialist": defaultdict(list),
                "by_rl_policy": defaultdict(list),
                "by_unified_system": defaultdict(list),
                "abstain_audit": [],
            }

        per_track: dict[str, dict[str, Any]] = {
            "OTC": _empty_track_buckets(),
            "NON_OTC": _empty_track_buckets(),
        }

        excluded_non_genuine = len(outcomes) - len(filtered_outcomes)
        unresolved_hold_count = 0

        for o in filtered_outcomes:
            trk = _normalize_track(o.get("otc_classification", "UNKNOWN"))
            if trk not in per_track:
                continue
            tb = per_track[trk]
            pid = str(o.get("prediction_id", ""))
            src_pred = pred_by_id.get(pid, {})

            sig = str(o.get("signal", "HOLD")).upper()
            res_ts = str(o.get("resolved_bar_timestamp_utc") or o.get("resolved_at_utc") or "")
            bar_ts = str(o.get("bar_timestamp_utc") or "")
            actual_dir = str(o.get("actual_direction", "FLAT")).upper()
            y_up = actual_dir == "UP"

            # Extract RL & counterfactual direction cleanly even for HOLD records
            rl_action = str(
                o.get("rl_recommended_action")
                or ((src_pred.get("unified_intelligence") or {}).get("rl") or {}).get("recommended_action")
                or ""
            ).strip().upper()
            rl_abstained = bool(
                o.get("rl_should_abstain")
                or ((src_pred.get("unified_intelligence") or {}).get("rl") or {}).get("should_abstain", False)
            )
            lean = str(
                o.get("multi_expert_lean")
                or (src_pred.get("multi_expert_summary") or {}).get("signal_lean")
                or ""
            ).strip().upper()

            if sig == "HOLD" or not bool(o.get("is_directional")) or o.get("correct") is None:
                unresolved_hold_count += 1
                tb["hold_resolved"].append(o)
                # Audit abstention quality counterfactually WITHOUT ever counting HOLD as directional win
                if actual_dir in ("UP", "DOWN") and lean in ("BUY", "SELL"):
                    would_have_won = (lean == "BUY" and y_up) or (lean == "SELL" and not y_up)
                    tb["abstain_audit"].append({
                        "rl_abstained": rl_abstained,
                        "rl_action": rl_action or "NONE",
                        "would_have_won": would_have_won,
                        "resolved_ts": res_ts,
                    })
                continue

            p_buy = _safe_float(o.get("buy_probability"), 0.5)
            corr = bool(o.get("correct"))
            eff_w = max(0.10, min(1.0, _safe_float(o.get("effective_independent_weight"), 1.0)))
            base_sample = {
                "p_buy": p_buy,
                "y_up": y_up,
                "correct": corr,
                "effective_weight": eff_w,
                "resolved_ts": res_ts,
                "bar_ts": bar_ts,
            }

            inst = str(o.get("instrument", "UNKNOWN")).upper()
            tf = str(o.get("timeframe", "5m")).lower()
            hz = str(o.get("prediction_horizon", "15m")).lower()
            regime = str(o.get("market_regime", "UNKNOWN")).upper()
            vol_cond = str(o.get("volatility_condition") or o.get("volatility_transition") or "STABLE_VOLATILITY").upper()
            sess_win = str(o.get("session_window") or (src_pred.get("advisory_context") or {}).get("session_window") or "UNKNOWN").upper()
            prov_t = str(o.get("resolution_provenance_tier") or "UNKNOWN_PROVENANCE").upper()
            spec_id = str(o.get("model_source", "UNKNOWN")).strip() or "UNKNOWN"

            tb["overall_dir"].append(base_sample)
            tb["by_instrument"][inst].append(base_sample)
            tb["by_timeframe"][tf].append(base_sample)
            if hz:
                tb["by_horizon"][hz].append(base_sample)
                tb["by_tf_horizon"][f"{tf}|{hz}"].append(base_sample)
            tb["by_regime"][regime].append(base_sample)
            tb["by_volatility_condition"][vol_cond].append(base_sample)
            tb["by_session_window"][sess_win].append(base_sample)
            tb["by_direction"][sig].append(base_sample)
            tb["by_provenance_tier"][prov_t].append(base_sample)
            tb["by_specialist"][spec_id].append(base_sample)

            # Discovered unsupervised cluster ID
            cid = o.get("unsupervised_cluster_id")
            if cid is None:
                us = (src_pred.get("unified_intelligence") or {}).get("unsupervised") or {}
                cid = us.get("gmm_cluster_id") if us.get("gmm_cluster_id") is not None else us.get("cluster_id")
            if cid is not None and not isinstance(cid, bool):
                tb["by_cluster"][f"cluster_{int(cid)}"].append(base_sample)

            # Pattern attribution (when pattern bias aligned or pattern present with directional signal)
            dom_pats = o.get("dominant_pattern_ids") or src_pred.get("dominant_pattern_ids") or []
            if isinstance(dom_pats, list):
                for pat_id in dom_pats[:5]:
                    if pat_id:
                        tb["by_pattern"][str(pat_id)].append(base_sample)

            # Per-expert performance from directional expert votes (|p_up - 0.5| >= 0.03)
            evotes = o.get("expert_votes")
            if not isinstance(evotes, dict) or not evotes:
                agg = src_pred.get("multi_expert_summary") if isinstance(src_pred.get("multi_expert_summary"), dict) else {}
                evotes = agg.get("experts") if isinstance(agg.get("experts"), dict) else {}
            if isinstance(evotes, dict) and actual_dir in ("UP", "DOWN"):
                for exp_name, ed in evotes.items():
                    if not isinstance(ed, dict) or not bool(ed.get("active", False)):
                        continue
                    exp_p_up = _safe_float(ed.get("p_up"), 0.5)
                    if abs(exp_p_up - 0.5) < 0.03:
                        continue  # Neutral expert abstained on direction
                    exp_pred_up = exp_p_up > 0.5
                    exp_corr = (exp_pred_up and y_up) or ((not exp_pred_up) and (not y_up))
                    exp_dir_lbl = "BUY" if exp_pred_up else "SELL"
                    exp_sample = {
                        "p_buy": exp_p_up,
                        "y_up": y_up,
                        "correct": exp_corr,
                        "effective_weight": eff_w,
                        "resolved_ts": res_ts,
                        "bar_ts": bar_ts,
                    }
                    ek_str = str(exp_name)
                    tb["by_expert"][ek_str].append(exp_sample)
                    tb["by_regime_expert"][f"{regime}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"reg:{regime}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"inst:{inst}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"tf:{tf}|{ek_str}"].append(exp_sample)
                    if hz:
                        tb["by_context_expert"][f"hz:{hz}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"vol:{vol_cond}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"sess:{sess_win}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"dir:{exp_dir_lbl}|{ek_str}"].append(exp_sample)
                    tb["by_context_expert"][f"prov:{prov_t}|{ek_str}"].append(exp_sample)

            # RL action attribution & unified dominant paradigm
            if rl_action:
                tb["by_rl_policy"][rl_action].append(base_sample)
            uni_dom = str(
                o.get("unified_dominant_paradigm")
                or (src_pred.get("unified_intelligence") or {}).get("dominant_paradigm")
                or ""
            ).strip().upper()
            if uni_dom:
                tb["by_unified_system"][uni_dom].append(base_sample)

        def _summarize_group(group_map: dict[str, list[dict[str, Any]]], cov_lookup: dict[str, int] | None = None) -> dict[str, Any]:
            return {
                k: compute_component_metrics(
                    rows,
                    eligible_total=(cov_lookup.get(k) if cov_lookup else None),
                )
                for k, rows in sorted(group_map.items())
                if rows
            }

        tracks_summary: dict[str, Any] = {}
        flat_experts: dict[str, Any] = {}
        flat_horizons: dict[str, Any] = {}
        flat_regimes: dict[str, Any] = {}
        flat_clusters: dict[str, Any] = {}
        flat_specialists: dict[str, Any] = {}

        for trk, tb in per_track.items():
            ov = compute_component_metrics(tb["overall_dir"], eligible_total=track_eligible.get(trk, 0))
            hz_cov = {hz: track_hz_eligible.get((trk, hz), 0) for hz in tb["by_horizon"].keys()}
            by_inst = _summarize_group(tb["by_instrument"])
            by_tf = _summarize_group(tb["by_timeframe"])
            by_hz = _summarize_group(tb["by_horizon"], cov_lookup=hz_cov)
            by_tf_hz = _summarize_group(tb["by_tf_horizon"])
            by_reg = _summarize_group(tb["by_regime"])
            by_vol = _summarize_group(tb["by_volatility_condition"])
            by_sess = _summarize_group(tb["by_session_window"])
            by_dir = _summarize_group(tb["by_direction"])
            by_prov = _summarize_group(tb["by_provenance_tier"])
            by_cls = _summarize_group(tb["by_cluster"])
            by_pat = _summarize_group(tb["by_pattern"])
            by_exp = _summarize_group(tb["by_expert"])
            by_reg_exp = _summarize_group(tb["by_regime_expert"])
            by_ctx_exp = _summarize_group(tb["by_context_expert"])
            by_spec = _summarize_group(tb["by_specialist"])
            by_rl = _summarize_group(tb["by_rl_policy"])
            by_uni = _summarize_group(tb["by_unified_system"])

            abs_rows = tb["abstain_audit"]
            n_abs = len(abs_rows)
            n_abs_avoided = sum(1 for r in abs_rows if not r["would_have_won"])
            n_abs_rl = sum(1 for r in abs_rows if r["rl_abstained"])
            n_abs_rl_avoided = sum(1 for r in abs_rows if r["rl_abstained"] and not r["would_have_won"])

            tracks_summary[trk] = {
                "otc_track": trk,
                "overall": ov,
                "eligible_predictions": track_eligible.get(trk, 0),
                "hold_resolved_count": len(tb["hold_resolved"]),
                "abstain_audit": {
                    "hold_counterfactual_count": n_abs,
                    "avoided_loss_count": n_abs_avoided,
                    "avoided_loss_pct": round(n_abs_avoided / n_abs * 100.0, 2) if n_abs > 0 else 0.0,
                    "rl_abstained_count": n_abs_rl,
                    "rl_avoided_loss_pct": round(n_abs_rl_avoided / n_abs_rl * 100.0, 2) if n_abs_rl > 0 else 0.0,
                },
                "by_instrument": by_inst,
                "by_timeframe": by_tf,
                "by_horizon": by_hz,
                "by_tf_horizon": by_tf_hz,
                "by_regime": by_reg,
                "by_volatility_condition": by_vol,
                "by_session_window": by_sess,
                "by_direction": by_dir,
                "by_provenance_tier": by_prov,
                "by_cluster": by_cls,
                "by_pattern": by_pat,
                "by_expert": by_exp,
                "by_regime_expert": by_reg_exp,
                "by_context_expert": by_ctx_exp,
                "by_specialist": by_spec,
                "by_rl_policy": by_rl,
                "by_unified_system": by_uni,
            }
            for k, v in by_exp.items():
                flat_experts[f"{trk}|{k}"] = v
            for k, v in by_hz.items():
                flat_horizons[f"{trk}|{k}"] = v
            for k, v in by_reg.items():
                flat_regimes[f"{trk}|{k}"] = v
            for k, v in by_cls.items():
                flat_clusters[f"{trk}|{k}"] = v
            for k, v in by_spec.items():
                flat_specialists[f"{trk}|{k}"] = v

        snapshot = {
            "schema_version": "QUOTEX-OUTCOME-INTELLIGENCE-v1.0",
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "evidence_mode": "VERIFIED_GENUINE_ONLY" if genuine_only else "ISOLATED_RESEARCH_UNRESTRICTED",
            "genuine_only": genuine_only,
            "genuine_resolved_directional_total": sum(
                tracks_summary[t]["overall"]["n_resolved"] for t in ("OTC", "NON_OTC")
            ),
            "verified_source_resolved_total": verified_source_dir_cnt,
            "user_attested_resolved_total": user_attested_dir_cnt,
            "hold_resolved_total": unresolved_hold_count,
            "excluded_non_genuine_outcomes": excluded_non_genuine,
            "tracks": tracks_summary,
            "by_track_expert": flat_experts,
            "by_track_horizon": flat_horizons,
            "by_track_regime": flat_regimes,
            "by_track_cluster": flat_clusters,
            "by_track_specialist": flat_specialists,
            "execution_quarantined": True,
        }
        if persist_snapshot:
            with self._lock:
                _atomic_write_json(self._snapshot_path(genuine_only), snapshot)
        return snapshot

    def load_or_refresh(
        self,
        *,
        genuine_only: bool = True,
        persist_snapshot: bool = True,
    ) -> dict[str, Any]:
        return self.analyze_outcomes(genuine_only=genuine_only, persist_snapshot=persist_snapshot)
