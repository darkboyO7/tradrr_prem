"""Leakage-Free Multi-Market V3 Feature & Multi-Horizon Dataset Engine.

Extends FeaturePipelineV2 with strictly causal (t <= evaluation_timestamp)
microstructure, higher-timeframe (HTF), and cross-asset market factor features
computed per isolated market universe (CRYPTO, FOREX, NSE).

Zero future leakage guarantees:
- Zero backward fills (.bfill()).
- Zero future row shifting in features.
- Higher-timeframe bars (4h, 1d) merged strictly AFTER full HTF bar close_time <= t.
- Cross-asset factors computed cross-sectionally at closed timestamp <= t only.
- Chronological purged & embargoed 4-way splits:
    TRAIN (55%) -> PURGE/EMBARGO -> VAL_FIT (15%) -> PURGE/EMBARGO -> VAL_SELECT (10%) -> PURGE/EMBARGO -> LOCKED_HOLDOUT (20%).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.logging import get_logger
from neural_intelligence.contracts import (
    FEATURES_V2_CORE_NAMES,
    FEATURES_V2_OPTIONAL_VOLUME_NAMES,
)
from neural_intelligence.features_v2 import FeaturePipelineV2, parse_timeframe_minutes
from neural_intelligence.leakage_and_splits import classify_regime_v2

logger = get_logger("evolution_features")

RAW_DATASETS_DIR = Path(r"D:\ant_neural_research\datasets\raw")

# Market-specific round-trip transaction costs (bps) consistent with NI-02 manifests
MARKET_COST_BPS: dict[str, float] = {
    "CRYPTO": 12.0,
    "FOREX": 4.0,
    "NSE": 12.0,
}

# Approved universes matching raw OHLCV files in D:\ant_neural_research\datasets\raw\
MARKET_SYMBOL_UNIVERSE: dict[str, dict[str, dict[str, Any]]] = {
    "CRYPTO_1H": {
        "market": "CRYPTO",
        "timeframe": "1h",
        "cost_bps": 12.0,
        "symbols": {
            "CRYPTO:BTCUSDT": "CRYPTO_BTCUSDT_1h.parquet",
            "CRYPTO:ETHUSDT": "CRYPTO_ETHUSDT_1h.parquet",
            "CRYPTO:SOLUSDT": "CRYPTO_SOLUSDT_1h.parquet",
        },
    },
    "FOREX_1H": {
        "market": "FOREX",
        "timeframe": "1h",
        "cost_bps": 4.0,
        "symbols": {
            "FX:AUDUSD": "FX_AUDUSD_1h.parquet",
            "FX:EURCHF": "FX_EURCHF_1h.parquet",
            "FX:EURGBP": "FX_EURGBP_1h.parquet",
            "FX:EURUSD": "FX_EURUSD_1h.parquet",
            "FX:GBPUSD": "FX_GBPUSD_1h.parquet",
            "FX:USDCAD": "FX_USDCAD_1h.parquet",
            "FX:USDCHF": "FX_USDCHF_1h.parquet",
        },
    },
    "FOREX_1D": {
        "market": "FOREX",
        "timeframe": "1d",
        "cost_bps": 4.0,
        "symbols": {
            "FX:AUDUSD": "FX_AUDUSD_1d.parquet",
            "FX:EURCHF": "FX_EURCHF_1d.parquet",
            "FX:EURGBP": "FX_EURGBP_1d.parquet",
            "FX:EURUSD": "FX_EURUSD_1d.parquet",
            "FX:GBPUSD": "FX_GBPUSD_1d.parquet",
            "FX:USDCAD": "FX_USDCAD_1d.parquet",
            "FX:USDCHF": "FX_USDCHF_1d.parquet",
        },
    },
    "NSE_5M": {
        "market": "NSE",
        "timeframe": "5m",
        "cost_bps": 12.0,
        "symbols": {
            "NSE:BHARTIARTL": "NSE_BHARTIARTL_5m.parquet",
            "NSE:HDFCBANK": "NSE_HDFCBANK_5m.parquet",
            "NSE:ICICIBANK": "NSE_ICICIBANK_5m.parquet",
            "NSE:INFY": "NSE_INFY_5m.parquet",
            "NSE:ITC": "NSE_ITC_5m.parquet",
            "NSE:RELIANCE": "NSE_RELIANCE_5m.parquet",
            "NSE:SBIN": "NSE_SBIN_5m.parquet",
            "NSE:TCS": "NSE_TCS_5m.parquet",
        },
    },
    "NSE_1D": {
        "market": "NSE",
        "timeframe": "1d",
        "cost_bps": 12.0,
        "symbols": {
            "NSE:BHARTIARTL": "NSE_BHARTIARTL_1d.parquet",
            "NSE:HDFCBANK": "NSE_HDFCBANK_1d.parquet",
            "NSE:ICICIBANK": "NSE_ICICIBANK_1d.parquet",
            "NSE:INFY": "NSE_INFY_1d.parquet",
            "NSE:ITC": "NSE_ITC_1d.parquet",
            "NSE:RELIANCE": "NSE_RELIANCE_1d.parquet",
            "NSE:SBIN": "NSE_SBIN_1d.parquet",
            "NSE:TCS": "NSE_TCS_1d.parquet",
        },
    },
}

# Ordered causal V3 extra features appended cleanly alongside V2 core features
V3_CAUSAL_MICROSTRUCTURE_FEATURES: tuple[str, ...] = (
    "er_10",
    "er_20",
    "chop_14",
    "vr_4_20",
    "consec_streak",
    "donchian_pos_20",
    "donchian_pos_50",
    "vol_z_50",
    "natr_roc_5",
    "clv_1",
    "clv_5_mean",
    "ret_skew_20",
    "ret_kurt_20",
    "fx_london_ny_overlap",
    "fx_tokyo_session",
)

V3_CAUSAL_HTF_FEATURES: tuple[str, ...] = (
    "htf_ret_1",
    "htf_ret_3",
    "htf_rsi_norm",
    "htf_dist_ema20_atr",
    "htf_trend_dir",
)

V3_CAUSAL_CROSS_ASSET_FEATURES: tuple[str, ...] = (
    "mkt_ret_1",
    "mkt_ret_4",
    "mkt_ret_12",
    "mkt_breadth_pos_1",
    "mkt_breadth_pos_4",
    "mkt_dispersion_4",
    "rel_ret_1",
    "rel_ret_4",
    "rel_ret_12",
    "rel_zscore_12",
    "corr_mkt_24",
    "usd_factor_ret_4",
    "eur_factor_ret_4",
)

ALL_V3_EXTRA_FEATURES: tuple[str, ...] = (
    V3_CAUSAL_MICROSTRUCTURE_FEATURES
    + V3_CAUSAL_HTF_FEATURES
    + V3_CAUSAL_CROSS_ASSET_FEATURES
)


@dataclass(frozen=True)
class FourWaySplitIndices:
    """Chronological 4-way split indices with horizon+embargo buffers."""

    train_idx: np.ndarray
    val_fit_idx: np.ndarray
    val_select_idx: np.ndarray
    holdout_idx: np.ndarray
    purged_counts: dict[str, int]
    cutoffs_utc: dict[str, str]


def _compute_rsi_series(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return ((rsi - 50.0) / 50.0).fillna(0.0)


def _compute_causal_microstructure_v3(ohlcv_df: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly backward-looking microstructure & structure features aligned on timestamp."""
    df = ohlcv_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)

    c = df["close"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    o = df["open"].astype(float)

    prev_c = c.shift(1)
    log_r1 = np.log(c / prev_c.replace(0.0, np.nan))
    abs_diff = c.diff().abs()

    # Kaufman Efficiency Ratio (10 & 20)
    er_10 = (c - c.shift(10)).abs() / abs_diff.rolling(10, min_periods=10).sum().replace(0.0, np.nan)
    er_20 = (c - c.shift(20)).abs() / abs_diff.rolling(20, min_periods=20).sum().replace(0.0, np.nan)

    # True Range & Choppiness Index (14)
    tr = np.maximum(h - l, np.maximum((h - prev_c).abs(), (l - prev_c).abs()))
    atr14 = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    natr14 = (atr14 / c.replace(0.0, np.nan)) * 100.0
    hh_14 = h.rolling(14, min_periods=14).max()
    ll_14 = l.rolling(14, min_periods=14).min()
    span_14 = (hh_14 - ll_14).replace(0.0, np.nan)
    chop_raw = 100.0 * np.log10((tr.rolling(14, min_periods=14).sum() / span_14).clip(lower=1e-9)) / math.log10(14.0)
    chop_14 = ((chop_raw - 50.0) / 50.0).clip(-1.5, 1.5)

    # Variance Ratio VR(4, 20): >1 trending, <1 mean-reverting
    var_1 = log_r1.rolling(40, min_periods=25).var().replace(0.0, np.nan)
    log_r4 = np.log(c / c.shift(4).replace(0.0, np.nan))
    var_4 = log_r4.rolling(40, min_periods=25).var()
    vr_4_20 = np.log(((var_4 / (4.0 * var_1)).clip(lower=0.1, upper=4.0)))

    # Causal consecutive up/down candle streak normalized to [-1, 1]
    dir_sign = np.sign(c - o).to_numpy(dtype=float)
    streak = np.zeros(len(df), dtype=float)
    for idx in range(len(df)):
        if dir_sign[idx] > 0:
            streak[idx] = (streak[idx - 1] + 1.0) if (idx > 0 and streak[idx - 1] > 0) else 1.0
        elif dir_sign[idx] < 0:
            streak[idx] = (streak[idx - 1] - 1.0) if (idx > 0 and streak[idx - 1] < 0) else -1.0
        else:
            streak[idx] = 0.0
    consec_streak = np.clip(streak / 6.0, -1.5, 1.5)

    # Donchian Channel relative position [0, 1] centered around 0 [-0.5, +0.5]
    hh_20 = h.rolling(20, min_periods=20).max()
    ll_20 = l.rolling(20, min_periods=20).min()
    donchian_pos_20 = ((c - ll_20) / (hh_20 - ll_20).replace(0.0, np.nan)) - 0.5

    hh_50 = h.rolling(50, min_periods=50).max()
    ll_50 = l.rolling(50, min_periods=50).min()
    donchian_pos_50 = ((c - ll_50) / (hh_50 - ll_50).replace(0.0, np.nan)) - 0.5

    # Volatility z-score (50) & NATR rate of change
    vol_20 = log_r1.rolling(20, min_periods=20).std()
    vol_mean_50 = vol_20.rolling(50, min_periods=30).mean()
    vol_std_50 = vol_20.rolling(50, min_periods=30).std().replace(0.0, np.nan)
    vol_z_50 = ((vol_20 - vol_mean_50) / vol_std_50).clip(-4.0, 4.0)
    natr_roc_5 = ((natr14 / natr14.shift(5).replace(0.0, np.nan)) - 1.0).clip(-2.0, 2.0)

    # Close Location Value (close vs bar range)
    hl_rng = (h - l).replace(0.0, np.nan)
    clv_1 = ((2.0 * c - l - h) / hl_rng).clip(-1.0, 1.0)
    clv_5_mean = clv_1.rolling(5, min_periods=5).mean()

    # Return skew & kurtosis (20)
    ret_skew_20 = log_r1.rolling(20, min_periods=20).skew().clip(-4.0, 4.0)
    ret_kurt_20 = (log_r1.rolling(20, min_periods=20).kurt().clip(-3.0, 12.0)) / 4.0

    # Session cyclical indicators (UTC hour)
    hrs = df["timestamp"].dt.hour
    fx_london_ny_overlap = ((hrs >= 12) & (hrs <= 16)).astype(float)
    fx_tokyo_session = ((hrs >= 0) & (hrs <= 7)).astype(float)

    out = pd.DataFrame({
        "timestamp": df["timestamp"],
        "er_10": er_10.clip(0.0, 1.0),
        "er_20": er_20.clip(0.0, 1.0),
        "chop_14": chop_14,
        "vr_4_20": vr_4_20,
        "consec_streak": consec_streak,
        "donchian_pos_20": donchian_pos_20,
        "donchian_pos_50": donchian_pos_50,
        "vol_z_50": vol_z_50,
        "natr_roc_5": natr_roc_5,
        "clv_1": clv_1,
        "clv_5_mean": clv_5_mean,
        "ret_skew_20": ret_skew_20,
        "ret_kurt_20": ret_kurt_20,
        "fx_london_ny_overlap": fx_london_ny_overlap,
        "fx_tokyo_session": fx_tokyo_session,
    })
    return out


def _compute_causal_htf_features_v3(ohlcv_df: pd.DataFrame, base_tf: str) -> pd.DataFrame:
    """Resample to strictly completed higher-timeframe bars and merge strictly causally (close_time <= t)."""
    tf_min = parse_timeframe_minutes(base_tf)
    df = ohlcv_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").reset_index(drop=True)

    # Choose causal higher timeframe rule cleanly
    if tf_min <= 15:
        htf_rule = "1h"
        htf_delta = pd.Timedelta(hours=1)
    elif tf_min < 1440:
        htf_rule = "4h"
        htf_delta = pd.Timedelta(hours=4)
    else:
        htf_rule = "7D"
        htf_delta = pd.Timedelta(days=7)

    idx_df = df.set_index("timestamp")
    htf = idx_df.resample(htf_rule, label="left", closed="left").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
    }).dropna(subset=["close"])

    htf = htf.reset_index()
    # Critical anti-leakage guarantee: an HTF bar opened at T_open is only observable when ALL its base bars close!
    htf["htf_available_at"] = htf["timestamp"] + htf_delta

    hc = htf["close"].astype(float)
    hh = htf["high"].astype(float)
    hl = htf["low"].astype(float)
    hpc = hc.shift(1)
    htr = np.maximum(hh - hl, np.maximum((hh - hpc).abs(), (hl - hpc).abs()))
    hatr = htr.ewm(alpha=1.0 / 14.0, min_periods=7, adjust=False).mean().replace(0.0, np.nan)
    hema20 = hc.ewm(span=20, min_periods=10, adjust=False).mean()
    hema50 = hc.ewm(span=50, min_periods=20, adjust=False).mean()

    htf_feats = pd.DataFrame({
        "htf_available_at": htf["htf_available_at"],
        "htf_ret_1": np.log(hc / hc.shift(1).replace(0.0, np.nan)),
        "htf_ret_3": np.log(hc / hc.shift(3).replace(0.0, np.nan)),
        "htf_rsi_norm": _compute_rsi_series(hc, 14),
        "htf_dist_ema20_atr": ((hc - hema20) / hatr).clip(-8.0, 8.0),
        "htf_trend_dir": np.sign(hema20 - hema50).astype(float),
    }).sort_values("htf_available_at").reset_index(drop=True)

    # Current bar's close availability is ts + base_tf
    base_avail = pd.DataFrame({"timestamp": df["timestamp"], "bar_close_time": df["timestamp"] + pd.Timedelta(minutes=tf_min)})
    merged = pd.merge_asof(
        base_avail.sort_values("bar_close_time"),
        htf_feats,
        left_on="bar_close_time",
        right_on="htf_available_at",
        direction="backward",
    ).sort_values("timestamp").reset_index(drop=True)
    return merged.drop(columns=["bar_close_time", "htf_available_at"], errors="ignore")


def _compute_causal_cross_asset_v3(panel_df: pd.DataFrame, market: str) -> pd.DataFrame:
    """Compute cross-sectional market basket factors & relative strength strictly per timestamp <= t."""
    work = panel_df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], utc=True)
    work = work.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)

    # Cross-sectional stats at each closed timestamp (no future rows used)
    grp = work.groupby("timestamp", sort=True)
    work["mkt_ret_1"] = grp["log_return_1"].transform("mean")
    work["mkt_ret_4"] = work.groupby("canonical_symbol")["log_return_1"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    work["mkt_ret_4"] = work.groupby("timestamp")["mkt_ret_4"].transform("mean")
    work["mkt_ret_12"] = work.groupby("timestamp")["log_return_12"].transform("mean")
    work["mkt_breadth_pos_1"] = grp["log_return_1"].transform(lambda s: (s > 0).mean()) - 0.5
    work["mkt_breadth_pos_4"] = grp["log_return_3"].transform(lambda s: (s > 0).mean()) - 0.5
    work["mkt_dispersion_4"] = grp["log_return_3"].transform("std").fillna(0.0)

    sym_ret4 = work.groupby("canonical_symbol")["log_return_1"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    work["rel_ret_1"] = work["log_return_1"] - work["mkt_ret_1"]
    work["rel_ret_4"] = sym_ret4 - work["mkt_ret_4"]
    work["rel_ret_12"] = work["log_return_12"] - work["mkt_ret_12"]

    rel12_mean = work.groupby("canonical_symbol")["rel_ret_12"].transform(lambda s: s.rolling(24, min_periods=12).mean())
    rel12_std = work.groupby("canonical_symbol")["rel_ret_12"].transform(lambda s: s.rolling(24, min_periods=12).std().replace(0.0, np.nan))
    work["rel_zscore_12"] = ((work["rel_ret_12"] - rel12_mean) / rel12_std).clip(-4.0, 4.0)

    # Rolling 24-bar correlation with market basket return (computed causally per symbol)
    corrs: list[pd.Series] = []
    for _sym, sdf in work.groupby("canonical_symbol", sort=False):
        rc = sdf["log_return_1"].rolling(24, min_periods=16).corr(sdf["mkt_ret_1"]).fillna(0.0).clip(-1.0, 1.0)
        corrs.append(rc)
    work["corr_mkt_24"] = pd.concat(corrs).sort_index()

    # Currency-specific basket factors for FOREX (strictly cross-sectional at t)
    work["usd_factor_ret_4"] = 0.0
    work["eur_factor_ret_4"] = 0.0
    if market == "FOREX":
        # Pivot closed 4-bar returns per timestamp strictly
        piv = work.pivot_table(index="timestamp", columns="canonical_symbol", values="log_return_3", aggfunc="last")
        # USD strength: negative of USD-quote pairs + positive of USD-base pairs
        usd_terms = []
        for col, sign in [
            ("FX:EURUSD", -1.0),
            ("FX:GBPUSD", -1.0),
            ("FX:AUDUSD", -1.0),
            ("FX:USDCHF", 1.0),
            ("FX:USDCAD", 1.0),
        ]:
            if col in piv.columns:
                usd_terms.append(piv[col] * sign)
        eur_terms = []
        for col, sign in [
            ("FX:EURUSD", 1.0),
            ("FX:EURGBP", 1.0),
            ("FX:EURCHF", 1.0),
        ]:
            if col in piv.columns:
                eur_terms.append(piv[col] * sign)
        if usd_terms:
            usd_fac = pd.concat(usd_terms, axis=1).mean(axis=1).fillna(0.0)
            work["usd_factor_ret_4"] = work["timestamp"].map(usd_fac).fillna(0.0)
        if eur_terms:
            eur_fac = pd.concat(eur_terms, axis=1).mean(axis=1).fillna(0.0)
            work["eur_factor_ret_4"] = work["timestamp"].map(eur_fac).fillna(0.0)

    return work


def split_four_way_chronological(
    df: pd.DataFrame,
    *,
    train_ratio: float = 0.55,
    val_fit_ratio: float = 0.15,
    val_select_ratio: float = 0.10,
    embargo_bars: int = 12,
) -> FourWaySplitIndices:
    """Split multi-symbol panel chronologically by unique timestamps with purged+embargo buffers.

    Splits:
      1. TRAIN: fit base predictors & scalers
      2. VAL_FIT: fit OOF calibrators, stacking meta-learner, secondary meta-labeler
      3. VAL_SELECT: select feature track, horizon, ensemble thresholds (NEVER holdout)
      4. LOCKED_HOLDOUT: untouched latest ~20% unseen market data evaluated once per cycle
    """
    if df.empty:
        raise ValueError("Cannot split empty panel")
    work = df.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)
    ts_all = pd.to_datetime(work["timestamp"], utc=True)
    label_end_all = pd.to_datetime(work["label_end_timestamp"], utc=True)

    unique_ts = pd.DatetimeIndex(ts_all.unique()).sort_values()
    n_t = len(unique_ts)
    if n_t < 120:
        raise ValueError(f"Insufficient distinct timestamps ({n_t}) for 4-way purged split.")

    i_tr_end = int(n_t * train_ratio)
    i_vf_start = min(n_t - 1, i_tr_end + embargo_bars)
    i_vf_end = min(n_t - 1, i_vf_start + int(n_t * val_fit_ratio))
    i_vs_start = min(n_t - 1, i_vf_end + embargo_bars)
    i_vs_end = min(n_t - 1, i_vs_start + int(n_t * val_select_ratio))
    i_ho_start = min(n_t - 1, i_vs_end + embargo_bars)

    t_tr_cut = unique_ts[i_tr_end - 1]
    t_vf_start = unique_ts[i_vf_start]
    t_vf_cut = unique_ts[i_vf_end - 1]
    t_vs_start = unique_ts[i_vs_start]
    t_vs_cut = unique_ts[i_vs_end - 1]
    t_ho_start = unique_ts[i_ho_start]

    # Strict label_end_timestamp purging across every partition boundary
    train_mask = (ts_all <= t_tr_cut) & (label_end_all < t_vf_start)
    vf_mask = (ts_all >= t_vf_start) & (ts_all <= t_vf_cut) & (label_end_all < t_vs_start)
    vs_mask = (ts_all >= t_vs_start) & (ts_all <= t_vs_cut) & (label_end_all < t_ho_start)
    ho_mask = ts_all >= t_ho_start

    purged = int(len(work) - (train_mask.sum() + vf_mask.sum() + vs_mask.sum() + ho_mask.sum()))
    return FourWaySplitIndices(
        train_idx=np.flatnonzero(train_mask.to_numpy()),
        val_fit_idx=np.flatnonzero(vf_mask.to_numpy()),
        val_select_idx=np.flatnonzero(vs_mask.to_numpy()),
        holdout_idx=np.flatnonzero(ho_mask.to_numpy()),
        purged_counts={
            "train": int(train_mask.sum()),
            "val_fit": int(vf_mask.sum()),
            "val_select": int(vs_mask.sum()),
            "holdout": int(ho_mask.sum()),
            "purged_total": purged,
            "embargo_bars": int(embargo_bars),
        },
        cutoffs_utc={
            "train_end_utc": t_tr_cut.isoformat(),
            "val_fit_start_utc": t_vf_start.isoformat(),
            "val_select_start_utc": t_vs_start.isoformat(),
            "holdout_start_utc": t_ho_start.isoformat(),
            "holdout_end_utc": unique_ts[-1].isoformat(),
        },
    )


def build_v3_market_panel(
    track_key: str,
    *,
    horizon_bars: int = 4,
    natr_barrier_mult: float = 0.25,
    embargo_bars: int | None = None,
) -> tuple[pd.DataFrame, list[str], FourWaySplitIndices]:
    """Load raw closed OHLCV parquets and build complete V3 feature+target panel cleanly."""
    cfg = MARKET_SYMBOL_UNIVERSE[track_key]
    market = str(cfg["market"])
    timeframe = str(cfg["timeframe"])
    cost_bps = float(cfg["cost_bps"])
    cost_frac = cost_bps / 10000.0
    emb = embargo_bars if embargo_bars is not None else max(horizon_bars + 2, 6)

    frames: list[pd.DataFrame] = []
    for canon_sym, fname in cfg["symbols"].items():
        fpath = RAW_DATASETS_DIR / fname
        if not fpath.exists():
            logger.warning("Missing raw dataset file", symbol=canon_sym, path=str(fpath))
            continue
        raw = pd.read_parquet(fpath)
        raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
        raw = raw.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)
        has_vol = "volume" in raw.columns and pd.to_numeric(raw["volume"], errors="coerce").fillna(0.0).gt(0).any()

        v2_df = FeaturePipelineV2.compute_batch(
            raw,
            market=market,
            timeframe=timeframe,
            include_volume=bool(has_vol),
            drop_warmup=True,
            allow_unclosed=False,
        )
        if v2_df.empty:
            continue

        micro_df = _compute_causal_microstructure_v3(raw)
        htf_df = _compute_causal_htf_features_v3(raw, timeframe)
        merged = v2_df.merge(micro_df, on="timestamp", how="inner").merge(htf_df, on="timestamp", how="inner")
        merged = merged.merge(raw[["timestamp", "close"]], on="timestamp", how="inner")

        # Attach forward directional targets strictly from future closed bar close[t + horizon_bars]
        px_ts = raw["timestamp"].tolist()
        ts_to_pos = {ts: idx for idx, ts in enumerate(px_ts)}
        closes = raw["close"].to_numpy(dtype=float)

        keep_indices: list[int] = []
        gross_rets: list[float] = []
        net_rets: list[float] = []
        target_cls: list[int] = []
        sign_cls: list[int] = []
        label_ends: list[pd.Timestamp] = []

        for r_idx, row in merged.iterrows():
            pos = ts_to_pos.get(row["timestamp"])
            if pos is None or pos + horizon_bars >= len(raw):
                continue
            c_now = float(closes[pos])
            c_fut = float(closes[pos + horizon_bars])
            if c_now <= 0.0 or c_fut <= 0.0:
                continue
            g_ret = (c_fut - c_now) / c_now
            natr_frac = float(row["natr_14"]) / 100.0
            barrier = max(cost_frac * 1.25, natr_barrier_mult * natr_frac)

            if g_ret > barrier:
                lbl = 2  # BUY
                n_ret = g_ret - cost_frac
            elif g_ret < -barrier:
                lbl = 0  # SELL
                n_ret = -g_ret - cost_frac
            else:
                lbl = 1  # NEUTRAL
                n_ret = 0.0

            # Binary direction: 1 = strictly UP (g_ret > 0), 0 = DOWN/FLAT
            s_lbl = 1 if g_ret > 0.0 else 0

            keep_indices.append(r_idx)
            gross_rets.append(float(g_ret))
            net_rets.append(float(n_ret))
            target_cls.append(int(lbl))
            sign_cls.append(int(s_lbl))
            label_ends.append(px_ts[pos + horizon_bars])

        if not keep_indices:
            continue
        sym_panel = merged.iloc[keep_indices].copy().reset_index(drop=True)
        sym_panel["fwd_return_gross"] = gross_rets
        sym_panel["fwd_return_net"] = net_rets
        sym_panel["target_class"] = target_cls
        sym_panel["target_sign_up"] = sign_cls
        sym_panel["label_end_timestamp"] = pd.to_datetime(label_ends, utc=True)
        sym_panel["horizon_bars"] = int(horizon_bars)
        sym_panel["cost_bps"] = cost_bps
        sym_panel["canonical_symbol"] = canon_sym
        sym_panel["market"] = market
        sym_panel["timeframe"] = timeframe
        sym_panel["track_key"] = track_key
        sym_panel["regime_v2"] = classify_regime_v2(sym_panel)
        sym_panel["provenance"] = f"RAW_PARQUET_{track_key}_CAUSAL_V3"
        frames.append(sym_panel)

    if not frames:
        raise RuntimeError(f"Failed to construct V3 panel for {track_key}")

    panel = pd.concat(frames, ignore_index=True)
    panel = _compute_causal_cross_asset_v3(panel, market=market)

    # Identify feature columns explicitly (zero forward targets or metadata in feature list)
    v2_base_list = list(FEATURES_V2_CORE_NAMES) + (
        list(FEATURES_V2_OPTIONAL_VOLUME_NAMES) if market in ("CRYPTO", "NSE") else []
    )
    v2_cols = [c for c in v2_base_list if c in panel.columns]
    v3_cols = [c for c in ALL_V3_EXTRA_FEATURES if c in panel.columns]
    feature_cols = list(dict.fromkeys(v2_cols + v3_cols))

    # Drop leading rows with NaN in rolling V3 features (no backward fill!)
    panel = panel.dropna(subset=feature_cols + ["target_class", "fwd_return_gross", "label_end_timestamp"]).copy()
    panel = panel.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)

    splits = split_four_way_chronological(panel, embargo_bars=emb)
    split_arr = np.full(len(panel), "PURGED", dtype=object)
    split_arr[splits.train_idx] = "TRAIN"
    split_arr[splits.val_fit_idx] = "VAL_FIT"
    split_arr[splits.val_select_idx] = "VAL_SELECT"
    split_arr[splits.holdout_idx] = "LOCKED_HOLDOUT"
    panel["split_v3"] = split_arr

    return panel, feature_cols, splits
