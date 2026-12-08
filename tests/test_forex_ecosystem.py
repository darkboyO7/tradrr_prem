"""Comprehensive Integration & Acceptance Test Suite for Tradrr Forex Ecosystem.

Validates:
1. Currency Pair Specifications (30 pairs, pip sizes, categories, lot constraints).
2. Global 24/5 Sessions & Market Overlap calculations.
3. Pip Value & Position Sizing Risk Budgeting (1% risk model).
4. Scale-Invariant Feature Extraction & Technical Indicators (EMA, BB, RSI, MACD, Pivots).
5. Market Regime Detection & Abnormal Spread Gating.
6. Calibrated Directional Prediction Engine (BUY, SELL, NO_TRADE, Shannon entropy).
7. Market Scanner Ranking & Filtering.
8. Simulated Paper Trading Engine (Fills, Commissions, Mark-to-Market, Recovery).
9. Continuous Learning & Outcome Resolution Lifecycle.
10. Desktop Service Controller & PySide6 UI Subtab Integration.
"""

from __future__ import annotations

import sys
import pytest
from datetime import UTC, datetime

from PySide6.QtWidgets import QApplication

from core.symbol_resolver import SymbolResolver
from data.contracts.forex_contract import ForexCandleContractV1, PriceBasis
from desktop.forex_tab import ForexEcosystemWidget
from desktop.service_controller import DesktopServiceController
from forex.analysis.indicators import ForexTechnicalIndicators
from forex.analysis.regimes import ForexRegimeDetector, ForexTrendRegime
from forex.learning.lifecycle import ForexLearningLifecycle
from forex.paper.execution import ForexPaperTradingEngine
from forex.prediction.engine import ForexPredictionEngine
from forex.providers.base import ForexQuote
from forex.providers.manager import ForexProviderManager
from forex.registry import ForexPairCategory, ForexRegistry
from forex.risk.pip_calculator import ForexPipCalculator
from forex.risk.position_sizing import ForexPositionSizer
from forex.scanner.engine import ForexScannerService


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


def test_forex_registry_specifications() -> None:
    """Verifies that all 30 currency pairs are defined with correct pip sizes and categories."""
    pairs = ForexRegistry.get_all_pairs()
    assert len(pairs) == 30

    # Verify majors (7 pairs)
    majors = ForexRegistry.get_by_category(ForexPairCategory.MAJOR)
    major_syms = {p.symbol for p in majors}
    assert major_syms == {"EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD"}

    # Verify JPY vs non-JPY pip sizing
    eurusd = ForexRegistry.get("EURUSD")
    assert eurusd is not None
    assert eurusd.pip_size == 0.0001
    assert eurusd.price_precision == 5
    assert eurusd.is_jpy_pair is False

    usdjpy = ForexRegistry.get("USDJPY")
    assert usdjpy is not None
    assert usdjpy.pip_size == 0.01
    assert usdjpy.price_precision == 3
    assert usdjpy.is_jpy_pair is True

    # Verify INR pairs
    usdinr = ForexRegistry.get("USDINR")
    assert usdinr is not None
    assert usdinr.pip_size == 0.01
    assert usdinr.category == ForexPairCategory.EXOTIC


def test_symbol_resolver_forex_coverage() -> None:
    """Verifies that SymbolResolver canonicalizes all 30 Forex pairs without errors."""
    for p in ForexRegistry.get_all_pairs():
        res = SymbolResolver.resolve(p.symbol)
        assert res.market.value == "FOREX"
        assert res.canonical_symbol == p.canonical_symbol
        assert res.base_currency == p.base_currency
        assert res.quote_currency == p.quote_currency


def test_pip_calculator_values() -> None:
    """Verifies pip value calculations for standard, mini, and micro lots."""
    calc = ForexPipCalculator()
    pv_std = calc.calculate_pip_value("EURUSD", lots=1.0, account_currency="USD")
    assert abs(pv_std - 10.0) < 1e-4

    pv_mini = calc.calculate_pip_value("EURUSD", lots=0.10, account_currency="USD")
    assert abs(pv_mini - 1.0) < 1e-4

    pv_micro = calc.calculate_pip_value("EURUSD", lots=0.01, account_currency="USD")
    assert abs(pv_micro - 0.10) < 1e-4


def test_position_sizing_1pct_risk() -> None:
    """Verifies position sizing risk model respects 1% equity risk and leverage caps."""
    sizer = ForexPositionSizer()
    equity = 100000.0  # $100k account
    # Entry 1.1000, SL 1.0950 = 50 pips risk
    res = sizer.calculate_order_sizing(
        symbol="EURUSD",
        entry_price=1.1000,
        stop_loss_price=1.0950,
        account_equity=equity,
        free_margin=equity,
        risk_pct=0.01,
        max_risk_amount=1000.0,
        account_currency="USD",
    )
    assert res.is_valid is True
    assert res.lots > 0.0
    assert abs(res.lots - 2.0) <= 0.02
    assert res.risk_budget == 1000.0


def test_technical_indicators_computation() -> None:
    """Verifies EMA, BB, RSI, MACD, and Pivots computation on synthetic sample data."""
    now = datetime.now(UTC)
    candles = []
    base_p = 1.1000
    for i in range(60):
        p = base_p + (i * 0.0002)
        candles.append({
            "open": p - 0.0001,
            "high": p + 0.0003,
            "low": p - 0.0002,
            "close": p + 0.0001,
            "volume": 100.0,
            "timestamp": now.isoformat(),
        })

    df = ForexTechnicalIndicators.to_dataframe(candles)
    assert len(df) == 60
    assert "close" in df.columns

    ind = ForexTechnicalIndicators.compute_all_indicators(df, pip_size=0.0001)
    assert "rsi_14" in ind
    assert "macd" in ind
    assert "ema_9" in ind
    assert "bb_upper" in ind
    assert "pivots_classic" in ind
    assert "pivots_camarilla" in ind
    assert ind["rsi_14"] > 50.0


def test_regime_detector_and_spread_gating() -> None:
    """Verifies market regime detection and abnormal spread gating."""
    # Wednesday 14:00 UTC (active London/NY overlap session) for deterministic market open testing
    now = datetime(2026, 11, 4, 14, 0, 0, tzinfo=UTC)
    ind = {
        "rsi_14": 65.0,
        "adx_14": 30.0,
        "plus_di": 28.0,
        "minus_di": 12.0,
        "natr_14": 0.08,
        "ema_9": 1.1050,
        "ema_21": 1.1030,
        "ema_50": 1.1000,
        "bb_percent_b": 0.85,
    }

    # Normal spread test
    rep_normal = ForexRegimeDetector.evaluate_regime("EURUSD", 1.1060, ind, current_spread_pips=1.0, now_utc=now)
    assert rep_normal.trend_regime in (ForexTrendRegime.BULLISH, ForexTrendRegime.STRONG_BULLISH)
    assert rep_normal.is_abnormal_spread is False

    # Abnormal spread test (EURUSD typical is 1.2 pips, test with 10.0 pips)
    rep_abnormal = ForexRegimeDetector.evaluate_regime("EURUSD", 1.1060, ind, current_spread_pips=10.0, now_utc=now)
    assert rep_abnormal.is_abnormal_spread is True


def test_prediction_engine_evaluation() -> None:
    """Verifies that ForexPredictionEngine evaluates market state and outputs calibrated predictions."""
    now = datetime.now(UTC)
    candles = []
    base_p = 1.1200
    for i in range(40):
        candles.append(ForexCandleContractV1(
            schema_version="v1.0",
            symbol="EURUSD",
            provider="KRAKEN_FX_DIRECT",
            native_interval="5m",
            price_basis=PriceBasis.BID,
            open=base_p + (i * 0.0001),
            high=base_p + (i * 0.0001) + 0.0002,
            low=base_p + (i * 0.0001) - 0.0001,
            close=base_p + (i * 0.0001) + 0.0001,
            volume=50.0,
            is_closed=True,
            timestamp_utc=now.isoformat(),
            retrieved_at_utc=now.isoformat(),
        ))

    pred = ForexPredictionEngine.evaluate(
        symbol="EURUSD",
        candles=candles,
        current_price=1.1240,
        spread_pips=1.0,
        timeframe="5m",
        horizon="1h",
    )
    assert pred.symbol == "EURUSD"
    assert pred.signal in ("BUY", "SELL", "NO_TRADE")
    assert 0 <= pred.confidence_pct <= 100
    assert abs((pred.p_buy + pred.p_neutral + pred.p_sell) - 1.0) < 1e-3
    assert pred.uncertainty_level in ("LOW", "MODERATE", "HIGH")
    assert len(pred.why_bullets) > 0


def test_paper_trading_execution_lifecycle(monkeypatch) -> None:
    """Verifies simulated paper order opening, mark-to-market updates, and manual position closing."""
    from types import SimpleNamespace
    from risk.engine import RiskEngine

    engine = ForexPaperTradingEngine.get_instance()
    initial_cash = engine.account.balance
    monkeypatch.setattr(
        engine._provider_mgr,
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
    risk_eng = RiskEngine(initial_capital=100000.0)
    ok_t, fx_tok, msg_t = risk_eng.issue_manual_approval_token(
        symbol="FX:EURUSD",
        action="BUY",
        quantity=10000.0,
        price=1.0850,
        stop_loss=1.0800,
        take_profit=1.0950,
    )
    assert ok_t and fx_tok is not None, msg_t

    # Open simulated position
    ok, pos, msg = engine.open_position(
        symbol="EURUSD",
        side="BUY",
        lots=0.10,
        stop_loss=1.0800,
        take_profit=1.0950,
        risk_token=fx_tok,
    )
    assert ok is True, msg
    assert pos is not None
    assert pos.symbol == "EURUSD"
    assert pos.lots == 0.10
    assert pos.position_id in engine.positions
    assert engine.account.margin_used > 0.0

    # Mark-to-market update
    engine.update_ticks()
    assert engine.account.equity > 0.0

    # Close position
    ok_close, pnl, msg_close = engine.close_position(pos.position_id, exit_reason="TEST_CLOSE")
    assert ok_close is True
    assert pos.position_id not in engine.positions
    assert engine.account.margin_used == 0.0
    # Net change should reflect commissions and realized P&L
    assert abs(engine.account.balance - (initial_cash + pnl)) < 1e-4


def test_learning_lifecycle_recording() -> None:
    """Verifies that point-in-time predictions are written to disk and performance summary is available."""
    lifecycle = ForexLearningLifecycle.get_instance()
    pred_res = ForexPredictionEngine.evaluate(
        symbol="EURUSD",
        candles=[],
        current_price=1.1250,
        spread_pips=1.0,
    )
    pid = lifecycle.record_prediction(pred_res)
    assert pid.startswith("pred_fx_")

    summary = lifecycle.get_performance_summary()
    assert summary["total_predictions"] >= 1
    assert "win_rate_pct" in summary


def test_desktop_service_controller_forex_methods() -> None:
    """Verifies that DesktopServiceController exposes all required Forex convenience methods."""
    ctrl = DesktopServiceController()

    # 1. Overview
    ov = ctrl.get_forex_overview()
    assert "market_open" in ov
    assert "active_sessions" in ov
    assert ov["total_pairs_tracked"] == 30
    assert "account" in ov

    # 2. Watchlist
    wl = ctrl.get_forex_watchlist()
    assert len(wl) == 30
    first = wl[0]
    assert "display_symbol" in first
    assert "category" in first
    assert "bid" in first
    assert "ask" in first
    assert "spread_pips" in first

    # 3. Pair Evaluation
    ev = ctrl.evaluate_forex_pair("EURUSD", timeframe="5m", horizon="1h")
    assert ev["status"] == "OK"
    assert "prediction" in ev
    assert "indicators" in ev
    assert "regime" in ev

    # 4. Scanner
    scan = ctrl.scan_forex_market(category="MAJOR", signal_filter="ALL", limit=5)
    assert "total_pairs_scanned" in scan
    assert "actionable_opportunities" in scan


def test_forex_desktop_ui_widget_initialization() -> None:
    """Verifies that ForexEcosystemWidget initializes all 7 subtabs without PySide6 errors."""
    app = _get_qapp()
    ctrl = DesktopServiceController()
    widget = ForexEcosystemWidget(ctrl)

    try:
        assert widget.subtabs.count() == 7
        assert widget.subtabs.tabText(0).strip() == "1. Overview & Watchlist"
        assert widget.subtabs.tabText(1).strip() == "2. Live Charts & Indicators"
        assert widget.subtabs.tabText(2).strip() == "3. Signals & Analysis"
        assert widget.subtabs.tabText(3).strip() == "4. Market Scanner"
        assert widget.subtabs.tabText(4).strip() == "5. Paper Trading (Simulated)"
        assert widget.subtabs.tabText(5).strip() == "6. Continuous Learning"
        assert widget.subtabs.tabText(6).strip() == "7. Feeds & Credentials"

        # Verify child widgets exist
        assert widget.table_watchlist.columnCount() == 8
        assert widget.forex_chart_widget is not None
        assert widget.table_indicators.columnCount() == 2
        assert widget.table_scanner.columnCount() == 9
        assert widget.table_positions.columnCount() == 9
        assert widget.table_learning_ledger.columnCount() == 8
        assert widget.table_providers.columnCount() == 5
    finally:
        widget.deleteLater()
