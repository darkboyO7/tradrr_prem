"""Phase 14.6 Isolation, Subprocess Storage Injection, and Quotex Dual-Mode Acceptance Tests."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.config import settings
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    build_isolated_storage_env,
    is_subpath_of,
)
from core.tokens import (
    RiskApprovalToken,
    TokenReplayCache,
    TokenReplayStore,
    verify_risk_token_for_order,
    write_managed_risk_secret_file,
)
from forex.paper.execution import ForexPaperTradingEngine
from learning.ledger import PredictionLedgerService, PROD_LEDGER_FILE_PATH, PROD_PENDING_LEDGER_FILE_PATH
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from risk.engine import RiskEngine
from signals.forecast import ProbabilisticForecast


def _build_csv_fixture(path: Path, n_bars: int = 60) -> Path:
    base_dt = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    lines = ["timestamp,open,high,low,close,volume"]
    price = 1.08000
    for i in range(n_bars):
        ts = base_dt + timedelta(minutes=5 * i)
        o = price
        h = round(o + 0.00045, 5)
        l = round(o - 0.00025, 5)
        c = round(o + 0.00028, 5)
        lines.append(f"{ts.isoformat()},{o:.5f},{h:.5f},{l:.5f},{c:.5f},0")
        if i == 10:
            # Intentional duplicate timestamp to verify audit detection
            lines.append(f"{ts.isoformat()},{o:.5f},{h:.5f},{l:.5f},{c:.5f},0")
        price = c
    # Intentional invalid rows
    lines.append(f"{(base_dt + timedelta(minutes=5 * n_bars)).isoformat()},1.09,1.10,1.08,1.095,inf")
    lines.append("BAD_TZ,1.09,1.10,1.08,1.095,100")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _build_json_fixture(path: Path, n_bars: int = 40) -> Path:
    base_dt = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
    rows = []
    price = 1.09100
    for i in range(n_bars):
        ts = base_dt + timedelta(minutes=15 * i)
        o = price
        h = round(o + 0.00050, 5)
        l = round(o - 0.00030, 5)
        c = round(o + 0.00022, 5)
        rows.append({
            "timestamp": ts.isoformat(),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": 125.0 + i,
        })
        price = c
    path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return path


def test_token_replay_store_explicit_injection_and_engines(tmp_path: Path) -> None:
    """Verify explicit TokenReplayStore/TokenReplayCache injection into engines and verification."""
    assert TokenReplayStore is TokenReplayCache

    explicit_db = tmp_path / "custom_replay" / "injected_replay.db"
    tok = RiskApprovalToken(
        prediction_id="pred_p146_001",
        symbol="NSE:TCS",
        action="BUY",
        approved_quantity=5.0,
        price_bound=3510.0,
        stop_loss=3450.0,
        take_profit=3600.0,
        quantity_unit="UNITS",
        order_type="MARKET",
        account_id="paper_portfolio_default",
        currency="INR",
    ).sign()

    ok1, code1, _ = verify_risk_token_for_order(
        token=tok,
        order_symbol="NSE:TCS",
        order_action="BUY",
        order_quantity=5.0,
        order_price=3500.0,
        consume=True,
        replay_db_path=explicit_db,
    )
    assert ok1 is True and code1 == "OK"
    assert explicit_db.exists()

    ok2, code2, _ = verify_risk_token_for_order(
        token=tok,
        order_symbol="NSE:TCS",
        order_action="BUY",
        order_quantity=5.0,
        order_price=3500.0,
        consume=True,
        replay_db_path=explicit_db,
    )
    assert ok2 is False and code2 == "TOKEN_REPLAYED"

    pt_dir = tmp_path / "injected_paper"
    pt_engine = PaperTradingEngine(storage_dir=pt_dir)
    assert pt_engine.replay_db_path == pt_dir / "token_replay.db"
    assert pt_engine._ledger.ledger_path == pt_dir / "paper_order_ledger.jsonl"

    fx_dir = tmp_path / "injected_forex"
    fx_engine = ForexPaperTradingEngine(storage_dir=fx_dir)
    assert fx_engine.replay_db_path == fx_dir / "token_replay.db"
    assert fx_engine.orders_ledger_file == fx_dir / "forex_paper_ledger.jsonl"
    assert fx_engine.account_state_path == fx_dir / "forex_account_state.json"


def test_prediction_ledger_service_explicit_injection(tmp_path: Path) -> None:
    """Verify PredictionLedgerService explicit storage_dir injection and singleton re-binding."""
    dir_a = tmp_path / "ledger_a"
    dir_b = tmp_path / "ledger_b"

    svc_a = PredictionLedgerService.get_instance(storage_dir=dir_a, load_persisted=False)
    assert is_subpath_of(svc_a.ledger_file, dir_a)
    assert is_subpath_of(svc_a.pending_ledger_file, dir_a)

    fc = ProbabilisticForecast(
        symbol="NSE:TCS",
        forecast_horizon="15m",
        horizon_seconds=900,
        target_time=datetime.now(UTC) + timedelta(minutes=15),
        entry_reference_price=3500.0,
        action=SignalAction.BUY,
        prob_up=0.72,
        prob_down=0.14,
        prob_flat=0.14,
        confidence=0.72,
        expected_return_pct=0.8,
        expected_volatility_pct=0.45,
        target_price=3550.0,
        invalidation_stop_price=3460.0,
        target_hit_probability=0.68,
        stop_hit_probability=0.22,
        risk_reward_ratio=1.25,
        expected_holding_period_minutes=15.0,
    )
    pred_id = svc_a.record_forecast(fc, canonical_symbol="NSE:TCS", market="NSE")
    assert pred_id
    assert (dir_a / "pending_predictions.jsonl").exists()
    assert pred_id in (dir_a / "pending_predictions.jsonl").read_text(encoding="utf-8")

    # Switching singleton to dir_b rebinds cleanly without touching dir_a or prod
    svc_b = PredictionLedgerService.get_instance(storage_dir=dir_b, load_persisted=False)
    assert is_subpath_of(svc_b.ledger_file, dir_b)
    assert pred_id not in svc_b._active_predictions


def test_subprocess_full_storage_isolation(tmp_path: Path) -> None:
    """Prove every DB, JSONL, snapshot, and log written inside a child subprocess stays inside iso_root."""
    iso_root = tmp_path / "subproc_iso_root"
    secret_hex = secrets.token_hex(32)
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.update(build_isolated_storage_env(iso_root, enforce_strict=True, risk_secret_key=secret_hex))

    child_code = """
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from core.recovery.snapshot import SnapshotManager
from core.storage_paths import (
    PROD_DATA_DIR,
    PROD_LOGS_DIR,
    assert_isolated_storage_write,
    is_subpath_of,
)
from core.tokens import RiskApprovalToken, TokenReplayStore, verify_risk_token_for_order
from core.universe import UniverseService
from desktop.app import setup_desktop_file_logging
from forex.paper.execution import ForexPaperTradingEngine
from learning.controller import ContinuousLearningController
from learning.ledger import PredictionLedgerService, PROD_LEDGER_FILE_PATH, PROD_PENDING_LEDGER_FILE_PATH
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.fsm import AutonomousTradingFSM
from paper_trading.reporting import PaperTradingReporter
from signals.forecast import ProbabilisticForecast

iso = Path(__import__('os').environ['JARVIS_STORAGE_ROOT']).resolve()

# 1. Fail-closed guardrails block production mutations even outside pytest when JARVIS_ENFORCE_ISOLATED_STORAGE=1
for bad_target in [PROD_LEDGER_FILE_PATH, PROD_PENDING_LEDGER_FILE_PATH, PROD_DATA_DIR / 'paper_trading' / 'token_replay.db', PROD_LOGS_DIR / 'desktop_app.log']:
    try:
        assert_isolated_storage_write(bad_target)
        raise AssertionError(f"Expected PermissionError for {bad_target}")
    except PermissionError:
        pass

# 2. Exercise TokenReplayStore + PaperTradingEngine + FSM + Reporter + SnapshotManager
replay = TokenReplayStore.get_instance()
assert is_subpath_of(replay.db_path, iso), f"Replay leaked: {replay.db_path}"

tok = RiskApprovalToken(
    prediction_id="pred_sub_1",
    symbol="NSE:INFY",
    action="BUY",
    approved_quantity=2.0,
    price_bound=1520.0,
    stop_loss=1480.0,
    take_profit=1580.0,
    quantity_unit="UNITS",
    order_type="MARKET",
    account_id="paper_portfolio_default",
    currency="INR",
).sign()
ok, code, _ = verify_risk_token_for_order(tok, "NSE:INFY", "BUY", 2.0, 1510.0, consume=True)
assert ok and code == "OK"

pt = PaperTradingEngine.get_instance()
assert is_subpath_of(pt._ledger.ledger_path, iso)
fsm = AutonomousTradingFSM.get_instance(engine=pt)
assert is_subpath_of(fsm.persistence_path, iso)
fsm._persist_state()
rep = PaperTradingReporter(engine=pt).generate_report()
snap_meta = SnapshotManager().create_snapshot(pt, snapshot_id="subproc_snap_1")
assert is_subpath_of(snap_meta.file_path, iso)

# 3. PredictionLedgerService + ForexPaperTradingEngine + Universe sync + Desktop logger
ledger = PredictionLedgerService.get_instance(load_persisted=False)
assert is_subpath_of(ledger.ledger_file, iso)
assert is_subpath_of(ledger.pending_ledger_file, iso)
fc = ProbabilisticForecast(
    symbol="NSE:INFY",
    forecast_horizon="15m",
    horizon_seconds=900,
    target_time=datetime.now(UTC) + timedelta(minutes=15),
    entry_reference_price=1510.0,
    action=SignalAction.BUY,
    prob_up=0.70,
    prob_down=0.15,
    prob_flat=0.15,
    confidence=0.70,
    expected_return_pct=0.9,
    expected_volatility_pct=0.50,
    target_price=1550.0,
    invalidation_stop_price=1480.0,
    target_hit_probability=0.66,
    stop_hit_probability=0.24,
    risk_reward_ratio=1.5,
    expected_holding_period_minutes=15.0,
)
ledger.record_forecast(fc, canonical_symbol="NSE:INFY", market="NSE")

fx = ForexPaperTradingEngine.get_instance()
assert is_subpath_of(fx.positions_file, iso)
assert is_subpath_of(fx.orders_ledger_file, iso)

ctrl = ContinuousLearningController.get_instance()
assert is_subpath_of(ctrl.state_file, iso)
assert is_subpath_of(ctrl.audit_log_file, iso)

UniverseService._synced = False
UniverseService.sync_universe(persist_log=True)
setup_desktop_file_logging()
import logging
logging.getLogger("phase14_6.isolation_probe").info("Isolated subprocess desktop logging active")
logging.shutdown()

# Close log handlers before exit
import logging
for h in list(logging.getLogger().handlers):
    try:
        h.close()
        logging.getLogger().removeHandler(h)
    except Exception:
        pass
print("SUBPROC_ISOLATION_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", child_code],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "SUBPROC_ISOLATION_OK" in proc.stdout

    expected_artifacts = [
        iso_root / "data" / "paper_trading" / "token_replay.db",
        iso_root / "data" / "paper_trading" / "paper_order_ledger.jsonl",
        iso_root / "data" / "paper_trading" / "paper_performance_report.json",
        iso_root / "data" / "paper_trading" / "fsm_state.json",
        iso_root / "data" / "paper_trading" / "forex_account_state.json",
        iso_root / "data" / "ledger" / "pending_predictions.jsonl",
        iso_root / "data" / "snapshots" / "subproc_snap_1.json",
        iso_root / "data" / "universe" / "universe_sync_log.jsonl",
        iso_root / "logs" / "desktop_app.log",
    ]
    for art in expected_artifacts:
        assert art.exists(), f"Missing expected isolated artifact: {art}"


def test_quotex_dual_modes_and_true_restart_persistence(tmp_path: Path) -> None:
    """Verify Quotex historical/import + desktop restart reconstruction + unavailable live mode across two subprocesses."""
    iso_root = tmp_path / "qx_restart_iso"
    csv_path = _build_csv_fixture(tmp_path / "qx_eurusd_otc_5m.csv", n_bars=60)
    json_path = _build_json_fixture(tmp_path / "qx_eurusd_15m.json", n_bars=40)
    secret_hex = secrets.token_hex(32)

    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env.update(build_isolated_storage_env(iso_root, enforce_strict=True, risk_secret_key=secret_hex))

    phase1_script = f"""
import asyncio, json
from PySide6.QtWidgets import QApplication
from desktop.service_controller import DesktopServiceController
from desktop.quotex_tab import QuotexWorkspaceWidget
from market_data.providers.quotex.exceptions import QuotexUnsupportedAPIError
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.models import OrderSide, OrderType, PaperOrder
from risk.engine import RiskEngine
from signals.fusion import FinalSignalDecision

app = QApplication.instance() or QApplication([])
ctrl = DesktopServiceController()

# Check live mode is honestly UNAVAILABLE
live_st = ctrl.get_quotex_live_mode_status()
assert live_st["live_mode_status"] == "UNAVAILABLE", live_st
assert live_st["official_api_documented"] is False
assert live_st["authorized"] is False
assert live_st["historical_import_mode"] == "ACTIVE"

# Check connect(allow_direct=True) fails closed
prov = QuotexMarketDataProvider.get_instance()
try:
    asyncio.run(prov.connect(allow_direct=True))
    raise AssertionError("Expected QuotexUnsupportedAPIError")
except QuotexUnsupportedAPIError:
    pass

# Historical import via Desktop UI widget (CSV + JSON)
w = QuotexWorkspaceWidget(ctrl)
assert "QUOTEX DATA UNAVAILABLE" in w.lbl_qx_mode_badge.text()
assert "UNAVAILABLE" in w.lbl_qx_live_status.text()

rec_csv = w.import_file(r"{csv_path}", symbol="QUOTEX:EURUSD_OTC", timeframe="5m", skip_invalid_rows=True)
assert rec_csv["status"] == "PARTIAL" and rec_csv["imported_count"] == 61 and rec_csv["total_stored"] == 60
rec_json = w.import_file(r"{json_path}", symbol="QUOTEX:EURUSD", timeframe="15m", skip_invalid_rows=True)
assert rec_json["status"] == "SUCCESS" and rec_json["imported_count"] == 40
w.run_analysis()

w.cmb_qx_tf.setCurrentText("5m")
w.select_instrument("QUOTEX:EURUSD_OTC")
w.run_analysis()
assert "IMPORTED HISTORICAL" in w.lbl_qx_mode_badge.text()
assert w.table_qx_prediction_history.rowCount() >= 2
assert w._last_analysis["is_live_verified"] is False
assert w._last_analysis["freshness_label"] == "IMPORTED_HISTORICAL"

# RiskEngine and PaperTradingEngine permanently block Quotex execution
r_eng = RiskEngine()
dec = r_eng.evaluate_trade(
    FinalSignalDecision(symbol="QUOTEX:EURUSD_OTC", action=SignalAction.BUY, confidence=0.95, entry_price=1.09, stop_loss=1.08, take_profit=1.11, risk_reward_ratio=2.0),
    requested_quantity=10.0,
)
assert dec.approval_token is None and dec.rejection_code == "QUOTEX_EXECUTION_QUARANTINED"

pt = PaperTradingEngine.get_instance()
ord_res = pt.execute_order(
    PaperOrder(symbol="EURUSD_OTC", canonical_symbol="QUOTEX:EURUSD_OTC", exchange="QUOTEX", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=1.0, requested_price=1.09),
    current_market_price=1.09,
    risk_token=None,
)
assert ord_res.rejection_code == "QUOTEX_EXECUTION_QUARANTINED"
print("PHASE1_IMPORT_OK")
"""

    p1 = subprocess.run(
        [sys.executable, "-c", phase1_script],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert p1.returncode == 0, f"Phase 1 STDOUT:\n{p1.stdout}\nSTDERR:\n{p1.stderr}"
    assert "PHASE1_IMPORT_OK" in p1.stdout

    # Simulated Desktop Application Restart in fresh Subprocess 2 pointing at same iso_root
    phase2_restart_script = """
from PySide6.QtWidgets import QApplication
from desktop.service_controller import DesktopServiceController
from desktop.quotex_tab import QuotexWorkspaceWidget

app = QApplication.instance() or QApplication([])
ctrl = DesktopServiceController()

# Before creating widget, verify prediction history & candle store survived process termination
prior_preds = ctrl.get_quotex_prediction_history(symbol="QUOTEX:EURUSD_OTC", limit=20)
assert len(prior_preds) >= 1, f"Expected persisted prediction history across restart, got {prior_preds}"
assert prior_preds[0]["provenance"] == "IMPORTED_HISTORICAL"
assert prior_preds[0]["is_live_verified"] is False
assert prior_preds[0]["action"] == "NO-TRADE (QUARANTINED)"

# Reconstruct Desktop Quotex Workspace UI from disk across restart
w = QuotexWorkspaceWidget(ctrl)
assert "IMPORTED HISTORICAL (READ-ONLY)" in w.lbl_qx_mode_badge.text()
assert "LIVE MODE: UNAVAILABLE" in w.lbl_qx_live_status.text()
assert w.table_qx_candles.rowCount() == 60
assert w.table_qx_import_history.rowCount() >= 2
assert w.table_qx_prediction_history.rowCount() >= 2
ev = ctrl.evaluate_instrument("QUOTEX:EURUSD_OTC", timeframe="5m", horizon="1h")
prov_meta = ev["data_provenance"]
assert prov_meta["freshness_label"] == "IMPORTED_HISTORICAL", prov_meta
assert prov_meta["is_live_verified"] is False, prov_meta
print("PHASE2_RESTART_OK")
"""

    p2 = subprocess.run(
        [sys.executable, "-c", phase2_restart_script],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert p2.returncode == 0, f"Phase 2 Restart STDOUT:\n{p2.stdout}\nSTDERR:\n{p2.stderr}"
    assert "PHASE2_RESTART_OK" in p2.stdout
