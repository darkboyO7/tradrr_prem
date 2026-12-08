"""JARVIS OMEGA — Phase 14.4 Comprehensive Acceptance & Remediation Test Suite.

All tests operate strictly in isolated temporary directories (`tmp_path`) without
touching production ledgers, model artifacts, or live broker endpoints.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from core.config import settings
from core.instrument import AssetClass, MarketType
from core.tokens import RiskApprovalToken, verify_risk_token_for_order
from data.canonical_market_data import DataQualityFlag
from data.market_state import InstrumentMarketState, MarketStateService
from data.truthful_freshness import FreshnessState
from forex.paper.execution import ForexPaperTradingEngine
from forex.providers.base import ForexQuote
from market_data.providers.quotex.importer import QuotexDataImporter
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
from paper_trading.ledger import PaperOrderLedger
from risk.engine import RiskDecisionStatus, RiskEngine
from signals.critique_evaluator import JarvisCritiqueEvaluator
from signals.fusion import FinalSignalDecision, run_live_intelligence_pipeline
from signals.prediction_engine import PredictionAbstentionReason, PredictionIntelligenceEngine


def _make_quotex_ohlc_df(bars: int = 65, base: float = 1.0850, zero_volume: bool = True) -> pd.DataFrame:
    start = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    rows = []
    px = base
    rng = np.random.default_rng(42)
    for i in range(bars):
        delta = float(rng.normal(0.0001, 0.0004))
        o = px
        c = max(0.0001, o + delta)
        h = max(o, c) + 0.0003
        l = max(0.0001, min(o, c) - 0.0003)
        rows.append(
            {
                "timestamp_utc": start + timedelta(minutes=5 * i),
                "open": round(o, 6),
                "high": round(h, 6),
                "low": round(l, 6),
                "close": round(c, 6),
                "volume": 0.0 if zero_volume else 100.0 + i,
            }
        )
        px = c
    return pd.DataFrame(rows)


def test_omega_01_api_security_scoped_token_lock_cors_and_ratelimit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify API scoped-token forgery removal, production key lock, CORS loopback, and 429 limiter."""
    import api.main as api_main

    api_main._API_RATE_BUCKET.clear()
    client = TestClient(api_main.app)

    try:
        # 1. Forged self-asserted scoped: token MUST fail closed (401)
        resp_forged = client.get(
            "/risk/collateral/venues/status",
            headers={"Authorization": "Bearer scoped:admin:system,write:execution"},
        )
        assert resp_forged.status_code == 401

        # 2. Server-registered scoped token works within granted scopes, rejected (403) outside them
        api_main.register_api_token("omega-read-only-tok", ["read:portfolio"])
        try:
            resp_ok = client.get(
                "/risk/collateral/venues/status",
                headers={"Authorization": "Bearer omega-read-only-tok"},
            )
            assert resp_ok.status_code == 200

            resp_forbidden = client.post(
                "/execution/crossing/submit",
                json={"symbol": "NSE:TCS", "side": "BUY", "quantity": 1, "limit_price": 1000.0},
                headers={"Authorization": "Bearer omega-read-only-tok"},
            )
            assert resp_forbidden.status_code == 403
        finally:
            api_main.revoke_api_token("omega-read-only-tok")

        # 3. Production lock rejects dev master keys & static test tokens
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        for tok in ("jarvis-master-key", "jarvis-default-admin-key", "jarvis-test-admin-token", "jarvis-test-exec-token"):
            r_prod = client.get("/risk/collateral/venues/status", headers={"Authorization": f"Bearer {tok}"})
            assert r_prod.status_code == 401

        # 4. Loopback-only CORS policy (127.0.0.1:8000 allowed; :3000 and evil origins denied)
        monkeypatch.setattr(settings, "ENVIRONMENT", "development")
        r_cors_local = client.get("/health", headers={"Origin": "http://127.0.0.1:8000"})
        assert r_cors_local.status_code == 200
        assert r_cors_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000"

        r_cors_evil = client.get("/health", headers={"Origin": "https://attacker.example.com"})
        assert r_cors_evil.headers.get("access-control-allow-origin") is None

        # 5. Fixed-window IP rate limiter returns HTTP 429 when limit reached
        api_main._API_RATE_BUCKET["testclient"] = [time.time()] * api_main._API_RATE_LIMIT_RPM
        r_limited = client.get(
            "/risk/collateral/venues/status",
            headers={"Authorization": "Bearer jarvis-master-key"},
        )
        assert r_limited.status_code == 429
    finally:
        api_main._API_RATE_BUCKET.clear()


def test_omega_02_token_bindings_quotex_quarantine_and_replay_concurrency() -> None:
    """Verify RiskEngine pre-token Quotex rejection, full binding enforcement, and atomic anti-replay."""
    risk = RiskEngine(initial_capital=100000.0)

    # 1. Quotex/OTC variants MUST be rejected by RiskEngine BEFORE signing any token
    for sym in ("QUOTEX:EURUSD_OTC", "QUOTEX:EURUSD", "EURUSD_OTC"):
        dec = risk.evaluate_trade(
            FinalSignalDecision(
                symbol=sym,
                action=SignalAction.BUY,
                confidence=0.92,
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1150,
                risk_reward_ratio=3.0,
            ),
            requested_quantity=100.0,
        )
        assert dec.status == RiskDecisionStatus.REJECTED
        assert dec.approval_token is None

    # 2. Signed token binds quantity_unit, order_type, account_id, and currency
    valid_sig = FinalSignalDecision(
        symbol="NSE:TCS",
        action=SignalAction.BUY,
        confidence=0.82,
        entry_price=1000.0,
        stop_loss=985.0,
        take_profit=1030.0,
        risk_reward_ratio=2.0,
    )
    dec_ok = risk.evaluate_trade(
        valid_sig,
        requested_quantity=10.0,
        order_type="MARKET",
        account_id="acct_omega_1",
        currency="INR",
    )
    assert dec_ok.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED)
    tok = dec_ok.approval_token
    assert isinstance(tok, RiskApprovalToken)
    assert tok.quantity_unit == "UNITS"
    assert tok.order_type == "MARKET"
    assert tok.account_id == "acct_omega_1"
    assert tok.currency == "INR"

    # Negative binding mismatches (without consuming token)
    ok_u, code_u, msg_u = verify_risk_token_for_order(
        tok, "NSE:TCS", "BUY", tok.approved_quantity, 1000.0,
        consume=False, order_quantity_unit="BASE_CURRENCY_UNITS",
    )
    assert not ok_u and code_u == "TOKEN_MISMATCH" and "unit" in msg_u.lower()

    ok_t, code_t, msg_t = verify_risk_token_for_order(
        tok, "NSE:TCS", "BUY", tok.approved_quantity, 1000.0,
        consume=False, order_type="LIMIT",
    )
    assert not ok_t and code_t == "TOKEN_MISMATCH" and "type" in msg_t.lower()

    ok_a, code_a, msg_a = verify_risk_token_for_order(
        tok, "NSE:TCS", "BUY", tok.approved_quantity, 1000.0,
        consume=False, order_account_id="wrong_acct",
    )
    assert not ok_a and code_a == "TOKEN_MISMATCH" and "account" in msg_a.lower()

    ok_c, code_c, msg_c = verify_risk_token_for_order(
        tok, "NSE:TCS", "BUY", tok.approved_quantity, 1000.0,
        consume=False, order_currency="USD",
    )
    assert not ok_c and code_c == "TOKEN_MISMATCH" and "currency" in msg_c.lower()

    # 3. 12-thread concurrent anti-replay race: strictly 1 wins, 11 fail as replay
    def _attempt_consume(_i: int) -> bool:
        passed, _, _ = verify_risk_token_for_order(
            tok,
            order_symbol="NSE:TCS",
            order_action="BUY",
            order_quantity=tok.approved_quantity,
            order_price=1000.0,
            consume=True,
            order_quantity_unit="UNITS",
            order_type="MARKET",
            order_account_id="acct_omega_1",
            order_currency="INR",
        )
        return passed

    with ThreadPoolExecutor(max_workers=12) as pool:
        outcomes = list(pool.map(_attempt_consume, range(12)))
    assert sum(1 for o in outcomes if o) == 1
    assert sum(1 for o in outcomes if not o) == 11


def test_omega_03_paper_engine_multicurrency_short_and_deferred_liquidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify INR/USD bucket separation, opening short vs closing sell checks, and deferred emergency stop."""
    ms = MarketStateService.get_instance()
    saved_tcs = ms._states.get("NSE:TCS")
    saved_btc = ms._states.get("CRYPTO:BTC-USD")
    now = datetime.now(UTC)
    monkeypatch.setattr(
        ms,
        "ensure_instrument_state",
        lambda sym, timeframe="5m", force_refresh=False: ms._states.get(sym),
    )

    try:
        ms._states["NSE:TCS"] = InstrumentMarketState(
            symbol="TCS",
            canonical_symbol="NSE:TCS",
            market=MarketType.NSE,
            provider="test_fresh",
            last_price=1000.0,
            session_open=True,
            feed_state="LIVE",
            is_stale=False,
            last_tick_time=now,
            provider_event_timestamp=now,
        )
        ms._states["CRYPTO:BTC-USD"] = InstrumentMarketState(
            symbol="BTC-USD",
            canonical_symbol="CRYPTO:BTC-USD",
            market=MarketType.CRYPTO,
            provider="test_fresh",
            last_price=50000.0,
            session_open=True,
            feed_state="LIVE",
            is_stale=False,
            last_tick_time=now,
            provider_event_timestamp=now,
        )

        ledger = PaperOrderLedger(
            ledger_path=tmp_path / "orders.jsonl",
            positions_path=tmp_path / "positions.jsonl",
            outcomes_path=tmp_path / "outcomes.jsonl",
            risk_state_path=tmp_path / "risk.json",
            session_state_path=tmp_path / "session.json",
        )
        risk_eng = RiskEngine(initial_capital=100000.0)
        eng = PaperTradingEngine(
            initial_cash=100000.0,
            initial_cash_usd=5000.0,
            ledger=ledger,
            risk_engine=risk_eng,
        )

        # 1. Execute USD CRYPTO order -> must NOT pollute INR cash bucket!
        t_ok1, tok_usd, t_msg1 = risk_eng.issue_manual_approval_token(
            symbol="CRYPTO:BTC-USD", action="BUY", quantity=0.02, price=50000.0,
            stop_loss=49000.0, take_profit=52000.0,
            order_type="MARKET", account_id="paper_portfolio_default", currency="USD",
        )
        assert t_ok1 and tok_usd is not None, t_msg1
        ok_usd, _o_usd, msg_usd = eng.create_manual_order(
            symbol="CRYPTO:BTC-USD",
            side="BUY",
            order_type="MARKET",
            quantity=0.02,
            stop_loss=49000.0,
            take_profit=52000.0,
            risk_token=tok_usd,
        )
        assert ok_usd, f"USD BUY failed: {msg_usd}"
        assert eng.cash == 100000.0
        assert eng.cash_by_currency["INR"] == 100000.0
        assert eng.cash_by_currency["USD"] < 5000.0

        # 2. Unbacked opening SELL short > available INR buying power MUST be rejected even with high-cap RiskEngine token
        big_risk = RiskEngine(initial_capital=10000000.0)
        t_ok_s, tok_short, _ = big_risk.issue_manual_approval_token(
            symbol="NSE:TCS", action="SELL", quantity=500.0, price=1000.0,
            stop_loss=1000.5, take_profit=995.0,
            order_type="MARKET", account_id="paper_portfolio_default", currency="INR",
        )
        assert t_ok_s and tok_short is not None
        ok_short, _o_short, msg_short = eng.create_manual_order(
            symbol="NSE:TCS",
            side="SELL",
            order_type="MARKET",
            quantity=500.0,
            stop_loss=1000.5,
            take_profit=995.0,
            risk_token=tok_short,
        )
        assert not ok_short
        assert "Buying power" in msg_short or "buying power" in msg_short.lower() or "insufficient" in msg_short.lower()

        # 3. Deploy ₹96k across 4 NSE equities (24 shares each @ ₹1,000 <= 25% cap & 5-position total cap)
        #    leaving < ₹4,500 free INR cash, then verify closing SELL of NSE:TCS (₹24,000 > free cash) succeeds!
        extra_nse = ("NSE:INFY", "NSE:RELIANCE", "NSE:HDFCBANK")
        for sym_e in extra_nse:
            ms._states[sym_e] = InstrumentMarketState(
                symbol=sym_e.split(":")[1], canonical_symbol=sym_e, market=MarketType.NSE,
                provider="test_fresh", last_price=1000.0, session_open=True,
                feed_state="LIVE", is_stale=False, last_tick_time=now, provider_event_timestamp=now,
            )

        for sym_b in ("NSE:TCS", *extra_nse):
            t_ok_b, tok_b, t_msg_b = risk_eng.issue_manual_approval_token(
                symbol=sym_b, action="BUY", quantity=24.0, price=1000.0,
                stop_loss=999.0, take_profit=1050.0,
                order_type="MARKET", account_id="paper_portfolio_default", currency="INR",
            )
            assert t_ok_b and tok_b is not None, t_msg_b
            ok_b, _o_b, msg_b = eng.create_manual_order(
                symbol=sym_b, side="BUY", order_type="MARKET", quantity=tok_b.approved_quantity,
                stop_loss=999.0, take_profit=1050.0, risk_token=tok_b,
            )
            assert ok_b, f"{sym_b} BUY failed: {msg_b}"

        assert eng.get_buying_power_by_currency("INR") < 4500.0  # Real buying power consumed (~₹3.9k left)

        t_ok_cl, tok_cl, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:TCS", action="SELL", quantity=24.0, price=1000.0,
            stop_loss=1001.0, take_profit=960.0,
            order_type="MARKET", account_id="paper_portfolio_default", currency="INR",
        )
        assert t_ok_cl and tok_cl is not None
        ok_close_sell, _o_cl, msg_close_sell = eng.create_manual_order(
            symbol="NSE:TCS", side="SELL", order_type="MARKET", quantity=24.0,
            stop_loss=1001.0, take_profit=960.0, risk_token=tok_cl,
        )
        assert ok_close_sell, f"Reducing SELL should bypass new buying-power gate: {msg_close_sell}"

        # 4. Close extra NSE positions or mark all open assets UNAVAILABLE, verify emergency close_all_positions defers cleanly
        t_ok_re, tok_re, _ = risk_eng.issue_manual_approval_token(
            symbol="NSE:TCS", action="BUY", quantity=5.0, price=1000.0,
            stop_loss=980.0, take_profit=1050.0,
            order_type="MARKET", account_id="paper_portfolio_default", currency="INR",
        )
        assert t_ok_re and tok_re is not None
        ok_re, _o_re, _ = eng.create_manual_order(
            symbol="NSE:TCS",
            side="BUY",
            order_type="MARKET",
            quantity=5.0,
            stop_loss=980.0,
            take_profit=1050.0,
            risk_token=tok_re,
        )
        assert ok_re
        for sym_u in ("NSE:TCS", *extra_nse):
            ms._states[sym_u] = InstrumentMarketState(
                symbol=sym_u.split(":")[1],
                canonical_symbol=sym_u,
                market=MarketType.NSE,
                provider="unavailable",
                last_price=0.0,
                session_open=True,
                feed_state="UNAVAILABLE",
                is_stale=True,
            )
        # Make BTC-USD stale too so emergency liquidation cannot fake-fill either position
        ms._states["CRYPTO:BTC-USD"] = InstrumentMarketState(
            symbol="BTC-USD",
            canonical_symbol="CRYPTO:BTC-USD",
            market=MarketType.CRYPTO,
            provider="stale",
            last_price=0.0,
            session_open=True,
            feed_state="UNAVAILABLE",
            is_stale=True,
        )
        closed_cnt = eng.close_all_positions(reason="OMEGA_TEST_EMERGENCY")
        assert closed_cnt == 0
        assert len(eng.deferred_liquidations) >= 2
        assert any("LIQUIDATION_DEFERRED:" in str(p.close_reason or "") for p in eng.positions.values())
        assert any(d.get("defer_reason") for d in eng.deferred_liquidations)
    finally:
        if saved_tcs is not None:
            ms._states["NSE:TCS"] = saved_tcs
        else:
            ms._states.pop("NSE:TCS", None)
        if saved_btc is not None:
            ms._states["CRYPTO:BTC-USD"] = saved_btc
        else:
            ms._states.pop("CRYPTO:BTC-USD", None)
        for _sym_cl in ("NSE:INFY", "NSE:RELIANCE", "NSE:HDFCBANK"):
            ms._states.pop(_sym_cl, None)


def test_omega_04_forex_round_turn_commission_and_missing_quote_exit(tmp_path: Path) -> None:
    """Verify full round-turn Forex commission accounting and strict refusal on missing exit quotes."""
    fx_eng = ForexPaperTradingEngine(
        positions_file=tmp_path / "fx_pos.jsonl",
        orders_ledger_file=tmp_path / "fx_orders.jsonl",
        account_state_path=tmp_path / "fx_acct.json",
    )

    now_iso = datetime.now(UTC).isoformat()
    q_entry = ForexQuote(
        symbol="EURUSD",
        canonical_symbol="FX:EURUSD",
        provider="TEST_FX",
        timestamp_utc=now_iso,
        received_at_utc=now_iso,
        bid=1.1000,
        ask=1.1002,
        mid=1.1001,
        spread=0.0002,
        spread_pips=2.0,
    )

    class _MockFxMgr:
        def __init__(self, quote: ForexQuote | None) -> None:
            self.quote = quote

        def fetch_live_quote(self, _sym: str) -> ForexQuote | None:
            return self.quote

    mock_mgr = _MockFxMgr(q_entry)
    fx_eng._provider_mgr = mock_mgr

    risk = RiskEngine(initial_capital=100000.0)
    r_dec = risk.evaluate_trade(
        FinalSignalDecision(
            symbol="FX:EURUSD",
            action=SignalAction.BUY,
            confidence=0.80,
            entry_price=1.1001,
            stop_loss=1.0951,
            take_profit=1.1101,
            risk_reward_ratio=2.0,
        ),
        requested_quantity=10000.0,
        order_type="MARKET",
        account_id=fx_eng.account.account_id,
        currency=fx_eng.account.currency,
    )
    assert r_dec.approval_token is not None

    init_bal = float(fx_eng.account.balance)
    ok_open, pos, msg_open = fx_eng.open_position(
        symbol="EURUSD",
        side="BUY",
        lots=0.10,
        stop_loss=1.0951,
        take_profit=1.1101,
        risk_token=r_dec.approval_token,
    )
    assert ok_open and pos is not None, msg_open
    # Opening commission: 0.10 lots * $3.00 = $0.30 debited immediately
    assert fx_eng.account.total_commission_paid == pytest.approx(0.30, abs=1e-6)
    assert fx_eng.account.balance == pytest.approx(init_bal - 0.30, abs=1e-4)

    # Missing exit quote MUST refuse closing (never fall back to pos.current_price)
    mock_mgr.quote = None
    ok_fail, _, msg_fail = fx_eng.close_position(pos.position_id)
    assert not ok_fail
    assert "unavailable" in msg_fail.lower() or "invalid" in msg_fail.lower() or "no" in msg_fail.lower()
    assert pos.position_id in fx_eng.positions

    # Valid exit quote settles closing commission -> full $0.60 round-turn commission & exact balance
    now_exit = datetime.now(UTC).isoformat()
    mock_mgr.quote = ForexQuote(
        symbol="EURUSD",
        canonical_symbol="FX:EURUSD",
        provider="TEST_FX",
        timestamp_utc=now_exit,
        received_at_utc=now_exit,
        bid=1.1010,
        ask=1.1012,
        mid=1.1011,
        spread=0.0002,
        spread_pips=2.0,
    )
    ok_close, net_pnl, msg_close = fx_eng.close_position(pos.position_id)
    assert ok_close, msg_close
    assert fx_eng.account.total_commission_paid == pytest.approx(0.60, abs=1e-6)
    assert fx_eng.account.balance == pytest.approx(init_bal + net_pnl, abs=0.02)


def test_omega_05_fsm_holiday_weekend_and_24_5_fx_hours(tmp_path: Path) -> None:
    """Verify NSE IST holiday/weekend gating and New York Sun 17:00 - Fri 17:00 FX 24/5 session."""
    ledger = PaperOrderLedger(
        ledger_path=tmp_path / "orders.jsonl",
        positions_path=tmp_path / "positions.jsonl",
        outcomes_path=tmp_path / "outcomes.jsonl",
        risk_state_path=tmp_path / "risk.json",
        session_state_path=tmp_path / "session.json",
    )
    eng = PaperTradingEngine(ledger=ledger, risk_engine=RiskEngine())
    fsm = AutonomousTradingFSM(
        engine=eng,
        risk_engine=eng.risk_engine,
        persistence_path=tmp_path / "fsm_state.json",
    )
    assert fsm.start_system()
    assert fsm.authorize_autonomous_trading()
    assert fsm.state == AutonomousState.PAPER_TRADING

    ist = ZoneInfo("Asia/Kolkata")
    ny = ZoneInfo("America/New_York")

    # 1. Fixed Indian gazetted holiday (Friday 2026-10-02 Gandhi Jayanti 11:00 IST) -> MARKET_CLOSED
    fsm.evaluate_market_hours(now_dt=datetime(2026, 10, 2, 11, 0, tzinfo=ist), market="NSE")
    assert fsm.state == AutonomousState.MARKET_CLOSED

    # 2. Normal NSE weekday trading hour (Thursday 2026-11-26 11:00 IST) -> PAPER_TRADING
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 26, 11, 0, tzinfo=ist), market="NSE")
    assert fsm.state == AutonomousState.PAPER_TRADING

    # 3. NSE Sunday (2026-11-29 11:00 IST) -> MARKET_CLOSED
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 29, 11, 0, tzinfo=ist), market="NSE")
    assert fsm.state == AutonomousState.MARKET_CLOSED

    # 4. FX Sunday 18:00 America/New_York -> OPEN -> PAPER_TRADING
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 29, 18, 0, tzinfo=ny), market="FOREX")
    assert fsm.state == AutonomousState.PAPER_TRADING

    # 5. FX Saturday 12:00 America/New_York -> MARKET_CLOSED
    fsm.evaluate_market_hours(now_dt=datetime(2026, 11, 28, 12, 0, tzinfo=ny), market="FOREX")
    assert fsm.state == AutonomousState.MARKET_CLOSED


def test_omega_06_quotex_persistent_import_audit_historical_analysis_and_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify persistent CSV import, error/gap/duplicate audits, restart reload, historical analysis & exec lock."""
    qx_dir = tmp_path / "qx_isolated_store"
    monkeypatch.setenv("JARVIS_QUOTEX_IMPORT_DIR", str(qx_dir))
    QuotexMarketDataProvider.reset_instance()
    ms = MarketStateService.get_instance()
    orig_qx_prov = ms._quotex_provider
    ms._quotex_provider = QuotexMarketDataProvider.get_instance()

    try:
        prov = ms._quotex_provider
        assert not prov.has_imported_data("QUOTEX:EURUSD_OTC", "5m")

        # Write mixed valid + bad TZ + Inf volume + high < low + duplicate + gap CSV
        df = _make_quotex_ohlc_df(bars=50, base=1.0850, zero_volume=True)
        lines = ["timestamp,open,high,low,close,volume"]
        for idx, row in df.iterrows():
            ts = row["timestamp_utc"]
            if idx >= 25:
                ts = ts + timedelta(minutes=15)  # Inject deliberate 15m gap
            lines.append(f"{ts.isoformat()},{row['open']},{row['high']},{row['low']},{row['close']},0")
            if idx == 10:
                # Duplicate exact bar
                lines.append(f"{ts.isoformat()},{row['open']},{row['high']},{row['low']},{row['close']},0")
        # Three malformed rows that MUST be rejected cleanly
        lines.append("2026-11-21T10:00:00+00:00,1.08,1.09,1.07,1.085,inf")
        lines.append("2026-11-21 10:05:00 INVALID_TZ,1.08,1.09,1.07,1.085,0")  # Trailing invalid TZ garbage
        lines.append("2026-11-21T10:10:00+00:00,1.08,1.05,1.09,1.07,0")  # high < low

        csv_path = tmp_path / "quotex_eurusd_otc_5m.csv"
        csv_path.write_text("\n".join(lines), encoding="utf-8")

        rec = prov.import_file(str(csv_path), symbol="QUOTEX:EURUSD_OTC", timeframe="5m", skip_invalid_rows=True)
        assert rec["status"] == "PARTIAL"
        assert rec["error_count"] == 3
        assert rec["duplicate_count"] >= 1
        assert rec["gap_count"] >= 1
        assert rec["has_volume"] is False
        assert rec["imported_count"] >= 45

        # Simulate restart -> provider must reload persisted bars & audit log from disk
        QuotexMarketDataProvider.reset_instance()
        reloaded = QuotexMarketDataProvider.get_instance()
        assert reloaded.has_imported_data("QUOTEX:EURUSD_OTC", "5m")
        assert len(reloaded.get_import_audit_history("QUOTEX:EURUSD_OTC")) >= 1

        # Historical-only prediction & fusion analysis (never executable)
        pe = PredictionIntelligenceEngine()
        pred_blocked = pe.generate_prediction(
            df=df,
            canonical_symbol="QUOTEX:EURUSD_OTC",
            symbol="EURUSD_OTC",
            exchange="QUOTEX",
            asset_class=AssetClass.BINARY_OPTION,
            freshness=FreshnessState.CACHED,
            allow_imported_quotex=False,
        )
        assert pred_blocked.abstention_reason == PredictionAbstentionReason.QUOTEX_DATA_UNAVAILABLE

        pred_hist = pe.generate_prediction(
            df=df,
            canonical_symbol="QUOTEX:EURUSD_OTC",
            symbol="EURUSD_OTC",
            exchange="QUOTEX",
            asset_class=AssetClass.BINARY_OPTION,
            freshness=FreshnessState.CACHED,
            allow_imported_quotex=True,
        )
        assert pred_hist.abstention_reason != PredictionAbstentionReason.QUOTEX_DATA_UNAVAILABLE
    finally:
        ms._quotex_provider = orig_qx_prov
        ms._states.pop("QUOTEX:EURUSD_OTC", None)
        QuotexMarketDataProvider.reset_instance()


def test_omega_07_dualmind_factual_integrity_audit() -> None:
    """Verify DualMind critique evaluator rejects hallucinated prices/ATR/actions and blocks authority."""
    import uuid
    from bridge.schemas import (
        AssetClassEnum,
        AttributedEvidenceItemV1,
        CritiqueRecommendationEnum,
        DataFreshnessStatusEnum,
        DualMindCritiqueResponseV1,
        EvidenceAttributionEnum,
        InstrumentIdentityV1,
        JarvisIntelligenceRequestV1,
        MarketProvenanceV1,
        MarketSessionPhaseEnum,
        MarketTypeEnum,
        ModelDebateTelemetryV1,
        QuantitativeMarketStateV1,
        QuantPredictionProposalV1,
        SignalActionEnum,
        TemporalContextV1,
    )

    now = datetime.now(UTC)
    req = JarvisIntelligenceRequestV1(
        request_id=str(uuid.uuid4()),
        instrument=InstrumentIdentityV1(symbol="TCS", canonical_symbol="NSE:TCS", market=MarketTypeEnum.NSE, asset_class=AssetClassEnum.EQUITY),
        temporal_context=TemporalContextV1(timestamp_utc=now, exchange_local_time=now.isoformat(), session_phase=MarketSessionPhaseEnum.REGULAR, source_candle_interval="5m", prediction_horizon="1h"),
        provenance=MarketProvenanceV1(source_provider="nse_test", data_freshness_status=DataFreshnessStatusEnum.LIVE_VERIFIED, data_age_seconds=1.0, is_live_verified=True),
        market_state=QuantitativeMarketStateV1(last_price=1000.0, volume_24h=10000.0, atr_14=15.0, volatility_pct=1.5, trend_regime="BULLISH", volatility_regime="NORMAL", vwap_distance_pct=0.4, relative_volume_20=1.2),
        quantitative_proposal=QuantPredictionProposalV1(model_version="NONE", feature_pipeline_version="v1.2", action=SignalActionEnum.BUY, buy_probability=0.70, sell_probability=0.10, no_trade_probability=0.20, composite_confidence=0.70, epistemic_uncertainty=0.20, entry_price=1000.0, stop_loss_price=980.0, take_profit_price=1040.0, risk_reward_ratio=2.0, expected_friction_bps=12.0, break_even_win_rate_pct=33.3),
    )

    evaluator = JarvisCritiqueEvaluator(advisory_mode=True)

    # Hallucinated price & ATR & action contradiction
    bad_critique = DualMindCritiqueResponseV1(
        response_id=str(uuid.uuid4()),
        request_id_ref=req.request_id,
        evaluated_at_utc=now,
        recommendation=CritiqueRecommendationEnum.SUPPORT,
        critique_confidence=0.75,
        epistemic_uncertainty=0.20,
        supporting_evidence=[
            AttributedEvidenceItemV1(
                attribution=EvidenceAttributionEnum.SUPPLIED_QUANT_FACT,
                statement="Proposed SELL at last price 9999.00 with atr_14 of 250.00.",
            )
        ],
        synthesis_summary="Hallucinated critique numbers for integrity verification test.",
        recommended_sizing_multiplier=1.0,
        telemetry=ModelDebateTelemetryV1(rounds_executed=0, primary_model_id="rule_based", critic_model_id="none"),
    )
    ev_bad = evaluator.evaluate(req, bad_critique)
    assert not ev_bad.factual_integrity_passed
    assert ev_bad.advisory_verdict == "ADVISORY_DISQUALIFIED_FACTUAL_ERROR"
    assert not ev_bad.trade_authorized
    assert len(ev_bad.discordance_reasons) >= 3

    # Grounded critique citing exact last_price & atr_14 passes (stripping identifier "14" in "atr_14")
    good_critique = DualMindCritiqueResponseV1(
        response_id=str(uuid.uuid4()),
        request_id_ref=req.request_id,
        evaluated_at_utc=now,
        recommendation=CritiqueRecommendationEnum.SUPPORT,
        critique_confidence=0.75,
        epistemic_uncertainty=0.20,
        supporting_evidence=[
            AttributedEvidenceItemV1(
                attribution=EvidenceAttributionEnum.SUPPLIED_QUANT_FACT,
                statement="Proposed BUY near last price 1000.00 with atr_14 measured at 15.05.",
            )
        ],
        synthesis_summary="Verified factual numbers match quantitative payload accurately.",
        recommended_sizing_multiplier=1.0,
        telemetry=ModelDebateTelemetryV1(rounds_executed=0, primary_model_id="rule_based", critic_model_id="none"),
    )
    ev_good = evaluator.evaluate(req, good_critique)
    assert ev_good.factual_integrity_passed
    assert not ev_good.trade_authorized


def test_omega_08_desktop_ui_quotex_workspace_and_truthfulness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Quotex Workspace tab, zero-volume chart honesty, permanent exec lock, and real telemetry."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    from desktop.main_window import TradingIntelligenceDesktopWindow
    from desktop.service_controller import DesktopServiceController

    qx_dir = tmp_path / "qx_ui_store"
    monkeypatch.setenv("JARVIS_QUOTEX_IMPORT_DIR", str(qx_dir))
    QuotexMarketDataProvider.reset_instance()
    ms = MarketStateService.get_instance()
    orig_qx_prov = ms._quotex_provider
    ms._quotex_provider = QuotexMarketDataProvider.get_instance()

    app = QApplication.instance() or QApplication([])
    ctrl = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(ctrl, auto_start_workers=False)

    try:
        assert win.tabs.count() == 13
        assert win.tabs.tabText(12).strip() == "Quotex Workspace"
        assert not win.quotex_workspace_tab.btn_qx_exec_disabled.isEnabled()

        # Import clean CSV into UI workspace
        df = _make_quotex_ohlc_df(bars=48, base=1.0875, zero_volume=True)
        csv_path = tmp_path / "ui_qx_sample.csv"
        df.rename(columns={"timestamp_utc": "timestamp"}).to_csv(csv_path, index=False)

        rec = win.quotex_workspace_tab.import_file(str(csv_path), symbol="QUOTEX:EURUSD_OTC", timeframe="5m")
        assert rec["status"] == "SUCCESS"
        assert win.quotex_workspace_tab.table_qx_candles.rowCount() == 48
        # Zero-volume column rendered honestly as "N/A", never fake nonzero
        assert win.quotex_workspace_tab.table_qx_candles.item(0, 5).text() == "N/A"
        assert all(float(c.get("volume", 0) or 0) == 0.0 for c in win.quotex_workspace_tab.qx_chart_widget._candles)

        # Controller telemetry methods run cleanly without NameError/AttributeError
        mon = ctrl.get_system_monitoring_telemetry()
        assert "providers" in mon and mon["providers"]["QUOTEX"]["state"] == "QUARANTINED"
        lrn = ctrl.get_learning_control_center_telemetry()
        assert "paper_trading" in lrn and "evaluation" in lrn
        dm = ctrl.get_dualmind_critique("QUOTEX:EURUSD_OTC", timeframe="5m", horizon="1h")
        assert dm["critique"]["trade_authorized"] is False
        assert dm["provenance"] == "HEURISTIC_CRITIQUE"
    finally:
        win.close()
        ms._quotex_provider = orig_qx_prov
        ms._states.pop("QUOTEX:EURUSD_OTC", None)
        QuotexMarketDataProvider.reset_instance()


def test_omega_09_failure_injection_restart_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify simulated restart reloads exact persisted paper positions and cash without duplication."""
    ms = MarketStateService.get_instance()
    saved_infy = ms._states.get("NSE:INFY")
    now = datetime.now(UTC)
    monkeypatch.setattr(
        ms,
        "ensure_instrument_state",
        lambda sym, timeframe="5m", force_refresh=False: ms._states.get(sym),
    )
    try:
        ms._states["NSE:INFY"] = InstrumentMarketState(
            symbol="INFY",
            canonical_symbol="NSE:INFY",
            market=MarketType.NSE,
            provider="test_fresh",
            last_price=1500.0,
            session_open=True,
            feed_state="LIVE",
            is_stale=False,
            last_tick_time=now,
            provider_event_timestamp=now,
        )
        kwargs = {
            "ledger_path": tmp_path / "orders.jsonl",
            "positions_path": tmp_path / "positions.jsonl",
            "outcomes_path": tmp_path / "outcomes.jsonl",
            "risk_state_path": tmp_path / "risk.json",
            "session_state_path": tmp_path / "session.json",
        }
        risk1 = RiskEngine(initial_capital=100000.0)
        eng1 = PaperTradingEngine(
            initial_cash=100000.0,
            ledger=PaperOrderLedger(**kwargs),
            risk_engine=risk1,
        )
        t_ok, tok_infy, t_msg = risk1.issue_manual_approval_token(
            symbol="NSE:INFY", action="BUY", quantity=5.0, price=1500.0,
            stop_loss=1470.0, take_profit=1560.0,
            order_type="MARKET", account_id="paper_portfolio_default", currency="INR",
        )
        assert t_ok and tok_infy is not None, t_msg
        ok, _ord_infy, msg = eng1.create_manual_order(
            "NSE:INFY", "BUY", "MARKET", 5.0,
            stop_loss=1470.0, take_profit=1560.0, risk_token=tok_infy,
        )
        assert ok, msg
        cash_before = eng1.cash
        orders_before = len(eng1.orders)
        assert "NSE:INFY" in eng1.positions

        # Simulate process restart with new engine reading same isolated ledger files
        eng2 = PaperTradingEngine(
            initial_cash=100000.0,
            ledger=PaperOrderLedger(**kwargs),
            risk_engine=RiskEngine(initial_capital=100000.0),
        )
        assert "NSE:INFY" in eng2.positions
        assert eng2.positions["NSE:INFY"].quantity == pytest.approx(5.0)
        assert eng2.cash == pytest.approx(cash_before, abs=0.01)
        assert len(eng2.orders) == orders_before
    finally:
        if saved_infy is not None:
            ms._states["NSE:INFY"] = saved_infy
        else:
            ms._states.pop("NSE:INFY", None)
