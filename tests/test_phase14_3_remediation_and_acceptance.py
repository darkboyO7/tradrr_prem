"""Phase 14.3 Critical Financial Safety, Autonomous Execution & Acceptance Test Suite.

Independently verifies all remediation requirements across Tasks A-E:
- Task A: Fail-closed Quotex/OTC/Binary quarantine BEFORE token issuance + CACHED provenance.
- Task B: Unified 7-pair Forex governance, Worker->RiskEngine->ForexPaperTradingEngine routing,
          canonical BASE_CURRENCY_UNITS unit contract, partial/full exit, restart recovery,
          and fail-closed FX feed-quality gates (spread, freshness, skew, 0-vol bar, discrepancy).
- Task C: Non-overridable ENFORCE_RISK_TOKENS, removal of token bypasses, canonical identity
          without prefix stripping, managed HMAC secret + key rotation, SQLite BEGIN IMMEDIATE
          multi-process anti-replay & crash/corruption fail-closed durability, execute_order lock,
          and IsolatedPaperResearchSimulator path isolation.
- Task D: AlgoEngine truthful partial/rejected/failed/timeout/reconciliation & duplicate algo_id.
- Safety Flags: ENABLE_AUTONOMOUS_PAPER_TRADING=False & ENABLE_LIVE_TRADING=False.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import sqlite3
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from core.config import Settings, settings
from core.events import DataSourceState
from core.instrument import MarketType
from core.symbol_resolver import SymbolResolver
from core.tokens import (
    ReplayStoreUnavailableError,
    RiskApprovalToken,
    RiskSecretError,
    TokenReplayCache,
    canonicalize_token_symbol,
    get_session_risk_secret,
    is_quarantined_symbol,
    verify_risk_token_for_order,
    write_managed_risk_secret_file,
)
from data.contracts.forex_contract import APPROVED_FX_SYMBOLS, PERMANENT_BLOCKLIST, ForexCandleContractV1, PriceBasis
from execution.algo import AlgoEngine
from execution.base import BaseExecutionClient
from execution.multi_market import MultiMarketPaperExecutionClient, QuotexExecutionClient
from execution.simulated import SimulatedExecutionClient
from forex.paper.execution import ForexPaperTradingEngine
from forex.providers.base import ForexQuote
from forex.providers.manager import ForexProviderManager, validate_forex_quote_for_execution
from forex.registry import ForexRegistry
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus
from market_data.providers.quotex.normalizer import QuotexNormalizer
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder
from paper_trading.research_adapter import IsolatedPaperResearchSimulator
from paper_trading.worker import (
    ACTIVE_GOVERNANCE_ALLOWLIST,
    MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS,
    PERMANENT_GOVERNANCE_BLOCKLIST,
    VERIFIED_FX_INSTRUMENTS,
    PaperTradingWorker,
)
from risk.engine import RiskDecisionStatus, RiskEngine
from signals.fusion import FinalSignalDecision

SEVEN_FX_PAIRS = ("EURUSD", "GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "EURGBP", "EURCHF")


def _make_signal(
    symbol: str,
    action: SignalAction = SignalAction.BUY,
    price: float = 1.0850,
    sl: float = 1.0800,
    tp: float = 1.0950,
) -> FinalSignalDecision:
    rr = round(abs(tp - price) / abs(price - sl), 2)
    return FinalSignalDecision(
        signal_id=f"sig_{uuid.uuid4().hex[:8]}",
        symbol=symbol,
        action=action,
        confidence=0.88,
        calibrated_confidence=0.88,
        entry_price=price,
        stop_loss=sl,
        take_profit=tp,
        risk_reward_ratio=rr,
        timeframe="5m",
        model_id="TEST_PHASE14_3",
        timestamp=datetime.now(UTC),
        prediction_id=f"pred_{uuid.uuid4().hex[:8]}",
    )


def _fresh_fx_quote(
    symbol: str,
    mid: float = 1.0850,
    spread_pips: float = 1.6,
    *,
    is_live: bool = True,
    is_delayed: bool = False,
    is_cached: bool = False,
    age_seconds: float = 0.0,
    timestamp_utc: str | None = None,
    cross_provider_discrepancy_pips: float | None = None,
) -> ForexQuote:
    spec = ForexRegistry.get(symbol)
    assert spec is not None
    half = (spread_pips * spec.pip_size) / 2.0
    bid = round(mid - half, spec.price_precision)
    ask = round(mid + half, spec.price_precision)
    ts_dt = datetime.now(UTC) - timedelta(seconds=age_seconds)
    ts_str = ts_dt.isoformat() if timestamp_utc is None else timestamp_utc
    return ForexQuote(
        symbol=spec.symbol,
        canonical_symbol=spec.canonical_symbol,
        provider="MOCK_FX_FEED",
        timestamp_utc=ts_str,
        received_at_utc=datetime.now(UTC).isoformat(),
        bid=bid,
        ask=ask,
        mid=mid,
        spread=round(ask - bid, spec.price_precision),
        spread_pips=spread_pips,
        is_live=is_live,
        timestamp_source="EXCHANGE",
        is_delayed=is_delayed,
        is_cached=is_cached,
        cross_provider_discrepancy_pips=cross_provider_discrepancy_pips,
    )


# =============================================================================
# TASK A: QUOTEX QUARANTINE BEFORE TOKEN ISSUANCE & TRUTHFUL PROVENANCE
# =============================================================================


class TestTaskAQuotexQuarantineAndProvenance:
    @pytest.mark.parametrize(
        "qx_symbol",
        [
            "QUOTEX:EURUSD_OTC",
            "QUOTEX:EURUSD",
            "EURUSD_OTC",
            "EURUSD/OTC",
            "QUOTEX:MSFT_OTC",
            "QUOTEX:BTCUSD_QX",
            "BTCUSD_QX",
            "otc:EURUSD",
            "binary:GBPUSD",
        ],
    )
    def test_risk_engine_blocks_all_quotex_variants_before_token_signing(self, qx_symbol: str) -> None:
        """All canonical, aliased, OTC, and synthetic Quotex symbols fail before signing."""
        blocked, _ = is_quarantined_symbol(qx_symbol)
        assert blocked is True

        risk_eng = RiskEngine(initial_capital=100000.0)
        sig = _make_signal(qx_symbol, SignalAction.BUY, price=1.0800, sl=1.0700, tp=1.1050)
        dec = risk_eng.evaluate_trade(sig, requested_quantity=100.0)
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.rejection_code == "QUOTEX_EXECUTION_QUARANTINED"
        assert dec.approval_token is None

        ok_m, tok_m, msg_m = risk_eng.issue_manual_approval_token(
            symbol=qx_symbol, action="BUY", quantity=100.0, price=1.0800, stop_loss=1.0700, take_profit=1.1050
        )
        assert ok_m is False
        assert tok_m is None
        assert "QUOTEX_EXECUTION_QUARANTINED" in msg_m

    def test_quotex_rejected_across_all_execution_engines(self) -> None:
        paper_eng = PaperTradingEngine(initial_cash=100000.0)
        fx_eng = ForexPaperTradingEngine()

        for sym in ("QUOTEX:EURUSD_OTC", "EURUSD/OTC", "BTCUSD_QX"):
            ok_c, ord_c, _ = paper_eng.create_manual_order(
                symbol=sym, side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=5.0, current_market_price=1.08
            )
            assert ok_c is False and ord_c is not None and ord_c.status == OrderStatus.REJECTED

            ok_s, ord_s, msg_s = paper_eng.process_approved_signal(
                {"signal": "BUY", "canonical_symbol": sym, "entry_price": 1.08}
            )
            assert ok_s is False and (ord_s is None or ord_s.status == OrderStatus.REJECTED)
            assert "quarantined" in msg_s.lower() or "QUOTEX" in msg_s.upper()

            direct_ord = PaperOrder(
                order_id=f"dir_{uuid.uuid4().hex[:6]}",
                symbol=sym,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=5.0,
            )
            res_ex = paper_eng.execute_order(direct_ord, current_market_price=1.08)
            assert res_ex.status == OrderStatus.REJECTED
            assert res_ex.rejection_code == "QUOTEX_EXECUTION_QUARANTINED"

            ok_fx, _, msg_fx = fx_eng.open_position(symbol=sym, side="BUY", lots=0.1)
            assert ok_fx is False and "QUOTEX_EXECUTION_QUARANTINED" in msg_fx

    def test_quotex_to_core_candle_preserves_cached_provenance_and_metadata(self) -> None:
        ts = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
        qc = QuotexCandle(
            symbol="QUOTEX:EURUSD_OTC",
            timeframe="5m",
            timestamp_utc=ts,
            open=1.0810,
            high=1.0825,
            low=1.0805,
            close=1.0820,
            volume=150.0,
            data_status=QuotexDataStatus.CACHED,
            source_provider="quotex_csv_import",
        )
        candle = QuotexNormalizer.to_core_candle(qc)
        assert candle.source_state == DataSourceState.CACHED
        assert candle.source_state != DataSourceState.LIVE_VERIFIED
        assert candle.source_provider == "quotex_csv_import"
        assert candle.source_interval == "5m"
        assert candle.timestamp == ts
        assert candle.is_closed is True


# =============================================================================
# TASK B: UNIFIED 7-PAIR FOREX CONTRACT, ROUTING, FEED GATES & LIFECYCLE
# =============================================================================


class TestTaskBForexUnificationAndFeedQuality:
    def test_seven_pair_governance_alignment_and_canonical_aliases(self) -> None:
        assert APPROVED_FX_SYMBOLS == frozenset(SEVEN_FX_PAIRS)
        assert "FX:EURUSD" not in PERMANENT_GOVERNANCE_BLOCKLIST
        assert "FX:EURCHF" not in PERMANENT_GOVERNANCE_BLOCKLIST
        assert "EURCAD" in PERMANENT_BLOCKLIST and "EURAUD" in PERMANENT_BLOCKLIST

        for pair in SEVEN_FX_PAIRS:
            assert pair in MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS
            assert f"FX:{pair}" in MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS
            assert f"FOREX:{pair}" in MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS
            assert pair in ACTIVE_GOVERNANCE_ALLOWLIST
            assert pair in VERIFIED_FX_INSTRUMENTS

            fx_inst = SymbolResolver.resolve(f"FX:{pair}")
            forex_inst = SymbolResolver.resolve(f"FOREX:{pair}")
            bare_inst = SymbolResolver.resolve(pair)
            assert fx_inst is not None and forex_inst is not None and bare_inst is not None
            assert fx_inst.canonical_symbol == forex_inst.canonical_symbol == bare_inst.canonical_symbol
            assert fx_inst.lot_size == forex_inst.lot_size == 1000.0

    def test_fx_unit_contract_consistency_across_lot_sizes_and_non_usd_pairs(self) -> None:
        risk_eng = RiskEngine(initial_capital=100000.0)
        for pair, px in [
            ("EURUSD", 1.0850),
            ("GBPUSD", 1.2700),
            ("USDCHF", 0.8800),
            ("AUDUSD", 0.6500),
            ("USDCAD", 1.3800),
            ("EURGBP", 0.8500),
            ("EURCHF", 0.9400),
        ]:
            spec = ForexRegistry.get(pair)
            assert spec is not None
            assert spec.lots_to_units(0.01) == 1000.0
            assert spec.lots_to_units(0.10) == 10000.0
            assert spec.lots_to_units(1.00) == 100000.0

            ok_t, tok, msg_t = risk_eng.issue_manual_approval_token(
                symbol=f"FOREX:{pair}",
                action="BUY",
                quantity=1000.0,
                price=px,
                stop_loss=round(px - 0.0050, 5),
                take_profit=round(px + 0.0100, 5),
            )
            assert ok_t is True and tok is not None, f"{pair}: {msg_t}"
            assert tok.symbol == f"FX:{pair}"
            assert tok.approved_quantity == 1000.0

        # Non-USD USDCHF explicit 26,000 units = $26,000 USD > $25,000 (25% cap) -> must reject!
        sig_chf = _make_signal("FX:USDCHF", SignalAction.BUY, price=0.8800, sl=0.8750, tp=0.8900)
        dec_chf = risk_eng.evaluate_trade(sig_chf, requested_quantity=26000.0)
        assert dec_chf.status == RiskDecisionStatus.REJECTED
        assert dec_chf.rejection_code == "EXPOSURE_LIMIT_SINGLE_ASSET"

    def test_feed_quality_gate_rejects_bad_quotes_and_preserves_timestamp_source(self) -> None:
        spec = ForexRegistry.get("EURUSD")
        assert spec is not None

        # Unavailable
        ok, code, _ = validate_forex_quote_for_execution(None, spec)
        assert not ok and code == "FX_QUOTE_UNAVAILABLE"

        # Missing timestamp
        ok, code, _ = validate_forex_quote_for_execution(
            SimpleNamespace(mid=1.085, bid=1.0849, ask=1.0851, is_live=True), spec
        )
        assert not ok and code == "FX_MISSING_QUOTE_TIMESTAMP"

        # Inverted bid > ask
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD", mid=1.085, spread_pips=-2.0), spec
        )
        assert not ok and code == "FX_INVALID_BID_ASK"

        # Delayed / non-live quote
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD", is_live=False, is_delayed=True), spec
        )
        assert not ok and code == "FX_NON_LIVE_QUOTE"

        # Stale quote (> 300s)
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD", age_seconds=450.0), spec
        )
        assert not ok and code == "FX_STALE_QUOTE"

        # Future clock skew (> 30s)
        future_ts = (datetime.now(UTC) + timedelta(seconds=90)).isoformat()
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD", timestamp_utc=future_ts), spec
        )
        assert not ok and code == "FX_FUTURE_QUOTE_TIMESTAMP"

        # Excessive spread (25 pips)
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD", spread_pips=25.0), spec
        )
        assert not ok and code == "FX_EXCESSIVE_SPREAD"

        # Cross-provider discrepancy >= 5.0 pips
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD", cross_provider_discrepancy_pips=6.5), spec
        )
        assert not ok and code == "FX_PROVIDER_DISCREPANCY"

        # Zero-volume intraday 5m bar
        now_dt = datetime.now(UTC)
        zero_vol_bars = [
            ForexCandleContractV1(
                schema_version="FX-DATA-CONTRACT-v1.0.0",
                symbol="EURUSD",
                provider="KRAKEN",
                native_interval="5m",
                price_basis=PriceBasis.MID,
                timestamp_utc=(now_dt - timedelta(minutes=10)).isoformat(),
                retrieved_at_utc=now_dt.isoformat(),
                open=1.084,
                high=1.086,
                low=1.083,
                close=1.085,
                volume=100.0,
                is_closed=True,
            ),
            ForexCandleContractV1(
                schema_version="FX-DATA-CONTRACT-v1.0.0",
                symbol="EURUSD",
                provider="KRAKEN",
                native_interval="5m",
                price_basis=PriceBasis.MID,
                timestamp_utc=(now_dt - timedelta(minutes=5)).isoformat(),
                retrieved_at_utc=now_dt.isoformat(),
                open=1.085,
                high=1.085,
                low=1.085,
                close=1.085,
                volume=0.0,
                is_closed=True,
            ),
        ]
        ok, code, _ = validate_forex_quote_for_execution(
            _fresh_fx_quote("EURUSD"), spec, recent_candles=zero_vol_bars
        )
        assert not ok and code == "FX_ZERO_VOLUME_INTRADAY_BAR"

        # Kraken and TradingView timestamp provenance checks (mocked HTTP responses)
        from forex.providers.kraken_provider import KrakenForexProvider
        from forex.providers.tradingview_provider import TradingViewForexScannerProvider

        k_prov = KrakenForexProvider()
        k_prov._session = SimpleNamespace(
            get=lambda *_a, **_kw: SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "error": [],
                    "result": {
                        "EURUSD": {
                            "a": ["1.08520", "1", "1"],
                            "b": ["1.08500", "1", "1"],
                            "c": ["1.08510", "1"],
                            "v": ["10", "250"],
                        }
                    },
                },
            )
        )
        kq = k_prov.fetch_live_quote("EURUSD")
        assert kq is not None and kq.timestamp_source == "LOCAL_POLL_CLOCK" and kq.is_live is True

        tv_prov = TradingViewForexScannerProvider()
        tv_prov._session = SimpleNamespace(
            post=lambda *_a, **_kw: SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "data": [{"d": [1.0851, 1.0850, 1.0852, 0.01, "delayed_streaming", "EUR/USD", 1763632800]}]
                },
            )
        )
        tvq = tv_prov.fetch_live_quote("EURUSD")
        assert tvq is not None and tvq.timestamp_source == "EXCHANGE"
        assert tvq.is_delayed is True and tvq.is_live is False

        # Live ForexPaperTradingEngine.open_position blocks when cross-provider discrepancy >= 5 pips
        fx_eng = ForexPaperTradingEngine(
            positions_file=Path(settings.RISK_TOKEN_REPLAY_DB_PATH).parent / "fx_disc_pos.json",
            orders_ledger_file=Path(settings.RISK_TOKEN_REPLAY_DB_PATH).parent / "fx_disc_led.jsonl",
            account_state_path=Path(settings.RISK_TOKEN_REPLAY_DB_PATH).parent / "fx_disc_acc.json",
        )
        fx_eng._provider_mgr.fetch_live_quote = lambda s: _fresh_fx_quote(s, mid=1.0850)
        fx_eng._provider_mgr.check_cross_provider_discrepancy = lambda s: {
            "symbol": s,
            "delta_pips": 8.4,
            "has_anomaly": True,
        }
        tok_fx = RiskApprovalToken(
            symbol="FX:EURUSD", action="BUY", approved_quantity=1000.0, price_bound=1.0950, stop_loss=1.0800, take_profit=1.0950
        ).sign()
        ok_disc, _, msg_disc = fx_eng.open_position(symbol="EURUSD", side="BUY", lots=0.01, risk_token=tok_fx)
        assert ok_disc is False and "FX_PROVIDER_DISCREPANCY" in msg_disc

    @pytest.mark.parametrize("lot_size,expected_units", [(0.01, 1000.0), (0.10, 10000.0), (1.00, 100000.0)])
    def test_forex_lot_sizes_partial_full_exit_and_restart_recovery(
        self, tmp_path: Path, monkeypatch, lot_size: float, expected_units: float
    ) -> None:
        pos_file = tmp_path / "fx_pos.json"
        led_file = tmp_path / "fx_led.jsonl"
        acc_file = tmp_path / "fx_acc.json"

        fx_eng = ForexPaperTradingEngine(
            positions_file=pos_file,
            orders_ledger_file=led_file,
            account_state_path=acc_file,
        )
        monkeypatch.setattr(fx_eng._provider_mgr, "fetch_live_quote", lambda s: _fresh_fx_quote(s, mid=1.0850))

        risk_eng = RiskEngine(initial_capital=500000.0)
        ok_t, tok, msg_t = risk_eng.issue_manual_approval_token(
            symbol="FX:EURUSD",
            action="BUY",
            quantity=expected_units,
            price=1.0850,
            stop_loss=1.0800,
            take_profit=1.0950,
        )
        assert ok_t and tok is not None, msg_t

        ok, pos, msg = fx_eng.open_position(
            symbol="EURUSD", side="BUY", lots=lot_size, stop_loss=1.0800, take_profit=1.0950, risk_token=tok
        )
        assert ok is True and pos is not None, msg
        assert pos.lots == lot_size
        assert pos.units == expected_units

        # Restart recovery from isolated disk files preserves position & units
        restarted_eng = ForexPaperTradingEngine(
            positions_file=pos_file,
            orders_ledger_file=led_file,
            account_state_path=acc_file,
        )
        assert pos.position_id in restarted_eng.positions
        recovered = restarted_eng.positions[pos.position_id]
        assert recovered.lots == lot_size
        assert recovered.units == expected_units

        monkeypatch.setattr(restarted_eng._provider_mgr, "fetch_live_quote", lambda s: _fresh_fx_quote(s, mid=1.0890))
        if lot_size >= 0.10:
            half_lots = round(lot_size / 2.0, 2)
            ok_p, pnl_p, _ = restarted_eng.close_position(pos.position_id, exit_reason="PARTIAL_TP", lots=half_lots)
            assert ok_p is True and pnl_p > 0
            assert restarted_eng.positions[pos.position_id].lots == round(lot_size - half_lots, 2)
            assert restarted_eng.positions[pos.position_id].units == round((lot_size - half_lots) * 100000.0, 2)

        ok_f, _, _ = restarted_eng.close_position(pos.position_id, exit_reason="FINAL_EXIT")
        assert ok_f is True
        assert pos.position_id not in restarted_eng.positions

    def test_worker_routes_all_seven_fx_pairs_through_forex_engine(self, tmp_path: Path, monkeypatch) -> None:
        """All 7 FX pairs route via Worker -> RiskEngine -> ForexPaperTradingEngine (never PaperTradingEngine)."""
        prices = {
            "EURUSD": 1.0850,
            "GBPUSD": 1.2700,
            "USDCHF": 0.8800,
            "AUDUSD": 0.6500,
            "USDCAD": 1.3800,
            "EURGBP": 0.8500,
            "EURCHF": 0.9400,
        }
        worker = PaperTradingWorker(
            store_dir=tmp_path / "worker_store",
            fx_cache_path=tmp_path / "fx_cache.json",
            instruments=list(SEVEN_FX_PAIRS),
        )
        assert all(pair in worker.allowlist for pair in SEVEN_FX_PAIRS)
        assert len(VERIFIED_FX_INSTRUMENTS) == 7

        # Build valid 40-day sequence using deterministic Thursday UTC session clock (immune to weekend market closure)
        session_dt = datetime(2026, 11, 26, 14, 0, 0, tzinfo=UTC)
        cache_data: dict[str, list[dict[str, Any]]] = {}
        for pair, base_p in prices.items():
            bars = []
            for d in range(40):
                dt = (session_dt - timedelta(days=40 - d)).replace(hour=17, minute=0, second=0, microsecond=0)
                bars.append(
                    {
                        "timestamp": dt.isoformat(),
                        "open": base_p - 0.001,
                        "high": base_p + 0.002,
                        "low": base_p - 0.002,
                        "close": base_p,
                        "volume": 1000.0,
                        "is_closed": True,
                    }
                )
            cache_data[pair] = bars
        worker.fx_cache_path.write_text(json.dumps(cache_data), encoding="utf-8")

        fx_eng = ForexPaperTradingEngine.get_instance()
        paper_eng = PaperTradingEngine.get_instance()
        risk_eng = RiskEngine.get_instance()
        fsm = AutonomousTradingFSM.get_instance(engine=paper_eng, risk_engine=risk_eng)
        fsm.transition_to(AutonomousState.RECOVERY)
        fsm.transition_to(AutonomousState.OBSERVATION)
        monkeypatch.setattr(settings, "ENABLE_AUTONOMOUS_PAPER_TRADING", True)
        fsm.authorize_autonomous_trading()

        # Fake model predicting crisp BUY across all 7 pairs
        worker._predictor = SimpleNamespace(
            predict_proba=lambda _df: np.array([[0.05, 0.15, 0.80]]),
            metadata=SimpleNamespace(parameters={"class_prior_probabilities": [0.33, 0.34, 0.33]}),
        )
        worker._feature_names = ["macd"]
        monkeypatch.setattr(
            worker.feature_pipeline,
            "compute_all_features",
            lambda df: df.assign(macd_line=0.001),
        )
        monkeypatch.setattr(
            worker.provider,
            "fetch_live_quote_sync",
            lambda sym, timeout=4.0: SimpleNamespace(
                raw_payload={
                    "price": prices[sym.replace("FX:", "")],
                    "bid": prices[sym.replace("FX:", "")] - 0.0001,
                    "ask": prices[sym.replace("FX:", "")] + 0.0001,
                    "spread": 0.0002,
                    "timestamp": session_dt.timestamp(),
                    "source": "MOCK_WORKER_QUOTE",
                }
            ),
        )
        monkeypatch.setattr(
            fx_eng._provider_mgr,
            "fetch_live_quote",
            lambda sym: _fresh_fx_quote(sym, mid=prices[sym.replace("FX:", "")]),
        )

        # Ensure Equity PaperTradingEngine is never called for Forex
        def _forbid_equity(*_args, **_kwargs):
            raise AssertionError("Forex autonomous trade must NEVER route to PaperTradingEngine.create_manual_order!")

        monkeypatch.setattr(paper_eng, "create_manual_order", _forbid_equity)

        filled_pairs: list[str] = []
        for pair in SEVEN_FX_PAIRS:
            RiskEngine.get_instance().limits.max_sector_exposure_pct = 5.0
            RiskEngine.get_instance().limits.max_portfolio_leverage = 5.0
            RiskEngine.get_instance().limits.max_open_positions = 10
            res = worker._process_instrument_prediction(pair, session_dt)
            assert res.get("execution_engine") == "ForexPaperTradingEngine", f"{pair}: {res}"
            assert res.get("execution_status") == "FILLED", f"{pair}: {res}"
            filled_pairs.append(pair)

        assert filled_pairs == list(SEVEN_FX_PAIRS)
        assert {p.symbol for p in fx_eng.positions.values()} == set(SEVEN_FX_PAIRS)
        assert all(p.units == p.lots * 100000.0 for p in fx_eng.positions.values())


# =============================================================================
# TASK C: SECURITY HARDENING, ROTATION, CANONICAL IDENTITY & SQLITE REPLAY
# =============================================================================


class TestTaskCSecurityHardeningAndDurability:
    def test_enforce_risk_tokens_non_overridable_and_bypasses_blocked(self, monkeypatch) -> None:
        monkeypatch.setenv("ENFORCE_RISK_TOKENS", "false")
        with pytest.raises(ValidationError):
            Settings(_env_file=None)

        monkeypatch.setattr(settings, "ENFORCE_RISK_TOKENS", False)
        eng = PaperTradingEngine(initial_cash=100000.0)
        ok_m, ord_m, _ = eng.create_manual_order(
            symbol="NSE:INFY", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=2.0, current_market_price=1500.0
        )
        assert ok_m is False and ord_m.rejection_code == "RISK_POLICY_DISABLED"

        fx = ForexPaperTradingEngine()
        ok_fx, _, msg_fx = fx.open_position(symbol="EURUSD", side="BUY", lots=0.1)
        assert ok_fx is False and "RISK_POLICY_DISABLED" in msg_fx

        monkeypatch.setattr(settings, "ENFORCE_RISK_TOKENS", True)
        # Explicit require_risk_token=False bypass forbidden on ALL production entry points
        ok_b1, ord_b1, _ = eng.create_manual_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=2.0,
            current_market_price=1500.0,
            require_risk_token=False,
        )
        assert ok_b1 is False and ord_b1.rejection_code == "TOKEN_BYPASS_PROHIBITED"

        raw_ord = PaperOrder(
            order_id="bypass_exec_1",
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=2.0,
        )
        res_b2 = eng.execute_order(raw_ord, current_market_price=1500.0, require_risk_token=False)
        assert res_b2.status == OrderStatus.REJECTED and res_b2.rejection_code == "TOKEN_BYPASS_PROHIBITED"

        ok_b3, _, msg_b3 = fx.open_position(symbol="EURUSD", side="BUY", lots=0.1, require_risk_token=False)
        assert ok_b3 is False and "TOKEN_BYPASS_PROHIBITED" in msg_b3

    def test_canonical_symbol_binding_rejects_cross_exchange_and_cross_market(self) -> None:
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, nse_tok, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=5.0, price=1500.0, stop_loss=1480.0, take_profit=1550.0
        )
        assert ok_t and nse_tok is not None

        # Cross-exchange BSE:INFY rejected even though ticker root INFY matches
        v_bse, c_bse, _ = verify_risk_token_for_order(
            nse_tok, order_symbol="BSE:INFY", order_action="BUY", order_quantity=5.0, order_price=1500.0, consume=False
        )
        assert v_bse is False and c_bse == "TOKEN_MISMATCH"

        # Same-venue INFY / INFY.NS matches NSE:INFY
        assert canonicalize_token_symbol("INFY.NS") == ("NSE:INFY", "NSE")
        v_ns, _, _ = verify_risk_token_for_order(
            nse_tok, order_symbol="INFY.NS", order_action="BUY", order_quantity=5.0, order_price=1500.0, consume=False
        )
        assert v_ns is True

        # Cross-market FX:EURUSD vs QUOTEX:EURUSD rejected
        _, fx_tok, _ = risk_eng.issue_manual_approval_token(
            symbol="FX:EURUSD", action="BUY", quantity=1000.0, price=1.0850, stop_loss=1.0800, take_profit=1.0950
        )
        assert fx_tok is not None
        v_qx, c_qx, _ = verify_risk_token_for_order(
            fx_tok, order_symbol="QUOTEX:EURUSD", order_action="BUY", order_quantity=1000.0, order_price=1.0850, consume=False
        )
        assert v_qx is False and c_qx == "TOKEN_MISMATCH"

    def test_managed_hmac_secret_missing_weak_and_key_rotation(self, tmp_path: Path, monkeypatch) -> None:
        missing_key_file = tmp_path / "missing_risk.key"
        monkeypatch.setattr(settings, "RISK_TOKEN_SECRET_KEY", "")
        monkeypatch.delenv("RISK_TOKEN_SECRET_KEY", raising=False)
        monkeypatch.setattr(settings, "RISK_TOKEN_SECRET_FILE", missing_key_file)
        monkeypatch.delenv("RISK_TOKEN_SECRET_FILE", raising=False)

        with pytest.raises(RiskSecretError):
            get_session_risk_secret()

        # Weak secret rejected
        monkeypatch.setattr(settings, "RISK_TOKEN_SECRET_KEY", "changeme_weak_secret")
        with pytest.raises(RiskSecretError):
            get_session_risk_secret()

        # Key rotation v1 -> v2 via managed secret file
        monkeypatch.setattr(settings, "RISK_TOKEN_SECRET_KEY", "")
        rot_file = tmp_path / "rotated.key"
        monkeypatch.setattr(settings, "RISK_TOKEN_SECRET_FILE", rot_file)
        write_managed_risk_secret_file(
            rot_file,
            keyring={"v1": "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"},
            active_version="v1",
        )
        tok_v1 = RiskApprovalToken(
            symbol="NSE:INFY", action="BUY", approved_quantity=5.0, price_bound=1520.0, stop_loss=1480.0, take_profit=1560.0
        ).sign()
        assert tok_v1.key_version == "v1"

        # Rotate to v2 keeping v1 for in-flight verification
        write_managed_risk_secret_file(
            rot_file,
            keyring={
                "v1": "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90",
                "v2": "f9e8d7c6b5a4938271605f4e3d2c1b0af9e8d7c6b5a4938271605f4e3d2c1b0a",
            },
            active_version="v2",
        )
        ok_v1, _, _ = verify_risk_token_for_order(
            tok_v1, order_symbol="NSE:INFY", order_action="BUY", order_quantity=5.0, order_price=1500.0, consume=False
        )
        assert ok_v1 is True

        # Tampering key_version to v2 invalidates HMAC signature
        forged_ver = tok_v1.model_copy(update={"key_version": "v2"})
        ok_forg, code_forg, _ = verify_risk_token_for_order(
            forged_ver, order_symbol="NSE:INFY", order_action="BUY", order_quantity=5.0, order_price=1500.0, consume=False
        )
        assert ok_forg is False and code_forg == "CRYPTO_REJECTION"

        # Retire v1 -> v1 token immediately fails closed
        write_managed_risk_secret_file(
            rot_file,
            keyring={"v2": "f9e8d7c6b5a4938271605f4e3d2c1b0af9e8d7c6b5a4938271605f4e3d2c1b0a"},
            active_version="v2",
        )
        ok_ret, code_ret, _ = verify_risk_token_for_order(
            tok_v1, order_symbol="NSE:INFY", order_action="BUY", order_quantity=5.0, order_price=1500.0, consume=False
        )
        assert ok_ret is False and code_ret == "CRYPTO_REJECTION"

    def test_multiprocess_sqlite_replay_and_crash_and_corruption_fail_closed(self, tmp_path: Path, monkeypatch) -> None:
        db_path = tmp_path / "mp_replay.db"
        monkeypatch.setattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", db_path)
        monkeypatch.setenv("RISK_TOKEN_REPLAY_DB_PATH", str(db_path))
        TokenReplayCache.reset()
        cache = TokenReplayCache.get_instance(persistence_path=db_path)

        tok = RiskApprovalToken(
            symbol="NSE:TCS", action="BUY", approved_quantity=5.0, price_bound=3600.0, stop_loss=3450.0, take_profit=3700.0
        ).sign()
        tok_json = tok.model_dump_json()

        script = (
            "import sys\n"
            "from core.tokens import RiskApprovalToken, verify_risk_token_for_order\n"
            "t = RiskApprovalToken.model_validate_json(sys.argv[1])\n"
            "ok, code, msg = verify_risk_token_for_order(t, 'NSE:TCS', 'BUY', 5.0, 3500.0, consume=True)\n"
            "print(f'{ok}|{code}')\n"
        )
        # 1. Crash between verification (consume=False) and consumption -> fail closed if DB unavailable; token stays unconsumed until commit
        v_pre, _, _ = verify_risk_token_for_order(
            tok, order_symbol="NSE:TCS", order_action="BUY", order_quantity=5.0, order_price=3500.0, consume=False
        )
        assert v_pre is True
        assert cache.is_consumed(tok.token_id, tok.nonce) is False

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            procs = [
                ex.submit(
                    subprocess.run,
                    [sys.executable, "-c", script, tok_json],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                for _ in range(4)
            ]
            outputs = [f.result().stdout.strip() for f in procs]

        wins = [o for o in outputs if o.startswith("True|")]
        replays = [o for o in outputs if o == "False|TOKEN_REPLAYED"]
        assert len(wins) == 1 and len(replays) == 3
        assert cache.is_consumed(tok.token_id, tok.nonce) is True

        # Simulated crash after atomic consume before ledger commit -> retry fails closed as TOKEN_REPLAYED
        eng = PaperTradingEngine(initial_cash=100000.0)
        ok_after_crash, ord_after_crash, _ = eng.create_manual_order(
            symbol="NSE:TCS",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=5.0,
            current_market_price=3500.0,
            risk_token=tok,
        )
        assert ok_after_crash is False and ord_after_crash.rejection_code == "TOKEN_REPLAYED"

        # Torn line + corrupted JSONL replay store must fail closed (never silently ignore)
        torn_jsonl = tmp_path / "torn_replay.jsonl"
        exp_ts = (datetime.now(UTC) + timedelta(seconds=60)).timestamp()
        torn_jsonl.write_text(
            json.dumps({"key": f"{tok.token_id}:{tok.nonce}", "expires_at": exp_ts})
            + '\n{"key": "tok_torn:nonce',
            encoding="utf-8",
        )
        with pytest.raises(ReplayStoreUnavailableError):
            TokenReplayCache(persistence_path=torn_jsonl)

        # Corrupted SQLite replay DB must fail closed (REPLAY_STORE_UNAVAILABLE)
        corrupt_db = tmp_path / "broken_replay.db"
        corrupt_db.write_bytes(b"NOT_A_VALID_SQLITE_DB" * 20)
        monkeypatch.setattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", corrupt_db)
        TokenReplayCache.reset()
        tok2 = RiskApprovalToken(
            symbol="NSE:TCS", action="BUY", approved_quantity=5.0, price_bound=3600.0, stop_loss=3450.0, take_profit=3700.0
        ).sign()
        ok_c, code_c, _ = verify_risk_token_for_order(
            tok2, order_symbol="NSE:TCS", order_action="BUY", order_quantity=5.0, order_price=3500.0, consume=True
        )
        assert ok_c is False and code_c == "REPLAY_STORE_UNAVAILABLE"

    def test_execute_order_thread_lock_atomicity(self) -> None:
        eng = PaperTradingEngine(initial_cash=500000.0)
        tok = RiskApprovalToken(
            symbol="NSE:INFY", action="BUY", approved_quantity=5.0, price_bound=1550.0, stop_loss=1450.0, take_profit=1600.0
        ).sign()

        def _submit(i: int):
            ord_obj = PaperOrder(
                order_id=f"conc_ex_{i}",
                symbol="NSE:INFY",
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=5.0,
            )
            return eng.execute_order(ord_obj, current_market_price=1500.0, risk_token=tok).status

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            statuses = list(ex.map(_submit, range(12)))

        assert statuses.count(OrderStatus.FILLED) == 1
        assert statuses.count(OrderStatus.REJECTED) == 11

    def test_isolated_research_simulator_blocks_production_data_paths(self, tmp_path: Path) -> None:
        with pytest.raises(PermissionError):
            IsolatedPaperResearchSimulator(research_dir=Path("data/paper_trading/bad_research"))

        sim_eng = IsolatedPaperResearchSimulator(research_dir=tmp_path / "iso_research", initial_cash=100000.0)
        ok, ord_res, _ = sim_eng.simulate_research_order(
            symbol="NSE:INFY",
            side=OrderSide.BUY,
            quantity=10.0,
            current_market_price=1500.0,
            stop_loss=1450.0,
            take_profit=1600.0,
        )
        assert ok is True and ord_res.status == OrderStatus.FILLED


# =============================================================================
# TASK D: ALGO ENGINE TRUTHFUL TERMINAL STATES, RECONCILIATION & DUPLICATES
# =============================================================================


class _MockScenarioClient(BaseExecutionClient):
    def __init__(self, slice_behaviors: dict[int, str], reconciled_status: str = "UNKNOWN") -> None:
        self.behaviors = slice_behaviors
        self.reconciled_status = reconciled_status
        self.calls: list[str] = []

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def get_balance(self, asset: str = "USD") -> float:
        return 100000.0

    async def get_positions(self) -> list[dict[str, Any]]:
        return []

    async def cancel_order(self, order_id: str) -> bool:
        return False

    async def place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
        price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        oid = client_order_id or ""
        self.calls.append(oid)
        idx = int(oid.rsplit("_", 1)[-1])
        mode = self.behaviors.get(idx, "FILLED")
        if mode == "TIMEOUT":
            await asyncio.sleep(0.2)
            return {"order_id": oid, "status": "FILLED", "filled_quantity": quantity, "filled_price": price}
        if mode == "EXCEPTION":
            raise RuntimeError("Simulated venue transport drop")
        if mode == "REJECTED":
            return {"order_id": oid, "status": "REJECTED", "filled_quantity": 0.0, "reason": "NO_RISK_TOKEN"}
        if mode == "PARTIAL":
            return {"order_id": oid, "status": "PARTIALLY_FILLED", "filled_quantity": quantity * 0.5, "filled_price": price, "fee": 1.25}
        return {"order_id": oid, "status": "FILLED", "filled_quantity": quantity, "filled_price": price, "fee": 2.5}

    async def get_order_status(self, order_id: str) -> dict[str, Any]:
        if self.reconciled_status == "FILLED":
            return {"order_id": order_id, "status": "FILLED", "filled_quantity": 2.5, "filled_price": 100.0, "fee": 1.0}
        return {"order_id": order_id, "status": self.reconciled_status}


class TestTaskDAlgoEngineHonesty:
    @pytest.mark.asyncio
    async def test_algo_partial_rejected_timeout_reconciliation_and_idempotency(self) -> None:
        algo = AlgoEngine()

        # 1. All rejected -> REJECTED, 0 filled_quantity
        p_rej = algo.create_twap_plan("NSE:TCS", "BUY", 10.0, 5.0, num_slices=2, arrival_price=3500.0)
        r_rej = await algo.execute_algo_plan(p_rej, _MockScenarioClient({0: "REJECTED", 1: "REJECTED"}))
        assert r_rej.status == "REJECTED"
        assert r_rej.filled_quantity == 0.0
        assert r_rej.slices_rejected_count == 2
        assert r_rej.slices_executed_count == 0

        # 2. Mixed fill + rejected -> PARTIALLY_COMPLETED with exact actual fill qty
        p_part = algo.create_twap_plan("NSE:TCS", "BUY", 10.0, 5.0, num_slices=4, arrival_price=3500.0)
        r_part = await algo.execute_algo_plan(
            p_part, _MockScenarioClient({0: "FILLED", 1: "REJECTED", 2: "PARTIAL", 3: "REJECTED"})
        )
        assert r_part.status == "PARTIALLY_COMPLETED"
        expected_part = p_part.slices[0].quantity + (p_part.slices[2].quantity * 0.5)
        assert r_part.filled_quantity == pytest.approx(expected_part, rel=1e-5)
        assert r_part.slices_executed_count == 2 and r_part.slices_rejected_count == 2

        # 3. Timeout with unresolved venue status -> UNKNOWN_REQUIRES_RECONCILIATION
        p_to = algo.create_twap_plan("NSE:TCS", "BUY", 5.0, 5.0, num_slices=2, arrival_price=3500.0)
        r_to = await algo.execute_algo_plan(
            p_to,
            _MockScenarioClient({0: "FILLED", 1: "TIMEOUT"}, reconciled_status="NOT_FOUND"),
            slice_timeout_seconds=0.05,
        )
        assert r_to.status == "UNKNOWN_REQUIRES_RECONCILIATION"
        assert r_to.reconciliation_required is True
        assert r_to.slices_unreconciled_count == 1

        # 4. Exception reconciled as confirmed FILLED by venue query
        p_rec = algo.create_twap_plan("NSE:TCS", "BUY", 5.0, 5.0, num_slices=2, arrival_price=100.0)
        p_rec.slices[0].quantity = 2.5
        p_rec.slices[1].quantity = 2.5
        r_rec = await algo.execute_algo_plan(
            p_rec,
            _MockScenarioClient({0: "FILLED", 1: "EXCEPTION"}, reconciled_status="FILLED"),
        )
        assert r_rec.status == "COMPLETED"
        assert r_rec.filled_quantity == pytest.approx(5.0, rel=1e-5)
        assert r_rec.reconciliation_required is False

        # 5. Duplicate algo_id suppressed with zero additional place_order calls
        dup_client = _MockScenarioClient({0: "FILLED", 1: "FILLED"})
        p_dup = algo.create_twap_plan("NSE:TCS", "BUY", 10.0, 5.0, num_slices=2, arrival_price=3500.0)
        first = await algo.execute_algo_plan(p_dup, dup_client)
        assert first.status == "COMPLETED" and len(dup_client.calls) == 2
        second = await algo.execute_algo_plan(p_dup, dup_client)
        assert second.duplicate_suppressed is True
        assert len(dup_client.calls) == 2


def test_permanent_production_safety_flags_remain_disabled() -> None:
    assert settings.ENABLE_AUTONOMOUS_PAPER_TRADING is False
    assert settings.ENABLE_LIVE_TRADING is False
