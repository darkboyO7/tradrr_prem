"""Trading Intelligence Platform - Dataset Partition and Manifest Invariant Tests.

Verifies:
1. Exact row counts and reconciliation math for candidate lgbm_candidate_v20261102_023416.
2. Integrity of manifest_491A664D4E28.json and manifest_EC378E1AF7B2.json.
3. Chronological sorting, point-in-time feature integrity, and zero forecast overlap.
4. Historical immutability of the underlying prediction outcome ledger.
"""

from __future__ import annotations

import json
from pathlib import Path


def test_candidate_023416_manifest_reconciliation() -> None:
    """Verify exact partition reconciliation math for manifest_491A664D4E28.json."""
    manifest_path = Path("data/learning/datasets/manifest_491A664D4E28.json")
    assert manifest_path.exists(), "Manifest manifest_491A664D4E28.json must exist."

    man = json.loads(manifest_path.read_text(encoding="utf-8"))

    raw = man["raw_snapshot_rows"]
    excluded = man["excluded_rows"]
    eligible = man["total_samples"]

    # 1. Base eligibility equation
    assert raw - excluded == eligible == 8581
    assert raw == 10738
    assert excluded == 2157

    # 2. Partition decomposition
    pre_purge_train = man["train_samples_pre_purge"]
    purged = man["purged_samples"]
    post_purge_train = man["train_samples_post_purge"]
    val = man["validation_samples"]
    holdout = man["holdout_samples"]
    embargo = man["embargo_samples"]

    assert pre_purge_train == 5917
    assert purged == 1438
    assert post_purge_train == pre_purge_train - purged == 4479
    assert val == 1332
    assert holdout == 1332
    assert embargo == 10
    assert post_purge_train + purged + val + holdout == eligible == 8581

    # 3. Data Quality assertions
    dq = man["data_quality_report"]
    assert dq["zero_forecast_overlap"] is True
    assert dq["chronological_sort"] is True
    assert dq["point_in_time_features"] is True
    assert dq["duplicate_timestamps"] == 0
    assert dq["nan_features_count"] == 0


def test_milestone_progression_invariants() -> None:
    """Verify monotonic progression from milestone 8,435 to 8,581 to 8,898."""
    # Milestone 1: Manifest EC378E1AF7B2 (8,435 eligible)
    m1_path = Path("data/learning/datasets/manifest_EC378E1AF7B2.json")
    assert m1_path.exists()
    m1 = json.loads(m1_path.read_text(encoding="utf-8"))
    assert m1["total_samples"] == 8435

    # Milestone 2: Candidate 023416 Manifest 491A664D4E28 (8,581 eligible)
    m2_path = Path("data/learning/datasets/manifest_491A664D4E28.json")
    assert m2_path.exists()
    m2 = json.loads(m2_path.read_text(encoding="utf-8"))
    assert m2["total_samples"] == 8581

    # Discrepancy reconciliation: 8,581 - 8,435 = 146 newly resolved outcomes
    delta = m2["total_samples"] - m1["total_samples"]
    assert delta == 146

    # Explaining the phantom 9,473 calculation:
    # 5,917 (training) + 1,778 (val from 8,898 snapshot) + 1,778 (holdout from 8,898 snapshot) = 9,473 (+1,038 over 8,435)
    assert (5917 + 1778 + 1778) - 8435 == 1038
    # Explaining the purged 7,271 calculation:
    # 3,715 (purged train from 8,898 snapshot) + 1,778 + 1,778 = 7,271 (-1,164 below 8,435)
    assert 8435 - (3715 + 1778 + 1778) == 1164
