"""Quotex Behavioral Price-Action & Market Structure Engine.

Implements Quotex-specific analytical intelligence from verified OHLCV data ONLY:
- Strictly separates Quotex OTC vs Non-OTC structural priors (OTC exhibits sharper
  spike exhaustion & mean-reversion traps; Non-OTC honors breakout follow-through).
- Never fabricates volume when `has_genuine_volume` is False, and never simulates
  unavailable L2 order-book depth.
- All pivot swing levels, breakouts, sweeps, exhaustion, regime states, and
  multi-timeframe confluences strictly obey causality (`t <= decision_timestamp_utc`).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from intelligence.market_structure import compute_causal_market_structure_features
from intelligence.quotex.quotex_instruments import QuotexOTCClassification


def _wilder_rsi(close: np.ndarray, period: int = 14) -> np.ndarray:
    s = pd.Series(close, dtype=float)
    d = s.diff()
    gain = d.clip(lower=0.0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    loss = (-d).clip(lower=0.0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0).to_numpy(dtype=float)


def _adx_di(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(close)
    h_s, l_s, c_s = pd.Series(high, dtype=float), pd.Series(low, dtype=float), pd.Series(close, dtype=float)
    prev_c = c_s.shift(1)
    tr = np.maximum(h_s - l_s, np.maximum((h_s - prev_c).abs(), (l_s - prev_c).abs())).fillna(h_s - l_s)
    up_move = h_s.diff().fillna(0.0)
    dn_move = (-l_s.diff()).fillna(0.0)
    plus_dm = np.where((up_move > dn_move) & (up_move > 0.0), up_move, 0.0)
    minus_dm = np.where((dn_move > up_move) & (dn_move > 0.0), dn_move, 0.0)

    atr = tr.ewm(alpha=1.0 / period, min_periods=min(period, max(1, n)), adjust=False).mean().replace(0.0, np.nan)
    p_di = 100.0 * pd.Series(plus_dm).ewm(alpha=1.0 / period, min_periods=min(period, max(1, n)), adjust=False).mean() / atr
    m_di = 100.0 * pd.Series(minus_dm).ewm(alpha=1.0 / period, min_periods=min(period, max(1, n)), adjust=False).mean() / atr
    dx = 100.0 * (p_di - m_di).abs() / (p_di + m_di).replace(0.0, np.nan)
    adx = dx.ewm(alpha=1.0 / period, min_periods=min(period, max(1, n)), adjust=False).mean()
    return (
        adx.fillna(15.0).to_numpy(dtype=float),
        p_di.fillna(20.0).to_numpy(dtype=float),
        m_di.fillna(20.0).to_numpy(dtype=float),
    )


def _round_level_distance_atr(price: float, atr_val: float) -> float:
    """Distance in ATR units to nearest psychological round step (adapted causally to price magnitude)."""
    if price <= 0.0 or atr_val <= 1e-12:
        return 0.0
    if price < 10.0:
        step = 0.0050
    elif price < 500.0:
        step = 0.50
    else:
        step = 500.0 if price >= 5000.0 else 50.0
    nearest = round(price / step) * step
    return round(float(min(4.0, abs(price - nearest) / atr_val)), 3)


def _classify_session_liquidity(last_ts_utc: Any, is_otc: bool) -> dict[str, Any]:
    """Identify causal UTC session context strictly from candle timestamp (no external proxies)."""
    ts = pd.Timestamp(last_ts_utc).tz_convert("UTC") if getattr(last_ts_utc, "tzinfo", None) else pd.Timestamp(last_ts_utc, tz="UTC")
    hr = int(ts.hour)
    mn = int(ts.minute)
    dow = int(ts.dayofweek)
    dom = int(ts.day)

    if is_otc:
        session = "WEEKEND_OTC_SESSION" if dow >= 5 else ("PEAK_OTC_HOURS" if 12 <= hr <= 20 else "OFF_HOURS_OTC")
        return {
            "session_window": session,
            "liquidity_prior": "SYNTHETIC_BROKER_PRICING",
            "macro_caution_flag": False,  # Macro calendar does NOT govern proprietary OTC pricing
            "rollover_illiquid": False,
        }

    # Non-OTC interbank / exchange session schedule
    is_rollover = (hr == 21) or (hr == 22 and mn <= 15)
    is_nfp_win = (dow == 4 and dom <= 7 and 12 <= hr <= 15)
    if is_rollover:
        session = "FX_ROLLOVER_THIN"
        liq_prior = "ROLLOVER_ILLIQUID"
    elif 12 <= hr <= 16:
        session = "LONDON_NY_OVERLAP"
        liq_prior = "PEAK_OVERLAP_LIQUID"
    elif 8 <= hr <= 11:
        session = "LONDON_SESSION"
        liq_prior = "ACTIVE_LIQUID"
    elif 0 <= hr <= 7:
        session = "TOKYO_ASIA_SESSION"
        liq_prior = "MODERATE_LIQUID"
    else:
        session = "NY_PM_WIND_DOWN"
        liq_prior = "MODERATE_THIN"

    return {
        "session_window": session,
        "liquidity_prior": liq_prior,
        "macro_caution_flag": bool(is_nfp_win),
        "rollover_illiquid": bool(is_rollover),
    }


def detect_unreliable_market_conditions(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    atr14: np.ndarray,
    atr50: np.ndarray,
    timestamps_utc: pd.Series,
    *,
    is_otc: bool,
) -> dict[str, Any]:
    """Detect frozen feeds, dead liquidity, outlier spike distortions & unreliable bars."""
    n = len(c)
    rng = np.maximum(0.0, h - l)
    eps = max(1e-9, float(np.nanmedian(c)) * 1e-7)
    is_flat = rng <= eps

    # Consecutive flat/frozen bars ending at current bar t
    frozen_run = 0
    for idx in range(n - 1, -1, -1):
        if is_flat[idx] or (idx > 0 and abs(c[idx] - c[idx - 1]) <= eps and abs(o[idx] - c[idx]) <= eps):
            frozen_run += 1
        else:
            break

    w20 = min(n, 20)
    flat_ratio_20 = float(np.mean(is_flat[-w20:])) if w20 > 0 else 0.0

    # Outlier spike check using STRICTLY previous bar ATR_{t-1} & sigma_{t-1} (zero self-dilution)
    atr_prev = float(atr14[-2]) if n >= 2 else float(atr14[-1])
    spike_mult = float(rng[-1] / max(atr_prev, 1e-12))

    ret_sigma_prev = 0.0
    if n >= 22:
        prev_rets = np.abs(np.diff(np.log(np.maximum(c[:-1], 1e-12))))
        med_ret = float(np.median(prev_rets[-20:]))
        last_ret = abs(math.log(max(c[-1], 1e-12) / max(c[-2], 1e-12)))
        ret_sigma_prev = float(last_ret / max(med_ret * 1.4826, 1e-9))

    w12 = min(n, 12)
    med_rng_12 = float(np.median(rng[-w12:])) if w12 > 0 else 0.0
    dead_ratio = float(med_rng_12 / max(float(atr50[-1]), 1e-12))

    sess = _classify_session_liquidity(timestamps_utc.iloc[-1], is_otc=is_otc)

    reasons: list[str] = []
    condition = "NORMAL"
    severe_unreliable = False

    if frozen_run >= 3 or flat_ratio_20 >= 0.40:
        condition = "FROZEN_FEED"
        severe_unreliable = True
        reasons.append(f"Frozen/flat feed detected ({frozen_run} consecutive flat bars; {flat_ratio_20*100:.0f}% flat in last 20 bars).")
    elif spike_mult >= 5.0 or ret_sigma_prev >= 7.0:
        condition = "SPIKE_DISTORTION"
        severe_unreliable = True
        reasons.append(f"Extreme outlier spike anomaly ({spike_mult:.1f}x prior ATR14; {ret_sigma_prev:.1f}x median log-return).")
    elif dead_ratio <= 0.16 and flat_ratio_20 >= 0.25:
        condition = "DEAD_LIQUIDITY"
        severe_unreliable = True
        reasons.append(f"Compressed dead liquidity (12-bar median range {dead_ratio:.2f}x ATR50; {flat_ratio_20*100:.0f}% flat).")
    elif sess["rollover_illiquid"]:
        condition = "SESSION_ROLLOVER_ILLIQUID"
        reasons.append("FX rollover wide-spread hour (21:00–22:15 UTC): elevated false-tick & spread uncertainty.")

    liquidity_state = (
        "FROZEN"
        if condition == "FROZEN_FEED"
        else ("DEAD_LIQUIDITY" if condition == "DEAD_LIQUIDITY" else sess["liquidity_prior"])
    )

    return {
        "unreliable_condition": condition,
        "is_market_unreliable": severe_unreliable,
        "unreliable_reasons": reasons,
        "frozen_bar_run": frozen_run,
        "flat_bar_ratio_20": round(flat_ratio_20, 3),
        "spike_atr_multiple": round(spike_mult, 2),
        "liquidity_state": liquidity_state,
        "session_window": sess["session_window"],
        "macro_caution_flag": sess["macro_caution_flag"],
    }


def compute_regime_transition_metrics(
    adx: np.ndarray,
    p_di: np.ndarray,
    m_di: np.ndarray,
    e9: np.ndarray,
    e20: np.ndarray,
    atr14: np.ndarray,
    atr50: np.ndarray,
    comp_series: pd.Series,
) -> dict[str, Any]:
    """Compute causal regime sequence persistence, flip frequency & volatility transition state."""
    n = len(adx)
    reg_seq: list[str] = []
    start = max(0, n - 40)
    for t in range(start, n):
        vr = float(atr14[t] / max(atr50[t], 1e-12))
        comp_v = float(comp_series.iloc[t]) if pd.notna(comp_series.iloc[t]) else 0.5
        if vr >= 1.50:
            reg_seq.append("HIGH_VOLATILITY")
        elif comp_v <= 0.32 and vr <= 0.80:
            reg_seq.append("COMPRESSED")
        elif float(adx[t]) >= 22.0 and p_di[t] > m_di[t] and e9[t] >= e20[t]:
            reg_seq.append("TRENDING_BULL")
        elif float(adx[t]) >= 22.0 and m_di[t] > p_di[t] and e9[t] <= e20[t]:
            reg_seq.append("TRENDING_BEAR")
        else:
            reg_seq.append("RANGING")

    cur_reg = reg_seq[-1] if reg_seq else "RANGING"
    persistence = 0
    for r in reversed(reg_seq):
        if r == cur_reg:
            persistence += 1
        else:
            break

    flips_12 = 0
    tail_12 = reg_seq[-12:]
    for i in range(1, len(tail_12)):
        if tail_12[i] != tail_12[i - 1]:
            flips_12 += 1

    # Empirical persistence transition probability P(R_{t+1}=cur_reg | R_t=cur_reg) from trailing window
    same_cnt = 0
    tot_cur = 0
    for i in range(len(reg_seq) - 1):
        if reg_seq[i] == cur_reg:
            tot_cur += 1
            if reg_seq[i + 1] == cur_reg:
                same_cnt += 1
    emp_stay = (same_cnt + 2.0) / (tot_cur + 3.0)  # Laplace-smoothed prior against overfit
    flip_penalty = min(0.45, flips_12 * 0.06)
    stability = round(float(np.clip(emp_stay * (1.0 - flip_penalty), 0.10, 0.96)), 3)

    atr_exp_5 = float(atr14[-1] / max(atr14[-6], 1e-12) - 1.0) if n >= 6 else 0.0
    if atr_exp_5 >= 0.25:
        vol_trans = "VOLATILITY_EXPANSION"
    elif atr_exp_5 <= -0.20:
        vol_trans = "VOLATILITY_CONTRACTION"
    else:
        vol_trans = "STABLE_VOLATILITY"

    # Stage 10: Regime transition state & structural break detection (causal tail comparison)
    prev_reg = "NONE"
    for r in reversed(reg_seq[:-persistence] if persistence < len(reg_seq) else []):
        if r != cur_reg:
            prev_reg = r
            break

    vr_series = atr14 / np.maximum(atr50, 1e-12)
    vr_now = float(vr_series[-1]) if n else 1.0
    vr_prev = float(np.median(vr_series[max(0, n - 30) : max(1, n - 6)])) if n >= 12 else vr_now
    vr_shift = abs(vr_now - vr_prev) / max(0.25, vr_prev)
    brk_score = round(float(np.clip(0.55 * vr_shift + 0.12 * flips_12 + (0.25 if vr_now >= 1.75 else 0.0), 0.0, 1.5)), 3)
    structural_break = bool(brk_score >= 0.72 or (flips_12 >= 5 and abs(atr_exp_5) >= 0.35))

    if structural_break:
        trans_state = "STRUCTURAL_BREAK"
    elif vol_trans != "STABLE_VOLATILITY" and persistence <= 4:
        trans_state = "VOLATILITY_REGIME_SHIFT"
    elif flips_12 >= 4:
        trans_state = "ACTIVE_TRANSITION"
    elif 2 <= persistence <= 5 and prev_reg not in ("NONE", cur_reg):
        trans_state = "EMERGING_REGIME"
    else:
        trans_state = "STABLE_REGIME"

    return {
        "regime": cur_reg,
        "previous_regime": prev_reg,
        "regime_persistence_bars": persistence,
        "regime_flip_count_12": flips_12,
        "regime_stability_score": stability,
        "volatility_transition": vol_trans,
        "atr_expansion_5_pct": round(atr_exp_5 * 100.0, 2),
        "regime_transition_state": trans_state,
        "structural_break_detected": structural_break,
        "structural_break_score": brk_score,
    }


def analyze_quotex_market_structure(
    ohlcv_df: pd.DataFrame,
    *,
    otc_classification: QuotexOTCClassification | str = QuotexOTCClassification.NON_OTC,
    pivot_wing: int = 4,
) -> dict[str, Any]:
    """Compute causal price-action, S/R, breakout, exhaustion, regime, and uncertainty structure."""
    if ohlcv_df.empty or len(ohlcv_df) < 15:
        return {
            "sufficient_data": False,
            "bar_count": int(len(ohlcv_df)),
            "has_genuine_volume": False,
            "has_orderbook_depth": False,
            "regime": "INSUFFICIENT_DATA",
            "reason": f"Need at least 15 candles for structural analysis (got {len(ohlcv_df)}).",
        }

    df = ohlcv_df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    has_vol = "volume" in df.columns and bool((pd.to_numeric(df["volume"], errors="coerce").fillna(0.0) > 0).any())
    n = len(df)
    otc_str = otc_classification.value if isinstance(otc_classification, QuotexOTCClassification) else str(otc_classification).upper()
    is_otc = otc_str == "OTC"

    # Base causal structure engine (backward-lagged confirmed pivots; ZERO lookahead)
    struct_df = compute_causal_market_structure_features(df, pivot_wing=min(pivot_wing, max(2, n // 8)))
    last_s = struct_df.iloc[-1]

    c_s = pd.Series(c)
    e9 = c_s.ewm(span=9, adjust=False).mean().to_numpy(dtype=float)
    e20 = c_s.ewm(span=20, adjust=False).mean().to_numpy(dtype=float)
    e50 = c_s.ewm(span=50, adjust=False).mean().to_numpy(dtype=float)
    rsi = _wilder_rsi(c, 14)
    adx, p_di, m_di = _adx_di(h, l, c, 14)

    prev_c = np.roll(c, 1)
    prev_c[0] = o[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    atr14 = pd.Series(tr).ewm(alpha=1.0 / 14.0, min_periods=5, adjust=False).mean().to_numpy(dtype=float)
    atr50 = pd.Series(tr).ewm(alpha=1.0 / 50.0, min_periods=10, adjust=False).mean().to_numpy(dtype=float)
    atr14 = np.maximum(atr14, 1e-12)
    atr50 = np.maximum(atr50, 1e-12)
    vol_ratio = float(atr14[-1] / atr50[-1])
    natr14 = float(atr14[-1] / max(c[-1], 1e-12) * 100.0)

    macd_line = c_s.ewm(span=12, adjust=False).mean() - c_s.ewm(span=26, adjust=False).mean()
    macd_sig = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist = macd_line - macd_sig

    bb_mid = c_s.rolling(20, min_periods=10).mean()
    bb_std = c_s.rolling(20, min_periods=10).std().replace(0.0, np.nan)
    bb_pct_b = float(((c_s.iloc[-1] - (bb_mid.iloc[-1] - 2.0 * bb_std.iloc[-1])) / (4.0 * bb_std.iloc[-1])) if pd.notna(bb_std.iloc[-1]) else 0.5)
    bb_width = float((4.0 * bb_std.iloc[-1] / max(float(bb_mid.iloc[-1]), 1e-12)) if pd.notna(bb_std.iloc[-1]) else 0.0)

    # Support & Resistance explicitly resolved in price units
    dist_res_atr = float(last_s["struct_dist_res_atr"])
    dist_sup_atr = float(last_s["struct_dist_sup_atr"])
    res_lvl = float(c[-1] + dist_res_atr * atr14[-1])
    sup_lvl = float(c[-1] - dist_sup_atr * atr14[-1])

    # Candlestick structure on last 3 bars
    rng_last = max(1e-12, h[-1] - l[-1])
    body_last = abs(c[-1] - o[-1]) / rng_last
    upper_wick_last = (h[-1] - max(o[-1], c[-1])) / rng_last
    lower_wick_last = (min(o[-1], c[-1]) - l[-1]) / rng_last
    clv_last = (2.0 * c[-1] - l[-1] - h[-1]) / rng_last

    candle_pattern = "INDECISION"
    if body_last >= 0.65:
        candle_pattern = "BULLISH_MARUBOZU" if c[-1] > o[-1] else "BEARISH_MARUBOZU"
    elif lower_wick_last >= 0.55 and body_last <= 0.30:
        candle_pattern = "BULLISH_REJECTION_PINBAR"
    elif upper_wick_last >= 0.55 and body_last <= 0.30:
        candle_pattern = "BEARISH_REJECTION_PINBAR"
    elif n >= 2 and (c[-2] < o[-2]) and (c[-1] > o[-1]) and (c[-1] >= o[-2]) and (o[-1] <= c[-2]):
        candle_pattern = "BULLISH_ENGULFING"
    elif n >= 2 and (c[-2] > o[-2]) and (c[-1] < o[-1]) and (c[-1] <= o[-2]) and (o[-1] >= c[-2]):
        candle_pattern = "BEARISH_ENGULFING"
    elif body_last < 0.15:
        candle_pattern = "DOJI_EQUILIBRIUM"

    # Consecutive candle streak
    streak = 0
    for i in range(n - 1, max(-1, n - 12), -1):
        bar_dir = 1 if c[i] > o[i] else (-1 if c[i] < o[i] else 0)
        if streak == 0:
            if bar_dir == 0:
                break
            streak = bar_dir
        elif bar_dir == (1 if streak > 0 else -1):
            streak += bar_dir
        else:
            break

    # Breakout & False-breakout detection
    sweep_hi = bool(float(last_s["struct_liq_sweep_high"]) > 0.5)
    sweep_lo = bool(float(last_s["struct_liq_sweep_low"]) > 0.5)
    brk_raw = float(last_s["struct_breakout_confirmed"])
    breakout_state = "NONE"
    if sweep_hi:
        breakout_state = "FALSE_BREAKOUT_BEARISH_SWEEP"
    elif sweep_lo:
        breakout_state = "FALSE_BREAKOUT_BULLISH_SWEEP"
    elif brk_raw > 0.5:
        breakout_state = "BULLISH_BREAKOUT_CONFIRMED"
    elif brk_raw < -0.5:
        breakout_state = "BEARISH_BREAKOUT_CONFIRMED"

    # Market regime classification, persistence & transition stability
    trans = compute_regime_transition_metrics(
        adx, p_di, m_di, e9, e20, atr14, atr50, struct_df["struct_range_comp_10_40"]
    )
    regime = str(trans["regime"])
    adx_v = float(adx[-1])

    # Unreliable market / liquidity / anomaly inspection (frozen feed, spikes, rollover)
    rel_info = detect_unreliable_market_conditions(
        o, h, l, c, atr14, atr50, df["timestamp"], is_otc=is_otc
    )
    round_dist_atr = _round_level_distance_atr(float(c[-1]), float(atr14[-1]))
    pullback_depth_atr = round(float(np.clip((c[-1] - e20[-1]) / float(atr14[-1]), -6.0, 6.0)), 3)

    # Reversal & exhaustion estimation (OTC weights stretch/exhaustion higher than Non-OTC)
    rsi_v = float(rsi[-1])
    exh_raw = float(last_s["struct_exhaustion_score"])
    stretch = max(0.0, abs(rsi_v - 50.0) - 18.0) / 32.0
    streak_exh = min(1.0, max(0.0, (abs(streak) - 3) / 4.0))
    sweep_boost = 0.25 if (sweep_hi or sweep_lo) else 0.0
    pin_boost = 0.18 if "REJECTION_PINBAR" in candle_pattern else 0.0
    otc_exh_mult = 1.20 if is_otc else 0.90
    reversal_prob = float(np.clip((0.35 * stretch + 0.30 * streak_exh + sweep_boost + pin_boost) * otc_exh_mult, 0.05, 0.95))

    # Reversal bias direction (+1 bullish reversal, -1 bearish reversal)
    reversal_dir = 0.0
    if sweep_lo or (rsi_v < 34.0 and "BULLISH" in candle_pattern) or streak <= -4:
        reversal_dir = 1.0
    elif sweep_hi or (rsi_v > 66.0 and "BEARISH" in candle_pattern) or streak >= 4:
        reversal_dir = -1.0

    # Structural trend score [-1, +1]
    ema_align = 0.0
    if e9[-1] > e20[-1] > e50[-1]:
        ema_align = 1.0
    elif e9[-1] < e20[-1] < e50[-1]:
        ema_align = -1.0
    else:
        ema_align = float(np.sign(e9[-1] - e20[-1]) * 0.5)

    macd_slope = float(macd_hist.iloc[-1] - macd_hist.iloc[-2]) if n >= 2 else 0.0
    momentum_score = float(np.clip(0.45 * ema_align + 0.30 * ((rsi_v - 50.0) / 25.0) + 0.25 * np.sign(macd_slope), -1.0, 1.0))

    # Behavioral composite bias differs intentionally between OTC and NON_OTC
    if is_otc:
        # OTC often snaps back from extremes / sweeps / round-number magnets unless compressed breakout runs cleanly
        trend_wt = 0.44 if (regime in ("TRENDING_BULL", "TRENDING_BEAR") and trans["regime_stability_score"] >= 0.55) else 0.20
        rev_wt = 0.45 * reversal_dir * reversal_prob
        brk_wt = 0.24 * (-1.0 if sweep_hi else (1.0 if sweep_lo else brk_raw * 0.85))
        round_fade = (-0.10 * np.sign(momentum_score)) if round_dist_atr <= 0.35 else 0.0
        net_bias = float(np.clip(trend_wt * momentum_score + rev_wt + brk_wt + round_fade, -1.0, 1.0))
    else:
        # Non-OTC tracks momentum & confirmed breakouts stronger with cautious reversal filter
        trend_wt = 0.55 if regime in ("TRENDING_BULL", "TRENDING_BEAR") else 0.35
        rev_wt = 0.20 * reversal_dir * reversal_prob
        brk_wt = 0.25 * (-0.8 if sweep_hi else (0.8 if sweep_lo else brk_raw))
        net_bias = float(np.clip(trend_wt * momentum_score + rev_wt + brk_wt, -1.0, 1.0))

    # Uncertainty estimation incorporating regime stability & unreliable market hazards
    regime_unc = 0.62 if regime in ("HIGH_VOLATILITY", "RANGING") else (0.45 if regime == "COMPRESSED" else 0.30)
    if is_otc:
        regime_unc = min(0.95, regime_unc + 0.10 + (0.08 if trans["regime_flip_count_12"] >= 4 else 0.0))
    conflict_unc = 0.22 if (momentum_score * reversal_dir < -0.20 and reversal_prob > 0.45) else 0.0
    rel_unc = 0.30 if rel_info["is_market_unreliable"] else (0.12 if rel_info["unreliable_condition"] != "NORMAL" else 0.0)
    uncertainty = float(np.clip(regime_unc + conflict_unc + rel_unc, 0.15, 0.99))

    # Stage 10 Deep Market Structure: evolving S/R migration, repeated level behavior,
    # and strict separation between observed candle metrics vs inferred liquidity/phase state
    sup_tests = 0
    res_tests = 0
    if n >= 10:
        tol = max(1e-9, 0.35 * float(atr14[-1]))
        res_tests = int(np.sum(np.abs(h[max(0, n - 25) :] - res_lvl) <= tol))
        sup_tests = int(np.sum(np.abs(l[max(0, n - 25) :] - sup_lvl) <= tol))

    sr_migration = "SIDEWAYS_RANGE"
    if n >= 16:
        mid_hi_old = float(np.max(h[max(0, n - 20) : max(1, n - 10)]))
        mid_hi_new = float(np.max(h[max(0, n - 10) :]))
        mid_lo_old = float(np.min(l[max(0, n - 20) : max(1, n - 10)]))
        mid_lo_new = float(np.min(l[max(0, n - 10) :]))
        if mid_hi_new > mid_hi_old and mid_lo_new > mid_lo_old:
            sr_migration = "RISING_CHANNEL"
        elif mid_hi_new < mid_hi_old and mid_lo_new < mid_lo_old:
            sr_migration = "FALLING_CHANNEL"
        elif (mid_hi_new - mid_lo_new) < 0.80 * max(1e-12, mid_hi_old - mid_lo_old):
            sr_migration = "CONTRACTING_COIL"
        elif (mid_hi_new - mid_lo_new) > 1.25 * max(1e-12, mid_hi_old - mid_lo_old):
            sr_migration = "EXPANDING_RANGE"

    if sweep_hi or sweep_lo:
        phase_state = "LIQUIDITY_SWEEP_REJECTION" if "PINBAR" in candle_pattern else "FAILED_BREAKOUT_TRAP"
    elif "BREAKOUT_CONFIRMED" in breakout_state:
        phase_state = "BREAKOUT_EXPANSION"
    elif exh_raw >= 0.72 or (reversal_prob >= 0.65 and abs(streak) >= 4):
        phase_state = "TREND_EXHAUSTION"
    elif reversal_prob >= 0.58 and trans["regime_transition_state"] in ("EMERGING_REGIME", "ACTIVE_TRANSITION"):
        phase_state = "REVERSAL_TRANSITION"
    elif regime == "COMPRESSED":
        phase_state = "CONSOLIDATION_COIL"
    elif regime in ("TRENDING_BULL", "TRENDING_BEAR"):
        phase_state = "TREND_FORMATION" if trans["regime_persistence_bars"] <= 4 else "TREND_CONTINUATION"
    elif trans["structural_break_detected"]:
        phase_state = "VOLATILE_TRANSITION"
    else:
        phase_state = "BALANCED_CONSOLIDATION"

    observed_metrics = {
        "has_genuine_volume": has_vol,
        "has_orderbook_depth": False,
        "body_ratio_last": round(float(body_last), 4),
        "upper_wick_ratio_last": round(float(upper_wick_last), 4),
        "lower_wick_ratio_last": round(float(lower_wick_last), 4),
        "clv_last": round(float(clv_last), 4),
        "consecutive_streak": int(streak),
        "support_tests_25": sup_tests,
        "resistance_tests_25": res_tests,
        "sr_channel_migration": sr_migration,
    }
    inferred_behavior = {
        "market_phase_state": phase_state,
        "liquidity_inference_basis": "CANDLE_ONLY_OHLC_INFERENCE_NO_L2_DEPTH",
        "orderbook_depth_verified": False,
        "inferred_liquidity_state": str(rel_info["liquidity_state"]),
        "inferred_sweep_side": "UPSIDE_STOP_SWEEP" if sweep_hi else ("DOWNSIDE_STOP_SWEEP" if sweep_lo else "NONE"),
        "regime_transition_state": trans["regime_transition_state"],
        "structural_break_detected": trans["structural_break_detected"],
    }

    return {
        "sufficient_data": True,
        "bar_count": n,
        "analysis_path": "OTC_BEHAVIORAL_MEAN_REVERSION_AND_SWEEP" if is_otc else "NON_OTC_TREND_AND_BREAKOUT",
        "otc_classification": otc_str,
        "has_genuine_volume": has_vol,
        "has_orderbook_depth": False,
        "last_timestamp_utc": df["timestamp"].iloc[-1].isoformat(),
        "last_close": round(float(c[-1]), 6),
        "regime": regime,
        "previous_regime": trans["previous_regime"],
        "regime_transition_state": trans["regime_transition_state"],
        "structural_break_detected": trans["structural_break_detected"],
        "structural_break_score": trans["structural_break_score"],
        "market_phase_state": phase_state,
        "sr_channel_migration": sr_migration,
        "support_tests_25": sup_tests,
        "resistance_tests_25": res_tests,
        "observed_candle_metrics": observed_metrics,
        "inferred_candle_behavior": inferred_behavior,
        "adx_14": round(adx_v, 2),
        "rsi_14": round(rsi_v, 2),
        "ema_9": round(float(e9[-1]), 6),
        "ema_20": round(float(e20[-1]), 6),
        "ema_50": round(float(e50[-1]), 6),
        "macd": round(float(macd_line.iloc[-1]), 6),
        "macd_signal": round(float(macd_sig.iloc[-1]), 6),
        "macd_hist": round(float(macd_hist.iloc[-1]), 6),
        "atr_14": round(float(atr14[-1]), 6),
        "natr_14_pct": round(natr14, 4),
        "volatility_ratio_14_50": round(vol_ratio, 3),
        "bb_pct_b": round(bb_pct_b, 4),
        "bb_width_pct": round(bb_width * 100.0, 4),
        "support_level": round(sup_lvl, 6),
        "resistance_level": round(res_lvl, 6),
        "dist_to_support_atr": round(dist_sup_atr, 3),
        "dist_to_resistance_atr": round(dist_res_atr, 3),
        "range_in_channel": round(float(last_s["struct_range_in_channel"]), 3),
        "range_compression_10_40": round(float(last_s["struct_range_comp_10_40"]), 3),
        "breakout_state": breakout_state,
        "candle_pattern": candle_pattern,
        "clv_last": round(float(clv_last), 3),
        "consecutive_streak": int(streak),
        "exhaustion_score": round(exh_raw, 3),
        "reversal_probability": round(reversal_prob, 3),
        "reversal_direction": int(np.sign(reversal_dir)),
        "momentum_score": round(momentum_score, 3),
        "structural_net_bias": round(net_bias, 3),
        "structural_uncertainty": round(uncertainty, 3),
        "roll_effective_spread_bps": round(float(last_s["struct_roll_spread_bps"]), 2),
        "regime_persistence_bars": trans["regime_persistence_bars"],
        "regime_flip_count_12": trans["regime_flip_count_12"],
        "regime_stability_score": trans["regime_stability_score"],
        "volatility_transition": trans["volatility_transition"],
        "atr_expansion_5_pct": trans["atr_expansion_5_pct"],
        "round_level_dist_atr": round_dist_atr,
        "pullback_depth_atr": pullback_depth_atr,
        **rel_info,
    }


def compute_quotex_mtf_confluence(
    timeframe_bundles: dict[str, dict[str, Any]],
    *,
    otc_classification: QuotexOTCClassification | str = QuotexOTCClassification.NON_OTC,
    reference_cutoff_utc: Any = None,
) -> dict[str, Any]:
    """Analyze all genuinely available Quotex timeframes together with strict causality."""
    tf_weights = {"1m": 0.10, "5m": 0.20, "15m": 0.25, "30m": 0.20, "1h": 0.25}
    cutoff_ts: pd.Timestamp | None = None
    if reference_cutoff_utc is not None:
        raw_cut = pd.Timestamp(reference_cutoff_utc)
        cutoff_ts = raw_cut.tz_convert("UTC") if raw_cut.tzinfo else raw_cut.tz_localize("UTC")

    per_tf: dict[str, dict[str, Any]] = {}
    weighted_bias = 0.0
    weight_sum = 0.0
    dir_votes: list[int] = []

    for tf, bundle in timeframe_bundles.items():
        df = bundle.get("df")
        if df is not None and not df.empty and cutoff_ts is not None and "timestamp" in df.columns:
            ts_col = pd.to_datetime(df["timestamp"], utc=True)
            df = df.loc[ts_col <= cutoff_ts].reset_index(drop=True)
        if df is None or df.empty or len(df) < 15:
            per_tf[tf] = {
                "available": False,
                "bar_count": int(len(df)) if df is not None else 0,
                "derived_from": bundle.get("derived_from_timeframe"),
                "regime": "UNAVAILABLE",
                "bias": 0.0,
            }
            continue
        st = analyze_quotex_market_structure(df, otc_classification=otc_classification)
        b = float(st.get("structural_net_bias", 0.0))
        vote = 1 if b > 0.12 else (-1 if b < -0.12 else 0)
        if vote != 0:
            dir_votes.append(vote)
        w = tf_weights.get(tf, 0.20)
        weighted_bias += w * b
        weight_sum += w
        per_tf[tf] = {
            "available": True,
            "bar_count": int(st["bar_count"]),
            "derived_from": bundle.get("derived_from_timeframe"),
            "regime": st["regime"],
            "regime_transition_state": st.get("regime_transition_state", "STABLE_REGIME"),
            "volatility_transition": st.get("volatility_transition", "STABLE_VOLATILITY"),
            "market_phase_state": st.get("market_phase_state", ""),
            "bias": round(b, 3),
            "momentum_score": st["momentum_score"],
            "reversal_probability": st["reversal_probability"],
            "breakout_state": st["breakout_state"],
            "last_timestamp_utc": st["last_timestamp_utc"],
        }

    available_tfs = [tf for tf, info in per_tf.items() if info["available"]]
    agg_bias = round(weighted_bias / max(weight_sum, 1e-9), 3) if weight_sum > 0 else 0.0
    if not dir_votes:
        confluence_state = "NEUTRAL_NO_MTF_DIRECTION"
        agreement_ratio = 0.0
    else:
        pos = sum(1 for v in dir_votes if v > 0)
        neg = sum(1 for v in dir_votes if v < 0)
        dom = max(pos, neg)
        agreement_ratio = round(dom / len(dir_votes), 3)
        if dom == len(dir_votes) and len(dir_votes) >= 2:
            confluence_state = "ALIGNED_BULLISH" if pos > neg else "ALIGNED_BEARISH"
        elif agreement_ratio >= 0.66:
            confluence_state = "MOSTLY_BULLISH" if pos > neg else "MOSTLY_BEARISH"
        else:
            confluence_state = "CONFLICTING_TIMEFRAMES"

    # Stage 10 MTF relationship intelligence: HTF vs LTF, volatility propagation, regime sync
    ltf_keys = [k for k in ("1m", "5m") if per_tf.get(k, {}).get("available")]
    htf_keys = [k for k in ("30m", "1h") if per_tf.get(k, {}).get("available")]
    ltf_bias = float(np.mean([per_tf[k]["bias"] for k in ltf_keys])) if ltf_keys else agg_bias
    htf_bias = float(np.mean([per_tf[k]["bias"] for k in htf_keys])) if htf_keys else agg_bias
    htf_reg = str(per_tf[htf_keys[-1]]["regime"]) if htf_keys else "UNAVAILABLE"

    if len(available_tfs) < 2:
        htf_ltf_rel = "SINGLE_TIMEFRAME_ONLY"
    elif abs(htf_bias) >= 0.14 and abs(ltf_bias) >= 0.14:
        if htf_bias * ltf_bias > 0:
            htf_ltf_rel = "ALIGNED_WITH_HTF"
        else:
            htf_ltf_rel = "HTF_TREND_VS_LTF_COUNTER_MOVE"
    elif htf_reg == "RANGING" and abs(ltf_bias) >= 0.18:
        htf_ltf_rel = "HTF_RANGE_VS_LTF_BREAKOUT"
    else:
        htf_ltf_rel = "MIXED_CONSOLIDATION"

    exp_tfs = [tf for tf in available_tfs if per_tf[tf].get("volatility_transition") == "VOLATILITY_EXPANSION"]
    con_tfs = [tf for tf in available_tfs if per_tf[tf].get("volatility_transition") == "VOLATILITY_CONTRACTION"]
    if len(exp_tfs) >= 2:
        vol_prop = "SYNCHRONIZED_VOLATILITY_EXPANSION"
    elif any(k in exp_tfs for k in htf_keys):
        vol_prop = "HTF_EXPANSION_LEADING_LTF"
    elif any(k in exp_tfs for k in ltf_keys):
        vol_prop = "LTF_VOLATILITY_SPIKE_LOCALIZED"
    elif len(con_tfs) >= 2:
        vol_prop = "MULTI_TF_VOLATILITY_COMPRESSION"
    else:
        vol_prop = "STABLE_ACROSS_TIMEFRAMES"

    shifting_tfs = [
        tf for tf in available_tfs
        if per_tf[tf].get("regime_transition_state") in ("ACTIVE_TRANSITION", "STRUCTURAL_BREAK", "VOLATILITY_REGIME_SHIFT")
    ]
    regime_sync = (
        "SYNCHRONIZED_TRANSITION"
        if len(shifting_tfs) >= 2
        else ("LOCALIZED_SHIFT" if len(shifting_tfs) == 1 else "STABLE_ALIGNED")
    )

    overall_dir = 1 if agg_bias > 0.08 else (-1 if agg_bias < -0.08 else 0)
    supportive_tfs = [
        tf for tf in available_tfs
        if overall_dir != 0 and float(per_tf[tf]["bias"]) * overall_dir > 0.08
    ]
    contradictory_tfs = [
        tf for tf in available_tfs
        if overall_dir != 0 and float(per_tf[tf]["bias"]) * overall_dir < -0.08
    ]

    return {
        "available_timeframes": available_tfs,
        "available_count": len(available_tfs),
        "weighted_bias": agg_bias,
        "agreement_ratio": agreement_ratio,
        "confluence_state": confluence_state,
        "htf_vs_ltf_relationship": htf_ltf_rel,
        "htf_bias": round(htf_bias, 3),
        "ltf_bias": round(ltf_bias, 3),
        "volatility_propagation": vol_prop,
        "regime_transition_sync": regime_sync,
        "shifting_timeframes": shifting_tfs,
        "supportive_timeframes": supportive_tfs,
        "contradictory_timeframes": contradictory_tfs,
        "per_timeframe": per_tf,
    }
