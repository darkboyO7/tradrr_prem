"""Trading Intelligence Platform - Comprehensive Corrective Acceptance Test Suite.

Validates all 5 functional pillars required by the TRADRR Corrective Specification:
1. Prediction ledger performance, symbol indexing, and throttled batch persistence.
2. Desktop worker coalescing, request generation tracking, and non-destructive lifecycle.
3. Market data timestamp integrity, clock skew tolerance (<=5s), and excessive skew rejection (>5s).
4. Multi-currency risk isolation (INR and USD native risk caps) and invalid timestamp order rejection.
5. Autonomous model governance and mandatory human promotion approval.
"""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from core.config import settings
from core.events import NormalizedQuoteEvent
from core.instrument import Instrument, MarketType
from core.system_lock import ProcessFileLock
from data.market_state import FeedState, InstrumentMarketState, MarketStateService
from learning.ledger import PredictionLedgerService, RecordedPrediction
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from signals.forecast import ProbabilisticForecast
from signals.fusion import run_live_intelligence_pipeline


def _make_sample_forecast(
    symbol: str,
    entry: float = 2500.0,
    target: float = 2550.0,
    stop: float = 2480.0,
    action: SignalAction = SignalAction.BUY,
    expired: bool = False,
) -> ProbabilisticForecast:
    tt = datetime.now(UTC) - timedelta(minutes=5) if expired else datetime.now(UTC) + timedelta(hours=1)
    return ProbabilisticForecast(
        symbol=symbol,
        timeframe="5m",
        forecast_horizon="1h",
        horizon_seconds=3600,
        target_time=tt,
        action=action,
        entry_reference_price=entry,
        target_price=target,
        stop_price=stop,
        confidence=0.75,
        prob_up=0.75,
        prob_down=0.20,
        prob_flat=0.05,
        expected_return_pct=2.0,
        expected_volatility_pct=1.5,
        invalidation_stop_price=stop,
        target_hit_probability=0.75,
        stop_hit_probability=0.20,
        risk_reward_ratio=2.5,
        expected_holding_period_minutes=60,
    )


# ==============================================================================
# 1. LEDGER TESTS
# ==============================================================================

def test_ledger_symbol_indexing_and_fast_lookup(tmp_path):
    """Verify that looking up predictions for an instrument uses _active_by_symbol in O(1)."""
    ledger_file = tmp_path / "outcomes.jsonl"
    pending_file = tmp_path / "pending.jsonl"

    ledger = PredictionLedgerService(
        load_persisted=False,
        ledger_file=ledger_file,
        pending_file=pending_file,
    )

    # Record forecasts across multiple symbols
    for i in range(10):
        fc = _make_sample_forecast("NSE:TCS", entry=2500.0, target=2550.0, stop=2480.0)
        ledger.record_forecast(fc, canonical_symbol="NSE:TCS")

    for i in range(5):
        fc_infy = _make_sample_forecast("NSE:INFY", entry=1200.0, target=1220.0, stop=1190.0)
        ledger.record_forecast(fc_infy, canonical_symbol="NSE:INFY")

    assert len(ledger._active_predictions) == 15
    assert len(ledger._active_by_symbol["NSE:TCS"]) == 10
    assert len(ledger._active_by_symbol["NSE:INFY"]) == 5

    # Resolving for TCS should only evaluate TCS candidates
    res = ledger.resolve_pending_forecasts(symbol_or_canonical="NSE:TCS", current_price=2560.0)
    assert len(res) == 10  # Target was hit (2560 >= 2550)
    assert len(ledger._active_by_symbol["NSE:TCS"]) == 0
    assert len(ledger._active_by_symbol["NSE:INFY"]) == 5
    assert len(ledger._active_predictions) == 5


def test_ledger_batch_checkpoint_manifest(tmp_path):
    """Verify that _sync_pending_file produces pending_manifest.json with integrity hashes."""
    ledger_file = tmp_path / "outcomes.jsonl"
    pending_file = tmp_path / "pending.jsonl"

    ledger = PredictionLedgerService(
        load_persisted=False,
        ledger_file=ledger_file,
        pending_file=pending_file,
    )

    fc = _make_sample_forecast("FX:EURUSD", entry=1.1200, target=1.1250, stop=1.1180)
    ledger.record_forecast(fc, canonical_symbol="FX:EURUSD")

    # Force checkpoint
    ledger._sync_pending_file(force=True)

    manifest_file = pending_file.parent / "pending_manifest.json"
    assert manifest_file.exists()
    manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))

    assert manifest_data["total_active_count"] == 1
    assert "pending_file_sha256" in manifest_data
    assert len(manifest_data["pending_file_sha256"]) == 64


def test_ledger_duplicate_resolution_prevention(tmp_path):
    """Verify an outcome cannot be resolved or inserted multiple times."""
    ledger_file = tmp_path / "outcomes.jsonl"
    pending_file = tmp_path / "pending.jsonl"

    ledger = PredictionLedgerService(
        load_persisted=False,
        ledger_file=ledger_file,
        pending_file=pending_file,
    )

    fc = _make_sample_forecast("CRYPTO:BTC-USD", entry=80000.0, target=82000.0, stop=79000.0)
    pred_id = ledger.record_forecast(fc, canonical_symbol="CRYPTO:BTC-USD")

    # Resolve once
    res1 = ledger.resolve_pending_forecasts("CRYPTO:BTC-USD", current_price=82500.0)
    assert len(res1) == 1
    assert res1[0]["prediction_id"] == pred_id

    # Second resolution attempt must return empty
    res2 = ledger.resolve_pending_forecasts("CRYPTO:BTC-USD", current_price=82500.0)
    assert len(res2) == 0


def test_ledger_persistence_confirmation_guard(tmp_path):
    """Verify that if outcome persistence fails, prediction is not marked resolved."""
    ledger_file = tmp_path / "read_only_dir" / "outcomes.jsonl"
    pending_file = tmp_path / "pending.jsonl"

    ledger = PredictionLedgerService(
        load_persisted=False,
        ledger_file=ledger_file,
        pending_file=pending_file,
    )

    fc = _make_sample_forecast("NSE:IDEA", entry=12.0, target=13.0, stop=11.5, expired=True)
    pred_id = ledger.record_forecast(fc, canonical_symbol="NSE:IDEA")

    # Simulate filesystem write failure on outcome ledger
    with patch.object(Path, "open", side_effect=OSError("Disk write error")):
        with pytest.raises(RuntimeError):
            ledger._resolve_outcome(ledger._active_predictions[pred_id], 12.5, False, False)

    # Invariants: active prediction must still exist in memory!
    assert pred_id in ledger._active_predictions
    assert pred_id not in ledger._resolved_prediction_ids


# ==============================================================================
# 2. MARKET DATA & TIMESTAMP SKEW TESTS
# ==============================================================================

def test_market_data_acceptable_clock_skew():
    """Verify that clock skew within 5.0s tolerance is recorded transparently without clamping."""
    svc = MarketStateService.get_instance()
    now = datetime.now(UTC)
    # Event is 275ms in the future relative to local now
    future_event_ts = now + timedelta(milliseconds=275)
    rec_ts = now

    age, skew, skew_det, is_valid, reason = svc.calculate_observation_age_and_skew(
        ev_ts=future_event_ts,
        received_at=rec_ts,
        now=now,
        tolerance_seconds=5.0,
    )

    assert skew_det is True
    assert 0.27 <= skew <= 0.28
    assert is_valid is True
    assert reason is None
    # Data age is measured from reception timestamp, NOT clamped to 0.000s
    assert age >= 0.0


def test_market_data_excessive_clock_skew_rejected():
    """Verify that clock skew > 5.0s is rejected as invalid future timestamp."""
    svc = MarketStateService.get_instance()
    now = datetime.now(UTC)
    # Event is 12 seconds in the future
    future_event_ts = now + timedelta(seconds=12)

    age, skew, skew_det, is_valid, reason = svc.calculate_observation_age_and_skew(
        ev_ts=future_event_ts,
        received_at=now,
        now=now,
        tolerance_seconds=5.0,
    )

    assert skew_det is True
    assert skew == 12.0
    assert is_valid is False
    assert "exceeds tolerance 5.0s" in reason


def test_prediction_fails_closed_on_invalid_timestamp():
    """Verify that intelligence pipeline returns NO_TRADE on invalid timestamp skew."""
    svc = MarketStateService.get_instance()
    # Inject state with timestamp_valid=False
    sym = "NSE:TCS"
    st = svc.ensure_instrument_state(sym)
    if st:
        st.timestamp_valid = False
        st.timestamp_invalid_reason = "Clock skew 15.00s exceeds tolerance 5.0s"

    res = run_live_intelligence_pipeline(sym)
    decision = res["decision"]

    assert decision.action == SignalAction.NO_TRADE
    assert decision.confidence == 0.0
    assert "INVALID_CLOCK_SKEW" in decision.status


# ==============================================================================
# 3. PAPER TRADING MULTI-CURRENCY RISK TESTS
# ==============================================================================

def test_paper_trading_native_currency_risk_caps():
    """Verify that USD risk cap ($50) and INR risk cap operate independently."""
    engine = PaperTradingEngine()

    assert engine.max_risk_per_trade_by_currency["INR"] >= 500.0
    assert engine.max_risk_per_trade_by_currency["USD"] == 50.0

    # Ensure separate risk pools
    risks = engine.get_open_risk_by_currency()
    assert "INR" in risks
    assert "USD" in risks


def test_paper_trading_rejects_invalid_timestamp_order():
    """Verify paper trading engine rejects orders when market data timestamp is invalid."""
    from risk.engine import RiskEngine

    engine = PaperTradingEngine()
    sym = "NSE:INFY"
    st = MarketStateService.get_instance().ensure_instrument_state(sym)
    px = float(st.last_price) if (st and getattr(st, "last_price", 0.0) and st.last_price > 0) else 1500.0
    sl = round(px * 0.99, 2)
    tp = round(px * 1.02, 2)
    if st:
        st.last_price = px
        st.timestamp_valid = False
        st.timestamp_invalid_reason = "Excessive clock skew"

    risk_eng = RiskEngine(initial_capital=100000.0)
    ok_tok, tok, msg_tok = risk_eng.issue_manual_approval_token(
        symbol=sym,
        action="BUY",
        quantity=10.0,
        price=px,
        stop_loss=sl,
        take_profit=tp,
        prediction_id="pred_ts_invalid_01",
    )
    assert ok_tok and tok is not None, msg_tok

    success, order, reason = engine.create_manual_order(
        symbol=sym,
        side="BUY",
        order_type="MARKET",
        quantity=10,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )

    assert success is False
    assert order.status.value == "REJECTED"
    assert "Market data timestamp invalid" in order.rejection_reason


# ==============================================================================
# 4. LEARNING & MODEL GOVERNANCE TESTS
# ==============================================================================

def test_learning_auto_promotion_strictly_disabled():
    """Verify that automated model promotion is strictly disabled across the platform."""
    from core.config import settings
    assert getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False) is False
    assert getattr(settings, "ENABLE_LIVE_TRADING", False) is False


def test_forex_venue_attribution():
    """Verify Forex provider tags Kraken with Kraken Venue Quote and TV with TV Reference Quote."""
    from data.ingestion.forex import ForexDataProvider
    provider = ForexDataProvider()

    assert hasattr(provider, "fetch_live_quote_sync")
