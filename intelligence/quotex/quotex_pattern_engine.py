"""Quotex Phase 1 Advanced Market Pattern Intelligence Engine.

Implements strictly causal (t <= last_bar, zero lookahead) multi-category price-action
and structural pattern detection for Quotex OTC and Non-OTC markets:
- Reuses causal indicators (`_wilder_rsi`, `_adx_di`), regime context
  (`analyze_quotex_market_structure`), causal pivot structure
  (`compute_causal_market_structure_features`), and `QuotexOTCClassification`
  without duplicating indicator or governance logic.
- Enforces strict OTC vs NON_OTC reliability priors and blends Laplace-smoothed
  empirical pattern outcome statistics when sample size n >= 5.
- Never fabricates synthetic prices or overrides Quotex execution quarantine.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Any

import numpy as np
import pandas as pd

from intelligence.market_structure import compute_causal_market_structure_features
from intelligence.quotex.quotex_instruments import QuotexOTCClassification
from intelligence.quotex.quotex_market_structure import (
    _adx_di,
    _wilder_rsi,
    analyze_quotex_market_structure,
)

MIN_PATTERN_BARS = 20

CATEGORY_TO_SCORE_KEY: dict[str, str] = {
    "TREND_CONTINUATION": "continuation",
    "REVERSAL_EXHAUSTION": "reversal",
    "BREAKOUT": "breakout",
    "FALSE_BREAKOUT": "false_breakout",
    "LIQUIDITY_SWEEP_REJECTION": "liquidity_sweep",
    "CONSOLIDATION_EXPANSION": "consolidation_expansion",
    "MULTI_CANDLE": "multi_candle",
}

_BASE_RELIABILITY_BY_TRACK_CATEGORY: dict[str, dict[str, float]] = {
    "OTC": {
        "TREND_CONTINUATION": 0.56,
        "REVERSAL_EXHAUSTION": 0.72,
        "BREAKOUT": 0.52,
        "FALSE_BREAKOUT": 0.74,
        "LIQUIDITY_SWEEP_REJECTION": 0.75,
        "CONSOLIDATION_EXPANSION": 0.62,
        "MULTI_CANDLE": 0.64,
    },
    "NON_OTC": {
        "TREND_CONTINUATION": 0.74,
        "REVERSAL_EXHAUSTION": 0.58,
        "BREAKOUT": 0.72,
        "FALSE_BREAKOUT": 0.60,
        "LIQUIDITY_SWEEP_REJECTION": 0.64,
        "CONSOLIDATION_EXPANSION": 0.68,
        "MULTI_CANDLE": 0.66,
    },
    "UNKNOWN": {
        "TREND_CONTINUATION": 0.52,
        "REVERSAL_EXHAUSTION": 0.52,
        "BREAKOUT": 0.50,
        "FALSE_BREAKOUT": 0.52,
        "LIQUIDITY_SWEEP_REJECTION": 0.54,
        "CONSOLIDATION_EXPANSION": 0.52,
        "MULTI_CANDLE": 0.52,
    },
}


@dataclass
class QuotexPatternSignal:
    """Structured causal pattern detection signal with context-calibrated reliability."""

    pattern_id: str
    category: str
    direction: int
    raw_strength: float
    context_reliability: float
    weighted_score: float
    timeframe: str
    instrument: str
    regime: str
    otc_classification: str
    provenance_tier: str
    bar_timestamp_utc: str
    description: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize signal to a JSON-safe dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class _PivotPoint:
    """Backward-confirmed causal swing high or low."""

    idx: int
    confirm_idx: int
    price: float
    rsi: float


@dataclass(frozen=True)
class _PatternMatch:
    """Raw pattern detector output prior to context reliability weighting."""

    pattern_id: str
    category: str
    direction: int
    raw_strength: float
    description: str


def _clip01(val: float) -> float:
    return float(max(0.0, min(1.0, val)))


def _normalize_otc_classification(value: QuotexOTCClassification | str) -> QuotexOTCClassification:
    if isinstance(value, QuotexOTCClassification):
        return value
    norm = str(value or "UNKNOWN").strip().upper()
    if norm == "OTC":
        return QuotexOTCClassification.OTC
    if norm == "NON_OTC":
        return QuotexOTCClassification.NON_OTC
    return QuotexOTCClassification.UNKNOWN


def _prepare_ohlcv_dataframe(ohlcv_df: pd.DataFrame) -> pd.DataFrame | None:
    """Validate, sort causally by UTC timestamp, and deduplicate OHLCV input."""
    if ohlcv_df is None or not isinstance(ohlcv_df, pd.DataFrame) or ohlcv_df.empty:
        return None
    req_cols = {"open", "high", "low", "close"}
    if not req_cols.issubset(set(ohlcv_df.columns)):
        return None

    df = ohlcv_df.copy()
    if "timestamp" not in df.columns:
        if isinstance(df.index, pd.DatetimeIndex):
            df["timestamp"] = df.index
        else:
            return None

    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
    df = df[(df["open"] > 0.0) & (df["high"] >= df["low"]) & (df["low"] > 0.0) & (df["close"] > 0.0)]
    if df.empty:
        return None

    return df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)


def _trailing_streak(o: np.ndarray, c: np.ndarray, end_idx: int, max_lookback: int = 12) -> int:
    """Count consecutive bullish (+k) or bearish (-k) closes ending strictly at `end_idx`."""
    streak = 0
    stop = max(-1, end_idx - max_lookback)
    for idx in range(end_idx, stop, -1):
        bar_dir = 1 if c[idx] > o[idx] else (-1 if c[idx] < o[idx] else 0)
        if streak == 0:
            if bar_dir == 0:
                break
            streak = bar_dir
        elif bar_dir == (1 if streak > 0 else -1):
            streak += bar_dir
        else:
            break
    return streak


def _extract_confirmed_pivots(
    high: np.ndarray,
    low: np.ndarray,
    rsi14: np.ndarray,
    swing_wing: int,
    last_idx: int,
) -> tuple[list[_PivotPoint], list[_PivotPoint]]:
    """Find backward-confirmed pivot highs and lows strictly causal within [0 .. last_idx]."""
    w = max(2, int(swing_wing))
    pivot_highs: list[_PivotPoint] = []
    pivot_lows: list[_PivotPoint] = []

    for confirm_t in range(2 * w, last_idx + 1):
        j = confirm_t - w
        win_h = high[j - w : confirm_t + 1]
        win_l = low[j - w : confirm_t + 1]

        if high[j] >= float(np.max(win_h)) - 1e-12 and high[j] > float(np.min(win_h)) + 1e-12:
            cand = _PivotPoint(idx=j, confirm_idx=confirm_t, price=float(high[j]), rsi=float(rsi14[j]))
            if pivot_highs and (j - pivot_highs[-1].idx) <= w:
                if cand.price >= pivot_highs[-1].price:
                    pivot_highs[-1] = cand
            else:
                pivot_highs.append(cand)

        if low[j] <= float(np.min(win_l)) + 1e-12 and low[j] < float(np.max(win_l)) - 1e-12:
            cand = _PivotPoint(idx=j, confirm_idx=confirm_t, price=float(low[j]), rsi=float(rsi14[j]))
            if pivot_lows and (j - pivot_lows[-1].idx) <= w:
                if cand.price <= pivot_lows[-1].price:
                    pivot_lows[-1] = cand
            else:
                pivot_lows.append(cand)

    return pivot_highs, pivot_lows


def _compute_context_reliability(
    pattern_id: str,
    category: str,
    direction: int,
    otc_str: str,
    regime: str,
    pattern_empirical_stats: dict[str, dict[str, Any]] | None,
) -> float:
    """Calibrate reliability prior by (otc_classification, regime) and Laplace empirical stats (n >= 5)."""
    track_table = _BASE_RELIABILITY_BY_TRACK_CATEGORY.get(
        otc_str,
        _BASE_RELIABILITY_BY_TRACK_CATEGORY["UNKNOWN"],
    )
    prior_rel = float(track_table.get(category, 0.55))
    reg = str(regime or "RANGING").upper()
    is_otc = otc_str == "OTC"
    is_non_otc = otc_str == "NON_OTC"

    # Regime-aware structural reliability adjustments strictly separated by OTC vs NON_OTC
    if reg in ("TRENDING_BULL", "TRENDING_BEAR"):
        trend_dir = 1 if reg == "TRENDING_BULL" else -1
        if category == "TREND_CONTINUATION":
            prior_rel += 0.12 if direction == trend_dir else -0.14
        elif category == "BREAKOUT":
            prior_rel += 0.08 if direction == trend_dir else -0.10
        elif category == "REVERSAL_EXHAUSTION":
            if direction == -trend_dir:
                prior_rel += -0.02 if is_otc else -0.10
            else:
                prior_rel += 0.04
        elif category == "LIQUIDITY_SWEEP_REJECTION":
            prior_rel += 0.07 if direction == trend_dir else (-0.02 if is_otc else -0.07)
        elif category == "FALSE_BREAKOUT":
            prior_rel += 0.03 if is_otc else -0.04
        elif category == "MULTI_CANDLE":
            prior_rel += 0.06 if direction == trend_dir else -0.05
    elif reg == "RANGING":
        if category in ("REVERSAL_EXHAUSTION", "FALSE_BREAKOUT", "LIQUIDITY_SWEEP_REJECTION"):
            prior_rel += 0.08 if is_otc else 0.06
        elif category == "TREND_CONTINUATION":
            prior_rel -= 0.14
        elif category == "BREAKOUT":
            prior_rel += -0.10 if is_otc else -0.06
    elif reg == "COMPRESSED":
        if category == "CONSOLIDATION_EXPANSION":
            prior_rel += 0.14
        elif category == "BREAKOUT":
            prior_rel += 0.04 if is_otc else 0.09
        elif category == "REVERSAL_EXHAUSTION":
            prior_rel -= 0.08
    elif reg == "HIGH_VOLATILITY":
        if category in ("LIQUIDITY_SWEEP_REJECTION", "REVERSAL_EXHAUSTION"):
            prior_rel += 0.06 if is_otc else 0.02
        elif category == "TREND_CONTINUATION":
            prior_rel -= 0.08
        elif category == "BREAKOUT" and is_non_otc:
            prior_rel -= 0.04

    prior_rel = float(np.clip(prior_rel, 0.15, 0.92))

    # Blend Laplace-smoothed empirical pattern accuracy strictly when n >= 5
    if pattern_empirical_stats and pattern_id in pattern_empirical_stats:
        stat = pattern_empirical_stats.get(pattern_id)
        if isinstance(stat, dict):
            n_raw = stat.get("n", stat.get("count", stat.get("total", stat.get("observations", 0))))
            try:
                n_obs = int(n_raw or 0)
            except (TypeError, ValueError):
                n_obs = 0
            if n_obs >= 5:
                wins: float | None = None
                for w_key in ("wins", "correct", "win_count"):
                    if w_key in stat and stat[w_key] is not None:
                        wins = float(stat[w_key])
                        break
                if wins is None:
                    for wr_key in ("empirical_win_rate", "win_rate"):
                        if wr_key in stat and stat[wr_key] is not None:
                            wins = float(stat[wr_key]) * float(n_obs)
                            break
                if wins is None and "losses" in stat and stat["losses"] is not None:
                    wins = float(n_obs) - float(stat["losses"])

                if wins is not None and math.isfinite(wins):
                    wins_clamped = float(np.clip(wins, 0.0, float(n_obs)))
                    laplace_wr = (wins_clamped + 1.0) / (float(n_obs) + 2.0)
                    emp_weight = min(0.80, float(n_obs) / (float(n_obs) + 10.0))
                    prior_rel = (1.0 - emp_weight) * prior_rel + emp_weight * laplace_wr

    return round(float(np.clip(prior_rel, 0.05, 0.96)), 4)


class QuotexPatternEngine:
    """Strictly causal Phase 1 market pattern detector for Quotex OTC & Non-OTC streams."""

    MIN_BARS = MIN_PATTERN_BARS

    @staticmethod
    def _empty_category_scores() -> dict[str, float]:
        return {score_key: 0.0 for score_key in CATEGORY_TO_SCORE_KEY.values()}

    def _insufficient_data_result(
        self,
        *,
        instrument: str,
        timeframe: str,
        otc_str: str,
        regime: str,
        provenance_tier: str,
        bar_timestamp_utc: str,
        bar_count: int,
        reason: str,
    ) -> dict[str, Any]:
        return {
            "sufficient_data": False,
            "bar_count": bar_count,
            "instrument": str(instrument),
            "timeframe": str(timeframe),
            "otc_classification": otc_str,
            "regime": regime,
            "provenance_tier": str(provenance_tier),
            "bar_timestamp_utc": bar_timestamp_utc,
            "active_patterns": [],
            "category_scores": self._empty_category_scores(),
            "net_pattern_bias": 0.0,
            "pattern_confidence": 0.0,
            "pattern_conflict": 0.0,
            "dominant_pattern_ids": [],
            "reason": reason,
        }

    def analyze_patterns(
        self,
        ohlcv_df: pd.DataFrame,
        *,
        instrument: str,
        timeframe: str,
        otc_classification: QuotexOTCClassification | str,
        provenance_tier: str = "UNKNOWN_PROVENANCE",
        structure_snapshot: dict[str, Any] | None = None,
        pattern_empirical_stats: dict[str, dict[str, Any]] | None = None,
        mtf_confluence: dict[str, Any] | None = None,
        discovered_patterns: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Detect causal multi-category market patterns at `ohlcv_df`'s final bar."""
        otc_enum = _normalize_otc_classification(otc_classification)
        otc_str = otc_enum.value
        df = _prepare_ohlcv_dataframe(ohlcv_df)
        fallback_regime = (
            str(structure_snapshot.get("regime", "INSUFFICIENT_DATA"))
            if isinstance(structure_snapshot, dict)
            else "INSUFFICIENT_DATA"
        )

        if df is None:
            return self._insufficient_data_result(
                instrument=instrument,
                timeframe=timeframe,
                otc_str=otc_str,
                regime=fallback_regime,
                provenance_tier=provenance_tier,
                bar_timestamp_utc="",
                bar_count=0,
                reason=f"Empty or invalid OHLCV dataframe; need >= {self.MIN_BARS} valid bars.",
            )

        n = len(df)
        last_ts_utc = df["timestamp"].iloc[-1].isoformat()
        if n < self.MIN_BARS:
            return self._insufficient_data_result(
                instrument=instrument,
                timeframe=timeframe,
                otc_str=otc_str,
                regime=fallback_regime,
                provenance_tier=provenance_tier,
                bar_timestamp_utc=last_ts_utc,
                bar_count=n,
                reason=f"Insufficient OHLCV history ({n} bars); need >= {self.MIN_BARS} bars.",
            )

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        last = n - 1

        # Reuse verified causal indicators & structure features with zero duplication
        pivot_wing = min(4, max(2, n // 8))
        struct_df = compute_causal_market_structure_features(df, pivot_wing=pivot_wing)
        rsi14 = _wilder_rsi(c, 14)
        adx14, _, _ = _adx_di(h, l, c, 14)

        snap = structure_snapshot
        if not isinstance(snap, dict) or not snap.get("regime") or snap.get("regime") == "INSUFFICIENT_DATA":
            snap = analyze_quotex_market_structure(df, otc_classification=otc_enum, pivot_wing=pivot_wing)
        regime = str(snap.get("regime", "RANGING"))

        prev_c = np.roll(c, 1)
        prev_c[0] = o[0]
        rng = np.maximum(0.0, h - l)
        tr = np.maximum(rng, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
        atr14 = np.maximum(
            pd.Series(tr).ewm(alpha=1.0 / 14.0, min_periods=5, adjust=False).mean().to_numpy(dtype=float),
            1e-12,
        )
        atr50 = np.maximum(
            pd.Series(tr).ewm(alpha=1.0 / 50.0, min_periods=10, adjust=False).mean().to_numpy(dtype=float),
            1e-12,
        )

        c_s = pd.Series(c, dtype=float)
        e9 = c_s.ewm(span=9, adjust=False).mean().to_numpy(dtype=float)
        e20 = c_s.ewm(span=20, adjust=False).mean().to_numpy(dtype=float)
        e50 = c_s.ewm(span=50, adjust=False).mean().to_numpy(dtype=float)

        bb_mid = c_s.rolling(20, min_periods=10).mean().to_numpy(dtype=float)
        bb_std = c_s.rolling(20, min_periods=10).std().to_numpy(dtype=float)
        bb_upper = bb_mid + 2.0 * bb_std
        bb_lower = bb_mid - 2.0 * bb_std
        with np.errstate(divide="ignore", invalid="ignore"):
            bb_width = np.where(
                np.isfinite(bb_std) & np.isfinite(bb_mid) & (np.abs(bb_mid) > 1e-12),
                (4.0 * bb_std) / np.maximum(np.abs(bb_mid), 1e-12),
                np.nan,
            )

        eps_price = max(1e-12, float(np.nanmedian(c)) * 1e-7)
        safe_rng = np.maximum(rng, 1e-12)
        body = np.abs(c - o)
        body_ratio = body / safe_rng
        upper_wick = np.maximum(0.0, h - np.maximum(o, c))
        lower_wick = np.maximum(0.0, np.minimum(o, c) - l)
        upper_wick_ratio = upper_wick / safe_rng
        lower_wick_ratio = lower_wick / safe_rng
        clv = (2.0 * c - l - h) / safe_rng

        # Causal backward-confirmed swing peaks/troughs (wing=2 confirms j <= last-2 cleanly)
        swing_wing = min(3, max(2, n // 15))
        pivot_highs, pivot_lows = _extract_confirmed_pivots(h, l, rsi14, swing_wing, last)

        ctx: dict[str, Any] = {
            "n": n,
            "last": last,
            "o": o,
            "h": h,
            "l": l,
            "c": c,
            "rng": rng,
            "atr14": atr14,
            "atr50": atr50,
            "e9": e9,
            "e20": e20,
            "e50": e50,
            "rsi14": rsi14,
            "adx14": adx14,
            "bb_mid": bb_mid,
            "bb_std": bb_std,
            "bb_upper": bb_upper,
            "bb_lower": bb_lower,
            "bb_width": bb_width,
            "body": body,
            "body_ratio": body_ratio,
            "upper_wick": upper_wick,
            "lower_wick": lower_wick,
            "upper_wick_ratio": upper_wick_ratio,
            "lower_wick_ratio": lower_wick_ratio,
            "clv": clv,
            "eps_price": eps_price,
            "struct_df": struct_df,
            "pivot_highs": pivot_highs,
            "pivot_lows": pivot_lows,
        }

        raw_matches: list[_PatternMatch] = []
        if rng[last] > eps_price and atr14[last] > eps_price:
            raw_matches.extend(self._detect_trend_continuation(ctx))
            raw_matches.extend(self._detect_reversal_exhaustion(ctx))
            raw_matches.extend(self._detect_breakouts_and_traps(ctx))
            raw_matches.extend(self._detect_liquidity_sweeps_and_retests(ctx))
            raw_matches.extend(self._detect_consolidation_expansion(ctx))
            raw_matches.extend(self._detect_multi_candle(ctx))
            raw_matches.extend(self._detect_transition_and_mtf_motifs(ctx, mtf_confluence=mtf_confluence))

        signals: list[QuotexPatternSignal] = []
        for m in raw_matches:
            raw_str = round(_clip01(m.raw_strength), 4)
            ctx_rel = _compute_context_reliability(
                m.pattern_id,
                m.category,
                m.direction,
                otc_str,
                regime,
                pattern_empirical_stats,
            )
            w_score = round(_clip01(raw_str * ctx_rel), 4)
            signals.append(
                QuotexPatternSignal(
                    pattern_id=m.pattern_id,
                    category=m.category,
                    direction=int(m.direction),
                    raw_strength=raw_str,
                    context_reliability=ctx_rel,
                    weighted_score=w_score,
                    timeframe=str(timeframe),
                    instrument=str(instrument),
                    regime=regime,
                    otc_classification=otc_str,
                    provenance_tier=str(provenance_tier),
                    bar_timestamp_utc=last_ts_utc,
                    description=m.description,
                )
            )

        seen_pids = {s.pattern_id for s in signals}
        disc_refs = [
            dict(dp) for dp in (discovered_patterns or [])
            if isinstance(dp, dict) and dp.get("pattern_id") not in seen_pids
        ]
        res = self._aggregate_signals(
            signals=signals,
            instrument=str(instrument),
            timeframe=str(timeframe),
            otc_str=otc_str,
            regime=regime,
            provenance_tier=str(provenance_tier),
            bar_timestamp_utc=last_ts_utc,
            bar_count=n,
        )
        res["discovered_research_patterns"] = disc_refs[:5]
        return res

    @staticmethod
    def _detect_transition_and_mtf_motifs(
        ctx: dict[str, Any],
        *,
        mtf_confluence: dict[str, Any] | None = None,
    ) -> list[_PatternMatch]:
        """Stage 10: Pre-transition volatility coil, climactic trap, and causal MTF confluence motifs."""
        matches: list[_PatternMatch] = []
        n = ctx["n"]
        last = ctx["last"]
        if n < 15:
            return matches

        atr14 = ctx["atr14"]
        atr50 = ctx["atr50"]
        rng = ctx["rng"]
        c = ctx["c"]
        o = ctx["o"]
        h = ctx["h"]
        l = ctx["l"]
        clv = ctx["clv"]
        e20 = ctx["e20"]
        rsi14 = ctx["rsi14"]
        bb_width = ctx["bb_width"]

        vr = float(atr14[last] / max(atr50[last], 1e-12))
        bbw_now = float(bb_width[last]) if np.isfinite(bb_width[last]) else 0.0
        bbw_prev = (
            float(np.nanmedian(bb_width[max(0, last - 12) : last]))
            if last >= 6 and np.any(np.isfinite(bb_width[max(0, last - 12) : last]))
            else bbw_now
        )
        if vr <= 0.85 and bbw_now > 0.0 and bbw_prev > 0.0 and bbw_now <= 1.05 * bbw_prev:
            close_slope = float((c[last] - c[max(0, last - 3)]) / max(atr14[last], 1e-12))
            if abs(float(clv[last])) >= 0.40 and abs(close_slope) >= 0.25:
                d = 1 if float(clv[last]) > 0 else -1
                strength = min(0.88, 0.45 + 0.25 * min(1.0, abs(close_slope)) + 0.20 * abs(float(clv[last])))
                matches.append(
                    _PatternMatch(
                        pattern_id="PRE_TRANSITION_SQUEEZE_COIL_BULL" if d > 0 else "PRE_TRANSITION_SQUEEZE_COIL_BEAR",
                        category="CONSOLIDATION_EXPANSION",
                        direction=d,
                        raw_strength=strength,
                        description="Low-volatility squeeze coil building directional close pressure before transition.",
                    )
                )

        if n >= 6 and float(rng[last]) >= 1.85 * float(atr14[last]):
            uwr = float(ctx["upper_wick_ratio"][last])
            lwr = float(ctx["lower_wick_ratio"][last])
            if float(rsi14[last]) >= 67.0 and uwr >= 0.48 and float(c[last]) <= float(o[last]):
                matches.append(
                    _PatternMatch(
                        pattern_id="CLIMAX_EXHAUSTION_TRAP_BEAR",
                        category="REVERSAL_EXHAUSTION",
                        direction=-1,
                        raw_strength=min(0.92, 0.50 + 0.35 * uwr),
                        description="Overbought range-climax expansion rejected sharply by upper wick.",
                    )
                )
            elif float(rsi14[last]) <= 33.0 and lwr >= 0.48 and float(c[last]) >= float(o[last]):
                matches.append(
                    _PatternMatch(
                        pattern_id="CLIMAX_EXHAUSTION_TRAP_BULL",
                        category="REVERSAL_EXHAUSTION",
                        direction=1,
                        raw_strength=min(0.92, 0.50 + 0.35 * lwr),
                        description="Oversold range-climax expansion rejected sharply by lower wick.",
                    )
                )

        if isinstance(mtf_confluence, dict) and int(mtf_confluence.get("available_count", 0) or 0) >= 2:
            htf_b = float(mtf_confluence.get("htf_bias", 0.0) or 0.0)
            dist_ema20_atr = (float(c[last]) - float(e20[last])) / max(float(atr14[last]), 1e-12)
            if htf_b >= 0.18 and -0.4 <= dist_ema20_atr <= 0.9 and float(c[last]) > float(o[last]) and float(l[last]) <= float(e20[last]) + 0.25 * float(atr14[last]):
                matches.append(
                    _PatternMatch(
                        pattern_id="MTF_PULLBACK_CONTINUATION_BULL",
                        category="TREND_CONTINUATION",
                        direction=1,
                        raw_strength=min(0.90, 0.55 + 0.45 * min(0.8, htf_b)),
                        description="Bullish HTF alignment resuming off shallow causal pullback to EMA20.",
                    )
                )
            elif htf_b <= -0.18 and -0.9 <= dist_ema20_atr <= 0.4 and float(c[last]) < float(o[last]) and float(h[last]) >= float(e20[last]) - 0.25 * float(atr14[last]):
                matches.append(
                    _PatternMatch(
                        pattern_id="MTF_PULLBACK_CONTINUATION_BEAR",
                        category="TREND_CONTINUATION",
                        direction=-1,
                        raw_strength=min(0.90, 0.55 + 0.45 * min(0.8, abs(htf_b))),
                        description="Bearish HTF alignment resuming off shallow causal pullback to EMA20.",
                    )
                )

        return matches

    def _detect_trend_continuation(self, ctx: dict[str, Any]) -> list[_PatternMatch]:
        """Detect causal EMA pullback-reclaim and HH/HL or LH/LL swing staircase continuation."""
        matches: list[_PatternMatch] = []
        last: int = ctx["last"]
        o, h, l, c = ctx["o"], ctx["h"], ctx["l"], ctx["c"]
        e9, e20, e50 = ctx["e9"], ctx["e20"], ctx["e50"]
        atr14, adx14 = ctx["atr14"], ctx["adx14"]
        body_ratio, clv = ctx["body_ratio"], ctx["clv"]
        struct_df = ctx["struct_df"]
        pivot_highs: list[_PivotPoint] = ctx["pivot_highs"]
        pivot_lows: list[_PivotPoint] = ctx["pivot_lows"]

        atr_last = float(atr14[last])
        slope_anchor = max(0, last - 4)
        e20_slope = float(e20[last] - e20[slope_anchor])
        e_spread = float(e20[last] - e50[last]) / atr_last

        # 1. EMA Pullback & Reclaim (supports both EMA20 deep pullback & aligned EMA9 pullback)
        lb_start = max(1, last - 4)
        pullback_low = float(np.min(l[lb_start : last + 1]))
        pullback_high = float(np.max(h[lb_start : last + 1]))
        had_bear_pullback_bar = any(c[k] < o[k] or l[k] < l[k - 1] for k in range(lb_start, last))
        had_bull_pullback_bar = any(c[k] > o[k] or h[k] > h[k - 1] for k in range(lb_start, last))

        bull_ema_zone = (
            pullback_low <= e20[last] + 0.30 * atr_last
            or (e9[last] > e20[last] > e50[last] and pullback_low <= e9[last] + 0.20 * atr_last)
        )
        if (
            e_spread >= 0.15
            and e20_slope >= -0.05 * atr_last
            and had_bear_pullback_bar
            and bull_ema_zone
            and pullback_low >= e50[last] - 0.85 * atr_last
            and c[last] > o[last]
            and c[last] > e9[last]
            and c[last] > e20[last]
            and clv[last] >= 0.10
            and c[last] > c[last - 1]
            and (c[last] > max(o[last - 1], c[last - 1]) or c[last] >= h[last - 1] - 0.15 * atr_last)
        ):
            trend_term = min(1.0, e_spread / 1.5)
            candle_term = 0.5 * float(body_ratio[last]) + 0.5 * max(0.0, float(clv[last]))
            strength = 0.35 + 0.30 * trend_term + 0.35 * candle_term
            matches.append(
                _PatternMatch(
                    pattern_id="BULL_PULLBACK_RECLAIM",
                    category="TREND_CONTINUATION",
                    direction=1,
                    raw_strength=strength,
                    description="Bullish EMA20/EMA50 trend pullback reclaimed EMA9 & EMA20 with strong upper close.",
                )
            )

        bear_ema_zone = (
            pullback_high >= e20[last] - 0.30 * atr_last
            or (e9[last] < e20[last] < e50[last] and pullback_high >= e9[last] - 0.20 * atr_last)
        )
        if (
            e_spread <= -0.15
            and e20_slope <= 0.05 * atr_last
            and had_bull_pullback_bar
            and bear_ema_zone
            and pullback_high <= e50[last] + 0.85 * atr_last
            and c[last] < o[last]
            and c[last] < e9[last]
            and c[last] < e20[last]
            and clv[last] <= -0.10
            and c[last] < c[last - 1]
            and (c[last] < min(o[last - 1], c[last - 1]) or c[last] <= l[last - 1] + 0.15 * atr_last)
        ):
            trend_term = min(1.0, abs(e_spread) / 1.5)
            candle_term = 0.5 * float(body_ratio[last]) + 0.5 * max(0.0, -float(clv[last]))
            strength = 0.35 + 0.30 * trend_term + 0.35 * candle_term
            matches.append(
                _PatternMatch(
                    pattern_id="BEAR_PULLBACK_RECLAIM",
                    category="TREND_CONTINUATION",
                    direction=-1,
                    raw_strength=strength,
                    description="Bearish EMA20/EMA50 trend rally rejected back below EMA9 & EMA20.",
                )
            )

        # 2. Causal Swing Staircase Continuation (HH/HL or LH/LL)
        hh_hl_score = float(struct_df["struct_hh_hl_score"].iloc[-1])
        if len(pivot_highs) >= 2 and len(pivot_lows) >= 2:
            ph1, ph2 = pivot_highs[-2], pivot_highs[-1]
            pl1, pl2 = pivot_lows[-2], pivot_lows[-1]
            dh = (ph2.price - ph1.price) / atr_last
            dl = (pl2.price - pl1.price) / atr_last

            if (
                dh >= 0.08
                and dl >= 0.08
                and c[last] > pl2.price
                and (e9[last] >= e20[last] or c[last] >= e20[last])
                and e20[last] >= e50[last] - 0.25 * atr_last
            ):
                stair_mag = min(1.0, 0.35 * (dh + dl))
                adx_term = min(1.0, max(0.0, float(adx14[last]) - 14.0) / 24.0)
                struct_term = min(1.0, max(0.0, hh_hl_score) / 2.0)
                strength = 0.35 + 0.30 * stair_mag + 0.20 * adx_term + 0.15 * struct_term
                matches.append(
                    _PatternMatch(
                        pattern_id="BULL_SWING_STAIRCASE",
                        category="TREND_CONTINUATION",
                        direction=1,
                        raw_strength=strength,
                        description="Confirmed causal Higher-High / Higher-Low swing staircase above active higher low.",
                    )
                )

            if (
                dh <= -0.08
                and dl <= -0.08
                and c[last] < ph2.price
                and (e9[last] <= e20[last] or c[last] <= e20[last])
                and e20[last] <= e50[last] + 0.25 * atr_last
            ):
                stair_mag = min(1.0, 0.35 * (abs(dh) + abs(dl)))
                adx_term = min(1.0, max(0.0, float(adx14[last]) - 14.0) / 24.0)
                struct_term = min(1.0, max(0.0, -hh_hl_score) / 2.0)
                strength = 0.35 + 0.30 * stair_mag + 0.20 * adx_term + 0.15 * struct_term
                matches.append(
                    _PatternMatch(
                        pattern_id="BEAR_SWING_STAIRCASE",
                        category="TREND_CONTINUATION",
                        direction=-1,
                        raw_strength=strength,
                        description="Confirmed causal Lower-High / Lower-Low swing staircase below active lower high.",
                    )
                )

        return matches

    def _detect_reversal_exhaustion(self, ctx: dict[str, Any]) -> list[_PatternMatch]:
        """Detect causal exhaustion snapbacks, backward-confirmed RSI divergences, and BB re-entry."""
        matches: list[_PatternMatch] = []
        last: int = ctx["last"]
        o, h, l, c = ctx["o"], ctx["h"], ctx["l"], ctx["c"]
        rng, atr14, e20, rsi14 = ctx["rng"], ctx["atr14"], ctx["e20"], ctx["rsi14"]
        bb_mid, bb_std, bb_upper, bb_lower = ctx["bb_mid"], ctx["bb_std"], ctx["bb_upper"], ctx["bb_lower"]
        upper_wick_ratio, lower_wick_ratio = ctx["upper_wick_ratio"], ctx["lower_wick_ratio"]
        clv = ctx["clv"]
        pivot_highs: list[_PivotPoint] = ctx["pivot_highs"]
        pivot_lows: list[_PivotPoint] = ctx["pivot_lows"]

        atr_last = float(atr14[last])
        atr_prev = float(atr14[last - 1])
        streak_prev = _trailing_streak(o, c, last - 1)
        streak_cur = _trailing_streak(o, c, last)
        rsi_min_recent = float(min(rsi14[last], rsi14[last - 1]))
        rsi_max_recent = float(max(rsi14[last], rsi14[last - 1]))
        stretch_dn = max((e20[last] - l[last]) / atr_last, (e20[last - 1] - c[last - 1]) / atr_prev)
        stretch_up = max((h[last] - e20[last]) / atr_last, (c[last - 1] - e20[last - 1]) / atr_prev)

        # 1. Climax Stretch / Streak Exhaustion Snapbacks
        bull_climax = (
            streak_prev <= -4
            or (rsi_min_recent <= 28.0 and stretch_dn >= 1.75)
            or (stretch_dn >= 2.25 and rng[last - 1] >= 1.40 * float(atr14[max(0, last - 2)]))
            or (streak_cur <= -4 and lower_wick_ratio[last] >= 0.45 and clv[last] >= 0.05)
        )
        if bull_climax and (
            (c[last] > o[last] and clv[last] >= 0.05 and c[last] >= c[last - 1])
            or (lower_wick_ratio[last] >= 0.45 and clv[last] >= 0.10)
        ):
            streak_term = min(1.0, max(0.0, max(-streak_prev, -streak_cur) - 2) / 5.0)
            rsi_term = min(1.0, max(0.0, 38.0 - rsi_min_recent) / 22.0)
            stretch_term = min(1.0, max(0.0, stretch_dn - 1.0) / 2.0)
            snap_term = max(0.0, float(clv[last]))
            strength = 0.35 + 0.20 * streak_term + 0.20 * rsi_term + 0.15 * stretch_term + 0.10 * snap_term
            matches.append(
                _PatternMatch(
                    pattern_id="BULL_EXHAUSTION_SNAPBACK",
                    category="REVERSAL_EXHAUSTION",
                    direction=1,
                    raw_strength=strength,
                    description="Bullish snapback from bearish climax streak / ATR oversold exhaustion.",
                )
            )

        bear_climax = (
            streak_prev >= 4
            or (rsi_max_recent >= 72.0 and stretch_up >= 1.75)
            or (stretch_up >= 2.25 and rng[last - 1] >= 1.40 * float(atr14[max(0, last - 2)]))
            or (streak_cur >= 4 and upper_wick_ratio[last] >= 0.45 and clv[last] <= -0.05)
        )
        if bear_climax and (
            (c[last] < o[last] and clv[last] <= -0.05 and c[last] <= c[last - 1])
            or (upper_wick_ratio[last] >= 0.45 and clv[last] <= -0.10)
        ):
            streak_term = min(1.0, max(0.0, max(streak_prev, streak_cur) - 2) / 5.0)
            rsi_term = min(1.0, max(0.0, rsi_max_recent - 62.0) / 22.0)
            stretch_term = min(1.0, max(0.0, stretch_up - 1.0) / 2.0)
            snap_term = max(0.0, -float(clv[last]))
            strength = 0.35 + 0.20 * streak_term + 0.20 * rsi_term + 0.15 * stretch_term + 0.10 * snap_term
            matches.append(
                _PatternMatch(
                    pattern_id="BEAR_EXHAUSTION_SNAPBACK",
                    category="REVERSAL_EXHAUSTION",
                    direction=-1,
                    raw_strength=strength,
                    description="Bearish snapback from bullish climax streak / ATR overbought exhaustion.",
                )
            )

        # 2. Causal RSI Divergence on Backward-Confirmed Pivots (exclude initial 14-bar RSI warmup)
        valid_pl = [p for p in pivot_lows if p.idx >= 14 and p.idx >= max(0, last - 45)]
        if len(valid_pl) >= 2:
            p1, p2 = valid_pl[-2], valid_pl[-1]
            rsi_diff = p2.rsi - p1.rsi
            price_drop_atr = (p1.price - p2.price) / atr_last
            if (
                (p2.idx - p1.idx) >= 3
                and (last - p2.confirm_idx) <= 8
                and (price_drop_atr >= 0.04 or (price_drop_atr >= -0.02 and rsi_diff >= 6.0))
                and rsi_diff >= 3.0
                and min(p1.rsi, p2.rsi) <= 44.0
                and c[last] >= p2.price
                and (c[last] > o[last] or c[last] > c[last - 1])
            ):
                div_term = min(1.0, rsi_diff / 18.0)
                os_term = min(1.0, max(0.0, 48.0 - p1.rsi) / 25.0)
                strength = 0.40 + 0.40 * div_term + 0.20 * os_term
                matches.append(
                    _PatternMatch(
                        pattern_id="BULLISH_RSI_DIVERGENCE",
                        category="REVERSAL_EXHAUSTION",
                        direction=1,
                        raw_strength=strength,
                        description=f"Causal bullish RSI divergence: price lower low with RSI higher low (+{rsi_diff:.1f} pts).",
                    )
                )

        valid_ph = [p for p in pivot_highs if p.idx >= 14 and p.idx >= max(0, last - 45)]
        if len(valid_ph) >= 2:
            p1, p2 = valid_ph[-2], valid_ph[-1]
            rsi_drop = p1.rsi - p2.rsi
            price_rise_atr = (p2.price - p1.price) / atr_last
            if (
                (p2.idx - p1.idx) >= 3
                and (last - p2.confirm_idx) <= 8
                and (price_rise_atr >= 0.04 or (price_rise_atr >= -0.02 and rsi_drop >= 6.0))
                and rsi_drop >= 3.0
                and max(p1.rsi, p2.rsi) >= 56.0
                and c[last] <= p2.price
                and (c[last] < o[last] or c[last] < c[last - 1])
            ):
                div_term = min(1.0, rsi_drop / 18.0)
                ob_term = min(1.0, max(0.0, p1.rsi - 52.0) / 25.0)
                strength = 0.40 + 0.40 * div_term + 0.20 * ob_term
                matches.append(
                    _PatternMatch(
                        pattern_id="BEARISH_RSI_DIVERGENCE",
                        category="REVERSAL_EXHAUSTION",
                        direction=-1,
                        raw_strength=strength,
                        description=f"Causal bearish RSI divergence: price higher high with RSI lower high (-{rsi_drop:.1f} pts).",
                    )
                )

        # 3. Bollinger Band Re-Entry Snapbacks
        if (
            np.isfinite(bb_std[last])
            and np.isfinite(bb_std[last - 1])
            and bb_std[last] > 1e-12
            and bb_std[last - 1] > 1e-12
        ):
            prior_outside_low = (c[last - 1] < bb_lower[last - 1]) or (
                l[last - 1] < bb_lower[last - 1] - 0.12 * bb_std[last - 1]
                and c[last - 1] <= bb_lower[last - 1] + 0.08 * bb_std[last - 1]
            )
            if (
                prior_outside_low
                and c[last] > bb_lower[last]
                and c[last] > o[last]
                and c[last] > c[last - 1]
                and c[last] <= bb_mid[last] + 0.50 * bb_std[last]
            ):
                penetration = max(0.0, (bb_lower[last - 1] - min(c[last - 1], l[last - 1])) / bb_std[last - 1])
                rebound = min(1.0, (c[last] - bb_lower[last]) / max(bb_std[last], 1e-12))
                strength = 0.40 + 0.35 * min(1.0, penetration / 1.2) + 0.25 * rebound
                matches.append(
                    _PatternMatch(
                        pattern_id="BULL_BB_REENTRY_SNAPBACK",
                        category="REVERSAL_EXHAUSTION",
                        direction=1,
                        raw_strength=strength,
                        description="Bollinger lower-band overshoot snapped back inside with bullish close.",
                    )
                )

            prior_outside_high = (c[last - 1] > bb_upper[last - 1]) or (
                h[last - 1] > bb_upper[last - 1] + 0.12 * bb_std[last - 1]
                and c[last - 1] >= bb_upper[last - 1] - 0.08 * bb_std[last - 1]
            )
            if (
                prior_outside_high
                and c[last] < bb_upper[last]
                and c[last] < o[last]
                and c[last] < c[last - 1]
                and c[last] >= bb_mid[last] - 0.50 * bb_std[last]
            ):
                penetration = max(0.0, (max(c[last - 1], h[last - 1]) - bb_upper[last - 1]) / bb_std[last - 1])
                rebound = min(1.0, (bb_upper[last] - c[last]) / max(bb_std[last], 1e-12))
                strength = 0.40 + 0.35 * min(1.0, penetration / 1.2) + 0.25 * rebound
                matches.append(
                    _PatternMatch(
                        pattern_id="BEAR_BB_REENTRY_SNAPBACK",
                        category="REVERSAL_EXHAUSTION",
                        direction=-1,
                        raw_strength=strength,
                        description="Bollinger upper-band overshoot snapped back inside with bearish close.",
                    )
                )

        return matches

    def _detect_breakouts_and_traps(self, ctx: dict[str, Any]) -> list[_PatternMatch]:
        """Detect confirmed trailing-range breakouts vs bull/bear trap false breakouts."""
        matches: list[_PatternMatch] = []
        last: int = ctx["last"]
        o, h, l, c = ctx["o"], ctx["h"], ctx["l"], ctx["c"]
        rng, atr14 = ctx["rng"], ctx["atr14"]
        body_ratio, clv = ctx["body_ratio"], ctx["clv"]

        atr_last = float(atr14[last])
        win_start = max(0, last - 20)
        range_hi = float(np.max(h[win_start:last]))
        range_lo = float(np.min(l[win_start:last]))

        # Confirmed True Breakouts
        if (
            c[last] > range_hi + 0.05 * atr_last
            and c[last - 1] <= range_hi + 0.05 * atr_last
            and c[last] > o[last]
            and body_ratio[last] >= 0.45
            and clv[last] >= 0.20
            and rng[last] >= 0.70 * atr_last
        ):
            margin = min(1.0, (c[last] - range_hi) / (1.2 * atr_last))
            strength = 0.40 + 0.30 * margin + 0.15 * float(body_ratio[last]) + 0.15 * float(clv[last])
            matches.append(
                _PatternMatch(
                    pattern_id="TRUE_BREAKOUT_BULL",
                    category="BREAKOUT",
                    direction=1,
                    raw_strength=strength,
                    description="Confirmed bullish expansion close above trailing swing range high.",
                )
            )

        if (
            c[last] < range_lo - 0.05 * atr_last
            and c[last - 1] >= range_lo - 0.05 * atr_last
            and c[last] < o[last]
            and body_ratio[last] >= 0.45
            and clv[last] <= -0.20
            and rng[last] >= 0.70 * atr_last
        ):
            margin = min(1.0, (range_lo - c[last]) / (1.2 * atr_last))
            strength = 0.40 + 0.30 * margin + 0.15 * float(body_ratio[last]) + 0.15 * float(-clv[last])
            matches.append(
                _PatternMatch(
                    pattern_id="TRUE_BREAKOUT_BEAR",
                    category="BREAKOUT",
                    direction=-1,
                    raw_strength=strength,
                    description="Confirmed bearish expansion close below trailing swing range low.",
                )
            )

        # False Breakouts (1-bar pierce & reject OR 2-bar failed breakout back inside)
        range_hi_2 = float(np.max(h[win_start : max(win_start + 1, last - 1)]))
        range_lo_2 = float(np.min(l[win_start : max(win_start + 1, last - 1)]))

        bull_trap_1bar = h[last] > range_hi + 0.05 * atr_last and c[last] < range_hi - 0.02 * atr_last and clv[last] <= 0.0
        bull_trap_2bar = (
            last >= 12
            and c[last - 1] > range_hi_2 + 0.02 * float(atr14[last - 1])
            and c[last] < range_hi_2 - 0.02 * atr_last
            and c[last] < o[last]
        )
        if bull_trap_1bar or bull_trap_2bar:
            ref_hi = range_hi if bull_trap_1bar else range_hi_2
            pierce = max(0.0, (max(h[last], h[last - 1]) - ref_hi) / atr_last)
            reject = max(0.0, (ref_hi - c[last]) / atr_last)
            strength = 0.42 + 0.30 * min(1.0, pierce / 1.0) + 0.28 * min(1.0, reject / 0.8 + max(0.0, -float(clv[last])) * 0.4)
            matches.append(
                _PatternMatch(
                    pattern_id="BULL_TRAP_FALSE_BREAKOUT",
                    category="FALSE_BREAKOUT",
                    direction=-1,
                    raw_strength=strength,
                    description="Bull trap false breakout: upside pierce failed and closed back inside trailing range.",
                )
            )

        bear_trap_1bar = l[last] < range_lo - 0.05 * atr_last and c[last] > range_lo + 0.02 * atr_last and clv[last] >= 0.0
        bear_trap_2bar = (
            last >= 12
            and c[last - 1] < range_lo_2 - 0.02 * float(atr14[last - 1])
            and c[last] > range_lo_2 + 0.02 * atr_last
            and c[last] > o[last]
        )
        if bear_trap_1bar or bear_trap_2bar:
            ref_lo = range_lo if bear_trap_1bar else range_lo_2
            pierce = max(0.0, (ref_lo - min(l[last], l[last - 1])) / atr_last)
            reject = max(0.0, (c[last] - ref_lo) / atr_last)
            strength = 0.42 + 0.30 * min(1.0, pierce / 1.0) + 0.28 * min(1.0, reject / 0.8 + max(0.0, float(clv[last])) * 0.4)
            matches.append(
                _PatternMatch(
                    pattern_id="BEAR_TRAP_FALSE_BREAKOUT",
                    category="FALSE_BREAKOUT",
                    direction=1,
                    raw_strength=strength,
                    description="Bear trap false breakdown: downside pierce failed and closed back inside trailing range.",
                )
            )

        return matches

    def _detect_liquidity_sweeps_and_retests(self, ctx: dict[str, Any]) -> list[_PatternMatch]:
        """Detect stop-hunt liquidity sweep rejection wicks and failed double-top/bottom retests."""
        matches: list[_PatternMatch] = []
        last: int = ctx["last"]
        o, h, l, c = ctx["o"], ctx["h"], ctx["l"], ctx["c"]
        atr14 = ctx["atr14"]
        upper_wick, lower_wick = ctx["upper_wick"], ctx["lower_wick"]
        upper_wick_ratio, lower_wick_ratio = ctx["upper_wick_ratio"], ctx["lower_wick_ratio"]
        clv = ctx["clv"]
        struct_df = ctx["struct_df"]
        pivot_highs: list[_PivotPoint] = ctx["pivot_highs"]
        pivot_lows: list[_PivotPoint] = ctx["pivot_lows"]

        atr_last = float(atr14[last])
        win_start = max(0, last - 20)
        range_hi = float(np.max(h[win_start:last]))
        range_lo = float(np.min(l[win_start:last]))

        # 1. Liquidity Sweep + Long Rejection Wick
        swept_hi = bool(float(struct_df["struct_liq_sweep_high"].iloc[-1]) > 0.5) or (
            h[last] > range_hi + 0.03 * atr_last and c[last] < range_hi
        )
        if swept_hi and upper_wick_ratio[last] >= 0.40 and upper_wick[last] >= 0.40 * atr_last and clv[last] <= -0.05:
            wick_term = min(1.0, float(upper_wick_ratio[last]) / 0.75)
            atr_wick = min(1.0, float(upper_wick[last]) / (1.4 * atr_last))
            strength = 0.38 + 0.32 * wick_term + 0.20 * atr_wick + 0.10 * max(0.0, -float(clv[last]))
            matches.append(
                _PatternMatch(
                    pattern_id="SWEEP_HIGH_REJECTION",
                    category="LIQUIDITY_SWEEP_REJECTION",
                    direction=-1,
                    raw_strength=strength,
                    description="Buyside liquidity sweep above swing high rejected with prominent upper wick.",
                )
            )

        swept_lo = bool(float(struct_df["struct_liq_sweep_low"].iloc[-1]) > 0.5) or (
            l[last] < range_lo - 0.03 * atr_last and c[last] > range_lo
        )
        if swept_lo and lower_wick_ratio[last] >= 0.40 and lower_wick[last] >= 0.40 * atr_last and clv[last] >= 0.05:
            wick_term = min(1.0, float(lower_wick_ratio[last]) / 0.75)
            atr_wick = min(1.0, float(lower_wick[last]) / (1.4 * atr_last))
            strength = 0.38 + 0.32 * wick_term + 0.20 * atr_wick + 0.10 * max(0.0, float(clv[last]))
            matches.append(
                _PatternMatch(
                    pattern_id="SWEEP_LOW_REJECTION",
                    category="LIQUIDITY_SWEEP_REJECTION",
                    direction=1,
                    raw_strength=strength,
                    description="Sellside liquidity sweep below swing low rejected with prominent lower wick.",
                )
            )

        # 2. Failed Double-Top / Double-Bottom Retests against Backward-Confirmed Pivots
        recent_hi_test = float(max(h[last], h[last - 1]))
        bear_reject_bar = (c[last] < o[last] and clv[last] <= -0.05) or (
            upper_wick_ratio[last] >= 0.45 and upper_wick_ratio[last] > lower_wick_ratio[last] + 0.15 and clv[last] <= -0.10
        )
        for ph in reversed(pivot_highs):
            if ph.idx < max(0, last - 45) or ph.idx > last - 4:
                continue
            lvl = ph.price
            mid_dip = float(np.min(l[ph.idx + 1 : last]))
            if (
                bear_reject_bar
                and mid_dip <= lvl - 0.70 * atr_last
                and (lvl - 0.25 * atr_last) <= recent_hi_test <= (lvl + 0.35 * atr_last)
                and c[last] < lvl - 0.05 * atr_last
                and c[last] < c[last - 1]
            ):
                proximity = max(0.0, 1.0 - abs(recent_hi_test - lvl) / (0.40 * atr_last))
                reject = min(1.0, (lvl - c[last]) / (0.8 * atr_last))
                strength = 0.40 + 0.30 * proximity + 0.30 * reject
                matches.append(
                    _PatternMatch(
                        pattern_id="FAILED_DOUBLE_TOP_RETEST",
                        category="LIQUIDITY_SWEEP_REJECTION",
                        direction=-1,
                        raw_strength=strength,
                        description="Failed double-top retest of confirmed prior swing high with bearish rejection.",
                    )
                )
                break

        recent_lo_test = float(min(l[last], l[last - 1]))
        bull_reject_bar = (c[last] > o[last] and clv[last] >= 0.05) or (
            lower_wick_ratio[last] >= 0.45 and lower_wick_ratio[last] > upper_wick_ratio[last] + 0.15 and clv[last] >= 0.10
        )
        for pl in reversed(pivot_lows):
            if pl.idx < max(0, last - 45) or pl.idx > last - 4:
                continue
            lvl = pl.price
            mid_rally = float(np.max(h[pl.idx + 1 : last]))
            if (
                bull_reject_bar
                and mid_rally >= lvl + 0.70 * atr_last
                and (lvl - 0.35 * atr_last) <= recent_lo_test <= (lvl + 0.25 * atr_last)
                and c[last] > lvl + 0.05 * atr_last
                and c[last] > c[last - 1]
            ):
                proximity = max(0.0, 1.0 - abs(recent_lo_test - lvl) / (0.40 * atr_last))
                reject = min(1.0, (c[last] - lvl) / (0.8 * atr_last))
                strength = 0.40 + 0.30 * proximity + 0.30 * reject
                matches.append(
                    _PatternMatch(
                        pattern_id="FAILED_DOUBLE_BOTTOM_RETEST",
                        category="LIQUIDITY_SWEEP_REJECTION",
                        direction=1,
                        raw_strength=strength,
                        description="Failed double-bottom retest of confirmed prior swing low with bullish rejection.",
                    )
                )
                break

        return matches

    def _detect_consolidation_expansion(self, ctx: dict[str, Any]) -> list[_PatternMatch]:
        """Detect causal NR4/NR7/BB compression coils and squeeze-to-expansion impulses."""
        matches: list[_PatternMatch] = []
        last: int = ctx["last"]
        o, c = ctx["o"], ctx["c"]
        rng, atr14, atr50 = ctx["rng"], ctx["atr14"], ctx["atr50"]
        bb_std, bb_upper, bb_lower, bb_width = ctx["bb_std"], ctx["bb_upper"], ctx["bb_lower"], ctx["bb_width"]
        body_ratio, clv = ctx["body_ratio"], ctx["clv"]
        struct_df = ctx["struct_df"]

        comp_10_40 = float(struct_df["struct_range_comp_10_40"].iloc[-1])
        comp_10_40_prev = float(struct_df["struct_range_comp_10_40"].iloc[-2])
        vol_ratio = float(atr14[last] / atr50[last])

        is_nr4 = bool(rng[last] <= float(np.min(rng[last - 3 : last])) + 1e-12)
        is_nr7 = bool(rng[last] <= float(np.min(rng[last - 6 : last])) + 1e-12)

        bb_win = bb_width[max(0, last - 59) : last + 1]
        finite_bb = bb_win[np.isfinite(bb_win)]
        bb_rank = 0.5
        if len(finite_bb) >= 6 and np.isfinite(bb_width[last]):
            bb_rank = float(np.mean(finite_bb <= bb_width[last] + 1e-12))

        # 1. Tight Consolidation Coil (Direction = 0)
        if (
            (is_nr7 and rng[last] <= 0.85 * atr14[last])
            or (is_nr4 and (bb_rank <= 0.30 or comp_10_40 <= 0.42 or vol_ratio <= 0.85))
            or (bb_rank <= 0.18 and comp_10_40 <= 0.42 and rng[last] <= 0.90 * atr14[last])
        ):
            nr_bonus = 0.25 if is_nr7 else (0.15 if is_nr4 else 0.0)
            bb_comp_term = max(0.0, 1.0 - bb_rank / 0.50)
            ch_comp_term = max(0.0, 1.0 - comp_10_40 / 0.65)
            strength = 0.35 + nr_bonus + 0.22 * bb_comp_term + 0.18 * ch_comp_term
            tags = [t for t, flag in (("NR7", is_nr7), ("NR4", is_nr4 and not is_nr7), ("BB-squeeze", bb_rank <= 0.25)) if flag]
            tag_desc = "/".join(tags) if tags else "range-compression"
            matches.append(
                _PatternMatch(
                    pattern_id="CONSOLIDATION_COIL",
                    category="CONSOLIDATION_EXPANSION",
                    direction=0,
                    raw_strength=strength,
                    description=f"Tight volatility compression coil ({tag_desc}); awaiting directional expansion.",
                )
            )

        # 2. Squeeze-to-Expansion Impulse
        prior_bb = bb_width[max(0, last - 45) : last]
        finite_prior_bb = prior_bb[np.isfinite(prior_bb)]
        had_squeeze = comp_10_40_prev <= 0.40
        if len(finite_prior_bb) >= 6:
            recent_min_bb = float(np.nanmin(bb_width[max(0, last - 5) : last]))
            p35_bb = float(np.percentile(finite_prior_bb, 35))
            med_bb = float(np.median(finite_prior_bb))
            if np.isfinite(recent_min_bb) and (recent_min_bb <= p35_bb + 1e-12 or recent_min_bb <= 0.78 * med_bb):
                had_squeeze = True

        bb_expanding = bool(
            np.isfinite(bb_width[last])
            and np.isfinite(bb_width[last - 1])
            and bb_width[last] > bb_width[last - 1] * 1.04
            and np.isfinite(bb_std[last])
            and bb_std[last] > 1e-12
        )
        atr_prev = float(atr14[last - 1])
        rng_expansion = float(rng[last] / max(atr_prev, 1e-12))

        if had_squeeze and bb_expanding and rng_expansion >= 1.15:
            exp_term = min(1.0, (rng_expansion - 1.0) / 1.5)
            if (
                c[last] > o[last]
                and c[last] >= bb_upper[last] - 0.15 * bb_std[last]
                and body_ratio[last] >= 0.48
                and clv[last] >= 0.20
            ):
                strength = 0.42 + 0.30 * exp_term + 0.28 * (0.5 * float(body_ratio[last]) + 0.5 * float(clv[last]))
                matches.append(
                    _PatternMatch(
                        pattern_id="BB_SQUEEZE_BREAK_UP",
                        category="CONSOLIDATION_EXPANSION",
                        direction=1,
                        raw_strength=strength,
                        description="Bollinger squeeze-to-expansion upward impulse breaking upper volatility band.",
                    )
                )
            elif (
                c[last] < o[last]
                and c[last] <= bb_lower[last] + 0.15 * bb_std[last]
                and body_ratio[last] >= 0.48
                and clv[last] <= -0.20
            ):
                strength = 0.42 + 0.30 * exp_term + 0.28 * (0.5 * float(body_ratio[last]) + 0.5 * float(-clv[last]))
                matches.append(
                    _PatternMatch(
                        pattern_id="BB_SQUEEZE_BREAK_DOWN",
                        category="CONSOLIDATION_EXPANSION",
                        direction=-1,
                        raw_strength=strength,
                        description="Bollinger squeeze-to-expansion downward impulse breaking lower volatility band.",
                    )
                )

        return matches

    def _detect_multi_candle(self, ctx: dict[str, Any]) -> list[_PatternMatch]:
        """Detect strictly causal 3-bar multi-candle structures ending at `last`."""
        matches: list[_PatternMatch] = []
        last: int = ctx["last"]
        o, h, l, c = ctx["o"], ctx["h"], ctx["l"], ctx["c"]
        rng, atr14 = ctx["rng"], ctx["atr14"]
        body, body_ratio = ctx["body"], ctx["body_ratio"]
        upper_wick_ratio, lower_wick_ratio = ctx["upper_wick_ratio"], ctx["lower_wick_ratio"]
        clv = ctx["clv"]

        atr_last = float(atr14[last])
        i0, i1, i2 = last - 2, last - 1, last

        # 1. Morning Star / Evening Star Structural Formations
        mid_b0 = 0.5 * (o[i0] + c[i0])
        if (
            c[i0] < o[i0]
            and body_ratio[i0] >= 0.45
            and rng[i0] >= 0.50 * atr_last
            and body[i1] <= 0.40 * body[i0]
            and body_ratio[i1] <= 0.42
            and max(o[i1], c[i1]) <= o[i0] - 0.30 * body[i0]
            and c[i2] > o[i2]
            and body_ratio[i2] >= 0.45
            and c[i2] >= mid_b0
        ):
            penetration = min(1.0, (c[i2] - c[i0]) / max(body[i0], 1e-12))
            strength = 0.42 + 0.30 * penetration + 0.28 * float(body_ratio[i2])
            matches.append(
                _PatternMatch(
                    pattern_id="MORNING_STAR_STRUCT",
                    category="MULTI_CANDLE",
                    direction=1,
                    raw_strength=strength,
                    description="3-bar Morning Star structural reversal closing above prior bear midpoint.",
                )
            )

        if (
            c[i0] > o[i0]
            and body_ratio[i0] >= 0.45
            and rng[i0] >= 0.50 * atr_last
            and body[i1] <= 0.40 * body[i0]
            and body_ratio[i1] <= 0.42
            and min(o[i1], c[i1]) >= o[i0] + 0.30 * body[i0]
            and c[i2] < o[i2]
            and body_ratio[i2] >= 0.45
            and c[i2] <= mid_b0
        ):
            penetration = min(1.0, (c[i0] - c[i2]) / max(body[i0], 1e-12))
            strength = 0.42 + 0.30 * penetration + 0.28 * float(body_ratio[i2])
            matches.append(
                _PatternMatch(
                    pattern_id="EVENING_STAR_STRUCT",
                    category="MULTI_CANDLE",
                    direction=-1,
                    raw_strength=strength,
                    description="3-bar Evening Star structural reversal closing below prior bull midpoint.",
                )
            )

        # 2. Three-Line Thrust Formations
        if (
            c[i0] > o[i0]
            and c[i1] > o[i1]
            and c[i2] > o[i2]
            and c[i2] > c[i1] > c[i0]
            and h[i2] >= h[i1] >= h[i0]
            and min(body_ratio[i0], body_ratio[i1], body_ratio[i2]) >= 0.48
            and max(upper_wick_ratio[i0], upper_wick_ratio[i1], upper_wick_ratio[i2]) <= 0.35
            and (c[i2] - o[i0]) >= 1.20 * atr_last
        ):
            thrust_atr = min(1.0, (c[i2] - o[i0]) / (3.0 * atr_last))
            avg_body = float((body_ratio[i0] + body_ratio[i1] + body_ratio[i2]) / 3.0)
            strength = 0.40 + 0.32 * thrust_atr + 0.28 * avg_body
            matches.append(
                _PatternMatch(
                    pattern_id="THREE_LINE_THRUST_BULL",
                    category="MULTI_CANDLE",
                    direction=1,
                    raw_strength=strength,
                    description="3-bar bullish thrust with consecutive strong closes and minimal upper wicks.",
                )
            )

        if (
            c[i0] < o[i0]
            and c[i1] < o[i1]
            and c[i2] < o[i2]
            and c[i2] < c[i1] < c[i0]
            and l[i2] <= l[i1] <= l[i0]
            and min(body_ratio[i0], body_ratio[i1], body_ratio[i2]) >= 0.48
            and max(lower_wick_ratio[i0], lower_wick_ratio[i1], lower_wick_ratio[i2]) <= 0.35
            and (o[i0] - c[i2]) >= 1.20 * atr_last
        ):
            thrust_atr = min(1.0, (o[i0] - c[i2]) / (3.0 * atr_last))
            avg_body = float((body_ratio[i0] + body_ratio[i1] + body_ratio[i2]) / 3.0)
            strength = 0.40 + 0.32 * thrust_atr + 0.28 * avg_body
            matches.append(
                _PatternMatch(
                    pattern_id="THREE_LINE_THRUST_BEAR",
                    category="MULTI_CANDLE",
                    direction=-1,
                    raw_strength=strength,
                    description="3-bar bearish thrust with consecutive strong closes and minimal lower wicks.",
                )
            )

        # 3. Inside-Bar Mother Breakout (i0 = mother, i1 = inside, i2 = breakout)
        is_inside = (
            h[i1] <= h[i0] + 1e-12
            and l[i1] >= l[i0] - 1e-12
            and rng[i1] < 0.85 * rng[i0]
            and rng[i0] >= 0.50 * atr_last
        )
        if is_inside:
            comp_depth = max(0.0, 1.0 - float(rng[i1] / max(rng[i0], 1e-12)))
            if c[i2] > h[i0] and c[i2] > o[i2] and clv[i2] >= 0.15:
                brk_margin = min(1.0, (c[i2] - h[i0]) / (0.8 * atr_last))
                strength = 0.40 + 0.30 * comp_depth + 0.30 * (0.5 * brk_margin + 0.5 * float(clv[i2]))
                matches.append(
                    _PatternMatch(
                        pattern_id="INSIDE_BAR_BREAK_BULL",
                        category="MULTI_CANDLE",
                        direction=1,
                        raw_strength=strength,
                        description="3-bar bullish inside-bar breakout closing cleanly above mother bar high.",
                    )
                )
            elif c[i2] < l[i0] and c[i2] < o[i2] and clv[i2] <= -0.15:
                brk_margin = min(1.0, (l[i0] - c[i2]) / (0.8 * atr_last))
                strength = 0.40 + 0.30 * comp_depth + 0.30 * (0.5 * brk_margin + 0.5 * float(-clv[i2]))
                matches.append(
                    _PatternMatch(
                        pattern_id="INSIDE_BAR_BREAK_BEAR",
                        category="MULTI_CANDLE",
                        direction=-1,
                        raw_strength=strength,
                        description="3-bar bearish inside-bar breakdown closing cleanly below mother bar low.",
                    )
                )

        return matches

    def _aggregate_signals(
        self,
        *,
        signals: list[QuotexPatternSignal],
        instrument: str,
        timeframe: str,
        otc_str: str,
        regime: str,
        provenance_tier: str,
        bar_timestamp_utc: str,
        bar_count: int,
    ) -> dict[str, Any]:
        sorted_signals = sorted(
            signals,
            key=lambda s: (-s.weighted_score, -s.raw_strength, -abs(s.direction), s.pattern_id),
        )

        cat_raw: dict[str, float] = self._empty_category_scores()
        for sig in sorted_signals:
            score_key = CATEGORY_TO_SCORE_KEY.get(sig.category)
            if score_key is not None and sig.direction != 0:
                cat_raw[score_key] += float(sig.direction) * float(sig.weighted_score)

        category_scores = {
            k: round(float(np.clip(v, -1.0, 1.0)), 4)
            for k, v in cat_raw.items()
        }

        bull_mass = sum(s.weighted_score for s in sorted_signals if s.direction > 0)
        bear_mass = sum(s.weighted_score for s in sorted_signals if s.direction < 0)
        dir_total = bull_mass + bear_mass

        if dir_total > 1e-9:
            pattern_conflict = float(np.clip((2.0 * min(bull_mass, bear_mass)) / dir_total, 0.0, 1.0))
        else:
            pattern_conflict = 0.0

        net_raw = bull_mass - bear_mass
        net_pattern_bias = float(
            np.clip(math.tanh(net_raw * 0.85 * (1.0 - 0.35 * pattern_conflict)), -1.0, 1.0)
        )

        if dir_total > 1e-9:
            net_dir_strength = abs(net_raw)
            alignment = 1.0 - pattern_conflict
            max_dir_weighted = max((s.weighted_score for s in sorted_signals if s.direction != 0), default=0.0)
            raw_conf = (
                (1.0 - math.exp(-0.90 * net_dir_strength))
                * (0.55 + 0.45 * alignment)
                * (0.50 + 0.50 * max_dir_weighted)
            )
            pattern_confidence = float(np.clip(raw_conf, 0.0, 1.0))
        else:
            pattern_confidence = 0.0

        dominant_pattern_ids = [s.pattern_id for s in sorted_signals[:3]]

        return {
            "sufficient_data": True,
            "bar_count": bar_count,
            "instrument": instrument,
            "timeframe": timeframe,
            "otc_classification": otc_str,
            "regime": regime,
            "provenance_tier": provenance_tier,
            "bar_timestamp_utc": bar_timestamp_utc,
            "active_patterns": [s.to_dict() for s in sorted_signals],
            "category_scores": category_scores,
            "net_pattern_bias": round(net_pattern_bias, 4),
            "pattern_confidence": round(pattern_confidence, 4),
            "pattern_conflict": round(pattern_conflict, 4),
            "dominant_pattern_ids": dominant_pattern_ids,
        }
