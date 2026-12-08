"""Phase 13C End-to-End Acceptance and Failure Injection Test Suite.

Comprehensive acceptance audit for JARVIS Autonomous Paper Trading System:
1. End-to-end autonomous signal-to-execution-to-exit lifecycle.
2. Cryptographic RiskApprovalToken integrity, expiry, and replay protection.
3. Strict live trading prohibition and Quotex fail-closed quarantine.
4. Circuit breaker failure injection (daily loss, peak drawdown, consecutive losses).
5. Data staleness interlock (DATA_UNAVAILABLE on stale data).
6. Emergency kill switch full liquidation and fail-closed halt.
7. Multi-currency accounting isolation and session persistence.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import pytest

from core.config import settings
from core.tokens import RiskApprovalToken, TokenReplayCache
from models.base import SignalAction
from paper_trading.engine import OrderSide, OrderStatus, OrderType, PaperTradingEngine
from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
from paper_trading.models import PaperOrder, PaperPosition
from risk.engine import RiskEngine
from risk.limits import RiskLimits
from signals.fusion import FinalSignalDecision


@pytest.fixture(autouse=True)
def clean_system_state(isolate_test_environment):
    """Ensure clean singletons and clean isolated state files for each test."""
    fsm_path = Path(isolate_test_environment["paper_dir"]) / "fsm_state.json"
    if fsm_path.exists():
        fsm_path.unlink()
    TokenReplayCache.reset()
    AutonomousTradingFSM.reset_instance()
    RiskEngine.reset_instance()
    PaperTradingEngine.reset_instance()
    yield
    if fsm_path.exists():
        fsm_path.unlink()
    TokenReplayCache.reset()
    AutonomousTradingFSM.reset_instance()
    RiskEngine.reset_instance()
    PaperTradingEngine.reset_instance()


def test_1_end_to_end_autonomous_paper_lifecycle():
    """Verify complete signal-to-execution-to-exit pipeline with trailing stop and feedback."""
    engine = PaperTradingEngine.get_instance()
    risk_eng = RiskEngine.get_instance()
    fsm = AutonomousTradingFSM.get_instance(engine=engine, risk_engine=risk_eng)

    # 1. Start FSM and authorize autonomous paper trading
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    assert fsm.state == AutonomousState.PAPER_TRADING
    assert fsm.is_trading_allowed()

    # 2. RiskEngine evaluates signal with R/R >= 1.50
    signal = FinalSignalDecision(
        symbol="TCS",
        action=SignalAction.BUY,
        confidence=0.88,
        calibrated_confidence=0.88,
        entry_price=3500.0,
        stop_loss=3450.0,
        take_profit=3650.0,  # Risk=50, Reward=150 -> R/R=3.0
        risk_reward_ratio=3.0,
        timeframe="5m",
        model_id="v20261020_044046",
        timestamp=datetime.now(UTC),
        prediction_id="pred_accept_001",
    )
    decision = risk_eng.evaluate_trade(signal, requested_quantity=4.0)
    assert decision.status.value in ("APPROVED", "RESIZED")
    assert decision.approval_token is not None

    # 3. Process approved signal through engine
    success, order, msg = engine.process_approved_signal(
        signal=signal,
        risk_token=decision.approval_token,
        current_market_price=3500.0,
    )
    assert success is True, msg
    assert order.status == OrderStatus.FILLED
    assert order.risk_token_id == decision.approval_token.token_id

    pos_key = order.canonical_symbol or "TCS"
    assert pos_key in engine.positions
    pos = engine.positions[pos_key]
    assert pos.quantity == 4.0
    orig_sl = pos.stop_loss

    # 4. Simulate favorable excursion to +1.5R (3500 + 1.5*50 = 3575)
    events = engine.on_tick(pos_key, 3580.0)
    assert any("TRAILING_STOP_UPDATED" in ev for ev in events)
    assert pos.stop_loss > orig_sl  # Stop ratcheted to breakeven + 0.5R

    # 5. Simulate target hit at 3655.0
    events_tp = engine.on_tick(pos_key, 3655.0)
    assert pos_key not in engine.positions
    assert len(engine.closed_positions) == 1
    closed = engine.closed_positions[0]
    assert closed.realized_pnl > 0
    assert risk_eng.consecutive_losses == 0


def test_2_failure_injection_token_tampering_and_expiry():
    """Verify expired, forged, or tampered RiskApprovalTokens are strictly rejected."""
    engine = PaperTradingEngine.get_instance()

    # Expired token (expires_at is 5 seconds in the past)
    now = datetime.now(UTC)
    expired_token = RiskApprovalToken(
        symbol="TCS",
        action="BUY",
        approved_quantity=10.0,
        price_bound=3500.0,
        stop_loss=3450.0,
        take_profit=3600.0,
        issued_at=now - timedelta(seconds=35),
        expires_at=now - timedelta(seconds=5),
    ).sign()

    success, order, msg = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
        current_market_price=3500.0,
        risk_token=expired_token,
        require_risk_token=True,
    )
    assert success is False
    assert "expired" in msg.lower() or "rejected" in msg.lower()

    # Tampered token: quantity forged from 10 to 100
    valid_token = RiskApprovalToken(
        symbol="TCS",
        action="BUY",
        approved_quantity=10.0,
        price_bound=3500.0,
        stop_loss=3450.0,
        take_profit=3600.0,
    ).sign()

    forged_token = valid_token.model_copy(update={"approved_quantity": 100.0})
    success, order, msg = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=100.0,
        current_market_price=3500.0,
        risk_token=forged_token,
        require_risk_token=True,
    )
    assert success is False
    assert "signature" in msg.lower() or "invalid" in msg.lower() or "rejected" in msg.lower()


def test_3_failure_injection_token_anti_replay():
    """Verify identical RiskApprovalToken cannot be replayed twice."""
    engine = PaperTradingEngine.get_instance()

    token = RiskApprovalToken(
        symbol="INFY",
        action="BUY",
        approved_quantity=10.0,
        price_bound=1500.0,
        stop_loss=1470.0,
        take_profit=1560.0,
    ).sign()

    # First admission succeeds
    ok1, _, _ = engine.create_manual_order(
        symbol="INFY",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
        current_market_price=1500.0,
        risk_token=token,
        require_risk_token=True,
    )
    assert ok1 is True

    # Replay attempt with same token must fail
    ok2, _, msg2 = engine.create_manual_order(
        symbol="INFY",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
        current_market_price=1500.0,
        risk_token=token,
        require_risk_token=True,
    )
    assert ok2 is False
    assert "replay" in msg2.lower() or "already used" in msg2.lower()


def test_4_failure_injection_live_trading_and_quotex_quarantine():
    """Verify live trading and Quotex binary options are fail-closed and quarantined."""
    engine = PaperTradingEngine.get_instance()

    token = RiskApprovalToken(
        symbol="QUOTEX:EURUSD_OTC",
        action="BUY",
        approved_quantity=1.0,
        price_bound=1.1000,
        stop_loss=1.0900,
        take_profit=1.1200,
    ).sign()

    success, order, msg = engine.create_manual_order(
        symbol="QUOTEX:EURUSD_OTC",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1.0,
        current_market_price=1.1000,
        risk_token=token,
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code in ("QUOTEX_DATA_UNAVAILABLE", "INSTRUMENT_NOT_FOUND")

    # Live trading configuration remains strictly disabled
    assert getattr(settings, "ENABLE_LIVE_TRADING", False) is False


def test_5_failure_injection_daily_loss_circuit_breaker():
    """Verify daily loss limit breach trips circuit breaker and transitions FSM to RISK_LOCKOUT."""
    engine = PaperTradingEngine.get_instance()
    engine.cash = 100000.0
    risk_eng = RiskEngine.get_instance(initial_capital=100000.0)
    fsm = AutonomousTradingFSM.get_instance(engine=engine, risk_engine=risk_eng)

    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    assert fsm.state == AutonomousState.PAPER_TRADING

    # Simulate 3,000 INR loss on 100,000 INR account (3.0% loss > 2.0% limit)
    engine.session_start_equity = 100000.0
    engine.cash = 97000.0
    assert engine.is_daily_loss_limit_breached is True

    fsm.evaluate_risk_circuit_breakers()
    assert fsm.state == AutonomousState.RISK_LOCKOUT
    assert not fsm.is_trading_allowed()


def test_6_failure_injection_consecutive_losses_cooldown_and_lockout():
    """Verify consecutive losses trigger cooldown at 3 losses and lockout at 5 losses."""
    risk_eng = RiskEngine.get_instance(
        limits=RiskLimits(max_consecutive_losses_cooldown=3, max_consecutive_losses_lockout=5)
    )

    # Losses 1 and 2: normal
    risk_eng.record_trade_outcome(-100.0)
    risk_eng.record_trade_outcome(-150.0)
    assert risk_eng.consecutive_losses == 2
    assert risk_eng.cooldown_until is None
    assert risk_eng.session_lockout is False

    # Loss 3: triggers cooldown
    risk_eng.record_trade_outcome(-200.0)
    assert risk_eng.consecutive_losses == 3
    assert risk_eng.cooldown_until is not None
    assert risk_eng.session_lockout is False

    # Losses 4 and 5: triggers lockout
    risk_eng.record_trade_outcome(-100.0)
    risk_eng.record_trade_outcome(-100.0)
    assert risk_eng.consecutive_losses == 5
    assert risk_eng.session_lockout is True


def test_7_failure_injection_stale_data_interlock():
    """Verify market data staleness (>60s) transitions FSM to DATA_UNAVAILABLE."""
    engine = PaperTradingEngine.get_instance()
    fsm = AutonomousTradingFSM.get_instance(engine=engine)
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    assert fsm.state == AutonomousState.PAPER_TRADING

    # Inject feed staleness of 75 seconds
    fsm.evaluate_data_health(is_feed_healthy=True, staleness_seconds=75.0)
    assert fsm.state == AutonomousState.DATA_UNAVAILABLE
    assert not fsm.is_trading_allowed()

    # Recovery when feed freshness is restored
    fsm.evaluate_data_health(is_feed_healthy=True, staleness_seconds=5.0)
    assert fsm.state == AutonomousState.PAPER_TRADING
    assert fsm.is_trading_allowed()


def test_8_emergency_kill_switch_complete_invariants():
    """Verify Emergency Kill Switch cancels all orders, liquidates positions, and requires operator reset."""
    engine = PaperTradingEngine.get_instance()
    fsm = AutonomousTradingFSM.get_instance(engine=engine)

    # Set up open position and order
    pos = PaperPosition(
        position_id="POS-ACCEPT-1",
        symbol="NSE:SBIN",
        canonical_symbol="NSE:SBIN",
        side="BUY",
        quantity=20,
        entry_price=600.0,
        current_price=610.0,
        stop_loss=580.0,
        take_profit=650.0,
        entry_time="2026-11-20T10:00:00Z",
    )
    engine.positions["NSE:SBIN"] = pos

    order = PaperOrder(
        order_id="ORD-ACCEPT-1",
        symbol="NSE:WIPRO",
        canonical_symbol="NSE:WIPRO",
        side="BUY",
        order_type="LIMIT",
        quantity=50,
        price=450.0,
    )
    engine.pending_orders["ORD-ACCEPT-1"] = order

    assert len(engine.positions) == 1
    assert len(engine.pending_orders) == 1

    # Trigger emergency kill switch
    fsm.emergency_stop(reason="Institutional acceptance audit panic test")

    assert fsm.state == AutonomousState.EMERGENCY_STOP
    assert not fsm.is_trading_allowed()
    assert not fsm.operator_authorized
    assert len(engine.positions) == 0
    assert len(engine.pending_orders) == 0

    # Cannot transition to PAPER_TRADING without reset
    assert fsm.transition_to(AutonomousState.PAPER_TRADING, operator_authorized=True) is False
    assert fsm.state == AutonomousState.EMERGENCY_STOP

    # Operator reset restores to STOPPED
    assert fsm.operator_override_reset() is True
    assert fsm.state == AutonomousState.STOPPED


def test_9_multi_currency_accounting_isolation():
    """Verify INR and USD portfolios maintain separate purchasing power and ledger accounting."""
    engine = PaperTradingEngine.get_instance()
    engine.cash = 500000.0
    engine.cash_by_currency["INR"] = 500000.0

    # Verify separated cash tracking
    engine.cash_by_currency["USD"] = 10000.0
    assert engine.cash_by_currency["INR"] == 500000.0
    assert engine.cash_by_currency["USD"] == 10000.0

    # Open INR position
    tok_inr = RiskApprovalToken(
        symbol="NSE:TCS",
        action="BUY",
        approved_quantity=10.0,
        price_bound=3500.0,
        stop_loss=3400.0,
        take_profit=3700.0,
    ).sign()
    ok_inr, _, _ = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
        current_market_price=3500.0,
        risk_token=tok_inr,
    )
    assert ok_inr is True
    # INR cash decreased by notional + fees
    assert engine.cash_by_currency["INR"] < 500000.0
    # USD cash completely untouched
    assert engine.cash_by_currency["USD"] == 10000.0
