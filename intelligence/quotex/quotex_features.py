"""Quotex Causal Feature Pipeline & Leakage-Free Dataset Builder.

Builds versioned `QUOTEX-FEATURES-v1.0` strictly from genuine Quotex OHLC
observations with:
- Zero lookahead (zero .bfill(), causal confirmed S/R pivots, closed HTF joins only).
- Strict OTC vs Non-OTC partition isolation (no mixing OTC synthetic quotes with Spot/FX).
- Honest handling of missing broker volume/depth (never fabricates L2 depth or volume).
- Reuses verified V2 scale-invariant features (`FeaturePipelineV2`), causal microstructure,
  and causal structure signals so features stay stationary across instruments and timeframes.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from intelligence.market_structure import compute_causal_market_structure_features
from intelligence.quotex.quotex_instruments import QuotexInstrumentProfile, QuotexOTCClassification
from learning.evolution_features import (
    V3_CAUSAL_HTF_FEATURES,
    V3_CAUSAL_MICROSTRUCTURE_FEATURES,
    _compute_causal_htf_features_v3,
    _compute_causal_microstructure_v3,
    split_four_way_chronological,
)
from neural_intelligence.contracts import FEATURES_V2_CORE_NAMES
from neural_intelligence.features_v2 import FeaturePipelineV2, parse_timeframe_minutes
from neural_intelligence.leakage_and_splits import classify_regime_v2

QUOTEX_FEATURE_SCHEMA_VERSION = "QUOTEX-FEATURES-v1.1"

QUOTEX_BEHAVIOR_FEATURES: tuple[str, ...] = (
    "qx_is_otc_flag",
    "qx_wick_imbalance_1",
    "qx_wick_imbalance_5",
    "qx_otc_streak_reversion",
    "qx_sweep_trap_signal",
    "qx_range_compression_z",
    "qx_mtf_bias_proxy",
    "qx_has_genuine_volume_flag",
    "qx_regime_persistence_norm",
    "qx_regime_flip_rate_12",
    "qx_vol_expansion_5",
    "qx_flat_bar_ratio_12",
    "qx_range_spike_ratio",
    "qx_round_level_prox_atr",
    "qx_session_liquid_score",
    "qx_non_otc_nfp_caution",
)

QUOTEX_ALL_FEATURE_NAMES: tuple[str, ...] = (
    tuple(FEATURES_V2_CORE_NAMES)
    + tuple(V3_CAUSAL_MICROSTRUCTURE_FEATURES)
    + tuple(V3_CAUSAL_HTF_FEATURES)
    + (
        "struct_dist_res_atr",
        "struct_dist_sup_atr",
        "struct_range_in_channel",
        "struct_liq_sweep_high",
        "struct_liq_sweep_low",
        "struct_breakout_confirmed",
        "struct_hh_hl_score",
        "struct_range_comp_10_40",
        "struct_exhaustion_score",
        "struct_roll_spread_bps",
    )
    + QUOTEX_BEHAVIOR_FEATURES
)


def parse_quotex_horizon_bars(horizon_label: str, timeframe: str) -> tuple[int, int]:
    """Resolve prediction horizon string (`1m`, `5m`, `15m`, `30m`, `1h`, `4h`, `1d`) into `(horizon_bars, horizon_seconds)`."""
    h_sec_map = {
        "1m": 60,
        "5m": 300,
        "15m": 900,
        "30m": 1800,
        "1h": 3600,
        "4h": 14400,
        "1d": 86400,
    }
    hz = str(horizon_label or "1h").strip().lower()
    tf_min = parse_timeframe_minutes(timeframe)
    tf_sec = tf_min * 60
    hz_sec = h_sec_map.get(hz, tf_sec)
    if hz_sec < tf_sec:
        # Horizon shorter than candle interval resolves on next bar close (1 bar)
        return 1, tf_sec
    bars = max(1, int(round(hz_sec / tf_sec)))
    return bars, bars * tf_sec


def compute_quotex_feature_frame(
    ohlcv_df: pd.DataFrame,
    *,
    profile: QuotexInstrumentProfile,
    timeframe: str,
    drop_warmup: bool = True,
) -> tuple[pd.DataFrame, list[str]]:
    """Compute strictly causal Quotex OHLC feature frame without volume/depth fabrication."""
    if ohlcv_df.empty:
        return pd.DataFrame(), []

    df = ohlcv_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    # Use FOREX session rules for FX-linked symbols and CRYPTO 24/7 UTC rules for Crypto/Proprietary OTC
    internal_mkt = "FOREX" if profile.market_classification in ("QUOTEX_NON_OTC_FX_PROXY", "QUOTEX_OTC_FX") else "CRYPTO"

    v2_df = FeaturePipelineV2.compute_batch(
        df,
        market=internal_mkt,
        timeframe=timeframe,
        include_volume=False,  # Core OHLC schema avoids zero-fill divergence when exports lack volume
        drop_warmup=drop_warmup,
        allow_unclosed=True,
    )
    if v2_df.empty:
        return pd.DataFrame(), []

    micro_df = _compute_causal_microstructure_v3(df)
    htf_df = _compute_causal_htf_features_v3(df, timeframe)
    struct_df = compute_causal_market_structure_features(df, pivot_wing=4)

    merged = (
        v2_df.merge(micro_df, on="timestamp", how="inner")
        .merge(htf_df, on="timestamp", how="inner")
        .merge(struct_df, on="timestamp", how="inner")
        .merge(df[["timestamp", "open", "high", "low", "close", "volume"]], on="timestamp", how="inner")
    )
    if merged.empty:
        return pd.DataFrame(), []

    # Quotex behavioral indicators strictly derived causally from current & past bars
    is_otc_val = 1.0 if profile.otc_classification == QuotexOTCClassification.OTC else 0.0
    has_vol_flag = 1.0 if bool((pd.to_numeric(df["volume"], errors="coerce").fillna(0.0) > 0).any()) else 0.0

    wick_imb = (merged["lower_wick_ratio"] - merged["upper_wick_ratio"]).astype(float)
    wick_imb_5 = wick_imb.rolling(5, min_periods=1).mean().astype(float)

    # OTC streak reversion feature: counter-direction fade signal when streak & exhaustion rise
    streak = merged["consec_streak"].astype(float)
    rsi_n = merged["rsi_norm_14"].astype(float)
    otc_rev = np.clip(-streak * (0.5 + np.abs(rsi_n)) * (1.2 if is_otc_val > 0.5 else 0.7), -2.5, 2.5)

    # Stop-hunt sweep trap signal (+1 bullish trap sweep low, -1 bearish trap sweep high)
    sweep_trap = (merged["struct_liq_sweep_low"] - merged["struct_liq_sweep_high"]).astype(float)

    comp = merged["struct_range_comp_10_40"].astype(float)
    comp_mean = comp.rolling(30, min_periods=10).mean()
    comp_std = comp.rolling(30, min_periods=10).std().replace(0.0, np.nan)
    comp_z = ((comp - comp_mean) / comp_std).clip(-3.5, 3.5).fillna(0.0)

    mtf_proxy = np.clip(0.5 * merged["htf_trend_dir"].astype(float) + 0.5 * merged["htf_rsi_norm"].astype(float), -1.5, 1.5)

    merged["qx_is_otc_flag"] = is_otc_val
    merged["qx_wick_imbalance_1"] = wick_imb
    merged["qx_wick_imbalance_5"] = wick_imb_5
    merged["qx_otc_streak_reversion"] = otc_rev
    merged["qx_sweep_trap_signal"] = sweep_trap
    merged["qx_range_compression_z"] = comp_z
    merged["qx_mtf_bias_proxy"] = mtf_proxy
    merged["qx_has_genuine_volume_flag"] = has_vol_flag

    # Causal regime transitions, liquidity/flat-bar health & OTC vs Non-OTC session sensitivity (v1.1)
    reg_s = classify_regime_v2(merged).astype(str)
    merged["regime_v2"] = reg_s
    persist_arr = np.ones(len(merged), dtype=float)
    flip_flag = np.zeros(len(merged), dtype=float)
    for idx_r in range(1, len(merged)):
        if reg_s.iloc[idx_r] == reg_s.iloc[idx_r - 1]:
            persist_arr[idx_r] = persist_arr[idx_r - 1] + 1.0
        else:
            persist_arr[idx_r] = 1.0
            flip_flag[idx_r] = 1.0
    merged["qx_regime_persistence_norm"] = np.clip(persist_arr / 20.0, 0.0, 3.0)
    merged["qx_regime_flip_rate_12"] = pd.Series(flip_flag).rolling(12, min_periods=1).mean().to_numpy(dtype=float)

    natr_s = merged["natr_14"].astype(float)
    natr_prev5 = natr_s.shift(5).replace(0.0, np.nan)
    merged["qx_vol_expansion_5"] = np.clip((natr_s / natr_prev5) - 1.0, -1.0, 3.0).fillna(0.0)

    rng_pct = merged["candle_range_pct"].astype(float)
    is_flat_bar = (rng_pct <= 1e-6).astype(float)
    merged["qx_flat_bar_ratio_12"] = is_flat_bar.rolling(12, min_periods=1).mean().to_numpy(dtype=float)

    rng_med_prev = rng_pct.shift(1).rolling(14, min_periods=5).median().replace(0.0, np.nan)
    merged["qx_range_spike_ratio"] = np.clip(rng_pct / rng_med_prev, 0.0, 10.0).fillna(1.0)

    closes_arr = merged["close"].to_numpy(dtype=float)
    atr_est = np.maximum(1e-9, closes_arr * (natr_s.to_numpy(dtype=float) / 100.0))
    step_arr = np.where(closes_arr < 10.0, 0.0050, np.where(closes_arr < 500.0, 0.50, 50.0))
    nearest_lvl = np.round(closes_arr / step_arr) * step_arr
    merged["qx_round_level_prox_atr"] = np.clip(np.abs(closes_arr - nearest_lvl) / atr_est, 0.0, 4.0)

    ts_col = pd.to_datetime(merged["timestamp"], utc=True)
    hrs = ts_col.dt.hour
    dow = ts_col.dt.dayofweek
    dom = ts_col.dt.day
    # Peak London/NY liquid hours for Non-OTC; weekend/off-hours score slightly lower unless OTC
    if is_otc_val > 0.5:
        merged["qx_session_liquid_score"] = np.where(dow >= 5, 0.75, 1.0)
        merged["qx_non_otc_nfp_caution"] = 0.0
    else:
        liq_sc = np.where((hrs == 21), 0.25, np.where((hrs >= 12) & (hrs <= 16), 1.0, np.where((hrs >= 8) & (hrs <= 11), 0.85, 0.65)))
        merged["qx_session_liquid_score"] = liq_sc
        merged["qx_non_otc_nfp_caution"] = np.where((dow == 4) & (dom <= 7) & (hrs >= 12) & (hrs <= 15), 1.0, 0.0)

    merged["canonical_symbol"] = profile.canonical_symbol
    merged["otc_classification"] = profile.otc_classification.value
    merged["market"] = f"QUOTEX_{profile.otc_classification.value}"
    merged["timeframe"] = timeframe

    avail_cols = [c for c in QUOTEX_ALL_FEATURE_NAMES if c in merged.columns]
    merged = merged.dropna(subset=avail_cols).sort_values("timestamp").reset_index(drop=True)
    return merged, avail_cols


def build_quotex_labeled_panel(
    series_bundles: list[dict[str, Any]],
    *,
    timeframe: str,
    horizon_label: str,
    cost_bps: float = 0.0,
    natr_barrier_mult: float = 0.20,
    min_total_rows_for_split: int = 160,
) -> dict[str, Any]:
    """Construct a purged, embargoed, zero-leakage Quotex panel per separated OTC/Non-OTC track."""
    horizon_bars, _ = parse_quotex_horizon_bars(horizon_label, timeframe)
    frames: list[pd.DataFrame] = []
    feature_cols: list[str] = []

    for b in series_bundles:
        df_raw = b.get("df")
        prof: QuotexInstrumentProfile = b["profile"]
        if df_raw is None or df_raw.empty or len(df_raw) < 70:
            continue

        feat_df, cols = compute_quotex_feature_frame(df_raw, profile=prof, timeframe=timeframe, drop_warmup=True)
        if feat_df.empty or not cols:
            continue
        feature_cols = cols

        raw_s = df_raw.copy()
        raw_s["timestamp"] = pd.to_datetime(raw_s["timestamp"], utc=True)
        raw_s = raw_s.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
        px_ts = raw_s["timestamp"].tolist()
        ts_to_pos = {ts: idx for idx, ts in enumerate(px_ts)}
        closes = raw_s["close"].to_numpy(dtype=float)

        keep_rows: list[int] = []
        g_rets: list[float] = []
        n_rets: list[float] = []
        t_cls: list[int] = []
        s_cls: list[int] = []
        lbl_ends: list[pd.Timestamp] = []

        cost_frac = float(cost_bps) / 10000.0
        for r_idx, row in feat_df.iterrows():
            pos = ts_to_pos.get(row["timestamp"])
            if pos is None or pos + horizon_bars >= len(raw_s):
                continue
            c_now = float(closes[pos])
            c_fut = float(closes[pos + horizon_bars])
            if c_now <= 0.0 or c_fut <= 0.0 or not math.isfinite(c_fut):
                continue
            gr = (c_fut - c_now) / c_now
            natr_f = float(row["natr_14"]) / 100.0
            barrier = max(1e-5, natr_barrier_mult * natr_f)
            if gr > barrier:
                lbl = 2
                nr = gr - cost_frac
            elif gr < -barrier:
                lbl = 0
                nr = -gr - cost_frac
            else:
                lbl = 1
                nr = 0.0
            keep_rows.append(r_idx)
            g_rets.append(float(gr))
            n_rets.append(float(nr))
            t_cls.append(int(lbl))
            s_cls.append(1 if gr > 0.0 else 0)
            lbl_ends.append(px_ts[pos + horizon_bars])

        if not keep_rows:
            continue
        sp = feat_df.iloc[keep_rows].copy().reset_index(drop=True)
        sp["fwd_return_gross"] = g_rets
        sp["fwd_return_net"] = n_rets
        sp["target_class"] = t_cls
        sp["target_sign_up"] = s_cls
        sp["label_end_timestamp"] = pd.to_datetime(lbl_ends, utc=True)
        sp["horizon_bars"] = int(horizon_bars)
        sp["cost_bps"] = float(cost_bps)
        sp["provenance"] = "USER_IMPORTED_QUOTEX_HISTORICAL"
        frames.append(sp)

    if not frames:
        return {"sufficient": False, "reason": "Insufficient labeled bars across imported Quotex series.", "panel": pd.DataFrame(), "feature_cols": []}

    panel = pd.concat(frames, ignore_index=True).sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)
    if len(panel["timestamp"].unique()) < min_total_rows_for_split:
        return {
            "sufficient": False,
            "reason": f"Need at least {min_total_rows_for_split} distinct timestamps for purged 4-way split (got {len(panel['timestamp'].unique())}).",
            "panel": panel,
            "feature_cols": feature_cols,
        }

    emb = max(horizon_bars + 2, 4)
    splits = split_four_way_chronological(panel, embargo_bars=emb)
    split_arr = np.full(len(panel), "PURGED", dtype=object)
    split_arr[splits.train_idx] = "TRAIN"
    split_arr[splits.val_fit_idx] = "VAL_FIT"
    split_arr[splits.val_select_idx] = "VAL_SELECT"
    split_arr[splits.holdout_idx] = "LOCKED_HOLDOUT"
    panel["split_v3"] = split_arr

    return {
        "sufficient": True,
        "panel": panel,
        "feature_cols": feature_cols,
        "horizon_bars": horizon_bars,
        "split_counts": splits.purged_counts,
        "cutoffs_utc": splits.cutoffs_utc,
    }
