"""Stage 08 — Adaptive Trust & Dynamic Expert Weighting Engine for JARVIS Quotex.

Implements strict empirical accountability for every predictive component:
- Components earn/lose influence from genuine resolved directional outcomes ONLY.
- Small samples undergo conservative Beta-Binomial shrinkage (`PRIOR_STRENGTH = 14.0`).
- Components with < `MIN_PROVEN_OBS` (12) remain explicitly marked `EXPERIMENTAL`
  and never gain elevated trust (> 1.0x) over proven baselines.
- Penalizes high Brier score, calibration ECE, recent performance deterioration,
  low coverage, and chronological instability across periods.
- Enforces anti-dominance share caps (`MAX_EXPERT_WEIGHT_SHARE = 0.40`) and
  strict `OTC` vs `NON_OTC` track separation.
- Synthetic/sandbox/unprovenanced observations NEVER influence trust updates.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import Any

from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_instruments import QuotexOTCClassification
from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"

MIN_PROVEN_OBS = 12
PRIOR_STRENGTH = 14.0
MULT_FLOOR = 0.35
MULT_CEILING = 1.50
MAX_EXPERT_WEIGHT_SHARE = 0.40

EXPERT_KEYS: tuple[str, ...] = (
    "market_structure",
    "trend",
    "reversal",
    "volatility",
    "pattern_memory",
    "ml_ensemble",
    "neural_candidate",
    "external_context",
)


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return float(default)
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return float(default)
    return parsed if math.isfinite(parsed) else float(default)


def _clip(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _normalize_track(raw: QuotexOTCClassification | str) -> str:
    if isinstance(raw, QuotexOTCClassification):
        s = raw.value
    else:
        s = str(raw or "").strip().upper().replace("-", "_")
    if s not in ("OTC", "NON_OTC"):
        raise ValueError(f"Adaptive trust requires strict 'OTC' or 'NON_OTC' track, got '{raw}'.")
    return s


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


def _score_component_trust(stats: dict[str, Any] | None, *, label: str) -> dict[str, Any]:
    """Compute shrunk trust score, maturity status, and bounded multiplier from resolved metrics."""
    if not isinstance(stats, dict) or int(stats.get("n_resolved", 0) or 0) <= 0:
        return {
            "component": label,
            "status": "EXPERIMENTAL",
            "n_resolved": 0,
            "n_effective_independent": 0.0,
            "directional_accuracy_pct": None,
            "posterior_accuracy_pct": 50.0,
            "wilson_ci_95_pct": None,
            "wilson_lower_bound": None,
            "brier_score": None,
            "calibration_ece": None,
            "chronological_stability": 0.5,
            "recent_deterioration_pp": 0.0,
            "trust_score": 0.5,
            "multiplier": 1.0,
            "reason": "No genuine resolved observations yet; capped neutral (EXPERIMENTAL).",
        }

    n = int(stats.get("n_resolved", 0) or 0)
    n_eff = max(0.0, _safe_float(stats.get("n_effective_independent"), float(n)))
    wins = int(stats.get("n_wins", 0) or 0)
    eff_wins = _safe_float(stats.get("effective_wins"), float(wins))
    # Overlap-aware Bayesian posterior: overlapping windows cannot inflate sample strength above n_eff
    eff_base = min(float(n), n_eff) if n_eff > 0 else float(n)
    eff_w_base = min(eff_base, max(0.0, eff_wins)) if n_eff > 0 else float(wins)
    post_acc = (eff_w_base + PRIOR_STRENGTH * 0.5) / (eff_base + PRIOR_STRENGTH)
    wilson_lo = _clip(_safe_float(stats.get("wilson_lower_bound"), 0.0), 0.0, 1.0)
    brier = _clip(_safe_float(stats.get("brier_score"), 0.25), 0.0, 1.0)
    ece = _clip(_safe_float(stats.get("calibration_ece"), 0.0), 0.0, 1.0)
    chron_stab = _clip(_safe_float(stats.get("chronological_stability"), 0.5), 0.0, 1.0)
    det_pp = _safe_float(stats.get("recent_deterioration_pp"), 0.0)
    cov_pct = stats.get("coverage_pct")

    if eff_base < MIN_PROVEN_OBS:
        # Small-sample rule: unproven components remain EXPERIMENTAL and CANNOT raise influence > 1.0
        small_down = max(0.82, 1.0 - max(0.0, 0.45 - post_acc) * 1.2)
        return {
            "component": label,
            "status": "EXPERIMENTAL",
            "n_resolved": n,
            "n_effective_independent": round(eff_base, 2),
            "directional_accuracy_pct": round(_safe_float(stats.get("directional_accuracy_pct"), 0.0), 2),
            "posterior_accuracy_pct": round(post_acc * 100.0, 2),
            "wilson_lower_bound": round(wilson_lo, 4),
            "brier_score": round(brier, 5),
            "calibration_ece": round(ece, 5),
            "chronological_stability": round(chron_stab, 4),
            "recent_deterioration_pp": round(det_pp, 2),
            "trust_score": round(0.45 + 0.05 * (eff_base / MIN_PROVEN_OBS), 4),
            "multiplier": round(_clip(small_down, 0.80, 1.0), 4),
            "reason": (
                f"Independent effective sample n_eff={eff_base:.1f} (raw n={n}) < {MIN_PROVEN_OBS} required; "
                "kept EXPERIMENTAL with conservative shrinkage."
            ),
        }

    # Proven independent sample (`n_eff >= 12`) evaluation
    sample_ramp = min(1.0, eff_base / 28.0)
    decay_factor = max(0.50, 1.0 - max(0.0, det_pp - 6.0) / 32.0)
    stab_factor = 0.72 + 0.28 * chron_stab
    cov_factor = min(1.0, float(cov_pct) / 20.0) if (cov_pct is not None and float(cov_pct) < 20.0) else 1.0

    perf_edge = (
        (post_acc - 0.50) * 1.85
        + 0.45 * max(0.0, wilson_lo - 0.42)
        - 0.75 * max(0.0, brier - 0.25)
        - 0.65 * max(0.0, ece - 0.08)
    )
    if post_acc < 0.48 or det_pp >= 14.0 or (brier > 0.30 and post_acc < 0.52):
        # Active demotion on weak, miscalibrated, or deteriorating performance
        penalty = max(0.08, (0.50 - min(post_acc, 0.50)) * 1.8 + max(0.0, det_pp - 8.0) / 40.0 + max(0.0, brier - 0.25))
        raw_mult = 1.0 - penalty * (0.60 + 0.40 * sample_ramp)
        mult = _clip(raw_mult, MULT_FLOOR, 0.88)
        status = "DEGRADED"
        trust_score = _clip(0.45 - penalty * 0.45, 0.05, 0.49)
        reason = (
            f"Degraded genuine performance (n={n}, post={post_acc*100:.1f}%, Brier={brier:.3f}, "
            f"recent_drop={det_pp:+.1f}pp); trust reduced to {mult:.2f}x."
        )
    elif post_acc >= 0.535 and wilson_lo >= 0.42 and perf_edge > 0.03:
        boost = perf_edge * sample_ramp * decay_factor * stab_factor * cov_factor
        mult = _clip(1.0 + boost, 1.0, MULT_CEILING)
        status = "HIGH_TRUST" if (mult >= 1.22 and chron_stab >= 0.65 and det_pp < 5.0) else "PROVEN"
        trust_score = _clip(0.55 + boost * 0.75, 0.52, 0.96)
        reason = (
            f"{status} (n={n}, post={post_acc*100:.1f}%, WilsonLo={wilson_lo*100:.1f}%, "
            f"Stab={chron_stab:.2f}, Brier={brier:.3f}); trust={mult:.2f}x."
        )
    else:
        mult = _clip(1.0 + perf_edge * 0.35 * decay_factor, 0.86, 1.06)
        status = "PROVEN_NEUTRAL"
        trust_score = _clip(0.50 + perf_edge * 0.35, 0.42, 0.62)
        reason = f"Neutral proven baseline (n={n}, post={post_acc*100:.1f}%, Brier={brier:.3f})."

    return {
        "component": label,
        "status": status,
        "n_resolved": n,
        "n_effective_independent": round(eff_base, 2),
        "directional_accuracy_pct": round(_safe_float(stats.get("directional_accuracy_pct"), 0.0), 2),
        "posterior_accuracy_pct": round(post_acc * 100.0, 2),
        "wilson_lower_bound": round(wilson_lo, 4),
        "brier_score": round(brier, 5),
        "calibration_ece": round(ece, 5),
        "chronological_stability": round(chron_stab, 4),
        "recent_deterioration_pp": round(det_pp, 2),
        "trust_score": round(float(trust_score), 4),
        "multiplier": round(float(mult), 4),
        "reason": reason,
    }


def _apply_anti_dominance_cap(mult_map: dict[str, float], max_share: float = MAX_EXPERT_WEIGHT_SHARE) -> dict[str, float]:
    """Prevent any single component multiplier from seizing > max_share of group weight."""
    if len(mult_map) <= 1:
        return dict(mult_map)
    vals = {k: max(MULT_FLOOR, _safe_float(v, 1.0)) for k, v in mult_map.items()}
    total = sum(vals.values())
    if total <= 1e-9:
        return vals
    cap = max_share * total
    capped = dict(vals)
    changed = False
    for k, v in vals.items():
        if v > cap:
            capped[k] = round(max(1.0, cap), 4)
            changed = True
    return {k: round(v, 4) for k, v in capped.items()} if changed else {k: round(v, 4) for k, v in vals.items()}


class QuotexAdaptiveTrustEngine:
    """Computes strictly separated OTC vs NON_OTC adaptive trust weights from genuine outcomes."""

    def __init__(
        self,
        *,
        outcome_intel: QuotexOutcomeIntelligence | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.outcome_intel = outcome_intel or QuotexOutcomeIntelligence(research_root=research_root)
        self.research_root = self.outcome_intel.research_root if research_root is None else _resolve_research_root(research_root)
        assert_isolated_storage_write(self.research_root)
        self.trust_dir = self.research_root / "adaptive_trust"
        assert_isolated_storage_write(self.trust_dir)
        self.trust_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _track_path(self, track: str) -> Path:
        return self.trust_dir / f"adaptive_trust_{track.lower()}.json"

    def compute_track_trust(
        self,
        otc_classification: QuotexOTCClassification | str,
        *,
        reference_cutoff_utc: datetime | None = None,
        persist: bool = False,
        outcome_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compute empirical adaptive trust strictly from GENUINE resolved outcomes for one track."""
        track = _normalize_track(otc_classification)
        snap = outcome_snapshot
        if not isinstance(snap, dict) or not bool(snap.get("genuine_only", False)):
            snap = self.outcome_intel.analyze_outcomes(
                genuine_only=True,
                reference_cutoff_utc=reference_cutoff_utc,
                persist_snapshot=False,
            )

        trk_data = ((snap.get("tracks") or {}).get(track) or {}) if isinstance(snap, dict) else {}

        # 1. Seven predictive experts + anti-dominance share cap
        by_exp = trk_data.get("by_expert") or {}
        experts_detail: dict[str, dict[str, Any]] = {}
        raw_exp_mults: dict[str, float] = {}
        for exp_name in EXPERT_KEYS:
            scored = _score_component_trust(by_exp.get(exp_name), label=exp_name)
            experts_detail[exp_name] = scored
            raw_exp_mults[exp_name] = float(scored["multiplier"])
        capped_exp_mults = _apply_anti_dominance_cap(raw_exp_mults, max_share=MAX_EXPERT_WEIGHT_SHARE)
        for exp_name, m in capped_exp_mults.items():
            experts_detail[exp_name]["multiplier"] = m

        # 2. Regime-conditioned & full multi-dimensional contextual expert reliability
        by_reg_exp = trk_data.get("by_regime_expert") or {}
        regime_experts_detail: dict[str, dict[str, Any]] = {}
        for re_key, re_stats in sorted(by_reg_exp.items()):
            regime_experts_detail[re_key] = _score_component_trust(re_stats, label=re_key)

        by_ctx_exp = trk_data.get("by_context_expert") or {}
        context_experts_detail: dict[str, dict[str, Any]] = {}
        for ce_key, ce_stats in sorted(by_ctx_exp.items()):
            context_experts_detail[ce_key] = _score_component_trust(ce_stats, label=ce_key)

        # 3. Supervised specialists, clusters, patterns, horizons, instruments
        specialists_detail = {
            k: _score_component_trust(v, label=k)
            for k, v in sorted((trk_data.get("by_specialist") or {}).items())
        }
        clusters_detail: dict[str, dict[str, Any]] = {}
        for cid_k, c_stats in sorted((trk_data.get("by_cluster") or {}).items()):
            sc = _score_component_trust(c_stats, label=cid_k)
            sc["cluster_validated_by_outcomes"] = sc["status"] in ("PROVEN", "HIGH_TRUST", "PROVEN_NEUTRAL")
            clusters_detail[cid_k] = sc

        patterns_detail = {
            k: _score_component_trust(v, label=k)
            for k, v in sorted((trk_data.get("by_pattern") or {}).items())
        }
        horizons_detail = {
            k: _score_component_trust(v, label=k)
            for k, v in sorted((trk_data.get("by_horizon") or {}).items())
        }
        instruments_detail = {
            k: _score_component_trust(v, label=k)
            for k, v in sorted((trk_data.get("by_instrument") or {}).items())
        }

        # 4. Cross-paradigm unified trust allocation (proven outcomes override static caps safely)
        ov_scored = _score_component_trust(trk_data.get("overall"), label=f"{track}_OVERALL")
        rl_audit = trk_data.get("abstain_audit") or {}
        n_rl_abs = int(rl_audit.get("rl_abstained_count", 0) or 0)
        rl_avoided_pct = _safe_float(rl_audit.get("rl_avoided_loss_pct"), 0.0)
        rl_by_act = trk_data.get("by_rl_policy") or {}
        rl_dir_n = sum(int(v.get("n_resolved", 0) or 0) for k, v in rl_by_act.items() if k != "ABSTAIN_WAIT")
        rl_dir_wins = sum(int(v.get("n_wins", 0) or 0) for k, v in rl_by_act.items() if k != "ABSTAIN_WAIT")

        proven_clusters = [c for c in clusters_detail.values() if c["status"] in ("PROVEN", "HIGH_TRUST")]
        degraded_clusters = [c for c in clusters_detail.values() if c["status"] == "DEGRADED"]
        if proven_clusters and not degraded_clusters:
            unsup_trust_cap = 0.55
        elif degraded_clusters:
            unsup_trust_cap = 0.12
        else:
            unsup_trust_cap = 0.30

        if n_rl_abs >= MIN_PROVEN_OBS:
            rl_trust_cap = 0.65 if rl_avoided_pct >= 52.0 else (0.18 if rl_avoided_pct < 42.0 else 0.40)
        elif rl_dir_n >= MIN_PROVEN_OBS:
            rl_post = (rl_dir_wins + 6.0) / (rl_dir_n + 12.0)
            rl_trust_cap = 0.58 if rl_post >= 0.54 else (0.18 if rl_post < 0.47 else 0.35)
        else:
            rl_trust_cap = 0.35  # Cap unproven RL strictly below proven supervised baseline

        sup_trust_cap = round(_clip(0.35 + 0.55 * float(ov_scored["trust_score"]), 0.25, 0.90), 3)
        paradigm_trust = {
            "supervised": {
                "trust_cap": sup_trust_cap,
                "status": ov_scored["status"],
                "n_resolved": ov_scored["n_resolved"],
            },
            "unsupervised": {
                "trust_cap": unsup_trust_cap,
                "proven_cluster_count": len(proven_clusters),
                "degraded_cluster_count": len(degraded_clusters),
            },
            "rl": {
                "trust_cap": rl_trust_cap,
                "rl_abstained_count": n_rl_abs,
                "rl_avoided_loss_pct": rl_avoided_pct,
                "rl_directional_n": rl_dir_n,
            },
        }

        payload = {
            "schema_version": "QUOTEX-ADAPTIVE-TRUST-v1.0",
            "otc_track": track,
            "genuine_only": True,
            "min_proven_observations": MIN_PROVEN_OBS,
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "overall_track_trust": ov_scored,
            "experts": experts_detail,
            "expert_multipliers_for_aggregator": capped_exp_mults,
            "regime_experts": regime_experts_detail,
            "context_experts": context_experts_detail,
            "specialists": specialists_detail,
            "clusters": clusters_detail,
            "patterns": patterns_detail,
            "horizons": horizons_detail,
            "instruments": instruments_detail,
            "paradigm_trust": paradigm_trust,
            "execution_quarantined": True,
        }

        if persist:
            with self._lock:
                path = self._track_path(track)
                assert_isolated_storage_write(path)
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                assert_isolated_storage_write(tmp)
                tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                tmp.replace(path)

        return payload

    def get_effective_expert_multipliers(
        self,
        otc_classification: QuotexOTCClassification | str,
        *,
        market_regime: str = "RANGING",
        reference_cutoff_utc: datetime | None = None,
    ) -> dict[str, float]:
        """Return causal track-isolated adaptive multipliers per expert (with optional regime override)."""
        trust = self.compute_track_trust(
            otc_classification,
            reference_cutoff_utc=reference_cutoff_utc,
            persist=False,
        )
        base = dict(trust.get("expert_multipliers_for_aggregator") or {k: 1.0 for k in EXPERT_KEYS})
        reg_u = str(market_regime or "RANGING").strip().upper()
        reg_map = trust.get("regime_experts") or {}
        for exp_name in EXPERT_KEYS:
            re_entry = reg_map.get(f"{reg_u}|{exp_name}")
            if isinstance(re_entry, dict) and float(re_entry.get("n_effective_independent", re_entry.get("n_resolved", 0)) or 0) >= MIN_PROVEN_OBS:
                # Blend overall expert multiplier with proven regime-specific performance
                base[exp_name] = round(0.55 * float(base.get(exp_name, 1.0)) + 0.45 * float(re_entry["multiplier"]), 4)
        return _apply_anti_dominance_cap(base, max_share=MAX_EXPERT_WEIGHT_SHARE)

    def get_contextual_expert_profile(
        self,
        otc_classification: QuotexOTCClassification | str,
        *,
        instrument: str | None = None,
        timeframe: str | None = None,
        horizon: str | None = None,
        market_regime: str = "RANGING",
        volatility_condition: str = "STABLE_VOLATILITY",
        session_window: str = "UNKNOWN",
        provenance_tier: str = "UNKNOWN_PROVENANCE",
        direction: str | None = None,
        reference_cutoff_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Evaluate every expert's contextual reliability across all Stage 13 dimensions."""
        track = _normalize_track(otc_classification)
        trust = self.compute_track_trust(
            track,
            reference_cutoff_utc=reference_cutoff_utc,
            persist=False,
        )
        experts_global = trust.get("experts") or {}
        ctx_map = trust.get("context_experts") or {}

        prefixes: list[str] = [f"reg:{str(market_regime or 'RANGING').strip().upper()}"]
        if instrument:
            prefixes.append(f"inst:{str(instrument).strip().upper()}")
        if timeframe:
            prefixes.append(f"tf:{str(timeframe).strip().lower()}")
        if horizon:
            prefixes.append(f"hz:{str(horizon).strip().lower()}")
        if volatility_condition:
            prefixes.append(f"vol:{str(volatility_condition).strip().upper()}")
        if session_window:
            prefixes.append(f"sess:{str(session_window).strip().upper()}")
        if provenance_tier:
            prefixes.append(f"prov:{str(provenance_tier).strip().upper()}")
        if direction in ("BUY", "SELL"):
            prefixes.append(f"dir:{direction}")

        raw_mults: dict[str, float] = {}
        expert_profiles: dict[str, dict[str, Any]] = {}
        for exp_name in EXPERT_KEYS:
            g_entry = dict(experts_global.get(exp_name) or _score_component_trust(None, label=exp_name))
            proven_slices: list[tuple[str, dict[str, Any]]] = []
            observed_slices: dict[str, Any] = {}
            for pref in prefixes:
                ckey = f"{pref}|{exp_name}"
                c_entry = ctx_map.get(ckey)
                if isinstance(c_entry, dict) and int(c_entry.get("n_resolved", 0) or 0) > 0:
                    observed_slices[pref] = {
                        "status": c_entry.get("status"),
                        "n_resolved": c_entry.get("n_resolved"),
                        "n_effective_independent": c_entry.get("n_effective_independent"),
                        "posterior_accuracy_pct": c_entry.get("posterior_accuracy_pct"),
                        "brier_score": c_entry.get("brier_score"),
                        "multiplier": c_entry.get("multiplier"),
                    }
                    if float(c_entry.get("n_effective_independent", 0.0) or 0.0) >= MIN_PROVEN_OBS:
                        proven_slices.append((pref, c_entry))

            base_m = float(g_entry.get("multiplier", 1.0) or 1.0)
            if proven_slices:
                # Shrunk average over proven contextual slices, blended 50/50 with global expert trust
                ctx_avg_m = sum(float(e["multiplier"]) for _, e in proven_slices) / len(proven_slices)
                blended_m = round(_clip(0.50 * base_m + 0.50 * ctx_avg_m, MULT_FLOOR, MULT_CEILING), 4)
                eff_status = proven_slices[0][1].get("status", g_entry.get("status", "EXPERIMENTAL"))
            else:
                blended_m = round(_clip(base_m, MULT_FLOOR, MULT_CEILING), 4)
                eff_status = str(g_entry.get("status", "EXPERIMENTAL"))

            raw_mults[exp_name] = blended_m
            expert_profiles[exp_name] = {
                **g_entry,
                "contextual_status": eff_status,
                "contextual_multiplier": blended_m,
                "matched_proven_contexts": [p for p, _ in proven_slices],
                "observed_context_slices": observed_slices,
            }

        capped = _apply_anti_dominance_cap(raw_mults, max_share=MAX_EXPERT_WEIGHT_SHARE)
        for exp_name, cm in capped.items():
            expert_profiles[exp_name]["effective_multiplier"] = cm
            expert_profiles[exp_name]["baseline_equal_weight_delta"] = round(cm - 1.0, 4)

        return {
            "schema_version": "QUOTEX-CONTEXTUAL-TRUST-v1.0",
            "otc_track": track,
            "genuine_only": True,
            "min_proven_independent_obs": MIN_PROVEN_OBS,
            "multipliers": capped,
            "experts": expert_profiles,
        }

    def refresh_all_tracks(
        self,
        *,
        reference_cutoff_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Compute and persist adaptive trust snapshots separately for OTC and NON_OTC tracks."""
        snap = self.outcome_intel.analyze_outcomes(
            genuine_only=True,
            reference_cutoff_utc=reference_cutoff_utc,
            persist_snapshot=True,
        )
        otc_res = self.compute_track_trust("OTC", reference_cutoff_utc=reference_cutoff_utc, persist=True, outcome_snapshot=snap)
        non_res = self.compute_track_trust("NON_OTC", reference_cutoff_utc=reference_cutoff_utc, persist=True, outcome_snapshot=snap)
        return {
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "genuine_resolved_directional_total": snap.get("genuine_resolved_directional_total", 0),
            "tracks": {
                "OTC": otc_res,
                "NON_OTC": non_res,
            },
            "execution_quarantined": True,
        }

    def load_track_trust(self, otc_classification: QuotexOTCClassification | str) -> dict[str, Any] | None:
        track = _normalize_track(otc_classification)
        path = self._track_path(track)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("otc_track") == track and bool(raw.get("genuine_only", False)):
                return raw
        except Exception:
            pass
        return None
