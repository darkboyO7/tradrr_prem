"""Regression tests for Tradrr startup failures repair.

Verifies:
1. Database & ledger float() conversion robustness against None, null, dicts, lists, and malformed types.
2. Market data feed resolution, genuine candle ingestion, and accurate provenance labelling.
3. Unavailable, missing, or stale market data strictly producing NO_TRADE (never BUY or SELL).
4. Safe read-only mode during startup (workers remain stopped, trading locked off).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any
import pytest

from core.config import settings
from core.events import DataSourceState
from core.instrument import MarketType
from desktop.service_controller import DesktopServiceController
from data.market_state import MarketStateService
from learning.ledger import PredictionLedgerService, _safe_float
from signals.fusion import run_live_intelligence_pipeline


def test_safe_float_parser_robustness() -> None:
    """Verify _safe_float handles null, non-numeric, and corrupted inputs without throwing."""
    assert _safe_float(None) is None
    assert _safe_float("") is None
    assert _safe_float("not_a_number") is None
    assert _safe_float({}) is None
    assert _safe_float([]) is None
    assert _safe_float(float("nan")) is None
    assert _safe_float(float("inf")) is None
    assert _safe_float(float("-inf")) is None
    assert _safe_float(12.34) == 12.34
    assert _safe_float("56.78") == 56.78
    assert _safe_float(0) == 0.0


def test_database_get_metrics_robustness_with_malformed_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ledger get_metrics handles NoneType, corrupted, and NO_DATA actual_return_pct."""
    ledger = PredictionLedgerService.get_instance()

    malformed_records: list[dict[str, Any]] = [
        {"prediction_id": "test_1", "outcome": "NO_DATA", "actual_return_pct": None, "confidence": None},
        {"prediction_id": "test_2", "outcome": "WIN", "actual_return_pct": 1.25, "confidence": 0.75},
        {"prediction_id": "test_3", "outcome": "LOSS", "actual_return_pct": -0.80, "confidence": "0.65"},
        {"prediction_id": "test_4", "outcome": "NEUTRAL", "actual_return_pct": None, "confidence": 0.50},
        {"prediction_id": "test_5", "outcome": "WIN", "actual_return_pct": "not_a_float", "confidence": {}},
        {"prediction_id": "test_6", "outcome": "LOSS", "actual_return_pct": [], "confidence": float("nan")},
    ]

    monkeypatch.setattr(ledger, "_resolved_outcomes", malformed_records)
    monkeypatch.setattr(ledger, "total_resolved", len(malformed_records))
    monkeypatch.setattr(ledger, "total_correct", 2)
    monkeypatch.setattr(ledger, "total_recorded", 100)

    # Must NOT raise TypeError: float() argument must be a string or a real number, not 'NoneType'
    metrics = ledger.get_metrics()
    assert isinstance(metrics, dict)
    assert metrics["total_predictions"] == 100
    assert metrics["total_resolved"] == 6
    # Returns must only contain the valid finite floats [1.25, -0.80]
    expected_expectancy = round((1.25 - 0.80) / 2, 4)
    assert metrics["expectancy_pct"] == expected_expectancy


def test_startup_sequence_all_critical_checks_pass() -> None:
    """Verify all 5 critical startup check categories pass with informative details."""
    ctrl = DesktopServiceController()
    res = ctrl.run_startup_sequence()

    assert res.data_ok is True
    assert "instruments synced" in res.data_detail

    assert res.database_ok is True
    assert "Connected" in res.database_detail
    assert "records" in res.database_detail

    assert res.models_ok is True
    assert "Production Approved:" in res.models_detail or "Candidate Model:" in res.models_detail

    assert res.market_connection_ok is True
    assert "Connected" in res.market_connection_detail

    assert res.prediction_engine_ok is True
    assert "Operational" in res.prediction_engine_detail
    if "NO_TRADE" not in res.prediction_engine_detail:
        assert "0%" not in res.prediction_engine_detail

    assert res.all_critical_ok is True


def test_market_feed_provides_genuine_price_and_preserves_provenance() -> None:
    """Verify market connection loads genuine data without fabricating fake live timestamps."""
    MarketStateService.reset_instance()
    svc = MarketStateService.get_instance()
    st = svc.ensure_instrument_state("NSE:TCS", "5m", force_refresh=True)

    assert st is not None
    assert st.last_price > 0
    assert len(st.rolling_candles_5m) > 0
    # Must be marked with appropriate source state (CACHED, REFERENCE_ONLY, or LIVE_VERIFIED if live)
    assert st.source_state in (
        DataSourceState.CACHED.value,
        DataSourceState.REFERENCE_ONLY.value,
        DataSourceState.DELAYED.value,
        DataSourceState.LIVE_VERIFIED.value,
    )
    # If market is closed, must not be falsely marked as live session
    if not st.session_open:
        assert st.source_state != DataSourceState.LIVE_VERIFIED.value


def test_unavailable_instrument_produces_no_trade() -> None:
    """Verify unknown or unmapped symbols return DATA UNAVAILABLE and strictly produce NO_TRADE."""
    res = run_live_intelligence_pipeline("NSE:TOTALLY_INVALID_SYMBOL_9999", timeframe="5m", horizon="1h")
    dec = res.get("decision")
    assert dec is not None
    assert dec.action.value == "NO_TRADE"
    assert res.get("data_quality", {}).get("passed") is False or res.get("status") in ("DATA_UNAVAILABLE", "INSTRUMENT_NOT_FOUND")


def test_quotex_otc_produces_no_trade_and_reports_unavailable() -> None:
    """Verify Quotex synthetic OTC instrument produces NO_TRADE with QUOTEX DATA UNAVAILABLE."""
    ctrl = DesktopServiceController()
    eval_res = ctrl.evaluate_instrument("QUOTEX:MSFT_OTC", timeframe="5m", horizon="1h")

    assert eval_res["signal"] == "NO-TRADE"
    assert eval_res["action"] == "NO-TRADE"
    assert eval_res["session_badge"] == "QUOTEX DATA UNAVAILABLE"
    assert eval_res["last_price"] == 0.0
    assert eval_res["candles"] == []


def test_strict_safety_background_workers_stopped_on_startup() -> None:
    """Verify startup strictly preserves read-only mode and does not start background workers."""
    ctrl = DesktopServiceController()
    # Continuous learning worker thread must not be running automatically
    from learning.controller import ContinuousLearningController
    cl_ctrl = ContinuousLearningController.get_instance()
    assert cl_ctrl._worker_thread is None or not cl_ctrl._worker_thread.is_alive()

    # Live trading must remain strictly disabled; simulated execution enabled for paper trading
    assert getattr(settings, "ENABLE_LIVE_TRADING", False) is False
    assert getattr(settings, "ENABLE_SIMULATED_EXECUTION", False) is True
    assert getattr(settings, "ENABLE_LIVE_INGESTION", False) is False
    assert getattr(settings, "ENABLE_BACKGROUND_OUTCOME_RESOLVER", False) is False
    assert getattr(settings, "ENABLE_LEARNING_CYCLE", False) is False
    assert getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False) is False
