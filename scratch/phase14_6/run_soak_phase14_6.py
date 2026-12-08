"""JARVIS Phase 14.6 — Dedicated Persistent Storage Multi-Subsystem Soak Harness.

Proves storage isolation BEFORE starting, monitors production storage paths throughout
every soak cycle, and writes all state/ledgers/replay DB/logs strictly inside `--storage-root`.
Supports `--duration 86400` for uninterrupted 24-hour soak execution.
Never counts shorter runs toward the 24-hour gate (`meets_24h_requirement`).
"""

from __future__ import annotations

import argparse
import ctypes
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import statistics
import sys
import time
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.storage_paths import (
    PROD_DATA_DIR,
    PROD_LOGS_DIR,
    PROD_MODELS_DIR,
    build_isolated_storage_env,
    is_subpath_of,
)


def _rss_mb() -> float:
    try:
        import ctypes.wintypes as wt

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wt.DWORD),
                ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wt.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wt.DWORD]
        if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024 * 1024), 2)
    except Exception:
        pass
    return 0.0


def _proc_cpu_seconds() -> float:
    try:
        import ctypes.wintypes as wt
        ft_create, ft_exit, ft_kernel, ft_user = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wt.HANDLE
        if k32.GetProcessTimes(
            k32.GetCurrentProcess(),
            ctypes.byref(ft_create),
            ctypes.byref(ft_exit),
            ctypes.byref(ft_kernel),
            ctypes.byref(ft_user),
        ):
            kern = ((ft_kernel.dwHighDateTime << 32) | ft_kernel.dwLowDateTime) * 1e-7
            usr = ((ft_user.dwHighDateTime << 32) | ft_user.dwLowDateTime) * 1e-7
            return kern + usr
    except Exception:
        pass
    return time.process_time()


def _prod_snapshot() -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for base in (PROD_DATA_DIR, PROD_LOGS_DIR, PROD_MODELS_DIR):
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                st = p.stat()
                snap[str(p)] = (st.st_size, st.st_mtime_ns)
    return snap


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=float, default=120.0, help="Soak duration in seconds (default 120s; 86400 for 24h)")
    parser.add_argument("--cycle-interval", type=float, default=2.0, help="Target interval in seconds between soak cycles (default 2.0s)")
    parser.add_argument("--checkpoint-interval", type=float, default=300.0, help="Interval in seconds between telemetry/isolation checkpoints (default 300s)")
    parser.add_argument("--recovery-interval", type=float, default=900.0, help="Interval in seconds between full ledger reload recovery checks (default 900s)")
    parser.add_argument(
        "--report-path",
        type=str,
        default=str(REPO_ROOT / "reports" / "phase14_6" / "soak_results.json"),
        help="Path to write final soak summary JSON report",
    )
    parser.add_argument(
        "--storage-root",
        type=str,
        default=str(REPO_ROOT / "scratch" / "phase14_6" / "persistent_soak_store"),
        help="Dedicated persistent isolated storage root",
    )
    parser.add_argument("--clean-store", action="store_true", help="Reset dedicated soak store before starting")
    args = parser.parse_args()

    storage_root = Path(args.storage_root).resolve()
    if args.clean_store and storage_root.exists():
        shutil.rmtree(storage_root, ignore_errors=True)
    storage_root.mkdir(parents=True, exist_ok=True)

    # Inject isolated storage environment BEFORE importing runtime modules
    secret_hex = secrets.token_hex(32)
    iso_env = build_isolated_storage_env(storage_root, enforce_strict=True, risk_secret_key=secret_hex)
    os.environ.update(iso_env)

    pre_prod_snap = _prod_snapshot()

    from fastapi.testclient import TestClient
    import api.main as api_main
    from core.config import settings
    from core.instrument import MarketType
    from core.tokens import TokenReplayStore, write_managed_risk_secret_file
    from data.market_state import InstrumentMarketState, MarketStateService
    from desktop.app import setup_desktop_file_logging
    from forex.paper.execution import ForexPaperTradingEngine
    from forex.providers.base import ForexQuote
    from learning.ledger import PredictionLedgerService
    from market_data.providers.quotex.provider import QuotexMarketDataProvider
    from models.base import SignalAction
    from paper_trading.engine import PaperTradingEngine
    from paper_trading.fsm import AutonomousState, AutonomousTradingFSM
    from paper_trading.ledger import PaperOrderLedger
    from paper_trading.models import OrderSide, OrderType
    from risk.engine import RiskEngine
    from signals.fusion import FinalSignalDecision

    # Ensure managed secret file also exists inside isolated security dir
    sec_file = Path(iso_env["RISK_TOKEN_SECRET_FILE"])
    if not sec_file.exists():
        write_managed_risk_secret_file(sec_file, secret=secret_hex, key_version="v1")

    setup_desktop_file_logging()
    QuotexMarketDataProvider.reset_instance()
    TokenReplayStore.reset()

    paper_dir = Path(iso_env["JARVIS_PAPER_TRADING_DIR"])
    ledger_dir = Path(iso_env["JARVIS_LEDGER_DIR"])
    replay_db = Path(iso_env["JARVIS_REPLAY_DB_PATH"])
    ledger_svc = PredictionLedgerService.get_instance(storage_dir=ledger_dir, load_persisted=False)

    # Prove storage isolation BEFORE starting soak cycles
    for target_p in (
        replay_db,
        ledger_svc.ledger_file,
        ledger_svc.pending_ledger_file,
        paper_dir,
    ):
        assert is_subpath_of(target_p, storage_root), f"Pre-flight storage isolation failure: {target_p} not in {storage_root}"

    ms = MarketStateService.get_instance()
    saved_tcs = ms._states.get("NSE:TCS")
    saved_btc = ms._states.get("CRYPTO:BTC-USD")
    orig_qx = ms._quotex_provider
    orig_ensure = ms.ensure_instrument_state
    ms._quotex_provider = QuotexMarketDataProvider.get_instance()
    ms.ensure_instrument_state = lambda sym, timeframe="5m", force_refresh=False: ms._states.get(sym)

    api_client = TestClient(api_main.app)
    api_main._API_RATE_BUCKET.clear()

    risk = RiskEngine(initial_capital=100000.0)
    eng = PaperTradingEngine(
        initial_cash=100000.0,
        initial_cash_usd=50000.0,
        storage_dir=paper_dir,
        replay_db_path=replay_db,
        risk_engine=risk,
    )
    assert is_subpath_of(eng._ledger.ledger_path, storage_root)
    assert is_subpath_of(eng.replay_db_path, storage_root)

    fsm = AutonomousTradingFSM(engine=eng, risk_engine=risk, persistence_path=paper_dir / "fsm_state.json")
    fsm.start_system()
    fsm.authorize_autonomous_trading()

    session_fsm = AutonomousTradingFSM(engine=eng, risk_engine=risk, persistence_path=paper_dir / "session_fsm.json")
    session_fsm.start_system()
    session_fsm.authorize_autonomous_trading()

    fx_eng = ForexPaperTradingEngine(storage_dir=paper_dir, replay_db_path=replay_db)
    assert is_subpath_of(fx_eng.orders_ledger_file, storage_root)
    assert is_subpath_of(fx_eng.replay_db_path, storage_root)

    class _SoakFxMgr:
        def __init__(self) -> None:
            self.price = 1.1000
            self.fail_mode = False

        def fetch_live_quote(self, _s: str) -> ForexQuote | None:
            if self.fail_mode:
                return None
            now_s = datetime.now(UTC).isoformat()
            return ForexQuote(
                symbol="EURUSD",
                canonical_symbol="FX:EURUSD",
                provider="SOAK_FX",
                timestamp_utc=now_s,
                received_at_utc=now_s,
                bid=self.price,
                ask=self.price + 0.0002,
                mid=self.price + 0.0001,
                spread=0.0002,
                spread_pips=2.0,
            )

    fx_mgr = _SoakFxMgr()
    fx_eng._provider_mgr = fx_mgr

    start_rss = _rss_mb()
    cpu_t0 = _proc_cpu_seconds()
    t_start = time.monotonic()
    deadline = t_start + float(args.duration)

    cycles = 0
    errors: list[str] = []
    latencies_ms: list[float] = []
    rss_samples: list[float] = [start_rss]
    cpu_samples_pct: list[float] = []
    seen_order_ids: set[str] = set()
    dup_order_count = 0
    storage_checks_passed = 0
    storage_violations: list[str] = []
    checks = {
        "duplicate_client_id_blocked": 0,
        "stale_data_rejected": 0,
        "missing_token_rejected": 0,
        "replay_token_rejected": 0,
        "quotex_quarantined": 0,
        "provider_failure_handled": 0,
        "market_session_checks_ok": 0,
        "recovery_checks_ok": 0,
        "emergency_stop_verified": False,
        "multi_currency_inr_usd_isolated": False,
    }

    last_sample_wall = t_start
    last_sample_cpu = cpu_t0
    cycle_interval_s = max(0.0, float(args.cycle_interval))
    checkpoint_interval_s = max(1.0, float(args.checkpoint_interval))
    recovery_interval_s = max(1.0, float(args.recovery_interval))
    next_checkpoint_at = t_start + checkpoint_interval_s
    next_recovery_at = t_start + recovery_interval_s
    checkpoints_written = 0
    checkpoint_log_path = storage_root / "soak_checkpoints.jsonl"
    live_status_path = storage_root / "soak_live_status.json"

    try:
        while time.monotonic() < deadline:
            c_t0 = time.perf_counter()
            try:
                now = datetime.now(UTC)
                tcs_px = 3500.0 + ((cycles % 7) - 3) * 2.5
                ms._states["NSE:TCS"] = InstrumentMarketState(
                    symbol="TCS",
                    canonical_symbol="NSE:TCS",
                    market=MarketType.NSE,
                    provider="soak_feed",
                    last_price=tcs_px,
                    session_open=True,
                    feed_state="LIVE",
                    source_state="LIVE_VERIFIED",
                    is_stale=False,
                    data_age_seconds=0.5,
                    last_tick_time=now,
                    last_candle_time=now,
                    provider_event_timestamp=now,
                )
                ms._states["CRYPTO:BTC-USD"] = InstrumentMarketState(
                    symbol="BTC-USD",
                    canonical_symbol="CRYPTO:BTC-USD",
                    market=MarketType.CRYPTO,
                    provider="soak_crypto",
                    last_price=90000.0,
                    session_open=True,
                    feed_state="LIVE",
                    source_state="LIVE_VERIFIED",
                    is_stale=False,
                    data_age_seconds=0.5,
                    last_tick_time=now,
                    last_candle_time=now,
                    provider_event_timestamp=now,
                )

                sig = FinalSignalDecision(
                    symbol="NSE:TCS",
                    action=SignalAction.BUY,
                    confidence=0.80,
                    entry_price=tcs_px,
                    stop_loss=tcs_px - 30.0,
                    take_profit=tcs_px + 60.0,
                    risk_reward_ratio=2.0,
                )
                r_dec = risk.evaluate_trade(
                    sig,
                    requested_quantity=2.0,
                    order_type="MARKET",
                    account_id="paper_portfolio_default",
                    currency="INR",
                )
                if r_dec.approval_token is not None:
                    ok, ord_obj, msg_o = eng.process_approved_signal(
                        sig,
                        current_market_price=tcs_px,
                        quantity=2.0,
                        risk_token=r_dec.approval_token,
                        auto_source="SOAK_WORKER",
                    )
                    if not ok or ord_obj is None:
                        errors.append(f"cycle={cycles} open failed: {msg_o}")
                    else:
                        if ord_obj.order_id in seen_order_ids:
                            dup_order_count += 1
                        seen_order_ids.add(ord_obj.order_id)
                        ok_rep, _, _ = eng.process_approved_signal(
                            sig,
                            current_market_price=tcs_px,
                            quantity=2.0,
                            risk_token=r_dec.approval_token,
                            auto_source="SOAK_REPLAY",
                        )
                        if not ok_rep:
                            checks["replay_token_rejected"] += 1
                        dup_ok, dup_ord, _ = eng.create_manual_order(
                            symbol="NSE:TCS",
                            side=OrderSide.BUY,
                            order_type=OrderType.MARKET,
                            quantity=1.0,
                            current_market_price=tcs_px,
                            risk_token=r_dec.approval_token,
                            client_order_id=ord_obj.order_id,
                        )
                        if not dup_ok and dup_ord.rejection_code == "DUPLICATE_ORDER_ID":
                            checks["duplicate_client_id_blocked"] += 1
                        tcs_exit_px = tcs_px + (25.0 if cycles % 4 != 3 else 0.0)
                        ms._states["NSE:TCS"].last_price = tcs_exit_px
                        ms._states["NSE:TCS"].last_tick_time = datetime.now(UTC)
                        ms._states["NSE:TCS"].provider_event_timestamp = datetime.now(UTC)
                        eng.on_tick("NSE:TCS", tcs_exit_px)
                        if "NSE:TCS" in eng.positions:
                            ok_cl, cl_msg = eng.close_position_manual("NSE:TCS")
                            if not ok_cl:
                                errors.append(f"cycle={cycles} close failed: {cl_msg}")

                if cycles % 5 == 0:
                    ok_no_tok, ord_no_tok, _ = eng.create_manual_order(
                        symbol="NSE:TCS",
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=1.0,
                        current_market_price=tcs_px,
                        risk_token=None,
                    )
                    if not ok_no_tok and ord_no_tok.rejection_code == "NO_RISK_TOKEN":
                        checks["missing_token_rejected"] += 1

                    qx_dec = risk.evaluate_trade(
                        FinalSignalDecision(
                            symbol="QUOTEX:EURUSD_OTC",
                            action=SignalAction.BUY,
                            confidence=0.88,
                            entry_price=1.085,
                            stop_loss=1.080,
                            take_profit=1.095,
                            risk_reward_ratio=2.0,
                        ),
                        requested_quantity=10.0,
                    )
                    if qx_dec.approval_token is None and qx_dec.rejection_code == "QUOTEX_EXECUTION_QUARANTINED":
                        checks["quotex_quarantined"] += 1

                if cycles % 10 == 0:
                    ms._states["NSE:TCS"].is_stale = True
                    ms._states["NSE:TCS"].data_age_seconds = 600.0
                    st_dec = risk.evaluate_trade(sig, requested_quantity=1.0)
                    if st_dec.approval_token is not None:
                        ok_st, ord_st, _ = eng.create_manual_order(
                            symbol="NSE:TCS",
                            side=OrderSide.BUY,
                            order_type=OrderType.MARKET,
                            quantity=1.0,
                            current_market_price=tcs_px,
                            risk_token=st_dec.approval_token,
                        )
                        if not ok_st and ord_st.rejection_code == "STALE_DATA":
                            checks["stale_data_rejected"] += 1
                    ms._states["NSE:TCS"].is_stale = False
                    ms._states["NSE:TCS"].data_age_seconds = 0.5

                fx_mgr.price = 1.1000 + ((cycles % 5) * 0.0001)
                fx_dec = risk.evaluate_trade(
                    FinalSignalDecision(
                        symbol="FX:EURUSD",
                        action=SignalAction.BUY,
                        confidence=0.80,
                        entry_price=fx_mgr.price + 0.0001,
                        stop_loss=fx_mgr.price - 0.0040,
                        take_profit=fx_mgr.price + 0.0080,
                        risk_reward_ratio=2.0,
                    ),
                    requested_quantity=10000.0,
                    order_type="MARKET",
                    account_id=fx_eng.account.account_id,
                    currency="USD",
                )
                if fx_dec.approval_token is not None:
                    ok_fo, fp, msg_fo = fx_eng.open_position("EURUSD", "BUY", lots=0.10, risk_token=fx_dec.approval_token)
                    if not ok_fo or fp is None:
                        errors.append(f"cycle={cycles} fx open failed: {msg_fo}")
                    else:
                        if cycles % 15 == 14:
                            fx_mgr.fail_mode = True
                            ok_fail, _, _ = fx_eng.close_position(fp.position_id)
                            fx_mgr.fail_mode = False
                            if not ok_fail:
                                checks["provider_failure_handled"] += 1
                        fx_mgr.price += 0.0010
                        ok_fc, _, msg_fc = fx_eng.close_position(fp.position_id)
                        if not ok_fc:
                            errors.append(f"cycle={cycles} fx close failed: {msg_fc}")

                if risk.consecutive_losses >= 3:
                    risk.reset_daily_session()

                if cycles % 10 == 0:
                    session_fsm.evaluate_market_hours(market="NSE", now_dt=datetime(2026, 11, 2, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
                    nse_open_ok = session_fsm.state == AutonomousState.PAPER_TRADING
                    session_fsm.evaluate_market_hours(market="NSE", now_dt=datetime(2026, 1, 26, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
                    nse_hol_ok = session_fsm.state == AutonomousState.MARKET_CLOSED
                    session_fsm.evaluate_market_hours(market="FOREX", now_dt=datetime(2026, 11, 2, 12, 0, tzinfo=ZoneInfo("America/New_York")))
                    fx_open_ok = session_fsm.state == AutonomousState.PAPER_TRADING
                    session_fsm.evaluate_market_hours(market="FOREX", now_dt=datetime(2026, 11, 7, 12, 0, tzinfo=ZoneInfo("America/New_York")))
                    fx_wknd_ok = session_fsm.state == AutonomousState.MARKET_CLOSED
                    if nse_open_ok and nse_hol_ok and fx_open_ok and fx_wknd_ok:
                        checks["market_session_checks_ok"] += 1
                    resp = api_client.get("/health")
                    if resp.status_code != 200:
                        errors.append(f"/health status {resp.status_code}")

                    # Live storage-isolation watchdog check during soak
                    now_prod_snap = _prod_snapshot()
                    if now_prod_snap != pre_prod_snap:
                        diff_keys = [k for k in set(pre_prod_snap) | set(now_prod_snap) if pre_prod_snap.get(k) != now_prod_snap.get(k)]
                        storage_violations.extend(diff_keys)
                        raise RuntimeError(f"Production storage modified during soak: {diff_keys}")
                    storage_checks_passed += 1

                now_mono = time.monotonic()
                if now_mono >= next_recovery_at:
                    rec_eng = PaperTradingEngine(
                        initial_cash=100000.0,
                        initial_cash_usd=50000.0,
                        storage_dir=paper_dir,
                        replay_db_path=replay_db,
                    )
                    if abs(rec_eng.cash_by_currency["INR"] - eng.cash_by_currency["INR"]) < 0.05:
                        checks["recovery_checks_ok"] += 1
                    next_recovery_at = now_mono + recovery_interval_s

                if now_mono >= next_checkpoint_at:
                    now_prod_snap = _prod_snapshot()
                    if now_prod_snap != pre_prod_snap:
                        diff_keys = [k for k in set(pre_prod_snap) | set(now_prod_snap) if pre_prod_snap.get(k) != now_prod_snap.get(k)]
                        storage_violations.extend(diff_keys)
                        raise RuntimeError(f"Production storage modified during soak checkpoint: {diff_keys}")
                    storage_checks_passed += 1

                    cur_rss = _rss_mb()
                    rss_samples.append(cur_rss)
                    now_cpu = _proc_cpu_seconds()
                    dt_w = max(0.001, now_mono - last_sample_wall)
                    cur_cpu_pct = round(((now_cpu - last_sample_cpu) / dt_w) * 100.0, 2)
                    cpu_samples_pct.append(cur_cpu_pct)
                    last_sample_wall = now_mono
                    last_sample_cpu = now_cpu

                    ckpt = {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "elapsed_seconds": round(now_mono - t_start, 2),
                        "target_duration_seconds": float(args.duration),
                        "cycles_completed": cycles,
                        "error_count": len(errors),
                        "duplicate_order_ids": dup_order_count,
                        "rss_mb": cur_rss,
                        "cpu_pct_single_core": cur_cpu_pct,
                        "paper_equity_inr": eng.equity,
                        "paper_cash_inr": eng.cash_by_currency["INR"],
                        "paper_cash_usd": eng.cash_by_currency["USD"],
                        "forex_balance_usd": round(fx_eng.account.balance, 2),
                        "orders_recorded": len(eng.orders),
                        "storage_checks_passed": storage_checks_passed,
                        "production_untouched": True,
                    }
                    with checkpoint_log_path.open("a", encoding="utf-8") as cfh:
                        cfh.write(json.dumps(ckpt) + "\n")
                    live_status_path.write_text(json.dumps(ckpt, indent=2), encoding="utf-8")
                    checkpoints_written += 1
                    print(
                        f"[SOAK CHECKPOINT #{checkpoints_written}] elapsed={ckpt['elapsed_seconds']:.1f}s/{float(args.duration):.0f}s "
                        f"cycles={cycles} errors={len(errors)} rss={cur_rss:.1f}MB fx=${ckpt['forex_balance_usd']:.2f}",
                        flush=True,
                    )
                    next_checkpoint_at = now_mono + checkpoint_interval_s

                cycles += 1
            except Exception as exc:
                errors.append(f"cycle={cycles}: {exc}")
                if storage_violations:
                    break
            cycle_elapsed_s = time.perf_counter() - c_t0
            latencies_ms.append(round(cycle_elapsed_s * 1000.0, 2))
            sleep_s = max(0.0, cycle_interval_s - cycle_elapsed_s)
            remaining_s = max(0.0, deadline - time.monotonic())
            if sleep_s > 0.0 and remaining_s > 0.0:
                time.sleep(min(sleep_s, remaining_s))

        inr_before_btc = eng.cash_by_currency["INR"]
        btc_sig = FinalSignalDecision(
            symbol="CRYPTO:BTC-USD",
            action=SignalAction.BUY,
            confidence=0.80,
            entry_price=90000.0,
            stop_loss=89500.0,
            take_profit=91000.0,
            risk_reward_ratio=2.0,
        )
        btc_dec = risk.evaluate_trade(
            btc_sig,
            requested_quantity=0.01,
            order_type="MARKET",
            account_id="paper_portfolio_default",
            currency="USD",
        )
        if btc_dec.approval_token is not None:
            ok_btc, _, _ = eng.process_approved_signal(
                btc_sig,
                current_market_price=90000.0,
                quantity=0.01,
                risk_token=btc_dec.approval_token,
                auto_source="SOAK_BTC",
            )
            checks["multi_currency_inr_usd_isolated"] = bool(
                ok_btc and abs(eng.cash_by_currency["INR"] - inr_before_btc) < 1e-6 and eng.cash_by_currency["USD"] < 50000.0
            )

        fsm.emergency_stop(reason="Phase 14.6 soak emergency-stop drill")
        blocked_after_estop = not fsm.is_trading_allowed()
        reset_ok = fsm.operator_override_reset()
        checks["emergency_stop_verified"] = bool(
            blocked_after_estop and len(eng.positions) == 0 and len(eng.pending_orders) == 0 and reset_ok and fsm.state == AutonomousState.STOPPED
        )

        # Final end-of-soak persistence recovery check against disk ledgers
        final_rec_eng = PaperTradingEngine(
            initial_cash=100000.0,
            initial_cash_usd=50000.0,
            storage_dir=paper_dir,
            replay_db_path=replay_db,
        )
        if abs(final_rec_eng.cash_by_currency["INR"] - eng.cash_by_currency["INR"]) < 0.05:
            checks["recovery_checks_ok"] += 1

        post_prod_snap = _prod_snapshot()
        prod_untouched = post_prod_snap == pre_prod_snap
        if not prod_untouched:
            diff_keys = [k for k in set(pre_prod_snap) | set(post_prod_snap) if pre_prod_snap.get(k) != post_prod_snap.get(k)]
            storage_violations.extend(diff_keys)

        iso_files = {
            str(p.relative_to(storage_root)): p.stat().st_size
            for p in sorted(storage_root.rglob("*"))
            if p.is_file()
        }

        elapsed_s = round(time.monotonic() - t_start, 2)
        end_rss = _rss_mb()
        total_cpu_s = round(_proc_cpu_seconds() - cpu_t0, 2)
        avg_cpu_pct = round((total_cpu_s / max(0.01, elapsed_s)) * 100.0, 2)

        report = {
            "dedicated_persistent_storage_root": str(storage_root),
            "target_duration_seconds": float(args.duration),
            "actual_duration_seconds": elapsed_s,
            "cycle_interval_seconds": cycle_interval_s,
            "checkpoint_interval_seconds": checkpoint_interval_s,
            "recovery_interval_seconds": recovery_interval_s,
            "checkpoints_written": checkpoints_written,
            "checkpoint_log_path": str(checkpoint_log_path),
            "meets_24h_requirement": elapsed_s >= 86400.0,
            "soak_status": "COMPLETE_24H" if elapsed_s >= 86400.0 else "INCOMPLETE_24H_BOUNDED_RUN",
            "production_storage_100pct_untouched": prod_untouched,
            "continuous_storage_watchdog_checks": storage_checks_passed,
            "storage_violations": storage_violations,
            "isolated_files_created": iso_files,
            "cycles_completed": cycles,
            "throughput_cycles_per_min": round(cycles / max(0.001, elapsed_s / 60.0), 2),
            "duplicate_order_ids": dup_order_count,
            "error_count": len(errors),
            "errors_sample": errors[:5],
            "latency_ms": {
                "min": min(latencies_ms) if latencies_ms else 0.0,
                "mean": round(statistics.mean(latencies_ms), 2) if latencies_ms else 0.0,
                "p95": round(sorted(latencies_ms)[max(0, int(0.95 * len(latencies_ms)) - 1)], 2) if latencies_ms else 0.0,
                "max": max(latencies_ms) if latencies_ms else 0.0,
            },
            "rss_mb": {
                "start": start_rss,
                "end": end_rss,
                "min": min(rss_samples) if rss_samples else start_rss,
                "max": max(rss_samples) if rss_samples else end_rss,
                "delta": round(end_rss - start_rss, 2),
            },
            "cpu": {
                "process_cpu_seconds": total_cpu_s,
                "avg_process_cpu_pct_of_single_core": avg_cpu_pct,
                "interval_samples_pct": cpu_samples_pct[:300],
            },
            "queues": {
                "orders_recorded": len(eng.orders),
                "open_positions_end": len(eng.positions),
                "pending_orders_end": len(eng.pending_orders),
                "fx_open_positions_end": len(fx_eng.positions),
                "api_rate_bucket_keys": len(api_main._API_RATE_BUCKET),
            },
            "checklist_verifications": checks,
            "final_balances": {
                "paper_equity_inr": eng.equity,
                "paper_cash_inr": eng.cash_by_currency["INR"],
                "paper_cash_usd": eng.cash_by_currency["USD"],
                "forex_balance_usd": round(fx_eng.account.balance, 2),
                "forex_total_commission_usd": round(fx_eng.account.total_commission_paid, 2),
            },
        }
        out_path = Path(args.report_path).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if (prod_untouched and not storage_violations and dup_order_count == 0 and len(errors) == 0) else 1
    finally:
        ms._quotex_provider = orig_qx
        ms.ensure_instrument_state = orig_ensure
        if saved_tcs is not None:
            ms._states["NSE:TCS"] = saved_tcs
        else:
            ms._states.pop("NSE:TCS", None)
        if saved_btc is not None:
            ms._states["CRYPTO:BTC-USD"] = saved_btc
        else:
            ms._states.pop("CRYPTO:BTC-USD", None)
        QuotexMarketDataProvider.reset_instance()
        TokenReplayStore.reset()
        PredictionLedgerService.reset_instance()


if __name__ == "__main__":
    raise SystemExit(main())
