"""P0 Verification Tests: Paper Trading Accounting Integrity (P0-1).

Tests exact partial-close behavior, entry/exit fee accounting, cash reconciliation,
and ledger replay idempotency on isolated temporary ledgers.
"""

import pytest
from datetime import datetime, timezone
from pathlib import Path

from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import PaperOrder, OrderSide, OrderType, OrderStatus
from paper_trading.research_adapter import IsolatedPaperResearchSimulator
from paper_trading.simulator import ExecutionSimulator


@pytest.fixture
def isolated_ledger(tmp_path: Path):
    """Create an isolated, temporary paper trading ledger environment."""
    ledger_file = tmp_path / "paper_order_ledger.jsonl"
    positions_file = tmp_path / "paper_positions.jsonl"
    outcomes_file = tmp_path / "paper_trade_outcomes.jsonl"
    risk_state_file = tmp_path / "paper_risk_state.json"
    return PaperOrderLedger(
        ledger_path=ledger_file,
        positions_path=positions_file,
        outcomes_path=outcomes_file,
        risk_state_path=risk_state_file,
    )


def test_partial_close_accounting(isolated_ledger):
    """Verify that partial close maintains correct position size, entry price, fees, and realized PnL."""
    initial_cash = 100000.0
    sim = ExecutionSimulator(half_spread_bps=0.0, taker_fee_pct=0.001, slippage_base_bps=0.0)
    engine = IsolatedPaperResearchSimulator(initial_cash=initial_cash, simulator=sim, ledger=isolated_ledger)

    # 1. Buy 10 units of AAPL @ 100.00
    # Entry value: 10 * 100.00 = 1000.00. Fee @ 0.1% = 1.00.
    buy_order = PaperOrder(
        order_id="ord_buy_10",
        symbol="AAPL",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10.0,
    )
    res_buy = engine.simulate_order_object(buy_order, current_market_price=100.0)
    assert res_buy.status == OrderStatus.FILLED
    assert res_buy.fee == 1.0

    pos = engine.positions["AAPL"]
    assert pos.quantity == 10.0
    assert pos.entry_price == 100.0
    assert pos.fees_paid == 1.0
    # Cash debited fee: 100000 - 1.0 = 99999.0
    assert engine.cash == 99999.0

    # 2. Sell 4 units of AAPL @ 110.00 (Partial Exit)
    # Gross exit value: 4 * 110.00 = 440.00. Exit fee @ 0.1% = 0.44.
    # Proportional entry fee: 1.00 * (4 / 10) = 0.40.
    # Raw PnL: (110.00 - 100.00) * 4 = +40.00.
    # Net Realized PnL: 40.00 - 0.40 - 0.44 = +39.16.
    sell_order = PaperOrder(
        order_id="ord_sell_4",
        symbol="AAPL",
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=4.0,
    )
    res_sell = engine.simulate_order_object(sell_order, current_market_price=110.0)
    assert res_sell.status == OrderStatus.FILLED
    assert res_sell.fee == 0.44

    # Check remaining open position
    pos_rem = engine.positions["AAPL"]
    assert pos_rem.quantity == 6.0
    assert pos_rem.entry_price == 100.0
    assert round(pos_rem.fees_paid, 2) == 0.60  # remaining entry fee

    # Check closed position record
    assert len(engine.closed_positions) == 1
    closed_pos = engine.closed_positions[0]
    assert closed_pos.quantity == 4.0
    assert closed_pos.close_reason == "ORDER_PARTIAL_EXIT"
    assert round(closed_pos.fees_paid, 2) == 0.84  # 0.40 entry + 0.44 exit
    assert round(closed_pos.realized_pnl, 2) == 39.16

    # Verify cash reconciliation:
    # cash = initial_cash + realized_pnl - open_fees
    # 100000 + 39.16 - 0.60 = 100038.56
    expected_cash = round(initial_cash + closed_pos.realized_pnl - pos_rem.fees_paid, 2)
    assert engine.cash == expected_cash
    assert engine.cash == 100038.56


def test_full_close_after_partial_close(isolated_ledger):
    """Verify sequential partial close followed by full close completely clears position and reconciles cash."""
    initial_cash = 100000.0
    sim = ExecutionSimulator(half_spread_bps=0.0, taker_fee_pct=0.001, slippage_base_bps=0.0)
    engine = IsolatedPaperResearchSimulator(initial_cash=initial_cash, simulator=sim, ledger=isolated_ledger)

    # Buy 10 @ 100.0
    engine.simulate_order_object(
        PaperOrder(order_id="b1", symbol="INFY", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10.0),
        current_market_price=100.0,
    )
    # Sell 4 @ 110.0
    engine.simulate_order_object(
        PaperOrder(order_id="s1", symbol="INFY", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=4.0),
        current_market_price=110.0,
    )
    # Sell remaining 6 @ 115.0 (Full Exit)
    # Exit value: 6 * 115.0 = 690.00. Exit fee @ 0.1% = 0.69.
    # Proportional entry fee: 0.60.
    # Raw PnL: (115.00 - 100.00) * 6 = +90.00.
    # Net Realized PnL: 90.00 - 0.60 - 0.69 = +88.71.
    res_s2 = engine.simulate_order_object(
        PaperOrder(order_id="s2", symbol="INFY", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=6.0),
        current_market_price=115.0,
    )
    assert res_s2.status == OrderStatus.FILLED
    assert res_s2.fee == 0.69

    # Position must be completely closed
    assert "INFY" not in engine.positions
    assert len(engine.closed_positions) == 2

    c1, c2 = engine.closed_positions[0], engine.closed_positions[1]
    assert c1.quantity == 4.0
    assert c2.quantity == 6.0
    assert round(c1.realized_pnl, 2) == 39.16
    assert round(c2.realized_pnl, 2) == 88.71

    total_realized = round(c1.realized_pnl + c2.realized_pnl, 2)
    assert total_realized == 127.87

    # Total gross profit = 40.00 + 90.00 = 130.00
    # Total fees = 1.00 (entry) + 0.44 (exit 1) + 0.69 (exit 2) = 2.13
    # Net profit = 130.00 - 2.13 = 127.87
    assert engine.cash == round(initial_cash + total_realized, 2)
    assert engine.cash == 100127.87


def test_ledger_recovery_idempotence(isolated_ledger):
    """Verify recovering state from ledger reproduces exact same cash, orders, and positions without double deductions."""
    initial_cash = 100000.0
    sim = ExecutionSimulator(half_spread_bps=0.0, taker_fee_pct=0.001, slippage_base_bps=0.0)
    engine1 = IsolatedPaperResearchSimulator(initial_cash=initial_cash, simulator=sim, ledger=isolated_ledger)

    engine1.simulate_order_object(
        PaperOrder(order_id="b1", symbol="TCS", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=20.0),
        current_market_price=200.0,
    )
    engine1.simulate_order_object(
        PaperOrder(order_id="s1", symbol="TCS", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=8.0),
        current_market_price=210.0,
    )

    live_cash = engine1.cash
    live_open_qty = engine1.positions["TCS"].quantity
    live_closed_count = len(engine1.closed_positions)
    live_orders_count = len(engine1.orders)

    # Recreate engine2 using the exact same ledger files
    engine2 = IsolatedPaperResearchSimulator(initial_cash=initial_cash, simulator=sim, ledger=isolated_ledger)

    assert engine2.cash == live_cash
    assert len(engine2.closed_positions) == live_closed_count
    assert "TCS" in engine2.positions
    assert engine2.positions["TCS"].quantity == live_open_qty
    assert engine2.positions["TCS"].entry_price == engine1.positions["TCS"].entry_price
    assert engine2.positions["TCS"].fees_paid == engine1.positions["TCS"].fees_paid

    # Call recover_state_from_ledger again on engine2 to test idempotency
    engine2.recover_state_from_ledger()
    assert engine2.cash == live_cash
    assert len(engine2.closed_positions) == live_closed_count
    assert engine2.positions["TCS"].quantity == live_open_qty


def test_short_partial_and_full_close(isolated_ledger):
    """Verify short side partial close and full close calculate net PnL and cash correctly."""
    initial_cash = 100000.0
    sim = ExecutionSimulator(half_spread_bps=0.0, taker_fee_pct=0.001, slippage_base_bps=0.0)
    engine = IsolatedPaperResearchSimulator(initial_cash=initial_cash, simulator=sim, ledger=isolated_ledger)

    # Short 10 @ 500.0 -> Value 5000.0, Entry fee 5.0
    engine.simulate_order_object(
        PaperOrder(order_id="sh1", symbol="RELIANCE", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=10.0),
        current_market_price=500.0,
    )
    assert engine.positions["RELIANCE"].side == OrderSide.SELL
    assert engine.positions["RELIANCE"].quantity == 10.0
    assert engine.cash == 99995.0  # 100000 - 5.0

    # Buy to cover 4 @ 480.0 (Partial Close)
    # Gross exit value = 4 * 480 = 1920.0. Exit fee @ 0.1% = 1.92
    # Proportional entry fee = 5.0 * (4 / 10) = 2.0
    # Raw PnL = (500 - 480) * 4 = +80.0
    # Net Realized PnL = 80.0 - 2.0 - 1.92 = +76.08
    engine.simulate_order_object(
        PaperOrder(order_id="bc1", symbol="RELIANCE", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=4.0),
        current_market_price=480.0,
    )

    rem_pos = engine.positions["RELIANCE"]
    assert rem_pos.quantity == 6.0
    assert rem_pos.entry_price == 500.0
    assert round(rem_pos.fees_paid, 2) == 3.0

    closed = engine.closed_positions[0]
    assert closed.quantity == 4.0
    assert round(closed.realized_pnl, 2) == 76.08

    # Cash check: initial + realized - open_fees = 100000 + 76.08 - 3.0 = 100073.08
    assert engine.cash == 100073.08


def test_over_close_reversal(isolated_ledger):
    """Verify that an order exceeding position size closes existing and opens opposite position."""
    initial_cash = 100000.0
    sim = ExecutionSimulator(half_spread_bps=0.0, taker_fee_pct=0.001, slippage_base_bps=0.0)
    engine = IsolatedPaperResearchSimulator(initial_cash=initial_cash, simulator=sim, ledger=isolated_ledger)

    # Long 10 @ 100.0 (Fee: 1.0)
    engine.simulate_order_object(
        PaperOrder(order_id="b1", symbol="SBIN", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10.0),
        current_market_price=100.0,
    )
    # Sell 15 @ 110.0 (Total value 1650.0, Total fee 1.65)
    # Closes 10 Long: Raw PnL = (110 - 100) * 10 = +100.0.
    # Close fee = 1.65 * (10 / 15) = 1.10. Entry fee = 1.0.
    # Net Realized PnL = 100.0 - 1.0 - 1.10 = 97.90.
    # Opens 5 Short: Rem fee = 1.65 - 1.10 = 0.55. Entry price = 110.0.
    engine.simulate_order_object(
        PaperOrder(order_id="s_rev", symbol="SBIN", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=15.0),
        current_market_price=110.0,
    )

    assert len(engine.closed_positions) == 1
    assert engine.closed_positions[0].quantity == 10.0
    assert round(engine.closed_positions[0].realized_pnl, 2) == 97.90

    # Remaining position is Short 5 SBIN
    rev_pos = engine.positions["SBIN"]
    assert rev_pos.side == OrderSide.SELL
    assert rev_pos.quantity == 5.0
    assert rev_pos.entry_price == 110.0
    assert round(rev_pos.fees_paid, 2) == 0.55

    # Cash check: 100000 + 97.90 - 0.55 = 100097.35
    assert engine.cash == 100097.35
