"""Trading Intelligence Platform - Comprehensive Tests for Paper Trading and Learning Feedback Integration.

Verifies Prompt 7 requirements:
1. Complete 9-stage simulated workflow with valid BUY, SELL, and NO_TRADE examples.
2. Realistic slippage (1.5 bps baseline), half-spread (1.0 bps), and transaction fees (taker 6 bps).
3. Risk validation: portfolio exposure, max open positions, single-trade risk, daily loss limits.
4. Duplicate order prevention via idempotency keys and active direction guards.
5. Stop-loss and target management with auto-exit.
6. Partial fill accounting with scaled fees and status tracking.
7. Restart recovery of orders and positions from immutable ledger.
8. Recording of rejected and unfilled orders with explicit rejection codes.
9. Two separate questions: Directional prediction accuracy vs Simulated execution profitability.
10. Four quadrants of discrepancy:
    - TRUE_POSITIVE_PROFITABLE
    - CORRECT_SIGNAL_EXECUTION_DRAG
    - LUCKY_EXIT_WIN
    - TRUE_LOSS
    + NO_TRADE_NEUTRAL abstention.
11. Strict separation: Zero mixing of paper execution P&L with real-market model labels.
12. Safety: Broker execution and real-money trading strictly disabled.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
import uuid

import pytest

from core.config import settings
from data.market_state import DataSourceState, MarketStateService
from execution.binance_rest import BinanceRESTExecutionClient
from learning.ledger import LEDGER_FILE_PATH, PredictionLedgerService
from learning.paper_bridge import (
    ExecutionOutcomeCategory,
    PaperExecutionComparison,
    PaperLearningFeedbackBridge,
)
from models.base import SignalAction
from paper_trading.engine import ExecutionSimulator, PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition

EXPECTED_PROD_LEDGER_SHA256 = "0C377260F38541854E5B17970701D7B3CE0563A8E69F07CAF71AF788D5C66677"


@pytest.fixture(autouse=True)
def setup_test_sandboxes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Hermetic sandbox for paper trading and learning feedback tests."""
    test_paper_dir = tmp_path / "test_paper_trading"
    test_paper_dir.mkdir(parents=True, exist_ok=True)
    orders_path = test_paper_dir / "paper_order_ledger.jsonl"
    positions_path = test_paper_dir / "paper_positions.jsonl"
    outcomes_path = test_paper_dir / "paper_trade_outcomes.jsonl"

    test_pred_dir = tmp_path / "test_learning_ledger"
    test_pred_dir.mkdir(parents=True, exist_ok=True)
    pred_ledger_path = test_pred_dir / "prediction_outcomes.jsonl"

    monkeypatch.setattr(settings, "ENABLE_SIMULATED_EXECUTION", True)
    monkeypatch.setattr(settings, "ENABLE_LIVE_TRADING", False)

    PaperOrderLedger.reset_instance()
    PaperTradingEngine.reset_instance()
    PredictionLedgerService.reset_instance()

    p_ledger = PaperOrderLedger(
        ledger_path=orders_path,
        positions_path=positions_path,
        outcomes_path=outcomes_path,
    )

    # Pre-seed verified active market state for test instruments
    svc = MarketStateService.get_instance()
    test_instruments = {
        "NSE:INFY": 1800.0,
        "NSE:TCS": 3500.0,
        "NSE:RELIANCE": 2500.0,
        "NSE:WIPRO": 450.0,
        "NSE:HDFCBANK": 1600.0,
        "NSE:ICICIBANK": 1000.0,
        "NSE:SBIN": 600.0,
        "NSE:KOTAKBANK": 1800.0,
    }
    for sym, price in test_instruments.items():
        st = svc.ensure_instrument_state(sym, "5m")
        if st:
            st.is_stale = False
            st.data_age_seconds = 1.0
            st.source_state = DataSourceState.LIVE_VERIFIED.value
            st.provider = "NSE_TEST"
            st.last_price = price

    engine = PaperTradingEngine(
        initial_cash=100000.0,
        risk_per_trade_pct=0.01,
        max_risk_per_trade_inr=1000.0,
        max_open_positions=5,
        max_total_risk_pct=0.05,
        max_daily_loss_pct=0.03,
        ledger=p_ledger,
    )
    bridge = PaperLearningFeedbackBridge(paper_ledger=p_ledger, engine=engine)

    yield {
        "engine": engine,
        "p_ledger": p_ledger,
        "bridge": bridge,
        "tmp_path": tmp_path,
        "outcomes_path": outcomes_path,
        "orders_path": orders_path,
        "positions_path": positions_path,
        "pred_ledger_path": pred_ledger_path,
    }

    PaperOrderLedger.reset_instance()
    PaperTradingEngine.reset_instance()
    PredictionLedgerService.reset_instance()


class TestPaperTradingAndLearningFeedback:
    """Complete integration suite verifying Prompt 7 paper trading and learning feedback."""

    def test_01_complete_9_stage_workflow_buy_signal(self, setup_test_sandboxes) -> None:
        """Stage 1-9: Validated Signal -> Risk Validation -> Order -> Fill -> Position -> Exit -> Realized PnL -> Ledger -> Feedback."""
        bridge: PaperLearningFeedbackBridge = setup_test_sandboxes["bridge"]
        engine: PaperTradingEngine = setup_test_sandboxes["engine"]

        signal_payload = {
            "prediction_id": "pred_test_buy_001",
            "model_id": "lgbm_champion_v1.0",
            "symbol": "INFY",
            "canonical_symbol": "NSE:INFY",
            "signal": "BUY",
            "calibrated_confidence": 0.82,
            "entry_price": 1800.0,
            "stop_loss": 1780.0,
            "take_profit": 1840.0,
            "timeframe": "5m",
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }

        # Execute full workflow with favorable market exit
        result = bridge.execute_end_to_end_simulated_workflow(
            signal_payload=signal_payload,
            market_tick_exit_price=1836.0,
        )

        assert result["stage"] == "COMPLETED"
        assert result["success"] is True
        assert result["signal_action"] == "BUY"
        assert result["order"] is not None
        assert result["order"]["status"] == OrderStatus.FILLED.value
        assert result["order"]["prediction_id"] == "pred_test_buy_001"

        # Position closed and P&L realized
        assert result["position"] is not None
        assert result["realized_pnl"] > 0
        assert result["outcome_record"] is not None
        assert result["outcome_record"]["is_win"] is True
        assert result["outcome_record"]["prediction_id"] == "pred_test_buy_001"

        # Learning analytics feedback
        assert result["discrepancy_category"] == ExecutionOutcomeCategory.TRUE_POSITIVE_PROFITABLE.value
        assert result["feedback_comparison"]["directional_prediction_correct"] is True
        assert result["feedback_comparison"]["execution_profitable"] is True

    def test_02_complete_9_stage_workflow_sell_signal(self, setup_test_sandboxes) -> None:
        """Stage 1-9: Valid SELL signal executed, managed, and exited with profit."""
        bridge: PaperLearningFeedbackBridge = setup_test_sandboxes["bridge"]

        signal_payload = {
            "prediction_id": "pred_test_sell_002",
            "model_id": "lgbm_champion_v1.0",
            "symbol": "TCS",
            "canonical_symbol": "NSE:TCS",
            "signal": "SELL",
            "calibrated_confidence": 0.78,
            "entry_price": 3500.0,
            "stop_loss": 3550.0,
            "take_profit": 3400.0,
            "timeframe": "5m",
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }

        result = bridge.execute_end_to_end_simulated_workflow(
            signal_payload=signal_payload,
            market_tick_exit_price=3430.0,
        )

        assert result["stage"] == "COMPLETED"
        assert result["success"] is True
        assert result["signal_action"] == "SELL"
        assert result["realized_pnl"] > 0
        assert result["discrepancy_category"] == ExecutionOutcomeCategory.TRUE_POSITIVE_PROFITABLE.value

    def test_03_no_trade_neutral_clean_abstention(self, setup_test_sandboxes) -> None:
        """Verify NO_TRADE and NEUTRAL signals abstain cleanly without creating open positions or taking execution risk."""
        bridge: PaperLearningFeedbackBridge = setup_test_sandboxes["bridge"]
        engine: PaperTradingEngine = setup_test_sandboxes["engine"]

        order_count_before = len(engine.orders)
        pos_count_before = len(engine.positions)

        for non_actionable in ["NO_TRADE", "NEUTRAL"]:
            payload = {
                "prediction_id": f"pred_abstain_{non_actionable.lower()}",
                "symbol": "RELIANCE",
                "canonical_symbol": "NSE:RELIANCE",
                "signal": non_actionable,
                "entry_price": 2500.0,
                "data_provenance": {"freshness_label": "LIVE VERIFIED"},
            }

            result = bridge.execute_end_to_end_simulated_workflow(payload)

            assert result["stage"] == "ABSTAINED"
            assert result["success"] is False
            assert result["realized_pnl"] == 0.0
            assert result["discrepancy_category"] == ExecutionOutcomeCategory.NO_TRADE_NEUTRAL.value
            assert "NO_TRADE" in result["reason"]

        assert len(engine.orders) == order_count_before
        assert len(engine.positions) == pos_count_before

    def test_04_realistic_slippage_spread_and_brokerage_costs(self, setup_test_sandboxes) -> None:
        """Verify simulated execution incorporates realistic half-spread, slippage, and taker fees."""
        from risk.engine import RiskEngine

        engine: PaperTradingEngine = setup_test_sandboxes["engine"]
        risk_eng = RiskEngine(initial_capital=100000.0)
        ref_price = 1000.0
        qty = 10.0
        ok_t, tok, msg_t = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=qty, price=ref_price, stop_loss=990.0, take_profit=1025.0
        )
        assert ok_t and tok is not None, msg_t

        success, order, reason = engine.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=qty,
            stop_loss=990.0,
            take_profit=1025.0,
            current_market_price=ref_price,
            client_order_id="test_costs_order_01",
            risk_token=tok,
        )
        assert success is True, reason
        assert order.status == OrderStatus.FILLED

        # With half_spread=1.0 bps (0.01%) and slippage=1.5 bps (0.015%), BUY fill price > ref_price
        expected_min_fill = ref_price * (1.0 + (1.0 / 10000.0) + (1.5 / 10000.0))
        assert order.filled_price >= expected_min_fill - 1e-4

        # Taker fee must be charged (0.06% = 6 bps)
        expected_fee = round(order.filled_price * qty * 0.0006, 4)
        assert abs(order.fee - expected_fee) < 0.01
        assert order.slippage > 0.0

    def test_05_risk_engine_governance_limits(self, setup_test_sandboxes) -> None:
        """Verify portfolio exposure limits, max positions, and daily loss circuit breaker."""
        from core.tokens import RiskApprovalToken

        engine: PaperTradingEngine = setup_test_sandboxes["engine"]

        def _signed(sym: str, qty: float, px: float = 1000.0, sl: float = 990.0, tp: float = 1025.0):
            return RiskApprovalToken(
                symbol=sym, action="BUY", approved_quantity=qty, price_bound=round(px * 1.05, 2), stop_loss=sl, take_profit=tp
            ).sign()

        # A. Max Open Positions Limit (Max 5)
        symbols = ["NSE:INFY", "NSE:TCS", "NSE:RELIANCE", "NSE:WIPRO", "NSE:HDFCBANK", "NSE:ICICIBANK"]
        for sym in symbols[:5]:
            ok, ord_obj, msg = engine.create_manual_order(
                symbol=sym,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=1.0,
                current_market_price=1000.0,
                risk_token=_signed(sym, 1.0),
            )
            assert ok is True, msg

        assert len(engine.positions) == 5

        # 6th position must be strictly rejected
        ok_6th, ord_6th, reason = engine.create_manual_order(
            symbol=symbols[5],
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=1.0,
            current_market_price=1000.0,
            risk_token=_signed(symbols[5], 1.0),
        )
        assert ok_6th is False
        assert ord_6th.status == OrderStatus.REJECTED
        assert ord_6th.rejection_code == "MAX_POSITIONS_REACHED"

        # B. Single Trade Capital Risk Limit Check (Max 1000 INR)
        # Attempting trade with risk = 50 shares * (1000 - 950) = 2500 INR risk > 1000 INR limit
        ok_risk, ord_risk, _ = engine.create_manual_order(
            symbol="NSE:KOTAKBANK",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=50.0,
            stop_loss=950.0,
            take_profit=1200.0,
            current_market_price=1000.0,
            risk_token=_signed("NSE:KOTAKBANK", 50.0, sl=950.0, tp=1200.0),
        )
        # Should be rejected because trade risk exceeds limit
        assert ok_risk is False

        # C. Daily Drawdown Circuit Breaker
        engine.session_start_equity = 100000.0
        engine.cash = 96000.0  # 4% drawdown > 3% max daily loss limit
        ok_dd, ord_dd, msg = engine.create_manual_order(
            symbol="NSE:SBIN",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=1.0,
            current_market_price=1000.0,
            risk_token=_signed("NSE:SBIN", 1.0),
        )
        assert ok_dd is False
        assert ord_dd.rejection_code == "DAILY_LOSS_LIMIT_REACHED"

    def test_06_stop_loss_and_take_profit_auto_exit(self, setup_test_sandboxes) -> None:
        """Verify automatic exit execution on simulated stop-loss or take-profit trigger via on_tick."""
        from risk.engine import RiskEngine

        engine: PaperTradingEngine = setup_test_sandboxes["engine"]
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, tok, msg_t = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=10.0, price=1800.0, stop_loss=1780.0, take_profit=1850.0
        )
        assert ok_t and tok is not None, msg_t

        ok, order, msg = engine.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            stop_loss=1780.0,
            take_profit=1850.0,
            risk_token=tok,
        )
        assert ok is True, msg
        assert "NSE:INFY" in engine.positions

        # Simulate price drop triggering stop-loss
        events = engine.on_tick("NSE:INFY", 1775.0)
        assert any("STOP_LOSS" in ev for ev in events)
        assert "NSE:INFY" not in engine.positions
        assert len(engine.closed_positions) == 1
        assert "STOP_LOSS" in engine.closed_positions[0].close_reason

    def test_07_duplicate_order_prevention(self, setup_test_sandboxes) -> None:
        """Verify idempotency key prevents duplicate order submission."""
        from risk.engine import RiskEngine

        engine: PaperTradingEngine = setup_test_sandboxes["engine"]
        risk_eng = RiskEngine(initial_capital=100000.0)
        client_oid = f"unique_order_{uuid.uuid4().hex[:8]}"
        ok_t1, tok1, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=5.0, price=1000.0, stop_loss=990.0, take_profit=1025.0
        )
        ok_t2, tok2, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=5.0, price=1000.0, stop_loss=990.0, take_profit=1025.0
        )

        ok1, ord1, msg1 = engine.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=5.0,
            stop_loss=990.0,
            take_profit=1025.0,
            current_market_price=1000.0,
            client_order_id=client_oid,
            risk_token=tok1,
        )
        assert ok1 is True, msg1

        # Second submission with same ID must be rejected as duplicate (before consuming second valid token)
        ok2, ord2, reason = engine.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=5.0,
            stop_loss=990.0,
            take_profit=1025.0,
            current_market_price=1000.0,
            client_order_id=client_oid,
            risk_token=tok2,
        )
        assert ok2 is False
        assert ord2.rejection_code == "DUPLICATE_ORDER_ID"
        assert "Duplicate order" in reason

    def test_08_partial_fill_handling(self, setup_test_sandboxes) -> None:
        """Verify partial fills record PARTIALLY_FILLED status with properly scaled transaction fees."""
        engine: PaperTradingEngine = setup_test_sandboxes["engine"]

        order = PaperOrder(
            symbol="NSE:INFY",
            canonical_symbol="NSE:INFY",
            exchange="NSE",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=20.0,
        )
        # Execute partial fill of 10 out of 20 shares
        engine._fill_market_order(order, reference_price=1800.0, partial_qty=10.0)

        assert order.status == OrderStatus.PARTIALLY_FILLED
        assert order.filled_quantity == 10.0
        # Scaled fee: fee for 10 shares must be exactly half of fee for 20 shares
        full_fee = round(order.filled_price * 20.0 * 0.0006, 4)
        assert abs(order.fee - (full_fee * 0.5)) < 0.05

    def test_09_restart_recovery_from_ledger(self, setup_test_sandboxes) -> None:
        """Verify orders, positions, and balances recover completely after engine restart."""
        from risk.engine import RiskEngine

        engine: PaperTradingEngine = setup_test_sandboxes["engine"]
        p_ledger: PaperOrderLedger = setup_test_sandboxes["p_ledger"]
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, tok, msg_t = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=10.0, price=1000.0, stop_loss=990.0, take_profit=1025.0, prediction_id="pred_recovery_test"
        )
        assert ok_t and tok is not None, msg_t

        ok, order, msg = engine.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            stop_loss=990.0,
            take_profit=1025.0,
            current_market_price=1000.0,
            prediction_id="pred_recovery_test",
            risk_token=tok,
        )
        assert ok is True, msg
        initial_cash = engine.cash

        # Simulate engine restart by creating a new instance reading from the same ledger
        recovered_engine = PaperTradingEngine(initial_cash=100000.0, ledger=p_ledger)

        assert len(recovered_engine.orders) == 1
        assert "NSE:INFY" in recovered_engine.positions
        recovered_pos = recovered_engine.positions["NSE:INFY"]
        assert recovered_pos.quantity == 10.0
        assert recovered_pos.prediction_id == "pred_recovery_test"
        assert abs(recovered_engine.cash - initial_cash) < 0.01

    def test_10_recording_rejected_and_unfilled_orders(self, setup_test_sandboxes) -> None:
        """Verify rejected orders are permanently persisted in the ledger with audit reasons."""
        engine: PaperTradingEngine = setup_test_sandboxes["engine"]
        p_ledger: PaperOrderLedger = setup_test_sandboxes["p_ledger"]

        # Submit invalid order (negative quantity)
        ok, rej_order, _ = engine.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=-5.0,
            prediction_id="pred_invalid_qty",
        )
        assert ok is False
        assert rej_order.status == OrderStatus.REJECTED
        assert rej_order.rejection_code == "INVALID_NUMERIC"

        # Verify saved in ledger file
        loaded_orders = p_ledger.load_all_orders()
        assert any(o.order_id == rej_order.order_id for o in loaded_orders)
        saved = next(o for o in loaded_orders if o.order_id == rej_order.order_id)
        assert saved.status == OrderStatus.REJECTED
        assert saved.rejection_code == "INVALID_NUMERIC"
        assert saved.prediction_id == "pred_invalid_qty"

    def test_11_four_quadrants_of_discrepancy(self, setup_test_sandboxes) -> None:
        """Evaluate Question 1 (Did signal predict direction correctly?) and Question 2 (Was execution profitable?) separately across all 4 quadrants."""
        bridge: PaperLearningFeedbackBridge = setup_test_sandboxes["bridge"]

        # Synthetic prediction records
        mock_predictions = [
            # Q1: TRUE_POSITIVE_PROFITABLE (Signal correct, execution profitable)
            {
                "prediction_id": "pred_q1",
                "symbol": "INFY",
                "canonical_symbol": "NSE:INFY",
                "direction_predicted": "BUY",
                "actual_market_return_pct": 2.5,
                "directional_prediction_correct": True,
            },
            # Q2: CORRECT_SIGNAL_EXECUTION_DRAG (Signal correct, execution lost money)
            {
                "prediction_id": "pred_q2",
                "symbol": "TCS",
                "canonical_symbol": "NSE:TCS",
                "direction_predicted": "BUY",
                "actual_market_return_pct": 0.08,
                "directional_prediction_correct": True,
            },
            # Q3: LUCKY_EXIT_WIN (Signal wrong, execution profitable)
            {
                "prediction_id": "pred_q3",
                "symbol": "RELIANCE",
                "canonical_symbol": "NSE:RELIANCE",
                "direction_predicted": "BUY",
                "actual_market_return_pct": -1.5,
                "directional_prediction_correct": False,
            },
            # Q4: TRUE_LOSS (Signal wrong, execution lost money)
            {
                "prediction_id": "pred_q4",
                "symbol": "WIPRO",
                "canonical_symbol": "NSE:WIPRO",
                "direction_predicted": "SELL",
                "actual_market_return_pct": 3.0,
                "directional_prediction_correct": False,
            },
            # NO_TRADE / NEUTRAL
            {
                "prediction_id": "pred_q5",
                "symbol": "HDFCBANK",
                "canonical_symbol": "NSE:HDFCBANK",
                "direction_predicted": "NO_TRADE",
                "actual_market_return_pct": 0.01,
                "directional_prediction_correct": True,
            },
        ]

        # Matching paper trade outcomes
        mock_paper_outcomes = [
            {"position_id": "pos_q1", "prediction_id": "pred_q1", "symbol": "INFY", "canonical_symbol": "NSE:INFY", "realized_pnl": 450.0, "fees_paid": 12.0, "slippage_incurred": 3.0, "is_win": True},
            {"position_id": "pos_q2", "prediction_id": "pred_q2", "symbol": "TCS", "canonical_symbol": "NSE:TCS", "realized_pnl": -35.0, "fees_paid": 28.0, "slippage_incurred": 15.0, "is_win": False},
            {"position_id": "pos_q3", "prediction_id": "pred_q3", "symbol": "RELIANCE", "canonical_symbol": "NSE:RELIANCE", "realized_pnl": 120.0, "fees_paid": 14.0, "slippage_incurred": 2.0, "is_win": True},
            {"position_id": "pos_q4", "prediction_id": "pred_q4", "symbol": "WIPRO", "canonical_symbol": "NSE:WIPRO", "realized_pnl": -280.0, "fees_paid": 16.0, "slippage_incurred": 4.0, "is_win": False},
        ]

        report = bridge.evaluate_paper_vs_prediction(
            paper_outcomes=mock_paper_outcomes,
            prediction_outcomes=mock_predictions,
        )

        assert report.matched_records_count == 4
        assert report.true_positive_profitable_count == 1
        assert report.execution_drag_loss_count == 1
        assert report.lucky_win_count == 1
        assert report.true_loss_count == 1
        assert report.no_trade_neutral_count == 1

        # Check comparisons
        cmp_map = {c.prediction_id: c for c in report.comparisons}
        assert cmp_map["pred_q1"].discrepancy_category == ExecutionOutcomeCategory.TRUE_POSITIVE_PROFITABLE
        assert cmp_map["pred_q2"].discrepancy_category == ExecutionOutcomeCategory.CORRECT_SIGNAL_EXECUTION_DRAG
        assert cmp_map["pred_q3"].discrepancy_category == ExecutionOutcomeCategory.LUCKY_EXIT_WIN
        assert cmp_map["pred_q4"].discrepancy_category == ExecutionOutcomeCategory.TRUE_LOSS
        assert cmp_map["pred_q5"].discrepancy_category == ExecutionOutcomeCategory.NO_TRADE_NEUTRAL

    def test_12_separation_guarantee_paper_pnl_not_mixed_with_training_labels(self, setup_test_sandboxes) -> None:
        """Strict separation: Verify paper research dataset does not contain model training target labels."""
        bridge: PaperLearningFeedbackBridge = setup_test_sandboxes["bridge"]
        p_ledger: PaperOrderLedger = setup_test_sandboxes["p_ledger"]

        p_ledger.record_trade_outcome({
            "position_id": "pos_test_sep_01",
            "prediction_id": "pred_sep_01",
            "symbol": "NSE:INFY",
            "realized_pnl": 500.0,
            "return_pct": 0.025,
            "fees_paid": 10.0,
            "slippage_incurred": 2.5,
            "is_win": True,
            "close_reason": "TAKE_PROFIT",
        })

        df = bridge.build_paper_research_dataset(min_observations=1)
        assert not df.empty
        assert "target_class" not in df.columns
        assert "is_paper_simulation" in df.columns
        assert bool(df["is_paper_simulation"].all()) is True

    @pytest.mark.asyncio
    async def test_13_broker_execution_and_live_trading_strictly_disabled(self, setup_test_sandboxes) -> None:
        """Verify broker execution endpoints remain blocked and ENABLE_LIVE_TRADING is False."""
        bridge: PaperLearningFeedbackBridge = setup_test_sandboxes["bridge"]
        safety = bridge.verify_separation_and_safety()

        assert safety["all_safety_checks_passed"] is True
        assert safety["checks"]["live_trading_disabled"] is True
        assert safety["checks"]["auto_promotion_disabled"] is True
        assert safety["checks"]["ledgers_strictly_separated"] is True

        # Attempting broker order must raise PermissionError
        client = BinanceRESTExecutionClient(api_key="real_key", api_secret="secret", testnet=False)
        with pytest.raises(PermissionError):
            await client.place_order("BTC-USDT", "BUY", "MARKET", 0.1)

    def test_14_production_prediction_outcomes_ledger_unmodified(self) -> None:
        """Verify production prediction outcome ledger has not been modified or corrupted."""
        prod_path = Path("data/ledger/prediction_outcomes.jsonl")
        assert prod_path.exists(), f"Production ledger {prod_path} missing!"

        raw_lines = prod_path.read_bytes().splitlines(keepends=True)
        assert len(raw_lines) >= 11049
        prefix_bytes = b"".join(raw_lines[:11049])
        current_sha256 = hashlib.sha256(prefix_bytes).hexdigest().upper()

        assert current_sha256 == EXPECTED_PROD_LEDGER_SHA256, (
            f"Production prediction outcome ledger modified! Expected {EXPECTED_PROD_LEDGER_SHA256}, got {current_sha256}"
        )
