"""Comprehensive Regression Test Suite for Automatic Prediction & Outcome Resolution Pipeline.

Requirements:
- Prediction recording across analysis engine and market scanner with complete metadata and provenance.
- Automatic outcome resolution with horizon completion, genuine observations, and market friction hurdles.
- Strict separation of 5 performance dimensions:
  1. Directional prediction accuracy
  2. Probability calibration
  3. Return prediction accuracy
  4. Risk-adjusted trading performance
  5. Paper execution performance
- Non-fabrication guarantee: never label successful merely because price moved briefly; never fabricate prices.
- Handling of missing values, None values, duplicates, stale data, incomplete horizons, and restart recovery.
"""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pandas as pd
import pytest

from core.instrument import MarketType
from data.market_state import MarketStateService
from learning.ledger import (
    PredictionLedgerService,
    RecordedPrediction,
    calculate_prediction_uncertainty,
)
from models.base import SignalAction
from signals.forecast import ProbabilisticForecast, ProbabilisticForecastingEngine
from signals.scanner import MarketScannerService


@pytest.fixture
def isolated_pipeline_env():
    """Create isolated temporary files and fresh PredictionLedgerService instance."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        ledger_file = tmp_path / "test_prediction_outcomes.jsonl"
        pending_file = tmp_path / "test_pending_predictions.jsonl"

        PredictionLedgerService.reset_instance()
        service = PredictionLedgerService(
            ledger_file=ledger_file,
            pending_file=pending_file,
        )
        PredictionLedgerService._instance = service

        yield {
            "tmp_path": tmp_path,
            "service": service,
            "ledger_file": ledger_file,
            "pending_file": pending_file,
        }

        PredictionLedgerService.reset_instance()


def _make_sample_forecast(
    symbol: str = "NSE:INFY",
    entry: float = 1500.0,
    target: float = 1530.0,
    stop: float = 1485.0,
    action: SignalAction = SignalAction.BUY,
    prob_up: float = 0.72,
    prob_down: float = 0.18,
    prob_flat: float = 0.10,
    confidence: float = 0.75,
    horizon: str = "15m",
    horizon_seconds: int = 900,
    target_time: datetime | None = None,
    reasons: list[str] | None = None,
) -> ProbabilisticForecast:
    now = datetime.now(UTC)
    tt = target_time or (now + timedelta(seconds=horizon_seconds))
    return ProbabilisticForecast(
        symbol=symbol,
        forecast_horizon=horizon,
        horizon_seconds=horizon_seconds,
        target_time=tt,
        entry_reference_price=entry,
        target_price=target,
        invalidation_stop_price=stop,
        action=action,
        prob_up=prob_up,
        prob_down=prob_down,
        prob_flat=prob_flat,
        expected_return_pct=2.0 if action == SignalAction.BUY else (-2.0 if action == SignalAction.SELL else 0.0),
        expected_volatility_pct=0.8,
        target_hit_probability=prob_up,
        stop_hit_probability=prob_down,
        expected_holding_period_minutes=horizon_seconds / 60.0,
        confidence=confidence,
        risk_reward_ratio=2.0,
        reasons=reasons or ["Strong bullish momentum", "EMA stack positive"],
    )


# =========================================================================
# 1. FIELD VALIDATION AND PREDICTION RECORDING
# =========================================================================

def test_prediction_recording_all_required_fields(isolated_pipeline_env):
    """Verify all 16 required specification fields are recorded and typed."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    fc = _make_sample_forecast(symbol="NSE:RELIANCE", entry=2800.0, target=2870.0, stop=2765.0)

    pred_id = svc.record_forecast(
        forecast=fc,
        model_id="lgbm_champion_v1.0",
        model_version="v1.0.0",
        market="NSE",
        exchange="NSE",
        canonical_symbol="NSE:RELIANCE",
        timeframe="15m",
        data_source="NSE_LIVE_REST",
        data_provenance={
            "feed_latency_ms": 12.4,
            "venue": "NSE",
            "source": "NSE_LIVE_REST",
        },
        features_used={"rsi_14": 58.2, "atr_14": 28.5},
        decision_explanation=["Strong momentum", "Above EMA 50"],
        rejection_reasons=[],
        risk_reward_ratio=2.45,
    )

    rec = svc.get_pending_prediction(pred_id)
    assert rec is not None

    # Check specification fields
    assert rec.prediction_id == pred_id
    assert rec.symbol == "NSE:RELIANCE"
    assert rec.canonical_symbol == "NSE:RELIANCE"
    assert rec.market == "NSE"
    assert rec.exchange == "NSE"
    assert rec.model_id == "lgbm_champion_v1.0"
    assert rec.model_version == "v1.0.0"
    assert rec.feature_pipeline_version == "v1.2"
    assert rec.timeframe == "15m"
    assert rec.data_source == "NSE_LIVE_REST"
    assert isinstance(rec.data_provenance, dict)
    assert rec.data_provenance.get("venue") == "NSE"
    assert rec.entry_price == 2800.0
    assert rec.action == SignalAction.BUY
    assert rec.prob_up == 0.72
    assert rec.prob_down == 0.18
    assert rec.prob_flat == 0.10
    assert rec.confidence == 0.75
    assert 0.0 <= rec.uncertainty <= 1.0
    assert rec.stop_price == 2765.0
    assert rec.target_price == 2870.0
    assert rec.risk_reward_ratio == 2.45
    assert len(rec.decision_explanation) >= 1
    assert rec.rejection_reasons == []


def test_no_trade_prediction_records_rejection_reasons(isolated_pipeline_env):
    """Verify NO_TRADE classification records rejection reasons and uncertainty."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    fc = _make_sample_forecast(
        symbol="CRYPTO:BTCUSDT",
        entry=65000.0,
        action=SignalAction.NO_TRADE,
        prob_up=0.35,
        prob_down=0.35,
        prob_flat=0.30,
        confidence=0.35,
        reasons=["Spread 0.15% exceeds threshold 0.10%", "Market regime choppy sideways"],
    )

    pred_id = svc.record_forecast(
        forecast=fc,
        market="CRYPTO",
        exchange="BINANCE",
        canonical_symbol="CRYPTO:BTCUSDT",
        rejection_reasons=["Spread too wide", "Low confidence"],
    )

    rec = svc.get_pending_prediction(pred_id)
    assert rec is not None
    assert rec.action == SignalAction.NO_TRADE
    assert "Spread too wide" in rec.rejection_reasons
    # Normalized uncertainty should be high for 35/35/30 uniform distribution
    assert rec.uncertainty > 0.80


# =========================================================================
# 2. MARKET SCANNER AUTOMATIC PREDICTION RECORDING
# =========================================================================

def test_market_scanner_automatic_recording(isolated_pipeline_env):
    """Verify MarketScannerService automatically records evaluated opportunities into the ledger."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    scanner = MarketScannerService()

    # Pre-populate MarketStateService with an active instrument
    mkt_svc = MarketStateService.get_instance()
    st = mkt_svc.ensure_instrument_state("NSE:TCS")
    if st is not None:
        st.last_price = 3500.0
        st.atr_14 = 35.0
        st.is_stale = False
        st.last_tick_time = datetime.now(UTC)

    initial_recorded = svc.total_recorded
    report = scanner.scan_market(
        market=MarketType.NSE,
        min_confidence=0.30,
        limit=5,
        include_no_trade=True,
        record_predictions=True,
    )

    assert report is not None
    assert len(report.all_evaluated) > 0
    # Scanner must have recorded predictions
    assert svc.total_recorded > initial_recorded


# =========================================================================
# 3. OUTCOME RESOLVER: INCOMPLETE HORIZON & BRIEF MOVES
# =========================================================================

def test_incomplete_horizon_does_not_resolve_on_brief_favorable_move(isolated_pipeline_env):
    """Verify price moving briefly in predicted direction before horizon completion does NOT resolve prematurely."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    now = datetime.now(UTC)
    future_time = now + timedelta(minutes=15)

    fc = _make_sample_forecast(
        symbol="NSE:HDFCBANK",
        entry=1600.0,
        target=1640.0,  # Target is 1640
        stop=1580.0,
        action=SignalAction.BUY,
        target_time=future_time,
    )
    pred_id = svc.record_forecast(fc, market="NSE", canonical_symbol="NSE:HDFCBANK")

    # Intermediate tick: price moves briefly from 1600 to 1615 (in predicted direction, but target 1640 NOT hit)
    # Target time has NOT elapsed.
    current_time_intermediate = now + timedelta(minutes=5)
    resolved = svc.resolve_pending_forecasts(
        symbol_or_canonical="NSE:HDFCBANK",
        current_price=1615.0,
        current_time=current_time_intermediate,
    )

    # Must NOT resolve yet!
    assert len(resolved) == 0
    pending_rec = svc.get_pending_prediction(pred_id)
    assert pending_rec is not None
    assert pending_rec.highest_seen == 1615.0
    assert pending_rec.resolved is False


def test_full_horizon_completion_resolves_accurately(isolated_pipeline_env):
    """Verify prediction resolves when target_time horizon has elapsed with genuine observations."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    now = datetime.now(UTC)
    t_entry = now - timedelta(minutes=20)
    t_target = now - timedelta(minutes=5)  # Matured 5 minutes ago

    fc = _make_sample_forecast(
        symbol="NSE:WIPRO",
        entry=500.0,
        target=520.0,
        stop=490.0,
        action=SignalAction.BUY,
        target_time=t_target,
    )
    pred_id = svc.record_forecast(fc, market="NSE", canonical_symbol="NSE:WIPRO")

    # Resolve at current time with genuine price 508.0 (net gain > friction)
    resolved = svc.resolve_pending_forecasts(
        symbol_or_canonical="NSE:WIPRO",
        current_price=508.0,
        current_time=now,
    )

    assert len(resolved) == 1
    out = resolved[0]
    assert out["prediction_id"] == pred_id
    assert out["status"] == "RESOLVED"
    assert out["outcome"] == "WIN"
    assert out["barrier_status"] == "EXPIRED_AT_HORIZON"
    assert out["exit_price"] == 508.0


# =========================================================================
# 4. SEPARATION OF 5 PERFORMANCE DIMENSIONS
# =========================================================================

def test_five_separated_performance_dimensions(isolated_pipeline_env):
    """Verify resolved outcome record contains the 5 explicitly separated evaluation dimensions."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    now = datetime.now(UTC)
    t_target = now - timedelta(minutes=1)

    fc = _make_sample_forecast(
        symbol="NSE:INFY",
        entry=1500.0,
        target=1545.0,
        stop=1470.0,
        action=SignalAction.BUY,
        prob_up=0.75,
        prob_down=0.15,
        prob_flat=0.10,
        confidence=0.75,
        target_time=t_target,
    )
    pred_id = svc.record_forecast(fc, market="NSE", canonical_symbol="NSE:INFY")

    resolved = svc.resolve_pending_forecasts(
        symbol_or_canonical="NSE:INFY",
        current_price=1530.0,
        current_time=now,
    )
    assert len(resolved) == 1
    out = resolved[0]

    # Dimension 1: Directional Prediction Accuracy
    assert out["directional_prediction_correct"] is True
    assert out["market_target_direction"] == "BUY"
    assert out["direction_predicted"] == "BUY"
    assert out["directional_win"] is True

    # Dimension 2: Probability Calibration
    assert "multiclass_brier_score" in out
    assert "binary_brier_score" in out
    assert "log_loss" in out
    assert "calibration_error" in out
    assert 0.0 <= out["multiclass_brier_score"] <= 2.0
    assert 0.0 <= out["binary_brier_score"] <= 1.0

    # Dimension 3: Return Prediction Accuracy
    assert "predicted_return_pct" in out
    assert "actual_market_return_pct" in out
    assert "return_prediction_error_pct" in out
    assert "return_direction_sign_match" in out
    assert out["actual_market_return_pct"] == 2.0  # (1530-1500)/1500 * 100

    # Dimension 4: Risk-Adjusted Trading Performance
    assert "gross_trade_return_pct" in out
    assert "net_trade_return_pct" in out
    assert "market_friction_bps" in out
    assert "mfe_pct" in out
    assert "mae_pct" in out
    assert "barrier_status" in out
    assert out["net_trade_return_pct"] < out["gross_trade_return_pct"]  # Net accounts for friction

    # Dimension 5: Paper Execution Performance
    assert "simulated_fill_price" in out
    assert "simulated_exit_price" in out
    assert "paper_execution_return_pct" in out
    assert "paper_pnl_dollars" in out
    assert out["simulated_fill_price"] >= 1500.0  # Slippage modeled


# =========================================================================
# 5. DATA ROBUSTNESS: MISSING, NONE, STALE & RETRY LOGIC
# =========================================================================

def test_missing_and_zero_price_does_not_fabricate_outcome(isolated_pipeline_env):
    """Verify resolver never fabricates fake price when price is missing or 0.0."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    now = datetime.now(UTC)
    t_target = now - timedelta(minutes=5)

    fc = _make_sample_forecast(symbol="NSE:UNLISTED", entry=100.0, target_time=t_target)
    pred_id = svc.record_forecast(fc, market="NSE", canonical_symbol="NSE:UNLISTED")

    # Attempt resolution with price = 0.0
    resolved = svc.resolve_pending_forecasts(
        symbol_or_canonical="NSE:UNLISTED",
        current_price=0.0,
        current_time=now,
    )

    # Must NOT fabricate outcome
    assert len(resolved) == 0
    rec = svc.get_pending_prediction(pred_id)
    assert rec is not None
    assert rec.retry_count == 1
    assert rec.last_retry_at is not None
    assert rec.resolved is False


def test_market_closure_historical_candle_retrieval(isolated_pipeline_env):
    """Verify closed market retrieves real historical closing candle from MarketStateService."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    now = datetime.now(UTC)
    t_target = now - timedelta(minutes=10)

    # Setup historical candles in MarketStateService
    mkt_svc = MarketStateService.get_instance()
    st = mkt_svc.ensure_instrument_state("NSE:SBIN")
    st.rolling_candles_5m = [
        {"timestamp": (t_target - timedelta(minutes=5)).isoformat(), "close": 780.0},
        {"timestamp": t_target.isoformat(), "close": 795.0},
    ]

    fc = _make_sample_forecast(
        symbol="NSE:SBIN",
        entry=780.0,
        target=810.0,
        stop=765.0,
        target_time=t_target,
    )
    pred_id = svc.record_forecast(fc, market="NSE", canonical_symbol="NSE:SBIN")

    # Pass 0.0 as current real-time tick (market closed)
    resolved = svc.resolve_pending_forecasts(
        symbol_or_canonical="NSE:SBIN",
        current_price=0.0,
        current_time=now,
    )

    assert len(resolved) == 1
    out = resolved[0]
    # Candle close price 795.0 must have been extracted
    assert out["exit_price"] == 795.0
    assert out["outcome"] == "WIN"


def test_duplicate_resolution_prevention_idempotency(isolated_pipeline_env):
    """Verify resolver prevents duplicate outcome creation and maintains idempotency."""
    svc: PredictionLedgerService = isolated_pipeline_env["service"]
    now = datetime.now(UTC)
    t_target = now - timedelta(minutes=2)

    fc = _make_sample_forecast(symbol="NSE:MARUTI", entry=11000.0, target_time=t_target)
    pred_id = svc.record_forecast(fc, market="NSE", canonical_symbol="NSE:MARUTI")

    res_1 = svc.resolve_pending_forecasts("NSE:MARUTI", current_price=11150.0, current_time=now)
    assert len(res_1) == 1

    # Second resolution call must be idempotent
    res_2 = svc.resolve_pending_forecasts("NSE:MARUTI", current_price=11150.0, current_time=now)
    assert len(res_2) == 0

    # Ensure ledger contains exactly one outcome for this pred_id
    outcomes = svc.get_resolved_outcomes()
    matching = [o for o in outcomes if o.get("prediction_id") == pred_id]
    assert len(matching) == 1


def test_restart_recovery_and_persistence(isolated_pipeline_env):
    """Verify pending predictions and resolved outcomes survive restart and reload cleanly."""
    env = isolated_pipeline_env
    svc: PredictionLedgerService = env["service"]
    now = datetime.now(UTC)

    # 1. Record pending prediction
    fc1 = _make_sample_forecast(symbol="NSE:LT", entry=3400.0, target_time=now + timedelta(hours=1))
    id1 = svc.record_forecast(fc1, market="NSE", canonical_symbol="NSE:LT")

    # 2. Record & resolve another prediction
    fc2 = _make_sample_forecast(symbol="NSE:AXISBANK", entry=1100.0, target_time=now - timedelta(minutes=5))
    id2 = svc.record_forecast(fc2, market="NSE", canonical_symbol="NSE:AXISBANK")
    svc.resolve_pending_forecasts("NSE:AXISBANK", current_price=1120.0, current_time=now)

    # Simulate restart by instantiating new service from the same files
    PredictionLedgerService.reset_instance()
    restarted_svc = PredictionLedgerService(
        ledger_file=env["ledger_file"],
        pending_file=env["pending_file"],
        load_persisted=True,
    )

    # Verify pending state was recovered
    pending_reloaded = restarted_svc.get_pending_prediction(id1)
    assert pending_reloaded is not None
    assert pending_reloaded.symbol == "NSE:LT"
    assert pending_reloaded.resolved is False

    # Verify resolved outcome was recovered
    outcomes_reloaded = restarted_svc.get_resolved_outcomes()
    id2_matches = [o for o in outcomes_reloaded if o.get("prediction_id") == id2]
    assert len(id2_matches) == 1
    assert id2_matches[0]["exit_price"] == 1120.0
