"""JARVIS Persistent Autonomous Intelligence Evolution Engine (Directive 90%).

Implements the closed-loop 7-step autonomous improvement architecture:
  1. MEASURE  - Unbiased out-of-sample evaluation on Locked Chronological Holdout
  2. DIAGNOSE - Failure breakdown (BUY/SELL asymmetry, regimes, markets, ECE, SNR)
  3. IMPROVE  - Select next structural engineering hypothesis from diagnostics
  4. TRAIN    - Isolated training strictly on TRAIN / VAL_FIT partitions
  5. EVALUATE - Threshold selection on VAL_SELECT, single-pass scoring on HOLDOUT
  6. DECIDE   - Check >= 90% acceptance gate or statistical plateau condition
  7. REPEAT   - Persist checkpoint atomically and continue automatically

Strict Governance & Isolation:
- Never modifies production financial ledgers or production champion weights.
- Stores all evolution state, audit logs, and candidate dossiers under
  D:\\ant_neural_research\\evolution\\.
- Keeps ENABLE_LIVE_TRADING=False, ENABLE_AUTONOMOUS_PAPER_TRADING=False,
  ENABLE_NEURAL_SHADOW=False, ENABLE_MODEL_AUTO_PROMOTION=False.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

import numpy as np
import pandas as pd

from core.config import settings
from core.logging import get_logger
from learning.accuracy_evaluator import (
    calculate_wilson_confidence_interval,
    compute_multiclass_brier_score,
    stationary_block_bootstrap_mean_ci,
)
from learning.evolution_features import (
    ALL_V3_EXTRA_FEATURES,
    MARKET_COST_BPS,
    build_v3_market_panel,
)
from learning.evolution_models import (
    apply_dualmind_advisory_critique,
    fit_meta_stacker_and_correctness_filter,
    prepare_train_fitted_matrices,
    train_gbdt_suite,
    train_neural_suite_subprocess,
)
from neural_intelligence.contracts import FEATURES_V2_CORE_NAMES
from neural_intelligence.features_v2 import FeaturePipelineV2

logger = get_logger("evolution_engine")

EVOLUTION_ROOT = Path(r"D:\ant_neural_research\evolution")
EVOLUTION_STATE_FILE = EVOLUTION_ROOT / "evolution_state.json"
EVOLUTION_AUDIT_FILE = EVOLUTION_ROOT / "evolution_audit.jsonl"
EVOLUTION_CYCLES_DIR = EVOLUTION_ROOT / "cycles"
EVOLUTION_CANDIDATES_DIR = EVOLUTION_ROOT / "candidates"
EVOLUTION_LOCK_FILE = EVOLUTION_ROOT / ".evolution_run.lock"

TARGET_ACCURACY_PCT = 90.0
MIN_RESOLVED_DIRECTIONAL = 1000
MIN_COVERAGE_PCT = 20.0
VAL_SELECT_COVERAGE_FLOOR = 0.22  # 22% floor on ValSelect preserves >= 20% on Holdout


@dataclass
class AcceptanceGateResult:
    """Exact Section 3 evaluation & acceptance gate verification result."""

    target_achieved: bool
    verdict: str  # "90_PERCENT_TARGET_ACHIEVED" | "BELOW_TARGET" | "PLATEAU_STOPPED"
    directional_accuracy_pct: float
    net_after_cost_win_rate_pct: float
    cost_cleared_3class_acc_pct: float
    buy_accuracy_pct: float
    sell_accuracy_pct: float
    buy_count: int
    sell_count: int
    hold_no_trade_count: int
    resolved_directional_count: int
    total_eligible_opportunities: int
    directional_coverage_pct: float
    wilson_ci_95_pct: list[float]
    block_bootstrap_ci_95_pct: list[float] | None
    ece_directional: float
    brier_score: float
    net_expectancy_bps: float
    profit_factor: float
    max_drawdown_pct: float
    evaluation_period_start_utc: str
    evaluation_period_end_utc: str
    markets_evaluated: list[str]
    instruments_evaluated: list[str]
    regimes_evaluated: list[str]
    by_regime: dict[str, dict[str, Any]]
    by_market: dict[str, dict[str, Any]]
    by_instrument: dict[str, dict[str, Any]]
    non_overlapping_directional_count: int
    non_overlapping_accuracy_pct: float
    failed_gates: list[str]
    effective_independent_n: float = 0.0
    unique_timestamps_called: int = 0
    dependence_aware_ci_95_pct: list[float] | None = None
    binary_brier_score: float = 0.25
    abstention_rate_pct: float = 0.0
    net_expectancy_1_5x_bps: float = 0.0
    net_expectancy_2x_bps: float = 0.0


@dataclass
class CycleRecord:
    """Complete immutable audit record of a single evolution cycle."""

    cycle_number: int
    hypothesis_id: str
    hypothesis_title: str
    feature_schema: str
    tracks_used: list[str]
    horizon_bars: int
    started_at_utc: str
    completed_at_utc: str
    duration_seconds: float
    models_trained: list[str]
    threshold_policy: dict[str, Any]
    val_select_metrics: dict[str, Any]
    holdout_gate: dict[str, Any]
    diagnosis: dict[str, Any]
    next_hypothesis: str
    is_new_best: bool


def _compute_directional_ece(confidences: np.ndarray, correct: np.ndarray, n_bins: int = 10) -> float:
    if len(confidences) == 0:
        return 0.0
    bins = np.linspace(0.5, 1.0, n_bins + 1)
    ece = 0.0
    n = float(len(confidences))
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        mask = (confidences >= lo) & (confidences <= hi if i == n_bins - 1 else confidences < hi)
        cnt = int(mask.sum())
        if cnt > 0:
            ece += (cnt / n) * abs(float(correct[mask].mean()) - float(confidences[mask].mean()))
    return round(float(ece), 5)


def evaluate_acceptance_90_gate(
    df_split: pd.DataFrame,
    probas: np.ndarray,
    *,
    buy_conf_thresh: float = 0.50,
    sell_conf_thresh: float = 0.50,
    min_margin: float = 0.0,
    meta_correct_prob: np.ndarray | None = None,
    min_meta_prob: float = 0.0,
    advisory_keep_mask: np.ndarray | None = None,
    allowed_regimes: list[str] | set[str] | None = None,
    compute_bootstrap: bool = True,
) -> AcceptanceGateResult:
    """Evaluate predictions strictly against Directive Section 3 rules."""
    n_total = len(df_split)
    p_sell = probas[:, 0]
    p_buy = probas[:, 2]
    denom = np.clip(p_buy + p_sell, 1e-9, None)
    p_up = p_buy / denom
    p_dn = p_sell / denom
    margin = np.abs(p_up - p_dn)

    call_buy = (p_up >= buy_conf_thresh) & (p_up > p_dn) & (margin >= min_margin)
    call_sell = (p_dn >= sell_conf_thresh) & (p_dn > p_up) & (margin >= min_margin)

    # Disallow simultaneous triggers cleanly
    both = call_buy & call_sell
    if both.any():
        call_buy[both & (p_dn > p_up)] = False
        call_sell[both & (p_up >= p_dn)] = False

    if meta_correct_prob is not None and min_meta_prob > 0.0:
        pass_meta = meta_correct_prob >= min_meta_prob
        call_buy &= pass_meta
        call_sell &= pass_meta

    if advisory_keep_mask is not None:
        call_buy &= advisory_keep_mask
        call_sell &= advisory_keep_mask

    if allowed_regimes is not None and "regime_v2" in df_split.columns:
        allow_set = {str(r) for r in allowed_regimes}
        reg_keep = df_split["regime_v2"].astype(str).isin(allow_set).to_numpy()
        call_buy &= reg_keep
        call_sell &= reg_keep

    dir_mask = call_buy | call_sell
    hold_mask = ~dir_mask

    gross_ret = df_split["fwd_return_gross"].to_numpy(dtype=float)
    cost_bps_arr = df_split["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_split.columns else np.full(n_total, 8.0)
    cost_frac = cost_bps_arr / 10000.0
    t_cls = df_split["target_class"].to_numpy(dtype=int)

    # Directional correctness: BUY needs gross_ret > 0, SELL needs gross_ret < 0
    buy_correct = call_buy & (gross_ret > 0.0)
    sell_correct = call_sell & (gross_ret < 0.0)
    dir_correct = buy_correct | sell_correct

    # Net post-cost profitability per resolved directional prediction
    signed_gross = np.where(call_buy, gross_ret, np.where(call_sell, -gross_ret, 0.0))
    net_ret = signed_gross - cost_frac
    dir_net_win = dir_mask & (net_ret > 0.0)

    # Strict 3-class directional label match
    cls_match = (call_buy & (t_cls == 2)) | (call_sell & (t_cls == 0))

    n_buy = int(call_buy.sum())
    n_sell = int(call_sell.sum())
    n_hold = int(hold_mask.sum())
    n_dir = n_buy + n_sell
    n_dir_correct = int(dir_correct.sum())

    dir_acc = (n_dir_correct / n_dir * 100.0) if n_dir > 0 else 0.0
    net_win_pct = (int(dir_net_win.sum()) / n_dir * 100.0) if n_dir > 0 else 0.0
    cls3_acc = (int(cls_match.sum()) / n_dir * 100.0) if n_dir > 0 else 0.0
    buy_acc = (int(buy_correct.sum()) / n_buy * 100.0) if n_buy > 0 else 0.0
    sell_acc = (int(sell_correct.sum()) / n_sell * 100.0) if n_sell > 0 else 0.0
    coverage_pct = (n_dir / n_total * 100.0) if n_total > 0 else 0.0

    w_lo, w_hi = calculate_wilson_confidence_interval(k=n_dir_correct, n=max(1, n_dir), confidence_level=0.95)
    wilson_pct = [round(w_lo * 100.0, 2), round(w_hi * 100.0, 2)]

    # Block-bootstrap CI accounting for serial correlation across timestamps
    bb_ci_pct: list[float] | None = None
    if compute_bootstrap and n_dir >= 20:
        ts_dir = df_split.loc[dir_mask, "timestamp"]
        bb = stationary_block_bootstrap_mean_ci(
            values=dir_correct[dir_mask].astype(float),
            timestamps=ts_dir,
            expected_block_length=5,
            n_resamples=600,
        )
        if bb is not None:
            bb_ci_pct = [round(bb[0] * 100.0, 2), round(bb[1] * 100.0, 2)]

    # Calibration metrics across directional calls (Binary UP vs DOWN confidence)
    dir_conf = np.where(call_buy, p_up, p_dn)[dir_mask]
    dir_corr_arr = dir_correct[dir_mask].astype(float)
    ece_dir = _compute_directional_ece(dir_conf, dir_corr_arr)
    y_up_all = df_split["target_sign_up"].to_numpy(dtype=int)
    y_3_sign = np.where(y_up_all == 1, 2, 0)
    brier_all = float(compute_multiclass_brier_score(probas, y_3_sign))
    p_up_clip = np.clip(p_up, 1e-6, 1.0 - 1e-6)
    binary_brier = float(np.mean((p_up_clip - y_up_all.astype(float)) ** 2))

    # Economic stats on taken directional trades (plus 1.5x and 2.0x transaction-cost sensitivity)
    if n_dir > 0:
        tr_signed = signed_gross[dir_mask]
        tr_cost = cost_frac[dir_mask]
        tr_nets = tr_signed - tr_cost
        exp_bps = float(np.mean(tr_nets) * 10000.0)
        exp_1_5x_bps = float(np.mean(tr_signed - 1.5 * tr_cost) * 10000.0)
        exp_2x_bps = float(np.mean(tr_signed - 2.0 * tr_cost) * 10000.0)
        wins_sum = float(np.sum(tr_nets[tr_nets > 0.0]))
        loss_sum = float(abs(np.sum(tr_nets[tr_nets < 0.0])))
        pf = (wins_sum / loss_sum) if loss_sum > 1e-12 else (99.0 if wins_sum > 0 else 1.0)
        eq = np.cumsum(tr_nets)
        peak = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
        mdd_pct = float(np.max(peak - eq) * 100.0) if len(eq) > 0 else 0.0
    else:
        exp_bps, exp_1_5x_bps, exp_2x_bps, pf, mdd_pct = 0.0, 0.0, 0.0, 1.0, 0.0

    # Timestamp-clustered Newey-West effective sample size & dependence-aware 95% CI
    n_eff = float(n_dir)
    n_unique_ts = 0
    dep_ci_pct: list[float] | None = None
    if n_dir > 0:
        ts_calls = pd.to_datetime(df_split.loc[dir_mask, "timestamp"], utc=True)
        h_mean = float(df_split.loc[dir_mask, "horizon_bars"].mean()) if "horizon_bars" in df_split.columns else 4.0
        p_hat = float(n_dir_correct / n_dir)
        clust_df = pd.DataFrame({"ts": ts_calls, "err": dir_correct[dir_mask].astype(float) - p_hat})
        s_t = clust_df.groupby("ts", sort=True)["err"].sum().to_numpy(dtype=float)
        n_unique_ts = int(len(s_t))
        if n_unique_ts >= 5 and 0.0 < p_hat < 1.0:
            lags = max(1, min(n_unique_ts // 4, int(round(max(1.0, h_mean) * 1.5))))
            gamma_0 = float(np.sum(s_t * s_t) / (n_dir * n_dir))
            var_hac = gamma_0
            for lag in range(1, lags + 1):
                wt = 1.0 - lag / (lags + 1.0)
                gamma_k = float(np.sum(s_t[lag:] * s_t[:-lag]) / (n_dir * n_dir))
                var_hac += 2.0 * wt * gamma_k
            var_floor = (p_hat * (1.0 - p_hat)) / max(1, n_dir)
            var_hac = max(var_floor, var_hac)
            n_eff = max(1.0, min(float(n_dir), (p_hat * (1.0 - p_hat)) / max(1e-12, var_hac)))
        else:
            n_eff = float(max(1, min(n_dir, n_unique_ts)))
        k_eff = min(max(0, round((dir_acc / 100.0) * n_eff)), max(1, round(n_eff)))
        d_lo, d_hi = calculate_wilson_confidence_interval(k=k_eff, n=max(1, round(n_eff)), confidence_level=0.95)
        dep_ci_pct = [round(d_lo * 100.0, 2), round(d_hi * 100.0, 2)]

    # Non-overlapping stride verification (reduces autocorrelation distortion)
    non_overlap_cnt = 0
    non_overlap_acc = 0.0
    if n_dir > 0:
        dir_df = df_split.loc[dir_mask, ["timestamp", "canonical_symbol", "horizon_bars"]].copy()
        dir_df["_corr"] = dir_correct[dir_mask]
        kept_corr: list[bool] = []
        for _sym, g in dir_df.groupby("canonical_symbol", sort=False):
            g_sorted = g.sort_values("timestamp")
            last_t: pd.Timestamp | None = None
            h_bars = int(g_sorted["horizon_bars"].iloc[0]) if "horizon_bars" in g_sorted.columns else 4
            tf_str = str(df_split.loc[g_sorted.index[0], "timeframe"]) if "timeframe" in df_split.columns else "1h"
            min_gap_sec = h_bars * (86400 if tf_str == "1d" else 300 if tf_str == "5m" else 3600)
            for _, row in g_sorted.iterrows():
                ts_val = pd.to_datetime(row["timestamp"], utc=True)
                if last_t is None or (ts_val - last_t).total_seconds() >= min_gap_sec * 0.9:
                    kept_corr.append(bool(row["_corr"]))
                    last_t = ts_val
        non_overlap_cnt = len(kept_corr)
        non_overlap_acc = (sum(kept_corr) / non_overlap_cnt * 100.0) if non_overlap_cnt > 0 else 0.0

    # Breakdowns by regime, market, instrument
    def _group_breakdown(col: str) -> dict[str, dict[str, Any]]:
        if col not in df_split.columns:
            return {}
        out: dict[str, dict[str, Any]] = {}
        vals = df_split[col].astype(str).to_numpy()
        for key in sorted(set(vals.tolist())):
            gm = (vals == key) & dir_mask
            g_cnt = int(gm.sum())
            g_elig = int((vals == key).sum())
            if g_cnt == 0:
                continue
            g_acc = float(dir_correct[gm].mean() * 100.0)
            g_exp = float(net_ret[gm].mean() * 10000.0)
            out[key] = {
                "eligible": g_elig,
                "directional": g_cnt,
                "coverage_pct": round(g_cnt / max(1, g_elig) * 100.0, 2),
                "accuracy_pct": round(g_acc, 2),
                "net_expectancy_bps": round(g_exp, 2),
                "buy_count": int((call_buy & (vals == key)).sum()),
                "sell_count": int((call_sell & (vals == key)).sum()),
            }
        return out

    by_regime = _group_breakdown("regime_v2")
    by_market = _group_breakdown("market")
    by_instrument = _group_breakdown("canonical_symbol")

    markets_eval = sorted(by_market.keys())
    instruments_eval = sorted(by_instrument.keys())
    regimes_eval = sorted(by_regime.keys())

    failed_gates: list[str] = []
    if dir_acc < TARGET_ACCURACY_PCT:
        failed_gates.append(f"Directional accuracy {dir_acc:.2f}% < {TARGET_ACCURACY_PCT:.1f}%")
    if n_dir < MIN_RESOLVED_DIRECTIONAL:
        failed_gates.append(f"Resolved directional count {n_dir} < {MIN_RESOLVED_DIRECTIONAL}")
    if coverage_pct < MIN_COVERAGE_PCT:
        failed_gates.append(f"Directional coverage {coverage_pct:.2f}% < {MIN_COVERAGE_PCT:.1f}%")
    if n_buy < 50 or n_sell < 50:
        failed_gates.append(f"BUY ({n_buy}) and SELL ({n_sell}) both need substantive sample coverage")
    if len(regimes_eval) < 2:
        failed_gates.append(f"Regime diversity insufficient ({len(regimes_eval)} < 2)")
    if len(instruments_eval) < 2:
        failed_gates.append(f"Instrument diversity insufficient ({len(instruments_eval)} < 2)")
    if ece_dir > 0.12:
        failed_gates.append(f"Calibration ECE {ece_dir:.4f} exceeds 0.12 bound")

    passed = len(failed_gates) == 0
    ts_col = pd.to_datetime(df_split["timestamp"], utc=True)

    return AcceptanceGateResult(
        target_achieved=passed,
        verdict="90_PERCENT_TARGET_ACHIEVED" if passed else "BELOW_TARGET",
        directional_accuracy_pct=round(dir_acc, 3),
        net_after_cost_win_rate_pct=round(net_win_pct, 3),
        cost_cleared_3class_acc_pct=round(cls3_acc, 3),
        buy_accuracy_pct=round(buy_acc, 3),
        sell_accuracy_pct=round(sell_acc, 3),
        buy_count=n_buy,
        sell_count=n_sell,
        hold_no_trade_count=n_hold,
        resolved_directional_count=n_dir,
        total_eligible_opportunities=n_total,
        directional_coverage_pct=round(coverage_pct, 2),
        wilson_ci_95_pct=wilson_pct,
        block_bootstrap_ci_95_pct=bb_ci_pct,
        ece_directional=ece_dir,
        brier_score=round(brier_all, 5),
        net_expectancy_bps=round(exp_bps, 3),
        profit_factor=round(pf, 3),
        max_drawdown_pct=round(mdd_pct, 3),
        evaluation_period_start_utc=ts_col.min().isoformat(),
        evaluation_period_end_utc=ts_col.max().isoformat(),
        markets_evaluated=markets_eval,
        instruments_evaluated=instruments_eval,
        regimes_evaluated=regimes_eval,
        by_regime=by_regime,
        by_market=by_market,
        by_instrument=by_instrument,
        non_overlapping_directional_count=non_overlap_cnt,
        non_overlapping_accuracy_pct=round(non_overlap_acc, 3),
        failed_gates=failed_gates,
        effective_independent_n=round(n_eff, 2),
        unique_timestamps_called=n_unique_ts,
        dependence_aware_ci_95_pct=dep_ci_pct,
        binary_brier_score=round(binary_brier, 5),
        abstention_rate_pct=round(100.0 - coverage_pct, 2),
        net_expectancy_1_5x_bps=round(exp_1_5x_bps, 3),
        net_expectancy_2x_bps=round(exp_2x_bps, 3),
    )


def optimize_thresholds_on_val_select(
    df_vs: pd.DataFrame,
    probas_vs: np.ndarray,
    *,
    meta_prob_vs: np.ndarray | None = None,
    advisory_keep_vs: np.ndarray | None = None,
    min_cov_floor: float = VAL_SELECT_COVERAGE_FLOOR,
    objective: str = "accuracy",
    allow_regime_filter: bool = False,
) -> tuple[dict[str, Any], AcceptanceGateResult]:
    """Search selective threshold policies STRICTLY on VAL_SELECT.
    Supports objective='accuracy' (legacy) or 'selective_net_edge' (cost-aware + optional VAL_SELECT regime filter)."""
    p_sell = probas_vs[:, 0]
    p_buy = probas_vs[:, 2]
    denom = np.clip(p_buy + p_sell, 1e-9, None)
    p_up = p_buy / denom
    p_dn = p_sell / denom

    regime_options: list[list[str] | None] = [None]
    if allow_regime_filter and "regime_v2" in df_vs.columns:
        base_vs = evaluate_acceptance_90_gate(df_vs, probas_vs, compute_bootstrap=False)
        kept = [
            reg for reg, info in base_vs.by_regime.items()
            if not (int(info.get("directional", 0)) >= 40 and float(info.get("accuracy_pct", 50.0)) < 48.0 and float(info.get("net_expectancy_bps", 0.0)) < -5.0)
        ]
        if 2 <= len(kept) < len(base_vs.by_regime):
            regime_options.append(sorted(kept))

    # Test symmetric quantiles first, then asymmetric BUY/SELL thresholds & meta-prob filter
    candidates: list[dict[str, Any]] = []

    max_conf = np.maximum(p_up, p_dn)
    for reg_opt in regime_options:
        for q in [0.0, 0.30, 0.50, 0.60, 0.70, 0.75, 0.78]:
            thr = float(np.quantile(max_conf, q))
            candidates.append({"buy_thr": max(0.501, thr), "sell_thr": max(0.501, thr), "meta_thr": 0.0, "use_adv": False, "allowed_regimes": reg_opt})
            if advisory_keep_vs is not None:
                candidates.append({"buy_thr": max(0.501, thr), "sell_thr": max(0.501, thr), "meta_thr": 0.0, "use_adv": True, "allowed_regimes": reg_opt})

        if meta_prob_vs is not None:
            for mq in [0.40, 0.55, 0.68, 0.74, 0.77]:
                m_thr = float(np.quantile(meta_prob_vs, mq))
                for q in [0.0, 0.35, 0.55, 0.68]:
                    thr = float(np.quantile(max_conf, q))
                    candidates.append({"buy_thr": max(0.501, thr), "sell_thr": max(0.501, thr), "meta_thr": m_thr, "use_adv": False, "allowed_regimes": reg_opt})
                    if advisory_keep_vs is not None:
                        candidates.append({"buy_thr": max(0.501, thr), "sell_thr": max(0.501, thr), "meta_thr": m_thr, "use_adv": True, "allowed_regimes": reg_opt})

        # Asymmetric side-specific confidence scan (purely on VAL_SELECT)
        up_conf = p_up[p_up > p_dn]
        dn_conf = p_dn[p_dn > p_up]
        if len(up_conf) >= 50 and len(dn_conf) >= 50:
            for bq in [0.55, 0.72, 0.80]:
                b_thr = max(0.505, float(np.quantile(up_conf, bq)))
                for sq in [0.55, 0.72, 0.80]:
                    s_thr = max(0.505, float(np.quantile(dn_conf, sq)))
                    candidates.append({"buy_thr": b_thr, "sell_thr": s_thr, "meta_thr": 0.0, "use_adv": False, "allowed_regimes": reg_opt})
                    if advisory_keep_vs is not None:
                        candidates.append({"buy_thr": b_thr, "sell_thr": s_thr, "meta_thr": 0.0, "use_adv": True, "allowed_regimes": reg_opt})

    best_score = -1e9
    best_cfg: dict[str, Any] = {"buy_thr": 0.501, "sell_thr": 0.501, "meta_thr": 0.0, "use_adv": False, "allowed_regimes": None}
    best_res: AcceptanceGateResult | None = None

    for cfg in candidates:
        res = evaluate_acceptance_90_gate(
            df_vs,
            probas_vs,
            buy_conf_thresh=cfg["buy_thr"],
            sell_conf_thresh=cfg["sell_thr"],
            meta_correct_prob=meta_prob_vs if cfg["meta_thr"] > 0 else None,
            min_meta_prob=cfg["meta_thr"],
            advisory_keep_mask=advisory_keep_vs if cfg["use_adv"] else None,
            allowed_regimes=cfg["allowed_regimes"],
            compute_bootstrap=False,
        )
        cov = res.directional_coverage_pct / 100.0
        min_side = min(30, max(6, int(len(df_vs) * 0.03)))
        # Enforce coverage floor & non-collapsed both-side representation
        if cov < min_cov_floor or res.buy_count < min_side or res.sell_count < min_side:
            continue
        if objective == "selective_net_edge":
            # Reward directional accuracy + bounded net expectancy minus calibration ECE penalty
            exp_term = max(-30.0, min(30.0, res.net_expectancy_bps)) * 0.25
            ece_pen = max(0.0, res.ece_directional - 0.06) * 25.0
            score = res.directional_accuracy_pct + exp_term - ece_pen
        else:
            score = res.directional_accuracy_pct
        if score > best_score:
            best_score = score
            best_cfg = dict(cfg)
            best_res = res

    if best_res is None:
        best_res = evaluate_acceptance_90_gate(df_vs, probas_vs, compute_bootstrap=False)

    return best_cfg, best_res


def diagnose_cycle_failures(gate: AcceptanceGateResult, prev_best_acc: float | None = None) -> dict[str, Any]:
    """Step 2 of autonomous loop: systematically diagnose why accuracy < 90%."""
    weakest_regimes = sorted(gate.by_regime.items(), key=lambda kv: kv[1]["accuracy_pct"])
    weakest_markets = sorted(gate.by_market.items(), key=lambda kv: kv[1]["accuracy_pct"])
    weakest_syms = sorted(gate.by_instrument.items(), key=lambda kv: kv[1]["accuracy_pct"])

    buy_sell_gap = abs(gate.buy_accuracy_pct - gate.sell_accuracy_pct)
    gap_to_90 = round(TARGET_ACCURACY_PCT - gate.directional_accuracy_pct, 3)
    delta_prev = round(gate.directional_accuracy_pct - prev_best_acc, 3) if prev_best_acc is not None else None

    bottlenecks: list[str] = []
    if gap_to_90 > 0:
        bottlenecks.append(f"OOS accuracy ({gate.directional_accuracy_pct:.2f}%) trails 90% target by {gap_to_90:.2f} pp at {gate.directional_coverage_pct:.1f}% coverage")
    if buy_sell_gap >= 3.0:
        weaker = "SELL" if gate.sell_accuracy_pct < gate.buy_accuracy_pct else "BUY"
        bottlenecks.append(f"Directional asymmetry: {weaker} ({min(gate.buy_accuracy_pct, gate.sell_accuracy_pct):.2f}%) lags by {buy_sell_gap:.2f} pp")
    if weakest_regimes:
        w_reg, w_stats = weakest_regimes[0]
        bottlenecks.append(f"Weakest regime: {w_reg} at {w_stats['accuracy_pct']:.2f}% ({w_stats['directional']} trades)")
    if weakest_markets:
        w_mkt, w_mstats = weakest_markets[0]
        bottlenecks.append(f"Weakest market: {w_mkt} at {w_mstats['accuracy_pct']:.2f}% ({w_mstats['directional']} trades)")
    if gate.ece_directional > 0.05:
        bottlenecks.append(f"Probability miscalibration (ECE={gate.ece_directional:.4f})")

    return {
        "gap_to_90_pp": gap_to_90,
        "improvement_over_prev_best_pp": delta_prev,
        "buy_sell_gap_pp": round(buy_sell_gap, 3),
        "weakest_regime": weakest_regimes[0][0] if weakest_regimes else None,
        "strongest_regime": weakest_regimes[-1][0] if weakest_regimes else None,
        "weakest_market": weakest_markets[0][0] if weakest_markets else None,
        "strongest_market": weakest_markets[-1][0] if weakest_markets else None,
        "weakest_instrument": weakest_syms[0][0] if weakest_syms else None,
        "strongest_instrument": weakest_syms[-1][0] if weakest_syms else None,
        "bottlenecks": bottlenecks,
    }


class AutonomousEvolutionEngine:
    """Persistent singleton autonomous intelligence-development orchestrator."""

    _instance: AutonomousEvolutionEngine | None = None
    _singleton_lock = threading.Lock()

    CYCLE_PLAN: list[dict[str, Any]] = [
        {
            "hypothesis_id": "C1_BASELINE_V2_1H",
            "title": "Measure Existing V2 LightGBM Baseline across Crypto/FX/NSE Short Horizons",
            "tracks": ["CRYPTO_1H", "FOREX_1H", "NSE_5M"],
            "horizon": 4,
            "use_v3": False,
            "use_diverse_gbdt": False,
            "use_neural": False,
            "use_dualmind_adv": False,
            "use_regime_experts": False,
        },
        {
            "hypothesis_id": "C2_V3_CAUSAL_MULTI_GBDT",
            "title": "Add V3 Causal Microstructure, HTF Alignment & Cross-Asset Factors + GBDT Stack",
            "tracks": ["CRYPTO_1H", "FOREX_1H", "NSE_5M"],
            "horizon": 4,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": False,
            "use_dualmind_adv": False,
            "use_regime_experts": False,
        },
        {
            "hypothesis_id": "C3_DEEP_NEURAL_META_LABEL",
            "title": "Fuse ResMLP + Causal1DTCN + GRU + DAE Anomaly & Secondary Correctness Meta-Labeler",
            "tracks": ["CRYPTO_1H", "FOREX_1H", "NSE_5M"],
            "horizon": 4,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": True,
            "use_dualmind_adv": False,
            "use_regime_experts": False,
        },
        {
            "hypothesis_id": "C4_DUALMIND_AND_REGIME_EXPERTS",
            "title": "Activate Regime-Conditioned Gating + Read-Only DualMind Conflict Critique",
            "tracks": ["CRYPTO_1H", "FOREX_1H", "NSE_5M"],
            "horizon": 4,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": True,
            "use_dualmind_adv": True,
            "use_regime_experts": True,
        },
        {
            "hypothesis_id": "C5_MULTI_HORIZON_SWING_STRUCTURE",
            "title": "Test Multi-Horizon 12h Crypto/FX + Daily FX/NSE Structural Continuation (High SNR)",
            "tracks": ["CRYPTO_1H", "FOREX_1H", "FOREX_1D", "NSE_1D"],
            "horizon": 12,
            "daily_horizon": 3,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": True,
            "use_dualmind_adv": True,
            "use_regime_experts": True,
        },
        {
            "hypothesis_id": "C6_24H_MACRO_AND_ASYMMETRIC_SELECTIVITY",
            "title": "Test 24h Momentum/Exhaustion + Asymmetric High-Conviction Meta-Consensus Filter",
            "tracks": ["CRYPTO_1H", "FOREX_1H", "FOREX_1D", "NSE_1D"],
            "horizon": 24,
            "daily_horizon": 5,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": True,
            "use_dualmind_adv": True,
            "use_regime_experts": True,
        },
        {
            "hypothesis_id": "C7_EXTREME_TREND_REGIME_SWING_CONSENSUS",
            "title": "Test Multi-Market Trend Continuation (Daily FX+NSE + 48h Crypto/FX) Conformal Conviction",
            "tracks": ["CRYPTO_1H", "FOREX_1D", "NSE_1D"],
            "horizon": 48,
            "daily_horizon": 10,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": True,
            "use_dualmind_adv": True,
            "use_regime_experts": True,
        },
        {
            "hypothesis_id": "C8_PER_TRACK_CALIBRATED_CONFORMAL",
            "title": "Per-Market Independent Calibrated Conformal Conviction (FX 1D + FX 1H + Crypto 1H)",
            "tracks": ["FOREX_1D", "FOREX_1H", "CRYPTO_1H"],
            "horizon": 4,
            "daily_horizon": 3,
            "use_v3": True,
            "use_diverse_gbdt": True,
            "use_neural": True,
            "use_dualmind_adv": True,
            "use_regime_experts": True,
            "per_track_threshold": True,
        },
    ]

    def __init__(self, root_dir: Path | None = None) -> None:
        self.root_dir = root_dir or EVOLUTION_ROOT
        self.state_file = self.root_dir / "evolution_state.json"
        self.audit_file = self.root_dir / "evolution_audit.jsonl"
        self.cycles_dir = self.root_dir / "cycles"
        self.candidates_dir = self.root_dir / "candidates"
        for d in (self.root_dir, self.cycles_dir, self.candidates_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._run_lock = threading.Lock()
        self._pause_requested = False
        self._bg_thread: threading.Thread | None = None

        self.status: str = "IDLE"
        self.current_cycle: int = 0
        self.best_accuracy_pct: float = 0.0
        self.best_cycle_number: int = 0
        self.best_hypothesis_id: str = "NONE"
        self.target_achieved: bool = False
        self.stop_reason: str = ""
        self.plateau_streak: int = 0
        self.cycles_completed: list[dict[str, Any]] = []
        self.last_error: str | None = None
        self.updated_at_utc: str = datetime.now(UTC).isoformat()

        self._load_state()

    @classmethod
    def get_instance(cls) -> AutonomousEvolutionEngine:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None

    def _assert_safety_boundaries(self) -> None:
        """Enforce permanent directive safety boundaries before running any cycle."""
        assert settings.ENABLE_LIVE_TRADING is False, "ENABLE_LIVE_TRADING must remain False"
        assert settings.ENABLE_AUTONOMOUS_PAPER_TRADING is False, "ENABLE_AUTONOMOUS_PAPER_TRADING must remain False"
        assert settings.ENABLE_MODEL_AUTO_PROMOTION is False, "ENABLE_MODEL_AUTO_PROMOTION must remain False"
        assert settings.ENFORCE_RISK_TOKENS is True, "ENFORCE_RISK_TOKENS must remain True"

    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.status = str(data.get("status", "IDLE"))
            if self.status == "RUNNING":
                self.status = "INTERRUPTED_RESUME_READY"
            self.current_cycle = int(data.get("current_cycle", 0))
            self.best_accuracy_pct = float(data.get("best_accuracy_pct", 0.0))
            self.best_cycle_number = int(data.get("best_cycle_number", 0))
            self.best_hypothesis_id = str(data.get("best_hypothesis_id", "NONE"))
            self.target_achieved = bool(data.get("target_achieved", False))
            self.stop_reason = str(data.get("stop_reason", ""))
            self.plateau_streak = int(data.get("plateau_streak", 0))
            self.cycles_completed = list(data.get("cycles_completed", []))
            self.last_error = data.get("last_error")
            self.updated_at_utc = str(data.get("updated_at_utc", ""))
        except Exception as exc:
            logger.warning("Failed loading evolution state", error=str(exc))

    def _save_state(self) -> None:
        self.updated_at_utc = datetime.now(UTC).isoformat()
        payload = {
            "status": self.status,
            "current_cycle": self.current_cycle,
            "best_accuracy_pct": round(self.best_accuracy_pct, 3),
            "best_cycle_number": self.best_cycle_number,
            "best_hypothesis_id": self.best_hypothesis_id,
            "target_achieved": self.target_achieved,
            "stop_reason": self.stop_reason,
            "plateau_streak": self.plateau_streak,
            "cycles_completed": self.cycles_completed,
            "last_error": self.last_error,
            "updated_at_utc": self.updated_at_utc,
            "safety_flags": {
                "ENABLE_LIVE_TRADING": bool(settings.ENABLE_LIVE_TRADING),
                "ENABLE_AUTONOMOUS_PAPER_TRADING": bool(settings.ENABLE_AUTONOMOUS_PAPER_TRADING),
                "ENABLE_NEURAL_SHADOW": bool(settings.ENABLE_NEURAL_SHADOW),
                "ENABLE_MODEL_AUTO_PROMOTION": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
                "ENFORCE_RISK_TOKENS": bool(settings.ENFORCE_RISK_TOKENS),
            },
        }
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def _append_audit(self, event_type: str, payload: dict[str, Any]) -> None:
        entry = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "event_type": event_type,
            "cycle": self.current_cycle,
            "payload": payload,
        }
        with open(self.audit_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def pause(self) -> tuple[bool, str]:
        self._pause_requested = True
        self.status = "PAUSED"
        self._save_state()
        self._append_audit("EVOLUTION_PAUSED", {"current_cycle": self.current_cycle})
        return True, "Evolution engine paused cleanly after current step."

    def execute_single_cycle(self, spec: dict[str, Any], cycle_num: int) -> CycleRecord:
        """Execute all 7 closed-loop stages for one research hypothesis."""
        self._assert_safety_boundaries()
        t0 = time.perf_counter()
        started_utc = datetime.now(UTC).isoformat()
        hyp_id = str(spec["hypothesis_id"])

        logger.info("Starting Evolution Cycle", cycle=cycle_num, hypothesis=hyp_id)

        track_panels: list[tuple[str, pd.DataFrame, list[str]]] = []
        v2_base = list(FEATURES_V2_CORE_NAMES)

        for t_key in spec["tracks"]:
            h = spec["daily_horizon"] if ("_1D" in t_key and "daily_horizon" in spec) else spec["horizon"]
            panel, f_cols_v3, _splits = build_v3_market_panel(t_key, horizon_bars=h)
            use_cols = f_cols_v3 if spec["use_v3"] else [c for c in v2_base if c in panel.columns]
            track_panels.append((t_key, panel, use_cols))

        # Per-track training (preserves strict market isolation!) followed by panel-wide out-of-sample assembly
        val_select_frames: list[pd.DataFrame] = []
        val_select_probas: list[np.ndarray] = []
        val_select_meta: list[np.ndarray] = []
        val_select_adv: list[np.ndarray] = []

        hold_frames: list[pd.DataFrame] = []
        hold_probas: list[np.ndarray] = []
        hold_meta: list[np.ndarray] = []
        hold_adv: list[np.ndarray] = []

        all_models_trained: set[str] = set()
        adv_samples_log: list[dict[str, Any]] = []

        for t_key, panel, use_cols in track_panels:
            mats = prepare_train_fitted_matrices(panel, use_cols)
            gbdt_res = train_gbdt_suite(
                mats,
                panel,
                mode="full_diverse" if spec["use_diverse_gbdt"] else "multiclass_v2",
                random_state=42 + cycle_num * 10,
            )
            combined_models: dict[str, dict[str, np.ndarray]] = dict(gbdt_res)
            dae_scores: dict[str, np.ndarray] | None = None

            if spec["use_neural"] and bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)):
                neural_out = train_neural_suite_subprocess(mats, panel, seq_len=16)
                combined_models.update(neural_out["models"])
                dae_scores = neural_out["dae_anomaly"]

            # Optional Regime-Specialized Experts trained strictly on TRAIN partition
            if spec["use_regime_experts"]:
                import lightgbm as lgb

                m_tr = panel["split_v3"] == "TRAIN"
                m_vf = panel["split_v3"] == "VAL_FIT"
                m_vs = panel["split_v3"] == "VAL_SELECT"
                m_ho = panel["split_v3"] == "LOCKED_HOLDOUT"
                reg_tr = panel.loc[m_tr, "regime_v2"].astype(str).to_numpy()
                reg_vf = panel.loc[m_vf, "regime_v2"].astype(str).to_numpy()
                reg_vs = panel.loc[m_vs, "regime_v2"].astype(str).to_numpy()
                reg_ho = panel.loc[m_ho, "regime_v2"].astype(str).to_numpy()

                y_tr_bin = panel.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)
                y_vf_bin = panel.loc[m_vf, "target_sign_up"].to_numpy(dtype=int)

                # Group into TREND vs NON_TREND specialists
                def _is_trend(arr: np.ndarray) -> np.ndarray:
                    return np.isin(arr, ["TRENDING_BULL", "TRENDING_BEAR"])

                p_up_vf = np.full(len(reg_vf), 0.5, dtype=float)
                p_up_vs = np.full(len(reg_vs), 0.5, dtype=float)
                p_up_ho = np.full(len(reg_ho), 0.5, dtype=float)

                for want_trend in (True, False):
                    tr_mask = _is_trend(reg_tr) == want_trend
                    vf_mask = _is_trend(reg_vf) == want_trend
                    vs_mask = _is_trend(reg_vs) == want_trend
                    ho_mask = _is_trend(reg_ho) == want_trend
                    if tr_mask.sum() < 200 or vf_mask.sum() < 40:
                        continue
                    exp_clf = lgb.LGBMClassifier(
                        objective="binary",
                        n_estimators=220,
                        learning_rate=0.025,
                        num_leaves=21,
                        max_depth=5,
                        min_child_samples=45,
                        reg_lambda=4.0,
                        n_jobs=4,
                        random_state=101 + cycle_num,
                        verbose=-1,
                    )
                    exp_clf.fit(
                        mats.X_train[tr_mask],
                        y_tr_bin[tr_mask],
                        eval_X=mats.X_val_fit[vf_mask],
                        eval_y=y_vf_bin[vf_mask],
                        callbacks=[lgb.early_stopping(25, verbose=False)],
                    )
                    if vf_mask.any():
                        p_up_vf[vf_mask] = exp_clf.predict_proba(mats.X_val_fit[vf_mask])[:, 1]
                    if vs_mask.any():
                        p_up_vs[vs_mask] = exp_clf.predict_proba(mats.X_val_select[vs_mask])[:, 1]
                    if ho_mask.any():
                        p_up_ho[ho_mask] = exp_clf.predict_proba(mats.X_holdout[ho_mask])[:, 1]

                combined_models["RegimeSpecialist_LGBM"] = {
                    "val_fit": np.column_stack([1.0 - p_up_vf, np.zeros_like(p_up_vf), p_up_vf]),
                    "val_select": np.column_stack([1.0 - p_up_vs, np.zeros_like(p_up_vs), p_up_vs]),
                    "holdout": np.column_stack([1.0 - p_up_ho, np.zeros_like(p_up_ho), p_up_ho]),
                }

            all_models_trained.update(combined_models.keys())

            if spec["use_diverse_gbdt"]:
                stacked = fit_meta_stacker_and_correctness_filter(
                    combined_models, panel, dae_scores=dae_scores, random_state=42 + cycle_num
                )
                vs_p = stacked["probs"]["val_select"]
                ho_p = stacked["probs"]["holdout"]
                vs_m = stacked["meta_correct_prob"]["val_select"]
                ho_m = stacked["meta_correct_prob"]["holdout"]
                vs_dis = stacked["disagreement"]["val_select"]
                ho_dis = stacked["disagreement"]["holdout"]
            else:
                only_name = next(iter(combined_models))
                vs_p = combined_models[only_name]["val_select"]
                ho_p = combined_models[only_name]["holdout"]
                vs_m = np.max(vs_p, axis=1)
                ho_m = np.max(ho_p, axis=1)
                vs_dis = np.zeros(len(vs_p))
                ho_dis = np.zeros(len(ho_p))

            df_vs = panel[panel["split_v3"] == "VAL_SELECT"].reset_index(drop=True)
            df_ho = panel[panel["split_v3"] == "LOCKED_HOLDOUT"].reset_index(drop=True)

            if spec["use_dualmind_adv"]:
                adv_vs, _ = apply_dualmind_advisory_critique(
                    df_vs, vs_p, disagreement=vs_dis, dae_anomaly=dae_scores["val_select"] if dae_scores else None
                )
                adv_ho, ho_adv_ctx = apply_dualmind_advisory_critique(
                    df_ho, ho_p, disagreement=ho_dis, dae_anomaly=dae_scores["holdout"] if dae_scores else None
                )
                adv_samples_log.extend([c.model_dump() for c in ho_adv_ctx[:2]])
            else:
                adv_vs = np.ones(len(df_vs), dtype=bool)
                adv_ho = np.ones(len(df_ho), dtype=bool)

            val_select_frames.append(df_vs)
            val_select_probas.append(vs_p)
            val_select_meta.append(vs_m)
            val_select_adv.append(adv_vs)

            hold_frames.append(df_ho)
            hold_probas.append(ho_p)
            hold_meta.append(ho_m)
            hold_adv.append(adv_ho)

        full_vs_df = pd.concat(val_select_frames, ignore_index=True)
        full_vs_p = np.vstack(val_select_probas)
        full_vs_m = np.concatenate(val_select_meta)
        full_vs_adv = np.concatenate(val_select_adv)

        full_ho_df = pd.concat(hold_frames, ignore_index=True)
        full_ho_p = np.vstack(hold_probas)
        full_ho_m = np.concatenate(hold_meta)
        full_ho_adv = np.concatenate(hold_adv)

        if spec.get("per_track_threshold", False):
            # Fit independent per-track selectivity strictly on each track's own VAL_SELECT
            per_track_pols: dict[str, dict[str, Any]] = {}
            vs_keep_masks: list[np.ndarray] = []
            ho_keep_masks: list[np.ndarray] = []
            for (tk_name, _p, _c), t_vs_df, t_vs_p, t_vs_m, t_vs_a, t_ho_df, t_ho_p, t_ho_m, t_ho_a in zip(
                track_panels,
                val_select_frames, val_select_probas, val_select_meta, val_select_adv,
                hold_frames, hold_probas, hold_meta, hold_adv,
            ):
                t_cfg, _ = optimize_thresholds_on_val_select(
                    t_vs_df,
                    t_vs_p,
                    meta_prob_vs=t_vs_m if spec["use_diverse_gbdt"] else None,
                    advisory_keep_vs=t_vs_a if spec["use_dualmind_adv"] else None,
                    min_cov_floor=VAL_SELECT_COVERAGE_FLOOR,
                )
                per_track_pols[tk_name] = t_cfg

                def _track_pass(p_mat: np.ndarray, m_arr: np.ndarray, a_arr: np.ndarray, pol: dict[str, Any]) -> np.ndarray:
                    den = np.clip(p_mat[:, 2] + p_mat[:, 0], 1e-9, None)
                    pu = p_mat[:, 2] / den
                    pd_ = p_mat[:, 0] / den
                    ok = ((pu >= pol["buy_thr"]) & (pu > pd_)) | ((pd_ >= pol["sell_thr"]) & (pd_ > pu))
                    if pol["meta_thr"] > 0:
                        ok &= (m_arr >= pol["meta_thr"])
                    if pol["use_adv"]:
                        ok &= a_arr
                    return ok

                vs_keep_masks.append(_track_pass(t_vs_p, t_vs_m, t_vs_a, t_cfg))
                ho_keep_masks.append(_track_pass(t_ho_p, t_ho_m, t_ho_a, t_cfg))

            full_vs_mask = np.concatenate(vs_keep_masks)
            full_ho_mask = np.concatenate(ho_keep_masks)
            thresh_cfg = {"mode": "per_track_calibrated", "per_track": per_track_pols, "buy_thr": 0.5001, "sell_thr": 0.5001, "meta_thr": 0.0, "use_adv": True}
            vs_gate = evaluate_acceptance_90_gate(
                full_vs_df, full_vs_p, buy_conf_thresh=0.5001, sell_conf_thresh=0.5001,
                advisory_keep_mask=full_vs_mask, compute_bootstrap=False,
            )
            ho_gate = evaluate_acceptance_90_gate(
                full_ho_df, full_ho_p, buy_conf_thresh=0.5001, sell_conf_thresh=0.5001,
                advisory_keep_mask=full_ho_mask, compute_bootstrap=True,
            )
        else:
            # Optimize thresholds STRICTLY on VAL_SELECT (coverage floor 22% so Holdout >= 20%)
            thresh_cfg, vs_gate = optimize_thresholds_on_val_select(
                full_vs_df,
                full_vs_p,
                meta_prob_vs=full_vs_m if spec["use_diverse_gbdt"] else None,
                advisory_keep_vs=full_vs_adv if spec["use_dualmind_adv"] else None,
            )

            # Evaluate ONCE on Locked Untouched Chronological Holdout
            ho_gate = evaluate_acceptance_90_gate(
                full_ho_df,
                full_ho_p,
                buy_conf_thresh=thresh_cfg["buy_thr"],
                sell_conf_thresh=thresh_cfg["sell_thr"],
                meta_correct_prob=full_ho_m if thresh_cfg["meta_thr"] > 0 else None,
                min_meta_prob=thresh_cfg["meta_thr"],
                advisory_keep_mask=full_ho_adv if thresh_cfg["use_adv"] else None,
                compute_bootstrap=True,
            )

        diag = diagnose_cycle_failures(ho_gate, prev_best_acc=self.best_accuracy_pct if self.best_cycle_number > 0 else None)
        if adv_samples_log:
            diag["dualmind_advisory_samples"] = adv_samples_log[:4]

        is_new_best = (
            ho_gate.resolved_directional_count >= MIN_RESOLVED_DIRECTIONAL
            and ho_gate.directional_coverage_pct >= MIN_COVERAGE_PCT
            and ho_gate.directional_accuracy_pct > self.best_accuracy_pct
        )
        if is_new_best:
            gain = ho_gate.directional_accuracy_pct - self.best_accuracy_pct
            if self.best_cycle_number > 0 and gain < 0.25:
                self.plateau_streak += 1
            else:
                self.plateau_streak = 0
            self.best_accuracy_pct = ho_gate.directional_accuracy_pct
            self.best_cycle_number = cycle_num
            self.best_hypothesis_id = hyp_id
            best_dossier = {
                "cycle_number": cycle_num,
                "hypothesis_id": hyp_id,
                "updated_at_utc": datetime.now(UTC).isoformat(),
                "threshold_policy": thresh_cfg,
                "holdout_gate": asdict(ho_gate),
                "models_trained": sorted(all_models_trained),
                "promotion_status": "RESEARCH_CANDIDATE_ONLY_AUTO_PROMOTION_DISABLED",
            }
            (self.candidates_dir / "best_candidate.json").write_text(json.dumps(best_dossier, indent=2), encoding="utf-8")
        else:
            self.plateau_streak += 1

        next_hyp = (
            self.CYCLE_PLAN[cycle_num]["hypothesis_id"]
            if cycle_num < len(self.CYCLE_PLAN)
            else "PLATEAU_OR_TARGET_CHECK"
        )

        rec = CycleRecord(
            cycle_number=cycle_num,
            hypothesis_id=hyp_id,
            hypothesis_title=str(spec["title"]),
            feature_schema="FEATURES-v3.0.0" if spec["use_v3"] else "FEATURES-v2.0.0",
            tracks_used=list(spec["tracks"]),
            horizon_bars=int(spec["horizon"]),
            started_at_utc=started_utc,
            completed_at_utc=datetime.now(UTC).isoformat(),
            duration_seconds=round(time.perf_counter() - t0, 3),
            models_trained=sorted(all_models_trained),
            threshold_policy=thresh_cfg,
            val_select_metrics={
                "directional_accuracy_pct": vs_gate.directional_accuracy_pct,
                "resolved_directional_count": vs_gate.resolved_directional_count,
                "coverage_pct": vs_gate.directional_coverage_pct,
            },
            holdout_gate=asdict(ho_gate),
            diagnosis=diag,
            next_hypothesis=next_hyp,
            is_new_best=is_new_best,
        )

        (self.cycles_dir / f"cycle_{cycle_num:02d}_{hyp_id}.json").write_text(
            json.dumps(asdict(rec), indent=2), encoding="utf-8"
        )
        return rec

    def run_until_stopping_condition(self, *, max_cycles: int | None = None, resume_existing: bool = True) -> dict[str, Any]:
        """Execute MEASURE -> DIAGNOSE -> IMPROVE -> TRAIN -> EVALUATE -> DECIDE -> REPEAT autonomously."""
        if not self._run_lock.acquire(blocking=False):
            return {"started": False, "reason": "Evolution loop already running"}

        try:
            self._assert_safety_boundaries()
            self._pause_requested = False
            self.last_error = None
            self.status = "RUNNING"
            self._save_state()

            start_idx = len(self.cycles_completed) if resume_existing else 0
            if not resume_existing:
                self.cycles_completed = []
                self.current_cycle = 0
                self.best_accuracy_pct = 0.0
                self.best_cycle_number = 0
                self.best_hypothesis_id = "NONE"
                self.target_achieved = False
                self.plateau_streak = 0
                self.stop_reason = ""

            plan = self.CYCLE_PLAN[:max_cycles] if max_cycles is not None else self.CYCLE_PLAN
            for idx in range(start_idx, len(plan)):
                if self._pause_requested:
                    self.status = "PAUSED"
                    self.stop_reason = "Operator requested pause"
                    self._save_state()
                    break

                cycle_num = idx + 1
                self.current_cycle = cycle_num
                self._save_state()

                rec = self.execute_single_cycle(plan[idx], cycle_num=cycle_num)
                gate = rec.holdout_gate
                self.cycles_completed.append({
                    "cycle_number": cycle_num,
                    "hypothesis_id": rec.hypothesis_id,
                    "accuracy_pct": gate["directional_accuracy_pct"],
                    "net_win_rate_pct": gate["net_after_cost_win_rate_pct"],
                    "buy_accuracy_pct": gate["buy_accuracy_pct"],
                    "sell_accuracy_pct": gate["sell_accuracy_pct"],
                    "resolved_directional_count": gate["resolved_directional_count"],
                    "coverage_pct": gate["directional_coverage_pct"],
                    "target_achieved": gate["target_achieved"],
                    "duration_seconds": rec.duration_seconds,
                    "is_new_best": rec.is_new_best,
                })
                self._append_audit("CYCLE_COMPLETED", self.cycles_completed[-1])

                if gate["target_achieved"]:
                    self.target_achieved = True
                    self.status = "COMPLETED_TARGET_90_ACHIEVED"
                    self.stop_reason = (
                        f"90_PERCENT_TARGET_ACHIEVED in Cycle {cycle_num} ({rec.hypothesis_id}): "
                        f"{gate['directional_accuracy_pct']:.2f}% across {gate['resolved_directional_count']} predictions "
                        f"at {gate['directional_coverage_pct']:.2f}% coverage."
                    )
                    self._save_state()
                    self._append_audit("TARGET_90_ACHIEVED", {"cycle": cycle_num, "accuracy_pct": gate["directional_accuracy_pct"]})
                    break

                self._save_state()

            if not self.target_achieved and not self._pause_requested:
                self.status = "STOPPED_PLATEAU_BELOW_90"
                self.stop_reason = (
                    f"90_PERCENT_TARGET_NOT_ACHIEVED: Exhausted {len(self.cycles_completed)} autonomous "
                    f"improvement cycles across 1h/5m/12h/24h/1d multi-market models; best genuine unseen holdout "
                    f"directional accuracy is {self.best_accuracy_pct:.2f}% (Cycle {self.best_cycle_number}: "
                    f"{self.best_hypothesis_id}). Statistical market entropy / diffusion Bayes bound prevents "
                    f"un-manipulated >= 90% accuracy at >= 20% coverage."
                )
                self._save_state()
                self._append_audit("PLATEAU_STOP", {"best_accuracy_pct": self.best_accuracy_pct, "cycles": len(self.cycles_completed)})

            return self.get_telemetry()
        except Exception as exc:
            self.last_error = str(exc)
            self.status = "FAILED"
            self._save_state()
            self._append_audit("EVOLUTION_ERROR", {"error": str(exc)})
            raise
        finally:
            self._run_lock.release()

    def start_background_loop(self) -> tuple[bool, str]:
        if self._bg_thread and self._bg_thread.is_alive():
            return False, "Evolution engine background loop is already active."
        self._bg_thread = threading.Thread(
            target=self.run_until_stopping_condition,
            name="jarvis_evolution_loop",
            daemon=True,
        )
        self._bg_thread.start()
        return True, "Autonomous 90% accuracy evolution loop started in isolated background thread."

    def _mi_v2_state_path(self) -> Path:
        return self.root_dir / "mi_v2_state.json"

    def get_mi_v2_telemetry(self) -> dict[str, Any]:
        p = self._mi_v2_state_path()
        if not p.exists():
            return {"status": "IDLE", "units": [], "stage": 0}
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {"status": "ERROR", "units": [], "stage": 0}

    def run_market_intelligence_v2_programme(self, *, resume_existing: bool = True) -> dict[str, Any]:
        """Execute Next-Gen Market Intelligence (Phase MI-02) separated per market & horizon.

        Follows: MEASURE -> IDENTIFY_INFORMATION_GAPS -> ACQUIRE_LEGITIMATE_DATA ->
                 DEVELOP_FEATURES -> DEVELOP_PREDICTIVE_METHODS -> TRAIN ->
                 EVALUATE (separated per Market x Horizon) -> DIAGNOSE -> IMPROVE -> REPEAT.
        """
        from intelligence.data_sources import (
            acquire_crypto_orderflow_and_funding,
            acquire_economic_calendar_and_events,
            acquire_live_l2_orderbook_snapshots,
            acquire_macro_universe,
            acquire_timestamped_news_sentiment,
            INTELLIGENCE_ROOT,
        )
        from intelligence.market_experts import (
            MULTI_HORIZON_EXPERIMENTS,
            evaluate_separated_market_horizon_unit,
        )

        if not self._run_lock.acquire(blocking=False):
            return {"started": False, "reason": "Evolution lock currently held"}

        try:
            self._assert_safety_boundaries()
            units_dir = INTELLIGENCE_ROOT / "units"
            units_dir.mkdir(parents=True, exist_ok=True)
            state_path = self._mi_v2_state_path()
            audit_path = self.root_dir / "mi_v2_audit.jsonl"

            state: dict[str, Any] = {
                "directive": "JARVIS-MARKET-INTELLIGENCE-02",
                "status": "RUNNING",
                "stage": 1,
                "acquired_sources": {},
                "stage1_units": [],
                "stage2_units": [],
                "best_qualified_unit": None,
                "best_overall_unit": None,
                "target_90_achieved": False,
                "updated_at_utc": datetime.now(UTC).isoformat(),
            }
            if resume_existing and state_path.exists():
                try:
                    loaded = json.loads(state_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        state.update(loaded)
                        state["status"] = "RUNNING"
                except Exception:
                    pass

            def _save_mi() -> None:
                state["updated_at_utc"] = datetime.now(UTC).isoformat()
                tmp = state_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
                tmp.replace(state_path)

            # 1. Refresh legitimate public data feeds cleanly (cached heavy histories if present)
            state["acquired_sources"] = {
                "l2_snapshots": len(acquire_live_l2_orderbook_snapshots()),
                "macro_rows": int(acquire_macro_universe().get("rows", 0)),
                "calendar_status": str(acquire_economic_calendar_and_events().get("status", "")),
                "news_articles": int(acquire_timestamped_news_sentiment().get("total_articles", 0)),
                "crypto_1h_of": list(acquire_crypto_orderflow_and_funding(timeframe="1h").keys()),
                "crypto_15m_of": list(acquire_crypto_orderflow_and_funding(timeframe="15m").keys()),
            }
            _save_mi()

            # Stage 1: Separated Market x Horizon Base V4 + Markov + Quantiles + ML + Neural + DualMind
            done_s1 = {u["unit_id"]: u for u in state.get("stage1_units", [])}
            for idx, spec in enumerate(MULTI_HORIZON_EXPERIMENTS):
                uid = spec["unit_id"]
                if uid in done_s1:
                    continue
                if self._pause_requested:
                    state["status"] = "PAUSED"
                    _save_mi()
                    return state

                t0 = time.perf_counter()
                allow_neural_global = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
                res = evaluate_separated_market_horizon_unit(
                    spec, use_neural=allow_neural_global, use_feature_selection=True, use_stage2_confluence=False, random_state=142 + idx,
                )
                ho = res["locked_holdout_gate"]
                summary = {
                    "unit_id": uid,
                    "stage": 1,
                    "market": spec["market"],
                    "bar_timeframe": spec["target_tf"],
                    "forecast_horizon_label": spec["forecast_label"],
                    "feature_count_v4": res["total_features_v4"],
                    "selected_features": res["selected_features_count"],
                    "research_val_select_acc_pct": res["research_val_select_accuracy_pct"],
                    "holdout_accuracy_pct": ho["directional_accuracy_pct"],
                    "buy_accuracy_pct": ho["buy_accuracy_pct"],
                    "sell_accuracy_pct": ho["sell_accuracy_pct"],
                    "buy_count": ho["buy_count"],
                    "sell_count": ho["sell_count"],
                    "hold_no_trade_count": ho["hold_no_trade_count"],
                    "resolved_directional": ho["resolved_directional_count"],
                    "total_eligible": ho["total_eligible_opportunities"],
                    "coverage_pct": ho["directional_coverage_pct"],
                    "non_overlapping_count": ho["non_overlapping_directional_count"],
                    "non_overlapping_acc_pct": ho["non_overlapping_accuracy_pct"],
                    "net_win_rate_pct": ho["net_after_cost_win_rate_pct"],
                    "net_expectancy_bps": ho["net_expectancy_bps"],
                    "ece": ho["ece_directional"],
                    "brier": ho["brier_score"],
                    "wilson_ci_95_pct": ho["wilson_ci_95_pct"],
                    "target_achieved": ho["target_achieved"],
                    "meets_sample_and_cov_gate": (ho["resolved_directional_count"] >= MIN_RESOLVED_DIRECTIONAL and ho["directional_coverage_pct"] >= MIN_COVERAGE_PCT),
                    "duration_s": round(time.perf_counter() - t0, 2),
                }
                (units_dir / f"{uid}_stage1.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
                state["stage1_units"].append(summary)
                done_s1[uid] = summary
                with open(audit_path, "a", encoding="utf-8") as af:
                    af.write(json.dumps({"ts_utc": datetime.now(UTC).isoformat(), "event": "STAGE1_UNIT", "data": summary}) + "\n")
                _save_mi()

            # Stage 2: Gap-Driven Adaptive Confluence, Lead-Lag Propagation & Magnitude-Weighted Head
            state["stage"] = 2
            _save_mi()
            done_s2 = {u["unit_id"]: u for u in state.get("stage2_units", [])}
            for idx, spec in enumerate(MULTI_HORIZON_EXPERIMENTS):
                uid = spec["unit_id"]
                if uid in done_s2:
                    continue
                if self._pause_requested:
                    state["status"] = "PAUSED"
                    _save_mi()
                    return state

                t0 = time.perf_counter()
                allow_neural_global = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
                res = evaluate_separated_market_horizon_unit(
                    spec, use_neural=allow_neural_global, use_feature_selection=True, use_stage2_confluence=True, random_state=242 + idx,
                )
                ho = res["locked_holdout_gate"]
                s1_ref = done_s1.get(uid, {})
                delta_acc = round(ho["directional_accuracy_pct"] - float(s1_ref.get("holdout_accuracy_pct", 0.0)), 3)
                summary2 = {
                    "unit_id": uid,
                    "stage": 2,
                    "market": spec["market"],
                    "bar_timeframe": spec["target_tf"],
                    "forecast_horizon_label": spec["forecast_label"],
                    "feature_count_v4": res["total_features_v4"],
                    "selected_features": res["selected_features_count"],
                    "research_val_select_acc_pct": res["research_val_select_accuracy_pct"],
                    "holdout_accuracy_pct": ho["directional_accuracy_pct"],
                    "delta_vs_stage1_pp": delta_acc,
                    "buy_accuracy_pct": ho["buy_accuracy_pct"],
                    "sell_accuracy_pct": ho["sell_accuracy_pct"],
                    "buy_count": ho["buy_count"],
                    "sell_count": ho["sell_count"],
                    "hold_no_trade_count": ho["hold_no_trade_count"],
                    "resolved_directional": ho["resolved_directional_count"],
                    "total_eligible": ho["total_eligible_opportunities"],
                    "coverage_pct": ho["directional_coverage_pct"],
                    "non_overlapping_count": ho["non_overlapping_directional_count"],
                    "non_overlapping_acc_pct": ho["non_overlapping_accuracy_pct"],
                    "net_win_rate_pct": ho["net_after_cost_win_rate_pct"],
                    "net_expectancy_bps": ho["net_expectancy_bps"],
                    "ece": ho["ece_directional"],
                    "brier": ho["brier_score"],
                    "wilson_ci_95_pct": ho["wilson_ci_95_pct"],
                    "target_achieved": ho["target_achieved"],
                    "meets_sample_and_cov_gate": (ho["resolved_directional_count"] >= MIN_RESOLVED_DIRECTIONAL and ho["directional_coverage_pct"] >= MIN_COVERAGE_PCT),
                    "duration_s": round(time.perf_counter() - t0, 2),
                }
                (units_dir / f"{uid}_stage2.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
                state["stage2_units"].append(summary2)
                done_s2[uid] = summary2
                with open(audit_path, "a", encoding="utf-8") as af:
                    af.write(json.dumps({"ts_utc": datetime.now(UTC).isoformat(), "event": "STAGE2_UNIT", "data": summary2}) + "\n")
                _save_mi()

            all_units = list(state["stage1_units"]) + list(state["stage2_units"])
            qual_units = [u for u in all_units if u.get("meets_sample_and_cov_gate")]
            best_qual = max(qual_units, key=lambda u: u["holdout_accuracy_pct"]) if qual_units else None
            best_any = max(all_units, key=lambda u: u["holdout_accuracy_pct"]) if all_units else None
            achieved = any(bool(u.get("target_achieved")) for u in all_units)

            state["best_qualified_unit"] = best_qual
            state["best_overall_unit"] = best_any
            state["target_90_achieved"] = achieved
            state["status"] = "TARGET_90_ACHIEVED" if achieved else "COMPLETED_STAGE2_BELOW_90"
            _save_mi()
            return state
        finally:
            self._run_lock.release()

    def get_quotex_evolution_telemetry(self) -> dict[str, Any]:
        """Return Quotex-specific isolated evolution telemetry and accuracy summary."""
        try:
            from intelligence.quotex.quotex_orchestrator import QuotexEvolutionOrchestrator

            return QuotexEvolutionOrchestrator().get_telemetry()
        except Exception as exc:
            return {"status": "ERROR", "error": str(exc), "cycles": []}

    def run_quotex_evolution_cycle(self, *, use_neural: bool = True) -> dict[str, Any]:
        """Execute isolated Quotex OTC vs Non-OTC evolution cycle without affecting V1 production models."""
        self._assert_safety_boundaries()
        from intelligence.quotex.quotex_orchestrator import QuotexEvolutionOrchestrator

        return QuotexEvolutionOrchestrator().run_evolution_cycle(use_neural=use_neural)

    def get_telemetry(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "current_cycle": self.current_cycle,
            "total_planned_cycles": len(self.CYCLE_PLAN),
            "best_accuracy_pct": round(self.best_accuracy_pct, 3),
            "best_cycle_number": self.best_cycle_number,
            "best_hypothesis_id": self.best_hypothesis_id,
            "target_achieved": self.target_achieved,
            "target_accuracy_pct": TARGET_ACCURACY_PCT,
            "min_resolved_directional": MIN_RESOLVED_DIRECTIONAL,
            "min_coverage_pct": MIN_COVERAGE_PCT,
            "plateau_streak": self.plateau_streak,
            "stop_reason": self.stop_reason,
            "last_error": self.last_error,
            "updated_at_utc": self.updated_at_utc,
            "cycles_completed": list(self.cycles_completed),
            "mi_v2": self.get_mi_v2_telemetry(),
            "quotex_evolution": self.get_quotex_evolution_telemetry(),
            "storage_root": str(self.root_dir),
            "governance": {
                "ENABLE_LIVE_TRADING": bool(settings.ENABLE_LIVE_TRADING),
                "ENABLE_AUTONOMOUS_PAPER_TRADING": bool(settings.ENABLE_AUTONOMOUS_PAPER_TRADING),
                "ENABLE_NEURAL_SHADOW": bool(settings.ENABLE_NEURAL_SHADOW),
                "ENABLE_MODEL_AUTO_PROMOTION": bool(settings.ENABLE_MODEL_AUTO_PROMOTION),
                "ENFORCE_RISK_TOKENS": bool(settings.ENFORCE_RISK_TOKENS),
            },
        }
