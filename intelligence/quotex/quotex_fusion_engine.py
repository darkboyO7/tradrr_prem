"""Stage 13 — Central Predictive Intelligence Fusion & Decision Optimization Engine for JARVIS Quotex.

Unifies all Quotex predictive components into one governed, adaptive evidence-fusion layer
without duplicating engines, providers, or databases:
- Inputs integrated: Market Structure, Multi-Timeframe Analysis, Pattern Recognition,
  Behavioural Market Memory, Supervised ML Ensemble, Conditional Neural Research Candidates,
  Unsupervised Regime & Novelty Discovery, Reinforcement-Learning Abstention/Horizon Policy,
  Stage 12 External Market Context, Volatility & Session Intelligence, Contextual Adaptive
  Trust (`QuotexAdaptiveTrustEngine`), and Leak-Free Chronological Calibration
  (`QuotexConfidenceCalibrator`).

Core Stage 13 Capabilities:
1. Contextual expert weighting with statistical shrinkage & `<= 0.40` anti-dominance share cap
   plus continuous Equal-Weight Baseline comparison.
2. Eight-channel structured contradiction & agreement engine separating benign confidence
   spread from material directional conflicts.
3. Multi-dimensional reliability & calibration drift awareness (zero synthetic calibration).
4. Seven-state intelligent abstention & decision optimization balancing accuracy and coverage.
5. Strictly grounded, audit-traceable explanations omitting unavailable sources.
6. Strict `OTC` vs `NON_OTC` track isolation and permanent Quotex execution quarantine.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
import math
import os
from pathlib import Path
import threading
from typing import Any

logger = logging.getLogger("quotex_fusion_engine")

from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine
from intelligence.quotex.quotex_horizon_confidence import QuotexConfidenceCalibrator
from intelligence.quotex.quotex_instruments import QuotexInstrumentProfile, QuotexOTCClassification

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"
FUSION_SCHEMA_VERSION = "QUOTEX-FUSION-v1.0"

ALL_FUSION_EXPERTS: tuple[str, ...] = (
    "market_structure",
    "trend",
    "reversal",
    "volatility",
    "pattern_memory",
    "ml_ensemble",
    "neural_candidate",
    "external_context",
)

DECISION_CATEGORIES: tuple[str, ...] = (
    "DIRECTIONALLY_PROMISING",
    "INSUFFICIENT_EVIDENCE",
    "CONFLICTING_EVIDENCE",
    "UNFAMILIAR_MARKET",
    "POOR_DATA_QUALITY",
    "HIGH_EVENT_RISK",
    "UNRELIABLE_CALIBRATION",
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


def _resolve_research_root(research_root: Path | str | None) -> Path:
    if research_root is not None and str(research_root).strip():
        return Path(research_root)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "quotex_research"
    res_dir = get_research_dir()
    if res_dir is not None:
        return res_dir / "quotex"
    return DEFAULT_QUOTEX_RESEARCH_ROOT


def _atomic_write_json(path: Path, payload: Any) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class QuotexPredictiveFusionEngine:
    """Central Stage 13 Predictive Evidence Fusion, Contradiction & Decision Optimizer."""

    def __init__(
        self,
        *,
        trust_engine: QuotexAdaptiveTrustEngine | None = None,
        research_root: Path | str | None = None,
    ) -> None:
        self.trust_engine = trust_engine
        if research_root is None and trust_engine is not None:
            self.research_root = trust_engine.research_root
        else:
            self.research_root = _resolve_research_root(research_root)
        assert_isolated_storage_write(self.research_root)
        self.fusion_dir = self.research_root / "fusion"
        assert_isolated_storage_write(self.fusion_dir)
        self.fusion_dir.mkdir(parents=True, exist_ok=True)
        self._state_path = self.fusion_dir / "fusion_telemetry.json"
        self._lock = threading.RLock()

    def _load_state(self) -> dict[str, Any]:
        default = {
            "schema_version": FUSION_SCHEMA_VERSION,
            "total_fusions": 0,
            "directional_count": 0,
            "abstained_hold_count": 0,
            "no_trade_count": 0,
            "category_counts": {k: 0 for k in DECISION_CATEGORIES},
            "recent_disagreement_by_symbol": {},
            "recent_decisions": [],
            "updated_at_utc": "",
        }
        if not self._state_path.exists():
            return default
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = {**default, **raw}
                cats = {k: int((raw.get("category_counts") or {}).get(k, 0) or 0) for k in DECISION_CATEGORIES}
                merged["category_counts"] = cats
                return merged
        except Exception:
            pass
        return default

    # ------------------------------------------------------------------
    # 1. Contextual Reliability & Bounded Adaptive Weighting
    # ------------------------------------------------------------------

    def compute_contextual_fusion_weights(
        self,
        *,
        profile: QuotexInstrumentProfile,
        timeframe: str,
        horizon: str,
        structure: dict[str, Any],
        pattern_summary: dict[str, Any],
        memory_summary: dict[str, Any],
        external_context: dict[str, Any] | None = None,
        neural_result: tuple[float, float, float | None, str] | None = None,
        provenance_tier: str = "UNKNOWN_PROVENANCE",
        active_policy: dict[str, Any] | None = None,
        reference_cutoff_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Compute bounded contextual trust + condition multipliers per expert."""
        track = profile.analysis_track if profile.analysis_track in ("OTC", "NON_OTC") else ("OTC" if profile.is_otc else "NON_OTC")
        regime = str(structure.get("regime", "RANGING")).upper()
        vol_trans = str(structure.get("volatility_transition", "STABLE_VOLATILITY")).upper()
        sess_win = str(structure.get("session_window", "UNKNOWN")).upper()
        trans_state = str(structure.get("regime_transition_state", "STABLE_REGIME")).upper()
        rev_p = _safe_float(structure.get("reversal_probability"), 0.0)
        exh_sc = _safe_float(structure.get("exhaustion_score"), 0.0)
        ess = _safe_float(memory_summary.get("effective_sample_size"), 0.0) if isinstance(memory_summary, dict) else 0.0

        policy = active_policy if isinstance(active_policy, dict) else {}
        trust_blend = _clip(_safe_float(policy.get("adaptive_trust_blend"), 0.70), 0.0, 1.0)

        trust_profile: dict[str, Any] = {}
        if self.trust_engine is not None:
            try:
                trust_profile = self.trust_engine.get_contextual_expert_profile(
                    track,
                    instrument=profile.canonical_symbol,
                    timeframe=timeframe,
                    horizon=horizon,
                    market_regime=regime,
                    volatility_condition=vol_trans,
                    session_window=sess_win,
                    provenance_tier=provenance_tier,
                    reference_cutoff_utc=reference_cutoff_utc,
                )
            except Exception:
                trust_profile = {}

        raw_trust_mults = trust_profile.get("multipliers") if isinstance(trust_profile.get("multipliers"), dict) else {}
        exp_details = trust_profile.get("experts") if isinstance(trust_profile.get("experts"), dict) else {}

        # Condition-specific contextual gating rules (Stage 13 Section 3)
        cond_adj: dict[str, float] = {k: 1.0 for k in ALL_FUSION_EXPERTS}
        cond_reasons: dict[str, str] = {}

        if regime in ("TRENDING_BULL", "TRENDING_BEAR"):
            cond_adj["market_structure"] = 1.12
            cond_reasons["market_structure"] = "Established trending regime boosts structural follow-through weight."
        if rev_p >= 0.55 and exh_sc >= 0.45:
            cond_adj["reversal"] = 1.16
            cond_reasons["reversal"] = f"Validated exhaustion/reversal condition (P_rev={rev_p:.2f}, exh={exh_sc:.2f})."
        if vol_trans in ("VOLATILITY_EXPANSION", "VOLATILITY_CONTRACTION") or trans_state in ("ACTIVE_TRANSITION", "VOLATILITY_REGIME_SHIFT"):
            cond_adj["volatility"] = 1.18
            cond_reasons["volatility"] = f"Regime/volatility transition active ({vol_trans}/{trans_state})."
        if ess >= 6.0:
            cond_adj["pattern_memory"] = 1.12
            cond_reasons["pattern_memory"] = f"Sufficient independent memory support (ESS={ess:.1f} >= 6.0)."
        else:
            cond_adj["pattern_memory"] = 0.78
            cond_reasons["pattern_memory"] = f"Low memory support (ESS={ess:.1f} < 6.0); damped conservatively."

        # External context weight respects OTC isolation & source freshness
        ext_fresh = str((external_context or {}).get("overall_freshness", "OFFLINE_NO_DATA"))
        ext_otc_iso = bool(((external_context or {}).get("identity") or {}).get("otc_isolated_context_only", track == "OTC"))
        if ext_otc_iso or track == "OTC":
            cond_adj["external_context"] = 0.35
            cond_reasons["external_context"] = "OTC isolation blocks external proxy voting."
        elif ext_fresh == "FRESH":
            cond_adj["external_context"] = 1.08
            cond_reasons["external_context"] = "Fresh underlying FX/Crypto/Macro context available."
        elif ext_fresh == "PARTIAL_STALE":
            cond_adj["external_context"] = 0.65
            cond_reasons["external_context"] = "Partially stale external feeds damped conservatively."
        else:
            cond_adj["external_context"] = 0.35
            cond_reasons["external_context"] = f"External feeds {ext_fresh}; voting suspended."

        # Neural research candidate NEVER elevated unless verified incremental OOS value
        nn_src = str(neural_result[3]) if (isinstance(neural_result, (tuple, list)) and len(neural_result) >= 4) else ""
        if "OOS_VERIFIED" in nn_src or "PROMOTED" in nn_src:
            cond_adj["neural_candidate"] = 1.05
            cond_reasons["neural_candidate"] = "OOS-verified neural research candidate."
        else:
            cond_adj["neural_candidate"] = 0.85
            cond_reasons["neural_candidate"] = "Unverified or absent neural candidate kept conservative (RESEARCH_ONLY)."

        blended_mults: dict[str, float] = {}
        expert_meta: dict[str, dict[str, Any]] = {}
        for name in ALL_FUSION_EXPERTS:
            t_raw = _safe_float(raw_trust_mults.get(name), 1.0)
            t_eff = (1.0 - trust_blend) + trust_blend * t_raw
            comb = round(_clip(t_eff * cond_adj.get(name, 1.0), 0.35, 1.55), 4)
            blended_mults[name] = comb
            ed = exp_details.get(name) if isinstance(exp_details.get(name), dict) else {}
            expert_meta[name] = {
                "trust_multiplier": round(t_eff, 4),
                "context_condition_multiplier": round(cond_adj.get(name, 1.0), 4),
                "combined_multiplier": comb,
                "reliability_status": str(ed.get("contextual_status") or ed.get("status") or "EXPERIMENTAL"),
                "n_resolved": int(ed.get("n_resolved", 0) or 0),
                "n_effective_independent": _safe_float(ed.get("n_effective_independent"), 0.0),
                "posterior_accuracy_pct": _safe_float(ed.get("posterior_accuracy_pct"), 50.0),
                "brier_score": _safe_float(ed.get("brier_score"), 0.25),
                "matched_contexts": list(ed.get("matched_proven_contexts") or []),
                "condition_note": cond_reasons.get(name, "Standard contextual baseline."),
            }

        return {
            "otc_track": track,
            "multipliers_for_aggregator": blended_mults,
            "expert_reliability_meta": expert_meta,
            "trust_profile_available": bool(trust_profile),
        }

    # ------------------------------------------------------------------
    # 2. Eight-Channel Contradiction & Agreement Intelligence
    # ------------------------------------------------------------------

    def analyze_contradictions(
        self,
        *,
        symbol: str,
        profile: QuotexInstrumentProfile,
        agg: dict[str, Any],
        structure: dict[str, Any],
        mtf_confluence: dict[str, Any],
        pattern_summary: dict[str, Any],
        external_context: dict[str, Any] | None = None,
        unified_snap: dict[str, Any] | None = None,
        data_quality_report: Any = None,
    ) -> dict[str, Any]:
        """Detect & classify 8 structured contradiction dimensions without forcing fake consensus."""
        conflicts: list[dict[str, str]] = []
        experts_map = agg.get("experts") if isinstance(agg.get("experts"), dict) else {}
        expert_dis = _safe_float(agg.get("expert_disagreement"), 0.0)
        severe_exp_conflict = bool(agg.get("severe_conflict", False))
        buy_exps = list(agg.get("buy_experts") or [])
        sell_exps = list(agg.get("sell_experts") or [])

        # Channel 1: HTF vs LTF MTF Disagreement
        conf_state = str(mtf_confluence.get("confluence_state", "")).upper()
        if "CONFLICT" in conf_state:
            sev = "HIGH" if mtf_confluence.get("contradictory_timeframes") else "MODERATE"
            conflicts.append({
                "channel": "MTF_HTF_LTF_DISAGREEMENT",
                "severity": sev,
                "description": f"Multi-timeframe divergence: {conf_state} (contra={mtf_confluence.get('contradictory_timeframes', [])}).",
            })

        # Channel 2: Market Structure/Price-Action vs ML/Neural Model Disagreement
        struct_dirs = [
            int((experts_map.get(k) or {}).get("direction", 0) or 0)
            for k in ("market_structure", "trend", "reversal")
            if isinstance(experts_map.get(k), dict) and bool((experts_map.get(k) or {}).get("active"))
        ]
        model_dirs = [
            int((experts_map.get(k) or {}).get("direction", 0) or 0)
            for k in ("ml_ensemble", "neural_candidate")
            if isinstance(experts_map.get(k), dict) and bool((experts_map.get(k) or {}).get("active"))
        ]
        s_nz = [d for d in struct_dirs if d != 0]
        m_nz = [d for d in model_dirs if d != 0]
        if s_nz and m_nz:
            s_sign = 1 if sum(s_nz) > 0 else (-1 if sum(s_nz) < 0 else 0)
            m_sign = 1 if sum(m_nz) > 0 else (-1 if sum(m_nz) < 0 else 0)
            if s_sign != 0 and m_sign != 0 and s_sign != m_sign:
                conflicts.append({
                    "channel": "STRUCTURE_VS_MODEL_DISAGREEMENT",
                    "severity": "HIGH",
                    "description": f"Market structure ({'BUY' if s_sign > 0 else 'SELL'}) opposes ML/Neural predictions ({'BUY' if m_sign > 0 else 'SELL'}).",
                })

        # Channel 3: External Market Context vs Candle-Derived Evidence (NON_OTC only)
        if not profile.is_otc and isinstance(external_context, dict) and external_context.get("candle_vs_external_agreement") == "CONFLICTING":
            conflicts.append({
                "channel": "EXTERNAL_VS_CANDLE_DISAGREEMENT",
                "severity": "MODERATE",
                "description": (
                    f"External cross-market context ({external_context.get('directional_bias_score', 0.0):+.2f}) "
                    "contradicts local Quotex candle bias."
                ),
            })

        # Channel 4: Supervised Ensemble vs RL Abstention Policy
        rl_s = (unified_snap or {}).get("rl") if isinstance(unified_snap, dict) else {}
        sup_dir = str(agg.get("signal_lean", "HOLD")).upper()
        if isinstance(rl_s, dict) and rl_s.get("available") and bool(rl_s.get("should_abstain")) and sup_dir in ("BUY", "SELL"):
            conflicts.append({
                "channel": "SUPERVISED_VS_RL_DISAGREEMENT",
                "severity": "MODERATE" if rl_s.get("rl_improved_over_baseline") else "LOW",
                "description": f"RL policy recommends ABSTAIN_WAIT against {sup_dir} supervised lean.",
            })

        # Channel 5: Pattern vs Regime Disagreement
        regime = str(structure.get("regime", "RANGING")).upper()
        pat_bias = _safe_float(pattern_summary.get("net_pattern_bias"), 0.0) if isinstance(pattern_summary, dict) else 0.0
        if (regime == "TRENDING_BULL" and pat_bias <= -0.25) or (regime == "TRENDING_BEAR" and pat_bias >= 0.25):
            conflicts.append({
                "channel": "PATTERN_VS_REGIME_DISAGREEMENT",
                "severity": "MODERATE",
                "description": f"Detected pattern bias ({pat_bias:+.2f}) opposes prevailing {regime} regime.",
            })

        # Channel 6: Directional Disagreement Between Experts vs Benign Confidence Spread
        benign_spread_only = False
        if buy_exps and sell_exps:
            conflicts.append({
                "channel": "EXPERT_DIRECTIONAL_SPLIT",
                "severity": "CRITICAL" if severe_exp_conflict else "MODERATE",
                "description": f"BUY experts {buy_exps} conflict directly with SELL experts {sell_exps} (dis={expert_dis:.3f}).",
            })
        elif expert_dis >= 0.14:
            # All leaning same direction, differing only in conviction magnitude
            benign_spread_only = True

        # Channel 7: Sudden Disagreement Increase vs Trailing Symbol Baseline
        sudden_surge = False
        with self._lock:
            st = self._load_state()
            hist_vals = list((st.get("recent_disagreement_by_symbol") or {}).get(symbol, []))
        if len(hist_vals) >= 3:
            baseline_dis = sum(float(v) for v in hist_vals[-6:]) / len(hist_vals[-6:])
            if (expert_dis - baseline_dis) >= 0.14:
                sudden_surge = True
                conflicts.append({
                    "channel": "SUDDEN_DISAGREEMENT_SURGE",
                    "severity": "HIGH",
                    "description": f"Disagreement surged sharply ({expert_dis:.3f} vs trailing mean {baseline_dis:.3f}).",
                })

        # Channel 8: Stale or Unreliable Source Contradiction
        unsup_s = (unified_snap or {}).get("unsupervised") if isinstance(unified_snap, dict) else {}
        ext_fresh = str((external_context or {}).get("overall_freshness", "FRESH"))
        unrel_cond = str(structure.get("unreliable_condition", "NORMAL"))
        is_unfam = bool(isinstance(unsup_s, dict) and unsup_s.get("is_unknown_market_condition"))
        is_deg = bool(isinstance(unsup_s, dict) and unsup_s.get("external_provider_degraded"))
        has_gaps = bool(data_quality_report is not None and int(getattr(data_quality_report, "gap_count", 0) or 0) > 2)
        if unrel_cond != "NORMAL" or is_unfam or is_deg or has_gaps or ext_fresh in ("STALE", "OFFLINE_NO_DATA"):
            reasons_u = []
            if unrel_cond != "NORMAL":
                reasons_u.append(unrel_cond)
            if is_unfam:
                reasons_u.append("UNFAMILIAR_MARKET_STATE")
            if is_deg or ext_fresh in ("STALE", "OFFLINE_NO_DATA"):
                reasons_u.append(f"EXTERNAL_{ext_fresh}")
            if has_gaps:
                reasons_u.append("CANDLE_TIMESTAMP_GAPS")
            conflicts.append({
                "channel": "STALE_OR_UNRELIABLE_SOURCE_CONFLICT",
                "severity": "HIGH" if (unrel_cond != "NORMAL" or is_unfam) else "LOW",
                "description": f"Source/regime reliability degradation: {', '.join(reasons_u)}.",
            })

        # Severity classification & consensus refusal check
        sev_rank = {"NONE": 0, "LOW": 1, "MODERATE": 2, "HIGH": 3, "CRITICAL": 4}
        max_rank = max((sev_rank.get(c["severity"], 0) for c in conflicts), default=0)
        inv_rank = {v: k for k, v in sev_rank.items()}
        overall_severity = inv_rank.get(max_rank, "NONE")
        material_conflicts = [c for c in conflicts if c["severity"] in ("MODERATE", "HIGH", "CRITICAL")]

        should_refuse = bool(
            overall_severity == "CRITICAL"
            or (overall_severity == "HIGH" and len(material_conflicts) >= 2)
            or (severe_exp_conflict and len(material_conflicts) >= 1)
        )
        agreement_score = round(_clip(1.0 - 0.16 * len(material_conflicts) - 0.45 * expert_dis, 0.0, 1.0), 4)

        return {
            "overall_severity": overall_severity,
            "agreement_score": agreement_score,
            "material_conflict_count": len(material_conflicts),
            "total_conflict_flags": len(conflicts),
            "benign_confidence_spread_only": benign_spread_only and not conflicts,
            "sudden_disagreement_surge": sudden_surge,
            "should_refuse_consensus": should_refuse,
            "conflicts": conflicts,
        }

    # ------------------------------------------------------------------
    # 3. Seven-State Intelligent Abstention & Decision Optimization
    # ------------------------------------------------------------------

    def evaluate_decision_and_abstention(
        self,
        *,
        bar_count: int,
        p_up_eff: float,
        p_dn_eff: float,
        min_edge_for_call: float,
        structure: dict[str, Any],
        contradiction_report: dict[str, Any],
        calibration_info: dict[str, Any],
        external_context: dict[str, Any] | None,
        unified_snap: dict[str, Any] | None,
        horizon_info: dict[str, Any] | None = None,
        monitoring_info: dict[str, Any] | None = None,
        expert_disagreement: float = 0.0,
        dae_score: float | None = None,
        data_quality_report: Any = None,
    ) -> dict[str, Any]:
        """Authoritative BUY/SELL/HOLD/NO_TRADE decision contract governed by data, calibration & monitoring."""
        edge = abs(p_up_eff - p_dn_eff)
        ext_ev = (external_context or {}).get("economic_events") or {}
        ev_risk = _safe_float(ext_ev.get("event_risk_score"), 0.0)
        vol_ctx = str((external_context or {}).get("volatility_context", "UNKNOWN")).upper()
        ext_fresh = str((external_context or {}).get("overall_freshness", "UNAVAILABLE")).upper()
        ext_fail_cnt = int((external_context or {}).get("provider_failure_count", 0) or 0)
        unsup_s = (unified_snap or {}).get("unsupervised") or {}
        rl_s = (unified_snap or {}).get("rl") or {}
        mon = monitoring_info if isinstance(monitoring_info, dict) else {}

        struct_brk = bool(structure.get("structural_break_detected", False))
        reg_stab = _safe_float(structure.get("regime_stability_score"), 0.7)
        ext_provider_degraded = bool(unsup_s.get("external_provider_degraded", False) or mon.get("external_provider_outage", False) or ext_fail_cnt > 0 or ext_fresh in ("OUTAGE", "ERROR"))
        is_unfam = bool(
            (unsup_s.get("unfamiliar_severity") == "PERSISTENT_UNFAMILIAR_REGIME"
             or (unsup_s.get("is_unknown_market_condition") and _safe_float(unsup_s.get("structural_drift_score"), 0.0) >= 0.45))
            and not ext_provider_degraded
        )
        cal_reliable = bool(calibration_info.get("calibration_reliable", False))
        cal_drift = bool(calibration_info.get("calibration_drift_detected", False) or mon.get("calibration_deterioration", False))
        cal_n = int(calibration_info.get("calibration_sample_n", 0) or 0)
        unrel_cond = str(structure.get("unreliable_condition", "NORMAL"))
        fresh_s = str(getattr(data_quality_report, "freshness_state", "FRESH") or "FRESH")
        data_q = str(getattr(data_quality_report, "data_quality", "VALID") or "VALID")
        gap_cnt = int(getattr(data_quality_report, "gap_count", 0) or 0)

        features_invalid = bool(mon.get("features_invalid", False))
        feat_drift = bool(mon.get("feature_drift_detected", False))
        pred_shift = bool((mon.get("prediction_distribution") or {}).get("shift_detected", False))
        degraded_hz = bool(mon.get("horizon_degraded", False))
        stale_detected = bool(getattr(data_quality_report, "is_stale", False) or fresh_s == "STALE" or data_q == "STALE" or int(mon.get("stale_series_count", 0) or 0) > 0)
        quar_recent = bool(mon.get("recent_quarantine_defect", False))
        mon_abstain_rec = bool(mon.get("conservative_abstention_recommended", False))

        should_refuse = bool(contradiction_report.get("should_refuse_consensus", False))
        mat_cnt = int(contradiction_report.get("material_conflict_count", 0) or 0)
        rl_abstain = bool(isinstance(rl_s, dict) and rl_s.get("available") and rl_s.get("should_abstain") and rl_s.get("rl_improved_over_baseline"))
        hz_abstain = bool(isinstance(horizon_info, dict) and horizon_info.get("should_abstain"))

        category = "DIRECTIONALLY_PROMISING"
        signal = "BUY" if p_up_eff > p_dn_eff else "SELL"
        reasons: list[str] = []
        deterioration_kind = "NONE"

        if features_invalid:
            category = "POOR_DATA_QUALITY"
            signal = "NO_TRADE"
            deterioration_kind = "DATA_DEFECT"
            reasons.append("Invalid or non-finite feature calculation detected; refusing trade signal (DATA_DEFECT -> NO_TRADE).")
        elif bar_count < 30 or fresh_s == "UNAVAILABLE" or stale_detected or data_q in ("CORRUPT", "EMPTY", "INSUFFICIENT", "STALE"):
            category = "POOR_DATA_QUALITY" if stale_detected or fresh_s == "UNAVAILABLE" or data_q in ("CORRUPT", "EMPTY", "STALE") else "INSUFFICIENT_EVIDENCE"
            signal = "NO_TRADE" if (bar_count < 20 or fresh_s == "UNAVAILABLE" or stale_detected or data_q in ("CORRUPT", "EMPTY", "STALE")) else "HOLD"
            deterioration_kind = "DATA_DEFECT"
            reasons.append(f"Data sufficiency/freshness guard triggered (bars={bar_count}, freshness={fresh_s}, quality={data_q}, stale={stale_detected}).")
        elif unrel_cond in ("FROZEN_FEED", "SPIKE_DISTORTION", "DEAD_LIQUIDITY") or gap_cnt >= 5 or quar_recent:
            category = "POOR_DATA_QUALITY"
            signal = "HOLD"
            deterioration_kind = "DATA_DEFECT"
            reasons.append(f"Data quality defect detected (cond={unrel_cond}, gaps={gap_cnt}, quar={quar_recent}); holding conservatively.")
        elif ext_provider_degraded and bool(mon.get("external_context_required_or_outage_critical", False)):
            category = "POOR_DATA_QUALITY"
            signal = "HOLD"
            deterioration_kind = "DATA_DEFECT"
            reasons.append("External market-context provider outage/staleness detected (classified as DATA_DEFECT, never genuine market anomaly).")
        elif dae_score is not None and dae_score >= 0.99 and not ext_provider_degraded:
            category = "UNFAMILIAR_MARKET"
            signal = "NO_TRADE"
            deterioration_kind = "MARKET_SHIFT"
            reasons.append(f"Neural DAE reconstruction anomaly critical ({dae_score:.3f} >= 0.99).")
        elif (ev_risk >= 0.70 or vol_ctx == "CRISIS_VOL_SHOCK") and edge < 0.30:
            category = "HIGH_EVENT_RISK"
            signal = "HOLD"
            deterioration_kind = "MARKET_SHIFT"
            reasons.append(f"Elevated external event/volatility hazard (ev_risk={ev_risk:.2f}, vol={vol_ctx}) exceeds edge ({edge*100:.1f} pp).")
        elif struct_brk or is_unfam or reg_stab < 0.35:
            category = "UNFAMILIAR_MARKET"
            signal = "HOLD"
            deterioration_kind = "MARKET_SHIFT"
            reasons.append(f"Unfamiliar or unstable market regime detected (break={struct_brk}, stab={reg_stab:.2f}); fail-safe HOLD abstention.")
        elif should_refuse or expert_disagreement >= 0.30 or (mat_cnt >= 2 and edge < 0.24):
            category = "CONFLICTING_EVIDENCE"
            signal = "HOLD"
            deterioration_kind = "CONFLICT"
            top_c = (contradiction_report.get("conflicts") or [{}])[0].get("description", f"Expert disagreement ({expert_disagreement:.2f}) / material conflicts.")
            reasons.append(f"Refusing forced consensus under conflicting evidence: {top_c}")
        elif (cal_drift or (cal_n >= 12 and not cal_reliable)) and edge < (min_edge_for_call + 0.06):
            category = "UNRELIABLE_CALIBRATION"
            signal = "HOLD"
            deterioration_kind = "CALIBRATION_DRIFT"
            reasons.append("Calibration deterioration or unreliability detected by monitoring; holding for calibrated edge.")
        elif degraded_hz or ((feat_drift or pred_shift or mon_abstain_rec) and edge < (min_edge_for_call + 0.08)):
            category = "INSUFFICIENT_EVIDENCE"
            signal = "HOLD"
            deterioration_kind = "MARKET_SHIFT" if (feat_drift or pred_shift) else "CONFLICT"
            reasons.append(
                f"Authoritative monitoring enforced HOLD (degraded_hz={degraded_hz}, feat_drift={feat_drift}, "
                f"pred_shift={pred_shift}, abstain_rec={mon_abstain_rec})."
            )
        elif rl_abstain and edge < (min_edge_for_call + 0.05):
            category = "INSUFFICIENT_EVIDENCE"
            signal = "HOLD"
            reasons.append("Verified RL policy confidence-aware abstention overrode marginal edge.")
        elif hz_abstain and edge < 0.26:
            category = "INSUFFICIENT_EVIDENCE"
            signal = "HOLD"
            reasons.append(str(horizon_info.get("abstention_reason") or "Horizon intelligence recommends ABSTAIN."))
        elif edge < min_edge_for_call:
            category = "INSUFFICIENT_EVIDENCE"
            signal = "HOLD"
            reasons.append(f"Directional edge ({edge*100:.1f} pp) below adaptive threshold ({min_edge_for_call*100:.1f} pp).")
        else:
            reasons.append(f"Fused directional edge {edge*100:.1f} pp exceeds {min_edge_for_call*100:.1f} pp with {contradiction_report.get('overall_severity')} conflict.")

        return {
            "decision_category": category,
            "deterioration_classification": deterioration_kind,
            "recommended_signal": signal,
            "abstained": signal in ("HOLD", "NO_TRADE"),
            "abstention_reasons": reasons if signal in ("HOLD", "NO_TRADE") else [],
            "decision_rationale": reasons[0],
            "monitoring_governed": bool(deterioration_kind != "NONE" or mon_abstain_rec),
            "never_hide_abstention": True,
        }

    # ------------------------------------------------------------------
    # 4. Traceable Grounded Explanations & Telemetry Recording
    # ------------------------------------------------------------------

    @staticmethod
    def build_equal_weight_baseline(agg: dict[str, Any]) -> dict[str, Any]:
        """Compute unweighted mean probability across active experts for transparent comparison."""
        exps = (agg.get("experts") or {}) if isinstance(agg.get("experts"), dict) else {}
        active_probs = [
            _safe_float(ed.get("p_up"), 0.5)
            for ed in exps.values()
            if isinstance(ed, dict) and bool(ed.get("active", False)) and ed.get("p_up") is not None
        ]
        if not active_probs:
            return {"active_count": 0, "equal_weight_p_up": 0.5, "equal_weight_edge": 0.0, "fusion_vs_equal_delta": 0.0}
        eq_p = sum(active_probs) / len(active_probs)
        fused_p = _safe_float(agg.get("net_p_up", agg.get("p_up")), 0.5)
        return {
            "active_count": len(active_probs),
            "equal_weight_p_up": round(eq_p, 4),
            "equal_weight_edge": round(abs(eq_p - 0.5) * 2.0, 4),
            "fusion_vs_equal_delta": round(fused_p - eq_p, 4),
        }

    @staticmethod
    def build_grounded_explanation(
        *,
        symbol: str,
        timeframe: str,
        horizon: str,
        signal: str,
        p_buy_cal: float,
        p_sell_cal: float,
        confidence_pct: int,
        confidence_tier: str,
        regime: str,
        provenance_tier: str,
        agg: dict[str, Any],
        weight_info: dict[str, Any],
        contradiction_report: dict[str, Any],
        calibration_info: dict[str, Any],
        decision_opt: dict[str, Any],
        external_context: dict[str, Any] | None,
        uncertainty_score: float,
    ) -> dict[str, Any]:
        """Build strictly grounded Stage 14 evidence explanation omitting any unavailable component."""
        exps = agg.get("experts") if isinstance(agg.get("experts"), dict) else {}
        ev_matrix = agg.get("expert_evidence_matrix") if isinstance(agg.get("expert_evidence_matrix"), dict) else {}
        rel_meta = weight_info.get("expert_reliability_meta") if isinstance(weight_info.get("expert_reliability_meta"), dict) else {}

        active_contrib: list[dict[str, Any]] = []
        unavailable_or_inactive: list[dict[str, Any]] = []
        tot_eff_w = sum(max(0.0, _safe_float((ed or {}).get("effective_weight"), 0.0)) for ed in exps.values() if isinstance(ed, dict) and ed.get("active"))

        for ename, ed in exps.items():
            if not isinstance(ed, dict):
                continue
            rm = rel_meta.get(ename) if isinstance(rel_meta.get(ename), dict) else {}
            em = ev_matrix.get(ename) if isinstance(ev_matrix.get(ename), dict) else {}
            base_fields = {
                "expert": ename,
                "availability_status": str(em.get("availability_status") or ed.get("availability_status") or ("ACTIVE" if ed.get("active") else "UNAVAILABLE")),
                "reliability_status": str(em.get("reliability") or rm.get("reliability_status") or "EXPERIMENTAL"),
                "n_effective_independent": _safe_float(rm.get("n_effective_independent"), _safe_float(ed.get("sample_size"), 0.0)),
                "calibration_status": str(em.get("calibration_status") or ed.get("calibration_status") or "UNAVAILABLE"),
                "uncertainty": _safe_float(em.get("uncertainty"), _safe_float(ed.get("uncertainty"), 1.0)),
                "data_provenance": str(em.get("data_provenance") or ed.get("data_provenance") or "UNAVAILABLE"),
                "applicable_instrument": str(em.get("applicable_instrument") or ed.get("applicable_instrument") or symbol),
                "applicable_horizon": str(em.get("applicable_horizon") or ed.get("applicable_horizon") or horizon),
                "rationale": str(ed.get("rationale", "")),
            }
            if ed.get("active"):
                ew = _safe_float(ed.get("effective_weight"), 0.0)
                p_u = _safe_float(ed.get("p_up"), 0.5)
                active_contrib.append({
                    **base_fields,
                    "direction": "BUY" if p_u >= 0.55 else ("SELL" if p_u <= 0.45 else "NEUTRAL"),
                    "probability": round(p_u, 4),
                    "p_up": round(p_u, 4),
                    "confidence": round(_safe_float(ed.get("confidence"), 0.0), 4),
                    "effective_weight": round(ew, 4),
                    "weight_share_pct": round((ew / tot_eff_w) * 100.0, 1) if tot_eff_w > 0 else 0.0,
                })
            else:
                unavailable_or_inactive.append({
                    **base_fields,
                    "direction": "UNAVAILABLE",
                    "probability": None,
                    "confidence": 0.0,
                    "effective_weight": 0.0,
                    "weight_share_pct": 0.0,
                    "status": base_fields["availability_status"],
                })

        active_contrib.sort(key=lambda r: -float(r["effective_weight"]))
        supporting_exp = [r["expert"] for r in active_contrib if (signal == "BUY" and r["p_up"] >= 0.52) or (signal == "SELL" and r["p_up"] <= 0.48)]
        contradict_exp = [r["expert"] for r in active_contrib if (signal == "BUY" and r["p_up"] <= 0.48) or (signal == "SELL" and r["p_up"] >= 0.52)]

        ext_used = bool(
            isinstance(external_context, dict)
            and any(r["expert"] == "external_context" for r in active_contrib)
        )
        ext_fresh = str((external_context or {}).get("overall_freshness", "UNAVAILABLE"))

        return {
            "schema_version": FUSION_SCHEMA_VERSION,
            "symbol": symbol,
            "timeframe": timeframe,
            "horizon": horizon,
            "final_direction": signal,
            "decision_category": decision_opt.get("decision_category", "DIRECTIONALLY_PROMISING"),
            "raw_model_buy_prob": calibration_info.get("raw_model_buy_prob"),
            "raw_model_sell_prob": calibration_info.get("raw_model_sell_prob"),
            "raw_model_confidence": calibration_info.get("raw_model_confidence"),
            "calibrated_buy_prob": round(p_buy_cal, 4),
            "calibrated_sell_prob": round(p_sell_cal, 4),
            "decision_confidence_pct": confidence_pct,
            "confidence_pct": confidence_pct,
            "confidence_tier": confidence_tier,
            "calibration_uncertainty": calibration_info.get("calibration_uncertainty", 1.0),
            "observed_directional_accuracy_pct": calibration_info.get("observed_directional_accuracy_pct"),
            "accuracy_ci_95_pct": (
                list(calibration_info["accuracy_ci_95_pct"])
                if isinstance(calibration_info.get("accuracy_ci_95_pct"), (list, tuple))
                else None
            ),
            "wilson_interval_status": calibration_info.get(
                "wilson_interval_status",
                "AVAILABLE" if isinstance(calibration_info.get("accuracy_ci_95_pct"), (list, tuple)) else "UNAVAILABLE_ZERO_GENUINE_OBSERVATIONS",
            ),
            "wilson_interval_semantics": calibration_info.get(
                "wilson_interval_semantics",
                "OBSERVED_GENUINE_ACCURACY_95PCT_WILSON_CI_NOT_PROBABILITY_CI",
            ),
            "calibration_reliable": bool(calibration_info.get("calibration_reliable", False)),
            "calibration_source": str(calibration_info.get("calibration_source", "CONSERVATIVE_BASELINE")),
            "calibration_version": f"{calibration_info.get('calibration_source', 'RAW')}:n{int(calibration_info.get('calibration_sample_n', 0) or 0)}",
            "deterioration_classification": str(decision_opt.get("deterioration_classification", "NONE")),
            "data_provenance": provenance_tier,
            "market_regime": regime,
            "uncertainty_score": round(uncertainty_score, 4),
            "supporting_experts": supporting_exp,
            "contradictory_experts": contradict_exp,
            "active_expert_contributions": active_contrib,
            "inactive_or_unavailable_experts": unavailable_or_inactive,
            "external_context_used_directionally": ext_used,
            "external_context_freshness": ext_fresh,
            "contradiction_severity": contradiction_report.get("overall_severity", "NONE"),
            "conflicts": list(contradiction_report.get("conflicts") or []),
            "abstention_reasons": list(decision_opt.get("abstention_reasons") or []),
        }

    def record_fusion_decision(
        self,
        *,
        symbol: str,
        horizon: str,
        signal: str,
        decision_category: str,
        expert_disagreement: float,
        calibration_reliable: bool,
        confidence_pct: int,
        p_buy_cal: float,
    ) -> None:
        """Persist bounded non-production fusion telemetry under isolated `research_root/fusion`."""
        try:
            with self._lock:
                st = self._load_state()
                st["total_fusions"] = int(st.get("total_fusions", 0)) + 1
                if signal in ("BUY", "SELL"):
                    st["directional_count"] = int(st.get("directional_count", 0)) + 1
                elif signal == "HOLD":
                    st["abstained_hold_count"] = int(st.get("abstained_hold_count", 0)) + 1
                else:
                    st["no_trade_count"] = int(st.get("no_trade_count", 0)) + 1

                cats = st.get("category_counts") or {}
                cats[decision_category] = int(cats.get(decision_category, 0)) + 1
                st["category_counts"] = cats

                dis_map = dict(st.get("recent_disagreement_by_symbol") or {})
                s_hist = list(dis_map.get(symbol) or [])
                s_hist.append(round(float(expert_disagreement), 4))
                dis_map[symbol] = s_hist[-12:]
                st["recent_disagreement_by_symbol"] = dis_map

                rec = list(st.get("recent_decisions") or [])
                rec.append({
                    "ts_utc": datetime.now(UTC).isoformat(),
                    "symbol": symbol,
                    "horizon": horizon,
                    "signal": signal,
                    "category": decision_category,
                    "confidence_pct": confidence_pct,
                    "p_buy": round(float(p_buy_cal), 4),
                    "disagreement": round(float(expert_disagreement), 4),
                    "cal_reliable": calibration_reliable,
                })
                st["recent_decisions"] = rec[-30:]
                st["updated_at_utc"] = datetime.now(UTC).isoformat()
                _atomic_write_json(self._state_path, st)
        except Exception as exc:
            logger.warning("Failed to record fusion telemetry for %s [%s]: %s", symbol, horizon, exc)

    def get_fusion_telemetry(self) -> dict[str, Any]:
        """Return isolated Stage 13 fusion telemetry including coverage & abstention ratio."""
        with self._lock:
            st = self._load_state()
        tot = int(st.get("total_fusions", 0) or 0)
        d_cnt = int(st.get("directional_count", 0) or 0)
        cov_pct = round((d_cnt / tot) * 100.0, 2) if tot > 0 else 0.0
        return {
            **st,
            "directional_coverage_pct": cov_pct,
            "abstention_rate_pct": round(((tot - d_cnt) / tot) * 100.0, 2) if tot > 0 else 0.0,
            "execution_quarantined": True,
        }
