"""Quotex Isolated Reinforcement-Learning Research Intelligence (Phase 3).

Provides strictly causal, track-isolated RL policy research for JARVIS Quotex:
- Permanent execution quarantine (`execution_quarantined=True`, zero order authority,
  never overrides `RiskEngine`, never auto-promotes models).
- Strict `OTC` vs `NON_OTC` track isolation persisted under `research_root / "rl"`
  (`rl_otc_policy.json`, `rl_non_otc_policy.json`) guarded by
  `assert_isolated_storage_write`.
- Anti-hacking causal reward shaping (`compute_step_reward`) balancing asymmetric loss
  aversion against missed-opportunity cost so neither 100%-ABSTAIN hacking nor blind
  overtrading is rewarded.
- Dual RL architectures inside `QuotexRLResearchEngine`:
  1. Disjoint `LinUCB` contextual bandit on a compact 10-dim bounded context vector.
  2. Conservative `DoubleQ` learning on discrete `(regime, vol, conf, novelty)` buckets
     with `-0.25 / sqrt(N(s, a) + 1)` visit penalty, augmented by a Ridge Fitted-Q
     linear approximator when training trajectory count >= 120.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
from pathlib import Path
import threading
from typing import Any

import numpy as np
import pandas as pd

from core.config import settings
from core.logging import get_logger
from core.storage_paths import (
    assert_isolated_storage_write,
    get_research_dir,
    get_storage_root,
    resolve_default_research_root,
)
from intelligence.quotex.quotex_features import parse_quotex_horizon_bars
from intelligence.quotex.quotex_instruments import QuotexOTCClassification

logger = get_logger("quotex_rl_agent")

DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"
QUOTEX_RL_POLICY_SCHEMA_VERSION = "QUOTEX-RL-POLICY-v2.0"
EXECUTION_QUARANTINED = True

QUOTEX_RL_ACTIONS: tuple[str, ...] = (
    "ABSTAIN_WAIT",
    "PREDICT_5M",
    "PREDICT_15M",
    "PREDICT_30M",
    "PREDICT_1H",
)

ACTION_TO_HORIZON: dict[str, str | None] = {
    "ABSTAIN_WAIT": None,
    "PREDICT_5M": "5m",
    "PREDICT_15M": "15m",
    "PREDICT_30M": "30m",
    "PREDICT_1H": "1h",
}

RL_CONTEXT_FEATURE_NAMES: tuple[str, ...] = (
    "bias",
    "trend_dir",
    "edge",
    "stability",
    "vol_norm",
    "rsi_ext",
    "is_otc",
    "unsup_novelty",
    "spread_norm",
    "time_session_score",
    "uncertainty",
    "seq_trend_persistence",
)

RL_CONTEXT_DIM = len(RL_CONTEXT_FEATURE_NAMES)
FITTED_Q_MIN_TRAJECTORIES = 120
DOUBLE_Q_VISIT_PENALTY = 0.25
BASELINE_ACTION = "PREDICT_15M"

_TRACK_FILENAMES: dict[str, str] = {
    "OTC": "rl_otc_policy.json",
    "NON_OTC": "rl_non_otc_policy.json",
}

_UNKNOWN_REGIMES: frozenset[str] = frozenset({"UNKNOWN", "INSUFFICIENT", "UNRELIABLE", "UNAVAILABLE"})


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    return parsed if math.isfinite(parsed) else float(default)


def _clip(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _normalize_track(otc_classification: QuotexOTCClassification | str) -> str:
    """Validate and normalize Quotex track strictly to 'OTC' or 'NON_OTC'."""
    if isinstance(otc_classification, QuotexOTCClassification):
        raw = otc_classification.value
    else:
        raw = str(otc_classification or "").strip().upper().replace("-", "_")
    if raw not in ("OTC", "NON_OTC"):
        raise ValueError(
            f"Unsupported otc_classification '{otc_classification}': must be strictly 'OTC' or 'NON_OTC'."
        )
    return raw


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


def compute_step_reward(
    *,
    action: str,
    predicted_sign: int | float,
    fwd_return_gross: float | None = None,
    target_sign_up: int | None = None,
    edge: float = 0.0,
    spread_bps: float = 1.5,
    instability: float = 0.0,
    is_unknown_regime: bool = False,
    uncertainty: float = 0.0,
) -> float:
    """Compute strictly causal, anti-hacking step reward for a Quotex RL decision.

    Accounts for directional hit vs loss asymmetry, transaction spread, instability,
    prediction uncertainty, unknown-regime hazard, and abstention opportunity cost.
    """
    act = str(action or "").strip().upper()
    if act not in QUOTEX_RL_ACTIONS:
        raise ValueError(f"Unsupported RL action '{action}': expected one of {QUOTEX_RL_ACTIONS}.")

    eff_spread_bps = max(0.0, min(50.0, _safe_float(spread_bps, 1.5)))
    spread_floor = max(1e-5, eff_spread_bps / 10000.0)
    spread_penalty = min(0.25, eff_spread_bps * 0.015)
    instab_clamped = _clip(_safe_float(instability, 0.0), 0.0, 1.0)
    unc_clamped = _clip(_safe_float(uncertainty, 0.0), 0.0, 1.0)
    instability_penalty = 0.20 * (1.0 if is_unknown_regime else instab_clamped)
    uncertainty_penalty = 0.18 * max(0.0, unc_clamped - 0.35)
    edge_bonus = _clip(abs(_safe_float(edge, 0.0)), 0.0, 1.0)

    pred_val = _safe_float(predicted_sign, 0.0)
    pred_dir = 1 if pred_val > 0.0 else (-1 if pred_val < 0.0 else 0)

    has_ret = fwd_return_gross is not None and math.isfinite(_safe_float(fwd_return_gross, float("nan")))
    fwd_ret = _safe_float(fwd_return_gross, 0.0) if has_ret else 0.0

    if target_sign_up is not None and not isinstance(target_sign_up, bool):
        realized_dir = 1 if int(target_sign_up) > 0 else -1
    elif has_ret:
        realized_dir = 1 if fwd_ret > 0.0 else (-1 if fwd_ret < 0.0 else 0)
    else:
        realized_dir = 0

    is_choppy = has_ret and (abs(fwd_ret) < spread_floor)
    sign_matches = (pred_dir != 0) and (realized_dir != 0) and (pred_dir == realized_dir)
    is_cleanly_profitable = sign_matches and (not is_choppy) and (not is_unknown_regime)

    if act == "ABSTAIN_WAIT":
        # Anti-reward-hacking design: abstaining avoids loss (0.0) instead of earning free positive cash.
        if is_unknown_regime:
            return 0.02
        if not is_cleanly_profitable:
            return 0.0
        return round(-0.08 - 0.12 * edge_bonus, 6)

    if is_cleanly_profitable:
        return round(0.80 + 0.25 * edge_bonus - spread_penalty - 0.05 * uncertainty_penalty, 6)
    if is_choppy:
        return round(-0.35 - spread_penalty, 6)
    return round(-0.85 - spread_penalty - 0.50 * instability_penalty - 0.50 * uncertainty_penalty, 6)


def _first_present_float(src: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in src and src[key] is not None and not isinstance(src[key], bool):
            val = _safe_float(src[key], float("nan"))
            if math.isfinite(val):
                return val
    return None


def _extract_causal_signal_and_context(
    src: dict[str, Any],
    *,
    track: str,
    default_spread_bps: float = 1.5,
) -> dict[str, Any]:
    """Extract bounded 10-dim context vector, causal signal, and discrete DoubleQ bucket."""
    is_otc_val = 1.0 if track == "OTC" else 0.0

    # 1. Causal trend direction [-1, 1]
    explicit_trend = _first_present_float(src, ("trend_dir", "direction_score", "directional_bias"))
    if explicit_trend is not None:
        trend_dir = _clip(explicit_trend, -1.0, 1.0)
    else:
        p_buy = _first_present_float(src, ("buy_probability", "p_buy"))
        p_sell = _first_present_float(src, ("sell_probability", "p_sell"))
        if p_buy is not None and p_sell is not None:
            trend_dir = _clip((p_buy - p_sell) * 2.0, -1.0, 1.0)
        else:
            parts: list[tuple[float, float]] = []
            ema_stack = _first_present_float(src, ("ema_stack_state",))
            di_spread = _first_present_float(src, ("di_spread_14",))
            htf_trend = _first_present_float(src, ("htf_trend_dir",))
            mtf_bias = _first_present_float(src, ("qx_mtf_bias_proxy",))
            dist_ema9 = _first_present_float(src, ("dist_ema9_atr",))
            macd_n = _first_present_float(src, ("macd_norm",))
            if ema_stack is not None:
                parts.append((0.35, _clip(ema_stack, -1.0, 1.0)))
            if di_spread is not None:
                parts.append((0.30, _clip(di_spread, -1.0, 1.0)))
            if htf_trend is not None:
                parts.append((0.20, _clip(htf_trend, -1.0, 1.0)))
            elif mtf_bias is not None:
                parts.append((0.20, _clip(mtf_bias / 1.5, -1.0, 1.0)))
            if dist_ema9 is not None:
                parts.append((0.15, math.tanh(dist_ema9)))
            elif macd_n is not None:
                parts.append((0.15, math.tanh(macd_n)))
            if parts:
                w_sum = sum(w for w, _ in parts)
                trend_dir = _clip(sum(w * v for w, v in parts) / max(w_sum, 1e-9), -1.0, 1.0)
            else:
                trend_dir = 0.0

    # Causal predicted directional sign {-1, 0, +1}
    explicit_pred_sign = _first_present_float(src, ("predicted_sign",))
    raw_signal = str(src.get("signal") or "").strip().upper()
    if explicit_pred_sign is not None:
        predicted_sign = 1 if explicit_pred_sign > 0.0 else (-1 if explicit_pred_sign < 0.0 else 0)
    elif raw_signal in ("BUY", "CALL", "UP"):
        predicted_sign = 1
    elif raw_signal in ("SELL", "PUT", "DOWN"):
        predicted_sign = -1
    elif raw_signal in ("HOLD", "NO_TRADE", "NEUTRAL", "ABSTAIN"):
        predicted_sign = 0
    else:
        predicted_sign = 1 if trend_dir > 0.03 else (-1 if trend_dir < -0.03 else 0)

    # 2. Causal directional edge [0, 1]
    explicit_edge = _first_present_float(src, ("edge", "directional_edge", "confidence"))
    if explicit_edge is not None:
        edge = _clip(abs(explicit_edge), 0.0, 1.0)
    else:
        adx_n = _first_present_float(src, ("adx_norm_14",))
        er_10 = _first_present_float(src, ("er_10",))
        strength = 0.65
        if adx_n is not None:
            strength = 0.45 + 0.55 * _clip(adx_n * 2.0, 0.0, 1.0)
        if er_10 is not None:
            strength = 0.70 * strength + 0.30 * _clip(er_10, 0.0, 1.0)
        edge = _clip(abs(trend_dir) * strength, 0.0, 1.0)

    # 3. Causal regime stability [0, 1]
    explicit_stab = _first_present_float(src, ("stability", "regime_stability_score", "regime_stability"))
    if explicit_stab is not None:
        stability = _clip(explicit_stab, 0.0, 1.0)
    else:
        stab_parts: list[float] = []
        persist = _first_present_float(src, ("qx_regime_persistence_norm",))
        flip = _first_present_float(src, ("qx_regime_flip_rate_12",))
        flat = _first_present_float(src, ("qx_flat_bar_ratio_12",))
        if persist is not None:
            stab_parts.append(_clip(persist / 1.5, 0.0, 1.0))
        if flip is not None:
            stab_parts.append(1.0 - _clip(flip * 2.0, 0.0, 1.0))
        if flat is not None:
            stab_parts.append(1.0 - _clip(flat * 2.5, 0.0, 1.0))
        stability = _clip(sum(stab_parts) / len(stab_parts), 0.0, 1.0) if stab_parts else 0.55

    # 4. Normalized causal volatility [0, 1]
    explicit_vol = _first_present_float(src, ("vol_norm", "volatility_norm"))
    if explicit_vol is not None:
        vol_norm = _clip(explicit_vol, 0.0, 1.0)
    else:
        vr = _first_present_float(src, ("volatility_ratio_14_50",))
        natr = _first_present_float(src, ("natr_14",))
        vol_parts: list[float] = []
        if vr is not None:
            vol_parts.append(_clip((vr - 0.4) / 1.6, 0.0, 1.0))
        if natr is not None:
            vol_parts.append(_clip(natr / 0.50, 0.0, 1.0))
        vol_norm = _clip(sum(vol_parts) / len(vol_parts), 0.0, 1.0) if vol_parts else 0.35

    # 5. RSI extremity [0, 1] (or preserved [-1, 1] if explicitly supplied)
    explicit_rsi_ext = _first_present_float(src, ("rsi_ext",))
    if explicit_rsi_ext is not None:
        rsi_ext = _clip(explicit_rsi_ext, -1.0, 1.0)
    else:
        rsi_norm = _first_present_float(src, ("rsi_norm_14",))
        rsi_14 = _first_present_float(src, ("rsi_14",))
        if rsi_norm is not None:
            rsi_ext = _clip(abs(rsi_norm), 0.0, 1.0)
        elif rsi_14 is not None:
            rsi_ext = _clip(abs(rsi_14 - 50.0) / 50.0, 0.0, 1.0)
        else:
            rsi_ext = 0.0

    # 6. Causal unsupervised novelty score [0, 1]
    explicit_nov = _first_present_float(
        src,
        ("unsup_novelty", "novelty", "dae_cdf", "anomaly_score", "epistemic_uncertainty"),
    )
    if explicit_nov is not None:
        unsup_novelty = _clip(explicit_nov, 0.0, 1.0)
    else:
        rng_spike = _first_present_float(src, ("qx_range_spike_ratio",))
        comp_z = _first_present_float(src, ("qx_range_compression_z",))
        vol_z = _first_present_float(src, ("vol_z_50",))
        nov_items: list[tuple[float, float]] = []
        if rng_spike is not None:
            nov_items.append((0.40, _clip((rng_spike - 1.0) / 3.0, 0.0, 1.0)))
        if comp_z is not None:
            nov_items.append((0.35, _clip(abs(comp_z) / 3.0, 0.0, 1.0)))
        if vol_z is not None:
            nov_items.append((0.25, _clip(abs(vol_z) / 3.0, 0.0, 1.0)))
        if nov_items:
            nw = sum(w for w, _ in nov_items)
            unsup_novelty = _clip(sum(w * v for w, v in nov_items) / max(nw, 1e-9), 0.0, 1.0)
        else:
            unsup_novelty = 0.15

    # 7. Normalized spread friction [0, 1]
    explicit_spread_norm = _first_present_float(src, ("spread_norm",))
    eff_spread_bps = _first_present_float(
        src,
        ("spread_bps", "roll_effective_spread_bps", "struct_roll_spread_bps"),
    )
    if eff_spread_bps is None:
        eff_spread_bps = float(default_spread_bps)
    else:
        eff_spread_bps = max(float(default_spread_bps), max(0.0, eff_spread_bps))
    spread_norm = (
        _clip(explicit_spread_norm, 0.0, 1.0)
        if explicit_spread_norm is not None
        else _clip(eff_spread_bps / 10.0, 0.0, 1.0)
    )

    # 8. Session / liquidity score [0, 1]
    explicit_sess = _first_present_float(src, ("time_session_score", "qx_session_liquid_score", "session_score"))
    if explicit_sess is not None:
        time_session_score = _clip(explicit_sess, 0.0, 1.0)
    else:
        overlap = _first_present_float(src, ("fx_london_ny_overlap",))
        tokyo = _first_present_float(src, ("fx_tokyo_session",))
        if overlap is not None or tokyo is not None:
            time_session_score = 1.0 if (overlap or 0.0) > 0.5 else (0.75 if (tokyo or 0.0) > 0.5 else 0.65)
        else:
            time_session_score = 0.75

    # 9. Regime bucket & unknown-regime guard
    raw_regime = str(src.get("regime_v2") or src.get("market_regime") or src.get("regime") or "").strip().upper()
    explicit_unknown = bool(src.get("is_unknown_regime", False))
    if raw_regime in _UNKNOWN_REGIMES:
        regime_bucket = "UNKNOWN"
        is_unknown_regime = True
    elif raw_regime:
        regime_bucket = raw_regime
        is_unknown_regime = explicit_unknown
    else:
        is_unknown_regime = explicit_unknown
        if is_unknown_regime:
            regime_bucket = "UNKNOWN"
        elif vol_norm >= 0.72:
            regime_bucket = "HIGH_VOLATILITY"
        elif trend_dir >= 0.25:
            regime_bucket = "TRENDING_BULL"
        elif trend_dir <= -0.25:
            regime_bucket = "TRENDING_BEAR"
        else:
            regime_bucket = "RANGING"

    vol_bucket = "LOW" if vol_norm < 0.30 else ("MED" if vol_norm < 0.65 else "HIGH")
    conf_bucket = "LOW" if edge < 0.25 else ("MED" if edge < 0.55 else "HIGH")
    novelty_bucket = "FAMILIAR" if unsup_novelty < 0.35 else ("ELEVATED" if unsup_novelty < 0.70 else "NOVEL")

    state_tuple = (regime_bucket, vol_bucket, conf_bucket, novelty_bucket)
    state_key = "|".join(state_tuple)
    instability = _clip(1.0 - stability + 0.25 * max(0.0, unsup_novelty - 0.5), 0.0, 1.0)

    # 11-12: Causal uncertainty & sequential persistence (folded cleanly with external event hazard when present)
    explicit_unc = _first_present_float(src, ("uncertainty", "uncertainty_score", "epistemic_uncertainty"))
    ext_ev_risk = _clip(_first_present_float(src, ("ext_event_risk", "macro_event_risk")) or 0.0, 0.0, 1.0)
    ext_ctx_unc = _clip(_first_present_float(src, ("ext_uncertainty", "external_context_uncertainty")) or 0.0, 0.0, 1.0)
    base_unc = (
        _clip(explicit_unc, 0.0, 1.0)
        if explicit_unc is not None
        else _clip(0.45 * (1.0 - edge) + 0.35 * instability + 0.20 * unsup_novelty, 0.0, 1.0)
    )
    uncertainty = _clip(max(base_unc, 0.65 * ext_ctx_unc + 0.45 * ext_ev_risk), 0.0, 1.0)
    seq_persist_raw = _first_present_float(src, ("seq_trend_persistence", "qx_regime_persistence_norm", "er_10"))
    seq_trend_persistence = _clip(seq_persist_raw, -1.0, 1.0) if seq_persist_raw is not None else _clip(trend_dir * stability, -1.0, 1.0)

    regime_group = (
        "TREND"
        if regime_bucket in ("TRENDING_BULL", "TRENDING_BEAR")
        else ("HIGH_VOL" if regime_bucket == "HIGH_VOLATILITY" else "RANGE_COMPRESS")
    )

    vector = np.array(
        [
            1.0,
            trend_dir,
            edge,
            stability,
            vol_norm,
            rsi_ext,
            is_otc_val,
            unsup_novelty,
            spread_norm,
            time_session_score,
            uncertainty,
            seq_trend_persistence,
        ],
        dtype=float,
    )
    vector = np.where(np.isfinite(vector), vector, 0.0)
    vector[0] = 1.0

    return {
        "vector": vector,
        "state_tuple": state_tuple,
        "state_key": state_key,
        "regime_group": regime_group,
        "predicted_sign": predicted_sign,
        "edge": edge,
        "stability": stability,
        "instability": instability,
        "uncertainty": uncertainty,
        "spread_bps": eff_spread_bps,
        "is_unknown_regime": is_unknown_regime,
    }


def _extract_panel_step_outcomes(
    df: pd.DataFrame,
    *,
    split_col: str,
    track: str,
    default_spread_bps: float,
) -> list[dict[str, Any]]:
    """Build strictly within-split, within-symbol chronological step records."""
    if df.empty:
        return []

    work = df.copy()
    work["_orig_pos"] = np.arange(len(work), dtype=int)
    if "timestamp" in work.columns:
        work["_ts_parsed"] = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
        sort_cols = ["_ts_parsed", "_orig_pos"]
    else:
        work["_ts_parsed"] = pd.NaT
        sort_cols = ["_orig_pos"]

    work["_split_norm"] = work[split_col].astype(str).str.strip().str.upper()
    work["_sym_norm"] = (
        work["canonical_symbol"].astype(str).str.strip()
        if "canonical_symbol" in work.columns
        else "QUOTEX_SERIES"
    )
    work = work.sort_values(sort_cols).reset_index(drop=True)

    tf = str(work["timeframe"].iloc[0]).strip().lower() if "timeframe" in work.columns and len(work) else "5m"
    try:
        default_hz_bars, _ = parse_quotex_horizon_bars("15m", tf)
    except Exception:
        tf = "5m"
        default_hz_bars = 3

    action_hz_bars: dict[str, int] = {}
    action_hz_secs: dict[str, int] = {}
    for act, hz in ACTION_TO_HORIZON.items():
        if hz is not None:
            try:
                hb, hs = parse_quotex_horizon_bars(hz, tf)
            except Exception:
                hb, hs = default_hz_bars, default_hz_bars * 300
            action_hz_bars[act] = hb
            action_hz_secs[act] = hs

    has_close = "close" in work.columns
    explicit_ret_cols = {
        act: f"fwd_return_gross_{hz}"
        for act, hz in ACTION_TO_HORIZON.items()
        if hz is not None and f"fwd_return_gross_{hz}" in work.columns
    }
    explicit_sign_cols = {
        act: f"target_sign_up_{hz}"
        for act, hz in ACTION_TO_HORIZON.items()
        if hz is not None and f"target_sign_up_{hz}" in work.columns
    }

    records: list[dict[str, Any] | None] = [None] * len(work)
    dict_rows = work.to_dict(orient="records")

    # Group strictly by (symbol, split) so forward outcomes and s_{t+1} transitions never cross boundaries
    for (_, _), grp_indices_idx in work.groupby(["_sym_norm", "_split_norm"], sort=False).groups.items():
        grp_indices = sorted(int(idx) for idx in grp_indices_idx)
        n_grp = len(grp_indices)
        closes_grp = (
            [ _safe_float(dict_rows[g]["close"], float("nan")) for g in grp_indices ]
            if has_close
            else []
        )
        ts_grp = [ dict_rows[g]["_ts_parsed"] for g in grp_indices ]

        for local_i, global_i in enumerate(grp_indices):
            row = dict_rows[global_i]
            ctx_info = _extract_causal_signal_and_context(
                row,
                track=track,
                default_spread_bps=default_spread_bps,
            )

            base_ret = _first_present_float(row, ("fwd_return_gross",))
            base_sign_raw = _first_present_float(row, ("target_sign_up",))
            base_sign = (1 if base_sign_raw > 0.0 else 0) if base_sign_raw is not None else None
            row_hz_bars = int(_safe_float(row.get("horizon_bars"), default_hz_bars))

            action_rewards: dict[str, float] = {}
            action_hits: dict[str, bool] = {}
            action_net_bps: dict[str, float] = {}

            # Abstain counterfactual uses primary panel horizon if present, else PREDICT_15M outcome
            cf_ret = base_ret
            cf_sign = base_sign

            for act in QUOTEX_RL_ACTIONS:
                if act == "ABSTAIN_WAIT":
                    continue
                hz_bars = action_hz_bars[act]
                hz_sec = action_hz_secs[act]
                ret_a: float | None = None
                sign_a: int | None = None

                if act in explicit_ret_cols:
                    ret_a = _first_present_float(row, (explicit_ret_cols[act],))
                    if act in explicit_sign_cols:
                        s_raw = _first_present_float(row, (explicit_sign_cols[act],))
                        sign_a = (1 if s_raw > 0.0 else 0) if s_raw is not None else None
                    elif ret_a is not None:
                        sign_a = 1 if ret_a > 0.0 else 0
                elif has_close and (local_i + hz_bars < n_grp):
                    c_now = closes_grp[local_i]
                    c_fut = closes_grp[local_i + hz_bars]
                    t_now = ts_grp[local_i]
                    t_fut = ts_grp[local_i + hz_bars]
                    ts_ok = True
                    if pd.notna(t_now) and pd.notna(t_fut):
                        dt_sec = (t_fut - t_now).total_seconds()
                        ts_ok = 0.0 < dt_sec <= max(float(hz_sec) * 4.0, 86400.0 * 3.0)
                    if ts_ok and c_now > 0.0 and c_fut > 0.0 and math.isfinite(c_now) and math.isfinite(c_fut):
                        ret_a = (c_fut - c_now) / c_now
                        sign_a = 1 if ret_a > 0.0 else 0

                if ret_a is None and base_ret is not None:
                    if (not has_close) or (hz_bars == row_hz_bars):
                        ret_a = base_ret
                        sign_a = base_sign if base_sign is not None else (1 if base_ret > 0.0 else 0)

                if ret_a is not None:
                    r_val = compute_step_reward(
                        action=act,
                        predicted_sign=ctx_info["predicted_sign"],
                        fwd_return_gross=ret_a,
                        target_sign_up=sign_a,
                        edge=ctx_info["edge"],
                        spread_bps=ctx_info["spread_bps"],
                        instability=ctx_info["instability"],
                        is_unknown_regime=ctx_info["is_unknown_regime"],
                        uncertainty=ctx_info["uncertainty"],
                    )
                    action_rewards[act] = r_val
                    action_hits[act] = r_val > 0.0
                    p_dir_a = 1 if ctx_info["predicted_sign"] > 0 else (-1 if ctx_info["predicted_sign"] < 0 else 0)
                    action_net_bps[act] = (float(p_dir_a) * float(ret_a) * 10000.0 - float(ctx_info["spread_bps"])) if p_dir_a != 0 else 0.0
                    if act == BASELINE_ACTION and cf_ret is None:
                        cf_ret = ret_a
                        cf_sign = sign_a

            if cf_ret is not None or cf_sign is not None:
                abstain_r = compute_step_reward(
                    action="ABSTAIN_WAIT",
                    predicted_sign=ctx_info["predicted_sign"],
                    fwd_return_gross=cf_ret,
                    target_sign_up=cf_sign,
                    edge=ctx_info["edge"],
                    spread_bps=ctx_info["spread_bps"],
                    instability=ctx_info["instability"],
                    is_unknown_regime=ctx_info["is_unknown_regime"],
                    uncertainty=ctx_info["uncertainty"],
                )
                action_rewards["ABSTAIN_WAIT"] = abstain_r
                action_hits["ABSTAIN_WAIT"] = abstain_r >= 0.0
                action_net_bps["ABSTAIN_WAIT"] = 0.0

            next_global_i = grp_indices[local_i + 1] if (local_i + 1 < n_grp) else None
            records[global_i] = {
                "split": row["_split_norm"],
                "symbol": row["_sym_norm"],
                "vector": ctx_info["vector"],
                "state_key": ctx_info["state_key"],
                "regime_group": ctx_info["regime_group"],
                "predicted_sign": ctx_info["predicted_sign"],
                "uncertainty": ctx_info["uncertainty"],
                "is_unknown_regime": ctx_info["is_unknown_regime"],
                "action_rewards": action_rewards,
                "action_hits": action_hits,
                "action_net_bps": action_net_bps,
                "next_global_idx": next_global_i,
            }

    return [rec for rec in records if rec is not None]


class QuotexRLResearchEngine:
    """Isolated Phase-3 RL Research Engine (LinUCB + Conservative DoubleQ + Ridge Fitted-Q).

    Strictly research-only: maintains separate `OTC` and `NON_OTC` policies under
    `research_root / "rl"`, enforces `assert_isolated_storage_write`, and keeps
    `execution_quarantined = True` across every output and serialized artifact.
    """

    def __init__(
        self,
        *,
        research_root: Path | str | None = None,
        ridge_lambda: float = 2.5,
        linucb_alpha: float = 0.65,
        gamma: float = 0.25,
    ) -> None:
        self.research_root = _resolve_research_root(research_root)
        self.rl_dir = self.research_root / "rl"
        assert_isolated_storage_write(self.research_root)
        assert_isolated_storage_write(self.rl_dir)
        self.rl_dir.mkdir(parents=True, exist_ok=True)

        self.ridge_lambda = max(0.05, _safe_float(ridge_lambda, 2.5))
        self.linucb_alpha = max(0.0, _safe_float(linucb_alpha, 0.65))
        self.gamma = _clip(_safe_float(gamma, 0.25), 0.0, 0.95)
        self._lock = threading.RLock()
        self._policy_cache: dict[str, dict[str, Any]] = {}

    def _policy_path(self, track: str) -> Path:
        return self.rl_dir / _TRACK_FILENAMES[track]

    def _load_policy(self, track: str) -> dict[str, Any] | None:
        with self._lock:
            cached = self._policy_cache.get(track)
            if cached is not None:
                return cached
            path = self._policy_path(track)
            if not path.exists():
                return None
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed reading %s RL policy at %s: %s", track, path, exc)
                return None
            if not isinstance(loaded, dict) or loaded.get("otc_track") != track:
                return None
            self._policy_cache[track] = loaded
            return loaded

    def _save_policy(self, track: str, policy: dict[str, Any]) -> Path:
        with self._lock:
            path = self._policy_path(track)
            assert_isolated_storage_write(path)
            self.rl_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".tmp")
            assert_isolated_storage_write(tmp_path)
            tmp_path.write_text(json.dumps(policy, indent=2), encoding="utf-8")
            tmp_path.replace(path)
            self._policy_cache[track] = policy
            return path

    @staticmethod
    def _validate_track_panel(panel_df: pd.DataFrame, track: str) -> None:
        if "otc_classification" not in panel_df.columns or panel_df.empty:
            return
        tracks_found = {
            str(v).strip().upper().replace("-", "_")
            for v in panel_df["otc_classification"].dropna().unique().tolist()
        }
        mismatched = tracks_found - {track}
        if mismatched:
            raise ValueError(
                f"Cross-track contamination rejected: expected strictly '{track}', found {sorted(mismatched)}."
            )

    def _fit_linucb_and_double_q(
        self,
        steps: list[dict[str, Any]],
        train_indices: list[int],
    ) -> dict[str, Any]:
        """Train LinUCB, tabular Conservative DoubleQ, and (when N>=120) Ridge Fitted-Q."""
        d = RL_CONTEXT_DIM
        A_mats = {a: np.eye(d, dtype=float) * self.ridge_lambda for a in QUOTEX_RL_ACTIONS}
        b_vecs = {a: np.zeros(d, dtype=float) for a in QUOTEX_RL_ACTIONS}
        a_counts = {a: 0 for a in QUOTEX_RL_ACTIONS}

        Q1: dict[str, dict[str, float]] = {}
        Q2: dict[str, dict[str, float]] = {}
        N_sa: dict[str, dict[str, int]] = {}

        fq_X: dict[str, list[np.ndarray]] = {a: [] for a in QUOTEX_RL_ACTIONS}
        fq_r: dict[str, list[float]] = {a: [] for a in QUOTEX_RL_ACTIONS}
        fq_x_next: dict[str, list[np.ndarray | None]] = {a: [] for a in QUOTEX_RL_ACTIONS}

        # Lightweight regime-conditioned LinUCB accumulators (`TREND`, `RANGE_COMPRESS`, `HIGH_VOL`)
        reg_groups = ("TREND", "RANGE_COMPRESS", "HIGH_VOL")
        reg_A: dict[str, dict[str, np.ndarray]] = {
            rg: {a: np.eye(d, dtype=float) * max(self.ridge_lambda * 2.0, 4.0) for a in QUOTEX_RL_ACTIONS}
            for rg in reg_groups
        }
        reg_b: dict[str, dict[str, np.ndarray]] = {
            rg: {a: np.zeros(d, dtype=float) for a in QUOTEX_RL_ACTIONS}
            for rg in reg_groups
        }
        reg_counts: dict[str, int] = {rg: 0 for rg in reg_groups}

        # Chronological pass 1: LinUCB Ridge sufficient stats, visit counts N(s,a), DoubleQ init
        for step_num, idx in enumerate(train_indices):
            rec = steps[idx]
            x = rec["vector"]
            s_key = rec["state_key"]
            rg = str(rec.get("regime_group", "RANGE_COMPRESS"))
            if rg in reg_counts:
                reg_counts[rg] += 1
            next_idx = rec["next_global_idx"]
            next_rec = steps[next_idx] if (next_idx is not None and steps[next_idx]["split"] in ("TRAIN", "VAL_FIT")) else None
            s_next = next_rec["state_key"] if next_rec is not None else None
            x_next = next_rec["vector"] if next_rec is not None else None

            q1_s = Q1.setdefault(s_key, {a: 0.0 for a in QUOTEX_RL_ACTIONS})
            q2_s = Q2.setdefault(s_key, {a: 0.0 for a in QUOTEX_RL_ACTIONS})
            n_s = N_sa.setdefault(s_key, {a: 0 for a in QUOTEX_RL_ACTIONS})

            for act_idx, act in enumerate(QUOTEX_RL_ACTIONS):
                if act not in rec["action_rewards"]:
                    continue
                rew = float(rec["action_rewards"][act])

                # LinUCB update
                A_mats[act] = A_mats[act] + np.outer(x, x)
                b_vecs[act] = b_vecs[act] + rew * x
                a_counts[act] += 1
                if rg in reg_A:
                    reg_A[rg][act] = reg_A[rg][act] + np.outer(x, x)
                    reg_b[rg][act] = reg_b[rg][act] + rew * x

                # Fitted-Q buffer
                fq_X[act].append(x)
                fq_r[act].append(rew)
                fq_x_next[act].append(x_next)

                # Tabular DoubleQ chronological update with deterministic parity alternation
                n_s[act] += 1
                lr = max(0.08, 1.0 / (n_s[act] ** 0.55))
                if (step_num + act_idx) % 2 == 0:
                    cont = 0.0
                    if s_next is not None and s_next in Q1:
                        best_next_a = max(QUOTEX_RL_ACTIONS, key=lambda a: Q1[s_next].get(a, 0.0))
                        cont = self.gamma * Q2.get(s_next, {}).get(best_next_a, 0.0)
                    target = _clip(rew + cont, -2.0, 2.0)
                    q1_s[act] = float(q1_s[act] + lr * (target - q1_s[act]))
                else:
                    cont = 0.0
                    if s_next is not None and s_next in Q2:
                        best_next_a = max(QUOTEX_RL_ACTIONS, key=lambda a: Q2[s_next].get(a, 0.0))
                        cont = self.gamma * Q1.get(s_next, {}).get(best_next_a, 0.0)
                    target = _clip(rew + cont, -2.0, 2.0)
                    q2_s[act] = float(q2_s[act] + lr * (target - q2_s[act]))

        # Two extra chronological refinement sweeps over DoubleQ without inflating visit counts N(s,a)
        for sweep in range(2):
            for step_num, idx in enumerate(train_indices):
                rec = steps[idx]
                s_key = rec["state_key"]
                next_idx = rec["next_global_idx"]
                next_rec = (
                    steps[next_idx]
                    if (next_idx is not None and steps[next_idx]["split"] in ("TRAIN", "VAL_FIT"))
                    else None
                )
                s_next = next_rec["state_key"] if next_rec is not None else None
                q1_s = Q1[s_key]
                q2_s = Q2[s_key]
                n_s = N_sa[s_key]
                for act_idx, act in enumerate(QUOTEX_RL_ACTIONS):
                    if act not in rec["action_rewards"]:
                        continue
                    rew = float(rec["action_rewards"][act])
                    lr = max(0.05, 0.50 / ((n_s[act] + sweep + 1) ** 0.55))
                    if (step_num + act_idx + sweep) % 2 == 0:
                        cont = 0.0
                        if s_next is not None and s_next in Q1:
                            best_next_a = max(QUOTEX_RL_ACTIONS, key=lambda a: Q1[s_next].get(a, 0.0))
                            cont = self.gamma * Q2.get(s_next, {}).get(best_next_a, 0.0)
                        q1_s[act] = float(q1_s[act] + lr * (_clip(rew + cont, -2.0, 2.0) - q1_s[act]))
                    else:
                        cont = 0.0
                        if s_next is not None and s_next in Q2:
                            best_next_a = max(QUOTEX_RL_ACTIONS, key=lambda a: Q2[s_next].get(a, 0.0))
                            cont = self.gamma * Q1.get(s_next, {}).get(best_next_a, 0.0)
                        q2_s[act] = float(q2_s[act] + lr * (_clip(rew + cont, -2.0, 2.0) - q2_s[act]))

        theta_vecs: dict[str, np.ndarray] = {}
        for act in QUOTEX_RL_ACTIONS:
            A_sym = 0.5 * (A_mats[act] + A_mats[act].T)
            A_mats[act] = A_sym
            theta_vecs[act] = np.linalg.solve(A_sym, b_vecs[act])

        regime_thetas: dict[str, dict[str, list[float]]] = {}
        for rg in reg_groups:
            if reg_counts.get(rg, 0) < 20:
                continue
            rg_thetas: dict[str, list[float]] = {}
            for act in QUOTEX_RL_ACTIONS:
                rA_sym = 0.5 * (reg_A[rg][act] + reg_A[rg][act].T)
                rt = np.linalg.solve(rA_sym, reg_b[rg][act])
                rg_thetas[act] = [round(float(v), 6) for v in rt.tolist()]
            regime_thetas[rg] = rg_thetas

        # Ridge Fitted-Q linear approximator activated strictly when trajectory count >= 120
        trajectory_count = len(train_indices)
        fitted_q_active = trajectory_count >= FITTED_Q_MIN_TRAJECTORIES
        fitted_q_weights: dict[str, list[float]] | None = None
        if fitted_q_active:
            fq_reg = max(2.0, self.ridge_lambda * 2.0)
            w_fq = {act: theta_vecs[act].copy() for act in QUOTEX_RL_ACTIONS}
            for _ in range(2):
                next_w_fq: dict[str, np.ndarray] = {}
                for act in QUOTEX_RL_ACTIONS:
                    xs = fq_X[act]
                    if len(xs) < 10:
                        next_w_fq[act] = w_fq[act]
                        continue
                    X_mat = np.vstack(xs)
                    y_arr = np.array(fq_r[act], dtype=float)
                    for i_row, xn in enumerate(fq_x_next[act]):
                        if xn is not None:
                            max_next = max(float(w_fq[a2] @ xn) for a2 in QUOTEX_RL_ACTIONS)
                            y_arr[i_row] = _clip(y_arr[i_row] + self.gamma * max_next, -2.0, 2.0)
                    gram = X_mat.T @ X_mat + np.eye(d, dtype=float) * fq_reg
                    next_w_fq[act] = np.linalg.solve(gram, X_mat.T @ y_arr)
                w_fq = next_w_fq
            fitted_q_weights = {
                act: [round(float(v), 6) for v in w_fq[act].tolist()] for act in QUOTEX_RL_ACTIONS
            }

        return {
            "trajectory_count": int(trajectory_count),
            "fitted_q_active": bool(fitted_q_active),
            "linucb": {
                "ridge_lambda": float(self.ridge_lambda),
                "alpha": float(self.linucb_alpha),
                "A": {
                    act: [[round(float(v), 6) for v in row] for row in A_mats[act].tolist()]
                    for act in QUOTEX_RL_ACTIONS
                },
                "b": {act: [round(float(v), 6) for v in b_vecs[act].tolist()] for act in QUOTEX_RL_ACTIONS},
                "theta": {
                    act: [round(float(v), 6) for v in theta_vecs[act].tolist()] for act in QUOTEX_RL_ACTIONS
                },
                "regime_thetas": regime_thetas,
                "regime_counts": reg_counts,
                "counts": {act: int(a_counts[act]) for act in QUOTEX_RL_ACTIONS},
            },
            "double_q": {
                "gamma": float(self.gamma),
                "visit_penalty": float(DOUBLE_Q_VISIT_PENALTY),
                "Q1": {sk: {a: round(float(v), 6) for a, v in act_d.items()} for sk, act_d in Q1.items()},
                "Q2": {sk: {a: round(float(v), 6) for a, v in act_d.items()} for sk, act_d in Q2.items()},
                "N": {sk: {a: int(v) for a, v in act_d.items()} for sk, act_d in N_sa.items()},
                "fitted_q_weights": fitted_q_weights,
            },
        }

    @staticmethod
    def _score_state_with_policy(
        policy: dict[str, Any],
        *,
        vector: np.ndarray,
        state_key: str,
        is_unknown_regime: bool,
        allowed_actions: tuple[str, ...] = QUOTEX_RL_ACTIONS,
        regime_group: str = "RANGE_COMPRESS",
        uncertainty: float = 0.0,
        abstention_margin: float | None = None,
    ) -> dict[str, Any]:
        """Evaluate frozen LinUCB + Regime Residual + Conservative DoubleQ (+ Fitted-Q) for one causal state."""
        linucb = policy["linucb"]
        double_q = policy["double_q"]
        alpha = _safe_float(linucb.get("alpha"), 0.65)
        visit_pen_coef = _safe_float(double_q.get("visit_penalty"), DOUBLE_Q_VISIT_PENALTY)
        fq_weights = double_q.get("fitted_q_weights")
        fq_active = bool(policy.get("fitted_q_active", False)) and isinstance(fq_weights, dict)
        reg_thetas = linucb.get("regime_thetas") if isinstance(linucb.get("regime_thetas"), dict) else {}
        rg_vec_map = reg_thetas.get(regime_group) if isinstance(reg_thetas.get(regime_group), dict) else None
        eff_margin = _safe_float(
            abstention_margin if abstention_margin is not None else policy.get("abstention_margin"),
            0.0,
        )

        q1_bucket = double_q.get("Q1", {}).get(state_key, {})
        q2_bucket = double_q.get("Q2", {}).get(state_key, {})
        n_bucket = double_q.get("N", {}).get(state_key, {})

        bandit_scores: dict[str, float] = {}
        bandit_ucb_scores: dict[str, float] = {}
        q_values: dict[str, float] = {}
        combined_scores: dict[str, float] = {}

        for act in QUOTEX_RL_ACTIONS:
            A_mat = np.array(linucb["A"][act], dtype=float)
            theta_vec = np.array(linucb["theta"][act], dtype=float)
            dim_saved = int(len(theta_vec))
            v_slice = vector[:dim_saved] if len(vector) >= dim_saved else np.pad(vector, (0, dim_saved - len(vector)))
            mean_b = float(theta_vec @ v_slice)
            if rg_vec_map is not None and act in rg_vec_map:
                r_vec = np.array(rg_vec_map[act], dtype=float)
                if len(r_vec) == dim_saved:
                    mean_b = 0.72 * mean_b + 0.28 * float(r_vec @ v_slice)
            try:
                inv_x = np.linalg.solve(A_mat, v_slice)
                sigma_b = math.sqrt(max(0.0, float(v_slice @ inv_x)))
            except np.linalg.LinAlgError:
                sigma_b = 0.0

            # Conservative bandit score for frozen inference; UCB score preserved for telemetry
            cons_b = mean_b - (0.15 * alpha * sigma_b if act != "ABSTAIN_WAIT" else 0.0)
            ucb_b = mean_b + alpha * sigma_b
            bandit_scores[act] = round(float(cons_b), 4)
            bandit_ucb_scores[act] = round(float(ucb_b), 4)

            n_sa = int(n_bucket.get(act, 0))
            v_pen = -visit_pen_coef / math.sqrt(n_sa + 1.0)
            q_tab = 0.5 * (
                _safe_float(q1_bucket.get(act), 0.0) + _safe_float(q2_bucket.get(act), 0.0)
            ) + v_pen

            if fq_active and act in fq_weights:
                w_fq = np.array(fq_weights[act], dtype=float)
                v_fq = vector[: len(w_fq)] if len(vector) >= len(w_fq) else np.pad(vector, (0, len(w_fq) - len(vector)))
                q_fit = _clip(float(w_fq @ v_fq), -2.5, 2.5) + v_pen
                tab_weight = n_sa / (n_sa + 8.0)
                q_val = tab_weight * q_tab + (1.0 - tab_weight) * q_fit
            else:
                q_val = q_tab
            q_values[act] = round(float(q_val), 4)

            base_comb = 0.55 * cons_b + 0.45 * q_val
            if act == "ABSTAIN_WAIT":
                base_comb += eff_margin
            combined_scores[act] = base_comb

        candidates = [a for a in allowed_actions if a in combined_scores] or ["ABSTAIN_WAIT"]
        if is_unknown_regime or uncertainty >= 0.85:
            best_action = "ABSTAIN_WAIT"
        else:
            best_action = max(candidates, key=lambda a: combined_scores[a])

        ordered = sorted((combined_scores[a] for a in candidates), reverse=True)
        margin = max(0.0, ordered[0] - ordered[1]) if len(ordered) >= 2 else 0.0
        support = min(1.0, max(1, int(policy.get("trajectory_count", 0))) / float(FITTED_Q_MIN_TRAJECTORIES))
        raw_conf = 1.0 / (1.0 + math.exp(-3.0 * margin))
        policy_conf = round(_clip(support * raw_conf, 0.0, 0.99), 4)

        return {
            "best_action": best_action,
            "bandit_scores": bandit_scores,
            "bandit_ucb_scores": bandit_ucb_scores,
            "q_values": q_values,
            "combined_scores": combined_scores,
            "policy_confidence": policy_conf,
        }

    def train_and_evaluate(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        panel_df: pd.DataFrame,
        spread_bps: float = 1.5,
        split_col: str = "split_v3",
    ) -> dict[str, Any]:
        """Train LinUCB + Conservative DoubleQ on TRAIN+VAL_FIT and evaluate on LOCKED_HOLDOUT."""
        track = _normalize_track(otc_classification)
        if not isinstance(panel_df, pd.DataFrame) or panel_df.empty:
            return {
                "available": False,
                "otc_track": track,
                "reason": "Empty Quotex panel supplied.",
                "execution_quarantined": EXECUTION_QUARANTINED,
            }
        if split_col not in panel_df.columns:
            raise ValueError(f"Required split column '{split_col}' missing from panel_df.")

        self._validate_track_panel(panel_df, track)
        steps = _extract_panel_step_outcomes(
            panel_df,
            split_col=split_col,
            track=track,
            default_spread_bps=max(0.0, _safe_float(spread_bps, 1.5)),
        )
        if not steps:
            return {
                "available": False,
                "otc_track": track,
                "reason": "No valid causal trajectory steps extracted.",
                "execution_quarantined": EXECUTION_QUARANTINED,
            }

        train_indices = [
            i for i, rec in enumerate(steps)
            if rec["split"] in ("TRAIN", "VAL_FIT") and rec["action_rewards"]
        ]
        holdout_indices = [
            i for i, rec in enumerate(steps)
            if rec["split"] == "LOCKED_HOLDOUT" and BASELINE_ACTION in rec["action_rewards"]
        ]

        if len(train_indices) < 20 or len(holdout_indices) < 5:
            return {
                "available": False,
                "otc_track": track,
                "reason": (
                    f"Insufficient split rows for {track} RL "
                    f"(train_val_fit={len(train_indices)}, locked_holdout={len(holdout_indices)})."
                ),
                "execution_quarantined": EXECUTION_QUARANTINED,
            }

        # Calibrate abstention margin strictly within TRAIN+VAL_FIT chron tail (zero LOCKED_HOLDOUT peeking)
        calibrated_margin = 0.0
        if len(train_indices) >= 50:
            cut = max(25, int(round(0.80 * len(train_indices))))
            sub_learned = self._fit_linucb_and_double_q(steps, train_indices[:cut])
            sub_shell = {
                "otc_track": track,
                "trajectory_count": sub_learned["trajectory_count"],
                "fitted_q_active": sub_learned["fitted_q_active"],
                "linucb": sub_learned["linucb"],
                "double_q": sub_learned["double_q"],
            }
            cal_idx = [i for i in train_indices[cut:] if BASELINE_ACTION in steps[i]["action_rewards"]]
            if len(cal_idx) >= 8:
                best_score = -1e9
                fallback_margin = -0.18
                fallback_cov = -1.0
                for m_cand in (-0.30, -0.18, -0.10, -0.04, 0.0, 0.04, 0.08):
                    m_rews: list[float] = []
                    m_traded = 0
                    for idx in cal_idx:
                        rec = steps[idx]
                        avail = tuple(a for a in QUOTEX_RL_ACTIONS if a in rec["action_rewards"])
                        sc = self._score_state_with_policy(
                            sub_shell,
                            vector=rec["vector"],
                            state_key=rec["state_key"],
                            is_unknown_regime=rec["is_unknown_regime"],
                            allowed_actions=avail,
                            regime_group=str(rec.get("regime_group", "RANGE_COMPRESS")),
                            uncertainty=float(rec.get("uncertainty", 0.0)),
                            abstention_margin=m_cand,
                        )
                        ch = sc["best_action"]
                        m_rews.append(float(rec["action_rewards"][ch]))
                        if ch != "ABSTAIN_WAIT":
                            m_traded += 1
                    cov_ratio = m_traded / len(cal_idx)
                    if cov_ratio > fallback_cov:
                        fallback_cov = cov_ratio
                        fallback_margin = float(m_cand)
                    # Anti-hacking floor: reject margins that starve coverage below 20%
                    if cov_ratio < 0.20:
                        continue
                    avg_r = float(np.mean(m_rews)) - (0.015 if m_cand != 0.0 else 0.0)
                    if avg_r > best_score:
                        best_score = avg_r
                        calibrated_margin = float(m_cand)
                if best_score < -1e8:
                    calibrated_margin = fallback_margin

        learned = self._fit_linucb_and_double_q(steps, train_indices)

        # Freeze learned weights and evaluate strictly out-of-sample on LOCKED_HOLDOUT
        frozen_shell: dict[str, Any] = {
            "otc_track": track,
            "trajectory_count": learned["trajectory_count"],
            "fitted_q_active": learned["fitted_q_active"],
            "abstention_margin": calibrated_margin,
            "linucb": learned["linucb"],
            "double_q": learned["double_q"],
        }

        rl_rewards: list[float] = []
        base_rewards: list[float] = []
        rl_net_bps_active: list[float] = []
        base_net_bps_all: list[float] = []
        base_hits: list[bool] = []
        traded_hits: list[bool] = []
        abstain_good: list[bool] = []
        action_counts: dict[str, int] = {a: 0 for a in QUOTEX_RL_ACTIONS}
        bandit_accum: dict[str, list[float]] = {a: [] for a in QUOTEX_RL_ACTIONS}
        q_accum: dict[str, list[float]] = {a: [] for a in QUOTEX_RL_ACTIONS}
        regime_rews: dict[str, list[float]] = {}
        regime_abstain: dict[str, list[int]] = {}

        for idx in holdout_indices:
            rec = steps[idx]
            rg = str(rec.get("regime_group", "RANGE_COMPRESS"))
            avail = tuple(a for a in QUOTEX_RL_ACTIONS if a in rec["action_rewards"])
            scored = self._score_state_with_policy(
                frozen_shell,
                vector=rec["vector"],
                state_key=rec["state_key"],
                is_unknown_regime=rec["is_unknown_regime"],
                allowed_actions=avail,
                regime_group=rg,
                uncertainty=float(rec.get("uncertainty", 0.0)),
                abstention_margin=calibrated_margin,
            )
            chosen = scored["best_action"]
            action_counts[chosen] += 1

            for a in QUOTEX_RL_ACTIONS:
                bandit_accum[a].append(scored["bandit_scores"][a])
                q_accum[a].append(scored["q_values"][a])

            rl_r = float(rec["action_rewards"][chosen])
            base_r = float(rec["action_rewards"][BASELINE_ACTION])
            rl_rewards.append(rl_r)
            base_rewards.append(base_r)
            nb_map = rec.get("action_net_bps") or {}
            base_net_bps_all.append(float(nb_map.get(BASELINE_ACTION, 0.0)))
            base_hits.append(bool(rec["action_hits"].get(BASELINE_ACTION, False)))
            regime_rews.setdefault(rg, []).append(rl_r)
            regime_abstain.setdefault(rg, []).append(1 if chosen == "ABSTAIN_WAIT" else 0)

            if chosen == "ABSTAIN_WAIT":
                abstain_good.append(bool(rec["action_hits"].get("ABSTAIN_WAIT", False)))
            else:
                traded_hits.append(bool(rec["action_hits"].get(chosen, False)))
                rl_net_bps_active.append(float(nb_map.get(chosen, 0.0)))

        n_eval = len(holdout_indices)
        n_traded = len(traded_hits)
        n_abstain = len(abstain_good)

        eval_avg_reward = round(float(np.mean(rl_rewards)), 6)
        baseline_avg_reward = round(float(np.mean(base_rewards)), 6)
        eval_policy_accuracy_pct = round(100.0 * sum(traded_hits) / n_traded, 2) if n_traded > 0 else 0.0
        baseline_accuracy_pct = round(100.0 * sum(base_hits) / n_eval, 2) if n_eval > 0 else 0.0
        eval_coverage_pct = round(100.0 * n_traded / n_eval, 2)
        eval_abstain_rate_pct = round(100.0 * n_abstain / n_eval, 2)
        eval_abstain_quality_pct = round(100.0 * sum(abstain_good) / n_abstain, 2) if n_abstain > 0 else 0.0
        eval_net_expectancy_bps = round(float(np.mean(rl_net_bps_active)), 3) if rl_net_bps_active else 0.0
        baseline_net_expectancy_bps = round(float(np.mean(base_net_bps_all)), 3) if base_net_bps_all else 0.0
        min_traded_gate = min(25, max(5, int(round(0.15 * n_eval))))
        participation_gate_passed = bool(eval_coverage_pct >= 15.0 and n_traded >= min_traded_gate)
        # Never claim RL improvement without meaningful active directional participation
        rl_improved = bool(eval_avg_reward > baseline_avg_reward and participation_gate_passed)

        eval_by_regime = {
            rg: {
                "count": len(vals),
                "avg_reward": round(float(np.mean(vals)), 4),
                "abstain_rate_pct": round(100.0 * float(np.mean(regime_abstain[rg])), 2),
            }
            for rg, vals in sorted(regime_rews.items())
            if vals
        }

        per_action_bandit_means = {
            a: round(float(np.mean(bandit_accum[a])), 4) if bandit_accum[a] else 0.0
            for a in QUOTEX_RL_ACTIONS
        }
        per_action_q_means = {
            a: round(float(np.mean(q_accum[a])), 4) if q_accum[a] else 0.0
            for a in QUOTEX_RL_ACTIONS
        }

        eval_summary = {
            "eval_avg_reward": eval_avg_reward,
            "baseline_avg_reward": baseline_avg_reward,
            "rl_improved_over_baseline": rl_improved,
            "participation_gate_passed": participation_gate_passed,
            "eval_min_coverage_gate_pct": 15.0,
            "eval_policy_accuracy_pct": eval_policy_accuracy_pct,
            "baseline_accuracy_pct": baseline_accuracy_pct,
            "eval_net_expectancy_bps": eval_net_expectancy_bps,
            "baseline_net_expectancy_bps": baseline_net_expectancy_bps,
            "eval_coverage_pct": eval_coverage_pct,
            "eval_abstain_rate_pct": eval_abstain_rate_pct,
            "eval_abstain_quality_pct": eval_abstain_quality_pct,
            "calibrated_abstention_margin": round(calibrated_margin, 4),
            "regime_policy_active": bool(learned["linucb"].get("regime_thetas")),
            "eval_by_regime": eval_by_regime,
            "per_action_bandit_means": per_action_bandit_means,
            "per_action_q_means": per_action_q_means,
            "eval_action_counts": action_counts,
        }

        policy_artifact = {
            "schema_version": QUOTEX_RL_POLICY_SCHEMA_VERSION,
            "otc_track": track,
            "execution_quarantined": EXECUTION_QUARANTINED,
            "is_executable": False,
            "auto_promotion_enabled": bool(settings.ENABLE_MODEL_AUTO_PROMOTION) and False,
            "research_only": True,
            "trained_at_utc": datetime.now(UTC).isoformat(),
            "spread_bps": round(max(0.0, _safe_float(spread_bps, 1.5)), 4),
            "abstention_margin": round(calibrated_margin, 4),
            "actions": list(QUOTEX_RL_ACTIONS),
            "feature_names": list(RL_CONTEXT_FEATURE_NAMES),
            "train_rows": len(train_indices),
            "holdout_rows": n_eval,
            "trajectory_count": learned["trajectory_count"],
            "fitted_q_active": learned["fitted_q_active"],
            "linucb": learned["linucb"],
            "double_q": learned["double_q"],
            "evaluation": eval_summary,
        }
        saved_path = self._save_policy(track, policy_artifact)

        return {
            "available": True,
            "otc_track": track,
            "policy_path": str(saved_path),
            "train_rows": len(train_indices),
            "holdout_rows": n_eval,
            "trajectory_count": learned["trajectory_count"],
            "fitted_q_active": learned["fitted_q_active"],
            **eval_summary,
            "execution_quarantined": EXECUTION_QUARANTINED,
        }

    def recommend_action(
        self,
        *,
        otc_classification: QuotexOTCClassification | str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """Recommend an isolated research action (`ABSTAIN_WAIT` or `PREDICT_*`) for one causal state."""
        track = _normalize_track(otc_classification)
        policy = self._load_policy(track)
        if policy is None:
            return {
                "available": False,
                "otc_track": track,
                "recommended_action": "ABSTAIN_WAIT",
                "recommended_horizon": None,
                "should_abstain": True,
                "bandit_scores": {a: 0.0 for a in QUOTEX_RL_ACTIONS},
                "q_values": {a: 0.0 for a in QUOTEX_RL_ACTIONS},
                "policy_confidence": 0.0,
                "rl_improved_over_baseline": False,
                "rationale": f"No trained {track} RL policy found; failing closed to ABSTAIN_WAIT.",
                "execution_quarantined": EXECUTION_QUARANTINED,
            }

        ctx_dict = context if isinstance(context, dict) else {}
        ctx_info = _extract_causal_signal_and_context(
            ctx_dict,
            track=track,
            default_spread_bps=_safe_float(policy.get("spread_bps"), 1.5),
        )

        allowed: tuple[str, ...] = QUOTEX_RL_ACTIONS
        raw_avail = ctx_dict.get("available_horizons")
        if isinstance(raw_avail, (list, tuple, set)):
            norm_hz = {str(h).strip().lower() for h in raw_avail}
            filtered = tuple(
                a for a in QUOTEX_RL_ACTIONS
                if a == "ABSTAIN_WAIT" or (ACTION_TO_HORIZON[a] in norm_hz)
            )
            if filtered:
                allowed = filtered

        scored = self._score_state_with_policy(
            policy,
            vector=ctx_info["vector"],
            state_key=ctx_info["state_key"],
            is_unknown_regime=ctx_info["is_unknown_regime"],
            allowed_actions=allowed,
            regime_group=str(ctx_info.get("regime_group", "RANGE_COMPRESS")),
            uncertainty=float(ctx_info.get("uncertainty", 0.0)),
        )
        best_action = scored["best_action"]
        should_abstain = best_action == "ABSTAIN_WAIT"
        rec_hz = ACTION_TO_HORIZON[best_action]
        eval_meta = policy.get("evaluation", {})
        rl_improved = bool(eval_meta.get("rl_improved_over_baseline", False))

        if ctx_info["is_unknown_regime"]:
            rationale = f"{track} RL safety abstention triggered: unknown/unreliable regime state ({ctx_info['state_key']})."
        elif should_abstain:
            rationale = (
                f"{track} RL recommends ABSTAIN_WAIT in {ctx_info['state_key']} "
                f"(bandit={scored['bandit_scores'][best_action]:.3f}, Q={scored['q_values'][best_action]:.3f}, unc={ctx_info['uncertainty']:.2f})."
            )
        else:
            rationale = (
                f"{track} RL recommends {best_action} (horizon={rec_hz}) in {ctx_info['state_key']} "
                f"(bandit={scored['bandit_scores'][best_action]:.3f}, Q={scored['q_values'][best_action]:.3f}, "
                f"conf={scored['policy_confidence']:.3f})."
            )

        return {
            "available": True,
            "otc_track": track,
            "recommended_action": best_action,
            "recommended_horizon": rec_hz,
            "should_abstain": should_abstain,
            "regime_group": ctx_info.get("regime_group", "RANGE_COMPRESS"),
            "uncertainty": round(float(ctx_info.get("uncertainty", 0.0)), 4),
            "abstention_margin_applied": round(_safe_float(policy.get("abstention_margin"), 0.0), 4),
            "bandit_scores": scored["bandit_scores"],
            "q_values": scored["q_values"],
            "policy_confidence": scored["policy_confidence"],
            "rl_improved_over_baseline": rl_improved,
            "rationale": rationale,
            "execution_quarantined": EXECUTION_QUARANTINED,
        }

    def get_rl_status(self) -> dict[str, Any]:
        """Return isolated status summaries for both OTC and NON_OTC RL policies."""
        tracks_out: dict[str, Any] = {}
        for track in ("OTC", "NON_OTC"):
            path = self._policy_path(track)
            policy = self._load_policy(track)
            if policy is None:
                tracks_out[track] = {
                    "available": False,
                    "otc_track": track,
                    "policy_path": str(path),
                    "execution_quarantined": EXECUTION_QUARANTINED,
                }
                continue
            eval_meta = policy.get("evaluation", {})
            tracks_out[track] = {
                "available": True,
                "otc_track": track,
                "policy_path": str(path),
                "schema_version": policy.get("schema_version", QUOTEX_RL_POLICY_SCHEMA_VERSION),
                "trained_at_utc": policy.get("trained_at_utc"),
                "train_rows": int(policy.get("train_rows", 0)),
                "holdout_rows": int(policy.get("holdout_rows", 0)),
                "trajectory_count": int(policy.get("trajectory_count", 0)),
                "fitted_q_active": bool(policy.get("fitted_q_active", False)),
                "eval_avg_reward": eval_meta.get("eval_avg_reward"),
                "baseline_avg_reward": eval_meta.get("baseline_avg_reward"),
                "rl_improved_over_baseline": bool(eval_meta.get("rl_improved_over_baseline", False)),
                "eval_policy_accuracy_pct": eval_meta.get("eval_policy_accuracy_pct"),
                "eval_coverage_pct": eval_meta.get("eval_coverage_pct"),
                "eval_abstain_rate_pct": eval_meta.get("eval_abstain_rate_pct"),
                "eval_abstain_quality_pct": eval_meta.get("eval_abstain_quality_pct"),
                "per_action_bandit_means": eval_meta.get("per_action_bandit_means", {}),
                "per_action_q_means": eval_meta.get("per_action_q_means", {}),
                "execution_quarantined": EXECUTION_QUARANTINED,
            }

        return {
            "subsystem": "QUOTEX_RL_RESEARCH_INTELLIGENCE",
            "execution_quarantined": EXECUTION_QUARANTINED,
            "is_executable": False,
            "auto_promotion_enabled": False,
            "research_root": str(self.research_root),
            "rl_dir": str(self.rl_dir),
            "actions": list(QUOTEX_RL_ACTIONS),
            "tracks": tracks_out,
        }

    def build_trajectories_from_resolved_outcomes(
        self,
        outcomes: list[dict[str, Any]],
        *,
        otc_classification: QuotexOTCClassification | str,
        genuine_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Stage 11: Convert genuine immutable resolved prediction-outcomes into non-fabricated RL trajectories."""
        track = _normalize_track(otc_classification)
        trajectories: list[dict[str, Any]] = []
        hz_action_map = {"5m": "PREDICT_5M", "15m": "PREDICT_15M", "30m": "PREDICT_30M", "1h": "PREDICT_1H"}

        ordered = sorted(
            (o for o in outcomes if isinstance(o, dict)),
            key=lambda r: str(r.get("resolved_bar_timestamp_utc") or r.get("bar_timestamp_utc") or ""),
        )
        for o in ordered:
            if str(o.get("otc_classification", "")).upper() != track:
                continue
            if genuine_only:
                if not bool(o.get("is_genuine_outcome", False)):
                    continue
                if str(o.get("resolution_provenance_tier", "")) in ("TEST_FIXTURE", "UNKNOWN_PROVENANCE"):
                    continue
            sig = str(o.get("signal", "HOLD")).upper()
            if sig == "NO_TRADE":
                continue

            hz = str(o.get("prediction_horizon", "15m")).lower()
            action = "ABSTAIN_WAIT" if sig == "HOLD" else hz_action_map.get(hz, "PREDICT_15M")
            p_up = _safe_float(o.get("buy_probability"), 0.5)
            conf = _safe_float(o.get("confidence"), 0.5)
            unc = _safe_float(o.get("epistemic_uncertainty"), _safe_float(o.get("aleatoric_uncertainty"), 0.4))
            ret_pct = _safe_float(o.get("return_pct"), 0.0) / 100.0
            eff_w = max(0.20, min(1.0, _safe_float(o.get("effective_independent_weight"), 1.0)))

            if sig == "HOLD":
                # Conservative opportunity-aware reward for abstaining
                reward = (0.15 if abs(ret_pct) < 0.0005 else -0.05) * eff_w
            elif o.get("correct") is True:
                reward = (0.85 + min(0.35, abs(ret_pct) * 20.0)) * eff_w
            elif o.get("correct") is False:
                reward = (-1.10 - min(0.40, abs(ret_pct) * 20.0)) * eff_w
            else:
                reward = 0.0

            ext_unc = _safe_float(o.get("external_context_uncertainty"), 0.0)
            ext_ev_risk = _safe_float(o.get("macro_event_risk"), 0.0)
            stab_v = _clip(_safe_float(o.get("regime_stability_score"), 0.5), 0.0, 1.0)
            unc_eff = _clip(max(unc, 0.60 * ext_unc + 0.40 * ext_ev_risk), 0.0, 1.0)
            state_vec = np.asarray(
                [
                    1.0,
                    (p_up - 0.5) * 2.0,
                    abs(p_up - 0.5) * 2.0,
                    stab_v,
                    min(2.0, abs(ret_pct) * 100.0),
                    0.0,
                    1.0 if track == "OTC" else 0.0,
                    1.0 if bool(o.get("unsupervised_is_unknown", False)) else ext_ev_risk,
                    0.15,
                    0.75 if str(o.get("liquidity_state", "NORMAL")) != "SESSION_ROLLOVER_ILLIQUID" else 0.35,
                    unc_eff,
                    conf,
                ],
                dtype=np.float64,
            )
            reg_clean = str(o.get("market_regime", "RANGING")).upper()
            s_key = f"{reg_clean}|TRANS={o.get('regime_transition_state', 'STABLE')}|EXT={o.get('volatility_context', 'NORMAL')}"
            trajectories.append({
                "prediction_id": o.get("prediction_id"),
                "instrument": o.get("instrument"),
                "horizon": hz,
                "regime": reg_clean,
                "action": action,
                "reward": round(float(reward), 5),
                "weight": round(float(eff_w), 4),
                "correct": o.get("correct"),
                "state_key": s_key,
                "vector": state_vec.tolist(),
                "external_context_agreement": o.get("candle_vs_external_agreement"),
                "macro_event_risk": round(float(ext_ev_risk), 4),
                "resolved_bar_timestamp_utc": o.get("resolved_bar_timestamp_utc", ""),
            })
        return trajectories

    def train_from_resolved_outcomes(
        self,
        outcomes: list[dict[str, Any]],
        *,
        otc_classification: QuotexOTCClassification | str,
        genuine_only: bool = True,
        min_trajectories: int = 12,
    ) -> dict[str, Any]:
        """Update isolated RL bandit & Double-Q evaluation from genuine prediction-outcome trajectories."""
        track = _normalize_track(otc_classification)
        trajs = self.build_trajectories_from_resolved_outcomes(
            outcomes,
            otc_classification=track,
            genuine_only=genuine_only,
        )
        eff_traj_total = round(sum(float(t.get("weight", 1.0) or 1.0) for t in trajs), 2)
        if eff_traj_total < max(4.0, float(min_trajectories)):
            return {
                "available": False,
                "otc_track": track,
                "trajectory_source": "GENUINE_RESOLVED_OUTCOMES",
                "trajectory_count": len(trajs),
                "effective_independent_trajectories": eff_traj_total,
                "required_min_trajectories": int(min_trajectories),
                "status": "INSUFFICIENT_GENUINE_OUTCOME_TRAJECTORIES",
                "advisory_only": True,
                "execution_quarantined": EXECUTION_QUARANTINED,
            }

        split_idx = max(8, int(len(trajs) * 0.70))
        tr_trajs = trajs[:split_idx]
        ev_trajs = trajs[split_idx:] or trajs[-max(4, len(trajs) // 4):]

        by_action: dict[str, list[float]] = {a: [] for a in QUOTEX_RL_ACTIONS}
        by_state_action: dict[str, dict[str, float]] = {}
        by_regime_acc: dict[str, dict[str, Any]] = {}
        tr_rewards: list[float] = []
        for t in tr_trajs:
            act = str(t["action"])
            rew = float(t["reward"])
            tr_rewards.append(rew)
            sk = str(t["state_key"])
            by_action.setdefault(act, []).append(rew)
            bucket = by_state_action.setdefault(sk, {})
            prev = bucket.get(act, 0.0)
            bucket[act] = round(0.80 * prev + 0.20 * rew, 5)

        per_action_means = {
            a: round(float(np.mean(vals)), 5) if vals else 0.0
            for a, vals in by_action.items()
        }
        eval_rewards = [float(t["reward"]) for t in ev_trajs]
        dir_eval = [t for t in ev_trajs if t["action"] != "ABSTAIN_WAIT" and t["correct"] is not None]
        eval_acc: float | None = round(100.0 * sum(1 for t in dir_eval if t["correct"]) / len(dir_eval), 2) if dir_eval else None
        abstain_cnt = sum(1 for t in ev_trajs if t["action"] == "ABSTAIN_WAIT")
        for t in ev_trajs:
            rk = str(t.get("regime") or str(t.get("state_key", "UNKNOWN")).split("|", 1)[0])
            rb = by_regime_acc.setdefault(rk, {"rewards": [], "dir_total": 0, "dir_wins": 0})
            rb["rewards"].append(float(t["reward"]))
            if t["action"] != "ABSTAIN_WAIT" and t["correct"] is not None:
                rb["dir_total"] += 1
                if t["correct"] is True:
                    rb["dir_wins"] += 1
        by_regime_summary = {
            rk: {
                "count": len(rv["rewards"]),
                "avg_reward": round(float(np.mean(rv["rewards"])), 5) if rv["rewards"] else 0.0,
                "accuracy_pct": round(100.0 * rv["dir_wins"] / rv["dir_total"], 2) if rv["dir_total"] > 0 else None,
            }
            for rk, rv in sorted(by_regime_acc.items())
        }
        tr_avg_r = float(np.mean(tr_rewards)) if tr_rewards else 0.0
        ev_avg_r = float(np.mean(eval_rewards)) if eval_rewards else 0.0
        stability_score = round(max(0.0, min(1.0, 1.0 - abs(tr_avg_r - ev_avg_r))), 4)

        return {
            "available": True,
            "otc_track": track,
            "trajectory_source": "GENUINE_RESOLVED_OUTCOMES",
            "status": "OUTCOME_TRAJECTORY_UPDATED",
            "trajectory_count": len(trajs),
            "effective_independent_trajectories": eff_traj_total,
            "train_count": len(tr_trajs),
            "eval_count": len(ev_trajs),
            "eval_avg_reward": round(ev_avg_r, 5),
            "policy_stability_score": stability_score,
            "by_regime": by_regime_summary,
            "eval_policy_accuracy_pct": eval_acc,
            "eval_abstain_rate_pct": round(100.0 * abstain_cnt / max(1, len(ev_trajs)), 2),
            "per_action_mean_reward": per_action_means,
            "state_action_table_size": len(by_state_action),
            "advisory_only": True,
            "execution_quarantined": EXECUTION_QUARANTINED,
        }
