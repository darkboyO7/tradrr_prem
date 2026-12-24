"""Quotex Dedicated Prediction Engine (Directive Section 5 Compliant).

Outputs strictly one of: BUY, SELL, HOLD, NO_TRADE.
Always fails closed (`NO_TRADE`) on unavailable, invalid, insufficient, or stale data.
Enforces permanent execution quarantine (`execution_prohibited = True`,
`actionable_execution = "NO-TRADE (QUARANTINED)"`) and outputs all 15 mandatory
contract fields without ever manufacturing artificial confidence.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
import json
import logging
import math
from pathlib import Path
import pickle
from typing import Any
import uuid

import numpy as np

logger = logging.getLogger("quotex_prediction")

from core.storage_paths import get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_data_validator import QuotexDataQualityReport
from intelligence.quotex.quotex_experts import QuotexMultiExpertAggregator
from intelligence.quotex.quotex_features import (
    QUOTEX_FEATURE_SCHEMA_VERSION,
    compute_quotex_feature_frame,
    parse_quotex_horizon_bars,
)
from intelligence.quotex.quotex_horizon_confidence import QuotexConfidenceCalibrator, QuotexHorizonIntelligence
from intelligence.quotex.quotex_instruments import QuotexInstrumentProfile, QuotexOTCClassification
from intelligence.quotex.quotex_market_memory import QuotexMarketMemoryEngine, extract_market_state_vector
from intelligence.quotex.quotex_market_structure import (
    analyze_quotex_market_structure,
    compute_quotex_mtf_confluence,
)
from intelligence.quotex.quotex_pattern_engine import QuotexPatternEngine
from intelligence.quotex.quotex_provider import QUOTEX_ANALYSIS_TIMEFRAMES, QuotexIntelligenceProvider

QUOTEX_VALID_SIGNALS: frozenset[str] = frozenset({"BUY", "SELL", "HOLD", "NO_TRADE"})
DEFAULT_QUOTEX_MODELS_DIR = resolve_default_research_root() / "quotex" / "models"


@dataclass
class QuotexPredictionOutput:
    """Complete 15-field Quotex prediction contract + governance provenance."""

    prediction_id: str
    instrument: str
    data_source: str
    source_class: str
    freshness_state: str
    otc_classification: str
    market_classification: str
    market_status: str
    prediction_timestamp_utc: str
    bar_timestamp_utc: str
    timeframe: str
    prediction_horizon: str
    horizon_bars: int
    expected_expiry_utc: str
    signal: str  # BUY | SELL | HOLD | NO_TRADE
    buy_probability: float
    sell_probability: float
    hold_probability: float
    confidence: float
    confidence_pct: int
    confidence_tier: str  # HIGH | MODERATE | LOW | INSUFFICIENT
    market_regime: str
    supporting_signals: list[str]
    contradictory_signals: list[str]
    data_quality: str
    prediction_explanation: str
    entry_price: float
    is_live_verified: bool
    execution_prohibited: bool
    actionable_execution: str
    model_source: str
    feature_schema_version: str
    has_genuine_volume: bool
    provenance_tier: str = "UNKNOWN_PROVENANCE"
    is_genuine_market_data: bool = False
    provenance_detail: str = ""
    market_condition: str = "NORMAL"
    liquidity_state: str = "NORMAL"
    regime_stability_score: float = 0.5
    volatility_transition: str = "STABLE_VOLATILITY"
    expected_move_atr_band_pct: float = 0.0
    aleatoric_uncertainty: float = 0.5
    epistemic_uncertainty: float = 0.5
    advisory_context: dict[str, Any] = field(default_factory=dict)
    structure_snapshot: dict[str, Any] = field(default_factory=dict)
    mtf_confluence: dict[str, Any] = field(default_factory=dict)
    market_patterns: dict[str, Any] = field(default_factory=dict)
    market_memory: dict[str, Any] = field(default_factory=dict)
    market_memory_vector: list[float] = field(default_factory=list)
    dominant_pattern_ids: list[str] = field(default_factory=list)
    multi_expert_summary: dict[str, Any] = field(default_factory=dict)
    calibration_info: dict[str, Any] = field(default_factory=dict)
    unified_intelligence: dict[str, Any] = field(default_factory=dict)
    external_context: dict[str, Any] = field(default_factory=dict)
    fusion_intelligence: dict[str, Any] = field(default_factory=dict)
    explanation_breakdown: dict[str, Any] = field(default_factory=dict)
    observation_timestamp_utc: str = ""
    reference_cutoff_utc: str = ""
    data_provenance: dict[str, Any] = field(default_factory=dict)
    raw_buy_probability: float = 0.5
    raw_sell_probability: float = 0.5
    calibration_uncertainty: float = 1.0
    observed_directional_accuracy_pct: float | None = None
    accuracy_ci_95_pct: list[float] | None = None
    expert_reliability_summary: dict[str, Any] = field(default_factory=dict)
    decision_confidence: float = 0.0
    abstention_reason: str = ""
    component_versions: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-12.0, min(12.0, x))))


class QuotexPredictionEngine:
    """Isolated Quotex prediction engine using genuine imported OHLC & Quotex-trained candidates."""

    MIN_BARS_FOR_PREDICTION = 20
    MAX_MODEL_CACHE_ENTRIES = 12

    def __init__(
        self,
        provider: QuotexIntelligenceProvider | None = None,
        models_dir: Path | str | None = None,
    ) -> None:
        self.provider = provider or QuotexIntelligenceProvider.for_runtime()
        if models_dir:
            self.models_dir = Path(models_dir)
        else:
            st_root = get_storage_root()
            self.models_dir = (st_root / "quotex_research" / "models") if st_root is not None else DEFAULT_QUOTEX_MODELS_DIR
        self._model_cache: dict[str, dict[str, Any]] = {}
        self._neural_cache: dict[str, dict[str, Any]] = {}

    def clear_caches(self) -> None:
        """Release bounded model and neural artifact caches explicitly."""
        self._model_cache.clear()
        self._neural_cache.clear()

    def _try_load_trained_candidate(
        self,
        track: str,
        timeframe: str,
        horizon: str,
        canonical_symbol: str | None = None,
    ) -> dict[str, Any] | None:
        """Load isolated research GBDT/meta artifact with bounded FIFO caching."""
        candidates: list[Path] = []
        if canonical_symbol:
            slug = "".join(ch if ch.isalnum() else "_" for ch in canonical_symbol).strip("_").lower()
            candidates.append(self.models_dir / f"inst_{slug}_{timeframe}_{horizon}".lower())
        candidates.append(self.models_dir / f"{track}_{timeframe}_{horizon}".lower())

        for track_dir in candidates:
            meta_path = track_dir / "model_manifest.json"
            pkl_path = track_dir / "inference_bundle.pkl"
            if not meta_path.exists() or not pkl_path.exists():
                continue
            try:
                cache_key = f"{track_dir}|{pkl_path.stat().st_mtime_ns}|{meta_path.stat().st_mtime_ns}"
                if cache_key in self._model_cache:
                    return self._model_cache[cache_key]
                manifest = json.loads(meta_path.read_text(encoding="utf-8"))
                if not manifest.get("quotex_track") or manifest.get("otc_track") != track:
                    continue
                with pkl_path.open("rb") as fh:
                    bundle = pickle.load(fh)
                loaded = {"manifest": manifest, "bundle": bundle, "model_dir": track_dir}
                if len(self._model_cache) >= self.MAX_MODEL_CACHE_ENTRIES:
                    oldest = next(iter(self._model_cache))
                    self._model_cache.pop(oldest, None)
                self._model_cache[cache_key] = loaded
                return loaded
            except Exception:
                continue
        return None

    def _infer_with_trained_bundle(
        self,
        art: dict[str, Any],
        feat_df: Any,
    ) -> tuple[float, float, str] | None:
        """Run isolated model inference safely on last feature row without ever modifying thresholds artificially."""
        try:
            bundle = art["bundle"]
            feat_names: list[str] = bundle["feature_names"]
            medians: np.ndarray = bundle["medians"]
            scaler = bundle["scaler"]
            models = bundle["models"]
            stacker = bundle["stacker"]
            calibrator = bundle["calibrator"]

            if not all(c in feat_df.columns for c in feat_names):
                return None
            arr = feat_df.iloc[[-1]][feat_names].to_numpy(dtype=np.float64)
            nan_m = ~np.isfinite(arr)
            if nan_m.any():
                _, c_idx = np.where(nan_m)
                arr[0, c_idx] = medians[c_idx]
            x_scaled = np.clip(scaler.transform(arr), -8.0, 8.0).astype(np.float32)

            p_ups: list[float] = []
            for m_name in sorted(models.keys()):
                clf = models[m_name]
                pr = clf.predict_proba(x_scaled)[0]
                if len(pr) == 3:
                    p_up = float(pr[2] / max(1e-6, pr[0] + pr[2]))
                else:
                    p_up = float(pr[1])
                p_ups.append(p_up)

            p_mat = np.asarray(p_ups, dtype=np.float64).reshape(1, -1)
            raw_up = float(stacker.predict_proba(p_mat)[0, 1])
            cal_up = float(calibrator.transform([raw_up])[0])
            cal_up = max(0.05, min(0.95, cal_up))
            disagreement = float(np.std(p_mat))
            return cal_up, disagreement, str(art["manifest"].get("model_id", "QUOTEX_TRAINED_ENSEMBLE"))
        except Exception:
            return None

    def _infer_with_neural_bundle(
        self,
        track: str,
        timeframe: str,
        horizon: str,
        feat_df: Any,
        canonical_symbol: str | None = None,
    ) -> tuple[float, float, float | None, str] | None:
        """Run zero-pickle PureNumPy neural inference strictly if OOS-verified (neural_improved_oos == True)."""
        candidates: list[Path] = []
        if canonical_symbol:
            slug = "".join(ch if ch.isalnum() else "_" for ch in canonical_symbol).strip("_").lower()
            candidates.append(self.models_dir / f"inst_{slug}_{timeframe}_{horizon}".lower())
        candidates.append(self.models_dir / f"{track}_{timeframe}_{horizon}".lower())

        track_dir = next(
            (
                d
                for d in candidates
                if (d / "model_manifest.json").exists()
                and (d / "neural" / "neural_models_config.json").exists()
            ),
            None,
        )
        if track_dir is None:
            return None
        meta_path = track_dir / "model_manifest.json"
        neural_dir = track_dir / "neural"
        cfg_path = neural_dir / "neural_models_config.json"
        scaler_path = neural_dir / "scaler_params.npz"
        feats_path = neural_dir / "feature_names.json"
        if not (meta_path.exists() and cfg_path.exists() and scaler_path.exists() and feats_path.exists()):
            return None
        try:
            cache_key = f"{track_dir}|{cfg_path.stat().st_mtime_ns}|{meta_path.stat().st_mtime_ns}"
            cached_n = self._neural_cache.get(cache_key)
            if cached_n is None:
                manifest = json.loads(meta_path.read_text(encoding="utf-8"))
                if not manifest.get("quotex_track") or manifest.get("otc_track") != track:
                    return None
                if manifest.get("neural_improved_oos") is not True:
                    return None

                from neural_intelligence.inference_numpy import PureNumPyNeuralModel

                feats_meta = json.loads(feats_path.read_text(encoding="utf-8"))
                feat_names = list(feats_meta.get("feature_names", []))
                seq_len = max(4, int(feats_meta.get("seq_len", 12)))
                if not feat_names:
                    return None
                with np.load(scaler_path, allow_pickle=False) as sc_arc:
                    medians = np.asarray(sc_arc["medians"], dtype=np.float64)
                    center = np.asarray(sc_arc["center"], dtype=np.float64)
                    scale = np.asarray(sc_arc["scale"], dtype=np.float64)
                    scale = np.where(np.abs(scale) > 1e-12, scale, 1.0)
                neural_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                models_cfg = neural_cfg.get("models", {})
                arch_models: list[tuple[bool, Any]] = []
                for arch_key, needs_seq in (("RESMLP", False), ("CAUSAL_TCN", True), ("GRU", True)):
                    entry = models_cfg.get(arch_key)
                    if not isinstance(entry, dict):
                        continue
                    w_file = neural_dir / str(entry.get("weights_file", ""))
                    if not w_file.exists():
                        continue
                    nm = PureNumPyNeuralModel.from_npz(
                        architecture=arch_key,
                        weights_path=w_file,
                        config=entry.get("config", {}),
                    )
                    arch_models.append((needs_seq, nm))
                dae_bundle: tuple[Any, float, float] | None = None
                dae_entry = models_cfg.get("DAE")
                if isinstance(dae_entry, dict):
                    dae_file = neural_dir / str(dae_entry.get("weights_file", ""))
                    if dae_file.exists():
                        dae_m = PureNumPyNeuralModel.from_npz(
                            architecture="DAE",
                            weights_path=dae_file,
                            config=dae_entry.get("config", {}),
                        )
                        p90 = max(1e-6, float(dae_entry.get("p90_mse", 0.5) or 0.5))
                        p98 = max(p90 + 1e-6, float(dae_entry.get("p98_mse", 1.0) or 1.0))
                        dae_bundle = (dae_m, p90, p98)
                cached_n = {
                    "manifest": manifest,
                    "feat_names": feat_names,
                    "seq_len": seq_len,
                    "medians": medians,
                    "center": center,
                    "scale": scale,
                    "arch_models": arch_models,
                    "dae_bundle": dae_bundle,
                }
                if len(self._neural_cache) >= self.MAX_MODEL_CACHE_ENTRIES:
                    oldest_n = next(iter(self._neural_cache))
                    self._neural_cache.pop(oldest_n, None)
                self._neural_cache[cache_key] = cached_n

            manifest = cached_n["manifest"]
            feat_names = cached_n["feat_names"]
            seq_len = cached_n["seq_len"]
            medians = cached_n["medians"]
            center = cached_n["center"]
            scale = cached_n["scale"]
            if not feat_names or not all(c in feat_df.columns for c in feat_names):
                return None

            tail_df = feat_df.tail(seq_len)
            arr = tail_df[feat_names].to_numpy(dtype=np.float64)
            nan_m = ~np.isfinite(arr)
            if nan_m.any():
                r_idx, c_idx = np.where(nan_m)
                arr[r_idx, c_idx] = medians[c_idx]
            scaled = np.clip((arr - center) / scale, -8.0, 8.0).astype(np.float32)
            if len(scaled) < seq_len:
                pad = np.repeat(scaled[0:1], seq_len - len(scaled), axis=0)
                scaled_seq = np.vstack([pad, scaled])
            else:
                scaled_seq = scaled
            x_last = scaled_seq[-1:]
            seq_in = scaled_seq[None, :, :]

            p_ups: list[float] = []
            for needs_seq, nm in cached_n["arch_models"]:
                probs = nm.predict_proba(seq_in if needs_seq else x_last)[0]
                p_ups.append(float(probs[1] if len(probs) == 2 else probs[2] / max(1e-6, probs[0] + probs[2])))

            if not p_ups:
                return None

            dae_cdf: float | None = None
            if cached_n["dae_bundle"] is not None:
                dae_m, p90, p98 = cached_n["dae_bundle"]
                mse_val = float(dae_m.score_anomaly(x_last)[0])
                if mse_val <= p90:
                    dae_cdf = round(min(0.90, 0.90 * (mse_val / p90)), 4)
                else:
                    dae_cdf = round(min(0.999, 0.90 + 0.09 * min(1.0, (mse_val - p90) / (p98 - p90))), 4)

            return (
                float(np.mean(p_ups)),
                float(np.std(p_ups)),
                dae_cdf,
                f"{manifest.get('model_id', 'QX_NEURAL')}_NUMPY",
            )
        except Exception:
            return None

    def predict(
        self,
        symbol: str,
        *,
        timeframe: str = "5m",
        horizon: str = "1h",
        stale_after_seconds: float | None = None,
        now_utc: datetime | None = None,
        record_telemetry: bool = True,
        precomputed: dict[str, Any] | None = None,
        monitoring_override: dict[str, Any] | None = None,
    ) -> QuotexPredictionOutput:
        """Generate an isolated, non-executable Quotex prediction adhering strictly to Stage 14 contract."""
        pred_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        tf_clean = str(timeframe or "5m").strip().lower()
        hz_clean = str(horizon or "1h").strip().lower()
        hz_bars, hz_sec = parse_quotex_horizon_bars(hz_clean, tf_clean)

        cache_hit = (
            isinstance(precomputed, dict)
            and bool(precomputed.get("initialized"))
            and precomputed.get("input_symbol") == symbol
            and precomputed.get("timeframe") == tf_clean
            and precomputed.get("stale_after_seconds") == stale_after_seconds
        )
        if cache_hit:
            bundle = precomputed["bundle"]
            profile = precomputed["profile"]
            q_rep = precomputed["q_rep"]
            df = precomputed["df"]
            data_source_str = precomputed["data_source_str"]
        else:
            bundle = self.provider.get_candles_and_df(
                symbol,
                timeframe=tf_clean,
                limit=360,
                allow_causal_resample=True,
                min_required_bars=self.MIN_BARS_FOR_PREDICTION,
                stale_after_seconds=stale_after_seconds,
            )
            profile = bundle["profile"]
            q_rep = bundle["quality_report"]
            df = bundle["df"]
            derived_from = bundle.get("derived_from_timeframe")
            source_detail = f"resampled:{derived_from}->{tf_clean}" if derived_from else tf_clean
            data_source_str = f"{q_rep.source_class} ({source_detail})"

        def _no_trade_response(
            status: str,
            explanation: str,
            *,
            bar_ts: str = "",
            last_px: float = 0.0,
            regime: str = "UNAVAILABLE",
            struct_snap: dict[str, Any] | None = None,
            mtf_snap: dict[str, Any] | None = None,
            reasons: list[str] | None = None,
        ) -> QuotexPredictionOutput:
            exp_utc = (pred_now + timedelta(seconds=hz_sec)).isoformat()
            snap = struct_snap or {}
            m_cond = str(snap.get("unreliable_condition", status))
            l_state = str(snap.get("liquidity_state", "UNAVAILABLE"))
            prov_obj = {
                "provenance_tier": q_rep.provenance_tier,
                "source_class": q_rep.source_class,
                "freshness_state": q_rep.freshness_state,
                "is_genuine_market_data": q_rep.is_genuine_market_data,
                "detail": q_rep.provenance_detail,
            }
            comp_vers = {
                "prediction_engine": "STAGE17-QX-PRED-v2.2",
                "feature_schema": str(QUOTEX_FEATURE_SCHEMA_VERSION),
                "fusion_schema": "QUOTEX-FUSION-v2.0",
                "candidate_policy_version": str(
                    precomputed.get("active_policy_version", "v0000_baseline")
                    if isinstance(precomputed, dict)
                    else "v0000_baseline"
                ),
                "supervised_model_version": "FAIL_CLOSED_GUARD",
                "calibration_version": "UNAVAILABLE:n0",
                "unsupervised_cluster_version": f"{profile.analysis_track}:UNAVAILABLE",
                "rl_policy_version": f"{profile.analysis_track}:UNAVAILABLE",
            }
            return QuotexPredictionOutput(
                prediction_id=f"qx_pred_{uuid.uuid4().hex[:12]}",
                instrument=profile.canonical_symbol,
                data_source=data_source_str,
                source_class=q_rep.source_class,
                freshness_state=q_rep.freshness_state,
                otc_classification=profile.otc_classification.value,
                market_classification=profile.market_classification,
                market_status=status,
                prediction_timestamp_utc=pred_now.isoformat(),
                bar_timestamp_utc=bar_ts,
                timeframe=tf_clean,
                prediction_horizon=hz_clean,
                horizon_bars=hz_bars,
                expected_expiry_utc=exp_utc,
                signal="NO_TRADE",
                buy_probability=0.0,
                sell_probability=0.0,
                hold_probability=1.0,
                confidence=0.0,
                confidence_pct=0,
                confidence_tier="INSUFFICIENT",
                market_regime=regime,
                supporting_signals=[],
                contradictory_signals=reasons or [explanation],
                data_quality=q_rep.data_quality,
                prediction_explanation=explanation,
                entry_price=round(last_px, 6),
                is_live_verified=False,
                execution_prohibited=True,
                actionable_execution="NO-TRADE (QUARANTINED)",
                model_source="FAIL_CLOSED_GUARD",
                feature_schema_version=QUOTEX_FEATURE_SCHEMA_VERSION,
                has_genuine_volume=q_rep.has_genuine_volume,
                provenance_tier=q_rep.provenance_tier,
                is_genuine_market_data=q_rep.is_genuine_market_data,
                provenance_detail=q_rep.provenance_detail,
                market_condition=m_cond,
                liquidity_state=l_state,
                regime_stability_score=float(snap.get("regime_stability_score", 0.0) or 0.0),
                volatility_transition=str(snap.get("volatility_transition", "UNKNOWN")),
                expected_move_atr_band_pct=0.0,
                aleatoric_uncertainty=1.0,
                epistemic_uncertainty=1.0,
                advisory_context={
                    "verdict": "ABSTAIN_FAIL_CLOSED",
                    "reasons": reasons or [explanation],
                    "trade_authorized": False,
                    "can_override_risk": False,
                    "can_modify_position_size": False,
                },
                structure_snapshot=snap,
                mtf_confluence=mtf_snap or {},
                observation_timestamp_utc=bar_ts,
                reference_cutoff_utc=bar_ts or pred_now.isoformat(),
                data_provenance=prov_obj,
                raw_buy_probability=0.0,
                raw_sell_probability=0.0,
                calibration_uncertainty=1.0,
                observed_directional_accuracy_pct=None,
                accuracy_ci_95_pct=None,
                expert_reliability_summary={},
                decision_confidence=0.0,
                abstention_reason=explanation,
                component_versions=comp_vers,
            )

        # 1. Unavailable / Invalid / Stale / Insufficient fail-closed guards
        if df.empty or q_rep.valid_ohlcv_count == 0 or q_rep.freshness_state == "UNAVAILABLE":
            return _no_trade_response(
                "UNAVAILABLE",
                f"Unavailable Quotex market data for {profile.canonical_symbol} [{tf_clean}]. Returning NO_TRADE without external proxy fallback.",
            )

        last_ts = str(df["timestamp"].iloc[-1].isoformat())
        last_close = float(df["close"].iloc[-1])

        if q_rep.is_stale or q_rep.data_quality == "STALE":
            return _no_trade_response(
                "STALE",
                f"Imported Quotex series for {profile.canonical_symbol} [{tf_clean}] is stale (last bar {last_ts}, age {q_rep.age_seconds}s). Returning NO_TRADE.",
                bar_ts=last_ts,
                last_px=last_close,
            )

        if len(df) < self.MIN_BARS_FOR_PREDICTION:
            return _no_trade_response(
                "INSUFFICIENT_DATA",
                f"Insufficient Quotex history for {profile.canonical_symbol} [{tf_clean}]: need >= {self.MIN_BARS_FOR_PREDICTION} bars, found {len(df)}.",
                bar_ts=last_ts,
                last_px=last_close,
            )

        # 2. Compute or reuse invariant Market Structure + MTF + Policy + Priors + Patterns + ExtContext
        bar_dt = df["timestamp"].iloc[-1].to_pydatetime().astimezone(UTC)
        expiry_dt = bar_dt + timedelta(seconds=hz_sec)
        if cache_hit:
            struct = precomputed["struct"]
            if struct.get("is_market_unreliable"):
                unrel_cond = str(struct.get("unreliable_condition", "UNRELIABLE_MARKET"))
                unrel_reasons = list(struct.get("unreliable_reasons", []))
                return _no_trade_response(
                    unrel_cond,
                    f"Fail-closed NO_TRADE on {profile.canonical_symbol} [{tf_clean}]: {' '.join(unrel_reasons)}",
                    bar_ts=last_ts,
                    last_px=last_close,
                    regime=str(struct.get("regime", "RANGING")),
                    struct_snap=struct,
                    reasons=unrel_reasons,
                )
            mtf = precomputed["mtf"]
            active_policy = precomputed["active_policy"]
            active_policy_version = str(precomputed.get("active_policy_version", "v0000_baseline"))
            outcome_shrink = precomputed["outcome_shrink"]
            outcome_min_edge_bump = precomputed["outcome_min_edge_bump"]
            outcome_notes = list(precomputed["outcome_notes"])
            priors_snap = precomputed["priors_snap"]
            acc_dash = precomputed["acc_dash"]
            oi_snap = precomputed["oi_snap"]
            adaptive_mults = precomputed["adaptive_mults"]
            track_trust_snap = precomputed["track_trust_snap"]
            trust_eng_ref = precomputed["trust_eng_ref"]
            cal_drift_info = precomputed["cal_drift_info"]
            mem_engine = precomputed["mem_engine"]
            pattern_summary = precomputed["pattern_summary"]
            mem_vector = precomputed["mem_vector"]
        else:
            struct = analyze_quotex_market_structure(
                df,
                otc_classification=profile.otc_classification,
            )
            if struct.get("is_market_unreliable"):
                unrel_cond = str(struct.get("unreliable_condition", "UNRELIABLE_MARKET"))
                unrel_reasons = list(struct.get("unreliable_reasons", []))
                return _no_trade_response(
                    unrel_cond,
                    f"Fail-closed NO_TRADE on {profile.canonical_symbol} [{tf_clean}]: {' '.join(unrel_reasons)}",
                    bar_ts=last_ts,
                    last_px=last_close,
                    regime=str(struct.get("regime", "RANGING")),
                    struct_snap=struct,
                    reasons=unrel_reasons,
                )

            mtf_bundles = self.provider.get_multi_timeframe_frames(
                profile.canonical_symbol,
                timeframes=QUOTEX_ANALYSIS_TIMEFRAMES,
                min_required_bars=15,
            )
            mtf = compute_quotex_mtf_confluence(
                mtf_bundles,
                otc_classification=profile.otc_classification,
                reference_cutoff_utc=bar_dt,
            )

            active_policy = {}
            active_policy_version = "v0000_baseline"
            try:
                from intelligence.quotex.quotex_autonomous_controller import QuotexAutonomousDevelopmentController

                auto_c = QuotexAutonomousDevelopmentController(
                    provider=self.provider,
                    research_root=self.models_dir.parent,
                )
                active_policy = auto_c.load_active_policy()
                active_policy_version = str(auto_c._load_state().get("active_policy_version", "v0000_baseline"))
            except Exception as exc:
                logger.warning("Failed to load Quotex active research policy for %s: %s", profile.canonical_symbol, exc)
                active_policy = {}
                active_policy_version = "v0000_baseline"

            outcome_shrink = 0.0
            outcome_min_edge_bump = 0.0
            outcome_notes = []
            priors_snap = None
            acc_dash = None
            oi_snap = {}
            adaptive_mults = None
            track_trust_snap = {}
            trust_eng_ref = None
            cal_drift_info = {}
            try:
                from intelligence.quotex.quotex_accuracy_engine import QuotexAccuracyEngine
                from intelligence.quotex.quotex_adaptive_trust import QuotexAdaptiveTrustEngine
                from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
                from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence

                ev = QuotexOutcomeEvaluator.for_provider(self.provider)
                priors_snap = ev.compute_genuine_outcome_priors(reference_cutoff_utc=bar_dt, persist_snapshot=False)
                acc_dash = QuotexAccuracyEngine(ev).compute_dashboard_metrics(genuine_only=True)
                oi = QuotexOutcomeIntelligence(evaluator=ev, provider=self.provider, research_root=self.models_dir.parent)
                oi_snap = oi.analyze_outcomes(genuine_only=True, reference_cutoff_utc=bar_dt, persist_snapshot=False)
                trust_eng = QuotexAdaptiveTrustEngine(outcome_intel=oi, research_root=self.models_dir.parent)
                trust_eng_ref = trust_eng
                track_trust_snap = trust_eng.compute_track_trust(
                    profile.analysis_track,
                    reference_cutoff_utc=bar_dt,
                    persist=False,
                    outcome_snapshot=oi_snap,
                )
                cal_drift_info = QuotexConfidenceCalibrator.detect_calibration_drift(
                    ev.get_outcomes(),
                    otc_classification=profile.analysis_track,
                    reference_cutoff_utc=bar_dt,
                )
                raw_am = trust_eng.get_effective_expert_multipliers(
                    profile.analysis_track,
                    market_regime=str(struct.get("regime", "RANGING")),
                    reference_cutoff_utc=bar_dt,
                )
                trust_blend = float(active_policy.get("adaptive_trust_blend", 0.70) or 0.70)
                adaptive_mults = {
                    ek: round((1.0 - trust_blend) + trust_blend * float(mv), 4)
                    for ek, mv in raw_am.items()
                }
                trk_reg_key = f"{profile.otc_classification.value}|{struct.get('regime', 'RANGING')}"
                reg_stat = (priors_snap.get("by_track_regime") or {}).get(trk_reg_key)
                if reg_stat and int(reg_stat.get("n", 0)) >= 8:
                    post_wr = float(reg_stat["posterior_win_rate"])
                    if post_wr < 0.47:
                        outcome_shrink = min(0.28, (0.50 - post_wr) * 1.5)
                        outcome_min_edge_bump = 0.03
                        outcome_notes.append(
                            f"Outcome-driven prior shrinkage active ({trk_reg_key}: {reg_stat['empirical_win_rate']*100:.1f}% over n={reg_stat['n']} genuine calls)."
                        )
            except Exception:
                adaptive_mults = None
                track_trust_snap = {}

            mem_engine = QuotexMarketMemoryEngine.for_provider(self.provider)
            pattern_stats = mem_engine.get_pattern_empirical_stats(
                otc_classification=profile.otc_classification,
                query_cutoff_utc=bar_dt,
                genuine_only=True,
            )
            disc_pats: list[dict[str, Any]] = []
            try:
                from intelligence.quotex.quotex_feature_discovery import QuotexFeatureDiscoveryEngine

                disc_pats = list(
                    QuotexFeatureDiscoveryEngine(
                        provider=self.provider,
                        research_root=self.models_dir.parent,
                    )._load_catalog(profile.analysis_track).get("discovered_patterns") or []
                )
            except Exception:
                disc_pats = []

            pattern_summary = QuotexPatternEngine().analyze_patterns(
                df,
                instrument=profile.canonical_symbol,
                timeframe=tf_clean,
                otc_classification=profile.otc_classification,
                provenance_tier=q_rep.provenance_tier,
                structure_snapshot=struct,
                pattern_empirical_stats=pattern_stats,
                mtf_confluence=mtf,
                discovered_patterns=disc_pats,
            )
            mem_vector = extract_market_state_vector(struct, pattern_summary)

        memory_summary = mem_engine.retrieve_similar_states(
            otc_classification=profile.otc_classification,
            state_vector=mem_vector,
            query_cutoff_utc=bar_dt,
            timeframe=tf_clean,
            horizon=hz_clean,
            genuine_only=True,
            volatility_state=str(struct.get("volatility_transition", "")),
            liquidity_state=str(struct.get("liquidity_state", "")),
            mtf_confluence_state=str(mtf.get("confluence_state", "")),
        )

        # 3. Try isolated Quotex-specific ML (specialist -> track fallback) + Conditional OOS-Verified Neural + Feature Frame
        ml_result: tuple[float, float, str] | None = None
        neural_result: tuple[float, float, float | None, str] | None = None
        feat_df: Any = precomputed.get("feat_df") if cache_hit else None
        features_invalid = not all(
            isinstance(struct.get(k), (int, float)) and math.isfinite(float(struct.get(k, 0.0)))
            for k in ("rsi_14", "atr_14", "ema_20", "momentum_score")
        )
        model_source = f"QUOTEX_MULTI_EXPERT_{profile.analysis_track}"
        if len(df) >= 60 and not features_invalid:
            art = self._try_load_trained_candidate(
                profile.analysis_track,
                tf_clean,
                hz_clean,
                canonical_symbol=profile.canonical_symbol,
            )
            slug_s = "".join(ch if ch.isalnum() else "_" for ch in profile.canonical_symbol).strip("_").lower()
            has_neural = (
                (self.models_dir / f"{profile.analysis_track}_{tf_clean}_{hz_clean}".lower() / "neural").exists()
                or (self.models_dir / f"inst_{slug_s}_{tf_clean}_{hz_clean}".lower() / "neural").exists()
            )
            unsup_exists = (self.models_dir.parent / "unsupervised" / f"unsupervised_{profile.analysis_track.lower()}_bundle.pkl").exists()
            if art is not None or has_neural or unsup_exists:
                if feat_df is None:
                    try:
                        feat_df, f_cols = compute_quotex_feature_frame(df, profile=profile, timeframe=tf_clean, drop_warmup=True)
                        if feat_df is None or feat_df.empty:
                            features_invalid = True
                        elif f_cols:
                            tail_vals = feat_df.iloc[-1][[c for c in f_cols if c in feat_df.columns]].to_numpy(dtype=float)
                            bad_ratio = float((~np.isfinite(tail_vals)).mean()) if tail_vals.size > 0 else 1.0
                            if bad_ratio >= 0.35:
                                features_invalid = True
                    except Exception as exc:
                        logger.warning("Feature calculation failed for %s: %s", profile.canonical_symbol, exc)
                        feat_df = None
                        features_invalid = True
                    if isinstance(precomputed, dict):
                        precomputed["feat_df"] = feat_df
                        precomputed["features_invalid"] = features_invalid
                elif bool(precomputed.get("features_invalid", False)):
                    features_invalid = True
                if not features_invalid and feat_df is not None and not feat_df.empty:
                    if art is not None:
                        ml_result = self._infer_with_trained_bundle(art, feat_df)
                        if ml_result is not None:
                            sp_map = track_trust_snap.get("specialists") if isinstance(track_trust_snap.get("specialists"), dict) else {}
                            sp_trust = sp_map.get(ml_result[2])
                            if isinstance(sp_trust, dict) and sp_trust.get("status") == "DEGRADED" and "INST_" in str(ml_result[2]):
                                outcome_notes.append(
                                    f"Degraded specialist {ml_result[2]} shrunk toward track fallback (recent genuine accuracy dropped)."
                                )
                                p_sp = 0.5 + 0.55 * (float(ml_result[0]) - 0.5)
                                ml_result = (p_sp, max(float(ml_result[1]), 0.12), f"{ml_result[2]}_DEGRADED_SHRUNK")
                            model_source = ml_result[2]
                    neural_result = self._infer_with_neural_bundle(
                        profile.analysis_track,
                        tf_clean,
                        hz_clean,
                        feat_df,
                        canonical_symbol=profile.canonical_symbol,
                    )
                    if neural_result is not None:
                        model_source = f"{model_source}+{neural_result[3]}" if ml_result else neural_result[3]

        # 3B. Stage 12 External Market Intelligence Context (strictly causal, never price substitution)
        if cache_hit:
            ext_ctx = precomputed["ext_ctx"]
        else:
            ext_ctx = {}
            try:
                from intelligence.quotex.quotex_external_context import QuotexExternalContextEngine

                mom_raw = float(struct.get("momentum_score", 0.0) or 0.0)
                c_dir_hint = 1 if mom_raw > 0.15 else (-1 if mom_raw < -0.15 else 0)
                ext_ctx = QuotexExternalContextEngine(
                    research_root=self.models_dir.parent,
                ).get_predictive_context(
                    profile.canonical_symbol,
                    reference_cutoff_utc=bar_dt,
                    candle_direction=c_dir_hint,
                    candle_momentum=mom_raw,
                )
            except Exception as exc:
                logger.warning("External predictive context retrieval failed cleanly for %s: %s", profile.canonical_symbol, exc)
                ext_ctx = {
                    "overall_freshness": "OUTAGE",
                    "provider_failure_count": 1,
                    "context_uncertainty": 1.0,
                    "error": str(exc),
                }
            # Build authoritative lightweight monitoring state causally (distinguishing DATA_DEFECT vs MARKET_SHIFT)
            mon_eval: dict[str, Any] = {
                "features_invalid": bool(features_invalid),
                "stale_series_count": 1 if (q_rep.is_stale or q_rep.data_quality == "STALE") else 0,
                "external_provider_outage": bool(int(ext_ctx.get("provider_failure_count", 0) or 0) > 0 or str(ext_ctx.get("overall_freshness", "")).upper() in ("OUTAGE", "ERROR")),
                "external_context_required_or_outage_critical": bool(profile.analysis_track == "NON_OTC" and str(ext_ctx.get("overall_freshness", "")).upper() in ("OUTAGE", "ERROR")),
                "calibration_deterioration": bool(cal_drift_info.get("calibration_drift_detected", False)),
                "feature_drift_detected": False,
                "prediction_distribution": {"shift_detected": False},
                "horizon_degraded": False,
                "conservative_abstention_recommended": False,
            }
            if len(df) >= 60:
                try:
                    rets_m = df["close"].pct_change().dropna().to_numpy(dtype=float)
                    if len(rets_m) >= 40:
                        sp_r = max(20, len(rets_m) - 20)
                        b_s = max(float(np.std(rets_m[:sp_r])), 1e-6)
                        r_s = float(np.std(rets_m[sp_r:]))
                        d_sc = 0.5 * (abs(float(np.mean(rets_m[sp_r:])) - float(np.mean(rets_m[:sp_r]))) / b_s) + 0.5 * abs(r_s / b_s - 1.0)
                        mon_eval["feature_distribution_drift_score"] = round(float(d_sc), 4)
                        mon_eval["feature_drift_detected"] = bool(d_sc >= 1.25)
                except Exception:
                    pass
            try:
                from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator as _QEv

                rec_p_list = _QEv.for_provider(self.provider).get_predictions(symbol=profile.canonical_symbol, limit=40)
                if len(rec_p_list) >= 12:
                    hp = len(rec_p_list) // 2
                    e_a = sum(1 for pr in rec_p_list[:hp] if str(pr.get("signal", "")).upper() in ("HOLD", "NO_TRADE")) / max(1, hp)
                    l_a = sum(1 for pr in rec_p_list[hp:] if str(pr.get("signal", "")).upper() in ("HOLD", "NO_TRADE")) / max(1, len(rec_p_list) - hp)
                    if abs(l_a - e_a) * 100.0 >= 25.0:
                        mon_eval["prediction_distribution"] = {"shift_detected": True, "shift_pp": round(abs(l_a - e_a) * 100.0, 1)}
            except Exception:
                pass
            if isinstance(monitoring_override, dict):
                mon_eval.update(monitoring_override)
            if isinstance(precomputed, dict):
                precomputed["mon_eval"] = dict(mon_eval)
            if isinstance(precomputed, dict):
                precomputed.update({
                    "initialized": True,
                    "input_symbol": symbol,
                    "timeframe": tf_clean,
                    "stale_after_seconds": stale_after_seconds,
                    "bundle": bundle,
                    "profile": profile,
                    "q_rep": q_rep,
                    "df": df,
                    "data_source_str": data_source_str,
                    "struct": struct,
                    "mtf": mtf,
                    "active_policy": active_policy,
                    "active_policy_version": active_policy_version,
                    "outcome_shrink": outcome_shrink,
                    "outcome_min_edge_bump": outcome_min_edge_bump,
                    "outcome_notes": list(outcome_notes),
                    "priors_snap": priors_snap,
                    "acc_dash": acc_dash,
                    "oi_snap": oi_snap,
                    "adaptive_mults": adaptive_mults,
                    "track_trust_snap": track_trust_snap,
                    "trust_eng_ref": trust_eng_ref,
                    "cal_drift_info": cal_drift_info,
                    "mem_engine": mem_engine,
                    "pattern_summary": pattern_summary,
                    "mem_vector": mem_vector,
                    "feat_df": feat_df,
                    "ext_ctx": ext_ctx,
                })

        # 3C. Stage 13 Contextual Fusion Weights (reusing QuotexAdaptiveTrustEngine)
        from intelligence.quotex.quotex_fusion_engine import QuotexPredictiveFusionEngine

        fusion_engine = QuotexPredictiveFusionEngine(
            trust_engine=trust_eng_ref,
            research_root=self.models_dir.parent,
        )
        fusion_weight_info = fusion_engine.compute_contextual_fusion_weights(
            profile=profile,
            timeframe=tf_clean,
            horizon=hz_clean,
            structure=struct,
            pattern_summary=pattern_summary,
            memory_summary=memory_summary,
            external_context=ext_ctx,
            neural_result=neural_result,
            provenance_tier=q_rep.provenance_tier,
            active_policy=active_policy,
            reference_cutoff_utc=bar_dt,
        )
        eff_fusion_mults = fusion_weight_info.get("multipliers_for_aggregator") or adaptive_mults

        # 4. Phase 3 Multi-Expert Non-Linear Evidence Aggregation & Stage 13/14 Uniform Expert Contract
        agg = QuotexMultiExpertAggregator().evaluate_and_aggregate(
            profile=profile,
            structure=struct,
            mtf_confluence=mtf,
            pattern_summary=pattern_summary,
            memory_summary=memory_summary,
            ml_result=ml_result,
            neural_result=neural_result,
            policy=active_policy,
            adaptive_trust_multipliers=eff_fusion_mults,
            regime_transition_info={
                "regime_transition_state": struct.get("regime_transition_state"),
                "structural_break_detected": struct.get("structural_break_detected"),
            },
            external_context=ext_ctx,
            horizon=hz_clean,
            provenance_tier=q_rep.provenance_tier,
            expert_reliability_meta=fusion_weight_info.get("expert_reliability_meta"),
        )
        if agg.get("dae_anomaly_available") and float(agg.get("dae_anomaly_score", 0.0)) >= 0.99:
            return _no_trade_response(
                "ANOMALY_OOD_BLOCK",
                f"Fail-closed NO_TRADE on {profile.canonical_symbol} [{tf_clean}]: Neural DAE detected extreme out-of-distribution anomaly (score={agg.get('dae_anomaly_score'):.3f}).",
                bar_ts=last_ts,
                last_px=last_close,
                regime=str(struct.get("regime", "RANGING")),
                struct_snap=struct,
                mtf_snap=mtf,
                reasons=["Neural DAE reconstruction anomaly exceeded fail-closed safety ceiling (>= 0.99)."],
            )

        unc = float(agg.get("uncertainty_score", struct.get("structural_uncertainty", 0.5)))
        model_disagree = float(agg.get("expert_disagreement", 0.0))
        regime = str(struct.get("regime", "RANGING"))
        p_up = float(agg.get("net_p_up", agg.get("p_up", 0.5)))

        # Apply causal genuine outcome shrinkage smoothly toward neutral 0.50
        shrink = max(0.32, 1.0 - 0.35 * unc - 0.25 * min(0.5, model_disagree) - outcome_shrink)
        p_up_eff = float(np.clip(0.5 + shrink * (p_up - 0.5), 0.12, 0.88))
        p_dn_eff = float(1.0 - p_up_eff)

        # 4B. Stage 08 Unified Coordination (Unsupervised Discovery + RL Research Policy + Adaptive Trust)
        unified_snap: dict[str, Any] = {}
        try:
            from intelligence.quotex.quotex_unified_orchestrator import QuotexUnifiedLearningOrchestrator

            unified_snap = QuotexUnifiedLearningOrchestrator(
                provider=self.provider,
                research_root=self.models_dir.parent,
            ).evaluate_unified_inference(
                profile=profile,
                structure=struct,
                feat_df=feat_df,
                pred_p_up=p_up_eff,
                pred_edge=abs(p_up_eff - p_dn_eff),
                expert_disagreement=model_disagree,
                dae_anomaly_score=agg.get("dae_anomaly_score") if agg.get("dae_anomaly_available") else None,
                uncertainty_score=unc,
                reference_cutoff_utc=bar_dt,
                external_context=ext_ctx,
            )
            unsup_res = unified_snap.get("unsupervised") or {}
            # Only allow an individually chronologically validated & non-degraded cluster to nudge odds
            if (
                unsup_res.get("available")
                and unsup_res.get("cluster_predictive_utility_verified")
                and unsup_res.get("current_cluster_validated")
            ):
                c_p_up = float(unsup_res.get("cluster_prior_p_up", 0.5))
                if int(unsup_res.get("cluster_sample_n", 0)) >= 10:
                    p_up_eff = float(np.clip(0.88 * p_up_eff + 0.12 * c_p_up, 0.12, 0.88))
                    p_dn_eff = float(1.0 - p_up_eff)
            # Shrink confidence smoothly during unfamiliar, emerging, transitioning, or drifting regimes
            nov_w = float(active_policy.get("unsupervised_novelty_weight", 1.0) or 1.0)
            c_pen = float(unsup_res.get("confidence_penalty", 0.0) or 0.0)
            if (
                unsup_res.get("is_unknown_market_condition")
                or unsup_res.get("emerging_pattern_flag")
                or unsup_res.get("regime_transition_detected")
                or float(unsup_res.get("structural_drift_score", 0.0)) >= 0.45
            ):
                pen = min(0.30, max(0.10, c_pen) * nov_w)
                p_up_eff = float(0.5 + (1.0 - pen) * (p_up_eff - 0.5))
                p_dn_eff = float(1.0 - p_up_eff)
        except Exception:
            unified_snap = {}

        supporting: list[str] = []
        contradictory: list[str] = []

        # Populate transparent supporting and contradictory signals
        mom = float(struct.get("momentum_score", 0.0))
        rev_p = float(struct.get("reversal_probability", 0.0))
        rev_d = int(struct.get("reversal_direction", 0))
        brk = str(struct.get("breakout_state", "NONE"))
        pat = str(struct.get("candle_pattern", "INDECISION"))
        conf_state = str(mtf.get("confluence_state", ""))

        leaning_buy = p_up_eff >= p_dn_eff
        if leaning_buy:
            if mom > 0.2:
                supporting.append(f"Positive momentum score ({mom:+.2f}, RSI={struct['rsi_14']})")
            elif mom < -0.2:
                contradictory.append(f"Underlying momentum remains bearish ({mom:+.2f}, RSI={struct['rsi_14']})")
            if "BULLISH" in brk:
                supporting.append(f"Bullish structural trigger: {brk}")
            elif "BEARISH" in brk:
                contradictory.append(f"Adverse bearish breakout/sweep detected: {brk}")
            if "BULLISH" in conf_state:
                supporting.append(f"Multi-timeframe confluence: {conf_state} ({mtf['available_count']} TFs)")
            elif "BEARISH" in conf_state or "CONFLICT" in conf_state:
                contradictory.append(f"Multi-timeframe tension: {conf_state}")
            if rev_d < 0 and rev_p > 0.55:
                contradictory.append(f"Exhaustion/reversal risk against UP (P_rev={rev_p:.2f})")
            elif rev_d > 0 and rev_p > 0.45:
                supporting.append(f"Bullish reversal rejection setup ({pat}, P_rev={rev_p:.2f})")
        else:
            if mom < -0.2:
                supporting.append(f"Bearish momentum score ({mom:+.2f}, RSI={struct['rsi_14']})")
            elif mom > 0.2:
                contradictory.append(f"Underlying momentum remains bullish ({mom:+.2f}, RSI={struct['rsi_14']})")
            if "BEARISH" in brk:
                supporting.append(f"Bearish structural trigger: {brk}")
            elif "BULLISH" in brk:
                contradictory.append(f"Adverse bullish breakout/sweep detected: {brk}")
            if "BEARISH" in conf_state:
                supporting.append(f"Multi-timeframe confluence: {conf_state} ({mtf['available_count']} TFs)")
            elif "BULLISH" in conf_state or "CONFLICT" in conf_state:
                contradictory.append(f"Multi-timeframe tension: {conf_state}")
            if rev_d > 0 and rev_p > 0.55:
                contradictory.append(f"Exhaustion/reversal risk against DOWN (P_rev={rev_p:.2f})")
            elif rev_d < 0 and rev_p > 0.45:
                supporting.append(f"Bearish reversal rejection setup ({pat}, P_rev={rev_p:.2f})")

        if not q_rep.has_genuine_volume:
            contradictory.append("Volume absent in Quotex export (OHLC-only structural analysis; L2 depth unavailable).")
        if not q_rep.is_genuine_market_data:
            contradictory.append(
                f"Non-genuine dataset provenance [{q_rep.provenance_tier}]: {q_rep.provenance_detail or 'Test fixture / unknown origin'}. Excluded from real outcome learning."
            )
        if q_rep.gap_count > 0:
            contradictory.append(f"Dataset contains {q_rep.gap_count} interval timestamp gap(s).")
        if struct.get("unreliable_condition") == "SESSION_ROLLOVER_ILLIQUID":
            contradictory.append("FX rollover window (21:00–22:15 UTC): thinner interbank liquidity and wider spread sensitivity.")
        if struct.get("macro_caution_flag"):
            contradictory.append("Scheduled high-impact macro release window (US NFP First-Friday UTC): elevated Non-OTC whipsaw hazard.")
        if float(struct.get("regime_stability_score", 0.7)) < 0.45:
            contradictory.append(
                f"Low regime stability ({struct.get('regime_stability_score')}; {struct.get('regime_flip_count_12', 0)} flips in 12 bars)."
            )
        if pattern_summary.get("dominant_pattern_ids"):
            pat_txt = ", ".join(pattern_summary["dominant_pattern_ids"][:3])
            if (leaning_buy and pattern_summary.get("net_pattern_bias", 0.0) > 0.12) or ((not leaning_buy) and pattern_summary.get("net_pattern_bias", 0.0) < -0.12):
                supporting.append(f"Pattern confluence: {pat_txt} (bias={pattern_summary.get('net_pattern_bias'):+.2f})")
            elif abs(float(pattern_summary.get("net_pattern_bias", 0.0))) > 0.15:
                contradictory.append(f"Opposing structural patterns: {pat_txt} (bias={pattern_summary.get('net_pattern_bias'):+.2f})")
        if float(memory_summary.get("effective_sample_size", 0.0)) >= 3.0:
            mem_bias = float(memory_summary.get("memory_edge_bias", 0.0))
            mem_line = (
                f"Historical memory ({profile.otc_classification.value}): n={memory_summary.get('match_count', 0)}, "
                f"ESS={memory_summary.get('effective_sample_size', 0.0):.1f}, UP={memory_summary.get('up_prob', 0.5)*100:.0f}% / DOWN={memory_summary.get('down_prob', 0.5)*100:.0f}%"
            )
            if (leaning_buy and mem_bias > 0.08) or ((not leaning_buy) and mem_bias < -0.08):
                supporting.append(mem_line)
            elif abs(mem_bias) > 0.10:
                contradictory.append(mem_line)
        if agg.get("dissenting_experts"):
            contradictory.append(
                f"Expert dissent: {', '.join(agg['dissenting_experts'])} vs aligned {', '.join(agg.get('aligned_experts', [])) or 'NONE'}."
            )
        for u_caut in unified_snap.get("unified_cautions", []) or []:
            if u_caut not in contradictory:
                contradictory.append(str(u_caut))
        rl_snap = unified_snap.get("rl") if isinstance(unified_snap.get("rl"), dict) else {}
        rl_abstain_guard = False
        if rl_snap.get("available"):
            if rl_snap.get("should_abstain"):
                rl_w = float(active_policy.get("rl_abstain_influence", 1.0) or 1.0)
                contradictory.append(
                    f"RL research policy suggests ABSTAIN_WAIT ({rl_snap.get('rationale', 'Wait for cleaner edge')})."
                )
                if rl_snap.get("rl_improved_over_baseline") and abs(p_up_eff - p_dn_eff) < (0.14 + 0.04 * rl_w):
                    rl_abstain_guard = True
            elif rl_snap.get("recommended_horizon"):
                supporting.append(
                    f"RL policy recommends {rl_snap.get('recommended_action')} (horizon={rl_snap.get('recommended_horizon')})."
                )
        contradictory.extend(outcome_notes)
        for ext_s in ext_ctx.get("supporting_context_notes", []) or []:
            if ext_s not in supporting:
                supporting.append(str(ext_s))
        for ext_c in ext_ctx.get("caution_context_notes", []) or []:
            if ext_c not in contradictory:
                contradictory.append(str(ext_c))

        ext_ev_info = ext_ctx.get("economic_events") if isinstance(ext_ctx.get("economic_events"), dict) else {}
        ext_event_hazard = bool(
            ext_ctx.get("recommended_context_signal") == "NO_TRADE"
            or float(ext_ev_info.get("event_risk_score", 0.0) or 0.0) >= 0.70
            or ext_ctx.get("volatility_context") == "CRISIS_VOL_SHOCK"
        )
        ext_conflict = ext_ctx.get("candle_vs_external_agreement") == "CONFLICTING"

        edge = abs(p_up_eff - p_dn_eff)
        unsup_snap_now = unified_snap.get("unsupervised") if isinstance(unified_snap.get("unsupervised"), dict) else {}
        is_unfamiliar_persistent = bool(
            unsup_snap_now.get("unfamiliar_severity") == "PERSISTENT_UNFAMILIAR_REGIME"
            or (
                unsup_snap_now.get("is_unknown_market_condition")
                and float(unsup_snap_now.get("structural_drift_score", 0.0) or 0.0) >= 0.45
            )
        )
        structural_break_active = bool(struct.get("structural_break_detected", False))
        base_min_edge = float(
            active_policy.get("otc_min_edge", 0.14)
            if profile.otc_classification == QuotexOTCClassification.OTC
            else active_policy.get("non_otc_min_edge", 0.11)
        )
        side_offset = float(active_policy.get("buy_edge_offset", 0.0) if leaning_buy else active_policy.get("sell_edge_offset", 0.0))
        min_edge_for_call = max(0.06, base_min_edge + side_offset + outcome_min_edge_bump)
        if struct.get("unreliable_condition") == "SESSION_ROLLOVER_ILLIQUID":
            min_edge_for_call += 0.04
        if structural_break_active or is_unfamiliar_persistent:
            min_edge_for_call += 0.05

        # Stage 13 Contradiction Engine & Leak-Free Calibration Preview + Intelligent Abstention
        contradiction_report = fusion_engine.analyze_contradictions(
            symbol=profile.canonical_symbol,
            profile=profile,
            agg=agg,
            structure=struct,
            mtf_confluence=mtf,
            pattern_summary=pattern_summary,
            external_context=ext_ctx,
            unified_snap=unified_snap,
            data_quality_report=q_rep,
        )
        raw_dir_call = "BUY" if p_up_eff > p_dn_eff else "SELL"
        cal_preview = QuotexConfidenceCalibrator().calibrate_decision(
            instrument=profile.canonical_symbol,
            otc_classification=profile.otc_classification.value,
            market_regime=regime,
            prediction_horizon=hz_clean,
            signal_direction=raw_dir_call,
            raw_buy_prob=p_up_eff,
            raw_sell_prob=p_dn_eff,
            priors_snapshot=priors_snap,
            accuracy_dashboard=acc_dash,
            cutoffs_utc=bar_dt,
        )
        if cal_drift_info.get("calibration_drift_detected"):
            cal_preview["calibration_drift_detected"] = True
            drift_d = float(cal_drift_info.get("drift_damping", 0.85) or 0.85)
            cal_preview["calibrated_confidence"] = round(0.50 + drift_d * max(0.0, float(cal_preview["calibrated_confidence"]) - 0.50), 4)
            cal_preview["calibrated_confidence_pct"] = int(round(float(cal_preview["calibrated_confidence"]) * 100.0))

        mon_for_hz = dict((precomputed.get("mon_eval") if cache_hit and isinstance(precomputed, dict) else locals().get("mon_eval")) or {})
        mon_for_hz["features_invalid"] = bool(features_invalid or mon_for_hz.get("features_invalid", False))
        hz_trk_oi = ((oi_snap.get("tracks") or {}).get(profile.analysis_track) or {}).get("by_horizon") or {}
        hz_oi_entry = hz_trk_oi.get(hz_clean) if isinstance(hz_trk_oi.get(hz_clean), dict) else {}
        if hz_oi_entry and int(hz_oi_entry.get("n_resolved", 0) or 0) >= 6:
            hz_acc_val = hz_oi_entry.get("directional_accuracy_pct")
            if hz_acc_val is not None and float(hz_acc_val) < 48.0:
                mon_for_hz["horizon_degraded"] = True
        if isinstance(monitoring_override, dict):
            mon_for_hz.update(monitoring_override)

        decision_opt = fusion_engine.evaluate_decision_and_abstention(
            bar_count=len(df),
            p_up_eff=p_up_eff,
            p_dn_eff=p_dn_eff,
            min_edge_for_call=min_edge_for_call,
            structure=struct,
            contradiction_report=contradiction_report,
            calibration_info=cal_preview,
            external_context=ext_ctx,
            unified_snap=unified_snap,
            monitoring_info=mon_for_hz,
            expert_disagreement=model_disagree,
            dae_score=agg.get("dae_anomaly_score") if agg.get("dae_anomaly_available") else None,
            data_quality_report=q_rep,
        )
        signal = str(decision_opt["recommended_signal"])
        abstention_reason = str(decision_opt["decision_rationale"]) if signal in ("HOLD", "NO_TRADE") else ""
        if abstention_reason and abstention_reason not in contradictory:
            contradictory.append(abstention_reason)
        if contradiction_report.get("conflicts"):
            for cf in contradiction_report["conflicts"][:3]:
                msg_c = f"[{cf['severity']}] {cf['description']}"
                if msg_c not in contradictory:
                    contradictory.append(msg_c)

        if signal in ("HOLD", "NO_TRADE"):
            cal_info = QuotexConfidenceCalibrator().calibrate_decision(
                instrument=profile.canonical_symbol,
                otc_classification=profile.otc_classification.value,
                market_regime=regime,
                prediction_horizon=hz_clean,
                signal_direction=signal,
                raw_buy_prob=p_up_eff,
                raw_sell_prob=p_dn_eff,
                priors_snapshot=priors_snap,
                accuracy_dashboard=acc_dash,
                cutoffs_utc=bar_dt,
            )
            if cal_drift_info.get("calibration_drift_detected"):
                cal_info["calibration_drift_detected"] = True
        else:
            cal_info = cal_preview
            # Enforce post-calibration decision consistency: never allow BUY/SELL to contradict calibrated probs
            cal_b_chk = float(cal_info.get("calibrated_buy_prob", 0.5) or 0.5)
            cal_s_chk = float(cal_info.get("calibrated_sell_prob", 0.5) or 0.5)
            cal_c_chk = float(cal_info.get("calibrated_confidence", 0.5) or 0.5)
            flipped_dir = (signal == "BUY" and cal_b_chk <= cal_s_chk) or (signal == "SELL" and cal_s_chk <= cal_b_chk)
            weak_cal_spread = abs(cal_b_chk - cal_s_chk) < 0.04 or cal_c_chk < 0.52
            if flipped_dir or weak_cal_spread:
                signal = "HOLD"
                decision_opt["recommended_signal"] = "HOLD"
                decision_opt["decision_category"] = "UNRELIABLE_CALIBRATION"
                decision_opt["deterioration_classification"] = "CALIBRATION_DRIFT"
                decision_opt["abstained"] = True
                abstention_reason = (
                    "Post-calibration consistency gate enforced HOLD (calibrated probabilities narrowed or flipped side)."
                )
                decision_opt["decision_rationale"] = abstention_reason
                decision_opt["abstention_reasons"] = [abstention_reason]
                if abstention_reason not in contradictory:
                    contradictory.append(abstention_reason)
                cal_info = QuotexConfidenceCalibrator().calibrate_decision(
                    instrument=profile.canonical_symbol,
                    otc_classification=profile.otc_classification.value,
                    market_regime=regime,
                    prediction_horizon=hz_clean,
                    signal_direction="HOLD",
                    raw_buy_prob=p_up_eff,
                    raw_sell_prob=p_dn_eff,
                    priors_snapshot=priors_snap,
                    accuracy_dashboard=acc_dash,
                    cutoffs_utc=bar_dt,
                )

        p_up_cal = float(cal_info["calibrated_buy_prob"])
        p_dn_cal = float(cal_info["calibrated_sell_prob"])
        conf_val = float(cal_info["calibrated_confidence"])
        conf_pct = int(cal_info["calibrated_confidence_pct"])
        if signal == "NO_TRADE":
            p_up_cal = 0.0
            p_dn_cal = 0.0
            conf_val = 0.0
            conf_pct = 0
            conf_tier = "INSUFFICIENT"
            hold_prob = 1.0
        else:
            dom_prob = max(p_up_cal, p_dn_cal)
            hold_prob = round(float(max(0.05, min(0.75, 1.0 - abs(p_up_cal - p_dn_cal) * 1.4))), 4) if signal == "HOLD" else round(float(max(0.05, (1.0 - dom_prob) * 0.4)), 4)
            if signal == "HOLD":
                conf_tier = "LOW"
            elif conf_val >= 0.66 and unc < 0.55 and len(contradictory) <= 1 and bool(cal_info.get("calibration_reliable")):
                conf_tier = "HIGH"
            elif conf_val >= 0.57:
                conf_tier = "MODERATE"
            else:
                conf_tier = "LOW"

        exp_move_band = round(float(struct.get("natr_14_pct", 0.0)) * math.sqrt(max(1, hz_bars)), 3)
        aleatoric_u = 1.0 if signal == "NO_TRADE" else float(agg.get("aleatoric_uncertainty", round(float(np.clip(2.0 * min(p_up_cal, p_dn_cal), 0.0, 1.0)), 3)))
        epistemic_u = 1.0 if signal == "NO_TRADE" else float(agg.get("epistemic_uncertainty", round(float(np.clip(0.5 * unc + 0.5 * min(1.0, model_disagree * 2.5), 0.0, 1.0)), 3)))
        advisory_verdict = (
            "ABSTAIN_FAIL_CLOSED"
            if signal == "NO_TRADE"
            else (
                "ABSTAIN_RISK"
                if signal == "HOLD" or len(contradictory) >= 3 or struct.get("unreliable_condition") == "SESSION_ROLLOVER_ILLIQUID"
                else ("CAUTION" if contradictory else "ALIGNED")
            )
        )

        # Stage 10 Evidence-Grounded Prediction Explanation Breakdown
        inf_beh = struct.get("inferred_candle_behavior") if isinstance(struct.get("inferred_candle_behavior"), dict) else {}
        explanation_breakdown = {
            "decision": signal,
            "confidence_pct": conf_pct,
            "confidence_tier": conf_tier,
            "horizon_selected": hz_clean,
            "contributing_experts": list(agg.get("active_experts") or []),
            "aligned_experts": list(agg.get("aligned_experts") or []),
            "dissenting_experts": list(agg.get("dissenting_experts") or []),
            "expert_disagreement": round(model_disagree, 4),
            "market_phase_state": struct.get("market_phase_state", "UNKNOWN"),
            "observed_vs_inferred_liquidity": (
                f"{inf_beh.get('inferred_liquidity_state', struct.get('liquidity_state', 'NORMAL'))} "
                f"({inf_beh.get('liquidity_inference_basis', 'CANDLE_ONLY_OHLC_INFERENCE_NO_L2_DEPTH')})"
            ),
            "relevant_patterns": list(pattern_summary.get("dominant_pattern_ids") or []),
            "mtf_relationship": mtf.get("htf_vs_ltf_relationship", conf_state or "SINGLE_TIMEFRAME_ONLY"),
            "mtf_supportive_timeframes": list(mtf.get("supportive_timeframes") or []),
            "mtf_contradictory_timeframes": list(mtf.get("contradictory_timeframes") or []),
            "regime": regime,
            "regime_transition_state": struct.get("regime_transition_state", "STABLE_REGIME"),
            "is_unfamiliar_regime": bool(unsup_snap_now.get("is_unknown_market_condition", False) or structural_break_active),
            "unfamiliar_severity": unsup_snap_now.get("unfamiliar_severity", "FAMILIAR"),
            "remaining_uncertainty": {
                "aleatoric": round(aleatoric_u, 4),
                "epistemic": round(epistemic_u, 4),
                "total": round(unc, 4),
            },
            "external_context_summary": {
                "overall_freshness": ext_ctx.get("overall_freshness", "UNAVAILABLE"),
                "volatility_context": ext_ctx.get("volatility_context", "UNKNOWN"),
                "candle_vs_external_agreement": ext_ctx.get("candle_vs_external_agreement", "UNAVAILABLE"),
                "directional_bias_score": ext_ctx.get("directional_bias_score", 0.0),
                "macro_event_state": ext_ev_info.get("macro_event_state", "UNKNOWN"),
                "event_risk_score": ext_ev_info.get("event_risk_score", 0.0),
                "otc_isolated_context_only": bool((ext_ctx.get("identity") or {}).get("otc_isolated_context_only", profile.is_otc)),
            },
            "fusion_explanation": fusion_engine.build_grounded_explanation(
                symbol=profile.canonical_symbol,
                timeframe=tf_clean,
                horizon=hz_clean,
                signal=signal,
                p_buy_cal=p_up_cal,
                p_sell_cal=p_dn_cal,
                confidence_pct=conf_pct,
                confidence_tier=conf_tier,
                regime=regime,
                provenance_tier=q_rep.provenance_tier,
                agg=agg,
                weight_info=fusion_weight_info,
                contradiction_report=contradiction_report,
                calibration_info=cal_info,
                decision_opt=decision_opt,
                external_context=ext_ctx,
                uncertainty_score=unc,
            ),
            "abstention_reason": abstention_reason if signal in ("HOLD", "NO_TRADE") else "",
        }
        cal_ver = f"{cal_info.get('calibration_source', 'RAW')}:n{int(cal_info.get('calibration_sample_n', 0) or 0)}"
        rl_snap_now = unified_snap.get("rl") if isinstance(unified_snap.get("rl"), dict) else {}
        unsup_ver_tag = str(
            unsup_snap_now.get("outcome_cluster_status")
            or ("VALIDATED" if unsup_snap_now.get("current_cluster_validated") else ("UNAVAILABLE" if not unsup_snap_now.get("available") else "RESEARCH_ACTIVE"))
        )
        rl_ver_tag = str(rl_snap_now.get("status") or rl_snap_now.get("trajectory_source") or ("ACTIVE" if rl_snap_now.get("available") else "UNAVAILABLE"))
        comp_versions = {
            "prediction_engine": "STAGE18-QX-PRED-v2.3",
            "feature_schema": str(QUOTEX_FEATURE_SCHEMA_VERSION),
            "fusion_schema": "QUOTEX-FUSION-v2.0",
            "candidate_policy_version": str(active_policy_version),
            "supervised_model_version": str(model_source),
            "calibration_version": cal_ver,
            "unsupervised_cluster_version": f"{profile.analysis_track}:{unsup_ver_tag}",
            "rl_policy_version": f"{profile.analysis_track}:{rl_ver_tag}",
        }
        explanation_breakdown["component_versions"] = dict(comp_versions)
        explanation_breakdown["deterioration_classification"] = str(decision_opt.get("deterioration_classification", "NONE"))
        explanation_breakdown["monitoring_governed"] = bool(decision_opt.get("monitoring_governed", False))
        eq_baseline = fusion_engine.build_equal_weight_baseline(agg)
        fusion_payload = {
            "schema_version": "QUOTEX-FUSION-v2.0",
            "decision_category": decision_opt["decision_category"],
            "deterioration_classification": str(decision_opt.get("deterioration_classification", "NONE")),
            "monitoring_governed": bool(decision_opt.get("monitoring_governed", False)),
            "decision_rationale": decision_opt["decision_rationale"],
            "abstained": bool(decision_opt["abstained"]),
            "component_versions": dict(comp_versions),
            "equal_weight_baseline": eq_baseline,
            "contextual_weights": fusion_weight_info,
            "contradiction_report": contradiction_report,
            "calibration_drift": cal_drift_info,
            "grounded_explanation": explanation_breakdown["fusion_explanation"],
        }
        if record_telemetry:
            fusion_engine.record_fusion_decision(
                symbol=profile.canonical_symbol,
                horizon=hz_clean,
                signal=signal,
                decision_category=str(decision_opt["decision_category"]),
                expert_disagreement=model_disagree,
                calibration_reliable=bool(cal_info.get("calibration_reliable", False)),
                confidence_pct=conf_pct,
                p_buy_cal=p_up_cal,
            )
        pats_disp = ", ".join(explanation_breakdown["relevant_patterns"]) if explanation_breakdown["relevant_patterns"] else "NONE"
        dis_disp = ", ".join(explanation_breakdown["dissenting_experts"]) if explanation_breakdown["dissenting_experts"] else "NONE"
        explanation = (
            f"{profile.canonical_symbol} [{tf_clean} -> {hz_clean}] {signal} ({conf_tier} {conf_pct}%): "
            f"Phase={explanation_breakdown['market_phase_state']} | "
            f"Regime={regime}/{explanation_breakdown['regime_transition_state']} "
            f"(Unfamiliar={explanation_breakdown['is_unfamiliar_regime']}); "
            f"MTF={explanation_breakdown['mtf_relationship']} "
            f"(agree={explanation_breakdown['mtf_supportive_timeframes']}, dissent_tf={explanation_breakdown['mtf_contradictory_timeframes']}); "
            f"Patterns=[{pats_disp}]; Experts aligned={explanation_breakdown['aligned_experts']}, "
            f"dissent=[{dis_disp}]; Liquidity={explanation_breakdown['observed_vs_inferred_liquidity']}; "
            f"Unc(A/E)={aleatoric_u:.2f}/{epistemic_u:.2f}; "
            + (f"Abstention={abstention_reason}; " if abstention_reason else "")
            + f"P(BUY)={p_up_cal*100:.1f}%, P(SELL)={p_dn_cal*100:.1f}% [Execution QUARANTINED]."
        )

        return QuotexPredictionOutput(
            prediction_id=f"qx_pred_{uuid.uuid4().hex[:12]}",
            instrument=profile.canonical_symbol,
            data_source=data_source_str,
            source_class=q_rep.source_class,
            freshness_state=q_rep.freshness_state,
            otc_classification=profile.otc_classification.value,
            market_classification=profile.market_classification,
            market_status="IMPORTED_HISTORICAL",
            prediction_timestamp_utc=pred_now.isoformat(),
            bar_timestamp_utc=last_ts,
            timeframe=tf_clean,
            prediction_horizon=hz_clean,
            horizon_bars=hz_bars,
            expected_expiry_utc=expiry_dt.isoformat(),
            signal=signal,
            buy_probability=round(p_up_cal, 4),
            sell_probability=round(p_dn_cal, 4),
            hold_probability=hold_prob,
            confidence=conf_val,
            confidence_pct=conf_pct,
            confidence_tier=conf_tier,
            market_regime=regime,
            supporting_signals=supporting,
            contradictory_signals=contradictory,
            data_quality=q_rep.data_quality,
            prediction_explanation=explanation,
            entry_price=round(last_close, 6),
            is_live_verified=False,
            execution_prohibited=True,
            actionable_execution="NO-TRADE (QUARANTINED)",
            model_source=model_source,
            feature_schema_version=QUOTEX_FEATURE_SCHEMA_VERSION,
            has_genuine_volume=q_rep.has_genuine_volume,
            provenance_tier=q_rep.provenance_tier,
            is_genuine_market_data=q_rep.is_genuine_market_data,
            provenance_detail=q_rep.provenance_detail,
            market_condition=str(struct.get("unreliable_condition", "NORMAL")),
            liquidity_state=str(struct.get("liquidity_state", "NORMAL")),
            regime_stability_score=float(struct.get("regime_stability_score", 0.5) or 0.5),
            volatility_transition=str(struct.get("volatility_transition", "STABLE_VOLATILITY")),
            expected_move_atr_band_pct=exp_move_band,
            aleatoric_uncertainty=aleatoric_u,
            epistemic_uncertainty=epistemic_u,
            advisory_context={
                "verdict": advisory_verdict,
                "reasons": contradictory[:5],
                "session_window": struct.get("session_window", "UNKNOWN"),
                "external_context_agreement": ext_ctx.get("candle_vs_external_agreement", "UNAVAILABLE"),
                "external_context_risk": round(float(ext_ev_info.get("event_risk_score", 0.0) or 0.0), 4),
                "trade_authorized": False,
                "can_override_risk": False,
                "can_modify_position_size": False,
            },
            structure_snapshot=struct,
            mtf_confluence=mtf,
            market_patterns=pattern_summary,
            market_memory=memory_summary,
            market_memory_vector=mem_vector,
            dominant_pattern_ids=list(pattern_summary.get("dominant_pattern_ids") or []),
            multi_expert_summary=agg,
            calibration_info=cal_info,
            unified_intelligence=unified_snap,
            external_context=ext_ctx,
            fusion_intelligence=fusion_payload,
            explanation_breakdown=explanation_breakdown,
            observation_timestamp_utc=last_ts,
            reference_cutoff_utc=bar_dt.isoformat(),
            data_provenance={
                "provenance_tier": q_rep.provenance_tier,
                "source_class": q_rep.source_class,
                "freshness_state": q_rep.freshness_state,
                "is_genuine_market_data": q_rep.is_genuine_market_data,
                "detail": q_rep.provenance_detail,
            },
            raw_buy_probability=float(cal_info.get("raw_model_buy_prob", round(p_up_eff, 4))),
            raw_sell_probability=float(cal_info.get("raw_model_sell_prob", round(p_dn_eff, 4))),
            calibration_uncertainty=float(cal_info.get("calibration_uncertainty", 1.0)),
            observed_directional_accuracy_pct=cal_info.get("observed_directional_accuracy_pct"),
            accuracy_ci_95_pct=(
                list(cal_info["accuracy_ci_95_pct"])
                if isinstance(cal_info.get("accuracy_ci_95_pct"), (list, tuple))
                else None
            ),
            expert_reliability_summary=dict(fusion_weight_info.get("expert_reliability_meta") or {}),
            decision_confidence=float(cal_info.get("decision_confidence", conf_val)),
            abstention_reason=abstention_reason,
            component_versions=comp_versions,
        )

    def predict_multi_horizon(
        self,
        symbol: str,
        *,
        timeframe: str = "5m",
        horizons: tuple[str, ...] = ("5m", "15m", "30m", "1h"),
        stale_after_seconds: float | None = None,
        now_utc: datetime | None = None,
        existing_horizon_predictions: dict[str, dict[str, Any]] | None = None,
        record_telemetry: bool = False,
    ) -> dict[str, Any]:
        """Generate independent Quotex predictions per horizon without duplicated base computation."""
        per_hz: dict[str, dict[str, Any]] = {}
        buy_votes = 0
        sell_votes = 0
        dir_count = 0
        shared_ctx: dict[str, Any] = {}
        existing_map = existing_horizon_predictions if isinstance(existing_horizon_predictions, dict) else {}

        for idx, hz in enumerate(horizons):
            if hz in existing_map and isinstance(existing_map[hz], dict):
                hz_dict = dict(existing_map[hz])
            else:
                out = self.predict(
                    symbol,
                    timeframe=timeframe,
                    horizon=hz,
                    stale_after_seconds=stale_after_seconds,
                    now_utc=now_utc,
                    record_telemetry=bool(record_telemetry and idx == 0 and not existing_map),
                    precomputed=shared_ctx,
                )
                hz_dict = out.to_dict()
            per_hz[hz] = hz_dict
            sig = str(hz_dict.get("signal", "HOLD"))
            if sig == "BUY":
                buy_votes += 1
                dir_count += 1
            elif sig == "SELL":
                sell_votes += 1
                dir_count += 1

        if dir_count == 0:
            hz_cons = "NEUTRAL_OR_UNAVAILABLE"
            agreement = 0.0
        else:
            dom = max(buy_votes, sell_votes)
            agreement = round(dom / dir_count, 3)
            if dom == dir_count and dir_count >= 2:
                hz_cons = "HORIZONS_ALIGNED_BULLISH" if buy_votes > sell_votes else "HORIZONS_ALIGNED_BEARISH"
            elif agreement >= 0.66:
                hz_cons = "HORIZONS_MOSTLY_BULLISH" if buy_votes > sell_votes else "HORIZONS_MOSTLY_BEARISH"
            else:
                hz_cons = "HORIZON_DIVERGENCE"

        hz_intel: dict[str, Any] = {}
        try:
            first_d = next(iter(per_hz.values()), {})
            struct_ref = first_d.get("structure_snapshot") if isinstance(first_d.get("structure_snapshot"), dict) else {}
            if struct_ref.get("sufficient_data"):
                from intelligence.quotex.quotex_outcome_evaluator import QuotexOutcomeEvaluator
                from intelligence.quotex.quotex_outcome_intelligence import QuotexOutcomeIntelligence

                if shared_ctx.get("initialized"):
                    priors_snap = shared_ctx.get("priors_snap") or {}
                    oi_snap = shared_ctx.get("oi_snap") or {}
                else:
                    ev = QuotexOutcomeEvaluator.for_provider(self.provider)
                    bar_s = str(first_d.get("bar_timestamp_utc") or "")
                    cutoff = datetime.fromisoformat(bar_s.replace("Z", "+00:00")).astimezone(UTC) if bar_s else None
                    priors_snap = ev.compute_genuine_outcome_priors(reference_cutoff_utc=cutoff, persist_snapshot=False)
                    oi = QuotexOutcomeIntelligence(evaluator=ev, provider=self.provider, research_root=self.models_dir.parent)
                    oi_snap = oi.analyze_outcomes(genuine_only=True, reference_cutoff_utc=cutoff, persist_snapshot=False)
                trk_key = str(first_d.get("otc_classification", "NON_OTC")).upper()
                res_hz_map = ((oi_snap.get("tracks") or {}).get(trk_key) or {}).get("by_horizon") or {}
                rl_rec = (
                    (first_d.get("unified_intelligence") or {}).get("rl")
                    if isinstance(first_d.get("unified_intelligence"), dict)
                    else None
                )
                hz_intel = QuotexHorizonIntelligence().evaluate_horizons(
                    instrument=str(first_d.get("instrument", symbol)),
                    timeframe=str(timeframe).lower(),
                    otc_classification=trk_key,
                    structure_snapshot=struct_ref,
                    horizon_predictions=per_hz,
                    horizon_priors=priors_snap.get("by_track_tf_horizon"),
                    resolved_horizon_metrics=res_hz_map,
                    rl_recommendation=rl_rec,
                    candidate_horizons=tuple(horizons),
                )
        except Exception:
            hz_intel = {}

        all_hz_abstained = (dir_count == 0)
        mh_abstain = bool(hz_intel.get("should_abstain", False) or all_hz_abstained)
        mh_abs_reason = str(hz_intel.get("abstention_reason") or ("All evaluated horizons abstained (HOLD/NO_TRADE)." if all_hz_abstained else ""))
        return {
            "instrument": next(iter(per_hz.values()), {}).get("instrument", symbol),
            "timeframe": str(timeframe).lower(),
            "horizons": list(horizons),
            "horizon_consistency": hz_cons,
            "directional_agreement_ratio": agreement,
            "should_abstain": mh_abstain,
            "abstention_reason": mh_abs_reason,
            "recommended_optimal_horizon": hz_intel.get("recommended_horizon", next(iter(horizons), "15m")),
            "best_structural_horizon": hz_intel.get("best_structural_horizon", next(iter(horizons), "15m")),
            "horizon_intelligence": hz_intel,
            "predictions_by_horizon": per_hz,
        }
