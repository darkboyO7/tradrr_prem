"""Quotex Expiry & Horizon Intelligence (Phase 4) and Contextual Confidence Calibration (Phase 5).

Provides strictly causal, track-isolated analytical modules for JARVIS Quotex:
- `QuotexHorizonIntelligence`: evaluates candidate prediction horizons strictly independently
  (zero cross-horizon pooling) using bar geometry (`parse_quotex_horizon_bars`), regime
  compatibility & stability, volatility transitions, Roll spread vs expected ATR travel
  (`sqrt(hz_bars)`), S/R room constraints, genuine historical horizon priors, and optional
  per-horizon prediction uncertainty/disagreement.
- `QuotexConfidenceCalibrator`: performs hierarchical Beta-Binomial confidence calibration
  strictly over genuine resolved Quotex observations (`specific bucket -> track+regime+horizon
  -> track+tf+horizon -> track+regime -> track+side -> track`), requiring
  `n >= MIN_GENUINE_BUCKET_OBS` (12) before deviating significantly from conservative
  empirical baselines and never inflating raw probability when `n < 12`.

All outputs respect strict `OTC` vs `NON_OTC` separation and permanent Quotex execution quarantine.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
import math
from typing import Any

from intelligence.quotex.quotex_accuracy_engine import _compute_ece
from intelligence.quotex.quotex_features import parse_quotex_horizon_bars
from intelligence.quotex.quotex_instruments import QuotexOTCClassification
from learning.accuracy_evaluator import calculate_wilson_confidence_interval

_KNOWN_HORIZON_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

_UNRELIABLE_MARKET_STATUSES: frozenset[str] = frozenset(
    {"UNAVAILABLE", "STALE", "FROZEN_FEED", "SPIKE_DISTORTION", "DEAD_LIQUIDITY", "INSUFFICIENT_DATA"}
)


def _normalize_otc_track(otc_classification: QuotexOTCClassification | str) -> str:
    """Normalize OTC vs Non-OTC classification without silently collapsing tracks."""
    if isinstance(otc_classification, QuotexOTCClassification):
        return otc_classification.value
    s = str(otc_classification or "UNKNOWN").strip().upper()
    if s in ("OTC", "NON_OTC", "UNKNOWN"):
        return s
    # Check NON_OTC before OTC because "OTC" is a substring of "NON_OTC"
    if "NON_OTC" in s or "NON-OTC" in s:
        return "NON_OTC"
    if "OTC" in s:
        return "OTC"
    return "UNKNOWN"


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _clip(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _parse_utc_datetime(raw: Any) -> datetime | None:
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


def _extract_bucket_stats(
    entry: Any,
    *,
    expected_track: str | None = None,
) -> tuple[int, int, float | None] | None:
    """Extract `(n, wins, posterior_win_rate)` from a genuine priors or accuracy bucket."""
    if not isinstance(entry, dict):
        return None
    if entry.get("is_genuine_only") is False or entry.get("is_genuine_outcome") is False:
        return None
    if expected_track is not None and "otc_classification" in entry:
        if _normalize_otc_track(entry["otc_classification"]) != expected_track:
            return None

    if "n" in entry:
        n_obs = int(_safe_float(entry.get("n"), 0))
        if "wins" in entry:
            wins = int(_safe_float(entry.get("wins"), 0))
        else:
            emp = _safe_float(entry.get("empirical_win_rate"), 0.5)
            wins = int(round(emp * n_obs))
    elif "resolved_directional" in entry:
        n_obs = int(_safe_float(entry.get("resolved_directional"), 0))
        if "correct_directional" in entry:
            wins = int(_safe_float(entry.get("correct_directional"), 0))
        else:
            acc_pct = _safe_float(entry.get("directional_accuracy_pct"), 50.0)
            wins = int(round((acc_pct / 100.0) * n_obs))
    else:
        return None

    if n_obs <= 0:
        return None
    wins = max(0, min(n_obs, wins))
    post_wr = entry.get("posterior_win_rate")
    post_val = _clip(_safe_float(post_wr, 0.5), 0.0, 1.0) if post_wr is not None else None
    return n_obs, wins, post_val


class QuotexHorizonIntelligence:
    """Phase 4: Independent Expiry & Horizon Intelligence for Quotex OTC and Non-OTC series."""

    PRIOR_STRENGTH = 12.0

    def _lookup_horizon_prior(
        self,
        horizon_priors: dict[str, dict[str, Any]] | None,
        *,
        track: str,
        timeframe: str,
        horizon: str,
    ) -> tuple[int, int, float]:
        """Look up genuine historical prior strictly for one `(track, timeframe, horizon)`."""
        if not isinstance(horizon_priors, dict) or not horizon_priors:
            return 0, 0, 0.5

        candidates: list[Any] = []
        by_tf_hz = horizon_priors.get("by_track_tf_horizon")
        if isinstance(by_tf_hz, dict):
            candidates.append(by_tf_hz.get(f"{track}|{timeframe}|{horizon}"))
            candidates.append(by_tf_hz.get(f"{track}|{horizon}|{horizon}"))
        candidates.append(horizon_priors.get(f"{track}|{timeframe}|{horizon}"))
        candidates.append(horizon_priors.get(f"{track}|{horizon}"))
        candidates.append(horizon_priors.get(horizon))

        for entry in candidates:
            stats = _extract_bucket_stats(entry, expected_track=track)
            if stats is not None:
                n_obs, wins, _ = stats
                half = self.PRIOR_STRENGTH * 0.5
                post_wr = (wins + half) / (n_obs + self.PRIOR_STRENGTH)
                return n_obs, wins, float(post_wr)

        return 0, 0, 0.5

    def _score_single_horizon(
        self,
        *,
        horizon: str,
        timeframe: str,
        tf_sec: int,
        track: str,
        struct: dict[str, Any],
        hp: dict[str, Any] | None,
        horizon_priors: dict[str, dict[str, Any]] | None,
        resolved_hz_metrics: dict[str, Any] | None = None,
        rl_recommendation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Score one candidate expiry horizon strictly independently."""
        hz_bars, hz_sec = parse_quotex_horizon_bars(horizon, timeframe)
        raw_hz_sec = _KNOWN_HORIZON_SECONDS.get(horizon, hz_sec)
        is_sub_timeframe = raw_hz_sec < tf_sec
        is_otc = track == "OTC"

        sufficient_data = bool(struct.get("sufficient_data", True))
        is_unreliable = bool(struct.get("is_market_unreliable", False))
        unrel_cond = str(struct.get("unreliable_condition", "NORMAL")).strip().upper()
        regime = str(struct.get("regime", "RANGING")).strip().upper()
        stability = _clip(_safe_float(struct.get("regime_stability_score"), 0.50), 0.05, 0.99)
        flip_count = max(0, int(_safe_float(struct.get("regime_flip_count_12"), 0)))
        vol_transition = str(struct.get("volatility_transition", "STABLE_VOLATILITY")).strip().upper()
        natr_14_pct = max(0.0, _safe_float(struct.get("natr_14_pct"), 0.0))
        spread_bps = max(0.0, _safe_float(struct.get("roll_effective_spread_bps"), 0.0))
        dist_res_atr = max(0.0, _safe_float(struct.get("dist_to_resistance_atr"), 2.5))
        dist_sup_atr = max(0.0, _safe_float(struct.get("dist_to_support_atr"), 2.5))
        net_bias = _clip(_safe_float(struct.get("structural_net_bias"), 0.0), -1.0, 1.0)
        struct_unc = _clip(_safe_float(struct.get("structural_uncertainty"), 0.50), 0.0, 1.0)
        breakout_state = str(struct.get("breakout_state", "NONE")).strip().upper()
        bar_count = max(0, int(_safe_float(struct.get("bar_count"), 0)))

        hp_signal = str(hp.get("signal", "")).strip().upper() if isinstance(hp, dict) else ""
        hp_status = str(hp.get("market_status", "")).strip().upper() if isinstance(hp, dict) else ""
        hp_blocked = (hp_signal == "NO_TRADE") or (hp_status in _UNRELIABLE_MARKET_STATUSES)
        insufficient_hist = bar_count > 0 and hz_bars > max(12, bar_count // 2)
        compatible = (not is_sub_timeframe) and (not hp_blocked) and sufficient_data and (not is_unreliable) and (not insufficient_hist)

        # 1. Expected ATR travel sqrt(hz_bars) vs Roll spread friction
        expected_atr_travel = math.sqrt(max(1, hz_bars))
        expected_move_pct = natr_14_pct * expected_atr_travel
        expected_move_bps = expected_move_pct * 100.0
        if expected_move_bps > 1e-6:
            spread_to_move_ratio = spread_bps / expected_move_bps
        else:
            spread_to_move_ratio = 1.0 if spread_bps > 0.0 else 0.0
        spread_clearance_score = _clip(1.0 - 0.85 * spread_to_move_ratio, 0.05, 0.98)

        # 2. Expected ATR travel vs directional S/R room
        dir_bias = net_bias
        if isinstance(hp, dict):
            hp_buy = _clip(_safe_float(hp.get("buy_probability"), 0.5), 0.0, 1.0)
            hp_sell = _clip(_safe_float(hp.get("sell_probability"), 0.5), 0.0, 1.0)
            if hp_signal in ("BUY", "SELL") or abs(hp_buy - hp_sell) > 0.04:
                dir_bias = hp_buy - hp_sell

        if dir_bias > 0.08:
            sr_room_atr = dist_res_atr
        elif dir_bias < -0.08:
            sr_room_atr = dist_sup_atr
        else:
            sr_room_atr = min(dist_res_atr, dist_sup_atr)
        travel_to_sr_ratio = expected_atr_travel / max(0.25, sr_room_atr)

        is_trending_or_brk = regime in ("TRENDING_BULL", "TRENDING_BEAR") or ("BREAKOUT_CONFIRMED" in breakout_state)
        if is_trending_or_brk:
            if travel_to_sr_ratio <= 0.85:
                sr_room_score = _clip(0.92 - 0.10 * travel_to_sr_ratio, 0.15, 0.95)
            else:
                sr_room_score = _clip(0.84 - 0.36 * (travel_to_sr_ratio - 0.85), 0.10, 0.90)
        else:
            sr_room_score = _clip(0.86 - 0.32 * max(0.0, travel_to_sr_ratio - 1.05), 0.12, 0.90)

        # 3. Regime compatibility, stability, OTC vs Non-OTC bar sweet spot & volatility transition
        if regime in ("TRENDING_BULL", "TRENDING_BEAR"):
            ideal_bars = (3.5 if is_otc else 5.0) if stability >= 0.55 else 2.2
            regime_base = 0.84 if stability >= 0.55 else 0.58
        elif regime == "COMPRESSED":
            ideal_bars = 3.5 if is_otc else 4.0
            regime_base = 0.72
        elif regime == "HIGH_VOLATILITY":
            ideal_bars = 2.0
            regime_base = 0.52
        else:  # RANGING / UNKNOWN
            ideal_bars = 2.5 if is_otc else 3.0
            regime_base = 0.68

        if vol_transition == "VOLATILITY_EXPANSION":
            ideal_bars = max(1.5, ideal_bars * 0.75)
            vol_trans_score = _clip(0.84 - 0.04 * max(0, hz_bars - 4) - (0.08 if hz_bars == 1 and spread_to_move_ratio > 0.35 else 0.0), 0.15, 0.92)
        elif vol_transition == "VOLATILITY_CONTRACTION":
            ideal_bars = ideal_bars * 1.20
            vol_trans_score = _clip(0.82 - (0.20 if hz_bars == 1 else 0.0) - 0.025 * max(0, hz_bars - 6), 0.15, 0.92)
        else:
            vol_trans_score = _clip(0.82 - 0.02 * max(0, hz_bars - 8), 0.25, 0.92)

        log_dist = abs(math.log1p(hz_bars) - math.log1p(ideal_bars))
        drift_pen = (0.22 if is_otc else 0.16) * log_dist * (1.25 - 0.55 * stability)
        flip_pen = min(0.28, flip_count * 0.03 * max(0.4, math.log1p(hz_bars) * 0.5))
        long_bar_pen = 0.04 * max(0.0, math.log2(max(1.0, hz_bars / 12.0))) * (1.3 - stability)
        regime_comp_score = _clip(regime_base - drift_pen - flip_pen - long_bar_pen, 0.08, 0.96)

        # 4. Per-horizon prediction quality / uncertainty (if supplied)
        pred_delta = 0.0
        pred_uncertainty: float | None = None
        if isinstance(hp, dict):
            epistemic_u = _clip(_safe_float(hp.get("epistemic_uncertainty"), _safe_float(hp.get("uncertainty"), 0.50)), 0.0, 1.0)
            aleatoric_u = _clip(_safe_float(hp.get("aleatoric_uncertainty"), 0.50), 0.0, 1.0)
            disagree = _clip(_safe_float(hp.get("model_disagreement"), _safe_float(hp.get("disagreement"), 0.0)), 0.0, 1.0)
            hp_buy = _clip(_safe_float(hp.get("buy_probability"), 0.5), 0.0, 1.0)
            hp_sell = _clip(_safe_float(hp.get("sell_probability"), 0.5), 0.0, 1.0)
            edge = abs(hp_buy - hp_sell)
            pred_delta = (
                0.18 * edge
                - 0.22 * max(0.0, epistemic_u - 0.35)
                - 0.25 * disagree
                - (0.06 if hp_signal == "HOLD" else 0.0)
            )
            if hp_blocked:
                pred_delta = -0.35
            pred_uncertainty = round(_clip(0.55 * epistemic_u + 0.25 * aleatoric_u + 0.20 * min(1.0, disagree * 2.0), 0.0, 1.0), 4)

        # 5. Historical genuine prior & Stage 08 resolved calibration/stability strictly for this horizon
        prior_n, _, prior_post_wr = self._lookup_horizon_prior(
            horizon_priors,
            track=track,
            timeframe=timeframe,
            horizon=horizon,
        )
        prior_delta = 0.28 * min(1.0, prior_n / self.PRIOR_STRENGTH) * (prior_post_wr - 0.50)

        res_prec_pct = 0.0
        res_cov_pct: float | None = None
        res_brier = 0.25
        res_ece = 0.0
        res_stab = 0.5
        res_det_pp = 0.0
        res_n = 0
        resolved_adj = 0.0
        if isinstance(resolved_hz_metrics, dict) and int(resolved_hz_metrics.get("n_resolved", 0) or 0) > 0:
            res_n = int(resolved_hz_metrics.get("n_resolved", 0) or 0)
            res_prec_pct = _safe_float(resolved_hz_metrics.get("directional_accuracy_pct"), 0.0)
            res_cov_pct = resolved_hz_metrics.get("coverage_pct")
            res_brier = _safe_float(resolved_hz_metrics.get("brier_score"), 0.25)
            res_ece = _safe_float(resolved_hz_metrics.get("calibration_ece"), 0.0)
            res_stab = _safe_float(resolved_hz_metrics.get("chronological_stability"), 0.5)
            res_det_pp = _safe_float(resolved_hz_metrics.get("recent_deterioration_pp"), 0.0)
            if res_n >= 12:
                resolved_adj += 0.14 * ((_safe_float(resolved_hz_metrics.get("posterior_accuracy"), 0.5) - 0.5) * 2.0)
                resolved_adj -= 0.18 * max(0.0, res_brier - 0.25)
                resolved_adj -= 0.18 * max(0.0, res_ece - 0.08)
                resolved_adj -= 0.06 * max(0.0, 0.55 - res_stab)
                if res_det_pp >= 10.0:
                    resolved_adj -= min(0.12, (res_det_pp - 8.0) / 100.0)
                if res_cov_pct is not None and float(res_cov_pct) < 15.0:
                    resolved_adj -= 0.04

        rl_adj = 0.0
        if isinstance(rl_recommendation, dict) and rl_recommendation.get("available"):
            rl_hz = str(rl_recommendation.get("recommended_horizon") or "").strip().lower()
            rl_imp = bool(rl_recommendation.get("rl_improved_over_baseline"))
            if rl_imp:
                if bool(rl_recommendation.get("should_abstain")):
                    rl_adj = -0.05
                elif rl_hz == horizon:
                    rl_adj = 0.04

        # Combine components without cross-horizon pooling
        base_score = (
            0.34 * regime_comp_score
            + 0.22 * sr_room_score
            + 0.20 * spread_clearance_score
            + 0.14 * vol_trans_score
            + 0.10 * (1.0 - struct_unc)
        )
        combined = base_score + prior_delta + pred_delta + resolved_adj + rl_adj

        if is_sub_timeframe:
            combined *= 0.25
        if hp_blocked:
            combined *= 0.20
        if is_unreliable or not sufficient_data:
            combined *= 0.45
        if unrel_cond == "SESSION_ROLLOVER_ILLIQUID":
            combined *= 0.85

        final_score = round(_clip(combined, 0.01, 0.99), 4)

        reasons: list[str] = []
        if is_sub_timeframe:
            reasons.append(f"Incompatible sub-timeframe horizon ({horizon} < base {timeframe}).")
        if hp_blocked:
            reasons.append(f"Prediction blocked/fail-closed ({hp_status or hp_signal}).")
        if insufficient_hist:
            reasons.append(f"Horizon spans {hz_bars} bars vs {bar_count} available bars.")
        if spread_to_move_ratio > 0.40:
            reasons.append(f"High Roll spread-to-ATR ratio ({spread_to_move_ratio:.2f}; {spread_bps:.1f} bps vs {expected_move_bps:.1f} bps move).")
        if travel_to_sr_ratio > 1.25:
            reasons.append(f"Expected travel ({expected_atr_travel:.2f} ATR) exceeds S/R room ({sr_room_atr:.2f} ATR).")
        if stability < 0.45:
            reasons.append(f"Low regime stability ({stability:.2f}, {flip_count} flips/12) penalizes long drift.")
        if prior_n > 0:
            reasons.append(f"Genuine prior n={prior_n}, posterior WR={prior_post_wr * 100:.1f}%.")
        if not reasons:
            reasons.append(
                f"Well-matched {hz_bars}-bar expiry for {track} {regime} "
                f"(travel={expected_atr_travel:.2f} ATR vs S/R room={sr_room_atr:.2f} ATR, spread/move={spread_to_move_ratio:.2f})."
            )

        return {
            "horizon": horizon,
            "horizon_bars": hz_bars,
            "horizon_seconds": hz_sec,
            "compatible": compatible,
            "is_sub_timeframe": is_sub_timeframe,
            "score": final_score,
            "expected_atr_travel": round(expected_atr_travel, 4),
            "expected_move_pct": round(expected_move_pct, 4),
            "spread_to_move_ratio": round(spread_to_move_ratio, 4),
            "sr_room_atr": round(sr_room_atr, 3),
            "travel_to_sr_ratio": round(travel_to_sr_ratio, 4),
            "regime_compatibility_score": round(regime_comp_score, 4),
            "volatility_transition_score": round(vol_trans_score, 4),
            "prior_sample_n": prior_n,
            "prior_posterior_win_rate": round(prior_post_wr, 4),
            "resolved_sample_n": res_n,
            "resolved_precision_pct": round(res_prec_pct, 2),
            "resolved_coverage_pct": res_cov_pct,
            "resolved_brier": round(res_brier, 5),
            "resolved_ece": round(res_ece, 5),
            "resolved_stability": round(res_stab, 4),
            "prediction_uncertainty": pred_uncertainty,
            "prediction_signal": hp_signal or None,
            "reasons": reasons,
            "isolation_note": "Evaluated independently per horizon without cross-horizon pooling.",
        }

    def evaluate_horizons(
        self,
        *,
        instrument: str,
        timeframe: str,
        otc_classification: QuotexOTCClassification | str,
        structure_snapshot: dict[str, Any],
        horizon_predictions: dict[str, dict[str, Any]] | None = None,
        horizon_priors: dict[str, dict[str, Any]] | None = None,
        resolved_horizon_metrics: dict[str, dict[str, Any]] | None = None,
        rl_recommendation: dict[str, Any] | None = None,
        candidate_horizons: tuple[str, ...] = ("5m", "15m", "30m", "1h"),
    ) -> dict[str, Any]:
        """Evaluate candidate expiry horizons independently and abstain when evidence is insufficient."""
        inst_clean = str(instrument or "").strip()
        tf_clean = str(timeframe or "5m").strip().lower()
        track = _normalize_otc_track(otc_classification)
        _, tf_sec = parse_quotex_horizon_bars(tf_clean, tf_clean)

        deduped: list[str] = []
        seen: set[str] = set()
        for raw_h in candidate_horizons:
            hz = str(raw_h or "").strip().lower()
            if hz and hz not in seen:
                seen.add(hz)
                deduped.append(hz)
        if not deduped:
            deduped = [tf_clean]

        hp_map = {str(k).strip().lower(): v for k, v in horizon_predictions.items()} if isinstance(horizon_predictions, dict) else {}
        rm_map = {str(k).strip().lower(): v for k, v in resolved_horizon_metrics.items()} if isinstance(resolved_horizon_metrics, dict) else {}
        evaluated: dict[str, dict[str, Any]] = {}
        for hz in deduped:
            evaluated[hz] = self._score_single_horizon(
                horizon=hz,
                timeframe=tf_clean,
                tf_sec=tf_sec,
                track=track,
                struct=structure_snapshot or {},
                hp=hp_map.get(hz),
                horizon_priors=horizon_priors,
                resolved_hz_metrics=rm_map.get(hz),
                rl_recommendation=rl_recommendation,
            )

        ranked = sorted(
            deduped,
            key=lambda h: (
                1 if evaluated[h]["compatible"] else 0,
                evaluated[h]["score"],
                -evaluated[h]["horizon_bars"],
            ),
            reverse=True,
        )
        best = ranked[0]
        best_info = evaluated[best]

        # Stage 08 Horizon Abstention Check: never force a horizon if evidence/edge/stability fails
        compat_list = [h for h in ranked if evaluated[h]["compatible"]]
        abstain_reasons: list[str] = []
        if not compat_list:
            abstain_reasons.append("No candidate horizon meets structural/data compatibility requirements.")
        elif best_info["score"] < 0.44:
            abstain_reasons.append(f"Top horizon {best} quality score ({best_info['score']:.3f}) below 0.44 sufficiency floor.")

        if hp_map and compat_list:
            compat_with_preds = [h for h in compat_list if isinstance(hp_map.get(h), dict)]
            if compat_with_preds:
                all_non_dir = all(
                    str(hp_map[h].get("signal", "HOLD")).upper() in ("HOLD", "NO_TRADE")
                    and abs(_safe_float(hp_map[h].get("buy_probability"), 0.5) - _safe_float(hp_map[h].get("sell_probability"), 0.5)) < 0.08
                    for h in compat_with_preds
                )
                all_high_unc = all(
                    (evaluated[h].get("prediction_uncertainty") or 0.0) >= 0.78
                    for h in compat_with_preds
                )
                if all_high_unc:
                    abstain_reasons.append("All compatible horizons exhibit excessive predictive uncertainty (>= 0.78).")
                elif all_non_dir and best_info["score"] < 0.62:
                    abstain_reasons.append("No compatible horizon offers directional edge above neutral HOLD zone.")

        if (
            isinstance(rl_recommendation, dict)
            and rl_recommendation.get("available")
            and bool(rl_recommendation.get("rl_improved_over_baseline"))
            and bool(rl_recommendation.get("should_abstain"))
            and best_info["score"] < 0.65
        ):
            abstain_reasons.append("Verified RL abstention policy recommends WAIT over marginal horizon setups.")

        should_abstain = bool(abstain_reasons)
        final_rec_hz = "ABSTAIN" if should_abstain else best
        if should_abstain:
            selection_reason = f"ABSTAIN recommended across {', '.join(deduped)}: {abstain_reasons[0]}"
        else:
            selection_reason = (
                f"Recommended {best} ({best_info['horizon_bars']} bar(s) on {tf_clean}, score={best_info['score']:.3f}) "
                f"for {track} {structure_snapshot.get('regime', 'RANGING')}: {best_info['reasons'][0]}"
            )

        # Stage 13 Cross-Horizon Relationship & Overlap Accounting
        short_hz = [h for h in ranked if evaluated[h]["horizon_seconds"] <= 900 and h in hp_map]
        long_hz = [h for h in ranked if evaluated[h]["horizon_seconds"] >= 1800 and h in hp_map]
        short_dirs = [str(hp_map[h].get("signal", "HOLD")).upper() for h in short_hz if str(hp_map[h].get("signal", "")).upper() in ("BUY", "SELL")]
        long_dirs = [str(hp_map[h].get("signal", "HOLD")).upper() for h in long_hz if str(hp_map[h].get("signal", "")).upper() in ("BUY", "SELL")]
        rev_p = _safe_float((structure_snapshot or {}).get("reversal_probability"), 0.0)
        vol_tr = str((structure_snapshot or {}).get("volatility_transition", "STABLE_VOLATILITY")).upper()

        short_vs_long_conflict = bool(short_dirs and long_dirs and short_dirs[0] != long_dirs[0])
        if short_vs_long_conflict and rev_p >= 0.48:
            horizon_relationship = "SHORT_REVERSAL_IN_HTF_TREND"
        elif short_vs_long_conflict:
            horizon_relationship = "CONFLICTING_HORIZONS"
        elif vol_tr == "VOLATILITY_EXPANSION" and (short_dirs or long_dirs):
            horizon_relationship = "VOLATILITY_PROPAGATION_TREND"
        elif short_dirs and long_dirs and short_dirs[0] == long_dirs[0]:
            horizon_relationship = "TREND_CONTINUATION_MULTI_HORIZON"
        else:
            horizon_relationship = "MIXED_OR_NEUTRAL_HORIZONS"

        # Overlapping windows at the same bar timestamp never count as K independent observations
        overlap_equiv_indep = round(1.0 + 0.15 * max(0, len(compat_list) - 1), 2) if compat_list else 0.0

        return {
            "instrument": inst_clean,
            "timeframe": tf_clean,
            "otc_classification": track,
            "recommended_horizon": final_rec_hz,
            "best_structural_horizon": best,
            "should_abstain": should_abstain,
            "abstention_reason": abstain_reasons[0] if abstain_reasons else "",
            "abstention_reasons": abstain_reasons,
            "evaluated_horizons": evaluated,
            "ranked_horizons": ranked,
            "horizon_relationship_pattern": horizon_relationship,
            "short_vs_long_horizon_conflict": short_vs_long_conflict,
            "overlap_equivalent_independent_obs": overlap_equiv_indep,
            "overlap_warning": "Concurrent horizon windows overlap temporally and are NOT counted as independent samples.",
            "selection_reason": selection_reason,
        }


class QuotexConfidenceCalibrator:
    """Phase 5: Hierarchical Beta-Binomial Contextual Confidence Calibrator."""

    MIN_GENUINE_BUCKET_OBS = 12

    def __init__(self, prior_strength: float | None = None) -> None:
        self.prior_strength = float(prior_strength) if prior_strength is not None else float(self.MIN_GENUINE_BUCKET_OBS)

    @staticmethod
    def fit_chronological_calibrator(
        outcomes: list[dict[str, Any]],
        *,
        otc_classification: QuotexOTCClassification | str,
        train_fraction: float = 0.65,
        reference_cutoff_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Fit Platt/logistic recalibration strictly on earlier genuine outcomes and evaluate chronologically OOS."""
        track = _normalize_otc_track(otc_classification)
        cutoff = _parse_utc_datetime(reference_cutoff_utc) if reference_cutoff_utc is not None else None
        allowed_tiers = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")

        clean: list[dict[str, Any]] = []
        for o in outcomes or []:
            if not isinstance(o, dict) or not bool(o.get("is_genuine_outcome", False)):
                continue
            r_tier = str(o.get("resolution_provenance_tier", ""))
            if r_tier not in allowed_tiers:
                continue
            if _normalize_otc_track(o.get("otc_classification", "UNKNOWN")) != track:
                continue
            if not bool(o.get("is_directional", False)) or o.get("correct") is None:
                continue
            res_dt = _parse_utc_datetime(o.get("resolved_bar_timestamp_utc") or o.get("resolved_at_utc"))
            if cutoff is not None and (res_dt is None or res_dt > cutoff):
                continue
            clean.append({**o, "_res_ts": str(o.get("resolved_bar_timestamp_utc") or o.get("bar_timestamp_utc") or "")})

        clean.sort(key=lambda r: r["_res_ts"])
        weights = [max(0.10, min(1.0, _safe_float(r.get("effective_independent_weight"), 1.0))) for r in clean]
        eff_total = float(sum(weights))
        if len(clean) < 28 or eff_total < 20.0:
            return {
                "otc_track": track,
                "status": "INSUFFICIENT_GENUINE_OUTCOMES",
                "raw_count": len(clean),
                "effective_independent_n": round(eff_total, 2),
                "minimum_required_effective_n": 20.0,
                "calibrated_improved_oos": False,
                "slope_a": 1.0,
                "intercept_b": 0.0,
            }

        split_idx = max(16, min(len(clean) - 10, int(len(clean) * float(train_fraction))))
        tr_rows, val_rows = clean[:split_idx], clean[split_idx:]
        w_tr = weights[:split_idx]
        w_val = weights[split_idx:]

        def _extract_xy(rows: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
            xs, ys = [], []
            for r in rows:
                sig = str(r.get("signal", "")).upper()
                pb = _clip(_safe_float(r.get("buy_probability"), 0.5), 0.03, 0.97)
                ps = _clip(_safe_float(r.get("sell_probability"), 1.0 - pb), 0.03, 0.97)
                p_side = pb if sig == "BUY" else (ps if sig == "SELL" else max(pb, ps))
                xs.append(math.log(p_side / (1.0 - p_side)))
                ys.append(1.0 if bool(r.get("correct")) else 0.0)
            return xs, ys

        x_tr, y_tr = _extract_xy(tr_rows)
        x_val, y_val = _extract_xy(val_rows)

        # Conservative L2-regularized Newton/gradient fit strictly on TR rows (never peeking into VAL)
        a, b = 0.85, 0.0
        l2 = 0.25
        for _ in range(45):
            ga, gb = 0.0, 0.0
            for xi, yi, wi in zip(x_tr, y_tr, w_tr):
                z = max(-10.0, min(10.0, a * xi + b))
                pi = 1.0 / (1.0 + math.exp(-z))
                err = pi - yi
                ga += wi * err * xi
                gb += wi * err
            ga += l2 * (a - 0.85)
            gb += l2 * b
            denom = max(1.0, sum(w_tr))
            a = max(0.25, min(1.35, a - 0.25 * (ga / denom)))
            b = max(-0.80, min(0.80, b - 0.25 * (gb / denom)))

        def _eval_slice(xs: list[float], ys: list[float], ws: list[float], sa: float, sb: float) -> tuple[float, float, float, float]:
            tot_w = max(1e-9, sum(ws))
            raw_brier = 0.0
            cal_brier = 0.0
            raw_confs, cal_confs = [], []
            for xi, yi, wi in zip(xs, ys, ws):
                pr = 1.0 / (1.0 + math.exp(-max(-10.0, min(10.0, xi))))
                pc = 1.0 / (1.0 + math.exp(-max(-10.0, min(10.0, sa * xi + sb))))
                raw_brier += wi * ((pr - yi) ** 2)
                cal_brier += wi * ((pc - yi) ** 2)
                raw_confs.append(pr)
                cal_confs.append(pc)
            return (
                raw_brier / tot_w,
                cal_brier / tot_w,
                _compute_ece(raw_confs, ys),
                _compute_ece(cal_confs, ys),
            )

        r_brier, c_brier, r_ece, c_ece = _eval_slice(x_val, y_val, w_val, a, b)
        improved = bool((c_brier < r_brier - 0.002) and (c_ece <= r_ece + 0.01))
        tr_end_ts = str(tr_rows[-1]["_res_ts"])

        return {
            "otc_track": track,
            "status": "VALIDATED_OOS" if improved else "REJECTED_NO_OOS_IMPROVEMENT",
            "train_count": len(tr_rows),
            "val_count": len(val_rows),
            "effective_val_n": round(sum(w_val), 2),
            "train_end_cutoff_utc": tr_end_ts,
            "val_raw_brier": round(r_brier, 5),
            "val_cal_brier": round(c_brier, 5),
            "val_raw_ece": round(r_ece, 5),
            "val_cal_ece": round(c_ece, 5),
            "calibrated_improved_oos": improved,
            "slope_a": round(a, 4) if improved else 1.0,
            "intercept_b": round(b, 4) if improved else 0.0,
        }

    @staticmethod
    def detect_calibration_drift(
        outcomes: list[dict[str, Any]],
        *,
        otc_classification: QuotexOTCClassification | str,
        reference_cutoff_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Detect chronological ECE or accuracy reliability drift in genuine outcomes."""
        track = _normalize_otc_track(otc_classification)
        cutoff = _parse_utc_datetime(reference_cutoff_utc) if reference_cutoff_utc is not None else None
        allowed_tiers = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")

        rows: list[dict[str, Any]] = []
        for o in outcomes or []:
            if not isinstance(o, dict) or not bool(o.get("is_genuine_outcome", False)):
                continue
            if str(o.get("resolution_provenance_tier", "")) not in allowed_tiers:
                continue
            if _normalize_otc_track(o.get("otc_classification", "UNKNOWN")) != track:
                continue
            if not bool(o.get("is_directional", False)) or o.get("correct") is None:
                continue
            rdt = _parse_utc_datetime(o.get("resolved_bar_timestamp_utc") or o.get("resolved_at_utc"))
            if cutoff is not None and (rdt is None or rdt > cutoff):
                continue
            rows.append({**o, "_ts": str(o.get("resolved_bar_timestamp_utc") or "")})

        rows.sort(key=lambda r: r["_ts"])
        if len(rows) < 16:
            return {
                "otc_track": track,
                "status": "INSUFFICIENT_FOR_DRIFT_CHECK",
                "calibration_drift_detected": False,
                "drift_damping": 1.0,
                "n_resolved": len(rows),
            }

        mid = len(rows) // 2
        early, late = rows[:mid], rows[mid:]

        def _ece_slice(sl: list[dict[str, Any]]) -> tuple[float, float]:
            confs = [_clip(_safe_float(r.get("confidence"), 0.5), 0.05, 0.99) for r in sl]
            corrs = [1.0 if bool(r.get("correct")) else 0.0 for r in sl]
            return _compute_ece(confs, corrs), sum(corrs) / len(corrs)

        early_ece, early_acc = _ece_slice(early)
        late_ece, late_acc = _ece_slice(late)
        ece_jump = late_ece - early_ece
        acc_drop_pp = (early_acc - late_acc) * 100.0
        drift = bool(late_ece >= 0.14 or ece_jump >= 0.06 or acc_drop_pp >= 12.0)
        damping = max(0.70, 1.0 - min(0.30, max(0.0, ece_jump) * 2.0 + max(0.0, late_ece - 0.10))) if drift else 1.0
        return {
            "otc_track": track,
            "status": "CALIBRATION_DRIFT_DETECTED" if drift else "STABLE",
            "calibration_drift_detected": drift,
            "early_ece": round(early_ece, 5),
            "late_ece": round(late_ece, 5),
            "ece_jump": round(ece_jump, 5),
            "accuracy_drop_pp": round(acc_drop_pp, 2),
            "drift_damping": round(damping, 4),
            "n_resolved": len(rows),
        }

    @staticmethod
    def _rebuild_causal_priors_from_outcomes(
        outcomes: list[dict[str, Any]],
        cutoff_dt: datetime | None,
    ) -> dict[str, Any]:
        """Re-aggregate genuine directional buckets strictly up to `cutoff_dt`."""
        filtered: list[dict[str, Any]] = []
        for o in outcomes:
            if not isinstance(o, dict):
                continue
            if not bool(o.get("is_genuine_outcome", False)):
                continue
            if not bool(o.get("is_directional", False)) or o.get("correct") is None:
                continue
            if cutoff_dt is not None:
                res_dt = _parse_utc_datetime(o.get("resolved_bar_timestamp_utc"))
                if res_dt is None or res_dt > cutoff_dt:
                    continue
            filtered.append(o)

        def _agg(key_fn: Any) -> dict[str, dict[str, Any]]:
            grp: dict[str, list[bool]] = defaultdict(list)
            for r in filtered:
                grp[str(key_fn(r))].append(bool(r["correct"]))
            return {
                k: {"n": len(vals), "wins": sum(1 for v in vals if v)}
                for k, vals in grp.items()
            }

        return {
            "by_track": _agg(lambda r: _normalize_otc_track(r.get("otc_classification", "UNKNOWN"))),
            "by_track_side": _agg(lambda r: f"{_normalize_otc_track(r.get('otc_classification', 'UNKNOWN'))}|{str(r.get('signal', 'UNKNOWN')).upper()}"),
            "by_track_regime": _agg(lambda r: f"{_normalize_otc_track(r.get('otc_classification', 'UNKNOWN'))}|{str(r.get('market_regime', 'UNKNOWN')).upper()}"),
            "by_track_tf_horizon": _agg(
                lambda r: f"{_normalize_otc_track(r.get('otc_classification', 'UNKNOWN'))}|{str(r.get('timeframe', '')).lower()}|{str(r.get('prediction_horizon', '')).lower()}"
            ),
            "by_track_regime_horizon": _agg(
                lambda r: f"{_normalize_otc_track(r.get('otc_classification', 'UNKNOWN'))}|{str(r.get('market_regime', 'UNKNOWN')).upper()}|{str(r.get('prediction_horizon', '')).lower()}"
            ),
            "by_specific": _agg(
                lambda r: f"{str(r.get('instrument', '')).upper()}|{_normalize_otc_track(r.get('otc_classification', 'UNKNOWN'))}|{str(r.get('market_regime', 'UNKNOWN')).upper()}|{str(r.get('prediction_horizon', '')).lower()}"
            ),
        }

    def _validate_and_filter_priors(
        self,
        priors_snapshot: dict[str, Any] | None,
        cutoff_dt: datetime | None,
        notes: list[str],
    ) -> dict[str, Any]:
        """Verify priors snapshot provenance and enforce strict causal cutoff."""
        if not isinstance(priors_snapshot, dict) or not priors_snapshot:
            return {}
        if priors_snapshot.get("genuine_only") is False or priors_snapshot.get("is_genuine_only") is False:
            notes.append("Excluded priors_snapshot marked non-genuine.")
            return {}

        if cutoff_dt is not None:
            for meta_key in ("reference_cutoff_utc", "cutoff_utc", "max_resolved_bar_timestamp_utc"):
                meta_dt = _parse_utc_datetime(priors_snapshot.get(meta_key))
                if meta_dt is not None and meta_dt > cutoff_dt:
                    notes.append(f"Causal guard rejected priors_snapshot ({meta_key}={meta_dt.isoformat()} > cutoff={cutoff_dt.isoformat()}).")
                    return {}

            raw_rows = priors_snapshot.get("outcomes") or priors_snapshot.get("records")
            if isinstance(raw_rows, list):
                has_future = any(
                    (dt := _parse_utc_datetime(r.get("resolved_bar_timestamp_utc"))) is not None and dt > cutoff_dt
                    for r in raw_rows
                    if isinstance(r, dict)
                )
                has_agg = any(k in priors_snapshot for k in ("by_track", "by_track_regime", "by_track_tf_horizon"))
                if has_future or not has_agg:
                    if has_future:
                        notes.append("Filtered embedded outcome records to resolved_bar_timestamp_utc <= cutoffs_utc.")
                    return self._rebuild_causal_priors_from_outcomes(raw_rows, cutoff_dt)

        return priors_snapshot

    @staticmethod
    def _lookup_track_tf_horizon(
        priors: dict[str, Any],
        *,
        track: str,
        horizon: str,
    ) -> tuple[int, int, float | None] | None:
        by_th = priors.get("by_track_horizon")
        if isinstance(by_th, dict):
            res = _extract_bucket_stats(by_th.get(f"{track}|{horizon}"), expected_track=track)
            if res is not None:
                return res

        by_tfh = priors.get("by_track_tf_horizon")
        if not isinstance(by_tfh, dict):
            return None

        exact = _extract_bucket_stats(by_tfh.get(f"{track}|{horizon}|{horizon}"), expected_track=track)
        if exact is not None:
            return exact

        tot_n = 0
        tot_wins = 0
        for key, entry in by_tfh.items():
            parts = str(key).split("|")
            if len(parts) == 3 and _normalize_otc_track(parts[0]) == track and parts[2].strip().lower() == horizon:
                stats = _extract_bucket_stats(entry, expected_track=track)
                if stats is not None:
                    tot_n += stats[0]
                    tot_wins += stats[1]
        if tot_n > 0:
            return tot_n, tot_wins, None
        return None

    @staticmethod
    def _lookup_specific_bucket(
        priors: dict[str, Any],
        *,
        instrument: str,
        track: str,
        regime: str,
        horizon: str,
        side: str,
    ) -> tuple[int, int, float | None] | None:
        short_inst = instrument.split(":", 1)[1] if ":" in instrument else instrument
        inst_variants = (instrument, short_inst) if short_inst != instrument else (instrument,)
        maps = (
            priors.get("by_specific"),
            priors.get("specific_buckets"),
            priors.get("by_instrument_track_regime_horizon"),
            priors.get("by_instrument_regime_horizon"),
            priors.get("by_instrument_horizon"),
            priors.get("by_instrument"),
        )
        for m in maps:
            if not isinstance(m, dict):
                continue
            for inst_key in inst_variants:
                candidate_keys = (
                    f"{inst_key}|{track}|{regime}|{horizon}",
                    f"{inst_key}|{regime}|{horizon}",
                    f"{inst_key}|{track}|{horizon}",
                    f"{inst_key}|{horizon}",
                    f"{inst_key}|{track}|{side}",
                    f"{inst_key}|{side}",
                    f"{inst_key}",
                )
                for ck in candidate_keys:
                    stats = _extract_bucket_stats(m.get(ck), expected_track=track)
                    if stats is not None:
                        return stats
        return None

    def _beta_post(self, stats: tuple[int, int, float | None] | None, parent_mean: float) -> tuple[int, int, float]:
        if stats is None:
            return 0, 0, parent_mean
        n_obs, wins, _ = stats
        m = self.prior_strength
        post = (wins + m * parent_mean) / (n_obs + m)
        return n_obs, wins, float(_clip(post, 0.01, 0.99))

    def _inspect_dashboard(
        self,
        dashboard: dict[str, Any] | None,
        *,
        instrument: str,
        track: str,
        regime: str,
        horizon: str,
        side: str,
        cutoff_dt: datetime | None,
        notes: list[str],
    ) -> float:
        """Inspect accuracy_dashboard for contextual reliability notes and return conservative ECE damping <= 1.0."""
        if not isinstance(dashboard, dict) or not dashboard:
            return 1.0
        if dashboard.get("genuine_only_mode") is False:
            notes.append("accuracy_dashboard has genuine_only_mode=False; ignored to prevent non-genuine contamination.")
            return 1.0
        if cutoff_dt is not None:
            dash_cutoff = _parse_utc_datetime(dashboard.get("reference_cutoff_utc"))
            if dash_cutoff is not None and dash_cutoff > cutoff_dt:
                notes.append("accuracy_dashboard cutoff exceeds cutoffs_utc; ignored for causal safety.")
                return 1.0

        damping = 1.0
        short_inst = instrument.split(":", 1)[1] if ":" in instrument else instrument
        by_inst = dashboard.get("by_instrument") or {}
        inst_stat = by_inst.get(instrument) or by_inst.get(f"QUOTEX:{short_inst}") or by_inst.get(short_inst)
        if isinstance(inst_stat, dict):
            n_i = int(_safe_float(inst_stat.get("resolved_directional"), 0))
            acc_i = _safe_float(inst_stat.get("directional_accuracy_pct"), 0.0)
            if n_i > 0:
                side_msg = ""
                if side == "BUY" and int(_safe_float(inst_stat.get("buy_count"), 0)) > 0:
                    side_msg = f", BUY={_safe_float(inst_stat.get('buy_accuracy_pct')):.1f}% (n={int(inst_stat['buy_count'])})"
                elif side == "SELL" and int(_safe_float(inst_stat.get("sell_count"), 0)) > 0:
                    side_msg = f", SELL={_safe_float(inst_stat.get('sell_accuracy_pct')):.1f}% (n={int(inst_stat['sell_count'])})"
                notes.append(f"Dashboard instrument [{instrument}]: {acc_i:.1f}% over n={n_i} genuine directional calls{side_msg}.")
                if n_i >= self.MIN_GENUINE_BUCKET_OBS and acc_i < 48.0:
                    damping = min(damping, 0.80)
                    notes.append(f"Instrument underperformance warning ({acc_i:.1f}% < 48.0% over n={n_i}); applying conservative edge cap.")

        contexts = (
            ("OTC track", dashboard.get("by_otc_classification"), track),
            ("Regime", dashboard.get("by_market_regime"), regime),
            ("Horizon", dashboard.get("by_prediction_horizon"), horizon),
        )
        for label, cmap, key in contexts:
            if not isinstance(cmap, dict):
                continue
            row = cmap.get(key)
            if not isinstance(row, dict):
                continue
            n_c = int(_safe_float(row.get("resolved_directional"), 0))
            acc_c = _safe_float(row.get("directional_accuracy_pct"), 0.0)
            if n_c > 0:
                notes.append(f"Dashboard {label} [{key}]: {acc_c:.1f}% across n={n_c} genuine resolved calls.")

        n_global = int(_safe_float(dashboard.get("resolved_directional_predictions"), 0))
        ece = _safe_float(dashboard.get("calibration_ece"), 0.0)
        if n_global >= 15 and ece > 0.12:
            damping = min(damping, max(0.75, 1.0 - min(0.25, ece - 0.12)))
            notes.append(f"Dashboard genuine calibration ECE={ece:.4f} > 0.12; applying conservative probability damping.")

        return damping

    def calibrate_decision(
        self,
        *,
        instrument: str,
        otc_classification: str,
        market_regime: str,
        prediction_horizon: str,
        signal_direction: str,
        raw_buy_prob: float,
        raw_sell_prob: float,
        priors_snapshot: dict[str, Any] | None = None,
        accuracy_dashboard: dict[str, Any] | None = None,
        cutoffs_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Calibrate raw directional probabilities via hierarchical genuine Beta-Binomial shrinkage."""
        inst_u = str(instrument or "").strip().upper()
        track = _normalize_otc_track(otc_classification)
        regime_u = str(market_regime or "UNKNOWN").strip().upper()
        hz_l = str(prediction_horizon or "").strip().lower()
        side_u = str(signal_direction or "HOLD").strip().upper()
        cutoff_dt = _parse_utc_datetime(cutoffs_utc) if cutoffs_utc is not None else None
        notes: list[str] = []

        if side_u == "NO_TRADE":
            return {
                "raw_model_buy_prob": 0.0,
                "raw_model_sell_prob": 0.0,
                "raw_model_confidence": 0.0,
                "calibrated_buy_prob": 0.0,
                "calibrated_sell_prob": 0.0,
                "calibrated_confidence": 0.0,
                "calibrated_confidence_pct": 0,
                "decision_confidence": 0.0,
                "decision_confidence_pct": 0,
                "calibration_uncertainty": 1.0,
                "observed_directional_accuracy_pct": None,
                "accuracy_ci_95_pct": None,
                "observed_sample_n": 0,
                "observed_wins": 0,
                "wilson_interval_status": "UNAVAILABLE_ZERO_GENUINE_OBSERVATIONS",
                "wilson_interval_semantics": "OBSERVED_GENUINE_ACCURACY_95PCT_WILSON_CI_NOT_PROBABILITY_CI",
                "calibration_source": "NO_TRADE_FAIL_CLOSED",
                "calibration_sample_n": 0,
                "calibration_reliable": False,
                "calibration_drift_detected": False,
                "reliability_adjustment_factor": 0.0,
                "notes": ["Signal is NO_TRADE; fail-closed zero probability and zero confidence preserved."],
            }

        raw_b = _clip(_safe_float(raw_buy_prob, 0.5), 0.0, 1.0)
        raw_s = _clip(_safe_float(raw_sell_prob, 0.5), 0.0, 1.0)
        raw_sum = raw_b + raw_s
        if raw_sum > 1e-9:
            p_buy_raw = _clip(raw_b / raw_sum, 0.01, 0.99)
            p_sell_raw = 1.0 - p_buy_raw
        else:
            p_buy_raw, p_sell_raw = 0.5, 0.5

        if side_u == "BUY":
            target_side, raw_dir_prob, raw_input_side = "BUY", p_buy_raw, raw_b
        elif side_u == "SELL":
            target_side, raw_dir_prob, raw_input_side = "SELL", p_sell_raw, raw_s
        else:
            target_side = "BUY" if p_buy_raw >= p_sell_raw else "SELL"
            raw_dir_prob = max(p_buy_raw, p_sell_raw)
            raw_input_side = max(raw_b, raw_s)

        priors = self._validate_and_filter_priors(priors_snapshot, cutoff_dt, notes)

        # Lookup strict track-isolated hierarchy
        by_track = priors.get("by_track") if isinstance(priors.get("by_track"), dict) else {}
        by_track_side = priors.get("by_track_side") if isinstance(priors.get("by_track_side"), dict) else {}
        by_track_regime = priors.get("by_track_regime") if isinstance(priors.get("by_track_regime"), dict) else {}
        by_track_reg_hz = (
            priors.get("by_track_regime_horizon")
            if isinstance(priors.get("by_track_regime_horizon"), dict)
            else {}
        )

        trk_stats = _extract_bucket_stats(by_track.get(track), expected_track=track)
        side_stats = _extract_bucket_stats(by_track_side.get(f"{track}|{side_u}"), expected_track=track) if side_u in ("BUY", "SELL") else None
        reg_stats = _extract_bucket_stats(by_track_regime.get(f"{track}|{regime_u}"), expected_track=track)
        tfh_stats = self._lookup_track_tf_horizon(priors, track=track, horizon=hz_l)
        reg_hz_stats = _extract_bucket_stats(by_track_reg_hz.get(f"{track}|{regime_u}|{hz_l}"), expected_track=track)
        spec_stats = self._lookup_specific_bucket(
            priors, instrument=inst_u, track=track, regime=regime_u, horizon=hz_l, side=side_u
        )

        # Hierarchical empirical Bayes chain from coarsest to finest
        trk_n, _, trk_post = self._beta_post(trk_stats, 0.50)
        p_track = trk_post if trk_n >= self.MIN_GENUINE_BUCKET_OBS else 0.50

        side_n, _, side_post = self._beta_post(side_stats, p_track)
        reg_n, _, reg_post = self._beta_post(reg_stats, p_track)
        p_reg = reg_post if reg_n >= self.MIN_GENUINE_BUCKET_OBS else p_track

        tfh_n, _, tfh_post = self._beta_post(tfh_stats, p_reg if reg_n >= self.MIN_GENUINE_BUCKET_OBS else p_track)
        reg_hz_n, _, reg_hz_post = self._beta_post(reg_hz_stats, p_reg)
        p_spec_parent = reg_hz_post if reg_hz_n >= self.MIN_GENUINE_BUCKET_OBS else (tfh_post if tfh_n >= self.MIN_GENUINE_BUCKET_OBS else p_reg)
        spec_n, _, spec_post = self._beta_post(spec_stats, p_spec_parent)

        hierarchy: tuple[tuple[str, int, float, tuple[int, int, float | None] | None], ...] = (
            ("SPECIFIC_BUCKET", spec_n, spec_post, spec_stats),
            ("TRACK_REGIME_HORIZON", reg_hz_n, reg_hz_post, reg_hz_stats),
            ("TRACK_TF_HORIZON", tfh_n, tfh_post, tfh_stats),
            ("TRACK_REGIME", reg_n, reg_post, reg_stats),
            ("TRACK_SIDE", side_n, side_post, side_stats),
            ("TRACK", trk_n, trk_post, trk_stats),
        )

        reliable_match = next(
            ((nm, n_val, p_val, raw_st) for nm, n_val, p_val, raw_st in hierarchy if n_val >= self.MIN_GENUINE_BUCKET_OBS),
            None,
        )

        obs_n = 0
        obs_wins = 0
        if reliable_match is not None:
            tier_name, sample_n, post_wr, raw_matched_st = reliable_match
            if raw_matched_st is not None:
                obs_n, obs_wins = int(raw_matched_st[0]), int(raw_matched_st[1])
            cal_reliable = True
            cal_source = tier_name
            emp_weight = min(0.75, 0.35 + 0.40 * ((sample_n - self.MIN_GENUINE_BUCKET_OBS) / 48.0))
            if post_wr < 0.50:
                edge_keep = max(0.05, 1.0 - (0.50 - post_wr) * 8.0)
                cal_dir_prob = (0.50 + edge_keep * max(0.0, raw_dir_prob - 0.50)) if raw_dir_prob >= 0.50 else raw_dir_prob
                cal_conf = min(cal_dir_prob, (1.0 - emp_weight) * raw_dir_prob + emp_weight * max(0.20, post_wr))
                notes.append(
                    f"Calibrated via {tier_name} (n={sample_n}): empirical posterior WR={post_wr * 100:.1f}% < 50%; suppressing edge."
                )
            else:
                blended = (1.0 - emp_weight) * raw_dir_prob + emp_weight * post_wr
                max_uplift = 0.08 * min(1.0, (sample_n - self.MIN_GENUINE_BUCKET_OBS) / 36.0)
                upper_bound = min(0.95, raw_dir_prob + max_uplift)
                lower_bound = 0.50 if raw_dir_prob >= 0.50 else 0.01
                cal_dir_prob = _clip(min(blended, upper_bound), lower_bound, 0.95)
                cal_conf = cal_dir_prob
                notes.append(
                    f"Calibrated via {tier_name} (n={sample_n} >= {self.MIN_GENUINE_BUCKET_OBS}): "
                    f"Beta-Binomial posterior WR={post_wr * 100:.1f}% (emp_weight={emp_weight:.2f})."
                )
        else:
            cal_reliable = False
            small_match = next(
                ((nm, n_val, p_val, raw_st) for nm, n_val, p_val, raw_st in hierarchy if n_val > 0),
                None,
            )
            if small_match is not None:
                sm_name, sample_n, sm_post, raw_matched_st = small_match
                if raw_matched_st is not None:
                    obs_n, obs_wins = int(raw_matched_st[0]), int(raw_matched_st[1])
                cal_source = f"CONSERVATIVE_BASELINE (n={sample_n}<{self.MIN_GENUINE_BUCKET_OBS}, tier={sm_name})"
            else:
                sample_n = 0
                sm_post = 0.50
                cal_source = "CONSERVATIVE_BASELINE"

            shrink_scale = 0.35 + 0.30 * (sample_n / float(self.MIN_GENUINE_BUCKET_OBS))
            if sample_n > 0 and sm_post < 0.50:
                shrink_scale *= max(0.20, sm_post / 0.50)

            if raw_dir_prob >= 0.50:
                cal_dir_prob = 0.50 + shrink_scale * (raw_dir_prob - 0.50)
                cap_no_inflate = min(raw_dir_prob, raw_input_side) if raw_input_side >= 0.50 else raw_dir_prob
                cal_dir_prob = min(cap_no_inflate, cal_dir_prob)
            else:
                cal_dir_prob = raw_dir_prob
            cal_conf = cal_dir_prob
            notes.append(
                f"Insufficient genuine observations (n={sample_n} < {self.MIN_GENUINE_BUCKET_OBS}): "
                "shrunk conservatively toward 50% empirical baseline with zero probability inflation."
            )

        dash_damp = self._inspect_dashboard(
            accuracy_dashboard,
            instrument=inst_u,
            track=track,
            regime=regime_u,
            horizon=hz_l,
            side=side_u,
            cutoff_dt=cutoff_dt,
            notes=notes,
        )
        if dash_damp < 1.0 and cal_conf > 0.50:
            cal_conf = 0.50 + dash_damp * (cal_conf - 0.50)
            if cal_dir_prob > 0.50:
                cal_dir_prob = 0.50 + dash_damp * (cal_dir_prob - 0.50)

        if side_u == "HOLD":
            cal_conf = min(cal_conf, 0.55)
            notes.append("Signal direction is HOLD; calibrated confidence capped conservatively.")

        if target_side == "BUY":
            cal_buy = round(_clip(cal_dir_prob, 0.01, 0.99), 4)
            cal_sell = round(1.0 - cal_buy, 4)
        else:
            cal_sell = round(_clip(cal_dir_prob, 0.01, 0.99), 4)
            cal_buy = round(1.0 - cal_sell, 4)

        cal_conf_r = round(_clip(cal_conf, 0.01, 0.99), 4)
        cal_conf_pct = int(round(cal_conf_r * 100.0))
        rel_factor = round(cal_conf_r / max(raw_dir_prob, 1e-6), 4)

        cal_drift = any("calibration ece" in n.lower() or "underperformance" in n.lower() for n in notes)
        cal_unc = round(_clip((1.0 / math.sqrt(max(0, obs_n) + 1.0)) + (0.18 if cal_drift else 0.0), 0.06, 1.0), 4)
        if obs_n > 0:
            w_lo, w_hi = calculate_wilson_confidence_interval(k=obs_wins, n=obs_n, confidence_level=0.95)
            obs_acc_pct: float | None = round((obs_wins / obs_n) * 100.0, 2)
            acc_ci: list[float] | None = [round(float(w_lo) * 100.0, 2), round(float(w_hi) * 100.0, 2)]
            ci_status = "AVAILABLE"
        else:
            obs_acc_pct = None
            acc_ci = None
            ci_status = "UNAVAILABLE_ZERO_GENUINE_OBSERVATIONS"

        return {
            "raw_model_buy_prob": round(p_buy_raw, 4),
            "raw_model_sell_prob": round(p_sell_raw, 4),
            "raw_model_confidence": round(raw_dir_prob, 4),
            "calibrated_buy_prob": cal_buy,
            "calibrated_sell_prob": cal_sell,
            "calibrated_confidence": cal_conf_r,
            "calibrated_confidence_pct": cal_conf_pct,
            "decision_confidence": cal_conf_r,
            "decision_confidence_pct": cal_conf_pct,
            "calibration_uncertainty": cal_unc,
            "observed_directional_accuracy_pct": obs_acc_pct,
            "accuracy_ci_95_pct": acc_ci,
            "observed_sample_n": int(obs_n),
            "observed_wins": int(obs_wins),
            "wilson_interval_status": ci_status,
            "wilson_interval_semantics": "OBSERVED_GENUINE_ACCURACY_95PCT_WILSON_CI_NOT_PROBABILITY_CI",
            "calibration_source": cal_source,
            "calibration_sample_n": int(sample_n),
            "calibration_reliable": bool(cal_reliable),
            "calibration_drift_detected": bool(cal_drift),
            "reliability_adjustment_factor": rel_factor,
            "notes": notes,
        }
