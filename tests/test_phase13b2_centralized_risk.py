"""Phase 13B.2 Centralized Risk Governance & Execution Authorization Verification Suite.

Tests:
1. Valid RiskApprovalToken accepted and executed.
2. Unsigned / tampered token rejected (CRYPTO_REJECTION).
3. Expired token (>30s) rejected (TOKEN_EXPIRED).
4. Replayed token rejected by anti-replay cache (TOKEN_REPLAYED).
5. Bypassed order without token rejected (NO_RISK_TOKEN).
6. Consecutive losses tracking: 3 losses -> cooldown, 5 losses -> session lockout.
7. Sector concentration limit rejection (EXPOSURE_LIMIT_SECTOR).
8. Friction ceiling rejection (UNECONOMIC_AFTER_TRANSACTION_COSTS).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.tokens import RiskApprovalToken, TokenReplayCache, verify_risk_token_for_order
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType
from risk.engine import RiskDecisionStatus, RiskEngine
from risk.limits import RiskLimits
from signals.fusion import FinalSignalDecision


@pytest.fixture(autouse=True)
def reset_replay_cache():
    TokenReplayCache.reset()
    yield
    TokenReplayCache.reset()


def _make_sample_signal(
    symbol: str = "TCS",
    action: SignalAction = SignalAction.BUY,
    price: float = 3500.0,
    sl: float = 3450.0,
    tp: float = 3650.0,
) -> FinalSignalDecision:
    rr = round(abs(tp - price) / abs(price - sl), 2)
    return FinalSignalDecision(
        signal_id=f"sig_{uuid.uuid4().hex[:8]}",
        symbol=symbol,
        action=action,
        confidence=0.85,
        calibrated_confidence=0.85,
        entry_price=price,
        stop_loss=sl,
        take_profit=tp,
        risk_reward_ratio=rr,
        timeframe="5m",
        model_id="TEST_MODEL",
        timestamp=datetime.now(UTC),
        prediction_id=f"pred_{uuid.uuid4().hex[:8]}",
    )


def test_valid_token_accepted_and_executed(tmp_path: Path):
    """A valid, signed RiskApprovalToken from RiskEngine is accepted and executed."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    risk_eng = RiskEngine(initial_capital=100000.0)

    signal = _make_sample_signal(symbol="TCS", price=3500.0, sl=3450.0, tp=3650.0)
    decision = risk_eng.evaluate_trade(signal, requested_quantity=5.0)

    assert decision.status == RiskDecisionStatus.APPROVED
    assert decision.approval_token is not None
    token = decision.approval_token
    assert token.is_signature_valid() is True

    # Submit to PaperTradingEngine with token
    success, order, msg = engine.process_approved_signal(
        signal=signal,
        risk_token=token,
        current_market_price=3500.0,
    )

    assert success is True
    assert order.status == OrderStatus.FILLED
    assert order.filled_quantity == 5.0
    key = order.canonical_symbol or "TCS"
    assert key in engine.positions


def test_tampered_token_rejected_crypto_rejection(tmp_path: Path):
    """An altered or forged token fails cryptographic signature verification."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    risk_eng = RiskEngine(initial_capital=100000.0)

    signal = _make_sample_signal(symbol="TCS", price=3500.0, sl=3450.0, tp=3650.0)
    decision = risk_eng.evaluate_trade(signal, requested_quantity=5.0)
    token = decision.approval_token
    assert token is not None

    # Tamper with approved quantity without re-signing
    token.approved_quantity = 500.0  # Attempt unauthorized size inflation

    success, order, msg = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        current_market_price=3500.0,
        risk_token=token,
        require_risk_token=True,
    )

    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "CRYPTO_REJECTION"


def test_expired_token_rejected(tmp_path: Path):
    """A token whose 30s TTL has passed is rejected with TOKEN_EXPIRED."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)

    # Create expired token
    token = RiskApprovalToken(
        prediction_id="pred_expired_1",
        symbol="TCS",
        action="BUY",
        approved_quantity=5.0,
        price_bound=3550.0,
        stop_loss=3450.0,
        take_profit=3650.0,
        issued_at=datetime.now(UTC) - timedelta(seconds=60),
        expires_at=datetime.now(UTC) - timedelta(seconds=30),  # Expired 30s ago
    ).sign()

    assert token.is_signature_valid() is True
    assert token.is_expired() is True

    success, order, msg = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        current_market_price=3500.0,
        risk_token=token,
        require_risk_token=True,
    )

    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "TOKEN_EXPIRED"


def test_replay_token_rejected(tmp_path: Path):
    """Replaying an already-consumed RiskApprovalToken is rejected by anti-replay cache."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    risk_eng = RiskEngine(initial_capital=100000.0)

    signal = _make_sample_signal(symbol="TCS", price=3500.0, sl=3450.0, tp=3650.0)
    decision = risk_eng.evaluate_trade(signal, requested_quantity=2.0)
    token = decision.approval_token
    assert token is not None

    # First execution succeeds
    success1, order1, _ = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2.0,
        current_market_price=3500.0,
        risk_token=token,
        require_risk_token=True,
    )
    assert success1 is True
    assert order1.status == OrderStatus.FILLED

    # Second execution using identical token (replay attempt)
    success2, order2, msg2 = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2.0,
        current_market_price=3500.0,
        risk_token=token,
        require_risk_token=True,
    )
    assert success2 is False
    assert order2.status == OrderStatus.REJECTED
    assert order2.rejection_code == "TOKEN_REPLAYED"


def test_durable_replay_protection_across_restarts(tmp_path: Path):
    """Verify that consumed token replay protection survives across cache resets / process restarts."""
    persist_file = tmp_path / "consumed_tokens.jsonl"
    TokenReplayCache.reset()
    cache1 = TokenReplayCache.get_instance(persistence_path=persist_file)

    token = RiskApprovalToken(
        symbol="TCS",
        action="BUY",
        approved_quantity=2.0,
        price_bound=3550.0,
        stop_loss=3450.0,
        take_profit=3650.0,
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    ).sign()

    # Verify and consume token in session 1
    valid, code, msg = verify_risk_token_for_order(
        token, order_symbol="TCS", order_action="BUY", order_quantity=2.0, order_price=3500.0, consume=True
    )
    assert valid is True
    assert cache1.is_consumed(token.token_id, token.nonce) is True
    assert persist_file.exists()

    # Simulate process restart by resetting singleton and reloading from disk
    TokenReplayCache.reset()
    cache2 = TokenReplayCache.get_instance(persistence_path=persist_file)
    assert cache2.is_consumed(token.token_id, token.nonce) is True

    # Replay attempt in session 2 must fail closed
    valid2, code2, msg2 = verify_risk_token_for_order(
        token, order_symbol="TCS", order_action="BUY", order_quantity=2.0, order_price=3500.0, consume=True
    )
    assert valid2 is False
    assert code2 == "TOKEN_REPLAYED"


def test_bypassed_order_no_token_rejected(tmp_path: Path):
    """Submitting an order without a RiskApprovalToken when enforcement is active is rejected."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)

    success, order, msg = engine.create_manual_order(
        symbol="TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2.0,
        current_market_price=3500.0,
        risk_token=None,
        require_risk_token=True,
    )

    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "NO_RISK_TOKEN"


def test_consecutive_losses_cooldown_and_lockout():
    """Verify that 3 consecutive losses triggers a 1-hour cooldown, and 5 triggers session lockout."""
    risk_eng = RiskEngine(initial_capital=100000.0)
    signal = _make_sample_signal(symbol="TCS", price=3500.0, sl=3450.0, tp=3650.0)

    # 1. Initially normal
    d0 = risk_eng.evaluate_trade(signal, requested_quantity=2.0)
    assert d0.status == RiskDecisionStatus.APPROVED

    # 2. Record 3 consecutive losses -> triggers cooldown
    risk_eng.record_trade_outcome(-500.0)
    risk_eng.record_trade_outcome(-300.0)
    risk_eng.record_trade_outcome(-400.0)
    assert risk_eng.consecutive_losses == 3
    assert risk_eng.cooldown_until is not None
    assert risk_eng.session_lockout is False

    d_cooldown = risk_eng.evaluate_trade(signal, requested_quantity=2.0)
    assert d_cooldown.status == RiskDecisionStatus.REJECTED
    assert d_cooldown.rejection_code == "CONSECUTIVE_LOSS_COOLDOWN"

    # 3. Record 2 more losses (5 total) -> triggers session lockout
    risk_eng.record_trade_outcome(-200.0)
    risk_eng.record_trade_outcome(-150.0)
    assert risk_eng.consecutive_losses == 5
    assert risk_eng.session_lockout is True

    d_lockout = risk_eng.evaluate_trade(signal, requested_quantity=2.0)
    assert d_lockout.status == RiskDecisionStatus.REJECTED
    assert d_lockout.rejection_code == "CONSECUTIVE_LOSS_LOCKOUT"

    # 4. Session reset unlatches lockout
    risk_eng.reset_daily_session()
    assert risk_eng.session_lockout is False
    assert risk_eng.consecutive_losses == 0
    d_restored = risk_eng.evaluate_trade(signal, requested_quantity=2.0)
    assert d_restored.status == RiskDecisionStatus.APPROVED


def test_sector_concentration_rejection():
    """Verify that orders exceeding 35% sector exposure are rejected."""
    limits = RiskLimits(max_sector_exposure_pct=0.35)
    risk_eng = RiskEngine(initial_capital=100000.0, limits=limits)

    # TECHNOLOGY sector already has 35,000 INR committed (35% of 100k equity)
    risk_eng.open_positions = {
        "TCS": 20000.0,
        "INFY": 15000.0,
    }

    # Attempt to open WIPRO (also TECHNOLOGY sector) with explicit quantity
    signal = _make_sample_signal(symbol="WIPRO", price=500.0, sl=490.0, tp=525.0)
    decision = risk_eng.evaluate_trade(signal, requested_quantity=20.0)

    assert decision.status == RiskDecisionStatus.REJECTED
    assert decision.rejection_code == "EXPOSURE_LIMIT_SECTOR"


def test_friction_ceiling_rejection():
    """Verify that trades where transaction friction >= 50% of target reward are rejected."""
    risk_eng = RiskEngine(initial_capital=100000.0)

    # Price = 10000.0. SL = 9998.0 (sl_dist = 2.0), TP = 10004.0 (tp_dist = 4.0)
    # R/R ratio is 4.0 / 2.0 = 2.0 >= 1.50 (passes R/R check).
    # Roundtrip friction (16 bps) = 16.0 INR.
    # 50% of target reward is 2.0 INR. Friction (16.0) far exceeds 50% of reward (2.0).
    signal = _make_sample_signal(
        symbol="RELIANCE",
        price=10000.0,
        sl=9998.0,
        tp=10004.0,
    )
    decision = risk_eng.evaluate_trade(signal, requested_quantity=1.0)

    assert decision.status == RiskDecisionStatus.REJECTED
    assert decision.rejection_code == "UNECONOMIC_AFTER_TRANSACTION_COSTS"
