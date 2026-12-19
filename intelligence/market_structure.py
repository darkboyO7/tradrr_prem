"""Next-Generation Market Structure, Behavioral Price Action, Order-Flow & Cross-Currency Intelligence.

All computations strictly respect causality (t <= prediction_timestamp_utc):
- Confirmed Pivot Support/Resistance uses backward lag `w` (a pivot at j is ONLY
  revealed at bar j + w, preventing future-high/low leakage).
- Rolling Order-Flow Toxicity (VPIN) and Roll Effective Spread reflect causal volume flow.
- NSE Opening Range Breakout & Overnight Gaps strictly use intraday bars <= t in IST.
- Forex Currency-Strength Decomposition computes USD/EUR/GBP/CHF/CAD/AUD latent strength
  cross-sectionally at t and identifies residual mispricing vs fair factor return.
"""

from __future__ import annotations

import math
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

_IST_TZ = ZoneInfo("Asia/Kolkata")

STRUCTURE_FEATURES: tuple[str, ...] = (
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

CRYPTO_ORDERFLOW_FEATURES: tuple[str, ...] = (
    "of_taker_buy_ratio_1",
    "of_imbalance_1",
    "of_imbalance_4",
    "of_imbalance_12",
    "of_vpin_20",
    "of_avg_trade_size_z24",
    "of_trade_intensity_z24",
    "of_perp_spot_basis_bps",
    "of_funding_rate_bps",
    "of_funding_z72",
    # Stage 22: derivatives flow divergence, leverage share, basis regime & flow absorption
    "of_perp_imbalance_1",
    "of_perp_imbalance_4",
    "of_spot_perp_imb_div_4",
    "of_perp_vol_share_z24",
    "of_basis_z24",
    "of_funding_chg_8",
    "of_flow_absorption_4",
    # Stage 23: price impact, liquidity deterioration & volume bursts
    "of_price_impact_1",
    "of_liquidity_deterior_z24",
    "of_vol_burst_ratio",
)

CRYPTO_POSITIONING_FEATURES: tuple[str, ...] = (
    "pos_oi_chg_4",
    "pos_oi_z24",
    "pos_top_vs_retail_ls_spread",
    "pos_top_ls_z24",
    "pos_taker_ls_ratio_z24",
)

NSE_BEHAVIOR_FEATURES: tuple[str, ...] = (
    "nse_overnight_gap_atr",
    "nse_orb_pos",
    "nse_intraday_progress",
)

FOREX_FACTOR_FEATURES: tuple[str, ...] = (
    "fx_base_strength_4",
    "fx_quote_strength_4",
    "fx_strength_spread_4",
    "fx_base_strength_24",
    "fx_quote_strength_24",
    "fx_strength_spread_24",
    "fx_pair_residual_4",
)


def compute_causal_market_structure_features(ohlcv_df: pd.DataFrame, *, pivot_wing: int = 5) -> pd.DataFrame:
    """Compute strictly backward-looking S/R liquidity zones, stop-hunts, HH/HL, and Roll spread."""
    df = ohlcv_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    n = len(df)

    tr = np.zeros(n, dtype=float)
    for i in range(n):
        if i == 0:
            tr[i] = max(1e-12, h[i] - l[i])
        else:
            tr[i] = max(1e-12, h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    atr14 = pd.Series(tr).ewm(alpha=1.0 / 14.0, min_periods=10, adjust=False).mean().to_numpy(dtype=float)
    atr14 = np.maximum(atr14, 1e-12)

    # Strictly causal confirmed pivot at bar j = t - w (window [t-2*w .. t] strictly <= t!)
    w = int(pivot_wing)
    res_lvl = np.full(n, np.nan, dtype=float)
    sup_lvl = np.full(n, np.nan, dtype=float)
    hh_hl = np.zeros(n, dtype=float)

    prev_res = np.nan
    cur_res = np.nan
    prev_sup = np.nan
    cur_sup = np.nan

    for t in range(2 * w, n):
        j = t - w  # center bar strictly in past relative to decision bar t!
        win_h = h[t - 2 * w : t + 1]
        win_l = l[t - 2 * w : t + 1]
        if h[j] >= np.max(win_h) - 1e-12:
            prev_res = cur_res
            cur_res = h[j]
        if l[j] <= np.min(win_l) + 1e-12:
            prev_sup = cur_sup
            cur_sup = l[j]
        res_lvl[t] = cur_res
        sup_lvl[t] = cur_sup
        dh = ((cur_res - prev_res) / atr14[t]) if (np.isfinite(cur_res) and np.isfinite(prev_res)) else 0.0
        dl = ((cur_sup - prev_sup) / atr14[t]) if (np.isfinite(cur_sup) and np.isfinite(prev_sup)) else 0.0
        hh_hl[t] = float(np.clip(0.5 * (dh + dl), -4.0, 4.0))

    # Forward-fill missing levels cleanly with rolling bounds (NEVER bfill!)
    roll_h20 = pd.Series(h).rolling(20, min_periods=1).max().to_numpy(dtype=float)
    roll_l20 = pd.Series(l).rolling(20, min_periods=1).min().to_numpy(dtype=float)
    res_eff = np.where(np.isfinite(res_lvl), res_lvl, roll_h20)
    sup_eff = np.where(np.isfinite(sup_lvl), sup_lvl, roll_l20)

    prev_res_eff = np.roll(res_eff, 1)
    prev_sup_eff = np.roll(sup_eff, 1)
    prev_res_eff[0] = res_eff[0]
    prev_sup_eff[0] = sup_eff[0]

    dist_res = np.clip((res_eff - c) / atr14, -8.0, 8.0)
    dist_sup = np.clip((c - sup_eff) / atr14, -8.0, 8.0)
    span = np.maximum(1e-12, res_eff - sup_eff)
    range_in_ch = np.clip((c - sup_eff) / span, -0.5, 1.5)

    sweep_hi = ((h > prev_res_eff) & (c < prev_res_eff)).astype(float)
    sweep_lo = ((l < prev_sup_eff) & (c > prev_sup_eff)).astype(float)

    body_frac = np.abs(c - o) / np.maximum(1e-12, h - l)
    brk_conf = np.where(
        (c > prev_res_eff) & (c > o) & (body_frac > 0.50),
        1.0,
        np.where((c < prev_sup_eff) & (c < o) & (body_frac > 0.50), -1.0, 0.0),
    )

    h10 = pd.Series(h).rolling(10, min_periods=10).max()
    l10 = pd.Series(l).rolling(10, min_periods=10).min()
    h40 = pd.Series(h).rolling(40, min_periods=40).max()
    l40 = pd.Series(l).rolling(40, min_periods=40).min()
    comp_10_40 = ((h10 - l10) / (h40 - l40).replace(0.0, np.nan)).clip(0.0, 1.0).fillna(0.5)

    # Exhaustion score: large range spike with adverse close rejection
    bar_rng_atr = (h - l) / atr14
    clv = (2.0 * c - l - h) / np.maximum(1e-12, h - l)
    exhaustion = np.clip(bar_rng_atr * (-clv), -4.0, 4.0)

    # Causal Richard Roll (1984) effective spread estimate in bps from serial covariance
    dp = pd.Series(c).diff()
    dp_lag = dp.shift(1)
    cov_s = dp.rolling(20, min_periods=15).cov(dp_lag).fillna(0.0)
    roll_abs = np.where(cov_s < 0.0, 2.0 * np.sqrt(np.maximum(0.0, -cov_s.to_numpy(dtype=float))), 0.0)
    roll_bps = np.clip((roll_abs / np.maximum(1e-12, c)) * 10000.0, 0.0, 150.0)

    return pd.DataFrame({
        "timestamp": df["timestamp"],
        "struct_dist_res_atr": dist_res,
        "struct_dist_sup_atr": dist_sup,
        "struct_range_in_channel": range_in_ch,
        "struct_liq_sweep_high": sweep_hi,
        "struct_liq_sweep_low": sweep_lo,
        "struct_breakout_confirmed": brk_conf,
        "struct_hh_hl_score": hh_hl,
        "struct_range_comp_10_40": comp_10_40.to_numpy(dtype=float),
        "struct_exhaustion_score": exhaustion,
        "struct_roll_spread_bps": roll_bps,
    })


def compute_crypto_orderflow_features(of_df: pd.DataFrame) -> pd.DataFrame:
    """Compute causal Binance Spot order-flow, VPIN, perp basis & funding extremism features."""
    df = of_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    vol = pd.to_numeric(df["volume"], errors="coerce").clip(lower=1e-12)
    t_buy = pd.to_numeric(df["taker_buy_base"], errors="coerce").clip(lower=0.0)
    t_sell = np.maximum(0.0, vol - t_buy)

    ratio_1 = (t_buy / vol).clip(0.0, 1.0)
    imb_1 = 2.0 * ratio_1 - 1.0

    net_flow = t_buy - t_sell
    abs_flow = (t_buy - t_sell).abs()

    imb_4 = (net_flow.rolling(4, min_periods=4).sum() / vol.rolling(4, min_periods=4).sum().clip(lower=1e-12)).clip(-1.0, 1.0)
    imb_12 = (net_flow.rolling(12, min_periods=12).sum() / vol.rolling(12, min_periods=12).sum().clip(lower=1e-12)).clip(-1.0, 1.0)
    vpin_20 = (abs_flow.rolling(20, min_periods=20).sum() / vol.rolling(20, min_periods=20).sum().clip(lower=1e-12)).clip(0.0, 1.0)

    q_vol = pd.to_numeric(df["quote_volume"], errors="coerce").clip(lower=1e-12)
    n_trd = pd.to_numeric(df["num_trades"], errors="coerce").clip(lower=1.0)
    log_sz = np.log(q_vol / n_trd)
    sz_mean = log_sz.rolling(24, min_periods=12).mean()
    sz_std = log_sz.rolling(24, min_periods=12).std().replace(0.0, np.nan)
    avg_sz_z = ((log_sz - sz_mean) / sz_std).clip(-4.0, 4.0)

    log_cnt = np.log(n_trd)
    cnt_mean = log_cnt.rolling(24, min_periods=12).mean()
    cnt_std = log_cnt.rolling(24, min_periods=12).std().replace(0.0, np.nan)
    trd_int_z = ((log_cnt - cnt_mean) / cnt_std).clip(-4.0, 4.0)

    c_spot = pd.to_numeric(df["close"], errors="coerce").clip(lower=1e-12)
    c_perp = pd.to_numeric(df.get("perp_close", c_spot), errors="coerce").fillna(c_spot)
    basis_bps = (((c_perp - c_spot) / c_spot) * 10000.0).clip(-200.0, 200.0)

    f_bps = (pd.to_numeric(df.get("funding_rate", 0.0), errors="coerce").fillna(0.0) * 10000.0).clip(-100.0, 100.0)
    f_mean = f_bps.rolling(72, min_periods=24).mean()
    f_std = f_bps.rolling(72, min_periods=24).std().replace(0.0, np.nan)
    f_z = ((f_bps - f_mean) / f_std).clip(-4.0, 4.0).fillna(0.0)
    f_chg_8 = (f_bps - f_bps.shift(8)).clip(-50.0, 50.0).fillna(0.0)

    # Derivatives perpetual order-flow vs spot flow divergence & absorption (strictly causal)
    has_perp_flow = "perp_volume" in df.columns and "perp_taker_buy_base" in df.columns
    if has_perp_flow:
        p_vol = pd.to_numeric(df["perp_volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
        p_buy = pd.to_numeric(df["perp_taker_buy_base"], errors="coerce").fillna(0.0).clip(lower=0.0)
        p_sell = np.maximum(0.0, p_vol - p_buy)
        p_imb_1 = ((p_buy - p_sell) / p_vol.clip(lower=1e-12)).clip(-1.0, 1.0).where(p_vol > 0, 0.0)
        p_imb_4 = ((p_buy - p_sell).rolling(4, min_periods=4).sum() / p_vol.rolling(4, min_periods=4).sum().clip(lower=1e-12)).clip(-1.0, 1.0).fillna(0.0)
        p_share = (p_vol / (vol + p_vol).clip(lower=1e-12)).clip(0.0, 1.0)
        ps_mean = p_share.rolling(24, min_periods=12).mean()
        ps_std = p_share.rolling(24, min_periods=12).std().replace(0.0, np.nan)
        p_share_z = ((p_share - ps_mean) / ps_std).clip(-4.0, 4.0).fillna(0.0)
    else:
        p_imb_1 = pd.Series(0.0, index=df.index)
        p_imb_4 = pd.Series(0.0, index=df.index)
        p_share_z = pd.Series(0.0, index=df.index)

    spot_perp_div_4 = (imb_4.fillna(0.0) - p_imb_4).clip(-2.0, 2.0)
    b_mean = basis_bps.rolling(24, min_periods=12).mean()
    b_std = basis_bps.rolling(24, min_periods=12).std().replace(0.0, np.nan)
    basis_z24 = ((basis_bps - b_mean) / b_std).clip(-4.0, 4.0).fillna(0.0)

    r1 = np.log(c_spot / c_spot.shift(1).clip(lower=1e-12)).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    r4 = np.log(c_spot / c_spot.shift(4).clip(lower=1e-12)).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    rv20 = (r1.rolling(20, min_periods=10).std().shift(1) * 2.0).clip(lower=1e-5)
    flow_abs_4 = (imb_4.fillna(0.0) - np.tanh(r4 / rv20)).clip(-2.0, 2.0).fillna(0.0)

    # Stage 23: Amihud-style price impact, liquidity deterioration & volume burst ratio (causal)
    qv_lag_mean = q_vol.rolling(24, min_periods=12).mean().shift(1).clip(lower=1e-12)
    vol_burst = (q_vol / qv_lag_mean).clip(0.0, 20.0).fillna(1.0)
    amihud_1 = (r1.abs() * 10000.0 / vol_burst.clip(lower=0.05)).clip(0.0, 500.0)
    am_mean = amihud_1.rolling(24, min_periods=12).mean().shift(1)
    am_std = amihud_1.rolling(24, min_periods=12).std().shift(1).replace(0.0, np.nan)
    liq_det_z = ((amihud_1 - am_mean) / am_std).clip(-4.0, 4.0).fillna(0.0)

    return pd.DataFrame({
        "timestamp": df["timestamp"],
        "of_taker_buy_ratio_1": ratio_1,
        "of_imbalance_1": imb_1,
        "of_imbalance_4": imb_4.fillna(0.0),
        "of_imbalance_12": imb_12.fillna(0.0),
        "of_vpin_20": vpin_20.fillna(0.25),
        "of_avg_trade_size_z24": avg_sz_z.fillna(0.0),
        "of_trade_intensity_z24": trd_int_z.fillna(0.0),
        "of_perp_spot_basis_bps": basis_bps.fillna(0.0),
        "of_funding_rate_bps": f_bps,
        "of_funding_z72": f_z,
        "of_perp_imbalance_1": p_imb_1.fillna(0.0),
        "of_perp_imbalance_4": p_imb_4.fillna(0.0),
        "of_spot_perp_imb_div_4": spot_perp_div_4.fillna(0.0),
        "of_perp_vol_share_z24": p_share_z.fillna(0.0),
        "of_basis_z24": basis_z24.fillna(0.0),
        "of_funding_chg_8": f_chg_8.fillna(0.0),
        "of_flow_absorption_4": flow_abs_4.fillna(0.0),
        "of_price_impact_1": amihud_1.fillna(0.0),
        "of_liquidity_deterior_z24": liq_det_z.fillna(0.0),
        "of_vol_burst_ratio": vol_burst.fillna(1.0),
    })


def compute_crypto_positioning_features(pos_df: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly causal derivatives OI buildup & smart-money vs retail positioning divergence."""
    if pos_df is None or pos_df.empty:
        return pd.DataFrame(columns=["timestamp", *CRYPTO_POSITIONING_FEATURES])
    df = pos_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    oi = pd.to_numeric(df.get("oi_contracts", np.nan), errors="coerce").ffill().clip(lower=1e-9)
    oi_chg_4 = oi.pct_change(4).clip(-0.5, 0.5).fillna(0.0)
    oi_m = oi.rolling(24, min_periods=8).mean().shift(1)
    oi_s = oi.rolling(24, min_periods=8).std().shift(1).replace(0.0, np.nan)
    oi_z24 = ((oi - oi_m) / oi_s).clip(-4.0, 4.0).fillna(0.0)

    tp = pd.to_numeric(df.get("top_trader_ls_ratio", 1.0), errors="coerce").ffill().fillna(1.0)
    gl = pd.to_numeric(df.get("global_ls_ratio", 1.0), errors="coerce").ffill().fillna(1.0)
    tk = pd.to_numeric(df.get("taker_buy_sell_ratio", 1.0), errors="coerce").ffill().fillna(1.0)

    spread = (tp - gl).clip(-3.0, 3.0).fillna(0.0)
    tp_z = ((tp - tp.rolling(24, min_periods=8).mean().shift(1)) / tp.rolling(24, min_periods=8).std().shift(1).replace(0.0, np.nan)).clip(-4.0, 4.0).fillna(0.0)
    tk_z = ((tk - tk.rolling(24, min_periods=8).mean().shift(1)) / tk.rolling(24, min_periods=8).std().shift(1).replace(0.0, np.nan)).clip(-4.0, 4.0).fillna(0.0)

    return pd.DataFrame({
        "timestamp": df["timestamp"],
        "pos_oi_chg_4": oi_chg_4,
        "pos_oi_z24": oi_z24,
        "pos_top_vs_retail_ls_spread": spread,
        "pos_top_ls_z24": tp_z,
        "pos_taker_ls_ratio_z24": tk_z,
    })


def compute_nse_behavior_features(ohlcv_df: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Compute strictly causal NSE session gap, opening-range breakout & session clock."""
    df = ohlcv_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    c = df["close"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    o = df["open"].to_numpy(dtype=float)
    n = len(df)

    tr = np.maximum(h - l, np.maximum(np.abs(h - np.roll(c, 1)), np.abs(l - np.roll(c, 1))))
    tr[0] = h[0] - l[0]
    atr14 = pd.Series(tr).ewm(alpha=1.0 / 14.0, min_periods=10, adjust=False).mean().to_numpy(dtype=float)
    atr14 = np.maximum(atr14, 1e-12)

    ist_dt = df["timestamp"].dt.tz_convert(_IST_TZ)
    dates = ist_dt.dt.date.to_numpy()
    mins_of_day = (ist_dt.dt.hour * 60 + ist_dt.dt.minute).to_numpy()

    gap_atr = np.zeros(n, dtype=float)
    orb_pos = np.full(n, 0.5, dtype=float)
    sess_prog = np.clip((mins_of_day - (9 * 60 + 15)) / 375.0, 0.0, 1.0)

    if timeframe == "1d":
        for i in range(1, n):
            gap_atr[i] = float(np.clip((o[i] - c[i - 1]) / atr14[i], -5.0, 5.0))
        orb_pos = np.clip((c - l) / np.maximum(1e-12, h - l), 0.0, 1.0)
    else:
        cur_date = None
        day_gap = 0.0
        orb_h = -1.0
        orb_l = 1e18
        for i in range(n):
            if dates[i] != cur_date:
                cur_date = dates[i]
                day_gap = float(np.clip((o[i] - c[i - 1]) / atr14[i], -5.0, 5.0)) if i > 0 else 0.0
                orb_h = h[i]
                orb_l = l[i]
            elif mins_of_day[i] <= (9 * 60 + 45):  # opening 30-min strictly up to bar i <= t
                orb_h = max(orb_h, h[i])
                orb_l = min(orb_l, l[i])
            gap_atr[i] = day_gap
            orb_pos[i] = float(np.clip((c[i] - orb_l) / max(1e-12, orb_h - orb_l), -1.0, 2.0))

    return pd.DataFrame({
        "timestamp": df["timestamp"],
        "nse_overnight_gap_atr": gap_atr,
        "nse_orb_pos": orb_pos,
        "nse_intraday_progress": sess_prog,
    })


def compute_fx_currency_strength_features(fx_panel_df: pd.DataFrame) -> pd.DataFrame:
    """Compute cross-sectional currency strength decomposition (USD/EUR/GBP/CHF/CAD/AUD) at t."""
    work = fx_panel_df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], utc=True)
    work = work.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)

    # Build 4-bar and 24-bar closed returns per symbol strictly backward
    ret4_s = work.groupby("canonical_symbol")["log_return_1"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    ret24_s = work["log_return_24"]
    work["_r4"] = ret4_s.fillna(0.0)
    work["_r24"] = ret24_s.fillna(0.0)

    piv4 = work.pivot_table(index="timestamp", columns="canonical_symbol", values="_r4", aggfunc="last").fillna(0.0)
    piv24 = work.pivot_table(index="timestamp", columns="canonical_symbol", values="_r24", aggfunc="last").fillna(0.0)

    pair_defs: dict[str, tuple[str, str]] = {
        "FX:EURUSD": ("EUR", "USD"),
        "FX:GBPUSD": ("GBP", "USD"),
        "FX:AUDUSD": ("AUD", "USD"),
        "FX:USDCHF": ("USD", "CHF"),
        "FX:USDCAD": ("USD", "CAD"),
        "FX:EURGBP": ("EUR", "GBP"),
        "FX:EURCHF": ("EUR", "CHF"),
    }
    currencies = ["USD", "EUR", "GBP", "CHF", "CAD", "AUD"]

    def _solve_strength(piv: pd.DataFrame) -> dict[str, pd.Series]:
        # Strength of currency C = mean of (+r if C is base else -r if C is quote) across all closed pairs at t
        res: dict[str, pd.Series] = {}
        for ccy in currencies:
            terms = []
            for pair, (b, q) in pair_defs.items():
                if pair not in piv.columns:
                    continue
                if b == ccy:
                    terms.append(piv[pair])
                elif q == ccy:
                    terms.append(-piv[pair])
            res[ccy] = (pd.concat(terms, axis=1).mean(axis=1) * 100.0) if terms else pd.Series(0.0, index=piv.index)
        return res

    s4 = _solve_strength(piv4)
    s24 = _solve_strength(piv24)

    base_s4 = np.zeros(len(work), dtype=float)
    quote_s4 = np.zeros(len(work), dtype=float)
    base_s24 = np.zeros(len(work), dtype=float)
    quote_s24 = np.zeros(len(work), dtype=float)

    for sym, (b_ccy, q_ccy) in pair_defs.items():
        mask = work["canonical_symbol"] == sym
        if not mask.any():
            continue
        ts_sub = work.loc[mask, "timestamp"]
        base_s4[mask] = ts_sub.map(s4[b_ccy]).fillna(0.0).to_numpy()
        quote_s4[mask] = ts_sub.map(s4[q_ccy]).fillna(0.0).to_numpy()
        base_s24[mask] = ts_sub.map(s24[b_ccy]).fillna(0.0).to_numpy()
        quote_s24[mask] = ts_sub.map(s24[q_ccy]).fillna(0.0).to_numpy()

    work["fx_base_strength_4"] = base_s4
    work["fx_quote_strength_4"] = quote_s4
    work["fx_strength_spread_4"] = base_s4 - quote_s4
    work["fx_base_strength_24"] = base_s24
    work["fx_quote_strength_24"] = quote_s24
    work["fx_strength_spread_24"] = base_s24 - quote_s24
    # Relative dislocation: pair return vs currency strength fair implied return
    work["fx_pair_residual_4"] = (work["_r4"] * 100.0) - (base_s4 - quote_s4)

    return work.drop(columns=["_r4", "_r24"])
