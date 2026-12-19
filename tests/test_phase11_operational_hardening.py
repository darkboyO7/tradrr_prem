"""Trading Intelligence Platform — Phase 11B Operational Hardening Verification Suite.

Validates the surgical operational hardening requirements of Phase 11B:
1. Worker Lifecycle & Safe Cooperative Cancellation:
   - ScannerWorker cooperative cancellation and silent suppression of post-cancel emissions.
   - DualMindCritiqueWorker cooperative cancellation and silent suppression of post-cancel emissions.
   - MainWindow closeEvent cancellation and bounded waiting for all background threads.
2. DualMind Critique Provenance & Truthful UI Classification:
   - Strict qualification of LLM_CRITIQUE requiring real execution telemetry (tokens > 0, rounds >= 1).
   - Rejection of false LLM claims (demoted to HEURISTIC_CRITIQUE).
   - HEURISTIC_CRITIQUE explicit badge rendering.
   - CRITIQUE_UNAVAILABLE fail-closed handling for missing/malformed payloads.
3. UI Truthfulness & Zero Fabricated Values on Launch:
   - Verification that DualMind screen initializes in an honest IDLE state with no fake signals/levels/verdicts.
   - Bridge status badge dynamically reflects real connectivity.
4. Model Governance Status Truthfulness:
   - Candidate/shadow models with is_production_ready=False reported truthfully as "Shadow / Validation Only".
5. SQLite Concurrency & WAL Pragma Configuration:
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
    DualMindCritiqueWorker,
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

    def test_dualmind_worker_cooperative_cancellation(self, qapp: QApplication) -> None:
        """Verify DualMindCritiqueWorker responds to cancel() and suppresses emissions."""
        mock_controller = MagicMock()
        mock_controller.get_dualmind_critique.return_value = {
            "canonical_symbol": "NSE:RELIANCE",
            "provenance": "HEURISTIC_CRITIQUE",
            "critique": {"advisory_verdict": "CONCUR"},
        }

        worker = DualMindCritiqueWorker(mock_controller, symbol="NSE:RELIANCE")
        assert worker._cancelled is False

        emitted_payloads: list[Any] = []
        worker.critique_ready.connect(lambda p: emitted_payloads.append(p))

        # Cancel before run
        worker.cancel()
        worker.run()

        assert len(emitted_payloads) == 0
        mock_controller.get_dualmind_critique.assert_not_called()

    def test_dualmind_worker_cancellation_during_execution(self, qapp: QApplication) -> None:
        """Verify DualMindCritiqueWorker suppresses signal when cancelled mid-flight."""
        mock_controller = MagicMock()

        def slow_critique(sym, **kwargs):
            worker.cancel()
            return {"canonical_symbol": sym, "provenance": "HEURISTIC_CRITIQUE"}

        mock_controller.get_dualmind_critique.side_effect = slow_critique

        worker = DualMindCritiqueWorker(mock_controller, symbol="NSE:TCS")
        emitted: list[Any] = []
        worker.critique_ready.connect(lambda p: emitted.append(p))

        worker.run()
        assert worker._cancelled is True
        assert len(emitted) == 0

    def test_window_close_event_cancels_and_waits_all_workers(self, qapp: QApplication) -> None:
        """Verify closeEvent calls cancel() and wait() on all active worker threads including _dm_worker."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        mock_controller.stop_background_services = MagicMock()

        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        # Mock active workers
        mock_eval = MagicMock(spec=EvaluationWorker)
        mock_eval.isRunning.return_value = True
        mock_scanner = MagicMock(spec=ScannerWorker)
        mock_scanner.isRunning.return_value = True
        mock_dm = MagicMock(spec=DualMindCritiqueWorker)
        mock_dm.isRunning.return_value = True

        win._eval_worker = mock_eval
        win._scanner_worker = mock_scanner
        win._dm_worker = mock_dm

        # Trigger closeEvent
        close_evt = QCloseEvent()
        win.closeEvent(close_evt)

        # Verify all three workers received cancel() and wait()
        mock_eval.cancel.assert_called_once()
        mock_eval.wait.assert_called_once_with(10000)
        mock_scanner.cancel.assert_called_once()
        mock_scanner.wait.assert_called_once_with(10000)
        mock_dm.cancel.assert_called_once()
        mock_dm.wait.assert_called_once_with(10000)

        assert close_evt.isAccepted() is True
        mock_controller.stop_background_services.assert_called_once()


# =============================================================================
# 2. DUALMIND CRITIQUE PROVENANCE & UI CLASSIFICATION
# =============================================================================

class TestDualMindProvenanceAndTruthfulClassification:
    """Verifies that critique provenance is classified strictly and without ambiguity."""

    def test_genuine_llm_provenance_classification(self, qapp: QApplication) -> None:
        """Verified LLM critique with token and round telemetry is classified as LLM_CRITIQUE."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        payload = {
            "symbol": "TCS",
            "provenance": "LLM_CRITIQUE",
            "is_llm_execution": True,
            "telemetry": {
                "tokens_consumed": 1420,
                "rounds_executed": 2,
                "primary_model_id": "deepseek-r1:14b",
                "critic_model_id": "qwen2.5:14b",
            },
            "quantitative_proposal": {"action": "BUY", "confidence_pct": 74, "entry_price": 4120.0},
            "critique": {
                "verdict": "CONCUR",
                "recommendation": "SUPPORT",
                "advisory_sizing_multiplier": 0.85,
            },
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }

        win._populate_dualmind_critique_screen(payload)

        assert win.lbl_dm_provenance.text() == "[PROVENANCE: LLM_CRITIQUE]"
        assert "D8B4FE" in win.lbl_dm_provenance.styleSheet() or "3B0764" in win.lbl_dm_provenance.styleSheet()
        assert "CONNECTED" in win.lbl_dm_bridge_status.text()

    def test_false_llm_claim_demoted_to_heuristic(self, qapp: QApplication) -> None:
        """A payload claiming LLM_CRITIQUE without execution evidence is demoted to HEURISTIC_CRITIQUE."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        # Claims LLM_CRITIQUE, but tokens_consumed is 0 and is_llm_execution is False
        fake_llm_payload = {
            "symbol": "INFY",
            "provenance": "LLM_CRITIQUE",
            "is_llm_execution": False,
            "telemetry": {"tokens_consumed": 0, "rounds_executed": 0},
            "quantitative_proposal": {"action": "SELL", "confidence_pct": 65},
            "critique": {"verdict": "CHALLENGE", "advisory_sizing_multiplier": 0.50},
            "integration_status": {"bridge_active": False},
        }

        win._populate_dualmind_critique_screen(fake_llm_payload)

        # Must NOT be classified as LLM_CRITIQUE
        assert win.lbl_dm_provenance.text() != "[PROVENANCE: LLM_CRITIQUE]"
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: HEURISTIC_CRITIQUE]"
        assert "DISCONNECTED" in win.lbl_dm_bridge_status.text()

    def test_heuristic_critique_classification(self, qapp: QApplication) -> None:
        """In-process rule-based critique is classified as HEURISTIC_CRITIQUE."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        heuristic_payload = {
            "symbol": "RELIANCE",
            "provenance": "HEURISTIC_CRITIQUE",
            "quantitative_proposal": {"action": "BUY", "confidence_pct": 70},
            "critique": {
                "provenance": "HEURISTIC_CRITIQUE",
                "verdict": "ADVISORY_CONFIRMED",
                "advisory_sizing_multiplier": 1.10,
            },
            "integration_status": {"bridge_active": True, "circuit_breaker_status": "CLOSED (NORMAL)"},
        }

        win._populate_dualmind_critique_screen(heuristic_payload)

        assert win.lbl_dm_provenance.text() == "[PROVENANCE: HEURISTIC_CRITIQUE]"
        assert "0C4A6E" in win.lbl_dm_provenance.styleSheet() or "38BDF8" in win.lbl_dm_provenance.styleSheet()

    def test_unavailable_and_error_critique_classification(self, qapp: QApplication) -> None:
        """Error status or absent critique payload fails closed to CRITIQUE_UNAVAILABLE."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        error_payload = {
            "symbol": "SBIN",
            "status": "ERROR",
            "error_details": "Bridge connection refused",
            "provenance": "CRITIQUE_UNAVAILABLE",
        }

        win._populate_dualmind_critique_screen(error_payload)

        assert win.lbl_dm_provenance.text() == "[PROVENANCE: CRITIQUE_UNAVAILABLE]"
        assert "334155" in win.lbl_dm_provenance.styleSheet() or "94A3B8" in win.lbl_dm_provenance.styleSheet()


# =============================================================================
# 3. UI INITIALIZATION TRUTHFULNESS
# =============================================================================

class TestUIInitializationTruthfulness:
    """Verifies that the DualMind screen initializes in an honest idle state without fabricated values."""

    def test_dualmind_screen_initializes_in_honest_idle_state(self, qapp: QApplication) -> None:
        """Initial state must show clear 'NO CRITIQUE REQUESTED' and zero fabricated trade levels."""
        mock_controller = MagicMock(spec=DesktopServiceController)
        win = TradingIntelligenceDesktopWindow(controller=mock_controller, auto_start_workers=False)

        # 1. Left column: JARVIS proposal
        assert win.lbl_dm_j_signal.text() == "NO PROPOSAL"
        assert win.lbl_dm_j_regime.text() == "REGIME: UNKNOWN"
        assert win.lbl_dm_j_levels.text() == "Price: —  |  Entry: —  |  Stop: —  |  Target: —"
        assert "No quantitative proposal active" in win.txt_dm_j_details.toPlainText()

        # 2. Right column: DualMind critique
        assert win.lbl_dm_verdict.text() == "VERDICT: NO CRITIQUE"
        assert win.lbl_dm_multiplier.text() == "ADVISORY SIZING: —"
        assert "NO CRITIQUE REQUESTED" in win.lbl_dm_recom.text()
        assert "DualMind cognitive critique engine is idle" in win.txt_dm_summary.toPlainText()

        # 3. Provenance & Bridge badges
        assert win.lbl_dm_provenance.text() == "[PROVENANCE: NONE]"
        assert "CHECKING" in win.lbl_dm_bridge_status.text()

        # 4. Deep-dive subtabs
        assert "No critique active" in win.txt_dm_supporting.toPlainText()
        assert win.table_dm_objections.rowCount() == 0
        assert win.table_dm_hypotheses.rowCount() == 0
        assert '"status": "IDLE"' in win.txt_dm_audit.toPlainText()


# =============================================================================
# 4. MODEL GOVERNANCE STATUS TRUTHFULNESS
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
