"""Leakage-Free Target Construction, Purged/Embargoed Splitters & Sufficiency Auditor (NI-02).

Enforces:
- Strict market/instrument separation and sequence gap safety.
- Horizon-overlap purging across BOTH Train->Val AND Val->Holdout boundaries.
- Overlapping label uniqueness sample weights.
- Corrected V2 market regime classification (reachable RANGING regime).
- Statistical Effective Sample Size (N_eff via DEFF) dataset readiness assessment.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from neural_intelligence.contracts import CLASS_MAPPING_V2_NEURAL


class LeakageGuardError(RuntimeError):
    """Raised when any partition or split fails zero-lookahead invariants."""


def classify_regime_v2(feature_df: pd.DataFrame) -> pd.Series:
    """Classify closed feature bars cleanly into 5 reachable regime states."""
    adx = feature_df["adx_norm_14"].to_numpy(dtype=float) * 100.0
    di_spread = feature_df["di_spread_14"].to_numpy(dtype=float) * 100.0
    stack = feature_df["ema_stack_state"].to_numpy(dtype=float)
    vol_ratio = feature_df["volatility_ratio_14_50"].to_numpy(dtype=float)
    squeeze = feature_df["bb_squeeze_20"].to_numpy(dtype=float)

    labels = np.full(len(feature_df), "RANGING", dtype=object)
    # Volatility extremes take precedence, then directional trend, else ADX < 20 RANGING
    is_high_vol = vol_ratio >= 1.50
    is_low_vol = (squeeze == 1) & (vol_ratio <= 0.75)
    is_bull = (adx >= 20.0) & (di_spread > 0.0) & (stack >= 0)
    is_bear = (adx >= 20.0) & (di_spread < 0.0) & (stack <= 0)

    labels[is_bull] = "TRENDING_BULL"
    labels[is_bear] = "TRENDING_BEAR"
    labels[is_low_vol] = "COMPRESSED"
    labels[is_high_vol] = "HIGH_VOLATILITY"
    return pd.Series(labels, index=feature_df.index, name="regime_v2")


def build_cost_adjusted_targets_v2(
    ohlcv_df: pd.DataFrame,
    feature_df: pd.DataFrame,
    *,
    horizon_bars: int = 3,
    round_trip_cost_bps: float = 12.0,
    natr_barrier_mult: float = 0.25,
) -> pd.DataFrame:
    """Attach canonical {0=SELL, 1=NEUTRAL, 2=BUY} targets strictly using closed future bars.

    Tail `horizon_bars` observations lacking future outcomes are dropped rather than filled.
    """
    if horizon_bars < 1:
        raise ValueError("horizon_bars must be >= 1")

    px = ohlcv_df.copy()
    px["timestamp"] = pd.to_datetime(px["timestamp"], utc=True)
    px = px.sort_values("timestamp").reset_index(drop=True)

    feat = feature_df.copy()
    feat["timestamp"] = pd.to_datetime(feat["timestamp"], utc=True)
    merged = feat.merge(px[["timestamp", "close"]], on="timestamp", how="inner")
    if len(merged) != len(feat):
        raise ValueError("Feature timestamps failed exact 1:1 alignment with closed OHLCV close prices.")

    # Re-index against full sorted px so forward horizon matches contiguous closed bars
    px_lookup = px.reset_index(drop=True)
    ts_to_pos = {ts: idx for idx, ts in enumerate(px_lookup["timestamp"])}

    keep_rows: list[int] = []
    targets: list[int] = []
    net_rets: list[float] = []
    raw_rets: list[float] = []
    label_end_ts: list[pd.Timestamp] = []

    cost_frac = float(round_trip_cost_bps) / 10000.0
    closes = px_lookup["close"].to_numpy(dtype=float)
    timestamps = px_lookup["timestamp"].tolist()

    for f_idx, r in merged.iterrows():
        pos = ts_to_pos.get(r["timestamp"])
        if pos is None or pos + horizon_bars >= len(px_lookup):
            continue  # Unobserved future tail dropped
        c_now = float(closes[pos])
        c_fut = float(closes[pos + horizon_bars])
        gross_ret = (c_fut - c_now) / max(c_now, 1e-12)
        natr_frac = float(r["natr_14"]) / 100.0
        barrier = max(cost_frac * 1.25, natr_barrier_mult * natr_frac)

        # Net return reflects direction; raw stored for economic backtest evaluation
        if gross_ret > barrier:
            lbl = 2  # BUY
        elif gross_ret < -barrier:
            lbl = 0  # SELL
        else:
            lbl = 1  # NEUTRAL

        keep_rows.append(f_idx)
        targets.append(lbl)
        raw_rets.append(gross_ret)
        net_rets.append(max(0.0, abs(gross_ret) - cost_frac) * (1.0 if gross_ret >= 0 else -1.0))
        label_end_ts.append(timestamps[pos + horizon_bars])

    out = merged.iloc[keep_rows].drop(columns=["close"]).reset_index(drop=True)
    out["target_class"] = np.array(targets, dtype=int)
    out["class_mapping_version"] = CLASS_MAPPING_V2_NEURAL
    out["fwd_return_gross"] = np.array(raw_rets, dtype=float)
    out["fwd_return_net"] = np.array(net_rets, dtype=float)
    out["label_end_timestamp"] = pd.to_datetime(label_end_ts, utc=True)
    out["horizon_bars"] = int(horizon_bars)
    out["regime_v2"] = classify_regime_v2(out)
    return out


def compute_label_uniqueness_weights(
    obs_timestamps: pd.Series | list[pd.Timestamp],
    label_end_timestamps: pd.Series | list[pd.Timestamp],
) -> np.ndarray:
    """Compute Lopez-de-Prado average label uniqueness weights inverse to temporal concurrency."""
    starts = pd.to_datetime(obs_timestamps, utc=True).to_numpy(dtype="datetime64[ns]")
    ends = pd.to_datetime(label_end_timestamps, utc=True).to_numpy(dtype="datetime64[ns]")
    n = len(starts)
    if n == 0:
        return np.array([], dtype=float)

    # Discretize overlap events by sweep-line concurrency at each observation timestamp
    # Fast O(N log N) sweep over sorted boundaries
    order = np.argsort(starts)
    sorted_ends = np.sort(ends)
    concurrencies = np.ones(n, dtype=float)

    # Number of active intervals spanning observation i's span: use binary search on starts/ends
    sorted_starts = starts[order]
    for i in range(n):
        s_i = starts[i]
        e_i = ends[i]
        # Intervals overlapping [s_i, e_i] satisfy start_j < e_i AND end_j > s_i
        started_before_end = int(np.searchsorted(sorted_starts, e_i, side="left"))
        ended_before_start = int(np.searchsorted(sorted_ends, s_i, side="right"))
        conc = max(1, started_before_end - ended_before_start)
        concurrencies[i] = float(conc)

    weights = 1.0 / concurrencies
    mean_w = float(np.mean(weights))
    return (weights / mean_w) if mean_w > 0 else np.ones(n, dtype=float)


@dataclass
class PurgedThreeWaySplit:
    train_idx: np.ndarray
    val_idx: np.ndarray
    holdout_idx: np.ndarray
    purged_train_val: int
    purged_val_holdout: int
    embargo_train_val: int
    embargo_val_holdout: int
    cutoff_train_val_utc: str
    cutoff_val_holdout_utc: str


class ChronologicalPurgedSplitterV2:
    """Enforces horizon-overlap purging and embargo across BOTH Train->Val and Val->Holdout."""

    @staticmethod
    def split(
        df: pd.DataFrame,
        *,
        train_ratio: float = 0.60,
        val_ratio: float = 0.20,
        embargo_bars: int = 4,
    ) -> PurgedThreeWaySplit:
        if "timestamp" not in df.columns or "label_end_timestamp" not in df.columns:
            raise LeakageGuardError("DataFrame requires 'timestamp' and 'label_end_timestamp' for causal purging.")

        work = df.sort_values("timestamp").reset_index(drop=True)
        n = len(work)
        if n < 30:
            raise LeakageGuardError(f"Insufficient samples ({n}) for purged 3-way split.")

        ts = pd.to_datetime(work["timestamp"], utc=True)
        ends = pd.to_datetime(work["label_end_timestamp"], utc=True)
        if not ts.is_monotonic_increasing:
            raise LeakageGuardError("Timestamps are not monotonically non-decreasing.")

        train_raw_end = int(n * train_ratio)
        val_raw_start = train_raw_end
        val_raw_end = int(n * (train_ratio + val_ratio))
        holdout_raw_start = val_raw_end

        if val_raw_start <= 0 or holdout_raw_start >= n or val_raw_end <= val_raw_start:
            raise LeakageGuardError("Degenerate partition ratios produced empty split.")

        cutoff_tv = ts.iloc[val_raw_start]
        cutoff_vh = ts.iloc[holdout_raw_start]

        # Purge Train rows whose obs timestamp or label_end_timestamp reaches/overlaps Val cutoff
        train_mask = (np.arange(n) < train_raw_end) & (ts < cutoff_tv) & (ends < cutoff_tv)
        train_idx = np.where(train_mask.to_numpy())[0]
        purged_tv = train_raw_end - len(train_idx)

        # Apply post-Val / post-Train embargo gaps cleanly inside evaluation boundaries
        val_start_emb = val_raw_start + embargo_bars
        holdout_start_emb = holdout_raw_start + embargo_bars

        if val_start_emb >= val_raw_end or holdout_start_emb >= n:
            raise LeakageGuardError("Embargo window consumes entire validation or holdout partition.")

        # Advance holdout_start_emb to complete timestamp boundary so concurrent cross-asset bars stay intact
        holdout_ts_start = ts.iloc[holdout_start_emb]
        holdout_idx = np.where((np.arange(n) >= holdout_start_emb) & (ts >= holdout_ts_start).to_numpy())[0]

        val_start_ts = ts.iloc[val_start_emb]
        val_cutoff_end = ts.iloc[holdout_idx[0]]
        # Purge Validation rows whose obs timestamp or label_end_timestamp reaches/overlaps Holdout start
        val_mask = (
            (np.arange(n) >= val_start_emb)
            & (ts >= val_start_ts)
            & (ts < val_cutoff_end)
            & (ends < val_cutoff_end)
        )
        val_idx = np.where(val_mask.to_numpy())[0]
        purged_vh = int(((np.arange(n) >= val_start_emb) & (np.arange(n) < holdout_start_emb)).sum()) - len(val_idx)

        if len(train_idx) == 0 or len(val_idx) == 0 or len(holdout_idx) == 0:
            raise LeakageGuardError("Purging/embargo resulted in empty partition; refusing unpurged fallback.")

        # Final zero-overlap verification invariants
        if ends.iloc[train_idx].max() >= ts.iloc[val_idx].min():
            raise LeakageGuardError("Leakage check failed: Train label end >= Validation observation start.")
        if ends.iloc[val_idx].max() >= ts.iloc[holdout_idx].min():
            raise LeakageGuardError("Leakage check failed: Validation label end >= Holdout observation start.")

        return PurgedThreeWaySplit(
            train_idx=train_idx,
            val_idx=val_idx,
            holdout_idx=holdout_idx,
            purged_train_val=int(purged_tv),
            purged_val_holdout=int(purged_vh),
            embargo_train_val=int(embargo_bars),
            embargo_val_holdout=int(embargo_bars),
            cutoff_train_val_utc=ts.iloc[val_idx[0]].isoformat(),
            cutoff_val_holdout_utc=ts.iloc[holdout_idx[0]].isoformat(),
        )


@dataclass
class WalkForwardFold:
    fold_id: int
    train_idx: np.ndarray
    val_idx: np.ndarray
    purged_samples: int
    train_end_cutoff_utc: str
    val_start_utc: str
    val_end_utc: str


class PurgedWalkForwardSplitterV2:
    """Expanding chronological walk-forward folds strictly inside Train+Val space (holdout untouched)."""

    @staticmethod
    def build_folds(
        df_dev: pd.DataFrame,
        *,
        n_folds: int = 4,
        min_train_frac: float = 0.40,
        embargo_bars: int = 4,
    ) -> list[WalkForwardFold]:
        work = df_dev.sort_values("timestamp").reset_index(drop=True)
        n = len(work)
        ts = pd.to_datetime(work["timestamp"], utc=True)
        ends = pd.to_datetime(work["label_end_timestamp"], utc=True)

        min_train_n = max(40, int(n * min_train_frac))
        rem = n - min_train_n
        fold_size = rem // n_folds
        if fold_size < 20:
            raise LeakageGuardError(f"Insufficient development samples ({n}) for {n_folds} walk-forward folds.")

        folds: list[WalkForwardFold] = []
        for k in range(n_folds):
            raw_val_start = min_train_n + k * fold_size
            val_start = raw_val_start + embargo_bars
            val_end = min(n, raw_val_start + fold_size)
            if val_end - val_start < 10:
                continue
            cutoff = ts.iloc[val_start]
            train_mask = (np.arange(n) < raw_val_start) & (ts < cutoff) & (ends < cutoff)
            train_idx = np.where(train_mask.to_numpy())[0]
            val_idx = np.arange(val_start, val_end)
            if len(train_idx) == 0:
                continue
            assert ends.iloc[train_idx].max() < ts.iloc[val_idx].min()
            folds.append(
                WalkForwardFold(
                    fold_id=k + 1,
                    train_idx=train_idx,
                    val_idx=val_idx,
                    purged_samples=int(raw_val_start - len(train_idx)),
                    train_end_cutoff_utc=ts.iloc[train_idx[-1]].isoformat(),
                    val_start_utc=ts.iloc[val_idx[0]].isoformat(),
                    val_end_utc=ts.iloc[val_idx[-1]].isoformat(),
                )
            )
        if not folds:
            raise LeakageGuardError("Failed to generate any valid purged walk-forward folds.")
        return folds


def build_sequence_windows(
    X_scaled: np.ndarray,
    df_meta: pd.DataFrame,
    *,
    seq_len: int,
    max_gap_seconds: float,
    symbol_col: str = "canonical_symbol",
) -> tuple[np.ndarray, np.ndarray]:
    """Slice strictly contiguous, single-instrument closed-bar sequences (N_seq, seq_len, F).

    Refuses to bridge instrument changes or missing candle gaps exceeding max_gap_seconds.
    Returns (X_seq, target_row_indices).
    """
    if len(X_scaled) != len(df_meta):
        raise ValueError("Feature array length mismatch with metadata DataFrame.")
    if seq_len < 2:
        raise ValueError("seq_len must be >= 2.")

    ts_all = pd.to_datetime(df_meta["timestamp"], utc=True).to_numpy(dtype="datetime64[s]")
    syms_all = df_meta[symbol_col].astype(str).to_numpy() if symbol_col in df_meta.columns else np.array(["SINGLE"] * len(df_meta))
    max_gap = np.timedelta64(int(max_gap_seconds), "s")

    windows: list[np.ndarray] = []
    row_indices: list[int] = []

    # Group strictly per instrument while tracking exact original row indices back to df_meta
    for sym in sorted(set(syms_all.tolist())):
        sym_pos = np.where(syms_all == sym)[0]
        if len(sym_pos) < seq_len:
            continue
        sym_pos = sym_pos[np.argsort(ts_all[sym_pos], kind="mergesort")]
        sym_ts = ts_all[sym_pos]

        run_start = 0
        for i in range(1, len(sym_pos) + 1):
            break_run = i == len(sym_pos) or (sym_ts[i] - sym_ts[i - 1]) > max_gap
            if break_run:
                for end_k in range(run_start + seq_len - 1, i):
                    win_pos = sym_pos[end_k - seq_len + 1 : end_k + 1]
                    windows.append(X_scaled[win_pos])
                    row_indices.append(int(sym_pos[end_k]))
                run_start = i

    if not windows:
        return np.empty((0, seq_len, X_scaled.shape[1]), dtype=np.float32), np.empty(0, dtype=int)

    order = np.argsort(row_indices, kind="mergesort")
    return np.stack([windows[j] for j in order], axis=0).astype(np.float32), np.array([row_indices[j] for j in order], dtype=int)


def audit_dataset_sufficiency(df: pd.DataFrame, *, market: str, timeframe: str) -> dict[str, Any]:
    """Compute effective independent sample size N_eff via autocorrelation DEFF and regime coverage."""
    n = len(df)
    if n < 20:
        return {
            "market": market,
            "timeframe": timeframe,
            "raw_samples": n,
            "effective_samples_n_eff": 0.0,
            "deff": float("inf"),
            "calendar_days": 0.0,
            "readiness": "NOT READY",
        }

    ts = pd.to_datetime(df["timestamp"], utc=True)
    cal_days = max(0.0, (ts.max() - ts.min()).total_seconds() / 86400.0)
    rets = pd.to_numeric(df.get("fwd_return_gross", pd.Series(np.zeros(n))), errors="coerce").fillna(0.0).to_numpy(dtype=float)

    # Estimate design effect DEFF = 1 + 2 * sum_{k=1..max_lag} max(0, rho_k)
    max_lag = min(24, max(2, n // 20))
    centered = rets - np.mean(rets)
    var = float(np.dot(centered, centered))
    sum_pos_rho = 0.0
    if var > 1e-18:
        for lag in range(1, max_lag + 1):
            cov = float(np.dot(centered[:-lag], centered[lag:]))
            rho = cov / var
            if rho <= 0.0:
                break
            sum_pos_rho += rho

    deff = 1.0 + 2.0 * sum_pos_rho
    # Account for cross-instrument contemporaneous overlap if multiple symbols present
    n_syms = int(df["canonical_symbol"].nunique()) if "canonical_symbol" in df.columns else 1
    unique_ts = int(ts.nunique())
    cross_corr_factor = max(1.0, (n / max(1, unique_ts)) ** 0.5) if n_syms > 1 else 1.0
    total_deff = deff * cross_corr_factor
    n_eff = float(n) / max(1.0, total_deff)

    reg_counts = df["regime_v2"].value_counts().to_dict() if "regime_v2" in df.columns else {}
    cls_counts = df["target_class"].value_counts().to_dict() if "target_class" in df.columns else {}

    mlp_ready = n_eff >= 800.0 and cal_days >= 14.0 and len(cls_counts) >= 2
    seq_ready = n_eff >= 3000.0 and cal_days >= 180.0 and len(reg_counts) >= 3
    tf_ready = n_eff >= 10000.0 and cal_days >= 365.0 and len(reg_counts) >= 4

    return {
        "market": market,
        "timeframe": timeframe,
        "symbols": int(n_syms),
        "raw_samples": int(n),
        "unique_timestamps": int(unique_ts),
        "calendar_days": round(cal_days, 2),
        "autocorr_deff": round(deff, 3),
        "total_deff": round(total_deff, 3),
        "effective_samples_n_eff": round(n_eff, 1),
        "regime_counts": {str(k): int(v) for k, v in reg_counts.items()},
        "class_counts": {str(k): int(v) for k, v in cls_counts.items()},
        "eligibility": {
            "MLP": "READY" if mlp_ready else "INSUFFICIENT",
            "TCN_GRU": "READY" if seq_ready else "DEFER_INSUFFICIENT_SPAN",
            "LSTM_TRANSFORMER": "READY" if tf_ready else "DEFER_INSUFFICIENT_CORPUS",
        },
    }
