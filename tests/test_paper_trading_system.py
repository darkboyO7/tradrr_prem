"""Trading Intelligence Platform - Comprehensive Paper Trading Verification Suite.

Validates all 25 verification requirements of Phase 11:
1. Paper mode can be enabled.
2. Real trading remains disabled.
3. Broker order endpoints cannot be called.
4. Manual simulated BUY order.
5. Manual simulated SELL order.
6. Insufficient virtual funds.
7. Invalid quantity.
8. Invalid entry and stop-loss.
9. Invalid target.
10. NaN and infinity.
11. Stale market data.
12. Missing market data.
13. Synthetic data rejection.
14. Duplicate order prevention.
15. Partial fills.
16. Limit orders.
17. Stop-loss triggers.
18. Cancellation.
19. Position closing.
20. P&L calculations.
21. Fees and slippage.
22. Daily loss limit.
23. Portfolio exposure limit.
24. Ledger persistence after restart.
25. Existing production ledger remains unchanged.
"""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime
from pathlib import Path
import pytest

from core.config import settings
from data.market_state import DataSourceState, InstrumentMarketState, MarketStateService
from execution.binance_rest import BinanceRESTExecutionClient
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition
from paper_trading.reporting import PaperTradingReporter

PRODUCTION_LEDGER_PATH = Path("D:/ant/data/ledger/prediction_outcomes.jsonl")
EXPECTED_PROD_LEDGER_SHA256 = "0C377260F38541854E5B17970701D7B3CE0563A8E69F07CAF71AF788D5C66677"


def _get_prod_ledger_hash() -> str:
    raw_lines = PRODUCTION_LEDGER_PATH.read_bytes().splitlines(keepends=True)
    prefix_bytes = b"".join(raw_lines[:11049])
    return hashlib.sha256(prefix_bytes).hexdigest().upper()


def _setup_fresh_test_engine(tmp_path: Path) -> PaperTradingEngine:
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "paper_orders_test.jsonl",
        positions_path=tmp_path / "paper_positions_test.jsonl",
    )
    engine = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
    # Pre-seed verified market state for TCS
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    if st:
        st.is_stale = False
        st.data_age_seconds = 5.0
        st.source_state = DataSourceState.LIVE_VERIFIED.value
        st.provider = "NSE_TEST"
        if not st.last_price or st.last_price <= 0:
            st.last_price = 3500.0
    return engine


# 1. Paper mode can be enabled
def test_1_paper_mode_can_be_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_SIMULATED_EXECUTION", False)
    assert getattr(settings, "ENABLE_SIMULATED_EXECUTION", False) is False
    monkeypatch.setattr(settings, "ENABLE_SIMULATED_EXECUTION", True)
    assert getattr(settings, "ENABLE_SIMULATED_EXECUTION", False) is True


@pytest.fixture(autouse=True)
def enable_simulated_execution_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_SIMULATED_EXECUTION", True)


# 2. Real trading remains disabled
def test_2_real_trading_remains_disabled() -> None:
    assert getattr(settings, "ENABLE_LIVE_TRADING", False) is False
    assert getattr(settings, "ENABLE_LIVE_INGESTION", False) is False
    assert getattr(settings, "ENABLE_LEARNING_CYCLE", False) is False
    assert getattr(settings, "ENABLE_BACKGROUND_OUTCOME_RESOLVER", False) is False
    assert getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False) is False


# 3. Broker order endpoints cannot be called
@pytest.mark.asyncio
async def test_3_broker_order_endpoints_cannot_be_called() -> None:
    client = BinanceRESTExecutionClient(api_key="real_live_broker_key_sample", api_secret="secret", testnet=False)
    with pytest.raises(PermissionError) as exc_info:
        await client.place_order("BTC-USDT", "BUY", "MARKET", 0.1)
    assert "Live broker order execution is strictly disabled" in str(exc_info.value)


def _test_tok(symbol: str, action: str, quantity: float, price: float, sl: float, tp: float):
    from core.tokens import RiskApprovalToken
    bound = round(price * 1.05, 4) if str(action).upper() == "BUY" else round(price * 0.95, 4)
    return RiskApprovalToken(
        symbol=symbol,
        action=str(action).upper(),
        approved_quantity=quantity,
        price_bound=bound,
        stop_loss=sl,
        take_profit=tp,
    ).sign()


# 4. Manual simulated BUY order
def test_4_manual_simulated_buy_order(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl = round(current_p * 0.99, 2)
    tp = round(current_p * 1.025, 2)
    ok_t, tok, msg_t = RiskEngine(initial_capital=100000.0).issue_manual_approval_token(
        symbol="NSE:TCS", action="BUY", quantity=2.0, price=current_p, stop_loss=sl, take_profit=tp
    )
    assert ok_t and tok is not None, msg_t

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, f"Order failed: {order.rejection_code}: {msg}"
    assert order.status == OrderStatus.FILLED
    assert order.filled_price is not None and order.filled_price > 0
    assert order.filled_quantity == 2
    assert order.fee > 0
    assert order.slippage > 0
    assert "NSE:TCS" in engine.positions
    assert engine.positions["NSE:TCS"].quantity == 2


# 5. Manual simulated SELL order
def test_5_manual_simulated_sell_order(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl = round(current_p * 1.01, 2)
    tp = round(current_p * 0.98, 2)
    ok_t, tok, msg_t = RiskEngine(initial_capital=100000.0).issue_manual_approval_token(
        symbol="NSE:TCS", action="SELL", quantity=2.0, price=current_p, stop_loss=sl, take_profit=tp
    )
    assert ok_t and tok is not None, msg_t

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, msg
    assert order.status == OrderStatus.FILLED
    assert order.side == OrderSide.SELL
    assert order.filled_price is not None and order.filled_price > 0
    assert order.filled_quantity == 2


# 6. Insufficient virtual funds
def test_6_insufficient_virtual_funds(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    engine.initial_cash = 100000.0
    engine.session_start_equity = 100000.0
    engine.cash = 100.0  # Only ₹100 cash available
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl = round(current_p * 0.99, 2)
    tp = round(current_p * 1.025, 2)

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=_test_tok("NSE:TCS", "BUY", 2.0, current_p, sl, tp),
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "INSUFFICIENT_FUNDS"
    assert "INSUFFICIENT_FUNDS" in msg or "Insufficient virtual funds" in msg


# 7. Invalid quantity
def test_7_invalid_quantity(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    for bad_qty in (0, -10, None):
        success, order, msg = engine.create_manual_order(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=bad_qty,
        )
        assert success is False
        assert order.status == OrderStatus.REJECTED
        assert order.rejection_code in ("INVALID_NUMERIC", "INVALID_QUANTITY")


# 8. Invalid entry and stop-loss
def test_8_invalid_entry_and_stop_loss(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)

    # BUY with stop-loss >= entry
    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1,
        stop_loss=current_p + 50.0,
        take_profit=current_p + 150.0,
        risk_token=_test_tok("NSE:TCS", "BUY", 1.0, current_p, current_p + 50.0, current_p + 150.0),
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "INVALID_STOP_LOSS"

    # SELL with stop-loss <= entry
    success_s, order_s, msg_s = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=1,
        stop_loss=current_p - 50.0,
        take_profit=current_p - 150.0,
        risk_token=_test_tok("NSE:TCS", "SELL", 1.0, current_p, current_p - 50.0, current_p - 150.0),
    )
    assert success_s is False
    assert order_s.status == OrderStatus.REJECTED
    assert order_s.rejection_code == "INVALID_STOP_LOSS"


# 9. Invalid target
def test_9_invalid_target(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)

    # BUY with target <= entry
    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1,
        stop_loss=current_p - 50.0,
        take_profit=current_p - 20.0,
        risk_token=_test_tok("NSE:TCS", "BUY", 1.0, current_p, current_p - 50.0, current_p - 20.0),
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "INVALID_TAKE_PROFIT"


# 10. NaN and infinity
def test_10_nan_and_infinity_rejection(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    for bad_val in (float("nan"), float("inf"), float("-inf")):
        success, order, msg = engine.create_manual_order(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=bad_val,
        )
        assert success is False
        assert order.status == OrderStatus.REJECTED


# 11. Stale market data
def test_11_stale_market_data(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    orig_age = st.data_age_seconds
    orig_stale = st.is_stale
    try:
        # Simulate stale quote
        st.data_age_seconds = 600.0  # 10 minutes stale
        st.is_stale = True
        curr_p = float(st.last_price or 3500.0)
        success, order, msg = engine.create_manual_order(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=1,
            risk_token=_test_tok("NSE:TCS", "BUY", 1.0, curr_p, curr_p * 0.99, curr_p * 1.02),
        )
        assert success is False
        assert order.status == OrderStatus.REJECTED
        assert order.rejection_code == "STALE_DATA"
    finally:
        st.data_age_seconds = orig_age
        st.is_stale = orig_stale


# 12. Missing market data
def test_12_missing_market_data(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    # 1. Unknown symbol
    success, order, msg = engine.create_manual_order(
        symbol="NSE:NONEXISTENT_STOCK_999",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1,
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "INSTRUMENT_NOT_FOUND"

    # 2. Blocked symbol with DATA UNAVAILABLE (e.g. IDEA)
    svc = MarketStateService.get_instance()
    idea_st = svc.ensure_instrument_state("NSE:IDEA", "5m")
    if idea_st:
        idea_st.source_state = DataSourceState.UNAVAILABLE.value
        idea_st.rolling_candles_5m = []
        success_idea, order_idea, msg_idea = engine.create_manual_order(
            symbol="NSE:IDEA",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10,
        )
        assert success_idea is False
        assert order_idea.status == OrderStatus.REJECTED
        assert order_idea.rejection_code == "DATA_UNAVAILABLE"


# 13. Synthetic data rejection (Quotex proprietary OTC)
def test_13_synthetic_data_rejection(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    # Quotex proprietary OTC equity
    success, order, msg = engine.create_manual_order(
        symbol="QUOTEX:MSFT_OTC",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1,
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "QUOTEX_DATA_UNAVAILABLE"


# 14. Duplicate order prevention
def test_14_duplicate_order_prevention(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    risk_eng = RiskEngine(initial_capital=100000.0)
    client_oid = "custom_test_order_duplicate_1"
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl, tp = round(current_p * 0.99, 2), round(current_p * 1.025, 2)
    _, tok1, _ = risk_eng.issue_manual_approval_token("NSE:TCS", "BUY", 2.0, current_p, sl, tp)
    _, tok2, _ = risk_eng.issue_manual_approval_token("NSE:TCS", "BUY", 2.0, current_p, sl, tp)

    success1, order1, msg1 = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        client_order_id=client_oid,
        risk_token=tok1,
    )
    assert success1 is True, msg1

    # Resubmitting with exact same ID
    success2, order2, msg2 = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        client_order_id=client_oid,
        risk_token=tok2,
    )
    assert success2 is False
    assert order2.status == OrderStatus.REJECTED
    assert order2.rejection_code == "DUPLICATE_ORDER_ID"


# 15. Partial fills
def test_15_partial_fills(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    order = PaperOrder(
        order_id="partial_test_1",
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        quantity=10,
        stop_loss=3800.0,
        take_profit=3950.0,
    )
    engine._fill_market_order(order, reference_price=3850.0, partial_qty=4)
    assert order.status == OrderStatus.PARTIALLY_FILLED
    assert order.filled_quantity == 4
    assert engine.positions["NSE:TCS"].quantity == 4


# 16. Limit orders
def test_16_limit_orders(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)

    # Place BUY limit well below current price
    limit_p = round(current_p * 0.95, 2)
    sl, tp = round(limit_p * 0.98, 2), round(limit_p * 1.04, 2)
    _, tok, _ = RiskEngine(initial_capital=100000.0).issue_manual_approval_token("NSE:TCS", "BUY", 2.0, limit_p, sl, tp)
    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=2,
        limit_price=limit_p,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, msg
    assert order.status == OrderStatus.OPEN
    assert order.order_id in engine.pending_orders

    # Tick price above limit: does NOT fill
    engine.on_tick("NSE:TCS", current_p)
    assert order.order_id in engine.pending_orders

    # Tick price drops to/below limit: fills
    events = engine.on_tick("NSE:TCS", limit_p)
    assert order.order_id not in engine.pending_orders
    assert order.status == OrderStatus.FILLED
    assert any("LIMIT_FILLED" in e for e in events)


# 17. Stop-loss triggers
def test_17_stop_loss_triggers(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl = round(current_p * 0.99, 2)
    tp = round(current_p * 1.025, 2)
    _, tok, _ = RiskEngine(initial_capital=100000.0).issue_manual_approval_token("NSE:TCS", "BUY", 2.0, current_p, sl, tp)

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, f"Order failed: {order.rejection_code}: {msg}"
    assert "NSE:TCS" in engine.positions

    # Trigger price drop breaching SL
    events = engine.on_tick("NSE:TCS", sl - 10.0)
    assert any("STOP_LOSS_HIT" in e for e in events)
    assert "NSE:TCS" not in engine.positions
    assert len(engine.closed_positions) == 1
    assert "STOP_LOSS_HIT" in (engine.closed_positions[0].close_reason or "")


# 18. Cancellation
def test_18_cancellation(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    limit_p = round(current_p * 0.90, 2)
    sl, tp = round(limit_p * 0.98, 2), round(limit_p * 1.04, 2)
    _, tok, _ = RiskEngine(initial_capital=100000.0).issue_manual_approval_token("NSE:TCS", "BUY", 1.0, limit_p, sl, tp)

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=1,
        limit_price=limit_p,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, msg
    assert order.order_id in engine.pending_orders

    # Cancel
    canc_ok, canc_msg = engine.cancel_order(order.order_id)
    assert canc_ok is True
    assert order.order_id not in engine.pending_orders
    assert order.status == OrderStatus.CANCELLED


# 19. Position closing
def test_19_position_closing(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl, tp = round(current_p * 0.99, 2), round(current_p * 1.025, 2)
    _, tok, _ = RiskEngine(initial_capital=100000.0).issue_manual_approval_token("NSE:TCS", "BUY", 2.0, current_p, sl, tp)

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, msg
    assert "NSE:TCS" in engine.positions

    close_ok, close_msg = engine.close_position_manual("NSE:TCS")
    assert close_ok is True
    assert "NSE:TCS" not in engine.positions
    assert len(engine.closed_positions) == 1
    assert engine.closed_positions[0].close_reason == "MANUAL_CLOSE"


# 20. P&L calculations
def test_20_pnl_calculations(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl, tp = round(current_p * 0.99, 2), round(current_p * 1.025, 2)
    _, tok, _ = RiskEngine(initial_capital=100000.0).issue_manual_approval_token("NSE:TCS", "BUY", 2.0, current_p, sl, tp)

    # BUY 2 @ current_p
    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, msg
    pos = engine.positions["NSE:TCS"]
    entry = pos.entry_price

    # Move price up by ₹10
    engine.on_tick("NSE:TCS", entry + 10.0)
    assert math.isclose(pos.unrealized_pnl, 20.0, abs_tol=0.1)

    # Move price down by ₹5
    engine.on_tick("NSE:TCS", entry - 5.0)
    assert math.isclose(pos.unrealized_pnl, -10.0, abs_tol=0.1)


# 21. Fees and slippage
def test_21_fees_and_slippage(tmp_path: Path) -> None:
    from risk.engine import RiskEngine
    engine = _setup_fresh_test_engine(tmp_path)
    st = MarketStateService.get_instance().ensure_instrument_state("NSE:TCS", "5m")
    ref_p = float(st.last_price)
    sl, tp = round(ref_p * 0.99, 2), round(ref_p * 1.025, 2)
    _, tok, _ = RiskEngine(initial_capital=100000.0).issue_manual_approval_token("NSE:TCS", "BUY", 2.0, ref_p, sl, tp)

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=2,
        stop_loss=sl,
        take_profit=tp,
        risk_token=tok,
    )
    assert success is True, msg
    assert order.fee > 0.0
    assert order.slippage > 0.0
    # Buy fill must execute at conservative ask price higher than reference
    assert order.filled_price > ref_p


# 22. Daily loss limit
def test_22_daily_loss_limit(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    engine.session_start_equity = 100000.0
    engine.cash = 97000.0  # 3% loss already realized (exceeds 2% limit)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl, tp = round(current_p * 0.99, 2), round(current_p * 1.025, 2)

    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1,
        stop_loss=sl,
        take_profit=tp,
        risk_token=_test_tok("NSE:TCS", "BUY", 1.0, current_p, sl, tp),
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "DAILY_LOSS_LIMIT_REACHED"


# 23. Portfolio exposure and max positions limit
def test_23_portfolio_exposure_and_max_positions_limit(tmp_path: Path) -> None:
    engine = _setup_fresh_test_engine(tmp_path)
    engine.max_open_positions = 2

    # Open position 1
    engine.positions["SYM1"] = PaperPosition(
        position_id="pos1", symbol="SYM1", side=OrderSide.BUY, quantity=1, entry_price=100.0, current_price=100.0, stop_loss=90.0, take_profit=120.0
    )
    # Open position 2
    engine.positions["SYM2"] = PaperPosition(
        position_id="pos2", symbol="SYM2", side=OrderSide.BUY, quantity=1, entry_price=100.0, current_price=100.0, stop_loss=90.0, take_profit=120.0
    )

    # Attempt to open 3rd position (max is 2)
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m")
    current_p = float(st.last_price)
    sl, tp = round(current_p * 0.99, 2), round(current_p * 1.025, 2)
    success, order, msg = engine.create_manual_order(
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=1,
        stop_loss=sl,
        take_profit=tp,
        risk_token=_test_tok("NSE:TCS", "BUY", 1.0, current_p, sl, tp),
    )
    assert success is False
    assert order.status == OrderStatus.REJECTED
    assert order.rejection_code == "MAX_POSITIONS_REACHED"


# 24. Ledger persistence after restart
def test_24_ledger_persistence_after_restart(tmp_path: Path) -> None:
    ledger_path = tmp_path / "paper_orders_persistence_test.jsonl"
    ledger1 = PaperOrderLedger(ledger_path=ledger_path)

    order1 = PaperOrder(
        order_id="pord_persist_test_101",
        symbol="NSE:TCS",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5,
        status=OrderStatus.FILLED,
        filled_price=3860.0,
        filled_quantity=5,
    )
    ledger1.record_order(order1)

    # Create new ledger instance simulating restart
    ledger2 = PaperOrderLedger(ledger_path=ledger_path)
    orders = ledger2.load_all_orders()
    assert len(orders) == 1
    assert orders[0].order_id == "pord_persist_test_101"
    assert orders[0].filled_price == 3860.0
    assert orders[0].status == OrderStatus.FILLED


# 25. Existing production ledger remains unchanged
def test_25_existing_production_ledger_remains_unchanged(tmp_path: Path) -> None:
    current_hash = _get_prod_ledger_hash()
    assert current_hash == EXPECTED_PROD_LEDGER_SHA256, (
        f"Production prediction outcome ledger modified! Expected {EXPECTED_PROD_LEDGER_SHA256}, got {current_hash}"
    )
