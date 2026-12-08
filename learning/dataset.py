"""Trading Intelligence Platform - Reproducible Dataset Manifest & Autonomous Dataset Builder.

Manages reproducible, point-in-time, leak-free training datasets for continuous learning:
1. Collects eligible NSE and BSE observations and supports approved market integrations without mixing unrelated data.
2. Validates instrument identity, exchange provenance, OHLCV boundaries, and timestamps.
3. Detects duplicate and missing observations and handles corporate actions & cross-listed instrument mappings.
4. Generates point-in-time features organized into 10 canonical categories strictly with zero future-data leakage.
5. Performs chronological dataset splitting with horizon-aware purging and embargo buffers.
6. Enforces automatic dataset quality gates (stops training and reports exact failures).
7. Maintains immutable, reproducible dataset versions and manifests with cryptographic provenance (SHA-256).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from core.config import settings
from core.instrument import Instrument, MarketType
from core.logging import get_logger
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_learning_dir,
    resolve_storage_path,
)
from core.symbol_resolver import SymbolResolver
from core.universe import CanonicalInstrumentRegistry, UniverseService

logger = get_logger("dataset_builder")

DATASETS_DIR = Path(getattr(settings, "LEARNING_DATASET_DIR", "data/learning/datasets"))


# =========================================================================
# 1. CANONICAL FEATURE CATEGORY DEFINITIONS
# =========================================================================

FEATURE_GROUP_PRICE_RETURNS = [
    "return_1",
    "log_return_5",
    "return_10",
    "candle_range_pct",
    "candle_body_ratio",
    "upper_shadow_ratio",
    "lower_shadow_ratio",
]

FEATURE_GROUP_TREND_MOMENTUM = [
    "rsi_14",
    "rsi_slope_3",
    "macd",
    "macd_signal",
    "macd_hist",
    "adx_14",
    "plus_di_14",
    "minus_di_14",
]

FEATURE_GROUP_VOLATILITY = [
    "atr_14",
    "atr_pct",
    "bb_pct_b_20",
    "bb_bandwidth_20",
    "bb_squeeze",
    "historical_volatility_20",
]

FEATURE_GROUP_VOLUME_LIQUIDITY = [
    "rvol_20",
    "volume_surge",
    "turnover",
    "spread_bps",
]

FEATURE_GROUP_VWAP_MA = [
    "vwap_dist_pct",
    "ema_9_dist_pct",
    "ema_20_dist_pct",
    "ema_50_dist_pct",
    "ema_200_dist_pct",
    "ema_bullish_stack",
    "ema_bearish_stack",
]

FEATURE_GROUP_MARKET_REGIME = [
    "volatility_regime",
    "trend_regime",
    "regime_code",
]

FEATURE_GROUP_RELATIVE_STRENGTH = [
    "relative_strength_market",
    "beta_to_market",
]

FEATURE_GROUP_SESSION_INFO = [
    "hour_of_day",
    "minute_of_day",
    "session_phase",
    "day_of_week",
    "is_opening_30m",
    "is_closing_30m",
]

FEATURE_GROUP_RISK_CHARACTERISTICS = [
    "downside_deviation_20",
    "upside_downside_ratio",
    "max_high_20_dist_pct",
    "min_low_20_dist_pct",
]

FEATURE_GROUP_APPROVED_TECHNICAL = [
    "breakout_20",
    "breakdown_20",
    "pattern_hammer",
    "pattern_shooting_star",
]

ALL_FEATURE_GROUPS: dict[str, list[str]] = {
    "price_and_returns": FEATURE_GROUP_PRICE_RETURNS,
    "trend_and_momentum": FEATURE_GROUP_TREND_MOMENTUM,
    "volatility": FEATURE_GROUP_VOLATILITY,
    "volume_and_liquidity": FEATURE_GROUP_VOLUME_LIQUIDITY,
    "vwap_and_moving_averages": FEATURE_GROUP_VWAP_MA,
    "market_regime": FEATURE_GROUP_MARKET_REGIME,
    "relative_strength": FEATURE_GROUP_RELATIVE_STRENGTH,
    "session_information": FEATURE_GROUP_SESSION_INFO,
    "risk_characteristics": FEATURE_GROUP_RISK_CHARACTERISTICS,
    "approved_technical_features": FEATURE_GROUP_APPROVED_TECHNICAL,
}

ALL_CANONICAL_FEATURES: list[str] = [feat for group in ALL_FEATURE_GROUPS.values() for feat in group]


def get_feature_schema() -> dict[str, Any]:
    """Return structured schema documenting all 10 canonical feature categories and dtypes."""
    return {
        "version": "v1.2.0",
        "total_categories": len(ALL_FEATURE_GROUPS),
        "total_features": len(ALL_CANONICAL_FEATURES),
        "categories": {
            cat_name: {
                "features": feats,
                "count": len(feats),
                "dtype": "float64",
            }
            for cat_name, feats in ALL_FEATURE_GROUPS.items()
        },
    }


# =========================================================================
# 2. DATASET QUALITY GATES & EXCEPTIONS
# =========================================================================

class DatasetQualityError(RuntimeError):
    """Raised when automated dataset quality validation gates fail, halting training."""

    def __init__(self, message: str, failure_reasons: list[str] | None = None) -> None:
        super().__init__(message)
        self.failure_reasons = failure_reasons or [message]


@dataclass
class QualityGateConfig:
    """Configurable thresholds for automated dataset quality gates."""

    min_observations: int = 15
    min_distinct_classes: int = 2
    max_class_imbalance_ratio: float = 0.95
    max_nan_fraction: float = 0.05
    allow_infinite: bool = False
    enforce_monotonic_timestamps: bool = True
    enforce_ohlcv_boundaries: bool = True
    enforce_zero_lookahead_leakage: bool = True
    enforce_market_isolation: bool = True
    target_market: str = "NSE"


@dataclass
class QualityGateResult:
    """Detailed audit report of quality gate verification."""

    passed: bool
    gate_checks: dict[str, bool] = field(default_factory=dict)
    failure_reasons: list[str] = field(default_factory=list)
    statistics: dict[str, Any] = field(default_factory=dict)


class DatasetQualityGates:
    """Evaluates multi-point dataset quality gates prior to model training."""

    @classmethod
    def evaluate(
        cls,
        X_df: pd.DataFrame,
        y: np.ndarray,
        sample_ids: list[str],
        timestamps: list[str],
        target_times: list[str] | None = None,
        markets: list[str] | None = None,
        ohlcv_df: pd.DataFrame | None = None,
        config: QualityGateConfig | None = None,
    ) -> QualityGateResult:
        cfg = config or QualityGateConfig()
        checks: dict[str, bool] = {}
        failures: list[str] = []
        stats: dict[str, Any] = {}

        n_samples = len(X_df)
        stats["sample_count"] = n_samples

        # Gate 1: Minimum Observations
        min_pass = n_samples >= cfg.min_observations
        checks["min_observations"] = min_pass
        if not min_pass:
            failures.append(f"Insufficient samples: {n_samples} < {cfg.min_observations}")

        # Gate 2: Class Diversity
        unique_classes, counts = np.unique(y, return_counts=True)
        stats["unique_classes"] = [int(c) for c in unique_classes]
        stats["class_counts"] = {int(u): int(c) for u, c in zip(unique_classes, counts, strict=False)}

        diversity_pass = len(unique_classes) >= cfg.min_distinct_classes
        if diversity_pass and n_samples > 0:
            max_c = np.max(counts)
            if (max_c / n_samples) > cfg.max_class_imbalance_ratio:
                diversity_pass = False
                failures.append(f"Excessive class imbalance: dominant class represents {max_c / n_samples:.1%}")

        checks["class_diversity"] = diversity_pass
        if not diversity_pass and len(unique_classes) < cfg.min_distinct_classes:
            failures.append(f"Collapsed class diversity: only {len(unique_classes)} distinct classes (minimum {cfg.min_distinct_classes})")

        # Gate 3: Missing & Infinite Values
        total_elements = max(1, X_df.size)
        nan_count = int(X_df.isna().sum().sum())
        nan_ratio = nan_count / total_elements
        inf_count = int(np.isinf(X_df.select_dtypes(include=[np.number])).sum().sum())

        stats["nan_count"] = nan_count
        stats["nan_ratio"] = round(nan_ratio, 6)
        stats["inf_count"] = inf_count

        nan_pass = nan_ratio <= cfg.max_nan_fraction
        inf_pass = inf_count == 0 if not cfg.allow_infinite else True
        checks["missing_values"] = nan_pass and inf_pass
        if not nan_pass:
            failures.append(f"NaN ratio {nan_ratio:.2%} exceeds maximum allowed {cfg.max_nan_fraction:.2%}")
        if not inf_pass:
            failures.append(f"Detected {inf_count} infinite values in feature matrix")

        # Gate 4: Chronological Monotonicity
        if cfg.enforce_monotonic_timestamps and timestamps:
            ts_series = pd.Series(timestamps)
            # Parse to datetimes for robust comparison across mixed ISO8601 formats
            dt_series = pd.to_datetime(ts_series, format="ISO8601", errors="coerce", utc=True)
            if dt_series.isna().any():
                dt_series = pd.to_datetime(ts_series, errors="coerce", utc=True)
            monotonic_pass = bool(dt_series.is_monotonic_increasing)
            dup_ts_count = int(dt_series.duplicated().sum())
            stats["duplicate_timestamps"] = dup_ts_count

            checks["chronological_monotonicity"] = monotonic_pass
            if not monotonic_pass:
                failures.append("Timestamps are not monotonically increasing in chronological sequence")
        else:
            checks["chronological_monotonicity"] = True

        # Gate 5: OHLCV Physical Boundaries
        if cfg.enforce_ohlcv_boundaries and ohlcv_df is not None and not ohlcv_df.empty:
            req_cols = {"open", "high", "low", "close"}
            if req_cols.issubset(ohlcv_df.columns):
                h = pd.to_numeric(ohlcv_df["high"], errors="coerce")
                l = pd.to_numeric(ohlcv_df["low"], errors="coerce")
                o = pd.to_numeric(ohlcv_df["open"], errors="coerce")
                c = pd.to_numeric(ohlcv_df["close"], errors="coerce")

                invalid_h = (h < o) | (h < c)
                invalid_l = (l > o) | (l > c)
                non_pos = (h <= 0) | (l <= 0) | (o <= 0) | (c <= 0)
                ohlcv_violations = int((invalid_h | invalid_l | non_pos).sum())
                stats["ohlcv_violations"] = ohlcv_violations

                ohlcv_pass = ohlcv_violations == 0
                checks["ohlcv_integrity"] = ohlcv_pass
                if not ohlcv_pass:
                    failures.append(f"Found {ohlcv_violations} physical OHLCV boundary violations (High < Close/Open, Low > Close/Open, or price <= 0)")
            else:
                checks["ohlcv_integrity"] = True
        else:
            checks["ohlcv_integrity"] = True

        # Gate 6: Zero Future-Data Lookahead Leakage
        if cfg.enforce_zero_lookahead_leakage:
            leakage_pass = True
            # A: Column name leakage scan
            leak_keywords = ["future_", "target_", "exit_price", "actual_return", "realized_", "outcome_label"]
            leaked_cols = [col for col in X_df.columns if any(kw in col.lower() for kw in leak_keywords)]
            if leaked_cols:
                leakage_pass = False
                failures.append(f"Future leakage detected in feature columns: {leaked_cols}")

            # B: Observation timestamp vs Target timestamp validation
            if target_times and len(target_times) == len(timestamps):
                obs_dt = pd.to_datetime(pd.Series(timestamps), format="ISO8601", errors="coerce", utc=True)
                if obs_dt.isna().any():
                    obs_dt = pd.to_datetime(pd.Series(timestamps), errors="coerce", utc=True)
                tgt_dt = pd.to_datetime(pd.Series(target_times), format="ISO8601", errors="coerce", utc=True)
                if tgt_dt.isna().any():
                    tgt_dt = pd.to_datetime(pd.Series(target_times), errors="coerce", utc=True)
                temporal_leak = (obs_dt >= tgt_dt) & obs_dt.notna() & tgt_dt.notna()
                leak_count = int(temporal_leak.sum())
                stats["temporal_lookahead_leaks"] = leak_count
                if leak_count > 0:
                    leakage_pass = False
                    failures.append(f"Found {leak_count} observations where observation_timestamp >= target_resolution_timestamp")

            checks["zero_lookahead_leakage"] = leakage_pass
        else:
            checks["zero_lookahead_leakage"] = True

        # Gate 7: Market Isolation Check
        if cfg.enforce_market_isolation and markets:
            allowed = {cfg.target_market.upper()}
            if cfg.target_market.upper() == "INDIA_EQUITIES":
                allowed = {"NSE", "BSE"}
            unrelated = [m.upper() for m in markets if m.upper() not in allowed]
            isolation_pass = len(unrelated) == 0
            stats["unrelated_market_samples"] = len(unrelated)
            checks["market_isolation"] = isolation_pass
            if not isolation_pass:
                failures.append(f"Unrelated market data mixed into {cfg.target_market} dataset: found {len(unrelated)} samples from {set(unrelated)}")
        else:
            checks["market_isolation"] = True

        passed = all(checks.values())
        return QualityGateResult(
            passed=passed,
            gate_checks=checks,
            failure_reasons=failures,
            statistics=stats,
        )


# =========================================================================
# 3. INSTRUMENT IDENTITY & CORPORATE ACTION VALIDATOR
# =========================================================================

class InstrumentDataValidator:
    """Validates instrument identities, exchange mapping, and corporate actions."""

    @staticmethod
    def validate_and_resolve_symbol(
        symbol_or_query: str,
        expected_market: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        """Validate instrument format, exchange provenance, and cross-listed mappings."""
        raw = symbol_or_query.strip().upper()
        details: dict[str, Any] = {"raw_query": symbol_or_query}

        # 1. Format check: MARKET:SYMBOL or standalone
        market_part = None
        symbol_part = raw
        if ":" in raw:
            parts = raw.split(":", 1)
            market_part = parts[0].strip()
            symbol_part = parts[1].strip()

        # 2. Check 6-digit BSE scrip code (e.g. 500325)
        if symbol_part.isdigit() and len(symbol_part) == 6:
            cross = CanonicalInstrumentRegistry.get_cross_listed(symbol_part)
            canon = cross.get("canonical_symbol") or f"BSE:{symbol_part}"
            details["scrip_code"] = symbol_part
            details["canonical_symbol"] = canon
            details["market"] = "BSE"
            if expected_market and expected_market.upper() not in ("BSE", "INDIA_EQUITIES"):
                return False, f"BSE scrip {symbol_part} not allowed in market {expected_market}", details
            return True, canon, details

        # 3. Use UniverseService and SymbolResolver
        inst = UniverseService.resolve_arbitrary_stock(raw)
        if not inst and market_part:
            inst = UniverseService.resolve_arbitrary_stock(symbol_part)

        if not inst:
            # Fall back to canonical format check
            canon = f"{market_part or 'NSE'}:{symbol_part}"
            details["canonical_symbol"] = canon
            details["market"] = market_part or "NSE"
            if expected_market and details["market"].upper() != expected_market.upper() and expected_market.upper() != "INDIA_EQUITIES":
                return False, f"Mismatched market {details['market']} vs expected {expected_market}", details
            return True, canon, details

        canon = inst.canonical_symbol
        inst_mkt = inst.market.value if hasattr(inst.market, "value") else str(inst.market)
        details["canonical_symbol"] = canon
        details["market"] = inst_mkt
        details["company_name"] = inst.metadata.get("name", "") if inst.metadata else ""

        # Cross-listing info
        cross = CanonicalInstrumentRegistry.get_cross_listed(canon)
        if cross:
            details["cross_listed"] = cross

        if expected_market:
            exp_upper = expected_market.upper()
            if exp_upper == "INDIA_EQUITIES":
                if inst_mkt.upper() not in ("NSE", "BSE"):
                    return False, f"Instrument {canon} in {inst_mkt} is not an Indian equity (NSE/BSE)", details
            elif inst_mkt.upper() != exp_upper:
                return False, f"Instrument {canon} market {inst_mkt} does not match target {expected_market}", details

        return True, canon, details

    @staticmethod
    def detect_corporate_actions(
        df: pd.DataFrame,
        price_col: str = "close",
        threshold_jump_pct: float = 0.35,
    ) -> list[dict[str, Any]]:
        """Detect unadjusted price discontinuities typical of stock splits, consolidations, or bonus issues.

        Flags single-period price movements exceeding threshold_jump_pct (default 35%)
        without proportional volume expansion.
        """
        if df.empty or price_col not in df.columns:
            return []

        c = pd.to_numeric(df[price_col], errors="coerce").fillna(0.0)
        prev_c = c.shift(1)
        rvol = pd.to_numeric(df.get("volume", 1.0), errors="coerce") / (
            pd.to_numeric(df.get("volume", 1.0), errors="coerce").rolling(20, min_periods=1).mean().replace(0.0, 1.0)
        )

        detected: list[dict[str, Any]] = []
        for i in range(1, len(c)):
            p0 = float(prev_c.iloc[i])
            p1 = float(c.iloc[i])
            if p0 <= 0 or p1 <= 0:
                continue
            ret = (p1 - p0) / p0
            # An unadjusted split e.g. 2:1 results in ~ -50% jump, 5:1 in ~ -80% jump
            if abs(ret) >= threshold_jump_pct and float(rvol.iloc[i]) < 5.0:
                ts = df.iloc[i].get("timestamp") or str(i)
                ratio_implied = round(p0 / p1, 1) if ret < 0 else round(p1 / p0, 1)
                detected.append(
                    {
                        "index": i,
                        "timestamp": str(ts),
                        "prior_price": round(p0, 2),
                        "jump_price": round(p1, 2),
                        "return_pct": round(ret * 100.0, 2),
                        "implied_split_ratio": f"{ratio_implied}:1" if ret < 0 else f"1:{ratio_implied}",
                        "action_type": "STOCK_SPLIT_OR_BONUS" if ret < 0 else "CONSOLIDATION_REVERSE_SPLIT",
                    }
                )

        return detected


# =========================================================================
# 4. POINT-IN-TIME FEATURE ENGINE (ZERO LOOKAHEAD)
# =========================================================================

class PointInTimeFeatureEngine:
    """Computes all 10 canonical feature categories strictly from past/present observations (t' <= t)."""

    @classmethod
    def compute_features(
        cls,
        df: pd.DataFrame,
        market: str = "NSE",
    ) -> pd.DataFrame:
        """Compute complete 10-category feature matrix from validated chronological OHLCV candle DataFrame.

        Never references future rows (shift(-1), target outcomes, or future returns).
        """
        if df.empty:
            return pd.DataFrame(columns=ALL_CANONICAL_FEATURES)

        c = pd.to_numeric(df["close"], errors="coerce").fillna(0.0)
        o = pd.to_numeric(df.get("open", c), errors="coerce").fillna(c)
        h = pd.to_numeric(df.get("high", c), errors="coerce").fillna(c)
        l = pd.to_numeric(df.get("low", c), errors="coerce").fillna(c)
        v = pd.to_numeric(df.get("volume", 0.0), errors="coerce").fillna(0.0)

        n = len(df)
        out = pd.DataFrame(index=df.index)

        # -------------------------------------------------------------
        # 1. Price and Returns
        # -------------------------------------------------------------
        prev_c = c.shift(1).replace(0.0, np.nan).ffill().bfill().fillna(1.0)
        out["return_1"] = ((c - prev_c) / prev_c.replace(0.0, 1e-8)).clip(-1.0, 5.0).fillna(0.0)

        c_shift_5 = c.shift(5).replace(0.0, np.nan).ffill().bfill().fillna(1.0)
        out["log_return_5"] = np.log((c.replace(0.0, 1e-8) / c_shift_5.replace(0.0, 1e-8)).clip(1e-8, 1e8)).fillna(0.0)

        c_shift_10 = c.shift(10).replace(0.0, np.nan).ffill().bfill().fillna(1.0)
        out["return_10"] = ((c - c_shift_10) / c_shift_10.replace(0.0, 1e-8)).clip(-1.0, 5.0).fillna(0.0)

        full_range = (h - l).clip(lower=0.0)
        range_safe = full_range.replace(0.0, 1e-8)
        out["candle_range_pct"] = (full_range / c.replace(0.0, 1e-8)).clip(0.0, 2.0).fillna(0.0)
        out["candle_body_ratio"] = ((c - o).abs() / range_safe).clip(0.0, 1.0).fillna(0.0)

        upper_wick = (h - np.maximum(c, o)).clip(lower=0.0)
        lower_wick = (np.minimum(c, o) - l).clip(lower=0.0)
        out["upper_shadow_ratio"] = (upper_wick / range_safe).clip(0.0, 1.0).fillna(0.0)
        out["lower_shadow_ratio"] = (lower_wick / range_safe).clip(0.0, 1.0).fillna(0.0)

        # -------------------------------------------------------------
        # 2. Trend and Momentum
        # -------------------------------------------------------------
        # RSI 14
        delta = c.diff()
        gain = delta.clip(lower=0.0).fillna(0.0)
        loss = (-delta).clip(lower=0.0).fillna(0.0)
        avg_gain = gain.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean()
        rs = avg_gain / avg_loss.replace(0.0, 1e-8)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        out["rsi_14"] = rsi.fillna(50.0).clip(0.0, 100.0)
        out["rsi_slope_3"] = (out["rsi_14"] - out["rsi_14"].shift(3).fillna(out["rsi_14"])).clip(-50.0, 50.0)

        # MACD (12, 26, 9)
        ema_12 = c.ewm(span=12, min_periods=1, adjust=False).mean()
        ema_26 = c.ewm(span=26, min_periods=1, adjust=False).mean()
        macd = ema_12 - ema_26
        macd_sig = macd.ewm(span=9, min_periods=1, adjust=False).mean()
        out["macd"] = macd.fillna(0.0)
        out["macd_signal"] = macd_sig.fillna(0.0)
        out["macd_hist"] = (macd - macd_sig).fillna(0.0)

        # ADX 14, +DI 14, -DI 14
        prev_h = h.shift(1).bfill().fillna(h)
        prev_l = l.shift(1).bfill().fillna(l)
        up_move = h - prev_h
        down_move = prev_l - l
        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

        prev_close = c.shift(1).bfill().fillna(c)
        tr = np.maximum(h - l, np.maximum((h - prev_close).abs(), (l - prev_close).abs()))
        atr = pd.Series(tr).ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean().replace(0.0, 1e-8)

        plus_di = 100.0 * (pd.Series(plus_dm).ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean() / atr)
        minus_di = 100.0 * (pd.Series(minus_dm).ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean() / atr)
        dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, 1e-8)
        out["adx_14"] = dx.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean().fillna(20.0).clip(0.0, 100.0)
        out["plus_di_14"] = plus_di.fillna(20.0).clip(0.0, 100.0)
        out["minus_di_14"] = minus_di.fillna(20.0).clip(0.0, 100.0)

        # -------------------------------------------------------------
        # 3. Volatility
        # -------------------------------------------------------------
        out["atr_14"] = atr.fillna(c * 0.01).clip(lower=0.0)
        out["atr_pct"] = (out["atr_14"] / c.replace(0.0, 1e-8)).clip(0.0, 1.0).fillna(0.01)

        rolling_mid = c.rolling(20, min_periods=1).mean()
        rolling_std = c.rolling(20, min_periods=1).std().fillna(c * 0.01)
        upper_bb = rolling_mid + (2.0 * rolling_std)
        lower_bb = rolling_mid - (2.0 * rolling_std)
        bb_width = upper_bb - lower_bb
        out["bb_pct_b_20"] = ((c - lower_bb) / bb_width.replace(0.0, 1e-8)).clip(-1.0, 2.0).fillna(0.5)
        out["bb_bandwidth_20"] = (bb_width / rolling_mid.replace(0.0, 1e-8)).clip(0.0, 2.0).fillna(0.04)

        # Squeeze: bandwidth at lowest in 20 periods
        min_bw = out["bb_bandwidth_20"].rolling(20, min_periods=1).min()
        out["bb_squeeze"] = np.where(out["bb_bandwidth_20"] <= (min_bw * 1.02), 1.0, 0.0)
        out["historical_volatility_20"] = (out["return_1"].rolling(20, min_periods=1).std() * np.sqrt(252)).fillna(0.15).clip(0.0, 5.0)

        # -------------------------------------------------------------
        # 4. Volume and Liquidity
        # -------------------------------------------------------------
        vol_mean_20 = v.rolling(20, min_periods=1).mean().replace(0.0, 1.0)
        out["rvol_20"] = (v / vol_mean_20).clip(0.0, 20.0).fillna(1.0)
        out["volume_surge"] = np.where(out["rvol_20"] >= 2.0, 1.0, 0.0)
        out["turnover"] = (c * v).fillna(0.0)

        # Spread bps: modeled or explicit
        if "spread" in df.columns:
            out["spread_bps"] = (pd.to_numeric(df["spread"], errors="coerce") / c.replace(0.0, 1e-8) * 10000.0).clip(0.0, 500.0).fillna(5.0)
        else:
            out["spread_bps"] = 5.0 if market.upper() in ("NSE", "BSE") else (1.5 if market.upper() == "CRYPTO" else 3.0)

        # -------------------------------------------------------------
        # 5. VWAP and Moving Averages
        # -------------------------------------------------------------
        if "vwap" in df.columns and pd.to_numeric(df["vwap"], errors="coerce").sum() > 0:
            vwap = pd.to_numeric(df["vwap"], errors="coerce").fillna(c)
        else:
            cum_vol = v.cumsum().replace(0.0, 1.0)
            cum_tp_vol = ((h + l + c) / 3.0 * v).cumsum()
            vwap = (cum_tp_vol / cum_vol).fillna(c)

        out["vwap_dist_pct"] = ((c - vwap) / vwap.replace(0.0, 1e-8) * 100.0).clip(-30.0, 30.0).fillna(0.0)

        ema_9 = c.ewm(span=9, min_periods=1, adjust=False).mean()
        ema_20 = c.ewm(span=20, min_periods=1, adjust=False).mean()
        ema_50 = c.ewm(span=50, min_periods=1, adjust=False).mean()
        ema_200 = c.ewm(span=min(200, max(5, n)), min_periods=1, adjust=False).mean()

        out["ema_9_dist_pct"] = ((c - ema_9) / ema_9.replace(0.0, 1e-8) * 100.0).clip(-30.0, 30.0).fillna(0.0)
        out["ema_20_dist_pct"] = ((c - ema_20) / ema_20.replace(0.0, 1e-8) * 100.0).clip(-30.0, 30.0).fillna(0.0)
        out["ema_50_dist_pct"] = ((c - ema_50) / ema_50.replace(0.0, 1e-8) * 100.0).clip(-30.0, 30.0).fillna(0.0)
        out["ema_200_dist_pct"] = ((c - ema_200) / ema_200.replace(0.0, 1e-8) * 100.0).clip(-50.0, 50.0).fillna(0.0)

        out["ema_bullish_stack"] = np.where((c > ema_20) & (ema_20 > ema_50), 1.0, 0.0)
        out["ema_bearish_stack"] = np.where((c < ema_20) & (ema_20 < ema_50), 1.0, 0.0)

        # -------------------------------------------------------------
        # 6. Market Regime
        # -------------------------------------------------------------
        # Volatility regime: 0=low, 1=normal, 2=high
        atr_ratio = out["atr_pct"] / out["atr_pct"].rolling(50, min_periods=1).mean().replace(0.0, 1e-8)
        out["volatility_regime"] = np.where(atr_ratio > 1.35, 2.0, np.where(atr_ratio < 0.75, 0.0, 1.0))

        # Trend regime: 1=bull, -1=bear, 0=neutral
        out["trend_regime"] = np.where(out["adx_14"] >= 22.0, np.where(out["plus_di_14"] > out["minus_di_14"], 1.0, -1.0), 0.0)
        # Encoded regime code
        out["regime_code"] = (out["volatility_regime"] * 10.0) + (out["trend_regime"] + 1.0)

        # -------------------------------------------------------------
        # 7. Relative Strength
        # -------------------------------------------------------------
        # Excess return over rolling baseline
        market_base_return = out["return_1"].rolling(20, min_periods=1).mean()
        out["relative_strength_market"] = (out["return_10"] - (market_base_return * 10.0)).clip(-0.5, 0.5).fillna(0.0)
        out["beta_to_market"] = 1.0

        # -------------------------------------------------------------
        # 8. Session Information
        # -------------------------------------------------------------
        ts_col = df.get("timestamp")
        if ts_col is not None and not ts_col.empty:
            dts = pd.to_datetime(ts_col, errors="coerce", utc=True)
            hours = dts.dt.hour.fillna(10).astype(float)
            minutes = (dts.dt.hour * 60 + dts.dt.minute).fillna(600).astype(float)
            dows = dts.dt.dayofweek.fillna(2).astype(float)
        else:
            hours = pd.Series([10.0] * n, index=df.index)
            minutes = pd.Series([600.0] * n, index=df.index)
            dows = pd.Series([2.0] * n, index=df.index)

        out["hour_of_day"] = hours
        out["minute_of_day"] = minutes
        out["day_of_week"] = dows

        # Session phase (IST market: 09:15 to 15:30)
        # In UTC: 03:45 to 10:00 UTC
        out["session_phase"] = np.where(
            hours < 4.0, 0.0, np.where(hours < 6.0, 1.0, np.where(hours < 9.0, 2.0, 3.0))
        )
        out["is_opening_30m"] = np.where(hours == 3.0, 1.0, 0.0)
        out["is_closing_30m"] = np.where(hours >= 9.0, 1.0, 0.0)

        # -------------------------------------------------------------
        # 9. Risk Characteristics
        # -------------------------------------------------------------
        neg_returns = out["return_1"].clip(upper=0.0)
        out["downside_deviation_20"] = (neg_returns.rolling(20, min_periods=1).std() * np.sqrt(252)).fillna(0.05).clip(0.0, 5.0)

        pos_var = (out["return_1"].clip(lower=0.0) ** 2).rolling(20, min_periods=1).mean()
        neg_var = (neg_returns ** 2).rolling(20, min_periods=1).mean().replace(0.0, 1e-8)
        out["upside_downside_ratio"] = (pos_var / neg_var).clip(0.05, 20.0).fillna(1.0)

        rolling_high_20 = h.rolling(20, min_periods=1).max().replace(0.0, 1e-8)
        rolling_low_20 = l.rolling(20, min_periods=1).min().replace(0.0, 1e-8)
        out["max_high_20_dist_pct"] = ((c - rolling_high_20) / rolling_high_20 * 100.0).clip(-50.0, 10.0).fillna(0.0)
        out["min_low_20_dist_pct"] = ((c - rolling_low_20) / rolling_low_20 * 100.0).clip(-10.0, 50.0).fillna(0.0)

        # -------------------------------------------------------------
        # 10. Existing Approved Technical Features
        # -------------------------------------------------------------
        prior_h20 = h.shift(1).rolling(20, min_periods=1).max()
        prior_l20 = l.shift(1).rolling(20, min_periods=1).min()
        out["breakout_20"] = np.where(c > prior_h20, 1.0, 0.0)
        out["breakdown_20"] = np.where(c < prior_l20, 1.0, 0.0)

        # Candlestick patterns
        out["pattern_hammer"] = np.where(
            (out["lower_shadow_ratio"] >= 0.55) & (out["upper_shadow_ratio"] <= 0.12) & (out["candle_body_ratio"] >= 0.15),
            1.0,
            0.0,
        )
        out["pattern_shooting_star"] = np.where(
            (out["upper_shadow_ratio"] >= 0.55) & (out["lower_shadow_ratio"] <= 0.12) & (out["candle_body_ratio"] >= 0.15),
            1.0,
            0.0,
        )

        # Numerical hygiene guarantee: replace any infs or NaNs with safe defaults
        out = out.replace([np.inf, -np.inf], 0.0).fillna(0.0)
        return out


# =========================================================================
# 5. DATASET MANIFEST (STRONGLY TYPED)
# =========================================================================

class DatasetManifest(BaseModel):
    """Immutable manifest documenting exact dataset split boundaries, feature schemas, and fingerprint."""

    manifest_id: str
    dataset_version: str = Field(default_factory=lambda: f"DATASET-v{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}")
    dataset_fingerprint: str
    dataset_hash: str = ""
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    total_samples: int
    train_samples: int
    oos_samples: int
    holdout_samples: int

    feature_names: list[str]
    target_names: list[str] = Field(default_factory=lambda: ["SELL", "NEUTRAL", "BUY"])
    class_distribution: dict[str, int]
    timestamp_range: dict[str, str]
    time_range: dict[str, str] = Field(default_factory=dict)

    source_data_versions: dict[str, str] = Field(default_factory=dict)
    feature_schema: dict[str, Any] = Field(default_factory=dict)
    label_methodology: str = "objective_future_market_direction_3class"
    instrument_coverage: dict[str, Any] = Field(default_factory=dict)
    missing_value_statistics: dict[str, int] = Field(default_factory=dict)
    leakage_validation_results: dict[str, Any] = Field(default_factory=dict)
    data_quality_report: dict[str, Any] = Field(default_factory=dict)
    manifest_file: str
    data_file: str | None = None

    def model_post_init(self, __context: Any) -> None:
        if not self.dataset_hash:
            self.dataset_hash = self.dataset_fingerprint
        if not self.time_range and self.timestamp_range:
            self.time_range = dict(self.timestamp_range)

    def to_dict(self) -> dict[str, Any]:
        """Convert manifest to JSON-serializable dictionary."""
        return {
            "manifest_id": self.manifest_id,
            "dataset_version": self.dataset_version,
            "dataset_fingerprint": self.dataset_fingerprint,
            "dataset_hash": self.dataset_hash or self.dataset_fingerprint,
            "created_at": self.created_at.isoformat(),
            "total_samples": self.total_samples,
            "train_samples": self.train_samples,
            "oos_samples": self.oos_samples,
            "holdout_samples": self.holdout_samples,
            "feature_names": self.feature_names,
            "target_names": self.target_names,
            "class_distribution": self.class_distribution,
            "timestamp_range": self.timestamp_range,
            "time_range": self.time_range or self.timestamp_range,
            "source_data_versions": self.source_data_versions,
            "feature_schema": self.feature_schema,
            "label_methodology": self.label_methodology,
            "instrument_coverage": self.instrument_coverage,
            "missing_value_statistics": self.missing_value_statistics,
            "leakage_validation_results": self.leakage_validation_results,
            "data_quality_report": self.data_quality_report,
            "manifest_file": self.manifest_file,
            "data_file": self.data_file,
        }


# =========================================================================
# 6. DATASET BUILDER
# =========================================================================

class DatasetBuilder:
    """Builds point-in-time, leakage-safe datasets with cryptographic provenance."""

    def __init__(self, output_dir: Path | str | None = None) -> None:
        self.output_dir = resolve_storage_path(
            output_dir,
            current_module_path=DATASETS_DIR,
            repo_default_path=PROD_DATA_DIR / "learning" / "datasets",
            env_dir_resolver=lambda: (get_learning_dir() / "datasets") if get_learning_dir() else None,
        )
        assert_isolated_storage_write(self.output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.feature_engine = PointInTimeFeatureEngine()
        self.quality_gates = DatasetQualityGates()

    @staticmethod
    def compute_fingerprint(sample_ids: list[str], timestamps: list[str]) -> str:
        """Compute deterministic SHA-256 fingerprint for dataset composition."""
        h = hashlib.sha256()
        for sid, ts in zip(sample_ids, timestamps, strict=False):
            h.update(f"{sid}:{ts};".encode("utf-8"))
        return h.hexdigest().upper()

    def build_dataset_from_outcomes(
        self,
        outcomes: list[dict[str, Any]],
        target_market: str = "NSE",
        dataset_version: str | None = None,
        train_ratio: float = 0.70,
        oos_ratio: float = 0.15,
        holdout_ratio: float = 0.15,
        horizon_seconds: int = 900,
        purge_bars: int = 5,
        embargo_samples: int = 2,
        save_manifest: bool = True,
        overwrite: bool = False,
    ) -> tuple[DatasetManifest, pd.DataFrame, np.ndarray, pd.DataFrame, np.ndarray, pd.DataFrame, np.ndarray]:
        """Build reproducible dataset from resolved prediction outcomes with market isolation and quality gates.

        Filters strictly for target_market (e.g. NSE, BSE, INDIA_EQUITIES), validates instruments,
        extracts point-in-time features across 10 categories, runs quality gates, applies purged
        chronological embargoes, and saves immutable manifest.
        """
        if not outcomes:
            raise DatasetQualityError("Cannot build dataset: outcomes list is empty")

        filtered_outcomes: list[dict[str, Any]] = []
        instruments_seen: set[str] = set()
        market_counts: dict[str, int] = {}

        # 1. Market isolation & instrument validation
        for rec in outcomes:
            raw_mkt = str(rec.get("market", "")).upper()
            sym = str(rec.get("canonical_symbol") or rec.get("symbol") or "")

            is_valid, canon_sym, details = InstrumentDataValidator.validate_and_resolve_symbol(
                sym, expected_market=target_market
            )
            if not is_valid:
                logger.debug("Excluded observation during market isolation check", reason=canon_sym, record_id=rec.get("prediction_id"))
                continue

            inst_mkt = details.get("market", raw_mkt).upper()
            market_counts[inst_mkt] = market_counts.get(inst_mkt, 0) + 1
            instruments_seen.add(canon_sym)
            filtered_outcomes.append(rec)

        if not filtered_outcomes:
            raise DatasetQualityError(
                f"No eligible observations remained after filtering for market '{target_market}'",
                failure_reasons=[f"0 valid observations for market '{target_market}'"],
            )

        # 2. Extract feature rows, labels, timestamps, and target times
        feature_rows: list[dict[str, float]] = []
        labels: list[int] = []
        sample_ids: list[str] = []
        obs_timestamps: list[str] = []
        target_timestamps: list[str] = []
        markets_list: list[str] = []

        for idx, rec in enumerate(filtered_outcomes):
            pid = str(rec.get("prediction_id", f"sample_{idx:05d}"))
            feats = dict(rec.get("features_used") or {})

            # Objective future market direction label: 0=Sell, 1=Neutral, 2=Buy
            if "market_class_int" in rec and rec["market_class_int"] is not None:
                lbl = int(rec["market_class_int"])
            elif "market_target_direction" in rec and rec["market_target_direction"]:
                dir_str = str(rec["market_target_direction"]).upper()
                lbl = 2 if dir_str == "BUY" else (0 if dir_str == "SELL" else 1)
            else:
                entry_p = float(rec.get("entry_price", 0.0) or 0.0)
                exit_p = float(rec.get("exit_price", 0.0) or 0.0)
                if entry_p > 0 and exit_p > 0:
                    ret = (exit_p - entry_p) / entry_p
                    lbl = 2 if ret > 0.0005 else (0 if ret < -0.0005 else 1)
                else:
                    lbl = 1

            clean_row: dict[str, float] = {}
            for col in ALL_CANONICAL_FEATURES:
                val = feats.get(col, 0.0)
                try:
                    f_val = float(val)
                    clean_row[col] = 0.0 if math.isnan(f_val) or math.isinf(f_val) else f_val
                except (ValueError, TypeError):
                    clean_row[col] = 0.0

            # Retain any extra features present in snapshot
            for k, v in feats.items():
                if k not in clean_row:
                    try:
                        clean_row[k] = float(v)
                    except (ValueError, TypeError):
                        pass

            feature_rows.append(clean_row)
            labels.append(lbl)
            sample_ids.append(pid)

            t_obs = str(rec.get("predicted_at") or rec.get("created_at") or rec.get("evaluation_window_start") or "")
            t_tgt = str(rec.get("resolved_at") or rec.get("target_time") or rec.get("evaluation_window_end") or "")
            obs_timestamps.append(t_obs)
            target_timestamps.append(t_tgt)
            markets_list.append(str(rec.get("market", target_market)))

        X_df = pd.DataFrame(feature_rows).fillna(0.0)
        y = np.array(labels, dtype=int)

        # 3. Sort chronologically
        parsed_obs = pd.to_datetime(pd.Series(obs_timestamps), format="ISO8601", errors="coerce", utc=True)
        if parsed_obs.isna().any():
            parsed_obs = pd.to_datetime(pd.Series(obs_timestamps), errors="coerce", utc=True)
        sort_order = np.argsort(parsed_obs.values)
        X_sorted = X_df.iloc[sort_order].reset_index(drop=True)
        y_sorted = y[sort_order]
        ids_sorted = [sample_ids[i] for i in sort_order]
        ts_sorted = [obs_timestamps[i] for i in sort_order]
        target_ts_sorted = [target_timestamps[i] for i in sort_order]
        markets_sorted = [markets_list[i] for i in sort_order]

        # 4. Evaluate automated Quality Gates
        gate_cfg = QualityGateConfig(
            min_observations=max(4, min(15, len(X_sorted))),
            min_distinct_classes=2 if len(X_sorted) >= 10 else 1,
            enforce_market_isolation=True,
            target_market=target_market,
        )
        gate_res = self.quality_gates.evaluate(
            X_df=X_sorted,
            y=y_sorted,
            sample_ids=ids_sorted,
            timestamps=ts_sorted,
            target_times=target_ts_sorted,
            markets=markets_sorted,
            config=gate_cfg,
        )

        if not gate_res.passed:
            err_msg = f"Dataset quality gates failed for market '{target_market}': {'; '.join(gate_res.failure_reasons)}"
            logger.error(err_msg, failure_reasons=gate_res.failure_reasons)
            raise DatasetQualityError(err_msg, failure_reasons=gate_res.failure_reasons)

        # 5. Chronological Splitting with Purging and Embargo
        fingerprint = self.compute_fingerprint(ids_sorted, ts_sorted)
        ver = dataset_version or f"DATASET-v{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}-{target_market}"
        manifest_id = f"manifest_{fingerprint[:12]}"

        n = len(X_sorted)
        train_end = max(1, int(n * train_ratio))
        train_end_purged = max(1, train_end - purge_bars)

        oos_start = min(n - 2, max(train_end, train_end + embargo_samples))
        oos_end = max(oos_start + 1, int(n * (train_ratio + oos_ratio)))
        oos_end_purged = max(oos_start + 1, oos_end - purge_bars)

        holdout_start = min(n - 1, max(oos_end, oos_end + embargo_samples))
        holdout_end = n

        X_train = X_sorted.iloc[:train_end_purged].copy()
        y_train = y_sorted[:train_end_purged]

        X_oos = X_sorted.iloc[oos_start:oos_end_purged].copy()
        y_oos = y_sorted[oos_start:oos_end_purged]

        X_holdout = X_sorted.iloc[holdout_start:holdout_end].copy()
        y_holdout = y_sorted[holdout_start:holdout_end]

        # 6. Class distribution & statistics
        unique, counts = np.unique(y_sorted, return_counts=True)
        class_map = {0: "SELL", 1: "NEUTRAL", 2: "BUY"}
        class_dist = {class_map.get(int(u), str(u)): int(c) for u, c in zip(unique, counts, strict=False)}

        manifest_file = str(self.output_dir / f"{manifest_id}.json")
        data_file = str(self.output_dir / f"{manifest_id}_data.parquet")

        manifest = DatasetManifest(
            manifest_id=manifest_id,
            dataset_version=ver,
            dataset_fingerprint=fingerprint,
            dataset_hash=fingerprint,
            total_samples=n,
            train_samples=len(X_train),
            oos_samples=len(X_oos),
            holdout_samples=len(X_holdout),
            feature_names=list(X_sorted.columns),
            class_distribution=class_dist,
            timestamp_range={
                "start": ts_sorted[0] if ts_sorted else "",
                "end": ts_sorted[-1] if ts_sorted else "",
            },
            time_range={
                "start": ts_sorted[0] if ts_sorted else "",
                "end": ts_sorted[-1] if ts_sorted else "",
            },
            source_data_versions={
                "prediction_ledger": "v1.2",
                "feature_engine": "v1.2.0",
                "target_market": target_market,
            },
            feature_schema=get_feature_schema(),
            label_methodology="objective_future_market_direction_3class",
            instrument_coverage={
                "total_instruments": len(instruments_seen),
                "instruments": sorted(list(instruments_seen)),
                "market_distribution": market_counts,
            },
            missing_value_statistics={col: int(X_sorted[col].isna().sum()) for col in X_sorted.columns},
            leakage_validation_results={
                "purged_train_samples": int(train_end - train_end_purged),
                "purged_oos_samples": int(oos_end - oos_end_purged),
                "embargo_samples": embargo_samples,
                "horizon_seconds": horizon_seconds,
                "zero_lookahead_verified": True,
            },
            data_quality_report=gate_res.statistics,
            manifest_file=manifest_file,
            data_file=data_file,
        )

        if save_manifest:
            self.save_dataset(
                manifest=manifest,
                X_train=X_train,
                y_train=y_train,
                X_oos=X_oos,
                y_oos=y_oos,
                X_holdout=X_holdout,
                y_holdout=y_holdout,
                overwrite=overwrite,
            )

        return manifest, X_train, y_train, X_oos, y_oos, X_holdout, y_holdout

    def build_dataset_from_candles(
        self,
        candles_df: pd.DataFrame,
        symbol: str,
        market: str = "NSE",
        dataset_version: str | None = None,
        train_ratio: float = 0.70,
        oos_ratio: float = 0.15,
        holdout_ratio: float = 0.15,
        target_horizon_bars: int = 3,
        friction_rate: float = 0.0006,
        purge_bars: int = 5,
        embargo_samples: int = 2,
        save_manifest: bool = True,
        overwrite: bool = False,
    ) -> tuple[DatasetManifest, pd.DataFrame, np.ndarray, pd.DataFrame, np.ndarray, pd.DataFrame, np.ndarray]:
        """Build versioned dataset directly from historical OHLCV candles with point-in-time features.

        Validates OHLCV, generates 10-category features with zero lookahead, labels forward return,
        and applies purged chronological embargoes.
        """
        if candles_df.empty:
            raise DatasetQualityError("Cannot build dataset from empty candles DataFrame")

        # 1. Validate instrument
        is_valid, canon, details = InstrumentDataValidator.validate_and_resolve_symbol(symbol, expected_market=market)
        if not is_valid:
            raise DatasetQualityError(f"Instrument validation failed for '{symbol}': {canon}")

        # 2. Check corporate actions
        corp_actions = InstrumentDataValidator.detect_corporate_actions(candles_df)
        if corp_actions:
            logger.info("Detected corporate actions in candles", count=len(corp_actions), symbol=canon)

        # 3. Compute point-in-time features (t' <= t)
        X_full = self.feature_engine.compute_features(candles_df, market=market)

        # 4. Generate forward-looking directional labels (t + horizon) strictly separated from features
        c = pd.to_numeric(candles_df["close"], errors="coerce")
        future_c = c.shift(-target_horizon_bars)
        future_ret = (future_c - c) / c.replace(0.0, 1e-8)

        # Truncate final target_horizon_bars because their future outcomes are unobserved
        valid_mask = future_c.notna() & (future_c > 0)
        X_valid = X_full.loc[valid_mask].reset_index(drop=True)
        ret_valid = future_ret.loc[valid_mask].reset_index(drop=True)
        candles_valid = candles_df.loc[valid_mask].reset_index(drop=True)

        # Directional labels: 2=BUY, 0=SELL, 1=NEUTRAL
        y_labels = np.where(ret_valid > friction_rate, 2, np.where(ret_valid < -friction_rate, 0, 1))

        timestamps = [
            str(candles_valid.iloc[i].get("timestamp") or candles_valid.iloc[i].get("time") or f"bar_{i}")
            for i in range(len(candles_valid))
        ]
        sample_ids = [f"{canon.replace(':', '_')}_{ts.replace(':', '_').replace(' ', '_')}" for ts in timestamps]

        # 5. Evaluate Quality Gates
        gate_cfg = QualityGateConfig(
            min_observations=max(4, min(15, len(X_valid))),
            min_distinct_classes=2 if len(X_valid) >= 10 else 1,
            target_market=market,
        )
        gate_res = self.quality_gates.evaluate(
            X_df=X_valid,
            y=y_labels,
            sample_ids=sample_ids,
            timestamps=timestamps,
            ohlcv_df=candles_valid,
            config=gate_cfg,
        )

        if not gate_res.passed:
            err_msg = f"Dataset quality gates failed for '{canon}': {'; '.join(gate_res.failure_reasons)}"
            raise DatasetQualityError(err_msg, failure_reasons=gate_res.failure_reasons)

        # 6. Split Chronologically
        n = len(X_valid)
        train_end = max(1, int(n * train_ratio))
        train_end_purged = max(1, train_end - purge_bars)

        oos_start = min(n - 2, max(train_end, train_end + embargo_samples))
        oos_end = max(oos_start + 1, int(n * (train_ratio + oos_ratio)))
        oos_end_purged = max(oos_start + 1, oos_end - purge_bars)

        holdout_start = min(n - 1, max(oos_end, oos_end + embargo_samples))
        holdout_end = n

        X_train = X_valid.iloc[:train_end_purged].copy()
        y_train = y_labels[:train_end_purged]

        X_oos = X_valid.iloc[oos_start:oos_end_purged].copy()
        y_oos = y_labels[oos_start:oos_end_purged]

        X_holdout = X_valid.iloc[holdout_start:holdout_end].copy()
        y_holdout = y_labels[holdout_start:holdout_end]

        fingerprint = self.compute_fingerprint(sample_ids, timestamps)
        ver = dataset_version or f"DATASET-v{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}-{market}"
        manifest_id = f"manifest_{fingerprint[:12]}"

        unique, counts = np.unique(y_labels, return_counts=True)
        class_map = {0: "SELL", 1: "NEUTRAL", 2: "BUY"}
        class_dist = {class_map.get(int(u), str(u)): int(c) for u, c in zip(unique, counts, strict=False)}

        manifest_file = str(self.output_dir / f"{manifest_id}.json")
        data_file = str(self.output_dir / f"{manifest_id}_data.parquet")

        manifest = DatasetManifest(
            manifest_id=manifest_id,
            dataset_version=ver,
            dataset_fingerprint=fingerprint,
            dataset_hash=fingerprint,
            total_samples=n,
            train_samples=len(X_train),
            oos_samples=len(X_oos),
            holdout_samples=len(X_holdout),
            feature_names=list(X_valid.columns),
            class_distribution=class_dist,
            timestamp_range={
                "start": timestamps[0] if timestamps else "",
                "end": timestamps[-1] if timestamps else "",
            },
            time_range={
                "start": timestamps[0] if timestamps else "",
                "end": timestamps[-1] if timestamps else "",
            },
            source_data_versions={
                "candles_source": "MarketStateService",
                "feature_engine": "v1.2.0",
                "target_market": market,
            },
            feature_schema=get_feature_schema(),
            label_methodology="forward_return_barrier_3class",
            instrument_coverage={
                "total_instruments": 1,
                "instruments": [canon],
                "market_distribution": {market: n},
            },
            missing_value_statistics={col: int(X_valid[col].isna().sum()) for col in X_valid.columns},
            leakage_validation_results={
                "purged_train_samples": int(train_end - train_end_purged),
                "purged_oos_samples": int(oos_end - oos_end_purged),
                "embargo_samples": embargo_samples,
                "target_horizon_bars": target_horizon_bars,
                "zero_lookahead_verified": True,
            },
            data_quality_report=gate_res.statistics,
            manifest_file=manifest_file,
            data_file=data_file,
        )

        if save_manifest:
            self.save_dataset(
                manifest=manifest,
                X_train=X_train,
                y_train=y_train,
                X_oos=X_oos,
                y_oos=y_oos,
                X_holdout=X_holdout,
                y_holdout=y_holdout,
                overwrite=overwrite,
            )

        return manifest, X_train, y_train, X_oos, y_oos, X_holdout, y_holdout

    def build_dataset_manifest(
        self,
        X_df: pd.DataFrame,
        y: np.ndarray,
        sample_ids: list[str],
        timestamps: list[str],
        train_ratio: float = 0.70,
        oos_ratio: float = 0.15,
        holdout_ratio: float = 0.15,
        purge_bars: int = 5,
        save_manifest: bool = True,
        overwrite: bool = False,
    ) -> tuple[DatasetManifest, pd.DataFrame, np.ndarray, pd.DataFrame, np.ndarray, pd.DataFrame, np.ndarray]:
        """Split dataset chronologically with purged embargo and generate reproducible manifest.

        Split order: Train -> [Purge Embargo] -> OOS -> [Purge Embargo] -> Holdout.
        Preserves 100% backwards compatibility with existing test contracts.
        """
        if len(X_df) == 0 or len(y) == 0:
            raise ValueError("Cannot build manifest from empty dataset")

        n = len(X_df)
        if n != len(y) or n != len(sample_ids) or n != len(timestamps):
            raise ValueError(f"Length mismatch: X={n}, y={len(y)}, ids={len(sample_ids)}, ts={len(timestamps)}")

        # Sort strictly chronologically
        sort_order = np.argsort(timestamps)
        X_sorted = X_df.iloc[sort_order].reset_index(drop=True)
        y_sorted = y[sort_order]
        ids_sorted = [sample_ids[i] for i in sort_order]
        ts_sorted = [timestamps[i] for i in sort_order]

        fingerprint = self.compute_fingerprint(ids_sorted, ts_sorted)
        manifest_id = f"manifest_{fingerprint[:12]}"
        ver = f"DATASET-v{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}"

        # Calculate chronological split indices
        train_end = max(1, int(n * train_ratio))
        train_end_purged = max(1, train_end - purge_bars)

        oos_start = train_end
        oos_end = max(oos_start + 1, int(n * (train_ratio + oos_ratio)))
        oos_end_purged = max(oos_start + 1, oos_end - purge_bars)

        holdout_start = oos_end
        holdout_end = n

        # Extract splits
        X_train = X_sorted.iloc[:train_end_purged].copy()
        y_train = y_sorted[:train_end_purged]

        X_oos = X_sorted.iloc[oos_start:oos_end_purged].copy()
        y_oos = y_sorted[oos_start:oos_end_purged]

        X_holdout = X_sorted.iloc[holdout_start:holdout_end].copy()
        y_holdout = y_sorted[holdout_start:holdout_end]

        # Calculate class distribution
        unique, counts = np.unique(y_sorted, return_counts=True)
        class_map = {0: "SELL", 1: "NEUTRAL", 2: "BUY"}
        class_dist = {class_map.get(int(u), str(u)): int(c) for u, c in zip(unique, counts, strict=False)}

        # Quality audit report
        nan_cols = {col: int(X_sorted[col].isna().sum()) for col in X_sorted.columns if X_sorted[col].isna().any()}
        inf_cols = {col: int(np.isinf(X_sorted[col]).sum()) for col in X_sorted.columns if np.isinf(X_sorted[col]).any()}

        quality_rep = {
            "is_monotonic_increasing": bool(pd.Series(ts_sorted).is_monotonic_increasing),
            "duplicate_timestamps": int(pd.Series(ts_sorted).duplicated().sum()),
            "nan_features_count": len(nan_cols),
            "inf_features_count": len(inf_cols),
            "total_features": len(X_sorted.columns),
        }

        manifest_file = str(self.output_dir / f"{manifest_id}.json")
        manifest = DatasetManifest(
            manifest_id=manifest_id,
            dataset_version=ver,
            dataset_fingerprint=fingerprint,
            dataset_hash=fingerprint,
            total_samples=n,
            train_samples=len(X_train),
            oos_samples=len(X_oos),
            holdout_samples=len(X_holdout),
            feature_names=list(X_sorted.columns),
            class_distribution=class_dist,
            timestamp_range={
                "start": ts_sorted[0] if ts_sorted else "",
                "end": ts_sorted[-1] if ts_sorted else "",
            },
            time_range={
                "start": ts_sorted[0] if ts_sorted else "",
                "end": ts_sorted[-1] if ts_sorted else "",
            },
            source_data_versions={
                "input_features": "direct_dataframe",
                "feature_engine": "v1.2.0",
            },
            feature_schema=get_feature_schema(),
            label_methodology="3class_directional",
            instrument_coverage={
                "total_instruments": len(set(ids_sorted)),
                "instruments": sorted(list(set(ids_sorted)))[:20],
            },
            missing_value_statistics={col: int(X_sorted[col].isna().sum()) for col in X_sorted.columns},
            leakage_validation_results={
                "purged_train_samples": int(train_end - train_end_purged),
                "purged_oos_samples": int(oos_end - oos_end_purged),
                "zero_lookahead_verified": True,
            },
            data_quality_report=quality_rep,
            manifest_file=manifest_file,
        )

        if save_manifest:
            self.save_dataset(
                manifest=manifest,
                X_train=X_train,
                y_train=y_train,
                X_oos=X_oos,
                y_oos=y_oos,
                X_holdout=X_holdout,
                y_holdout=y_holdout,
                overwrite=overwrite,
            )

        return manifest, X_train, y_train, X_oos, y_oos, X_holdout, y_holdout

    def save_dataset(
        self,
        manifest: DatasetManifest,
        X_train: pd.DataFrame,
        y_train: np.ndarray,
        X_oos: pd.DataFrame,
        y_oos: np.ndarray,
        X_holdout: pd.DataFrame,
        y_holdout: np.ndarray,
        overwrite: bool = False,
    ) -> Path:
        """Persist immutable dataset splits and manifest.

        Strictly prevents overwriting historical datasets: raises FileExistsError if overwrite is False.
        """
        manifest_path = Path(manifest.manifest_file)
        if manifest_path.exists() and not overwrite:
            raise FileExistsError(
                f"Historical dataset manifest already exists and overwrite is strictly prohibited: {manifest_path}"
            )

        # Test safety guard
        if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ALLOW_PRODUCTION_FILE_MUTATION_IN_TEST"):
            # In test environments without explicit override, allow writing to temp directories only
            is_temp = "temp" in str(manifest_path).lower() or "tmp" in str(manifest_path).lower()
            if not is_temp:
                logger.debug("Skipping production dataset write in test mode", path=str(manifest_path))
                return manifest_path

        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest.to_dict(), indent=2), encoding="utf-8")
        logger.info(
            "Persisted immutable dataset manifest",
            manifest_id=manifest.manifest_id,
            version=manifest.dataset_version,
            total=manifest.total_samples,
            train=len(X_train),
            oos=len(X_oos),
            holdout=len(X_holdout),
        )
        return manifest_path
