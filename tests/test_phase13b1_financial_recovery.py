"""Phase 13B.1 Financial Recovery & Accounting Verification Suite.

Tests:
1. Profitable restart: Restarting with >$100k equity does not halt the engine.
2. Losing-session restart: Intraday loss is persisted and restored correctly.
3. Historical cumulative loss recovery: Multi-day historical loss (e.g. 5% cumulative loss)
   resets session baseline to 0% daily loss on new day and does NOT halt the engine.
4. Available liquidity cap: Order sizes are bounded by available order book depth.
5. Buying power enforcement: Orders requiring cash/margin beyond buying power are rejected.
6. MTM vs Liquidation valuation: Mark-to-market and net liquidation value (accounting for exit
   costs) are accurately calculated.
7. Session rollover: New trading day resets daily baseline equity and session PnL.
8. Ledger replay idempotency: Successive ledger replays produce deterministic identical state.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.instrument import MarketType
from paper_trading.currency import ExchangeRateService
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition
from paper_trading.simulator import ExecutionSimulator


@pytest.fixture
def temp_ledger(tmp_path: Path) -> PaperOrderLedger:
    ledger_path = tmp_path / "paper_ledger.jsonl"
    session_path = tmp_path / "paper_session_state.json"
    return PaperOrderLedger(ledger_path=ledger_path, session_state_path=session_path)


def test_profitable_restart_no_halt(tmp_path: Path):
    """Verify that restarting with equity > initial cash does not halt the engine."""
    session_path = tmp_path / "paper_session_state.json"
    ledger_path = tmp_path / "paper_ledger.jsonl"
    ledger = PaperOrderLedger(ledger_path=ledger_path, session_state_path=session_path)
    current_session_id = PaperTradingEngine.get_current_trading_session_id()

    # Save session state where starting equity was 100k, ending cash is 105k
    session_data = {
        "session_id": current_session_id,
        "session_start_time": datetime.now(UTC).isoformat(),
        "lifetime_starting_capital": 100000.0,
        "lifetime_starting_capital_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "session_start_equity": 100000.0,
        "session_start_equity_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "peak_equity": 105000.0,
        "peak_equity_by_currency": {"INR": 105000.0, "USD": 100000.0},
        "cash": 105000.0,
        "cash_by_currency": {"INR": 105000.0, "USD": 100000.0},
        "lockout_state": "NORMAL",
        "lockout_reason": None,
    }
    session_path.write_text(json.dumps(session_data), encoding="utf-8")

    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    engine.recover_state_from_ledger()

    assert engine.cash == 105000.0
    assert engine.is_daily_loss_limit_breached is False
    assert engine.portfolio_risk_status == "NORMAL"


def test_losing_session_restart_recovers_state(tmp_path: Path):
    """Verify that an intraday session loss >= 2% is accurately recovered and triggers halt."""
    session_path = tmp_path / "paper_session_state.json"
    ledger_path = tmp_path / "paper_ledger.jsonl"
    ledger = PaperOrderLedger(ledger_path=ledger_path, session_state_path=session_path)
    current_session_id = PaperTradingEngine.get_current_trading_session_id()

    # Intraday loss from 100k down to 97.5k (-2.5% loss > 2.0% daily threshold)
    session_data = {
        "session_id": current_session_id,
        "session_start_time": datetime.now(UTC).isoformat(),
        "lifetime_starting_capital": 100000.0,
        "lifetime_starting_capital_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "session_start_equity": 100000.0,
        "session_start_equity_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "peak_equity": 100000.0,
        "peak_equity_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "cash": 97500.0,
        "cash_by_currency": {"INR": 97500.0, "USD": 100000.0},
        "lockout_state": "DAILY_LOSS_HALTED",
        "lockout_reason": "Daily loss limit breached",
    }
    session_path.write_text(json.dumps(session_data), encoding="utf-8")

    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    engine.recover_state_from_ledger()

    assert engine.cash == 97500.0
    assert engine.is_daily_loss_limit_breached is True
    assert engine.portfolio_risk_status == "DAILY_LOSS_HALTED"


def test_historical_cumulative_losses_do_not_halt_new_session(tmp_path: Path):
    """DEF-13A-01 Regression Test: Cumulative loss over prior days (-5.0%)
    must NOT halt a newly opened daily session whose today's loss is 0%."""
    session_path = tmp_path / "paper_session_state.json"
    ledger_path = tmp_path / "paper_ledger.jsonl"
    ledger = PaperOrderLedger(ledger_path=ledger_path, session_state_path=session_path)

    # Historical state from yesterday with $95,000 remaining out of 100k (5% loss < 10% peak limit)
    yesterday = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y%m%d")
    old_session_data = {
        "session_id": f"NSE_{yesterday}_SESSION",
        "session_start_time": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
        "lifetime_starting_capital": 100000.0,
        "lifetime_starting_capital_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "session_start_equity": 96000.0,
        "session_start_equity_by_currency": {"INR": 96000.0, "USD": 100000.0},
        "peak_equity": 100000.0,
        "peak_equity_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "cash": 95000.0,
        "cash_by_currency": {"INR": 95000.0, "USD": 100000.0},
        "lockout_state": "DAILY_LOSS_HALTED",
        "lockout_reason": "Yesterday daily loss",
    }
    session_path.write_text(json.dumps(old_session_data), encoding="utf-8")

    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    engine.recover_state_from_ledger()

    # Session rollover must trigger: today's session starting equity becomes 95,000
    assert engine.session_start_equity == pytest.approx(95000.0, rel=1e-3)
    assert engine.lifetime_starting_capital == 100000.0
    assert engine.cash == pytest.approx(95000.0, rel=1e-3)
    # Today's daily loss is 0.0, so daily loss limit must NOT be breached
    assert engine.is_daily_loss_limit_breached is False
    assert engine.lockout_state == "NORMAL"


def test_partial_fill_available_liquidity_cap(tmp_path: Path):
    """Order sizes exceeding available liquidity are capped to available book depth."""
    from paper_trading.research_adapter import IsolatedPaperResearchSimulator

    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        positions_path=tmp_path / "positions.jsonl",
        outcomes_path=tmp_path / "outcomes.jsonl",
        risk_state_path=tmp_path / "risk.json",
        session_state_path=tmp_path / "session.json",
    )
    engine = IsolatedPaperResearchSimulator(initial_cash=100000.0, ledger=ledger)

    # Submit an order for 30 units (30 * 2500 = 75,000 INR <= 100,000 INR cash)
    # Book depth is restricted to 10 units
    success, order, reason = engine.simulate_research_order(
        symbol="RELIANCE",
        side=OrderSide.BUY,
        quantity=30.0,
        order_type=OrderType.MARKET,
        current_market_price=2500.0,
        available_liquidity_qty=10.0,
    )

    assert success is True
    assert order.status == OrderStatus.PARTIALLY_FILLED
    assert order.filled_quantity == 10.0
    key = order.canonical_symbol or "RELIANCE"
    assert key in engine.positions
    pos = engine.positions[key]
    assert pos.quantity == 10.0


def test_buying_power_enforcement(tmp_path: Path):
    """Orders requiring cash/margin beyond available buying power are rejected."""
    from paper_trading.research_adapter import IsolatedPaperResearchSimulator

    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        positions_path=tmp_path / "positions.jsonl",
        outcomes_path=tmp_path / "outcomes.jsonl",
        risk_state_path=tmp_path / "risk.json",
        session_state_path=tmp_path / "session.json",
    )
    engine = IsolatedPaperResearchSimulator(initial_cash=10000.0, ledger=ledger)

    # Try to buy 100 shares of MRF @ 100,000 INR = 10,000,000 INR (far exceeds 10,000 cash)
    success, order, reason = engine.simulate_research_order(
        symbol="MRF",
        side=OrderSide.BUY,
        quantity=100.0,
        order_type=OrderType.MARKET,
        current_market_price=100000.0,
    )

    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code in ("INSUFFICIENT_FUNDS", "INSUFFICIENT_BUYING_POWER")
    key = order.canonical_symbol or "MRF"
    assert key not in engine.positions


def test_mtm_vs_liquidation_value(tmp_path: Path):
    """Test that MTM unrealized P&L and net liquidation value (accounting for exit
    costs: 6 bps fee + 2.5 bps slippage) are calculated accurately."""
    from paper_trading.research_adapter import IsolatedPaperResearchSimulator

    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        positions_path=tmp_path / "positions.jsonl",
        outcomes_path=tmp_path / "outcomes.jsonl",
        risk_state_path=tmp_path / "risk.json",
        session_state_path=tmp_path / "session.json",
    )
    engine = IsolatedPaperResearchSimulator(initial_cash=100000.0, ledger=ledger)

    # Buy 10 shares of INFOSYS @ 1500.0
    success, order, reason = engine.simulate_research_order(
        symbol="INFY",
        side=OrderSide.BUY,
        quantity=10.0,
        order_type=OrderType.MARKET,
        current_market_price=1500.0,
    )
    assert success is True
    assert order.status == OrderStatus.FILLED

    key = order.canonical_symbol or "INFY"
    pos = engine.positions[key]
    # Mark up price to 1600.0
    pos.update_price(1600.0)

    # Gross unrealized P&L: (1600 - entry_price) * 10
    expected_gross_pnl = round((1600.0 - pos.entry_price) * pos.quantity, 2)
    assert pos.unrealized_pnl == pytest.approx(expected_gross_pnl, rel=1e-3)

    # Current value = 1600 * 10 = 16,000
    # Estimated exit fee = 16,000 * 0.0006 = 9.60 INR
    # Estimated exit slippage = 16,000 * 0.00025 = 4.00 INR
    assert pos.estimated_exit_fee == pytest.approx(9.60, rel=1e-3)
    assert pos.estimated_exit_slippage == pytest.approx(4.00, rel=1e-3)
    assert pos.estimated_liquidation_pnl == pytest.approx(expected_gross_pnl - 9.60 - 4.00, rel=1e-3)

    # Engine liquidation value must reflect net realizable value
    liq_val = engine.estimated_liquidation_value
    mtm_val = engine.portfolio_value
    assert liq_val < mtm_val
    assert mtm_val - liq_val == pytest.approx(9.60 + 4.00, rel=1e-2)


def test_session_rollover_resets_baseline(tmp_path: Path):
    """A rollover to a new trading date must reset session starting equity and session PnL."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "ledger.jsonl",
        session_state_path=tmp_path / "session.json",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)

    # Set session start time to yesterday
    engine.session_id = "NSE_20200101_SESSION"
    engine.session_start_time = datetime.now(UTC) - timedelta(days=1)
    engine.session_start_equity = 90000.0
    engine.cash = 95000.0

    # Trigger rollover check
    rolled = engine._check_and_rollover_session()
    assert rolled is True

    # Session start equity must now match current equity (95,000)
    assert engine.session_start_equity == 95000.0
    assert engine.is_daily_loss_limit_breached is False


def test_ledger_replay_idempotency(tmp_path: Path):
    """Calling recover_state_from_ledger multiple times produces identical account state."""
    session_path = tmp_path / "paper_session_state.json"
    ledger_path = tmp_path / "paper_ledger.jsonl"
    ledger = PaperOrderLedger(ledger_path=ledger_path, session_state_path=session_path)

    current_session_id = PaperTradingEngine.get_current_trading_session_id()
    session_data = {
        "session_id": current_session_id,
        "session_start_time": datetime.now(UTC).isoformat(),
        "lifetime_starting_capital": 100000.0,
        "lifetime_starting_capital_by_currency": {"INR": 100000.0, "USD": 100000.0},
        "session_start_equity": 98000.0,
        "session_start_equity_by_currency": {"INR": 98000.0, "USD": 100000.0},
        "peak_equity": 102000.0,
        "peak_equity_by_currency": {"INR": 102000.0, "USD": 100000.0},
        "cash": 98500.0,
        "cash_by_currency": {"INR": 98500.0, "USD": 100000.0},
        "lockout_state": "NORMAL",
        "lockout_reason": None,
    }
    session_path.write_text(json.dumps(session_data), encoding="utf-8")

    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    engine.recover_state_from_ledger()
    first_cash = engine.cash
    first_equity = engine.portfolio_value
    first_session_start = engine.session_start_equity

    # Re-run recovery
    engine.recover_state_from_ledger()
    assert engine.cash == first_cash
    assert engine.portfolio_value == first_equity
    assert engine.session_start_equity == first_session_start
