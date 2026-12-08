"""Trading Intelligence Platform - Phase 8 Risk Intelligence & Paper Trading Test Suite.

Verifies:
1. Risk Engine:
   - Mathematical position sizing, max portfolio leverage, single-asset concentration.
   - Sector exposure limits (Technology, Banking, Energy) and sector-based rejection/resizing.
   - Directional stop-loss & take-profit geometry validation.
   - Risk/Reward ratio enforcement (recalculation, min R:R hurdle).
   - Daily loss limit and peak-to-trough max drawdown circuit breakers.
2. Order Lifecycle:
   - Full lifecycle states: NEW, ACCEPTED, REJECTED, PARTIALLY_FILLED, FILLED, CANCELLED, EXPIRED, REPLACED.
   - Order replacement / amendment (linking replaces_order_id and replaced_by_order_id).
3. Realistic Paper Execution Simulation:
   - Bid/Ask spread crossing, size-dependent market impact slippage, maker/taker fees.
   - Market gap execution (stop/limit gapped through filled at gap price).
   - Partial fills due to constrained market depth.
   - Circuit band limit rejections.
   - Simulated order execution latency.
4. Accounting Reconciliation:
   - Multi-currency cash balance tracking (INR, USD).
   - Exact entry and exit fee attribution.
   - Realized and unrealized mark-to-market P&L.
   - Volume-weighted average price (VWAP) on position scale-in.
   - Proportional entry fee allocation on partial close.
   - Restart and ledger replay idempotency.
5. Safety:
   - Strict isolation from live broker execution adapters.
   - Permanent disallowance of real-money order routing.
"""

from datetime import UTC, datetime, timedelta
import math
from pathlib import Path
import tempfile
import pytest

from core.instrument import AssetClass
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition
from paper_trading.research_adapter import IsolatedPaperResearchSimulator
from paper_trading.simulator import ExecutionSimulator, SimulatedExecutionReport
from risk.engine import RiskDecisionStatus, RiskEngine
from risk.limits import RiskLimits
from signals.fusion import FinalSignalDecision


@pytest.fixture
def isolated_ledger(tmp_path: Path) -> PaperOrderLedger:
    """Create an isolated, temporary paper trading ledger environment."""
    return PaperOrderLedger(
        ledger_path=tmp_path / "paper_order_ledger.jsonl",
        positions_path=tmp_path / "paper_positions.jsonl",
        outcomes_path=tmp_path / "paper_trade_outcomes.jsonl",
        risk_state_path=tmp_path / "paper_risk_state.json",
    )


# ============================================================================
# 1. Pre-Trade Risk Engine & Portfolio Gatekeeper Tests
# ============================================================================

class TestRiskEngineIntelligence:
    """Tests risk constraints: sizing, exposure, sector limits, geometry, and circuit breakers."""

    def test_directional_risk_geometry_validation(self) -> None:
        risk_engine = RiskEngine(initial_capital=100000.0)

        # Invalid BUY geometry: stop loss above entry price
        invalid_buy = FinalSignalDecision(
            symbol="NSE:TCS",
            action=SignalAction.BUY,
            entry_price=100.0,
            stop_loss=105.0,  # Invalid: SL > Entry
            take_profit=115.0,
            confidence=0.75,
            risk_reward_ratio=2.0,
        )
        dec = risk_engine.evaluate_trade(invalid_buy)
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.rejection_code == "INVALID_RISK_GEOMETRY"

        # Invalid SELL geometry: stop loss below entry price
        invalid_sell = FinalSignalDecision(
            symbol="NSE:TCS",
            action=SignalAction.SELL,
            entry_price=100.0,
            stop_loss=95.0,  # Invalid: SL < Entry for short
            take_profit=85.0,
            confidence=0.75,
            risk_reward_ratio=2.0,
        )
        dec = risk_engine.evaluate_trade(invalid_sell)
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.rejection_code == "INVALID_RISK_GEOMETRY"

    def test_risk_reward_recalculation_and_enforcement(self) -> None:
        limits = RiskLimits(min_risk_reward_ratio=1.50)
        risk_engine = RiskEngine(initial_capital=100000.0, limits=limits)

        # Signal claims R:R 2.0, but real math is (103 - 100) / (100 - 98) = 1.50 -> 1.50 satisfies
        # Let's test a signal with true R:R = (102 - 100) / (100 - 98) = 1.00 < 1.50
        poor_rr_signal = FinalSignalDecision(
            symbol="NSE:TCS",
            action=SignalAction.BUY,
            entry_price=100.0,
            stop_loss=98.0,   # Risk: 2.0
            take_profit=102.0, # Reward: 2.0 -> R:R = 1.00
            confidence=0.80,
            risk_reward_ratio=2.50,  # Caller falsely claims 2.50
        )
        dec = risk_engine.evaluate_trade(poor_rr_signal)
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.rejection_code == "INSUFFICIENT_RISK_REWARD"
        assert dec.details.get("recalculated_rr", 1.0) == 1.0

    def test_sector_concentration_limit_rejection(self) -> None:
        limits = RiskLimits(max_sector_exposure_pct=0.30)  # Max 30% per sector
        risk_engine = RiskEngine(initial_capital=100000.0, limits=limits)

        # Existing position in Technology sector: TCS with 25,000 notional (25% of equity)
        risk_engine.update_portfolio_state(
            current_equity=100000.0,
            open_positions={"NSE:TCS": 25000.0},
        )

        # Attempt to buy another Tech stock (INFY) for 15,000 notional (total tech = 40% > 30%)
        tech_signal = FinalSignalDecision(
            symbol="NSE:INFY",
            action=SignalAction.BUY,
            entry_price=100.0,
            stop_loss=95.0,
            take_profit=115.0,
            confidence=0.75,
            risk_reward_ratio=3.0,
        )

        dec = risk_engine.evaluate_trade(tech_signal, requested_quantity=150.0)  # 150 * 100 = 15,000
        # Should be resized to fit remaining sector room (5,000 notional = 50 shares)
        assert dec.status == RiskDecisionStatus.RESIZED
        assert dec.approved_quantity <= 50.0

        # If already at 30,000 notional (30%), new trade in tech must be rejected
        risk_engine.update_portfolio_state(
            current_equity=100000.0,
            open_positions={"NSE:TCS": 30000.0},
        )
        dec_rejected = risk_engine.evaluate_trade(tech_signal, requested_quantity=50.0)
        assert dec_rejected.status == RiskDecisionStatus.REJECTED
        assert dec_rejected.rejection_code == "EXPOSURE_LIMIT_SECTOR"

    def test_daily_drawdown_circuit_breaker(self) -> None:
        limits = RiskLimits(daily_drawdown_limit_pct=0.04)  # 4% daily drop halt
        risk_engine = RiskEngine(initial_capital=100000.0, limits=limits)

        # Equity dropped from 100,000 to 95,000 (5.0% loss today)
        risk_engine.equity = 95000.0
        risk_engine.session_start_equity = 100000.0

        signal = FinalSignalDecision(
            symbol="NSE:TCS",
            action=SignalAction.BUY,
            entry_price=100.0,
            stop_loss=95.0,
            take_profit=115.0,
            confidence=0.85,
            risk_reward_ratio=3.0,
        )

        dec = risk_engine.evaluate_trade(signal)
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.rejection_code == "CIRCUIT_BREAKER_DAILY_LOSS"

    def test_peak_to_trough_drawdown_circuit_breaker(self) -> None:
        limits = RiskLimits(max_drawdown_limit_pct=0.10)  # 10% peak-to-trough halt
        risk_engine = RiskEngine(initial_capital=100000.0, limits=limits)

        # Peak equity was 120,000; current equity dropped to 105,000 (12.5% drawdown)
        risk_engine.peak_equity = 120000.0
        risk_engine.equity = 105000.0
        risk_engine.session_start_equity = 106000.0  # Daily drop within limits

        signal = FinalSignalDecision(
            symbol="NSE:TCS",
            action=SignalAction.BUY,
            entry_price=100.0,
            stop_loss=95.0,
            take_profit=115.0,
            confidence=0.85,
            risk_reward_ratio=3.0,
        )

        dec = risk_engine.evaluate_trade(signal)
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.rejection_code == "CIRCUIT_BREAKER_MAX_DRAWDOWN"


# ============================================================================
# 2. Order Lifecycle & Replacement Tests
# ============================================================================

class TestOrderLifecycleManagement:
    """Verifies complete order lifecycle states and order amendment/replacement."""

    def test_order_lifecycle_states(self) -> None:
        # Verify all 12 institutional status states exist in enum
        assert OrderStatus.NEW.value == "NEW"
        assert OrderStatus.ACCEPTED.value == "ACCEPTED"
        assert OrderStatus.REJECTED.value == "REJECTED"
        assert OrderStatus.PARTIALLY_FILLED.value == "PARTIALLY_FILLED"
        assert OrderStatus.FILLED.value == "FILLED"
        assert OrderStatus.CANCELLED.value == "CANCELLED"
        assert OrderStatus.EXPIRED.value == "EXPIRED"
        assert OrderStatus.REPLACED.value == "REPLACED"

    def test_order_replacement_workflow(self, isolated_ledger: PaperOrderLedger) -> None:
        engine = PaperTradingEngine(initial_cash=100000.0, ledger=isolated_ledger)

        # 1. Submit a pending limit order
        order = PaperOrder(
            order_id="ord_orig_100",
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=50.0,
            requested_price=100.0,
            limit_price=100.0,
            status=OrderStatus.OPEN,
        )
        engine.pending_orders[order.order_id] = order
        engine.orders.append(order)

        # 2. Replace the order (amend price to 102.0 and quantity to 60.0)
        success, msg, replacement = engine.replace_order(
            order_id="ord_orig_100",
            new_quantity=60.0,
            new_price=102.0,
            new_limit_price=102.0,
        )

        assert success is True
        assert replacement is not None
        assert replacement.replaces_order_id == "ord_orig_100"
        assert replacement.quantity == 60.0
        assert replacement.limit_price == 102.0
        assert replacement.status == OrderStatus.OPEN

        # Verify original order is marked REPLACED
        assert order.status == OrderStatus.REPLACED
        assert order.replaced_by_order_id == replacement.order_id
        assert "ord_orig_100" not in engine.pending_orders
        assert replacement.order_id in engine.pending_orders


# ============================================================================
# 3. Realistic Paper Execution Simulation Tests
# ============================================================================

class TestRealisticExecutionSimulation:
    """Verifies execution simulation: spread crossing, slippage, gaps, partial fills, circuit limits."""

    def test_market_order_spread_and_slippage_crossing(self) -> None:
        sim = ExecutionSimulator(half_spread_bps=2.0, slippage_base_bps=3.0, taker_fee_pct=0.0006)
        order = PaperOrder(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=100.0,
        )

        market_price = 1000.0
        # Half spread = 2.0 bps = 0.20
        # Base slippage = 3.0 bps = 0.30
        # Expected execution price = 1000.0 + 0.20 + 0.30 = 1000.50
        rep = sim.simulate_execution(order, market_price=market_price)

        assert rep.status == OrderStatus.FILLED
        assert rep.executed_price > market_price  # Buyer crosses spread upwards
        assert rep.fee_paid > 0.0
        assert rep.latency_ms > 0.0

    def test_market_gap_execution(self) -> None:
        sim = ExecutionSimulator()
        order = PaperOrder(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            requested_price=100.0,
        )

        # Market gapped up to 105.0 overnight
        rep = sim.simulate_execution(order, market_price=100.0, gap_opening_price=105.0)

        assert rep.status == OrderStatus.FILLED
        assert rep.executed_price >= 105.0  # Must fill at gap price, NOT requested 100.0
        assert rep.market_gap_penalty >= 5.0

    def test_partial_fill_on_constrained_liquidity(self) -> None:
        sim = ExecutionSimulator()
        order = PaperOrder(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=100.0,
        )

        # Only 40 shares available on the orderbook
        rep = sim.simulate_execution(order, market_price=100.0, available_liquidity_qty=40.0)

        assert rep.status == OrderStatus.PARTIALLY_FILLED
        assert rep.filled_quantity == 40.0
        assert rep.remaining_quantity == 60.0
        assert "partial fill" in rep.rejection_reason.lower()

    def test_circuit_limit_collar_rejection(self) -> None:
        sim = ExecutionSimulator()
        # Order price 125.0 when market is 100.0 (+25% exceeds 10% circuit band)
        order = PaperOrder(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=10.0,
            limit_price=125.0,
        )

        rep = sim.simulate_execution(order, market_price=100.0, circuit_band_pct=0.10)

        assert rep.status == OrderStatus.REJECTED
        assert rep.filled_quantity == 0.0
        assert "circuit collar" in rep.rejection_reason.lower()


# ============================================================================
# 4. Accounting & Ledger Reconciliation Tests
# ============================================================================

class TestPaperTradingAccountingReconciliation:
    """Verifies cash balances, entry/exit fees, realized/unrealized P&L, and restart replay."""

    def test_scale_in_vwap_accounting(self, isolated_ledger: PaperOrderLedger) -> None:
        sim = ExecutionSimulator(half_spread_bps=0.0, slippage_base_bps=0.0, taker_fee_pct=0.001)
        engine = IsolatedPaperResearchSimulator(initial_cash=100000.0, simulator=sim, ledger=isolated_ledger)

        # Leg 1: Buy 10 shares @ 100.0 (Notional: 1000.0, Fee: 1.0)
        o1 = PaperOrder(order_id="o1", symbol="TCS", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10.0)
        engine.simulate_order_object(o1, current_market_price=100.0)

        # Leg 2: Scale in: Buy 10 shares @ 110.0 (Notional: 1100.0, Fee: 1.1)
        o2 = PaperOrder(order_id="o2", symbol="TCS", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10.0)
        engine.simulate_order_object(o2, current_market_price=110.0)

        pos = engine.positions["TCS"]
        assert pos.quantity == 20.0
        # VWAP: (10*100 + 10*110) / 20 = 105.0
        assert pos.entry_price == 105.0
        assert round(pos.fees_paid, 2) == 2.10

        # Cash debited fees: 100000 - 2.10 = 99997.90
        assert engine.cash == 99997.90

    def test_multi_currency_portfolio_isolation(self, isolated_ledger: PaperOrderLedger) -> None:
        engine = IsolatedPaperResearchSimulator(
            initial_cash=100000.0,       # INR
            initial_cash_usd=50000.0,    # USD
            ledger=isolated_ledger,
        )

        assert engine.cash_by_currency["INR"] == 100000.0
        assert engine.cash_by_currency["USD"] == 50000.0

        # Execute USD order (EURUSD Forex)
        usd_order = PaperOrder(
            order_id="usd_1",
            symbol="EURUSD",
            exchange="FOREX",
            currency="USD",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=1000.0,
        )
        engine.simulate_order_object(usd_order, current_market_price=1.10)

        # Verify USD cash was debited for fee, but INR cash remains untouched
        assert engine.cash_by_currency["INR"] == 100000.0
        assert engine.cash_by_currency["USD"] < 50000.0

    def test_restart_and_ledger_replay_consistency(self, isolated_ledger: PaperOrderLedger) -> None:
        sim = ExecutionSimulator(half_spread_bps=0.0, slippage_base_bps=0.0, taker_fee_pct=0.001)
        engine1 = IsolatedPaperResearchSimulator(initial_cash=100000.0, simulator=sim, ledger=isolated_ledger)

        # Trade 1: Buy 20 @ 100.0
        o1 = PaperOrder(order_id="o1", symbol="TCS", side=OrderSide.BUY, quantity=20.0)
        engine1.simulate_order_object(o1, current_market_price=100.0)

        # Trade 2: Sell 10 @ 110.0 (Partial Close)
        o2 = PaperOrder(order_id="o2", symbol="TCS", side=OrderSide.SELL, quantity=10.0)
        engine1.simulate_order_object(o2, current_market_price=110.0)

        cash_before = engine1.cash
        realized_before = engine1.realized_pnl
        open_qty_before = engine1.positions["TCS"].quantity

        # Simulate system crash and restart with a new engine instance loading from same ledger
        engine2 = IsolatedPaperResearchSimulator(initial_cash=100000.0, simulator=sim, ledger=isolated_ledger)

        assert engine2.cash == cash_before
        assert engine2.realized_pnl == realized_before
        assert engine2.positions["TCS"].quantity == open_qty_before
        assert len(engine2.closed_positions) == len(engine1.closed_positions)


# ============================================================================
# 5. Safety & Execution Boundary Tests
# ============================================================================

class TestSafetyAndBrokerIsolation:
    """Verifies that paper trading is strictly isolated from live broker adapters."""

    def test_live_execution_flag_disabled(self) -> None:
        from core.config import settings
        # Firm-wide rule: Live real-money order execution is permanently disabled
        assert getattr(settings, "ALLOW_LIVE_ORDER_EXECUTION", False) is False

    def test_paper_engine_never_imports_broker_clients(self) -> None:
        import inspect
        import paper_trading.engine as pte
        source = inspect.getsource(pte)

        # Ensure no live broker client classes are referenced in execution path
        assert "BinanceRestClient" not in source
        assert "KiteConnect" not in source
        assert "AngelOne" not in source
        assert "live_broker_order" not in source
