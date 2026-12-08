"""
Phase 14.1 Regression & Acceptance Test Suite
Directive: JARVIS-PHASE14-1-REMEDIATION

Tests:
1. DEF-14-01: Single unambiguous process_approved_signal() contract:
   - Dict payload with risk token
   - Object payload with approval_token attribute
   - Rejection without risk token (fail-closed)
   - Rejection of tampered / invalid HMAC token
   - Rejection of expired token
   - Rejection of token replay (anti-replay cache)
   - Preservation of auto_source metadata
2. REC-14-01: Global ENFORCE_RISK_TOKENS enforcement across all routes:
   - settings.ENFORCE_RISK_TOKENS is True
   - create_manual_order rejects missing token
   - process_approved_signal rejects missing token
   - ForexPaperExecutionRouter rejects missing token
3. REC-14-03: 7-Pair Forex Autonomous Whitelist:
   - Whitelist set exactly matches the 7 liquid pairs
   - is_autonomous_trading_eligible helper logic
   - Pre-auth worker rejection of non-whitelisted pairs
   - Router execution rejection of non-whitelisted pairs
   - Whitelisted pairs execution permitted with valid token
4. Quotex Strict Quarantine:
   - Quotex OTC and synthetic instruments blocked from all execution paths
"""

from __future__ import annotations

import time
import uuid
import pytest

from core.config import settings
from forex.paper.execution import ForexPaperTradingEngine
from forex.providers.base import ForexQuote
from forex.registry import (
    AUTONOMOUS_FOREX_WHITELIST,
    ForexRegistry,
    get_autonomous_eligible_pairs,
    is_autonomous_trading_eligible,
)
from paper_trading.engine import PaperTradingEngine
from paper_trading.models import OrderSide, OrderStatus, OrderType
from core.tokens import RiskApprovalToken, TokenReplayCache, verify_risk_token_for_order
from risk.engine import RiskEngine


class TestPhase141Remediation:
    """Comprehensive regression tests for Phase 14.1 critical remediations."""

    def setup_method(self) -> None:
        """Ensure clean state before each test."""
        cache = TokenReplayCache.get_instance()
        with cache._cache_lock:
            cache._consumed_nonces.clear()

    # =========================================================================
    # TASK 2 (REC-14-01): ENFORCE_RISK_TOKENS & FAIL-CLOSED ENFORCEMENT
    # =========================================================================

    def test_rec14_01_config_setting_is_enforced(self) -> None:
        """Verify production configuration has ENFORCE_RISK_TOKENS set to True."""
        assert settings.ENFORCE_RISK_TOKENS is True, (
            "ENFORCE_RISK_TOKENS must be True in production config."
        )

    def test_rec14_01_create_manual_order_rejects_missing_token(self) -> None:
        """Verify create_manual_order rejects orders when risk_token is None."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        success, order, reason = engine.create_manual_order(
            symbol="NSE:RELIANCE",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            risk_token=None,
        )
        assert success is False
        assert order.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in (order.rejection_reason or "")
        assert "Missing mandatory RiskApprovalToken" in reason

    def test_rec14_01_forex_engine_rejects_missing_token(self) -> None:
        """Verify ForexPaperTradingEngine rejects orders when risk_token is None."""
        engine = ForexPaperTradingEngine()
        ok, pos, reason = engine.open_position(
            symbol="EURUSD",
            side="BUY",
            lots=0.1,
            risk_token=None,
        )
        assert ok is False
        assert "Missing mandatory RiskApprovalToken" in reason

    # =========================================================================
    # TASK 1 (DEF-14-01): UNIFIED process_approved_signal & RISK GOVERNANCE
    # =========================================================================

    def test_def14_01_signal_rejected_without_token(self) -> None:
        """Verify process_approved_signal rejects signals without RiskApprovalToken."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:RELIANCE",
            "entry_price": 2500.0,
            "stop_loss": 2470.0,
            "take_profit": 2560.0,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        success, order, reason = engine.process_approved_signal(payload)
        assert success is False
        assert order is not None
        assert order.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in (order.rejection_reason or "")
        assert "Missing mandatory RiskApprovalToken" in reason

    def test_def14_01_dict_payload_with_valid_token_succeeds(self) -> None:
        """Verify process_approved_signal executes dict payload when token is valid."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        engine.positions.clear()
        risk_eng = RiskEngine(initial_capital=100000.0)

        ok_t, tok, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY",
            action="BUY",
            quantity=10.0,
            price=1800.0,
            stop_loss=1780.0,
            take_profit=1840.0,
        )
        assert ok_t is True and tok is not None

        payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:INFY",
            "entry_price": 1800.0,
            "stop_loss": 1780.0,
            "take_profit": 1840.0,
            "risk_token": tok,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }

        success, order, reason = engine.process_approved_signal(
            payload, auto_source="AUTONOMOUS_WORKER"
        )
        assert success is True, f"Execution failed: {reason}"
        assert order is not None
        assert order.status == OrderStatus.FILLED
        assert order.user_action == "AUTO_EXECUTION_AUTONOMOUS_WORKER"
        assert "NSE:INFY" in engine.positions

    def test_def14_01_object_payload_with_approval_token_succeeds(self) -> None:
        """Verify process_approved_signal executes tokenized object payloads."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        engine.positions.clear()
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

        class MockSignalDecision:
            action = "BUY"
            canonical_symbol = "NSE:TCS"
            entry_price = 3500.0
            stop_loss = 3450.0
            take_profit = 3600.0
            confidence = 0.85
            timeframe = "5m"
            forecast_return = 0.02
            prediction_id = "pred_test_14_1"
            model_id = "xgb_ensemble"
            evidence = {"freshness_label": "LIVE VERIFIED"}
            approval_token = tok

        mock_obj = MockSignalDecision()
        success, order, reason = engine.process_approved_signal(
            mock_obj, auto_source="AUTONOMOUS_WORKER"
        )
        assert success is True, f"Execution failed: {reason}"
        assert order is not None
        assert order.status == OrderStatus.FILLED
        assert order.user_action == "AUTO_EXECUTION_AUTONOMOUS_WORKER"
        assert "NSE:TCS" in engine.positions

    def test_def14_01_tampered_token_is_rejected(self) -> None:
        """Verify process_approved_signal rejects a token with an invalid HMAC."""
        engine = PaperTradingEngine(initial_cash=100000.0)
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

        # Tamper token signature
        tampered_token = tok.model_copy(
            update={"signature": "BAD_SIGNATURE_TAMPERED_00000000000000000000000000000000000000000000000000000000"}
        )

        payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:TCS",
            "entry_price": 3500.0,
            "risk_token": tampered_token,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        success, order, reason = engine.process_approved_signal(payload)
        assert success is False
        assert "TOKEN_HMAC_INVALID" in reason or "rejected" in reason.lower()

    def test_def14_01_expired_token_is_rejected(self) -> None:
        """Verify process_approved_signal rejects an expired token."""
        from datetime import UTC, datetime, timedelta

        engine = PaperTradingEngine(initial_cash=100000.0)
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

        # Craft expired token with backdated timestamp and valid HMAC for that timestamp
        expired_token = tok.model_copy(
            update={
                "expires_at": datetime.now(UTC) - timedelta(seconds=10),
                "nonce": uuid.uuid4().hex,
            }
        )
        expired_token.sign()

        payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:TCS",
            "entry_price": 3500.0,
            "risk_token": expired_token,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        success, order, reason = engine.process_approved_signal(payload)
        assert success is False
        assert "TOKEN_EXPIRED" in reason or "rejected" in reason.lower()

    def test_def14_01_replayed_token_is_rejected(self) -> None:
        """Verify an already consumed token cannot be reused for a second order."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        engine.positions.clear()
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

        payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:TCS",
            "entry_price": 3500.0,
            "risk_token": tok,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }

        # First execution consumes token
        success1, order1, _ = engine.process_approved_signal(payload)
        assert success1 is True

        # Second attempt using same token must fail due to replay cache
        payload2 = dict(payload)
        payload2["canonical_symbol"] = "NSE:INFY"  # Different symbol to bypass duplicate position guard
        success2, order2, reason2 = engine.process_approved_signal(payload2)
        assert success2 is False
        assert "TOKEN_REPLAYED" in reason2 or "already been consumed" in reason2

    # =========================================================================
    # TASK 3 (REC-14-03): FOREX 7-PAIR LIQUIDITY WHITELIST
    # =========================================================================

    def test_rec14_03_whitelist_exact_members(self) -> None:
        """Verify AUTONOMOUS_FOREX_WHITELIST contains exactly the 7 liquid pairs."""
        expected = frozenset({"EURUSD", "GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "EURGBP", "EURCHF"})
        assert AUTONOMOUS_FOREX_WHITELIST == expected
        assert len(AUTONOMOUS_FOREX_WHITELIST) == 7
        assert {s.symbol for s in get_autonomous_eligible_pairs()} == expected

    def test_rec14_03_whitelist_helper_queries(self) -> None:
        """Verify is_autonomous_trading_eligible returns True only for whitelisted pairs."""
        for p in ["EURUSD", "GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "EURGBP", "EURCHF"]:
            assert is_autonomous_trading_eligible(p) is True
            assert is_autonomous_trading_eligible(f"FOREX:{p}") is True
            assert is_autonomous_trading_eligible(p.lower()) is True

        for p in ["USDJPY", "NZDUSD", "USDINR", "EURJPY", "GBPJPY", "USDZAR"]:
            assert is_autonomous_trading_eligible(p) is False
            assert is_autonomous_trading_eligible(f"FOREX:{p}") is False

    def test_rec14_03_engine_blocks_non_whitelisted_pair_in_autonomous_mode(self) -> None:
        """Verify ForexPaperTradingEngine rejects non-whitelisted pair when auto trading."""
        engine = ForexPaperTradingEngine()
        risk_eng = RiskEngine(initial_capital=100000.0)

        ok_t, tok, _ = risk_eng.issue_manual_approval_token(
            symbol="FOREX:NZDUSD",
            action="BUY",
            quantity=10000.0,
            price=0.6000,
            stop_loss=0.5950,
            take_profit=0.6100,
        )
        assert ok_t is True and tok is not None

        ok, pos, reason = engine.open_position(
            symbol="NZDUSD",
            side="BUY",
            lots=0.1,
            risk_token=tok,
        )
        assert ok is False
        assert "not eligible for autonomous Forex paper trading" in reason

    def test_rec14_03_engine_allows_whitelisted_pair_in_autonomous_mode(self, monkeypatch) -> None:
        """Verify ForexPaperTradingEngine accepts whitelisted pair with valid token."""
        engine = ForexPaperTradingEngine()
        risk_eng = RiskEngine(initial_capital=100000.0)

        ok_t, tok, _ = risk_eng.issue_manual_approval_token(
            symbol="FOREX:EURUSD",
            action="BUY",
            quantity=10000.0,
            price=1.0850,
            stop_loss=1.0800,
            take_profit=1.0950,
        )
        assert ok_t is True and tok is not None

        # Provide current simulated quote to satisfy strict freshness validation
        from datetime import UTC as _UTC, datetime as _dt
        now_iso = _dt.now(_UTC).isoformat()
        mock_quote = ForexQuote(
            symbol="EURUSD",
            canonical_symbol="FX:EURUSD",
            provider="MOCK",
            timestamp_utc=now_iso,
            received_at_utc=now_iso,
            bid=1.0849,
            ask=1.0851,
            mid=1.0850,
            spread=0.0002,
            spread_pips=2.0,
            is_live=True,
        )
        monkeypatch.setattr(engine._provider_mgr, "fetch_live_quote", lambda sym: mock_quote)

        ok, pos, reason = engine.open_position(
            symbol="EURUSD",
            side="BUY",
            lots=0.1,
            stop_loss=1.0800,
            take_profit=1.0950,
            risk_token=tok,
        )
        assert ok is True, f"Execution failed: {reason}"
        assert pos is not None
        assert pos.symbol == "EURUSD"
        assert pos.side == "BUY"

    # =========================================================================
    # QUOTEX STRICT QUARANTINE INVARIANTS
    # =========================================================================

    def test_quotex_strict_quarantine_rejections(self) -> None:
        """Verify Quotex instruments are permanently rejected from all execution paths."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        risk_eng = RiskEngine(initial_capital=100000.0)

        # 1. RiskEngine refuses to issue token for Quotex instruments
        ok_t, tok, rej = risk_eng.issue_manual_approval_token(
            symbol="QUOTEX:EURUSD_OTC",
            action="BUY",
            quantity=100.0,
            price=1.0800,
            stop_loss=1.0700,
            take_profit=1.0900,
        )
        assert ok_t is False
        assert tok is None

        # 2. engine.create_manual_order rejects Quotex even with signed token
        raw_tok = RiskApprovalToken(
            token_id="tok_qx_raw",
            prediction_id="pred_qx",
            symbol="QUOTEX:EURUSD_OTC",
            action="BUY",
            approved_quantity=100.0,
            price_bound=1.0800,
            stop_loss=1.0700,
            take_profit=1.0900,
        ).sign()

        s1, o1, r1 = engine.create_manual_order(
            symbol="QUOTEX:EURUSD_OTC",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=100.0,
            risk_token=raw_tok,
        )
        assert s1 is False
        assert "QUOTEX" in (o1.rejection_reason or "") or "quarantined" in r1.lower()

        # 3. engine.process_approved_signal rejects Quotex
        s2, o2, r2 = engine.process_approved_signal({
            "signal": "BUY",
            "canonical_symbol": "QUOTEX:EURUSD_OTC",
            "market": "QUOTEX",
            "entry_price": 1.0800,
            "risk_token": raw_tok,
            "data_provenance": {"freshness_label": "UNAVAILABLE"},
        })
        assert s2 is False
        assert "quarantined" in r2.lower()

        # 4. ForexPaperTradingEngine rejects Quotex
        forex_eng = ForexPaperTradingEngine()
        s3, p3, r3 = forex_eng.open_position(
            symbol="QUOTEX:EURUSD_OTC",
            side="BUY",
            lots=0.1,
            risk_token=raw_tok,
        )
        assert s3 is False
        assert p3 is None
        assert "quarantined" in r3.lower()
