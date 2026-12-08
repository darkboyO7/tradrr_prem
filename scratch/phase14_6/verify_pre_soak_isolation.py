r"""JARVIS Phase 14.6 Closeout — Task 3 Pre-Soak Integrity Baseline & Storage Isolation Verification.

Captures fresh SHA-256 hashes, byte sizes, and UTC timestamps for all protected production
directories (`data/`, `models_store/`, `logs/`), verifies explicit + env-inherited isolated
paths under `D:\ant\scratch\phase14_6\persistent_24h_soak_store`, checks subprocess inheritance,
confirms zero production fallback, and executes fail-closed negative `PermissionError` tests.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile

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


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def snapshot_protected_trees() -> dict[str, dict]:
    """Hash and stat every file under protected production directories."""
    categories = {
        "data": PROD_DATA_DIR,
        "models_store": PROD_MODELS_DIR,
        "logs": PROD_LOGS_DIR,
    }
    manifest: dict[str, dict] = {}
    counts: dict[str, int] = {}
    for cat, base in categories.items():
        cat_files: dict[str, dict] = {}
        if base.exists():
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    st = p.stat()
                    rel = str(p.relative_to(REPO_ROOT)).replace("\\", "/")
                    cat_files[rel] = {
                        "size_bytes": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "mtime_utc": datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat(),
                        "sha256": _sha256_file(p),
                    }
        manifest[cat] = cat_files
        counts[cat] = len(cat_files)

    # Read-only integrity checks on temp copies of key SQLite DBs so WAL/SHM files are never touched in place
    sqlite_checks: dict[str, str | int | None] = {}
    with tempfile.TemporaryDirectory(prefix="jarvis_ro_sqlite_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        for label, db_path in (
            ("token_replay_db", PROD_DATA_DIR / "paper_trading" / "token_replay.db"),
            ("trading_db", PROD_DATA_DIR / "trading.db"),
        ):
            if db_path.exists():
                try:
                    tmp_db = tmp_path / db_path.name
                    shutil.copy2(db_path, tmp_db)
                    for suffix in ("-wal", "-shm"):
                        sib = db_path.with_name(db_path.name + suffix)
                        if sib.exists():
                            shutil.copy2(sib, tmp_path / sib.name)
                    conn = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True, timeout=5.0)
                    ic = conn.execute("PRAGMA integrity_check;").fetchone()
                    sqlite_checks[label] = str(ic[0]) if ic else "unknown"
                    if label == "token_replay_db":
                        row_cnt = conn.execute("SELECT COUNT(*) FROM consumed_tokens;").fetchone()
                        sqlite_checks["token_replay_db_rows"] = int(row_cnt[0]) if row_cnt else None
                    conn.close()
                except Exception as exc:
                    sqlite_checks[label] = f"error:{exc}"
            else:
                sqlite_checks[label] = "missing"

    return {
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "counts": counts,
        "total_protected_files": sum(counts.values()),
        "sqlite_readonly_checks": sqlite_checks,
        "files": manifest,
    }


def _check_not_prod(path_val: Path | str, soak_root: Path) -> dict[str, object]:
    p = Path(path_val).resolve()
    in_iso = is_subpath_of(p, soak_root)
    in_prod = (
        is_subpath_of(p, PROD_DATA_DIR)
        or is_subpath_of(p, PROD_LOGS_DIR)
        or is_subpath_of(p, PROD_MODELS_DIR)
    )
    if not in_iso or in_prod:
        raise AssertionError(
            f"Storage isolation breach for resolved path '{p}': in_iso={in_iso}, in_prod={in_prod}"
        )
    return {
        "resolved_path": str(p),
        "inside_isolated_root": in_iso,
        "inside_production_tree": in_prod,
    }


def main() -> int:
    reports_dir = REPO_ROOT / "reports" / "phase14_6"
    reports_dir.mkdir(parents=True, exist_ok=True)
    soak_root = (REPO_ROOT / "scratch" / "phase14_6" / "persistent_24h_soak_store").resolve()
    probe_root = (REPO_ROOT / "scratch" / "phase14_6" / "_pre_soak_isolation_probe").resolve()
    if probe_root.exists():
        shutil.rmtree(probe_root, ignore_errors=True)
    soak_root.mkdir(parents=True, exist_ok=True)
    probe_root.mkdir(parents=True, exist_ok=True)

    # 1. Capture pre-verification & pre-soak baseline hashes
    pre_integrity = snapshot_protected_trees()
    pre_integrity_path = reports_dir / "pre_soak_integrity.json"
    pre_integrity_path.write_text(json.dumps(pre_integrity, indent=2), encoding="utf-8")

    # 2. Verify subprocess resolution & negative fail-closed checks inside child process targeting soak_root
    # Use probe_root so we leave persistent_24h_soak_store pristine until actual soak starts, AND also assert
    # resolved paths directly for persistent_24h_soak_store!
    child_code = """
import json
import os
import sys
from pathlib import Path

repo = Path(r"{repo_root}")
sys.path.insert(0, str(repo))

from core.storage_paths import (
    PROD_DATA_DIR,
    PROD_LOGS_DIR,
    PROD_MODELS_DIR,
    assert_isolated_storage_write,
    get_bridge_dir,
    get_exports_dir,
    get_forex_dir,
    get_forex_ledger_dir,
    get_learning_dir,
    get_quotex_import_dir,
    get_recovery_dir,
    get_reports_dir,
    get_research_dir,
    get_snapshot_dir,
    get_universe_dir,
    is_subpath_of,
    resolve_desktop_lock_path,
    resolve_desktop_log_path,
    resolve_ledger_file,
    resolve_paper_dir,
    resolve_pending_ledger_file,
    resolve_replay_db_path,
    resolve_risk_secret_file,
)
from core.tokens import TokenReplayStore, write_managed_risk_secret_file
from forex.paper.execution import ForexPaperTradingEngine
from learning.ledger import PredictionLedgerService
from market_data.providers.quotex.importer import QuotexDataImporter
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger

iso_root = Path(os.environ["JARVIS_STORAGE_ROOT"]).resolve()

# Write secret file inside isolated root so Replay/Token machinery stays 100% isolated
sec_file = Path(os.environ["JARVIS_RISK_SECRET_FILE"])
sec_file.parent.mkdir(parents=True, exist_ok=True)
write_managed_risk_secret_file(sec_file, secret=os.environ["RISK_TOKEN_SECRET_KEY"], key_version="v1")

QuotexMarketDataProvider.reset_instance()
TokenReplayStore.reset()
PredictionLedgerService.reset_instance()

# Explicit path injection checks
replay_explicit = TokenReplayStore(persistence_path=os.environ["JARVIS_REPLAY_DB_PATH"])
replay_env = TokenReplayStore()

ledger_explicit = PredictionLedgerService.get_instance(storage_dir=os.environ["JARVIS_LEDGER_DIR"], load_persisted=False)
PredictionLedgerService.reset_instance()
ledger_env = PredictionLedgerService.get_instance(load_persisted=False)

paper_eng = PaperTradingEngine(
    initial_cash=100000.0,
    initial_cash_usd=50000.0,
    storage_dir=os.environ["JARVIS_PAPER_TRADING_DIR"],
    replay_db_path=os.environ["JARVIS_REPLAY_DB_PATH"],
)
fx_eng = ForexPaperTradingEngine(
    storage_dir=os.environ["JARVIS_PAPER_TRADING_DIR"],
    replay_db_path=os.environ["JARVIS_REPLAY_DB_PATH"],
)
qx_prov = QuotexMarketDataProvider.get_instance()

resolved_map = {{
    "storage_root_env": str(iso_root),
    "token_replay_explicit_db_path": str(Path(replay_explicit.db_path).resolve()),
    "token_replay_env_db_path": str(Path(replay_env.db_path).resolve()),
    "prediction_ledger_explicit_outcomes": str(Path(ledger_explicit.ledger_file).resolve()),
    "prediction_ledger_explicit_pending": str(Path(ledger_explicit.pending_ledger_file).resolve()),
    "prediction_ledger_env_outcomes": str(Path(ledger_env.ledger_file).resolve()),
    "prediction_ledger_env_pending": str(Path(ledger_env.pending_ledger_file).resolve()),
    "paper_engine_replay_db_path": str(Path(paper_eng.replay_db_path).resolve()),
    "paper_engine_order_ledger_path": str(Path(paper_eng._ledger.ledger_path).resolve()),
    "paper_engine_positions_path": str(Path(paper_eng._ledger.positions_path).resolve()),
    "paper_engine_outcomes_path": str(Path(paper_eng._ledger.outcomes_path).resolve()),
    "paper_engine_risk_state_path": str(Path(paper_eng._ledger.risk_state_path).resolve()),
    "paper_engine_session_state_path": str(Path(paper_eng._ledger.session_state_path).resolve()),
    "forex_engine_orders_ledger_file": str(Path(fx_eng.orders_ledger_file).resolve()),
    "forex_engine_positions_file": str(Path(fx_eng.positions_file).resolve()),
    "forex_engine_account_state_path": str(Path(fx_eng.account_state_path).resolve()),
    "forex_engine_replay_db_path": str(Path(fx_eng.replay_db_path).resolve()),
    "quotex_importer_storage_dir": str(Path(qx_prov.importer.storage_dir).resolve()),
    "quotex_importer_candles_dir": str(Path(qx_prov.importer._candles_dir).resolve()),
    "quotex_importer_history_path": str(Path(qx_prov.importer._history_path).resolve()),
    "quotex_importer_prediction_history_path": str(Path(qx_prov.importer._prediction_history_path).resolve()),
    "resolved_replay_db": str(resolve_replay_db_path().resolve()),
    "resolved_risk_secret_file": str(resolve_risk_secret_file().resolve()),
    "resolved_ledger_file": str(resolve_ledger_file().resolve()),
    "resolved_pending_ledger_file": str(resolve_pending_ledger_file().resolve()),
    "resolved_paper_dir": str(resolve_paper_dir().resolve()),
    "resolved_desktop_log_path": str(resolve_desktop_log_path().resolve()),
    "resolved_desktop_lock_path": str(resolve_desktop_lock_path().resolve()),
    "resolved_snapshot_dir": str(Path(get_snapshot_dir()).resolve()),
    "resolved_recovery_dir": str(Path(get_recovery_dir()).resolve()),
    "resolved_learning_dir": str(Path(get_learning_dir()).resolve()),
    "resolved_universe_dir": str(Path(get_universe_dir()).resolve()),
    "resolved_quotex_import_dir": str(Path(get_quotex_import_dir()).resolve()),
    "resolved_forex_dir": str(Path(get_forex_dir()).resolve()),
    "resolved_forex_ledger_dir": str(Path(get_forex_ledger_dir()).resolve()),
    "resolved_bridge_dir": str(Path(get_bridge_dir()).resolve()),
    "resolved_research_dir": str(Path(get_research_dir()).resolve()),
    "resolved_exports_dir": str(Path(get_exports_dir()).resolve()),
    "resolved_reports_dir": str(Path(get_reports_dir()).resolve()),
}}

for k, v in resolved_map.items():
    p = Path(v)
    assert is_subpath_of(p, iso_root), f"{{k}}={{p}} not inside {{iso_root}}"
    for prod in (PROD_DATA_DIR, PROD_LOGS_DIR, PROD_MODELS_DIR):
        assert not is_subpath_of(p, prod), f"{{k}}={{p}} illegally points inside prod {{prod}}"

# Negative fail-closed PermissionError checks targeting production paths
negative_checks = {{}}

for label, prod_target in (
    ("guard_prod_replay_db", PROD_DATA_DIR / "paper_trading" / "token_replay.db"),
    ("guard_prod_pending_ledger", PROD_DATA_DIR / "ledger" / "pending_predictions.jsonl"),
    ("guard_prod_outcomes_ledger", PROD_DATA_DIR / "ledger" / "prediction_outcomes.jsonl"),
    ("guard_prod_desktop_log", PROD_LOGS_DIR / "desktop_app.log"),
    ("guard_prod_models_dir", PROD_MODELS_DIR / "candidate_probe.pkl"),
):
    try:
        assert_isolated_storage_write(prod_target)
        raise AssertionError(f"{{label}} unexpectedly succeeded")
    except PermissionError as exc:
        negative_checks[label] = {{"blocked_with": "PermissionError", "message": str(exc)[:160]}}

for label, fn in (
    ("token_replay_store_prod_ctor", lambda: TokenReplayStore(persistence_path=PROD_DATA_DIR / "paper_trading" / "token_replay.db")),
    ("quotex_importer_prod_ctor", lambda: QuotexDataImporter(storage_dir=PROD_DATA_DIR / "universe" / "quotex")),
    ("paper_ledger_prod_save", lambda: PaperOrderLedger(
        ledger_path=PROD_DATA_DIR / "paper_trading" / "paper_order_ledger.jsonl",
        positions_path=PROD_DATA_DIR / "paper_trading" / "paper_positions.json",
        outcomes_path=PROD_DATA_DIR / "paper_trading" / "paper_outcomes.jsonl",
        risk_state_path=PROD_DATA_DIR / "paper_trading" / "paper_risk_state.json",
        session_state_path=PROD_DATA_DIR / "paper_trading" / "paper_session_state.json",
    )),
):
    try:
        fn()
        raise AssertionError(f"{{label}} unexpectedly succeeded")
    except PermissionError as exc:
        negative_checks[label] = {{"blocked_with": "PermissionError", "message": str(exc)[:160]}}

print(json.dumps({{"resolved_paths": resolved_map, "negative_checks": negative_checks}}))
""".format(repo_root=str(REPO_ROOT))

    # Run child check targeting the real soak_root path map (read/setup only) first, then clean soak_root before soak launch
    secret_hex = secrets.token_hex(32)
    env_soak = os.environ.copy()
    env_soak.pop("PYTEST_CURRENT_TEST", None)
    env_soak.update(build_isolated_storage_env(soak_root, enforce_strict=True, risk_secret_key=secret_hex))
    proc = subprocess.run(
        [sys.executable, "-c", child_code],
        env=env_soak,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Subprocess isolation probe failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

    child_result = json.loads(proc.stdout.strip().splitlines()[-1])

    # Remove probe residue so persistent_24h_soak_store starts clean before 24h soak
    if probe_root.exists():
        shutil.rmtree(probe_root, ignore_errors=True)
    if soak_root.exists():
        shutil.rmtree(soak_root, ignore_errors=True)
    soak_root.mkdir(parents=True, exist_ok=True)

    # Confirm verification script caused zero production mutations
    post_verify_integrity = snapshot_protected_trees()
    diffs = []
    for cat in ("data", "models_store", "logs"):
        pre_f = pre_integrity["files"][cat]
        post_f = post_verify_integrity["files"][cat]
        for k in sorted(set(pre_f) | set(post_f)):
            if pre_f.get(k) != post_f.get(k):
                diffs.append(k)
    if diffs:
        raise RuntimeError(f"Verification script mutated protected production files: {diffs}")

    verification_report = {
        "verified_at_utc": datetime.now(UTC).isoformat(),
        "dedicated_persistent_24h_soak_root": str(soak_root),
        "zero_production_fallback_verified": True,
        "subprocess_inheritance_verified": True,
        "negative_fail_closed_checks_passed": len(child_result["negative_checks"]),
        "total_resolved_paths_verified": len(child_result["resolved_paths"]),
        "production_files_hashed": pre_integrity["total_protected_files"],
        "production_mutations_during_verification": len(diffs),
        "resolved_paths": child_result["resolved_paths"],
        "negative_checks": child_result["negative_checks"],
    }
    iso_report_path = reports_dir / "pre_soak_isolation_verification.json"
    iso_report_path.write_text(json.dumps(verification_report, indent=2), encoding="utf-8")

    summary = {
        "pre_soak_integrity_path": str(pre_integrity_path),
        "pre_soak_isolation_verification_path": str(iso_report_path),
        "total_protected_files": pre_integrity["total_protected_files"],
        "counts": pre_integrity["counts"],
        "sqlite_readonly_checks": pre_integrity["sqlite_readonly_checks"],
        "total_resolved_paths_verified": verification_report["total_resolved_paths_verified"],
        "negative_fail_closed_checks_passed": verification_report["negative_fail_closed_checks_passed"],
        "production_mutations_during_verification": len(diffs),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
