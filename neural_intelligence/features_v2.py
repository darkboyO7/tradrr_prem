"""Versioned V2 Point-in-Time Feature Pipeline & Exact Incremental Parity Engine.

Separates V2 neural feature generation cleanly from V1 pipelines while
eliminating .bfill() lookahead, nominal price leakage, unreset session VWAP,
and batch-vs-incremental formula divergence.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import math
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from neural_intelligence.contracts import (
    FEATURES_V2_CORE_NAMES,
    FEATURES_V2_OPTIONAL_VOLUME_NAMES,
    FEATURE_SCHEMA_V2_VERSION,
    FeatureValidationReport,
    PARITY_TOLERANCES_V2,
    validate_v2_feature_dataframe,
)

WARMUP_BARS_V2 = 50
_IST_TZ = ZoneInfo("Asia/Kolkata")
_NY_TZ = ZoneInfo("America/New_York")
_TF_MINUTES_MAP: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}


def parse_timeframe_minutes(timeframe: str) -> int:
    key = str(timeframe).strip().lower()
    if key not in _TF_MINUTES_MAP:
        raise ValueError(f"Unsupported timeframe '{timeframe}'. Expected one of {sorted(_TF_MINUTES_MAP)}")
    return _TF_MINUTES_MAP[key]


def _market_session_key(ts_utc: datetime, market: str) -> str:
    """Compute exchange-session partition key for daily-reset VWAP without cross-session leakage."""
    dt = ts_utc if ts_utc.tzinfo else ts_utc.replace(tzinfo=UTC)
    mkt = market.strip().upper()
    if mkt in ("NSE", "BSE", "INDIA_EQUITIES"):
        return dt.astimezone(_IST_TZ).strftime("%Y-%m-%d")
    if mkt in ("FOREX", "FX"):
        # Forex trading day rolls over at 17:00 America/New_York
        ny_dt = dt.astimezone(_NY_TZ) + timedelta(hours=7)
        return ny_dt.strftime("%Y-%m-%d")
    return dt.astimezone(UTC).strftime("%Y-%m-%d")


def _wilder_alpha(period: int) -> float:
    return 1.0 / float(period)


def _ema_alpha(period: int) -> float:
    return 2.0 / float(period + 1)


def _linear_quantile_20(vals: deque[float]) -> float:
    """Compute exact linear-interpolated 20th percentile over small buffers without NumPy array allocation."""
    s = sorted(vals)
    n = len(s)
    if n == 1:
        return s[0]
    pos = 0.20 * (n - 1)
    lo = int(pos)
    frac = pos - lo
    hi = min(lo + 1, n - 1)
    return s[lo] + frac * (s[hi] - s[lo])


def _tail_slice(vals: deque[float], k: int) -> list[float]:
    n = len(vals)
    if n <= k:
        return list(vals)
    it = iter(vals)
    for _ in range(n - k):
        next(it)
    return list(it)


@dataclass
class IncrementalV2State:
    """Internal EWM/deque state guaranteeing exact numerical parity with batch execution."""

    market: str
    timeframe: str
    bar_count: int = 0
    last_close: float = 0.0
    last_high: float = 0.0
    last_low: float = 0.0
    last_timestamp_utc: datetime | None = None
    ema9: float = 0.0
    ema21: float = 0.0
    ema50: float = 0.0
    macd_fast12: float = 0.0
    macd_slow26: float = 0.0
    macd_signal9: float = 0.0
    atr14: float = 0.0
    atr50: float = 0.0
    rsi_avg_gain14: float = 0.0
    rsi_avg_loss14: float = 0.0
    tr_smooth14: float = 0.0
    pdm_smooth14: float = 0.0
    mdm_smooth14: float = 0.0
    adx14: float = 0.0
    current_session_key: str = ""
    session_cum_tp_vol: float = 0.0
    session_cum_vol: float = 0.0
    close_hist: deque[float] = field(default_factory=lambda: deque(maxlen=25))
    hl_sq_hist: deque[float] = field(default_factory=lambda: deque(maxlen=20))
    co_sq_hist: deque[float] = field(default_factory=lambda: deque(maxlen=20))
    ema9_hist: deque[float] = field(default_factory=lambda: deque(maxlen=6))
    ema21_hist: deque[float] = field(default_factory=lambda: deque(maxlen=6))
    vol_hist: deque[float] = field(default_factory=lambda: deque(maxlen=21))
    bb_bw_hist: deque[float] = field(default_factory=lambda: deque(maxlen=50))


class IncrementalFeatureV2Engine:
    """Unified step-by-step recurrence engine powering both batch and streaming V2 features."""

    def __init__(self, *, market: str, timeframe: str, include_volume: bool = True) -> None:
        self.market = market.strip().upper()
        self.timeframe = timeframe.strip().lower()
        self.include_volume = include_volume
        self.state = IncrementalV2State(market=self.market, timeframe=self.timeframe)

    def step(
        self,
        *,
        timestamp_utc: datetime,
        open_p: float,
        high_p: float,
        low_p: float,
        close_p: float,
        volume: float | None = None,
        is_closed: bool = True,
    ) -> dict[str, Any]:
        """Advance recurrence strictly one causal closed candle at a time (zero lookahead)."""
        if not is_closed:
            raise ValueError("Unclosed candle rejected by V2 feature engine (is_closed=False).")
        if timestamp_utc is None or bool(pd.isna(timestamp_utc)) or not isinstance(timestamp_utc, datetime):
            raise ValueError(f"Invalid or missing timestamp rejected by V2 feature engine: {timestamp_utc!r}")
        ts = timestamp_utc if timestamp_utc.tzinfo else timestamp_utc.replace(tzinfo=UTC)
        if not (
            math.isfinite(open_p)
            and math.isfinite(high_p)
            and math.isfinite(low_p)
            and math.isfinite(close_p)
            and open_p > 0
            and high_p > 0
            and low_p > 0
            and close_p > 0
        ):
            raise ValueError(f"Invalid OHLC values at {ts.isoformat()}: O={open_p}, H={high_p}, L={low_p}, C={close_p}")
        if high_p + 1e-12 < max(open_p, close_p) or low_p - 1e-12 > min(open_p, close_p):
            raise ValueError(f"OHLC structural envelope violated at {ts.isoformat()}")

        st = self.state
        if st.last_timestamp_utc is not None and ts <= st.last_timestamp_utc:
            raise ValueError(f"Non-monotonic or duplicate timestamp: {ts.isoformat()} <= {st.last_timestamp_utc.isoformat()}")

        idx = st.bar_count
        st.bar_count += 1
        c_safe = max(close_p, 1e-12)
        hl_span = max(0.0, high_p - low_p)
        rng_safe = max(hl_span, 1e-12)

        # Log returns using only past closes already in deque (zero .bfill())
        lr1 = math.log(c_safe / max(st.close_hist[-1], 1e-12)) if len(st.close_hist) >= 1 else float("nan")
        lr3 = math.log(c_safe / max(st.close_hist[-3], 1e-12)) if len(st.close_hist) >= 3 else float("nan")
        lr5 = math.log(c_safe / max(st.close_hist[-5], 1e-12)) if len(st.close_hist) >= 5 else float("nan")
        lr12 = math.log(c_safe / max(st.close_hist[-12], 1e-12)) if len(st.close_hist) >= 12 else float("nan")
        lr24 = math.log(c_safe / max(st.close_hist[-24], 1e-12)) if len(st.close_hist) >= 24 else float("nan")

        # Candle geometry
        candle_range_pct = hl_span / c_safe
        candle_body_ratio = min(1.0, max(0.0, abs(close_p - open_p) / rng_safe)) if hl_span > 1e-12 else 0.0
        upper_wick_ratio = min(1.0, max(0.0, (high_p - max(open_p, close_p)) / rng_safe)) if hl_span > 1e-12 else 0.0
        lower_wick_ratio = min(1.0, max(0.0, (min(open_p, close_p) - low_p) / rng_safe)) if hl_span > 1e-12 else 0.0

        # EMAs & MACD EMA recurrences
        if idx == 0:
            st.ema9 = close_p
            st.ema21 = close_p
            st.ema50 = close_p
            st.macd_fast12 = close_p
            st.macd_slow26 = close_p
            macd_line = 0.0
            st.macd_signal9 = 0.0
            tr = hl_span
            st.atr14 = tr
            st.atr50 = tr
            st.rsi_avg_gain14 = 0.0
            st.rsi_avg_loss14 = 0.0
            st.tr_smooth14 = tr
            st.pdm_smooth14 = 0.0
            st.mdm_smooth14 = 0.0
            plus_di = 0.0
            minus_di = 0.0
            st.adx14 = 0.0
        else:
            st.ema9 = _ema_alpha(9) * close_p + (1.0 - _ema_alpha(9)) * st.ema9
            st.ema21 = _ema_alpha(21) * close_p + (1.0 - _ema_alpha(21)) * st.ema21
            st.ema50 = _ema_alpha(50) * close_p + (1.0 - _ema_alpha(50)) * st.ema50
            st.macd_fast12 = _ema_alpha(12) * close_p + (1.0 - _ema_alpha(12)) * st.macd_fast12
            st.macd_slow26 = _ema_alpha(26) * close_p + (1.0 - _ema_alpha(26)) * st.macd_slow26
            macd_line = st.macd_fast12 - st.macd_slow26
            st.macd_signal9 = _ema_alpha(9) * macd_line + (1.0 - _ema_alpha(9)) * st.macd_signal9

            tr = max(hl_span, abs(high_p - st.last_close), abs(low_p - st.last_close))
            st.atr14 = _wilder_alpha(14) * tr + (1.0 - _wilder_alpha(14)) * st.atr14
            st.atr50 = _wilder_alpha(50) * tr + (1.0 - _wilder_alpha(50)) * st.atr50

            diff_c = close_p - st.last_close
            gain = max(0.0, diff_c)
            loss = max(0.0, -diff_c)
            st.rsi_avg_gain14 = _wilder_alpha(14) * gain + (1.0 - _wilder_alpha(14)) * st.rsi_avg_gain14
            st.rsi_avg_loss14 = _wilder_alpha(14) * loss + (1.0 - _wilder_alpha(14)) * st.rsi_avg_loss14

            up_move = high_p - st.last_high
            dn_move = st.last_low - low_p
            pdm = up_move if (up_move > dn_move and up_move > 0.0) else 0.0
            mdm = dn_move if (dn_move > up_move and dn_move > 0.0) else 0.0
            st.tr_smooth14 = _wilder_alpha(14) * tr + (1.0 - _wilder_alpha(14)) * st.tr_smooth14
            st.pdm_smooth14 = _wilder_alpha(14) * pdm + (1.0 - _wilder_alpha(14)) * st.pdm_smooth14
            st.mdm_smooth14 = _wilder_alpha(14) * mdm + (1.0 - _wilder_alpha(14)) * st.mdm_smooth14
            tr_denom = max(st.tr_smooth14, 1e-12)
            plus_di = min(100.0, max(0.0, 100.0 * st.pdm_smooth14 / tr_denom))
            minus_di = min(100.0, max(0.0, 100.0 * st.mdm_smooth14 / tr_denom))
            di_sum = plus_di + minus_di
            dx = (100.0 * abs(plus_di - minus_di) / di_sum) if di_sum > 1e-12 else 0.0
            st.adx14 = min(100.0, max(0.0, _wilder_alpha(14) * dx + (1.0 - _wilder_alpha(14)) * st.adx14))

        st.close_hist.append(close_p)
        st.ema9_hist.append(st.ema9)
        st.ema21_hist.append(st.ema21)

        # Volatility estimators (20-bar rolling windows, NaN during warmup < 20)
        hl_r = max(1.0, high_p / max(low_p, 1e-12))
        co_r = max(1e-8, min(1e8, close_p / max(open_p, 1e-12)))
        hl_sq = math.log(hl_r) ** 2
        co_sq = math.log(co_r) ** 2
        st.hl_sq_hist.append(hl_sq)
        st.co_sq_hist.append(0.5 * hl_sq - (2.0 * math.log(2.0) - 1.0) * co_sq)

        if idx + 1 >= 20:
            c20 = _tail_slice(st.close_hist, 20)
            sma20 = sum(c20) / 20.0
            var20 = sum((x - sma20) * (x - sma20) for x in c20) / 19.0
            std20 = math.sqrt(max(0.0, var20))
            bb_up = sma20 + 2.0 * std20
            bb_lo = sma20 - 2.0 * std20
            bb_bw = (bb_up - bb_lo) / max(sma20, 1e-12)
            bb_pct_b = (close_p - bb_lo) / max(bb_up - bb_lo, 1e-12)
            st.bb_bw_hist.append(bb_bw)
            hl_mean = sum(st.hl_sq_hist) / float(len(st.hl_sq_hist))
            co_mean = sum(st.co_sq_hist) / float(len(st.co_sq_hist))
            parkinson = math.sqrt(max(0.0, hl_mean / (4.0 * math.log(2.0))))
            garman_klass = math.sqrt(max(0.0, co_mean))
            if idx + 1 >= 50:
                q20 = _linear_quantile_20(st.bb_bw_hist)
                bb_squeeze = 1 if bb_bw <= q20 + 1e-12 else 0
            else:
                bb_squeeze = float("nan")
        else:
            bb_bw = float("nan")
            bb_pct_b = float("nan")
            parkinson = float("nan")
            garman_klass = float("nan")
            bb_squeeze = float("nan")

        # ATR-normalized features & RSI/ADX (strict warmup masks -> NaN prior to window threshold)
        atr_floor = max(st.atr14, c_safe * 1e-6)
        natr_14 = (st.atr14 / c_safe) * 100.0 if idx + 1 >= 14 else float("nan")
        vol_ratio_14_50 = (st.atr14 / max(st.atr50, c_safe * 1e-6)) if idx + 1 >= 50 else float("nan")
        dist_ema9 = ((close_p - st.ema9) / atr_floor) if idx + 1 >= 14 else float("nan")
        dist_ema21 = ((close_p - st.ema21) / atr_floor) if idx + 1 >= 21 else float("nan")
        dist_ema50 = ((close_p - st.ema50) / atr_floor) if idx + 1 >= 50 else float("nan")
        ema9_sl5 = ((st.ema9 - st.ema9_hist[-6]) / max(st.ema9_hist[-6], 1e-12)) if idx + 1 >= 14 and len(st.ema9_hist) == 6 else float("nan")
        ema21_sl5 = ((st.ema21 - st.ema21_hist[-6]) / max(st.ema21_hist[-6], 1e-12)) if idx + 1 >= 26 and len(st.ema21_hist) == 6 else float("nan")
        adx_norm = (st.adx14 / 100.0) if idx + 1 >= 28 else float("nan")
        di_spread = ((plus_di - minus_di) / 100.0) if idx + 1 >= 14 else float("nan")
        if idx + 1 >= 50:
            ema_stack = 1 if (st.ema9 > st.ema21 > st.ema50) else (-1 if (st.ema9 < st.ema21 < st.ema50) else 0)
        else:
            ema_stack = float("nan")

        if idx + 1 >= 15:
            if st.rsi_avg_gain14 <= 1e-12 and st.rsi_avg_loss14 <= 1e-12:
                rsi14 = 50.0
            else:
                rs = st.rsi_avg_gain14 / max(st.rsi_avg_loss14, 1e-12)
                rsi14 = min(100.0, max(0.0, 100.0 - (100.0 / (1.0 + rs))))
            rsi_norm = (rsi14 - 50.0) / 50.0
        else:
            rsi_norm = float("nan")

        macd_norm = (macd_line / atr_floor) if idx + 1 >= 26 else float("nan")
        macd_sig_norm = (st.macd_signal9 / atr_floor) if idx + 1 >= 35 else float("nan")
        macd_hist_norm = ((macd_line - st.macd_signal9) / atr_floor) if idx + 1 >= 35 else float("nan")

        # Cyclical UTC time features (non-anticipative clock at bar open/close)
        hour_frac = (ts.hour + ts.minute / 60.0) / 24.0
        dow_frac = float(ts.weekday()) / 7.0
        hour_sin = math.sin(2.0 * math.pi * hour_frac)
        hour_cos = math.cos(2.0 * math.pi * hour_frac)
        dow_sin = math.sin(2.0 * math.pi * dow_frac)
        dow_cos = math.cos(2.0 * math.pi * dow_frac)

        row: dict[str, Any] = {
            "timestamp": ts,
            "is_valid_warmup": bool(idx + 1 >= WARMUP_BARS_V2),
            "log_return_1": lr1,
            "log_return_3": lr3,
            "log_return_5": lr5,
            "log_return_12": lr12,
            "log_return_24": lr24,
            "candle_range_pct": candle_range_pct,
            "candle_body_ratio": candle_body_ratio,
            "upper_wick_ratio": upper_wick_ratio,
            "lower_wick_ratio": lower_wick_ratio,
            "natr_14": natr_14,
            "volatility_ratio_14_50": vol_ratio_14_50,
            "parkinson_vol_20": parkinson,
            "garman_klass_vol_20": garman_klass,
            "bb_bandwidth_20": bb_bw,
            "dist_ema9_atr": dist_ema9,
            "dist_ema21_atr": dist_ema21,
            "dist_ema50_atr": dist_ema50,
            "ema9_slope_5": ema9_sl5,
            "ema21_slope_5": ema21_sl5,
            "adx_norm_14": adx_norm,
            "di_spread_14": di_spread,
            "ema_stack_state": ema_stack,
            "rsi_norm_14": rsi_norm,
            "macd_norm": macd_norm,
            "macd_signal_norm": macd_sig_norm,
            "macd_hist_norm": macd_hist_norm,
            "bb_pct_b_20": bb_pct_b,
            "bb_squeeze_20": bb_squeeze,
            "hour_sin": hour_sin,
            "hour_cos": hour_cos,
            "dow_sin": dow_sin,
            "dow_cos": dow_cos,
        }

        # Optional exchange-volume & session-reset VWAP features
        if self.include_volume and volume is not None and math.isfinite(volume) and volume >= 0.0:
            sess_key = _market_session_key(ts, self.market)
            if sess_key != st.current_session_key:
                st.current_session_key = sess_key
                st.session_cum_tp_vol = 0.0
                st.session_cum_vol = 0.0
            tp = (high_p + low_p + close_p) / 3.0
            st.session_cum_tp_vol += tp * volume
            st.session_cum_vol += volume
            sess_vwap = (st.session_cum_tp_vol / st.session_cum_vol) if st.session_cum_vol > 1e-12 else close_p

            if idx + 1 >= 21 and len(st.vol_hist) >= 20:
                v20_tail = _tail_slice(st.vol_hist, 20)
                past_20_mean = sum(v20_tail) / 20.0
                rvol_20 = volume / max(past_20_mean, 1e-6)
            else:
                rvol_20 = float("nan")
            st.vol_hist.append(volume)
            if idx + 1 >= 20:
                v20_list = _tail_slice(st.vol_hist, 20)
                v5_mean = sum(v20_list[-5:]) / 5.0
                v20_mean = sum(v20_list) / float(len(v20_list))
                log_vol_ratio = math.log((v5_mean + 1.0) / (v20_mean + 1.0))
            else:
                log_vol_ratio = float("nan")

            vwap_dist = ((close_p - sess_vwap) / atr_floor) if idx + 1 >= 14 else float("nan")
            row["rvol_20"] = rvol_20
            row["log_vol_ratio_5_20"] = log_vol_ratio
            row["session_vwap_dist_atr"] = vwap_dist

        st.last_close = close_p
        st.last_high = high_p
        st.last_low = low_p
        st.last_timestamp_utc = ts
        return row


class FeaturePipelineV2:
    """Authoritative V2 Feature Generator using unified recurrence across batch & live."""

    version = FEATURE_SCHEMA_V2_VERSION

    @staticmethod
    def compute_batch(
        df: pd.DataFrame,
        *,
        market: str,
        timeframe: str,
        include_volume: bool | None = None,
        drop_warmup: bool = True,
        allow_unclosed: bool = False,
    ) -> pd.DataFrame:
        if df.empty:
            raise ValueError("Cannot compute V2 features on empty OHLCV DataFrame.")

        work = df.copy()
        if "timestamp" not in work.columns:
            raise ValueError("OHLCV DataFrame missing required 'timestamp' column.")
        ts_series = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
        if ts_series.isna().any():
            raise ValueError("OHLCV DataFrame contains invalid or NaT timestamps.")
        work["timestamp"] = ts_series
        if not work["timestamp"].is_monotonic_increasing:
            work = work.sort_values("timestamp").reset_index(drop=True)

        if "is_closed" in work.columns and not allow_unclosed:
            if not bool(work["is_closed"].astype(bool).all()):
                raise ValueError("Unclosed candles (is_closed=False) rejected by V2 feature computation.")

        use_vol = include_volume if include_volume is not None else ("volume" in work.columns and work["volume"].notna().any())
        engine = IncrementalFeatureV2Engine(market=market, timeframe=timeframe, include_volume=bool(use_vol))

        ts_vals = pd.DatetimeIndex(work["timestamp"]).to_pydatetime()
        o_vals = pd.to_numeric(work["open"], errors="raise").to_numpy(dtype=float).tolist()
        h_vals = pd.to_numeric(work["high"], errors="raise").to_numpy(dtype=float).tolist()
        l_vals = pd.to_numeric(work["low"], errors="raise").to_numpy(dtype=float).tolist()
        c_vals = pd.to_numeric(work["close"], errors="raise").to_numpy(dtype=float).tolist()
        v_vals = pd.to_numeric(work["volume"], errors="coerce").to_numpy(dtype=float).tolist() if use_vol else [None] * len(work)
        closed_vals = work["is_closed"].astype(bool).tolist() if "is_closed" in work.columns else [True] * len(work)

        rows: list[dict[str, Any]] = []
        step_fn = engine.step
        append_row = rows.append
        if drop_warmup:
            for i in range(len(work)):
                row = step_fn(
                    timestamp_utc=ts_vals[i],
                    open_p=o_vals[i],
                    high_p=h_vals[i],
                    low_p=l_vals[i],
                    close_p=c_vals[i],
                    volume=v_vals[i],
                    is_closed=closed_vals[i] if not allow_unclosed else True,
                )
                if row["is_valid_warmup"]:
                    append_row(row)
        else:
            for i in range(len(work)):
                append_row(
                    step_fn(
                        timestamp_utc=ts_vals[i],
                        open_p=o_vals[i],
                        high_p=h_vals[i],
                        low_p=l_vals[i],
                        close_p=c_vals[i],
                        volume=v_vals[i],
                        is_closed=closed_vals[i] if not allow_unclosed else True,
                    )
                )

        if not rows:
            return pd.DataFrame()
        return pd.DataFrame.from_records(rows)

    @staticmethod
    def validate(
        feature_df: pd.DataFrame,
        *,
        require_volume_features: bool = False,
        strict: bool = True,
    ) -> FeatureValidationReport:
        req = list(FEATURES_V2_CORE_NAMES) + (list(FEATURES_V2_OPTIONAL_VOLUME_NAMES) if require_volume_features else [])
        opt = [] if require_volume_features else list(FEATURES_V2_OPTIONAL_VOLUME_NAMES)
        return validate_v2_feature_dataframe(
            feature_df,
            required_features=req,
            optional_features=opt,
            strict=strict,
            schema_version=FEATURE_SCHEMA_V2_VERSION,
        )

    @staticmethod
    def merge_htf_features_v2(
        ltf_df: pd.DataFrame,
        htf_feature_dfs: dict[str, pd.DataFrame],
    ) -> pd.DataFrame:
        """Merge completed HTF V2 features onto LTF rows via causal backward asof on available_at_utc."""
        if ltf_df.empty:
            return pd.DataFrame()
        merged = ltf_df.copy()
        merged["timestamp"] = pd.to_datetime(merged["timestamp"], utc=True)
        merged = merged.sort_values("timestamp").reset_index(drop=True)

        core_cols = set(FEATURES_V2_CORE_NAMES) | set(FEATURES_V2_OPTIONAL_VOLUME_NAMES)
        for tf_name, htf_raw in htf_feature_dfs.items():
            if htf_raw.empty:
                continue
            htf = htf_raw.copy()
            htf["timestamp"] = pd.to_datetime(htf["timestamp"], utc=True)
            tf_min = parse_timeframe_minutes(tf_name)
            feat_cols = [c for c in htf.columns if c in core_cols]
            sub = htf[["timestamp"] + feat_cols].copy()
            sub["available_at"] = sub["timestamp"] + timedelta(minutes=tf_min)
            sub = sub.drop(columns=["timestamp"]).sort_values("available_at").reset_index(drop=True)
            prefix = f"htf_{tf_name.lower()}_"
            sub = sub.rename(columns={c: f"{prefix}{c}" for c in feat_cols})
            merged = pd.merge_asof(merged, sub, left_on="timestamp", right_on="available_at", direction="backward")
            merged = merged.drop(columns=["available_at"])
        return merged


def verify_batch_incremental_parity_v2(
    df: pd.DataFrame,
    *,
    market: str,
    timeframe: str,
    prefix_bars: int = 80,
) -> tuple[bool, dict[str, float]]:
    """Verify every V2 feature meets its documented feature-specific parity tolerance."""
    if len(df) <= prefix_bars:
        raise ValueError(f"Need > {prefix_bars} rows to evaluate batch vs incremental parity.")

    full_batch = FeaturePipelineV2.compute_batch(df, market=market, timeframe=timeframe, drop_warmup=False)
    use_vol = "rvol_20" in full_batch.columns
    prefix_df = df.iloc[:prefix_bars].copy()
    prefix_df["timestamp"] = pd.to_datetime(prefix_df["timestamp"], utc=True)
    prefix_df = prefix_df.sort_values("timestamp").reset_index(drop=True)

    # Run prefix through engine, then step bar-by-bar on remaining tail
    inc_engine = IncrementalFeatureV2Engine(market=market, timeframe=timeframe, include_volume=use_vol)
    for idx in range(len(prefix_df)):
        r = prefix_df.iloc[idx]
        inc_engine.step(
            timestamp_utc=pd.Timestamp(r["timestamp"]).to_pydatetime(),
            open_p=float(r["open"]),
            high_p=float(r["high"]),
            low_p=float(r["low"]),
            close_p=float(r["close"]),
            volume=float(r["volume"]) if use_vol and pd.notna(r.get("volume")) else None,
        )

    max_abs_diffs: dict[str, float] = {}
    tail_df = df.iloc[prefix_bars:].copy()
    tail_df["timestamp"] = pd.to_datetime(tail_df["timestamp"], utc=True)
    tail_df = tail_df.sort_values("timestamp").reset_index(drop=True)

    check_cols = [c for c in PARITY_TOLERANCES_V2 if c in full_batch.columns]
    for c in check_cols:
        max_abs_diffs[c] = 0.0

    for step_idx in range(len(tail_df)):
        raw_r = tail_df.iloc[step_idx]
        inc_row = inc_engine.step(
            timestamp_utc=pd.Timestamp(raw_r["timestamp"]).to_pydatetime(),
            open_p=float(raw_r["open"]),
            high_p=float(raw_r["high"]),
            low_p=float(raw_r["low"]),
            close_p=float(raw_r["close"]),
            volume=float(raw_r["volume"]) if use_vol and pd.notna(raw_r.get("volume")) else None,
        )
        batch_row = full_batch.iloc[prefix_bars + step_idx]
        for c in check_cols:
            diff = abs(float(inc_row[c]) - float(batch_row[c]))
            if diff > max_abs_diffs[c]:
                max_abs_diffs[c] = diff

    all_ok = all(max_abs_diffs[c] <= PARITY_TOLERANCES_V2[c] for c in check_cols)
    return all_ok, max_abs_diffs
