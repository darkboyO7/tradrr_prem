"""NI-10 Independent Security, Failure-Injection, Resource & Risk-Isolation Tests.

Executed under host D:/ant/.venv (Python 3.14.7) against strict temporary storage.
Zero production ledger, model-store, or live-config mutations allowed.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import tracemalloc

import numpy as np
import pandas as pd
from pydantic import ValidationError
import pytest

from core.config import settings
from core.events import TradeSide
from core.storage_paths import PROD_DATA_DIR, PROD_LOGS_DIR, PROD_MODELS_DIR
from neural_intelligence.dualmind_adapter import NeuralAdvisoryContext
from neural_intelligence.features_v2 import FeaturePipelineV2
from neural_intelligence.prediction_contract import AbstentionReason, DirectionalProbabilities, NeuralPredictionContractV1
from neural_intelligence.registry import NeuralModelLifecycleState, NeuralModelRegistry
from neural_intelligence.shadow_runner import NeuralShadowRunner
from risk.engine import RiskEngine


def _make_df(n: int = 90) -> pd.DataFrame:
    rng = np.random.default_rng(123)
    t0 = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    p = 100.0
    rows = []
    for i in range(n):
        ts = t0 + timedelta(hours=i)
        o = p
        c = max(1.0, o * float(np.exp(rng.normal(0.0, 0.004))))
        hi = max(o, c) * 1.001
        lo = min(o, c) * 0.999
        rows.append({"timestamp": ts, "open": o, "high": hi, "low": lo, "close": c, "volume": 500.0, "is_closed": True})
        p = c
    return pd.DataFrame(rows)


def test_contract_and_advisory_invariants_cannot_grant_trade_authority() -> None:
    with pytest.raises(ValidationError):
        NeuralPredictionContractV1(
            prediction_id="p_bad",
            instrument="CRYPTO:BTCUSDT",
            market="CRYPTO",
            timeframe="1h",
            prediction_horizon_bars=4,
            action="BUY",
            abstained=False,
            directional_probabilities=DirectionalProbabilities(sell=0.1, neutral=0.2, buy=0.7),
            uncertainty=0.5,
            calibrated_confidence=0.7,
            model_disagreement=0.02,
            regime="TRENDING_BULL",
            anomaly_score=0.1,
            data_provenance={},
            model_identities=[],
            prediction_timestamp_utc="2026-07-01T00:00:00+00:00",
            expiry_timestamp_utc="2026-07-01T04:00:00+00:00",
            execution_authorized=True,  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        NeuralAdvisoryContext(
            prediction_id="p_adv",
            instrument="CRYPTO:BTCUSDT",
            market="CRYPTO",
            timeframe="1h",
            neural_action="BUY",
            abstained=False,
            abstention_reason="NONE",
            calibrated_confidence=0.7,
            model_disagreement=0.01,
            anomaly_score=0.1,
            regime="TRENDING_BULL",
            feature_schema_version="FEATURES-v2.0.0",
            trade_authorized=True,  # type: ignore[arg-type]
        )


def test_storage_isolation_rejects_all_production_roots(tmp_path: Path) -> None:
    for blocked in (PROD_DATA_DIR, PROD_LOGS_DIR, PROD_MODELS_DIR):
        with pytest.raises(PermissionError):
            NeuralShadowRunner(registry_dir=tmp_path / "reg", shadow_output_dir=blocked / "ni10_probe")
    with pytest.raises(PermissionError):
        NeuralModelRegistry(base_dir=PROD_MODELS_DIR / "ni10_probe")


def test_adversarial_inputs_rejected_fail_closed(tmp_path: Path) -> None:
    df_bad = _make_df(60)
    df_bad.loc[59, "is_closed"] = False
    with pytest.raises(ValueError, match="Unclosed candles"):
        FeaturePipelineV2.compute_batch(df_bad, market="CRYPTO", timeframe="1h")

    # NaN corruption handled fail-closed by NeuralShadowRunner (never crashes or fabricates)
    reg_root = Path(r"D:\ant_neural_research\artifacts\registered_neural_models")
    runner = NeuralShadowRunner(registry_dir=reg_root if reg_root.exists() else tmp_path / "reg", shadow_output_dir=tmp_path / "shd")
    try:
        df_nan = _make_df(90)
        df_nan.loc[85, "close"] = float("nan")
        res = runner.observe_candles(symbol="CRYPTO:BTCUSDT", market="CRYPTO", timeframe="1h", candles=df_nan, persist=False)
        assert res["status"] in ("ERROR", "UNAVAILABLE")
        assert res["execution_authorized"] is False
    finally:
        runner.close()


def test_corrupted_bundle_fail_closed_in_shadow_runner(tmp_path: Path) -> None:
    # Copy dummy bundle then tamper weights -> shadow runner must return UNAVAILABLE, never crash!
    from tests.neural_intelligence.test_ni07_registry_governance import _make_dummy_bundle_files

    src = tmp_path / "src"
    src.mkdir()
    reg_dir = tmp_path / "reg"
    reg = NeuralModelRegistry(base_dir=reg_dir)
    w_path, p_path, cfg, draft = _make_dummy_bundle_files(src)
    draft["model_id"] = "ni_crypto_resmlp_1h"
    reg.register_model(metadata_draft=draft, weights_npz_path=w_path, preprocessor_json_path=p_path, model_config=cfg)
    reg.transition_state("ni_crypto_resmlp_1h", "v1.0.0", to_state=NeuralModelLifecycleState.VALIDATED, actor="sec", reason="ok")
    reg.transition_state("ni_crypto_resmlp_1h", "v1.0.0", to_state=NeuralModelLifecycleState.SHADOW_ELIGIBLE, actor="sec", reason="ok")

    # Tamper weight bytes after registration
    wp = reg_dir / "ni_crypto_resmlp_1h" / "v1.0.0" / "weights.npz"
    wp.write_bytes(wp.read_bytes()[:-3] + b"BAD")

    runner = NeuralShadowRunner(
        registry_dir=reg_dir,
        shadow_output_dir=tmp_path / "shd",
        market_model_map={"CRYPTO": {"classifiers": [("ni_crypto_resmlp_1h", "v1.0.0")], "dae": None, "horizon_bars": 4}},
        verify_integrity_each_call=True,
    )
    try:
        res = runner.observe_candles(symbol="CRYPTO:BTCUSDT", market="CRYPTO", timeframe="1h", candles=_make_df(80), persist=False)
        assert res["status"] == "UNAVAILABLE"
        assert res["execution_authorized"] is False
        assert res["contract"] is None
    finally:
        runner.close()


def test_risk_engine_quotex_block_unaffected_by_neural_flags() -> None:
    assert settings.ENABLE_LIVE_TRADING is False
    assert settings.ENABLE_AUTONOMOUS_PAPER_TRADING is False
    assert settings.ENFORCE_RISK_TOKENS is True

    from models.base import SignalAction
    from signals.fusion import FinalSignalDecision

    risk = RiskEngine(initial_capital=100_000.0)
    # Quotex instrument ALWAYS blocked regardless of neural signals
    sig = FinalSignalDecision(
        symbol="QUOTEX:EURUSD_OTC",
        action=SignalAction.BUY,
        confidence=0.85,
        buy_probability=0.85,
        sell_probability=0.05,
        no_trade_probability=0.10,
        entry_price=1.08,
        stop_loss=1.07,
        take_profit=1.10,
        risk_reward_ratio=2.0,
        regime_code="TRENDING_BULL",
        status="OK",
        component_status={},
    )
    res = risk.evaluate_trade(sig, requested_quantity=1.0)
    assert res.status.value == "REJECTED"
    assert res.approved_quantity == 0.0
    assert res.rejection_code == "QUOTEX_EXECUTION_QUARANTINED"
    assert getattr(res, "risk_approval_token", None) is None


def _get_rss_mb() -> float:
    class _PMC(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    h = ctypes.windll.kernel32.GetCurrentProcess()
    ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
    return pmc.WorkingSetSize / (1024.0 * 1024.0)


def test_shadow_runner_latency_and_memory_stability_soak(tmp_path: Path) -> None:
    reg_root = Path(r"D:\ant_neural_research\artifacts\registered_neural_models")
    if not reg_root.exists():
        pytest.skip("Real registered NI-07 bundles required")

    df_big = _make_df(260)
    shd_dir = tmp_path / "soak_shd"
    runner = NeuralShadowRunner(registry_dir=reg_root, shadow_output_dir=shd_dir, timeout_ms=500.0)
    latencies: list[float] = []
    tracemalloc.start()
    try:
        # Warm cache
        runner.observe_candles(symbol="CRYPTO:BTCUSDT", market="CRYPTO", timeframe="1h", candles=df_big.iloc[:100], persist=False)
        rss_start_mb = _get_rss_mb()

        for i in range(100, 220):
            win = df_big.iloc[i - 90 : i + 1]
            res = runner.observe_candles(symbol="CRYPTO:BTCUSDT", market="CRYPTO", timeframe="1h", candles=win, persist=True)
            assert res["status"] == "OK"
            assert res["execution_authorized"] is False
            latencies.append(float(res["latency_ms"]))

        rss_end_mb = _get_rss_mb()
        _, peak_traced_bytes = tracemalloc.get_traced_memory()
        p95 = float(np.percentile(latencies, 95))
        assert p95 < 250.0, f"Shadow p95 latency exceeded 250ms NEURAL_SHADOW_TIMEOUT_MS ceiling: {p95:.2f}ms"
        assert (rss_end_mb - rss_start_mb) < 60.0, f"Unexpected RSS growth during shadow loop: {rss_end_mb - rss_start_mb:.2f}MB"
        assert peak_traced_bytes < 64 * 1024 * 1024
    finally:
        tracemalloc.stop()
        runner.close()
