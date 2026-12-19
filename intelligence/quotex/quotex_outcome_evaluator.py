"""Immutable Quotex Prediction & Outcome Resolution Engine.

Directive Section 8 Enforcement:
- Maintains append-only immutable ledgers:
    `quotex_predictions.jsonl` (every prediction)
    `quotex_outcomes.jsonl` (every verified outcome resolution)
- NEVER deletes failed predictions and NEVER alters prediction outcomes.
- Resolves Quotex predictions STRICTLY from subsequent closed Quotex candles of
  the SAME canonical symbol at or after `expected_expiry_utc`.
- NEVER resolves Quotex outcomes using external Forex or Crypto price feeds.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
import json
import logging
import math
import os
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any

logger = logging.getLogger("quotex_outcome_evaluator")

from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_quotex_import_dir,
    resolve_storage_path,
)
from market_data.providers.quotex.importer import _TIMEFRAME_SECONDS
from intelligence.quotex.quotex_provider import QuotexIntelligenceProvider

if TYPE_CHECKING:
    from intelligence.quotex.quotex_prediction import QuotexPredictionOutput


class QuotexOutcomeEvaluator:
    """Append-only Quotex prediction recording and strictly Quotex-bar outcome resolution."""

    def __init__(self, ledger_dir: Path | str | None = None) -> None:
        self.ledger_dir = resolve_storage_path(
            ledger_dir,
            repo_default_path=PROD_DATA_DIR / "universe" / "quotex",
            priority_env_file_vars=("JARVIS_QUOTEX_IMPORT_DIR",),
            env_dir_resolver=get_quotex_import_dir,
        )
        assert_isolated_storage_write(self.ledger_dir)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.predictions_path = self.ledger_dir / "quotex_predictions.jsonl"
        self.outcomes_path = self.ledger_dir / "quotex_outcomes.jsonl"
        self.priors_path = self.ledger_dir / "quotex_outcome_priors.json"
        self._lock = threading.RLock()

    @classmethod
    def for_provider(cls, provider: QuotexIntelligenceProvider) -> QuotexOutcomeEvaluator:
        return cls(ledger_dir=provider.importer.storage_dir)

    def _read_jsonl(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        rows: list[dict[str, Any]] = []
        corrupt_lines = 0
        with self._lock:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except json.JSONDecodeError:
                    corrupt_lines += 1
                    continue
        if corrupt_lines > 0:
            logger.warning("QuotexOutcomeEvaluator skipped %d malformed JSONL line(s) in %s", corrupt_lines, path.name)
        return rows

    def record_prediction(self, pred: Any) -> dict[str, Any]:
        """Append prediction immutably to quotex_predictions.jsonl without duplicating identical calls."""
        assert_isolated_storage_write(self.predictions_path)
        payload = pred.to_dict() if hasattr(pred, "to_dict") else dict(pred)
        dedup_sig = (
            str(payload.get("instrument") or payload.get("canonical_symbol") or "").upper(),
            str(payload.get("otc_classification") or "").upper(),
            str(payload.get("timeframe") or "").lower(),
            str(payload.get("prediction_horizon") or "").lower(),
            str(payload.get("bar_timestamp_utc") or ""),
            str(payload.get("signal") or "").upper(),
            str(payload.get("model_source") or ""),
            str(payload.get("provenance_tier") or "UNKNOWN_PROVENANCE").upper(),
            str(payload.get("feature_schema_version") or ""),
        )
        with self._lock:
            existing_rows = self._read_jsonl(self.predictions_path)
            for row in existing_rows:
                if row.get("prediction_id") == payload.get("prediction_id"):
                    return {**row, "duplicate_prevented": True}
                row_sig = (
                    str(row.get("instrument") or row.get("canonical_symbol") or "").upper(),
                    str(row.get("otc_classification") or "").upper(),
                    str(row.get("timeframe") or "").lower(),
                    str(row.get("prediction_horizon") or "").lower(),
                    str(row.get("bar_timestamp_utc") or ""),
                    str(row.get("signal") or "").upper(),
                    str(row.get("model_source") or ""),
                    str(row.get("provenance_tier") or "UNKNOWN_PROVENANCE").upper(),
                    str(row.get("feature_schema_version") or ""),
                )
                if dedup_sig[4] and row_sig == dedup_sig:
                    return {**row, "duplicate_prevented": True}
            self.ledger_dir.mkdir(parents=True, exist_ok=True)
            with self.predictions_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        return payload

    def get_predictions(self, symbol: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        rows = self._read_jsonl(self.predictions_path)
        if symbol:
            sym_u = symbol.strip().upper()
            canon = sym_u if sym_u.startswith("QUOTEX:") else f"QUOTEX:{sym_u}"
            rows = [r for r in rows if r.get("instrument") == canon or r.get("canonical_symbol") == canon]
        if limit is not None and limit > 0:
            return rows[-limit:]
        return rows

    def get_outcomes(self, symbol: str | None = None) -> list[dict[str, Any]]:
        rows = self._read_jsonl(self.outcomes_path)
        if symbol:
            sym_u = symbol.strip().upper()
            canon = sym_u if sym_u.startswith("QUOTEX:") else f"QUOTEX:{sym_u}"
            rows = [r for r in rows if r.get("instrument") == canon]
        return rows

    def resolve_pending_outcomes(
        self,
        provider: QuotexIntelligenceProvider,
        *,
        symbol: str | None = None,
        refresh_intelligence: bool = True,
    ) -> dict[str, Any]:
        """Resolve unresolved predictions STRICTLY from subsequent matching Quotex candles."""
        assert_isolated_storage_write(self.outcomes_path)
        preds = self.get_predictions(symbol=symbol)
        existing_outcomes = self.get_outcomes()
        resolved_ids = {o["prediction_id"] for o in existing_outcomes if o.get("prediction_id")}

        newly_resolved: list[dict[str, Any]] = []
        still_pending = 0
        skipped_no_trade = 0
        rejected_invalid_or_stale = 0
        memory_recorded_count = 0
        memory_errors: list[str] = []

        # Cache per (symbol, timeframe) sorted candle tuples
        candle_cache: dict[tuple[str, str], dict[str, Any]] = {}

        def _get_series(sym: str, tf: str) -> dict[str, Any]:
            key = (sym, tf)
            if key not in candle_cache:
                # Fetch direct or causally resampled bars exclusively from Quotex provider
                bundle = provider.get_candles_and_df(sym, timeframe=tf, allow_causal_resample=True, min_required_bars=1)
                prof_b = bundle.get("profile")
                candle_cache[key] = {
                    "candles": list(bundle["candles"]),
                    "otc_classification": getattr(getattr(prof_b, "otc_classification", None), "value", "UNKNOWN"),
                    "provenance_tier": bundle.get("provenance_tier", "UNKNOWN_PROVENANCE"),
                    "is_genuine_market_data": bool(bundle.get("is_genuine_market_data", False)),
                }
            return candle_cache[key]

        overlap_windows: dict[tuple[str, str], list[tuple[datetime, datetime]]] = defaultdict(list)
        for ex_o in existing_outcomes:
            o_inst = str(ex_o.get("instrument", "")).upper()
            o_hz = str(ex_o.get("prediction_horizon", "")).lower()
            try:
                st_e = datetime.fromisoformat(str(ex_o.get("bar_timestamp_utc", "")).replace("Z", "+00:00")).astimezone(UTC)
                en_e = datetime.fromisoformat(str(ex_o.get("expected_expiry_utc", "")).replace("Z", "+00:00")).astimezone(UTC)
                overlap_windows[(o_inst, o_hz)].append((st_e, en_e))
            except ValueError:
                continue

        for p in preds:
            pid = p.get("prediction_id", "")
            if not pid or pid in resolved_ids:
                continue

            sig = str(p.get("signal", "NO_TRADE")).upper()
            if sig == "NO_TRADE":
                skipped_no_trade += 1
                continue

            inst = str(p.get("instrument") or p.get("canonical_symbol") or "")
            tf = str(p.get("timeframe", "5m")).lower()
            entry_px = float(p.get("entry_price", 0.0) or 0.0)
            bar_ts_str = str(p.get("bar_timestamp_utc") or p.get("prediction_timestamp_utc") or "")
            exp_str = str(p.get("expected_expiry_utc") or "")
            if not inst or not math.isfinite(entry_px) or entry_px <= 0.0 or not bar_ts_str or not exp_str:
                still_pending += 1
                continue

            try:
                bar_dt = datetime.fromisoformat(bar_ts_str.replace("Z", "+00:00")).astimezone(UTC)
                exp_dt = datetime.fromisoformat(exp_str.replace("Z", "+00:00")).astimezone(UTC)
            except ValueError:
                still_pending += 1
                continue

            series_info = _get_series(inst, tf)
            bars = series_info["candles"]
            res_otc = str(series_info.get("otc_classification", "UNKNOWN")).upper()
            pred_otc = str(p.get("otc_classification", "UNKNOWN")).upper()
            if pred_otc in ("OTC", "NON_OTC") and res_otc in ("OTC", "NON_OTC") and pred_otc != res_otc:
                rejected_invalid_or_stale += 1
                still_pending += 1
                continue

            res_prov_tier = str(series_info["provenance_tier"])
            res_is_genuine = bool(series_info["is_genuine_market_data"])
            pred_prov_tier = str(p.get("provenance_tier") or res_prov_tier)
            pred_is_genuine = bool(p.get("is_genuine_market_data", False)) if "is_genuine_market_data" in p else res_is_genuine
            allowed_gen_tiers = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")
            is_genuine_outcome = (
                res_is_genuine
                and pred_is_genuine
                and res_prov_tier in allowed_gen_tiers
                and pred_prov_tier in allowed_gen_tiers
            )
            is_independently_verified = (
                res_prov_tier == "VERIFIED_SOURCE"
                and pred_prov_tier == "VERIFIED_SOURCE"
            )
            tf_sec = _TIMEFRAME_SECONDS.get(tf, 300)
            hz_sec = max(tf_sec, int(p.get("horizon_bars", 1) or 1) * tf_sec)
            tf_delta = timedelta(seconds=tf_sec)
            max_lag = timedelta(seconds=max(tf_sec * 2, hz_sec + tf_sec))

            # Find earliest VALID closed candle strictly AFTER entry bar whose close >= exp_dt within max lag
            match_bar = None
            rejected_here = False
            for c in bars:
                if str(c.symbol).strip().upper() != inst:
                    continue
                c_open = c.timestamp_utc.astimezone(UTC)
                c_close = c_open + tf_delta
                if c_open > bar_dt and c_close >= exp_dt:
                    ok_bar, _ = c.verify_ohlc_invariants()
                    if (not ok_bar) or getattr(c.data_status, "value", "") == "INVALID":
                        rejected_here = True
                        continue
                    if (c_open - exp_dt) > max_lag:
                        # Massive data gap after expiry: do not silently falsify resolution with hours-late candle
                        rejected_here = True
                        break
                    match_bar = c
                    break

            if match_bar is None:
                still_pending += 1
                if rejected_here:
                    rejected_invalid_or_stale += 1
                continue

            exit_px = float(match_bar.close)
            if not math.isfinite(exit_px) or exit_px <= 0.0:
                still_pending += 1
                rejected_invalid_or_stale += 1
                continue
            ret_pct = (exit_px - entry_px) / entry_px * 100.0
            actual_dir = "UP" if exit_px > entry_px else ("DOWN" if exit_px < entry_px else "FLAT")

            is_directional = sig in ("BUY", "SELL")
            if sig == "BUY":
                correct: bool | None = exit_px > entry_px
            elif sig == "SELL":
                correct = exit_px < entry_px
            else:
                correct = None  # HOLD is tracked separately and NEVER counted as a correct directional call

            agg_summary = p.get("multi_expert_summary") if isinstance(p.get("multi_expert_summary"), dict) else {}
            experts_raw = agg_summary.get("experts") if isinstance(agg_summary.get("experts"), dict) else {}
            expert_votes: dict[str, dict[str, Any]] = {}
            for exp_name, exp_data in experts_raw.items():
                if not isinstance(exp_data, dict):
                    continue
                expert_votes[str(exp_name)] = {
                    "active": bool(exp_data.get("active", False)),
                    "p_up": round(float(exp_data.get("p_up", 0.5) or 0.5), 4),
                    "confidence": round(float(exp_data.get("confidence", 0.0) or 0.0), 4),
                    "direction": int(exp_data.get("direction", 0) or 0),
                    "effective_weight": round(float(exp_data.get("effective_weight", 0.0) or 0.0), 4),
                }

            unified_snap = p.get("unified_intelligence") if isinstance(p.get("unified_intelligence"), dict) else {}
            unsup_snap = unified_snap.get("unsupervised") if isinstance(unified_snap.get("unsupervised"), dict) else {}
            rl_snap = unified_snap.get("rl") if isinstance(unified_snap.get("rl"), dict) else {}
            pat_snap = p.get("market_patterns") if isinstance(p.get("market_patterns"), dict) else {}
            raw_cluster_id = unsup_snap.get("gmm_cluster_id")
            if raw_cluster_id is None:
                raw_cluster_id = unsup_snap.get("cluster_id")

            hz_lbl = str(p.get("prediction_horizon", "")).lower()
            ov_key = (inst, hz_lbl)
            ov_list = overlap_windows[ov_key]
            overlap_cnt = 1 + sum(1 for (ws, we) in ov_list if not (exp_dt <= ws or bar_dt >= we))
            ov_list.append((bar_dt, exp_dt))
            eff_indep_weight = round(1.0 / math.sqrt(max(1, overlap_cnt)), 4)

            p_struct_snap = p.get("structure_snapshot") if isinstance(p.get("structure_snapshot"), dict) else {}
            p_ext_ctx = p.get("external_context") if isinstance(p.get("external_context"), dict) else {}
            p_ext_ev = p_ext_ctx.get("economic_events") if isinstance(p_ext_ctx.get("economic_events"), dict) else {}
            p_adv_ctx = p.get("advisory_context") if isinstance(p.get("advisory_context"), dict) else {}
            p_cal_info = p.get("calibration_info") if isinstance(p.get("calibration_info"), dict) else {}
            p_fusion = p.get("fusion_intelligence") if isinstance(p.get("fusion_intelligence"), dict) else {}
            out_rec = {
                "outcome_id": f"qx_out_{pid.replace('qx_pred_', '')}",
                "prediction_id": pid,
                "linked_prediction_id": pid,
                "instrument": inst,
                "otc_classification": p.get("otc_classification", "UNKNOWN"),
                "timeframe": tf,
                "prediction_horizon": p.get("prediction_horizon", ""),
                "horizon_bars": int(p.get("horizon_bars", 0) or 0),
                "market_regime": p.get("market_regime", "UNKNOWN"),
                "regime_transition_state": p_struct_snap.get("regime_transition_state", "STABLE_REGIME"),
                "volatility_condition": str(p.get("volatility_transition") or p_struct_snap.get("volatility_transition") or "STABLE_VOLATILITY").upper(),
                "session_window": str(p_adv_ctx.get("session_window") or p_struct_snap.get("session_window") or "UNKNOWN").upper(),
                "candle_vs_external_agreement": str(p_ext_ctx.get("candle_vs_external_agreement") or p_adv_ctx.get("external_context_agreement") or "UNAVAILABLE"),
                "macro_event_risk": round(float(p_ext_ev.get("event_risk_score", 0.0) or 0.0), 4),
                "external_context_uncertainty": round(float(p_ext_ctx.get("context_uncertainty", 0.0) or 0.0), 4),
                "volatility_context": str(p_ext_ctx.get("volatility_context") or "UNKNOWN"),
                "expert_disagreement": round(float(agg_summary.get("expert_disagreement", 0.0) or 0.0), 4),
                "calibration_reliable": bool(p_cal_info.get("calibration_reliable", False)),
                "calibration_uncertainty": round(float(p.get("calibration_uncertainty", p_cal_info.get("calibration_uncertainty", 1.0)) or 1.0), 4),
                "raw_buy_probability": round(float(p.get("raw_buy_probability", p_cal_info.get("raw_model_buy_prob", p.get("buy_probability", 0.0))) or 0.0), 4),
                "raw_sell_probability": round(float(p.get("raw_sell_probability", p_cal_info.get("raw_model_sell_prob", p.get("sell_probability", 0.0))) or 0.0), 4),
                "fusion_decision_category": str(p_fusion.get("decision_category") or ""),
                "component_versions": dict(p.get("component_versions") or {}),
                "candidate_policy_version": str((p.get("component_versions") or {}).get("candidate_policy_version", "")),
                "calibration_version": str((p.get("component_versions") or {}).get("calibration_version", "")),
                "resolution_status": "RESOLVED_VALID",
                "prediction_timestamp_utc": p.get("prediction_timestamp_utc", ""),
                "bar_timestamp_utc": bar_ts_str,
                "expected_expiry_utc": exp_str,
                "resolved_bar_timestamp_utc": match_bar.timestamp_utc.isoformat(),
                "resolved_at_utc": datetime.now(UTC).isoformat(),
                "resolution_lag_seconds": round(max(0.0, (match_bar.timestamp_utc.astimezone(UTC) + tf_delta - exp_dt).total_seconds()), 1),
                "overlap_cluster_count": overlap_cnt,
                "effective_independent_weight": eff_indep_weight,
                "validity_status": "VALID_GENUINE" if is_genuine_outcome else "VALID_NON_GENUINE_EXCLUDED",
                "resolution_evidence": {
                    "resolution_bar_utc": match_bar.timestamp_utc.isoformat(),
                    "source_provider": match_bar.source_provider,
                    "ohlc_invariants_ok": True,
                    "otc_track_matched": True,
                },
                "signal": sig,
                "is_directional": is_directional,
                "multi_expert_lean": str(agg_summary.get("signal_lean", "")),
                "multi_expert_p_up": round(float(agg_summary.get("p_up", p.get("buy_probability", 0.5)) or 0.5), 4),
                "entry_price": round(entry_px, 6),
                "exit_price": round(exit_px, 6),
                "return_pct": round(ret_pct, 5),
                "actual_direction": actual_dir,
                "correct": correct,
                "buy_probability": float(p.get("buy_probability", 0.0) or 0.0),
                "sell_probability": float(p.get("sell_probability", 0.0) or 0.0),
                "confidence": float(p.get("confidence", 0.0) or 0.0),
                "aleatoric_uncertainty": float(p.get("aleatoric_uncertainty", 0.5) or 0.5),
                "epistemic_uncertainty": float(p.get("epistemic_uncertainty", 0.5) or 0.5),
                "resolution_source": f"QUOTEX_{match_bar.source_provider.upper()}",
                "prediction_provenance_tier": pred_prov_tier,
                "resolution_provenance_tier": res_prov_tier,
                "authenticity_tier": res_prov_tier,
                "is_independently_verified_outcome": is_independently_verified,
                "is_genuine_outcome": is_genuine_outcome,
                "model_source": p.get("model_source", ""),
                "feature_schema_version": p.get("feature_schema_version", ""),
                "expert_votes": expert_votes,
                "dominant_pattern_ids": list(p.get("dominant_pattern_ids") or pat_snap.get("dominant_pattern_ids") or [])[:6],
                "pattern_bias": round(float(pat_snap.get("net_pattern_bias", 0.0) or 0.0), 4),
                "unsupervised_cluster_id": int(raw_cluster_id) if raw_cluster_id is not None and not isinstance(raw_cluster_id, bool) else None,
                "unsupervised_utility_verified": bool(unsup_snap.get("cluster_predictive_utility_verified", False)),
                "unsupervised_is_unknown": bool(unsup_snap.get("is_unknown_market_condition", False)),
                "rl_recommended_action": rl_snap.get("recommended_action"),
                "rl_should_abstain": bool(rl_snap.get("should_abstain", False)),
                "rl_recommended_horizon": rl_snap.get("recommended_horizon"),
                "unified_dominant_paradigm": unified_snap.get("dominant_paradigm"),
            }
            with self._lock:
                with self.outcomes_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(out_rec, ensure_ascii=False) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            # Feed resolved observation into separated OTC/NON_OTC historical market memory causally
            try:
                mem_vec = p.get("market_memory_vector")
                if isinstance(mem_vec, list) and len(mem_vec) == 14:
                    from intelligence.quotex.quotex_market_memory import QuotexMarketMemoryEngine

                    mem_eng = QuotexMarketMemoryEngine.for_provider(provider)
                    out_dir_int = 1 if exit_px > entry_px else (-1 if exit_px < entry_px else 0)
                    closed_resolve_utc = (match_bar.timestamp_utc.astimezone(UTC) + tf_delta).isoformat()
                    p_struct = p.get("structure_snapshot") if isinstance(p.get("structure_snapshot"), dict) else {}
                    mem_eng.record_resolved_observation(
                        memory_id=f"qx_mem_{pid.replace('qx_pred_', '')}",
                        instrument=inst,
                        otc_classification=str(p.get("otc_classification", "NON_OTC")),
                        timeframe=tf,
                        horizon=str(p.get("prediction_horizon", "")),
                        regime=str(p.get("market_regime", "UNKNOWN")),
                        bar_timestamp_utc=bar_ts_str,
                        resolved_at_utc=closed_resolve_utc,
                        entry_price=entry_px,
                        exit_price=exit_px,
                        forward_return_pct=ret_pct,
                        outcome_direction=out_dir_int,
                        state_vector=[float(v) for v in mem_vec],
                        dominant_pattern_ids=list(p.get("dominant_pattern_ids") or []),
                        is_genuine_market_data=is_genuine_outcome,
                        provenance_tier=res_prov_tier,
                        regime_transition_state=str(p_struct.get("regime_transition_state", "")),
                        expert_votes=expert_votes,
                    )
                    memory_recorded_count += 1
            except Exception as exc:
                memory_errors.append(f"{pid}: {type(exc).__name__}: {exc}")
            resolved_ids.add(pid)
            newly_resolved.append(out_rec)

        refreshed_subsystems: list[str] = []
        refresh_errors: list[str] = []
        if refresh_intelligence and newly_resolved:
            try:
                from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine
                from intelligence.quotex.quotex_dataset_readiness import QuotexDatasetReadinessEngine
                from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence

                self.compute_genuine_outcome_priors(persist_snapshot=True)
                refreshed_subsystems.append("outcome_priors")
                oi = QuotexOutcomeIntelligence(evaluator=self, provider=provider)
                oi.analyze_outcomes(genuine_only=True, persist_snapshot=True)
                refreshed_subsystems.append("outcome_intelligence")
                QuotexAdaptiveTrustEngine(outcome_intel=oi).refresh_all_tracks()
                refreshed_subsystems.append("adaptive_trust")
                QuotexDatasetReadinessEngine(provider=provider, evaluator=self).evaluate_readiness(persist=True)
                refreshed_subsystems.append("dataset_readiness")
            except Exception as exc:
                refresh_errors.append(f"{type(exc).__name__}: {exc}")

        return {
            "total_predictions_inspected": len(preds),
            "newly_resolved": len(newly_resolved),
            "total_resolved": len(resolved_ids),
            "still_pending": still_pending,
            "skipped_no_trade": skipped_no_trade,
            "rejected_invalid_or_stale": rejected_invalid_or_stale,
            "memory_recorded_count": memory_recorded_count,
            "memory_errors": memory_errors[-10:],
            "intelligence_refreshed": bool(refresh_intelligence and newly_resolved and not refresh_errors),
            "refreshed_subsystems": refreshed_subsystems,
            "refresh_errors": refresh_errors,
            "outcomes": newly_resolved,
        }

    def get_prediction_lifecycle(
        self,
        *,
        symbol: str | None = None,
        limit: int = 100,
        reference_now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Compute immutable lifecycle state per prediction without mutating append-only ledgers."""
        now_dt = (reference_now_utc or datetime.now(UTC)).astimezone(UTC)
        preds = self.get_predictions(symbol=symbol)
        outcomes = self.get_outcomes(symbol=symbol)
        out_by_pid = {o["prediction_id"]: o for o in outcomes if o.get("prediction_id")}

        counts = {
            "RESOLVED_WIN": 0,
            "RESOLVED_LOSS": 0,
            "RESOLVED_HOLD": 0,
            "NO_TRADE_GUARDED": 0,
            "EXPIRED_AWAITING_BARS": 0,
            "PENDING_ACTIVE": 0,
        }
        enriched: list[dict[str, Any]] = []
        for p in preds:
            pid = str(p.get("prediction_id", ""))
            sig = str(p.get("signal", "NO_TRADE")).upper()
            out = out_by_pid.get(pid)
            if out is not None:
                if not out.get("is_directional"):
                    st = "RESOLVED_HOLD"
                elif out.get("correct") is True:
                    st = "RESOLVED_WIN"
                else:
                    st = "RESOLVED_LOSS"
            elif sig == "NO_TRADE":
                st = "NO_TRADE_GUARDED"
            else:
                exp_str = str(p.get("expected_expiry_utc") or "")
                is_expired = False
                if exp_str:
                    try:
                        exp_dt = datetime.fromisoformat(exp_str.replace("Z", "+00:00")).astimezone(UTC)
                        is_expired = now_dt >= exp_dt
                    except ValueError:
                        is_expired = False
                st = "EXPIRED_AWAITING_BARS" if is_expired else "PENDING_ACTIVE"
            counts[st] = counts.get(st, 0) + 1
            rec = dict(p)
            rec["lifecycle_status"] = st
            if out is not None:
                rec["resolved_exit_price"] = out.get("exit_price")
                rec["resolved_return_pct"] = out.get("return_pct")
                rec["outcome_correct"] = out.get("correct")
            enriched.append(rec)

        enriched.reverse()
        return {
            "total": len(enriched),
            "summary": counts,
            "records": enriched[: max(1, limit)],
        }

    def compute_genuine_outcome_priors(
        self,
        *,
        reference_cutoff_utc: datetime | None = None,
        persist_snapshot: bool = False,
        prior_alpha: float = 3.0,
        prior_beta: float = 3.0,
    ) -> dict[str, Any]:
        """Compute empirical Beta-Binomial outcome priors strictly from GENUINE resolved BUY/SELL outcomes."""
        outcomes = self.get_outcomes()
        genuine_dir: list[dict[str, Any]] = []
        cutoff = reference_cutoff_utc.astimezone(UTC) if reference_cutoff_utc else None

        allowed_gen = ("VERIFIED_SOURCE", "USER_ATTESTED", "VERIFIED_GENUINE")
        for o in outcomes:
            if not bool(o.get("is_genuine_outcome", False)):
                continue
            if str(o.get("resolution_provenance_tier", "")) not in allowed_gen:
                continue
            if not bool(o.get("is_directional", False)) or o.get("correct") is None:
                continue
            if cutoff is not None:
                res_bar_s = str(o.get("resolved_bar_timestamp_utc") or "")
                if not res_bar_s:
                    continue
                try:
                    res_dt = datetime.fromisoformat(res_bar_s.replace("Z", "+00:00")).astimezone(UTC)
                    if res_dt > cutoff:
                        continue
                except ValueError:
                    continue
            genuine_dir.append(o)

        def _agg(rows: list[dict[str, Any]], key_fn: Any) -> dict[str, dict[str, Any]]:
            grp: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in rows:
                grp[str(key_fn(r))].append(r)
            out_map: dict[str, dict[str, Any]] = {}
            for k, r_list in sorted(grp.items()):
                n_obs = len(r_list)
                wins = sum(1 for r in r_list if bool(r["correct"]))
                eff_n = round(
                    sum(float(r.get("effective_independent_weight", 1.0) or 1.0) for r in r_list),
                    2,
                )
                post_mean = (wins + prior_alpha) / (n_obs + prior_alpha + prior_beta)
                out_map[k] = {
                    "n": n_obs,
                    "effective_n": eff_n,
                    "wins": wins,
                    "losses": n_obs - wins,
                    "empirical_win_rate": round(wins / n_obs, 4) if n_obs > 0 else 0.5,
                    "posterior_win_rate": round(float(post_mean), 4),
                }
            return out_map

        by_track = _agg(genuine_dir, lambda r: r.get("otc_classification", "UNKNOWN"))
        by_track_regime = _agg(genuine_dir, lambda r: f"{r.get('otc_classification', 'UNKNOWN')}|{r.get('market_regime', 'UNKNOWN')}")
        by_track_side = _agg(genuine_dir, lambda r: f"{r.get('otc_classification', 'UNKNOWN')}|{r.get('signal', 'UNKNOWN')}")
        by_track_tf_hz = _agg(
            genuine_dir,
            lambda r: f"{r.get('otc_classification', 'UNKNOWN')}|{r.get('timeframe', '')}|{r.get('prediction_horizon', '')}",
        )
        error_clusters = [
            {"cluster": k, **v}
            for k, v in by_track_regime.items()
            if v["n"] >= 4 and v["empirical_win_rate"] < 0.50
        ]
        error_clusters.sort(key=lambda d: (d["empirical_win_rate"], -d["n"]))
        tot_eff = round(sum(float(r.get("effective_independent_weight", 1.0) or 1.0) for r in genuine_dir), 2)

        snap = {
            "updated_at_utc": datetime.now(UTC).isoformat(),
            "genuine_directional_count": len(genuine_dir),
            "genuine_effective_independent_count": tot_eff,
            "prior_strength": prior_alpha + prior_beta,
            "by_track": by_track,
            "by_track_regime": by_track_regime,
            "by_track_side": by_track_side,
            "by_track_tf_horizon": by_track_tf_hz,
            "weak_error_clusters": error_clusters,
        }
        if persist_snapshot and genuine_dir:
            assert_isolated_storage_write(self.priors_path)
            tmp = self.priors_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(snap, indent=2), encoding="utf-8")
            tmp.replace(self.priors_path)
        return snap
