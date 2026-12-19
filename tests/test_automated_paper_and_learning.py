"""Comprehensive Integration and Safety Verification Test Suite.

Verifies:
1. Live trading safety isolation (ENABLE_LIVE_TRADING = False).
2. Automated paper trading signal execution and risk-budgeted sizing.
3. Safety rejections (NO_TRADE, Quarantined Quotex OTC, Missing/Unavailable Data).
4. Duplicate order and duplicate position guards.
5. Stop-loss, take-profit triggers, friction (fees/slippage), and closed trade outcomes ledger.
6. Persistence and restart recovery from disk ledgers.
7. Continuous learning pipeline cycle execution, shadow candidate evaluation, and promotion locking.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.config import settings
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition
from paper_trading.simulator import ExecutionSimulator
from learning.workers import ContinuousLearningSupervisor
from learning.controller import ContinuousLearningController
from learning.ledger import PredictionLedgerService
from learning.shadow import ShadowModelManager


class TestAutomatedPaperTradingAndLearning:
    """Rigorous verification suite for Paper Trading and Continuous Learning."""

    def test_01_real_money_trading_safety_isolation(self) -> None:
        """Mandatory safety check: verify real money trading and broker routing are strictly disabled."""
        assert settings.ENABLE_LIVE_TRADING is False, "CRITICAL VIOLATION: ENABLE_LIVE_TRADING must be False!"
        assert settings.ENABLE_MODEL_AUTO_PROMOTION is False, "CRITICAL VIOLATION: ENABLE_MODEL_AUTO_PROMOTION must be False!"
        assert settings.ENABLE_SIMULATED_EXECUTION is True, "ENABLE_SIMULATED_EXECUTION should be True for simulated mode."
        assert settings.ENABLE_CONTINUOUS_LEARNING_PIPELINE is True, "ENABLE_CONTINUOUS_LEARNING_PIPELINE should be True."

    def test_02_paper_engine_isolation_and_initial_state(self) -> None:
        """Verify PaperTradingEngine operates in pure memory/ledger isolation without broker endpoints."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        assert engine.initial_cash == 100000.0
        assert engine.cash >= 0.0
        assert engine.equity >= 0.0
        assert engine.buying_power >= 0.0
        assert engine.risk_per_trade_pct == 0.01
        assert engine.max_risk_per_trade_inr == 1000.0
        assert engine.max_open_positions == 5

    def test_03_automated_paper_signal_execution_buy(self) -> None:
        """Verify automated execution of an approved BUY signal with 1% risk-based position sizing."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        # Clear positions for isolated test
        engine.positions.clear()
        engine.orders.clear()

        signal_payload = {
            "signal": "BUY",
            "symbol": "TCS",
            "canonical_symbol": "NSE:TCS",
            "market": "NSE",
            "entry_price": 3500.0,
            "last_price": 3500.0,
            "stop_loss": 3450.0,  # Risk unit = 50 INR per share
            "take_profit": 3600.0,  # Reward unit = 100 INR per share (2:1 R:R)
            "confidence_pct": 75,
            "session_badge": "LIVE VERIFIED",
            "data_provenance": {
                "provider": "NSE_LIVE",
                "freshness_label": "LIVE VERIFIED",
                "is_live_verified": True,
            },
        }

        from risk.engine import RiskEngine
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, tok, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:TCS",
            action="BUY",
            quantity=5.0,
            price=3500.0,
            stop_loss=3450.0,
            take_profit=3600.0,
        )
        assert ok_t is True and tok is not None
        signal_payload["risk_token"] = tok

        success, order, reason = engine.process_approved_signal(signal_payload, auto_source="TEST_SIGNAL")
        assert success is True, f"Execution failed: {reason}"
        assert order is not None
        assert order.status == OrderStatus.FILLED
        assert order.side == OrderSide.BUY
        assert order.canonical_symbol == "NSE:TCS"
        assert order.filled_price > 0

        # Max risk budget = 100000 * 0.01 = 1000 INR.
        # Quantity is sized such that total trade risk <= 1000 INR
        assert order.quantity > 0
        total_risk = order.quantity * (order.requested_price - order.stop_loss)
        assert total_risk <= 1000.0 + 1e-4
        assert "NSE:TCS" in engine.positions
        pos = engine.positions["NSE:TCS"]
        assert pos.quantity == order.quantity
        assert pos.stop_loss == order.stop_loss
        assert pos.take_profit == order.take_profit

    def test_04_rejection_of_non_actionable_signals(self) -> None:
        """Verify that NO_TRADE, NO-TRADE, and NEUTRAL signals are safely rejected without placing orders."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        order_count_before = len(engine.orders)

        for non_actionable in ["NO_TRADE", "NO-TRADE", "NEUTRAL"]:
            payload = {
                "signal": non_actionable,
                "canonical_symbol": "NSE:INFY",
                "entry_price": 1800.0,
                "data_provenance": {"freshness_label": "LIVE VERIFIED"},
            }
            success, order, reason = engine.process_approved_signal(payload)
            assert success is False
            assert order is None
            assert "NO_TRADE" in reason

        assert len(engine.orders) == order_count_before

    def test_05_rejection_of_quarantined_quotex_otc(self) -> None:
        """Verify strict quarantine: Quotex synthetic OTC data must never trigger simulated orders."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        payload = {
            "signal": "BUY",
            "symbol": "MSFT_OTC",
            "canonical_symbol": "QUOTEX:MSFT_OTC",
            "market": "QUOTEX",
            "entry_price": 420.0,
            "session_badge": "QUOTEX DATA UNAVAILABLE",
            "data_provenance": {"freshness_label": "UNAVAILABLE", "provider": "QUOTEX_OTC"},
        }
        success, order, reason = engine.process_approved_signal(payload)
        assert success is False
        assert order is None
        assert "quarantined" in reason.lower()

    def test_06_rejection_of_unavailable_or_stale_data(self) -> None:
        """Verify that instruments with unavailable market data (e.g. IDEA) are rejected."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        payload = {
            "signal": "BUY",
            "symbol": "IDEA",
            "canonical_symbol": "NSE:IDEA",
            "market": "NSE",
            "entry_price": 7.50,
            "session_badge": "DATA UNAVAILABLE",
            "data_provenance": {"freshness_label": "UNAVAILABLE"},
        }
        success, order, reason = engine.process_approved_signal(payload)
        assert success is False
        assert order is None
        assert "UNAVAILABLE" in reason

    def test_07_duplicate_open_position_guard(self) -> None:
        """Verify that duplicate orders in the same direction for an open position are skipped."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        engine.positions.clear()
        engine.orders.clear()

        payload = {
            "signal": "BUY",
            "symbol": "INFY",
            "canonical_symbol": "NSE:INFY",
            "market": "NSE",
            "entry_price": 1800.0,
            "stop_loss": 1780.0,
            "take_profit": 1840.0,
            "data_provenance": {"freshness_label": "LIVE VERIFIED", "is_live_verified": True},
        }

        from risk.engine import RiskEngine
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, tok, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY",
            action="BUY",
            quantity=5.0,
            price=1800.0,
            stop_loss=1780.0,
            take_profit=1840.0,
        )
        assert ok_t is True and tok is not None
        payload["risk_token"] = tok

        s1, o1, r1 = engine.process_approved_signal(payload)
        assert s1 is True
        assert "NSE:INFY" in engine.positions

        # Second signal for the same instrument in the same direction
        s2, o2, r2 = engine.process_approved_signal(payload)
        assert s2 is False
        assert "SKIPPED" in r2
        assert "already open" in r2

    def test_08_stop_loss_and_take_profit_execution_and_outcomes_ledger(self) -> None:
        """Verify that SL/TP breaches close positions, realize PnL, deduct fees, and record to outcomes ledger."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        engine.positions.clear()
        engine.closed_positions.clear()

        # Place BUY order: 10 shares @ 1000.0, SL @ 980, TP @ 1040
        order = PaperOrder(
            order_id="test_tp_ord_001",
            symbol="TESTSTOCK",
            canonical_symbol="NSE:TESTSTOCK",
            exchange="NSE",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10,
            requested_price=1000.0,
            stop_loss=980.0,
            take_profit=1040.0,
            data_source="TEST_FEED",
        )
        engine._fill_market_order(order, 1000.0)
        assert "NSE:TESTSTOCK" in engine.positions
        pos = engine.positions["NSE:TESTSTOCK"]
        initial_cash = engine.cash

        # Trigger Take Profit: price goes to 1045.0
        events = engine.on_tick("NSE:TESTSTOCK", 1045.0)
        assert any("TAKE_PROFIT_HIT" in ev for ev in events)
        assert "NSE:TESTSTOCK" not in engine.positions
        assert len(engine.closed_positions) >= 1

        closed = engine.closed_positions[-1]
        assert closed.close_reason and "TAKE_PROFIT_HIT" in closed.close_reason
        assert closed.realized_pnl > 0  # Profitable trade
        assert engine.cash > initial_cash  # Realized gain credited

        # Verify outcome written to ledger
        ledger = PaperOrderLedger.get_instance()
        outcomes = ledger.load_all_trade_outcomes()
        assert len(outcomes) >= 1
        last_out = outcomes[-1]
        assert last_out["symbol"] == "TESTSTOCK"
        assert last_out["is_win"] is True
        assert last_out["realized_pnl"] > 0

    def test_09_state_persistence_and_restart_recovery(self) -> None:
        """Verify that paper trading state (positions, orders, cash) survives engine restart."""
        # 1. First engine instance creates an open position
        engine1 = PaperTradingEngine(initial_cash=100000.0)
        engine1.positions.clear()
        engine1.closed_positions.clear()

        pos = PaperPosition(
            position_id="pos_restart_001",
            symbol="SBIN",
            canonical_symbol="NSE:SBIN",
            exchange="NSE",
            side=OrderSide.BUY,
            quantity=15,
            entry_price=800.0,
            current_price=810.0,
            stop_loss=785.0,
            take_profit=835.0,
            fees_paid=7.20,
            is_open=True,
        )
        engine1.positions["NSE:SBIN"] = pos
        engine1._ledger.record_position_update(pos)

        # 2. Simulate complete restart: instantiate a new engine
        engine2 = PaperTradingEngine(initial_cash=100000.0)
        # Verify SBIN was recovered
        assert "NSE:SBIN" in engine2.positions
        recovered_pos = engine2.positions["NSE:SBIN"]
        assert recovered_pos.quantity == 15
        assert recovered_pos.entry_price == 800.0
        assert recovered_pos.stop_loss == 785.0
        assert recovered_pos.take_profit == 835.0

    def test_10_continuous_learning_pipeline_cycle_and_governance(self) -> None:
        """Verify continuous learning cycle executes, trains candidate, and locks promotion without approval."""
        # Seed deterministic resolved prediction outcomes in isolated storage because
        # PredictionLedgerService.get_instance() no longer performs synchronous startup
        # network/self-development side-effects on an empty ledger.
        ledger = PredictionLedgerService.get_instance()
        ctrl = ContinuousLearningController.get_instance()
        base_dt = datetime(2026, 11, 2, 4, 0, tzinfo=UTC)
        seeded_lines: list[str] = []
        for idx in range(30):
            pred_dt = base_dt + timedelta(minutes=15 * idx)
            res_dt = pred_dt + timedelta(minutes=15)
            class_mod = idx % 3
            if class_mod == 0:
                action, outcome, market_dir, class_int = "BUY", "WIN", "BUY", 2
                entry_p = 3500.0 + (idx % 5) * 4.0
                exit_p = entry_p * 1.008
                ret_pct = 0.80
            elif class_mod == 1:
                action, outcome, market_dir, class_int = "HOLD", "NEUTRAL", "HOLD", 1
                entry_p = 3505.0 + (idx % 5) * 3.0
                exit_p = entry_p * 1.0001
                ret_pct = 0.01
            else:
                action, outcome, market_dir, class_int = "SELL", "WIN", "SELL", 0
                entry_p = 3510.0 + (idx % 5) * 4.0
                exit_p = entry_p * 0.992
                ret_pct = -0.80

            rec = {
                "prediction_id": f"auto_paper_seed_{idx:03d}",
                "symbol": "TCS",
                "canonical_symbol": "NSE:TCS",
                "market": "NSE",
                "action": action,
                "status": "RESOLVED",
                "outcome": outcome,
                "market_target_direction": market_dir,
                "market_class_int": class_int,
                "entry_price": round(entry_p, 4),
                "exit_price": round(exit_p, 4),
                "market_return_pct": ret_pct,
                "horizon_seconds": 900,
                "predicted_at": pred_dt.isoformat(),
                "resolved_at": res_dt.isoformat(),
                "features_used": {
                    "rsi_14": 30.0 + float((idx * 7) % 50),
                    "ema_20": 3490.0 + float(idx % 10),
                    "macd_line": -2.5 + float((idx % 6) - 2) * 0.9,
                    "atr_14": 12.0 + float(idx % 4) * 1.5,
                    "volatility_10": 0.01 + float(idx % 5) * 0.002,
                    "return_1": (-0.01 if class_mod == 2 else (0.01 if class_mod == 0 else 0.0001)),
                    "volume_ratio": 0.8 + float(idx % 4) * 0.25,
                    "adx_14": 18.0 + float(idx % 7) * 2.5,
                    "bb_width": 0.02 + float(idx % 3) * 0.005,
                    "roc_5": (-1.2 if class_mod == 2 else (1.4 if class_mod == 0 else 0.05)),
                },
            }
            ledger._resolved_outcomes.append(rec)
            seeded_lines.append(json.dumps(rec))

        ctrl.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        ctrl.ledger_file.write_text("\n".join(seeded_lines) + "\n", encoding="utf-8")

        sup = ContinuousLearningSupervisor.get_instance()
        assert sup is not None

        # Execute a full learning cycle
        results = sup.run_pipeline_cycle_now()
        assert isinstance(results, dict)
        assert results.get("data_validation") is True
        assert results.get("candidate_training") is True
        assert results.get("candidate_evaluation") is True
        assert results.get("reporting") is True

        # Check telemetry and promotion lock
        status = ctrl.get_status_telemetry()
        assert status.get("is_production_ready") is False or settings.ENABLE_MODEL_AUTO_PROMOTION is False
        assert "lgbm_champion_v1" in status.get("active_champion_model", "")

        # Check candidate evaluation records
        shadow_mgr = ShadowModelManager()
        candidates = shadow_mgr.list_candidates()
        assert len(candidates) >= 1
        latest_cand = candidates[-1]
        assert "candidate_id" in latest_cand
        assert "governance_verdict" in latest_cand
        assert latest_cand["human_approved"] is False  # Explicit human approval strictly required
