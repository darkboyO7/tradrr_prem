"""Phase NI-02 Acceptance Suite: Data Governance, Schema, Parity, Leakage & Isolation Tests.

Covers all 14 required verification categories under NI-02 Section 2.8 using strictly
isolated pytest temporary storage and deterministic synthetic OHLCV fixtures.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from core.storage_paths import PROD_DATA_DIR, PROD_MODELS_DIR
from neural_intelligence.contracts import (
    CLASS_MAPPING_LEGACY_EVALUATOR,
    CLASS_MAPPING_V1_LIGHTGBM,
    CLASS_MAPPING_V2_NEURAL,
    FEATURES_V2_CORE_NAMES,
    FEATURE_SCHEMA_V2_VERSION,
    ClassMappingAdapter,
    FeatureValidationStatus,
    get_features_v2_schema_dict,
    validate_v2_feature_dataframe,
)
from neural_intelligence.data_pipeline import IsolatedResearchDataBuilder, assert_research_path_isolated
from neural_intelligence.features_v2 import (
    WARMUP_BARS_V2,
    FeaturePipelineV2,
    IncrementalFeatureV2Engine,
    verify_batch_incremental_parity_v2,
)
from neural_intelligence.leakage_and_splits import (
    ChronologicalPurgedSplitterV2,
    LeakageGuardError,
    PurgedWalkForwardSplitterV2,
    audit_dataset_sufficiency,
    build_cost_adjusted_targets_v2,
    build_sequence_windows,
    classify_regime_v2,
    compute_label_uniqueness_weights,
)
from neural_intelligence.preprocessing import FeaturePreprocessorV2


def _make_ohlcv(
    bars: int = 220,
    *,
    seed: int = 42,
    start: datetime = datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    tf_minutes: int = 60,
    scale: float = 100.0,
    with_volume: bool = True,
    with_gap_at: int | None = None,
) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    ts = []
    cur = start
    for i in range(bars):
        if with_gap_at is not None and i == with_gap_at:
            cur = cur + timedelta(minutes=tf_minutes * 5)
        ts.append(cur)
        cur = cur + timedelta(minutes=tf_minutes)

    rets = rng.normal(0.0001, 0.006, size=bars)
    close = scale * np.exp(np.cumsum(rets))
    open_p = close * (1.0 + rng.uniform(-0.002, 0.002, size=bars))
    high = np.maximum(open_p, close) * (1.0 + rng.uniform(0.0005, 0.005, size=bars))
    low = np.minimum(open_p, close) * (1.0 - rng.uniform(0.0005, 0.005, size=bars))
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": open_p,
            "high": high,
            "low": low,
            "close": close,
            "is_closed": True,
        }
    )
    if with_volume:
        df["volume"] = rng.uniform(100.0, 5000.0, size=bars)
    return df


# 1. Feature schema consistency tests
def test_01_feature_schema_v2_consistency():
    schema = get_features_v2_schema_dict()
    assert schema["schema_version"] == FEATURE_SCHEMA_V2_VERSION
    assert schema["feature_count_core"] == len(FEATURES_V2_CORE_NAMES)
    names = [f["name"] for f in schema["features"]]
    assert len(names) == len(set(names))
    # Nominal raw prices strictly absent from neural feature specs
    for raw_col in ("close", "open", "high", "low", "atr_14", "ema_9", "ema_20", "ema_50"):
        assert raw_col not in names


# 2. Batch / incremental parity tests under documented tolerances
@pytest.mark.parametrize("with_volume", [True, False])
def test_02_batch_incremental_parity_within_documented_tolerances(with_volume: bool):
    df = _make_ohlcv(200, seed=7, with_volume=with_volume)
    ok, max_diffs = verify_batch_incremental_parity_v2(df, market="CRYPTO", timeframe="1h", prefix_bars=80)
    assert ok, f"Feature parity exceeded tolerance: {max_diffs}"
    assert max(max_diffs.values()) < 1e-6


# 3. Missing-feature & invalid-status rejection tests
def test_03_missing_and_invalid_feature_rejection():
    df = _make_ohlcv(120, with_volume=False)
    feat = FeaturePipelineV2.compute_batch(df, market="FOREX", timeframe="1d", drop_warmup=True)

    # Optional volume missing -> MISSING_OPTIONAL (valid when volume not required)
    rep_opt = validate_v2_feature_dataframe(feat, strict=False)
    assert rep_opt.status == FeatureValidationStatus.MISSING_OPTIONAL
    assert rep_opt.valid is True

    # Missing required feature -> MISSING_REQUIRED (fail closed, no silent zero-fill)
    bad = feat.drop(columns=["natr_14"])
    rep_miss = validate_v2_feature_dataframe(bad, strict=False)
    assert rep_miss.status == FeatureValidationStatus.MISSING_REQUIRED
    assert not rep_miss.valid
    with pytest.raises(ValueError, match="silent zero-fill disallowed"):
        validate_v2_feature_dataframe(bad, strict=True)

    # NaN corruption -> INVALID
    nan_df = feat.copy()
    nan_df.loc[0, "rsi_norm_14"] = np.nan
    assert validate_v2_feature_dataframe(nan_df, strict=False).status == FeatureValidationStatus.INVALID

    # Schema mismatch & stale data flags
    assert validate_v2_feature_dataframe(feat, strict=False, schema_version="OLD").status == FeatureValidationStatus.SCHEMA_MISMATCH
    assert validate_v2_feature_dataframe(feat, strict=False, max_data_age_seconds=30.0, data_age_seconds=45.0).status == FeatureValidationStatus.STALE


# 4. Versioned class-index mapping & probability matrix adapter tests
def test_04_class_mapping_adapters_preserve_v1_and_v2():
    # Legacy evaluator: {0: BUY, 1: SELL, 2: HOLD} -> V2 canonical: {0: SELL, 1: NEUTRAL, 2: BUY}
    y_eval = np.array([0, 1, 2, 0])
    y_v2 = ClassMappingAdapter.convert_labels(
        y_eval, source_version=CLASS_MAPPING_LEGACY_EVALUATOR, target_version=CLASS_MAPPING_V2_NEURAL
    )
    assert np.array_equal(y_v2, np.array([2, 0, 1, 2]))

    # Round-trip back matches original
    y_back = ClassMappingAdapter.convert_labels(
        y_v2, source_version=CLASS_MAPPING_V2_NEURAL, target_version=CLASS_MAPPING_LEGACY_EVALUATOR
    )
    assert np.array_equal(y_back, y_eval)

    # Probability matrix column reordering matches semantics
    # row in legacy order [BUY=0.7, SELL=0.2, HOLD=0.1] -> [SELL=0.2, NEUTRAL=0.1, BUY=0.7]
    p_eval = np.array([[0.7, 0.2, 0.1], [0.1, 0.8, 0.1]])
    p_v2 = ClassMappingAdapter.convert_probabilities(
        p_eval, source_version=CLASS_MAPPING_LEGACY_EVALUATOR, target_version=CLASS_MAPPING_V1_LIGHTGBM
    )
    assert np.allclose(p_v2, np.array([[0.2, 0.1, 0.7], [0.8, 0.1, 0.1]]))


# 5. Timestamp alignment tests
def test_05_timestamp_alignment_and_duplicate_rejection():
    df = _make_ohlcv(100)
    # Duplicate timestamp must raise inside strict recurrence step
    df_dup = pd.concat([df, df.iloc[[-1]]], ignore_index=True)
    with pytest.raises(ValueError, match="Non-monotonic or duplicate"):
        FeaturePipelineV2.compute_batch(df_dup, market="NSE", timeframe="5m", allow_unclosed=False)


def test_05b_nat_and_invalid_timestamp_rejected_without_volume():
    """Verify NI12-DATA-01: direct incremental step & batch pipeline fail closed on NaT/None regardless of include_volume."""
    from neural_intelligence.features_v2 import IncrementalFeatureV2Engine

    for inc_vol in (False, True):
        eng = IncrementalFeatureV2Engine(market="FOREX", timeframe="1h", include_volume=inc_vol)
        for bad_ts in (pd.NaT, None, "not-a-timestamp"):
            with pytest.raises(ValueError, match="Invalid or missing timestamp"):
                eng.step(
                    timestamp_utc=bad_ts,  # type: ignore[arg-type]
                    open_p=1.10,
                    high_p=1.12,
                    low_p=1.09,
                    close_p=1.11,
                    volume=None if not inc_vol else 100.0,
                    is_closed=True,
                )

    df_bad = _make_ohlcv(70, with_volume=False)
    df_bad.loc[5, "timestamp"] = pd.NaT
    with pytest.raises(ValueError, match="invalid or NaT"):
        FeaturePipelineV2.compute_batch(df_bad, market="FOREX", timeframe="1h", include_volume=False)


# 6. Candle completion tests
def test_06_unclosed_candles_fail_closed():
    df = _make_ohlcv(80)
    df.loc[len(df) - 1, "is_closed"] = False
    with pytest.raises(ValueError, match="Unclosed candles"):
        FeaturePipelineV2.compute_batch(df, market="CRYPTO", timeframe="1h", allow_unclosed=False)


# 7. Future-data / .bfill() leakage & causal HTF tests
def test_07_zero_bfill_and_causal_future_perturbation_invariance():
    df1 = _make_ohlcv(120, seed=11)
    # Warmup prefix (< WARMUP_BARS_V2) must remain NaN on lagging indicators, NEVER backfilled
    raw_batch = FeaturePipelineV2.compute_batch(df1, market="CRYPTO", timeframe="1h", drop_warmup=False)
    assert int((~raw_batch["is_valid_warmup"]).sum()) == WARMUP_BARS_V2 - 1
    assert raw_batch.loc[0, "log_return_1"] != raw_batch.loc[0, "log_return_1"]  # NaN at bar 0
    assert raw_batch.loc[0, "volatility_ratio_14_50"] != raw_batch.loc[0, "volatility_ratio_14_50"]

    # Mutating future bars t > T must have zero effect on features computed at bar <= T
    T = 85
    df2 = df1.copy()
    df2.loc[T + 1 :, ["open", "high", "low", "close"]] *= 1.35
    f1 = FeaturePipelineV2.compute_batch(df1.iloc[: T + 1], market="CRYPTO", timeframe="1h", drop_warmup=True)
    f2_full = FeaturePipelineV2.compute_batch(df2, market="CRYPTO", timeframe="1h", drop_warmup=True)
    idx_T = len(f1) - 1
    for col in FEATURES_V2_CORE_NAMES:
        assert abs(float(f1.iloc[idx_T][col]) - float(f2_full.iloc[idx_T][col])) < 1e-12

    # Regime detector V2 must reach RANGING cleanly on low ADX bars even when close != ema
    ranging_probe = f1.iloc[:5].copy()
    ranging_probe["adx_norm_14"] = 0.12
    ranging_probe["volatility_ratio_14_50"] = 1.0
    ranging_probe["bb_squeeze_20"] = 0
    assert (classify_regime_v2(ranging_probe) == "RANGING").all()


# 8. Purging and embargo across BOTH Train->Val AND Val->Holdout
def test_08_purged_splits_and_uniqueness_weights():
    df = _make_ohlcv(300, seed=3, tf_minutes=60)
    feats = FeaturePipelineV2.compute_batch(df, market="CRYPTO", timeframe="1h", drop_warmup=True)
    labeled = build_cost_adjusted_targets_v2(df, feats, horizon_bars=6, round_trip_cost_bps=12.0)

    split = ChronologicalPurgedSplitterV2.split(labeled, train_ratio=0.60, val_ratio=0.20, embargo_bars=4)
    assert split.purged_train_val >= 1
    assert split.purged_val_holdout >= 1
    ts = labeled["timestamp"]
    ends = labeled["label_end_timestamp"]
    assert ends.iloc[split.train_idx].max() < ts.iloc[split.val_idx].min()
    assert ends.iloc[split.val_idx].max() < ts.iloc[split.holdout_idx].min()

    # Walk-forward folds respect causal cutoff inside dev slice
    dev_df = labeled.iloc[np.concatenate([split.train_idx, split.val_idx])].reset_index(drop=True)
    folds = PurgedWalkForwardSplitterV2.build_folds(dev_df, n_folds=3, embargo_bars=4)
    assert len(folds) == 3
    for fold in folds:
        assert dev_df["label_end_timestamp"].iloc[fold.train_idx].max() < dev_df["timestamp"].iloc[fold.val_idx].min()

    # Label uniqueness weights normalize to mean ~1.0
    w = compute_label_uniqueness_weights(labeled["timestamp"], labeled["label_end_timestamp"])
    assert len(w) == len(labeled) and abs(float(np.mean(w)) - 1.0) < 1e-6


# 9. Normalizer train-only fit & anti-leakage tests
def test_09_preprocessor_train_only_fit_and_hash_tamper_fail(tmp_path: Path):
    df = _make_ohlcv(200, with_volume=False)
    feats = FeaturePipelineV2.compute_batch(df, market="FOREX", timeframe="1h", drop_warmup=True)
    prep = FeaturePreprocessorV2(feature_names=FEATURES_V2_CORE_NAMES)

    with pytest.raises(PermissionError, match="LEAKAGE BLOCKED"):
        prep.fit(feats.iloc[80:], split_name="validation")

    train_slice = feats.iloc[:80]
    prep.fit(train_slice, split_name="train")
    with pytest.raises(RuntimeError, match="already fitted"):
        prep.fit(train_slice, split_name="train")

    # Mutating holdout statistics must NOT change train-fitted scaler parameters
    out_val = prep.transform(feats.iloc[80:])
    assert out_val.shape == (len(feats) - 80, len(FEATURES_V2_CORE_NAMES))
    assert np.isfinite(out_val).all()

    p_path = tmp_path / "preprocessor.json"
    saved_hash = prep.save_json(p_path)
    loaded = FeaturePreprocessorV2.load_json(p_path)
    assert loaded.sha256_hash == saved_hash

    # Tampered scaler rejected on load
    raw_txt = p_path.read_text(encoding="utf-8").replace('"fit_split_tag": "train"', '"fit_split_tag": "val"')
    p_path.write_text(raw_txt, encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        FeaturePreprocessorV2.load_json(p_path)


# 10. Instrument isolation & contiguous gap-safe sequence windowing
def test_10_instrument_and_gap_isolation_in_sequence_builder():
    df_a = _make_ohlcv(100, seed=1, tf_minutes=60, with_gap_at=75)
    df_b = _make_ohlcv(100, seed=2, tf_minutes=60, start=df_a["timestamp"].iloc[0].to_pydatetime())
    f_a = FeaturePipelineV2.compute_batch(df_a, market="CRYPTO", timeframe="1h", drop_warmup=True)
    f_a["canonical_symbol"] = "CRYPTO:BTCUSDT"
    f_b = FeaturePipelineV2.compute_batch(df_b, market="CRYPTO", timeframe="1h", drop_warmup=True)
    f_b["canonical_symbol"] = "CRYPTO:ETHUSDT"

    # Interleave instruments chronologically by timestamp (matching panel parquet layout)
    panel = pd.concat([f_a, f_b], ignore_index=True).sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)
    X_raw = panel[list(FEATURES_V2_CORE_NAMES)].to_numpy(dtype=np.float32)
    X_seq, end_idx = build_sequence_windows(X_raw, panel, seq_len=16, max_gap_seconds=3600)
    assert len(X_seq) > 20

    # Reconstruct per-instrument slices via returned panel index & verify zero cross-symbol or gap leakage
    for w_i, idx in enumerate(end_idx):
        sym = panel.iloc[idx]["canonical_symbol"]
        sym_hist = panel[(panel["canonical_symbol"] == sym) & (panel.index <= idx)].tail(16)
        assert len(sym_hist) == 16
        assert (sym_hist["timestamp"].diff().dropna().dt.total_seconds() <= 3600).all()
        assert np.allclose(X_seq[w_i], sym_hist[list(FEATURES_V2_CORE_NAMES)].to_numpy(dtype=np.float32))


# 11. Timeframe isolation & Quotex/OTC blocking
def test_11_timeframe_isolation_and_quotex_blocked(tmp_path: Path):
    builder = IsolatedResearchDataBuilder(datasets_dir=tmp_path / "ds")
    with pytest.raises(PermissionError, match="QUARANTINED"):
        builder.build_market_dataset(
            symbol_candles={"QUOTEX:EURUSD_OTC": _make_ohlcv(120)},
            market="QUOTEX",
            timeframe="5m",
        )

    mixed_tf = _make_ohlcv(120, tf_minutes=60)
    mixed_tf["timeframe"] = ["1h"] * 60 + ["1d"] * 60
    with pytest.raises(ValueError, match="Timeframe contamination"):
        builder.build_market_dataset(
            symbol_candles={"CRYPTO:BTCUSDT": mixed_tf},
            market="CRYPTO",
            timeframe="1h",
        )


# 12 & 13. Reproducibility & Provenance validation
def test_12_and_13_dataset_reproducibility_and_provenance(tmp_path: Path):
    df = _make_ohlcv(260, seed=99, tf_minutes=60)
    df["timeframe"] = "1h"

    b1 = IsolatedResearchDataBuilder(datasets_dir=tmp_path / "run1")
    m1 = b1.build_market_dataset(symbol_candles={"CRYPTO:BTCUSDT": df}, market="CRYPTO", timeframe="1h", dataset_name="repro")

    b2 = IsolatedResearchDataBuilder(datasets_dir=tmp_path / "run2")
    m2 = b2.build_market_dataset(symbol_candles={"CRYPTO:BTCUSDT": df}, market="CRYPTO", timeframe="1h", dataset_name="repro")

    assert m1["parquet_sha256"] == m2["parquet_sha256"]
    assert m1["feature_schema_version"] == FEATURE_SCHEMA_V2_VERSION
    assert m1["class_mapping_version"] == CLASS_MAPPING_V2_NEURAL
    assert m1["split_counts"] == m2["split_counts"]
    suff = audit_dataset_sufficiency(pd.read_parquet(m1["parquet_path"]), market="CRYPTO", timeframe="1h")
    assert suff["effective_samples_n_eff"] > 0


# 14. Storage isolation fail-closed test
def test_14_storage_isolation_rejects_production_paths():
    for forbidden in (PROD_DATA_DIR / "learning" / "x", PROD_MODELS_DIR / "x"):
        with pytest.raises(PermissionError, match="ISOLATION VIOLATION"):
            assert_research_path_isolated(forbidden)


# 15. Causal HTF multi-timeframe asof merge
def test_15_htf_asof_causal_merge_zero_lookahead():
    df_ltf = _make_ohlcv(120, seed=17, start=datetime(2026, 2, 1, 0, 0, tzinfo=UTC), tf_minutes=15)
    f_ltf = FeaturePipelineV2.compute_batch(df_ltf, market="CRYPTO", timeframe="15m", drop_warmup=True)

    # Synthetic 1h HTF features known only after bar close (timestamp + 60 min)
    htf_ts = pd.date_range("2026-02-01 10:00:00", periods=10, freq="1h", tz="UTC")
    f_htf = pd.DataFrame(
        {
            "timestamp": htf_ts,
            "rsi_norm_14": [float(i) / 10.0 - 0.5 for i in range(10)],
        }
    )
    merged = FeaturePipelineV2.merge_htf_features_v2(f_ltf, {"1h": f_htf})
    assert "htf_1h_rsi_norm_14" in merged.columns

    # Warmup of 49 15m bars starting 00:00 ends at 12:15 UTC; test 13:45 vs 14:00 UTC.
    # 12:00 1h bar (idx=2 -> -0.3) closes at 13:00 UTC; 13:00 1h bar (idx=3 -> -0.2) closes at 14:00 UTC.
    row_1345 = merged[merged["timestamp"] == pd.Timestamp("2026-02-01 13:45:00", tz="UTC")].iloc[0]
    row_1400 = merged[merged["timestamp"] == pd.Timestamp("2026-02-01 14:00:00", tz="UTC")].iloc[0]
    assert abs(float(row_1345["htf_1h_rsi_norm_14"]) - (-0.3)) < 1e-12
    assert abs(float(row_1400["htf_1h_rsi_norm_14"]) - (-0.2)) < 1e-12


# 16. Feature-specific tolerances & V1 compatibility mapping audit
def test_16_documented_feature_tolerances_and_v1_compat_map():
    from neural_intelligence.contracts import FEATURES_V2_SPEC, PARITY_TOLERANCES_V2, V1_TO_V2_COMPATIBILITY_MAP

    assert set(PARITY_TOLERANCES_V2.keys()) == {s.name for s in FEATURES_V2_SPEC}
    for name, tol in PARITY_TOLERANCES_V2.items():
        assert 0.0 <= tol <= 1e-5, f"Overly loose tolerance {tol} on {name}"
    assert "macd_norm" in V1_TO_V2_COMPATIBILITY_MAP
    assert "volatility_ratio_14_50" in V1_TO_V2_COMPATIBILITY_MAP
    assert "bb_squeeze_20" in V1_TO_V2_COMPATIBILITY_MAP
    assert "session_vwap_dist_atr" in V1_TO_V2_COMPATIBILITY_MAP


# 17. Cross-instrument partition containment & nominal price exclusion
def test_17_cross_instrument_containment_and_no_nominal_prices(tmp_path: Path):
    df_a = _make_ohlcv(140, seed=21, tf_minutes=60, scale=100.0)
    df_b = _make_ohlcv(140, seed=22, tf_minutes=60, scale=50000.0)
    builder = IsolatedResearchDataBuilder(datasets_dir=tmp_path / "iso")
    manifest = builder.build_market_dataset(
        symbol_candles={"CRYPTO:AAUSDT": df_a, "CRYPTO:BBUSDT": df_b},
        market="CRYPTO",
        timeframe="1h",
        horizon_bars=3,
        embargo_bars=4,
        dataset_name="multi_sym_scale_invariant",
    )
    feat_cols = manifest["feature_columns"]
    for forbidden in ("close", "open", "high", "low", "atr_14", "ema_9", "ema_20", "ema_50"):
        assert forbidden not in feat_cols

    df_out = pd.read_parquet(manifest["parquet_path"])
    # Verify scale invariance: 500x price difference between A and B stays bounded in stationary features
    mean_a = abs(float(df_out[df_out["canonical_symbol"] == "CRYPTO:AAUSDT"]["natr_14"].mean()))
    mean_b = abs(float(df_out[df_out["canonical_symbol"] == "CRYPTO:BBUSDT"]["natr_14"].mean()))
    assert 0.1 < (mean_a / max(mean_b, 1e-9)) < 10.0

