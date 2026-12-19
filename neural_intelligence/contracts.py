"""Versioned V2 Feature Contract, Schema Validator, and Class-Mapping Adapters.

Establishes a single authoritative schema (FEATURES-v2.0.0) for neural
experimentation and shadow inference without altering any existing V1 feature
schemas or V1 model class indices.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

FEATURE_SCHEMA_V2_VERSION = "FEATURES-v2.0.0"
NEURAL_CONTRACT_VERSION = "NEURAL-CONTRACT-v1.0.0"

# Preserved V1 mappings and canonical V2 mapping (strictly versioned)
CLASS_MAPPING_V1_LIGHTGBM = "v1_lgbm_sell_neutral_buy"
CLASS_MAPPING_LEGACY_EVALUATOR = "v1_eval_buy_sell_hold"
CLASS_MAPPING_V2_NEURAL = "v2_neural_sell_neutral_buy"

_CLASS_MAPS: dict[str, dict[int, str]] = {
    CLASS_MAPPING_V1_LIGHTGBM: {0: "SELL", 1: "NEUTRAL", 2: "BUY"},
    CLASS_MAPPING_LEGACY_EVALUATOR: {0: "BUY", 1: "SELL", 2: "HOLD"},
    CLASS_MAPPING_V2_NEURAL: {0: "SELL", 1: "NEUTRAL", 2: "BUY"},
}

# Canonical equivalence across aliases ("HOLD" <-> "NEUTRAL")
_SEMANTIC_ALIAS: dict[str, str] = {
    "BUY": "BUY",
    "SELL": "SELL",
    "NEUTRAL": "NEUTRAL",
    "HOLD": "NEUTRAL",
    "NO_TRADE": "NEUTRAL",
    "NO-TRADE": "NEUTRAL",
}


class FeatureValidationStatus(str, Enum):
    """Explicit condition states for feature validation (no silent zero-fill)."""

    VALID = "VALID"
    MISSING_OPTIONAL = "MISSING_OPTIONAL"
    MISSING_REQUIRED = "MISSING_REQUIRED"
    INVALID = "INVALID"
    STALE = "STALE"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"


class FeatureSpec(BaseModel):
    """Authoritative metadata & runtime contract for a single V2 feature."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    feature_type: str  # continuous_ratio | oscillator | flag | cyclical_time | volatility
    dtype: str  # float64 | int64
    unit: str
    instrument_applicability: tuple[str, ...]
    timeframe_applicability: tuple[str, ...]
    required: bool
    definition: str
    calc_version: str = FEATURE_SCHEMA_V2_VERSION
    available_at_rule: str = "candle_close_utc"
    missing_policy: str = "FAIL_CLOSED"  # FAIL_CLOSED | OPTIONAL_OMIT
    scaler_policy: str = "robust"  # robust | standard | passthrough
    provenance: str = "FeaturePipelineV2"
    parity_tolerance: float = 1e-6
    min_warmup_bars: int = 50
    valid_min: float | None = None
    valid_max: float | None = None


@dataclass(frozen=True)
class FeatureValidationReport:
    """Structured result from strict schema validation."""

    status: FeatureValidationStatus
    valid: bool
    schema_version: str
    missing_required: list[str]
    missing_optional: list[str]
    invalid_features: dict[str, str]
    reasons: list[str]


_ALL_MARKETS = ("NSE", "BSE", "FOREX", "CRYPTO")
_VOLUME_MARKETS = ("NSE", "BSE", "CRYPTO")
_ALL_TIMEFRAMES = ("5m", "15m", "1h", "4h", "1d")


def _spec(
    name: str,
    ftype: str,
    unit: str,
    definition: str,
    *,
    dtype: str = "float64",
    markets: tuple[str, ...] = _ALL_MARKETS,
    required: bool = True,
    missing_policy: str = "FAIL_CLOSED",
    scaler_policy: str = "robust",
    parity_tolerance: float = 1e-6,
    min_warmup_bars: int = 50,
    valid_min: float | None = None,
    valid_max: float | None = None,
) -> FeatureSpec:
    return FeatureSpec(
        name=name,
        feature_type=ftype,
        dtype=dtype,
        unit=unit,
        instrument_applicability=markets,
        timeframe_applicability=_ALL_TIMEFRAMES,
        required=required,
        definition=definition,
        missing_policy=missing_policy,
        scaler_policy=scaler_policy,
        parity_tolerance=parity_tolerance,
        min_warmup_bars=min_warmup_bars,
        valid_min=valid_min,
        valid_max=valid_max,
    )


FEATURES_V2_SPEC: tuple[FeatureSpec, ...] = (
    # --- 1. Stationary Price Returns & Candle Geometry (9) ---
    _spec("log_return_1", "continuous_ratio", "log_return", "ln(close_t / close_{t-1})", scaler_policy="standard", parity_tolerance=1e-9, min_warmup_bars=2),
    _spec("log_return_3", "continuous_ratio", "log_return", "ln(close_t / close_{t-3})", scaler_policy="standard", parity_tolerance=1e-9, min_warmup_bars=4),
    _spec("log_return_5", "continuous_ratio", "log_return", "ln(close_t / close_{t-5})", scaler_policy="standard", parity_tolerance=1e-9, min_warmup_bars=6),
    _spec("log_return_12", "continuous_ratio", "log_return", "ln(close_t / close_{t-12})", scaler_policy="standard", parity_tolerance=1e-9, min_warmup_bars=13),
    _spec("log_return_24", "continuous_ratio", "log_return", "ln(close_t / close_{t-24})", scaler_policy="standard", parity_tolerance=1e-9, min_warmup_bars=25),
    _spec("candle_range_pct", "continuous_ratio", "ratio", "(high_t - low_t) / close_t", parity_tolerance=1e-9, min_warmup_bars=1, valid_min=0.0),
    _spec("candle_body_ratio", "oscillator", "ratio", "|close_t - open_t| / max(high_t - low_t, eps)", scaler_policy="passthrough", parity_tolerance=1e-9, min_warmup_bars=1, valid_min=0.0, valid_max=1.0),
    _spec("upper_wick_ratio", "oscillator", "ratio", "(high_t - max(open_t, close_t)) / max(high_t - low_t, eps)", scaler_policy="passthrough", parity_tolerance=1e-9, min_warmup_bars=1, valid_min=0.0, valid_max=1.0),
    _spec("lower_wick_ratio", "oscillator", "ratio", "(min(open_t, close_t) - low_t) / max(high_t - low_t, eps)", scaler_policy="passthrough", parity_tolerance=1e-9, min_warmup_bars=1, valid_min=0.0, valid_max=1.0),
    # --- 2. Normalized Volatility Estimators (5) ---
    _spec("natr_14", "volatility", "pct_atr", "(wilder_atr_14 / close_t) * 100.0", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=14, valid_min=0.0),
    _spec("volatility_ratio_14_50", "volatility", "ratio", "wilder_atr_14 / max(wilder_atr_50, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=50, valid_min=0.0),
    _spec("parkinson_vol_20", "volatility", "std", "sqrt((1/(4*ln2)) * mean_20(ln(high/low)^2))", scaler_policy="robust", parity_tolerance=1e-8, min_warmup_bars=20, valid_min=0.0),
    _spec("garman_klass_vol_20", "volatility", "std", "sqrt(mean_20(0.5*ln(H/L)^2 - (2*ln2-1)*ln(C/O)^2))", scaler_policy="robust", parity_tolerance=1e-8, min_warmup_bars=20, valid_min=0.0),
    _spec("bb_bandwidth_20", "volatility", "ratio", "(4 * std_20(close)) / max(sma_20(close), eps)", scaler_policy="robust", parity_tolerance=1e-7, min_warmup_bars=20, valid_min=0.0),
    # --- 3. Trend Distance (ATR-Normalized) & Directional Strength (8) ---
    _spec("dist_ema9_atr", "continuous_ratio", "atr_multiple", "(close_t - ema_9) / max(wilder_atr_14, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=14),
    _spec("dist_ema21_atr", "continuous_ratio", "atr_multiple", "(close_t - ema_21) / max(wilder_atr_14, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=21),
    _spec("dist_ema50_atr", "continuous_ratio", "atr_multiple", "(close_t - ema_50) / max(wilder_atr_14, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=50),
    _spec("ema9_slope_5", "continuous_ratio", "ratio", "(ema_9_t - ema_9_{t-5}) / max(ema_9_{t-5}, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=14),
    _spec("ema21_slope_5", "continuous_ratio", "ratio", "(ema_21_t - ema_21_{t-5}) / max(ema_21_{t-5}, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=26),
    _spec("adx_norm_14", "oscillator", "normalized_0_1", "wilder_adx_14 / 100.0", scaler_policy="passthrough", parity_tolerance=1e-5, min_warmup_bars=28, valid_min=0.0, valid_max=1.0),
    _spec("di_spread_14", "oscillator", "normalized_-1_1", "(plus_di_14 - minus_di_14) / 100.0", scaler_policy="passthrough", parity_tolerance=1e-5, min_warmup_bars=14, valid_min=-1.0, valid_max=1.0),
    _spec("ema_stack_state", "flag", "ternary_flag", "+1 if ema9>ema21>ema50, -1 if ema9<ema21<ema50 else 0", dtype="int64", scaler_policy="passthrough", parity_tolerance=0.0, min_warmup_bars=50, valid_min=-1.0, valid_max=1.0),
    # --- 4. Bounded Momentum & Market Structure (6) ---
    _spec("rsi_norm_14", "oscillator", "normalized_-1_1", "(wilder_rsi_14 - 50.0) / 50.0", scaler_policy="passthrough", parity_tolerance=1e-5, min_warmup_bars=15, valid_min=-1.0, valid_max=1.0),
    _spec("macd_norm", "continuous_ratio", "atr_multiple", "(ema12 - ema26) / max(wilder_atr_14, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=26),
    _spec("macd_signal_norm", "continuous_ratio", "atr_multiple", "ema9(macd_line) / max(wilder_atr_14, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=35),
    _spec("macd_hist_norm", "continuous_ratio", "atr_multiple", "(macd_line - macd_signal) / max(wilder_atr_14, eps)", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=35),
    _spec("bb_pct_b_20", "oscillator", "ratio", "(close_t - bb_lower_20) / max(bb_upper_20 - bb_lower_20, eps)", scaler_policy="robust", parity_tolerance=1e-7, min_warmup_bars=20),
    _spec("bb_squeeze_20", "flag", "boolean_flag", "1 if bb_bandwidth_20 <= quantile_20(past_50_bb_bandwidth) else 0", dtype="int64", scaler_policy="passthrough", parity_tolerance=0.0, min_warmup_bars=50, valid_min=0.0, valid_max=1.0),
    # --- 5. Cyclical UTC Session Time Encodings (4) ---
    _spec("hour_sin", "cyclical_time", "radians", "sin(2*pi*(hour + minute/60)/24)", scaler_policy="passthrough", parity_tolerance=1e-12, min_warmup_bars=1, valid_min=-1.0, valid_max=1.0),
    _spec("hour_cos", "cyclical_time", "radians", "cos(2*pi*(hour + minute/60)/24)", scaler_policy="passthrough", parity_tolerance=1e-12, min_warmup_bars=1, valid_min=-1.0, valid_max=1.0),
    _spec("dow_sin", "cyclical_time", "radians", "sin(2*pi*dayofweek/7)", scaler_policy="passthrough", parity_tolerance=1e-12, min_warmup_bars=1, valid_min=-1.0, valid_max=1.0),
    _spec("dow_cos", "cyclical_time", "radians", "cos(2*pi*dayofweek/7)", scaler_policy="passthrough", parity_tolerance=1e-12, min_warmup_bars=1, valid_min=-1.0, valid_max=1.0),
    # --- 6. Optional Exchange-Volume Features (3 — omitted on FX daily fixing) ---
    _spec("rvol_20", "continuous_ratio", "ratio", "volume_t / max(mean(volume_{t-20..t-1}), eps)", markets=_VOLUME_MARKETS, required=False, missing_policy="OPTIONAL_OMIT", scaler_policy="robust", parity_tolerance=1e-6, min_warmup_bars=21, valid_min=0.0),
    _spec("log_vol_ratio_5_20", "continuous_ratio", "log_ratio", "ln((mean_5(vol)+1) / (mean_20(vol)+1))", markets=_VOLUME_MARKETS, required=False, missing_policy="OPTIONAL_OMIT", scaler_policy="standard", parity_tolerance=1e-6, min_warmup_bars=20),
    _spec("session_vwap_dist_atr", "continuous_ratio", "atr_multiple", "(close_t - session_reset_vwap_t) / max(wilder_atr_14, eps)", markets=_VOLUME_MARKETS, required=False, missing_policy="OPTIONAL_OMIT", scaler_policy="robust", parity_tolerance=1e-5, min_warmup_bars=14),
)

FEATURES_V2_BY_NAME: dict[str, FeatureSpec] = {s.name: s for s in FEATURES_V2_SPEC}
FEATURES_V2_CORE_NAMES: tuple[str, ...] = tuple(s.name for s in FEATURES_V2_SPEC if s.required)
FEATURES_V2_OPTIONAL_VOLUME_NAMES: tuple[str, ...] = tuple(s.name for s in FEATURES_V2_SPEC if not s.required)
PARITY_TOLERANCES_V2: dict[str, float] = {s.name: s.parity_tolerance for s in FEATURES_V2_SPEC}

# Explicit compatibility map documenting V1 -> V2 lineage (no silent renaming)
V1_TO_V2_COMPATIBILITY_MAP: dict[str, dict[str, str]] = {
    "log_return_1": {"v1_name": "log_return_1", "relation": "EXACT_MINUS_BFILL"},
    "log_return_5": {"v1_name": "log_return_5", "relation": "EXACT_MINUS_BFILL"},
    "natr_14": {"v1_name": "natr_14", "relation": "EXACT_UNIT_MATCH_PCT"},
    "volatility_ratio_14_50": {"v1_name": "volatility_ratio", "relation": "UNIFIED_ATR14_OVER_ATR50_VS_V1_100_OR_1BAR"},
    "dist_ema9_atr": {"v1_name": "ema_9 / dist_sma_10_pct", "relation": "SCALE_INVARIANT_ATR_NORMALIZED"},
    "dist_ema21_atr": {"v1_name": "ema_20_dist_pct", "relation": "SCALE_INVARIANT_ATR_NORMALIZED"},
    "rsi_norm_14": {"v1_name": "rsi_14", "relation": "LINEAR_RESCALE_(RSI-50)/50"},
    "macd_norm": {"v1_name": "macd_line (FeaturePipeline) / macd (dataset.py)", "relation": "ATR_NORMALIZED_RESOLVES_MACD_NAME_DRIFT"},
    "macd_signal_norm": {"v1_name": "macd_signal", "relation": "ATR_NORMALIZED"},
    "macd_hist_norm": {"v1_name": "macd_hist", "relation": "ATR_NORMALIZED"},
    "adx_norm_14": {"v1_name": "adx_14", "relation": "LINEAR_RESCALE_ADX/100"},
    "di_spread_14": {"v1_name": "plus_di_14, minus_di_14", "relation": "(PLUS_DI-MINUS_DI)/100"},
    "bb_squeeze_20": {"v1_name": "bb_squeeze", "relation": "UNIFIED_50BAR_QUANTILE_VS_V1_DIVERGENT_DEFS"},
    "session_vwap_dist_atr": {"v1_name": "vwap_dist_pct", "relation": "SESSION_RESET_DAILY_VS_V1_UNRESET_CUMSUM"},
}


class ClassMappingAdapter:
    """Explicit, versioned converter between V1 and canonical V2 class contracts.

    Preserves V1 models and evaluators unchanged without relying on unverified
    integer conventions.
    """

    @staticmethod
    def get_mapping(version: str) -> dict[int, str]:
        if version not in _CLASS_MAPS:
            raise ValueError(f"Unknown class mapping version: '{version}'. Allowed: {sorted(_CLASS_MAPS)}")
        return dict(_CLASS_MAPS[version])

    @staticmethod
    def _semantic_to_index_map(target_version: str) -> dict[str, int]:
        tgt_map = ClassMappingAdapter.get_mapping(target_version)
        out: dict[str, int] = {}
        for idx, name in tgt_map.items():
            out[_SEMANTIC_ALIAS[name.upper()]] = int(idx)
        return out

    @classmethod
    def convert_labels(
        cls,
        y: np.ndarray | list[int],
        *,
        source_version: str,
        target_version: str = CLASS_MAPPING_V2_NEURAL,
    ) -> np.ndarray:
        src_map = cls.get_mapping(source_version)
        tgt_lookup = cls._semantic_to_index_map(target_version)
        arr = np.asarray(y, dtype=int)
        if arr.ndim != 1:
            raise ValueError("Class labels must be 1-dimensional.")
        perm = {}
        for s_idx, s_name in src_map.items():
            canonical = _SEMANTIC_ALIAS[s_name.upper()]
            if canonical not in tgt_lookup:
                raise ValueError(f"Target mapping '{target_version}' lacks semantic class '{canonical}'")
            perm[int(s_idx)] = int(tgt_lookup[canonical])

        invalid = set(np.unique(arr).tolist()) - set(perm.keys())
        if invalid:
            raise ValueError(f"Labels contain indices invalid for '{source_version}': {sorted(invalid)}")
        return np.vectorize(perm.__getitem__, otypes=[int])(arr)

    @classmethod
    def convert_probabilities(
        cls,
        probas: np.ndarray,
        *,
        source_version: str,
        target_version: str = CLASS_MAPPING_V2_NEURAL,
    ) -> np.ndarray:
        src_map = cls.get_mapping(source_version)
        tgt_map = cls.get_mapping(target_version)
        arr = np.asarray(probas, dtype=float)
        if arr.ndim != 2 or arr.shape[1] != 3:
            raise ValueError(f"Expected (N, 3) probability matrix, got shape {arr.shape}")
        if not np.isfinite(arr).all() or np.any(arr < -1e-9) or np.any(arr > 1.0 + 1e-9):
            raise ValueError("Probabilities must be finite and within [0, 1].")
        row_sums = arr.sum(axis=1)
        if not np.allclose(row_sums, 1.0, atol=1e-4, rtol=0.0):
            raise ValueError("Probability rows must sum to 1.0.")

        src_by_sem = {_SEMANTIC_ALIAS[name.upper()]: int(idx) for idx, name in src_map.items()}
        col_order = [src_by_sem[_SEMANTIC_ALIAS[tgt_map[t_idx].upper()]] for t_idx in (0, 1, 2)]
        reordered = arr[:, col_order].copy()
        reordered = np.clip(reordered, 0.0, 1.0)
        return reordered / reordered.sum(axis=1, keepdims=True)


def validate_v2_feature_dataframe(
    df: pd.DataFrame,
    *,
    required_features: tuple[str, ...] | list[str] = FEATURES_V2_CORE_NAMES,
    optional_features: tuple[str, ...] | list[str] = FEATURES_V2_OPTIONAL_VOLUME_NAMES,
    strict: bool = True,
    max_data_age_seconds: float | None = None,
    data_age_seconds: float | None = None,
    schema_version: str = FEATURE_SCHEMA_V2_VERSION,
) -> FeatureValidationReport:
    """Strictly validate V2 feature matrix without silent zero-fill."""
    reasons: list[str] = []
    if schema_version != FEATURE_SCHEMA_V2_VERSION:
        reasons.append(f"Schema mismatch: got '{schema_version}', expected '{FEATURE_SCHEMA_V2_VERSION}'")
        if strict:
            raise ValueError(reasons[0])
        return FeatureValidationReport(
            status=FeatureValidationStatus.SCHEMA_MISMATCH,
            valid=False,
            schema_version=schema_version,
            missing_required=[],
            missing_optional=[],
            invalid_features={},
            reasons=reasons,
        )

    if max_data_age_seconds is not None and data_age_seconds is not None and data_age_seconds > max_data_age_seconds:
        reasons.append(f"Feature data stale: age={data_age_seconds:.1f}s > {max_data_age_seconds:.1f}s")
        if strict:
            raise ValueError(reasons[0])
        return FeatureValidationReport(
            status=FeatureValidationStatus.STALE,
            valid=False,
            schema_version=schema_version,
            missing_required=[],
            missing_optional=[],
            invalid_features={},
            reasons=reasons,
        )

    if df.empty:
        reasons.append("Feature DataFrame is empty.")
        if strict:
            raise ValueError(reasons[0])
        return FeatureValidationReport(
            status=FeatureValidationStatus.MISSING_REQUIRED,
            valid=False,
            schema_version=schema_version,
            missing_required=list(required_features),
            missing_optional=list(optional_features),
            invalid_features={},
            reasons=reasons,
        )

    missing_req = [f for f in required_features if f not in df.columns]
    missing_opt = [f for f in optional_features if f not in df.columns]
    invalid: dict[str, str] = {}

    cols_to_check = [f for f in list(required_features) + list(optional_features) if f in df.columns]
    for col in cols_to_check:
        s = df[col]
        try:
            num = pd.to_numeric(s, errors="raise").to_numpy(dtype=float)
        except Exception:
            invalid[col] = "non-numeric column values"
            continue
        if np.isnan(num).any():
            invalid[col] = f"contains {int(np.isnan(num).sum())} NaN values"
            continue
        if np.isinf(num).any():
            invalid[col] = f"contains {int(np.isinf(num).sum())} Inf values"
            continue
        spec = FEATURES_V2_BY_NAME.get(col)
        if spec is not None:
            if spec.valid_min is not None and float(np.min(num)) < spec.valid_min - 1e-9:
                invalid[col] = f"min value {float(np.min(num)):.6f} below spec min {spec.valid_min}"
            elif spec.valid_max is not None and float(np.max(num)) > spec.valid_max + 1e-9:
                invalid[col] = f"max value {float(np.max(num)):.6f} above spec max {spec.valid_max}"

    if missing_req:
        status = FeatureValidationStatus.MISSING_REQUIRED
        reasons.append(f"Missing required features (silent zero-fill disallowed): {missing_req}")
    elif invalid:
        status = FeatureValidationStatus.INVALID
        reasons.append(f"Invalid feature values detected: {invalid}")
    elif missing_opt:
        status = FeatureValidationStatus.MISSING_OPTIONAL
        reasons.append(f"Optional features omitted: {missing_opt}")
    else:
        status = FeatureValidationStatus.VALID

    valid = status in (FeatureValidationStatus.VALID, FeatureValidationStatus.MISSING_OPTIONAL)
    if not valid and strict:
        raise ValueError("; ".join(reasons))

    return FeatureValidationReport(
        status=status,
        valid=valid,
        schema_version=schema_version,
        missing_required=missing_req,
        missing_optional=missing_opt,
        invalid_features=invalid,
        reasons=reasons,
    )


def get_features_v2_schema_dict() -> dict[str, Any]:
    """Serializable schema manifesto documenting all V2 features & tolerances."""
    return {
        "schema_version": FEATURE_SCHEMA_V2_VERSION,
        "feature_count_core": len(FEATURES_V2_CORE_NAMES),
        "feature_count_optional": len(FEATURES_V2_OPTIONAL_VOLUME_NAMES),
        "features": [spec.model_dump() for spec in FEATURES_V2_SPEC],
        "class_mappings": _CLASS_MAPS,
        "v1_compatibility_map": V1_TO_V2_COMPATIBILITY_MAP,
    }
