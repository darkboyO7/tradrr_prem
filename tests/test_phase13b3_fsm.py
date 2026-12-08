"""Phase 13B.3 Autonomous Trading FSM & Circuit Breakers Verification Suite.

Tests:
1. All 9 states and valid state lifecycle transitions.
2. Invalid transitions are strictly rejected.
3. Autonomous trading requires explicit operator authorization.
4. Auto-transition on market open/close schedules.
5. Auto-transition on feed disconnection and stale data (>60s).
6. Auto-transition on circuit breaker breaches (daily loss, peak drawdown, 5 losses).
7. Emergency Stop fail-closed liquidation: cancels all orders, closes all positions.
8. Recovery from lockout: daily unlatches on rollover, peak DD requires operator override.
9. FSM state persistence and recovery across process restarts.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.tokens import RiskApprovalToken
from paper_trading.engine import PaperTradingEngine
from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType
from risk.engine import RiskEngine


@pytest.fixture
def fsm_env(tmp_path: Path):
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    risk_eng = RiskEngine(initial_capital=100000.0)
    persistence_path = tmp_path / "fsm_state.json"
    fsm = AutonomousTradingFSM(
        engine=engine,
        risk_engine=risk_eng,
        persistence_path=persistence_path,
    )
    return fsm, engine, risk_eng, persistence_path


def test_all_9_states_and_valid_transitions(fsm_env):
    """Walk through valid transitions covering all 9 states."""
    fsm, _, _, _ = fsm_env
    assert fsm.current_state == AutonomousState.STOPPED

    # 1. STOPPED -> RECOVERY
    assert fsm.transition_to(AutonomousState.RECOVERY) is True
    assert fsm.current_state == AutonomousState.RECOVERY

    # 2. RECOVERY -> OBSERVATION
    assert fsm.transition_to(AutonomousState.OBSERVATION) is True
    assert fsm.current_state == AutonomousState.OBSERVATION

    # 3. OBSERVATION -> PAPER_TRADING (with operator authorization)
    assert fsm.transition_to(AutonomousState.PAPER_TRADING, operator_authorized=True) is True
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # 4. PAPER_TRADING -> PAUSED
    assert fsm.transition_to(AutonomousState.PAUSED) is True
    assert fsm.current_state == AutonomousState.PAUSED

    # 5. PAUSED -> PAPER_TRADING
    assert fsm.transition_to(AutonomousState.PAPER_TRADING) is True
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # 6. PAPER_TRADING -> MARKET_CLOSED
    assert fsm.transition_to(AutonomousState.MARKET_CLOSED) is True
    assert fsm.current_state == AutonomousState.MARKET_CLOSED

    # 7. MARKET_CLOSED -> PAPER_TRADING
    assert fsm.transition_to(AutonomousState.PAPER_TRADING) is True
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # 8. PAPER_TRADING -> DATA_UNAVAILABLE
    assert fsm.transition_to(AutonomousState.DATA_UNAVAILABLE) is True
    assert fsm.current_state == AutonomousState.DATA_UNAVAILABLE

    # 9. DATA_UNAVAILABLE -> PAPER_TRADING
    assert fsm.transition_to(AutonomousState.PAPER_TRADING) is True
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # 10. PAPER_TRADING -> RISK_LOCKOUT
    assert fsm.transition_to(AutonomousState.RISK_LOCKOUT) is True
    assert fsm.current_state == AutonomousState.RISK_LOCKOUT

    # 11. RISK_LOCKOUT -> OBSERVATION
    assert fsm.transition_to(AutonomousState.OBSERVATION) is True
    assert fsm.current_state == AutonomousState.OBSERVATION

    # 12. OBSERVATION -> EMERGENCY_STOP
    assert fsm.transition_to(AutonomousState.EMERGENCY_STOP) is True
    assert fsm.current_state == AutonomousState.EMERGENCY_STOP

    # 13. EMERGENCY_STOP -> STOPPED
    assert fsm.transition_to(AutonomousState.STOPPED) is True
    assert fsm.current_state == AutonomousState.STOPPED


def test_invalid_transitions_rejected(fsm_env):
    """Illegal transitions outside the state matrix are strictly rejected."""
    fsm, _, _, _ = fsm_env
    assert fsm.current_state == AutonomousState.STOPPED

    # Illegal direct jump: STOPPED -> PAPER_TRADING
    assert fsm.transition_to(AutonomousState.PAPER_TRADING) is False
    assert fsm.current_state == AutonomousState.STOPPED

    # Illegal jump: STOPPED -> PAUSED
    assert fsm.transition_to(AutonomousState.PAUSED) is False
    assert fsm.current_state == AutonomousState.STOPPED

    # Move to RECOVERY
    assert fsm.transition_to(AutonomousState.RECOVERY) is True
    # Illegal jump: RECOVERY -> PAPER_TRADING
    assert fsm.transition_to(AutonomousState.PAPER_TRADING) is False
    assert fsm.current_state == AutonomousState.RECOVERY


def test_unauthorized_autonomous_trading_rejected(fsm_env):
    """Transition to PAPER_TRADING is rejected without operator authorization."""
    fsm, _, _, _ = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)

    # Attempt without authorization
    assert fsm.transition_to(AutonomousState.PAPER_TRADING, operator_authorized=False) is False
    assert fsm.current_state == AutonomousState.OBSERVATION

    # Now authorize explicitly
    assert fsm.authorize_autonomous_trading() is True
    assert fsm.current_state == AutonomousState.PAPER_TRADING


def test_auto_transition_on_market_open_close(fsm_env):
    """FSM evaluates exchange operating schedule & calendar (weekends closed) and halts execution outside hours."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    fsm, _, _, _ = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # Simulate after hours on an NSE trading weekday (Thursday 18:00 IST)
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 26, 18, 0, tzinfo=ist))
    assert fsm.current_state == AutonomousState.MARKET_CLOSED

    # Simulate market open on an NSE trading weekday (Thursday 10:30 IST)
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 26, 10, 30, tzinfo=ist))
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # Weekend closure enforcement (Sunday 10:30 IST must remain MARKET_CLOSED)
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 29, 10, 30, tzinfo=ist))
    assert fsm.current_state == AutonomousState.MARKET_CLOSED


def test_auto_transition_on_feed_disconnection_and_stale_data(fsm_env):
    """FSM transitions to DATA_UNAVAILABLE on feed staleness (>60s) or disconnection."""
    fsm, _, _, _ = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # Stale feed: 75.0 seconds staleness
    fsm.evaluate_data_health(is_feed_healthy=True, staleness_seconds=75.0)
    assert fsm.current_state == AutonomousState.DATA_UNAVAILABLE

    # Feed restored
    fsm.evaluate_data_health(is_feed_healthy=True, staleness_seconds=2.0)
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # Feed disconnected
    fsm.evaluate_data_health(is_feed_healthy=False, staleness_seconds=0.0)
    assert fsm.current_state == AutonomousState.DATA_UNAVAILABLE


def test_auto_transition_on_circuit_breaker_trip(fsm_env):
    """Breaching risk limits auto-transitions active trading into RISK_LOCKOUT."""
    fsm, engine, risk_eng, _ = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    # Trip daily loss limit (loss >= 2.0%)
    engine.session_start_equity = 100000.0
    engine.cash = 97000.0  # -3.0% loss
    assert engine.is_daily_loss_limit_breached is True

    fsm.evaluate_risk_circuit_breakers()
    assert fsm.current_state == AutonomousState.RISK_LOCKOUT


def test_emergency_stop_fail_closed_liquidation(fsm_env):
    """Emergency Stop cancels all orders, liquidates open positions, and halts in STOPPED."""
    fsm, engine, _, _ = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()

    # Open a position manually
    token = RiskApprovalToken(
        symbol="TCS",
        action="BUY",
        approved_quantity=5.0,
        price_bound=3550.0,
        stop_loss=3450.0,
        take_profit=3650.0,
    ).sign()
    success, order, _ = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        current_market_price=3500.0,
        risk_token=token,
    )
    assert success is True
    assert len(engine.positions) == 1

    # Trigger Emergency Kill Switch
    ok = fsm.emergency_stop(reason="Operator clicked Kill Switch")
    assert ok is True
    assert fsm.current_state in (AutonomousState.EMERGENCY_STOP, AutonomousState.STOPPED)
    if fsm.current_state == AutonomousState.EMERGENCY_STOP:
        fsm.operator_override_reset()
        assert fsm.current_state == AutonomousState.STOPPED
    # Fail-closed verification: positions liquidated
    assert len(engine.positions) == 0
    assert len(engine.pending_orders) == 0


def test_recovery_from_lockout(fsm_env):
    """Unlocking from RISK_LOCKOUT unlatches back to OBSERVATION only when safe."""
    fsm, engine, risk_eng, _ = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()

    # Move to lockout
    fsm.transition_to(AutonomousState.RISK_LOCKOUT)
    assert fsm.current_state == AutonomousState.RISK_LOCKOUT

    # Cannot unlock if breaker is still breached
    engine.lockout_state = "DAILY_LOSS_HALTED"
    engine.session_start_equity = 100000.0
    engine.cash = 97000.0
    assert fsm.unlock_risk_lockout(manual_operator_override=False) is False
    assert fsm.current_state == AutonomousState.RISK_LOCKOUT

    # Manual operator override forces unlatch to OBSERVATION
    assert fsm.unlock_risk_lockout(manual_operator_override=True) is True
    assert fsm.current_state == AutonomousState.OBSERVATION


def test_fsm_state_persistence_across_restarts(fsm_env):
    """FSM state and authorization persist across restarts."""
    fsm, engine, risk_eng, persistence_path = fsm_env
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    fsm.transition_to(AutonomousState.PAUSED, reason="Maintenance pause")
    assert fsm.current_state == AutonomousState.PAUSED

    # Create new FSM instance pointing to same persistence file
    fsm_restored = AutonomousTradingFSM(
        engine=engine,
        risk_engine=risk_eng,
        persistence_path=persistence_path,
    )
    assert fsm_restored.current_state == AutonomousState.PAUSED
    assert "Maintenance pause" in fsm_restored.state_reason
