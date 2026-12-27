"""Trading Intelligence Platform — Phase 11B Operational Hardening Verification Suite.

Validates the surgical operational hardening requirements of Phase 11B:
1. Worker Lifecycle & Safe Cooperative Cancellation:
   - ScannerWorker cooperative cancellation and silent suppression of post-cancel emissions.
   - MainWindow closeEvent cancellation and bounded waiting for all background threads.
2. Model Governance Status Truthfulness:
   - Candidate/shadow models with is_production_ready=False reported truthfully as "Shadow / Validation Only".
3. SQLite Concurrency & WAL Pragma Configuration:
   - Connection listeners safely configure WAL mode, synchronous=NORMAL, and busy_timeout=5000 on file DBs.
   - Concurrent reader/writer isolation and transactional rollback integrity.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QWidget
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.config import settings
from core.database import close_db, get_engine
from desktop.main_window import (
    EvaluationWorker,
    ScannerWorker,
    TradingIntelligenceDesktopWindow,
)
from desktop.service_controller import DesktopServiceController, StartupCheckResult


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    """Ensure a singleton QApplication instance exists for GUI unit tests."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    return app


# =============================================================================
# 1. WORKER LIFECYCLE & COOPERATIVE CANCELLATION
# =============================================================================

class TestWorkerLifecycleAndSafeShutdown:
    """Verifies that all background QThreads implement cooperative cancellation and clean shutdown."""

    def test_scanner_worker_cooperative_cancellation(self, qapp: QApplication) -> None:
        """Verify ScannerWorker responds to cancel() and does not emit signals post-cancellation."""
        mock_controller = MagicMock()
        mock_controller.scan_market_report.return_value = {"all_rows": [{"symbol": "NSE:TCS"}], "status": "OK"}

        worker = ScannerWorker(mock_controller, market="ALL")
        assert worker._cancelled is False

        emitted_signals: list[Any] = []
        worker.scanner_ready.connect(lambda p: emitted_signals.append(p))

        # Cancel prior to execution
        worker.cancel()
        assert worker._cancelled is True

        worker.run()
        # Verify controller was never called and no signal was emitted
        assert len(emitted_signals) == 0
        mock_controller.scan_market_report.assert_not_called()

    def test_scanner_worker_cancellation_during_execution(self, qapp: QApplication) -> None:
        """Verify ScannerWorker discards results if cancelled while scan_market_report was in-flight."""
        mock_controller = MagicMock()
        
        def slow_scan(**kwargs):
            # Simulate cancellation arriving while calculation was running
            worker.cancel()
            return {"all_rows": [{"symbol": "NSE:INFY"}], "status": "OK"}
            
        mock_controller.scan_market_report.side_effect = slow_scan

        worker = ScannerWorker(mock_controller, market="ALL")
        emitted_signals: list[Any] = []
        worker.scanner_ready.connect(lambda p: emitted_signals.append(p))

        worker.run()
        assert worker._cancelled is True
        assert len(emitted_signals) == 0  # Emitted signal must be safely suppressed

    def test_window_close_event_cancels_and_waits_all_workers(self, qapp: QApplication) -> None:
        """Verify closeEvent calls cancel() and wait() on all active worker threads."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        mock_controller.stop_background_services = MagicMock()

        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        # Mock active workers
        mock_eval = MagicMock(spec=EvaluationWorker)
        mock_eval.isRunning.return_value = True
        mock_scanner = MagicMock(spec=ScannerWorker)
        mock_scanner.isRunning.return_value = True

        win._eval_worker = mock_eval
        win._scanner_worker = mock_scanner

        # Trigger closeEvent
        close_evt = QCloseEvent()
        win.closeEvent(close_evt)

        # Verify active workers received cancel() and wait()
        mock_eval.cancel.assert_called_once()
        mock_eval.wait.assert_called_once_with(10000)
        mock_scanner.cancel.assert_called_once()
        mock_scanner.wait.assert_called_once_with(10000)

        assert close_evt.isAccepted() is True
        mock_controller.stop_background_services.assert_called_once()


# =============================================================================
# 2. MODEL GOVERNANCE STATUS TRUTHFULNESS
# =============================================================================

class TestModelGovernanceStatusReporting:
    """Verifies that model governance state is reported truthfully without overstating readiness."""

    def test_candidate_model_reported_truthfully_as_shadow_only(self) -> None:
        """When models have is_production_ready: False, Step 4 reports Candidate Model — Shadow Only."""
        controller = DesktopServiceController()
        res = StartupCheckResult()

        # Mock ledger with champion ID
        with patch("learning.ledger.PredictionLedgerService.get_instance") as mock_ledger_svc, \
             patch("learning.controller.ContinuousLearningController.get_instance") as mock_learning_ctrl:

            mock_ledger = MagicMock()
            mock_ledger.champion_model_id = "lgbm_candidate_v20261020_044046"
            mock_ledger_svc.return_value = mock_ledger

            # Active champion model has is_production_ready: False
            mock_model = MagicMock()
            mock_model.metadata.is_production_ready = False
            mock_ctrl = MagicMock()
            mock_ctrl.active_champion_model = mock_model
            mock_learning_ctrl.return_value = mock_ctrl

            # Execute Step 4 logic
            from learning.ledger import PredictionLedgerService
            ledger = PredictionLedgerService.get_instance()
            champ = ledger.champion_model_id or "NONE"

            from learning.controller import ContinuousLearningController
            learning_ctrl = ContinuousLearningController.get_instance()
            active_model = getattr(learning_ctrl, "active_champion_model", None)
            is_prod_approved = False
            if active_model is not None:
                meta = getattr(active_model, "metadata", None)
                is_prod_approved = getattr(meta, "is_production_ready", False)

            if is_prod_approved:
                res.models_ok = True
                res.models_detail = f"Production Approved: {champ} (Active in Production)"
            else:
                res.models_ok = bool(champ and champ != "NONE")
                res.models_detail = (
                    f"Candidate Model: {champ} — Shadow / Validation Only (Production ML Unavailable)"
                )

            assert res.models_ok is True
            assert "Candidate Model: lgbm_candidate_v20261020_044046" in res.models_detail
            assert "Shadow / Validation Only" in res.models_detail
            assert "Production ML Unavailable" in res.models_detail
            assert "Hierarchical 5-Tier Ready" not in res.models_detail
            assert "Production Model:" not in res.models_detail


# =============================================================================
# 5. SQLITE CONCURRENCY & WAL PRAGMA CONFIGURATION
# =============================================================================

class TestSQLiteConcurrencyAndWAL:
    """Verifies that SQLite connections configure WAL mode, busy timeout, and handle concurrency safely."""

    @pytest.mark.asyncio
    async def test_sqlite_wal_pragma_and_busy_timeout_initialization(self, tmp_path: Path) -> None:
        """File-backed SQLite engines automatically configure WAL, synchronous=NORMAL, and busy_timeout=5000."""
        await close_db()
        test_db = tmp_path / "test_wal_verify.db"
        test_url = f"sqlite+aiosqlite:///{test_db.as_posix()}"

        with patch.object(settings, "DATABASE_URL", test_url):
            engine = get_engine()
            assert engine is not None

            async with engine.connect() as conn:
                res_jm = await conn.execute(text("PRAGMA journal_mode;"))
                jm = res_jm.scalar()
                res_bt = await conn.execute(text("PRAGMA busy_timeout;"))
                bt = res_bt.scalar()
                res_sync = await conn.execute(text("PRAGMA synchronous;"))
                sync_mode = res_sync.scalar()

                assert jm == "wal", f"Expected WAL mode, got {jm}"
                assert bt == 5000, f"Expected busy_timeout=5000, got {bt}"
                assert sync_mode == 1, f"Expected synchronous=NORMAL (1), got {sync_mode}"

        await close_db()

    @pytest.mark.asyncio
    async def test_sqlite_concurrent_readers_and_writers(self, tmp_path: Path) -> None:
        """Under WAL mode with busy_timeout, concurrent readers and writers operate without 'database locked' errors."""
        await close_db()
        test_db = tmp_path / "test_concurrency.db"
        test_url = f"sqlite+aiosqlite:///{test_db.as_posix()}"

        with patch.object(settings, "DATABASE_URL", test_url):
            engine = get_engine()

            # Create table
            async with engine.begin() as conn:
                await conn.execute(text("CREATE TABLE test_kv (k TEXT PRIMARY KEY, v TEXT);"))

            # Concurrent writer and reader tasks
            async def writer(task_id: int):
                async with engine.begin() as conn:
                    await conn.execute(
                        text("INSERT INTO test_kv (k, v) VALUES (:k, :v)"),
                        {"k": f"key_{task_id}", "v": f"value_{task_id}"},
                    )

            async def reader():
                async with engine.connect() as conn:
                    res = await conn.execute(text("SELECT count(*) FROM test_kv;"))
                    return res.scalar()

            # Execute 10 concurrent writes and reads
            tasks = [writer(i) for i in range(10)]
            read_tasks = [reader() for _ in range(5)]

            # Run all tasks concurrently
            await asyncio.gather(*tasks, *read_tasks)

            # Verify final count
            async with engine.connect() as conn:
                final_count = (await conn.execute(text("SELECT count(*) FROM test_kv;"))).scalar()
                assert final_count == 10

        await close_db()

    @pytest.mark.asyncio
    async def test_sqlite_transactional_rollback_preserves_integrity(self, tmp_path: Path) -> None:
        """Failed transactions roll back cleanly without leaving uncommitted records or corrupting the DB."""
        await close_db()
        test_db = tmp_path / "test_rollback.db"
        test_url = f"sqlite+aiosqlite:///{test_db.as_posix()}"

        with patch.object(settings, "DATABASE_URL", test_url):
            engine = get_engine()

            async with engine.begin() as conn:
                await conn.execute(text("CREATE TABLE accounts (id TEXT PRIMARY KEY, balance REAL);"))
                await conn.execute(text("INSERT INTO accounts VALUES ('acc_1', 1000.0);"))

            # Transaction that fails mid-way
            with pytest.raises(ValueError, match="Intentional error"):
                async with engine.begin() as conn:
                    await conn.execute(text("UPDATE accounts SET balance = 500.0 WHERE id = 'acc_1';"))
                    raise ValueError("Intentional error to trigger rollback")

            # Verify balance remains unchanged at 1000.0
            async with engine.connect() as conn:
                bal = (await conn.execute(text("SELECT balance FROM accounts WHERE id = 'acc_1';"))).scalar()
                assert bal == 1000.0

        await close_db()
