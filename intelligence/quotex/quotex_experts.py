"""Quotex Multi-Expert Prediction & Evidence Aggregation Architecture (Phase 3).

Combines seven domain-specialized experts for Quotex OTC and Non-OTC instruments
using non-linear context-conditioned Log-Odds (Logit) evidence aggregation:
1. `market_structure`: S/R proximity ratio, breakout vs sweep trap geometry,
   multi-timeframe confluence, and OTC round-level fade behavior.
2. `trend`: causal momentum score, ADX strength, trending regime persistence &
   stability, and Phase 1 trend-continuation score.
3. `reversal`: reversal probability/direction, consecutive candle streak, bar
   exhaustion score, and Phase 1 reversal / false-breakout / sweep signals.
4. `volatility`: volatility ratio (ATR14/ATR50), volatility transition, range
   compression & squeeze breakouts, Roll effective spread vs NATR friction, and
   optional DAE reconstruction anomaly score (`dae_cdf`).
5. `pattern_memory`: Phase 1 pattern intelligence blended with Phase 2 causal
   k-NN market memory gated smoothly by Kish `ESS / (ESS + 6.0)`.
6. `ml_ensemble`: isolated Quotex-trained GBDT ensemble inference when supplied.
7. `neural_candidate`: isolated out-of-sample PureNumPy neural ensemble inference
   when supplied (zero artificial override when absent).

Enforces strict `OTC` vs `NON_OTC` track separation, strictly causal inputs,
zero synthetic fallbacks, and permanent Quotex execution quarantine.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Any

from intelligence.quotex.quotex_instruments import QuotexInstrumentProfile, QuotexOTCClassification

EXPERT_NAMES: tuple[str, ...] = (
    "market_structure",
    "trend",
    "reversal",
    "volatility",
    "pattern_memory",
    "ml_ensemble",
    "neural_candidate",
    "external_context",
)

EXPERT_BASE_WEIGHTS: dict[str, float] = {
    "market_structure": 1.15,
    "trend": 1.05,
    "reversal": 1.00,
    "volatility": 0.85,
    "pattern_memory": 0.95,
    "ml_ensemble": 1.20,
    "neural_candidate": 1.10,
    "external_context": 0.78,
}

BUY_VOTE_THRESHOLD = 0.55
SELL_VOTE_THRESHOLD = 0.45
POLICY_MULTIPLIER_MIN = 0.50
POLICY_MULTIPLIER_MAX = 1.80
_PROB_CLAMP_LOW = 0.04
_PROB_CLAMP_HIGH = 0.96
_LOGIT_CLAMP = 3.20

_TRACK_MULTIPLIERS: dict[str, dict[str, float]] = {
    "OTC": {
        "market_structure": 1.08,
        "trend": 0.82,
        "reversal": 1.22,
        "volatility": 0.95,
        "pattern_memory": 1.10,
        "ml_ensemble": 1.05,
        "neural_candidate": 1.00,
        "external_context": 0.40,
    },
    "NON_OTC": {
        "market_structure": 1.05,
        "trend": 1.18,
        "reversal": 0.82,
        "volatility": 1.05,
        "pattern_memory": 1.05,
        "ml_ensemble": 1.10,
        "neural_candidate": 1.05,
        "external_context": 1.00,
    },
    "UNKNOWN": {
        "market_structure": 0.90,
        "trend": 0.85,
        "reversal": 0.85,
        "volatility": 0.85,
        "pattern_memory": 0.85,
        "ml_ensemble": 0.90,
        "neural_candidate": 0.90,
        "external_context": 0.35,
    },
}

_REGIME_MULTIPLIERS: dict[str, dict[str, float]] = {
    "TRENDING_BULL": {
        "market_structure": 1.05,
        "trend": 1.25,
        "reversal": 0.68,
        "volatility": 0.95,
        "pattern_memory": 1.05,
        "ml_ensemble": 1.05,
        "neural_candidate": 1.05,
    },
    "TRENDING_BEAR": {
        "market_structure": 1.05,
        "trend": 1.25,
        "reversal": 0.68,
        "volatility": 0.95,
        "pattern_memory": 1.05,
        "ml_ensemble": 1.05,
        "neural_candidate": 1.05,
    },
    "RANGING": {
        "market_structure": 1.18,
        "trend": 0.65,
        "reversal": 1.25,
        "volatility": 0.90,
        "pattern_memory": 1.05,
        "ml_ensemble": 1.00,
        "neural_candidate": 1.00,
    },
    "COMPRESSED": {
        "market_structure": 1.10,
        "trend": 0.72,
        "reversal": 0.82,
        "volatility": 1.25,
        "pattern_memory": 1.00,
        "ml_ensemble": 0.95,
        "neural_candidate": 0.95,
    },
    "HIGH_VOLATILITY": {
        "market_structure": 0.95,
        "trend": 0.78,
        "reversal": 1.10,
        "volatility": 1.15,
        "pattern_memory": 0.92,
        "ml_ensemble": 0.90,
        "neural_candidate": 0.88,
        "external_context": 0.75,
    },
}

_VOL_TRANSITION_MULTIPLIERS: dict[str, dict[str, float]] = {
    "VOLATILITY_EXPANSION": {
        "market_structure": 1.00,
        "trend": 1.10,
        "reversal": 0.85,
        "volatility": 1.18,
        "pattern_memory": 1.00,
        "ml_ensemble": 1.00,
        "neural_candidate": 1.00,
        "external_context": 0.90,
    },
    "VOLATILITY_CONTRACTION": {
        "market_structure": 1.05,
        "trend": 0.90,
        "reversal": 1.08,
        "volatility": 0.90,
        "pattern_memory": 1.00,
        "ml_ensemble": 0.95,
        "neural_candidate": 0.95,
        "external_context": 1.00,
    },
    "STABLE_VOLATILITY": {name: 1.00 for name in EXPERT_NAMES},
}


@dataclass(frozen=True)
class QuotexExpertEvaluation:
    """Structured Stage 14 output contract for one Quotex predictive expert."""

    name: str
    p_up: float
    direction: int
    confidence: float
    base_weight: float
    active: bool
    rationale: str
    context_multiplier: float = 1.0
    policy_multiplier: float = 1.0
    effective_weight: float = 0.0
    availability_status: str = "UNAVAILABLE"
    reliability: str = "EXPERIMENTAL"
    sample_size: int = 0
    calibration_status: str = "UNAVAILABLE"
    uncertainty: float = 1.0
    data_provenance: str = "UNAVAILABLE"
    applicable_instrument: str = ""
    applicable_horizon: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize expert output into a JSON-safe dictionary."""
        return asdict(self)


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Parse finite float safely, rejecting None, booleans, and non-finite inputs."""
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _clip(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _sigmoid(x: float) -> float:
    z = _clip(x, -12.0, 12.0)
    return 1.0 / (1.0 + math.exp(-z))


def _clamped_logit(p_up: float) -> float:
    p_safe = _clip(p_up, _PROB_CLAMP_LOW, _PROB_CLAMP_HIGH)
    return _clip(math.log(p_safe / (1.0 - p_safe)), -_LOGIT_CLAMP, _LOGIT_CLAMP)


def _direction_from_prob(p_up: float) -> int:
    if p_up >= BUY_VOTE_THRESHOLD:
        return 1
    if p_up <= SELL_VOTE_THRESHOLD:
        return -1
    return 0


def _normalize_otc_track(profile: QuotexInstrumentProfile) -> str:
    cls_val = getattr(profile, "otc_classification", QuotexOTCClassification.UNKNOWN)
    raw = cls_val.value if isinstance(cls_val, QuotexOTCClassification) else str(cls_val or "UNKNOWN")
    norm = raw.strip().upper()
    if norm in ("OTC", "NON_OTC", "UNKNOWN"):
        return norm
    return "OTC" if getattr(profile, "is_otc", False) else "UNKNOWN"


def _sanitize_policy_multipliers(policy: dict[str, Any] | None) -> dict[str, float]:
    """Sanitize optional adaptive policy expert multipliers strictly within [0.5, 1.8]."""
    sanitized = {name: 1.0 for name in EXPERT_NAMES}
    if not isinstance(policy, dict):
        return sanitized
    raw_map = policy.get("expert_multipliers")
    if not isinstance(raw_map, dict):
        return sanitized
    for name in EXPERT_NAMES:
        val = _safe_float(raw_map.get(name), float("nan"))
        if math.isfinite(val):
            sanitized[name] = round(_clip(val, POLICY_MULTIPLIER_MIN, POLICY_MULTIPLIER_MAX), 4)
    return sanitized


def _compute_context_multipliers(
    track: str,
    regime: str,
    vol_transition: str,
) -> dict[str, float]:
    """Compute context multipliers conditioned on (otc_classification, regime, volatility_transition)."""
    t_map = _TRACK_MULTIPLIERS.get(track, _TRACK_MULTIPLIERS["UNKNOWN"])
    r_map = _REGIME_MULTIPLIERS.get(regime, {name: 1.0 for name in EXPERT_NAMES})
    v_map = _VOL_TRANSITION_MULTIPLIERS.get(vol_transition, _VOL_TRANSITION_MULTIPLIERS["STABLE_VOLATILITY"])
    return {
        name: round(_clip(t_map.get(name, 1.0) * r_map.get(name, 1.0) * v_map.get(name, 1.0), 0.45, 1.85), 4)
        for name in EXPERT_NAMES
    }


def _extract_dae_cdf(neural_result: tuple[float, float, float | None, str] | None) -> float | None:
    """Safely extract optional DAE reconstruction anomaly CDF from `neural_result[2]`."""
    if not isinstance(neural_result, (tuple, list)) or len(neural_result) < 3:
        return None
    raw = _safe_float(neural_result[2], float("nan"))
    if not math.isfinite(raw):
        return None
    return round(_clip(raw, 0.0, 1.0), 4)


class QuotexMultiExpertAggregator:
    """Phase 3 multi-expert evaluator and context-conditioned log-odds aggregator."""

    def _make_expert(
        self,
        *,
        name: str,
        p_up: float,
        confidence: float,
        active: bool,
        rationale: str,
        context_multiplier: float,
        policy_multiplier: float,
    ) -> QuotexExpertEvaluation:
        base_w = EXPERT_BASE_WEIGHTS[name] if active else 0.0
        p_clean = round(_clip(p_up, _PROB_CLAMP_LOW, _PROB_CLAMP_HIGH), 4) if active else 0.5
        conf_clean = round(_clip(confidence, 0.0, 1.0), 4) if active else 0.0
        direction = _direction_from_prob(p_clean) if active else 0
        eff_w = round(base_w * context_multiplier * policy_multiplier, 4) if active else 0.0
        return QuotexExpertEvaluation(
            name=name,
            p_up=p_clean,
            direction=direction,
            confidence=conf_clean,
            base_weight=base_w,
            active=active,
            rationale=rationale,
            context_multiplier=round(context_multiplier, 4),
            policy_multiplier=round(policy_multiplier, 4),
            effective_weight=eff_w,
        )

    def _eval_market_structure(
        self,
        *,
        track: str,
        sufficient_data: bool,
        structure: dict[str, Any],
        mtf_confluence: dict[str, Any],
        ctx_mult: float,
        pol_mult: float,
    ) -> QuotexExpertEvaluation:
        name = "market_structure"
        if not sufficient_data:
            return self._make_expert(
                name=name,
                p_up=0.5,
                confidence=0.0,
                active=False,
                rationale="Inactive: insufficient structural candle history.",
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            )

        is_otc = track == "OTC"
        dist_sup = max(0.05, _safe_float(structure.get("dist_to_support_atr"), 1.5))
        dist_res = max(0.05, _safe_float(structure.get("dist_to_resistance_atr"), 1.5))
        sr_ratio = (dist_res - dist_sup) / (dist_res + dist_sup)  # + => closer to support, room to resistance

        breakout_state = str(structure.get("breakout_state", "NONE")).strip().upper()
        if breakout_state == "BULLISH_BREAKOUT_CONFIRMED":
            brk_score = 0.55 if is_otc else 0.85
        elif breakout_state == "BEARISH_BREAKOUT_CONFIRMED":
            brk_score = -0.55 if is_otc else -0.85
        elif breakout_state == "FALSE_BREAKOUT_BEARISH_SWEEP":
            brk_score = -0.90 if is_otc else -0.70
        elif breakout_state == "FALSE_BREAKOUT_BULLISH_SWEEP":
            brk_score = 0.90 if is_otc else 0.70
        else:
            brk_score = 0.0

        mtf_bias = _clip(_safe_float(mtf_confluence.get("weighted_bias"), 0.0), -1.0, 1.0)
        mtf_agree = _clip(_safe_float(mtf_confluence.get("agreement_ratio"), 0.0), 0.0, 1.0)
        mtf_avail = max(0, int(_safe_float(mtf_confluence.get("available_count"), 0)))
        mtf_state = str(mtf_confluence.get("confluence_state", "NEUTRAL_NO_MTF_DIRECTION")).upper()
        mtf_term = mtf_bias * (0.45 + 0.55 * mtf_agree) if mtf_avail > 0 else 0.0

        momentum = _clip(_safe_float(structure.get("momentum_score"), 0.0), -1.0, 1.0)
        struct_bias = _clip(_safe_float(structure.get("structural_net_bias"), 0.0), -1.0, 1.0)
        round_dist_atr = max(0.0, _safe_float(structure.get("round_level_dist_atr"), 1.5))

        round_fade = 0.0
        if is_otc and round_dist_atr <= 0.45 and "BREAKOUT_CONFIRMED" not in breakout_state:
            approach = 1.0 if momentum > 0.08 else (-1.0 if momentum < -0.08 else (1.0 if struct_bias > 0.1 else (-1.0 if struct_bias < -0.1 else 0.0)))
            if approach != 0.0:
                prox = (0.45 - round_dist_atr) / 0.45
                round_fade = -0.40 * prox * approach

        sr_scale = 0.65 if is_otc else 0.45
        mtf_scale = 0.85 if mtf_avail >= 2 else (0.50 if mtf_avail == 1 else 0.0)
        raw_logit = sr_scale * sr_ratio + 0.75 * brk_score + mtf_scale * mtf_term + 0.25 * struct_bias + round_fade
        p_up = _sigmoid(raw_logit)

        stability = _clip(_safe_float(structure.get("regime_stability_score"), 0.5), 0.1, 1.0)
        edge = abs(p_up - 0.5) * 2.0
        mtf_conf_boost = 0.18 * mtf_agree if mtf_avail >= 2 else 0.0
        conflict_drag = 0.18 if "CONFLICT" in mtf_state else 0.0
        conf = _clip((0.30 + 0.55 * edge + mtf_conf_boost) * (0.65 + 0.35 * stability) - conflict_drag, 0.08, 0.95)

        rationale = (
            f"S/R ratio={sr_ratio:+.2f} (sup={dist_sup:.2f} ATR, res={dist_res:.2f} ATR), "
            f"breakout={breakout_state}, MTF={mtf_bias:+.2f} (agree={mtf_agree:.2f}, n={mtf_avail})"
        )
        if round_fade != 0.0:
            rationale += f", OTC round-level fade={round_fade:+.2f} (dist={round_dist_atr:.2f} ATR)"
        return self._make_expert(
            name=name,
            p_up=p_up,
            confidence=conf,
            active=True,
            rationale=rationale,
            context_multiplier=ctx_mult,
            policy_multiplier=pol_mult,
        )

    def _eval_trend(
        self,
        *,
        track: str,
        sufficient_data: bool,
        structure: dict[str, Any],
        pattern_summary: dict[str, Any],
        ctx_mult: float,
        pol_mult: float,
    ) -> QuotexExpertEvaluation:
        name = "trend"
        if not sufficient_data:
            return self._make_expert(
                name=name,
                p_up=0.5,
                confidence=0.0,
                active=False,
                rationale="Inactive: insufficient trend history.",
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            )

        regime = str(structure.get("regime", "RANGING")).strip().upper()
        adx = max(0.0, _safe_float(structure.get("adx_14"), 18.0))
        momentum = _clip(_safe_float(structure.get("momentum_score"), 0.0), -1.0, 1.0)
        stability = _clip(_safe_float(structure.get("regime_stability_score"), 0.5), 0.1, 1.0)
        cat_scores = pattern_summary.get("category_scores") if isinstance(pattern_summary, dict) else {}
        cat_cont = _clip(_safe_float((cat_scores or {}).get("continuation"), 0.0), -1.0, 1.0)

        adx_strength = _clip((adx - 12.0) / 28.0, 0.0, 1.0)
        regime_boost = 0.45 if regime == "TRENDING_BULL" else (-0.45 if regime == "TRENDING_BEAR" else 0.0)
        regime_gate = 1.0 if regime in ("TRENDING_BULL", "TRENDING_BEAR") else (0.55 if regime == "HIGH_VOLATILITY" else 0.45)
        track_gain = 1.08 if track == "NON_OTC" else (0.85 if track == "OTC" else 0.78)
        stab_factor = 0.50 + 0.50 * stability

        raw_logit = (0.78 * momentum + 0.55 * cat_cont + regime_boost) * (0.45 + 0.55 * adx_strength) * stab_factor * regime_gate * track_gain
        p_up = _sigmoid(raw_logit)

        edge = abs(p_up - 0.5) * 2.0
        conf = _clip((0.20 + 0.50 * edge + 0.30 * adx_strength) * stab_factor * (0.60 + 0.40 * regime_gate), 0.05, 0.95)
        rationale = (
            f"Regime={regime} (stab={stability:.2f}), ADX={adx:.1f}, "
            f"momentum={momentum:+.2f}, Phase1 continuation={cat_cont:+.2f}"
        )
        return self._make_expert(
            name=name,
            p_up=p_up,
            confidence=conf,
            active=True,
            rationale=rationale,
            context_multiplier=ctx_mult,
            policy_multiplier=pol_mult,
        )

    def _eval_reversal(
        self,
        *,
        track: str,
        sufficient_data: bool,
        structure: dict[str, Any],
        pattern_summary: dict[str, Any],
        ctx_mult: float,
        pol_mult: float,
    ) -> QuotexExpertEvaluation:
        name = "reversal"
        if not sufficient_data:
            return self._make_expert(
                name=name,
                p_up=0.5,
                confidence=0.0,
                active=False,
                rationale="Inactive: insufficient reversal history.",
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            )

        is_otc = track == "OTC"
        regime = str(structure.get("regime", "RANGING")).strip().upper()
        adx = max(0.0, _safe_float(structure.get("adx_14"), 18.0))
        stability = _clip(_safe_float(structure.get("regime_stability_score"), 0.5), 0.1, 1.0)
        rev_prob = _clip(_safe_float(structure.get("reversal_probability"), 0.0), 0.0, 1.0)
        rev_dir = int(round(_clip(_safe_float(structure.get("reversal_direction"), 0), -1.0, 1.0)))
        streak = int(round(_safe_float(structure.get("consecutive_streak"), 0)))
        exh_score = _clip(_safe_float(structure.get("exhaustion_score"), 0.0), -4.0, 4.0)

        cat_scores = pattern_summary.get("category_scores") if isinstance(pattern_summary, dict) else {}
        cat_rev = _clip(_safe_float((cat_scores or {}).get("reversal"), 0.0), -1.0, 1.0)
        cat_fbrk = _clip(_safe_float((cat_scores or {}).get("false_breakout"), 0.0), -1.0, 1.0)
        cat_sweep = _clip(_safe_float((cat_scores or {}).get("liquidity_sweep"), 0.0), -1.0, 1.0)

        streak_fade = 0.0
        if abs(streak) >= 3:
            streak_sign = 1.0 if streak > 0 else -1.0
            streak_fade = -streak_sign * _clip((abs(streak) - 2) / 5.0, 0.0, 1.0)

        exh_mag = _clip(abs(exh_score) / 2.5, 0.0, 1.0)
        exh_boost = 1.0 + 0.30 * exh_mag
        struct_rev = float(rev_dir) * rev_prob
        pat_rev = 0.45 * cat_rev + 0.30 * cat_fbrk + 0.25 * cat_sweep

        track_gain = 1.18 if is_otc else (0.84 if track == "NON_OTC" else 0.88)
        regime_gain = 1.18 if regime == "RANGING" else (1.08 if regime == "HIGH_VOLATILITY" else 0.90)

        raw_score = ((0.75 * struct_rev + 0.35 * streak_fade) * exh_boost + 0.85 * pat_rev) * track_gain * regime_gain

        # Attenuate counter-trend reversal fading in strong, clean high-ADX trends
        trend_dir = 1 if regime == "TRENDING_BULL" else (-1 if regime == "TRENDING_BEAR" else 0)
        adx_atten = 1.0
        if trend_dir != 0 and adx >= 24.0 and (raw_score * trend_dir < 0.0):
            clean_trend_strength = _clip((adx - 22.0) / 22.0, 0.0, 1.0) * (0.55 + 0.45 * stability)
            floor = 0.50 if is_otc else 0.30
            adx_atten = _clip(1.0 - 0.65 * clean_trend_strength, floor, 1.0)

        raw_logit = raw_score * adx_atten
        p_up = _sigmoid(raw_logit)

        edge = abs(p_up - 0.5) * 2.0
        conf = _clip((0.22 + 0.55 * edge + 0.23 * max(rev_prob * abs(rev_dir), abs(pat_rev))) * adx_atten, 0.05, 0.95)
        rationale = (
            f"P(rev)={rev_prob:.2f} dir={rev_dir:+d}, streak={streak:+d}, exh={exh_score:+.2f}, "
            f"Phase1(rev={cat_rev:+.2f}, fbrk={cat_fbrk:+.2f}, sweep={cat_sweep:+.2f}), "
            f"adx_atten={adx_atten:.2f}"
        )
        return self._make_expert(
            name=name,
            p_up=p_up,
            confidence=conf,
            active=True,
            rationale=rationale,
            context_multiplier=ctx_mult,
            policy_multiplier=pol_mult,
        )

    def _eval_volatility(
        self,
        *,
        track: str,
        sufficient_data: bool,
        structure: dict[str, Any],
        pattern_summary: dict[str, Any],
        dae_cdf: float | None,
        ctx_mult: float,
        pol_mult: float,
    ) -> QuotexExpertEvaluation:
        name = "volatility"
        if not sufficient_data:
            return self._make_expert(
                name=name,
                p_up=0.5,
                confidence=0.0,
                active=False,
                rationale="Inactive: insufficient volatility history.",
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            )

        vol_ratio = max(0.05, _safe_float(structure.get("volatility_ratio_14_50"), 1.0))
        vol_trans = str(structure.get("volatility_transition", "STABLE_VOLATILITY")).strip().upper()
        range_comp = _clip(_safe_float(structure.get("range_compression_10_40"), 0.5), 0.0, 1.0)
        breakout_state = str(structure.get("breakout_state", "NONE")).strip().upper()
        mom = _clip(_safe_float(structure.get("momentum_score"), 0.0), -1.0, 1.0)
        clv = _clip(_safe_float(structure.get("clv_last"), 0.0), -1.0, 1.0)
        natr_pct = max(0.0, _safe_float(structure.get("natr_14_pct"), 0.0))
        roll_spread_bps = max(0.0, _safe_float(structure.get("roll_effective_spread_bps"), 0.0))

        cat_scores = pattern_summary.get("category_scores") if isinstance(pattern_summary, dict) else {}
        cat_cons_exp = _clip(_safe_float((cat_scores or {}).get("consolidation_expansion"), 0.0), -1.0, 1.0)

        # Squeeze-breakout and expansion directional impulse
        brk_impulse = 0.0
        if breakout_state == "BULLISH_BREAKOUT_CONFIRMED":
            brk_impulse = 0.45 if track == "OTC" else 0.65
        elif breakout_state == "BEARISH_BREAKOUT_CONFIRMED":
            brk_impulse = -0.45 if track == "OTC" else -0.65

        exp_impulse = 0.0
        if vol_trans == "VOLATILITY_EXPANSION" and vol_ratio <= 1.85:
            exp_impulse = 0.42 * (0.60 * mom + 0.40 * clv) + 0.50 * brk_impulse
        elif vol_ratio >= 1.15 and vol_ratio <= 1.75:
            exp_impulse = 0.25 * (0.60 * mom + 0.40 * clv) + 0.35 * brk_impulse

        raw_dir_logit = 1.20 * cat_cons_exp + exp_impulse

        # Tight compression without breakout stays coiled/neutral
        is_coiled = range_comp <= 0.38 and abs(cat_cons_exp) < 0.10 and vol_trans != "VOLATILITY_EXPANSION"
        coil_gate = 0.30 if is_coiled else 1.0

        # Extreme volatility spikes degrade directional follow-through
        spike_damp = _clip(1.0 - max(0.0, vol_ratio - 1.55) * 0.55, 0.25, 1.0)

        # Roll spread vs NATR microstructure friction
        natr_bps = natr_pct * 100.0
        spread_ratio = (roll_spread_bps / natr_bps) if natr_bps > 1e-6 else (1.0 if roll_spread_bps > 0.0 else 0.0)
        spread_factor = _clip(1.0 - 0.70 * max(0.0, spread_ratio - 0.15), 0.20, 1.0)

        # DAE reconstruction anomaly score penalty when extreme
        dae_penalty = _clip((dae_cdf - 0.80) / 0.20, 0.0, 1.0) if dae_cdf is not None else 0.0
        dae_factor = 1.0 - 0.65 * dae_penalty

        total_factor = coil_gate * spike_damp * spread_factor * dae_factor
        p_up = _sigmoid(raw_dir_logit * total_factor)

        edge = abs(p_up - 0.5) * 2.0
        base_conf = 0.25 + 0.55 * edge + (0.20 if abs(cat_cons_exp) >= 0.25 else 0.0)
        conf = _clip(base_conf * spike_damp * spread_factor * dae_factor * (0.55 if is_coiled else 1.0), 0.05, 0.94)

        rationale = (
            f"VolRatio={vol_ratio:.2f}, trans={vol_trans}, comp={range_comp:.2f}, "
            f"squeeze_brk={cat_cons_exp:+.2f}, spread/NATR={spread_ratio:.2f}"
        )
        if dae_cdf is not None:
            rationale += f", DAE_CDF={dae_cdf:.3f}"
        return self._make_expert(
            name=name,
            p_up=p_up,
            confidence=conf,
            active=True,
            rationale=rationale,
            context_multiplier=ctx_mult,
            policy_multiplier=pol_mult,
        )

    def _eval_pattern_memory(
        self,
        *,
        sufficient_data: bool,
        pattern_summary: dict[str, Any],
        memory_summary: dict[str, Any],
        ctx_mult: float,
        pol_mult: float,
    ) -> QuotexExpertEvaluation:
        name = "pattern_memory"
        pat_dict = pattern_summary if isinstance(pattern_summary, dict) else {}
        mem_dict = memory_summary if isinstance(memory_summary, dict) else {}

        pat_sufficient = bool(pat_dict) and (pat_dict.get("sufficient_data", True) is not False) and sufficient_data
        ess = max(0.0, _safe_float(mem_dict.get("effective_sample_size"), 0.0))
        ess_gate = ess / (ess + 6.0)

        if not pat_sufficient and ess <= 0.0:
            return self._make_expert(
                name=name,
                p_up=0.5,
                confidence=0.0,
                active=False,
                rationale="Inactive: no pattern summary or historical memory matches.",
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            )

        pat_bias = _clip(_safe_float(pat_dict.get("net_pattern_bias"), 0.0), -1.0, 1.0) if pat_sufficient else 0.0
        pat_conf = _clip(_safe_float(pat_dict.get("pattern_confidence"), 0.0), 0.0, 1.0) if pat_sufficient else 0.0
        pat_conflict = _clip(_safe_float(pat_dict.get("pattern_conflict"), 0.0), 0.0, 1.0) if pat_sufficient else 0.0

        mem_bias = _clip(_safe_float(mem_dict.get("memory_edge_bias"), 0.0), -1.0, 1.0)
        mem_conf = _clip(_safe_float(mem_dict.get("memory_confidence"), 0.0), 0.0, 1.0)

        # Empirical pattern-track reinforcement or attenuation when ESS is meaningful
        dom_pats = [str(p) for p in (pat_dict.get("dominant_pattern_ids") or [])]
        prof_pats = set(str(p) for p in (mem_dict.get("profitable_patterns") or []))
        bad_pats = set(str(p) for p in (mem_dict.get("unsuccessful_patterns") or []))

        pat_emp_scale = 1.0
        if ess_gate >= 0.35 and dom_pats:
            if any(p in bad_pats for p in dom_pats):
                pat_emp_scale = 0.72
            elif any(p in prof_pats for p in dom_pats):
                pat_emp_scale = 1.12

        pat_contrib = pat_bias * (0.40 + 0.60 * pat_conf) * (1.0 - 0.30 * pat_conflict) * pat_emp_scale
        mem_contrib = ess_gate * mem_bias * (0.40 + 0.60 * mem_conf)

        raw_logit = 1.05 * pat_contrib + 1.05 * mem_contrib
        p_up = _sigmoid(raw_logit)

        edge = abs(p_up - 0.5) * 2.0
        align_bonus = 0.14 if (pat_bias * mem_bias > 0.0 and ess_gate >= 0.35) else 0.0
        clash_pen = 0.15 if (pat_bias * mem_bias < -0.02 and ess_gate >= 0.40) else 0.0
        conf = _clip(
            0.18 + 0.45 * edge + 0.25 * max(pat_conf, ess_gate * mem_conf) + align_bonus - clash_pen,
            0.05,
            0.94,
        )

        rationale = (
            f"Pattern bias={pat_bias:+.2f} (conf={pat_conf:.2f}, conflict={pat_conflict:.2f}), "
            f"Memory bias={mem_bias:+.2f} (ESS={ess:.2f}, gate={ess_gate:.2f}, conf={mem_conf:.2f})"
        )
        return self._make_expert(
            name=name,
            p_up=p_up,
            confidence=conf,
            active=True,
            rationale=rationale,
            context_multiplier=ctx_mult,
            policy_multiplier=pol_mult,
        )

    def _eval_ml_ensemble(
        self,
        *,
        ml_result: tuple[float, float, str] | None,
        ctx_mult: float,
        pol_mult: float,
    ) -> tuple[QuotexExpertEvaluation, float]:
        name = "ml_ensemble"
        if not isinstance(ml_result, (tuple, list)) or len(ml_result) < 3:
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale="Inactive: no isolated Quotex GBDT bundle prediction supplied.",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                0.0,
            )

        p_raw = _safe_float(ml_result[0], float("nan"))
        if not math.isfinite(p_raw):
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale="Inactive: non-finite GBDT probability supplied.",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                0.0,
            )

        dis = max(0.0, _safe_float(ml_result[1], 0.0))
        source = str(ml_result[2] or "QUOTEX_GBDT_ENSEMBLE")
        p_up = _clip(p_raw, _PROB_CLAMP_LOW, _PROB_CLAMP_HIGH)
        edge = abs(p_up - 0.5) * 2.0
        dis_pen = _clip(1.0 - dis * 2.2, 0.25, 1.0)
        conf = _clip((0.35 + 0.65 * edge) * dis_pen, 0.05, 0.96)
        rationale = f"Isolated GBDT ({source}): p_up={p_up:.3f}, std_disagreement={dis:.3f}"
        return (
            self._make_expert(
                name=name,
                p_up=p_up,
                confidence=conf,
                active=True,
                rationale=rationale,
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            ),
            dis,
        )

    def _eval_neural_candidate(
        self,
        *,
        neural_result: tuple[float, float, float | None, str] | None,
        dae_cdf: float | None,
        ctx_mult: float,
        pol_mult: float,
    ) -> tuple[QuotexExpertEvaluation, float]:
        name = "neural_candidate"
        if not isinstance(neural_result, (tuple, list)) or len(neural_result) < 4:
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale="Inactive: no verified out-of-sample neural candidate supplied.",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                0.0,
            )

        p_raw = _safe_float(neural_result[0], float("nan"))
        if not math.isfinite(p_raw):
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale="Inactive: non-finite neural candidate probability supplied.",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                0.0,
            )

        dis = max(0.0, _safe_float(neural_result[1], 0.0))
        source = str(neural_result[3] or "QUOTEX_NEURAL_ENSEMBLE")
        p_up = _clip(p_raw, _PROB_CLAMP_LOW, _PROB_CLAMP_HIGH)
        edge = abs(p_up - 0.5) * 2.0
        dis_pen = _clip(1.0 - dis * 2.2, 0.25, 1.0)
        dae_pen = (1.0 - 0.60 * _clip((dae_cdf - 0.80) / 0.20, 0.0, 1.0)) if dae_cdf is not None else 1.0
        conf = _clip((0.30 + 0.70 * edge) * dis_pen * dae_pen, 0.05, 0.95)

        rationale = f"Isolated Neural ({source}): p_up={p_up:.3f}, disagreement={dis:.3f}"
        if dae_cdf is not None:
            rationale += f", DAE_CDF={dae_cdf:.3f}"
        return (
            self._make_expert(
                name=name,
                p_up=p_up,
                confidence=conf,
                active=True,
                rationale=rationale,
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            ),
            dis,
        )

    def _eval_external_context(
        self,
        *,
        track: str,
        external_context: dict[str, Any] | None,
        ctx_mult: float,
        pol_mult: float,
    ) -> tuple[QuotexExpertEvaluation, float]:
        """Evaluate Stage 12 External Market Context strictly observing OTC isolation and freshness."""
        name = "external_context"
        if not isinstance(external_context, dict) or not external_context:
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale="External context not supplied.",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                1.0,
            )

        ident = external_context.get("identity") if isinstance(external_context.get("identity"), dict) else {}
        is_otc_isolated = bool(ident.get("otc_isolated_context_only", track == "OTC"))
        freshness = str(external_context.get("overall_freshness", "OFFLINE_NO_DATA"))
        ev = external_context.get("economic_events") if isinstance(external_context.get("economic_events"), dict) else {}
        ev_risk = _clip(_safe_float(ev.get("event_risk_score"), 0.0), 0.0, 1.0)
        vol_ctx = str(external_context.get("volatility_context", "UNKNOWN"))

        # Confidence multiplier shrinks smoothly during macro-event proximity or VIX crisis shock (OTC & NON_OTC)
        ext_conf_mult = 1.0
        if vol_ctx == "CRISIS_VOL_SHOCK":
            ext_conf_mult = min(ext_conf_mult, 0.72)
        elif vol_ctx == "ELEVATED_VOL":
            ext_conf_mult = min(ext_conf_mult, 0.88)
        if ev_risk >= 0.70:
            ext_conf_mult = min(ext_conf_mult, 0.68)
        elif ev_risk >= 0.45:
            ext_conf_mult = min(ext_conf_mult, 0.85)

        if is_otc_isolated or track != "NON_OTC":
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale=(
                        f"OTC strict proxy isolation: external direction suppressed; "
                        f"macro vol={vol_ctx}, event_risk={ev_risk:.2f}."
                    ),
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                ext_conf_mult,
            )

        if freshness in ("STALE", "OFFLINE_NO_DATA"):
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale=f"External context {freshness}: directional voting suspended.",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                ext_conf_mult,
            )

        dir_score = _clip(_safe_float(external_context.get("directional_bias_score"), 0.0), -1.0, 1.0)
        ctx_conf = _clip(_safe_float(external_context.get("context_confidence"), 0.0), 0.0, 1.0)
        if abs(dir_score) < 0.06 or ctx_conf < 0.05:
            return (
                self._make_expert(
                    name=name,
                    p_up=0.5,
                    confidence=0.0,
                    active=False,
                    rationale=f"External context neutral ({freshness}, dir={dir_score:+.3f}, vol={vol_ctx}, ev_risk={ev_risk:.2f}).",
                    context_multiplier=ctx_mult,
                    policy_multiplier=pol_mult,
                ),
                ext_conf_mult,
            )

        p_up = _clip(0.50 + 0.36 * dir_score, 0.14, 0.86)
        conf_clean = _clip(ctx_conf * ext_conf_mult, 0.10, 0.82)
        notes = external_context.get("supporting_context_notes") or []
        summary_note = notes[0] if notes else f"freshness={freshness}, vol={vol_ctx}, ev_risk={ev_risk:.2f}"
        return (
            self._make_expert(
                name=name,
                p_up=p_up,
                confidence=conf_clean,
                active=True,
                rationale=f"External context ({freshness}): dir={dir_score:+.3f} ({summary_note})",
                context_multiplier=ctx_mult,
                policy_multiplier=pol_mult,
            ),
            ext_conf_mult,
        )

    @staticmethod
    def _compute_pattern_memory_consensus_adjustment(
        pattern_summary: dict[str, Any],
        memory_summary: dict[str, Any],
    ) -> float:
        """Compute bounded logit adjustment when Phase 1 patterns and Phase 2 memory strongly align/clash."""
        if not isinstance(pattern_summary, dict) or not isinstance(memory_summary, dict):
            return 0.0
        if pattern_summary.get("sufficient_data", True) is False:
            return 0.0

        pat_bias = _clip(_safe_float(pattern_summary.get("net_pattern_bias"), 0.0), -1.0, 1.0)
        pat_conf = _clip(_safe_float(pattern_summary.get("pattern_confidence"), 0.0), 0.0, 1.0)
        ess = max(0.0, _safe_float(memory_summary.get("effective_sample_size"), 0.0))
        ess_gate = ess / (ess + 6.0)
        mem_bias = _clip(_safe_float(memory_summary.get("memory_edge_bias"), 0.0), -1.0, 1.0)
        mem_conf = _clip(_safe_float(memory_summary.get("memory_confidence"), 0.0), 0.0, 1.0)

        if abs(pat_bias) < 0.12 or abs(mem_bias) < 0.12 or ess_gate < 0.25:
            return 0.0

        joint_mag = min(abs(pat_bias), abs(mem_bias))
        joint_conf = 0.50 + 0.50 * min(pat_conf, mem_conf)
        if pat_bias * mem_bias > 0.0:
            sign = 1.0 if pat_bias > 0.0 else -1.0
            return round(_clip(0.28 * sign * joint_mag * ess_gate * joint_conf, -0.28, 0.28), 4)

        # Opposing high-ESS memory nudges slightly toward empirical memory caution
        mem_sign = 1.0 if mem_bias > 0.0 else -1.0
        return round(_clip(0.16 * mem_sign * joint_mag * ess_gate * joint_conf, -0.16, 0.16), 4)

    @staticmethod
    def _detect_disagreement(
        experts: list[QuotexExpertEvaluation],
        aggregated_p_up: float,
    ) -> dict[str, Any]:
        """Quantify multi-expert voting alignment, weighted probability std, and severe conflicts."""
        active = [e for e in experts if e.active and e.effective_weight > 0.0]
        if not active:
            return {
                "buy_experts": [],
                "sell_experts": [],
                "neutral_experts": [],
                "aligned_experts": [],
                "dissenting_experts": [],
                "dominant_expert": None,
                "weighted_prob_std": 0.0,
                "conflict_penalty": 0.0,
                "expert_disagreement": 0.0,
                "severe_conflict": False,
            }

        w_sum = sum(e.effective_weight for e in active)
        mean_p = sum(e.effective_weight * e.p_up for e in active) / w_sum
        weighted_var = sum(e.effective_weight * ((e.p_up - mean_p) ** 2) for e in active) / w_sum
        weighted_std = math.sqrt(max(0.0, weighted_var))

        buy_voters = [e for e in active if e.p_up >= BUY_VOTE_THRESHOLD]
        sell_voters = [e for e in active if e.p_up <= SELL_VOTE_THRESHOLD]
        neutral_voters = [e for e in active if SELL_VOTE_THRESHOLD < e.p_up < BUY_VOTE_THRESHOLD]

        def _conv_strength(e: QuotexExpertEvaluation) -> float:
            return (abs(e.p_up - 0.5) * 2.0) * (0.40 + 0.60 * e.confidence)

        buy_conv_mass = sum(e.effective_weight * _conv_strength(e) for e in buy_voters) / w_sum
        sell_conv_mass = sum(e.effective_weight * _conv_strength(e) for e in sell_voters) / w_sum
        buy_w_share = sum(e.effective_weight for e in buy_voters) / w_sum
        sell_w_share = sum(e.effective_weight for e in sell_voters) / w_sum

        conflict_penalty = _clip(1.25 * min(buy_conv_mass, sell_conv_mass), 0.0, 0.55)
        expert_disagreement = _clip(weighted_std + conflict_penalty, 0.0, 1.0)

        consensus_dir = _direction_from_prob(aggregated_p_up)
        if consensus_dir > 0:
            aligned = [e.name for e in buy_voters]
            dissenting = [e.name for e in sell_voters]
            dissent_share = sell_w_share
            max_dissent_conv = max((_conv_strength(e) for e in sell_voters), default=0.0)
        elif consensus_dir < 0:
            aligned = [e.name for e in sell_voters]
            dissenting = [e.name for e in buy_voters]
            dissent_share = buy_w_share
            max_dissent_conv = max((_conv_strength(e) for e in buy_voters), default=0.0)
        else:
            if not buy_voters and not sell_voters:
                aligned, dissenting = [], []
            elif aggregated_p_up > 0.5005 or buy_w_share > sell_w_share + 1e-6:
                aligned = [e.name for e in buy_voters]
                dissenting = [e.name for e in sell_voters]
            elif aggregated_p_up < 0.4995 or sell_w_share > buy_w_share + 1e-6:
                aligned = [e.name for e in sell_voters]
                dissenting = [e.name for e in buy_voters]
            else:
                aligned = []
                dissenting = [e.name for e in (buy_voters + sell_voters)]
            dissent_share = min(buy_w_share, sell_w_share)
            max_dissent_conv = min(
                max((_conv_strength(e) for e in buy_voters), default=0.0),
                max((_conv_strength(e) for e in sell_voters), default=0.0),
            )

        dominant = max(
            active,
            key=lambda e: (
                e.effective_weight * (0.65 + 0.70 * e.confidence) * abs(_clamped_logit(e.p_up)),
                e.effective_weight * e.confidence,
                e.effective_weight,
            ),
        ).name

        has_both_sides = len(buy_voters) > 0 and len(sell_voters) > 0
        severe_conflict = bool(
            expert_disagreement >= 0.36
            or (
                has_both_sides
                and (
                    min(buy_conv_mass, sell_conv_mass) >= 0.13
                    or (min(buy_w_share, sell_w_share) >= 0.28 and expert_disagreement >= 0.28)
                    or (dissent_share >= 0.30 and max_dissent_conv >= 0.45)
                )
            )
        )

        return {
            "buy_experts": [e.name for e in buy_voters],
            "sell_experts": [e.name for e in sell_voters],
            "neutral_experts": [e.name for e in neutral_voters],
            "aligned_experts": aligned,
            "dissenting_experts": dissenting,
            "dominant_expert": dominant,
            "weighted_prob_std": round(weighted_std, 4),
            "conflict_penalty": round(conflict_penalty, 4),
            "expert_disagreement": round(expert_disagreement, 4),
            "severe_conflict": severe_conflict,
        }

    @staticmethod
    def _decompose_uncertainty(
        *,
        sufficient_data: bool,
        is_market_unreliable: bool,
        aggregated_p_up: float,
        structure: dict[str, Any],
        mtf_confluence: dict[str, Any],
        memory_summary: dict[str, Any],
        ml_active: bool,
        neural_active: bool,
        ml_disagreement: float,
        neural_disagreement: float,
        dae_cdf: float | None,
        expert_disagreement: float,
        active_count: int,
    ) -> dict[str, Any]:
        """Decompose aleatoric, epistemic, DAE anomaly, and combined uncertainty scores."""
        dae_score = round(_clip(dae_cdf, 0.0, 1.0), 4) if dae_cdf is not None else 0.0
        dae_avail = dae_cdf is not None

        if not sufficient_data or active_count == 0:
            return {
                "aleatoric_uncertainty": 1.0,
                "epistemic_uncertainty": 1.0,
                "uncertainty_score": 1.0,
                "dae_anomaly_score": dae_score,
                "dae_anomaly_available": dae_avail,
            }

        outcome_entropy_proxy = 2.0 * min(aggregated_p_up, 1.0 - aggregated_p_up)
        struct_unc = _clip(_safe_float(structure.get("structural_uncertainty"), 0.50), 0.0, 1.0)
        stability = _clip(_safe_float(structure.get("regime_stability_score"), 0.60), 0.0, 1.0)

        natr_bps = max(0.0, _safe_float(structure.get("natr_14_pct"), 0.0)) * 100.0
        roll_bps = max(0.0, _safe_float(structure.get("roll_effective_spread_bps"), 0.0))
        spread_ratio = (roll_bps / natr_bps) if natr_bps > 1e-6 else (1.0 if roll_bps > 0.0 else 0.0)
        spread_noise = _clip(spread_ratio * 0.65, 0.0, 1.0)

        aleatoric = _clip(
            0.45 * outcome_entropy_proxy + 0.30 * struct_unc + 0.15 * spread_noise + 0.10 * (1.0 - stability),
            0.0,
            1.0,
        )

        ess = max(0.0, _safe_float(memory_summary.get("effective_sample_size"), 0.0)) if isinstance(memory_summary, dict) else 0.0
        memory_ignorance = 1.0 - (ess / (ess + 6.0))
        mtf_avail = max(0, int(_safe_float(mtf_confluence.get("available_count"), 0))) if isinstance(mtf_confluence, dict) else 0
        bar_count = int(_safe_float(structure.get("bar_count"), 60))

        missing_ml_pen = 0.0 if ml_active else 0.16
        missing_nn_pen = 0.0 if neural_active else 0.12
        internal_dis_pen = 0.14 * _clip(max(ml_disagreement, neural_disagreement) * 3.0, 0.0, 1.0)
        dae_epistemic = 0.25 * _clip((dae_score - 0.65) / 0.35, 0.0, 1.0) if dae_avail else 0.0
        coverage_pen = (0.06 if bar_count < 30 else 0.0) + (0.05 if mtf_avail <= 1 else 0.0)

        epistemic = _clip(
            missing_ml_pen
            + missing_nn_pen
            + 0.14 * memory_ignorance
            + 0.38 * expert_disagreement
            + internal_dis_pen
            + dae_epistemic
            + coverage_pen,
            0.0,
            1.0,
        )

        combined = _clip(
            0.50 * aleatoric + 0.50 * epistemic + (0.15 * max(0.0, dae_score - 0.75) if dae_avail else 0.0),
            0.0,
            1.0,
        )

        if is_market_unreliable:
            aleatoric = max(aleatoric, 0.90)
            epistemic = max(epistemic, 0.75)
            combined = max(combined, 0.92)

        return {
            "aleatoric_uncertainty": round(aleatoric, 4),
            "epistemic_uncertainty": round(epistemic, 4),
            "uncertainty_score": round(combined, 4),
            "dae_anomaly_score": dae_score,
            "dae_anomaly_available": dae_avail,
        }

    def evaluate_and_aggregate(
        self,
        *,
        profile: QuotexInstrumentProfile,
        structure: dict[str, Any],
        mtf_confluence: dict[str, Any],
        pattern_summary: dict[str, Any],
        memory_summary: dict[str, Any],
        ml_result: tuple[float, float, str] | None = None,
        neural_result: tuple[float, float, float | None, str] | None = None,
        policy: dict[str, Any] | None = None,
        adaptive_trust_multipliers: dict[str, float] | None = None,
        regime_transition_info: dict[str, Any] | None = None,
        external_context: dict[str, Any] | None = None,
        horizon: str = "15m",
        provenance_tier: str = "UNKNOWN_PROVENANCE",
        expert_reliability_meta: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Evaluate all 7 experts and aggregate via context-conditioned log-odds."""
        if getattr(profile, "is_executable", False) or not getattr(profile, "execution_quarantined", True):
            raise AssertionError(
                f"CRITICAL SAFETY VIOLATION: Quotex profile {profile.canonical_symbol} violates execution quarantine."
            )

        track = _normalize_otc_track(profile)
        struct = structure if isinstance(structure, dict) else {}
        mtf = mtf_confluence if isinstance(mtf_confluence, dict) else {}
        pat = pattern_summary if isinstance(pattern_summary, dict) else {}
        mem = memory_summary if isinstance(memory_summary, dict) else {}

        regime = str(struct.get("regime", "INSUFFICIENT_DATA" if not struct else "RANGING")).strip().upper()
        sufficient_data = bool(struct) and (struct.get("sufficient_data", True) is not False) and regime != "INSUFFICIENT_DATA"
        is_unreliable = bool(struct.get("is_market_unreliable", False))
        vol_transition = str(struct.get("volatility_transition", "STABLE_VOLATILITY")).strip().upper()

        ctx_mults = _compute_context_multipliers(track, regime, vol_transition)
        pol_mults = _sanitize_policy_multipliers(policy)
        trust_mults = {name: 1.0 for name in EXPERT_NAMES}
        if isinstance(adaptive_trust_multipliers, dict):
            for name in EXPERT_NAMES:
                tm = _clip(_safe_float(adaptive_trust_multipliers.get(name), 1.0), 0.35, 1.50)
                trust_mults[name] = round(tm, 4)
                pol_mults[name] = round(_clip(pol_mults[name] * tm, 0.35, 1.85), 4)
        dae_cdf = _extract_dae_cdf(neural_result)

        e_struct = self._eval_market_structure(
            track=track,
            sufficient_data=sufficient_data,
            structure=struct,
            mtf_confluence=mtf,
            ctx_mult=ctx_mults["market_structure"],
            pol_mult=pol_mults["market_structure"],
        )
        e_trend = self._eval_trend(
            track=track,
            sufficient_data=sufficient_data,
            structure=struct,
            pattern_summary=pat,
            ctx_mult=ctx_mults["trend"],
            pol_mult=pol_mults["trend"],
        )
        e_rev = self._eval_reversal(
            track=track,
            sufficient_data=sufficient_data,
            structure=struct,
            pattern_summary=pat,
            ctx_mult=ctx_mults["reversal"],
            pol_mult=pol_mults["reversal"],
        )
        e_vol = self._eval_volatility(
            track=track,
            sufficient_data=sufficient_data,
            structure=struct,
            pattern_summary=pat,
            dae_cdf=dae_cdf,
            ctx_mult=ctx_mults["volatility"],
            pol_mult=pol_mults["volatility"],
        )
        e_pat_mem = self._eval_pattern_memory(
            sufficient_data=sufficient_data,
            pattern_summary=pat,
            memory_summary=mem,
            ctx_mult=ctx_mults["pattern_memory"],
            pol_mult=pol_mults["pattern_memory"],
        )
        e_ml, ml_dis = self._eval_ml_ensemble(
            ml_result=ml_result,
            ctx_mult=ctx_mults["ml_ensemble"],
            pol_mult=pol_mults["ml_ensemble"],
        )
        e_nn, nn_dis = self._eval_neural_candidate(
            neural_result=neural_result,
            dae_cdf=dae_cdf,
            ctx_mult=ctx_mults["neural_candidate"],
            pol_mult=pol_mults["neural_candidate"],
        )
        e_ext, ext_conf_mult = self._eval_external_context(
            track=track,
            external_context=external_context,
            ctx_mult=ctx_mults.get("external_context", 1.0),
            pol_mult=pol_mults.get("external_context", 1.0),
        )

        experts = [e_struct, e_trend, e_rev, e_vol, e_pat_mem, e_ml, e_nn, e_ext]
        active_experts = [e for e in experts if e.active and e.effective_weight > 0.0]

        consensus_adj = self._compute_pattern_memory_consensus_adjustment(pat, mem) if sufficient_data else 0.0
        w_sum = sum(e.effective_weight for e in active_experts)

        if w_sum > 1e-12:
            weighted_logit_num = sum(
                e.effective_weight * (0.65 + 0.70 * e.confidence) * _clamped_logit(e.p_up)
                for e in active_experts
            )
            raw_logit = (weighted_logit_num / w_sum) + consensus_adj
            if is_unreliable:
                raw_logit *= 0.45
            agg_logit = _clip(raw_logit, -3.50, 3.50)
            agg_p_up = _clip(_sigmoid(agg_logit), 0.03, 0.97)
        else:
            agg_logit = 0.0
            agg_p_up = 0.50

        disagreement_info = self._detect_disagreement(experts, agg_p_up)
        uncertainty_info = self._decompose_uncertainty(
            sufficient_data=sufficient_data,
            is_market_unreliable=is_unreliable,
            aggregated_p_up=agg_p_up,
            structure=struct,
            mtf_confluence=mtf,
            memory_summary=mem,
            ml_active=e_ml.active,
            neural_active=e_nn.active,
            ml_disagreement=ml_dis,
            neural_disagreement=nn_dis,
            dae_cdf=dae_cdf,
            expert_disagreement=disagreement_info["expert_disagreement"],
            active_count=len(active_experts),
        )

        agg_dir = _direction_from_prob(agg_p_up) if (sufficient_data and active_experts and not is_unreliable) else 0
        # Stage 10 transition-aware uncertainty & confidence damping
        trans_state = str(struct.get("regime_transition_state", "STABLE_REGIME")).upper()
        struct_brk = bool(struct.get("structural_break_detected", False))
        if isinstance(regime_transition_info, dict):
            if regime_transition_info.get("structural_break_detected"):
                struct_brk = True
            if regime_transition_info.get("regime_transition_state"):
                trans_state = str(regime_transition_info["regime_transition_state"]).upper()
        trans_conf_mult = 0.72 if struct_brk else (0.86 if trans_state in ("ACTIVE_TRANSITION", "VOLATILITY_REGIME_SHIFT") else 1.0)

        if w_sum > 1e-12 and sufficient_data and not is_unreliable:
            avg_exp_conf = sum(e.effective_weight * e.confidence for e in active_experts) / w_sum
            edge_mag = abs(agg_p_up - 0.5) * 2.0
            unc_damp = 1.0 - 0.45 * uncertainty_info["uncertainty_score"]
            conf_damp = 0.72 if disagreement_info["severe_conflict"] else (1.0 - 0.25 * disagreement_info["expert_disagreement"])
            dae_damp = (
                1.0 - 0.35 * _clip((uncertainty_info["dae_anomaly_score"] - 0.82) / 0.18, 0.0, 1.0)
                if uncertainty_info["dae_anomaly_available"]
                else 1.0
            )
            agg_conf = _clip((0.50 * edge_mag + 0.50 * avg_exp_conf) * unc_damp * conf_damp * dae_damp * trans_conf_mult * ext_conf_mult, 0.0, 0.96)
        else:
            agg_conf = 0.0

        rel_meta = expert_reliability_meta if isinstance(expert_reliability_meta, dict) else {}
        ext_fresh_lbl = str((external_context or {}).get("overall_freshness", "UNAVAILABLE")) if isinstance(external_context, dict) else "UNAVAILABLE"
        hz_lbl = str(horizon or "15m").lower()
        prov_lbl = str(provenance_tier or "UNKNOWN_PROVENANCE")

        def _enrich_expert(e_obj: QuotexExpertEvaluation) -> QuotexExpertEvaluation:
            rm = rel_meta.get(e_obj.name) if isinstance(rel_meta.get(e_obj.name), dict) else {}
            r_status = str(rm.get("reliability_status", "EXPERIMENTAL"))
            n_eff_s = int(round(_safe_float(rm.get("n_effective_independent"), 0.0)))
            if e_obj.name == "external_context":
                if track == "OTC":
                    avail_s, src_prov = "OTC_ISOLATED", "OTC_ISOLATED"
                elif e_obj.active:
                    avail_s, src_prov = "ACTIVE", f"EXTERNAL_{ext_fresh_lbl}"
                else:
                    avail_s, src_prov = ("STALE" if ext_fresh_lbl == "STALE" else "UNAVAILABLE"), f"EXTERNAL_{ext_fresh_lbl}"
            elif e_obj.active:
                avail_s, src_prov = "ACTIVE", prov_lbl
            else:
                avail_s, src_prov = ("NOT_TRAINED" if e_obj.name in ("ml_ensemble", "neural_candidate") else "UNAVAILABLE"), "UNAVAILABLE"

            cal_st = (
                "CALIBRATED_OOS"
                if (e_obj.active and r_status in ("PROVEN", "HIGH_TRUST"))
                else ("CONSERVATIVE_BASELINE" if e_obj.active else "UNAVAILABLE")
            )
            unc_val = round(1.0 - _clip(e_obj.confidence, 0.0, 1.0), 4) if e_obj.active else 1.0
            return QuotexExpertEvaluation(
                name=e_obj.name,
                p_up=e_obj.p_up,
                direction=e_obj.direction,
                confidence=e_obj.confidence,
                base_weight=e_obj.base_weight,
                active=e_obj.active,
                rationale=e_obj.rationale,
                context_multiplier=e_obj.context_multiplier,
                policy_multiplier=e_obj.policy_multiplier,
                effective_weight=e_obj.effective_weight,
                availability_status=avail_s,
                reliability=r_status,
                sample_size=n_eff_s,
                calibration_status=cal_st,
                uncertainty=unc_val,
                data_provenance=src_prov,
                applicable_instrument=profile.canonical_symbol,
                applicable_horizon=hz_lbl,
            )

        experts = [_enrich_expert(e_obj) for e_obj in experts]
        evidence_matrix = {
            e.name: {
                "active": e.active,
                "availability_status": e.availability_status,
                "direction": "BUY" if e.direction > 0 else ("SELL" if e.direction < 0 else ("NEUTRAL" if e.active else "UNAVAILABLE")),
                "probability": round(e.p_up, 4) if e.active else None,
                "p_up": round(e.p_up, 4) if e.active else None,
                "confidence": round(e.confidence, 4) if e.active else 0.0,
                "uncertainty": e.uncertainty,
                "effective_weight": round(e.effective_weight, 4),
                "evidence": e.rationale,
                "rationale": e.rationale,
                "reliability": e.reliability,
                "sample_size": e.sample_size,
                "calibration_status": e.calibration_status,
                "data_provenance": e.data_provenance,
                "applicable_instrument": e.applicable_instrument,
                "applicable_horizon": e.applicable_horizon,
            }
            for e in experts
        }
        equal_p_up = (sum(e.p_up for e in active_experts) / len(active_experts)) if active_experts else 0.50

        return {
            "instrument": profile.canonical_symbol,
            "otc_classification": track,
            "analysis_track": profile.analysis_track,
            "regime": regime,
            "regime_transition_state": trans_state,
            "structural_break_detected": struct_brk,
            "volatility_transition": vol_transition,
            "sufficient_data": sufficient_data,
            "is_market_unreliable": is_unreliable,
            "is_executable": False,
            "execution_quarantined": True,
            "aggregation_method": "CONTEXT_CONDITIONED_LOG_ODDS",
            "p_up": round(agg_p_up, 4),
            "net_p_up": round(agg_p_up, 4),
            "p_down": round(1.0 - agg_p_up, 4),
            "equal_weight_p_up": round(equal_p_up, 4),
            "fusion_vs_equal_delta": round(agg_p_up - equal_p_up, 4),
            "external_context_confidence_mult": round(ext_conf_mult, 4),
            "aggregated_logit": round(agg_logit, 4),
            "pattern_memory_consensus_adjustment": consensus_adj,
            "direction": agg_dir,
            "signal_lean": "BUY" if agg_dir > 0 else ("SELL" if agg_dir < 0 else "HOLD"),
            "confidence": round(agg_conf, 4),
            "active_expert_count": len(active_experts),
            "active_experts": [e.name for e in active_experts],
            "inactive_experts": [e.name for e in experts if not e.active],
            "expert_evidence_matrix": evidence_matrix,
            "memory_conditional_expert_stats": dict(mem.get("expert_performance_summary") or {}),
            **disagreement_info,
            **uncertainty_info,
            "context_multipliers": ctx_mults,
            "policy_multipliers_applied": pol_mults,
            "adaptive_trust_multipliers_applied": trust_mults,
            "experts": {e.name: e.to_dict() for e in experts},
        }
