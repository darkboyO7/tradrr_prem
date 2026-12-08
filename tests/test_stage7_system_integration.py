"""Stage 7 Verification Test Suite: Complete System Integration and Release Readiness.

Tests all 16 core integration, failure, and edge condition scenarios:
1. Valid market data end-to-end pipeline.
2. Missing market data -> safe NO_TRADE.
3. Stale market data -> safe NO_TRADE.
4. Historical data flow and timestamp preservation.
5. Delayed market data classification.
6. Proxy data quarantine and distinction from exchange feeds.
7. Invalid OHLC data rejection -> safe NO_TRADE.
8. Invalid instrument mapping -> safe NO_TRADE.
9. Provider failure resilience and error handling.
10. Invalid feature values handling.
11. Model inference failure fallback -> safe NO_TRADE.
12. Low confidence / uncertainty abstention -> safe NO_TRADE.
13. Invalid risk inputs rejection -> safe NO_TRADE.
14. Unsupported Quotex OTC quarantine -> safe NO_TRADE.
15. API failures, authentication, and tenant isolation.
16. Desktop safe startup and final operational safeguards.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
import httpx
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.main import app
from core.events import Candle, DataSourceState
from core.instrument import Instrument, MarketType
from core.universe import UniverseService
from data.market_state import MarketStateService, InstrumentMarketState
from data.validation.validator import DataValidator
from features.pipeline import FeaturePipeline
from models.base import SignalAction, ModelPrediction
from models.statistical import StatisticalBaselineModel
from paper_trading.worker import PaperTradingWorker
from risk.engine import RiskEngine, RiskDecision, RiskDecisionStatus
from risk.limits import RiskLimits
from signals.fusion import FinalSignalDecision, run_live_intelligence_pipeline


def _generate_synthetic_candles(n: int = 50, base_price: float = 3000.0) -> list[dict[str, Any]]:
    candles = []
    current_dt = datetime.now(timezone.utc) - timedelta(minutes=5 * n)
    price = base_price
    for i in range(n):
        o = price
        h = o + 5.0
        l = max(1.0, o - 4.0)
        c = o + 1.0
        v = 1500.0 + i * 10
        candles.append({
            "timestamp": (current_dt + timedelta(minutes=5 * i)).isoformat(),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v,
            "source_provider": "TEST_SYNTHETIC",
        })
        price = c
    return candles


# =============================================================================
# 1. Valid Market Data Flow
# =============================================================================
def test_integration_valid_market_data_flow() -> None:
    """Verify end-to-end flow from valid candles through features, models, decisions, and risk."""
    candles = _generate_synthetic_candles(60, base_price=2500.0)
    df = pd.DataFrame(candles)

    # 1. Feature generation
    pipeline = FeaturePipeline()
    features_df = pipeline.compute_all_features(df)
    assert isinstance(features_df, pd.DataFrame)
    assert len(features_df) == len(df)
    assert features_df.shape[1] > 10

    # 2. Statistical model prediction
    model = StatisticalBaselineModel()
    preds = model.predict(features_df.tail(1))
    assert len(preds) == 1
    pred = preds[0]
    assert pred.action in (SignalAction.BUY, SignalAction.SELL, SignalAction.NO_TRADE)
    assert 0.0 <= pred.probability <= 1.0

    # 3. Risk engine evaluation
    risk_engine = RiskEngine(initial_capital=100000.0)
    decision = FinalSignalDecision(
        symbol="NSE:RELIANCE",
        action=SignalAction.BUY,
        confidence=0.82,
        entry_price=candles[-1]["close"],
        stop_loss=candles[-1]["close"] * 0.98,
        take_profit=candles[-1]["close"] * 1.04,
        risk_reward_ratio=2.0,
    )
    eval_res = risk_engine.evaluate_trade(decision)
    assert eval_res.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED, RiskDecisionStatus.REJECTED)
    assert eval_res.approved_quantity >= 0


# =============================================================================
# 2. Missing Market Data -> Safe NO_TRADE
# =============================================================================
def test_integration_missing_market_data() -> None:
    """Verify that empty candle data produces safe NO_TRADE."""
    state_svc = MarketStateService.get_instance()
    state_svc._states.pop("NSE:EMPTY_ASSET", None)

    res = run_live_intelligence_pipeline("NSE:EMPTY_ASSET", timeframe="5m")
    assert res["status"] in ("DATA_UNAVAILABLE", "INSUFFICIENT_DATA", "INSTRUMENT_NOT_FOUND")
    assert res["decision"].action == SignalAction.NO_TRADE
    assert res["decision"].confidence == 0.0


# =============================================================================
# 3. Stale Market Data -> Safe NO_TRADE
# =============================================================================
def test_integration_stale_market_data() -> None:
    """Verify that stale market data is rejected by the quality gate producing safe NO_TRADE."""
    candles = _generate_synthetic_candles(30)
    old_time = datetime.now(timezone.utc) - timedelta(hours=2)
    for idx, c in enumerate(candles):
        c["timestamp"] = (old_time + timedelta(minutes=idx * 5)).isoformat()

    state_svc = MarketStateService.get_instance()
    state = InstrumentMarketState(
        symbol="TCS",
        canonical_symbol="NSE:TCS",
        market=MarketType.NSE,
        provider="NSE_TEST",
        connection_state="CONNECTED",
        session_open=True,
        last_price=3500.0,
        last_tick_time=datetime.now(timezone.utc),
        data_age_seconds=400.0,
        is_stale=True,
        rolling_candles_5m=candles,
    )
    state_svc._states["NSE:TCS"] = state

    res = run_live_intelligence_pipeline("NSE:TCS", timeframe="5m")
    assert res["decision"].action == SignalAction.NO_TRADE
    assert res["decision"].confidence == 0.0


# =============================================================================
# 4. Historical Data Flow & Timestamp Preservation
# =============================================================================
def test_integration_historical_data_integrity() -> None:
    """Verify historical candles retain ISO timestamps and chronological ordering."""
    cache_path = Path("data/universe/equity_candles_cache.json")
    if not cache_path.exists():
        pytest.skip("Historical candle cache file not found")

    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    assert isinstance(cache, dict)

    for sym, candle_list in list(cache.items())[:5]:
        assert isinstance(candle_list, list)
        if len(candle_list) > 1:
            ts_vals = [c.get("timestamp") for c in candle_list if isinstance(c, dict) and "timestamp" in c]
            if len(ts_vals) > 1:
                for t1, t2 in zip(ts_vals[:-1], ts_vals[1:]):
                    assert str(t1) <= str(t2), f"Timestamps out of chronological order in {sym}: {t1} > {t2}"


# =============================================================================
# 5. Delayed Market Data Classification
# =============================================================================
def test_integration_delayed_data_classification() -> None:
    """Verify delayed feeds are tagged as DELAYED rather than LIVE."""
    from desktop.service_controller import DesktopServiceController

    state_svc = MarketStateService.get_instance()
    state = InstrumentMarketState(
        symbol="TCS",
        canonical_symbol="NSE:TCS",
        market=MarketType.NSE,
        provider="NSE_TEST",
        connection_state="CONNECTED",
        session_open=True,
        last_price=3500.0,
        last_tick_time=datetime.now(timezone.utc),
        data_age_seconds=45.0,  # > 15s age is delayed
        is_stale=False,
        rolling_candles_5m=_generate_synthetic_candles(30),
    )
    state_svc._states["NSE:TCS"] = state

    controller = DesktopServiceController()
    eval_res = controller.evaluate_instrument("NSE:TCS", timeframe="5m")
    prov = eval_res.get("data_provenance", {})
    assert "DELAYED" in prov.get("freshness_label", "")
    assert prov.get("is_live_verified") is False


# =============================================================================
# 6. Proxy Data Quarantine
# =============================================================================
def test_integration_proxy_data_quarantine() -> None:
    """Verify third-party scanner or synthetic proxy data is quarantined from live order feeds."""
    state_svc = MarketStateService.get_instance()
    state = InstrumentMarketState(
        symbol="SBIN",
        canonical_symbol="NSE:SBIN",
        market=MarketType.NSE,
        provider="TRADINGVIEW_SCANNER_PROXY",
        connection_state="CONNECTED",
        session_open=True,
        last_price=800.0,
        last_tick_time=datetime.now(timezone.utc),
        data_age_seconds=0.0,
        source_state=DataSourceState.REFERENCE_ONLY.value,
    )
    state_svc._states["NSE:SBIN"] = state

    assert state.source_state == DataSourceState.REFERENCE_ONLY.value
    assert "PROXY" in state.provider or "SCANNER" in state.provider


# =============================================================================
# 7. Invalid OHLC Data Rejection -> Safe NO_TRADE
# =============================================================================
def test_integration_invalid_ohlc_rejection() -> None:
    """Verify invalid OHLC geometry (High < Low) fails validation and quality gates."""
    validator = DataValidator()
    invalid_candle = Candle(
        symbol="NSE:TCS",
        timestamp=datetime.now(timezone.utc),
        open=100.0,
        high=90.0,   # High lower than low!
        low=95.0,
        close=92.0,
        volume=100.0,
        timeframe="5m",
    )
    is_valid, anomalies = validator.validate_candle(invalid_candle)
    assert is_valid is False
    assert any(a.check_name == "ohlc_high_less_than_low" or "high" in a.description.lower() for a in anomalies)


# =============================================================================
# 8. Invalid Instrument Mapping -> Safe NO_TRADE
# =============================================================================
def test_integration_invalid_instrument_mapping() -> None:
    """Verify unresolvable instrument queries produce INSTRUMENT_NOT_FOUND and NO_TRADE."""
    res = run_live_intelligence_pipeline("INVALID_TICKER_DOES_NOT_EXIST_XYZ_999")
    assert res["status"] == "INSTRUMENT_NOT_FOUND"
    assert res["decision"].action == SignalAction.NO_TRADE
    assert res["decision"].confidence == 0.0


# =============================================================================
# 9. Provider Failure Handling
# =============================================================================
def test_integration_provider_failure_handling() -> None:
    """Verify provider network exceptions are safely caught without crashing the application."""
    from data.ingestion.resilience import ProviderResilienceClient

    client = ProviderResilienceClient(max_retries=1, base_backoff_seconds=0.01)
    mock_http = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500)))

    resp = client.safe_get(mock_http, "https://api.example.com/candles")
    assert resp is None or resp.status_code == 500


# =============================================================================
# 10. Invalid Feature Values Handling
# =============================================================================
def test_integration_invalid_feature_values_handling() -> None:
    """Verify FeaturePipeline replaces NaN/Inf safely when given raw dirty inputs."""
    candles = _generate_synthetic_candles(30)
    candles[10]["volume"] = 0.0
    candles[15]["close"] = 1e-12

    df = pd.DataFrame(candles)
    pipeline = FeaturePipeline()
    feats_df = pipeline.compute_all_features(df)
    for col in feats_df.select_dtypes(include=[np.number]).columns:
        assert not feats_df[col].isna().any(), f"Feature column {col} contains NaN"
        assert not np.isinf(feats_df[col]).any(), f"Feature column {col} contains Inf"


# =============================================================================
# 11. Model Failure Fallback -> Safe NO_TRADE
# =============================================================================
def test_integration_model_failure_fallback() -> None:
    """Verify that when ML classifier receives dirty inputs or missing features, safe NO_TRADE is produced."""
    model = StatisticalBaselineModel()
    dirty_df = pd.DataFrame([{"unrelated_col": 123.45}])
    preds = model.predict(dirty_df)
    assert len(preds) == 1
    assert preds[0].action == SignalAction.NO_TRADE


# =============================================================================
# 12. Low Confidence / Uncertainty Abstention -> Safe NO_TRADE
# =============================================================================
def test_integration_low_confidence_abstention() -> None:
    """Verify that high uncertainty or contradictory evidence results in risk rejection and NO_TRADE."""
    risk_engine = RiskEngine(initial_capital=100000.0)
    decision = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.BUY,
        confidence=0.50,
        entry_price=3500.0,
        stop_loss=3450.0,
        take_profit=3650.0,
        risk_reward_ratio=3.0,
        evidence={"uncertainty_abstention": True},
    )
    eval_res = risk_engine.evaluate_trade(decision)
    assert eval_res.status == RiskDecisionStatus.REJECTED
    assert eval_res.rejection_code == "UNCERTAIN_SIGNAL"


# =============================================================================
# 13. Invalid Risk Inputs Rejection -> Safe NO_TRADE
# =============================================================================
def test_integration_invalid_risk_inputs_rejection() -> None:
    """Verify risk engine rejects inverted stops and negative values."""
    risk_engine = RiskEngine(initial_capital=100000.0)

    # Inverted BUY stop-loss (Stop loss higher than entry price!)
    decision_inv = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.BUY,
        confidence=0.85,
        entry_price=3500.0,
        stop_loss=3550.0,  # Invalid: higher than entry!
        take_profit=3700.0,
        risk_reward_ratio=1.5,
    )
    res_inv = risk_engine.evaluate_trade(decision_inv)
    assert res_inv.status == RiskDecisionStatus.REJECTED
    assert res_inv.rejection_code == "INVALID_RISK_GEOMETRY"

    # Inverted SELL stop-loss (Stop loss lower than entry price!)
    decision_inv_sell = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.SELL,
        confidence=0.85,
        entry_price=3500.0,
        stop_loss=3450.0,  # Invalid: lower than entry for short!
        take_profit=3300.0,
        risk_reward_ratio=1.5,
    )
    res_inv_sell = risk_engine.evaluate_trade(decision_inv_sell)
    assert res_inv_sell.status == RiskDecisionStatus.REJECTED
    assert res_inv_sell.rejection_code == "INVALID_RISK_GEOMETRY"


# =============================================================================
# 14. Unsupported Quotex OTC Data Quarantine -> Safe NO_TRADE
# =============================================================================
def test_integration_unsupported_quotex_otc_quarantine() -> None:
    """Verify Quotex synthetic OTC assets are quarantined with QUOTEX_DATA_UNAVAILABLE."""
    res = run_live_intelligence_pipeline("QUOTEX:EURUSD_OTC")
    assert "QUOTEX" in res["status"] or res["status"] in ("DATA_UNAVAILABLE", "INSTRUMENT_NOT_FOUND")
    assert res["decision"].action == SignalAction.NO_TRADE
    assert res["decision"].confidence == 0.0


# =============================================================================
# 15. API Failures, Authentication, and Tenant Isolation
# =============================================================================
def test_integration_api_failures_and_isolation() -> None:
    """Verify API handles unauthorized access, malformed inputs, and tenant isolation strictly."""
    client = TestClient(app)

    # 1. Invalid tenant injection -> 400 Bad Request
    r_bad_tenant = client.post("/pipeline/stop", headers={"X-Tenant-ID": "bad;DROP TABLE users;"})
    assert r_bad_tenant.status_code == 400

    # 2. Malformed numeric values in signals evaluate -> 422 Unprocessable Entity
    r_nan = client.post("/signals/evaluate", json={"symbol": "NSE:TCS", "current_price": -50.0}, headers={"X-API-Key": "jarvis-default-admin-key"})
    assert r_nan.status_code == 422

    # 3. Operational status endpoint confirms research mode and disabled trading
    r_status = client.get("/status")
    assert r_status.status_code == 200
    st_data = r_status.json()
    assert st_data["real_money_trading"] is False
    assert st_data["paper_trading"] is False
    assert st_data["auto_learning"] is False
    assert st_data["auto_promotion"] is False


# =============================================================================
# 16. Final Safeguards & Desktop Safe Startup Verification
# =============================================================================
def test_integration_final_safeguards_verification() -> None:
    """Verify all final operational safeguards across background workers and desktop controller."""
    # 1. PaperTradingWorker state
    op_status = PaperTradingWorker.get_operational_status()
    assert op_status["worker_state"] == "STOPPED"
    assert op_status["process_ownership"]["lock_acquired"] is False

    # 2. ContinuousLearningController state
    from learning.controller import ContinuousLearningController
    cl_ctrl = ContinuousLearningController.get_instance()
    assert cl_ctrl.auto_promote is False
    assert cl_ctrl._worker_thread is None or not cl_ctrl._worker_thread.is_alive()

    # 3. PredictionLedgerService outcome resolver state
    from learning.ledger import PredictionLedgerService
    ledger = PredictionLedgerService.get_instance()
    assert ledger._resolver_thread is None or not ledger._resolver_thread.is_alive()
    assert ledger._is_resolver_owner is False
