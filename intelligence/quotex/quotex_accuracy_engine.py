"""Quotex Accuracy Analytics & 90% Target Qualification Dashboard Engine.

Implements every Section 8 metric strictly from immutable Quotex predictions & outcomes:
- Overall directional accuracy (BUY and SELL ONLY; HOLD/NO_TRADE never counted as wins)
- Coverage %
- BUY accuracy & SELL accuracy reported independently
- Confidence calibration (ECE + Brier)
- Breakdowns by: Instrument, OTC classification, Timeframe, Market Regime, Horizon, Chronological Bucket
- Strict 90% Target Gate (`>= 1,000` resolved directional predictions & `>= 20%` coverage).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

import numpy as np

from learning.accuracy_evaluator import calculate_wilson_confidence_interval
from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator

QUOTEX_TARGET_ACCURACY_PCT = 90.0
QUOTEX_MIN_RESOLVED_DIRECTIONAL = 1000
QUOTEX_MIN_COVERAGE_PCT = 20.0


def _compute_ece(confs: list[float], corrs: list[float], n_bins: int = 8) -> float:
    if not confs:
        return 0.0
    c_arr = np.asarray(confs, dtype=float)
    y_arr = np.asarray(corrs, dtype=float)
    bins = np.linspace(0.5, 1.0, n_bins + 1)
    ece = 0.0
    n = float(len(c_arr))
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        mask = (c_arr >= lo) & (c_arr <= hi if i == n_bins - 1 else c_arr < hi)
        cnt = int(mask.sum())
        if cnt > 0:
            ece += (cnt / n) * abs(float(y_arr[mask].mean()) - float(c_arr[mask].mean()))
    return round(float(ece), 5)


class QuotexAccuracyEngine:
    """Computes genuine, non-cherry-picked accuracy metrics across Quotex outcomes."""

    def __init__(self, evaluator: QuotexOutcomeEvaluator) -> None:
        self.evaluator = evaluator

    @staticmethod
    def _group_stats(outcomes: list[dict[str, Any]], key_fn: Any) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for o in outcomes:
            buckets[str(key_fn(o))].append(o)

        res: dict[str, dict[str, Any]] = {}
        for k in sorted(buckets.keys()):
            rows = buckets[k]
            dir_rows = [r for r in rows if r.get("is_directional") and r.get("correct") is not None]
            buy_rows = [r for r in dir_rows if r.get("signal") == "BUY"]
            sell_rows = [r for r in dir_rows if r.get("signal") == "SELL"]
            hold_rows = [r for r in rows if r.get("signal") == "HOLD"]

            n_dir = len(dir_rows)
            n_corr = sum(1 for r in dir_rows if r.get("correct") is True)
            n_buy = len(buy_rows)
            n_buy_ok = sum(1 for r in buy_rows if r.get("correct") is True)
            n_sell = len(sell_rows)
            n_sell_ok = sum(1 for r in sell_rows if r.get("correct") is True)
            eff_n = round(
                sum(float(r.get("effective_independent_weight", 1.0) or 1.0) for r in dir_rows),
                2,
            )
            if n_dir > 0:
                gw_lo, gw_hi = calculate_wilson_confidence_interval(k=n_corr, n=n_dir, confidence_level=0.95)
                g_wilson: list[float] | None = [round(gw_lo * 100.0, 2), round(gw_hi * 100.0, 2)]
                g_brier: float | None = round(
                    float(
                        np.mean([
                            (float(r.get("buy_probability", 0.5)) - (1.0 if r.get("actual_direction") == "UP" else 0.0)) ** 2
                            for r in dir_rows
                        ])
                    ),
                    5,
                )
            else:
                g_wilson = None
                g_brier = None

            res[k] = {
                "resolved_total": len(rows),
                "resolved_directional": n_dir,
                "effective_independent_sample_size": eff_n,
                "hold_resolved": len(hold_rows),
                "correct_directional": n_corr,
                "directional_accuracy_pct": round(n_corr / n_dir * 100.0, 2) if n_dir > 0 else None,
                "wilson_ci_95_pct": g_wilson,
                "brier_score": g_brier,
                "net_expectancy_pct": None,
                "buy_count": n_buy,
                "buy_correct": n_buy_ok,
                "buy_accuracy_pct": round(n_buy_ok / n_buy * 100.0, 2) if n_buy > 0 else None,
                "sell_count": n_sell,
                "sell_correct": n_sell_ok,
                "sell_accuracy_pct": round(n_sell_ok / n_sell * 100.0, 2) if n_sell > 0 else None,
            }
        return res

    def compute_dashboard_metrics(
        self,
        *,
        symbol: str | None = None,
        genuine_only: bool = True,
    ) -> dict[str, Any]:
        """Compute Section 8 Quotex accuracy telemetry strictly from persisted ledgers (filtering genuine data by default)."""
        all_preds = self.evaluator.get_predictions(symbol=symbol)
        all_outcomes = self.evaluator.get_outcomes(symbol=symbol)

        allowed_gen = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")
        if genuine_only:
            preds = [
                p for p in all_preds
                if bool(p.get("is_genuine_market_data", False))
                and str(p.get("provenance_tier", "")) in allowed_gen
            ]
            outcomes = [
                o for o in all_outcomes
                if bool(o.get("is_genuine_outcome", False))
                and str(o.get("resolution_provenance_tier", "")) in allowed_gen
            ]
        else:
            preds = all_preds
            outcomes = all_outcomes

        excluded_non_genuine_preds = len(all_preds) - len(preds)
        excluded_non_genuine_outcomes = len(all_outcomes) - len(outcomes)

        out_by_pid = {o["prediction_id"]: o for o in outcomes if o.get("prediction_id")}
        total_preds = len(preds)
        buy_preds = sum(1 for p in preds if str(p.get("signal", "")).upper() == "BUY")
        sell_preds = sum(1 for p in preds if str(p.get("signal", "")).upper() == "SELL")
        hold_preds = sum(1 for p in preds if str(p.get("signal", "")).upper() == "HOLD")
        no_trade_preds = sum(1 for p in preds if str(p.get("signal", "")).upper() == "NO_TRADE")

        # Eligible opportunities exclude NO_TRADE caused by absent/stale data
        eligible_preds = buy_preds + sell_preds + hold_preds
        coverage_pct: float | None = round((buy_preds + sell_preds) / eligible_preds * 100.0, 2) if eligible_preds > 0 else None
        abstention_rate_pct: float | None = round(hold_preds / eligible_preds * 100.0, 2) if eligible_preds > 0 else None

        dir_outcomes = [o for o in outcomes if o.get("is_directional") and o.get("correct") is not None]
        buy_out = [o for o in dir_outcomes if o.get("signal") == "BUY"]
        sell_out = [o for o in dir_outcomes if o.get("signal") == "SELL"]

        n_dir = len(dir_outcomes)
        eff_n_dir = round(
            sum(float(o.get("effective_independent_weight", 1.0) or 1.0) for o in dir_outcomes),
            2,
        )
        n_dir_ok = sum(1 for o in dir_outcomes if o.get("correct") is True)
        n_buy_ok = sum(1 for o in buy_out if o.get("correct") is True)
        n_sell_ok = sum(1 for o in sell_out if o.get("correct") is True)

        dir_acc: float | None = round(n_dir_ok / n_dir * 100.0, 3) if n_dir > 0 else None
        buy_acc: float | None = round(n_buy_ok / len(buy_out) * 100.0, 3) if buy_out else None
        sell_acc: float | None = round(n_sell_ok / len(sell_out) * 100.0, 3) if sell_out else None

        confs = [max(float(o.get("buy_probability", 0.5)), float(o.get("sell_probability", 0.5))) for o in dir_outcomes]
        corrs = [1.0 if o.get("correct") else 0.0 for o in dir_outcomes]
        if n_dir > 0:
            w_lo, w_hi = calculate_wilson_confidence_interval(k=n_dir_ok, n=n_dir, confidence_level=0.95)
            wilson_ci: list[float] | None = [round(w_lo * 100.0, 2), round(w_hi * 100.0, 2)]
            wilson_status = "AVAILABLE"
            ece: float | None = _compute_ece(confs, corrs)
            sq_errs = []
            for o in dir_outcomes:
                p_buy = float(o.get("buy_probability", 0.5))
                y_up = 1.0 if o.get("actual_direction") == "UP" else 0.0
                sq_errs.append((p_buy - y_up) ** 2)
            brier: float | None = round(float(np.mean(sq_errs)), 5)
            raw_probs_dir = [
                max(float(o.get("raw_buy_probability", o.get("buy_probability", 0.5)) or 0.5), float(o.get("raw_sell_probability", o.get("sell_probability", 0.5)) or 0.5))
                for o in dir_outcomes
            ]
            mean_raw_prob: float | None = round(float(np.mean(raw_probs_dir)), 4)
            mean_cal_prob: float | None = round(float(np.mean(confs)), 4)
            cal_uncs_dir = [float(o.get("calibration_uncertainty", 1.0) or 1.0) for o in dir_outcomes]
            mean_cal_unc: float | None = round(float(np.mean(cal_uncs_dir)), 4)
        else:
            wilson_ci = None
            wilson_status = "UNAVAILABLE_ZERO_GENUINE_OBSERVATIONS"
            ece = None
            brier = None
            mean_raw_prob = None
            mean_cal_prob = None
            mean_cal_unc = None

        pending_cnt = sum(
            1 for p in preds
            if p.get("prediction_id") not in out_by_pid and str(p.get("signal", "")).upper() != "NO_TRADE"
        )

        # Calibration reliability bins
        cal_bins: list[dict[str, Any]] = []
        if dir_outcomes:
            edges = [(0.50, 0.55), (0.55, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 1.01)]
            for lo, hi in edges:
                sub = [o for o, c in zip(dir_outcomes, confs) if lo <= c < hi]
                if sub:
                    c_mean = sum(max(float(r["buy_probability"]), float(r["sell_probability"])) for r in sub) / len(sub)
                    emp_acc = sum(1 for r in sub if r["correct"]) / len(sub)
                    cal_bins.append({
                        "range": f"{int(lo*100)}-{int(min(100, hi*100))}%",
                        "count": len(sub),
                        "avg_confidence_pct": round(c_mean * 100.0, 1),
                        "empirical_accuracy_pct": round(emp_acc * 100.0, 1),
                    })

        # Qualification status (Section 8)
        failed_gates: list[str] = []
        if n_dir < QUOTEX_MIN_RESOLVED_DIRECTIONAL:
            failed_gates.append(
                f"Resolved directional count {n_dir} < {QUOTEX_MIN_RESOLVED_DIRECTIONAL} required"
            )
        if coverage_pct is None or coverage_pct < QUOTEX_MIN_COVERAGE_PCT:
            cov_disp = f"{coverage_pct:.1f}%" if coverage_pct is not None else "UNAVAILABLE"
            failed_gates.append(f"Directional coverage {cov_disp} < {QUOTEX_MIN_COVERAGE_PCT:.1f}% minimum")
        if dir_acc is None or dir_acc < QUOTEX_TARGET_ACCURACY_PCT:
            acc_disp = f"{dir_acc:.2f}%" if dir_acc is not None else "UNAVAILABLE"
            failed_gates.append(f"Directional accuracy {acc_disp} < {QUOTEX_TARGET_ACCURACY_PCT:.1f}% target")

        if n_dir == 0:
            qual_status = "UNVERIFIED_NO_RESOLVED_PREDICTIONS"
        elif n_dir < QUOTEX_MIN_RESOLVED_DIRECTIONAL:
            qual_status = "PRELIMINARY_INSUFFICIENT_SAMPLE"
        elif coverage_pct is None or coverage_pct < QUOTEX_MIN_COVERAGE_PCT:
            qual_status = "BELOW_COVERAGE_FLOOR"
        elif not failed_gates:
            qual_status = "TARGET_90_ACHIEVED"
        else:
            qual_status = "BELOW_90_TARGET"

        def _date_bucket(o: dict[str, Any]) -> str:
            ts = str(o.get("bar_timestamp_utc") or o.get("prediction_timestamp_utc") or "")
            return ts[:10] if len(ts) >= 10 else "UNKNOWN"

        ver_src_dir = [
            o for o in dir_outcomes
            if str(o.get("resolution_provenance_tier", "")) == "VERIFIED_SOURCE"
            and str(o.get("prediction_provenance_tier", "")) == "VERIFIED_SOURCE"
        ]
        user_att_dir = [
            o for o in dir_outcomes
            if o not in ver_src_dir
        ]

        return {
            "total_predictions": total_preds,
            "eligible_opportunities": eligible_preds,
            "resolved_predictions": len(outcomes),
            "resolved_directional_predictions": n_dir,
            "effective_independent_sample_size": eff_n_dir,
            "verified_source_resolved_directional": len(ver_src_dir),
            "user_attested_resolved_directional": len(user_att_dir),
            "verified_source_accuracy_pct": round(sum(1 for o in ver_src_dir if o.get("correct") is True) / len(ver_src_dir) * 100.0, 2) if ver_src_dir else None,
            "pending_predictions": pending_cnt,
            "buy_predictions": buy_preds,
            "sell_predictions": sell_preds,
            "hold_predictions": hold_preds,
            "no_trade_predictions": no_trade_preds,
            "resolved_buy_predictions": len(buy_out),
            "correct_buy_predictions": n_buy_ok,
            "buy_accuracy_pct": buy_acc,
            "resolved_sell_predictions": len(sell_out),
            "correct_sell_predictions": n_sell_ok,
            "sell_accuracy_pct": sell_acc,
            "correct_directional_predictions": n_dir_ok,
            "directional_accuracy_pct": dir_acc,
            "accuracy_status": "AVAILABLE" if n_dir > 0 else "UNAVAILABLE",
            "mean_raw_model_probability": mean_raw_prob,
            "mean_calibrated_probability": mean_cal_prob,
            "mean_calibration_uncertainty": mean_cal_unc,
            "directional_coverage_pct": coverage_pct,
            "abstention_rate_pct": abstention_rate_pct,
            "wilson_ci_95_pct": wilson_ci,
            "wilson_interval_status": wilson_status,
            "wilson_interval_semantics": "OBSERVED_GENUINE_ACCURACY_95PCT_WILSON_CI_NOT_PROBABILITY_CI",
            "calibration_ece": ece,
            "brier_score": brier,
            "net_expectancy_pct": None,
            "net_expectancy_applicable": False,
            "net_expectancy_status": "UNAVAILABLE",
            "net_expectancy_reason": "Unavailable: Quotex execution is quarantined and payout/cost assumptions are not verified.",
            "calibration_bins": cal_bins,
            "qualification_status": qual_status,
            "target_90_achieved": len(failed_gates) == 0,
            "failed_gates": failed_gates,
            "by_instrument": self._group_stats(outcomes, lambda o: o.get("instrument", "UNKNOWN")),
            "by_otc_classification": self._group_stats(outcomes, lambda o: o.get("otc_classification", "UNKNOWN")),
            "by_timeframe": self._group_stats(outcomes, lambda o: o.get("timeframe", "UNKNOWN")),
            "by_market_regime": self._group_stats(outcomes, lambda o: o.get("market_regime", "UNKNOWN")),
            "by_prediction_horizon": self._group_stats(outcomes, lambda o: o.get("prediction_horizon", "UNKNOWN")),
            "by_direction": self._group_stats(dir_outcomes, lambda o: o.get("signal", "UNKNOWN")),
            "by_model_version": self._group_stats(
                outcomes,
                lambda o: f"{o.get('model_source', 'UNKNOWN')}|{(o.get('component_versions') or {}).get('prediction_engine', 'UNKNOWN')}",
            ),
            "by_chronological_period": self._group_stats(outcomes, _date_bucket),
            "genuine_only_mode": genuine_only,
            "excluded_non_genuine_predictions": excluded_non_genuine_preds,
            "excluded_non_genuine_outcomes": excluded_non_genuine_outcomes,
            "recent_outcomes": list(reversed(outcomes[-100:])),
        }
