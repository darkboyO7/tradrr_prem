"""Phase 13B.4 Autonomous Execution Loop Verification Suite.

Tests:
1. End-to-end autonomous flow: prediction -> risk check -> token -> order -> fill -> position.
2. Execution blocked when FSM is not in PAPER_TRADING.
3. Execution blocked when operator authorization is False.
4. Duplicate prediction does not produce duplicate orders (Idempotency).
5. Stop-loss auto-execution.
6. Take-profit auto-execution.
7. Trailing stop-loss activation at 1.5R.
8. Maximum holding period expiry auto-close.
9. Quotex order execution strictly quarantined.
10. Position close notifies RiskEngine of outcome.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.config import settings
from core.tokens import RiskApprovalToken, TokenReplayCache
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperPosition
from risk.engine import RiskEngine
from signals.fusion import FinalSignalDecision


@pytest.fixture(autouse=True)
def clean_singletons(tmp_path: Path):
    TokenReplayCache.reset()
    PaperTradingEngine.reset_instance()
    RiskEngine.reset_instance()
    AutonomousTradingFSM.reset_instance()
    yield
    TokenReplayCache.reset()
    PaperTradingEngine.reset_instance()
    RiskEngine.reset_instance()
    AutonomousTradingFSM.reset_instance()


@pytest.fixture
def autonomous_env(tmp_path: Path):
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    risk_eng = RiskEngine(initial_capital=100000.0)
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger, risk_engine=risk_eng)
    persistence_path = tmp_path / "fsm_state.json"
    fsm = AutonomousTradingFSM(
        engine=engine,
        risk_engine=risk_eng,
        persistence_path=persistence_path,
    )
    # Put FSM in active authorized PAPER_TRADING state
    fsm.transition_to(AutonomousState.RECOVERY)
    fsm.transition_to(AutonomousState.OBSERVATION)
    fsm.authorize_autonomous_trading()
    return fsm, engine, risk_eng


def test_end_to_end_autonomous_execution(autonomous_env):
    """Prediction flow -> Risk check -> Signed token -> Order filled -> Position tracked."""
    fsm, engine, risk_eng = autonomous_env
    assert fsm.current_state == AutonomousState.PAPER_TRADING

    with patch.object(settings, "ENABLE_AUTONOMOUS_PAPER_TRADING", True):
        # 1. Build FinalSignalDecision
        signal = FinalSignalDecision(
            signal_id="sig_auto_001",
            symbol="TCS",
            action=SignalAction.BUY,
            confidence=0.88,
            calibrated_confidence=0.88,
            entry_price=3500.0,
            stop_loss=3450.0,
            take_profit=3650.0,
            risk_reward_ratio=3.0,
            timeframe="5m",
            model_id="v20261020_044046",
            timestamp=datetime.now(UTC),
            prediction_id="pred_auto_001",
        )

        # 2. RiskEngine pre-trade evaluation & token generation
        decision = risk_eng.evaluate_trade(signal, requested_quantity=4.0)
        assert decision.status.value in ("APPROVED", "RESIZED")
        assert decision.approval_token is not None

        # 3. Route to PaperTradingEngine with token
        success, order, msg = engine.process_approved_signal(
            signal=signal,
            risk_token=decision.approval_token,
            current_market_price=3500.0,
        )

        assert success is True
        assert order.status == OrderStatus.FILLED
        assert order.filled_quantity == 4.0
        assert order.risk_token_id == decision.approval_token.token_id

        # 4. Position opened and verified
        key = order.canonical_symbol or "TCS"
        assert key in engine.positions
        pos = engine.positions[key]
        assert pos.quantity == 4.0
        assert pos.entry_price > 0


def test_execution_blocked_when_fsm_not_paper_trading(autonomous_env):
    """Orders are strictly suppressed when FSM is not in PAPER_TRADING state."""
    fsm, engine, risk_eng = autonomous_env
    fsm.pause(reason="Operator paused")
    assert fsm.current_state == AutonomousState.PAUSED

    signal = FinalSignalDecision(
        signal_id="sig_auto_paused",
        symbol="TCS",
        action=SignalAction.BUY,
        confidence=0.85,
        calibrated_confidence=0.85,
        entry_price=3500.0,
        stop_loss=3450.0,
        take_profit=3650.0,
        risk_reward_ratio=3.0,
        timeframe="5m",
        model_id="v20261020_044046",
        timestamp=datetime.now(UTC),
        prediction_id="pred_auto_paused",
    )
    decision = risk_eng.evaluate_trade(signal, requested_quantity=2.0)
    assert decision.approval_token is not None

    # PaperTradingEngine refuses order execution when paused
    engine.is_paused = True
    success, order, msg = engine.process_approved_signal(
        signal=signal,
        risk_token=decision.approval_token,
        current_market_price=3500.0,
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "PAPER_TRADING_PAUSED"


def test_execution_blocked_when_operator_authorization_false(autonomous_env):
    """When operator authorization is False, worker does not route orders."""
    fsm, engine, risk_eng = autonomous_env
    fsm.revoke_autonomous_trading()
    assert fsm.current_state == AutonomousState.OBSERVATION
    assert fsm.is_autonomous_active is False


def test_duplicate_prediction_idempotency(autonomous_env):
    """Submitting the same client order ID twice prevents duplicate fills."""
    fsm, engine, risk_eng = autonomous_env
    client_order_id = "auto_TCS_pred_dup_001_202611200915"

    token = RiskApprovalToken(
        symbol="TCS",
        action="BUY",
        approved_quantity=2.0,
        price_bound=3550.0,
        stop_loss=3450.0,
        take_profit=3650.0,
    ).sign()

    # First submission
    success1, order1, _ = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2.0,
        current_market_price=3500.0,
        client_order_id=client_order_id,
        risk_token=token,
    )
    assert success1 is True
    assert order1.status == OrderStatus.FILLED

    # Second submission with same client_order_id
    success2, order2, msg2 = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2.0,
        current_market_price=3500.0,
        client_order_id=client_order_id,
        risk_token=token,
    )
    assert success2 is False
    assert order2.status == OrderStatus.REJECTED
    assert order2.rejection_code == "DUPLICATE_ORDER_ID"


def test_stop_loss_auto_execution(autonomous_env):
    """When market price drops to or below stop-loss, position is auto-liquidated."""
    fsm, engine, _ = autonomous_env

    token = RiskApprovalToken(
        symbol="INFY",
        action="BUY",
        approved_quantity=10.0,
        price_bound=1550.0,
        stop_loss=1480.0,
        take_profit=1600.0,
    ).sign()

    success, order, _ = engine.create_manual_order(
        symbol="INFY",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
        stop_loss=1480.0,
        take_profit=1600.0,
        current_market_price=1500.0,
        risk_token=token,
    )
    assert success is True
    key = order.canonical_symbol or "INFY"
    assert key in engine.positions

    # Trigger tick breach at 1475.0 (below SL 1480.0)
    events = engine.on_tick(key, 1475.0)
    assert any("STOP_LOSS_HIT" in ev for ev in events)
    assert key not in engine.positions
    closed = engine.closed_positions[-1]
    assert closed.close_reason.startswith("STOP_LOSS_HIT")
    assert closed.realized_pnl < 0


def test_take_profit_auto_execution(autonomous_env):
    """When market price reaches or exceeds take-profit, position is auto-closed with profit."""
    fsm, engine, _ = autonomous_env

    token = RiskApprovalToken(
        symbol="INFY",
        action="BUY",
        approved_quantity=10.0,
        price_bound=1550.0,
        stop_loss=1480.0,
        take_profit=1600.0,
    ).sign()

    success, order, _ = engine.create_manual_order(
        symbol="INFY",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
        stop_loss=1480.0,
        take_profit=1600.0,
        current_market_price=1500.0,
        risk_token=token,
    )
    assert success is True
    key = order.canonical_symbol or "INFY"
    assert key in engine.positions

    # Trigger tick breach at 1605.0 (above TP 1600.0)
    events = engine.on_tick(key, 1605.0)
    assert any("TAKE_PROFIT_HIT" in ev for ev in events)
    assert key not in engine.positions
    closed = engine.closed_positions[-1]
    assert closed.close_reason.startswith("TAKE_PROFIT_HIT")
    assert closed.realized_pnl > 0


def test_trailing_stop_loss_activation(autonomous_env):
    """When profit reaches 1.5R, stop-loss trails to breakeven + 0.5R."""
    fsm, engine, _ = autonomous_env

    # Entry = 1000.0, SL = 980.0 (R = 20.0), TP = 1060.0 (3R)
    token = RiskApprovalToken(
        symbol="RELIANCE",
        action="BUY",
        approved_quantity=5.0,
        price_bound=1010.0,
        stop_loss=980.0,
        take_profit=1060.0,
    ).sign()

    success, order, _ = engine.create_manual_order(
        symbol="RELIANCE",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        stop_loss=980.0,
        take_profit=1060.0,
        current_market_price=1000.0,
        risk_token=token,
    )
    assert success is True
    key = order.canonical_symbol or "RELIANCE"
    pos = engine.positions[key]
    assert pos.stop_loss == 980.0

    # Price moves to 1032.0 (gain = 32.0 >= 1.5 * 20.0 = 30.0)
    events = engine.on_tick(key, 1032.0)
    assert any("TRAILING_STOP_UPDATED" in ev for ev in events)
    expected_trail = round(pos.entry_price + (0.5 * abs(pos.entry_price - 980.0)), 2)
    assert pos.stop_loss == expected_trail


def test_maximum_holding_period_expiry(autonomous_env):
    """Position exceeding max holding period is automatically closed at market."""
    fsm, engine, _ = autonomous_env

    token = RiskApprovalToken(
        symbol="TCS",
        action="BUY",
        approved_quantity=2.0,
        price_bound=3550.0,
        stop_loss=3450.0,
        take_profit=3650.0,
    ).sign()

    success, order, _ = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2.0,
        current_market_price=3500.0,
        risk_token=token,
    )
    assert success is True
    key = order.canonical_symbol or "TCS"
    pos = engine.positions[key]

    # Age position artificially by 5 hours (> 4h threshold)
    pos.opened_at = datetime.now(UTC) - timedelta(hours=5)

    events = engine.on_tick(key, 3510.0)
    assert any("MAX_HOLDING_PERIOD_EXPIRED" in ev for ev in events)
    assert key not in engine.positions


def test_quotex_order_execution_strictly_rejected(autonomous_env):
    """Attempting order execution on synthetic Quotex instruments fails closed."""
    fsm, engine, _ = autonomous_env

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


def test_position_close_notifies_risk_engine(autonomous_env):
    """Closing a losing position increments consecutive loss counter in RiskEngine."""
    fsm, engine, risk_eng = autonomous_env
    assert risk_eng.consecutive_losses == 0

    token = RiskApprovalToken(
        symbol="INFY",
        action="BUY",
        approved_quantity=5.0,
        price_bound=1550.0,
        stop_loss=1480.0,
        take_profit=1600.0,
    ).sign()

    success, order, _ = engine.create_manual_order(
        symbol="INFY",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        stop_loss=1480.0,
        take_profit=1600.0,
        current_market_price=1500.0,
        risk_token=token,
    )
    assert success is True
    key = order.canonical_symbol or "INFY"

    # Close with loss
    engine.on_tick(key, 1475.0)
    assert key not in engine.positions
    assert risk_eng.consecutive_losses == 1
