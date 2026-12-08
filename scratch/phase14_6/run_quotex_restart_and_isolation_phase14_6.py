"""JARVIS Phase 14.6 — Quotex Dual-Mode E2E, True Desktop Restart & Storage Isolation Runner."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_dir_stats(dirs: list[Path]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for d in dirs:
        if not d.exists():
            continue
        for p in sorted(d.rglob("*")):
            if p.is_file():
                st = p.stat()
                out[str(p)] = (st.st_size, st.st_mtime_ns)
    return out


def main() -> int:
    iso_root = REPO_ROOT / "scratch" / "phase14_6" / "persistent_quotex_e2e_store"
    if iso_root.exists():
        shutil.rmtree(iso_root, ignore_errors=True)
    iso_root.mkdir(parents=True, exist_ok=True)

    inputs_dir = iso_root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    # Create valid isolated CSV & JSON inputs (including intentional duplicate & malformed lines)
    from datetime import timedelta

    csv_path = inputs_dir / "quotex_eurusd_otc_5m.csv"
    base_dt = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    csv_lines = ["timestamp,open,high,low,close,volume"]
    price = 1.08000
    for i in range(60):
        ts = base_dt + timedelta(minutes=5 * i)
        o = price
        h = round(o + 0.00045, 5)
        l = round(o - 0.00025, 5)
        c = round(o + 0.00028, 5)
        csv_lines.append(f"{ts.isoformat()},{o:.5f},{h:.5f},{l:.5f},{c:.5f},0")
        if i == 10:
            csv_lines.append(f"{ts.isoformat()},{o:.5f},{h:.5f},{l:.5f},{c:.5f},0")
        price = c
    csv_lines.append(f"{(base_dt + timedelta(minutes=300)).isoformat()},1.09,1.10,1.08,1.095,inf")
    csv_lines.append("BAD_TZ,1.09,1.10,1.08,1.095,100")
    csv_path.write_text("\n".join(csv_lines), encoding="utf-8")

    json_path = inputs_dir / "quotex_eurusd_15m.json"
    j_rows = []
    j_base = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
    jp = 1.09100
    for i in range(40):
        ts = j_base + timedelta(minutes=15 * i)
        o = jp
        h = round(o + 0.00050, 5)
        l = round(o - 0.00030, 5)
        c = round(o + 0.00022, 5)
        j_rows.append({"timestamp": ts.isoformat(), "open": o, "high": h, "low": l, "close": c, "volume": 100.0 + i})
        jp = c
    json_path.write_text(json.dumps(j_rows, indent=2), encoding="utf-8")

    out_dir = REPO_ROOT / "reports" / "phase14_6"
    ss_dir = out_dir / "screenshots"
    ss_dir.mkdir(parents=True, exist_ok=True)

    prod_dirs = [PROD_DATA_DIR, PROD_LOGS_DIR, PROD_MODELS_DIR]
    pre_prod = snapshot_dir_stats(prod_dirs)

    secret_hex = secrets.token_hex(32)
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env.update(build_isolated_storage_env(iso_root, enforce_strict=True, risk_secret_key=secret_hex))

    phase1_script = f"""
import asyncio, json
from pathlib import Path
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication
from desktop.app import setup_desktop_file_logging
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController
from market_data.providers.quotex.exceptions import QuotexUnsupportedAPIError
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from models.base import SignalAction
from paper_trading.engine import PaperTradingEngine
from paper_trading.models import OrderSide, OrderType, PaperOrder
from risk.engine import RiskEngine
from signals.fusion import FinalSignalDecision

setup_desktop_file_logging()
app = QApplication.instance() or QApplication([])
for ff in (r"C:\\Windows\\Fonts\\segoeui.ttf", r"C:\\Windows\\Fonts\\segoeuib.ttf", r"C:\\Windows\\Fonts\\consola.ttf"):
    if Path(ff).exists():
        QFontDatabase.addApplicationFont(ff)
app.setFont(QFont("Segoe UI", 9))

ctrl = DesktopServiceController()
win = TradingIntelligenceDesktopWindow(ctrl, auto_start_workers=False)
win.resize(1440, 900)
win.show()
idx_qx = win.tabs.indexOf(win.quotex_workspace_tab)
win.tabs.setCurrentIndex(idx_qx)
app.processEvents()

ss_dir = Path(r"{ss_dir}")
win.grab().save(str(ss_dir / "01_qx_initial_unavailable.png"))

qx_tab = win.quotex_workspace_tab
live_st = ctrl.get_quotex_live_mode_status()
assert live_st["live_mode_status"] == "UNAVAILABLE"
assert live_st["official_api_documented"] is False

prov = QuotexMarketDataProvider.get_instance()
direct_blocked = False
try:
    asyncio.run(prov.connect(allow_direct=True))
except QuotexUnsupportedAPIError:
    direct_blocked = True
assert direct_blocked

rec_csv = qx_tab.import_file(r"{csv_path}", symbol="QUOTEX:EURUSD_OTC", timeframe="5m", skip_invalid_rows=True)
rec_json = qx_tab.import_file(r"{json_path}", symbol="QUOTEX:EURUSD", timeframe="15m", skip_invalid_rows=True)
qx_tab.run_analysis()

qx_tab.cmb_qx_tf.setCurrentText("5m")
qx_tab.select_instrument("QUOTEX:EURUSD_OTC")
qx_tab.run_analysis()
app.processEvents()
win.grab().save(str(ss_dir / "02_qx_imported_chart.png"))

qx_tab.qx_subtabs.setCurrentIndex(2)
if qx_tab.table_qx_import_history.rowCount() > 0:
    qx_tab._on_history_row_clicked(0, 0)
app.processEvents()
win.grab().save(str(ss_dir / "03_qx_audit_gaps_errors.png"))

qx_tab.qx_subtabs.setCurrentIndex(3)
app.processEvents()
win.grab().save(str(ss_dir / "04_qx_prediction_history.png"))

ev_qx = ctrl.evaluate_instrument("QUOTEX:EURUSD_OTC", timeframe="5m", horizon="1h")
risk = RiskEngine()
dec_qx = risk.evaluate_trade(
    FinalSignalDecision(symbol="QUOTEX:EURUSD_OTC", action=SignalAction.BUY, confidence=0.92, entry_price=1.09, stop_loss=1.08, take_profit=1.11, risk_reward_ratio=2.0),
    requested_quantity=10.0,
)
pt = PaperTradingEngine.get_instance()
ord_qx = pt.execute_order(
    PaperOrder(symbol="EURUSD_OTC", canonical_symbol="QUOTEX:EURUSD_OTC", exchange="QUOTEX", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=1.0, requested_price=1.09),
    current_market_price=1.09,
    risk_token=None,
)

# Non-Quotex markets remain operational cleanly inside isolated storage
ev_nse = ctrl.evaluate_instrument("NSE:TCS", timeframe="5m", horizon="1h")

win.close()
ctrl.stop_background_services()
import logging
for h in list(logging.getLogger().handlers):
    try:
        h.close()
        logging.getLogger().removeHandler(h)
    except Exception:
        pass

out = {{
    "live_mode_status": live_st,
    "direct_connect_blocked": direct_blocked,
    "csv_import": rec_csv,
    "json_import": rec_json,
    "analysis": qx_tab._last_analysis,
    "eval_qx_freshness_label": ev_qx.get("data_provenance", {{}}).get("freshness_label"),
    "eval_qx_is_live_verified": ev_qx.get("data_provenance", {{}}).get("is_live_verified"),
    "risk_quarantine_code": dec_qx.rejection_code,
    "risk_token_issued": dec_qx.approval_token is not None,
    "paper_quotex_rejected_code": ord_qx.rejection_code,
    "other_market_nse_status_present": bool(ev_nse.get("symbol")),
}}
Path(r"{iso_root / 'phase1_out.json'}").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
print("PHASE1_DONE")
"""
    p1 = subprocess.run([sys.executable, "-c", phase1_script], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=120)
    if p1.returncode != 0:
        print(p1.stdout)
        print(p1.stderr, file=sys.stderr)
        return 1

    phase2_restart_script = f"""
import json
from pathlib import Path
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication
from desktop.app import setup_desktop_file_logging
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController

setup_desktop_file_logging()
app = QApplication.instance() or QApplication([])
for ff in (r"C:\\Windows\\Fonts\\segoeui.ttf", r"C:\\Windows\\Fonts\\segoeuib.ttf", r"C:\\Windows\\Fonts\\consola.ttf"):
    if Path(ff).exists():
        QFontDatabase.addApplicationFont(ff)
app.setFont(QFont("Segoe UI", 9))

ctrl = DesktopServiceController()
prior_preds = ctrl.get_quotex_prediction_history(symbol="QUOTEX:EURUSD_OTC", limit=50)
assert len(prior_preds) >= 1, f"Missing persisted prediction history after restart: {{prior_preds}}"

win = TradingIntelligenceDesktopWindow(ctrl, auto_start_workers=False)
win.resize(1440, 900)
win.show()
win.tabs.setCurrentIndex(win.tabs.indexOf(win.quotex_workspace_tab))
qx_tab = win.quotex_workspace_tab
qx_tab.qx_subtabs.setCurrentIndex(3)
app.processEvents()

ss_dir = Path(r"{ss_dir}")
win.grab().save(str(ss_dir / "05_qx_post_restart_reconstruction.png"))

ev_restart = ctrl.evaluate_instrument("QUOTEX:EURUSD_OTC", timeframe="5m", horizon="1h")

win.close()
ctrl.stop_background_services()
import logging
for h in list(logging.getLogger().handlers):
    try:
        h.close()
        logging.getLogger().removeHandler(h)
    except Exception:
        pass

out = {{
    "prior_prediction_count_before_ui_refresh": len(prior_preds),
    "post_restart_mode_badge": qx_tab.lbl_qx_mode_badge.text(),
    "post_restart_live_badge": qx_tab.lbl_qx_live_status.text(),
    "post_restart_candles_rows": qx_tab.table_qx_candles.rowCount(),
    "post_restart_import_history_rows": qx_tab.table_qx_import_history.rowCount(),
    "post_restart_prediction_history_rows": qx_tab.table_qx_prediction_history.rowCount(),
    "post_restart_eval_freshness_label": ev_restart.get("data_provenance", {{}}).get("freshness_label"),
    "post_restart_eval_is_live_verified": ev_restart.get("data_provenance", {{}}).get("is_live_verified"),
    "latest_persisted_prediction": prior_preds[0],
}}
Path(r"{iso_root / 'phase2_restart_out.json'}").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
print("PHASE2_RESTART_DONE")
"""
    p2 = subprocess.run([sys.executable, "-c", phase2_restart_script], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=120)
    if p2.returncode != 0:
        print(p2.stdout)
        print(p2.stderr, file=sys.stderr)
        return 1

    post_prod = snapshot_dir_stats(prod_dirs)
    prod_untouched = pre_prod == post_prod
    if not prod_untouched:
        changed = [k for k in set(pre_prod) | set(post_prod) if pre_prod.get(k) != post_prod.get(k)]
        print("PRODUCTION STORAGE MUTATED:", changed, file=sys.stderr)
        return 2

    p1_data = json.loads((iso_root / "phase1_out.json").read_text(encoding="utf-8"))
    p2_data = json.loads((iso_root / "phase2_restart_out.json").read_text(encoding="utf-8"))

    isolated_files = {}
    for p in sorted(iso_root.rglob("*")):
        if p.is_file() and p.name not in ("phase1_out.json", "phase2_restart_out.json"):
            isolated_files[str(p.relative_to(iso_root))] = {
                "size": p.stat().st_size,
                "sha256": sha256_file(p),
                "strictly_inside_iso_root": is_subpath_of(p, iso_root),
            }

    screenshots = {}
    for png in sorted(ss_dir.glob("*.png")):
        screenshots[png.name] = {"path": str(png), "size": png.stat().st_size, "sha256": sha256_file(png)}

    final = {
        "isolated_storage_root": str(iso_root),
        "production_storage_100pct_untouched": prod_untouched,
        "phase1_session": p1_data,
        "phase2_restart_session": p2_data,
        "isolated_artifacts": isolated_files,
        "screenshots": screenshots,
    }
    (out_dir / "quotex_e2e_results.json").write_text(json.dumps(final, indent=2), encoding="utf-8")
    print(json.dumps({"production_untouched": prod_untouched, "artifacts": len(isolated_files), "screenshots": list(screenshots.keys()), "restart": p2_data}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
