"""Separated Market-Specific & Multi-Horizon Predictive Intelligence Engine.

Builds genuinely differentiated feature sets, causal Markov transition models,
conditional quantile movement estimators, dynamic feature selectors, and
regime-conditioned / neural-boosted ensembles per individual (market, timeframe, horizon):

- Never merges incompatible horizons into one misleading pooled number.
- Strictly enforces point-in-time causality (no future candles, no retrospective news,
  strictly publication-lagged FRED macro, causal confirmed S/R pivots).
- Separates Research Selection accuracy (VAL_SELECT) from Locked Untouched Out-Of-Sample
  accuracy (LOCKED_HOLDOUT) and realistic Net-After-Cost Expectancy.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import time
from typing import Any, Callable

import numpy as np
import pandas as pd

from core.config import settings
from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write
from forex.registry import FOREX_SESSIONS
from intelligence.data_sources import (
    compute_causal_macro_event_features,
    get_datasets_raw_dir,
    get_intelligence_root,
    join_causal_news_features,
)
from intelligence.market_structure import (
    CRYPTO_ORDERFLOW_FEATURES,
    FOREX_FACTOR_FEATURES,
    NSE_BEHAVIOR_FEATURES,
    STRUCTURE_FEATURES,
    compute_causal_market_structure_features,
    compute_crypto_orderflow_features,
    compute_fx_currency_strength_features,
    compute_nse_behavior_features,
)
from learning.accuracy_evaluator import calculate_wilson_confidence_interval
from learning.evolution_engine import (
    AcceptanceGateResult,
    VAL_SELECT_COVERAGE_FLOOR,
    evaluate_acceptance_90_gate,
    optimize_thresholds_on_val_select,
)
from learning.evolution_features import (
    ALL_V3_EXTRA_FEATURES,
    MARKET_COST_BPS,
    MARKET_SYMBOL_UNIVERSE,
    RAW_DATASETS_DIR,
    _compute_causal_cross_asset_v3,
    _compute_causal_htf_features_v3,
    _compute_causal_microstructure_v3,
    split_four_way_chronological,
)
from learning.evolution_models import (
    fit_meta_stacker_and_correctness_filter,
    prepare_train_fitted_matrices,
    train_gbdt_suite,
    train_neural_suite_subprocess,
)
from neural_intelligence.contracts import FEATURES_V2_CORE_NAMES, FEATURES_V2_OPTIONAL_VOLUME_NAMES
from neural_intelligence.features_v2 import FeaturePipelineV2, parse_timeframe_minutes
from neural_intelligence.leakage_and_splits import classify_regime_v2

logger = get_logger("intelligence_market_experts")

# Separated (market, bar_tf, horizon_bars, forecast_label) matrix — incompatible horizons NEVER mixed!
MULTI_HORIZON_EXPERIMENTS: list[dict[str, Any]] = [
    # CRYPTO separated horizons: 15m->1h, 1h->4h, 4h->12h, 1d->3d
    {"unit_id": "CRYPTO_15M_H4_1H", "market": "CRYPTO", "base_tf": "15m", "target_tf": "15m", "horizon_bars": 4, "forecast_label": "1h"},
    {"unit_id": "CRYPTO_1H_H4_4H", "market": "CRYPTO", "base_tf": "1h", "target_tf": "1h", "horizon_bars": 4, "forecast_label": "4h"},
    {"unit_id": "CRYPTO_4H_H3_12H", "market": "CRYPTO", "base_tf": "1h", "target_tf": "4h", "horizon_bars": 3, "forecast_label": "12h"},
    {"unit_id": "CRYPTO_1D_H3_3D", "market": "CRYPTO", "base_tf": "1h", "target_tf": "1d", "horizon_bars": 3, "forecast_label": "3d"},
    # FOREX separated horizons: 1h->4h, 4h->12h, 1d->3d
    {"unit_id": "FOREX_1H_H4_4H", "market": "FOREX", "base_tf": "1h", "target_tf": "1h", "horizon_bars": 4, "forecast_label": "4h"},
    {"unit_id": "FOREX_4H_H3_12H", "market": "FOREX", "base_tf": "1h", "target_tf": "4h", "horizon_bars": 3, "forecast_label": "12h"},
    {"unit_id": "FOREX_1D_H3_3D", "market": "FOREX", "base_tf": "1d", "target_tf": "1d", "horizon_bars": 3, "forecast_label": "3d"},
    # NSE separated horizons: 5m->15m, 15m->1h, 1h->4h, 1d->3d
    {"unit_id": "NSE_5M_H3_15M", "market": "NSE", "base_tf": "5m", "target_tf": "5m", "horizon_bars": 3, "forecast_label": "15m"},
    {"unit_id": "NSE_15M_H4_1H", "market": "NSE", "base_tf": "5m", "target_tf": "15m", "horizon_bars": 4, "forecast_label": "1h"},
    {"unit_id": "NSE_1H_H4_4H", "market": "NSE", "base_tf": "5m", "target_tf": "1h", "horizon_bars": 4, "forecast_label": "4h"},
    {"unit_id": "NSE_1D_H3_3D", "market": "NSE", "base_tf": "1d", "target_tf": "1d", "horizon_bars": 3, "forecast_label": "3d"},
]

MACRO_CAUSAL_FEATURES: tuple[str, ...] = (
    "macro_real_rate_10y",
    "macro_yield_curve_10_2",
    "macro_yield_curve_5chg",
    "macro_vix_level",
    "macro_vix_5chg",
    "macro_vix_z20",
    "macro_dxy_ret1",
    "macro_dxy_ret5",
    "macro_oil_ret1",
    "macro_oil_ret5",
    "macro_nikkei_ret1",
    "macro_usdinr_ret1",
    "macro_usdinr_ret5",
    "macro_dff_chg20",
    "val_CPIAUCSL_chg12m",
    "val_UNRATE_chg12m",
)

EVENT_FEATURES: tuple[str, ...] = (
    "evt_is_nfp_friday",
    "evt_is_turn_of_month",
    "evt_is_monday",
    "evt_is_friday",
    "evt_hours_since_rate_shift",
)

NEWS_FEATURES: tuple[str, ...] = (
    "news_24h_count",
    "news_24h_sentiment",
    "news_7d_hawkishness",
)

SESSION_AND_CROSS_MARKET_FEATURES: tuple[str, ...] = (
    "sess_tokyo",
    "sess_london",
    "sess_new_york",
    "sess_overlap",
    "xm_btc_ret1_lag",
    "xm_btc_rv12_lag",
    "xm_eurusd_ret1_lag",
)


def _resample_ohlcv_causally(raw_df: pd.DataFrame, target_tf: str) -> pd.DataFrame:
    """Resample closed OHLCV (+ optional orderflow) into strictly closed higher timeframe bars."""
    rule_map = {"15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h", "1d": "1D"}
    rule = rule_map[target_tf]
    df = raw_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").set_index("timestamp")

    agg_dict: dict[str, str] = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }
    for col, op in [
        ("quote_volume", "sum"),
        ("num_trades", "sum"),
        ("taker_buy_base", "sum"),
        ("taker_buy_quote", "sum"),
        ("perp_close", "last"),
        ("perp_volume", "sum"),
        ("perp_num_trades", "sum"),
        ("perp_taker_buy_base", "sum"),
        ("funding_rate", "last"),
    ]:
        if col in df.columns:
            agg_dict[col] = op

    out = df.resample(rule, label="left", closed="left").agg(agg_dict).dropna(subset=["open", "high", "low", "close"])
    # Drop incomplete zero-spread phantom bars cleanly
    out = out[out["close"] > 0].reset_index()
    out["timeframe"] = target_tf
    out["is_closed"] = True
    return out


def _load_raw_symbol_frames(
    market: str,
    base_tf: str,
    target_tf: str,
    *,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
    max_flat_bar_ratio: float = 0.35,
) -> dict[str, pd.DataFrame]:
    """Load raw OHLCV (with Crypto orderflow+funding when available), dropping thinly-traded flat feeds."""
    from intelligence.data_sources import _sanitize_forex_ohlcv

    of_dir = get_intelligence_root(intelligence_root) / "orderflow"
    raw_dir = get_datasets_raw_dir(datasets_raw_dir)
    frames: dict[str, pd.DataFrame] = {}

    def _is_healthy_feed(raw_df: pd.DataFrame) -> bool:
        if raw_df is None or len(raw_df) < 30:
            return False
        if len(raw_df) >= 200 and {"open", "close"}.issubset(raw_df.columns):
            flat_ratio = float((pd.to_numeric(raw_df["open"], errors="coerce") == pd.to_numeric(raw_df["close"], errors="coerce")).mean())
            if flat_ratio > max_flat_bar_ratio:
                return False
        return True

    if market == "CRYPTO":
        for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
            p = of_dir / f"CRYPTO_{sym}_{base_tf}_orderflow.parquet"
            if not p.exists():
                p = raw_dir / f"CRYPTO_{sym}_{base_tf}.parquet"
            if not p.exists():
                continue
            df = pd.read_parquet(p)
            if not _is_healthy_feed(df):
                continue
            if target_tf != base_tf:
                df = _resample_ohlcv_causally(df, target_tf)
            frames[f"CRYPTO:{sym}"] = df
        return frames

    univ_key = f"{market}_{base_tf.upper()}"
    cfg = MARKET_SYMBOL_UNIVERSE[univ_key]
    sym_files = dict(cfg["symbols"])
    if market == "FOREX" and base_tf in ("1h", "1d"):
        usdjpy_p = raw_dir / f"FX_USDJPY_{base_tf}.parquet"
        if usdjpy_p.exists():
            sym_files.setdefault("FX:USDJPY", f"FX_USDJPY_{base_tf}.parquet")
    for canon_sym, fname in sym_files.items():
        p = raw_dir / fname
        if not p.exists():
            continue
        if market == "FOREX" and base_tf != "1h":
            sym_code = canon_sym.replace("FX:", "").strip().upper()
            p_1h = raw_dir / f"FX_{sym_code}_1h.parquet"
            if p_1h.exists() and not _is_healthy_feed(pd.read_parquet(p_1h)):
                continue
        df = pd.read_parquet(p)
        if not _is_healthy_feed(df):
            continue
        if market == "FOREX":
            df, _ = _sanitize_forex_ohlcv(df, base_tf, drop_yahoo_flat=(base_tf == "1d"), weekday_only_daily=True)
        if target_tf != base_tf:
            df = _resample_ohlcv_causally(df, target_tf)
            if market == "FOREX":
                df, _ = _sanitize_forex_ohlcv(df, target_tf, drop_yahoo_flat=(target_tf == "1d"), weekday_only_daily=True)
        if not _is_healthy_feed(df):
            continue
        frames[canon_sym] = df
    return frames


def _compute_markov_and_quantile_signals(panel: pd.DataFrame, mats: Any) -> dict[str, np.ndarray]:
    """Fit Markov state-transition table and LightGBM Quantile [Q20, Q50, Q80] strictly on TRAIN."""
    import lightgbm as lgb

    m_tr = panel["split_v3"] == "TRAIN"
    m_vf = panel["split_v3"] == "VAL_FIT"
    m_vs = panel["split_v3"] == "VAL_SELECT"
    m_ho = panel["split_v3"] == "LOCKED_HOLDOUT"

    # 1. Empirical Markov State-Transition Prior P(UP | regime_v2, prev_sign) strictly from TRAIN
    prev_dir = np.where(panel["log_return_1"] > 0, "UP", "DN")
    state_keys = pd.Series(panel["regime_v2"].astype(str) + "_" + prev_dir, index=panel.index)
    y_up_all = panel["target_sign_up"].to_numpy(dtype=float)
    tr_states = state_keys.loc[m_tr]
    global_prior = float(y_up_all[m_tr.to_numpy()].mean()) if m_tr.any() else 0.5
    state_means = {}
    for sk, grp in pd.DataFrame({"s": tr_states, "y": y_up_all[m_tr.to_numpy()]}).groupby("s"):
        # Bayesian smoothed empirical frequency (prior weight 50 samples)
        state_means[sk] = (grp["y"].sum() + 50.0 * global_prior) / (len(grp) + 50.0)
    markov_p_up = state_keys.map(state_means).fillna(global_prior).to_numpy(dtype=float)

    # 2. Quantile Expected Return & Skew Estimators (Q20, Q50, Q80) fit strictly on TRAIN
    y_ret_tr = panel.loc[m_tr, "fwd_return_gross"].to_numpy(dtype=float)
    y_ret_vf = panel.loc[m_vf, "fwd_return_gross"].to_numpy(dtype=float)

    q_preds: dict[str, dict[float, np.ndarray]] = {"val_fit": {}, "val_select": {}, "holdout": {}}
    for alpha in (0.20, 0.50, 0.80):
        q_reg = lgb.LGBMRegressor(
            objective="quantile",
            alpha=alpha,
            n_estimators=180,
            learning_rate=0.03,
            num_leaves=23,
            max_depth=5,
            min_child_samples=50,
            reg_lambda=4.0,
            n_jobs=4,
            random_state=42 + int(alpha * 100),
            verbose=-1,
        )
        q_reg.fit(
            mats.X_train,
            y_ret_tr,
            eval_X=mats.X_val_fit,
            eval_y=y_ret_vf,
            callbacks=[lgb.early_stopping(25, verbose=False)],
        )
        q_preds["val_fit"][alpha] = q_reg.predict(mats.X_val_fit)
        q_preds["val_select"][alpha] = q_reg.predict(mats.X_val_select)
        q_preds["holdout"][alpha] = q_reg.predict(mats.X_holdout)

    def _skew_prob(qdict: dict[float, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        q20, q50, q80 = qdict[0.20], qdict[0.50], qdict[0.80]
        iqr = np.maximum(1e-6, q80 - q20)
        # Sigmoid transform of normalized upside asymmetry & median expectation -> P(UP proxy)
        z = np.clip((q50 + 0.35 * (q80 + q20)) / iqr, -3.0, 3.0)
        p_q = 1.0 / (1.0 + np.exp(-1.5 * z))
        # Causal half-IQR predicted move amplitude in bps (fitted strictly on TRAIN)
        abs_move_bps = np.maximum(0.0, 0.5 * (q80 - q20) * 10000.0)
        return np.column_stack([1.0 - p_q, np.zeros_like(p_q), p_q]), q50 * 10000.0, abs_move_bps

    p_vf, exp_vf, abs_vf = _skew_prob(q_preds["val_fit"])
    p_vs, exp_vs, abs_vs = _skew_prob(q_preds["val_select"])
    p_ho, exp_ho, abs_ho = _skew_prob(q_preds["holdout"])

    return {
        "markov_probas": {
            "val_fit": np.column_stack([1.0 - markov_p_up[m_vf], np.zeros(m_vf.sum()), markov_p_up[m_vf]]),
            "val_select": np.column_stack([1.0 - markov_p_up[m_vs], np.zeros(m_vs.sum()), markov_p_up[m_vs]]),
            "holdout": np.column_stack([1.0 - markov_p_up[m_ho], np.zeros(m_ho.sum()), markov_p_up[m_ho]]),
        },
        "quantile_probas": {"val_fit": p_vf, "val_select": p_vs, "holdout": p_ho},
        "expected_bps": {"val_fit": exp_vf, "val_select": exp_vs, "holdout": exp_ho},
        "expected_abs_move_bps": {"val_fit": abs_vf, "val_select": abs_vs, "holdout": abs_ho},
    }


def _select_informative_features_train_only(
    panel: pd.DataFrame,
    feature_cols: list[str],
    top_k: int = 62,
) -> list[str]:
    """Rank features strictly on TRAIN using LightGBM split gain to drop pure noise columns."""
    if len(feature_cols) <= top_k:
        return feature_cols
    import lightgbm as lgb

    m_tr = panel["split_v3"] == "TRAIN"
    m_vf = panel["split_v3"] == "VAL_FIT"
    X_tr = panel.loc[m_tr, feature_cols].to_numpy(dtype=float)
    y_tr = panel.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)
    X_vf = panel.loc[m_vf, feature_cols].to_numpy(dtype=float)
    y_vf = panel.loc[m_vf, "target_sign_up"].to_numpy(dtype=int)

    clf = lgb.LGBMClassifier(
        objective="binary",
        n_estimators=120,
        learning_rate=0.04,
        max_depth=4,
        num_leaves=15,
        min_child_samples=40,
        n_jobs=4,
        random_state=77,
        verbose=-1,
    )
    clf.fit(X_tr, y_tr, eval_X=X_vf, eval_y=y_vf, callbacks=[lgb.early_stopping(20, verbose=False)])
    ranked = [c for c, _imp in sorted(zip(feature_cols, clf.feature_importances_), key=lambda kv: -kv[1])]
    return ranked[:top_k]


STAGE2_CONFLUENCE_FEATURES: tuple[str, ...] = (
    "s2_btc_lead_ret_1",
    "s2_btc_lead_of_imb4",
    "s2_of_x_funding_squeeze",
    "s2_fx_strength_vix_reg",
    "s2_fx_strength_realrate",
    "s2_fx_htf_confluence",
    "s2_nse_gap_x_breadth",
    "s2_nse_orb_x_vol",
    "s2_nse_inr_x_structure",
    "s2_mkt_trend_htf_agree",
    "s2_mkt_vol_scaled_mom",
    "s2_crypto_funding_carry_pressure",
    "s2_fx_session_vol_regime",
)

STAGE22_UNIVERSAL_FEATURES: tuple[str, ...] = (
    "s22_variance_ratio_4_16",
    "s22_shock_z20",
    "s22_cusum_drift_20",
    "s22_vol_squeeze_ratio",
    "s22_mtf_align_persist",
    "s22_expected_range_cost_ratio",
    # Stage 23: temporal momentum acceleration, exhaustion, liquidity-sweep reversal & session transition
    "s23_mom_accel_4",
    "s23_trend_exhaustion_risk",
    "s23_liq_reversal_hint",
    "s23_session_transition_shock",
)
STAGE22_CRYPTO_FEATURES: tuple[str, ...] = (
    "s22_crypto_div_x_funding",
    "s22_crypto_basis_x_absorb",
)
STAGE22_FOREX_FEATURES: tuple[str, ...] = (
    "s22_fx_carry_risk_align",
    "s22_fx_pair_dispersion_z",
    "s22_fx_session_roll_risk",
)


def _stage2_cols_for_market(market: str) -> list[str]:
    base = ["s2_mkt_trend_htf_agree", "s2_mkt_vol_scaled_mom"]
    if market == "CRYPTO":
        return base + ["s2_btc_lead_ret_1", "s2_btc_lead_of_imb4", "s2_of_x_funding_squeeze", "s2_crypto_funding_carry_pressure"]
    if market == "FOREX":
        return base + ["s2_fx_strength_vix_reg", "s2_fx_strength_realrate", "s2_fx_htf_confluence", "s2_fx_session_vol_regime"]
    if market == "NSE":
        return base + ["s2_nse_gap_x_breadth", "s2_nse_orb_x_vol", "s2_nse_inr_x_structure"]
    return base


def _stage22_cols_for_market(market: str) -> list[str]:
    cols = list(STAGE22_UNIVERSAL_FEATURES)
    if market == "CRYPTO":
        cols += list(STAGE22_CRYPTO_FEATURES)
    elif market == "FOREX":
        cols += list(STAGE22_FOREX_FEATURES)
    return cols


def _attach_stage2_confluence_features(panel: pd.DataFrame, market: str) -> pd.DataFrame:
    """Compute Stage-2 & Stage-22 causal market-structure, break/shock, session & derivatives features at t."""
    work = panel.copy()
    active_s2 = _stage2_cols_for_market(market)
    for col in active_s2:
        work[col] = 0.0

    # Universal causal structure & volatility-conditioned trend features (strictly <= t)
    if "struct_hh_hl_score" in work.columns and "htf_trend_dir" in work.columns:
        work["s2_mkt_trend_htf_agree"] = (
            pd.to_numeric(work["struct_hh_hl_score"], errors="coerce").fillna(0.0)
            * pd.to_numeric(work["htf_trend_dir"], errors="coerce").fillna(0.0)
        )
    if {"log_return_1", "natr_14", "adx_norm_14"}.issubset(work.columns):
        natr_frac = pd.to_numeric(work["natr_14"], errors="coerce").fillna(1.0).clip(lower=0.01) / 100.0
        adx_adj = pd.to_numeric(work["adx_norm_14"], errors="coerce").fillna(0.25) - 0.25
        r1 = pd.to_numeric(work["log_return_1"], errors="coerce").fillna(0.0)
        work["s2_mkt_vol_scaled_mom"] = np.clip(r1 / natr_frac, -5.0, 5.0) * adx_adj

    if market == "CRYPTO":
        btc_rows = work[work["canonical_symbol"] == "CRYPTO:BTCUSDT"].sort_values("timestamp")
        if not btc_rows.empty:
            btc_r1 = btc_rows.set_index("timestamp")["log_return_1"].to_dict()
            work["s2_btc_lead_ret_1"] = work["timestamp"].map(btc_r1).fillna(0.0)
            if "of_imbalance_4" in btc_rows.columns:
                btc_of = btc_rows.set_index("timestamp")["of_imbalance_4"].to_dict()
                work["s2_btc_lead_of_imb4"] = work["timestamp"].map(btc_of).fillna(0.0)
        if "of_imbalance_4" in work.columns and "of_funding_z72" in work.columns:
            work["s2_of_x_funding_squeeze"] = work["of_imbalance_4"] * (-work["of_funding_z72"])
        if "of_funding_z72" in work.columns and "rvol_20" in work.columns:
            work["s2_crypto_funding_carry_pressure"] = (
                np.tanh(pd.to_numeric(work["of_funding_z72"], errors="coerce").fillna(0.0))
                * np.log1p(pd.to_numeric(work["rvol_20"], errors="coerce").fillna(0.0).clip(lower=0.0))
            )
    elif market == "FOREX":
        if "fx_strength_spread_4" in work.columns and "macro_vix_z20" in work.columns:
            work["s2_fx_strength_vix_reg"] = work["fx_strength_spread_4"] * np.tanh(work["macro_vix_z20"])
        if "fx_strength_spread_24" in work.columns and "macro_real_rate_10y" in work.columns:
            work["s2_fx_strength_realrate"] = work["fx_strength_spread_24"] * work["macro_real_rate_10y"]
        if "fx_strength_spread_4" in work.columns and "htf_trend_dir" in work.columns:
            work["s2_fx_htf_confluence"] = work["fx_strength_spread_4"] * work["htf_trend_dir"]
        if {"sess_overlap", "sess_london", "volatility_ratio_14_50"}.issubset(work.columns):
            sess_wt = (
                pd.to_numeric(work["sess_overlap"], errors="coerce").fillna(0.0)
                + 0.5 * pd.to_numeric(work["sess_london"], errors="coerce").fillna(0.0)
            )
            work["s2_fx_session_vol_regime"] = sess_wt * pd.to_numeric(work["volatility_ratio_14_50"], errors="coerce").fillna(1.0)
    elif market == "NSE":
        if "nse_overnight_gap_atr" in work.columns and "mkt_breadth_pos_1" in work.columns:
            work["s2_nse_gap_x_breadth"] = work["nse_overnight_gap_atr"] * work["mkt_breadth_pos_1"]
        if "nse_orb_pos" in work.columns and "rvol_20" in work.columns:
            work["s2_nse_orb_x_vol"] = (work["nse_orb_pos"] - 0.5) * np.log1p(work["rvol_20"].clip(lower=0.0))
        if "macro_usdinr_ret5" in work.columns and "struct_hh_hl_score" in work.columns:
            work["s2_nse_inr_x_structure"] = work["macro_usdinr_ret5"] * 100.0 * work["struct_hh_hl_score"]

    # Stage 22: Strictly causal per-symbol structural-break, variance-ratio, shock & economic headroom features
    for col in _stage22_cols_for_market(market):
        work[col] = 0.0

    work = work.sort_values(["canonical_symbol", "timestamp"]).reset_index(drop=True)
    vr_arr = np.ones(len(work), dtype=float)
    shock_arr = np.zeros(len(work), dtype=float)
    cusum_arr = np.zeros(len(work), dtype=float)
    sqz_arr = np.ones(len(work), dtype=float)
    mtfp_arr = np.zeros(len(work), dtype=float)
    dispz_arr = np.zeros(len(work), dtype=float)

    for _sym, grp in work.groupby("canonical_symbol", sort=False):
        idx = grp.index.to_numpy()
        r1_s = pd.to_numeric(grp["log_return_1"], errors="coerce").fillna(0.0) if "log_return_1" in grp.columns else pd.Series(0.0, index=grp.index)
        r4_s = r1_s.rolling(4, min_periods=4).sum().fillna(0.0)
        var1 = r1_s.rolling(16, min_periods=8).var().replace(0.0, np.nan)
        var4 = r4_s.rolling(16, min_periods=8).var()
        vr = (var4 / (4.0 * var1)).clip(0.1, 4.0).fillna(1.0)
        vr_arr[idx] = vr.to_numpy(dtype=float)

        lag_sd20 = r1_s.rolling(20, min_periods=10).std().shift(1).replace(0.0, np.nan)
        shock_arr[idx] = (r1_s / lag_sd20).clip(-6.0, 6.0).fillna(0.0).to_numpy(dtype=float)

        sd20 = r1_s.rolling(20, min_periods=10).std().replace(0.0, np.nan)
        cusum_arr[idx] = (r1_s.rolling(20, min_periods=10).sum() / (np.sqrt(20.0) * sd20)).clip(-5.0, 5.0).fillna(0.0).to_numpy(dtype=float)

        if "natr_14" in grp.columns:
            natr_s = pd.to_numeric(grp["natr_14"], errors="coerce").clip(lower=1e-4)
            lag_natr = natr_s.rolling(24, min_periods=12).mean().shift(1).replace(0.0, np.nan)
            sqz_arr[idx] = (natr_s / lag_natr).clip(0.2, 4.0).fillna(1.0).to_numpy(dtype=float)

        if "s2_mkt_trend_htf_agree" in grp.columns:
            mtfp_arr[idx] = pd.to_numeric(grp["s2_mkt_trend_htf_agree"], errors="coerce").fillna(0.0).rolling(6, min_periods=2).mean().fillna(0.0).to_numpy(dtype=float)

        if market == "FOREX" and "mkt_dispersion_4" in grp.columns:
            ds = pd.to_numeric(grp["mkt_dispersion_4"], errors="coerce").fillna(0.0)
            dm = ds.rolling(48, min_periods=16).mean().shift(1)
            dsd = ds.rolling(48, min_periods=16).std().shift(1).replace(0.0, np.nan)
            dispz_arr[idx] = ((ds - dm) / dsd).clip(-4.0, 4.0).fillna(0.0).to_numpy(dtype=float)

    work["s22_variance_ratio_4_16"] = vr_arr
    work["s22_shock_z20"] = shock_arr
    work["s22_cusum_drift_20"] = cusum_arr
    work["s22_vol_squeeze_ratio"] = sqz_arr
    work["s22_mtf_align_persist"] = mtfp_arr

    if "natr_14" in work.columns and "cost_bps" in work.columns:
        c_bps = pd.to_numeric(work["cost_bps"], errors="coerce").clip(lower=1.0)
        work["s22_expected_range_cost_ratio"] = (
            (pd.to_numeric(work["natr_14"], errors="coerce").fillna(0.0) * 100.0) / c_bps
        ).clip(0.0, 50.0)

    if market == "CRYPTO":
        if "of_spot_perp_imb_div_4" in work.columns and "of_funding_z72" in work.columns:
            work["s22_crypto_div_x_funding"] = (
                pd.to_numeric(work["of_spot_perp_imb_div_4"], errors="coerce").fillna(0.0)
                * (-np.tanh(pd.to_numeric(work["of_funding_z72"], errors="coerce").fillna(0.0)))
            )
        if "of_basis_z24" in work.columns and "of_flow_absorption_4" in work.columns:
            work["s22_crypto_basis_x_absorb"] = (
                np.tanh(pd.to_numeric(work["of_basis_z24"], errors="coerce").fillna(0.0))
                * pd.to_numeric(work["of_flow_absorption_4"], errors="coerce").fillna(0.0)
            )
    elif market == "FOREX":
        if "fx_strength_spread_4" in work.columns and "macro_vix_5chg" in work.columns:
            work["s22_fx_carry_risk_align"] = (
                pd.to_numeric(work["fx_strength_spread_4"], errors="coerce").fillna(0.0)
                * (-np.tanh(pd.to_numeric(work["macro_vix_5chg"], errors="coerce").fillna(0.0)))
            )
        work["s22_fx_pair_dispersion_z"] = dispz_arr
        hrs = pd.to_datetime(work["timestamp"], utc=True).dt.hour.to_numpy(dtype=int)
        # Low-liquidity late-NY / interbank rollover hours (17-23, 0 UTC) carry higher spread-to-move friction
        work["s22_fx_session_roll_risk"] = np.where((hrs >= 21) | (hrs == 0), 1.0, np.where((hrs >= 17) & (hrs < 21), 0.65, 0.0))

    # Stage 23 causal temporal intelligence: acceleration, exhaustion, sweep reversal & session transition
    r1_col = pd.to_numeric(work["log_return_1"], errors="coerce").fillna(0.0) if "log_return_1" in work.columns else pd.Series(0.0, index=work.index)
    r4_col = pd.to_numeric(work["log_return_3"], errors="coerce").fillna(0.0) if "log_return_3" in work.columns else r1_col
    work["s23_mom_accel_4"] = (r1_col - r4_col / 3.0).clip(-0.1, 0.1)
    exh_col = pd.to_numeric(work["struct_exhaustion_score"], errors="coerce").fillna(0.0) if "struct_exhaustion_score" in work.columns else pd.Series(0.0, index=work.index)
    work["s23_trend_exhaustion_risk"] = (exh_col * np.abs(work["s22_cusum_drift_20"])).clip(0.0, 5.0)
    sw_h = pd.to_numeric(work["struct_liq_sweep_high"], errors="coerce").fillna(0.0) if "struct_liq_sweep_high" in work.columns else pd.Series(0.0, index=work.index)
    sw_l = pd.to_numeric(work["struct_liq_sweep_low"], errors="coerce").fillna(0.0) if "struct_liq_sweep_low" in work.columns else pd.Series(0.0, index=work.index)
    vb_col = pd.to_numeric(work["of_vol_burst_ratio"], errors="coerce").fillna(1.0) if "of_vol_burst_ratio" in work.columns else pd.Series(1.0, index=work.index)
    work["s23_liq_reversal_hint"] = ((sw_l - sw_h) * np.log1p(vb_col.clip(lower=0.0))).clip(-4.0, 4.0)
    vr_col = pd.to_numeric(work["volatility_ratio_14_50"], errors="coerce").fillna(1.0) if "volatility_ratio_14_50" in work.columns else pd.Series(1.0, index=work.index)
    if {"sess_london", "sess_new_york"}.issubset(work.columns):
        s_trans = (
            (pd.to_numeric(work["sess_london"], errors="coerce").fillna(0.0)
             + pd.to_numeric(work["sess_new_york"], errors="coerce").fillna(0.0)).diff().abs().fillna(0.0)
        )
        work["s23_session_transition_shock"] = (s_trans * vr_col).clip(0.0, 5.0)
    else:
        work["s23_session_transition_shock"] = 0.0

    return work.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)


def _compute_economic_decision_profile(
    df_split: pd.DataFrame,
    probas: np.ndarray,
    expected_abs_move_bps: np.ndarray,
    disagreement: np.ndarray,
    thresh_cfg: dict[str, Any],
    *,
    meta_correct_prob: np.ndarray | None = None,
    advisory_keep_mask: np.ndarray | None = None,
    disagree_p85: float = 0.25,
) -> dict[str, Any]:
    """Classify every opportunity into directional, economic, uncertainty & friction buckets."""
    n = len(df_split)
    if n == 0:
        return {"available": False}
    p_sell = probas[:, 0]
    p_buy = probas[:, 2]
    denom = np.clip(p_buy + p_sell, 1e-9, None)
    p_up = p_buy / denom
    p_dn = p_sell / denom
    p_dir = np.maximum(p_up, p_dn)
    raw_buy = p_up >= p_dn

    cost_bps = df_split["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_split.columns else np.full(n, 8.0)
    est_move = np.maximum(0.0, np.asarray(expected_abs_move_bps, dtype=float))
    exp_gross_bps = (2.0 * p_dir - 1.0) * est_move
    exp_net_bps = exp_gross_bps - cost_bps
    uncertainty = np.clip((1.0 - p_dir) + 0.5 * np.asarray(disagreement, dtype=float), 0.0, 1.0)

    call_buy = (p_up >= float(thresh_cfg.get("buy_thr", 0.5))) & (p_up > p_dn)
    call_sell = (p_dn >= float(thresh_cfg.get("sell_thr", 0.5))) & (p_dn > p_up)
    if meta_correct_prob is not None and float(thresh_cfg.get("meta_thr", 0.0)) > 0.0:
        pm = meta_correct_prob >= float(thresh_cfg["meta_thr"])
        call_buy &= pm
        call_sell &= pm
    if thresh_cfg.get("use_adv") and advisory_keep_mask is not None:
        call_buy &= advisory_keep_mask
        call_sell &= advisory_keep_mask
    if thresh_cfg.get("allowed_regimes") is not None and "regime_v2" in df_split.columns:
        rm = df_split["regime_v2"].astype(str).isin(set(thresh_cfg["allowed_regimes"])).to_numpy()
        call_buy &= rm
        call_sell &= rm
    taken = call_buy | call_sell

    gross_ret_bps = df_split["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    signed_gross_bps = np.where(call_buy | ((~taken) & raw_buy), gross_ret_bps, -gross_ret_bps)
    dir_correct = signed_gross_bps > 0.0
    net_ret_bps = signed_gross_bps - cost_bps

    headroom = (
        pd.to_numeric(df_split["s22_expected_range_cost_ratio"], errors="coerce").fillna(2.0).to_numpy(dtype=float)
        if "s22_expected_range_cost_ratio" in df_split.columns
        else np.full(n, 2.0)
    )
    roll_risk = (
        pd.to_numeric(df_split["s22_fx_session_roll_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "s22_fx_session_roll_risk" in df_split.columns
        else np.zeros(n)
    )

    # Mutually exclusive diagnostic bucket per opportunity
    buckets = np.full(n, "DIRECTIONAL_NO_TRADE", dtype=object)
    unfav = (~taken) & ((headroom < 1.2) | (roll_risk >= 0.65))
    high_unc = (~taken) & (~unfav) & (np.asarray(disagreement, dtype=float) >= disagree_p85)
    insuff_edge = (~taken) & (~unfav) & (~high_unc) & (exp_net_bps <= 0.0)
    buckets[unfav] = "UNFAVORABLE_VOL_LIQUIDITY"
    buckets[high_unc] = "UNCERTAIN_HIGH_DISAGREEMENT"
    buckets[insuff_edge] = "INSUFFICIENT_NET_EDGE"
    # Taken calls split accurately into profitable vs correct-but-cost-eaten vs wrong
    buckets[taken & (~dir_correct)] = "INCORRECT_PREDICTION"
    buckets[taken & dir_correct & (net_ret_bps <= 0.0)] = "CORRECT_LOW_EDGE_COST_BLOCKED"
    buckets[taken & dir_correct & (net_ret_bps > 0.0)] = "PROFITABLE_OPPORTUNITY"

    bucket_counts = {k: int((buckets == k).sum()) for k in sorted(set(buckets.tolist()))}
    bucket_pcts = {k: round(v / max(1, n) * 100.0, 2) for k, v in bucket_counts.items()}

    # Horizon appropriateness & economic headroom telemetry
    abs_realized_bps = np.abs(gross_ret_bps)
    taken_dir_ok = int((taken & dir_correct).sum())
    taken_cost_fail = int((taken & dir_correct & (net_ret_bps <= 0.0)).sum())
    return {
        "available": True,
        "total_opportunities": int(n),
        "taken_count": int(taken.sum()),
        "mean_expected_move_bps": round(float(np.mean(est_move)), 2),
        "mean_expected_gross_edge_bps": round(float(np.mean(exp_gross_bps[taken])), 2) if taken.any() else 0.0,
        "mean_cost_bps": round(float(np.mean(cost_bps)), 2),
        "mean_expected_net_edge_bps": round(float(np.mean(exp_net_bps[taken])), 2) if taken.any() else 0.0,
        "realized_net_expectancy_bps": round(float(np.mean(net_ret_bps[taken])), 3) if taken.any() else 0.0,
        "mean_disagreement": round(float(np.mean(disagreement)), 4),
        "mean_uncertainty": round(float(np.mean(uncertainty)), 4),
        "correct_calls_cost_eaten_count": taken_cost_fail,
        "correct_calls_cost_eaten_pct": round(taken_cost_fail / max(1, taken_dir_ok) * 100.0, 2),
        "pct_moves_lt_1x_cost": round(float((abs_realized_bps < cost_bps).mean() * 100.0), 2),
        "pct_moves_gt_2x_cost": round(float((abs_realized_bps > 2.0 * cost_bps).mean() * 100.0), 2),
        "median_move_bps": round(float(np.median(abs_realized_bps)), 2),
        "bucket_counts": bucket_counts,
        "bucket_pcts": bucket_pcts,
    }


def _select_economic_edge_mask(
    df_vs: pd.DataFrame,
    probas_vs: np.ndarray,
    exp_abs_vs: np.ndarray,
    dis_vs: np.ndarray,
    df_ho: pd.DataFrame,
    probas_ho: np.ndarray,
    exp_abs_ho: np.ndarray,
    dis_ho: np.ndarray,
    *,
    min_cov_floor: float = 0.25,
    net_risk_score_vs: np.ndarray | None = None,
    net_risk_score_ho: np.ndarray | None = None,
    use_instrument_aware: bool = False,
    extrap_flag_vs: np.ndarray | None = None,
    extrap_flag_ho: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Single-stage volatility-, net-return-, or instrument-aware economic utility gate calibrated on VAL_SELECT."""
    if net_risk_score_vs is not None and net_risk_score_ho is not None:
        er_vs = np.asarray(net_risk_score_vs, dtype=float)
        er_ho = np.asarray(net_risk_score_ho, dtype=float)
        gate_mode = "SINGLE_STAGE_INSTRUMENT_AWARE_NET_RISK" if use_instrument_aware else "SINGLE_STAGE_REALISTIC_NET_RETURN_RISK_ADJ"
        vs_shift = float(np.nanmin(er_vs)) if len(er_vs) else 0.0
        shift_c = max(0.0, -vs_shift + 0.05)
        er_vs_pos = np.maximum(0.0, er_vs + shift_c)
        er_ho_pos = np.maximum(0.0, er_ho + shift_c)
    else:
        gate_mode = "SINGLE_STAGE_VOL_NORMALIZED_ECON_RATIO"

        def _econ_ratio(df_s: pd.DataFrame, p_s: np.ndarray, abs_s: np.ndarray) -> np.ndarray:
            denom = np.clip(p_s[:, 2] + p_s[:, 0], 1e-9, None)
            p_dir = np.maximum(p_s[:, 2] / denom, p_s[:, 0] / denom)
            cb = df_s["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_s.columns else np.full(len(df_s), 8.0)
            cb_safe = np.maximum(1.0, cb)
            return (2.0 * p_dir - 1.0) * (np.maximum(0.0, abs_s) / cb_safe)

        er_vs_pos = _econ_ratio(df_vs, probas_vs, exp_abs_vs)
        er_ho_pos = _econ_ratio(df_ho, probas_ho, exp_abs_ho)

    if use_instrument_aware and "canonical_symbol" in df_vs.columns and "canonical_symbol" in df_ho.columns:
        # Per-instrument strictly causal trailing median normalization (zero cross-symbol or future leakage!)
        n_v = len(df_vs)
        n_h = len(df_ho)
        norm_vs = np.ones(n_v, dtype=float)
        norm_ho = np.ones(n_h, dtype=float)
        sym_vs = df_vs["canonical_symbol"].astype(str).to_numpy()
        sym_ho = df_ho["canonical_symbol"].astype(str).to_numpy()
        g_med = max(0.05, float(np.median(er_vs_pos))) if n_v else 1.0
        for sym in sorted(set(sym_vs.tolist()) | set(sym_ho.tolist())):
            mv = sym_vs == sym
            mh = sym_ho == sym
            s_med = max(0.05, float(np.median(er_vs_pos[mv]))) if mv.any() else g_med
            if mv.any():
                norm_vs[mv] = er_vs_pos[mv] / s_med
            if mh.any():
                comb_s = pd.Series(np.concatenate([er_vs_pos[mv], er_ho_pos[mh]]))
                win = max(60, min(300, int(mv.sum()) // 2 + 1))
                c_med = comb_s.rolling(win, min_periods=20).median().shift(1).fillna(s_med).to_numpy(dtype=float)
                norm_ho[mh] = er_ho_pos[mh] / np.maximum(0.05, c_med[int(mv.sum()):])
    else:
        vs_med = max(0.05, float(np.median(er_vs_pos))) if len(er_vs_pos) else 1.0
        combined_er = pd.Series(np.concatenate([er_vs_pos, er_ho_pos]))
        causal_med = combined_er.rolling(max(120, min(600, len(er_vs_pos) // 2 + 1)), min_periods=30).median().shift(1).fillna(vs_med).to_numpy(dtype=float)
        causal_med = np.maximum(0.05, causal_med)
        norm_vs = er_vs_pos / vs_med
        norm_ho = er_ho_pos / causal_med[len(er_vs_pos):]

    dis_cut = float(np.quantile(dis_vs, 0.90)) if len(dis_vs) >= 20 else 1.0
    gross_vs = df_vs["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    cost_vs = df_vs["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_vs.columns else np.full(len(df_vs), 8.0)
    denom_v = np.clip(probas_vs[:, 2] + probas_vs[:, 0], 1e-9, None)
    is_up_vs = probas_vs[:, 2] / denom_v >= 0.5
    net_vs_bps = np.where(is_up_vs, gross_vs, -gross_vs) - cost_vs

    best_score = -1e9
    best_thr = 0.0
    use_dis = False
    balanced_used = False
    for require_balance in (True, False):
        if best_score > -1e8:
            break
        for d_flag in (False, True):
            d_ok = (dis_vs <= dis_cut) if d_flag else np.ones(len(df_vs), dtype=bool)
            for q in (0.0, 0.25, 0.40, 0.55, 0.65):
                thr = float(np.quantile(norm_vs, q)) if len(norm_vs) else 0.0
                mk = d_ok & (norm_vs >= thr)
                cov = float(mk.mean()) if len(mk) else 0.0
                if cov < min_cov_floor:
                    continue
                if require_balance and mk.sum() >= 30:
                    b_share = float((mk & is_up_vs).sum()) / float(mk.sum())
                    if b_share < 0.15 or b_share > 0.85:
                        continue
                sc = float(np.mean(net_vs_bps[mk]))
                if sc > best_score:
                    best_score = sc
                    best_thr = thr
                    use_dis = d_flag
                    balanced_used = bool(require_balance)

    if best_score < -1e8:
        return np.ones(len(df_vs), dtype=bool), np.ones(len(df_ho), dtype=bool), {"active": False}

    vs_mask = (norm_vs >= best_thr) & ((dis_vs <= dis_cut) if use_dis else True)
    ho_mask = (norm_ho >= best_thr) & ((dis_ho <= dis_cut) if use_dis else True)

    # Stage 29 fail-closed extrapolation blocking inside selection (eliminates Sel=True vs EXTRAPOLATED_OOD split-brain!)
    extrap_blk_vs, extrap_blk_ho = 0, 0
    if extrap_flag_vs is not None and len(extrap_flag_vs) == len(vs_mask):
        ev_b = np.asarray(extrap_flag_vs, dtype=bool)
        extrap_blk_vs = int((vs_mask & ev_b).sum())
        vs_mask = vs_mask & (~ev_b)
    if extrap_flag_ho is not None and len(extrap_flag_ho) == len(ho_mask):
        eh_b = np.asarray(extrap_flag_ho, dtype=bool)
        extrap_blk_ho = int((ho_mask & eh_b).sum())
        ho_mask = ho_mask & (~eh_b)

    return vs_mask, ho_mask, {
        "active": True,
        "gate_mode": gate_mode,
        "min_norm_econ_ratio": round(best_thr, 3),
        "disagreement_p90_filter": bool(use_dis),
        "instrument_aware": bool(use_instrument_aware),
        "buy_sell_balance_guard_applied": bool(balanced_used),
        "extrapolation_blocked_vs": extrap_blk_vs,
        "extrapolation_blocked_ho": extrap_blk_ho,
    }


# =============================================================================
# STAGE 25 — INDEPENDENT INFORMATION-PARTITIONED ALPHA SPECIALISTS
# =============================================================================

_ALPHA_PATHWAY_ORDER: tuple[tuple[str, str], ...] = (
    ("ORDERFLOW", "Alpha_OrderFlow_Spec"),
    ("POSITIONING", "Alpha_Positioning_Spec"),
    ("LIQUIDITY", "Alpha_Liquidity_Spec"),
    ("CROSS_MARKET", "Alpha_CrossMarket_Spec"),
    ("VOLATILITY", "Alpha_Volatility_Spec"),
    ("MARKET_STRUCTURE", "Alpha_Structure_Spec"),
    ("TEMPORAL_SESSION", "Alpha_Temporal_Spec"),
    ("MACRO_EVENT_NEWS", "Alpha_MacroEvent_Spec"),
)


def _partition_independent_alpha_features(all_feats: list[str], market: str) -> dict[str, list[str]]:
    """Assign each causal feature to AT MOST ONE disjoint economic alpha pathway."""
    domains: dict[str, list[str]] = {dom: [] for dom, _ in _ALPHA_PATHWAY_ORDER}
    assigned: set[str] = set()

    def _claim(dom: str, pred: Callable[[str], bool]) -> None:
        for col in all_feats:
            if col in assigned:
                continue
            if pred(col):
                domains[dom].append(col)
                assigned.add(col)

    _claim("POSITIONING", lambda c: c.startswith("pos_"))
    if market == "CRYPTO":
        _claim(
            "ORDERFLOW",
            lambda c: (
                c.startswith("of_")
                or c.startswith("s2_of_")
                or c.startswith("s2_crypto_")
                or c.startswith("s2_btc_lead_of")
                or c.startswith("s22_crypto_")
            )
            and "liquidity" not in c
            and "price_impact" not in c
            and "absorb" not in c,
        )
    _claim(
        "MACRO_EVENT_NEWS",
        lambda c: (
            (c.startswith("macro_") and "vix" not in c and "dxy" not in c and "oil" not in c and "nikkei" not in c and "usdinr" not in c)
            or c.startswith("evt_")
            or c.startswith("news_")
            or "realrate" in c
        ),
    )
    _claim(
        "LIQUIDITY",
        lambda c: (
            "liquidity" in c
            or "liq_" in c
            or "price_impact" in c
            or "absorb" in c
            or "roll_risk" in c
            or "range_cost_ratio" in c
            or c in ("rvol_20", "volume_z_20", "vol_imbalance", "obv_slope_14", "spread_bps_proxy")
        ),
    )
    _claim(
        "CROSS_MARKET",
        lambda c: (
            c.startswith("xm_")
            or c.startswith("fx_strength")
            or c.startswith("s2_fx_strength")
            or c.startswith("s2_btc_lead")
            or c.startswith("mkt_")
            or c.startswith("rel_zscore")
            or c.startswith("s22_fx_")
            or c.startswith("macro_dxy")
            or c.startswith("macro_oil")
            or c.startswith("macro_nikkei")
            or c.startswith("macro_usdinr")
        ),
    )
    _claim(
        "VOLATILITY",
        lambda c: (
            "natr" in c
            or "vol_" in c
            or "volatility" in c
            or "shock_z" in c
            or "squeeze" in c
            or "burst" in c
            or "bb_width" in c
            or "rv_" in c
            or "vix" in c
            or "atr_" in c
        ),
    )
    _claim(
        "TEMPORAL_SESSION",
        lambda c: (
            c.startswith("sess_")
            or "session_" in c
            or "hour_" in c
            or "dow_" in c
            or "mom_accel" in c
            or c.startswith("log_return_")
            or c.startswith("ret_")
        ),
    )
    _claim(
        "MARKET_STRUCTURE",
        lambda c: (
            c.startswith("struct_")
            or c.startswith("htf_")
            or c.startswith("adx_")
            or c.startswith("er_")
            or c.startswith("chop_")
            or "cusum_drift" in c
            or "variance_ratio" in c
            or "exhaustion" in c
            or "mtf_align" in c
            or "trend_htf" in c
            or "fx_htf" in c
        ),
    )
    return domains


def _train_independent_alpha_specialists(
    panel: pd.DataFrame,
    all_feats: list[str],
    *,
    market: str,
    random_state: int = 42,
) -> tuple[dict[str, dict[str, np.ndarray]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Train disjoint information-pathway specialists using diverse low-variance learners (strictly TRAIN-fitted)."""
    from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    domains = _partition_independent_alpha_features(all_feats, market)
    m_tr = (panel["split_v3"] == "TRAIN").to_numpy()
    m_vf = (panel["split_v3"] == "VAL_FIT").to_numpy()
    m_vs = (panel["split_v3"] == "VAL_SELECT").to_numpy()
    m_ho = (panel["split_v3"] == "LOCKED_HOLDOUT").to_numpy()
    y_tr = panel.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)

    models_out: dict[str, dict[str, np.ndarray]] = {}
    spec_meta: dict[str, dict[str, Any]] = {}
    pathway_report: dict[str, dict[str, Any]] = {}

    if int(m_tr.sum()) < 80 or len(np.unique(y_tr)) < 2:
        for dom, nm in _ALPHA_PATHWAY_ORDER:
            pathway_report[dom] = {"specialist": nm, "status": "UNAVAILABLE_INSUFFICIENT_TRAIN_ROWS", "feature_count": len(domains.get(dom, []))}
        return models_out, spec_meta, pathway_report

    for idx_d, (dom, nm) in enumerate(_ALPHA_PATHWAY_ORDER):
        cols = [c for c in domains.get(dom, []) if c in panel.columns]
        if dom == "POSITIONING":
            if not cols:
                pathway_report[dom] = {"specialist": nm, "status": "UNAVAILABLE_NO_TRAIN_SPAN_LIVE_ACCUMULATING", "feature_count": 0}
                continue
            tr_nz = float(np.mean(np.abs(panel.loc[m_tr, cols].fillna(0.0).to_numpy(dtype=float)) > 1e-12))
            if tr_nz < 0.30:
                pathway_report[dom] = {"specialist": nm, "status": "UNAVAILABLE_INSUFFICIENT_TRAIN_HISTORY", "feature_count": len(cols), "train_nonzero_ratio": round(tr_nz, 3)}
                continue
        if len(cols) < 2:
            pathway_report[dom] = {
                "specialist": nm,
                "status": "UNAVAILABLE_NO_HISTORICAL_FEED" if dom == "ORDERFLOW" and market != "CRYPTO" else "UNAVAILABLE_TOO_FEW_FEATURES",
                "feature_count": len(cols),
            }
            continue

        X_tr_raw = panel.loc[m_tr, cols].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=np.float64)
        med = np.nanmedian(np.where(np.isfinite(X_tr_raw), X_tr_raw, np.nan), axis=0)
        med = np.where(np.isfinite(med), med, 0.0)

        def _prep(mask_s: np.ndarray) -> np.ndarray:
            arr = panel.loc[mask_s, cols].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=np.float64)
            bad = ~np.isfinite(arr)
            if bad.any():
                arr[bad] = np.take(med, np.where(bad)[1])
            return arr

        X_tr = _prep(m_tr)
        stds = np.std(X_tr, axis=0)
        keep_idx = np.where(stds > 1e-8)[0]
        if len(keep_idx) < 2:
            pathway_report[dom] = {"specialist": nm, "status": "UNAVAILABLE_LOW_VARIANCE", "feature_count": len(cols), "active_features": int(len(keep_idx))}
            continue

        cols_kept = [cols[j] for j in keep_idx]
        X_tr = X_tr[:, keep_idx]
        X_vf = _prep(m_vf)[:, keep_idx]
        X_vs = _prep(m_vs)[:, keep_idx]
        X_ho = _prep(m_ho)[:, keep_idx]

        # Clip extreme outliers strictly using TRAIN quantiles [0.5%, 99.5%]
        q_lo = np.quantile(X_tr, 0.005, axis=0)
        q_hi = np.quantile(X_tr, 0.995, axis=0)
        X_tr = np.clip(X_tr, q_lo, q_hi)
        X_vf = np.clip(X_vf, q_lo, q_hi)
        X_vs = np.clip(X_vs, q_lo, q_hi)
        X_ho = np.clip(X_ho, q_lo, q_hi)

        scaler = StandardScaler()
        Xs_tr = scaler.fit_transform(X_tr)
        Xs_vf = scaler.transform(X_vf)
        Xs_vs = scaler.transform(X_vs)
        Xs_ho = scaler.transform(X_ho)

        try:
            lr = LogisticRegression(C=0.05 if dom in ("MACRO_EVENT_NEWS", "CROSS_MARKET", "TEMPORAL_SESSION") else 0.08, max_iter=400, random_state=random_state + 200 + idx_d)
            lr.fit(Xs_tr, y_tr)
            p_lr_vf = lr.predict_proba(Xs_vf)[:, 1]
            p_lr_vs = lr.predict_proba(Xs_vs)[:, 1]
            p_lr_ho = lr.predict_proba(Xs_ho)[:, 1]

            if dom in ("MACRO_EVENT_NEWS", "CROSS_MARKET", "TEMPORAL_SESSION"):
                # Pure linear orthogonal factor specialist — maximally uncorrelated with deep GBDTs!
                pv_vf, pv_vs, pv_ho = p_lr_vf, p_lr_vs, p_lr_ho
                learner_tag = "L2_Logistic_LinearFactor"
            elif dom in ("VOLATILITY", "LIQUIDITY"):
                hgb = HistGradientBoostingClassifier(
                    max_depth=2,
                    max_leaf_nodes=4,
                    learning_rate=0.03,
                    max_iter=120,
                    min_samples_leaf=80,
                    l2_regularization=20.0,
                    random_state=random_state + 300 + idx_d,
                )
                hgb.fit(X_tr, y_tr)
                pv_vf = 0.55 * p_lr_vf + 0.45 * hgb.predict_proba(X_vf)[:, 1]
                pv_vs = 0.55 * p_lr_vs + 0.45 * hgb.predict_proba(X_vs)[:, 1]
                pv_ho = 0.55 * p_lr_ho + 0.45 * hgb.predict_proba(X_ho)[:, 1]
                learner_tag = "Linear_Plus_ShallowHGB_d2"
            else:
                et = ExtraTreesClassifier(
                    n_estimators=120,
                    max_depth=3,
                    min_samples_leaf=80,
                    n_jobs=4,
                    random_state=random_state + 400 + idx_d,
                )
                et.fit(X_tr, y_tr)
                pv_vf = 0.55 * p_lr_vf + 0.45 * et.predict_proba(X_vf)[:, 1]
                pv_vs = 0.55 * p_lr_vs + 0.45 * et.predict_proba(X_vs)[:, 1]
                pv_ho = 0.55 * p_lr_ho + 0.45 * et.predict_proba(X_ho)[:, 1]
                learner_tag = "Linear_Plus_ShallowET_d3"

            models_out[nm] = {
                "val_fit": np.column_stack([1.0 - pv_vf, np.zeros_like(pv_vf), pv_vf]),
                "val_select": np.column_stack([1.0 - pv_vs, np.zeros_like(pv_vs), pv_vs]),
                "holdout": np.column_stack([1.0 - pv_ho, np.zeros_like(pv_ho), pv_ho]),
            }
            spec_meta[nm] = {
                "domain": dom,
                "pathway_type": "INDEPENDENT_ALPHA",
                "feature_count": len(cols_kept),
                "learner": learner_tag,
                "availability_status": "ACTIVE",
            }
            pathway_report[dom] = {
                "specialist": nm,
                "status": "ACTIVE",
                "feature_count": len(cols_kept),
                "sample_features": cols_kept[:6],
                "learner": learner_tag,
            }
        except Exception as exc:
            pathway_report[dom] = {"specialist": nm, "status": "TRAIN_ERROR", "error": f"{type(exc).__name__}: {exc}", "feature_count": len(cols_kept)}

    return models_out, spec_meta, pathway_report


def _estimate_realistic_net_return_profile(
    panel: pd.DataFrame,
    mats: Any,
    probas_dict: dict[str, np.ndarray],
    fallback_abs_bps: dict[str, np.ndarray],
    *,
    market: str,
    random_state: int = 42,
) -> dict[str, Any]:
    """Stage-26 strictly TRAIN-fitted ASYMMETRIC gross-move, adverse-excursion & slippage-sensitive cost estimator."""
    import lightgbm as lgb

    m_tr = panel["split_v3"] == "TRAIN"
    m_vf = panel["split_v3"] == "VAL_FIT"
    m_vs = panel["split_v3"] == "VAL_SELECT"
    m_ho = panel["split_v3"] == "LOCKED_HOLDOUT"

    y_signed_tr = panel.loc[m_tr, "fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    base_cost = float(MARKET_COST_BPS.get(market, 6.0))
    m_up_tr = y_signed_tr > 0.0
    m_dn_tr = y_signed_tr < 0.0

    def _fit_q(X_tr: np.ndarray, y_tr: np.ndarray, alpha: float, seed: int) -> Any | None:
        if len(y_tr) < 80 or X_tr.shape[1] < 2:
            return None
        try:
            reg = lgb.LGBMRegressor(
                objective="quantile",
                alpha=alpha,
                n_estimators=110,
                learning_rate=0.04,
                max_depth=3,
                num_leaves=8,
                min_child_samples=50,
                reg_lambda=8.0,
                n_jobs=4,
                random_state=seed,
                verbose=-1,
            )
            reg.fit(X_tr, y_tr)
            return reg
        except Exception:
            return None

    reg_up_50 = _fit_q(mats.X_train[m_up_tr], y_signed_tr[m_up_tr], 0.50, random_state + 71)
    reg_up_75 = _fit_q(mats.X_train[m_up_tr], y_signed_tr[m_up_tr], 0.75, random_state + 72)
    reg_dn_50 = _fit_q(mats.X_train[m_dn_tr], -y_signed_tr[m_dn_tr], 0.50, random_state + 73)
    reg_dn_75 = _fit_q(mats.X_train[m_dn_tr], -y_signed_tr[m_dn_tr], 0.75, random_state + 74)

    X_map = {"val_fit": mats.X_val_fit, "val_select": mats.X_val_select, "holdout": mats.X_holdout}
    out_splits: dict[str, dict[str, np.ndarray]] = {}
    for sk, mask_s in (("val_fit", m_vf), ("val_select", m_vs), ("holdout", m_ho)):
        df_s = panel.loc[mask_s].reset_index(drop=True)
        n_s = len(df_s)
        fb = np.maximum(0.5, np.asarray(fallback_abs_bps.get(sk, np.full(n_s, base_cost)), dtype=float))
        X_s = X_map[sk]
        up_g = np.maximum(0.5, reg_up_50.predict(X_s)) if (reg_up_50 is not None and len(X_s)) else fb
        up_a = np.maximum(1.0, reg_up_75.predict(X_s)) if (reg_up_75 is not None and len(X_s)) else fb * 1.45
        dn_g = np.maximum(0.5, reg_dn_50.predict(X_s)) if (reg_dn_50 is not None and len(X_s)) else fb
        dn_a = np.maximum(1.0, reg_dn_75.predict(X_s)) if (reg_dn_75 is not None and len(X_s)) else fb * 1.45

        cb = df_s["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_s.columns else np.full(n_s, base_cost)
        roll = pd.to_numeric(df_s["s22_fx_session_roll_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float) if "s22_fx_session_roll_risk" in df_s.columns else np.zeros(n_s)
        shock = np.abs(pd.to_numeric(df_s["s22_shock_z20"], errors="coerce").fillna(0.0).to_numpy(dtype=float)) if "s22_shock_z20" in df_s.columns else np.zeros(n_s)
        liq_d = pd.to_numeric(df_s["of_liquidity_deterior_z24"], errors="coerce").fillna(0.0).to_numpy(dtype=float) if "of_liquidity_deterior_z24" in df_s.columns else np.zeros(n_s)
        fric_mult = np.clip(1.0 + 0.45 * np.clip(roll, 0.0, 1.0) + 0.25 * np.clip(shock - 1.5, 0.0, 2.0) + 0.15 * np.clip(liq_d, 0.0, 2.0), 1.0, 2.15)
        dyn_cost = cb * fric_mult

        p_s = probas_dict[sk]
        denom = np.clip(p_s[:, 2] + p_s[:, 0], 1e-9, None)
        p_up = p_s[:, 2] / denom
        pred_up = p_up >= 0.5
        p_dir = np.maximum(p_up, 1.0 - p_up)

        # Asymmetric payoff: BUY gains up_g / risks dn_a; SELL gains dn_g / risks up_a
        g_bps = np.where(pred_up, up_g, dn_g)
        a_bps = np.where(pred_up, dn_a, up_a)
        raw_dir_edge = p_dir * g_bps - (1.0 - p_dir) * np.where(pred_up, dn_g, up_g)
        exp_net_1x = raw_dir_edge - dyn_cost
        exp_net_1_5x = raw_dir_edge - 1.5 * dyn_cost
        exp_net_2x = raw_dir_edge - 2.0 * dyn_cost
        be_cost_mult = np.maximum(0.0, raw_dir_edge) / np.maximum(0.5, dyn_cost)
        risk_adj = exp_net_1x / np.maximum(2.0, a_bps * (1.0 - p_dir + 0.35))

        out_splits[sk] = {
            "expected_gross_move_bps": g_bps,
            "expected_adverse_move_bps": a_bps,
            "dynamic_cost_bps": dyn_cost,
            "raw_directional_edge_bps": raw_dir_edge,
            "expected_net_return_bps": exp_net_1x,
            "expected_net_1_5x_bps": exp_net_1_5x,
            "expected_net_2x_bps": exp_net_2x,
            "breakeven_cost_mult": be_cost_mult,
            "risk_adjusted_net_score": risk_adj,
        }

    ho_m = out_splits["holdout"]
    pct_clear_2x = float(np.mean(ho_m["expected_gross_move_bps"] >= 2.0 * ho_m["dynamic_cost_bps"]) * 100.0) if len(ho_m["expected_gross_move_bps"]) else 0.0
    summary_ho = {
        "asymmetric_directional_models": bool(reg_up_50 is not None and reg_dn_50 is not None),
        "mean_expected_gross_move_bps": round(float(np.mean(ho_m["expected_gross_move_bps"])), 2) if len(ho_m["expected_gross_move_bps"]) else 0.0,
        "mean_expected_adverse_move_bps": round(float(np.mean(ho_m["expected_adverse_move_bps"])), 2) if len(ho_m["expected_adverse_move_bps"]) else 0.0,
        "mean_dynamic_cost_bps": round(float(np.mean(ho_m["dynamic_cost_bps"])), 2) if len(ho_m["dynamic_cost_bps"]) else base_cost,
        "mean_expected_net_return_bps": round(float(np.mean(ho_m["expected_net_return_bps"])), 2) if len(ho_m["expected_net_return_bps"]) else 0.0,
        "mean_expected_net_1_5x_bps": round(float(np.mean(ho_m["expected_net_1_5x_bps"])), 2) if len(ho_m["expected_net_1_5x_bps"]) else 0.0,
        "mean_expected_net_2x_bps": round(float(np.mean(ho_m["expected_net_2x_bps"])), 2) if len(ho_m["expected_net_2x_bps"]) else 0.0,
        "mean_breakeven_cost_mult": round(float(np.mean(ho_m["breakeven_cost_mult"])), 3) if len(ho_m["breakeven_cost_mult"]) else 0.0,
        "pct_gross_gt_2x_dynamic_cost": round(pct_clear_2x, 1),
        "horizon_suitability": "TRADABLE_GROSS_RANGE" if pct_clear_2x >= 45.0 else "COST_DOMINATED_HORIZON",
        "pct_positive_expected_net_return": round(float(np.mean(ho_m["expected_net_return_bps"] > 0.0) * 100.0), 2) if len(ho_m["expected_net_return_bps"]) else 0.0,
    }
    return {"splits": out_splits, "summary_holdout": summary_ho}


def _evaluate_directional_integrity(
    df_split: pd.DataFrame,
    pred_up: np.ndarray,
    corr: np.ndarray,
    net1_real: np.ndarray,
    cal_net: np.ndarray,
    reg_labels: np.ndarray,
    taken_mask: np.ndarray,
) -> dict[str, Any]:
    """Centralized directional-integrity check independent of economic gate mode."""
    tm = np.asarray(taken_mask, dtype=bool)
    n_tk = int(tm.sum())
    if n_tk == 0:
        return {"status": "INSUFFICIENT_CALLS", "integrity_ok": False, "skew_ratio": 0.0, "collapsed_regimes": []}

    b_m = tm & pred_up
    s_m = tm & (~pred_up)
    b_cnt, s_cnt = int(b_m.sum()), int(s_m.sum())
    skew = float(max(b_cnt, s_cnt) / float(n_tk))
    ts_col = pd.to_datetime(df_split["timestamp"], utc=True)
    tk_days = ts_col[tm].dt.strftime("%Y-%m-%d").value_counts()
    top3_share = float(tk_days.head(3).sum()) / float(n_tk) * 100.0 if not tk_days.empty else 0.0

    # Detect regime-dependent directional collapse (>= 90% one-sided with >= 40 calls)
    collapsed_regimes: list[str] = []
    for rk in sorted(set(reg_labels[tm].tolist())):
        rm = tm & (reg_labels == rk)
        nr = int(rm.sum())
        if nr >= 40:
            rb = int((rm & pred_up).sum())
            if max(rb, nr - rb) / float(nr) >= 0.90:
                collapsed_regimes.append(str(rk))

    buy_exp = round(float(np.mean(net1_real[b_m])), 2) if b_cnt > 0 else None
    sell_exp = round(float(np.mean(net1_real[s_m])), 2) if s_cnt > 0 else None
    buy_cal_err = round(float(np.mean(cal_net[b_m] - net1_real[b_m])), 2) if b_cnt > 0 else None
    sell_cal_err = round(float(np.mean(cal_net[s_m] - net1_real[s_m])), 2) if s_cnt > 0 else None
    one_sided_profit_suspect = bool(
        (skew >= 0.85) and ((buy_exp is not None and buy_exp > 0) != (sell_exp is not None and sell_exp > 0))
    )

    if skew >= 0.85 or min(b_cnt, s_cnt) < 15:
        status = "COLLAPSE_RISK_DETECTED"
        ok = False
    elif collapsed_regimes:
        status = "REGIME_COLLAPSE_WARNING"
        ok = True
    else:
        status = "OK"
        ok = True

    return {
        "status": status,
        "integrity_ok": ok,
        "buy_count": b_cnt,
        "sell_count": s_cnt,
        "skew_ratio": round(skew, 3),
        "direction_collapse_flag": bool(skew >= 0.85),
        "collapsed_regimes": collapsed_regimes,
        "buy_realized_net_bps": buy_exp,
        "sell_realized_net_bps": sell_exp,
        "buy_cal_bias_bps": buy_cal_err,
        "sell_cal_bias_bps": sell_cal_err,
        "one_sided_profit_suspect": one_sided_profit_suspect,
        "episode_top3_days_share_pct": round(top3_share, 1),
    }


def _fit_and_apply_realized_net_calibrator(
    panel: pd.DataFrame,
    net_splits: dict[str, dict[str, np.ndarray]],
    probas_dict: dict[str, np.ndarray],
    dis_dict: dict[str, np.ndarray],
    *,
    horizon_bars: int = 4,
    market: str = "CRYPTO",
) -> tuple[dict[str, dict[str, np.ndarray]], dict[str, Any]]:
    """Stage-28 chronological CAL_FIT -> independent CAL_EVAL realized-net calibrator with
    bounded domain clipping, regularized Mahalanobis extrapolation penalty & tail-specific n_eff.
    LOCKED_HOLDOUT is NEVER used for fitting, clipping bounds, or threshold tuning."""
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler

    m_vf = panel["split_v3"] == "VAL_FIT"
    m_vs = panel["split_v3"] == "VAL_SELECT"
    m_ho = panel["split_v3"] == "LOCKED_HOLDOUT"
    df_vf = panel.loc[m_vf].reset_index(drop=True)
    dis_vf = np.asarray(dis_dict["val_fit"], dtype=float)
    dis_p85 = float(np.quantile(dis_vf, 0.85)) if len(dis_vf) >= 20 else 0.25

    def _macro_g(df_s: pd.DataFrame) -> np.ndarray:
        ns = len(df_s)
        g = np.full(ns, "SIDEWAYS", dtype=object)
        if "regime_v2" in df_s.columns:
            rv = df_s["regime_v2"].astype(str).to_numpy()
            g[np.isin(rv, ["TRENDING_BULL", "TRENDING_BEAR"])] = "DIRECTIONAL_TREND"
            g[rv == "HIGH_VOLATILITY"] = "VOL_SHOCK_BREAK"
        if "s23_trend_exhaustion_risk" in df_s.columns:
            ev = pd.to_numeric(df_s["s23_trend_exhaustion_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            g[ev >= 1.1] = "EXHAUSTION_REVERSAL"
        if "s22_shock_z20" in df_s.columns:
            sv = np.abs(pd.to_numeric(df_s["s22_shock_z20"], errors="coerce").fillna(0.0).to_numpy(dtype=float))
            g[sv >= 2.0] = "VOL_SHOCK_BREAK"
        return g

    def _design_X(df_s: pd.DataFrame, ns_d: dict[str, np.ndarray], p_s: np.ndarray, d_s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        ns = len(df_s)
        denom = np.clip(p_s[:, 2] + p_s[:, 0], 1e-9, None)
        p_up = p_s[:, 2] / denom
        pred_up = p_up >= 0.5
        p_dir = np.maximum(p_up, 1.0 - p_up)
        _, reg_conf = _classify_10_state_causal_regimes(df_s, d_s, dis_p85)
        roll = pd.to_numeric(df_s["s22_fx_session_roll_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float) if "s22_fx_session_roll_risk" in df_s.columns else np.zeros(ns)
        shock = np.abs(pd.to_numeric(df_s["s22_shock_z20"], errors="coerce").fillna(0.0).to_numpy(dtype=float)) if "s22_shock_z20" in df_s.columns else np.zeros(ns)
        X = np.column_stack([
            np.asarray(ns_d["expected_net_return_bps"], dtype=float),
            p_dir - 0.5,
            pred_up.astype(float),
            np.asarray(ns_d["expected_gross_move_bps"], dtype=float),
            np.asarray(ns_d["expected_adverse_move_bps"], dtype=float),
            np.asarray(ns_d["dynamic_cost_bps"], dtype=float),
            np.asarray(d_s, dtype=float) / max(0.05, dis_p85),
            reg_conf,
            shock,
            roll,
        ])
        X = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)
        return X, pred_up, p_dir, reg_conf

    def _fill_fallback(reason: str, status: str = "INSUFFICIENT_EVIDENCE") -> tuple[dict[str, dict[str, np.ndarray]], dict[str, Any]]:
        for sk in ("val_fit", "val_select", "holdout"):
            raw_e = np.asarray(net_splits[sk]["expected_net_return_bps"], dtype=float)
            net_splits[sk]["calibrated_net_return_bps"] = raw_e.copy()
            net_splits[sk]["cal_net_lo_95_bps"] = raw_e - 25.0
            net_splits[sk]["cal_net_hi_95_bps"] = raw_e + 25.0
            net_splits[sk]["cal_net_n_eff_group"] = np.zeros(len(raw_e), dtype=float)
            net_splits[sk]["cal_extrap_distance"] = np.zeros(len(raw_e), dtype=float)
            net_splits[sk]["cal_extrap_flag"] = np.ones(len(raw_e), dtype=bool)
            net_splits[sk]["cal_domain_support"] = np.full(len(raw_e), "EXTRAPOLATED_OOD", dtype=object)
            net_splits[sk]["cal_risk_adjusted_net_score"] = np.asarray(net_splits[sk]["risk_adjusted_net_score"], dtype=float)
        return net_splits, {"fitted": False, "locked_holdout_used_for_fit": False, "independent_cal_eval_status": status, "reason": reason}

    gross_vf = df_vf["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    valid_vf = np.isfinite(gross_vf) & np.isfinite(net_splits["val_fit"]["dynamic_cost_bps"])
    if int(valid_vf.sum()) < 140:
        return _fill_fallback("Insufficient resolved VAL_FIT rows (<140) for CAL_FIT/CAL_EVAL split")

    # Chronological separation INSIDE VAL_FIT: CAL_FIT (first 65%) -> embargo -> CAL_EVAL (last 35%)
    ts_vf = pd.to_datetime(df_vf["timestamp"], utc=True)
    u_ts = ts_vf[valid_vf].drop_duplicates().sort_values().to_numpy()
    if len(u_ts) < 20:
        return _fill_fallback("Insufficient unique VAL_FIT timestamps (<20) for chronological CAL_EVAL")
    emb_ts = max(1, int(horizon_bars))
    cut_fit = max(8, int(len(u_ts) * 0.65))
    cut_eval = min(len(u_ts) - 1, cut_fit + emb_ts)
    m_cf = valid_vf & (ts_vf.to_numpy() <= u_ts[cut_fit])
    m_ce = valid_vf & (ts_vf.to_numpy() >= u_ts[cut_eval])
    if int(m_cf.sum()) < 80 or int(m_ce.sum()) < 30:
        return _fill_fallback(f"Insufficient CAL_FIT ({int(m_cf.sum())}) or CAL_EVAL ({int(m_ce.sum())}) rows after embargo")

    X_vf_all, up_vf_all, _, _ = _design_X(df_vf, net_splits["val_fit"], probas_dict["val_fit"], dis_vf)
    y_vf_all = np.where(up_vf_all, gross_vf, -gross_vf) - np.asarray(net_splits["val_fit"]["dynamic_cost_bps"], dtype=float)
    raw_vf_all = np.asarray(net_splits["val_fit"]["expected_net_return_bps"], dtype=float)
    g_vf_all = _macro_g(df_vf)
    syms_vf_all = df_vf["canonical_symbol"].astype(str).to_numpy() if "canonical_symbol" in df_vf.columns else np.full(len(df_vf), "GLOBAL")

    X_cf = X_vf_all[m_cf]
    y_cf = y_vf_all[m_cf]
    raw_cf = raw_vf_all[m_cf]
    up_cf = up_vf_all[m_cf]
    g_cf = g_vf_all[m_cf]
    syms_cf = syms_vf_all[m_cf]

    # Strict CAL_FIT domain bounds (prevent linear extrapolation in extreme tails!)
    x_p01 = np.quantile(X_cf, 0.01, axis=0)
    x_p02 = np.quantile(X_cf, 0.02, axis=0)
    x_p98 = np.quantile(X_cf, 0.98, axis=0)
    x_p99 = np.quantile(X_cf, 0.99, axis=0)
    q_lo, q_hi = float(np.quantile(y_cf, 0.02)), float(np.quantile(y_cf, 0.98))
    out_lo, out_hi = float(np.quantile(y_cf, 0.05)), float(np.quantile(y_cf, 0.95))
    y_cf_w = np.clip(y_cf, q_lo, q_hi)
    global_mean_cf = float(np.mean(y_cf_w))

    scaler = StandardScaler()
    Xs_cf = scaler.fit_transform(np.clip(X_cf, x_p02, x_p98))
    ridge = Ridge(alpha=300.0)
    ridge.fit(Xs_cf, y_cf_w)
    pred_cf = np.clip(ridge.predict(Xs_cf), out_lo, out_hi)

    # Regularized Mahalanobis domain distance fitted ONLY on CAL_FIT (pure NumPy, zero extra deps!)
    mu_cf = np.mean(Xs_cf, axis=0)
    cov_cf = np.cov(Xs_cf, rowvar=False)
    cov_cf = np.atleast_2d(np.nan_to_num(cov_cf, nan=0.0, posinf=0.0, neginf=0.0))
    cov_reg = cov_cf + 0.25 * np.diag(np.maximum(1e-4, np.diag(cov_cf))) + 1e-6 * np.eye(cov_cf.shape[0])
    inv_cov = np.linalg.pinv(cov_reg)

    def _mahal(Xs: np.ndarray) -> np.ndarray:
        diff = Xs - mu_cf
        d2 = np.einsum("ij,jk,ik->i", diff, inv_cov, diff)
        return np.sqrt(np.maximum(0.0, d2))

    dm_cf = _mahal(Xs_cf)
    dm_q95 = float(np.quantile(dm_cf, 0.95))
    dm_q98 = float(np.quantile(dm_cf, 0.98))

    resid_cf = y_cf_w - pred_cf
    resid_std_cf = max(2.0, float(np.std(resid_cf)))
    wc_q10 = float(np.quantile(raw_cf, 0.10)) if len(raw_cf) >= 40 else -1e9
    wc_q90 = float(np.quantile(raw_cf, 0.90)) if len(raw_cf) >= 40 else 1e9
    wc_mask = raw_cf >= wc_q90
    wc_n = int(wc_mask.sum())
    wc_shrink = wc_n / (wc_n + 80.0) if wc_n > 0 else 0.0
    wc_bias_offset = min(0.0, wc_shrink * float(np.mean(resid_cf[wc_mask])) if wc_n >= 15 else 0.0)

    def _band_arr(r_arr: np.ndarray) -> np.ndarray:
        return np.where(r_arr >= wc_q90, "HIGH_TAIL", np.where(r_arr <= wc_q10, "LOW_TAIL", "MID"))

    band_cf = _band_arr(raw_cf)
    ov_fac = max(1.0, float(horizon_bars))

    dir_offsets = {}
    for d_key, dm_b in ((True, up_cf), (False, ~up_cf)):
        nd = int(dm_b.sum())
        dir_offsets[d_key] = (nd / (nd + 150.0)) * float(np.mean(resid_cf[dm_b])) if nd >= 25 else 0.0

    reg_offsets = {}
    for rk in ("DIRECTIONAL_TREND", "EXHAUSTION_REVERSAL", "VOL_SHOCK_BREAK", "SIDEWAYS"):
        rm = g_cf == rk
        nr = int(rm.sum())
        reg_offsets[rk] = (nr / (nr + 150.0)) * float(np.mean(resid_cf[rm])) if nr >= 30 else 0.0

    sym_offsets: dict[str, float] = {}
    sym_n_eff: dict[str, float] = {}
    for sym in sorted(set(syms_cf.tolist())):
        sm = syms_cf == sym
        nsym = int(sm.sum())
        sym_offsets[sym] = 0.50 * (nsym / (nsym + 150.0)) * float(np.mean(resid_cf[sm])) if nsym >= 30 else 0.0
        sym_n_eff[sym] = float(nsym) / ov_fac

    # Domain/tail-specific effective sample size: (direction, macro_regime, raw_net_band)
    domain_n_eff: dict[tuple[bool, str, str], float] = {}
    for d_k in (True, False):
        for rk in ("DIRECTIONAL_TREND", "EXHAUSTION_REVERSAL", "VOL_SHOCK_BREAK", "SIDEWAYS"):
            for bk in ("LOW_TAIL", "MID", "HIGH_TAIL"):
                cnt_d = int(((up_cf == d_k) & (g_cf == rk) & (band_cf == bk)).sum())
                domain_n_eff[(d_k, rk, bk)] = float(cnt_d) / ov_fac

    # Also track (direction, raw_net_band) counts for strict BUY/SELL tail support
    dir_tail_n_eff: dict[tuple[bool, str], float] = {}
    for d_k in (True, False):
        for bk in ("LOW_TAIL", "MID", "HIGH_TAIL"):
            dir_tail_n_eff[(d_k, bk)] = float(((up_cf == d_k) & (band_cf == bk)).sum()) / ov_fac

    def _apply_cal(
        X_raw: np.ndarray,
        up_arr: np.ndarray,
        g_arr: np.ndarray,
        sy_arr: np.ndarray,
        raw_arr: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        ns = len(X_raw)
        if ns == 0:
            e = np.array([], dtype=float)
            return e, e, e, e, e, np.array([], dtype=bool), np.array([], dtype=object)
        oob_input = np.any((X_raw < x_p01) | (X_raw > x_p99), axis=1)
        X_clip = np.clip(X_raw, x_p02, x_p98)
        Xs_clip = scaler.transform(X_clip)
        dm_s = _mahal(scaler.transform(X_raw))
        cal_g = np.clip(ridge.predict(Xs_clip), out_lo, out_hi)
        b_arr = _band_arr(raw_arr)

        d_off = np.where(up_arr, dir_offsets[True], dir_offsets[False])
        r_off = np.array([reg_offsets.get(str(gk), 0.0) for gk in g_arr], dtype=float)
        s_off = np.array([sym_offsets.get(str(sv), 0.0) for sv in sy_arr], dtype=float)
        ne_sym = np.array([sym_n_eff.get(str(sv), float(len(y_cf)) / (ov_fac * 4.0)) for sv in sy_arr], dtype=float)
        ne_dom = np.array([domain_n_eff.get((bool(up_arr[i]), str(g_arr[i]), str(b_arr[i])), 0.0) for i in range(ns)], dtype=float)
        ne_dt = np.array([dir_tail_n_eff.get((bool(up_arr[i]), str(b_arr[i])), 0.0) for i in range(ns)], dtype=float)
        # Never blindly apply wide symbol count to sparse tail/direction slices!
        ne_eff = np.minimum(ne_sym, np.minimum(ne_dom, ne_dt))

        wc_off = np.where(raw_arr >= wc_q90, wc_bias_offset, 0.0)
        cal_net = np.clip(cal_g + 0.50 * (d_off + r_off) + s_off + wc_off, out_lo, out_hi)

        # Extrapolation detection & conservative uncertainty penalty scaling with Mahalanobis distance
        extrap_flag = oob_input | (dm_s > dm_q98)
        se_mean = resid_std_cf * (ov_fac ** 0.5) / np.sqrt(np.maximum(2.0, ne_eff))
        se_extrap = resid_std_cf * 0.25 * np.maximum(0.0, dm_s - dm_q95)
        tail_pen = np.where(b_arr == "HIGH_TAIL", 0.50 * abs(wc_bias_offset) + 0.15 * resid_std_cf, 0.0)
        se_tot = np.maximum(2.0, se_mean + se_extrap + tail_pen)
        lo_95 = cal_net - 1.96 * se_tot
        hi_95 = cal_net + 1.96 * se_tot

        dom_sup = np.full(ns, "SUPPORTED", dtype=object)
        dom_sup[(ne_eff < 30.0) | (b_arr == "HIGH_TAIL")] = "SPARSE_TAIL"
        dom_sup[extrap_flag] = "EXTRAPOLATED_OOD"
        return cal_net, lo_95, hi_95, ne_eff, dm_s, extrap_flag, dom_sup

    # INDEPENDENT chronological CAL_EVAL evaluation (NEVER touched during Ridge/bounds/offsets fit!)
    ce_cal, ce_lo, ce_hi, ce_ne, ce_dm, ce_ex, ce_sup = _apply_cal(
        X_vf_all[m_ce], up_vf_all[m_ce], g_vf_all[m_ce], syms_vf_all[m_ce], raw_vf_all[m_ce]
    )
    y_ce = y_vf_all[m_ce]
    raw_ce = raw_vf_all[m_ce]
    ce_raw_bias = float(np.mean(raw_ce - y_ce))
    ce_cal_bias = float(np.mean(ce_cal - y_ce))
    ce_raw_mae = float(np.mean(np.abs(raw_ce - y_ce)))
    ce_cal_mae = float(np.mean(np.abs(ce_cal - y_ce)))
    ce_wc = raw_ce >= wc_q90
    ce_raw_wc_gap = float(np.mean(y_ce[ce_wc] - raw_ce[ce_wc])) if ce_wc.any() else None
    ce_cal_wc_gap = float(np.mean(y_ce[ce_wc] - ce_cal[ce_wc])) if ce_wc.any() else None
    ce_n_eff = float(len(y_ce)) / ov_fac
    if ce_n_eff < 25.0:
        indep_status = "INSUFFICIENT_EVIDENCE"
    elif abs(ce_cal_bias) <= abs(ce_raw_bias) + 0.15 and ce_cal_mae <= ce_raw_mae + 0.50:
        indep_status = "VALIDATED_IMPROVED"
    else:
        indep_status = "NO_GAIN_FALLBACK"

    # Stage 29: enforce actual point-estimate fallback when independent CAL_EVAL rejects the Ridge calibrator!
    fallback_applied = indep_status in ("NO_GAIN_FALLBACK", "INSUFFICIENT_EVIDENCE")
    raw_err_std_ce = max(2.0, float(np.std(y_ce - raw_ce))) if len(y_ce) >= 10 else resid_std_cf
    eff_resid_std = max(resid_std_cf, raw_err_std_ce) if fallback_applied else resid_std_cf

    for sk, mask_s in (("val_fit", m_vf), ("val_select", m_vs), ("holdout", m_ho)):
        df_s = panel.loc[mask_s].reset_index(drop=True)
        ns = len(df_s)
        if ns == 0:
            for k in ("calibrated_net_return_bps", "cal_net_lo_95_bps", "cal_net_hi_95_bps", "cal_net_n_eff_group", "cal_extrap_distance", "cal_risk_adjusted_net_score"):
                net_splits[sk][k] = np.array([], dtype=float)
            net_splits[sk]["cal_extrap_flag"] = np.array([], dtype=bool)
            net_splits[sk]["cal_domain_support"] = np.array([], dtype=object)
            continue
        X_s, up_s, p_dir_s, _ = _design_X(df_s, net_splits[sk], probas_dict[sk], np.asarray(dis_dict[sk], dtype=float))
        sy_arr = df_s["canonical_symbol"].astype(str).to_numpy() if "canonical_symbol" in df_s.columns else np.full(ns, "GLOBAL")
        raw_s_arr = np.asarray(net_splits[sk]["expected_net_return_bps"], dtype=float)
        cal_net, lo_95, hi_95, ne_eff, dm_s, ex_f, dom_sup = _apply_cal(
            X_s, up_s, _macro_g(df_s), sy_arr, raw_s_arr
        )
        if fallback_applied:
            # Revert point estimate to bounded raw expectation and widen CI using CAL_EVAL error std
            cal_net = np.clip(raw_s_arr, out_lo, out_hi)
            se_fb = eff_resid_std * (ov_fac ** 0.5) / np.sqrt(np.maximum(2.0, ne_eff))
            se_fb = se_fb + eff_resid_std * 0.25 * np.maximum(0.0, dm_s - dm_q95)
            se_fb = np.maximum(2.5, se_fb)
            lo_95 = cal_net - 1.96 * se_fb
            hi_95 = cal_net + 1.96 * se_fb
        a_bps = np.asarray(net_splits[sk]["expected_adverse_move_bps"], dtype=float)
        net_splits[sk]["calibrated_net_return_bps"] = cal_net
        net_splits[sk]["cal_net_lo_95_bps"] = lo_95
        net_splits[sk]["cal_net_hi_95_bps"] = hi_95
        net_splits[sk]["cal_net_n_eff_group"] = ne_eff
        net_splits[sk]["cal_extrap_distance"] = dm_s
        net_splits[sk]["cal_extrap_flag"] = ex_f
        net_splits[sk]["cal_domain_support"] = dom_sup
        net_splits[sk]["cal_risk_adjusted_net_score"] = cal_net / np.maximum(2.0, a_bps * (1.0 - p_dir_s + 0.35))

    cal_meta: dict[str, Any] = {
        "fitted": True,
        "locked_holdout_used_for_fit": False,
        "fallback_applied": bool(fallback_applied),
        "cal_fit_rows": int(m_cf.sum()),
        "cal_eval_rows": int(m_ce.sum()),
        "cal_eval_n_eff": round(ce_n_eff, 1),
        "val_fit_rows": int(valid_vf.sum()),
        "independent_cal_eval_status": indep_status,
        "cal_fit_global_mean_net_bps": round(global_mean_cf, 2),
        "cal_fit_resid_std_bps": round(resid_std_cf, 2),
        "cal_output_bounds_bps": [round(out_lo, 2), round(out_hi, 2)],
        "mahalanobis_q95": round(dm_q95, 3),
        "mahalanobis_q98": round(dm_q98, 3),
        "winners_curse_q90_thr_bps": round(wc_q90, 2) if wc_q90 < 1e8 else None,
        "winners_curse_tail_offset_bps": round(wc_bias_offset, 2),
        "buy_offset_bps": round(dir_offsets[True], 2),
        "sell_offset_bps": round(dir_offsets[False], 2),
        "regime_offsets_bps": {k: round(v, 2) for k, v in reg_offsets.items()},
        "instrument_offsets_bps": {k: round(v, 2) for k, v in sym_offsets.items()},
        "horizon_overlap_factor": round(ov_fac, 1),
        "independent_cal_eval_metrics": {
            "raw_bias_bps": round(ce_raw_bias, 2),
            "cal_bias_bps": round(ce_cal_bias, 2),
            "raw_mae_bps": round(ce_raw_mae, 2),
            "cal_mae_bps": round(ce_cal_mae, 2),
            "raw_wc_topdec_gap_bps": round(ce_raw_wc_gap, 2) if ce_raw_wc_gap is not None else None,
            "cal_wc_topdec_gap_bps": round(ce_cal_wc_gap, 2) if ce_cal_wc_gap is not None else None,
            "extrapolated_rate_pct": round(float(ce_ex.mean() * 100.0), 2) if len(ce_ex) else 0.0,
        },
    }
    # Audit-only post-hoc LOCKED_HOLDOUT diagnostic (NEVER used for fitting/tuning!)
    df_ho = panel.loc[m_ho].reset_index(drop=True)
    ho_ns = net_splits["holdout"]
    if len(df_ho) > 0:
        g_ho_r = df_ho["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
        p_ho = probas_dict["holdout"]
        dn_ho = np.clip(p_ho[:, 2] + p_ho[:, 0], 1e-9, None)
        up_ho = (p_ho[:, 2] / dn_ho) >= 0.5
        y_ho_net = np.where(up_ho, g_ho_r, -g_ho_r) - np.asarray(ho_ns["dynamic_cost_bps"], dtype=float)
        raw_ho = np.asarray(ho_ns["expected_net_return_bps"], dtype=float)
        cal_ho = np.asarray(ho_ns["calibrated_net_return_bps"], dtype=float)
        wc_ho = raw_ho >= wc_q90
        ex_ho = np.asarray(ho_ns["cal_extrap_flag"], dtype=bool)
        cal_meta["holdout_comparison"] = {
            "realized_mean_net_bps": round(float(np.mean(y_ho_net)), 2),
            "raw_mean_expected_bps": round(float(np.mean(raw_ho)), 2),
            "cal_mean_expected_bps": round(float(np.mean(cal_ho)), 2),
            "raw_bias_bps": round(float(np.mean(raw_ho - y_ho_net)), 2),
            "cal_bias_bps": round(float(np.mean(cal_ho - y_ho_net)), 2),
            "raw_mae_bps": round(float(np.mean(np.abs(raw_ho - y_ho_net))), 2),
            "cal_mae_bps": round(float(np.mean(np.abs(cal_ho - y_ho_net))), 2),
            "raw_wc_topdec_gap_bps": round(float(np.mean(y_ho_net[wc_ho] - raw_ho[wc_ho])), 2) if wc_ho.any() else None,
            "cal_wc_topdec_gap_bps": round(float(np.mean(y_ho_net[wc_ho] - cal_ho[wc_ho])), 2) if wc_ho.any() else None,
            "extrapolated_rate_pct": round(float(ex_ho.mean() * 100.0), 2) if len(ex_ho) else 0.0,
            "buy_raw_bias_bps": round(float(np.mean(raw_ho[up_ho] - y_ho_net[up_ho])), 2) if up_ho.any() else None,
            "buy_cal_bias_bps": round(float(np.mean(cal_ho[up_ho] - y_ho_net[up_ho])), 2) if up_ho.any() else None,
            "sell_raw_bias_bps": round(float(np.mean(raw_ho[~up_ho] - y_ho_net[~up_ho])), 2) if (~up_ho).any() else None,
            "sell_cal_bias_bps": round(float(np.mean(cal_ho[~up_ho] - y_ho_net[~up_ho])), 2) if (~up_ho).any() else None,
        }
    return net_splits, cal_meta


def _load_eligible_realized_outcomes(ext_dir: Path) -> dict[str, Any]:
    """Validate & deduplicate persisted realized outcomes ledger for outcome-driven feedback (never fabricates labels)."""
    ledger_path = ext_dir / "realized_outcomes_ledger.jsonl"
    if not ledger_path.exists():
        return {"available": False, "total_rows": 0, "eligible_rows": 0, "duplicate_keys_skipped": 0, "unresolved_skipped": 0}
    seen: set[str] = set()
    total, eligible, dups, unres, bad_prov = 0, 0, 0, 0, 0
    for ln in ledger_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        total += 1
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        rk = str(rec.get("record_key", ""))
        if not rk or rk in seen:
            dups += 1
            continue
        seen.add(rk)
        prov = str(rec.get("provenance", "")).upper()
        if "SYNTH" in prov or "TEST_FIXTURE" in prov:
            bad_prov += 1
            continue
        ro = rec.get("realized_outcome") or {}
        pt = rec.get("prediction_time") or {}
        if not ro.get("resolved") or ro.get("actual_net_bps") is None or not pt.get("timestamp_utc"):
            unres += 1
            continue
        try:
            if not np.isfinite(float(ro["actual_net_bps"])):
                unres += 1
                continue
        except Exception:
            unres += 1
            continue
        eligible += 1
    return {
        "available": True,
        "total_rows": total,
        "eligible_rows": eligible,
        "duplicate_keys_skipped": dups,
        "unresolved_skipped": unres,
        "synthetic_rejected": bad_prov,
    }


def _load_feature_provenance_api() -> tuple[str, Any, Any] | tuple[str, None, None]:
    """Load Stage-35 feature-provenance contract helpers lazily with honest fallback."""
    try:
        from neural_intelligence.candidate_lifecycle import (
            FEATURE_PROVENANCE_CONTRACT_VERSION,
            build_feature_provenance_record,
            validate_feature_provenance_record,
        )
        return (
            str(FEATURE_PROVENANCE_CONTRACT_VERSION),
            build_feature_provenance_record,
            validate_feature_provenance_record,
        )
    except Exception:
        return "FEAT-PROV-v1.0", None, None


def _append_feature_vector_record(
    ext_dir: Path,
    prov_rec: dict[str, Any],
    feature_values: dict[str, Any] | list[float] | np.ndarray,
) -> dict[str, Any]:
    """Bounded, atomic-line, deduplicated companion store writer for versioned feature vectors."""
    store_path = ext_dir / "feature_vectors_store.jsonl"
    assert_isolated_storage_write(store_path)

    fv_id = str(prov_rec.get("feature_vector_id") or "").strip()
    fv_sha = str(prov_rec.get("feature_vector_sha256") or "").strip()
    if not fv_id or not fv_sha:
        raise ValueError("feature_provenance record missing feature_vector_id or feature_vector_sha256")

    _cver, _build_fn, validate_fn = _load_feature_provenance_api()
    if isinstance(feature_values, dict):
        vals_payload: dict[str, float] | list[float] = {str(k): float(v) for k, v in feature_values.items()}
    else:
        vals_payload = [float(x) for x in feature_values]

    if validate_fn is not None:
        v_chk = validate_fn(prov_rec, vector_values=vals_payload)
        if not bool(v_chk.get("ok", False)):
            raise ValueError(f"Feature provenance validation failed: {v_chk.get('reason')}")

    existing_ids: set[str] = set()
    if store_path.exists():
        rows, _ = _read_jsonl_bounded(store_path, max_lines=50000)
        for r in rows:
            existing_ids.add(str(r.get("feature_vector_id", "")))
    if fv_id in existing_ids:
        return {"written": False, "duplicate": True, "feature_vector_id": fv_id, "store_file": store_path.name}

    store_rec = {
        "feature_vector_id": fv_id,
        "feature_vector_sha256": fv_sha,
        "feature_contract_version": prov_rec.get("feature_contract_version", "FEAT-PROV-v1.0"),
        "feature_schema_version": prov_rec.get("feature_schema_version"),
        "unit_id": prov_rec.get("unit_id"),
        "symbol": prov_rec.get("symbol"),
        "timeframe": prov_rec.get("timeframe"),
        "horizon_minutes": prov_rec.get("horizon_minutes"),
        "feature_timestamp_utc": prov_rec.get("feature_timestamp_utc"),
        "observation_timestamp_utc": prov_rec.get("observation_timestamp_utc"),
        "provenance": prov_rec.get("provenance"),
        "feature_names": prov_rec.get("feature_names"),
        "feature_values": vals_payload,
        "stored_at_utc": datetime.now(UTC).isoformat(),
    }
    store_path.parent.mkdir(parents=True, exist_ok=True)
    with store_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(store_rec, sort_keys=True) + "\n")
    return {"written": True, "duplicate": False, "feature_vector_id": fv_id, "store_file": store_path.name}


def _append_realized_outcomes_ledger(
    *,
    ext_dir: Path,
    unit_id: str,
    policy_version: str,
    data_class: str,
    df_split: pd.DataFrame,
    probas: np.ndarray,
    net_split: dict[str, np.ndarray],
    dis_arr: np.ndarray,
    dis_p85: float,
    best_specialist: str | None,
    max_rows: int = 30,
    feature_provenance_by_idx: dict[int, dict[str, Any]] | None = None,
    feature_values_by_idx: dict[int, dict[str, Any] | list[float] | np.ndarray] | None = None,
) -> int:
    """Persist immutable prediction-time fields separated from resolved outcomes (deduplicated; never fabricates features or labels)."""
    if df_split.empty:
        return 0
    ledger_path = ext_dir / "realized_outcomes_ledger.jsonl"
    assert_isolated_storage_write(ledger_path)
    existing_keys: set[str] = set()
    if ledger_path.exists():
        try:
            for ln in ledger_path.read_text(encoding="utf-8").splitlines()[-2000:]:
                if not ln.strip():
                    continue
                rec = json.loads(ln)
                existing_keys.add(str(rec.get("record_key", "")))
        except Exception:
            pass

    contract_ver, _build_fn, validate_fn = _load_feature_provenance_api()
    reg_labels, reg_conf = _classify_10_state_causal_regimes(df_split, dis_arr, dis_p85)
    denom = np.clip(probas[:, 2] + probas[:, 0], 1e-9, None)
    p_up = probas[:, 2] / denom
    pred_up = p_up >= 0.5
    p_dir = np.maximum(p_up, 1.0 - p_up)
    gross_all = df_split["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    ts_all = pd.to_datetime(df_split["timestamp"], utc=True)

    # Take most recent evenly spaced resolved tail rows to keep ledger compact and deduplicated
    tail_idx = np.linspace(max(0, len(df_split) - 180), len(df_split) - 1, num=min(max_rows, len(df_split)), dtype=int)
    written = 0
    new_lines: list[str] = []
    for i in sorted(set(tail_idx.tolist())):
        sym = str(df_split.iloc[i]["canonical_symbol"]) if "canonical_symbol" in df_split.columns else "UNKNOWN"
        ts_dt = ts_all.iloc[i]
        ts_iso = ts_dt.isoformat()
        rk = f"{unit_id}|{sym}|{ts_iso}|{policy_version}"
        if rk in existing_keys:
            continue

        prov_in = (feature_provenance_by_idx or {}).get(int(i))
        vals_in = (feature_values_by_idx or {}).get(int(i))
        feat_meta: dict[str, Any] = {
            "feature_schema_version": None,
            "feature_contract_version": None,
            "feature_vector_id": None,
            "feature_vector_sha256": None,
            "feature_timestamp_utc": None,
            "feature_names": None,
            "timeframe": str(df_split.iloc[i]["timeframe"]) if "timeframe" in df_split.columns else None,
            "horizon_minutes": int(_UNIT_HORIZON_MINUTES.get(unit_id, 240)),
        }
        prov_link_obj: dict[str, Any] | None = None
        if isinstance(prov_in, dict):
            if validate_fn is not None:
                v_chk = validate_fn(prov_in, vector_values=vals_in)
                if not bool(v_chk.get("ok", False)):
                    # Fail closed on leakage, bad hash, or incompatible schema rather than appending tainted row
                    continue
            ft_s = prov_in.get("feature_timestamp_utc")
            if ft_s:
                try:
                    if pd.to_datetime(ft_s, utc=True) > ts_dt:
                        # Strict point-in-time invariant: feature timestamp cannot exceed observation timestamp
                        continue
                except Exception:
                    continue
            if vals_in is not None:
                _append_feature_vector_record(ext_dir, prov_in, vals_in)
            prov_link_obj = {
                **prov_in,
                "vector_store_ref": prov_in.get("vector_store_ref") or "feature_vectors_store.jsonl",
            }
            feat_meta = {
                "feature_schema_version": prov_in.get("feature_schema_version"),
                "feature_contract_version": prov_in.get("feature_contract_version", contract_ver),
                "feature_vector_id": prov_in.get("feature_vector_id"),
                "feature_vector_sha256": prov_in.get("feature_vector_sha256"),
                "feature_timestamp_utc": ft_s,
                "feature_names": prov_in.get("feature_names"),
                "timeframe": prov_in.get("timeframe") or feat_meta["timeframe"],
                "horizon_minutes": prov_in.get("horizon_minutes") or feat_meta["horizon_minutes"],
            }

        is_res = bool(np.isfinite(gross_all[i]))
        d_cost = float(net_split["dynamic_cost_bps"][i])
        g_real = float(gross_all[i]) if is_res else None
        net_real = (float(g_real if pred_up[i] else -g_real) - d_cost) if (is_res and g_real is not None) else None
        pred_time: dict[str, Any] = {
            "unit_id": unit_id,
            "policy_version": policy_version,
            "symbol": sym,
            "timestamp_utc": ts_iso,
            "signal": "BUY" if bool(pred_up[i]) else "SELL",
            "directional_probability": round(float(p_dir[i]), 4),
            "predicted_gross_bps": round(float(net_split["expected_gross_move_bps"][i]), 2),
            "predicted_dynamic_cost_bps": round(d_cost, 2),
            "predicted_raw_net_bps": round(float(net_split["expected_net_return_bps"][i]), 2),
            "predicted_cal_net_bps": round(float(net_split.get("calibrated_net_return_bps", net_split["expected_net_return_bps"])[i]), 2),
            "market_regime": str(reg_labels[i]),
            "regime_confidence": round(float(reg_conf[i]), 3),
            "best_specialist": best_specialist,
            **feat_meta,
        }
        entry: dict[str, Any] = {
            "record_key": rk,
            "data_class": data_class,
            "provenance": "EXTERNAL_PUBLIC_OHLCV_HISTORICAL",
            "feature_schema_version": feat_meta["feature_schema_version"],
            "feature_contract_version": feat_meta["feature_contract_version"],
            "feature_vector_id": feat_meta["feature_vector_id"],
            "feature_vector_sha256": feat_meta["feature_vector_sha256"],
            "feature_timestamp_utc": feat_meta["feature_timestamp_utc"],
            "prediction_time": pred_time,
            "realized_outcome": {
                "resolved": is_res,
                "actual_direction": ("UP" if g_real >= 0 else "DOWN") if (is_res and g_real is not None) else None,
                "actual_gross_bps": round(g_real, 2) if g_real is not None else None,
                "actual_net_bps": round(net_real, 2) if net_real is not None else None,
            },
        }
        if prov_link_obj is not None:
            entry["feature_provenance"] = prov_link_obj
            # Emit flat canonical alias fields on NEW V2-linked entries so prepare_eligible_neural_dataset() links cleanly
            entry["timestamp_utc"] = ts_iso
            entry["resolved"] = is_res
            entry["realized_return_bps_net"] = round(net_real, 2) if net_real is not None else None
            entry["realized_return_bps_gross"] = round(g_real, 2) if g_real is not None else None
            entry["true_class"] = (2 if g_real >= 0 else 0) if (is_res and g_real is not None) else None
        new_lines.append(json.dumps(entry))
        existing_keys.add(rk)
        written += 1

    if new_lines:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with ledger_path.open("a", encoding="utf-8") as fh:
            for ln in new_lines:
                fh.write(ln + "\n")
    return written


def _build_centralized_risk_governance_snapshot() -> dict[str, Any]:
    """Read-only connection to centralized JARVIS RiskLimits, paper_risk_state & safety flags (zero mutation)."""
    try:
        from risk.limits import RiskLimits

        rl = RiskLimits()
        limits_snap: dict[str, Any] = {
            "max_risk_per_trade_pct": float(rl.max_risk_per_trade_pct),
            "max_single_position_pct": float(rl.max_single_position_pct),
            "max_open_positions": int(rl.max_open_positions),
            "daily_drawdown_limit_pct": float(rl.daily_drawdown_limit_pct),
            "max_drawdown_limit_pct": float(rl.max_drawdown_limit_pct),
        }
        connected = True
    except Exception as exc:
        limits_snap = {"error": f"{type(exc).__name__}: {exc}"}
        connected = False

    # Strictly read-only inspection of live paper risk state (respects isolated storage overrides).
    paper_obs: dict[str, Any] = {"available": False}
    portfolio_risk_ok = True
    halted_currencies: list[str] = []
    try:
        from core.storage_paths import resolve_paper_file

        rs_path = resolve_paper_file("paper_risk_state.json")
        if rs_path.exists():
            rs_raw = json.loads(rs_path.read_text(encoding="utf-8"))
            if isinstance(rs_raw, dict):
                halted_map = rs_raw.get("halted_currencies") or {}
                halted_currencies = sorted(str(k) for k, v in halted_map.items() if bool(v))
                is_exceeded = bool(rs_raw.get("is_portfolio_risk_exceeded", False))
                portfolio_risk_ok = (not is_exceeded) and (len(halted_currencies) == 0)
                paper_obs = {
                    "available": True,
                    "updated_at": rs_raw.get("updated_at"),
                    "is_portfolio_risk_exceeded": is_exceeded,
                    "halted_currencies": halted_currencies,
                    "status_by_currency": dict(rs_raw.get("status_by_currency") or {}),
                }
    except Exception as exc:
        paper_obs = {"available": False, "error": f"{type(exc).__name__}"}

    live_on = bool(getattr(settings, "ENABLE_LIVE_TRADING", False))
    auto_paper_on = bool(getattr(settings, "ENABLE_AUTONOMOUS_PAPER_TRADING", False))
    auto_promo_on = bool(getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False))
    risk_tok_on = bool(getattr(settings, "ENFORCE_RISK_TOKENS", True))
    bridge_on = bool(getattr(settings, "ENABLE_LOCAL_BRIDGE", False))
    neural_sh_on = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))

    checks = {
        "risk_limits_loaded": connected,
        "risk_tokens_enforced": risk_tok_on,
        "live_trading_disabled": not live_on,
        "autonomous_paper_disabled": not auto_paper_on,
        "auto_promotion_disabled": not auto_promo_on,
        "portfolio_risk_within_limit": portfolio_risk_ok,
        "no_halted_currencies": len(halted_currencies) == 0,
    }
    if not connected:
        gate_status = "BLOCKED_RISK_ENGINE_UNAVAILABLE"
        gate_reason = "CENTRALIZED_RISK_LIMITS_UNAVAILABLE"
    elif not (checks["risk_tokens_enforced"] and checks["live_trading_disabled"] and checks["autonomous_paper_disabled"] and checks["auto_promotion_disabled"]):
        gate_status = "BLOCKED_SAFETY_FLAG"
        gate_reason = "SAFETY_POLICY_VIOLATION_DETECTED"
    elif not portfolio_risk_ok:
        gate_status = "BLOCKED_RISK_LIMIT"
        gate_reason = f"PAPER_RISK_HALTED({','.join(halted_currencies) or 'PORTFOLIO_EXCEEDED'})"
    else:
        gate_status = "PASS_RESEARCH_ONLY"
        gate_reason = "RESEARCH_ONLY_EXECUTION_DISABLED_RISK_GOVERNED"

    return {
        "risk_engine_connected": connected,
        "risk_gate_status": gate_status,
        "risk_gate_checks": checks,
        "limits_readonly": limits_snap,
        "paper_risk_state_observed": paper_obs,
        "live_trading_enabled": live_on,
        "autonomous_paper_enabled": auto_paper_on,
        "auto_promotion_enabled": auto_promo_on,
        "risk_tokens_enforced": risk_tok_on,
        "local_bridge_enabled": bridge_on,
        "neural_shadow_enabled": neural_sh_on,
        "paper_execution_approved": False,
        "external_research_execution_permitted": False,
        "risk_gate_reason": gate_reason,
    }


def _build_unified_decision_governance(
    unit_rec: dict[str, Any],
    pillar_blk: dict[str, Any] | None = None,
    risk_snap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single authoritative Stage-29 decision waterfall uniting prediction, calibration,
    extrapolation safety, directional integrity, three learning pillars & centralized risk governance."""
    opp = unit_rec.get("opportunity_intelligence_holdout") or {}
    lex = opp.get("latest_decision_explanation") or {}
    rcm = unit_rec.get("realized_net_calibration_meta") or {}
    di = opp.get("directional_integrity") or {}
    eg = (unit_rec.get("threshold_policy") or {}).get("economic_gate") or {}
    r_gov = risk_snap or _build_centralized_risk_governance_snapshot()
    p_blk = pillar_blk or {}

    unsup = p_blk.get("unsupervised") or {}
    rl_a = p_blk.get("rl_advisory") or {}
    unsup_status = str(unsup.get("status", "UNAVAILABLE"))
    rl_status = str(rl_a.get("status", "UNAVAILABLE"))
    unsup_alpha_wt = 1.0 if unsup_status == "UTILITY_VERIFIED" else 0.0
    novelty_val = int(((unsup.get("emerging_unknown_counts") or {}).get("combined_unknown_val", 0)) or 0)

    extrap = bool(lex.get("extrapolation_warning", False))
    dom_sup = str(lex.get("tail_domain_support", "UNKNOWN"))
    opp_cls = str(lex.get("opportunity_class", "E_INVALID_OR_UNAVAILABLE"))
    dir_ok = bool(di.get("integrity_ok", False))
    collapsed_regs = list(di.get("collapsed_regimes") or [])
    latest_reg = str(lex.get("market_regime", "UNKNOWN"))
    active_collapsed = bool(lex.get("active_collapsed_regime", latest_reg in set(collapsed_regs)))
    dir_status = str(di.get("status", "UNKNOWN"))
    cal_eval_st = str(rcm.get("independent_cal_eval_status", "INSUFFICIENT_EVIDENCE"))
    fb_app = bool(rcm.get("fallback_applied", False))
    cal_net = float(lex.get("expected_net_move_bps", 0.0) or 0.0)
    ci_l = lex.get("cal_net_ci_95_bps") or [0.0, 0.0]
    cal_lo = float(ci_l[0]) if len(ci_l) >= 1 else -99.0
    n_eff_g = float(lex.get("cal_n_eff_group", 0.0) or 0.0)
    hz_suit = str(lex.get("horizon_suitability", "COST_DOMINATED_HORIZON"))
    risk_status = str(r_gov.get("risk_gate_status", "BLOCKED_RISK_ENGINE_UNAVAILABLE"))

    # Strict unified waterfall — eliminates Sel=True vs EXTRAPOLATED_OOD / COLLAPSE_RISK / RISK_HALT split-brain!
    if opp_cls == "E_INVALID_OR_UNAVAILABLE":
        decision, reason = "ABSTAIN_DATA_INVALID", "INVALID_COST_OR_ROLLOVER_DATA"
    elif extrap or dom_sup == "EXTRAPOLATED_OOD":
        decision, reason = "ABSTAIN_EXTRAPOLATION", f"EXTRAPOLATED_OOD(dM={lex.get('mahalanobis_distance')})"
    elif (not dir_ok) or active_collapsed:
        if active_collapsed and dir_ok:
            reason = f"ACTIVE_COLLAPSED_REGIME({latest_reg})"
        else:
            reason = f"DIRECTIONAL_INTEGRITY_{dir_status}(skew={di.get('skew_ratio')})"
        decision = "ABSTAIN_DIRECTIONAL_COLLAPSE"
    elif cal_eval_st == "INSUFFICIENT_EVIDENCE":
        decision, reason = "ABSTAIN_UNCERTAIN", "CALIBRATION_EVAL_INSUFFICIENT_EVIDENCE"
    elif opp_cls == "D_UNCERTAIN_EXPECTED_RETURN":
        decision, reason = "ABSTAIN_UNCERTAIN", str(lex.get("economic_rejection_reason", "UNCERTAIN_OR_DISAGREEMENT"))
    elif opp_cls == "C_POS_INSUFFICIENT_EVIDENCE":
        decision, reason = "ABSTAIN_UNCERTAIN", f"INSUFFICIENT_EVIDENCE_OR_CI(cal={cal_net:+.2f},lo={cal_lo:+.2f},n_eff={n_eff_g:.1f})"
    elif hz_suit != "TRADABLE_GROSS_RANGE":
        decision, reason = "ABSTAIN_ECONOMIC_NEGATIVE", "COST_DOMINATED_HORIZON"
    elif cal_net <= 0.0 or cal_lo <= 0.0 or n_eff_g < 30.0 or dom_sup != "SUPPORTED":
        decision, reason = "ABSTAIN_ECONOMIC_NEGATIVE", f"CAL_NET_OR_CI_NOT_POSITIVE(cal={cal_net:+.2f},lo={cal_lo:+.2f},n_eff={n_eff_g:.1f})"
    elif risk_status != "PASS_RESEARCH_ONLY":
        decision, reason = "BLOCKED_RISK_GOVERNANCE", str(r_gov.get("risk_gate_reason", risk_status))
    else:
        decision, reason = "ALLOW_RESEARCH_CANDIDATE", "ALL_GATES_PASSED_RESEARCH_ONLY"

    if decision.startswith("ABSTAIN") or decision.startswith("BLOCKED"):
        pillar_align = "ALIGNED_CONSERVATIVE_ABSTAIN" if (unsup_alpha_wt == 0.0 and not rl_a.get("rl_improved_over_baseline", False)) else "ADVISORY_DIVERGENCE"
    else:
        pillar_align = "RESEARCH_CANDIDATE_WITH_ADVISORIES"

    sel_bool = bool(lex.get("selected", False))
    consistent_sel = (not sel_bool) if (extrap or active_collapsed or (not dir_ok)) else (sel_bool == (decision == "ALLOW_RESEARCH_CANDIDATE"))

    return {
        "governance_version": "STAGE29-UNIFIED-v1.1",
        "observation_timestamp": lex.get("timestamp"),
        "unified_decision": decision,
        "unified_reason": reason,
        "execution_permitted": False,
        "paper_execution_approved": False,
        "consistent_with_selection": consistent_sel,
        "extrapolation_blocked_ho": int(eg.get("extrapolation_blocked_ho", 0) or 0),
        "calibration_fallback_applied": fb_app,
        "independent_cal_eval_status": cal_eval_st,
        "directional_integrity_status": dir_status,
        "regime_collapse_warning": bool(dir_status == "REGIME_COLLAPSE_WARNING" or len(collapsed_regs) > 0),
        "active_collapsed_regime": active_collapsed,
        "collapsed_regimes": collapsed_regs,
        "risk_gate_status": risk_status,
        "risk_governance_gate": r_gov,
        "pillar_integration_summary": {
            "supervised": {
                "signal": lex.get("signal"),
                "p_dir": lex.get("directional_probability"),
                "market_regime": latest_reg,
                "cal_net_bps": cal_net,
                "cal_ci_95_bps": ci_l,
                "n_eff_experts": unit_rec.get("effective_expert_count"),
            },
            "unsupervised": {
                "status": unsup_status,
                "alpha_weight": unsup_alpha_wt,
                "vs_causal_regime": unsup.get("vs_causal_regime_status"),
                "structural_drift": bool(unsup.get("structural_change_detected", False)),
                "novelty_unknown_val": novelty_val,
            },
            "reinforcement_learning": {
                "status": rl_status,
                "advisory_only": True,
                "eval_coverage_pct": rl_a.get("eval_coverage_pct"),
                "eval_net_expectancy_bps": rl_a.get("eval_net_expectancy_bps"),
                "participation_gate_passed": bool(rl_a.get("participation_gate_passed", False)),
            },
            "pillar_agreement_status": pillar_align,
        },
    }


def _append_unified_decisions_ledger(
    ext_dir: Path,
    cycle_num: int,
    units_out: dict[str, Any],
) -> dict[str, Any]:
    """Append deduplicated immutable Stage-29 governance decisions for longitudinal outcome linkage."""
    ledger_path = ext_dir / "unified_decisions_ledger.jsonl"
    assert_isolated_storage_write(ledger_path)
    seen: set[str] = set()
    existing_total = 0
    existing_abstain = 0
    existing_allow = 0
    last_ts: str | None = None
    if ledger_path.exists():
        for ln in ledger_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            existing_total += 1
            seen.add(str(rec.get("decision_key", "")))
            dec_s = str(rec.get("unified_decision", ""))
            if dec_s == "ALLOW_RESEARCH_CANDIDATE":
                existing_allow += 1
            else:
                existing_abstain += 1
            if rec.get("recorded_at_utc"):
                last_ts = str(rec["recorded_at_utc"])

    now_iso = datetime.now(UTC).isoformat()
    new_lines: list[str] = []
    appended = 0
    for uid, u in sorted(units_out.items()):
        if not isinstance(u, dict):
            continue
        ug = u.get("unified_decision_governance")
        if not isinstance(ug, dict):
            continue
        obs_ts = str(ug.get("observation_timestamp") or "NA")
        dkey = f"C{int(cycle_num)}|{uid}|{obs_ts}"
        if dkey in seen:
            continue
        seen.add(dkey)
        dec_s = str(ug.get("unified_decision", ""))
        fp_src = u.get("feature_provenance") if isinstance(u.get("feature_provenance"), dict) else {}
        f_schema = fp_src.get("feature_schema_version") or u.get("feature_schema_version")
        f_contract = fp_src.get("feature_contract_version") or u.get("feature_contract_version")
        f_vec_id = fp_src.get("feature_vector_id") or u.get("feature_vector_id")
        f_vec_sha = fp_src.get("feature_vector_sha256") or u.get("feature_vector_sha256")
        f_ts_utc = fp_src.get("feature_timestamp_utc") or u.get("feature_timestamp_utc")
        # Strict point-in-time check when feature timestamp is supplied
        if f_ts_utc and ug.get("observation_timestamp"):
            try:
                if pd.to_datetime(f_ts_utc, utc=True) > pd.to_datetime(ug.get("observation_timestamp"), utc=True):
                    continue
            except Exception:
                continue
        entry = {
            "decision_key": dkey,
            "governance_version": ug.get("governance_version"),
            "cycle_count": int(cycle_num),
            "unit_id": uid,
            "data_class": u.get("data_class"),
            "observation_timestamp": ug.get("observation_timestamp"),
            "recorded_at_utc": now_iso,
            "unified_decision": dec_s,
            "unified_reason": ug.get("unified_reason"),
            "risk_gate_status": ug.get("risk_gate_status"),
            "execution_permitted": False,
            "calibration_fallback_applied": bool(ug.get("calibration_fallback_applied", False)),
            "independent_cal_eval_status": ug.get("independent_cal_eval_status"),
            "directional_integrity_status": ug.get("directional_integrity_status"),
            "active_collapsed_regime": bool(ug.get("active_collapsed_regime", False)),
            "extrapolation_blocked_ho": int(ug.get("extrapolation_blocked_ho", 0) or 0),
            "pillar_agreement_status": (ug.get("pillar_integration_summary") or {}).get("pillar_agreement_status"),
            "feature_schema_version": f_schema,
            "feature_contract_version": f_contract,
            "feature_vector_id": f_vec_id,
            "feature_vector_sha256": f_vec_sha,
            "feature_timestamp_utc": f_ts_utc,
        }
        new_lines.append(json.dumps(entry, sort_keys=True))
        appended += 1
        existing_total += 1
        if dec_s == "ALLOW_RESEARCH_CANDIDATE":
            existing_allow += 1
        else:
            existing_abstain += 1
        last_ts = now_iso

    if new_lines:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with ledger_path.open("a", encoding="utf-8") as fh:
            for ln in new_lines:
                fh.write(ln + "\n")

    return {
        "available": True,
        "total_records": existing_total,
        "appended_this_cycle": appended,
        "abstain_or_blocked_count": existing_abstain,
        "allow_research_count": existing_allow,
        "last_decision_ts_utc": last_ts,
        "ledger_file": ledger_path.name,
    }


def _summarize_unified_governance(
    units_out: dict[str, Any],
    risk_snap: dict[str, Any],
    decision_ledger_summary: dict[str, Any],
) -> dict[str, Any]:
    """Aggregate Stage-29 unified governance state across evaluated units for orchestration & UI."""
    decision_counts: dict[str, int] = {}
    fallback_units: list[str] = []
    regime_warnings: list[str] = []
    active_collapsed_units: list[str] = []
    extrap_blocked_total = 0
    consistent_all = True
    evaluated_n = 0
    for uid, u in sorted(units_out.items()):
        if not isinstance(u, dict):
            continue
        ug = u.get("unified_decision_governance")
        if not isinstance(ug, dict):
            continue
        evaluated_n += 1
        dec_s = str(ug.get("unified_decision", "UNKNOWN"))
        decision_counts[dec_s] = decision_counts.get(dec_s, 0) + 1
        extrap_blocked_total += int(ug.get("extrapolation_blocked_ho", 0) or 0)
        if ug.get("calibration_fallback_applied"):
            fallback_units.append(uid)
        if ug.get("regime_collapse_warning"):
            regime_warnings.append(uid)
        if ug.get("active_collapsed_regime"):
            active_collapsed_units.append(uid)
        if not bool(ug.get("consistent_with_selection", True)):
            consistent_all = False

    return {
        "governance_version": "STAGE29-UNIFIED-v1.1",
        "units_governed": evaluated_n,
        "decision_counts": decision_counts,
        "risk_gate_status": risk_snap.get("risk_gate_status"),
        "risk_gate_reason": risk_snap.get("risk_gate_reason"),
        "execution_permitted": False,
        "paper_execution_approved": False,
        "all_consistent_with_selection": consistent_all,
        "extrapolation_blocked_ho_total": extrap_blocked_total,
        "calibration_fallback_units": fallback_units,
        "regime_collapse_warning_units": regime_warnings,
        "active_collapsed_regime_units": active_collapsed_units,
        "decision_ledger_summary": decision_ledger_summary,
    }


_UNIT_HORIZON_MINUTES: dict[str, int] = {
    "CRYPTO_15M_H4_1H": 60,
    "CRYPTO_1H_H4_4H": 240,
    "CRYPTO_4H_H3_12H": 720,
    "CRYPTO_1D_H3_3D": 4320,
    "FOREX_1H_H4_4H": 240,
    "FOREX_4H_H3_12H": 720,
    "FOREX_1D_H3_3D": 4320,
}


def _read_jsonl_bounded(path: Path, max_lines: int = 50000) -> tuple[list[dict[str, Any]], int]:
    """Bounded, partial-write-safe JSONL reader returning (parsed_records, malformed_count)."""
    if not path.exists():
        return [], 0
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    out: list[dict[str, Any]] = []
    bad = 0
    for ln in lines:
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                out.append(obj)
            else:
                bad += 1
        except Exception:
            bad += 1
    return out, bad


def evaluate_decision_to_outcome_intelligence(
    *,
    intelligence_root: Path | str | None = None,
    as_of_utc: str | None = None,
    persist: bool = True,
    max_ledger_lines: int = 50000,
) -> dict[str, Any]:
    """Stage-30 decision-to-outcome linker, hypothetical abstention/counterfactual evaluator & 3-pillar feedback.

    Strictly preserves append-only history, never fabricates missing outcomes, never treats
    abstentions as executed trades, and never auto-retrains, auto-promotes, or enables execution.
    """
    ext_dir = _ext_research_dir(intelligence_root)
    dec_path = ext_dir / "unified_decisions_ledger.jsonl"
    out_path = ext_dir / "realized_outcomes_ledger.jsonl"
    link_path = ext_dir / "decision_outcome_links.jsonl"
    summary_path = ext_dir / "outcome_intelligence_summary.json"
    state_path = ext_dir / "external_research_state.json"

    now_dt = pd.to_datetime(as_of_utc, utc=True).to_pydatetime() if as_of_utc else datetime.now(UTC)

    dec_rows, dec_bad = _read_jsonl_bounded(dec_path, max_lines=max_ledger_lines)
    out_rows, out_bad = _read_jsonl_bounded(out_path, max_lines=max_ledger_lines)

    # Deduplicate & provenance-filter realized outcomes strictly (never fabricate/mix synthetic rows).
    seen_out: set[str] = set()
    out_dups = 0
    out_synth = 0
    out_unres = 0
    eligible_outcomes: list[dict[str, Any]] = []
    # Index strictly by exact (unit_id, timestamp_utc) so there is zero look-ahead across bars.
    by_unit_ts: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rec in out_rows:
        rk = str(rec.get("record_key", ""))
        if not rk or rk in seen_out:
            out_dups += 1
            continue
        seen_out.add(rk)
        prov = str(rec.get("provenance", "")).upper()
        if "SYNTH" in prov or "TEST_FIXTURE" in prov:
            out_synth += 1
            continue
        pt = rec.get("prediction_time") or {}
        ro = rec.get("realized_outcome") or {}
        ts_s = str(pt.get("timestamp_utc") or "")
        uid_s = str(pt.get("unit_id") or "")
        if not ro.get("resolved") or ro.get("actual_net_bps") is None or not ts_s or not uid_s:
            out_unres += 1
            continue
        try:
            net_v = float(ro["actual_net_bps"])
            if not np.isfinite(net_v):
                out_unres += 1
                continue
        except Exception:
            out_unres += 1
            continue
        eligible_outcomes.append(rec)
        # Keep unique latest policy entry per (unit_id, symbol, timestamp_utc) for unbiased aggregation.
        by_unit_ts.setdefault((uid_s, ts_s), []).append(rec)

    # Collapse duplicate policy versions on the same (unit_id, symbol, timestamp_utc) keeping the last record.
    def _unique_sym_outcomes(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        dedup_sym: dict[str, dict[str, Any]] = {}
        for r in recs:
            sym = str((r.get("prediction_time") or {}).get("symbol", "UNKNOWN"))
            dedup_sym[sym] = r
        return list(dedup_sym.values())

    # Deduplicate decisions strictly on decision_key.
    seen_dec: set[str] = set()
    dec_dups = 0
    unique_decs: list[dict[str, Any]] = []
    for d in dec_rows:
        dk = str(d.get("decision_key", ""))
        if not dk or dk in seen_dec:
            dec_dups += 1
            continue
        seen_dec.add(dk)
        unique_decs.append(d)

    # Link governed decisions -> resolved subsequent observations (strict horizon elapsed check).
    existing_links: set[str] = set()
    if link_path.exists():
        prev_links, _ = _read_jsonl_bounded(link_path, max_lines=max_ledger_lines)
        for pl in prev_links:
            existing_links.add(str(pl.get("link_key", "")))

    status_counts: dict[str, int] = {"RESOLVED": 0, "PENDING_HORIZON": 0, "UNRESOLVED_MISSING_OUTCOME": 0}
    cf_counts: dict[str, int] = {"SAVED_LOSS": 0, "MISSED_OPPORTUNITY": 0, "NEUTRAL_ABSTENTION": 0}
    saved_loss_bps_total = 0.0
    missed_regret_bps_total = 0.0
    new_link_lines: list[str] = []
    linked_preview: list[dict[str, Any]] = []

    for d in unique_decs:
        dk = str(d.get("decision_key", ""))
        uid = str(d.get("unit_id", ""))
        obs_ts_s = str(d.get("observation_timestamp") or "")
        hz_min = int(_UNIT_HORIZON_MINUTES.get(uid, 240))
        dec_label = str(d.get("unified_decision", "UNKNOWN"))
        role = "RESEARCH_CANDIDATE" if dec_label == "ALLOW_RESEARCH_CANDIDATE" else "ABSTENTION"

        horizon_elapsed = False
        try:
            obs_dt = pd.to_datetime(obs_ts_s, utc=True).to_pydatetime()
            horizon_elapsed = (now_dt - obs_dt).total_seconds() >= (hz_min * 60.0)
        except Exception:
            horizon_elapsed = False

        matched_raw = _unique_sym_outcomes(by_unit_ts.get((uid, obs_ts_s), []))
        f_schema_lnk = d.get("feature_schema_version")
        f_contract_lnk = d.get("feature_contract_version")
        f_vec_id_lnk = d.get("feature_vector_id")
        f_vec_sha_lnk = d.get("feature_vector_sha256")
        f_ts_lnk = d.get("feature_timestamp_utc")
        if not f_vec_id_lnk and matched_raw:
            m0 = matched_raw[0]
            mp = m0.get("prediction_time") or {}
            f_schema_lnk = f_schema_lnk or m0.get("feature_schema_version") or mp.get("feature_schema_version")
            f_contract_lnk = f_contract_lnk or m0.get("feature_contract_version") or mp.get("feature_contract_version")
            f_vec_id_lnk = m0.get("feature_vector_id") or mp.get("feature_vector_id")
            f_vec_sha_lnk = f_vec_sha_lnk or m0.get("feature_vector_sha256") or mp.get("feature_vector_sha256")
            f_ts_lnk = f_ts_lnk or m0.get("feature_timestamp_utc") or mp.get("feature_timestamp_utc")
        pit_violation = False
        if f_ts_lnk and obs_ts_s:
            try:
                if pd.to_datetime(f_ts_lnk, utc=True) > pd.to_datetime(obs_ts_s, utc=True):
                    pit_violation = True
            except Exception:
                pit_violation = True

        if pit_violation:
            link_status = "UNRESOLVED_MISSING_OUTCOME"
            cf_label = None
            mean_net = None
            mean_pred_cal = None
            sym_list = []
            f_vec_id_lnk = None
            f_vec_sha_lnk = None
        elif not horizon_elapsed:
            link_status = "PENDING_HORIZON"
            cf_label = None
            mean_net = None
            mean_pred_cal = None
            sym_list: list[str] = []
        elif not matched_raw:
            link_status = "UNRESOLVED_MISSING_OUTCOME"
            cf_label = None
            mean_net = None
            mean_pred_cal = None
            sym_list = []
        else:
            link_status = "RESOLVED"
            nets = [float((r.get("realized_outcome") or {})["actual_net_bps"]) for r in matched_raw]
            preds = [float((r.get("prediction_time") or {}).get("predicted_cal_net_bps", 0.0)) for r in matched_raw]
            mean_net = round(float(np.mean(nets)), 2)
            mean_pred_cal = round(float(np.mean(preds)), 2)
            sym_list = sorted(str((r.get("prediction_time") or {}).get("symbol", "UNKNOWN")) for r in matched_raw)
            if role == "ABSTENTION":
                if mean_net < 0.0:
                    cf_label = "SAVED_LOSS"
                    cf_counts["SAVED_LOSS"] += 1
                    saved_loss_bps_total += abs(mean_net)
                elif mean_net > 0.0:
                    cf_label = "MISSED_OPPORTUNITY"
                    cf_counts["MISSED_OPPORTUNITY"] += 1
                    missed_regret_bps_total += mean_net
                else:
                    cf_label = "NEUTRAL_ABSTENTION"
                    cf_counts["NEUTRAL_ABSTENTION"] += 1
            else:
                cf_label = "RESEARCH_CANDIDATE_RESOLVED"

        status_counts[link_status] = status_counts.get(link_status, 0) + 1
        link_rec = {
            "link_key": f"{dk}|{link_status}|{len(sym_list)}",
            "decision_key": dk,
            "unit_id": uid,
            "data_class": d.get("data_class"),
            "observation_timestamp": obs_ts_s,
            "horizon_minutes": hz_min,
            "unified_decision": dec_label,
            "unified_reason": d.get("unified_reason"),
            "decision_role": role,
            "execution_permitted": False,
            "executed_trade": False,
            "link_status": link_status,
            "matched_symbol_count": len(sym_list),
            "matched_symbols": sym_list,
            "counterfactual_is_hypothetical": True,
            "counterfactual_label": cf_label,
            "hypothetical_mean_actual_net_bps": mean_net,
            "hypothetical_mean_pred_cal_bps": mean_pred_cal,
            "feature_schema_version": f_schema_lnk,
            "feature_contract_version": f_contract_lnk,
            "feature_vector_id": f_vec_id_lnk,
            "feature_vector_sha256": f_vec_sha_lnk,
            "feature_timestamp_utc": f_ts_lnk,
            "linked_at_utc": now_dt.isoformat(),
        }
        linked_preview.append(link_rec)
        if link_rec["link_key"] not in existing_links:
            existing_links.add(link_rec["link_key"])
            new_link_lines.append(json.dumps(link_rec, sort_keys=True))

    if persist and new_link_lines:
        assert_isolated_storage_write(link_path)
        link_path.parent.mkdir(parents=True, exist_ok=True)
        with link_path.open("a", encoding="utf-8") as fh:
            for ln in new_link_lines:
                fh.write(ln + "\n")

    # Longitudinal prediction, calibration, regime & unit evaluation over deduplicated eligible outcomes.
    by_unit: dict[str, list[dict[str, Any]]] = {}
    by_regime: dict[str, list[dict[str, Any]]] = {}
    by_symbol: dict[str, list[dict[str, Any]]] = {}
    # Deduplicate (unit_id, symbol, timestamp_utc) across policy versions keeping latest record.
    unique_obs_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in eligible_outcomes:
        pt = r.get("prediction_time") or {}
        k = (str(pt.get("unit_id")), str(pt.get("symbol")), str(pt.get("timestamp_utc")))
        unique_obs_map[k] = r
    unique_obs = list(unique_obs_map.values())

    all_acc: list[float] = []
    all_raw_err: list[float] = []
    all_cal_err: list[float] = []
    all_net: list[float] = []
    for r in unique_obs:
        pt = r.get("prediction_time") or {}
        ro = r.get("realized_outcome") or {}
        uid = str(pt.get("unit_id", "UNKNOWN"))
        reg = str(pt.get("market_regime", "UNKNOWN"))
        sym = str(pt.get("symbol", "UNKNOWN"))
        by_unit.setdefault(uid, []).append(r)
        by_regime.setdefault(reg, []).append(r)
        by_symbol.setdefault(sym, []).append(r)
        sig_up = str(pt.get("signal", "")) == "BUY"
        act_up = str(ro.get("actual_direction", "")) == "UP"
        net_v = float(ro["actual_net_bps"])
        raw_p = float(pt.get("predicted_raw_net_bps", 0.0))
        cal_p = float(pt.get("predicted_cal_net_bps", 0.0))
        all_acc.append(1.0 if sig_up == act_up else 0.0)
        all_raw_err.append(raw_p - net_v)
        all_cal_err.append(cal_p - net_v)
        all_net.append(net_v)

    def _agg_bucket(rows: list[dict[str, Any]]) -> dict[str, Any]:
        accs, nets, cerrs = [], [], []
        for r in rows:
            pt = r.get("prediction_time") or {}
            ro = r.get("realized_outcome") or {}
            nets.append(float(ro["actual_net_bps"]))
            cerrs.append(float(pt.get("predicted_cal_net_bps", 0.0)) - float(ro["actual_net_bps"]))
            accs.append(1.0 if (str(pt.get("signal", "")) == "BUY") == (str(ro.get("actual_direction", "")) == "UP") else 0.0)
        return {
            "resolved_count": len(rows),
            "accuracy_pct": round(float(np.mean(accs) * 100.0), 2) if accs else None,
            "mean_actual_net_bps": round(float(np.mean(nets)), 2) if nets else None,
            "cal_bias_bps": round(float(np.mean(cerrs)), 2) if cerrs else None,
        }

    unit_eval = {k: _agg_bucket(v) for k, v in sorted(by_unit.items())}
    regime_eval = {k: _agg_bucket(v) for k, v in sorted(by_regime.items())}
    symbol_eval = {k: _agg_bucket(v) for k, v in sorted(by_symbol.items())}

    # Read collector freshness/gaps & existing state for honest data-quality and 3-pillar feedback.
    from intelligence.data_sources import get_microstructure_availability_summary

    try:
        micro = get_microstructure_availability_summary(intelligence_root=intelligence_root)
    except Exception:
        micro = {"freshness_state": "UNAVAILABLE", "accumulation": {}}
    acc_meta = micro.get("accumulation") or {}

    cur_state: dict[str, Any] = {}
    if state_path.exists():
        try:
            cur_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            cur_state = {}
    ug_sum = cur_state.get("unified_governance_summary") or {}
    pillars = cur_state.get("pillars") or {}

    total_abst_resolved = cf_counts["SAVED_LOSS"] + cf_counts["MISSED_OPPORTUNITY"] + cf_counts["NEUTRAL_ABSTENTION"]
    abst_precision = round(cf_counts["SAVED_LOSS"] / float(total_abst_resolved) * 100.0, 1) if total_abst_resolved > 0 else None

    three_pillar_fb = {
        "supervised": {
            "eligible_resolved_rows": len(unique_obs),
            "raw_ledger_eligible_rows": len(eligible_outcomes),
            "chronological_integrity_ok": True,
            "calibration_bias_bps": round(float(np.mean(all_cal_err)), 2) if all_cal_err else None,
            "ready_for_research_dataset": len(unique_obs) >= 30,
            "auto_retrain_enabled": False,
            "auto_promotion_enabled": False,
        },
        "unsupervised": {
            "observed_regimes_count": len(regime_eval),
            "observed_regimes": sorted(regime_eval.keys()),
            "regime_collapse_warning_units": list(ug_sum.get("regime_collapse_warning_units") or []),
            "active_collapsed_regime_units": list(ug_sum.get("active_collapsed_regime_units") or []),
            "novelty_unknown_counts": {
                cls: int((((pillars.get(cls) or {}).get("unsupervised") or {}).get("emerging_unknown_counts") or {}).get("combined_unknown_val", 0) or 0)
                for cls in ("EXTERNAL_CRYPTO", "EXTERNAL_FOREX")
            },
            "cluster_alpha_weight": 0.0,
            "clusters_treated_as_profitable": False,
        },
        "reinforcement_learning": {
            "advisory_only": True,
            "execution_authority": False,
            "risk_control_authority": False,
            "model_promotion_authority": False,
            "counterfactual_is_hypothetical": True,
            "abstention_saved_loss_bps_total": round(saved_loss_bps_total, 2),
            "abstention_missed_regret_bps_total": round(missed_regret_bps_total, 2),
            "net_hypothetical_abstention_value_bps": round(saved_loss_bps_total - missed_regret_bps_total, 2),
            "rl_advisory_status_by_track": {
                cls: str(((pillars.get(cls) or {}).get("rl_advisory") or {}).get("status", "UNAVAILABLE"))
                for cls in ("EXTERNAL_CRYPTO", "EXTERNAL_FOREX")
            },
        },
    }

    summary: dict[str, Any] = {
        "outcome_intelligence_version": "STAGE30-OUTCOME-v1.0",
        "evaluated_at_utc": now_dt.isoformat(),
        "counterfactual_is_hypothetical": True,
        "mixed_with_execution_pnl": False,
        "execution_permitted": False,
        "decisions_total": len(unique_decs),
        "link_status_counts": status_counts,
        "new_links_appended": len(new_link_lines) if persist else 0,
        "abstention_evaluation": {
            "resolved_abstentions": total_abst_resolved,
            "saved_loss_count": cf_counts["SAVED_LOSS"],
            "missed_opportunity_count": cf_counts["MISSED_OPPORTUNITY"],
            "neutral_abstention_count": cf_counts["NEUTRAL_ABSTENTION"],
            "abstention_saved_loss_precision_pct": abst_precision,
            "hypothetical_saved_loss_bps_total": round(saved_loss_bps_total, 2),
            "hypothetical_missed_regret_bps_total": round(missed_regret_bps_total, 2),
        },
        "prediction_quality": {
            "unique_resolved_observations": len(unique_obs),
            "accuracy_pct": round(float(np.mean(all_acc) * 100.0), 2) if all_acc else None,
            "mean_actual_net_bps": round(float(np.mean(all_net)), 2) if all_net else None,
            "raw_bias_bps": round(float(np.mean(all_raw_err)), 2) if all_raw_err else None,
            "cal_bias_bps": round(float(np.mean(all_cal_err)), 2) if all_cal_err else None,
            "cal_mae_bps": round(float(np.mean(np.abs(all_cal_err))), 2) if all_cal_err else None,
        },
        "unit_outcomes": unit_eval,
        "regime_outcomes": regime_eval,
        "symbol_outcomes": symbol_eval,
        "data_quality_impact": {
            "decision_duplicates_skipped": dec_dups,
            "decision_malformed_skipped": dec_bad,
            "outcome_duplicates_skipped": out_dups,
            "outcome_malformed_skipped": out_bad,
            "outcome_synthetic_rejected": out_synth,
            "outcome_unresolved_skipped": out_unres,
            "collector_freshness_state": micro.get("freshness_state", "UNAVAILABLE"),
            "collector_missing_intervals": int(acc_meta.get("missing_intervals", 0) or 0),
        },
        "three_pillar_feedback": three_pillar_fb,
        "linked_decisions_preview": linked_preview[-20:],
        "links_file": link_path.name,
    }

    if persist:
        assert_isolated_storage_write(summary_path)
        _atomic_json(summary_path, summary)
        if state_path.exists():
            try:
                cur_state["outcome_intelligence_summary"] = summary
                _atomic_json(state_path, cur_state)
            except Exception:
                pass
    return summary


def _evaluate_opportunity_intelligence(
    df_split: pd.DataFrame,
    probas: np.ndarray,
    dis_arr: np.ndarray,
    dis_p85: float,
    net_split: dict[str, np.ndarray],
    *,
    taken_mask: np.ndarray,
    conviction_snap: dict[str, Any],
    best_independent_specialist: str | None,
    eff_expert_count: float,
) -> dict[str, Any]:
    """Stage-27 uncertainty-aware A-E opportunity classifier, archetypes, raw-vs-calibrated gaps & rich explanation."""
    n = len(df_split)
    if n == 0:
        return {"available": False}

    reg_labels, reg_conf = _classify_10_state_causal_regimes(df_split, dis_arr, dis_p85)
    denom = np.clip(probas[:, 2] + probas[:, 0], 1e-9, None)
    p_up = probas[:, 2] / denom
    pred_up = p_up >= 0.5
    p_dir = np.maximum(p_up, 1.0 - p_up)
    y_up = df_split["target_sign_up"].to_numpy(dtype=int) == 1
    corr = pred_up == y_up

    g_bps = np.asarray(net_split["expected_gross_move_bps"], dtype=float)
    a_bps = np.asarray(net_split["expected_adverse_move_bps"], dtype=float)
    d_cost = np.asarray(net_split["dynamic_cost_bps"], dtype=float)
    exp_net = np.asarray(net_split["expected_net_return_bps"], dtype=float)
    cal_net = np.asarray(net_split.get("calibrated_net_return_bps", exp_net), dtype=float)
    cal_lo = np.asarray(net_split.get("cal_net_lo_95_bps", cal_net - 20.0), dtype=float)
    cal_hi = np.asarray(net_split.get("cal_net_hi_95_bps", cal_net + 20.0), dtype=float)
    n_eff_g = np.asarray(net_split.get("cal_net_n_eff_group", np.zeros(n)), dtype=float)
    be_mult = np.asarray(net_split["breakeven_cost_mult"], dtype=float)
    risk_adj = np.asarray(net_split.get("cal_risk_adjusted_net_score", net_split["risk_adjusted_net_score"]), dtype=float)

    roll = pd.to_numeric(df_split["s22_fx_session_roll_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float) if "s22_fx_session_roll_risk" in df_split.columns else np.zeros(n)
    shock = np.abs(pd.to_numeric(df_split["s22_shock_z20"], errors="coerce").fillna(0.0).to_numpy(dtype=float)) if "s22_shock_z20" in df_split.columns else np.zeros(n)

    gross_real = df_split["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    net1_real = np.where(pred_up, gross_real, -gross_real) - d_cost
    net15_real = np.where(pred_up, gross_real, -gross_real) - 1.5 * d_cost
    net2_real = np.where(pred_up, gross_real, -gross_real) - 2.0 * d_cost
    ts_col = pd.to_datetime(df_split["timestamp"], utc=True)

    # Uncertainty-aware Stage-28 A-E classes: require supported domain, no extrapolation, tail n_eff & directional integrity!
    extrap_f = np.asarray(net_split.get("cal_extrap_flag", np.zeros(n, dtype=bool)), dtype=bool)
    extrap_d = np.asarray(net_split.get("cal_extrap_distance", np.zeros(n)), dtype=float)
    dom_sup = np.asarray(net_split.get("cal_domain_support", np.full(n, "SUPPORTED")), dtype=object)

    dir_integrity = _evaluate_directional_integrity(df_split, pred_up, corr, net1_real, cal_net, reg_labels, taken_mask)
    dir_ok = bool(dir_integrity.get("integrity_ok", False))

    invalid_m = (~np.isfinite(g_bps)) | (~np.isfinite(d_cost)) | (d_cost <= 0.0) | (roll >= 0.85) | (extrap_f & (~np.isfinite(cal_net)))
    unc_dis = (~invalid_m) & ((np.asarray(dis_arr, dtype=float) >= dis_p85) | (reg_labels == "uncertain") | (reg_conf < 0.40) | extrap_f)
    opp_cls = np.full(n, "D_UNCERTAIN_EXPECTED_RETURN", dtype=object)
    opp_cls[invalid_m] = "E_INVALID_OR_UNAVAILABLE"
    rem = (~invalid_m) & (~unc_dis)
    opp_cls[rem & ((cal_hi < 0.0) | (cal_net <= 0.0))] = "A_NEG_EXPECTED_RETURN"
    opp_cls[rem & (cal_net > 0.0) & ((cal_lo <= 0.0) | (n_eff_g < 30.0) | (dom_sup != "SUPPORTED") | (not dir_ok))] = "C_POS_INSUFFICIENT_EVIDENCE"
    opp_cls[rem & (cal_net > 0.0) & (cal_lo > 0.0) & (n_eff_g >= 30.0) & (dom_sup == "SUPPORTED") & (reg_conf >= 0.45) & dir_ok] = "C_POS_STRONG_EVIDENCE"

    arch = np.full(n, "LOW_EDGE_NEUTRAL", dtype=object)
    arch[g_bps < 2.0 * d_cost] = "COST_DOMINATED_CONDITION"
    arch[(arch == "LOW_EDGE_NEUTRAL") & (a_bps / np.maximum(1.0, g_bps) >= 2.2)] = "UNFAVORABLE_RISK_REWARD"
    arch[(arch == "LOW_EDGE_NEUTRAL") & ((reg_labels == "vol_expansion") | (shock >= 1.8))] = "VOL_EXPANSION_OPPORTUNITY"
    arch[(arch == "LOW_EDGE_NEUTRAL") & (reg_labels == "liquidity_reversal")] = "LIQUIDITY_DRIVEN_OPPORTUNITY"
    arch[(arch == "LOW_EDGE_NEUTRAL") & (reg_labels == "trend_exhaustion")] = "REVERSAL_OPPORTUNITY"
    arch[(arch == "LOW_EDGE_NEUTRAL") & (reg_labels == "structural_break")] = "GENUINE_TREND_TRANSITION"
    arch[(arch == "LOW_EDGE_NEUTRAL") & np.isin(reg_labels, ["strong_directional", "trend_continuation"]) & (reg_conf >= 0.55)] = "HIGH_QUALITY_CONTINUATION"

    class_stats: dict[str, dict[str, Any]] = {}
    for cname in (
        "C_POS_STRONG_EVIDENCE",
        "C_POS_INSUFFICIENT_EVIDENCE",
        "D_UNCERTAIN_EXPECTED_RETURN",
        "A_NEG_EXPECTED_RETURN",
        "E_INVALID_OR_UNAVAILABLE",
    ):
        mk = opp_cls == cname
        cnt = int(mk.sum())
        if cnt == 0:
            class_stats[cname] = {"count": 0, "share_pct": 0.0}
            continue
        r_net = float(np.mean(net1_real[mk]))
        e_raw = float(np.mean(exp_net[mk]))
        e_cal = float(np.mean(cal_net[mk]))
        class_stats[cname] = {
            "count": cnt,
            "share_pct": round(cnt / n * 100.0, 2),
            "unique_timestamps": int(ts_col[mk].nunique()),
            "buy_count": int((mk & pred_up).sum()),
            "sell_count": int((mk & (~pred_up)).sum()),
            "realized_accuracy_pct": round(float(corr[mk].mean() * 100.0), 2),
            "mean_raw_expected_net_bps": round(e_raw, 2),
            "mean_cal_expected_net_bps": round(e_cal, 2),
            "realized_net_1x_bps": round(r_net, 2),
            "realized_net_1_5x_bps": round(float(np.mean(net15_real[mk])), 2),
            "realized_net_2x_bps": round(float(np.mean(net2_real[mk])), 2),
            "raw_calibration_gap_bps": round(r_net - e_raw, 2),
            "cal_calibration_gap_bps": round(r_net - e_cal, 2),
        }

    arch_stats: dict[str, dict[str, Any]] = {}
    for aname in sorted(set(arch.tolist())):
        mk = arch == aname
        cnt = int(mk.sum())
        arch_stats[aname] = {
            "count": cnt,
            "share_pct": round(cnt / n * 100.0, 2),
            "unique_timestamps": int(ts_col[mk].nunique()),
            "realized_accuracy_pct": round(float(corr[mk].mean() * 100.0), 2),
            "realized_net_1x_bps": round(float(np.mean(net1_real[mk])), 2),
            "mean_cal_expected_net_bps": round(float(np.mean(cal_net[mk])), 2),
        }

    tm = np.asarray(taken_mask, dtype=bool)
    n_tk = int(tm.sum())
    if n_tk > 0:
        b_tk = int((tm & pred_up).sum())
        s_tk = int((tm & (~pred_up)).sum())
        skew = round(max(b_tk, s_tk) / float(n_tk), 3)
        tk_days = ts_col[tm].dt.strftime("%Y-%m-%d").value_counts()
        top3_share = round(float(tk_days.head(3).sum()) / float(n_tk) * 100.0, 1) if not tk_days.empty else 0.0
        gap_diag = {
            "correct_dir_pct": round(float(corr[tm].mean() * 100.0), 2),
            "mean_p_dir_pct": round(float(p_dir[tm].mean() * 100.0), 2),
            "high_conf_regime_pct": round(float((reg_conf[tm] >= 0.55).mean() * 100.0), 2),
            "pct_positive_raw_expected_net": round(float((exp_net[tm] > 0.0).mean() * 100.0), 2),
            "pct_positive_cal_expected_net": round(float((cal_net[tm] > 0.0).mean() * 100.0), 2),
            "pct_realized_positive_net_1x": round(float((net1_real[tm] > 0.0).mean() * 100.0), 2),
            "raw_net_calibration_gap_bps": round(float(np.mean(net1_real[tm]) - np.mean(exp_net[tm])), 2),
            "cal_net_calibration_gap_bps": round(float(np.mean(net1_real[tm]) - np.mean(cal_net[tm])), 2),
            "buy_sell_skew_ratio": skew,
            "direction_collapse_flag": bool(skew >= 0.85),
            "episode_top3_days_share_pct": top3_share,
        }
    else:
        gap_diag = {"taken_count": 0, "direction_collapse_flag": False}

    inst_err: dict[str, dict[str, Any]] = {}
    if "canonical_symbol" in df_split.columns and n_tk > 0:
        syms = df_split["canonical_symbol"].astype(str).to_numpy()
        for sym in sorted(set(syms[tm].tolist())):
            ms = tm & (syms == sym)
            bm = ms & pred_up
            sm = ms & (~pred_up)
            inst_err[sym] = {
                "n": int(ms.sum()),
                "acc_pct": round(float(corr[ms].mean() * 100.0), 2),
                "buy_acc_pct": round(float(corr[bm].mean() * 100.0), 2) if bm.any() else None,
                "sell_acc_pct": round(float(corr[sm].mean() * 100.0), 2) if sm.any() else None,
                "cal_net_bps": round(float(np.mean(cal_net[ms])), 2),
                "net_1x_bps": round(float(np.mean(net1_real[ms])), 2),
                "net_2x_bps": round(float(np.mean(net2_real[ms])), 2),
                "n_eff_group": round(float(np.mean(n_eff_g[ms])), 1),
            }

    li = n - 1
    agree_val = float(np.clip(1.0 - float(dis_arr[li]) / max(0.05, dis_p85), 0.0, 1.0))
    if not bool(tm[li]):
        if invalid_m[li]:
            rej_why = "DATA_OR_ROLLOVER_INVALID: high rollover friction or missing dynamic cost"
        elif extrap_f[li]:
            rej_why = f"EXTRAPOLATED_OOD: dM={extrap_d[li]:.2f} outside supported CAL_FIT domain"
        elif unc_dis[li]:
            rej_why = f"UNCERTAIN_DISAGREEMENT: dis={float(dis_arr[li]):.3f}>=p85({dis_p85:.3f}) or reg_conf={float(reg_conf[li]):.2f}"
        elif g_bps[li] < 2.0 * d_cost[li]:
            rej_why = f"COST_DOMINATED: gross={g_bps[li]:.1f}bps < 2x dyn_cost={2.0 * d_cost[li]:.1f}bps"
        elif cal_net[li] <= 0.0:
            rej_why = f"NEG_CAL_NET_RETURN: cal={cal_net[li]:+.2f}bps [{cal_lo[li]:+.1f},{cal_hi[li]:+.1f}] (raw={exp_net[li]:+.2f}bps)"
        else:
            rej_why = f"INSUFFICIENT_CI_OR_DOMAIN: cal={cal_net[li]:+.2f}bps CI=[{cal_lo[li]:+.1f},{cal_hi[li]:+.1f}] tail_n_eff={n_eff_g[li]:.1f} ({dom_sup[li]})"
    else:
        rej_why = "ELIGIBLE_SELECTED"

    latest_expl = {
        "timestamp": ts_col.iloc[li].isoformat(),
        "signal": "BUY" if bool(pred_up[li]) else "SELL",
        "selected": bool(tm[li]),
        "directional_probability": round(float(p_dir[li]), 4),
        "expected_gross_move_bps": round(float(g_bps[li]), 2),
        "dynamic_cost_bps": round(float(d_cost[li]), 2),
        "predicted_raw_net_bps": round(float(exp_net[li]), 2),
        "expected_net_move_bps": round(float(cal_net[li]), 2),
        "cal_net_ci_95_bps": [round(float(cal_lo[li]), 2), round(float(cal_hi[li]), 2)],
        "cal_n_eff_group": round(float(n_eff_g[li]), 1),
        "tail_domain_support": str(dom_sup[li]),
        "extrapolation_warning": bool(extrap_f[li]),
        "mahalanobis_distance": round(float(extrap_d[li]), 2),
        "directional_integrity_status": str(dir_integrity.get("status", "UNKNOWN")),
        "active_collapsed_regime": str(reg_labels[li]) in set(dir_integrity.get("collapsed_regimes") or []),
        "adverse_excursion_bps": round(float(a_bps[li]), 2),
        "breakeven_cost_mult": round(float(be_mult[li]), 3),
        "market_regime": str(reg_labels[li]),
        "regime_confidence": round(float(reg_conf[li]), 3),
        "opportunity_class": str(opp_cls[li]),
        "opportunity_archetype": str(arch[li]),
        "best_independent_specialist": best_independent_specialist or "NONE",
        "specialist_agreement": round(agree_val, 3),
        "disagreement": round(float(dis_arr[li]), 4),
        "effective_expert_count": round(float(eff_expert_count), 3),
        "horizon_suitability": "TRADABLE_GROSS_RANGE" if g_bps[li] >= 2.0 * d_cost[li] else "COST_DOMINATED_HORIZON",
        "conviction_tier": str(conviction_snap.get("latest_conviction_tier", "NO_TRADE")),
        "economic_rejection_reason": rej_why,
    }
    return {
        "available": True,
        "classes": class_stats,
        "archetypes": arch_stats,
        "quality_and_asymmetry": gap_diag,
        "directional_integrity": dir_integrity,
        "extrapolated_rate_pct": round(float(extrap_f.mean() * 100.0), 2),
        "per_instrument_errors": inst_err,
        "latest_decision_explanation": latest_expl,
    }


def _classify_10_state_causal_regimes(
    df_split: pd.DataFrame,
    dis_arr: np.ndarray,
    dis_p85: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Strictly causal 10-state market-regime classifier & regime confidence [0, 1] using ONLY t <= prediction time."""
    n = len(df_split)
    if n == 0:
        return np.array([], dtype=object), np.array([], dtype=float)

    def _col(name: str, default: float = 0.0) -> np.ndarray:
        if name not in df_split.columns:
            return np.full(n, default, dtype=float)
        return pd.to_numeric(df_split[name], errors="coerce").fillna(default).to_numpy(dtype=float)

    shock = np.abs(_col("s22_shock_z20", 0.0))
    exh = _col("s23_trend_exhaustion_risk", 0.0)
    liq = np.abs(_col("s23_liq_reversal_hint", 0.0))
    mtf = np.abs(_col("s22_mtf_align_persist", 0.0))
    cusum = np.abs(_col("s22_cusum_drift_20", 0.0))
    adx = _col("adx_norm_14", 0.25)
    sqz = _col("s22_vol_squeeze_ratio", 1.0)
    brk = np.abs(_col("struct_breakout_confirmed", 0.0))
    reg = df_split["regime_v2"].astype(str).to_numpy() if "regime_v2" in df_split.columns else np.full(n, "RANGING")

    labels = np.full(n, "weak_directional", dtype=object)
    conf = np.full(n, 0.50, dtype=float)

    m_side = np.isin(reg, ["RANGING"])
    labels[m_side] = "sideways"
    conf[m_side] = np.clip(0.55 + 0.35 * (0.30 - np.minimum(adx[m_side], 0.30)), 0.45, 0.85)

    m_vc = (sqz <= 0.78) | (reg == "COMPRESSED")
    labels[m_vc] = "vol_contraction"
    conf[m_vc] = np.clip(0.55 + 0.6 * np.maximum(0.0, 0.85 - sqz[m_vc]), 0.45, 0.92)

    m_ve = (sqz >= 1.35) | (reg == "HIGH_VOLATILITY")
    labels[m_ve] = "vol_expansion"
    conf[m_ve] = np.clip(0.55 + 0.25 * np.maximum(0.0, sqz[m_ve] - 1.2), 0.45, 0.92)

    m_tc = (mtf >= 0.45) & (adx >= 0.24)
    labels[m_tc] = "trend_continuation"
    conf[m_tc] = np.clip(0.45 + 0.35 * mtf[m_tc] + 0.3 * adx[m_tc], 0.50, 0.95)

    m_sd = (cusum >= 1.35) & (adx >= 0.28) & (mtf >= 0.45)
    labels[m_sd] = "strong_directional"
    conf[m_sd] = np.clip(0.55 + 0.15 * np.minimum(cusum[m_sd], 2.5) + 0.2 * np.minimum(adx[m_sd], 0.6), 0.60, 0.96)

    m_exh = exh >= 1.15
    labels[m_exh] = "trend_exhaustion"
    conf[m_exh] = np.clip(0.50 + 0.18 * np.minimum(exh[m_exh], 2.5), 0.45, 0.90)

    m_liq = liq >= 0.50
    labels[m_liq] = "liquidity_reversal"
    conf[m_liq] = np.clip(0.50 + 0.22 * np.minimum(liq[m_liq], 2.0), 0.45, 0.90)

    m_brk = (shock >= 2.0) | (brk >= 0.50)
    labels[m_brk] = "structural_break"
    conf[m_brk] = np.clip(0.55 + 0.12 * np.minimum(shock[m_brk], 3.5), 0.50, 0.95)

    m_unc = np.asarray(dis_arr, dtype=float) >= float(dis_p85)
    labels[m_unc] = "uncertain"
    conf[m_unc] = np.clip(0.35 - 0.15 * np.minimum(np.asarray(dis_arr, dtype=float)[m_unc] / max(0.05, dis_p85), 2.0), 0.15, 0.40)

    return labels, np.round(conf, 4)


def _compute_market_behavior_breakdown(
    df_ho: pd.DataFrame,
    probas_ho: np.ndarray,
    dis_ho: np.ndarray,
    dis_p85: float,
) -> dict[str, dict[str, Any]]:
    """Evaluate all 10 causal market-regime states independently with n_eff & cost-adjusted expectancy."""
    n = len(df_ho)
    if n == 0:
        return {}
    labels, conf = _classify_10_state_causal_regimes(df_ho, dis_ho, dis_p85)
    denom = np.clip(probas_ho[:, 2] + probas_ho[:, 0], 1e-9, None)
    p_up = probas_ho[:, 2] / denom
    pred_up = p_up >= 0.5
    y_up = df_ho["target_sign_up"].to_numpy(dtype=int) == 1
    corr = pred_up == y_up
    gross = df_ho["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    cost = df_ho["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_ho.columns else np.full(n, 8.0)
    signed_net = np.where(pred_up, gross, -gross) - cost
    ts_col = pd.to_datetime(df_ho["timestamp"], utc=True)

    out: dict[str, dict[str, Any]] = {}
    for k in sorted(set(labels.tolist())):
        mk = labels == k
        cnt = int(mk.sum())
        n_ts = int(ts_col[mk].nunique())
        out[k] = {
            "count": cnt,
            "unique_timestamps": n_ts,
            "mean_regime_confidence": round(float(np.mean(conf[mk])), 3),
            "accuracy_pct": round(float(corr[mk].mean() * 100.0), 2),
            "net_expectancy_bps": round(float(signed_net[mk].mean()), 2),
            "validation_tag": "OBSERVED_SUFFICIENT_N" if n_ts >= 50 else "OBSERVED_SMALL_SAMPLE",
        }
    return out


def _evaluate_5_tier_conviction(
    df_split: pd.DataFrame,
    probas: np.ndarray,
    abs_move_bps: np.ndarray,
    dis_arr: np.ndarray,
    *,
    taken_mask: np.ndarray,
    eff_expert_count: float,
    dis_p85: float,
    regime_expert_reliability: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evidence-based 5-tier conviction classification separating probability, correlation-adjusted agreement,
    regime confidence, data quality, economic edge, expert reliability & uncertainty."""
    n = len(df_split)
    if n == 0:
        return {"available": False}
    reg_labels, reg_conf = _classify_10_state_causal_regimes(df_split, dis_arr, dis_p85)
    denom = np.clip(probas[:, 2] + probas[:, 0], 1e-9, None)
    p_up = probas[:, 2] / denom
    p_dir = np.maximum(p_up, 1.0 - p_up)
    pred_up = p_up >= 0.5
    corr = pred_up == (df_split["target_sign_up"].to_numpy(dtype=int) == 1)

    cost_bps = df_split["cost_bps"].to_numpy(dtype=float) if "cost_bps" in df_split.columns else np.full(n, 8.0)
    est_move = np.maximum(0.0, np.asarray(abs_move_bps, dtype=float))
    econ_ratio = (2.0 * p_dir - 1.0) * (est_move / np.maximum(1.0, cost_bps))

    # Correlation-adjusted agreement: correlated experts do NOT multiply conviction!
    corr_factor = math.sqrt(min(1.0, max(1.0, float(eff_expert_count)) / 8.0))
    raw_agree = np.clip(1.0 - np.asarray(dis_arr, dtype=float) / max(0.05, dis_p85), 0.0, 1.0)
    eff_agree = raw_agree * (0.65 + 0.35 * corr_factor)

    roll_risk = (
        pd.to_numeric(df_split["s22_fx_session_roll_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "s22_fx_session_roll_risk" in df_split.columns
        else np.zeros(n)
    )
    headroom = (
        pd.to_numeric(df_split["s22_expected_range_cost_ratio"], errors="coerce").fillna(2.0).to_numpy(dtype=float)
        if "s22_expected_range_cost_ratio" in df_split.columns
        else np.full(n, 2.0)
    )
    data_q = np.clip(1.0 - 0.35 * roll_risk, 0.25, 1.0)

    # Regime-specific shrunk expert reliability scalar [0, 1]
    rel_map = regime_expert_reliability or {}
    rel_score = np.full(n, 0.5, dtype=float)
    for g_name, r_info in rel_map.items():
        if not isinstance(r_info, dict):
            continue
        sh = float(r_info.get("shrinkage_weight", 0.0))
        b_err = float(r_info.get("best_brier", 0.25))
        g_sc = float(np.clip(0.5 + sh * (0.25 - b_err) * 20.0, 0.1, 0.95))
        if g_name == "DIRECTIONAL_TREND":
            rel_score[np.isin(reg_labels, ["strong_directional", "weak_directional", "trend_continuation"])] = g_sc
        elif g_name == "EXHAUSTION_REVERSAL":
            rel_score[np.isin(reg_labels, ["trend_exhaustion", "liquidity_reversal"])] = g_sc
        elif g_name == "VOL_SHOCK_BREAK":
            rel_score[np.isin(reg_labels, ["vol_expansion", "structural_break"])] = g_sc
        elif g_name == "SIDEWAYS":
            rel_score[np.isin(reg_labels, ["sideways", "vol_contraction"])] = g_sc

    unc = np.clip(0.45 * (1.0 - p_dir) + 0.30 * (1.0 - eff_agree) + 0.25 * (1.0 - reg_conf), 0.0, 1.0)

    tiers = np.full(n, "NO_TRADE", dtype=object)
    is_unc = (np.asarray(dis_arr, dtype=float) >= dis_p85) | (unc >= 0.62) | (reg_labels == "uncertain")
    tiers[taken_mask & (~is_unc)] = "LOW_CONVICTION"
    m_norm = taken_mask & (~is_unc) & (p_dir >= 0.52) & (econ_ratio >= 0.20) & (reg_conf >= 0.45) & (data_q >= 0.65)
    tiers[m_norm] = "NORMAL_CONVICTION"
    m_high = (
        taken_mask
        & (~is_unc)
        & (p_dir >= 0.555)
        & (eff_agree >= 0.50)
        & (reg_conf >= 0.55)
        & (econ_ratio >= 0.45)
        & (data_q >= 0.80)
        & (rel_score >= 0.48)
    )
    tiers[m_high] = "HIGH_CONVICTION"
    tiers[(~taken_mask) & is_unc] = "UNCERTAIN"
    tiers[(~taken_mask) & (~is_unc) & ((headroom < 1.15) | (roll_risk >= 0.65))] = "NO_TRADE"

    gross = df_split["fwd_return_gross"].to_numpy(dtype=float) * 10000.0
    net1 = np.where(pred_up, gross, -gross) - cost_bps
    net2 = np.where(pred_up, gross, -gross) - 2.0 * cost_bps
    ts_col = pd.to_datetime(df_split["timestamp"], utc=True)

    tier_stats: dict[str, dict[str, Any]] = {}
    for t_name in ("HIGH_CONVICTION", "NORMAL_CONVICTION", "LOW_CONVICTION", "UNCERTAIN", "NO_TRADE"):
        mk = tiers == t_name
        cnt = int(mk.sum())
        if cnt == 0:
            tier_stats[t_name] = {"count": 0, "share_pct": 0.0, "validation_tag": "EMPTY"}
            continue
        k = int(corr[mk].sum())
        lo, hi = calculate_wilson_confidence_interval(k=k, n=cnt, confidence_level=0.95)
        n_ts = int(ts_col[mk].nunique())
        b_cnt = int((mk & pred_up).sum())
        s_cnt = int((mk & (~pred_up)).sum())
        b_brier = float(np.mean((np.clip(p_up[mk], 1e-6, 1.0 - 1e-6) - df_split.loc[mk, "target_sign_up"].to_numpy(dtype=float)) ** 2))
        tier_stats[t_name] = {
            "count": cnt,
            "share_pct": round(cnt / n * 100.0, 2),
            "unique_timestamps": n_ts,
            "buy_count": b_cnt,
            "sell_count": s_cnt,
            "accuracy_pct": round(k / cnt * 100.0, 2),
            "wilson_ci_95_pct": [round(lo * 100.0, 2), round(hi * 100.0, 2)],
            "binary_brier": round(b_brier, 5),
            "net_expectancy_bps": round(float(net1[mk].mean()), 2),
            "net_expectancy_2x_bps": round(float(net2[mk].mean()), 2),
            "mean_regime_confidence": round(float(np.mean(reg_conf[mk])), 3),
            "mean_effective_agreement": round(float(np.mean(eff_agree[mk])), 3),
            "mean_data_quality": round(float(np.mean(data_q[mk])), 3),
            "validation_tag": "VALIDATED_SUFFICIENT_N" if (n_ts >= 60 and b_cnt >= 10 and s_cnt >= 10) else "OBSERVED_SMALL_OR_SKEWED",
        }

    # Latest causal bar snapshot for Desktop Subtab 9 display
    last_i = n - 1
    return {
        "available": True,
        "effective_expert_count": round(float(eff_expert_count), 3),
        "latest_regime": str(reg_labels[last_i]),
        "latest_regime_confidence": round(float(reg_conf[last_i]), 3),
        "latest_conviction_tier": str(tiers[last_i]),
        "latest_data_quality": round(float(data_q[last_i]), 3),
        "latest_effective_agreement": round(float(eff_agree[last_i]), 3),
        "tiers": tier_stats,
    }


def _compute_causal_session_and_cross_market(
    panel: pd.DataFrame,
    *,
    market: str,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> pd.DataFrame:
    """Attach strictly point-in-time trading sessions and advisory cross-market signals."""
    work = panel.copy()
    ts = pd.to_datetime(work["timestamp"], utc=True)
    hrs = ts.dt.hour.to_numpy(dtype=int)
    w_tok = ((hrs >= FOREX_SESSIONS["TOKYO"].open_hour_utc) & (hrs < FOREX_SESSIONS["TOKYO"].close_hour_utc)).astype(float)
    w_lon = ((hrs >= FOREX_SESSIONS["LONDON"].open_hour_utc) & (hrs < FOREX_SESSIONS["LONDON"].close_hour_utc)).astype(float)
    w_ny = ((hrs >= FOREX_SESSIONS["NEW_YORK"].open_hour_utc) & (hrs < FOREX_SESSIONS["NEW_YORK"].close_hour_utc)).astype(float)
    work["sess_tokyo"] = w_tok
    work["sess_london"] = w_lon
    work["sess_new_york"] = w_ny
    work["sess_overlap"] = (w_lon * w_ny).astype(float)
    work["xm_btc_ret1_lag"] = 0.0
    work["xm_btc_rv12_lag"] = 0.0
    work["xm_eurusd_ret1_lag"] = 0.0

    of_dir = get_intelligence_root(intelligence_root) / "orderflow"
    raw_dir = get_datasets_raw_dir(datasets_raw_dir)
    if "bar_close_utc" not in work.columns:
        return work
    eval_ts = pd.to_datetime(work["bar_close_utc"], utc=True)

    # Strictly backward merge_asof on closed auxiliary market 1h bars (never future bar closes)
    btc_p = of_dir / "CRYPTO_BTCUSDT_1h_orderflow.parquet"
    if not btc_p.exists():
        btc_p = raw_dir / "CRYPTO_BTCUSDT_1h.parquet"
    if market == "FOREX" and btc_p.exists():
        try:
            bdf = pd.read_parquet(btc_p, columns=["timestamp", "close"]).sort_values("timestamp")
            bdf["aux_close_utc"] = pd.to_datetime(bdf["timestamp"], utc=True) + timedelta(hours=1)
            r1 = np.log(pd.to_numeric(bdf["close"], errors="coerce") / pd.to_numeric(bdf["close"], errors="coerce").shift(1))
            bdf["xm_btc_ret1_lag"] = r1.fillna(0.0)
            bdf["xm_btc_rv12_lag"] = r1.rolling(12, min_periods=4).std().fillna(0.0)
            joined = pd.merge_asof(
                pd.DataFrame({"bar_close_utc": eval_ts, "_idx": np.arange(len(work))}).sort_values("bar_close_utc"),
                bdf[["aux_close_utc", "xm_btc_ret1_lag", "xm_btc_rv12_lag"]].sort_values("aux_close_utc"),
                left_on="bar_close_utc",
                right_on="aux_close_utc",
                direction="backward",
                tolerance=pd.Timedelta(hours=4),
            ).sort_values("_idx")
            work["xm_btc_ret1_lag"] = joined["xm_btc_ret1_lag"].fillna(0.0).to_numpy(dtype=float)
            work["xm_btc_rv12_lag"] = joined["xm_btc_rv12_lag"].fillna(0.0).to_numpy(dtype=float)
        except Exception:
            pass

    fx_p = raw_dir / "FX_EURUSD_1h.parquet"
    if market == "CRYPTO" and fx_p.exists():
        try:
            fdf = pd.read_parquet(fx_p, columns=["timestamp", "close"]).sort_values("timestamp")
            fdf["aux_close_utc"] = pd.to_datetime(fdf["timestamp"], utc=True) + timedelta(hours=1)
            r1 = np.log(pd.to_numeric(fdf["close"], errors="coerce") / pd.to_numeric(fdf["close"], errors="coerce").shift(1))
            fdf["xm_eurusd_ret1_lag"] = r1.fillna(0.0)
            joined = pd.merge_asof(
                pd.DataFrame({"bar_close_utc": eval_ts, "_idx": np.arange(len(work))}).sort_values("bar_close_utc"),
                fdf[["aux_close_utc", "xm_eurusd_ret1_lag"]].sort_values("aux_close_utc"),
                left_on="bar_close_utc",
                right_on="aux_close_utc",
                direction="backward",
                tolerance=pd.Timedelta(hours=72),
            ).sort_values("_idx")
            work["xm_eurusd_ret1_lag"] = joined["xm_eurusd_ret1_lag"].fillna(0.0).to_numpy(dtype=float)
        except Exception:
            pass

    return work


def build_v4_intelligence_panel(
    *,
    market: str,
    base_tf: str,
    target_tf: str,
    horizon_bars: int,
    natr_barrier_mult: float = 0.25,
    use_stage2_confluence: bool = False,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> tuple[pd.DataFrame, list[str], dict[str, Any]]:
    """Construct complete separated Market+Horizon V4 panel combining V2/V3, OrderFlow,
    Market Structure, Macroeconomic Series, Economic Events, Causal News & Cross-Market Sessions."""
    raw_frames = _load_raw_symbol_frames(
        market,
        base_tf,
        target_tf,
        intelligence_root=intelligence_root,
        datasets_raw_dir=datasets_raw_dir,
    )
    if not raw_frames:
        raise RuntimeError(f"No raw files available for {market} {base_tf} -> {target_tf}")

    cost_bps = float(MARKET_COST_BPS.get(market, 10.0))
    cost_frac = cost_bps / 10000.0
    tf_mins = parse_timeframe_minutes(target_tf)

    macro_path = get_intelligence_root(intelligence_root) / "macro" / "fred_macro_causal_panel.parquet"
    macro_panel = pd.read_parquet(macro_path) if macro_path.exists() else pd.DataFrame()
    if not macro_panel.empty:
        macro_panel["available_at_utc"] = pd.to_datetime(macro_panel["available_at_utc"], utc=True)
        macro_panel = macro_panel.sort_values("available_at_utc").reset_index(drop=True)

    per_sym_panels: list[pd.DataFrame] = []
    has_orderflow_global = False

    for canon_sym, raw in raw_frames.items():
        has_vol = "volume" in raw.columns and pd.to_numeric(raw["volume"], errors="coerce").fillna(0.0).gt(0).any()
        v2_df = FeaturePipelineV2.compute_batch(
            raw, market=market, timeframe=target_tf, include_volume=bool(has_vol), drop_warmup=True, allow_unclosed=False
        )
        if v2_df.empty:
            continue

        micro_df = _compute_causal_microstructure_v3(raw)
        htf_df = _compute_causal_htf_features_v3(raw, target_tf)
        struct_df = compute_causal_market_structure_features(raw)

        merged = (
            v2_df.merge(micro_df, on="timestamp", how="inner")
            .merge(htf_df, on="timestamp", how="inner")
            .merge(struct_df, on="timestamp", how="inner")
            .merge(raw[["timestamp", "close"]], on="timestamp", how="inner")
        )

        # Market-specific behavioral modules
        if market == "CRYPTO" and "taker_buy_base" in raw.columns:
            of_df = compute_crypto_orderflow_features(raw)
            merged = merged.merge(of_df, on="timestamp", how="inner")
            has_orderflow_global = True
        elif market == "NSE":
            nse_df = compute_nse_behavior_features(raw, target_tf)
            merged = merged.merge(nse_df, on="timestamp", how="inner")

        # Strict causal join with publication-lagged FRED macroeconomic panel
        if not macro_panel.empty:
            merged["bar_close_utc"] = pd.to_datetime(merged["timestamp"], utc=True) + timedelta(minutes=tf_mins)
            macro_cols_keep = ["available_at_utc"] + [c for c in MACRO_CAUSAL_FEATURES if c in macro_panel.columns]
            merged = pd.merge_asof(
                merged.sort_values("bar_close_utc"),
                macro_panel[macro_cols_keep].sort_values("available_at_utc"),
                left_on="bar_close_utc",
                right_on="available_at_utc",
                direction="backward",
            ).drop(columns=["available_at_utc"], errors="ignore")
        else:
            merged["bar_close_utc"] = pd.to_datetime(merged["timestamp"], utc=True) + timedelta(minutes=tf_mins)

        # Deterministic Event & Timestamped News joins (strictly <= bar_close_utc)
        evt_df = compute_causal_macro_event_features(merged["bar_close_utc"], macro_panel)
        scopes = ("CRYPTO", "MACRO_USD") if market == "CRYPTO" else ("FOREX", "MACRO_USD", "MACRO_EUR") if market == "FOREX" else ("MACRO_USD",)
        news_df = join_causal_news_features(merged["bar_close_utc"], scopes=scopes)
        merged = pd.concat([merged.reset_index(drop=True), evt_df.reset_index(drop=True), news_df.reset_index(drop=True)], axis=1)

        # Forward target alignment strictly on closed horizon_bars later
        raw_s = raw.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
        px_ts = raw_s["timestamp"].tolist()
        ts_to_pos = {ts: idx for idx, ts in enumerate(px_ts)}
        closes = raw_s["close"].to_numpy(dtype=float)

        keep_rows: list[int] = []
        g_rets, n_rets, t_cls, s_cls, lbl_ends = [], [], [], [], []
        for idx_r, row in merged.iterrows():
            pos = ts_to_pos.get(row["timestamp"])
            if pos is None or pos + horizon_bars >= len(raw_s):
                continue
            c_now, c_fut = float(closes[pos]), float(closes[pos + horizon_bars])
            if c_now <= 0.0 or c_fut <= 0.0:
                continue
            gr = (c_fut - c_now) / c_now
            natr_f = float(row["natr_14"]) / 100.0
            barrier = max(cost_frac * 1.25, natr_barrier_mult * natr_f)
            if gr > barrier:
                lbl, nr = 2, gr - cost_frac
            elif gr < -barrier:
                lbl, nr = 0, -gr - cost_frac
            else:
                lbl, nr = 1, 0.0
            keep_rows.append(idx_r)
            g_rets.append(float(gr))
            n_rets.append(float(nr))
            t_cls.append(int(lbl))
            s_cls.append(1 if gr > 0.0 else 0)
            lbl_ends.append(px_ts[pos + horizon_bars])

        if not keep_rows:
            continue
        sp = merged.iloc[keep_rows].copy().reset_index(drop=True)
        sp["fwd_return_gross"] = g_rets
        sp["fwd_return_net"] = n_rets
        sp["target_class"] = t_cls
        sp["target_sign_up"] = s_cls
        sp["label_end_timestamp"] = pd.to_datetime(lbl_ends, utc=True)
        sp["horizon_bars"] = int(horizon_bars)
        sp["cost_bps"] = cost_bps
        sp["canonical_symbol"] = canon_sym
        sp["market"] = market
        sp["timeframe"] = target_tf
        sp["regime_v2"] = classify_regime_v2(sp)
        sp["provenance"] = f"V4_{market}_{target_tf}_ORDERFLOW={has_orderflow_global}_MACRO_EVENTS_NEWS"
        per_sym_panels.append(sp)

    panel = pd.concat(per_sym_panels, ignore_index=True)
    panel = _compute_causal_cross_asset_v3(panel, market=market)
    if market == "FOREX":
        panel = compute_fx_currency_strength_features(panel)
    panel = _compute_causal_session_and_cross_market(
        panel,
        market=market,
        intelligence_root=intelligence_root,
        datasets_raw_dir=datasets_raw_dir,
    )
    if use_stage2_confluence:
        panel = _attach_stage2_confluence_features(panel, market=market)

    # Assemble clean V4 feature column list matching available domain groups
    cand_cols: list[str] = list(FEATURES_V2_CORE_NAMES)
    if market in ("CRYPTO", "NSE"):
        cand_cols += list(FEATURES_V2_OPTIONAL_VOLUME_NAMES)
    cand_cols += list(ALL_V3_EXTRA_FEATURES)
    cand_cols += list(STRUCTURE_FEATURES)
    if has_orderflow_global:
        cand_cols += list(CRYPTO_ORDERFLOW_FEATURES)
    if market == "NSE":
        cand_cols += list(NSE_BEHAVIOR_FEATURES)
    if market == "FOREX":
        cand_cols += list(FOREX_FACTOR_FEATURES)
    cand_cols += list(MACRO_CAUSAL_FEATURES) + list(EVENT_FEATURES) + list(NEWS_FEATURES) + list(SESSION_AND_CROSS_MARKET_FEATURES)
    if use_stage2_confluence:
        cand_cols += [c for c in _stage2_cols_for_market(market) if c in panel.columns]
        cand_cols += [c for c in _stage22_cols_for_market(market) if c in panel.columns]
    feature_cols = [c for c in dict.fromkeys(cand_cols) if c in panel.columns]

    # Forward-fill macro columns safely after all joins (NO bfill!) and drop incomplete initial warmup rows
    macro_avail = [c for c in MACRO_CAUSAL_FEATURES if c in panel.columns]
    if macro_avail:
        panel[macro_avail] = panel[macro_avail].ffill().fillna(0.0)
    panel = panel.dropna(subset=feature_cols + ["target_class", "fwd_return_gross", "label_end_timestamp"]).copy()
    panel = panel.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)

    emb = max(horizon_bars + 2, 6)
    splits = split_four_way_chronological(panel, embargo_bars=emb)
    split_arr = np.full(len(panel), "PURGED", dtype=object)
    split_arr[splits.train_idx] = "TRAIN"
    split_arr[splits.val_fit_idx] = "VAL_FIT"
    split_arr[splits.val_select_idx] = "VAL_SELECT"
    split_arr[splits.holdout_idx] = "LOCKED_HOLDOUT"
    panel["split_v3"] = split_arr

    meta_info = {
        "market": market,
        "base_tf": base_tf,
        "target_tf": target_tf,
        "horizon_bars": horizon_bars,
        "total_rows": int(len(panel)),
        "feature_count": len(feature_cols),
        "has_historical_orderflow": has_orderflow_global,
        "split_counts": splits.purged_counts,
        "cutoffs_utc": splits.cutoffs_utc,
    }
    return panel, feature_cols, meta_info


def _evaluate_pre_holdout_walk_forward(
    panel: pd.DataFrame,
    selected_feats: list[str],
    *,
    horizon_bars: int,
    all_feats: list[str] | None = None,
    market: str = "CRYPTO",
    regime_conditioned_stacker: bool = False,
    fusion_mode: str = "logistic",
    selection_objective: str = "accuracy",
    allow_regime_filter: bool = False,
    use_economic_gate: bool = False,
    use_independent_alpha: bool = False,
    use_net_return_gate: bool = False,
    use_instrument_aware_gate: bool = False,
    use_realized_net_calibrator: bool = False,
    min_cov_floor: float = VAL_SELECT_COVERAGE_FLOOR,
    random_state: int = 42,
) -> dict[str, Any]:
    """Chronological expanding 3-fold walk-forward validation STRICTLY before LOCKED_HOLDOUT."""
    pre = panel[panel["split_v3"].isin(["TRAIN", "VAL_FIT", "VAL_SELECT"])].sort_values("timestamp").reset_index(drop=True)
    if pre.empty:
        return {"available": False, "reason": "Empty pre-holdout panel"}
    u_ts = pre["timestamp"].drop_duplicates().sort_values().to_numpy()
    n_ts = len(u_ts)
    if n_ts < 120:
        return {"available": False, "reason": f"Insufficient pre-holdout timestamps ({n_ts} < 120)"}

    emb = max(int(horizon_bars) + 2, 6)
    fold_fracs = (
        (0.50, 0.58, 0.66, 0.76),
        (0.60, 0.68, 0.76, 0.88),
        (0.70, 0.78, 0.86, 1.00),
    )
    fold_records: list[dict[str, Any]] = []
    ts_arr = pre["timestamp"].to_numpy()

    for f_idx, (tr_f, vf_f, vs_f, te_f) in enumerate(fold_fracs):
        i_tr = max(15, int(n_ts * tr_f))
        i_vf_s = min(n_ts - 1, i_tr + emb)
        i_vf_e = max(i_vf_s + 5, int(n_ts * vf_f))
        i_vs_s = min(n_ts - 1, i_vf_e + emb)
        i_vs_e = max(i_vs_s + 5, int(n_ts * vs_f))
        i_te_s = min(n_ts - 1, i_vs_e + emb)
        i_te_e = min(n_ts - 1, max(i_te_s + 5, int(n_ts * te_f) - 1))
        if i_te_s >= i_te_e:
            continue

        split_fold = np.full(len(pre), "PURGED", dtype=object)
        split_fold[ts_arr <= u_ts[i_tr]] = "TRAIN"
        split_fold[(ts_arr >= u_ts[i_vf_s]) & (ts_arr <= u_ts[i_vf_e])] = "VAL_FIT"
        split_fold[(ts_arr >= u_ts[i_vs_s]) & (ts_arr <= u_ts[i_vs_e])] = "VAL_SELECT"
        split_fold[(ts_arr >= u_ts[i_te_s]) & (ts_arr <= u_ts[i_te_e])] = "LOCKED_HOLDOUT"

        if (
            int((split_fold == "TRAIN").sum()) < 100
            or int((split_fold == "VAL_FIT").sum()) < 30
            or int((split_fold == "VAL_SELECT").sum()) < 30
            or int((split_fold == "LOCKED_HOLDOUT").sum()) < 30
        ):
            continue

        fold_df = pre.copy()
        fold_df["split_v3"] = split_fold
        try:
            f_mats = prepare_train_fitted_matrices(fold_df, selected_feats)
            f_gbdt = train_gbdt_suite(f_mats, fold_df, mode="multiclass_v2", random_state=random_state + f_idx)
            f_mq = _compute_markov_and_quantile_signals(fold_df, f_mats)
            f_models = dict(f_gbdt)
            f_models["MarkovRegimeTransition"] = f_mq["markov_probas"]
            f_models["QuantileSkew_Q20_50_80"] = f_mq["quantile_probas"]
            f_spec_meta: dict[str, dict[str, Any]] = {}
            if use_independent_alpha and all_feats:
                f_indep, f_spec_meta, _ = _train_independent_alpha_specialists(
                    fold_df, all_feats, market=market, random_state=random_state + f_idx * 10
                )
                f_models.update(f_indep)
            f_stack = fit_meta_stacker_and_correctness_filter(
                f_models,
                fold_df,
                random_state=random_state + f_idx,
                regime_conditioned=regime_conditioned_stacker,
                fusion_mode=fusion_mode,
                specialist_meta=f_spec_meta,
            )
            df_fvs = fold_df[fold_df["split_v3"] == "VAL_SELECT"].reset_index(drop=True)
            df_fte = fold_df[fold_df["split_v3"] == "LOCKED_HOLDOUT"].reset_index(drop=True)
            f_keep_vs, f_keep_te = None, None
            if use_economic_gate:
                nr_vs, nr_te = None, None
                if use_net_return_gate:
                    f_nr = _estimate_realistic_net_return_profile(
                        fold_df, f_mats, f_stack["probs"], f_mq["expected_abs_move_bps"], market=market, random_state=random_state + f_idx
                    )
                    if use_realized_net_calibrator:
                        f_nr["splits"], _ = _fit_and_apply_realized_net_calibrator(
                            fold_df, f_nr["splits"], f_stack["probs"], f_stack["disagreement"], horizon_bars=horizon_bars, market=market
                        )
                        nr_vs = f_nr["splits"]["val_select"]["cal_risk_adjusted_net_score"]
                        nr_te = f_nr["splits"]["holdout"]["cal_risk_adjusted_net_score"]
                    else:
                        nr_vs = f_nr["splits"]["val_select"]["risk_adjusted_net_score"]
                        nr_te = f_nr["splits"]["holdout"]["risk_adjusted_net_score"]
                f_keep_vs, f_keep_te, _ = _select_economic_edge_mask(
                    df_fvs,
                    f_stack["probs"]["val_select"],
                    f_mq["expected_abs_move_bps"]["val_select"],
                    f_stack["disagreement"]["val_select"],
                    df_fte,
                    f_stack["probs"]["holdout"],
                    f_mq["expected_abs_move_bps"]["holdout"],
                    f_stack["disagreement"]["holdout"],
                    min_cov_floor=max(0.25, min_cov_floor),
                    net_risk_score_vs=nr_vs,
                    net_risk_score_ho=nr_te,
                    use_instrument_aware=use_instrument_aware_gate,
                    extrap_flag_vs=f_nr["splits"]["val_select"].get("cal_extrap_flag") if (use_net_return_gate and use_realized_net_calibrator) else None,
                    extrap_flag_ho=f_nr["splits"]["holdout"].get("cal_extrap_flag") if (use_net_return_gate and use_realized_net_calibrator) else None,
                )
                f_cfg = {"buy_thr": 0.5001, "sell_thr": 0.5001, "meta_thr": 0.0, "use_adv": True, "allowed_regimes": None}
            else:
                f_cfg, _ = optimize_thresholds_on_val_select(
                    df_fvs,
                    f_stack["probs"]["val_select"],
                    meta_prob_vs=f_stack["meta_correct_prob"]["val_select"],
                    advisory_keep_vs=f_keep_vs,
                    min_cov_floor=min_cov_floor,
                    objective=selection_objective,
                    allow_regime_filter=allow_regime_filter,
                )
            if use_economic_gate and f_keep_te is not None:
                f_cfg["use_adv"] = True
            f_te_gate = evaluate_acceptance_90_gate(
                df_fte,
                f_stack["probs"]["holdout"],
                buy_conf_thresh=float(f_cfg["buy_thr"]),
                sell_conf_thresh=float(f_cfg["sell_thr"]),
                meta_correct_prob=f_stack["meta_correct_prob"]["holdout"] if float(f_cfg.get("meta_thr", 0.0)) > 0 else None,
                min_meta_prob=float(f_cfg.get("meta_thr", 0.0)),
                advisory_keep_mask=f_keep_te if (f_cfg.get("use_adv") and f_keep_te is not None) else None,
                allowed_regimes=f_cfg.get("allowed_regimes"),
                compute_bootstrap=False,
            )
            if f_te_gate.resolved_directional_count >= 10:
                fold_records.append({
                    "fold": f_idx + 1,
                    "directional": f_te_gate.resolved_directional_count,
                    "n_eff": f_te_gate.effective_independent_n,
                    "accuracy_pct": f_te_gate.directional_accuracy_pct,
                    "coverage_pct": f_te_gate.directional_coverage_pct,
                    "net_expectancy_bps": f_te_gate.net_expectancy_bps,
                    "binary_brier": f_te_gate.binary_brier_score,
                    "ece": f_te_gate.ece_directional,
                })
        except Exception:
            continue

    if not fold_records:
        return {"available": False, "reason": "No valid pre-holdout walk-forward folds produced calls"}

    accs = [r["accuracy_pct"] for r in fold_records]
    exps = [r["net_expectancy_bps"] for r in fold_records]
    briers = [r["binary_brier"] for r in fold_records]
    covs = [r["coverage_pct"] for r in fold_records]
    return {
        "available": True,
        "folds_count": len(fold_records),
        "wf_mean_accuracy_pct": round(float(np.mean(accs)), 3),
        "wf_min_accuracy_pct": round(float(np.min(accs)), 3),
        "wf_std_accuracy_pct": round(float(np.std(accs)), 3),
        "wf_mean_net_expectancy_bps": round(float(np.mean(exps)), 3),
        "wf_mean_binary_brier": round(float(np.mean(briers)), 5),
        "wf_mean_coverage_pct": round(float(np.mean(covs)), 2),
        "folds": fold_records,
    }


def _compute_risk_veto_mask(
    df_split: pd.DataFrame,
    probas: np.ndarray,
    disagreement: np.ndarray | None = None,
    dae_anomaly: np.ndarray | None = None,
    *,
    max_disagreement: float = 0.14,
    max_anomaly: float = 0.96,
    veto_extreme_counter_htf: bool = True,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Local quantitative advisory risk-veto mask (abstain-only, zero execution authority)."""
    keep_mask = np.ones(len(df_split), dtype=bool)
    p_buy = probas[:, 2]
    p_sell = probas[:, 0]
    side_buy = p_buy >= p_sell
    dis = disagreement if disagreement is not None else np.zeros(len(df_split))
    anom = dae_anomaly if dae_anomaly is not None else np.zeros(len(df_split))

    htf_dir = df_split["htf_trend_dir"].to_numpy(dtype=float) if "htf_trend_dir" in df_split.columns else np.zeros(len(df_split))
    vol_ratio = df_split["volatility_ratio_14_50"].to_numpy(dtype=float) if "volatility_ratio_14_50" in df_split.columns else np.ones(len(df_split))

    sample_advisories: list[dict[str, Any]] = []
    for i in range(len(df_split)):
        veto_reason = "NONE"
        abstained = False
        if anom[i] > max_anomaly:
            abstained = True
            veto_reason = "OOD_OR_DATA_FAULT"
        elif dis[i] > max_disagreement:
            abstained = True
            veto_reason = "ENSEMBLE_DISAGREEMENT"
        elif vol_ratio[i] >= 2.2:
            abstained = True
            veto_reason = "EXTREME_VOLATILITY_SPIKE"
        elif veto_extreme_counter_htf and ((side_buy[i] and htf_dir[i] < -0.5) or ((not side_buy[i]) and htf_dir[i] > 0.5)):
            abstained = True
            veto_reason = "HTF_TREND_CONFLICT"

        if abstained:
            keep_mask[i] = False

        if i < 5:
            row = df_split.iloc[i]
            action_str = "ABSTAIN" if abstained else ("BUY" if side_buy[i] else "SELL")
            conf_val = float(max(p_buy[i], p_sell[i]))
            sample_advisories.append(
                {
                    "advisory_id": f"risk_veto_{i}",
                    "instrument": str(row.get("canonical_symbol", "UNKNOWN")),
                    "market": str(row.get("market", "UNKNOWN")),
                    "timeframe": str(row.get("timeframe", "1h")),
                    "action": action_str,
                    "abstained": abstained,
                    "abstention_reason": veto_reason,
                    "calibrated_confidence": round(min(1.0, max(0.0, conf_val)), 4),
                    "model_disagreement": round(min(1.0, max(0.0, float(dis[i]))), 4),
                    "anomaly_score": round(min(1.0, max(0.0, float(anom[i]))), 4),
                    "regime": str(row.get("regime_v2", "UNKNOWN")),
                    "feature_schema_version": "FEATURES-v3.0.0",
                }
            )
    return keep_mask, sample_advisories


def evaluate_separated_market_horizon_unit(
    spec: dict[str, Any],
    *,
    use_neural: bool = True,
    use_feature_selection: bool = True,
    use_stage2_confluence: bool = False,
    top_k_features: int = 62,
    natr_barrier_mult: float = 0.25,
    regime_conditioned_stacker: bool = False,
    fusion_mode: str = "logistic",
    selection_objective: str = "accuracy",
    allow_regime_filter: bool = False,
    use_economic_gate: bool = False,
    use_independent_alpha: bool = True,
    use_net_return_gate: bool = False,
    use_instrument_aware_gate: bool = False,
    use_realized_net_calibrator: bool = False,
    min_cov_floor: float = VAL_SELECT_COVERAGE_FLOOR,
    compute_walk_forward: bool = False,
    random_state: int = 42,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Train & evaluate a single separated (market, timeframe, horizon) intelligence expert."""
    global_neural_enabled = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
    effective_use_neural = bool(use_neural) and global_neural_enabled
    panel, all_feats, ds_meta = build_v4_intelligence_panel(
        market=spec["market"],
        base_tf=spec["base_tf"],
        target_tf=spec["target_tf"],
        horizon_bars=spec["horizon_bars"],
        natr_barrier_mult=natr_barrier_mult,
        use_stage2_confluence=use_stage2_confluence,
        intelligence_root=intelligence_root,
        datasets_raw_dir=datasets_raw_dir,
    )
    selected_feats = _select_informative_features_train_only(panel, all_feats, top_k=int(top_k_features)) if use_feature_selection else all_feats
    mats = prepare_train_fitted_matrices(panel, selected_feats)

    gbdt_res = train_gbdt_suite(mats, panel, mode="full_diverse", random_state=random_state)
    combined_models: dict[str, dict[str, np.ndarray]] = dict(gbdt_res)
    mq = _compute_markov_and_quantile_signals(panel, mats)
    combined_models["MarkovRegimeTransition"] = mq["markov_probas"]
    combined_models["QuantileSkew_Q20_50_80"] = mq["quantile_probas"]

    if use_stage2_confluence:
        # Magnitude-weighted directional LightGBM trained strictly on TRAIN sample weights
        import lightgbm as lgb

        m_tr = panel["split_v3"] == "TRAIN"
        m_vf = panel["split_v3"] == "VAL_FIT"
        y_tr_bin = panel.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)
        y_vf_bin = panel.loc[m_vf, "target_sign_up"].to_numpy(dtype=int)
        natr_tr = np.maximum(1e-4, panel.loc[m_tr, "natr_14"].to_numpy(dtype=float) / 100.0)
        ret_tr = np.abs(panel.loc[m_tr, "fwd_return_gross"].to_numpy(dtype=float))
        w_tr = np.clip(ret_tr / natr_tr, 0.25, 3.0)

        mw_lgb = lgb.LGBMClassifier(
            objective="binary",
            n_estimators=260,
            learning_rate=0.025,
            num_leaves=23,
            max_depth=5,
            min_child_samples=40,
            reg_lambda=4.0,
            n_jobs=4,
            random_state=random_state + 33,
            verbose=-1,
        )
        mw_lgb.fit(
            mats.X_train,
            y_tr_bin,
            sample_weight=w_tr,
            eval_X=mats.X_val_fit,
            eval_y=y_vf_bin,
            callbacks=[lgb.early_stopping(30, verbose=False)],
        )
        for nm, arr in [
            ("val_fit", mw_lgb.predict_proba(mats.X_val_fit)[:, 1]),
            ("val_select", mw_lgb.predict_proba(mats.X_val_select)[:, 1]),
            ("holdout", mw_lgb.predict_proba(mats.X_holdout)[:, 1]),
        ]:
            combined_models.setdefault("MagnitudeWeighted_LGBM", {})[nm] = np.column_stack([1.0 - arr, np.zeros_like(arr), arr])

    dae_scores: dict[str, np.ndarray] | None = None
    n_tr_rows = int((panel["split_v3"] == "TRAIN").sum())
    if effective_use_neural and n_tr_rows >= 800:
        neural_out = train_neural_suite_subprocess(mats, panel, seq_len=16)
        combined_models.update(neural_out["models"])
        dae_scores = neural_out["dae_anomaly"]

    # Stage 25: Disjoint information-partitioned independent alpha specialists
    indep_meta: dict[str, dict[str, Any]] = {}
    alpha_pathway_report: dict[str, dict[str, Any]] = {}
    if use_independent_alpha:
        indep_models, indep_meta, alpha_pathway_report = _train_independent_alpha_specialists(
            panel, all_feats, market=spec["market"], random_state=random_state
        )
        combined_models.update(indep_models)

    stacked = fit_meta_stacker_and_correctness_filter(
        combined_models,
        panel,
        dae_scores=dae_scores,
        random_state=random_state,
        regime_conditioned=regime_conditioned_stacker,
        fusion_mode=fusion_mode,
        specialist_meta=indep_meta,
    )
    vs_p = stacked["probs"]["val_select"]
    ho_p = stacked["probs"]["holdout"]
    vs_m = stacked["meta_correct_prob"]["val_select"]
    ho_m = stacked["meta_correct_prob"]["holdout"]

    net_return_profile = _estimate_realistic_net_return_profile(
        panel, mats, stacked["probs"], mq["expected_abs_move_bps"], market=spec["market"], random_state=random_state
    )
    net_return_profile["splits"], realized_cal_meta = _fit_and_apply_realized_net_calibrator(
        panel, net_return_profile["splits"], stacked["probs"], stacked["disagreement"], horizon_bars=int(spec["horizon_bars"]), market=spec["market"]
    )

    df_vs = panel[panel["split_v3"] == "VAL_SELECT"].reset_index(drop=True)
    df_ho = panel[panel["split_v3"] == "LOCKED_HOLDOUT"].reset_index(drop=True)

    adv_vs, _ = _compute_risk_veto_mask(df_vs, vs_p, disagreement=stacked["disagreement"]["val_select"], dae_anomaly=dae_scores["val_select"] if dae_scores else None)
    adv_ho, adv_ctx = _compute_risk_veto_mask(df_ho, ho_p, disagreement=stacked["disagreement"]["holdout"], dae_anomaly=dae_scores["holdout"] if dae_scores else None)

    abs_vs = mq["expected_abs_move_bps"]["val_select"]
    abs_ho = mq["expected_abs_move_bps"]["holdout"]
    dis_vs = stacked["disagreement"]["val_select"]
    dis_ho = stacked["disagreement"]["holdout"]
    dis_p85 = float(np.quantile(dis_vs, 0.85)) if len(dis_vs) >= 20 else 0.25

    econ_gate_meta: dict[str, Any] = {"active": False}
    if use_economic_gate:
        ev_vs, ev_ho, econ_gate_meta = _select_economic_edge_mask(
            df_vs,
            vs_p,
            abs_vs,
            dis_vs,
            df_ho,
            ho_p,
            abs_ho,
            dis_ho,
            min_cov_floor=max(0.25, min_cov_floor),
            net_risk_score_vs=net_return_profile["splits"]["val_select"]["cal_risk_adjusted_net_score" if use_realized_net_calibrator else "risk_adjusted_net_score"] if use_net_return_gate else None,
            net_risk_score_ho=net_return_profile["splits"]["holdout"]["cal_risk_adjusted_net_score" if use_realized_net_calibrator else "risk_adjusted_net_score"] if use_net_return_gate else None,
            use_instrument_aware=use_instrument_aware_gate,
            extrap_flag_vs=net_return_profile["splits"]["val_select"].get("cal_extrap_flag"),
            extrap_flag_ho=net_return_profile["splits"]["holdout"].get("cal_extrap_flag"),
        )
        # SINGLE-STAGE economic decision policy (NO double-gating with buy_thr/sell_thr/meta_thr!)
        thresh_cfg = {
            "buy_thr": 0.5001,
            "sell_thr": 0.5001,
            "meta_thr": 0.0,
            "use_adv": True,
            "allowed_regimes": None,
            "economic_gate": econ_gate_meta,
        }
        keep_vs, keep_ho = ev_vs, ev_ho
        vs_gate = evaluate_acceptance_90_gate(
            df_vs, vs_p, buy_conf_thresh=0.5001, sell_conf_thresh=0.5001, advisory_keep_mask=keep_vs, compute_bootstrap=False,
        )
    else:
        keep_vs, keep_ho = adv_vs, adv_ho
        thresh_cfg, vs_gate = optimize_thresholds_on_val_select(
            df_vs,
            vs_p,
            meta_prob_vs=vs_m,
            advisory_keep_vs=keep_vs,
            min_cov_floor=min_cov_floor,
            objective=selection_objective,
            allow_regime_filter=allow_regime_filter,
        )

    ho_gate = evaluate_acceptance_90_gate(
        df_ho,
        ho_p,
        buy_conf_thresh=thresh_cfg["buy_thr"],
        sell_conf_thresh=thresh_cfg["sell_thr"],
        meta_correct_prob=ho_m if thresh_cfg["meta_thr"] > 0 else None,
        min_meta_prob=thresh_cfg["meta_thr"],
        advisory_keep_mask=keep_ho if thresh_cfg["use_adv"] else None,
        allowed_regimes=thresh_cfg.get("allowed_regimes"),
        compute_bootstrap=True,
    )
    behavior_breakdown = _compute_market_behavior_breakdown(df_ho, ho_p, dis_ho, dis_p85)

    econ_profile_ho = _compute_economic_decision_profile(
        df_ho,
        ho_p,
        abs_ho,
        dis_ho,
        thresh_cfg,
        meta_correct_prob=ho_m if thresh_cfg["meta_thr"] > 0 else None,
        advisory_keep_mask=keep_ho,
        disagree_p85=dis_p85,
    )
    econ_profile_vs = _compute_economic_decision_profile(
        df_vs,
        vs_p,
        abs_vs,
        dis_vs,
        thresh_cfg,
        meta_correct_prob=vs_m if thresh_cfg["meta_thr"] > 0 else None,
        advisory_keep_mask=keep_vs,
        disagree_p85=dis_p85,
    )

    # 5-tier evidence-based conviction evaluation strictly separated on VAL_SELECT & LOCKED_HOLDOUT
    p_up_ho_all = ho_p[:, 2] / np.clip(ho_p[:, 2] + ho_p[:, 0], 1e-9, None)
    p_dn_ho_all = 1.0 - p_up_ho_all
    taken_ho = ((p_up_ho_all >= thresh_cfg["buy_thr"]) & (p_up_ho_all > p_dn_ho_all)) | (
        (p_dn_ho_all >= thresh_cfg["sell_thr"]) & (p_dn_ho_all > p_up_ho_all)
    )
    if thresh_cfg["meta_thr"] > 0:
        taken_ho &= ho_m >= thresh_cfg["meta_thr"]
    if thresh_cfg["use_adv"] and keep_ho is not None:
        taken_ho &= keep_ho
    if thresh_cfg.get("allowed_regimes") is not None and "regime_v2" in df_ho.columns:
        taken_ho &= df_ho["regime_v2"].astype(str).isin(set(thresh_cfg["allowed_regimes"])).to_numpy()

    p_up_vs_all = vs_p[:, 2] / np.clip(vs_p[:, 2] + vs_p[:, 0], 1e-9, None)
    p_dn_vs_all = 1.0 - p_up_vs_all
    taken_vs = ((p_up_vs_all >= thresh_cfg["buy_thr"]) & (p_up_vs_all > p_dn_vs_all)) | (
        (p_dn_vs_all >= thresh_cfg["sell_thr"]) & (p_dn_vs_all > p_up_vs_all)
    )
    if thresh_cfg["meta_thr"] > 0:
        taken_vs &= vs_m >= thresh_cfg["meta_thr"]
    if thresh_cfg["use_adv"] and keep_vs is not None:
        taken_vs &= keep_vs
    if thresh_cfg.get("allowed_regimes") is not None and "regime_v2" in df_vs.columns:
        taken_vs &= df_vs["regime_v2"].astype(str).isin(set(thresh_cfg["allowed_regimes"])).to_numpy()

    eff_exp_cnt = float(stacked.get("effective_expert_count", len(combined_models)))
    reg_rel = stacked.get("regime_expert_reliability") or {}
    conviction_ho = _evaluate_5_tier_conviction(
        df_ho, ho_p, abs_ho, dis_ho, taken_mask=taken_ho, eff_expert_count=eff_exp_cnt, dis_p85=dis_p85, regime_expert_reliability=reg_rel,
    )
    conviction_vs = _evaluate_5_tier_conviction(
        df_vs, vs_p, abs_vs, dis_vs, taken_mask=taken_vs, eff_expert_count=eff_exp_cnt, dis_p85=dis_p85, regime_expert_reliability=reg_rel,
    )
    mc_map_all = stacked.get("marginal_contributions") or {}
    indep_cands = [(k, v) for k, v in mc_map_all.items() if isinstance(v, dict) and v.get("pathway_type") == "INDEPENDENT_ALPHA" and float(v.get("weight", 0.0)) > 0.0]
    best_indep_spec = max(indep_cands, key=lambda kv: float(kv[1].get("loo_brier_delta", -1.0)))[0] if indep_cands else None
    opp_intel_ho = _evaluate_opportunity_intelligence(
        df_ho, ho_p, dis_ho, dis_p85, net_return_profile["splits"]["holdout"],
        taken_mask=taken_ho, conviction_snap=conviction_ho, best_independent_specialist=best_indep_spec, eff_expert_count=eff_exp_cnt,
    )
    opp_intel_vs = _evaluate_opportunity_intelligence(
        df_vs, vs_p, dis_vs, dis_p85, net_return_profile["splits"]["val_select"],
        taken_mask=taken_vs, conviction_snap=conviction_vs, best_independent_specialist=best_indep_spec, eff_expert_count=eff_exp_cnt,
    )

    wf_summary = (
        _evaluate_pre_holdout_walk_forward(
            panel,
            selected_feats,
            horizon_bars=int(spec["horizon_bars"]),
            all_feats=all_feats,
            market=spec["market"],
            regime_conditioned_stacker=regime_conditioned_stacker,
            fusion_mode=fusion_mode,
            selection_objective=selection_objective,
            allow_regime_filter=allow_regime_filter,
            use_economic_gate=use_economic_gate,
            use_independent_alpha=use_independent_alpha,
            use_net_return_gate=use_net_return_gate,
            use_instrument_aware_gate=use_instrument_aware_gate,
            use_realized_net_calibrator=use_realized_net_calibrator,
            min_cov_floor=min_cov_floor,
            random_state=random_state,
        )
        if compute_walk_forward
        else {"available": False}
    )

    # Per-regime holdout breakdown consistent with ho_gate & selective abstention
    regime_breakdown: dict[str, dict[str, Any]] = {}
    for reg_name, reg_info in ho_gate.by_regime.items():
        regime_breakdown[str(reg_name)] = {
            "total": int(reg_info.get("eligible", 0)),
            "resolved_directional": int(reg_info.get("directional", 0)),
            "directional_accuracy_pct": float(reg_info.get("accuracy_pct", 0.0)),
            "net_expectancy_bps": float(reg_info.get("net_expectancy_bps", 0.0)),
        }

    if not compute_walk_forward and intelligence_root is None:
        try:
            _ext_l_dir = _ext_research_dir(intelligence_root)
            _append_realized_outcomes_ledger(
                ext_dir=_ext_l_dir,
                unit_id=spec["unit_id"],
                policy_version=f"eval_{fusion_mode}_cal{int(use_realized_net_calibrator)}",
                data_class="EXTERNAL_CRYPTO" if spec["market"] == "CRYPTO" else ("EXTERNAL_FOREX" if spec["market"] == "FOREX" else str(spec["market"])),
                df_split=df_ho,
                probas=ho_p,
                net_split=net_return_profile["splits"]["holdout"],
                dis_arr=dis_ho,
                dis_p85=dis_p85,
                best_specialist=best_indep_spec,
            )
        except Exception:
            pass

    # Multi-horizon contract output statistics (distinguishing BUY, SELL, NO_TRADE, expected bps)
    ho_exp_bps = mq["expected_bps"]["holdout"]
    return {
        "unit_id": spec["unit_id"],
        "market": spec["market"],
        "data_class": "EXTERNAL_CRYPTO" if spec["market"] == "CRYPTO" else ("EXTERNAL_FOREX" if spec["market"] == "FOREX" else str(spec["market"])),
        "bar_timeframe": spec["target_tf"],
        "horizon_bars": spec["horizon_bars"],
        "forecast_horizon_label": spec["forecast_label"],
        "neural_shadow_enabled": global_neural_enabled,
        "requested_use_neural": bool(use_neural),
        "effective_use_neural": effective_use_neural,
        "dataset_meta": ds_meta,
        "total_features_v4": len(all_feats),
        "selected_features_count": len(selected_feats),
        "top_selected_features": selected_feats[:15],
        "models_trained": sorted(combined_models.keys()),
        "threshold_policy": thresh_cfg,
        "research_val_select_accuracy_pct": vs_gate.directional_accuracy_pct,
        "research_val_select_coverage_pct": vs_gate.directional_coverage_pct,
        "research_val_select_gate": asdict(vs_gate),
        "walk_forward_pre_holdout": wf_summary,
        "locked_holdout_gate": asdict(ho_gate),
        "locked_holdout_regime_breakdown": regime_breakdown,
        "economic_decision_holdout": econ_profile_ho,
        "economic_decision_val_select": econ_profile_vs,
        "economic_gate_meta": econ_gate_meta,
        "fusion_mode": str(fusion_mode),
        "expert_fusion_weights": stacked.get("expert_fusion_weights", {}),
        "effective_expert_count": round(eff_exp_cnt, 3),
        "base_pool_effective_expert_count": stacked.get("base_pool_effective_expert_count", round(eff_exp_cnt, 3)),
        "marginal_contributions": stacked.get("marginal_contributions", {}),
        "active_orthogonal_specialists": stacked.get("active_orthogonal_specialists", []),
        "excluded_experts": stacked.get("excluded_experts", []),
        "alpha_pathway_report": alpha_pathway_report,
        "realistic_net_return_holdout": net_return_profile["summary_holdout"],
        "realized_net_calibration_meta": realized_cal_meta,
        "opportunity_intelligence_holdout": opp_intel_ho,
        "opportunity_intelligence_val_select": opp_intel_vs,
        "best_expert_name": stacked.get("best_expert_name"),
        "best_expert_reliability": stacked.get("best_expert_reliability", {}),
        "regime_expert_reliability": reg_rel,
        "conviction_holdout": conviction_ho,
        "conviction_val_select": conviction_vs,
        "market_behavior_breakdown": behavior_breakdown,
        "mean_abs_expected_move_bps": round(float(np.mean(np.abs(ho_exp_bps))), 2) if len(ho_exp_bps) > 0 else 0.0,
        "risk_veto_advisory_sample": adv_ctx[:2],
    }


# =============================================================================
# AUTONOMOUS EXTERNAL RESEARCH ORCHESTRATOR (SUPERVISED + UNSUPERVISED + RL + CANDIDATES)
# =============================================================================

DEFAULT_EXTERNAL_RESEARCH_POLICY: dict[str, Any] = {
    "version_id": "ext_v8_0001_baseline",
    "top_k_features": 40,
    "natr_barrier_mult": 0.25,
    "use_stage2_confluence": True,
    "regime_conditioned_stacker": False,
    "fusion_mode": "orthogonal_specialist",
    "selection_objective": "accuracy",
    "allow_regime_filter": False,
    "use_economic_gate": True,
    "use_independent_alpha": True,
    "use_net_return_gate": True,
    "use_instrument_aware_gate": True,
    "use_realized_net_calibrator": False,
    "created_at_utc": "2026-12-19T13:30:00+00:00",
    "rationale": "Stage-27 baseline carrying Stage-26 winner (ext_v7_0030_opp_inst_aware_asym_net) to test direct realized-net-return calibration.",
}

PRIORITY_STAGE22_UNIT_IDS: tuple[str, ...] = (
    "FOREX_1H_H4_4H",
    "CRYPTO_1H_H4_4H",
    "FOREX_4H_H3_12H",
    "CRYPTO_15M_H4_1H",
)

EXTERNAL_PUBLIC_UNITS: tuple[dict[str, Any], ...] = tuple(
    spec for spec in MULTI_HORIZON_EXPERIMENTS if spec["market"] in ("CRYPTO", "FOREX")
)

_REGIME_UNSUP_FEATURE_PREFERENCE: tuple[str, ...] = (
    "natr_14",
    "volatility_ratio_14_50",
    "adx_norm_14",
    "chop_14",
    "er_20",
    "rvol_20",
    "struct_hh_hl_score",
    "struct_exhaustion_score",
    "htf_trend_dir",
    "rel_zscore_12",
    "mkt_dispersion_4",
    "s2_mkt_trend_htf_agree",
    "s2_mkt_vol_scaled_mom",
    "of_funding_z72",
    "fx_strength_spread_4",
    "macro_vix_z20",
    "macro_yield_curve_10_2",
)


def _ext_research_dir(intelligence_root: Path | str | None = None) -> Path:
    d = get_intelligence_root(intelligence_root) / "external_research"
    assert_isolated_storage_write(d)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_json(path: Path, payload: Any) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _run_external_unsup_and_rl_pillars(
    *,
    ext_class: str,
    market: str,
    ext_dir: Path,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Reuse existing Unsupervised Discovery & Advisory RL engines on external market panels."""
    from intelligence.quotex.quotex_rl_agent import QuotexRLResearchEngine
    from intelligence.quotex.quotex_unsupervised import QuotexUnsupervisedEngine

    pillar_root = ext_dir / ext_class.lower()
    assert_isolated_storage_write(pillar_root)
    pillar_root.mkdir(parents=True, exist_ok=True)

    try:
        panel, f_cols, meta = build_v4_intelligence_panel(
            market=market,
            base_tf="1h",
            target_tf="1h",
            horizon_bars=4,
            use_stage2_confluence=True,
            intelligence_root=intelligence_root,
            datasets_raw_dir=datasets_raw_dir,
        )
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    # Unsupervised: fit on TRAIN structural/regime features; retain ONLY if OOS validation shows real predictive differences
    unsup_cols = [c for c in _REGIME_UNSUP_FEATURE_PREFERENCE if c in f_cols]
    for c in f_cols:
        if c not in unsup_cols and len(unsup_cols) < 28:
            unsup_cols.append(c)

    unsup_res: dict[str, Any]
    try:
        unsup_eng = QuotexUnsupervisedEngine(research_root=pillar_root)
        unsup_res = unsup_eng.fit_and_discover(
            otc_classification="NON_OTC",
            feature_df=panel,
            feature_cols=unsup_cols,
            split_col="split_v3",
            target_col="target_sign_up",
        )
    except Exception as exc:
        unsup_res = {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    # RL Advisory: evaluate on 1h closed bars using bounded chronological split slices
    rl_res: dict[str, Any]
    try:
        rl_df = panel.copy()
        if "otc_classification" in rl_df.columns:
            rl_df = rl_df.drop(columns=["otc_classification"])
        # Preserve contiguous chronological slices across TRAIN, VAL_FIT & LOCKED_HOLDOUT
        if len(rl_df) > 6000 and "split_v3" in rl_df.columns:
            parts = [rl_df[rl_df["split_v3"] == sp].tail(2000) for sp in ("TRAIN", "VAL_FIT", "LOCKED_HOLDOUT")]
            non_empty = [p for p in parts if not p.empty]
            if non_empty:
                rl_df = pd.concat(non_empty, ignore_index=True).sort_values("timestamp").reset_index(drop=True)
        rl_eng = QuotexRLResearchEngine(research_root=pillar_root)
        spread_bps = float(MARKET_COST_BPS.get(market, 4.0))
        rl_res = rl_eng.train_and_evaluate(
            otc_classification="NON_OTC",
            panel_df=rl_df,
            spread_bps=spread_bps,
            split_col="split_v3",
        )
    except Exception as exc:
        rl_res = {"available": False, "error": f"{type(exc).__name__}: {exc}", "advisory_only": True, "execution_quarantined": True}

    unsup_avail = bool(unsup_res.get("available", False))
    unsup_util = bool(unsup_res.get("cluster_predictive_utility_verified", False))
    unsup_drift = bool(unsup_res.get("structural_change_detected", False))
    unsup_status = (
        "UTILITY_VERIFIED" if unsup_util
        else ("DRIFT_ONLY_NO_PRED_LIFT" if (unsup_avail and unsup_drift) else ("NON_PREDICTIVE_DISCARDED" if unsup_avail else "UNAVAILABLE"))
    )
    # Check whether unsupervised clusters differentiate outcomes BEYOND existing causal regime label
    unsup_vs_causal = "REDUNDANT_WITH_CAUSAL_REGIMES"
    if unsup_util:
        unsup_vs_causal = "ADDS_INCREMENTAL_SIGNAL"
    elif unsup_avail and unsup_drift:
        unsup_vs_causal = "DRIFT_DETECTION_ONLY"

    rl_avail = bool(rl_res.get("available", False))
    rl_imp = bool(rl_res.get("rl_improved_over_baseline", False))
    part_ok = bool(rl_res.get("participation_gate_passed", False))
    eval_pol_acc = rl_res.get("eval_policy_accuracy_pct")
    base_pol_acc = rl_res.get("baseline_accuracy_pct")
    abstain_pct = rl_res.get("eval_abstain_rate_pct", rl_res.get("abstain_rate_pct"))
    rl_status = (
        "RL_REWARD_LIFT_ADVISORY" if rl_imp
        else ("PARTICIPATION_BELOW_FLOOR" if (rl_avail and not part_ok) else ("ADVISORY_ACTIVE" if rl_avail else "INSUFFICIENT_OR_UNAVAILABLE"))
    )
    unk_cnts = unsup_res.get("emerging_unknown_counts") if isinstance(unsup_res.get("emerging_unknown_counts"), dict) else {}

    return {
        "available": True,
        "data_class": ext_class,
        "panel_rows": int(meta.get("total_rows", 0) or 0),
        "feature_count": int(meta.get("feature_count", 0) or 0),
        "unsupervised": {
            "available": unsup_avail,
            "selected_k": unsup_res.get("selected_k"),
            "silhouette_score": unsup_res.get("val_silhouette_gmm"),
            "max_cluster_delta_pp": round(float(unsup_res.get("max_cluster_delta", 0.0) or 0.0) * 100.0, 2),
            "train_val_rate_corr": unsup_res.get("train_val_rate_corr"),
            "structural_drift_score": unsup_res.get("structural_drift_score"),
            "structural_change_detected": unsup_drift,
            "cluster_predictive_utility_verified": unsup_util,
            "clusters_retained_for_supervised": unsup_util,
            "utility_gate_notes": unsup_res.get("utility_gate_notes"),
            "emerging_unknown_counts": unk_cnts,
            "vs_causal_regime_status": unsup_vs_causal,
            "status": unsup_status,
        },
        "rl_advisory": {
            "available": rl_avail,
            "advisory_only": True,
            "execution_quarantined": True,
            "eval_avg_reward": rl_res.get("eval_avg_reward"),
            "baseline_avg_reward": rl_res.get("baseline_avg_reward"),
            "rl_improved_over_baseline": rl_imp,
            "participation_gate_passed": part_ok,
            "eval_min_coverage_gate_pct": rl_res.get("eval_min_coverage_gate_pct", 15.0),
            "eval_policy_accuracy_pct": eval_pol_acc,
            "baseline_accuracy_pct": base_pol_acc,
            "eval_net_expectancy_bps": rl_res.get("eval_net_expectancy_bps"),
            "baseline_net_expectancy_bps": rl_res.get("baseline_net_expectancy_bps"),
            "abstain_rate_pct": abstain_pct,
            "eval_abstain_quality_pct": rl_res.get("eval_abstain_quality_pct"),
            "eval_coverage_pct": rl_res.get("eval_coverage_pct"),
            "fitted_q_used": bool(rl_res.get("fitted_q_active", False)),
            "train_rows": rl_res.get("train_rows"),
            "holdout_rows": rl_res.get("holdout_rows"),
            "rl_reward_vs_accuracy_note": "RL requires >=15% directional participation and reports accuracy/net expectancy independently of reward.",
            "status": rl_status,
        },
    }


def _policy_sig(policy: dict[str, Any]) -> str:
    core = {
        "schema": "v7",
        "top_k_features": int(policy.get("top_k_features", 40)),
        "natr_barrier_mult": round(float(policy.get("natr_barrier_mult", 0.25)), 4),
        "use_stage2_confluence": bool(policy.get("use_stage2_confluence", True)),
        "regime_conditioned_stacker": bool(policy.get("regime_conditioned_stacker", False)),
        "fusion_mode": str(policy.get("fusion_mode", "orthogonal_specialist")),
        "selection_objective": str(policy.get("selection_objective", "accuracy")),
        "allow_regime_filter": bool(policy.get("allow_regime_filter", False)),
        "use_economic_gate": bool(policy.get("use_economic_gate", True)),
        "use_independent_alpha": bool(policy.get("use_independent_alpha", True)),
        "use_net_return_gate": bool(policy.get("use_net_return_gate", False)),
        "use_instrument_aware_gate": bool(policy.get("use_instrument_aware_gate", False)),
        "use_realized_net_calibrator": bool(policy.get("use_realized_net_calibrator", False)),
    }
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def rollback_external_research_policy(
    version_id: str,
    *,
    intelligence_root: Path | str | None = None,
) -> dict[str, Any]:
    """Restore a verified versioned external research candidate snapshot (auto-promotion remains DISABLED)."""
    ext_dir = _ext_research_dir(intelligence_root)
    cand_file = ext_dir / "candidates" / f"{version_id}.json"
    if not cand_file.exists():
        return {"restored": False, "reason": f"Candidate version '{version_id}' not found."}
    snap = json.loads(cand_file.read_text(encoding="utf-8"))
    pol = snap.get("policy")
    exp_hash = str(snap.get("policy_sha256", ""))
    if not isinstance(pol, dict):
        return {"restored": False, "reason": "Corrupted candidate snapshot."}
    actual_hash = hashlib.sha256(json.dumps(pol, sort_keys=True).encode("utf-8")).hexdigest()
    if exp_hash and actual_hash != exp_hash:
        return {"restored": False, "reason": "Candidate SHA-256 verification failed."}
    policy_path = ext_dir / "external_research_policy.json"
    _atomic_json(policy_path, pol)
    return {"restored": True, "active_policy": pol, "auto_promotion_enabled": False}


def get_external_research_telemetry(*, intelligence_root: Path | str | None = None) -> dict[str, Any]:
    """Return persisted public-acquisition & isolated external-research status without touching Quotex ledgers."""
    intel_root = get_intelligence_root(intelligence_root)
    ext_dir = _ext_research_dir(intelligence_root)
    man_path = intel_root / "public_acquisition_manifest.json"
    state_path = ext_dir / "external_research_state.json"
    pol_path = ext_dir / "external_research_policy.json"

    manifest = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {"status": "NOT_YET_ACQUIRED"}
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"status": "IDLE", "cycle_count": 0, "units": {}}
    policy = json.loads(pol_path.read_text(encoding="utf-8")) if pol_path.exists() else dict(DEFAULT_EXTERNAL_RESEARCH_POLICY)
    cands = sorted([p.stem for p in (ext_dir / "candidates").glob("*.json")]) if (ext_dir / "candidates").exists() else []

    from intelligence.data_sources import get_microstructure_availability_summary

    try:
        micro_summary = get_microstructure_availability_summary(intelligence_root=intelligence_root)
    except Exception as exc:
        micro_summary = {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    return {
        "schema_version": "JARVIS-EXT-RESEARCH-v1.0",
        "governance_version": state.get("governance_version", "STAGE29-UNIFIED-v1.1"),
        "outcome_intelligence_version": "STAGE30-OUTCOME-v1.0",
        "quotex_isolated": True,
        "auto_promotion_enabled": False,
        "live_trading_enabled": bool(getattr(settings, "ENABLE_LIVE_TRADING", False)),
        "autonomous_paper_trading_enabled": bool(getattr(settings, "ENABLE_AUTONOMOUS_PAPER_TRADING", False)),
        "neural_shadow_enabled": bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)),
        "risk_governance_snapshot": state.get("risk_governance_snapshot") or _build_centralized_risk_governance_snapshot(),
        "unified_governance_summary": state.get("unified_governance_summary") or {},
        "decision_ledger_summary": state.get("decision_ledger_summary") or {},
        "outcome_intelligence_summary": state.get("outcome_intelligence_summary") or {},
        "microstructure_availability": micro_summary,
        "acquisition_manifest": manifest,
        "active_policy": policy,
        "available_candidates": cands,
        "research_state": state,
    }


_STAGE33_TF_ORDER: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
_PIPELINE_STAGE_ORDER: tuple[str, ...] = (
    "INGESTION",
    "VALIDATION",
    "UNDERSTANDING",
    "REGIME",
    "FEATURES",
    "PREDICTION",
    "CALIBRATION",
    "GOVERNANCE",
    "OUTCOMES",
    "LEARNING",
)


def compute_multi_timeframe_alignment(units_map: dict[str, Any] | None) -> dict[str, Any]:
    """Detect cross-timeframe directional agreement vs conflict per external market track."""
    units_src = units_map if isinstance(units_map, dict) else {}
    by_track: dict[str, dict[str, Any]] = {}
    any_conflict = False
    tracks_compared = 0

    for data_class in ("EXTERNAL_FOREX", "EXTERNAL_CRYPTO"):
        expected_market = "FOREX" if data_class == "EXTERNAL_FOREX" else "CRYPTO"
        t_units: list[dict[str, Any]] = []
        for uid, u in sorted(units_src.items()):
            if not isinstance(u, dict):
                continue
            dc = str(u.get("data_class") or ("EXTERNAL_FOREX" if u.get("market") == "FOREX" else ("EXTERNAL_CRYPTO" if u.get("market") == "CRYPTO" else "")))
            if dc != data_class and str(u.get("market") or "") != expected_market:
                continue
            if u.get("status") == "INSUFFICIENT_OR_UNAVAILABLE":
                continue
            opp = u.get("opportunity_intelligence_holdout") if isinstance(u.get("opportunity_intelligence_holdout"), dict) else {}
            lex = opp.get("latest_decision_explanation") if isinstance(opp.get("latest_decision_explanation"), dict) else {}
            udg = u.get("unified_decision_governance") if isinstance(u.get("unified_decision_governance"), dict) else {}
            p_sup = ((udg.get("pillar_integration_summary") or {}).get("supervised") or {}) if isinstance(udg.get("pillar_integration_summary"), dict) else {}
            raw_sig = str(lex.get("signal") or p_sup.get("signal") or u.get("signal") or "NEUTRAL").upper()
            norm_sig = raw_sig if raw_sig in ("BUY", "SELL") else "NEUTRAL"
            tf = str(u.get("bar_timeframe") or "unknown")
            t_units.append(
                {
                    "unit_id": str(u.get("unit_id") or uid),
                    "bar_timeframe": tf,
                    "forecast_horizon_label": u.get("forecast_horizon_label"),
                    "signal": norm_sig,
                    "directional_probability": lex.get("directional_probability", p_sup.get("p_dir")),
                    "tf_rank": _STAGE33_TF_ORDER.get(tf.lower(), 9999),
                }
            )

        t_units.sort(key=lambda r: (r["tf_rank"], r["unit_id"]))
        if not t_units:
            by_track[data_class] = {
                "data_class": data_class,
                "alignment_state": "UNAVAILABLE",
                "timeframes_compared": [],
                "signals_by_timeframe": {},
                "conflicting_pairs": [],
                "confidence_penalty": 1.0,
            }
            continue

        tracks_compared += 1
        tfs_compared = [r["bar_timeframe"] for r in t_units]
        sig_by_tf = {
            r["bar_timeframe"]: {
                "unit_id": r["unit_id"],
                "signal": r["signal"],
                "directional_probability": r["directional_probability"],
                "horizon": r["forecast_horizon_label"],
            }
            for r in t_units
        }
        directional = [r for r in t_units if r["signal"] in ("BUY", "SELL")]
        buys = [r for r in directional if r["signal"] == "BUY"]
        sells = [r for r in directional if r["signal"] == "SELL"]
        conflicting_pairs: list[dict[str, Any]] = []
        for b in buys:
            for s in sells:
                conflicting_pairs.append(
                    {
                        "unit_a": b["unit_id"],
                        "tf_a": b["bar_timeframe"],
                        "sig_a": "BUY",
                        "unit_b": s["unit_id"],
                        "tf_b": s["bar_timeframe"],
                        "sig_b": "SELL",
                    }
                )

        if conflicting_pairs:
            state_lbl = "CONFLICTING_SIGNALS"
            penalty = round(min(0.60, 0.25 + 0.15 * len(conflicting_pairs)), 3)
            any_conflict = True
        elif len(directional) >= 2 and len(buys) == len(directional):
            state_lbl = "ALIGNED_BULLISH"
            penalty = 0.0
        elif len(directional) >= 2 and len(sells) == len(directional):
            state_lbl = "ALIGNED_BEARISH"
            penalty = 0.0
        elif len(directional) == 1:
            state_lbl = "MIXED_NEUTRAL"
            penalty = 0.25
        else:
            state_lbl = "MIXED_NEUTRAL"
            penalty = 0.50

        by_track[data_class] = {
            "data_class": data_class,
            "alignment_state": state_lbl,
            "timeframes_compared": tfs_compared,
            "signals_by_timeframe": sig_by_tf,
            "conflicting_pairs": conflicting_pairs,
            "confidence_penalty": penalty,
        }

    return {
        "by_track": by_track,
        "any_conflict": any_conflict,
        "tracks_compared": tracks_compared,
    }


def _n_eff_reliability_tier(n_eff: float, *, high_thr: float = 1000.0, mod_thr: float = 250.0, small_thr: float = 30.0) -> str:
    if n_eff >= high_thr:
        return "HIGH_RELIABILITY"
    if n_eff >= mod_thr:
        return "MODERATE"
    if n_eff >= small_thr:
        return "SMALL_SAMPLE"
    return "INSUFFICIENT"


def evaluate_economic_viability_matrix(
    units_map: dict[str, Any] | None,
    outcome_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Honest post-cost economic viability matrix across units and realized regimes (never fabricates edge)."""
    units_src = units_map if isinstance(units_map, dict) else {}
    out_src = outcome_summary if isinstance(outcome_summary, dict) else {}

    by_unit: dict[str, dict[str, Any]] = {}
    tag_counts: dict[str, int] = {}
    drawdown_warning_units: list[str] = []
    viable_units_count = 0

    for uid, u in sorted(units_src.items()):
        if not isinstance(u, dict) or u.get("status") == "INSUFFICIENT_OR_UNAVAILABLE":
            continue
        unit_id = str(u.get("unit_id") or uid)
        opp = u.get("opportunity_intelligence_holdout") if isinstance(u.get("opportunity_intelligence_holdout"), dict) else {}
        lex = opp.get("latest_decision_explanation") if isinstance(opp.get("latest_decision_explanation"), dict) else {}
        di = opp.get("directional_integrity") if isinstance(opp.get("directional_integrity"), dict) else {}
        rcm = u.get("realized_net_calibration_meta") if isinstance(u.get("realized_net_calibration_meta"), dict) else {}
        rnr = u.get("realistic_net_return_holdout") if isinstance(u.get("realistic_net_return_holdout"), dict) else {}
        udg = u.get("unified_decision_governance") if isinstance(u.get("unified_decision_governance"), dict) else {}

        net_1x = float(u["net_expectancy_bps"]) if u.get("net_expectancy_bps") is not None else None
        net_1_5x = float(u["net_expectancy_1_5x_bps"]) if u.get("net_expectancy_1_5x_bps") is not None else None
        net_2x = float(u["net_expectancy_2x_bps"]) if u.get("net_expectancy_2x_bps") is not None else None
        n_eff = float(u.get("effective_independent_n", 0.0) or 0.0)
        res_dir = int(u.get("resolved_directional", 0) or 0)
        rel_tier = _n_eff_reliability_tier(n_eff)

        max_dd = float(u["max_drawdown_pct"]) if u.get("max_drawdown_pct") is not None else None
        pf = float(u["profit_factor"]) if u.get("profit_factor") is not None else None
        adv_bps = float(rnr["mean_expected_adverse_move_bps"]) if rnr.get("mean_expected_adverse_move_bps") is not None else None
        gross_bps = float(rnr["mean_expected_gross_move_bps"]) if rnr.get("mean_expected_gross_move_bps") is not None else None
        dd_warn = bool(max_dd is not None and max_dd >= 50.0)
        if dd_warn:
            drawdown_warning_units.append(unit_id)

        hz_suit = str(lex.get("horizon_suitability") or rnr.get("horizon_suitability") or "UNKNOWN")
        cal_fb = bool(rcm.get("fallback_applied", udg.get("calibration_fallback_applied", False)))
        di_status = str(di.get("status") or udg.get("directional_integrity_status") or "UNKNOWN")
        di_ok = bool(di.get("integrity_ok", di_status not in ("COLLAPSE_RISK_DETECTED",)))
        collapsed_regs = list(di.get("collapsed_regimes") or udg.get("collapsed_regimes") or [])
        active_col = bool(lex.get("active_collapsed_regime", udg.get("active_collapsed_regime", False)))
        di_warn = bool(di_status in ("REGIME_COLLAPSE_WARNING", "COLLAPSE_RISK_DETECTED") or collapsed_regs)

        reg_bd = u.get("regime_breakdown") if isinstance(u.get("regime_breakdown"), dict) else {}
        reg_exps = [
            float(rv["net_expectancy_bps"])
            for rv in reg_bd.values()
            if isinstance(rv, dict) and rv.get("net_expectancy_bps") is not None and int(rv.get("resolved_directional", 0) or 0) >= 30
        ]
        reg_neg_cnt = sum(1 for v in reg_exps if v <= 0.0)
        reg_spread = round(max(reg_exps) - min(reg_exps), 2) if len(reg_exps) >= 2 else None
        reg_unstable = bool((reg_spread is not None and reg_spread >= 20.0) or di_warn)

        if n_eff < 30.0:
            viability_tag = "INSUFFICIENT_SAMPLE"
        elif (not di_ok) or active_col:
            viability_tag = "DIRECTION_COLLAPSED"
        elif cal_fb:
            viability_tag = "CALIBRATION_FALLBACK"
        elif hz_suit == "COST_DOMINATED_HORIZON":
            viability_tag = "COST_DOMINATED"
        elif net_1x is None or net_1x <= 0.0:
            viability_tag = "NEGATIVE_EXPECTANCY"
        elif reg_unstable:
            viability_tag = "REGIME_UNSTABLE"
        elif net_1_5x is not None and net_1_5x <= 0.0:
            viability_tag = "COST_DOMINATED"
        else:
            viability_tag = "VIABLE_RESEARCH_CANDIDATE"
            viable_units_count += 1

        tag_counts[viability_tag] = tag_counts.get(viability_tag, 0) + 1
        by_unit[unit_id] = {
            "unit_id": unit_id,
            "data_class": u.get("data_class"),
            "viability_tag": viability_tag,
            "execution_permitted": False,
            "horizon_suitability": hz_suit,
            "n_eff": round(n_eff, 2),
            "resolved_directional": res_dir,
            "reliability_tier": rel_tier,
            "slippage_stress": {
                "1x_bps": net_1x,
                "1_5x_bps": net_1_5x,
                "2x_bps": net_2x,
                "survives_1_5x": bool(net_1_5x is not None and net_1_5x > 0.0),
                "survives_2x": bool(net_2x is not None and net_2x > 0.0),
                "mean_dynamic_cost_bps": rnr.get("mean_dynamic_cost_bps"),
                "mean_breakeven_cost_mult": rnr.get("mean_breakeven_cost_mult"),
            },
            "tail_risk": {
                "max_drawdown_pct": max_dd,
                "profit_factor": pf,
                "expected_adverse_move_bps": adv_bps,
                "expected_gross_move_bps": gross_bps,
                "adverse_to_gross_ratio": round(adv_bps / gross_bps, 2) if (adv_bps is not None and gross_bps is not None and gross_bps > 0.0) else None,
                "cvar_proxy_bps": round(-abs(adv_bps), 2) if adv_bps is not None else None,
                "cvar_is_proxy": True,
                "drawdown_warning": dd_warn,
            },
            "regime_stability": {
                "regimes_evaluated": len(reg_exps),
                "negative_regimes": reg_neg_cnt,
                "regime_expectancy_spread_bps": reg_spread,
                "collapsed_regimes": collapsed_regs,
                "unstable": reg_unstable,
            },
        }

    by_regime: dict[str, dict[str, Any]] = {}
    reg_outcomes = out_src.get("regime_outcomes") if isinstance(out_src.get("regime_outcomes"), dict) else {}
    for reg_name, rv in sorted(reg_outcomes.items()):
        if not isinstance(rv, dict):
            continue
        cnt = int(rv.get("resolved_count", 0) or 0)
        mean_net = float(rv["mean_actual_net_bps"]) if rv.get("mean_actual_net_bps") is not None else None
        rel_r = _n_eff_reliability_tier(float(cnt), high_thr=250.0, mod_thr=100.0, small_thr=30.0)
        if cnt < 30:
            r_tag = "INSUFFICIENT_SAMPLE"
        elif mean_net is None or mean_net <= 0.0:
            r_tag = "NEGATIVE_EXPECTANCY"
        else:
            r_tag = "VIABLE_RESEARCH_CANDIDATE"
        by_regime[str(reg_name)] = {
            "resolved_count": cnt,
            "accuracy_pct": rv.get("accuracy_pct"),
            "mean_actual_net_bps": mean_net,
            "cal_bias_bps": rv.get("cal_bias_bps"),
            "reliability_tier": rel_r,
            "viability_tag": r_tag,
        }

    if not by_unit:
        overall = "UNAVAILABLE"
    elif viable_units_count > 0:
        overall = "RESEARCH_CANDIDATES_AVAILABLE"
    else:
        overall = "NO_VIABLE_UNITS"

    return {
        "overall_status": overall,
        "execution_permitted": False,
        "units_evaluated": len(by_unit),
        "viable_units_count": viable_units_count,
        "tag_counts": tag_counts,
        "drawdown_warning_units": drawdown_warning_units,
        "by_unit": by_unit,
        "by_regime": by_regime,
    }


def evaluate_cluster_lifecycle(pillars_map: dict[str, Any] | None) -> dict[str, Any]:
    """Classify discovered unsupervised clusters cleanly (retiring non-predictive clusters at alpha_weight=0.0)."""
    p_src = pillars_map if isinstance(pillars_map, dict) else {}
    by_track: dict[str, dict[str, Any]] = {}
    statuses: list[str] = []

    for data_class in ("EXTERNAL_FOREX", "EXTERNAL_CRYPTO"):
        p_blk = p_src.get(data_class) if isinstance(p_src.get(data_class), dict) else {}
        unsup = p_blk.get("unsupervised") if isinstance(p_blk.get("unsupervised"), dict) else {}
        if not unsup or not bool(unsup.get("available", False)):
            by_track[data_class] = {
                "data_class": data_class,
                "lifecycle_status": "UNAVAILABLE",
                "raw_status": "UNAVAILABLE",
                "alpha_weight": 0.0,
                "clusters_treated_as_profitable": False,
                "promotion_approved": False,
                "selected_k": None,
                "silhouette_score": None,
                "max_cluster_delta_pp": None,
                "structural_drift_score": None,
                "structural_change_detected": False,
                "vs_causal_regime_status": None,
                "novelty_unknown_val": 0,
                "retirement_reason": None,
            }
            statuses.append("UNAVAILABLE")
            continue

        raw_st = str(unsup.get("status") or "UNKNOWN")
        verified = bool(unsup.get("cluster_predictive_utility_verified", False))
        retained = bool(unsup.get("clusters_retained_for_supervised", False))
        notes = list(unsup.get("utility_gate_notes") or [])
        if raw_st == "UTILITY_VERIFIED" and verified and retained:
            lc_status = "ACTIVE_VERIFIED"
            ret_reason = None
        elif raw_st == "NON_PREDICTIVE_DISCARDED" or ((not verified) and (notes or raw_st != "EXPERIMENTAL")):
            lc_status = "RETIRED_NON_PREDICTIVE"
            ret_reason = "; ".join(str(n) for n in notes[:3]) or str(unsup.get("vs_causal_regime_status") or raw_st)
        else:
            lc_status = "EXPERIMENTAL"
            ret_reason = None

        statuses.append(lc_status)
        em = unsup.get("emerging_unknown_counts") if isinstance(unsup.get("emerging_unknown_counts"), dict) else {}
        by_track[data_class] = {
            "data_class": data_class,
            "lifecycle_status": lc_status,
            "raw_status": raw_st,
            "alpha_weight": 0.0,
            "clusters_treated_as_profitable": False,
            "promotion_approved": False,
            "selected_k": unsup.get("selected_k"),
            "silhouette_score": unsup.get("silhouette_score"),
            "max_cluster_delta_pp": unsup.get("max_cluster_delta_pp"),
            "train_val_rate_corr": unsup.get("train_val_rate_corr"),
            "structural_drift_score": unsup.get("structural_drift_score"),
            "structural_change_detected": bool(unsup.get("structural_change_detected", False)),
            "vs_causal_regime_status": unsup.get("vs_causal_regime_status"),
            "novelty_unknown_val": int(em.get("combined_unknown_val", 0) or 0),
            "retirement_reason": ret_reason,
        }

    if "ACTIVE_VERIFIED" in statuses:
        overall = "ACTIVE_VERIFIED"
    elif "RETIRED_NON_PREDICTIVE" in statuses:
        overall = "RETIRED_NON_PREDICTIVE"
    elif "EXPERIMENTAL" in statuses:
        overall = "EXPERIMENTAL"
    else:
        overall = "UNAVAILABLE"

    return {
        "overall_status": overall,
        "alpha_weight": 0.0,
        "clusters_treated_as_profitable": False,
        "by_track": by_track,
    }


def evaluate_rl_advisory_economics(outcome_summary: dict[str, Any] | None) -> dict[str, Any]:
    """Compute realistic hypothetical RL advisory reward penalized by tail losses and missed-opportunity regret."""
    out_src = outcome_summary if isinstance(outcome_summary, dict) else {}
    abst = out_src.get("hypothetical_abstention")
    if not isinstance(abst, dict):
        abst = out_src.get("abstention_evaluation") if isinstance(out_src.get("abstention_evaluation"), dict) else {}

    resolved_abst = int(abst.get("resolved_abstentions", 0) or 0)
    saved_loss = float(abst.get("hypothetical_saved_loss_bps_total", 0.0) or 0.0)
    missed_regret = float(abst.get("hypothetical_missed_regret_bps_total", 0.0) or 0.0)
    regret_penalty = round(1.0 * missed_regret, 2)

    unit_outcomes = out_src.get("unit_outcomes") if isinstance(out_src.get("unit_outcomes"), dict) else {}
    neg_unit_means = [
        float(v["mean_actual_net_bps"])
        for v in unit_outcomes.values()
        if isinstance(v, dict) and v.get("mean_actual_net_bps") is not None and float(v["mean_actual_net_bps"]) < 0.0
    ]
    tail_loss_proxy_bps = round(min(neg_unit_means), 2) if neg_unit_means else 0.0
    tail_penalty_bps = round(0.25 * abs(tail_loss_proxy_bps), 2)

    raw_hyp_net = round(saved_loss - missed_regret, 2)
    risk_adj_reward = round(saved_loss - regret_penalty - tail_penalty_bps, 2)
    per_abst_reward = round(risk_adj_reward / float(resolved_abst), 2) if resolved_abst > 0 else None

    if resolved_abst == 0:
        status = "NO_RESOLVED_ABSTENTIONS"
    elif risk_adj_reward > 0.0:
        status = "POSITIVE_HYPOTHETICAL_ADVISORY"
    else:
        status = "NEGATIVE_HYPOTHETICAL_ADVISORY"

    return {
        "status": status,
        "advisory_only": True,
        "execution_authority": False,
        "risk_control_authority": False,
        "model_promotion_authority": False,
        "counterfactual_is_hypothetical": True,
        "mixed_with_execution_pnl": False,
        "label": "HYPOTHETICAL — ADVISORY ONLY (NOT EXECUTION P&L)",
        "resolved_abstentions": resolved_abst,
        "saved_loss_bps_total": round(saved_loss, 2),
        "missed_regret_bps_total": round(missed_regret, 2),
        "regret_penalty_bps": regret_penalty,
        "tail_loss_proxy_bps": tail_loss_proxy_bps,
        "tail_penalty_bps": tail_penalty_bps,
        "raw_hypothetical_net_bps": raw_hyp_net,
        "risk_adjusted_advisory_reward_bps": risk_adj_reward,
        "per_abstention_reward_bps": per_abst_reward,
    }


def build_research_edge_attribution(
    units_map: dict[str, Any] | None,
    outcome_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Honest post-cost economic edge attribution per unit, regime, and instrument.

    Never fabricates positive edge. A subgroup is only included in ``viable_subgroups``
    when BOTH effective sample size >= 30 AND realized post-cost net expectancy > 0.
    """
    units_src = units_map if isinstance(units_map, dict) else {}
    out_src = outcome_summary if isinstance(outcome_summary, dict) else {}

    by_unit: dict[str, dict[str, Any]] = {}
    by_regime: dict[str, dict[str, Any]] = {}
    by_instrument: dict[str, dict[str, Any]] = {}
    viable_subgroups: list[dict[str, Any]] = []
    drag_counts: dict[str, int] = {}

    for uid, u in sorted(units_src.items()):
        if not isinstance(u, dict) or u.get("status") == "INSUFFICIENT_OR_UNAVAILABLE":
            continue
        unit_id = str(u.get("unit_id") or uid)
        opp = u.get("opportunity_intelligence_holdout") if isinstance(u.get("opportunity_intelligence_holdout"), dict) else {}
        lex = opp.get("latest_decision_explanation") if isinstance(opp.get("latest_decision_explanation"), dict) else {}
        di = opp.get("directional_integrity") if isinstance(opp.get("directional_integrity"), dict) else {}
        rcm = u.get("realized_net_calibration_meta") if isinstance(u.get("realized_net_calibration_meta"), dict) else {}
        rnr = u.get("realistic_net_return_holdout") if isinstance(u.get("realistic_net_return_holdout"), dict) else {}
        udg = u.get("unified_decision_governance") if isinstance(u.get("unified_decision_governance"), dict) else {}

        net_1x = float(u["net_expectancy_bps"]) if u.get("net_expectancy_bps") is not None else None
        gross_bps = float(rnr["mean_expected_gross_move_bps"]) if rnr.get("mean_expected_gross_move_bps") is not None else None
        cost_bps = float(rnr["mean_dynamic_cost_bps"]) if rnr.get("mean_dynamic_cost_bps") is not None else None
        adv_bps = float(rnr["mean_expected_adverse_move_bps"]) if rnr.get("mean_expected_adverse_move_bps") is not None else None
        be_mult = float(rnr["mean_breakeven_cost_mult"]) if rnr.get("mean_breakeven_cost_mult") is not None else None
        n_eff = float(u.get("effective_independent_n", 0.0) or 0.0)
        res_dir = int(u.get("resolved_directional", 0) or 0)
        acc_pct = float(u["holdout_accuracy_pct"]) if u.get("holdout_accuracy_pct") is not None else None
        pf = float(u["profit_factor"]) if u.get("profit_factor") is not None else None

        # Exact breakeven cost allowed before net expectancy hits 0 bps
        if net_1x is not None and cost_bps is not None:
            breakeven_cost_bps = round(max(0.0, cost_bps + net_1x), 2)
        elif gross_bps is not None:
            breakeven_cost_bps = round(max(0.0, gross_bps), 2)
        else:
            breakeven_cost_bps = None

        spread_to_gross = (
            round(cost_bps / gross_bps, 3)
            if (cost_bps is not None and gross_bps is not None and gross_bps > 0.0)
            else None
        )

        # Estimate required directional win rate at symmetric gross move + cost friction
        if gross_bps is not None and cost_bps is not None and gross_bps > 0.0:
            wr_needed = min(100.0, max(0.0, (0.5 + cost_bps / (2.0 * gross_bps)) * 100.0))
            if acc_pct is not None:
                gap_pp = round(wr_needed - acc_pct, 1)
                win_rate_note = f"~{wr_needed:.1f}% win rate needed (observed {acc_pct:.1f}%, gap {gap_pp:+.1f}pp)"
            else:
                win_rate_note = f"~{wr_needed:.1f}% win rate needed at gross={gross_bps:.1f}bps, cost={cost_bps:.1f}bps"
        elif be_mult is not None:
            win_rate_note = f"breakeven_cost_mult={be_mult:.2f}x (requires >1.0x for positive post-cost edge)"
        else:
            win_rate_note = "Insufficient gross/cost data for breakeven win-rate estimate"

        hz_suit = str(lex.get("horizon_suitability") or rnr.get("horizon_suitability") or "UNKNOWN")
        cal_fb = bool(rcm.get("fallback_applied", udg.get("calibration_fallback_applied", False)))
        di_status = str(di.get("status") or udg.get("directional_integrity_status") or "UNKNOWN")
        di_ok = bool(di.get("integrity_ok", di_status != "COLLAPSE_RISK_DETECTED"))
        collapsed_regs = list(di.get("collapsed_regimes") or udg.get("collapsed_regimes") or [])
        active_col = bool(lex.get("active_collapsed_regime", udg.get("active_collapsed_regime", False)))
        raw_implied = (net_1x + cost_bps) if (net_1x is not None and cost_bps is not None) else None

        reg_bd = u.get("regime_breakdown") if isinstance(u.get("regime_breakdown"), dict) else {}
        reg_exps = [
            float(rv["net_expectancy_bps"])
            for rv in reg_bd.values()
            if isinstance(rv, dict) and rv.get("net_expectancy_bps") is not None and int(rv.get("resolved_directional", 0) or 0) >= 30
        ]
        reg_spread = round(max(reg_exps) - min(reg_exps), 2) if len(reg_exps) >= 2 else None
        reg_unstable = bool((reg_spread is not None and reg_spread >= 20.0) or collapsed_regs)

        if n_eff < 30.0:
            dom_drag = "INSUFFICIENT_SAMPLE"
        elif (not di_ok) or active_col:
            dom_drag = "DIRECTION_COLLAPSE"
        elif cal_fb:
            dom_drag = "CALIBRATION_FALLBACK"
        elif hz_suit == "COST_DOMINATED_HORIZON" or (spread_to_gross is not None and spread_to_gross >= 0.40):
            dom_drag = "COST_DOMINATED"
        elif raw_implied is not None and raw_implied <= 0.0:
            dom_drag = "NEGATIVE_RAW_EDGE"
        elif net_1x is not None and net_1x <= 0.0 and cost_bps is not None and (net_1x + cost_bps) > 0.0:
            dom_drag = "COST_DOMINATED"
        elif reg_unstable and (net_1x is None or net_1x <= 0.0):
            dom_drag = "REGIME_INSTABILITY"
        elif net_1x is None or net_1x <= 0.0:
            dom_drag = "NEGATIVE_RAW_EDGE"
        else:
            dom_drag = "NONE"

        drag_counts[dom_drag] = drag_counts.get(dom_drag, 0) + 1

        noise_parts: list[str] = []
        signal_parts: list[str] = []
        if cost_bps is not None and cost_bps > 0.0:
            noise_parts.append(f"dynamic_cost={cost_bps:.2f}bps")
        if spread_to_gross is not None and spread_to_gross >= 0.30:
            noise_parts.append(f"spread_to_gross={spread_to_gross:.2f}")
        if adv_bps is not None and gross_bps is not None and gross_bps > 0.0 and adv_bps > gross_bps:
            noise_parts.append(f"adverse_excursion={adv_bps:.1f}bps ({adv_bps / gross_bps:.2f}x gross)")
        if cal_fb:
            noise_parts.append("calibration_fallback_no_gain")
        if collapsed_regs:
            noise_parts.append(f"collapsed_regimes={','.join(collapsed_regs)}")
        if reg_spread is not None and reg_spread >= 20.0:
            noise_parts.append(f"regime_spread={reg_spread:.1f}bps")
        if acc_pct is not None and acc_pct <= 50.0:
            noise_parts.append(f"sub_50_accuracy={acc_pct:.1f}%")

        if gross_bps is not None and cost_bps is not None and gross_bps > 2.0 * cost_bps:
            signal_parts.append(f"gross_gt_2x_cost ({gross_bps:.1f} vs {cost_bps:.1f}bps)")
        if acc_pct is not None and acc_pct > 50.0:
            signal_parts.append(f"above_coinflip_accuracy={acc_pct:.1f}%")
        if n_eff >= 1000.0:
            signal_parts.append(f"high_n_eff={n_eff:.0f}")
        if net_1x is not None and net_1x > 0.0:
            signal_parts.append(f"positive_net_1x={net_1x:+.2f}bps")
        if di_ok and not collapsed_regs:
            signal_parts.append("directional_integrity_ok")
        if not cal_fb and str(rcm.get("independent_cal_eval_status") or "") == "VALIDATED_IMPROVED":
            signal_parts.append("calibration_validated_improved")

        if n_eff >= 30.0 and net_1x is not None and net_1x > 0.0:
            viable_subgroups.append(
                {
                    "scope": "UNIT",
                    "id": unit_id,
                    "n_eff": round(n_eff, 2),
                    "net_expectancy_bps": round(net_1x, 3),
                }
            )

        by_unit[unit_id] = {
            "unit_id": unit_id,
            "data_class": u.get("data_class"),
            "net_expectancy_bps": net_1x,
            "implied_raw_gross_edge_bps": round(raw_implied, 3) if raw_implied is not None else None,
            "mean_expected_gross_move_bps": gross_bps,
            "mean_dynamic_cost_bps": cost_bps,
            "breakeven_cost_bps": breakeven_cost_bps,
            "spread_to_gross_ratio": spread_to_gross,
            "profit_factor": pf,
            "n_eff": round(n_eff, 2),
            "resolved_directional": res_dir,
            "win_rate_needed_note": win_rate_note,
            "dominant_drag_source": dom_drag,
            "noise_components": noise_parts,
            "signal_components": signal_parts,
        }

        # Unit-level instrument breakdown attribution (strictly n_eff-scaled conservative check)
        inst_bd = u.get("instrument_breakdown") if isinstance(u.get("instrument_breakdown"), dict) else {}
        overlap_ratio = (n_eff / float(res_dir)) if (res_dir > 0 and n_eff > 0.0) else 0.0
        for sym, iv in sorted(inst_bd.items()):
            if not isinstance(iv, dict):
                continue
            i_dir = int(iv.get("directional", 0) or 0)
            i_neff = round(i_dir * overlap_ratio, 2) if overlap_ratio > 0.0 else float(i_dir)
            i_net = float(iv["net_expectancy_bps"]) if iv.get("net_expectancy_bps") is not None else None
            i_acc = float(iv["accuracy_pct"]) if iv.get("accuracy_pct") is not None else None
            i_drag = "INSUFFICIENT_SAMPLE" if i_neff < 30.0 else ("NONE" if (i_net is not None and i_net > 0.0) else ("COST_DOMINATED" if (cost_bps is not None and i_net is not None and i_net + cost_bps > 0.0) else "NEGATIVE_RAW_EDGE"))
            key = f"{unit_id}|{sym}"
            by_instrument[key] = {
                "unit_id": unit_id,
                "symbol": str(sym),
                "directional_count": i_dir,
                "estimated_n_eff": i_neff,
                "accuracy_pct": i_acc,
                "net_expectancy_bps": i_net,
                "breakeven_cost_bps": round(max(0.0, (cost_bps or 0.0) + i_net), 2) if (cost_bps is not None and i_net is not None) else None,
                "dominant_drag_source": i_drag,
                "viable": bool(i_neff >= 30.0 and i_net is not None and i_net > 0.0),
            }
            if i_neff >= 30.0 and i_net is not None and i_net > 0.0:
                viable_subgroups.append(
                    {
                        "scope": "INSTRUMENT",
                        "id": key,
                        "n_eff": i_neff,
                        "net_expectancy_bps": round(i_net, 3),
                    }
                )

    # Realized outcome regime attribution
    reg_out = out_src.get("regime_outcomes") if isinstance(out_src.get("regime_outcomes"), dict) else {}
    for reg_name, rv in sorted(reg_out.items()):
        if not isinstance(rv, dict):
            continue
        cnt = int(rv.get("resolved_count", 0) or 0)
        r_net = float(rv["mean_actual_net_bps"]) if rv.get("mean_actual_net_bps") is not None else None
        r_acc = float(rv["accuracy_pct"]) if rv.get("accuracy_pct") is not None else None
        r_bias = float(rv["cal_bias_bps"]) if rv.get("cal_bias_bps") is not None else None
        if cnt < 30:
            r_drag = "INSUFFICIENT_SAMPLE"
        elif r_net is not None and r_net > 0.0:
            r_drag = "NONE"
        elif r_bias is not None and r_bias > 10.0:
            r_drag = "CALIBRATION_FALLBACK"
        else:
            r_drag = "NEGATIVE_RAW_EDGE"
        by_regime[str(reg_name)] = {
            "resolved_count": cnt,
            "accuracy_pct": r_acc,
            "mean_actual_net_bps": r_net,
            "cal_bias_bps": r_bias,
            "dominant_drag_source": r_drag,
            "viable": bool(cnt >= 30 and r_net is not None and r_net > 0.0),
        }
        if cnt >= 30 and r_net is not None and r_net > 0.0:
            viable_subgroups.append(
                {
                    "scope": "REGIME",
                    "id": str(reg_name),
                    "n_eff": float(cnt),
                    "net_expectancy_bps": round(r_net, 3),
                }
            )

    if drag_counts:
        top_drag = sorted(drag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    else:
        top_drag = "INSUFFICIENT_SAMPLE"

    return {
        "available": bool(by_unit or by_regime),
        "execution_permitted": False,
        "dominant_drag_source": top_drag,
        "drag_counts": drag_counts,
        "viable_subgroups_count": len(viable_subgroups),
        "viable_subgroups": viable_subgroups,
        "by_unit": by_unit,
        "by_regime": by_regime,
        "by_instrument": by_instrument,
    }


def build_pipeline_stage_health(digest: dict[str, Any] | None) -> dict[str, Any]:
    """Build explicit 10-stage operational pipeline health vector with blocker codes & remediation hints."""
    d = digest if isinstance(digest, dict) else {}
    tracks = d.get("tracks") if isinstance(d.get("tracks"), dict) else {}
    fx = tracks.get("EXTERNAL_FOREX") if isinstance(tracks.get("EXTERNAL_FOREX"), dict) else {}
    cr = tracks.get("EXTERNAL_CRYPTO") if isinstance(tracks.get("EXTERNAL_CRYPTO"), dict) else {}
    has_fx = bool(fx.get("available", False))
    has_cr = bool(cr.get("available", False))
    has_any_track = has_fx or has_cr

    col = d.get("collector") if isinstance(d.get("collector"), dict) else {}
    col_fresh = str(col.get("freshness_state") or "UNAVAILABLE").upper()
    col_paused = bool(col.get("paused", False))
    col_missing = int(col.get("missing_intervals", 0) or 0)
    col_fails = int(col.get("consecutive_failures", 0) or 0)

    oi = d.get("outcome_intelligence") if isinstance(d.get("outcome_intelligence"), dict) else {}
    dq = oi.get("data_quality_impact") if isinstance(oi.get("data_quality_impact"), dict) else {}
    pq = oi.get("prediction_quality") if isinstance(oi.get("prediction_quality"), dict) else {}
    dec_total = int(oi.get("decisions_total", 0) or 0)
    oi_pending = int(oi.get("pending", 0) or 0)
    oi_unres = int(oi.get("unresolved", 0) or 0)
    oi_mean_net = pq.get("mean_actual_net_bps")

    rg = d.get("risk_governance_snapshot") if isinstance(d.get("risk_governance_snapshot"), dict) else {}
    risk_status = str(rg.get("risk_gate_status") or "UNAVAILABLE")
    risk_reason = str(rg.get("risk_gate_reason") or "")

    s33 = d.get("stage33_intelligence") if isinstance(d.get("stage33_intelligence"), dict) else {}
    mtf = s33.get("multi_timeframe_alignment") if isinstance(s33.get("multi_timeframe_alignment"), dict) else {}
    econ = s33.get("economic_viability") if isinstance(s33.get("economic_viability"), dict) else {}
    cl_lc = s33.get("cluster_lifecycle") if isinstance(s33.get("cluster_lifecycle"), dict) else {}
    n_lc = s33.get("neural_lifecycle") if isinstance(s33.get("neural_lifecycle"), dict) else {}

    def _entry(
        stage: str,
        status: str,
        reason: str,
        *,
        blocker_code: str = "NONE",
        remediation_hint: str = "No action required.",
        ready_for_inference: bool | None = None,
    ) -> dict[str, Any]:
        is_ready = (status == "HEALTHY") if ready_for_inference is None else bool(ready_for_inference)
        return {
            "stage": stage,
            "status": status,
            "reason": reason,
            "blocker_code": blocker_code,
            "remediation_hint": remediation_hint,
            "ready_for_inference": is_ready,
        }

    stages: dict[str, dict[str, Any]] = {}

    # 1. INGESTION
    if col_fresh == "UNAVAILABLE":
        stages["INGESTION"] = _entry(
            "INGESTION", "UNAVAILABLE", "Collector freshness UNAVAILABLE",
            blocker_code="COLLECTOR_NO_DATA",
            remediation_hint="Run a manual Collect Tick or start the background microstructure collector.",
        )
    elif col_paused:
        stages["INGESTION"] = _entry(
            "INGESTION", "STALE", f"Collector paused (freshness={col_fresh})",
            blocker_code="COLLECTOR_PAUSED",
            remediation_hint="Resume the microstructure collector and collect a fresh snapshot tick.",
        )
    elif col_fresh == "STALE":
        stages["INGESTION"] = _entry(
            "INGESTION", "STALE", f"Collector STALE (missing={col_missing}, fails={col_fails})",
            blocker_code="FEED_STALE",
            remediation_hint="Run Collect Tick / Recover Gaps to refresh public Crypto & FX feeds and close missing intervals.",
        )
    elif col_missing > 0 or col_fails > 0 or col_fresh in ("DELAYED", "CACHED"):
        stages["INGESTION"] = _entry(
            "INGESTION", "DEGRADED", f"freshness={col_fresh}, missing={col_missing}, fails={col_fails}",
            blocker_code="FEED_DEGRADED_OR_GAPS",
            remediation_hint="Run Recover Gaps to inspect/backfill missing OHLCV intervals and monitor provider health.",
            ready_for_inference=col_fresh in ("DELAYED", "CACHED") and col_fails == 0,
        )
    else:
        stages["INGESTION"] = _entry("INGESTION", "HEALTHY", f"Collector LIVE (missing={col_missing})")

    # 2. VALIDATION
    bad_rows = (
        int(dq.get("decision_malformed_skipped", 0) or 0)
        + int(dq.get("outcome_malformed_skipped", 0) or 0)
        + int(dq.get("outcome_synthetic_rejected", 0) or 0)
    )
    if (not has_any_track) and dec_total == 0:
        stages["VALIDATION"] = _entry(
            "VALIDATION", "UNAVAILABLE", "No market tracks or decision ledgers present",
            blocker_code="NO_DATASETS",
            remediation_hint="Acquire public datasets before running validation.",
        )
    elif bad_rows > 0 or col_missing > 0:
        stages["VALIDATION"] = _entry(
            "VALIDATION", "DEGRADED", f"bad_or_synth_rejected={bad_rows}, missing_intervals={col_missing}",
            blocker_code="DATA_QUALITY_GAPS",
            remediation_hint="Inspect malformed/synthetic skips and run Recover Gaps to distinguish outages from market closures.",
            ready_for_inference=bad_rows == 0,
        )
    else:
        stages["VALIDATION"] = _entry("VALIDATION", "HEALTHY", "Zero malformed or synthetic records rejected")

    # 3. UNDERSTANDING
    any_conflict = bool(mtf.get("any_conflict", False))
    any_di_warn = bool(fx.get("directional_integrity_warning", False) or cr.get("directional_integrity_warning", False))
    if not has_any_track:
        stages["UNDERSTANDING"] = _entry(
            "UNDERSTANDING", "UNAVAILABLE", "No external tracks evaluated",
            blocker_code="NO_TRACKS",
            remediation_hint="Evaluate external public research tracks to produce cross-timeframe signals.",
        )
    elif any_conflict or any_di_warn:
        stages["UNDERSTANDING"] = _entry(
            "UNDERSTANDING", "DEGRADED", f"mtf_conflict={any_conflict}, dir_integrity_warn={any_di_warn}",
            blocker_code="MTF_CONFLICT_OR_INTEGRITY_WARN",
            remediation_hint="Review conflicting timeframe pairs and apply abstention/confidence penalties until signals align.",
            ready_for_inference=False,
        )
    else:
        stages["UNDERSTANDING"] = _entry("UNDERSTANDING", "HEALTHY", "Cross-timeframe signals aligned without warnings")

    # 4. REGIME
    any_active_col = bool(fx.get("active_collapse", False) or cr.get("active_collapse", False))
    cl_overall = str(cl_lc.get("overall_status") or "UNAVAILABLE")
    if not has_any_track:
        stages["REGIME"] = _entry(
            "REGIME", "UNAVAILABLE", "No external tracks evaluated",
            blocker_code="NO_TRACKS",
            remediation_hint="Evaluate external tracks to populate causal regime diagnostics.",
        )
    elif any_active_col:
        stages["REGIME"] = _entry(
            "REGIME", "BLOCKED", "Active collapsed regime detected",
            blocker_code="ACTIVE_REGIME_COLLAPSE",
            remediation_hint="Remain in abstention mode until the collapsed regime clears on fresh validated bars.",
        )
    elif any_di_warn or cl_overall == "RETIRED_NON_PREDICTIVE":
        stages["REGIME"] = _entry(
            "REGIME", "DEGRADED", f"dir_warn={any_di_warn}, clusters={cl_overall}",
            blocker_code="REGIME_WARNING_OR_RETIRED_CLUSTERS",
            remediation_hint="Keep unsupervised cluster alpha_weight=0.0 and accumulate higher-quality regime observations.",
            ready_for_inference=not any_di_warn,
        )
    else:
        stages["REGIME"] = _entry("REGIME", "HEALTHY", f"Regimes active (clusters={cl_overall})")

    # 5. FEATURES
    track_fresh = [str(t.get("freshness") or "UNAVAILABLE").upper() for t in (fx, cr) if t.get("available")]
    if not has_any_track:
        stages["FEATURES"] = _entry(
            "FEATURES", "UNAVAILABLE", "No feature panels built; Quotex L2 UNAVAILABLE",
            blocker_code="NO_FEATURE_PANELS",
            remediation_hint="Collect external OHLCV/positioning data (keep Quotex OTC strictly isolated).",
        )
    elif all(f == "STALE" for f in track_fresh):
        stages["FEATURES"] = _entry(
            "FEATURES", "STALE", "All active tracks STALE; Quotex L2 UNAVAILABLE_NO_OFFICIAL_INTERFACE",
            blocker_code="FEATURES_STALE",
            remediation_hint="Refresh external Crypto/FX feeds; continue accumulating 1h positioning rows toward 3000 target.",
        )
    elif any(f in ("STALE", "DELAYED", "CACHED", "UNAVAILABLE") for f in track_fresh):
        stages["FEATURES"] = _entry(
            "FEATURES", "DEGRADED", f"freshness={track_fresh}; Quotex L2 UNAVAILABLE",
            blocker_code="FEATURES_PARTIAL_FRESHNESS",
            remediation_hint="Refresh stale external feeds; keep Quotex L2 flagged UNAVAILABLE_NO_OFFICIAL_INTERFACE.",
            ready_for_inference=False,
        )
    else:
        stages["FEATURES"] = _entry("FEATURES", "HEALTHY", "External features LIVE (Quotex L2 isolated/unavailable)")

    # 6. PREDICTION
    tag_counts = econ.get("tag_counts") if isinstance(econ.get("tag_counts"), dict) else {}
    viable_cnt = int(econ.get("viable_units_count", 0) or 0)
    if not has_any_track:
        stages["PREDICTION"] = _entry(
            "PREDICTION", "UNAVAILABLE", "No evaluated prediction units",
            blocker_code="NO_PREDICTION_UNITS",
            remediation_hint="Run research evaluation once eligible historical data is available.",
        )
    elif int(tag_counts.get("DIRECTION_COLLAPSED", 0) or 0) > 0:
        stages["PREDICTION"] = _entry(
            "PREDICTION", "BLOCKED", f"Collapsed units={tag_counts.get('DIRECTION_COLLAPSED')}, viable={viable_cnt}",
            blocker_code="DIRECTION_COLLAPSED_OR_NO_EDGE",
            remediation_hint="Abstain from directional calls; investigate directional skew/cost drag on longer horizons.",
        )
    elif viable_cnt == 0:
        stages["PREDICTION"] = _entry(
            "PREDICTION", "DEGRADED", f"viable=0/{econ.get('units_evaluated', 0)} (cost-dominated/negative/fallback)",
            blocker_code="NO_VIABLE_POST_COST_EDGE",
            remediation_hint="Do not trade negative-expectancy units; focus research on lower-cost horizons and cleaner features.",
            ready_for_inference=False,
        )
    else:
        stages["PREDICTION"] = _entry("PREDICTION", "HEALTHY", f"viable={viable_cnt}/{econ.get('units_evaluated', 0)} (research-only)")

    # 7. CALIBRATION
    fb_units = list(fx.get("calibration_fallback_units") or []) + list(cr.get("calibration_fallback_units") or [])
    if not has_any_track:
        stages["CALIBRATION"] = _entry(
            "CALIBRATION", "UNAVAILABLE", "No calibration diagnostics available",
            blocker_code="NO_CALIBRATION_DATA",
            remediation_hint="Evaluate prediction units with out-of-sample calibration windows first.",
        )
    elif fb_units:
        stages["CALIBRATION"] = _entry(
            "CALIBRATION", "DEGRADED", f"Fallback applied: {','.join(fb_units)}",
            blocker_code="CALIBRATION_FALLBACK_ACTIVE",
            remediation_hint=f"Keep conservative raw/fallback bounds on {','.join(fb_units)} until independent calibration improves MAE/bias.",
            ready_for_inference=False,
        )
    else:
        stages["CALIBRATION"] = _entry("CALIBRATION", "HEALTHY", "Independent calibration validated without fallback")

    # 8. GOVERNANCE
    if risk_status.startswith("BLOCKED"):
        stages["GOVERNANCE"] = _entry(
            "GOVERNANCE", "BLOCKED", f"{risk_status}: {risk_reason}",
            blocker_code="PAPER_RISK_HALTED",
            remediation_hint="Review risk diagnostics; only clear via explicit Authorize Paper-Risk Recovery dialog after resolving breach.",
        )
    elif bool(d.get("execution_permitted", False)):
        stages["GOVERNANCE"] = _entry(
            "GOVERNANCE", "BLOCKED", "Unexpected execution_permitted=True invariant violation",
            blocker_code="EXECUTION_POLICY_VIOLATION",
            remediation_hint="Restore strict read-only research safety flags immediately.",
        )
    else:
        stages["GOVERNANCE"] = _entry("GOVERNANCE", "HEALTHY", f"{risk_status} (ExecPerm=False)")

    # 9. OUTCOMES
    uniq_obs = int(pq.get("unique_resolved_observations", 0) or 0)
    if dec_total == 0 and uniq_obs == 0:
        stages["OUTCOMES"] = _entry(
            "OUTCOMES", "UNAVAILABLE", "Zero governed decisions or resolved observations yet",
            blocker_code="NO_OUTCOMES_YET",
            remediation_hint="Accumulate governed decisions and resolve outcomes after horizons elapse.",
        )
    elif oi_unres > 0 or oi_pending > 0 or (oi_mean_net is not None and float(oi_mean_net) < 0.0):
        stages["OUTCOMES"] = _entry(
            "OUTCOMES", "DEGRADED",
            f"res={oi.get('resolved', 0)}/{dec_total}, pend={oi_pending}, unres={oi_unres}, mean_net={oi_mean_net}bps",
            blocker_code="NEGATIVE_OR_INCOMPLETE_OUTCOMES",
            remediation_hint="Run Outcome Link after horizons elapse; investigate negative realized net expectancy before any research promotion.",
            ready_for_inference=False,
        )
    else:
        stages["OUTCOMES"] = _entry("OUTCOMES", "HEALTHY", f"res={oi.get('resolved', 0)}/{dec_total}, mean_net={oi_mean_net}bps")

    # 10. LEARNING
    n_avail = bool(n_lc.get("available", False))
    n_blockers = list(n_lc.get("blockers") or [])
    if bool(d.get("auto_retrain_enabled", False)) or bool(d.get("auto_promotion_enabled", False)):
        stages["LEARNING"] = _entry(
            "LEARNING", "BLOCKED", "Auto-retrain or auto-promotion unexpectedly enabled",
            blocker_code="AUTO_PROMOTION_POLICY_VIOLATION",
            remediation_hint="Reset auto_retrain_enabled=False and ENABLE_MODEL_AUTO_PROMOTION=False immediately.",
        )
    elif (not n_avail) and uniq_obs == 0:
        stages["LEARNING"] = _entry(
            "LEARNING", "UNAVAILABLE", "No eligible outcomes and neural candidate store empty",
            blocker_code="NEURAL_STORE_EMPTY",
            remediation_hint="Evaluate a real chronological research candidate via candidate_lifecycle (keeping shadow/auto-promo False).",
        )
    elif (not n_avail) or n_blockers or cl_overall == "RETIRED_NON_PREDICTIVE":
        stages["LEARNING"] = _entry(
            "LEARNING", "DEGRADED",
            f"auto_retrain=False; auto_promo=False; clusters={cl_overall}; neural={'READY' if n_avail else 'UNAVAILABLE'}",
            blocker_code="NEURAL_SHADOW_DISABLED_OR_CLUSTERS_RETIRED",
            remediation_hint="Keep ENABLE_NEURAL_SHADOW=False & auto_promotion=False; accumulate positioning & genuine resolved outcomes manually.",
            ready_for_inference=False,
        )
    else:
        stages["LEARNING"] = _entry("LEARNING", "HEALTHY", "Governed manual research lifecycle ready (auto_promo=False)")

    counts: dict[str, int] = {}
    blocked_stages: list[str] = []
    stale_stages: list[str] = []
    top_hints: list[str] = []
    for name in _PIPELINE_STAGE_ORDER:
        st = stages[name]
        k = st["status"]
        counts[k] = counts.get(k, 0) + 1
        if k == "BLOCKED":
            blocked_stages.append(name)
        elif k == "STALE":
            stale_stages.append(name)
        if k in ("BLOCKED", "STALE", "DEGRADED") and len(top_hints) < 4:
            top_hints.append(f"[{name}] {st['remediation_hint']}")

    if counts.get("BLOCKED", 0) > 0:
        overall = "BLOCKED"
    elif counts.get("STALE", 0) > 0:
        overall = "STALE"
    elif counts.get("DEGRADED", 0) > 0:
        overall = "DEGRADED"
    elif counts.get("UNAVAILABLE", 0) == len(_PIPELINE_STAGE_ORDER):
        overall = "UNAVAILABLE"
    elif counts.get("UNAVAILABLE", 0) > 0:
        overall = "DEGRADED"
    else:
        overall = "HEALTHY"

    return {
        "order": list(_PIPELINE_STAGE_ORDER),
        "stages": stages,
        "counts": counts,
        "overall_status": overall,
        "ready_for_inference": (overall == "HEALTHY") and (not blocked_stages) and (not stale_stages),
        "blocked_stages": blocked_stages,
        "stale_stages": stale_stages,
        "top_remediation_hints": top_hints,
    }


def build_external_command_center_digest(*, intelligence_root: Path | str | None = None) -> dict[str, Any]:
    """Read-only normalized Command Center digest over persisted Stage-29/30 external research state.

    Never mutates ledgers, state files, or Quotex OTC artifacts. Preserves strict execution,
    auto-retrain, auto-promotion, and hypothetical-counterfactual isolation invariants.
    """
    tel = get_external_research_telemetry(intelligence_root=intelligence_root)
    state = tel.get("research_state") or {}
    units_map = state.get("units") if isinstance(state.get("units"), dict) else {}
    track_sums = state.get("track_summaries") if isinstance(state.get("track_summaries"), dict) else {}
    pillars_map = state.get("pillars") if isinstance(state.get("pillars"), dict) else {}
    manifest = tel.get("acquisition_manifest") if isinstance(tel.get("acquisition_manifest"), dict) else {}
    watermarks = dict(manifest.get("watermarks") or state.get("last_watermarks") or {})

    micro = tel.get("microstructure_availability") if isinstance(tel.get("microstructure_availability"), dict) else {}
    acc = micro.get("accumulation") if isinstance(micro.get("accumulation"), dict) else {}
    provider_health = dict(micro.get("provider_health") or acc.get("provider_health") or {})
    collector_freshness = str(micro.get("freshness_state") or acc.get("freshness_state") or "UNAVAILABLE")
    collector: dict[str, Any] = {
        "freshness_state": collector_freshness,
        "paused": bool(acc.get("paused", False)),
        "last_successful_collection_utc": acc.get("last_successful_collection_utc"),
        "last_run_utc": acc.get("last_run_utc"),
        "last_successful_age_sec": acc.get("last_successful_age_sec"),
        "backoff_until_utc": acc.get("backoff_until_utc"),
        "missing_intervals": int(acc.get("missing_intervals", 0) or 0),
        "consecutive_failures": int(acc.get("consecutive_failures", 0) or 0),
        "rate_limit_hits": int(acc.get("rate_limit_hits", 0) or 0),
        "batches_collected": int(acc.get("batches_collected", 0) or 0),
        "provider_health": provider_health,
        "quotex_l2_status": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
        "snapshot_is_continuous_history": bool(micro.get("snapshot_is_continuous_history", False)),
    }

    # Always read fresh centralized risk governance snapshot (strictly read-only).
    risk_snap = _build_centralized_risk_governance_snapshot()

    # Reuse persisted Stage-30 summary when present & complete; otherwise compute strictly read-only.
    persisted_oi = tel.get("outcome_intelligence_summary")
    if (
        isinstance(persisted_oi, dict)
        and persisted_oi.get("outcome_intelligence_version")
        and isinstance(persisted_oi.get("link_status_counts"), dict)
        and isinstance(persisted_oi.get("three_pillar_feedback"), dict)
    ):
        outcome_sum = persisted_oi
        outcome_source = "PERSISTED_SUMMARY"
    else:
        outcome_sum = evaluate_decision_to_outcome_intelligence(
            intelligence_root=intelligence_root,
            persist=False,
        )
        outcome_source = "COMPUTED_READ_ONLY"

    lc = outcome_sum.get("link_status_counts") or {}
    abst = dict(outcome_sum.get("abstention_evaluation") or {})
    tp_raw = outcome_sum.get("three_pillar_feedback") or {}
    sup_fb = dict(tp_raw.get("supervised") or {})
    sup_fb["auto_retrain_enabled"] = False
    sup_fb["auto_promotion_enabled"] = False
    unsup_fb = dict(tp_raw.get("unsupervised") or {})
    unsup_fb["cluster_alpha_weight"] = 0.0
    unsup_fb["clusters_treated_as_profitable"] = False
    rl_fb = dict(tp_raw.get("reinforcement_learning") or {})
    rl_fb["advisory_only"] = True
    rl_fb["execution_authority"] = False
    rl_fb["risk_control_authority"] = False
    rl_fb["model_promotion_authority"] = False
    rl_fb["counterfactual_is_hypothetical"] = True

    outcome_intelligence: dict[str, Any] = {
        "available": bool(outcome_sum.get("outcome_intelligence_version")),
        "source": outcome_source,
        "outcome_intelligence_version": str(outcome_sum.get("outcome_intelligence_version", "STAGE30-OUTCOME-v1.0")),
        "evaluated_at_utc": outcome_sum.get("evaluated_at_utc"),
        "counterfactual_is_hypothetical": True,
        "mixed_with_execution_pnl": False,
        "execution_permitted": False,
        "decisions_total": int(outcome_sum.get("decisions_total", 0) or 0),
        "resolved": int(lc.get("RESOLVED", 0) or 0),
        "pending": int(lc.get("PENDING_HORIZON", 0) or 0),
        "unresolved": int(lc.get("UNRESOLVED_MISSING_OUTCOME", 0) or 0),
        "hypothetical_abstention": {
            **abst,
            "counterfactual_is_hypothetical": True,
            "mixed_with_execution_pnl": False,
            "label": "HYPOTHETICAL — NOT EXECUTION P&L",
        },
        "prediction_quality": dict(outcome_sum.get("prediction_quality") or {}),
        "unit_outcomes": dict(outcome_sum.get("unit_outcomes") or {}),
        "regime_outcomes": dict(outcome_sum.get("regime_outcomes") or {}),
        "symbol_outcomes": dict(outcome_sum.get("symbol_outcomes") or {}),
        "data_quality_impact": dict(outcome_sum.get("data_quality_impact") or {}),
        "three_pillar_feedback": {
            "supervised": sup_fb,
            "unsupervised": unsup_fb,
            "reinforcement_learning": rl_fb,
            "auto_retrain_enabled": False,
            "auto_promotion_enabled": False,
            "rl": rl_fb,
            "unsup": unsup_fb,
        },
    }

    _fresh_rank = {"UNAVAILABLE": 4, "STALE": 3, "DELAYED": 2, "CACHED": 1, "LIVE": 0}
    _track_prov_keys: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
        "EXTERNAL_FOREX": (("FX_KRAKEN_L2", "FX_KRAKEN_TRADES"), ("FX_KRAKEN_L2", "FX_KRAKEN_TRADES")),
        "EXTERNAL_CRYPTO": (("CRYPTO_L2", "CRYPTO_TRADES"), ("CRYPTO_L2", "CRYPTO_TRADES", "CRYPTO_POSITIONING")),
    }

    def _resolve_track_freshness(data_class: str, has_units: bool) -> tuple[str, dict[str, str]]:
        primary_keys, all_keys = _track_prov_keys[data_class]
        subset = {k: str(provider_health[k]) for k in all_keys if k in provider_health}
        primary_states = [str(provider_health[k]).upper() for k in primary_keys if k in provider_health]
        if primary_states:
            chosen = max(primary_states, key=lambda s: _fresh_rank.get(s, 4))
            return chosen, subset
        if subset:
            chosen = max((v.upper() for v in subset.values()), key=lambda s: _fresh_rank.get(s, 4))
            return chosen, subset
        return (collector_freshness if has_units else "UNAVAILABLE"), subset

    tracks: dict[str, dict[str, Any]] = {}
    for data_class in ("EXTERNAL_FOREX", "EXTERNAL_CRYPTO"):
        t_units_raw = [
            u for u in units_map.values()
            if isinstance(u, dict) and str(u.get("data_class", "")) == data_class
        ]
        t_units_raw.sort(key=lambda u: str(u.get("unit_id", "")))
        t_sum = track_sums.get(data_class) if isinstance(track_sums.get(data_class), dict) else {}
        p_blk = pillars_map.get(data_class) if isinstance(pillars_map.get(data_class), dict) else {}
        p_unsup = p_blk.get("unsupervised") if isinstance(p_blk.get("unsupervised"), dict) else {}
        p_rl = p_blk.get("rl_advisory") if isinstance(p_blk.get("rl_advisory"), dict) else {}

        unit_summaries: list[dict[str, Any]] = []
        cal_fallback_units: list[str] = []
        di_warn_units: list[str] = []
        active_collapse_units: list[str] = []
        for u in t_units_raw:
            uid = str(u.get("unit_id", ""))
            opp = u.get("opportunity_intelligence_holdout") or {}
            lex = opp.get("latest_decision_explanation") or {}
            di = opp.get("directional_integrity") or {}
            rcm = u.get("realized_net_calibration_meta") or {}
            udg = u.get("unified_decision_governance") or {}
            p_int = udg.get("pillar_integration_summary") or {}
            u_sup = p_int.get("supervised") or {}
            u_unsup = p_int.get("unsupervised") or {}
            u_rl = p_int.get("reinforcement_learning") or {}

            cal_status = str(rcm.get("independent_cal_eval_status") or udg.get("independent_cal_eval_status") or "INSUFFICIENT_EVIDENCE")
            fb_applied = bool(rcm.get("fallback_applied", udg.get("calibration_fallback_applied", False)))
            di_status = str(di.get("status") or udg.get("directional_integrity_status") or "UNKNOWN")
            collapsed_regs = list(di.get("collapsed_regimes") or udg.get("collapsed_regimes") or [])
            di_warning = bool(
                di_status in ("REGIME_COLLAPSE_WARNING", "COLLAPSE_RISK_DETECTED")
                or bool(collapsed_regs)
                or bool(udg.get("regime_collapse_warning", False))
            )
            active_col = bool(lex.get("active_collapsed_regime", False) or udg.get("active_collapsed_regime", False))

            if fb_applied:
                cal_fallback_units.append(uid)
            if di_warning:
                di_warn_units.append(uid)
            if active_col:
                active_collapse_units.append(uid)

            unit_summaries.append(
                {
                    "unit_id": uid,
                    "market": u.get("market"),
                    "bar_timeframe": u.get("bar_timeframe"),
                    "forecast_horizon_label": u.get("forecast_horizon_label"),
                    "data_watermark": u.get("data_watermark"),
                    "updated_at_utc": u.get("updated_at_utc"),
                    "available": True,
                    "latest_observation_timestamp": lex.get("timestamp") or udg.get("observation_timestamp"),
                    "latest_regime": str(lex.get("market_regime") or u_sup.get("market_regime") or "UNKNOWN"),
                    "governed_decision": str(udg.get("unified_decision") or "UNKNOWN"),
                    "governed_reason": str(udg.get("unified_reason") or ""),
                    "calibration_status": cal_status,
                    "calibration_fallback_applied": fb_applied,
                    "directional_integrity_status": di_status,
                    "directional_integrity_warning": di_warning,
                    "active_collapsed_regime": active_col,
                    "collapsed_regimes": collapsed_regs,
                    "net_expectancy_bps": u.get("net_expectancy_bps"),
                    "holdout_accuracy_pct": u.get("holdout_accuracy_pct"),
                    "coverage_pct": u.get("coverage_pct"),
                    "resolved_directional": int(u.get("resolved_directional", 0) or 0),
                    "effective_independent_n": float(u.get("effective_independent_n", 0.0) or 0.0),
                    "execution_permitted": False,
                    "three_pillar_status": {
                        "supervised_signal": u_sup.get("signal", lex.get("signal")),
                        "unsupervised_status": str(u_unsup.get("status") or p_unsup.get("status") or t_sum.get("unsupervised_status") or "UNAVAILABLE"),
                        "unsupervised_cluster_alpha_weight": 0.0,
                        "rl_status": str(u_rl.get("status") or p_rl.get("status") or t_sum.get("rl_advisory_status") or "UNAVAILABLE"),
                        "rl_advisory_only": True,
                        "pillar_agreement_status": str(p_int.get("pillar_agreement_status") or "UNAVAILABLE"),
                    },
                }
            )

        best_uid = str(t_sum.get("best_unit_id") or "")
        primary = next((u for u in unit_summaries if u["unit_id"] == best_uid), None)
        if primary is None and unit_summaries:
            primary = max(unit_summaries, key=lambda u: float(u.get("effective_independent_n") or 0.0))

        freshness, track_prov_health = _resolve_track_freshness(data_class, bool(unit_summaries))
        tracks[data_class] = {
            "data_class": data_class,
            "available": bool(unit_summaries),
            "quotex_isolated": True,
            "execution_permitted": False,
            "freshness": freshness,
            "track_provider_health": track_prov_health,
            "data_watermark": watermarks.get(data_class) or (primary["data_watermark"] if primary else None),
            "acquisition_completed_at_utc": manifest.get("completed_at_utc"),
            "unit_count": len(unit_summaries),
            "best_unit_id": primary["unit_id"] if primary else None,
            "latest_regime": primary["latest_regime"] if primary else "UNAVAILABLE",
            "governed_decision": primary["governed_decision"] if primary else "UNAVAILABLE",
            "governed_reason": primary["governed_reason"] if primary else "",
            "calibration_status": primary["calibration_status"] if primary else "UNAVAILABLE",
            "calibration_fallback_applied": bool(cal_fallback_units),
            "calibration_fallback_units": cal_fallback_units,
            "directional_integrity_warning": bool(di_warn_units),
            "directional_integrity_warning_units": di_warn_units,
            "active_collapse": bool(active_collapse_units),
            "active_collapsed_regime_units": active_collapse_units,
            "net_expectancy_bps": primary["net_expectancy_bps"] if primary else None,
            "effective_independent_n": primary["effective_independent_n"] if primary else 0.0,
            "three_pillar_status": {
                "supervised_status": "READY_RESEARCH_ONLY" if primary else "UNAVAILABLE",
                "unsupervised_status": str(
                    p_unsup.get("status")
                    or t_sum.get("unsupervised_status")
                    or ((primary or {}).get("three_pillar_status") or {}).get("unsupervised_status")
                    or "UNAVAILABLE"
                ),
                "unsupervised_cluster_alpha_weight": 0.0,
                "rl_advisory_status": str(
                    p_rl.get("status")
                    or t_sum.get("rl_advisory_status")
                    or ((primary or {}).get("three_pillar_status") or {}).get("rl_status")
                    or "UNAVAILABLE"
                ),
                "rl_advisory_only": True,
                "auto_retrain_enabled": False,
                "auto_promotion_enabled": False,
            },
            "units": unit_summaries,
        }

    digest: dict[str, Any] = {
        "schema_version": "JARVIS-EXT-COMMAND-CENTER-v1.0",
        "governance_version": str(tel.get("governance_version", "STAGE29-UNIFIED-v1.1")),
        "outcome_intelligence_version": outcome_intelligence["outcome_intelligence_version"],
        "cycle_count": int(state.get("cycle_count", 0) or 0),
        "research_status": str(state.get("status", "IDLE")),
        "updated_at_utc": state.get("updated_at_utc"),
        "read_only": True,
        "quotex_isolated": True,
        "quotex_l2_status": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
        "execution_permitted": False,
        "auto_promotion_enabled": False,
        "auto_retrain_enabled": False,
        "tracks": tracks,
        "unified_governance_summary": dict(tel.get("unified_governance_summary") or {}),
        "decision_ledger_summary": dict(tel.get("decision_ledger_summary") or {}),
        "outcome_intelligence": outcome_intelligence,
        "collector": collector,
        "risk_governance_snapshot": risk_snap,
    }

    # Stage 33/34/35 operational intelligence & honest economic diagnostics (strictly read-only).
    mtf_alignment = compute_multi_timeframe_alignment(units_map)
    econ_viability = evaluate_economic_viability_matrix(units_map, outcome_intelligence)
    edge_attribution = build_research_edge_attribution(units_map, outcome_intelligence)
    failure_diag = diagnose_prediction_failure_categories(units_map, outcome_intelligence)
    feature_linkage = get_feature_linkage_quality_summary(intelligence_root=intelligence_root)
    cluster_lc = evaluate_cluster_lifecycle(pillars_map)
    rl_econ = evaluate_rl_advisory_economics(outcome_intelligence)

    try:
        from neural_intelligence.candidate_lifecycle import get_neural_candidate_lifecycle_summary

        neural_lc = get_neural_candidate_lifecycle_summary()
        if not isinstance(neural_lc, dict):
            raise TypeError("candidate lifecycle summary must be a dict")
    except Exception as exc:
        neural_lc = {
            "available": False,
            "neural_shadow_enabled": bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)),
            "auto_promotion_enabled": bool(getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False)),
            "production_models_modified": False,
            "blockers": [f"candidate_lifecycle unavailable: {type(exc).__name__}"],
        }

    digest["stage33_intelligence"] = {
        "schema_version": "STAGE35-INTEL-v1.2",
        "multi_timeframe_alignment": mtf_alignment,
        "economic_viability": econ_viability,
        "edge_attribution": edge_attribution,
        "failure_category_diagnostics": failure_diag,
        "feature_linkage_quality": feature_linkage,
        "cluster_lifecycle": cluster_lc,
        "rl_advisory_economics": rl_econ,
        "neural_lifecycle": neural_lc,
    }
    pipeline_health = build_pipeline_stage_health(digest)
    digest["stage33_intelligence"]["pipeline_health"] = pipeline_health

    warnings: list[str] = []
    if collector["freshness_state"] in ("STALE", "UNAVAILABLE"):
        warnings.append(f"[FEED_{collector['freshness_state']}] Microstructure collector is {collector['freshness_state']} (missing_intervals={collector['missing_intervals']}).")
    elif collector["missing_intervals"] > 0:
        warnings.append(f"[DATA_GAPS] Collector reports {collector['missing_intervals']} missing intervals.")
    if collector["paused"]:
        warnings.append("[COLLECTOR_PAUSED] Microstructure collector is paused.")
    if collector["consecutive_failures"] > 0:
        warnings.append(f"[COLLECTOR_FAILURES] {collector['consecutive_failures']} consecutive collector failures.")
    if str(risk_snap.get("risk_gate_status") or "").startswith("BLOCKED"):
        warnings.append(f"[RISK_HALT] {risk_snap.get('risk_gate_status')}: {risk_snap.get('risk_gate_reason')}.")
    for dc_k, mtf_r in sorted((mtf_alignment.get("by_track") or {}).items()):
        if mtf_r.get("alignment_state") == "CONFLICTING_SIGNALS":
            warnings.append(f"[MTF_CONFLICT] {dc_k} has conflicting timeframe signals (penalty={mtf_r.get('confidence_penalty')}).")
    for uid, u_ev in sorted((econ_viability.get("by_unit") or {}).items()):
        v_tag = u_ev.get("viability_tag")
        n1 = (u_ev.get("slippage_stress") or {}).get("1x_bps")
        if v_tag == "DIRECTION_COLLAPSED":
            warnings.append(f"[COLLAPSE_RISK] {uid} flagged DIRECTION_COLLAPSED (net_1x={n1}bps).")
        elif v_tag == "CALIBRATION_FALLBACK":
            warnings.append(f"[CAL_FALLBACK] {uid} using calibration fallback (net_1x={n1}bps).")
        elif v_tag in ("NEGATIVE_EXPECTANCY", "COST_DOMINATED"):
            warnings.append(f"[NEGATIVE_EDGE] {uid} is {v_tag} (net_1x={n1}bps).")
        elif v_tag == "INSUFFICIENT_SAMPLE":
            warnings.append(f"[SMALL_SAMPLE] {uid} has insufficient N_eff={u_ev.get('n_eff')}.")
        elif u_ev.get("reliability_tier") == "SMALL_SAMPLE":
            warnings.append(f"[SMALL_SAMPLE] {uid} reliability is SMALL_SAMPLE (N_eff={u_ev.get('n_eff')}).")
    for tc_k, tr in sorted(tracks.items()):
        if tr.get("directional_integrity_warning"):
            warnings.append(f"[DIR_INTEGRITY] {tc_k} warning on {','.join(tr.get('directional_integrity_warning_units') or [])}.")
    if cluster_lc.get("overall_status") == "RETIRED_NON_PREDICTIVE":
        warnings.append("[CLUSTERS_RETIRED] Unsupervised clusters retired as non-predictive (alpha_weight=0.0).")
    for blk in (neural_lc.get("blockers") or [])[:3]:
        warnings.append(f"[NEURAL_LIFECYCLE] {blk}")
    digest["warnings"] = warnings
    return digest


def get_feature_linkage_quality_summary(*, intelligence_root: Path | str | None = None) -> dict[str, Any]:
    """Strictly read-only Stage-35 feature-schema linkage quality audit (never creates dirs or mutates ledgers)."""
    ext_dir = get_intelligence_root(intelligence_root) / "external_research"
    out_path = ext_dir / "realized_outcomes_ledger.jsonl"
    dec_path = ext_dir / "unified_decisions_ledger.jsonl"
    lnk_path = ext_dir / "decision_outcome_links.jsonl"
    vec_path = ext_dir / "feature_vectors_store.jsonl"
    contract_ver, _build_fn, validate_fn = _load_feature_provenance_api()
    expected_schema = str(FEATURE_SCHEMA_V2_VERSION) if "FEATURE_SCHEMA_V2_VERSION" in globals() else "FEATURES-v2.0.0"
    try:
        from neural_intelligence.contracts import FEATURE_SCHEMA_V2_VERSION as _fsv2
        expected_schema = str(_fsv2)
    except Exception:
        pass

    if not out_path.exists() and not dec_path.exists() and not vec_path.exists():
        return {
            "available": False,
            "contract_version": contract_ver,
            "expected_schema_version": expected_schema,
            "total_outcome_rows": 0,
            "legacy_unversioned_rows": 0,
            "v2_linked_rows": 0,
            "incompatible_schema_rows": 0,
            "malformed_feature_rows": 0,
            "duplicate_feature_rows": 0,
            "future_leakage_rejected": 0,
            "vector_store_records": 0,
            "completeness_pct": 0.0,
            "linkage_status": "UNAVAILABLE",
            "decisions_v2_linked": 0,
            "links_v2_linked": 0,
            "historical_rows_preserved": True,
        }

    # Load companion vector store read-only
    vec_map: dict[str, dict[str, Any]] = {}
    if vec_path.exists():
        v_rows, _ = _read_jsonl_bounded(vec_path, max_lines=50000)
        for vr in v_rows:
            vid = str(vr.get("feature_vector_id") or "")
            if vid:
                vec_map[vid] = vr

    out_rows, out_bad = _read_jsonl_bounded(out_path, max_lines=50000) if out_path.exists() else ([], 0)
    dec_rows, _ = _read_jsonl_bounded(dec_path, max_lines=50000) if dec_path.exists() else ([], 0)
    lnk_rows, _ = _read_jsonl_bounded(lnk_path, max_lines=50000) if lnk_path.exists() else ([], 0)

    legacy_unv = 0
    v2_linked = 0
    incompat = 0
    malformed = int(out_bad)
    dup_feat = 0
    future_leak = 0
    seen_vec_ids: set[str] = set()
    seen_rks: set[str] = set()

    for rec in out_rows:
        rk = str(rec.get("record_key") or "")
        if rk and rk in seen_rks:
            dup_feat += 1
            continue
        if rk:
            seen_rks.add(rk)
        pt = rec.get("prediction_time") if isinstance(rec.get("prediction_time"), dict) else {}
        fp = rec.get("feature_provenance") if isinstance(rec.get("feature_provenance"), dict) else None
        f_schema = (fp or {}).get("feature_schema_version") or rec.get("feature_schema_version") or pt.get("feature_schema_version")
        f_vec_id = (fp or {}).get("feature_vector_id") or rec.get("feature_vector_id") or pt.get("feature_vector_id")
        f_ts = (fp or {}).get("feature_timestamp_utc") or rec.get("feature_timestamp_utc") or pt.get("feature_timestamp_utc")
        obs_ts = pt.get("timestamp_utc")

        if f_schema is None and fp is None and not f_vec_id:
            legacy_unv += 1
            continue
        if str(f_schema) != expected_schema:
            incompat += 1
            continue
        if f_ts and obs_ts:
            try:
                if pd.to_datetime(f_ts, utc=True) > pd.to_datetime(obs_ts, utc=True):
                    future_leak += 1
                    continue
            except Exception:
                malformed += 1
                continue
        if f_vec_id and f_vec_id in seen_vec_ids:
            dup_feat += 1
        vec_rec = vec_map.get(str(f_vec_id or ""))
        vec_vals = vec_rec.get("feature_values") if isinstance(vec_rec, dict) else None
        if fp is not None and validate_fn is not None:
            v_chk = validate_fn(fp, vector_values=vec_vals)
            if not bool(v_chk.get("ok", False)):
                if not bool(v_chk.get("point_in_time_ok", True)):
                    future_leak += 1
                elif not bool(v_chk.get("schema_compatible", True)):
                    incompat += 1
                else:
                    malformed += 1
                continue
        if not f_vec_id or (fp is not None and vec_vals is None and fp.get("vector_store_ref") == "feature_vectors_store.jsonl"):
            malformed += 1
            continue
        v2_linked += 1
        seen_vec_ids.add(str(f_vec_id))

    total_out = len(out_rows)
    completeness = round((v2_linked / float(total_out)) * 100.0, 2) if total_out > 0 else 0.0
    if total_out == 0:
        status = "UNAVAILABLE"
    elif v2_linked == 0:
        status = "LEGACY_ONLY_NO_V2_RECORDS"
    elif v2_linked < total_out:
        status = "PARTIAL_V2_LINKED"
    else:
        status = "COMPLETE_V2_LINKED"

    dec_v2 = sum(1 for r in dec_rows if str(r.get("feature_schema_version") or "") == expected_schema and bool(r.get("feature_vector_id")))
    lnk_v2 = sum(1 for r in lnk_rows if str(r.get("feature_schema_version") or "") == expected_schema and bool(r.get("feature_vector_id")))

    return {
        "available": True,
        "contract_version": contract_ver,
        "expected_schema_version": expected_schema,
        "total_outcome_rows": total_out,
        "legacy_unversioned_rows": legacy_unv,
        "v2_linked_rows": v2_linked,
        "incompatible_schema_rows": incompat,
        "malformed_feature_rows": malformed,
        "duplicate_feature_rows": dup_feat,
        "future_leakage_rejected": future_leak,
        "vector_store_records": len(vec_map),
        "completeness_pct": completeness,
        "linkage_status": status,
        "decisions_v2_linked": dec_v2,
        "links_v2_linked": lnk_v2,
        "historical_rows_preserved": True,
    }


def diagnose_prediction_failure_categories(
    units_map: dict[str, Any] | None,
    outcome_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Honest root-cause breakdown & mitigation status for COST_DOMINATED, CALIBRATION_FALLBACK, and DIRECTION_COLLAPSED."""
    ea = build_research_edge_attribution(units_map, outcome_summary)
    by_unit = ea.get("by_unit") or {}
    units_src = units_map if isinstance(units_map, dict) else {}

    buckets: dict[str, list[dict[str, Any]]] = {
        "COST_DOMINATED": [],
        "CALIBRATION_FALLBACK": [],
        "DIRECTION_COLLAPSED": [],
    }
    for uid, row in sorted(by_unit.items()):
        cat = str(row.get("dominant_drag_source") or "")
        if cat == "DIRECTION_COLLAPSE":
            cat = "DIRECTION_COLLAPSED"
        if cat not in buckets:
            continue
        u_raw = units_src.get(uid) if isinstance(units_src.get(uid), dict) else {}
        opp = u_raw.get("opportunity_intelligence_holdout") if isinstance(u_raw.get("opportunity_intelligence_holdout"), dict) else {}
        di = opp.get("directional_integrity") if isinstance(opp.get("directional_integrity"), dict) else {}
        rcm = u_raw.get("realized_net_calibration_meta") if isinstance(u_raw.get("realized_net_calibration_meta"), dict) else {}
        if cat == "COST_DOMINATED":
            root = (
                f"Dynamic cost ({row.get('mean_dynamic_cost_bps')}bps) consumes "
                f"{(row.get('spread_to_gross_ratio') or 0) * 100:.1f}% of expected gross move "
                f"({row.get('mean_expected_gross_move_bps')}bps); {row.get('win_rate_needed_note')}."
            )
            mitigation = "ABSTAIN_ACTIVE — research longer lower-friction horizons or higher-conviction filtering; do not lower cost assumptions."
        elif cat == "CALIBRATION_FALLBACK":
            eval_m = rcm.get("independent_cal_eval_metrics") or {}
            root = (
                f"Independent calibration produced no MAE/bias gain over raw estimates "
                f"(status={rcm.get('independent_cal_eval_status')}, raw_mae={eval_m.get('raw_mae_bps')}, cal_mae={eval_m.get('cal_mae_bps')})."
            )
            mitigation = "FALLBACK_TO_RAW_BOUNDS_ACTIVE — accumulate versioned FEATURES-v2.0.0 linked outcomes before re-evaluating calibrator."
        else:
            collapsed = list(di.get("collapsed_regimes") or [])
            root = (
                f"Directional skew/collapse detected (status={di.get('status')}, "
                f"skew_ratio={di.get('skew_ratio')}, collapsed_regimes={collapsed})."
            )
            mitigation = "FAIL_CLOSED_ABSTAIN_ACTIVE — inspect class/regime balance; never relax directional integrity thresholds."
        buckets[cat].append(
            {
                "unit_id": uid,
                "net_expectancy_bps": row.get("net_expectancy_bps"),
                "n_eff": row.get("n_eff"),
                "root_cause": root,
                "mitigation_status": mitigation,
                "execution_permitted": False,
            }
        )

    return {
        "available": bool(by_unit),
        "execution_permitted": False,
        "labels_or_thresholds_relaxed": False,
        "counts": {k: len(v) for k, v in buckets.items()},
        "categories": buckets,
        "summary_line": (
            f"COST={len(buckets['COST_DOMINATED'])} • "
            f"CAL_FB={len(buckets['CALIBRATION_FALLBACK'])} • "
            f"COLLAPSE={len(buckets['DIRECTION_COLLAPSED'])}"
        ),
    }


def run_operational_intelligence_pipeline(
    *,
    run_gap_recovery: bool = False,
    run_outcome_link: bool = True,
    run_neural_eval: bool = False,
    intelligence_root: Path | str | None = None,
) -> dict[str, Any]:
    """Orchestrate bounded operational pipeline steps using existing engines (zero training/auto-promote/live-exec)."""
    t0 = time.perf_counter()
    steps: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    # 1. Optional bounded gap recovery (never touches QUOTEX/NSE; never fabricates L2)
    if run_gap_recovery:
        try:
            from intelligence.data_sources import recover_missing_market_data_gaps

            gr = recover_missing_market_data_gaps(intelligence_root=intelligence_root)
            steps["gap_recovery"] = {
                "executed": True,
                "status": str(gr.get("status", "UNKNOWN")),
                "recovered_bars_total": int(gr.get("recovered_bars_total", 0) or 0),
                "gaps_remaining_total": int(gr.get("gaps_remaining_total", 0) or 0),
                "quotex_isolated": bool(gr.get("quotex_isolated", True)),
            }
        except Exception as exc:
            msg = f"gap_recovery: {type(exc).__name__}: {exc}"
            errors.append(msg)
            steps["gap_recovery"] = {"executed": True, "status": "FAILED", "error": msg, "quotex_isolated": True}
    else:
        steps["gap_recovery"] = {"executed": False, "status": "SKIPPED_DISABLED"}

    # 2. Optional decision-to-outcome link refresh (persists only when enabled; read-only digest otherwise)
    if run_outcome_link:
        try:
            oi_res = evaluate_decision_to_outcome_intelligence(
                intelligence_root=intelligence_root,
                persist=True,
            )
            lc = oi_res.get("link_status_counts") or {}
            steps["outcome_link"] = {
                "executed": True,
                "status": "COMPLETED",
                "decisions_total": int(oi_res.get("decisions_total", 0) or 0),
                "resolved": int(lc.get("RESOLVED", 0) or 0),
                "pending": int(lc.get("PENDING_HORIZON", 0) or 0),
                "unresolved": int(lc.get("UNRESOLVED_MISSING_OUTCOME", 0) or 0),
                "new_links_appended": int(oi_res.get("new_links_appended", 0) or 0),
            }
        except Exception as exc:
            msg = f"outcome_link: {type(exc).__name__}: {exc}"
            errors.append(msg)
            steps["outcome_link"] = {"executed": True, "status": "FAILED", "error": msg}
    else:
        steps["outcome_link"] = {"executed": False, "status": "SKIPPED_DISABLED"}

    # 3. Optional real research neural candidate evaluation (never enables shadow/auto-promote)
    if run_neural_eval:
        try:
            from neural_intelligence.candidate_lifecycle import evaluate_real_research_neural_candidate

            ne = evaluate_real_research_neural_candidate(intelligence_root=intelligence_root)
            steps["neural_eval"] = {
                "executed": True,
                "status": str(ne.get("status", "UNKNOWN")) if isinstance(ne, dict) else "COMPLETED",
                "candidate_id": ne.get("candidate_id") if isinstance(ne, dict) else None,
                "auto_promotion_enabled": False,
                "neural_shadow_enabled": False,
            }
        except Exception as exc:
            msg = f"neural_eval: {type(exc).__name__}: {exc}"
            errors.append(msg)
            steps["neural_eval"] = {
                "executed": True,
                "status": "FAILED_OR_UNAVAILABLE",
                "error": msg,
                "auto_promotion_enabled": False,
                "neural_shadow_enabled": False,
            }
    else:
        steps["neural_eval"] = {"executed": False, "status": "SKIPPED_DISABLED"}

    # 4. Always refresh strictly read-only digest & stage health
    try:
        digest = build_external_command_center_digest(intelligence_root=intelligence_root)
        steps["digest"] = {"executed": True, "status": "COMPLETED"}
    except Exception as exc:
        msg = f"digest: {type(exc).__name__}: {exc}"
        errors.append(msg)
        digest = {}
        steps["digest"] = {"executed": True, "status": "FAILED", "error": msg}

    ph = ((digest.get("stage33_intelligence") or {}).get("pipeline_health")) or {}
    if errors and not digest:
        overall_status = "FAILED"
    elif errors:
        overall_status = "PARTIAL"
    else:
        overall_status = "COMPLETED"

    return {
        "schema_version": "STAGE34-PIPELINE-v1.0",
        "status": overall_status,
        "ran_at_utc": datetime.now(UTC).isoformat(),
        "duration_s": round(time.perf_counter() - t0, 3),
        "training_triggered": False,
        "auto_retrain_enabled": False,
        "auto_promotion_enabled": False,
        "execution_permitted": False,
        "quotex_isolated": True,
        "steps": steps,
        "errors": errors,
        "pipeline_overall_status": ph.get("overall_status", "UNAVAILABLE"),
        "ready_for_inference": bool(ph.get("ready_for_inference", False)),
        "blocked_stages": list(ph.get("blocked_stages") or []),
        "stale_stages": list(ph.get("stale_stages") or []),
        "digest": digest,
    }


def _format_unit_record(
    spec: dict[str, Any],
    ext_class: str,
    wm_track: str,
    policy: dict[str, Any],
    res: dict[str, Any],
    *,
    global_neural_enabled: bool,
    effective_use_neural: bool,
    cache_reused: bool = False,
    updated_at_utc: str | None = None,
) -> dict[str, Any]:
    """Serialize unit evaluation telemetry consistently across baseline and candidate stages."""
    ho = res["locked_holdout_gate"]
    vs = res.get("research_val_select_gate") or {}
    return {
        "unit_id": spec["unit_id"],
        "data_class": ext_class,
        "market": spec["market"],
        "bar_timeframe": spec["target_tf"],
        "forecast_horizon_label": spec["forecast_label"],
        "data_watermark": wm_track,
        "policy_sig": _policy_sig(policy),
        "policy_version": policy["version_id"],
        "neural_shadow_enabled": global_neural_enabled,
        "effective_use_neural": effective_use_neural,
        "total_rows": int(res["dataset_meta"]["total_rows"]),
        "feature_count": int(res["total_features_v4"]),
        "selected_features": int(res["selected_features_count"]),
        "top_selected_features": res["top_selected_features"][:8],
        "models_trained": res["models_trained"],
        "val_select_accuracy_pct": res["research_val_select_accuracy_pct"],
        "val_select_coverage_pct": res.get("research_val_select_coverage_pct", vs.get("directional_coverage_pct", 0.0)),
        "val_select_expectancy_bps": vs.get("net_expectancy_bps", 0.0),
        "val_select_directional": vs.get("resolved_directional_count", 0),
        "val_select_ece": vs.get("ece_directional", 0.0),
        "val_select_binary_brier": vs.get("binary_brier_score", 0.25),
        "holdout_accuracy_pct": ho["directional_accuracy_pct"],
        "buy_accuracy_pct": ho["buy_accuracy_pct"],
        "sell_accuracy_pct": ho["sell_accuracy_pct"],
        "buy_count": ho["buy_count"],
        "sell_count": ho["sell_count"],
        "resolved_directional": ho["resolved_directional_count"],
        "effective_independent_n": ho.get("effective_independent_n", float(ho["resolved_directional_count"])),
        "unique_timestamps_called": ho.get("unique_timestamps_called", ho["resolved_directional_count"]),
        "coverage_pct": ho["directional_coverage_pct"],
        "abstention_rate_pct": ho.get("abstention_rate_pct", round(100.0 - float(ho["directional_coverage_pct"]), 2)),
        "brier": ho["brier_score"],
        "binary_brier": ho.get("binary_brier_score", 0.25),
        "ece": ho["ece_directional"],
        "net_expectancy_bps": ho["net_expectancy_bps"],
        "net_expectancy_1_5x_bps": ho.get("net_expectancy_1_5x_bps", ho["net_expectancy_bps"]),
        "net_expectancy_2x_bps": ho.get("net_expectancy_2x_bps", ho["net_expectancy_bps"]),
        "profit_factor": ho.get("profit_factor", 1.0),
        "max_drawdown_pct": ho.get("max_drawdown_pct", 0.0),
        "wilson_ci_95_pct": ho["wilson_ci_95_pct"],
        "dependence_aware_ci_95_pct": ho.get("dependence_aware_ci_95_pct") or ho["wilson_ci_95_pct"],
        "non_overlapping_directional_count": ho.get("non_overlapping_directional_count", 0),
        "non_overlapping_accuracy_pct": ho.get("non_overlapping_accuracy_pct", 0.0),
        "walk_forward_pre_holdout": res.get("walk_forward_pre_holdout", {"available": False}),
        "regime_breakdown": res["locked_holdout_regime_breakdown"],
        "instrument_breakdown": ho.get("by_instrument", {}),
        "economic_decision_holdout": res.get("economic_decision_holdout", {"available": False}),
        "economic_decision_val_select": res.get("economic_decision_val_select", {"available": False}),
        "fusion_mode": res.get("fusion_mode", "logistic"),
        "expert_fusion_weights": res.get("expert_fusion_weights", {}),
        "effective_expert_count": res.get("effective_expert_count", 0.0),
        "base_pool_effective_expert_count": res.get("base_pool_effective_expert_count", res.get("effective_expert_count", 0.0)),
        "marginal_contributions": res.get("marginal_contributions", {}),
        "active_orthogonal_specialists": res.get("active_orthogonal_specialists", []),
        "excluded_experts": res.get("excluded_experts", []),
        "alpha_pathway_report": res.get("alpha_pathway_report", {}),
        "realistic_net_return_holdout": res.get("realistic_net_return_holdout", {}),
        "realized_net_calibration_meta": res.get("realized_net_calibration_meta", {"fitted": False}),
        "opportunity_intelligence_holdout": res.get("opportunity_intelligence_holdout", {"available": False}),
        "opportunity_intelligence_val_select": res.get("opportunity_intelligence_val_select", {"available": False}),
        "best_expert_name": res.get("best_expert_name"),
        "best_expert_reliability": res.get("best_expert_reliability", {}),
        "regime_expert_reliability": res.get("regime_expert_reliability", {}),
        "conviction_holdout": res.get("conviction_holdout", {"available": False}),
        "conviction_val_select": res.get("conviction_val_select", {"available": False}),
        "market_behavior_breakdown": res.get("market_behavior_breakdown", {}),
        "buy_sell_acc_diff_pp": round(float(ho["buy_accuracy_pct"]) - float(ho["sell_accuracy_pct"]), 2),
        "threshold_policy": res.get("threshold_policy", {}),
        "cache_reused": bool(cache_reused),
        "updated_at_utc": updated_at_utc or datetime.now(UTC).isoformat(),
    }


def _eval_unit_with_policy(
    spec: dict[str, Any],
    policy: dict[str, Any],
    *,
    effective_use_neural: bool,
    compute_walk_forward: bool,
    random_state: int,
    intelligence_root: Path | str | None,
    datasets_raw_dir: Path | str | None,
) -> dict[str, Any]:
    return evaluate_separated_market_horizon_unit(
        spec,
        use_neural=effective_use_neural,
        use_feature_selection=True,
        use_stage2_confluence=bool(policy.get("use_stage2_confluence", True)),
        top_k_features=int(policy.get("top_k_features", 62)),
        natr_barrier_mult=float(policy.get("natr_barrier_mult", 0.25)),
        regime_conditioned_stacker=bool(policy.get("regime_conditioned_stacker", False)),
        fusion_mode=str(policy.get("fusion_mode", "logistic")),
        selection_objective=str(policy.get("selection_objective", "accuracy")),
        allow_regime_filter=bool(policy.get("allow_regime_filter", False)),
        use_economic_gate=bool(policy.get("use_economic_gate", False)),
        use_independent_alpha=bool(policy.get("use_independent_alpha", False)),
        use_net_return_gate=bool(policy.get("use_net_return_gate", False)),
        use_instrument_aware_gate=bool(policy.get("use_instrument_aware_gate", False)),
        use_realized_net_calibrator=bool(policy.get("use_realized_net_calibrator", False)),
        compute_walk_forward=compute_walk_forward,
        random_state=random_state,
        intelligence_root=intelligence_root,
        datasets_raw_dir=datasets_raw_dir,
    )


def run_external_continuous_research_cycle(
    *,
    acquire_first: bool = True,
    incremental: bool = True,
    force_retrain: bool = False,
    use_neural: bool = True,
    unit_ids: tuple[str, ...] | None = None,
    priority_units_only: bool = True,
    develop_candidate: bool = True,
    max_consecutive_rejections: int = 4,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run ACQUIRE -> VALIDATE -> DISCOVER -> TRAIN -> PRE-HOLDOUT WF CANDIDATE GATE -> AUDIT RECORD on public FX/Crypto."""
    from intelligence.data_sources import acquire_public_market_universe

    t0 = time.perf_counter()
    ext_dir = _ext_research_dir(intelligence_root)
    cand_dir = ext_dir / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    state_path = ext_dir / "external_research_state.json"
    pol_path = ext_dir / "external_research_policy.json"
    audit_path = ext_dir / "external_research_audit.jsonl"

    global_neural_enabled = bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False))
    effective_use_neural = bool(use_neural) and global_neural_enabled

    if state_path.exists():
        loaded_state = json.loads(state_path.read_text(encoding="utf-8"))
        # Cleanly upgrade to Stage-27 v8 schema while preserving prior candidate history & archives
        if loaded_state.get("schema_version") != "JARVIS-EXT-RESEARCH-STATE-v8.0":
            state = {
                "schema_version": "JARVIS-EXT-RESEARCH-STATE-v8.0",
                "status": "IDLE",
                "cycle_count": int(loaded_state.get("cycle_count", 0)),
                "consecutive_rejections": 0,
                "last_watermarks": {},
                "tried_signatures": [],
                "units": {},
                "pillars": {},
                "candidate_history": list(loaded_state.get("candidate_history") or [])[-65:],
            }
            policy = dict(DEFAULT_EXTERNAL_RESEARCH_POLICY)
            _atomic_json(pol_path, policy)
        else:
            state = loaded_state
            policy = json.loads(pol_path.read_text(encoding="utf-8")) if pol_path.exists() else dict(DEFAULT_EXTERNAL_RESEARCH_POLICY)
    else:
        state = {
            "schema_version": "JARVIS-EXT-RESEARCH-STATE-v8.0",
            "status": "IDLE",
            "cycle_count": 0,
            "consecutive_rejections": 0,
            "last_watermarks": {},
            "tried_signatures": [],
            "units": {},
            "pillars": {},
            "candidate_history": [],
        }
        policy = dict(DEFAULT_EXTERNAL_RESEARCH_POLICY)

    if not pol_path.exists():
        _atomic_json(pol_path, policy)
    if not (cand_dir / f"{policy['version_id']}.json").exists():
        _atomic_json(cand_dir / f"{policy['version_id']}.json", {
            "version_id": policy["version_id"],
            "policy": policy,
            "policy_sha256": hashlib.sha256(json.dumps(policy, sort_keys=True).encode("utf-8")).hexdigest(),
            "saved_at_utc": datetime.now(UTC).isoformat(),
        })

    # 1. ACQUIRE -> VALIDATE -> NORMALIZE
    if acquire_first:
        acq_manifest = acquire_public_market_universe(
            incremental=incremental,
            include_l2=False,
            intelligence_root=intelligence_root,
            datasets_raw_dir=datasets_raw_dir,
            progress_cb=(lambda p, m: progress_cb(int(p * 0.35), m)) if progress_cb else None,
            cancel_check=cancel_check,
        )
    else:
        man_p = get_intelligence_root(intelligence_root) / "public_acquisition_manifest.json"
        acq_manifest = json.loads(man_p.read_text(encoding="utf-8")) if man_p.exists() else {}

    if callable(cancel_check) and cancel_check():
        state["status"] = "CANCELLED"
        _atomic_json(state_path, state)
        return get_external_research_telemetry(intelligence_root=intelligence_root)

    watermarks = dict(acq_manifest.get("watermarks") or {})
    if not watermarks:
        raw_dir = get_datasets_raw_dir(datasets_raw_dir)
        c_cnt = sum(1 for _ in raw_dir.glob("CRYPTO_*.parquet")) if raw_dir.exists() else 0
        f_cnt = sum(1 for _ in raw_dir.glob("FX_*.parquet")) if raw_dir.exists() else 0
        watermarks = {"EXTERNAL_CRYPTO": f"local_{c_cnt}", "EXTERNAL_FOREX": f"local_{f_cnt}"}

    cycle_num = int(state.get("cycle_count", 0)) + 1
    pol_sig = _policy_sig(policy)
    eval_units = [u for u in EXTERNAL_PUBLIC_UNITS if (not unit_ids or u["unit_id"] in unit_ids)]

    # 2. DISCOVER REGIMES & RL ADVISORY (cache by dataset watermark per track)
    pillars_out: dict[str, Any] = dict(state.get("pillars") or {})
    for idx_t, (ext_class, mkt_name) in enumerate((("EXTERNAL_CRYPTO", "CRYPTO"), ("EXTERNAL_FOREX", "FOREX"))):
        if callable(cancel_check) and cancel_check():
            state["status"] = "CANCELLED"
            _atomic_json(state_path, state)
            return get_external_research_telemetry(intelligence_root=intelligence_root)
        prev_p = pillars_out.get(ext_class) if isinstance(pillars_out.get(ext_class), dict) else {}
        if (
            not force_retrain
            and prev_p.get("data_watermark") == watermarks.get(ext_class)
            and prev_p.get("available")
            and bool((prev_p.get("rl_advisory") or {}).get("available", False))
            and (prev_p.get("unsupervised") or {}).get("status", "UNKNOWN") != "UNKNOWN"
        ):
            prev_p["cache_reused"] = True
            pillars_out[ext_class] = prev_p
        else:
            if callable(progress_cb):
                progress_cb(40 + idx_t * 10, f"Running {ext_class} Unsupervised + Advisory RL pillars...")
            p_res = _run_external_unsup_and_rl_pillars(
                ext_class=ext_class,
                market=mkt_name,
                ext_dir=ext_dir,
                intelligence_root=intelligence_root,
                datasets_raw_dir=datasets_raw_dir,
            )
            p_res["data_watermark"] = watermarks.get(ext_class)
            p_res["cache_reused"] = False
            pillars_out[ext_class] = p_res

    # 3. EXTRACT FEATURES -> PREDICT -> EVALUATE (Supervised multi-horizon separated units)
    units_out: dict[str, Any] = dict(state.get("units") or {})
    reused_count = 0
    evaluated_count = 0
    for idx_u, spec in enumerate(eval_units):
        if callable(cancel_check) and cancel_check():
            state["status"] = "CANCELLED"
            _atomic_json(state_path, state)
            return get_external_research_telemetry(intelligence_root=intelligence_root)
        uid = spec["unit_id"]
        ext_class = "EXTERNAL_CRYPTO" if spec["market"] == "CRYPTO" else "EXTERNAL_FOREX"
        wm_track = str(watermarks.get(ext_class, ""))
        prev_u = units_out.get(uid) if isinstance(units_out.get(uid), dict) else {}
        if (
            not force_retrain
            and prev_u.get("data_watermark") == wm_track
            and prev_u.get("policy_sig") == pol_sig
            and prev_u.get("effective_use_neural") == effective_use_neural
            and "effective_independent_n" in prev_u
            and "holdout_accuracy_pct" in prev_u
        ):
            prev_u["cache_reused"] = True
            units_out[uid] = prev_u
            reused_count += 1
            continue

        if callable(progress_cb):
            pct = 60 + int(30 * (idx_u / max(1, len(eval_units))))
            progress_cb(pct, f"Evaluating {uid} ({ext_class}, neural={effective_use_neural})...")
        try:
            res = _eval_unit_with_policy(
                spec,
                policy,
                effective_use_neural=effective_use_neural,
                compute_walk_forward=False,
                random_state=342 + idx_u,
                intelligence_root=intelligence_root,
                datasets_raw_dir=datasets_raw_dir,
            )
            units_out[uid] = _format_unit_record(
                spec,
                ext_class,
                wm_track,
                policy,
                res,
                global_neural_enabled=global_neural_enabled,
                effective_use_neural=effective_use_neural,
                cache_reused=False,
            )
            evaluated_count += 1
        except Exception as exc:
            units_out[uid] = {
                "unit_id": uid,
                "data_class": ext_class,
                "status": "INSUFFICIENT_OR_UNAVAILABLE",
                "error": f"{type(exc).__name__}: {exc}",
            }

    # 4. DEVELOP ONE BOUNDED CANDIDATE SELECTED STRICTLY ON PRE-HOLDOUT WALK-FORWARD + VAL_SELECT
    candidate_event: dict[str, Any] = {"status": "SKIPPED_DISABLED_OR_NO_EVIDENCE"}
    evaluable_units = [
        u for u in units_out.values()
        if isinstance(u, dict)
        and "val_select_accuracy_pct" in u
        and int(u.get("total_rows", 0) or 0) >= 400
        and int(u.get("val_select_directional", 0) or 0) >= 25
    ]

    if not evaluable_units:
        candidate_event = {"status": "STOP_INSUFFICIENT_DATA", "reason": "No unit meets minimum pre-holdout row/call evidence."}
    elif int(state.get("consecutive_rejections", 0)) >= max_consecutive_rejections:
        candidate_event = {
            "status": "STOP_MAX_CONSECUTIVE_REJECTIONS",
            "consecutive_rejections": int(state.get("consecutive_rejections", 0)),
            "reason": f"Reached max_consecutive_rejections={max_consecutive_rejections}.",
        }
    elif develop_candidate:
        # Concentrate candidate evolution on the 4 prioritized Stage-22 units when available
        prio_pool = [u for u in evaluable_units if u.get("unit_id") in PRIORITY_STAGE22_UNIT_IDS] if priority_units_only else evaluable_units
        target_pool = prio_pool or evaluable_units
        # Target weakest prioritized unit strictly using pre-holdout validation score (NEVER peek at LOCKED_HOLDOUT!)
        weakest = min(
            target_pool,
            key=lambda u: float(u.get("val_select_accuracy_pct", 50.0)) + max(-20.0, min(20.0, float(u.get("val_select_expectancy_bps", 0.0)))) * 0.2,
        )
        weak_spec = next((s for s in eval_units if s["unit_id"] == weakest["unit_id"]), None)
        cand_muts = [
            (
                "REALIZED_NET_CAL_GATE",
                {"use_realized_net_calibrator": True, "use_net_return_gate": True, "use_instrument_aware_gate": True, "use_economic_gate": True},
                "Naive p_dir x conditional q50 net-return estimates suffer -5 to -35 bps winner's-curse over-optimism.",
                "Switched opportunity selection to VAL_FIT-fitted hierarchical Ridge + empirical-Bayes realized-net-return calibrator with WC tail-bias offset and overlap-adjusted SE.",
                "Calibrating directly against genuine OOS realized net outcomes eliminates systematic tail optimism and prevents false positives.",
            ),
            (
                "REALIZED_NET_CAL_NO_INST",
                {"use_realized_net_calibrator": True, "use_net_return_gate": True, "use_instrument_aware_gate": False, "use_economic_gate": True},
                "Per-symbol median scaling may dilute cross-instrument rankings once hierarchical residual calibration already normalizes symbol bias.",
                "Evaluated direct realized-net-return calibration with global rolling reference normalization rather than per-instrument scaling.",
                "Tests whether calibrated net return alone achieves cleaner opportunity ranking across instruments.",
            ),
            (
                "REALIZED_NET_CAL_TOP62",
                {"top_k_features": 62, "use_realized_net_calibrator": True, "use_net_return_gate": True, "use_instrument_aware_gate": True, "use_economic_gate": True},
                "Wider base features may supply richer variance signals to the asymmetric excursion models fed into realized-net calibration.",
                "Paired top-62 base features with the hierarchical realized-net-return calibrator and instrument-aware uncertainty gating.",
                "Evaluates whether extra excursion context strengthens calibrated net-return MAE and walk-forward stability.",
            ),
        ]
        tried = set(state.get("tried_signatures") or [])
        chosen_name, chosen_patch, chosen_weak, chosen_chg, chosen_why = None, None, "", "", ""
        for m_name, m_patch, m_weak, m_chg, m_why in cand_muts:
            cand_pol_preview = {**policy, **m_patch}
            sig_key = f"{weakest['unit_id']}|{weakest['data_watermark']}|{_policy_sig(cand_pol_preview)}"
            if sig_key not in tried:
                chosen_name, chosen_patch, chosen_weak, chosen_chg, chosen_why = m_name, m_patch, m_weak, m_chg, m_why
                tried.add(sig_key)
                break

        if weak_spec is None or chosen_patch is None:
            candidate_event = {"status": "STOP_EXHAUSTED_HYPOTHESES", "target_unit": weakest["unit_id"]}
        elif float(weakest.get("effective_independent_n", 0.0) or 0.0) < 15.0 and int(weakest.get("val_select_directional", 0) or 0) < 35:
            candidate_event = {
                "status": "STOP_UNRELIABLE_EVIDENCE",
                "target_unit": weakest["unit_id"],
                "reason": "Effective independent sample size too small for reliable evolution.",
            }
        else:
            cand_pol = {**policy, **chosen_patch}
            next_v = len(list(cand_dir.glob("*.json"))) + 1
            cand_pol["version_id"] = f"ext_v8_{next_v:04d}_{chosen_name.lower()}"
            cand_pol["created_at_utc"] = datetime.now(UTC).isoformat()
            cand_pol["rationale"] = f"{chosen_why} (target={weakest['unit_id']}, val_select={weakest['val_select_accuracy_pct']:.2f}%)"
            try:
                base_wf_res = weakest.get("walk_forward_pre_holdout") or {}
                if not base_wf_res.get("available"):
                    base_full = _eval_unit_with_policy(
                        weak_spec,
                        policy,
                        effective_use_neural=effective_use_neural,
                        compute_walk_forward=True,
                        random_state=442 + cycle_num,
                        intelligence_root=intelligence_root,
                        datasets_raw_dir=datasets_raw_dir,
                    )
                    base_wf_res = base_full.get("walk_forward_pre_holdout") or {}
                    weakest["walk_forward_pre_holdout"] = base_wf_res
                    units_out[weak_spec["unit_id"]] = weakest

                cand_res = _eval_unit_with_policy(
                    weak_spec,
                    cand_pol,
                    effective_use_neural=effective_use_neural,
                    compute_walk_forward=True,
                    random_state=542 + cycle_num,
                    intelligence_root=intelligence_root,
                    datasets_raw_dir=datasets_raw_dir,
                )
                cand_wf_res = cand_res.get("walk_forward_pre_holdout") or {}
                cand_vs = cand_res.get("research_val_select_gate") or {}
                cand_ho = cand_res["locked_holdout_gate"]

                reject_reasons: list[str] = []
                if not base_wf_res.get("available") or not cand_wf_res.get("available") or int(cand_wf_res.get("folds_count", 0)) < 2:
                    reject_reasons.append("STOP_UNRELIABLE_EVIDENCE: fewer than 2 valid pre-holdout walk-forward folds")
                    wf_acc_delta, wf_exp_delta, wf_brier_delta = 0.0, 0.0, 0.0
                else:
                    wf_acc_delta = round(float(cand_wf_res["wf_mean_accuracy_pct"]) - float(base_wf_res["wf_mean_accuracy_pct"]), 3)
                    wf_exp_delta = round(float(cand_wf_res["wf_mean_net_expectancy_bps"]) - float(base_wf_res["wf_mean_net_expectancy_bps"]), 3)
                    wf_brier_delta = round(float(cand_wf_res["wf_mean_binary_brier"]) - float(base_wf_res["wf_mean_binary_brier"]), 5)
                    wf_min_delta = round(float(cand_wf_res["wf_min_accuracy_pct"]) - float(base_wf_res["wf_min_accuracy_pct"]), 3)

                    if not (wf_acc_delta >= 0.35 or (wf_acc_delta >= 0.15 and wf_exp_delta >= 1.5)):
                        reject_reasons.append(f"STOP_NO_MEANINGFUL_LIFT: WF acc delta {wf_acc_delta:+.2f}pp, WF exp delta {wf_exp_delta:+.2f}bps")
                    if wf_min_delta < -1.5:
                        reject_reasons.append(f"WF stability dropped on weakest fold ({wf_min_delta:+.2f}pp < -1.5pp)")
                    if float(cand_wf_res["wf_mean_coverage_pct"]) < 18.0 or float(cand_vs.get("directional_coverage_pct", 0.0)) < 18.0:
                        reject_reasons.append(f"Coverage below 18% minimum ({cand_wf_res['wf_mean_coverage_pct']:.1f}% / {cand_vs.get('directional_coverage_pct', 0.0):.1f}%)")
                    if int(cand_vs.get("buy_count", 0)) < 15 or int(cand_vs.get("sell_count", 0)) < 15:
                        reject_reasons.append(f"STOP_ONE_SIDED_COLLAPSE: VAL BUY={cand_vs.get('buy_count', 0)}, SELL={cand_vs.get('sell_count', 0)}")
                    if wf_brier_delta > 0.008 or float(cand_vs.get("ece_directional", 1.0)) > 0.10:
                        reject_reasons.append(f"Calibration gate failed (WF dBrier={wf_brier_delta:+.4f}, VAL ECE={cand_vs.get('ece_directional', 1.0):.4f})")
                    if wf_exp_delta < -1.0:
                        reject_reasons.append(f"Net expectancy regressed in walk-forward ({wf_exp_delta:+.2f} bps)")

                accepted = len(reject_reasons) == 0
                accept_reasons = (
                    [f"Pre-holdout WF + {wf_acc_delta:+.2f}pp, exp {wf_exp_delta:+.2f}bps, stable across {cand_wf_res.get('folds_count', 0)} folds"]
                    if accepted else []
                )
                # Post-selection LOCKED_HOLDOUT comparison strictly for audit visibility (NEVER used in accept decision above!)
                ho_acc_delta = round(float(cand_ho["directional_accuracy_pct"]) - float(weakest["holdout_accuracy_pct"]), 3)
                ho_brier_delta = round(float(cand_ho.get("binary_brier_score", 0.25)) - float(weakest.get("binary_brier", 0.25)), 5)
                ho_exp_delta = round(float(cand_ho["net_expectancy_bps"]) - float(weakest["net_expectancy_bps"]), 3)

                snap_payload = {
                    "version_id": cand_pol["version_id"],
                    "target_unit": weak_spec["unit_id"],
                    "mutation": chosen_name,
                    "weakness_addressed": chosen_weak,
                    "what_changed": chosen_chg,
                    "hypothesis_rationale": chosen_why,
                    "selection_basis": "PRE_HOLDOUT_WALK_FORWARD_AND_VAL_SELECT",
                    "policy": cand_pol,
                    "policy_sha256": hashlib.sha256(json.dumps(cand_pol, sort_keys=True).encode("utf-8")).hexdigest(),
                    "wf_baseline_acc_pct": base_wf_res.get("wf_mean_accuracy_pct"),
                    "wf_candidate_acc_pct": cand_wf_res.get("wf_mean_accuracy_pct"),
                    "wf_accuracy_delta_pp": wf_acc_delta,
                    "wf_expectancy_delta_bps": wf_exp_delta,
                    "wf_brier_delta": wf_brier_delta,
                    "wf_folds_count": cand_wf_res.get("folds_count", 0),
                    "baseline_holdout_acc_pct": weakest["holdout_accuracy_pct"],
                    "candidate_holdout_acc_pct": cand_ho["directional_accuracy_pct"],
                    "holdout_accuracy_delta_pp": ho_acc_delta,
                    "holdout_expectancy_delta_bps": ho_exp_delta,
                    "holdout_binary_brier_delta": ho_brier_delta,
                    "coverage_pct": cand_ho["directional_coverage_pct"],
                    "accepted": bool(accepted),
                    "accept_reasons": accept_reasons,
                    "reject_reasons": reject_reasons,
                    "status": "ACCEPTED" if accepted else (reject_reasons[0].split(":")[0] if reject_reasons and reject_reasons[0].startswith("STOP_") else "REJECTED"),
                    "saved_at_utc": datetime.now(UTC).isoformat(),
                }
                _atomic_json(cand_dir / f"{cand_pol['version_id']}.json", snap_payload)
                if accepted:
                    policy = cand_pol
                    _atomic_json(pol_path, policy)
                    state["consecutive_rejections"] = 0
                    units_out[weak_spec["unit_id"]] = _format_unit_record(
                        weak_spec,
                        weakest["data_class"],
                        weakest["data_watermark"],
                        cand_pol,
                        cand_res,
                        global_neural_enabled=global_neural_enabled,
                        effective_use_neural=effective_use_neural,
                        cache_reused=False,
                        updated_at_utc=snap_payload["saved_at_utc"],
                    )
                else:
                    state["consecutive_rejections"] = int(state.get("consecutive_rejections", 0)) + 1
                candidate_event = snap_payload
                state.setdefault("candidate_history", []).append({
                    "version_id": cand_pol["version_id"],
                    "unit_id": weak_spec["unit_id"],
                    "mutation": chosen_name,
                    "accepted": bool(accepted),
                    "wf_delta_pp": wf_acc_delta,
                    "holdout_delta_pp": ho_acc_delta,
                    "reason": (accept_reasons or reject_reasons or [""])[0],
                    "ts_utc": snap_payload["saved_at_utc"],
                })
            except Exception as exc:
                candidate_event = {"status": "CANDIDATE_ERROR", "error": str(exc)}
            state["tried_signatures"] = sorted(tried)[-120:]

    # 5. STAGE-29 UNIFIED DECISION GOVERNANCE + APPEND-ONLY DECISION LEDGER + TRACK SUMMARIES
    risk_snap = _build_centralized_risk_governance_snapshot()
    for _uid, _u in units_out.items():
        if isinstance(_u, dict) and "holdout_accuracy_pct" in _u:
            _cls = str(_u.get("data_class", ""))
            _u["unified_decision_governance"] = _build_unified_decision_governance(
                _u, pillar_blk=pillars_out.get(_cls), risk_snap=risk_snap
            )
    decision_ledger_sum = _append_unified_decisions_ledger(ext_dir, cycle_num, units_out)
    unified_gov_sum = _summarize_unified_governance(units_out, risk_snap, decision_ledger_sum)

    track_summaries: dict[str, dict[str, Any]] = {}
    for cls_name in ("EXTERNAL_CRYPTO", "EXTERNAL_FOREX"):
        t_units = [u for u in units_out.values() if isinstance(u, dict) and u.get("data_class") == cls_name and "holdout_accuracy_pct" in u]
        best_t = max(t_units, key=lambda u: float(u["holdout_accuracy_pct"])) if t_units else None
        weak_t = min(t_units, key=lambda u: float(u["holdout_accuracy_pct"])) if t_units else None
        p_blk = pillars_out.get(cls_name) or {}
        track_summaries[cls_name] = {
            "units_evaluated": len(t_units),
            "best_unit_id": best_t.get("unit_id") if best_t else None,
            "best_holdout_accuracy_pct": best_t.get("holdout_accuracy_pct") if best_t else None,
            "best_buy_accuracy_pct": best_t.get("buy_accuracy_pct") if best_t else None,
            "best_sell_accuracy_pct": best_t.get("sell_accuracy_pct") if best_t else None,
            "best_coverage_pct": best_t.get("coverage_pct") if best_t else None,
            "best_abstention_rate_pct": best_t.get("abstention_rate_pct") if best_t else None,
            "best_resolved_directional": best_t.get("resolved_directional") if best_t else 0,
            "best_effective_independent_n": best_t.get("effective_independent_n") if best_t else 0,
            "best_net_expectancy_bps": best_t.get("net_expectancy_bps") if best_t else None,
            "weakest_unit_id": weak_t.get("unit_id") if weak_t else None,
            "weakest_holdout_accuracy_pct": weak_t.get("holdout_accuracy_pct") if weak_t else None,
            "weakest_net_expectancy_bps": weak_t.get("net_expectancy_bps") if weak_t else None,
            "unsupervised_status": (p_blk.get("unsupervised") or {}).get("status", "UNKNOWN"),
            "rl_advisory_status": (p_blk.get("rl_advisory") or {}).get("status", "UNKNOWN"),
        }

    state.update({
        "status": "COMPLETED" if evaluable_units else "INSUFFICIENT_PUBLIC_DATA",
        "cycle_count": cycle_num,
        "last_watermarks": watermarks,
        "active_policy": policy,
        "last_candidate_event": candidate_event,
        "units": units_out,
        "pillars": pillars_out,
        "track_summaries": track_summaries,
        "ledger_integrity_summary": _load_eligible_realized_outcomes(ext_dir),
        "governance_version": "STAGE29-UNIFIED-v1.1",
        "risk_governance_snapshot": risk_snap,
        "unified_governance_summary": unified_gov_sum,
        "decision_ledger_summary": decision_ledger_sum,
        "units_evaluated_this_cycle": evaluated_count,
        "units_reused_from_cache": reused_count,
        "neural_shadow_enabled": global_neural_enabled,
        "effective_use_neural": effective_use_neural,
        "last_duration_s": round(time.perf_counter() - t0, 3),
        "updated_at_utc": datetime.now(UTC).isoformat(),
    })
    _atomic_json(state_path, state)
    try:
        outcome_intel_sum = evaluate_decision_to_outcome_intelligence(
            intelligence_root=intelligence_root,
            persist=True,
        )
        state["outcome_intelligence_summary"] = outcome_intel_sum
    except Exception as exc:
        logger.warning("Stage-30 outcome linkage skipped: %s", exc)
    assert_isolated_storage_write(audit_path)
    with audit_path.open("a", encoding="utf-8") as af:
        af.write(json.dumps({
            "ts_utc": state["updated_at_utc"],
            "cycle": cycle_num,
            "status": state["status"],
            "watermarks": watermarks,
            "evaluated": evaluated_count,
            "reused": reused_count,
            "candidate_status": candidate_event.get("status", candidate_event.get("accepted")),
            "track_summaries": track_summaries,
        }) + "\n")

    if callable(progress_cb):
        progress_cb(100, f"External continuous research cycle #{cycle_num} complete ({state['last_duration_s']:.1f}s).")
    return get_external_research_telemetry(intelligence_root=intelligence_root)
