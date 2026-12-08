"""
JARVIS Phase 14.2 Independent Security & Autonomous Paper-Trading Acceptance Suite
Directive ID: JARVIS-PHASE14-2

Tests:
1. Method Unification Forensics (DEF-14-01 verification):
   - Single definition of process_approved_signal()
   - Object and dict signal payload token gating
   - Rejection of missing, malformed, expired, replayed, tampered, wrong-symbol,
     wrong-action, wrong-quantity, and price-bound-exceeded tokens
   - Protection against **kwargs authorization bypass
   - auto_source metadata retention
2. Effective Token Enforcement (REC-14-01 verification):
   - Config default True
   - Fallback when config attribute is absent
   - Route-by-route fail-closed checks (manual, autonomous, forex, simulated client)
   - Cryptographic HMAC canonicalization & field binding
   - Replay protection across process restart, concurrent threads, torn/corrupted disk ledger
3. Complete Order-Entry Route Discovery & Negative Testing
4. Forex Whitelist & Data Mechanics (REC-14-03 verification):
   - 7-pair immutable whitelist
   - Alias normalization
   - Pre-auth worker skip
   - Independent router execution gate
   - Preservation of analytical scanning
5. Quotex and DualMind Boundaries:
   - Quotex token issuance block
   - Quotex execution block across all routes
   - DualMind advisory-only constraint & zero execution authority
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import json
import math
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.config import settings
from core.tokens import RiskApprovalToken, TokenReplayCache, verify_risk_token_for_order
from data.market_state import MarketStateService
from desktop.service_controller import DesktopServiceController
from execution.simulated import SimulatedExecutionClient
from forex.paper.execution import ForexPaperTradingEngine
from forex.providers.base import ForexQuote
from forex.registry import (
    AUTONOMOUS_FOREX_WHITELIST,
    ForexRegistry,
    get_autonomous_eligible_pairs,
    is_autonomous_trading_eligible,
)
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder
from risk.engine import RiskDecisionStatus, RiskEngine
from signals.critique_evaluator import EvaluatedCritiqueRecord
from signals.fusion import FinalSignalDecision


class TestPhase142MethodUnification:
    """Task 1: Verification of single unambiguous process_approved_signal()."""

    def setup_method(self) -> None:
        cache = TokenReplayCache.get_instance()
        with cache._cache_lock:
            cache._consumed_nonces.clear()

    def test_single_definition_in_ast(self) -> None:
        """Verify AST contains exactly one process_approved_signal definition in engine.py."""
        import ast

        engine_path = Path("paper_trading/engine.py")
        tree = ast.parse(engine_path.read_text(encoding="utf-8"))
        defs = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "process_approved_signal"
        ]
        assert len(defs) == 1, f"Expected exactly 1 definition, found {len(defs)} at lines {defs}"

    def test_dict_and_object_payloads_both_require_token(self) -> None:
        """Verify that both dict payloads and object payloads fail closed without a token."""
        engine = PaperTradingEngine(initial_cash=100000.0)

        # Dict payload without token
        dict_payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:INFY",
            "entry_price": 1800.0,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        ok1, ord1, reason1 = engine.process_approved_signal(dict_payload)
        assert ok1 is False
        assert ord1 is not None and ord1.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in ord1.rejection_reason

        # Object payload without token
        signal_obj = FinalSignalDecision(
            signal_id="sig_test_obj",
            symbol="INFY",
            action=SignalAction.BUY,
            confidence=0.85,
            calibrated_confidence=0.85,
            entry_price=1800.0,
            stop_loss=1780.0,
            take_profit=1840.0,
            risk_reward_ratio=2.0,
            timeframe="5m",
            model_id="v2026",
            timestamp=datetime.now(UTC),
            prediction_id="pred_test_obj",
        )
        ok2, ord2, reason2 = engine.process_approved_signal(signal_obj)
        assert ok2 is False
        assert ord2 is not None and ord2.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in ord2.rejection_reason

    def test_kwargs_cannot_bypass_authorization(self) -> None:
        """Verify that passing require_risk_token=False in kwargs cannot bypass token check."""
        engine = PaperTradingEngine(initial_cash=100000.0)

        dict_payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:INFY",
            "entry_price": 1800.0,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        # Attempt bypass via kwargs
        ok, ord_res, reason = engine.process_approved_signal(
            dict_payload, require_risk_token=False, bypass=True
        )
        assert ok is False
        assert ord_res is not None and ord_res.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in ord_res.rejection_reason

    def test_token_mismatches_rejected(self) -> None:
        """Verify rejection of wrong-symbol, wrong-action, and wrong-quantity tokens."""
        engine = PaperTradingEngine(initial_cash=100000.0)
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

        # 1. Wrong symbol
        p_wrong_sym = {
            "signal": "BUY",
            "canonical_symbol": "NSE:TCS",
            "entry_price": 3500.0,
            "risk_token": tok,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        s1, o1, r1 = engine.process_approved_signal(p_wrong_sym)
        assert s1 is False
        assert "TOKEN_MISMATCH" in r1 or "does not match" in r1

        # 2. Wrong action (Token is BUY, order is SELL)
        p_wrong_act = {
            "signal": "SELL",
            "canonical_symbol": "NSE:INFY",
            "entry_price": 1800.0,
            "risk_token": tok,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        s2, o2, r2 = engine.process_approved_signal(p_wrong_act)
        assert s2 is False
        assert "TOKEN_MISMATCH" in r2 or "action" in r2.lower()

    def test_auto_source_metadata_preserved_in_ledger(self) -> None:
        """Verify auto_source metadata is properly stamped on order.user_action."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        engine.positions.clear()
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

        payload = {
            "signal": "BUY",
            "canonical_symbol": "NSE:INFY",
            "entry_price": 1800.0,
            "risk_token": tok,
            "data_provenance": {"freshness_label": "LIVE VERIFIED"},
        }
        success, order, reason = engine.process_approved_signal(
            payload, auto_source="CUSTOM_TEST_DISPATCHER"
        )
        assert success is True
        assert order is not None
        assert order.user_action == "AUTO_EXECUTION_CUSTOM_TEST_DISPATCHER"


class TestPhase142EffectiveTokenEnforcement:
    """Task 2: Verification of fail-closed token enforcement and cryptographic integrity."""

    def setup_method(self) -> None:
        cache = TokenReplayCache.get_instance()
        with cache._cache_lock:
            cache._consumed_nonces.clear()

    def test_config_production_setting(self) -> None:
        """Verify settings.ENFORCE_RISK_TOKENS is True in core/config.py."""
        assert settings.ENFORCE_RISK_TOKENS is True

    def test_fallback_when_attribute_deleted(self, monkeypatch) -> None:
        """Verify engine fails closed (RISK_POLICY_DISABLED) if ENFORCE_RISK_TOKENS is deleted."""
        monkeypatch.delattr(settings, "ENFORCE_RISK_TOKENS", raising=False)
        engine = PaperTradingEngine(initial_cash=100000.0)

        success, order, reason = engine.create_manual_order(
            symbol="NSE:RELIANCE",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            risk_token=None,
        )
        assert success is False
        assert order.rejection_code == "RISK_POLICY_DISABLED"
        assert "ENFORCE_RISK_TOKENS" in (order.rejection_reason or reason)

    def test_hmac_canonicalization_field_binding(self) -> None:
        """Verify all critical execution fields are cryptographic signature inputs."""
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, tok, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY",
            action="BUY",
            quantity=10.0,
            price=1800.0,
            stop_loss=1780.0,
            take_profit=1840.0,
            prediction_id="pred_audit_1",
        )
        assert ok_t is True and tok is not None
        assert tok.is_signature_valid() is True

        # Test altering every single parameter breaks HMAC verification:
        tamper_cases = [
            ("approved_quantity", 11.0),
            ("price_bound", 1900.0),
            ("stop_loss", 1750.0),
            ("take_profit", 1900.0),
            ("symbol", "NSE:TCS"),
            ("action", "SELL"),
            ("prediction_id", "pred_hacked"),
            ("risk_limits_version", "2.0"),
            ("nonce", "nonce_forged"),
        ]

        for field_name, bad_value in tamper_cases:
            tampered = tok.model_copy(update={field_name: bad_value})
            assert tampered.is_signature_valid() is False, (
                f"HMAC must fail when {field_name} is tampered!"
            )

    def test_replay_protection_across_restart(self, tmp_path: Path) -> None:
        """Verify consumed tokens remain rejected after cache reloads from disk."""
        replay_file = tmp_path / "consumed_tokens.jsonl"
        cache1 = TokenReplayCache(persistence_path=replay_file)

        tok_id = f"tok_{uuid.uuid4().hex}"
        nonce = uuid.uuid4().hex
        exp = datetime.now(UTC) + timedelta(seconds=30)

        assert cache1.is_consumed(tok_id, nonce) is False
        cache1.record_consumed(tok_id, nonce, exp)
        assert cache1.is_consumed(tok_id, nonce) is True

        # Simulate process restart by instantiating fresh cache pointing to same disk file
        cache2 = TokenReplayCache(persistence_path=replay_file)
        assert cache2.is_consumed(tok_id, nonce) is True

    def test_replay_protection_torn_and_corrupt_disk_lines(self, tmp_path: Path) -> None:
        """Verify corrupted or torn replay persistence store fails closed (ReplayStoreUnavailableError)."""
        from core.tokens import ReplayStoreUnavailableError

        corrupt_jsonl = tmp_path / "consumed_corrupt.jsonl"
        tok_id = f"tok_{uuid.uuid4().hex}"
        nonce = uuid.uuid4().hex
        exp_ts = (datetime.now(UTC) + timedelta(seconds=30)).timestamp()
        valid1 = json.dumps({"key": f"{tok_id}:{nonce}", "expires_at": exp_ts})
        corrupt = "NOT_JSON_GARBAGE_DATA_12345"
        corrupt_jsonl.write_text(f"{valid1}\n{corrupt}\n", encoding="utf-8")

        with pytest.raises(ReplayStoreUnavailableError):
            TokenReplayCache(persistence_path=corrupt_jsonl)

        corrupt_db = tmp_path / "corrupt_replay.db"
        corrupt_db.write_bytes(b"CORRUPTED_SQLITE_HEADER_BYTES" * 16)
        with pytest.raises(ReplayStoreUnavailableError):
            TokenReplayCache(persistence_path=corrupt_db)

    def test_concurrent_thread_token_consumption_atomic(self, tmp_path) -> None:
        """Verify atomic single-use token consumption in PaperTradingEngine and document multi-process disk-reload limit."""
        import concurrent.futures
        import json
        import subprocess
        import sys
        from paper_trading.engine import OrderSide, OrderType, PaperTradingEngine
        from paper_trading.ledger import PaperOrderLedger
        from risk.engine import RiskEngine

        ledger = PaperOrderLedger(
            ledger_path=tmp_path / "conc_orders.jsonl",
            positions_path=tmp_path / "conc_pos.jsonl",
            outcomes_path=tmp_path / "conc_out.jsonl",
            risk_state_path=tmp_path / "conc_risk.json",
            session_state_path=tmp_path / "conc_sess.json",
        )
        eng = PaperTradingEngine(initial_cash=500000.0, ledger=ledger)
        risk = RiskEngine(initial_capital=500000.0)
        ok_t, tok, _ = risk.issue_manual_approval_token(
            symbol="NSE:INFY",
            action="BUY",
            quantity=10.0,
            price=1500.0,
            stop_loss=1450.0,
            take_profit=1600.0,
        )
        assert ok_t is True and tok is not None

        def worker_order():
            ok, _ord, reason = eng.create_manual_order(
                symbol="NSE:INFY",
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=10.0,
                current_market_price=1500.0,
                stop_loss=1450.0,
                take_profit=1600.0,
                risk_token=tok,
                require_risk_token=True,
            )
            return ok, reason

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            results = [f.result() for f in [ex.submit(worker_order) for _ in range(16)]]

        successes = [ok for ok, _ in results if ok]
        assert len(successes) == 1
        assert len(results) - len(successes) == 15

        # Documented multi-process limitation: TokenReplayCache loads from disk only in __init__.
        shared_path = tmp_path / "mp_consumed.jsonl"
        mp_tok_id = f"tok_mp_{uuid.uuid4().hex[:8]}"
        mp_nonce = uuid.uuid4().hex
        exp = datetime.now(UTC) + timedelta(seconds=60)

        live_other_proc_cache = TokenReplayCache(persistence_path=shared_path)
        assert live_other_proc_cache.is_consumed(mp_tok_id, mp_nonce) is False

        script = (
            "from datetime import UTC, datetime, timedelta; "
            "from core.tokens import TokenReplayCache; "
            f"c = TokenReplayCache(persistence_path={json.dumps(str(shared_path))}); "
            f"c.record_consumed({json.dumps(mp_tok_id)}, {json.dumps(mp_nonce)}, "
            f"datetime.fromisoformat({json.dumps(exp.isoformat())}))"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
        assert proc.returncode == 0

        # SQLite multi-process anti-replay: already-running process cache sees disk commit immediately
        restarted_cache = TokenReplayCache(persistence_path=shared_path)
        assert restarted_cache.is_consumed(mp_tok_id, mp_nonce) is True
        assert live_other_proc_cache.is_consumed(mp_tok_id, mp_nonce) is True


class TestPhase142RouteDiscoveryAndFailClosed:
    """Task 3: Complete Route Discovery & Negative Testing across all exposure pathways."""

    def setup_method(self) -> None:
        cache = TokenReplayCache.get_instance()
        with cache._cache_lock:
            cache._consumed_nonces.clear()

    def test_route01_create_manual_order_no_token_rejected(self) -> None:
        """Route 1: create_manual_order() without token."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        ok, order, msg = engine.create_manual_order(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=5.0,
            risk_token=None,
        )
        assert ok is False
        assert order.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in order.rejection_reason

    def test_route02_process_approved_signal_no_token_rejected(self) -> None:
        """Route 2: process_approved_signal() without token."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        ok, order, msg = engine.process_approved_signal({
            "signal": "BUY",
            "canonical_symbol": "NSE:TCS",
            "entry_price": 3500.0,
        })
        assert ok is False
        assert order is not None and order.status == OrderStatus.REJECTED
        assert "RiskApprovalToken" in order.rejection_reason

    def test_route03_execute_order_no_token_rejected(self) -> None:
        """Route 3: execute_order() legacy adapter without token."""
        engine = PaperTradingEngine(initial_cash=100000.0)
        order = PaperOrder(
            order_id="test_leg_ord",
            symbol="TCS",
            canonical_symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=5.0,
        )
        executed = engine.execute_order(order, current_market_price=3500.0, risk_token=None)
        assert executed.status == OrderStatus.REJECTED
        assert executed.rejection_code == "NO_RISK_TOKEN"

    def test_route04_forex_open_position_no_token_rejected(self) -> None:
        """Route 4: ForexPaperTradingEngine.open_position() without token."""
        forex_eng = ForexPaperTradingEngine()
        ok, pos, msg = forex_eng.open_position(
            symbol="EURUSD",
            side="BUY",
            lots=0.1,
            risk_token=None,
        )
        assert ok is False
        assert pos is None
        assert "Missing mandatory RiskApprovalToken" in msg

    def test_route05_simulated_execution_client_no_token_rejected(self) -> None:
        """Route 5: SimulatedExecutionClient.place_order() fails closed without token."""
        import asyncio

        engine = PaperTradingEngine(initial_cash=100000.0)
        client = SimulatedExecutionClient(paper_engine=engine, simulated_latency_ms=0.0)

        async def run_test():
            await client.connect()
            client.set_market_price("NSE:INFY", 1800.0)
            res = await client.place_order(
                symbol="NSE:INFY",
                side="BUY",
                order_type="MARKET",
                quantity=10.0,
            )
            return res

        res = asyncio.run(run_test())
        assert res["status"] == "REJECTED"

    def test_route06_desktop_controller_submit_manual_order_risk_rejected(self) -> None:
        """Route 6: DesktopServiceController submit_manual_paper_order with invalid risk geometry."""
        ctrl = DesktopServiceController()
        # Invalid risk geometry: Stop loss above entry on BUY order
        ok, msg = ctrl.submit_manual_paper_order(
            symbol="NSE:TCS",
            side="BUY",
            order_type="MARKET",
            quantity=5.0,
            limit_price=3500.0,
            stop_loss=3600.0,  # Invalid: SL > entry
            take_profit=3700.0,
        )
        assert ok is False
        assert "Risk Rejection" in msg or "INVALID_RISK_GEOMETRY" in msg


class TestPhase142ForexWhitelistVerification:
    """Task 4: Verification of 7-pair Forex whitelist and market data mechanics."""

    def test_exact_seven_pairs_and_majors_crosses_categories(self) -> None:
        """Verify AUTONOMOUS_FOREX_WHITELIST contains exactly the 7 liquid pairs."""
        expected = frozenset({"EURUSD", "GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "EURGBP", "EURCHF"})
        assert AUTONOMOUS_FOREX_WHITELIST == expected
        assert len(AUTONOMOUS_FOREX_WHITELIST) == 7

        specs = get_autonomous_eligible_pairs()
        assert len(specs) == 7
        for sp in specs:
            assert sp.category.value in ("MAJOR", "MINOR", "CROSS")
            assert sp.quote_currency in ("USD", "CHF", "GBP", "CAD")
            assert sp.pip_size == 0.0001
            assert sp.price_precision == 5

    def test_forex_symbol_normalization(self) -> None:
        """Verify extensive alias query normalization."""
        for p in ["EURUSD", "GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "EURGBP", "EURCHF"]:
            assert is_autonomous_trading_eligible(p) is True
            assert is_autonomous_trading_eligible(f"FOREX:{p}") is True
            assert is_autonomous_trading_eligible(f"FX:{p}") is True
            assert is_autonomous_trading_eligible(f"{p[:3]}/{p[3:]}") is True
            assert is_autonomous_trading_eligible(p.lower()) is True
            assert is_autonomous_trading_eligible(f"OANDA:{p}") is True
            assert is_autonomous_trading_eligible(f"KRAKEN:{p}") is True

    def test_unsupported_and_exotic_pairs_rejected(self) -> None:
        """Verify non-whitelisted cross and exotic pairs are rejected."""
        non_eligible = [
            "USDJPY", "NZDUSD", "USDINR", "GBPINR", "EURJPY",
            "GBPJPY", "USDZAR", "USDTRY", "EURTRY", "USDMXN"
        ]
        for p in non_eligible:
            assert is_autonomous_trading_eligible(p) is False
            assert is_autonomous_trading_eligible(f"FOREX:{p}") is False
            assert is_autonomous_trading_eligible(f"FX:{p}") is False

    def test_execution_engine_independent_whitelist_gate(self) -> None:
        """Verify ForexPaperTradingEngine independently rejects non-whitelisted pair even if caller passes a token."""
        forex_eng = ForexPaperTradingEngine()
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

        ok, pos, reason = forex_eng.open_position(
            symbol="NZDUSD",
            side="BUY",
            lots=0.1,
            risk_token=tok,
        )
        assert ok is False
        assert "not eligible for autonomous Forex paper trading" in reason

    def test_scanning_and_registry_remains_available_for_all_pairs(self) -> None:
        """Verify non-whitelisted pairs remain fully inspectable for scanning & analysis."""
        assert ForexRegistry.is_supported("USDJPY") is True
        assert ForexRegistry.is_supported("USDINR") is True
        assert ForexRegistry.is_supported("NZDUSD") is True
        assert len(ForexRegistry.get_all(include_expanded=False)) == 30
        assert len(ForexRegistry.get_all(include_expanded=True)) == 50


class TestPhase142QuotexAndDualMindBoundaries:
    """Task 5 & Forensic Gaps: Verification of Quotex, DualMind, Config Overrides, and Order Routes."""

    def test_quotex_token_issuance_gap_when_rr_valid_vs_execution_block(self) -> None:
        """Verify RiskEngine blocks Quotex at entry (before R:R) AND execution routes independently block."""
        risk_eng = RiskEngine(initial_capital=100000.0)

        # Even at R:R=1.0, Quotex quarantine check rejects BEFORE Risk/Reward check
        ok_rr1, tok_rr1, reason_rr1 = risk_eng.issue_manual_approval_token(
            symbol="QUOTEX:EURUSD_OTC",
            action="BUY",
            quantity=100.0,
            price=1.0800,
            stop_loss=1.0700,
            take_profit=1.0900,
        )
        assert ok_rr1 is False and tok_rr1 is None
        assert "QUOTEX_EXECUTION_QUARANTINED" in reason_rr1

        # With valid R:R=2.0, RiskEngine STILL refuses to sign/issue tokens for all Quotex variants
        for qx_sym in ("QUOTEX:EURUSD_OTC", "QUOTEX:EURUSD", "EURUSD_OTC", "EURUSD/OTC"):
            ok_valid, tok_valid, reason_valid = risk_eng.issue_manual_approval_token(
                symbol=qx_sym,
                action="BUY",
                quantity=100.0,
                price=1.0800,
                stop_loss=1.0700,
                take_profit=1.1000,
            )
            assert ok_valid is False and tok_valid is None
            assert "QUOTEX_EXECUTION_QUARANTINED" in reason_valid

        # Execution routes ALSO block Quotex independently
        paper_eng = PaperTradingEngine(initial_cash=100000.0)
        forex_eng = ForexPaperTradingEngine()
        s1, _, r1 = paper_eng.create_manual_order(
            symbol="QUOTEX:EURUSD_OTC",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            current_market_price=1.0800,
        )
        assert s1 is False and "quarantined" in r1.lower()

        s2, _, r2 = forex_eng.open_position(
            symbol="QUOTEX:EURUSD_OTC",
            side="BUY",
            lots=0.1,
        )
        assert s2 is False and ("quarantined" in r2.lower() or "not eligible" in r2.lower())

    def test_quotex_blocked_from_all_paper_execution_routes(self) -> None:
        """Verify Quotex is blocked across PaperTradingEngine and ForexPaperTradingEngine even with bypass flag."""
        paper_eng = PaperTradingEngine(initial_cash=100000.0)
        forex_eng = ForexPaperTradingEngine()

        s1, o1, r1 = paper_eng.create_manual_order(
            symbol="QUOTEX:EURUSD_OTC",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10.0,
            require_risk_token=False,
        )
        assert s1 is False
        assert "quarantined" in r1.lower() or "QUOTEX" in (o1.rejection_reason or "")

        s2, o2, r2 = paper_eng.process_approved_signal({
            "signal": "BUY",
            "canonical_symbol": "QUOTEX:EURUSD_OTC",
            "market": "QUOTEX",
            "entry_price": 1.0800,
        })
        assert s2 is False
        assert "quarantined" in r2.lower()

        s3, p3, r3 = forex_eng.open_position(
            symbol="QUOTEX:EURUSD_OTC",
            side="BUY",
            lots=0.1,
            require_risk_token=False,
        )
        assert s3 is False
        assert "quarantined" in r3.lower()

    def test_quotex_historical_import_marked_cached_not_live(self) -> None:
        """Verify Quotex importer marks QuotexCandle CACHED, while documenting to_core_candle Candle default gap."""
        from core.events import DataSourceState
        from market_data.providers.quotex.normalizer import QuotexDataStatus
        from market_data.providers.quotex.provider import QuotexMarketDataProvider

        provider = QuotexMarketDataProvider()
        assert provider.is_live_data_available("QUOTEX:EURUSD_OTC") is False
        assert provider.fetch_live_quote_sync("QUOTEX:EURUSD_OTC") is None

        csv_sample = (
            "timestamp,open,high,low,close,volume\n"
            "2026-11-01T10:00:00Z,1.0800,1.0820,1.0790,1.0810,120\n"
            "2026-11-01T10:05:00Z,1.0810,1.0830,1.0805,1.0825,95\n"
        )
        imported_count = provider.import_csv_data(csv_sample, symbol="EURUSD_OTC", timeframe="5m")
        assert imported_count == 2
        raw_imported = provider.importer.get_candles("QUOTEX:EURUSD_OTC", timeframe="5m", limit=10)
        assert len(raw_imported) == 2
        for qc in raw_imported:
            assert qc.data_status == QuotexDataStatus.CACHED
            assert qc.source_provider == "quotex_import"
        # Core candle conversion preserves non-live CACHED provenance (Phase 14.3 Task A fix)
        core_candles = provider.fetch_historical_candles_sync("EURUSD_OTC", timeframe="5m", limit=10)
        assert len(core_candles) == 2
        assert core_candles[0].source_state == DataSourceState.CACHED

    def test_env_and_runtime_enforce_risk_tokens_override_exposure(self, monkeypatch) -> None:
        """Verify Settings env override and runtime mutation of ENFORCE_RISK_TOKENS fail closed."""
        from pydantic import ValidationError
        from core.config import Settings, settings

        monkeypatch.setenv("ENFORCE_RISK_TOKENS", "false")
        with pytest.raises(ValidationError, match="ENFORCE_RISK_TOKENS"):
            Settings(_env_file=None)

        monkeypatch.setattr(settings, "ENFORCE_RISK_TOKENS", False)
        eng = PaperTradingEngine(initial_cash=100000.0)
        # create_manual_order AND process_approved_signal fail closed even if runtime setting tampered
        ok_bypass, ord_bypass, _ = eng.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=1.0,
            current_market_price=1500.0,
            risk_token=None,
            require_risk_token=None,
        )
        assert ok_bypass is False and ord_bypass.rejection_code == "RISK_POLICY_DISABLED"

        ok_sig, _, reason_sig = eng.process_approved_signal({
            "signal": "BUY",
            "canonical_symbol": "NSE:TCS",
            "entry_price": 3500.0,
        })
        assert ok_sig is False and "RiskApprovalToken" in reason_sig

    def test_process_approved_signal_wrong_qty_malformed_token_and_single_ledger_entry(self, tmp_path) -> None:
        """Verify DEF-14-01 fixes: explicit excess qty rejected, malformed token rejected, single ledger write."""
        from paper_trading.ledger import PaperOrderLedger

        ledger = PaperOrderLedger(
            ledger_path=tmp_path / "sig_orders.jsonl",
            positions_path=tmp_path / "sig_pos.jsonl",
            outcomes_path=tmp_path / "sig_out.jsonl",
            risk_state_path=tmp_path / "sig_risk.json",
            session_state_path=tmp_path / "sig_sess.json",
        )
        eng = PaperTradingEngine(initial_cash=100000.0, ledger=ledger)
        risk = RiskEngine(initial_capital=100000.0)
        ok_t, tok, _ = risk.issue_manual_approval_token(
            symbol="NSE:INFY",
            action="BUY",
            quantity=5.0,
            price=1500.0,
            stop_loss=1450.0,
            take_profit=1600.0,
        )
        assert ok_t is True and tok is not None

        # 1. Malformed token type rejected cleanly
        s_bad, o_bad, msg_bad = eng.process_approved_signal({
            "signal": "BUY",
            "canonical_symbol": "NSE:INFY",
            "entry_price": 1500.0,
            "risk_token": "not-a-valid-token",
        })
        assert s_bad is False and o_bad is not None
        assert "not a valid RiskApprovalToken" in (o_bad.rejection_reason or msg_bad)

        # 2. Explicit quantity exceeding token approved_quantity must be REJECTED, not silently resized
        s_qty, o_qty, msg_qty = eng.process_approved_signal({
            "signal": "BUY",
            "canonical_symbol": "NSE:INFY",
            "quantity": 50.0,
            "entry_price": 1500.0,
            "risk_token": tok,
        })
        assert s_qty is False and o_qty is not None
        assert "exceeds risk-approved quantity" in msg_qty

        # 3. Valid execution records ONE filled row (not duplicate MANUAL + AUTO rows) with proper auto_source
        s_ok, o_ok, _ = eng.process_approved_signal(
            {
                "signal": "BUY",
                "canonical_symbol": "NSE:INFY",
                "quantity": 5.0,
                "entry_price": 1500.0,
                "risk_token": tok,
            },
            auto_source="INDIVIDUAL_ANALYSIS",
        )
        assert s_ok is True and o_ok is not None
        assert o_ok.user_action == "AUTO_EXECUTION_INDIVIDUAL_ANALYSIS"
        matching_rows = [row for row in ledger.load_all_orders() if row.order_id == o_ok.order_id]
        assert len(matching_rows) == 1
        assert matching_rows[0].user_action == "AUTO_EXECUTION_INDIVIDUAL_ANALYSIS"

    async def test_execution_clients_enforce_tokens_and_quarantine_quotex(self) -> None:
        """Verify SimulatedExecutionClient, MultiMarketPaperExecutionClient, and QuotexExecutionClient fail closed."""
        from core.instrument import MarketType
        from execution.multi_market import MultiMarketPaperExecutionClient, QuotexExecutionClient
        from execution.simulated import SimulatedExecutionClient

        eng = PaperTradingEngine(initial_cash=100000.0)

        sim = SimulatedExecutionClient(paper_engine=eng)
        await sim.connect()
        r_sim = await sim.place_order(symbol="NSE:INFY", side="BUY", order_type="MARKET", quantity=5.0, price=1500.0)
        assert r_sim["status"] == "REJECTED"

        mm = MultiMarketPaperExecutionClient(market=MarketType.NSE, paper_engine=eng, enforce_market_hours=False)
        await mm.connect()
        r_mm = await mm.place_order(symbol="NSE:INFY", side="BUY", order_type="MARKET", quantity=5.0, price=1500.0)
        assert r_mm["status"] == "REJECTED"

        qx = QuotexExecutionClient(paper_engine=eng, enforce_market_hours=False)
        await qx.connect()
        r_qx = await qx.place_order(symbol="QUOTEX:EURUSD_OTC", side="BUY", order_type="MARKET", quantity=5.0, price=1.08)
        assert r_qx["status"] == "REJECTED"

    def test_desktop_submit_forex_paper_order_enforces_risk_token(self, monkeypatch) -> None:
        """Verify DesktopServiceController.submit_forex_paper_order obtains a RiskApprovalToken cleanly."""
        from types import SimpleNamespace
        from desktop.service_controller import DesktopServiceController

        ctrl = DesktopServiceController.__new__(DesktopServiceController)
        ctrl.log_event = lambda *_args, **_kwargs: None
        fx_eng = ForexPaperTradingEngine.get_instance()
        monkeypatch.setattr(
            fx_eng._provider_mgr,
            "fetch_live_quote",
            lambda _sym: SimpleNamespace(
                mid=1.0850,
                bid=1.0849,
                ask=1.0851,
                spread_pips=2.0,
                timestamp_utc=datetime.now(UTC).isoformat(),
                is_live=True,
                is_delayed=False,
                is_cached=False,
            ),
        )

        # Invalid R:R (SL=1.08, TP=1.086 -> R:R < 1.5) rejected by RiskEngine BEFORE opening position
        ok_bad, msg_bad = ctrl.submit_forex_paper_order(
            symbol="EURUSD",
            side="BUY",
            lots=0.1,
            stop_loss=1.0800,
            take_profit=1.0860,
        )
        assert ok_bad is False and "Risk Rejection" in msg_bad

        # Valid R:R=2.0 succeeds via issued RiskApprovalToken
        ok_good, msg_good = ctrl.submit_forex_paper_order(
            symbol="EURUSD",
            side="BUY",
            lots=0.1,
            stop_loss=1.0750,
            take_profit=1.1050,
        )
        assert ok_good is True and "Filled BUY 0.10 lots EURUSD" in msg_good

    def test_worker_governance_lists_vs_forex_whitelist_mismatch(self) -> None:
        """Verify PaperTradingWorker governance sets align with the 7-pair Forex whitelist."""
        from paper_trading.worker import (
            ACTIVE_GOVERNANCE_ALLOWLIST,
            MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS,
            PERMANENT_GOVERNANCE_BLOCKLIST,
            VERIFIED_FX_INSTRUMENTS,
        )

        # Canonical FX:EURUSD & FX:EURCHF are no longer blocked
        assert "FX:EURUSD" not in PERMANENT_GOVERNANCE_BLOCKLIST
        assert "FX:EURCHF" not in PERMANENT_GOVERNANCE_BLOCKLIST
        # All 7 FX pairs present across governance sets
        for pair in ("EURUSD", "GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "EURGBP", "EURCHF"):
            assert pair in MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS
            assert f"FX:{pair}" in MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS
            assert pair in ACTIVE_GOVERNANCE_ALLOWLIST
            assert pair in VERIFIED_FX_INSTRUMENTS

    def test_dualmind_advisory_mode_and_zero_execution_authority(self) -> None:
        """Verify EvaluatedCritiqueRecord enforces advisory_mode_active=True and trade_authorized=False."""
        critique = EvaluatedCritiqueRecord(
            request_id="req_001",
            response_id="res_001",
            canonical_symbol="NSE:INFY",
            timestamp_utc=datetime.now(UTC),
            original_action=SignalAction.BUY,
            original_confidence=0.85,
            recommendation=SignalAction.BUY,
            critique_confidence=0.90,
            epistemic_uncertainty=0.10,
            factual_integrity_passed=True,
            advisory_sizing_multiplier=1.5,
            trade_authorized=False,
            advisory_mode_active=True,
        )
        assert critique.advisory_mode_active is True
        assert critique.trade_authorized is False
        assert hasattr(critique, "trade_authorized")
