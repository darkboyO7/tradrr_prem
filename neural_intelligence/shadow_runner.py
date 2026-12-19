"""Isolated Neural Shadow Inference Runner & Outcome Ledger (NI-08+).

Executes validated NeuralModelRegistry bundles strictly alongside V1 JARVIS
without modifying V1 signals, RiskEngine limits, risk tokens, or paper orders.

Enforces:
- Strict path isolation via assert_research_path_isolated.
- Zero synthetic predictions when features, warmup bars, or models are unavailable.
- Bounded timeout execution so desktop UI responsiveness cannot block.
- Point-in-time outcome resolution strictly after target horizon closes.
- Idempotent restart recovery via append-only JSONL ledgers.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import time
from typing import Any
import uuid

import numpy as np
import pandas as pd

from neural_intelligence.contracts import (
    FEATURES_V2_CORE_NAMES,
    FEATURE_SCHEMA_V2_VERSION,
    validate_v2_feature_dataframe,
)
from neural_intelligence.data_pipeline import (
    DEFAULT_RESEARCH_ROOT,
    QUARANTINED_MARKETS,
    assert_research_path_isolated,
)
from neural_intelligence.features_v2 import FeaturePipelineV2, WARMUP_BARS_V2, parse_timeframe_minutes
from neural_intelligence.inference_numpy import apply_linear_calibrator
from neural_intelligence.prediction_contract import (
    AbstentionReason,
    DirectionalProbabilities,
    NeuralPredictionContractV1,
    evaluate_abstention_gate,
    jensen_shannon_divergence_normalized,
    shannon_entropy_normalized,
)
from neural_intelligence.registry import LoadedNeuralBundle, NeuralModelLifecycleState, NeuralModelRegistry

DEFAULT_MARKET_SHADOW_MAP: dict[str, dict[str, Any]] = {
    "CRYPTO": {
        "classifiers": [("ni_crypto_resmlp_1h", "v1.0.0"), ("ni_crypto_lstm_1h", "v1.0.0")],
        "dae": ("ni_crypto_dae_1h", "v1.0.0"),
        "horizon_bars": 4,
    },
    "FOREX": {
        "classifiers": [("ni_forex_resmlp_1h", "v1.0.0"), ("ni_forex_tcn_1h", "v1.0.0")],
        "dae": ("ni_forex_dae_1h", "v1.0.0"),
        "horizon_bars": 4,
    },
    "NSE": {
        "classifiers": [("ni_nse_resmlp_5m", "v1.0.0")],
        "dae": None,
        "horizon_bars": 3,
    },
    "BSE": {
        "classifiers": [("ni_nse_resmlp_5m", "v1.0.0")],
        "dae": None,
        "horizon_bars": 3,
    },
}


def _candles_to_frame(candles: Any) -> pd.DataFrame:
    if isinstance(candles, pd.DataFrame):
        df = candles.copy()
    else:
        rows = []
        for c in candles or []:
            if isinstance(c, dict):
                rows.append(c)
            else:
                rows.append(
                    {
                        "timestamp": getattr(c, "timestamp", None),
                        "open": getattr(c, "open", None),
                        "high": getattr(c, "high", None),
                        "low": getattr(c, "low", None),
                        "close": getattr(c, "close", None),
                        "volume": getattr(c, "volume", 0.0),
                    }
                )
        df = pd.DataFrame(rows)
    if df.empty or "timestamp" not in df.columns:
        return pd.DataFrame()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    if df["timestamp"].isna().any():
        raise ValueError("Corrupted candle frame contains invalid/NaN timestamps.")
    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            raise ValueError(f"Candle frame missing required column '{col}'.")
        vals = pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=float)
        if not np.isfinite(vals).all():
            raise ValueError(f"Corrupted candle column '{col}' contains NaN/non-finite values.")
    return df.sort_values("timestamp").reset_index(drop=True)


class NeuralShadowRunner:
    """Thread-safe, bounded-latency shadow observer for V2 neural models."""

    def __init__(
        self,
        *,
        registry_dir: Path | str | None = None,
        shadow_output_dir: Path | str | None = None,
        market_model_map: dict[str, dict[str, Any]] | None = None,
        timeout_ms: float = 250.0,
        verify_integrity_each_call: bool = False,
    ) -> None:
        reg_path = Path(registry_dir) if registry_dir is not None else (DEFAULT_RESEARCH_ROOT / "artifacts" / "registered_neural_models")
        out_path = Path(shadow_output_dir) if shadow_output_dir is not None else (DEFAULT_RESEARCH_ROOT / "shadow")
        self.registry = NeuralModelRegistry(base_dir=reg_path)
        self.shadow_dir = assert_research_path_isolated(out_path)
        self.shadow_dir.mkdir(parents=True, exist_ok=True)
        self.predictions_log_path = self.shadow_dir / "shadow_predictions.jsonl"
        self.outcomes_log_path = self.shadow_dir / "shadow_outcomes.jsonl"
        self.market_model_map = market_model_map or DEFAULT_MARKET_SHADOW_MAP
        self.timeout_ms = float(timeout_ms)
        self.verify_integrity_each_call = bool(verify_integrity_each_call)
        self._bundle_cache: dict[tuple[str, str], LoadedNeuralBundle] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ni_shadow")

    def close(self) -> None:
        self._executor.shutdown(wait=False)

    def _get_bundle(self, model_id: str, model_version: str) -> LoadedNeuralBundle:
        key = (model_id, model_version)
        if not self.verify_integrity_each_call and key in self._bundle_cache:
            return self._bundle_cache[key]
        bundle = self.registry.load_safe_predictor(model_id, model_version)
        if bundle.metadata.approval_state not in (
            NeuralModelLifecycleState.SHADOW_ELIGIBLE,
            NeuralModelLifecycleState.SHADOW,
            NeuralModelLifecycleState.REVIEW_REQUIRED,
            NeuralModelLifecycleState.APPROVED,
            NeuralModelLifecycleState.PRODUCTION_ELIGIBLE,
        ):
            raise PermissionError(
                f"Model '{model_id}/{model_version}' is in state '{bundle.metadata.approval_state.value}', not eligible for shadow inference."
            )
        self._bundle_cache[key] = bundle
        return bundle

    def _infer_sync(
        self,
        *,
        symbol: str,
        market: str,
        timeframe: str,
        candles_df: pd.DataFrame,
        v1_snapshot: dict[str, Any],
        regime_code: str,
        data_status: str,
        persist: bool,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        mkt = str(market).strip().upper()
        sym = str(symbol).strip().upper()
        tf = str(timeframe).strip().lower()

        if mkt in QUARANTINED_MARKETS or sym.startswith("QUOTEX:") or "_OTC" in sym:
            return {
                "status": "QUARANTINED_BLOCKED",
                "reason": "Quotex/OTC/Binary instruments excluded from neural inference.",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        cfg = self.market_model_map.get(mkt)
        if not cfg:
            return {
                "status": "UNAVAILABLE",
                "reason": f"No shadow neural model mapping for market '{mkt}'",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        if candles_df.empty or len(candles_df) < WARMUP_BARS_V2:
            return {
                "status": "UNAVAILABLE",
                "reason": f"Insufficient closed bars ({len(candles_df)} < {WARMUP_BARS_V2} warmup)",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        df_sorted = candles_df.sort_values("timestamp").reset_index(drop=True)
        has_vol = "volume" in df_sorted.columns and mkt in ("NSE", "BSE", "CRYPTO")
        feat_df = FeaturePipelineV2.compute_batch(
            df_sorted, market=mkt, timeframe=tf, include_volume=has_vol, drop_warmup=True
        )
        if feat_df.empty:
            return {
                "status": "UNAVAILABLE",
                "reason": "No valid post-warmup V2 rows computed.",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }
        tail_feat = feat_df.iloc[-1:]

        req_cols = list(FEATURES_V2_CORE_NAMES)
        opt_cols = [c for c in ("rvol_20", "log_vol_ratio_5_20", "session_vwap_dist_atr") if has_vol]
        val_rep = validate_v2_feature_dataframe(
            tail_feat,
            required_features=req_cols,
            optional_features=opt_cols,
            strict=False,
        )
        if not val_rep.valid:
            return {
                "status": "UNAVAILABLE",
                "reason": f"V2 feature validation failed: {val_rep.reasons}",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        member_probs: list[np.ndarray] = []
        identities: list[dict[str, str]] = []
        member_errors: list[str] = []

        for mid, mver in cfg.get("classifiers", []):
            try:
                bundle = self._get_bundle(mid, mver)
                fcols = bundle.preprocessor.feature_names
                if not all(c in feat_df.columns for c in fcols):
                    member_errors.append(f"{mid}: feature schema columns missing")
                    continue

                if bundle.predictor.architecture in ("LSTM", "GRU", "CAUSAL_TCN"):
                    seq_len = int(bundle.metadata.hyperparameters.get("seq_len", 24))
                    clean_rows = feat_df
                    if len(clean_rows) < seq_len:
                        member_errors.append(f"{mid}: insufficient sequence rows ({len(clean_rows)} < {seq_len})")
                        continue
                    x_seq = bundle.preprocessor.transform(clean_rows.iloc[-seq_len:][fcols])
                    if not np.isfinite(x_seq).all():
                        member_errors.append(f"{mid}: non-finite sequence window")
                        continue
                    raw_p = bundle.predictor.predict_proba(x_seq[None, :, :])
                else:
                    x_row = bundle.preprocessor.transform(tail_feat[fcols])
                    raw_p = bundle.predictor.predict_proba(x_row)

                cal = bundle.calibrator
                if cal and cal.get("type") == "multinomial_log_prior_calibrator":
                    raw_p = apply_linear_calibrator(raw_p, coef=np.asarray(cal["coef"]), intercept=np.asarray(cal["intercept"]))
                member_probs.append(raw_p[0])
                identities.append(
                    {
                        "model_id": mid,
                        "version": mver,
                        "architecture": bundle.predictor.architecture,
                        "artifact_hash": bundle.metadata.artifact_hash[:12],
                    }
                )
            except Exception as exc:
                member_errors.append(f"{mid}: {exc}")

        if not member_probs:
            return {
                "status": "UNAVAILABLE",
                "reason": f"No registered shadow models succeeded: {member_errors}",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        stack = np.stack([p[None, :] for p in member_probs], axis=0)  # (M, 1, 3)
        blend = np.mean(stack, axis=0)  # (1, 3)
        js_dis = float(jensen_shannon_divergence_normalized(stack)[0])
        ent = float(shannon_entropy_normalized(blend)[0])

        # DAE Anomaly / OOD Check
        anomaly_score = 0.0
        anomaly_mse: float | None = None
        tau_95: float | None = None
        dae_spec = cfg.get("dae")
        if dae_spec:
            try:
                d_bundle = self._get_bundle(dae_spec[0], dae_spec[1])
                d_x = d_bundle.preprocessor.transform(tail_feat[d_bundle.preprocessor.feature_names])
                anomaly_mse = float(d_bundle.predictor.score_anomaly(d_x)[0])
                d_cal = d_bundle.calibrator or {}
                tau_95 = float(d_cal["tau_95_val"]) if "tau_95_val" in d_cal else None
                qs = d_cal.get("val_mse_quantiles_101")
                if qs:
                    anomaly_score = float(np.clip(np.searchsorted(np.asarray(qs, dtype=float), anomaly_mse) / float(len(qs) - 1), 0.0, 1.0))
            except Exception:
                anomaly_mse = None

        actions, rsns = evaluate_abstention_gate(
            probas=blend,
            disagreement=np.array([js_dis]),
            anomaly_mse=np.array([anomaly_mse]) if anomaly_mse is not None else None,
            tau_ood_quarantine=tau_95,
            max_disagreement=0.12,
            min_dir_prob=0.45,
            min_margin=0.10,
        )
        act_int = int(actions[0])
        raw_cls = int(np.argmax(blend[0]))
        act_reasons = rsns[0]
        if raw_cls != 1 and act_reasons:
            act_str = "ABSTAIN"
            abstained = True
        elif act_int == 2:
            act_str = "BUY"
            abstained = False
        elif act_int == 0:
            act_str = "SELL"
            abstained = False
        else:
            act_str = "HOLD"
            abstained = False

        horizon_bars = int(cfg.get("horizon_bars", 4))
        last_ts = pd.Timestamp(df_sorted["timestamp"].iloc[-1]).tz_convert("UTC")
        tf_min = parse_timeframe_minutes(tf)
        expiry_ts = last_ts + timedelta(minutes=horizon_bars * tf_min)
        pred_id = f"shd_{mkt.lower()}_{sym.replace(':', '_')}_{uuid.uuid4().hex[:10]}"

        contract = NeuralPredictionContractV1(
            prediction_id=pred_id,
            instrument=sym,
            market=mkt,
            timeframe=tf,
            prediction_horizon_bars=horizon_bars,
            action=act_str,
            abstained=abstained,
            abstention_reason=act_reasons[0] if (abstained and act_reasons) else AbstentionReason.NONE,
            abstention_reasons=act_reasons if abstained else [],
            directional_probabilities=DirectionalProbabilities(
                sell=round(float(blend[0, 0]), 6),
                neutral=round(float(blend[0, 1]), 6),
                buy=round(float(blend[0, 2]), 6),
            ),
            uncertainty=round(ent, 6),
            calibrated_confidence=round(float(np.max(blend[0])), 6),
            model_disagreement=round(js_dis, 6),
            regime=str(regime_code),
            anomaly_score=round(anomaly_score, 6),
            anomaly_mse=round(anomaly_mse, 6) if anomaly_mse is not None else None,
            data_provenance={
                "source": "NeuralShadowRunner",
                "data_status": str(data_status),
                "feature_schema": FEATURE_SCHEMA_V2_VERSION,
                "shadow_only": True,
                "execution_eligible": False,
            },
            model_identities=identities,
            prediction_timestamp_utc=last_ts.isoformat(),
            expiry_timestamp_utc=expiry_ts.isoformat(),
        )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        record = {
            "recorded_at_utc": datetime.now(UTC).isoformat(),
            "status": "OK",
            "prediction_id": pred_id,
            "symbol": sym,
            "market": mkt,
            "timeframe": tf,
            "horizon_bars": horizon_bars,
            "entry_timestamp_utc": last_ts.isoformat(),
            "expiry_timestamp_utc": expiry_ts.isoformat(),
            "entry_close": float(df_sorted["close"].iloc[-1]),
            "v1_snapshot": v1_snapshot,
            "neural_contract": contract.model_dump(mode="json"),
            "latency_ms": elapsed_ms,
            "member_errors": member_errors,
        }
        if persist:
            assert_research_path_isolated(self.predictions_log_path)
            with self.predictions_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")

        return {
            "status": "OK",
            "execution_authorized": False,
            "latency_ms": elapsed_ms,
            "contract": contract.model_dump(mode="json"),
            "member_errors": member_errors,
        }

    def observe_candles(
        self,
        *,
        symbol: str,
        market: str,
        timeframe: str,
        candles: Any,
        v1_snapshot: dict[str, Any] | None = None,
        regime_code: str = "UNKNOWN",
        data_status: str = "VALID",
        persist: bool = True,
    ) -> dict[str, Any]:
        """Bounded-timeout thread-safe shadow observation entry point (never raises)."""
        try:
            df = _candles_to_frame(candles)
        except Exception as exc:
            return {
                "status": "ERROR",
                "reason": f"Shadow input validation rejected fail-closed: {exc}",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": 0.0,
            }
        v1 = v1_snapshot or {}
        fut = self._executor.submit(
            self._infer_sync,
            symbol=symbol,
            market=market,
            timeframe=timeframe,
            candles_df=df,
            v1_snapshot=v1,
            regime_code=regime_code,
            data_status=data_status,
            persist=persist,
        )
        try:
            return fut.result(timeout=max(0.01, self.timeout_ms / 1000.0))
        except FuturesTimeoutError:
            fut.cancel()
            return {
                "status": "TIMEOUT",
                "reason": f"Shadow neural inference exceeded {self.timeout_ms:.1f}ms timeout budget.",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": self.timeout_ms,
            }
        except Exception as exc:
            return {
                "status": "ERROR",
                "reason": f"Shadow runner failed safely: {exc}",
                "execution_authorized": False,
                "contract": None,
                "latency_ms": 0.0,
            }

    def resolve_outcomes(self, market_bars_by_symbol: dict[str, pd.DataFrame], *, neutral_band_bps: float = 12.0) -> dict[str, Any]:
        """Resolve closed expired shadow predictions idempotently (zero future leakage)."""
        if not self.predictions_log_path.exists():
            return {"newly_resolved": 0, "total_resolved": 0}

        already_resolved: set[str] = set()
        if self.outcomes_log_path.exists():
            for line in self.outcomes_log_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    already_resolved.add(json.loads(line)["prediction_id"])

        norm_bars: dict[str, pd.DataFrame] = {}
        for sym, raw_df in market_bars_by_symbol.items():
            d = raw_df.copy()
            d["timestamp"] = pd.to_datetime(d["timestamp"], utc=True)
            norm_bars[sym.upper()] = d.sort_values("timestamp").reset_index(drop=True)

        band = neutral_band_bps / 10000.0
        new_rows: list[dict[str, Any]] = []
        for line in self.predictions_log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            pid = rec["prediction_id"]
            if pid in already_resolved:
                continue
            sym = str(rec["symbol"]).upper()
            bdf = norm_bars.get(sym)
            if bdf is None or bdf.empty:
                continue
            exp_ts = pd.Timestamp(rec["expiry_timestamp_utc"]).tz_convert("UTC")
            exit_rows = bdf[bdf["timestamp"] >= exp_ts]
            if exit_rows.empty:
                continue
            exit_close = float(exit_rows["close"].iloc[0])
            entry_close = float(rec["entry_close"])
            if entry_close <= 0:
                continue
            ret_gross = (exit_close - entry_close) / entry_close
            if ret_gross >= band:
                true_cls = 2  # BUY
            elif ret_gross <= -band:
                true_cls = 0  # SELL
            else:
                true_cls = 1  # NEUTRAL

            probs = rec["neural_contract"]["directional_probabilities"]
            p_arr = np.array([probs["sell"], probs["neutral"], probs["buy"]], dtype=float)
            p_true = float(np.clip(p_arr[true_cls], 1e-12, 1.0))
            ll = float(-np.log(p_true))
            one_hot = np.zeros(3)
            one_hot[true_cls] = 1.0
            brier = float(np.sum((p_arr - one_hot) ** 2))

            row_out = {
                "prediction_id": pid,
                "symbol": sym,
                "entry_timestamp_utc": rec["entry_timestamp_utc"],
                "resolved_at_utc": datetime.now(UTC).isoformat(),
                "realized_exit_timestamp_utc": pd.Timestamp(exit_rows["timestamp"].iloc[0]).isoformat(),
                "realized_return_gross": round(ret_gross, 8),
                "true_class": true_cls,
                "neural_action": rec["neural_contract"]["action"],
                "neural_log_loss": round(ll, 6),
                "neural_brier": round(brier, 6),
                "v1_snapshot": rec.get("v1_snapshot", {}),
            }
            new_rows.append(row_out)
            already_resolved.add(pid)

        if new_rows:
            assert_research_path_isolated(self.outcomes_log_path)
            with self.outcomes_log_path.open("a", encoding="utf-8") as fh:
                for r in new_rows:
                    fh.write(json.dumps(r) + "\n")

        return {"newly_resolved": len(new_rows), "total_resolved": len(already_resolved)}


_SHADOW_RUNNERS: dict[tuple[str, str], NeuralShadowRunner] = {}


def observe_neural_shadow_hook(
    *,
    symbol: str,
    market: str,
    timeframe: str,
    candles: Any,
    decision: Any,
    regime_code: str,
    data_status: str,
    registry_dir: str | None = None,
    shadow_output_dir: str,
    timeout_ms: float = 250.0,
) -> dict[str, Any]:
    """Cached fail-safe read-only hook for run_live_intelligence_pipeline (never mutates decision)."""
    reg_key = str(registry_dir or (DEFAULT_RESEARCH_ROOT / "artifacts" / "registered_neural_models"))
    out_key = str(shadow_output_dir)
    key = (reg_key, out_key)
    runner = _SHADOW_RUNNERS.get(key)
    if runner is None:
        runner = NeuralShadowRunner(registry_dir=reg_key, shadow_output_dir=out_key, timeout_ms=timeout_ms)
        _SHADOW_RUNNERS[key] = runner

    act_val = getattr(getattr(decision, "action", None), "value", str(getattr(decision, "action", "NO_TRADE")))
    v1_snap = {
        "action": act_val,
        "confidence": float(getattr(decision, "confidence", 0.0)),
        "buy_probability": float(getattr(decision, "buy_probability", 0.0)),
        "sell_probability": float(getattr(decision, "sell_probability", 0.0)),
        "no_trade_probability": float(getattr(decision, "no_trade_probability", 1.0)),
    }
    return runner.observe_candles(
        symbol=symbol,
        market=market,
        timeframe=timeframe,
        candles=candles,
        v1_snapshot=v1_snap,
        regime_code=regime_code,
        data_status=data_status,
        persist=True,
    )
