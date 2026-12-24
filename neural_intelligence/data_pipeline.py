"""Isolated Research Dataset Builder & Provenance Registry (NI-02).

Builds market-isolated, leakage-free Parquet datasets + SHA-256 manifests
exclusively inside isolated research/temp roots (never production data/models).
Permanently excludes Quotex and OTC proxy instruments from training tracks.
"""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.storage_paths import (
    PROD_DATA_DIR,
    PROD_LOGS_DIR,
    PROD_MODELS_DIR,
    assert_isolated_storage_write,
    is_subpath_of,
    resolve_default_research_root,
)
from neural_intelligence.contracts import (
    CLASS_MAPPING_V2_NEURAL,
    FEATURES_V2_CORE_NAMES,
    FEATURES_V2_OPTIONAL_VOLUME_NAMES,
    FEATURE_SCHEMA_V2_VERSION,
)
from neural_intelligence.features_v2 import FeaturePipelineV2, parse_timeframe_minutes
from neural_intelligence.leakage_and_splits import (
    ChronologicalPurgedSplitterV2,
    audit_dataset_sufficiency,
    build_cost_adjusted_targets_v2,
    compute_label_uniqueness_weights,
)

DEFAULT_RESEARCH_ROOT = resolve_default_research_root()
QUARANTINED_MARKETS = frozenset({"QUOTEX", "BINARY", "OTC"})


def assert_research_path_isolated(target_path: Path | str) -> Path:
    """Fail closed if any dataset write targets production repo directories."""
    p = Path(target_path).resolve()
    for blocked in (PROD_DATA_DIR, PROD_LOGS_DIR, PROD_MODELS_DIR):
        if is_subpath_of(p, blocked):
            raise PermissionError(
                f"ISOLATION VIOLATION: Research output path '{p}' falls inside production root '{blocked}'."
            )
    assert_isolated_storage_write(p)
    return p


class IsolatedResearchDataBuilder:
    """Builds versioned Parquet datasets strictly per market and timeframe."""

    def __init__(self, datasets_dir: Path | str | None = None) -> None:
        base = Path(datasets_dir) if datasets_dir is not None else (DEFAULT_RESEARCH_ROOT / "datasets" / "processed")
        self.datasets_dir = assert_research_path_isolated(base)
        self.datasets_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_market_and_symbol(market: str, symbol: str) -> tuple[str, str]:
        mkt = str(market).strip().upper()
        sym = str(symbol).strip().upper()
        if mkt in QUARANTINED_MARKETS or sym.startswith("QUOTEX:") or "_OTC" in sym or sym.endswith("_QX"):
            raise PermissionError(
                f"QUARANTINED INSTRUMENT BLOCKED: Market='{mkt}', Symbol='{sym}' prohibited from neural datasets."
            )
        if mkt not in ("NSE", "BSE", "FOREX", "CRYPTO"):
            raise ValueError(f"Unsupported isolated market track '{mkt}'.")
        return mkt, sym

    def build_market_dataset(
        self,
        *,
        symbol_candles: dict[str, pd.DataFrame],
        market: str,
        timeframe: str,
        horizon_bars: int = 3,
        round_trip_cost_bps: float = 12.0,
        natr_barrier_mult: float = 0.25,
        embargo_bars: int = 4,
        dataset_name: str | None = None,
        provenance_source: str = "PUBLIC_HISTORICAL",
    ) -> dict[str, Any]:
        """Construct market-isolated Parquet dataset from per-symbol closed OHLCV tables."""
        mkt_norm = str(market).strip().upper()
        tf_norm = str(timeframe).strip().lower()
        tf_secs = parse_timeframe_minutes(tf_norm) * 60

        per_symbol_frames: list[pd.DataFrame] = []
        provenance_per_symbol: dict[str, dict[str, Any]] = {}

        for raw_sym, raw_df in sorted(symbol_candles.items()):
            mkt_chk, canon_sym = self._validate_market_and_symbol(mkt_norm, raw_sym)
            if raw_df.empty:
                continue

            df_sym = raw_df.copy()
            df_sym["timestamp"] = pd.to_datetime(df_sym["timestamp"], utc=True)
            df_sym = df_sym.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)

            if "timeframe" in df_sym.columns:
                unique_tfs = set(df_sym["timeframe"].astype(str).str.lower().unique())
                if unique_tfs != {tf_norm}:
                    raise ValueError(
                        f"Timeframe contamination in '{canon_sym}': expected '{tf_norm}', got {sorted(unique_tfs)}"
                    )

            # Enforce interval cadence lower bound (no sub-interval rows slipped in)
            if len(df_sym) >= 2:
                deltas = df_sym["timestamp"].diff().dropna().dt.total_seconds()
                if (deltas < tf_secs * 0.90).any():
                    raise ValueError(
                        f"Interval violation in '{canon_sym}': minimum delta {deltas.min():.1f}s < {tf_secs * 0.90:.1f}s"
                    )

            has_vol = "volume" in df_sym.columns and pd.to_numeric(df_sym["volume"], errors="coerce").fillna(0.0).gt(0).any()
            feat_df = FeaturePipelineV2.compute_batch(
                df_sym,
                market=mkt_chk,
                timeframe=tf_norm,
                include_volume=bool(has_vol),
                drop_warmup=True,
                allow_unclosed=False,
            )
            if feat_df.empty:
                continue

            FeaturePipelineV2.validate(feat_df, require_volume_features=bool(has_vol), strict=True)
            labeled_df = build_cost_adjusted_targets_v2(
                df_sym,
                feat_df,
                horizon_bars=horizon_bars,
                round_trip_cost_bps=round_trip_cost_bps,
                natr_barrier_mult=natr_barrier_mult,
            )
            if labeled_df.empty:
                continue

            labeled_df["canonical_symbol"] = canon_sym
            labeled_df["market"] = mkt_chk
            labeled_df["timeframe"] = tf_norm
            labeled_df["provenance"] = provenance_source
            per_symbol_frames.append(labeled_df)
            provenance_per_symbol[canon_sym] = {
                "raw_bars": int(len(df_sym)),
                "usable_rows": int(len(labeled_df)),
                "start_utc": labeled_df["timestamp"].min().isoformat(),
                "end_utc": labeled_df["timestamp"].max().isoformat(),
                "has_volume": bool(has_vol),
            }

        if not per_symbol_frames:
            raise ValueError(f"No usable closed observations remained for market={mkt_norm}, tf={tf_norm}.")

        # Concatenate and sort deterministically across panel by (timestamp, canonical_symbol)
        combined = pd.concat(per_symbol_frames, ignore_index=True)
        combined = combined.sort_values(["timestamp", "canonical_symbol"]).reset_index(drop=True)
        combined["sample_weight_uniqueness"] = compute_label_uniqueness_weights(
            combined["timestamp"], combined["label_end_timestamp"]
        )

        # Verify zero market contamination
        assert set(combined["market"].unique()) == {mkt_norm}

        # Chronological purged split audit & assignment
        split_res = ChronologicalPurgedSplitterV2.split(
            combined, train_ratio=0.60, val_ratio=0.20, embargo_bars=embargo_bars
        )
        split_tags = np.full(len(combined), "PURGED_OR_EMBARGO", dtype=object)
        split_tags[split_res.train_idx] = "TRAIN"
        split_tags[split_res.val_idx] = "VALIDATION"
        split_tags[split_res.holdout_idx] = "HOLDOUT"
        combined["split"] = split_tags

        sufficiency = audit_dataset_sufficiency(combined, market=mkt_norm, timeframe=tf_norm)
        feature_cols = [
            c for c in list(FEATURES_V2_CORE_NAMES) + list(FEATURES_V2_OPTIONAL_VOLUME_NAMES) if c in combined.columns
        ]

        ds_tag = dataset_name or f"{mkt_norm.lower()}_{tf_norm}_h{horizon_bars}"
        out_parquet = self.datasets_dir / f"{ds_tag}.parquet"
        out_manifest = self.datasets_dir / f"{ds_tag}_manifest.json"
        assert_research_path_isolated(out_parquet)
        assert_research_path_isolated(out_manifest)

        combined.to_parquet(out_parquet, index=False, engine="pyarrow")
        parquet_sha256 = hashlib.sha256(out_parquet.read_bytes()).hexdigest()

        manifest = {
            "dataset_id": ds_tag,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "parquet_path": str(out_parquet),
            "parquet_sha256": parquet_sha256,
            "market": mkt_norm,
            "timeframe": tf_norm,
            "horizon_bars": int(horizon_bars),
            "round_trip_cost_bps": float(round_trip_cost_bps),
            "feature_schema_version": FEATURE_SCHEMA_V2_VERSION,
            "class_mapping_version": CLASS_MAPPING_V2_NEURAL,
            "feature_columns": feature_cols,
            "total_rows": int(len(combined)),
            "split_counts": {
                "train": int(len(split_res.train_idx)),
                "validation": int(len(split_res.val_idx)),
                "holdout": int(len(split_res.holdout_idx)),
                "purged_train_val": split_res.purged_train_val,
                "purged_val_holdout": split_res.purged_val_holdout,
                "embargo_bars": embargo_bars,
            },
            "cutoff_train_val_utc": split_res.cutoff_train_val_utc,
            "cutoff_val_holdout_utc": split_res.cutoff_val_holdout_utc,
            "provenance_source": provenance_source,
            "symbol_coverage": provenance_per_symbol,
            "sufficiency": sufficiency,
        }
        out_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest
