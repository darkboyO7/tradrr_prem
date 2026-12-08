"""Trading Intelligence Platform - Multi-Currency Risk and Halt Verification Tests.

Verifies:
1. Independent portfolio risk accounting for INR and USD.
2. Independent risk limit enforcement without ungrounded raw additions.
3. Explicit timestamped exchange rate conversions via ExchangeRateService.
4. Error handling for missing or stale exchange rates.
5. Crash-safe persistence and recovery of OVER_LIMIT_HALTED state across engine restarts.
6. Non-liquidation guarantee: Open positions are never closed or liquidated to satisfy risk limits.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.instrument import MarketType
from core.universe import UniverseService
from paper_trading.currency import (
    ExchangeRate,
    ExchangeRateService,
    MissingExchangeRateError,
    StaleExchangeRateError,
    resolve_instrument_currency,
)
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger
from paper_trading.models import OrderSide, OrderStatus, OrderType, PaperOrder, PaperPosition


@pytest.fixture
def multi_currency_fixture(tmp_path: Path):
    """Create isolated multi-currency ledger and engine with known INR and USD open positions."""
    ledger_path = tmp_path / "paper_orders.jsonl"
    pos_path = tmp_path / "paper_positions.jsonl"
    outcomes_path = tmp_path / "paper_outcomes.jsonl"
    risk_path = tmp_path / "paper_risk_state.json"

    # Seed with the 3 canonical open positions:
    # 1. NSE:TCS (INR risk: 39 * (2502.3254 - 2476.68) = 1,000.17)
    # 2. NSE:INFY (INR risk: 85 * (1161.2903 - 1149.39) = 1,011.53) -> Total INR: 2,011.70
    # 3. BTC-USD (USD risk: 1 * (60015.0 - 58000.0) = 2,015.00) -> Total USD: 2,015.00
    positions = [
        {
            "position_id": "pos_test_tcs",
            "portfolio_id": "paper_portfolio_default",
            "symbol": "NSE:TCS",
            "canonical_symbol": "NSE:TCS",
            "exchange": "NSE",
            "currency": "INR",
            "side": "BUY",
            "quantity": 39.0,
            "entry_price": 2502.3254,
            "current_price": 2502.3254,
            "stop_loss": 2476.68,
            "take_profit": 3600.0,
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "fees_paid": 58.55,
            "slippage_incurred": 0.62,
            "is_open": True,
            "opened_at": "2026-11-03T02:15:20.000000+00:00",
            "updated_at": "2026-11-03T02:15:20.000000+00:00",
            "closed_at": None,
            "close_reason": None,
            "close_price": None,
            "recorded_at": "2026-11-03T02:15:20.000000+00:00",
        },
        {
            "position_id": "pos_test_infy",
            "portfolio_id": "paper_portfolio_default",
            "symbol": "NSE:INFY",
            "canonical_symbol": "NSE:INFY",
            "exchange": "NSE",
            "currency": "INR",
            "side": "BUY",
            "quantity": 85.0,
            "entry_price": 1161.2903,
            "current_price": 1161.2903,
            "stop_loss": 1149.39,
            "take_profit": 1840.0,
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "fees_paid": 59.22,
            "slippage_incurred": 0.29,
            "is_open": True,
            "opened_at": "2026-11-03T02:15:20.000000+00:00",
            "updated_at": "2026-11-03T02:15:20.000000+00:00",
            "closed_at": None,
            "close_reason": None,
            "close_price": None,
            "recorded_at": "2026-11-03T02:15:20.000000+00:00",
        },
        {
            "position_id": "pos_test_btc",
            "portfolio_id": "paper_portfolio_default",
            "symbol": "BTC-USD",
            "canonical_symbol": "BINANCE:BTCUSDT",
            "exchange": "BINANCE",
            "currency": "USD",
            "side": "BUY",
            "quantity": 1.0,
            "entry_price": 60015.0,
            "current_price": 60015.0,
            "stop_loss": 58000.0,
            "take_profit": 64000.0,
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "fees_paid": 36.00,
            "slippage_incurred": 15.0,
            "is_open": True,
            "opened_at": "2026-11-03T02:07:24.000000+00:00",
            "updated_at": "2026-11-03T02:07:24.000000+00:00",
            "closed_at": None,
            "close_reason": None,
            "close_price": None,
            "recorded_at": "2026-11-03T02:07:24.000000+00:00",
        },
    ]
    with pos_path.open("w", encoding="utf-8") as f:
        for p in positions:
            f.write(json.dumps(p) + "\n")

    ledger = PaperOrderLedger(
        ledger_path=ledger_path,
        positions_path=pos_path,
        outcomes_path=outcomes_path,
        risk_state_path=risk_path,
    )
    engine = PaperTradingEngine(
        ledger=ledger,
        initial_cash=101939.68,
        initial_cash_usd=100425.73,
    )
    return {
        "ledger": ledger,
        "engine": engine,
        "paths": {
            "ledger": ledger_path,
            "positions": pos_path,
            "outcomes": outcomes_path,
            "risk": risk_path,
        },
    }


def test_independent_currency_risk_accounting(multi_currency_fixture) -> None:
    """Verify INR and USD portfolios maintain separate risk totals without raw addition."""
    engine = multi_currency_fixture["engine"]

    risks = engine.get_open_risk_by_currency()
    assert "INR" in risks
    assert "USD" in risks

    # NSE:TCS (₹1,000.17) + NSE:INFY (₹1,011.53) = ₹2,011.70 INR
    assert abs(risks["INR"] - 2011.70) < 1.0
    # BTC-USD ($2,015.00) = $2,015.00 USD
    assert abs(risks["USD"] - 2015.00) < 1.0

    # Ensure dedicated properties match segregated totals
    assert abs(engine.equity_open_positions_risk - 2011.70) < 1.0
    assert abs(engine.crypto_open_positions_risk - 2015.00) < 1.0


def test_currency_specific_limit_enforcement(multi_currency_fixture) -> None:
    """Verify independent risk limits per currency and halt detection."""
    engine = multi_currency_fixture["engine"]

    limits = engine.get_risk_limit_by_currency()
    # INR equity is ₹101,821.91 (after open fees) -> 2% limit is ₹2,036.44. INR risk is ₹2,011.70 (within limit)
    assert abs(limits["INR"] - 2036.44) < 1.0
    assert engine.is_portfolio_risk_exceeded_for_currency("INR") is False

    # USD equity is $100,425.73 -> 2% limit is $2,008.51. USD risk is $2,015.00 (EXCEEDS limit, 100.32%)
    assert abs(limits["USD"] - 2008.51) < 1.0
    assert engine.is_portfolio_risk_exceeded_for_currency("USD") is True

    statuses = engine.get_risk_status_by_currency()
    assert statuses["INR"] == "NORMAL"
    assert statuses["USD"] == "OVER_LIMIT_HALTED"
    # Overall engine status reports OVER_LIMIT_HALTED because USD sub-portfolio is breached
    assert engine.portfolio_risk_status == "OVER_LIMIT_HALTED"


def test_order_rejection_in_halted_currency(multi_currency_fixture) -> None:
    """Verify new orders in halted currencies or exceeding limits are rejected with explicit risk error."""
    from core.tokens import RiskApprovalToken
    from risk.engine import RiskEngine

    engine = multi_currency_fixture["engine"]
    risk_eng = RiskEngine(initial_capital=500000.0)

    # 1. USD is currently OVER_LIMIT_HALTED -> Any new USD order must be rejected immediately
    ok_u, tok_u, _ = risk_eng.issue_manual_approval_token(
        symbol="BTC-USD", action="BUY", quantity=0.1, price=60000.0, stop_loss=58000.0, take_profit=64000.0
    )
    assert ok_u and tok_u is not None
    usd_sig = {
        "signal": "BUY",
        "symbol": "BTC-USD",
        "entry_price": 60000.0,
        "stop_loss": 58000.0,
        "take_profit": 64000.0,
        "risk_token": tok_u,
    }
    success_usd, order_usd, reason_usd = engine.process_approved_signal(usd_sig, auto_source="MULTI_CURR_TEST")
    assert success_usd is False
    assert order_usd is None
    assert "USD" in reason_usd and "OVER_LIMIT_HALTED" in reason_usd

    # 2. INR SELL order that would breach the remaining ₹24.74 risk buffer is rejected safely (PORTFOLIO_RISK_EXCEEDED)
    tok_i = RiskApprovalToken(
        symbol="NSE:RELIANCE",
        action="SELL",
        approved_quantity=1.0,
        price_bound=2400.0,
        stop_loss=2600.0,
        take_profit=2300.0,
    ).sign()
    inr_sig = {
        "signal": "SELL",
        "symbol": "RELIANCE",
        "quantity": 1.0,
        "entry_price": 2500.0,
        "stop_loss": 2600.0,
        "take_profit": 2300.0,
        "risk_token": tok_i,
    }
    success_inr, order_inr, reason_inr = engine.process_approved_signal(inr_sig, auto_source="MULTI_CURR_TEST")
    assert success_inr is False
    assert order_inr.status == OrderStatus.REJECTED
    assert order_inr.rejection_code == "PORTFOLIO_RISK_EXCEEDED"
    assert "INR" in reason_inr or "limit" in reason_inr.lower() or "exceed" in reason_inr.lower()

    # Positions remain open (non-liquidation)
    assert len(engine.positions) == 3


def test_consolidated_risk_conversion_grounding(multi_currency_fixture) -> None:
    """Verify consolidated risk reporting strictly uses explicit timestamped exchange rates."""
    engine = multi_currency_fixture["engine"]

    rep = engine.get_consolidated_risk(base_currency="INR")
    assert rep["base_currency"] == "INR"
    assert "risk_by_currency" in rep
    assert "conversion_details" in rep

    details = {c["currency"]: c for c in rep["conversion_details"]}
    # INR identity conversion
    assert details["INR"]["rate"] == 1.0
    assert details["INR"]["rate_source"] == "IDENTITY"

    # USD conversion
    usd_conv = details["USD"]
    assert usd_conv["rate"] == 84.50
    assert usd_conv["rate_source"] == "AUTHORITATIVE_REFERENCE_RBI"
    assert abs(usd_conv["converted_amount"] - (2015.00 * 84.50)) < 1.0

    # Total consolidated risk = 2,011.70 + (2,015.00 * 84.50) = 172,279.20 INR
    assert abs(rep["consolidated_risk"] - 172279.20) < 5.0


def test_stale_and_missing_exchange_rate_handling() -> None:
    """Verify StaleExchangeRateError and MissingExchangeRateError exceptions."""
    svc = ExchangeRateService()
    # Stale rate
    stale_ts = datetime.now(UTC) - timedelta(days=10)
    svc.register_rate("GBP", "INR", rate=105.0, timestamp=stale_ts, max_age_seconds=86400.0)

    with pytest.raises(StaleExchangeRateError):
        svc.get_rate("GBP", "INR")

    # Missing rate
    with pytest.raises(MissingExchangeRateError):
        svc.get_rate("JPY", "INR")


def test_halt_state_persistence_and_recovery(multi_currency_fixture) -> None:
    """Verify OVER_LIMIT_HALTED state persists to disk and recovers cleanly upon restart."""
    test_ledger_path = multi_currency_fixture["paths"]["ledger"]
    test_pos_path = multi_currency_fixture["paths"]["positions"]
    test_outcomes_path = multi_currency_fixture["paths"]["outcomes"]
    test_risk_path = multi_currency_fixture["paths"]["risk"]

    # Start initial engine instance
    ledger1 = PaperOrderLedger(
        ledger_path=test_ledger_path,
        positions_path=test_pos_path,
        outcomes_path=test_outcomes_path,
        risk_state_path=test_risk_path,
    )
    engine1 = PaperTradingEngine(
        ledger=ledger1,
        initial_cash=101939.68,
        initial_cash_usd=100425.73,
    )

    assert engine1.portfolio_risk_status == "OVER_LIMIT_HALTED"
    assert test_risk_path.exists()

    # Read persisted state
    saved_state = json.loads(test_risk_path.read_text(encoding="utf-8"))
    assert saved_state["status_by_currency"]["USD"] == "OVER_LIMIT_HALTED"
    assert saved_state["is_portfolio_risk_exceeded"] is True

    # Simulate process termination and restart with a new engine instance
    ledger2 = PaperOrderLedger(
        ledger_path=test_ledger_path,
        positions_path=test_pos_path,
        outcomes_path=test_outcomes_path,
        risk_state_path=test_risk_path,
    )
    engine2 = PaperTradingEngine(
        ledger=ledger2,
        initial_cash=101939.68,
        initial_cash_usd=100425.73,
    )

    # Must recover in OVER_LIMIT_HALTED state
    assert engine2.portfolio_risk_status == "OVER_LIMIT_HALTED"
    assert engine2.is_portfolio_risk_exceeded_for_currency("USD") is True
    assert engine2.is_portfolio_risk_exceeded is True

    # Open positions must remain untouched and unliquidated
    assert len(engine2.positions) == 3
