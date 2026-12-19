"""Intelligent Diagnostics & Outcome-Driven Engineering Advisor for Quotex.

Synthesizes ledger provenance, lifecycle bottlenecks, calibration drift,
BUY/SELL asymmetry, OTC vs Non-OTC error clusters, unreliable-market frequency,
and evolution gate failures into concrete, prioritized engineering actions.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import numpy as np

from intelligence.quotex.quotex_accuracy_engine import QuotexAccuracyEngine
from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider


class QuotexDiagnosticsEngine:
    """Computes actionable multi-dimensional weakness diagnostics strictly from real ledgers."""

    def __init__(
        self,
        provider: QuotexIntelligenceProvider | None = None,
        evaluator: QuotexOutcomeEvaluator | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        self.evaluator = evaluator or QuotexOutcomeEvaluator.for_provider(self.provider)
        self.accuracy_engine = QuotexAccuracyEngine(self.evaluator)

    def run_diagnostics(
        self,
        *,
        evolution_state: dict[str, Any] | None = None,
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """Analyze real Quotex data availability, prediction lifecycle, genuine outcomes & error clusters."""
        series_list = self.provider.importer.list_imported_series()
        genuine_series_cnt = 0
        fixture_series_cnt = 0
        max_genuine_bars = 0
        otc_genuine_bars = 0
        non_otc_genuine_bars = 0
        stale_series_cnt = 0
        gap_series_cnt = 0
        gap_events_total = 0
        feature_drift_scores: list[float] = []

        for meta in series_list:
            sym = str(meta.get("canonical_symbol", ""))
            tf = str(meta.get("timeframe", "5m"))
            if not sym:
                continue
            b = self.provider.get_candles_and_df(sym, timeframe=tf, allow_causal_resample=False, min_required_bars=1)
            q_rep = b.get("quality_report")
            bars_n = len(b["candles"])
            if q_rep is not None:
                if bool(getattr(q_rep, "is_stale", False)) or getattr(q_rep, "data_quality", "") == "STALE":
                    stale_series_cnt += 1
                g_cnt = int(getattr(q_rep, "gap_count", 0) or 0)
                if g_cnt > 0:
                    gap_series_cnt += 1
                    gap_events_total += g_cnt
            df_s = b.get("df")
            if df_s is not None and len(df_s) >= 60:
                try:
                    rets = df_s["close"].pct_change().dropna().to_numpy(dtype=float)
                    if len(rets) >= 40:
                        split_r = max(20, len(rets) - 20)
                        base_w = rets[:split_r]
                        rec_w = rets[split_r:]
                        b_std = max(float(np.std(base_w)), 1e-6)
                        r_std = float(np.std(rec_w))
                        mean_z = abs(float(np.mean(rec_w)) - float(np.mean(base_w))) / b_std
                        vol_r = abs(r_std / b_std - 1.0)
                        feature_drift_scores.append(round(float(min(5.0, 0.5 * mean_z + 0.5 * vol_r)), 4))
                except Exception:
                    pass
            if b.get("is_genuine_market_data"):
                genuine_series_cnt += 1
                max_genuine_bars = max(max_genuine_bars, bars_n)
                if b["profile"].analysis_track == "OTC":
                    otc_genuine_bars += bars_n
                else:
                    non_otc_genuine_bars += bars_n
            else:
                fixture_series_cnt += 1

        dash = self.accuracy_engine.compute_dashboard_metrics(symbol=symbol, genuine_only=True)
        priors = self.evaluator.compute_genuine_outcome_priors(persist_snapshot=False)
        lifecycle = self.evaluator.get_prediction_lifecycle(symbol=symbol, limit=200)
        lc_sum = lifecycle.get("summary", {})

        n_dir = int(dash.get("resolved_directional_predictions", 0) or 0)
        raw_buy_acc = dash.get("buy_accuracy_pct")
        raw_sell_acc = dash.get("sell_accuracy_pct")
        raw_dir_acc = dash.get("directional_accuracy_pct")
        raw_cov = dash.get("directional_coverage_pct")
        raw_ece = dash.get("calibration_ece")
        buy_acc = float(raw_buy_acc) if raw_buy_acc is not None else None
        sell_acc = float(raw_sell_acc) if raw_sell_acc is not None else None
        dir_acc = float(raw_dir_acc) if raw_dir_acc is not None else None
        cov_pct = float(raw_cov) if raw_cov is not None else None
        ece = float(raw_ece) if raw_ece is not None else None

        all_preds = self.evaluator.get_predictions(symbol=symbol, limit=300)
        unreliable_blocks = [
            p for p in all_preds
            if str(p.get("market_status", "")) in ("FROZEN_FEED", "SPIKE_DISTORTION", "DEAD_LIQUIDITY")
        ]

        findings: list[dict[str, str]] = []
        recommendations: list[str] = []

        # 1. Data & Provenance Diagnosis
        if genuine_series_cnt == 0:
            readiness = "NO_GENUINE_DATA"
            findings.append({
                "severity": "HIGH",
                "category": "DATA_PROVENANCE",
                "detail": (
                    f"No VERIFIED_SOURCE or USER_ATTESTED Quotex CSV/JSON files imported yet ({fixture_series_cnt} non-genuine/unverified/test-fixture series excluded)."
                ),
            })
            recommendations.append(
                "Import genuine exported Quotex CSV/JSON histories (>= 30 bars per symbol for structural prediction; >= 160 bars per OTC / NON_OTC track for ML/neural training)."
            )
        elif max_genuine_bars < 160:
            readiness = "COLLECTING_GENUINE_DATA"
            findings.append({
                "severity": "MEDIUM",
                "category": "DATA_DEPTH",
                "detail": (
                    f"Genuine series count={genuine_series_cnt} (OTC bars={otc_genuine_bars}, NON_OTC bars={non_otc_genuine_bars}), "
                    f"but longest series has {max_genuine_bars} bars (< 160 needed for purged 4-way evolution)."
                ),
            })
            recommendations.append(
                f"Import longer continuous Quotex CSV/JSON histories (>= {160 - max_genuine_bars} additional bars) before training research GBDT/neural ensembles."
            )
        else:
            readiness = "READY_FOR_RESEARCH_EVOLUTION" if n_dir < 1000 else ("TARGET_90_ACHIEVED" if dash.get("target_90_achieved") else "BELOW_90_TARGET_ITERATING")

        # 2. Lifecycle Bottleneck Diagnosis
        expired_wait = int(lc_sum.get("EXPIRED_AWAITING_BARS", 0))
        if expired_wait > 0:
            findings.append({
                "severity": "MEDIUM",
                "category": "LIFECYCLE",
                "detail": f"{expired_wait} historical predictions have passed expiry and are awaiting subsequent Quotex bars for resolution.",
            })
            recommendations.append(
                "Import newer subsequent Quotex candles covering expired prediction timestamps, then click 'Resolve Pending Outcomes'."
            )

        # 3. Unreliable Market Guard Telemetry
        if unreliable_blocks:
            findings.append({
                "severity": "INFO",
                "category": "RELIABILITY_GUARDS",
                "detail": f"{len(unreliable_blocks)} predictions safely failed-closed to NO_TRADE due to frozen feeds, dead liquidity, or outlier spikes.",
            })

        # 4. Directional Accuracy, Asymmetry & Calibration Diagnosis (strictly genuine resolved)
        if n_dir > 0:
            if (
                buy_acc is not None
                and sell_acc is not None
                and abs(buy_acc - sell_acc) >= 12.0
                and int(dash.get("resolved_buy_predictions", 0)) >= 5
                and int(dash.get("resolved_sell_predictions", 0)) >= 5
            ):
                weak_side = "BUY" if buy_acc < sell_acc else "SELL"
                findings.append({
                    "severity": "HIGH",
                    "category": "SIDE_ASYMMETRY",
                    "detail": f"Genuine BUY ({buy_acc:.1f}%) vs SELL ({sell_acc:.1f}%) divergence; {weak_side} side underperforming.",
                })
                recommendations.append(
                    f"Apply stricter VAL_SELECT directional threshold & outcome-driven shrinkage specifically for {weak_side} signals."
                )

            if ece is not None and ece > 0.12 and n_dir >= 15:
                findings.append({
                    "severity": "HIGH",
                    "category": "CALIBRATION",
                    "detail": f"Genuine Expected Calibration Error ECE={ece:.4f} exceeds 0.12 tolerance (confidence overstates empirical accuracy).",
                })
                recommendations.append(
                    "Enable isotonic probability recalibration strictly on newly resolved VAL_FIT partitions and shrink raw logits under HIGH_VOLATILITY/RANGING regimes."
                )

            by_otc = dash.get("by_otc_classification", {})
            if "OTC" in by_otc and "NON_OTC" in by_otc:
                otc_raw = by_otc["OTC"].get("directional_accuracy_pct")
                non_raw = by_otc["NON_OTC"].get("directional_accuracy_pct")
                if otc_raw is not None and non_raw is not None:
                    otc_a = float(otc_raw)
                    non_a = float(non_raw)
                    if abs(otc_a - non_a) >= 10.0:
                        weaker = "OTC" if otc_a < non_a else "NON_OTC"
                        findings.append({
                            "severity": "MEDIUM",
                            "category": "TRACK_DIVERGENCE",
                            "detail": f"OTC ({otc_a:.1f}%) vs NON_OTC ({non_a:.1f}%) accuracy gap; {weaker} track requires separate tuning.",
                        })

            if cov_pct is not None and cov_pct < 20.0:
                findings.append({
                    "severity": "MEDIUM",
                    "category": "COVERAGE_FLOOR",
                    "detail": f"Directional coverage {cov_pct:.1f}% falls below the 20.0% minimum coverage gate.",
                })
                recommendations.append("Reduce HOLD abstention overuse by improving MTF alignment features rather than rejecting 80%+ opportunities.")

        weak_clusters = priors.get("weak_error_clusters", [])
        for wc in weak_clusters[:4]:
            findings.append({
                "severity": "MEDIUM",
                "category": "ERROR_CLUSTER",
                "detail": f"Underperforming cluster {wc['cluster']}: {wc['empirical_win_rate']*100:.1f}% empirical win rate across n={wc['n']} resolved calls.",
            })
            recommendations.append(
                f"Raise conviction threshold or require multi-timeframe confirmation for {wc['cluster']} setups."
            )

        if evolution_state and isinstance(evolution_state, dict):
            best_c = evolution_state.get("best_candidate")
            if isinstance(best_c, dict) and best_c.get("holdout_accuracy_pct", 0.0) > 0:
                findings.append({
                    "severity": "INFO",
                    "category": "EVOLUTION_HOLDOUT",
                    "detail": (
                        f"Best isolated research candidate {best_c.get('unit_id')} achieved {best_c.get('holdout_accuracy_pct'):.2f}% "
                        f"on locked holdout ({best_c.get('resolved_directional', 0)} calls; promotion remains DISABLED)."
                    ),
                })

        mem_stats: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_market_memory import QuotexMarketMemoryEngine

            mem_stats = QuotexMarketMemoryEngine.for_provider(self.provider).get_memory_stats()
        except Exception:
            mem_stats = {}

        if not recommendations:
            recommendations.append(
                "Continue logging genuine Quotex predictions across multiple timeframes/horizons and resolving outcomes on subsequent closed bars."
            )

        readiness_report: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_dataset_readiness import QuotexDatasetReadinessEngine

            readiness_report = QuotexDatasetReadinessEngine(provider=self.provider).evaluate_readiness(persist=False)
        except Exception as exc:
            readiness_report = {"error": str(exc), "quarantined_total": 0}

        quar_total = int(readiness_report.get("quarantined_total", 0) or 0)
        # Early Intelligence Quality Monitoring (Stage 17 §4)
        pred_dist: dict[str, Any] = {"total": len(all_preds), "buy_share_pct": 0.0, "sell_share_pct": 0.0, "abstain_share_pct": 0.0, "shift_pp": 0.0, "shift_detected": False}
        if all_preds:
            tot_p = len(all_preds)
            b_cnt = sum(1 for p in all_preds if str(p.get("signal", "")).upper() == "BUY")
            s_cnt = sum(1 for p in all_preds if str(p.get("signal", "")).upper() == "SELL")
            a_cnt = sum(1 for p in all_preds if str(p.get("signal", "")).upper() in ("HOLD", "NO_TRADE"))
            pred_dist["buy_share_pct"] = round(100.0 * b_cnt / tot_p, 1)
            pred_dist["sell_share_pct"] = round(100.0 * s_cnt / tot_p, 1)
            pred_dist["abstain_share_pct"] = round(100.0 * a_cnt / tot_p, 1)
            if tot_p >= 12:
                half_p = tot_p // 2
                early_abs = sum(1 for p in all_preds[:half_p] if str(p.get("signal", "")).upper() in ("HOLD", "NO_TRADE")) / max(1, half_p)
                late_abs = sum(1 for p in all_preds[half_p:] if str(p.get("signal", "")).upper() in ("HOLD", "NO_TRADE")) / max(1, tot_p - half_p)
                shift_pp = abs(late_abs - early_abs) * 100.0
                pred_dist["shift_pp"] = round(shift_pp, 1)
                pred_dist["shift_detected"] = bool(shift_pp >= 25.0)

        ext_health: dict[str, Any] = {"outage_count": 0, "stale_providers": 0, "status": "UNAVAILABLE"}
        try:
            from intelligence.quotex.quotex_external_context import QuotexExternalContextEngine

            caps = QuotexExternalContextEngine().get_provider_capabilities_and_health()
            provs = list(caps.get("providers") or []) if isinstance(caps, dict) else []
            outages = sum(1 for pv in provs if isinstance(pv, dict) and str(pv.get("health_status", "")).upper() in ("ERROR", "OUTAGE", "DOWN", "RATE_LIMITED"))
            stale_p = sum(1 for pv in provs if isinstance(pv, dict) and str(pv.get("health_status", "")).upper() in ("STALE", "EXPIRED"))
            ext_health = {
                "status": "DEGRADED" if (outages > 0 or stale_p > 0) else ("OK" if provs else "UNAVAILABLE"),
                "provider_count": len(provs),
                "outage_count": outages,
                "stale_providers": stale_p,
            }
        except Exception as exc:
            ext_health = {"status": "ERROR", "error": str(exc), "outage_count": 0, "stale_providers": 0}

        degraded_experts: list[str] = []
        degraded_horizons: list[str] = []
        try:
            from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine
            from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence

            oi_eng = QuotexOutcomeIntelligence(evaluator=self.evaluator, provider=self.provider)
            oi_snap = oi_eng.analyze_outcomes(genuine_only=True, persist_snapshot=False)
            t_eng = QuotexAdaptiveTrustEngine(outcome_intel=oi_eng)
            for trk_k in ("OTC", "NON_OTC"):
                t_oi = (oi_snap.get("tracks") or {}).get(trk_k) or {}
                for h_k, h_v in (t_oi.get("by_horizon") or {}).items():
                    if isinstance(h_v, dict) and int(h_v.get("n_resolved", 0) or 0) >= 6:
                        h_acc = h_v.get("directional_accuracy_pct")
                        if h_acc is not None and float(h_acc) < 48.0:
                            degraded_horizons.append(f"{trk_k}:{h_k}({float(h_acc):.1f}%)")
                t_tr = t_eng.compute_track_trust(trk_k, persist=False, outcome_snapshot=oi_snap)
                for e_k, e_v in (t_tr.get("experts") or {}).items():
                    if isinstance(e_v, dict) and e_v.get("status") == "DEGRADED":
                        degraded_experts.append(f"{trk_k}:{e_k}")
        except Exception as exc:
            logger.warning("Diagnostics outcome/trust monitoring unavailable: %s", exc) if "logger" in globals() else None

        unhelpful_clusters_cnt = 0
        max_unsup_drift = 0.0
        try:
            from intelligence.quotex.quotex_unsupervised import QuotexUnsupervisedEngine

            us = QuotexUnsupervisedEngine(provider=self.provider).get_discovery_summary()
            for trk_k in ("OTC", "NON_OTC"):
                u_t = (us.get("tracks") or {}).get(trk_k) or {}
                unhelpful_clusters_cnt += int(u_t.get("retired_cluster_count", 0) or 0)
                max_unsup_drift = max(max_unsup_drift, float(u_t.get("structural_drift_score", 0.0) or 0.0))
        except Exception:
            pass

        min_rl_stab: float | None = None
        try:
            from intelligence.quotex.quotex_rl_agent import QuotexRLResearchEngine

            rs = QuotexRLResearchEngine().get_rl_status()
            stabs = [
                float((rs.get("tracks") or {}).get(trk_k, {}).get("policy_stability_score"))
                for trk_k in ("OTC", "NON_OTC")
                if isinstance((rs.get("tracks") or {}).get(trk_k), dict)
                and (rs.get("tracks") or {}).get(trk_k, {}).get("policy_stability_score") is not None
            ]
            min_rl_stab = min(stabs) if stabs else None
        except Exception:
            pass

        res_delay_s = 0.0
        res_mem_free_mb: float | None = None
        try:
            from intelligence.quotex.quotex_resource_manager import QuotexResourceManager
            import json as _json

            rm_tel = QuotexResourceManager().get_resource_telemetry()
            hw = rm_tel.get("hardware") if isinstance(rm_tel.get("hardware"), dict) else {}
            if hw.get("available_ram_mb") is not None:
                res_mem_free_mb = float(hw["available_ram_mb"])
            cp_p = QuotexResourceManager().research_root / "evolution" / "quotex_lifecycle_checkpoint.json"
            if cp_p.exists():
                cp_d = _json.loads(cp_p.read_text(encoding="utf-8"))
                res_delay_s = float(cp_d.get("last_duration_s", 0.0) or 0.0)
        except Exception:
            pass

        max_feat_drift = max(feature_drift_scores) if feature_drift_scores else 0.0
        feat_drift_detected = max_feat_drift >= 1.25
        cal_det = bool(ece is not None and ece > 0.12 and n_dir >= 15)
        data_defect_flags: list[str] = []
        market_shift_flags: list[str] = []
        if stale_series_cnt > 0:
            data_defect_flags.append(f"stale_series={stale_series_cnt}")
        if gap_series_cnt > 0:
            data_defect_flags.append(f"timestamp_gaps={gap_events_total}_across_{gap_series_cnt}_series")
        if quar_total > 0:
            data_defect_flags.append(f"quarantined_candles={quar_total}")
        if int(ext_health.get("outage_count", 0) or 0) > 0:
            data_defect_flags.append(f"external_provider_outages={ext_health['outage_count']}")
        if expired_wait > 0:
            data_defect_flags.append(f"expired_awaiting_bars={expired_wait}")
        if feat_drift_detected:
            market_shift_flags.append(f"feature_drift={max_feat_drift:.2f}")
        if max_unsup_drift >= 0.45:
            market_shift_flags.append(f"unsupervised_regime_drift={max_unsup_drift:.2f}")
        if pred_dist["shift_detected"]:
            market_shift_flags.append(f"prediction_distribution_shift={pred_dist['shift_pp']:.1f}pp")
        if cal_det:
            market_shift_flags.append(f"calibration_ece={ece:.4f}")
        if degraded_experts:
            market_shift_flags.append(f"degraded_experts={len(degraded_experts)}")
        if degraded_horizons:
            market_shift_flags.append(f"degraded_horizons={len(degraded_horizons)}")
        if min_rl_stab is not None and min_rl_stab < 0.60:
            market_shift_flags.append(f"rl_instability={min_rl_stab:.2f}")

        if data_defect_flags and market_shift_flags:
            det_class = "MIXED_DATA_DEFECT_AND_MARKET_SHIFT"
        elif data_defect_flags:
            det_class = "DATA_DEFECT_OR_OUTAGE"
        elif market_shift_flags:
            det_class = "MARKET_SHIFT_OR_MODEL_DRIFT"
        else:
            det_class = "HEALTHY"

        conservative_abstain_rec = bool(
            stale_series_cnt > 0
            or cal_det
            or len(degraded_experts) >= 2
            or max_unsup_drift >= 0.65
            or (min_rl_stab is not None and min_rl_stab < 0.50)
        )
        monitoring = {
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "deterioration_classification": det_class,
            "conservative_abstention_recommended": conservative_abstain_rec,
            "data_defect_flags": data_defect_flags,
            "market_shift_flags": market_shift_flags,
            "stale_series_count": stale_series_cnt,
            "gap_series_count": gap_series_cnt,
            "gap_events_total": gap_events_total,
            "quarantined_candles_total": quar_total,
            "external_provider_health": ext_health,
            "feature_distribution_drift_score": round(max_feat_drift, 4),
            "feature_drift_detected": feat_drift_detected,
            "unsupervised_drift_score": round(max_unsup_drift, 4),
            "retired_cluster_count": unhelpful_clusters_cnt,
            "prediction_distribution": pred_dist,
            "calibration_deterioration": cal_det,
            "degraded_horizons": degraded_horizons,
            "degraded_experts": degraded_experts,
            "rl_min_stability_score": round(min_rl_stab, 4) if min_rl_stab is not None else None,
            "expired_awaiting_bars": expired_wait,
            "lifecycle_last_duration_s": round(res_delay_s, 3),
            "available_ram_mb": round(res_mem_free_mb, 1) if res_mem_free_mb is not None else None,
            "slow_processing_detected": bool(res_delay_s > 45.0),
        }

        return {
            "readiness_tier": readiness,
            "genuine_series_count": genuine_series_cnt,
            "dataset_readiness": readiness_report,
            "quarantined_total": quar_total,
            "excluded_fixture_series_count": fixture_series_cnt,
            "otc_genuine_bars": otc_genuine_bars,
            "non_otc_genuine_bars": non_otc_genuine_bars,
            "resolved_directional_genuine": n_dir,
            "directional_accuracy_pct": dir_acc,
            "directional_coverage_pct": cov_pct,
            "calibration_ece": ece,
            "lifecycle_summary": lc_sum,
            "unreliable_blocks_count": len(unreliable_blocks),
            "weak_error_clusters": weak_clusters,
            "market_memory_stats": mem_stats,
            "intelligence_monitoring": monitoring,
            "findings": findings,
            "prioritized_recommendations": recommendations,
        }
