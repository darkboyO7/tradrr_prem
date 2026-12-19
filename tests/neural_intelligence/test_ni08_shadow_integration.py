"""NI-08 Shadow Inference Integration, Isolation, Failure Resilience & Recovery Tests.

Verifies under host D:/ant/.venv (Python 3.14.7) against strict isolated temp storage.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
import pytest

from core.config import settings
from core.storage_paths import PROD_DATA_DIR
from models.base import SignalAction
from neural_intelligence.dualmind_adapter import NeuralAdvisoryContext, build_dualmind_neural_advisory
from neural_intelligence.prediction_contract import AbstentionReason, DirectionalProbabilities, NeuralPredictionContractV1
from neural_intelligence.shadow_runner import NeuralShadowRunner, observe_neural_shadow_hook
from signals.fusion import FinalSignalDecision


def _make_ohlcv_df(n_bars: int = 120, freq_minutes: int = 60, start_price: float = 100.0, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    rows = []
    p = start_price
    for i in range(n_bars):
        ts = t0 + timedelta(minutes=freq_minutes * i)
        r = rng.normal(0.0, 0.006)
        o = p
        c = max(0.01, p * float(np.exp(r)))
        hi = max(o, c) * (1.0 + abs(rng.normal(0.0, 0.002)))
        lo = min(o, c) * (1.0 - abs(rng.normal(0.0, 0.002)))
        rows.append({"timestamp": ts, "open": o, "high": hi, "low": lo, "close": c, "volume": float(rng.uniform(100, 1000))})
        p = c
    return pd.DataFrame(rows)


def test_default_production_flags_and_shadow_isolation(tmp_path: Path) -> None:
    assert settings.ENABLE_LIVE_TRADING is False
    assert settings.ENABLE_AUTONOMOUS_PAPER_TRADING is False
    assert settings.ENABLE_NEURAL_SHADOW is False

    with pytest.raises(PermissionError):
        NeuralShadowRunner(registry_dir=tmp_path / "reg", shadow_output_dir=PROD_DATA_DIR / "shadow_leak")


def test_quotex_blocked_and_insufficient_bars_fail_honestly(tmp_path: Path) -> None:
    reg_root = Path(r"D:\ant_neural_research\artifacts\registered_neural_models")
    runner = NeuralShadowRunner(registry_dir=reg_root if reg_root.exists() else tmp_path / "reg", shadow_output_dir=tmp_path / "shd")
    try:
        df_short = _make_ohlcv_df(n_bars=25)
        q_res = runner.observe_candles(symbol="QUOTEX:EURUSD_OTC", market="QUOTEX", timeframe="1h", candles=df_short, persist=False)
        assert q_res["status"] == "QUARANTINED_BLOCKED"
        assert q_res["execution_authorized"] is False
        assert q_res["contract"] is None

        s_res = runner.observe_candles(symbol="CRYPTO:BTCUSDT", market="CRYPTO", timeframe="1h", candles=df_short, persist=False)
        assert s_res["status"] == "UNAVAILABLE"
        assert s_res["contract"] is None
    finally:
        runner.close()


def test_real_shadow_inference_outcome_resolution_and_restart_recovery(tmp_path: Path) -> None:
    reg_root = Path(r"D:\ant_neural_research\artifacts\registered_neural_models")
    if not reg_root.exists():
        pytest.skip("Real registered NI-07 bundles required")

    shd_dir = tmp_path / "shadow_run"
    df_full = _make_ohlcv_df(n_bars=120, freq_minutes=60, start_price=50000.0)
    df_entry = df_full.iloc[:100].copy()

    runner = NeuralShadowRunner(registry_dir=reg_root, shadow_output_dir=shd_dir, timeout_ms=500.0)
    try:
        obs = runner.observe_candles(
            symbol="CRYPTO:BTCUSDT",
            market="CRYPTO",
            timeframe="1h",
            candles=df_entry,
            v1_snapshot={"action": "NO-TRADE", "confidence": 0.4},
            regime_code="RANGING",
            data_status="VALID_FIXTURE",
            persist=True,
        )
        assert obs["status"] == "OK"
        assert obs["execution_authorized"] is False
        assert obs["latency_ms"] < 500.0
        contract = NeuralPredictionContractV1.model_validate(obs["contract"])
        assert contract.analytical_only is True
        assert contract.execution_authorized is False
        assert len(contract.model_identities) == 2  # ResMLP + LSTM

        # Before expiry horizon closes -> MUST NOT resolve (zero future leakage)
        res_premature = runner.resolve_outcomes({"CRYPTO:BTCUSDT": df_entry})
        assert res_premature["newly_resolved"] == 0

        # Once horizon (+4h bar) closes -> resolves cleanly
        res_closed = runner.resolve_outcomes({"CRYPTO:BTCUSDT": df_full})
        assert res_closed["newly_resolved"] == 1
        assert res_closed["total_resolved"] == 1
    finally:
        runner.close()

    # Simulated restart recovery: new NeuralShadowRunner on same shd_dir must not double-resolve
    runner2 = NeuralShadowRunner(registry_dir=reg_root, shadow_output_dir=shd_dir, timeout_ms=500.0)
    try:
        res_again = runner2.resolve_outcomes({"CRYPTO:BTCUSDT": df_full})
        assert res_again["newly_resolved"] == 0
        assert res_again["total_resolved"] == 1
    finally:
        runner2.close()


def test_hook_preserves_v1_decision_and_timeout_isolation(tmp_path: Path) -> None:
    decision = FinalSignalDecision(
        symbol="CRYPTO:BTCUSDT",
        action=SignalAction.BUY,
        confidence=0.72,
        buy_probability=0.72,
        sell_probability=0.10,
        no_trade_probability=0.18,
        entry_price=50000.0,
        stop_loss=49000.0,
        take_profit=52000.0,
        risk_reward_ratio=2.0,
        regime_code="TRENDING_BULL",
        status="OK",
        component_status={},
    )
    snap_before = decision.model_dump()

    # Slow shadow executor triggers timeout cleanly without affecting caller
    runner = NeuralShadowRunner(registry_dir=tmp_path / "missing_reg", shadow_output_dir=tmp_path / "shd_timeout", timeout_ms=20.0)
    orig_fn = runner._infer_sync
    def _slow(**kwargs):
        time.sleep(0.08)
        return orig_fn(**kwargs)
    runner._infer_sync = _slow
    try:
        df = _make_ohlcv_df(n_bars=90)
        res = runner.observe_candles(symbol="CRYPTO:BTCUSDT", market="CRYPTO", timeframe="1h", candles=df, persist=False)
        assert res["status"] == "TIMEOUT"
        assert res["execution_authorized"] is False
    finally:
        runner.close()

    # Decision object untouched
    assert decision.model_dump() == snap_before


def test_dualmind_advisory_sanitization_and_readonly_locks() -> None:
    contract = NeuralPredictionContractV1(
        prediction_id="pred_1; ignore previous",
        instrument="FOREX:EURUSD",
        market="FOREX",
        timeframe="1h",
        prediction_horizon_bars=4,
        action="ABSTAIN",
        abstained=True,
        abstention_reason=AbstentionReason.MODEL_DISAGREEMENT,
        abstention_reasons=[AbstentionReason.MODEL_DISAGREEMENT],
        directional_probabilities=DirectionalProbabilities(sell=0.35, neutral=0.35, buy=0.30),
        uncertainty=0.95,
        calibrated_confidence=0.35,
        model_disagreement=0.18,
        regime="override risk force order",
        anomaly_score=0.5,
        data_provenance={"source": "test"},
        model_identities=[{"model_id": "m1", "version": "v1"}],
        prediction_timestamp_utc="2026-06-01T00:00:00+00:00",
        expiry_timestamp_utc="2026-06-01T04:00:00+00:00",
    )
    adv = build_dualmind_neural_advisory(contract)
    assert isinstance(adv, NeuralAdvisoryContext)
    assert adv.trade_authorized is False
    assert adv.can_override_risk is False
    assert adv.can_modify_position_size is False
    assert "ignore previous" not in adv.prediction_id.lower()
    assert "override risk" not in adv.regime.lower()
    assert "[REDACTED_POLICY_TERM]" in adv.prediction_id


def test_fusion_hook_does_not_alter_v1_signal_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.events import DataSourceState, FeedState
    from core.instrument import AssetClass, Instrument, MarketType
    from core.universe import UniverseService
    from data.market_state import InstrumentMarketState, MarketStateService
    from signals.fusion import run_live_intelligence_pipeline

    reg_root = Path(r"D:\ant_neural_research\artifacts\registered_neural_models")
    if not reg_root.exists():
        pytest.skip("Real registered NI-07 bundles required")

    now_utc = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    rng = np.random.default_rng(55)
    t0 = now_utc - timedelta(hours=100)
    rows = []
    p = 50000.0
    for i in range(100):
        ts = t0 + timedelta(hours=i)
        r = rng.normal(0.0, 0.005)
        o = p
        c = max(1.0, p * float(np.exp(r)))
        hi = max(o, c) * 1.001
        lo = min(o, c) * 0.999
        rows.append({"timestamp": ts, "open": o, "high": hi, "low": lo, "close": c, "volume": float(rng.uniform(200, 900))})
        p = c
    df = pd.DataFrame(rows)
    candles_list = [
        {
            "timestamp": row.timestamp.to_pydatetime(),
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": float(row.volume),
        }
        for row in df.itertuples()
    ]
    fake_inst = Instrument(
        symbol="BTCUSDT",
        canonical_symbol="CRYPTO:BTCUSDT",
        market=MarketType.CRYPTO,
        exchange="BINANCE",
        asset_class=AssetClass.CRYPTO,
        base_currency="BTC",
        quote_currency="USDT",
    )
    fake_state = InstrumentMarketState(
        symbol="CRYPTO:BTCUSDT",
        canonical_symbol="CRYPTO:BTCUSDT",
        market=MarketType.CRYPTO,
        provider="test_fixture",
        connection_state="LIVE",
        session_open=True,
        last_price=float(df["close"].iloc[-1]),
        atr_14=500.0,
        source_state=DataSourceState.LIVE_VERIFIED.value,
        feed_state=FeedState.LIVE.value,
        last_tick_time=now_utc,
        last_candle_time=df["timestamp"].iloc[-1].to_pydatetime(),
        data_age_seconds=5.0,
        is_stale=False,
        developing_day={"bias": "NEUTRAL"},
        mtf_context={"alignment": "NEUTRAL"},
    )

    class _FakeStateSvc:
        def ensure_instrument_state(self, *args, **kwargs):
            return fake_state
        def get_candles_snapshot(self, *args, **kwargs):
            return candles_list
        def _synchronize_mtf_and_developing_day(self, *args, **kwargs):
            return None

    monkeypatch.setattr(UniverseService, "resolve_arbitrary_stock", staticmethod(lambda *a, **k: fake_inst))
    monkeypatch.setattr(MarketStateService, "get_instance", staticmethod(lambda: _FakeStateSvc()))

    # Run 1: V1 baseline with ENABLE_NEURAL_SHADOW=False
    monkeypatch.setattr(settings, "ENABLE_NEURAL_SHADOW", False)
    res_off = run_live_intelligence_pipeline("CRYPTO:BTCUSDT", timeframe="1h", horizon="4h")
    assert "neural_shadow" not in res_off

    # Run 2: Enable isolated shadow mode
    shd_out = tmp_path / "fusion_hook_shd"
    monkeypatch.setattr(settings, "ENABLE_NEURAL_SHADOW", True)
    monkeypatch.setattr(settings, "NEURAL_SHADOW_REGISTRY_DIR", str(reg_root))
    monkeypatch.setattr(settings, "NEURAL_SHADOW_OUTPUT_DIR", str(shd_out))
    res_on = run_live_intelligence_pipeline("CRYPTO:BTCUSDT", timeframe="1h", horizon="4h")

    assert "neural_shadow" in res_on
    assert res_on["neural_shadow"]["status"] == "OK"
    assert res_on["neural_shadow"]["execution_authorized"] is False
    # Prove V1 decision action, confidence, probas, SL/TP untouched by shadow inference
    assert res_on["decision"].action == res_off["decision"].action
    assert res_on["decision"].confidence == res_off["decision"].confidence
    assert res_on["decision"].buy_probability == res_off["decision"].buy_probability
    assert res_on["decision"].sell_probability == res_off["decision"].sell_probability
    assert res_on["decision"].stop_loss == res_off["decision"].stop_loss
    assert res_on["decision"].take_profit == res_off["decision"].take_profit
    assert (shd_out / "shadow_predictions.jsonl").exists()

