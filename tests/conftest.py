"""Trading Intelligence Platform - Pytest Configuration & Test Fixtures."""

import asyncio
from collections.abc import AsyncGenerator
import os
from pathlib import Path
import secrets
import shutil
import tempfile

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from data.storage.models import Base

TEST_DB_PATH = Path(__file__).parent / "test_scratch.db"
TEST_DB_URL = f"sqlite+aiosqlite:///{TEST_DB_PATH.as_posix()}"

_SESSION_SANDBOX_DIR: Path | None = None


def _snapshot_protected_ledger_baseline() -> None:
    """Record pre-test read-only SHA-256 baseline of protected ledgers for immutability assertions."""
    repo_root = Path(__file__).resolve().parent.parent
    outcomes = repo_root / "data" / "ledger" / "prediction_outcomes.jsonl"
    if outcomes.exists() and "JARVIS_SESSION_OUTCOMES_SHA256" not in os.environ:
        import hashlib
        with outcomes.open("rb") as fh:
            os.environ["JARVIS_SESSION_OUTCOMES_SHA256"] = hashlib.file_digest(fh, "sha256").hexdigest()
        os.environ["JARVIS_SESSION_OUTCOMES_BYTES"] = str(outcomes.stat().st_size)


def pytest_configure(config):
    """Redirect session-level sandbox paths before test collection imports project modules."""
    global _SESSION_SANDBOX_DIR
    _snapshot_protected_ledger_baseline()
    if _SESSION_SANDBOX_DIR is None:
        _SESSION_SANDBOX_DIR = Path(tempfile.mkdtemp(prefix="jarvis_pytest_session_"))
        (_SESSION_SANDBOX_DIR / "data" / "universe" / "quotex").mkdir(parents=True, exist_ok=True)
        os.environ["JARVIS_STORAGE_ROOT"] = str(_SESSION_SANDBOX_DIR)
        os.environ["JARVIS_UNIVERSE_SYNC_LOG_PATH"] = str(_SESSION_SANDBOX_DIR / "data" / "universe" / "universe_sync_log.jsonl")
        prod_eq_cache = Path(__file__).resolve().parent.parent / "data" / "universe" / "equity_candles_cache.json"
        if prod_eq_cache.exists():
            ro_cache = _SESSION_SANDBOX_DIR / "ro_equity_candles_cache.json"
            shutil.copy2(prod_eq_cache, ro_cache)
            os.environ["JARVIS_EQUITY_CACHE_SEED"] = str(ro_cache)


def pytest_unconfigure(config):
    """Remove session-level temporary sandbox directory after pytest finishes."""
    global _SESSION_SANDBOX_DIR
    if _SESSION_SANDBOX_DIR is not None:
        shutil.rmtree(_SESSION_SANDBOX_DIR, ignore_errors=True)
        _SESSION_SANDBOX_DIR = None


@pytest.fixture(autouse=True)
def isolate_test_environment(monkeypatch, tmp_path):
    """Autouse fixture ensuring EVERY test executes in a hermetically isolated sandbox.

    Guarantees:
    1. Zero writes to production prediction outcomes or pending ledgers.
    2. Zero writes to production continuous learning state, audit logs, datasets, or models store.
    3. Zero writes to paper trading, forex paper trading, universe sync log, forex cache, or research dirs.
    4. Isolated SQLite database paths.
    5. Automatic teardown: background worker threads are stopped and singletons are cleanly reset.
    """
    import core.config as c_config
    import core.recovery.snapshot as c_snapshot
    import core.universe as c_universe
    import data.ingestion.forex as d_forex
    import data.ingestion.nse as d_nse
    import forex.learning.lifecycle as fx_lifecycle
    import forex.market_data.cache as fx_cache
    import forex.paper.account as fx_account
    import forex.paper.execution as fx_exec
    import forex.providers.manager as fx_prov_mgr
    import learning.controller as l_controller
    import learning.dataset as l_dataset
    import learning.evaluator as l_evaluator
    import learning.ledger as l_ledger
    import learning.orchestrator as l_orchestrator
    import learning.shadow as l_shadow
    import learning.trainer as l_trainer
    import learning.workers as l_workers
    import models.registry as m_registry
    import paper_trading.engine as pt_engine
    import paper_trading.evaluator as pt_evaluator
    import paper_trading.health_report as pt_health
    import paper_trading.ledger as pt_ledger
    import paper_trading.prediction_store as pt_store
    import paper_trading.reporting as pt_reporting
    import paper_trading.worker as pt_worker
    import research.forex_research_pipeline as r_fx_pipe

    # 1. Build isolated sandbox directory structure
    iso_root = tmp_path / "test_sandbox"
    iso_root.mkdir(parents=True, exist_ok=True)

    iso_ledger_dir = iso_root / "ledger"
    iso_ledger_dir.mkdir(parents=True, exist_ok=True)
    iso_ledger_file = iso_ledger_dir / "prediction_outcomes.jsonl"
    iso_pending_file = iso_ledger_dir / "pending_predictions.jsonl"
    iso_fx_pred_ledger = iso_ledger_dir / "forex_prediction_ledger.jsonl"
    iso_fx_out_ledger = iso_ledger_dir / "forex_prediction_outcomes.jsonl"

    iso_learning_dir = iso_root / "learning"
    iso_learning_dir.mkdir(parents=True, exist_ok=True)
    iso_state_file = iso_learning_dir / "learning_controller_state.json"
    iso_audit_file = iso_learning_dir / "learning_audit_ledger.jsonl"
    iso_orch_state = iso_learning_dir / "orchestrator_state.json"
    iso_orch_audit = iso_learning_dir / "orchestrator_audit_ledger.jsonl"
    iso_eval_reports_dir = iso_learning_dir / "reports" / "evaluations"
    iso_eval_reports_dir.mkdir(parents=True, exist_ok=True)
    iso_eval_ledger = iso_learning_dir / "model_evaluations_ledger.jsonl"
    iso_shadow_reg = iso_learning_dir / "shadow_candidates.json"
    iso_learning_datasets = iso_learning_dir / "datasets"
    iso_learning_datasets.mkdir(parents=True, exist_ok=True)
    iso_resolved_outcomes = iso_learning_dir / "resolved_learning_outcomes.jsonl"

    iso_models_dir = iso_root / "models_store"
    iso_models_dir.mkdir(parents=True, exist_ok=True)
    iso_candidates_dir = iso_root / "models_candidates"
    iso_candidates_dir.mkdir(parents=True, exist_ok=True)

    iso_universe_dir = iso_root / "universe"
    iso_universe_dir.mkdir(parents=True, exist_ok=True)
    iso_quotex_dir = iso_universe_dir / "quotex"
    iso_quotex_dir.mkdir(parents=True, exist_ok=True)
    iso_sync_log = iso_universe_dir / "universe_sync_log.jsonl"
    iso_equity_cache = iso_universe_dir / "equity_candles_cache.json"
    iso_fx_cache = iso_universe_dir / "fx_candles_cache.json"
    iso_fx_cache_5m = iso_universe_dir / "fx_candles_5m_cache.json"
    iso_fx_clean_daily = iso_universe_dir / "clean_fx_daily_reference_cache.json"
    iso_fx_clean_5m = iso_universe_dir / "clean_fx_intraday_5m_cache.json"

    iso_snapshots_dir = iso_root / "snapshots"
    iso_snapshots_dir.mkdir(parents=True, exist_ok=True)

    iso_paper_dir = iso_root / "paper_trading"
    iso_paper_dir.mkdir(parents=True, exist_ok=True)
    iso_paper_orders = iso_paper_dir / "paper_order_ledger.jsonl"
    iso_paper_positions = iso_paper_dir / "paper_positions.jsonl"
    iso_paper_outcomes = iso_paper_dir / "paper_trade_outcomes.jsonl"
    iso_paper_risk = iso_paper_dir / "paper_risk_state.json"
    iso_paper_report = iso_paper_dir / "paper_performance_report.json"
    iso_fx_paper_positions = iso_paper_dir / "forex_paper_positions.json"
    iso_fx_paper_ledger = iso_paper_dir / "forex_paper_ledger.jsonl"
    iso_fx_account_state = iso_paper_dir / "forex_account_state.json"
    iso_paper_session = iso_paper_dir / "paper_session_state.json"
    iso_consumed_tokens = iso_paper_dir / "token_replay.db"
    iso_fsm_state = iso_paper_dir / "fsm_state.json"

    iso_security_dir = iso_root / "security"
    iso_security_dir.mkdir(parents=True, exist_ok=True)
    iso_risk_secret_file = iso_security_dir / "risk_token.key"

    iso_research_dir = iso_root / "research"
    iso_research_models = iso_research_dir / "models"
    iso_research_datasets = iso_research_dir / "datasets"
    iso_research_models.mkdir(parents=True, exist_ok=True)
    iso_research_datasets.mkdir(parents=True, exist_ok=True)
    iso_research_audit = iso_research_dir / "research_audit_ledger.jsonl"

    iso_sqlite_db = iso_root / "trading_test.db"

    iso_bridge_dir = iso_root / "bridge"
    iso_bridge_dir.mkdir(parents=True, exist_ok=True)
    iso_bridge_registry = iso_bridge_dir / "token_registry.json"

    # 2. Copy read-only champion model if present so model evaluation tests work seamlessly
    prod_root = Path(__file__).resolve().parent.parent
    prod_champ = prod_root / "models_store" / "lgbm_champion_v1.0"
    if prod_champ.exists():
        try:
            shutil.copytree(prod_champ, iso_models_dir / "lgbm_champion_v1.0", dirs_exist_ok=True)
        except Exception:
            pass

    # 3. Monkeypatch module paths
    monkeypatch.setattr(l_ledger, "LEDGER_FILE_PATH", iso_ledger_file)
    monkeypatch.setattr(l_ledger, "PENDING_LEDGER_FILE_PATH", iso_pending_file)
    monkeypatch.setattr(l_controller, "DEFAULT_STATE_FILE", iso_state_file)
    monkeypatch.setattr(l_controller, "DEFAULT_AUDIT_LOG_FILE", iso_audit_file)
    monkeypatch.setattr(l_orchestrator, "DEFAULT_ORCHESTRATOR_STATE_FILE", iso_orch_state)
    monkeypatch.setattr(l_orchestrator, "DEFAULT_ORCHESTRATOR_AUDIT_FILE", iso_orch_audit)
    monkeypatch.setattr(l_evaluator, "REPORTS_EVAL_DIR", iso_eval_reports_dir)
    monkeypatch.setattr(l_evaluator, "EVALUATIONS_LEDGER_FILE", iso_eval_ledger)
    monkeypatch.setattr(l_shadow, "CANDIDATES_DIR", iso_candidates_dir)
    monkeypatch.setattr(l_shadow, "SHADOW_REGISTRY_FILE", iso_shadow_reg)
    monkeypatch.setattr(l_dataset, "DATASETS_DIR", iso_learning_datasets)
    monkeypatch.setattr(l_trainer, "DEFAULT_CANDIDATES_DIR", iso_candidates_dir)
    monkeypatch.setattr(l_workers, "RESOLVED_OUTCOMES_FILE", iso_resolved_outcomes)

    monkeypatch.setattr(c_universe, "SYNC_LOG_PATH", iso_sync_log)
    monkeypatch.setattr(d_nse, "_EQUITY_CACHE_FILE", iso_equity_cache)
    monkeypatch.setattr(d_forex, "DISK_CACHE_PATH", iso_fx_cache)
    monkeypatch.setattr(d_forex, "DISK_CACHE_5M_PATH", iso_fx_cache_5m)

    monkeypatch.setattr(fx_exec, "POSITIONS_FILE", iso_fx_paper_positions)
    monkeypatch.setattr(fx_exec, "ORDERS_LEDGER_FILE", iso_fx_paper_ledger)
    monkeypatch.setattr(fx_exec, "ACCOUNT_STATE_PATH", iso_fx_account_state)
    monkeypatch.setattr(fx_account, "ACCOUNT_STATE_PATH", iso_fx_account_state)
    monkeypatch.setattr(fx_lifecycle, "FOREX_PRED_LEDGER", iso_fx_pred_ledger)
    monkeypatch.setattr(fx_lifecycle, "FOREX_OUTCOMES_LEDGER", iso_fx_out_ledger)
    monkeypatch.setattr(fx_lifecycle, "FOREX_DATASETS_DIR", iso_research_datasets)
    monkeypatch.setattr(fx_cache, "CACHE_DIR", iso_universe_dir)
    monkeypatch.setattr(fx_cache, "CLEAN_DAILY_CACHE", iso_fx_clean_daily)
    monkeypatch.setattr(fx_cache, "CLEAN_INTRADAY_CACHE", iso_fx_clean_5m)

    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_LEDGER_PATH", iso_paper_orders)
    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_POSITIONS_PATH", iso_paper_positions)
    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_OUTCOMES_PATH", iso_paper_outcomes)
    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_RISK_STATE_PATH", iso_paper_risk)
    monkeypatch.setattr(pt_reporting, "DEFAULT_REPORT_PATH", iso_paper_report)
    monkeypatch.setattr(pt_store, "DEFAULT_PAPER_STORE_DIR", iso_paper_dir)
    monkeypatch.setattr(pt_evaluator, "DEFAULT_PAPER_STORE_DIR", iso_paper_dir)
    monkeypatch.setattr(pt_worker, "DEFAULT_PAPER_STORE_DIR", iso_paper_dir)
    monkeypatch.setattr(pt_health, "DEFAULT_PAPER_STORE_DIR", iso_paper_dir)

    monkeypatch.setattr(r_fx_pipe, "RESEARCH_BASE_DIR", iso_research_dir)
    monkeypatch.setattr(r_fx_pipe, "RESEARCH_MODELS_DIR", iso_research_models)
    monkeypatch.setattr(r_fx_pipe, "RESEARCH_DATASETS_DIR", iso_research_datasets)
    monkeypatch.setattr(r_fx_pipe, "RESEARCH_AUDIT_LOG", iso_research_audit)

    monkeypatch.setattr(c_config.settings, "MODEL_STORAGE_DIR", iso_models_dir)
    monkeypatch.setattr(c_config.settings, "SQLITE_DATABASE_PATH", iso_sqlite_db)
    monkeypatch.setattr(c_config.settings, "LEARNING_DATASET_DIR", str(iso_learning_datasets))
    monkeypatch.setattr(c_config.settings, "LEARNING_CANDIDATES_DIR", str(iso_candidates_dir))
    monkeypatch.setattr(c_config.settings, "LEARNING_REPORTS_DIR", str(iso_learning_dir / "reports"))
    monkeypatch.setattr(c_config.settings, "LEARNING_AUDIT_LEDGER_PATH", str(iso_audit_file))
    monkeypatch.setattr(c_config.settings, "LEARNING_STATE_PATH", str(iso_state_file))
    monkeypatch.setattr(c_config.settings, "LEARNING_RESOLVED_OUTCOMES_PATH", str(iso_resolved_outcomes))
    monkeypatch.setattr(c_config.settings, "BRIDGE_REGISTRY_PATH", iso_bridge_registry)
    monkeypatch.setattr(c_config.settings, "ENABLE_LOCAL_BRIDGE", False)
    monkeypatch.setattr(c_config.settings, "BRIDGE_HOST", "127.0.0.1")
    monkeypatch.setenv("JARVIS_STORAGE_ROOT", str(tmp_path / "test_sandbox_root"))
    monkeypatch.setenv("MODEL_STORAGE_DIR", str(iso_models_dir))
    monkeypatch.setenv("SNAPSHOT_DIR", str(iso_snapshots_dir))
    monkeypatch.setenv("JARVIS_UNIVERSE_DIR", str(iso_universe_dir))
    monkeypatch.setenv("JARVIS_EQUITY_CACHE_PATH", str(iso_equity_cache))
    monkeypatch.setenv("JARVIS_QUOTEX_IMPORT_DIR", str(iso_quotex_dir))

    # 4. Patch ModelRegistry, SnapshotManager, PaperOrderLedger, and PaperTrading defaults
    orig_registry_init = m_registry.ModelRegistry.__init__

    def patched_registry_init(self, base_dir=None, session_factory=None):
        target_dir = base_dir if base_dir is not None else iso_models_dir
        orig_registry_init(self, base_dir=target_dir, session_factory=session_factory)

    monkeypatch.setattr(m_registry.ModelRegistry, "__init__", patched_registry_init)

    orig_snapshot_init = c_snapshot.SnapshotManager.__init__

    def patched_snapshot_init(self, snapshot_dir=None):
        target_dir = snapshot_dir if snapshot_dir is not None else iso_snapshots_dir
        orig_snapshot_init(self, snapshot_dir=target_dir)

    monkeypatch.setattr(c_snapshot.SnapshotManager, "__init__", patched_snapshot_init)

    orig_pt_ledger_init = pt_ledger.PaperOrderLedger.__init__
    prod_paper_dir = (prod_root / "data" / "paper_trading").resolve()

    def _resolve_paper_file(f_path, default_iso):
        if f_path is None:
            return default_iso
        try:
            p = Path(f_path).resolve()
            if prod_paper_dir in p.parents or p.parent == prod_paper_dir:
                return default_iso
        except Exception:
            pass
        return Path(f_path)

    def patched_pt_ledger_init(
        self,
        ledger_path=None,
        positions_path=None,
        outcomes_path=None,
        risk_state_path=None,
        session_state_path=None,
        **kwargs,
    ):
        storage_dir = kwargs.get("storage_dir")
        use_storage_dir = False
        if storage_dir is not None:
            try:
                sp = Path(storage_dir).resolve()
                if sp != prod_paper_dir and prod_paper_dir not in sp.parents:
                    use_storage_dir = True
                else:
                    kwargs["storage_dir"] = None
            except Exception:
                kwargs["storage_dir"] = None

        if use_storage_dir:
            orig_pt_ledger_init(
                self,
                ledger_path=_resolve_paper_file(ledger_path, None) if ledger_path is not None else None,
                positions_path=_resolve_paper_file(positions_path, None) if positions_path is not None else None,
                outcomes_path=_resolve_paper_file(outcomes_path, None) if outcomes_path is not None else None,
                risk_state_path=_resolve_paper_file(risk_state_path, None) if risk_state_path is not None else None,
                session_state_path=_resolve_paper_file(session_state_path, None) if session_state_path is not None else None,
                **kwargs,
            )
            return

        orig_pt_ledger_init(
            self,
            ledger_path=_resolve_paper_file(ledger_path, iso_paper_orders),
            positions_path=_resolve_paper_file(positions_path, iso_paper_positions),
            outcomes_path=_resolve_paper_file(outcomes_path, iso_paper_outcomes),
            risk_state_path=_resolve_paper_file(risk_state_path, iso_paper_risk),
            session_state_path=_resolve_paper_file(session_state_path, iso_paper_session),
            **kwargs,
        )

    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_SESSION_STATE_PATH", iso_paper_session)
    monkeypatch.setattr(pt_ledger.PaperOrderLedger, "__init__", patched_pt_ledger_init)

    # Isolate TokenReplayCache, managed HMAC secret/keyring, RiskEngine, AutonomousTradingFSM, and PaperTradingWorker per test
    import core.tokens as c_tokens
    import risk.engine as r_engine
    import paper_trading.fsm as pt_fsm
    import paper_trading.worker as pt_worker

    iso_risk_secret_hex = secrets.token_hex(32)
    c_tokens.write_managed_risk_secret_file(
        iso_risk_secret_file,
        secret=iso_risk_secret_hex,
        key_version="v1",
    )
    monkeypatch.setattr(c_config.settings, "ENFORCE_RISK_TOKENS", True)
    monkeypatch.setattr(c_config.settings, "RISK_TOKEN_SECRET_KEY", iso_risk_secret_hex)
    monkeypatch.setattr(c_config.settings, "RISK_TOKEN_SECRET_FILE", iso_risk_secret_file)
    monkeypatch.setattr(c_config.settings, "RISK_TOKEN_KEY_VERSION", "v1")
    monkeypatch.setattr(c_config.settings, "RISK_TOKEN_REPLAY_DB_PATH", iso_consumed_tokens)
    monkeypatch.setenv("RISK_TOKEN_SECRET_KEY", iso_risk_secret_hex)
    monkeypatch.setenv("RISK_TOKEN_SECRET_FILE", str(iso_risk_secret_file))
    monkeypatch.setenv("RISK_TOKEN_KEY_VERSION", "v1")
    monkeypatch.setenv("RISK_TOKEN_REPLAY_DB_PATH", str(iso_consumed_tokens))

    c_tokens.TokenReplayCache.reset()
    r_engine.RiskEngine.reset_instance()
    fx_exec.ForexPaperTradingEngine.reset_instance()
    orig_token_cache_init = c_tokens.TokenReplayCache.__init__

    def patched_token_cache_init(self, persistence_path=None):
        effective = (
            persistence_path
            if persistence_path is not None
            else getattr(c_config.settings, "RISK_TOKEN_REPLAY_DB_PATH", None)
        )
        orig_token_cache_init(self, persistence_path=_resolve_paper_file(effective, iso_consumed_tokens))
        self._used_default_path = persistence_path is None

    monkeypatch.setattr(c_tokens.TokenReplayCache, "__init__", patched_token_cache_init)
    monkeypatch.setattr(c_tokens.TokenReplayCache, "_instance", None)
    monkeypatch.setattr(r_engine.RiskEngine, "_instance", None)
    monkeypatch.setattr(pt_fsm, "DEFAULT_FSM_STATE_PATH", iso_fsm_state)
    monkeypatch.setattr(pt_worker, "DEFAULT_PAPER_STORE_DIR", iso_paper_dir)

    orig_fsm_init = pt_fsm.AutonomousTradingFSM.__init__

    def patched_fsm_init(self, engine=None, risk_engine=None, persistence_path=None):
        orig_fsm_init(
            self,
            engine=engine,
            risk_engine=risk_engine,
            persistence_path=_resolve_paper_file(persistence_path, iso_fsm_state),
        )

    monkeypatch.setattr(pt_fsm.AutonomousTradingFSM, "__init__", patched_fsm_init)

    prod_default_paper_resolved = (prod_root / "data" / "paper_trading").resolve()

    def _resolve_isolated_paper_dir(store_dir):
        if store_dir is None:
            return iso_paper_dir
        p = Path(store_dir)
        if p == Path("data/paper_trading") or p.resolve() == prod_default_paper_resolved:
            return iso_paper_dir
        return p

    orig_pt_store_init = pt_store.PaperTradingPredictionStore.__init__

    def patched_pt_store_init(self, store_dir=None):
        orig_pt_store_init(self, store_dir=_resolve_isolated_paper_dir(store_dir))

    monkeypatch.setattr(pt_store.PaperTradingPredictionStore, "__init__", patched_pt_store_init)

    orig_pt_eval_init = pt_evaluator.PaperTradingEvaluator.__init__

    def patched_pt_eval_init(self, store_dir=None):
        orig_pt_eval_init(self, store_dir=_resolve_isolated_paper_dir(store_dir))

    monkeypatch.setattr(pt_evaluator.PaperTradingEvaluator, "__init__", patched_pt_eval_init)

    orig_pt_worker_init = pt_worker.PaperTradingWorker.__init__

    def patched_pt_worker_init(self, store_dir=None, *args, **kwargs):
        if "fx_cache_path" not in kwargs and not args:
            kwargs["fx_cache_path"] = iso_fx_cache
        orig_pt_worker_init(self, _resolve_isolated_paper_dir(store_dir), *args, **kwargs)

    monkeypatch.setattr(pt_worker.PaperTradingWorker, "__init__", patched_pt_worker_init)

    orig_pt_op_status = pt_worker.PaperTradingWorker.get_operational_status.__func__

    def patched_pt_op_status(cls, store_dir=None):
        return orig_pt_op_status(cls, store_dir=_resolve_isolated_paper_dir(store_dir))

    monkeypatch.setattr(pt_worker.PaperTradingWorker, "get_operational_status", classmethod(patched_pt_op_status))

    # 5. Clean reset before test execution
    try:
        from learning.workers import ContinuousLearningSupervisor
        if ContinuousLearningSupervisor._instance is not None:
            ContinuousLearningSupervisor._instance.stop_all()
        ContinuousLearningSupervisor.reset_instance()
    except Exception:
        pass

    try:
        from learning.orchestrator import AutonomousLearningOrchestrator
        if AutonomousLearningOrchestrator._instance is not None:
            AutonomousLearningOrchestrator._instance.stop_periodic_scheduler()
        AutonomousLearningOrchestrator.reset_instance()
    except Exception:
        pass

    l_ledger.PredictionLedgerService.reset_instance()
    l_controller.ContinuousLearningController.reset_instance()
    pt_engine.PaperTradingEngine.reset_instance()
    pt_ledger.PaperOrderLedger.reset_instance()
    c_tokens.TokenReplayCache.reset()
    r_engine.RiskEngine.reset_instance()
    fx_exec.ForexPaperTradingEngine.reset_instance()
    fx_lifecycle.ForexLearningLifecycle._instance = None
    fx_prov_mgr.ForexProviderManager._instance = None
    l_shadow.ShadowModelManager._default_instance = None
    try:
        from data.market_state import MarketStateService
        MarketStateService.reset_instance()
    except Exception:
        pass
    try:
        from market_data.providers.quotex.provider import QuotexMarketDataProvider
        QuotexMarketDataProvider.reset_instance()
    except Exception:
        pass
    try:
        from bridge.security import InMemorySecretBackend, reset_bridge_security_state, set_default_secret_backend
        from core.logging import clear_registered_secrets

        clear_registered_secrets()
        reset_bridge_security_state()
        set_default_secret_backend(InMemorySecretBackend())
    except Exception:
        pass

    yield {
        "sandbox": iso_root,
        "ledger_file": iso_ledger_file,
        "pending_file": iso_pending_file,
        "state_file": iso_state_file,
        "audit_file": iso_audit_file,
        "models_dir": iso_models_dir,
        "candidates_dir": iso_candidates_dir,
        "universe_dir": iso_universe_dir,
        "snapshots_dir": iso_snapshots_dir,
        "paper_dir": iso_paper_dir,
        "paper_orders": iso_paper_orders,
        "paper_positions": iso_paper_positions,
        "paper_outcomes": iso_paper_outcomes,
        "fx_paper_ledger": iso_fx_paper_ledger,
        "fx_account_state": iso_fx_account_state,
        "research_dir": iso_research_dir,
        "sqlite_db": iso_sqlite_db,
    }

    # 6. Teardown: Stop any background workers & Desktop Qt threads cleanly and reset singletons
    try:
        from PySide6.QtWidgets import QApplication
        qt_app = QApplication.instance()
        if qt_app is not None:
            for w in qt_app.topLevelWidgets():
                if hasattr(w, "_shutdown_workers_and_timers"):
                    try:
                        w._shutdown_workers_and_timers()
                        w.close()
                    except Exception:
                        pass
            qt_app.processEvents()
    except Exception:
        pass
    try:
        from forex.services.background_worker import ForexBackgroundWorker
        ForexBackgroundWorker.stop_if_initialized()
        ForexBackgroundWorker._instance = None
    except Exception:
        pass
    try:
        from data.ingestion.nse import close_shared_http_client
        close_shared_http_client()
    except Exception:
        pass
    if l_ledger.PredictionLedgerService._instance is not None:
        try:
            l_ledger.PredictionLedgerService._instance.stop_background_resolver()
        except Exception:
            pass
    if l_controller.ContinuousLearningController._instance is not None:
        try:
            l_controller.ContinuousLearningController._instance.stop_background_loop()
        except Exception:
            pass

    try:
        from learning.workers import ContinuousLearningSupervisor
        if ContinuousLearningSupervisor._instance is not None:
            ContinuousLearningSupervisor._instance.stop_all()
        ContinuousLearningSupervisor.reset_instance()
    except Exception:
        pass

    try:
        from learning.orchestrator import AutonomousLearningOrchestrator
        if AutonomousLearningOrchestrator._instance is not None:
            AutonomousLearningOrchestrator._instance.stop_periodic_scheduler()
        AutonomousLearningOrchestrator.reset_instance()
    except Exception:
        pass

    l_ledger.PredictionLedgerService.reset_instance()
    l_controller.ContinuousLearningController.reset_instance()
    pt_engine.PaperTradingEngine.reset_instance()
    pt_ledger.PaperOrderLedger.reset_instance()
    c_tokens.TokenReplayCache.reset()
    r_engine.RiskEngine.reset_instance()
    fx_exec.ForexPaperTradingEngine.reset_instance()
    fx_lifecycle.ForexLearningLifecycle._instance = None
    fx_prov_mgr.ForexProviderManager._instance = None
    l_shadow.ShadowModelManager._default_instance = None
    try:
        from data.market_state import MarketStateService
        MarketStateService.reset_instance()
    except Exception:
        pass
    try:
        from market_data.providers.quotex.provider import QuotexMarketDataProvider
        QuotexMarketDataProvider.reset_instance()
    except Exception:
        pass
    try:
        from bridge.security import reset_bridge_security_state, set_default_secret_backend
        from core.logging import clear_registered_secrets

        reset_bridge_security_state()
        set_default_secret_backend(None)
        clear_registered_secrets()
    except Exception:
        pass


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for each test case."""
    policy = asyncio.get_event_loop_policy()
    loop = policy.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="function")
async def test_engine(tmp_path):
    """Create isolated SQLite database engine for test with per-test temporary scratch file."""
    db_path = tmp_path / "test_scratch.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_async_engine(
        db_url,
        echo=False,
        poolclass=NullPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def db_session(test_engine) -> AsyncGenerator[AsyncSession, None]:
    """Provide an isolated async session for database operations."""
    session_factory = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with session_factory() as session:
        yield session
        await session.rollback()


@pytest.fixture
def sample_coinbase_match_payload():
    """Sample raw match JSON payload from Coinbase Exchange."""
    return {
        "type": "match",
        "trade_id": 987654321,
        "maker_order_id": "d0e12345-6789-abcd-ef01-234567890abc",
        "taker_order_id": "e1f23456-789a-bcde-f012-3456789abcde",
        "side": "buy",
        "size": "0.15000000",
        "price": "65432.10",
        "product_id": "BTC-USD",
        "sequence": 100200300,
        "time": "2026-10-04T08:00:00.123456Z",
    }


@pytest.fixture
def sample_coinbase_ticker_payload():
    """Sample raw ticker JSON payload from Coinbase Exchange."""
    return {
        "type": "ticker",
        "sequence": 100200301,
        "product_id": "ETH-USD",
        "price": "3450.50",
        "open_24h": "3400.00",
        "volume_24h": "50000.0",
        "low_24h": "3350.00",
        "high_24h": "3500.00",
        "best_bid": "3450.40",
        "best_bid_size": "5.5",
        "best_ask": "3450.60",
        "best_ask_size": "8.2",
        "side": "sell",
        "time": "2026-10-04T08:00:01.000000Z",
        "trade_id": 87654321,
        "last_size": "1.2",
    }
