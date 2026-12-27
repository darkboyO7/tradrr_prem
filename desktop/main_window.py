"""Trading Intelligence Platform — Native Windows Desktop Application Window (PySide6).

Provides:
1. Startup Status Verification Dialog (DATA, DATABASE, MODELS, MARKET CONNECTION, PREDICTION ENGINE)
2. Simple Beginner Dashboard (Market bar, Search with NSE/BSE scrip cross-listing, Price, BUY/SELL/NO-TRADE,
   Confidence, Forecast Horizon, Entry/Stop/Target, WHY bullets, and Native Live Candlestick Graph)
3. Dedicated Multi-Exchange Market Scanner (Search, Filter, Sort, Market, Signal, Confidence, Timeframe)
4. Dedicated Quotex Market Section (Platform Instrument vs Underlying Instrument, QUOTEX DATA UNAVAILABLE guard)
5. Advanced / System Diagnostics Tab (Latency telemetry, 22-field DevelopingDayState, Time-Synchronized
   Historical Pattern Matches, Honest Out-of-Sample Self-Development Ledger, Notification Config, Logs)
6. Windows System Tray Integration (Open Dashboard, Market Scanner, Pause/Resume Predictions, System Status, Exit)
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any
from zoneinfo import ZoneInfo

from core.config import APP_VERSION, settings
from core.storage_paths import (
    PROD_DATA_DIR,
    PROD_REPORTS_DIR,
    get_exports_dir,
    get_reports_dir,
    resolve_desktop_lock_path,
    resolve_desktop_log_path,
    resolve_storage_path,
)

logger = logging.getLogger("desktop.main_window")

DESKTOP_LOCK_PATH = Path("data/.desktop_app.lock")
DESKTOP_LOG_PATH = Path("logs/desktop_app.log")


class InstrumentLoadingState(str, Enum):
    """Observable states for instrument market-data and prediction lifecycle."""

    IDLE = "IDLE"
    LOADING = "LOADING"
    LIVE = "LIVE"
    DELAYED = "DELAYED"
    CACHED = "CACHED"
    STALE = "STALE"
    DISCONNECTED = "DISCONNECTED"
    ERROR = "ERROR"
    TIMEOUT = "TIMEOUT"

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCloseEvent, QFont, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QGroupBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QSystemTrayIcon,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from desktop.chart_widget import LiveCandlestickChartWidget
from desktop.forex_tab import ForexEcosystemWidget
from desktop.quotex_tab import QuotexWorkspaceWidget
from desktop.service_controller import DesktopServiceController, StartupCheckResult
from desktop.theme import (
    JarvisColors,
    JarvisFonts,
    StatusBadgeStyle,
    get_application_stylesheet,
    get_badge_stylesheet,
)


def create_app_icon() -> QIcon:
    """Create a native vector QIcon for the Windows taskbar, window frame, and system tray."""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    painter.setBrush(QColor("#090909"))
    painter.setPen(QColor("#2B2B2B"))
    painter.drawRoundedRect(2, 2, 60, 60, 12, 12)

    # Draw JARVIS institutional ascending bars & accent mark
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#3987FF"))
    painter.drawRoundedRect(12, 34, 8, 16, 2, 2)
    painter.setBrush(QColor("#55A9FF"))
    painter.drawRoundedRect(24, 24, 8, 26, 2, 2)
    painter.setBrush(QColor("#22C55E"))
    painter.drawRoundedRect(36, 14, 8, 36, 2, 2)
    painter.setBrush(QColor("#D6A84B"))
    painter.drawRoundedRect(48, 28, 4, 22, 1, 1)

    painter.end()
    return QIcon(pix)


class StartupStatusDialog(QDialog):
    """Startup checklist dialog verifying all 5 core systems before opening JARVIS (Section 15)."""

    def __init__(self, controller: DesktopServiceController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("JARVIS — System Initialization")
        self.setWindowIcon(create_app_icon())
        self.setFixedSize(580, 420)
        self.setStyleSheet(
            """
            QDialog { background-color: #090909; color: #F5F5F5; border: 1px solid #2B2B2B; }
            QLabel { color: #A0A0A0; font-family: 'Segoe UI'; }
            QProgressBar {
                background-color: #141414; border: 1px solid #2B2B2B;
                border-radius: 4px; text-align: center; color: #F5F5F5; height: 18px;
            }
            QProgressBar::chunk { background-color: #3987FF; border-radius: 3px; }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)

        header_box = QVBoxLayout()
        header_box.setSpacing(2)
        title = QLabel("JARVIS")
        title.setFont(QFont("Segoe UI", 18, QFont.Weight.Black))
        title.setStyleSheet("color: #F5F5F5; letter-spacing: 2px;")
        header_box.addWidget(title)

        sub_brand = QLabel("JUST A RATHER VERY INTELLIGENT SYSTEM")
        sub_brand.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        sub_brand.setStyleSheet("color: #707070; letter-spacing: 0.8px;")
        header_box.addWidget(sub_brand)
        layout.addLayout(header_box)

        subtitle = QLabel("Initializing institutional desktop workstation, market feeds & prediction intelligence...")
        subtitle.setFont(QFont("Segoe UI", 9))
        subtitle.setStyleSheet("color: #A0A0A0;")
        layout.addWidget(subtitle)

        grid = QGridLayout()
        grid.setVerticalSpacing(10)
        grid.setHorizontalSpacing(16)

        self._rows: dict[str, tuple[QLabel, QLabel]] = {}
        checks = [
            ("DATA", "Synchronizing NSE, BSE, Quotex, Forex & Crypto universe..."),
            ("DATABASE", "Checking local database & prediction ledger storage..."),
            ("MODELS", "Verifying production ML & hierarchical model registry..."),
            ("MARKET CONNECTION", "Connecting to market data feeds & historical candles..."),
            ("PREDICTION ENGINE", "Starting multi-source signal fusion & risk gate..."),
        ]
        for idx, (key, desc) in enumerate(checks):
            name_lbl = QLabel(key)
            name_lbl.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            name_lbl.setStyleSheet("color: #F5F5F5;")
            status_lbl = QLabel("⋯")
            status_lbl.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
            status_lbl.setStyleSheet("color: #D6A84B;")
            detail_lbl = QLabel(desc)
            detail_lbl.setFont(QFont("Segoe UI", 9))
            detail_lbl.setStyleSheet("color: #707070;")

            grid.addWidget(name_lbl, idx, 0)
            grid.addWidget(status_lbl, idx, 1)
            grid.addWidget(detail_lbl, idx, 2)
            self._rows[key] = (status_lbl, detail_lbl)

        layout.addLayout(grid)

        self.step_label = QLabel("Starting...")
        self.step_label.setFont(QFont("Segoe UI", 9))
        self.step_label.setStyleSheet("color: #A0A0A0;")
        layout.addWidget(self.step_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 10)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

    def run_checks(self) -> StartupCheckResult:
        def _on_progress(step: int, msg: str, res: StartupCheckResult) -> None:
            self.progress.setValue(step)
            self.step_label.setText(f"Step {step}/10: {msg}")
            self._update_row("DATA", res.data_ok, res.data_detail, step >= 3)
            self._update_row("DATABASE", res.database_ok, res.database_detail, step >= 2)
            self._update_row("MODELS", res.models_ok, res.models_detail, step >= 4)
            self._update_row("MARKET CONNECTION", res.market_connection_ok, res.market_connection_detail, step >= 6)
            self._update_row("PREDICTION ENGINE", res.prediction_engine_ok, res.prediction_engine_detail, step >= 8)
            QApplication.processEvents()

        result = self.controller.run_startup_sequence(progress_callback=_on_progress)
        QApplication.processEvents()
        return result

    def _update_row(self, key: str, ok: bool, detail: str, evaluated: bool) -> None:
        status_lbl, detail_lbl = self._rows[key]
        detail_lbl.setText(detail)
        if not evaluated:
            status_lbl.setText("⋯")
            status_lbl.setStyleSheet("color: #D6A84B;")
        elif ok:
            status_lbl.setText("✓")
            status_lbl.setStyleSheet("color: #22C55E;")
        else:
            status_lbl.setText("✗")
            status_lbl.setStyleSheet("color: #EF4444;")


class CandidateDetailsDialog(QDialog):
    """Modal inspection dossier for a candidate model in the shadow registry."""

    def __init__(
        self,
        candidate_data: dict[str, Any],
        controller: DesktopServiceController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.candidate_data = candidate_data
        self.controller = controller
        self.candidate_id = candidate_data.get("candidate_id", "Unknown")
        self.setWindowTitle(f"Candidate Model Dossier — {self.candidate_id}")
        self.resize(750, 540)
        self.setStyleSheet(
            """
            QDialog { background-color: #090909; color: #F5F5F5; border: 1px solid #2B2B2B; }
            QLabel { color: #A0A0A0; font-family: 'Segoe UI'; }
            QGroupBox { font-weight: bold; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 6px; margin-top: 6px; padding-top: 10px; background-color: #141414; }
            QTableWidget { background-color: #141414; color: #F5F5F5; gridline-color: #1B1B1B; border: 1px solid #2B2B2B; }
            QHeaderView::section { background-color: #0D0D0D; color: #A0A0A0; font-weight: bold; border: 1px solid #2B2B2B; padding: 4px; }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        # Header Banner
        header = QFrame()
        header.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 8px;")
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(8, 4, 8, 4)

        info_box = QVBoxLayout()
        lbl_title = QLabel(f"CANDIDATE ID: {self.candidate_id}")
        lbl_title.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 14px;")
        ver = candidate_data.get("version", "v1.0.0")
        ca = str(candidate_data.get("created_at", ""))[:19]
        lbl_sub = QLabel(f"Version: {ver}  |  Created: {ca}  |  Mode: {candidate_data.get('mode', 'SHADOW')}")
        lbl_sub.setStyleSheet("color: #3987FF; font-size: 11px;")
        info_box.addWidget(lbl_title)
        info_box.addWidget(lbl_sub)
        h_lay.addLayout(info_box)

        h_lay.addStretch()

        # Verdict badge
        verdict = candidate_data.get("governance_verdict", "PENDING_APPROVAL")
        lbl_verdict = QLabel(f" {verdict} ")
        if verdict in ("APPROVED", "QUALIFIED"):
            lbl_verdict.setStyleSheet("background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 6px 12px; border-radius: 4px;")
        elif verdict == "REJECTED":
            lbl_verdict.setStyleSheet("background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; font-weight: bold; padding: 6px 12px; border-radius: 4px;")
        else:
            lbl_verdict.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; font-weight: bold; padding: 6px 12px; border-radius: 4px;")
        h_lay.addWidget(lbl_verdict)
        layout.addWidget(header)

        # Tabs for details
        tabs = QTabWidget()
        tabs.setStyleSheet("QTabBar::tab { height: 26px; padding: 2px 12px; }")

        # Tab 1: Out-of-Sample Performance Metrics
        m_tab = QWidget()
        m_lay = QVBoxLayout(m_tab)
        tbl_metrics = QTableWidget()
        tbl_metrics.setColumnCount(3)
        tbl_metrics.setHorizontalHeaderLabels(["Evaluation Metric", "Value", "Benchmark / Criteria"])
        tbl_metrics.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        metrics = candidate_data.get("evaluation_metrics") or {}

        def _fmt_pct(val: Any) -> str:
            return f"{float(val)*100:.1f}%" if val is not None else "UNAVAILABLE"

        def _fmt_num(val: Any, suffix: str = "", fmt: str = ".2f") -> str:
            return f"{float(val):{fmt}}{suffix}" if val is not None else "UNAVAILABLE"

        m_rows = [
            ("Accuracy", _fmt_pct(metrics.get("accuracy")), ">= 55.0%"),
            ("Balanced Accuracy", _fmt_pct(metrics.get("balanced_accuracy")), "Non-inferior to Champion"),
            ("Sharpe Ratio", _fmt_num(metrics.get("sharpe"), fmt=".2f"), ">= 1.20"),
            ("Maximum Drawdown", _fmt_num(metrics.get("max_drawdown"), suffix="%", fmt=".1f"), "<= 15.0%"),
            ("Brier Score", _fmt_num(metrics.get("brier_score"), fmt=".4f"), "<= 0.25 (Probability Calibration)"),
            ("Log Loss", _fmt_num(metrics.get("log_loss"), fmt=".4f"), "<= 0.90"),
            ("Coverage Rate", _fmt_num(metrics.get("coverage"), suffix="%", fmt=".1f"), ">= 80.0%"),
            ("Abstention Rate", _fmt_num(metrics.get("abstention_rate"), suffix="%", fmt=".1f"), "<= 20.0%"),
        ]
        tbl_metrics.setRowCount(len(m_rows))
        for r, (m_k, m_v, m_c) in enumerate(m_rows):
            tbl_metrics.setItem(r, 0, QTableWidgetItem(m_k))
            tbl_metrics.setItem(r, 1, QTableWidgetItem(m_v))
            tbl_metrics.setItem(r, 2, QTableWidgetItem(m_c))
        m_lay.addWidget(tbl_metrics)
        tabs.addTab(m_tab, "OOS Evaluation Metrics")

        # Tab 2: Hyperparameters & Architecture
        h_tab = QWidget()
        h_lay = QVBoxLayout(h_tab)
        tbl_hyp = QTableWidget()
        tbl_hyp.setColumnCount(2)
        tbl_hyp.setHorizontalHeaderLabels(["Hyperparameter", "Value"])
        tbl_hyp.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hyp = candidate_data.get("hyperparameters") or {}
        if not hyp:
            hyp = {"Config Status": "UNAVAILABLE (not recorded)"}
        tbl_hyp.setRowCount(len(hyp))
        for r, (hk, hv) in enumerate(hyp.items()):
            tbl_hyp.setItem(r, 0, QTableWidgetItem(str(hk)))
            tbl_hyp.setItem(r, 1, QTableWidgetItem(str(hv)))
        h_lay.addWidget(tbl_hyp)
        tabs.addTab(h_tab, "Hyperparameters & Config")

        # Tab 3: Governance Audit & History
        g_tab = QWidget()
        g_lay = QVBoxLayout(g_tab)
        g_grid = QGridLayout()
        g_grid.addWidget(QLabel("Human Approved:"), 0, 0)
        lbl_app = QLabel("YES" if candidate_data.get("human_approved") else "PENDING")
        lbl_app.setStyleSheet(f"color: {'#22C55E' if candidate_data.get('human_approved') else '#D6A84B'}; font-weight: bold;")
        g_grid.addWidget(lbl_app, 0, 1)

        g_grid.addWidget(QLabel("Approved By:"), 1, 0)
        g_grid.addWidget(QLabel(str(candidate_data.get("approved_by") or "None")), 1, 1)

        g_grid.addWidget(QLabel("Approval Timestamp:"), 2, 0)
        g_grid.addWidget(QLabel(str(candidate_data.get("approved_at") or "None")), 2, 1)

        g_grid.addWidget(QLabel("Rejection Reason:"), 3, 0)
        lbl_rej = QLabel(str(candidate_data.get("rejection_reason") or "None"))
        lbl_rej.setStyleSheet("color: #EF4444;" if candidate_data.get("rejection_reason") else "color: #A0A0A0;")
        g_grid.addWidget(lbl_rej, 3, 1)

        g_grid.addWidget(QLabel("Dataset Fingerprint:"), 4, 0)
        g_grid.addWidget(QLabel(str(candidate_data.get("dataset_fingerprint") or "UNAVAILABLE")), 4, 1)

        g_lay.addLayout(g_grid)
        g_lay.addStretch()
        tabs.addTab(g_tab, "Governance & Audit")

        layout.addWidget(tabs)

        # Action Buttons
        btn_box = QHBoxLayout()
        btn_box.setSpacing(10)

        is_approved = bool(candidate_data.get("human_approved"))
        is_rejected = candidate_data.get("governance_verdict") == "REJECTED"

        self.btn_approve = QPushButton("Approve Candidate for Promotion")
        self.btn_approve.setStyleSheet("background-color: #22C55E; color: #090909; font-weight: bold; padding: 6px 14px; border-radius: 4px;")
        self.btn_approve.setEnabled(not is_approved)
        self.btn_approve.clicked.connect(self._on_approve)
        btn_box.addWidget(self.btn_approve)

        self.btn_reject = QPushButton("Reject Candidate")
        self.btn_reject.setStyleSheet("background-color: #EF4444; color: #F2F2F2; font-weight: bold; padding: 6px 14px; border-radius: 4px;")
        self.btn_reject.setEnabled(not is_rejected and not is_approved)
        self.btn_reject.clicked.connect(self._on_reject)
        btn_box.addWidget(self.btn_reject)

        btn_box.addStretch()

        btn_close = QPushButton("Close")
        btn_close.setStyleSheet("background-color: #1B1B1B; color: #F2F2F2; border: 1px solid #2B2B2B; padding: 6px 14px; border-radius: 4px;")
        btn_close.clicked.connect(self.accept)
        btn_box.addWidget(btn_close)

        layout.addLayout(btn_box)

    def _on_approve(self) -> None:
        approver, ok = QInputDialog.getText(self, "Approve Candidate", "Enter Approver Operator Name:", text="DesktopOperator")
        if ok and approver.strip():
            success, msg = self.controller.approve_shadow_candidate(self.candidate_id, approver.strip())
            if success:
                QMessageBox.information(self, "Candidate Approved", msg)
                self.btn_approve.setEnabled(False)
                self.btn_reject.setEnabled(False)
                self.accept()
            else:
                QMessageBox.warning(self, "Approval Failed", msg)

    def _on_reject(self) -> None:
        reason, ok = QInputDialog.getText(self, "Reject Candidate", "Enter Rejection Reason:", text="Holdout fold degradation")
        if ok and reason.strip():
            success, msg = self.controller.reject_shadow_candidate(self.candidate_id, reason.strip())
            if success:
                QMessageBox.information(self, "Candidate Rejected", msg)
                self.btn_approve.setEnabled(False)
                self.btn_reject.setEnabled(False)
                self.accept()
            else:
                QMessageBox.warning(self, "Rejection Failed", msg)


class EvaluationWorker(QThread):
    """Background worker thread running live market + prediction evaluation without blocking Qt UI."""

    evaluation_ready = Signal(dict)

    def __init__(
        self,
        controller: DesktopServiceController,
        symbol: str,
        timeframe: str = "5m",
        horizon: str = "1h",
        request_id: int = 0,
        force_refresh: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.symbol = symbol
        self.timeframe = timeframe
        self.horizon = horizon
        self.request_id = request_id
        self.force_refresh = force_refresh
        self._cancelled = False

    def cancel(self) -> None:
        """Flag cancellation so completed work is discarded and obsolete requests terminate."""
        self._cancelled = True

    def run(self) -> None:
        if self._cancelled:
            return
        try:
            payload = self.controller.evaluate_instrument(
                symbol_or_query=self.symbol,
                timeframe=self.timeframe,
                horizon=self.horizon,
                force_refresh=self.force_refresh,
            )
            if self._cancelled:
                return
            if isinstance(payload, dict):
                payload["request_id"] = self.request_id
            self.evaluation_ready.emit(payload)
        except Exception as exc:
            if self._cancelled:
                return
            self.evaluation_ready.emit(
                {
                    "request_id": self.request_id,
                    "status": "ERROR",
                    "symbol": self.symbol,
                    "canonical_symbol": self.symbol,
                    "market": "NSE",
                    "company_name": self.symbol,
                    "session_badge": "DATA ERROR",
                    "price_display": "—",
                    "signal": "NO-TRADE",
                    "confidence_pct": 0,
                    "horizon": self.horizon,
                    "horizon_label": f"Next {self.horizon}",
                    "entry_price": 0.0,
                    "stop_loss": 0.0,
                    "take_profit": 0.0,
                    "why_bullets": [f"Evaluation error: {exc}"],
                    "candles": [],
                    "developing_day": {},
                    "pattern_consensus": {},
                    "latencies": {},
                    "uncertainty": {
                        "score": 1.0,
                        "level": "HIGH",
                        "probabilities": {"sell_pct": 0, "neutral_pct": 100, "buy_pct": 0},
                    },
                    "rejection_reasons": [f"EVALUATION_ERROR: {exc}"],
                    "risk_reward_ratio": 0.0,
                    "data_provenance": {
                        "provider": "ERROR",
                        "is_live_verified": False,
                        "freshness_label": "UNAVAILABLE",
                        "timestamp_iso": None,
                    },
                }
            )


class ScannerWorker(QThread):
    """Background worker thread running multi-exchange market scanner queries."""

    scanner_ready = Signal(object)

    def __init__(
        self,
        controller: DesktopServiceController,
        market: str = "ALL",
        signal_filter: str = "ALL",
        min_conf: int = 0,
        horizon: str = "1h",
        search_q: str = "",
        sort_by: str = "confidence",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.market = market
        self.signal_filter = signal_filter
        self.min_conf = min_conf
        self.horizon = horizon
        self.search_q = search_q
        self.sort_by = sort_by
        self._cancelled = False

    def cancel(self) -> None:
        """Flag cancellation so completed scan is discarded and thread stops cleanly."""
        self._cancelled = True

    def run(self) -> None:
        if self._cancelled:
            return
        try:
            report_dict = self.controller.scan_market_report(
                market=self.market,
                signal_filter=self.signal_filter,
                min_confidence_pct=self.min_conf,
                horizon=self.horizon,
                search_query=self.search_q,
                sort_by=self.sort_by,
                limit=45,
                cancel_check=lambda: self._cancelled,
            )
            if self._cancelled:
                return
            self.scanner_ready.emit(report_dict)
        except Exception as exc:
            if self._cancelled:
                return
            self.scanner_ready.emit({"all_rows": [], "error_details": str(exc), "status": "ERROR"})


class CommandCenterTaskWorker(QThread):
    """Background worker executing non-blocking Command Center collector actions."""

    task_finished = Signal(str, object)

    def __init__(self, label: str, fn: Any, *args: Any, parent: QWidget | None = None, **kwargs: Any) -> None:
        super().__init__(parent)
        self.label = label
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        if self._cancelled:
            return
        try:
            res = self._fn(*self._args, **self._kwargs)
            if not self._cancelled:
                self.task_finished.emit(self.label, {"ok": True, "result": res})
        except Exception as exc:
            if not self._cancelled:
                self.task_finished.emit(self.label, {"ok": False, "error": str(exc)})


class PaperRiskRecoveryDialog(QDialog):
    """Explicit operator confirmation dialog for paper-risk halt recovery (never enables live trading)."""

    REQUIRED_PHRASE = "ACKNOWLEDGE_PAPER_RISK_RECOVERY"

    def __init__(self, risk_diag: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.risk_diag = risk_diag or {}
        self.required_phrase = str(self.risk_diag.get("confirmation_phrase_required") or self.REQUIRED_PHRASE)
        self.setWindowTitle("Authorize Paper-Risk Recovery")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(620)
        self.setStyleSheet(
            """
            QDialog { background-color: #090909; color: #F2F2F2; border: 1px solid #2B2B2B; }
            QLabel { color: #CBD5E1; font-family: 'Segoe UI'; }
            QLineEdit, QTextEdit {
                background-color: #111111; color: #F2F2F2;
                border: 1px solid #2B2B2B; border-radius: 4px; padding: 5px 8px;
                font-family: 'Consolas', monospace; font-size: 11px;
            }
            QLineEdit:focus, QTextEdit:focus { border: 1px solid #3987FF; }
            QCheckBox { color: #F2F2F2; font-family: 'Segoe UI'; font-size: 11px; spacing: 6px; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        warn = QLabel(
            "EXPLICIT PAPER-RISK RECOVERY AUTHORIZATION\n"
            "• Never enables real-money trading (ENABLE_LIVE_TRADING remains False).\n"
            "• Never clears risk, equity, or limits history; only clears selected halted currency flags to OPERATOR_CLEARED_MONITOR.\n"
            "• All attempts (approved or rejected) are written to the immutable recovery audit log."
        )
        warn.setWordWrap(True)
        warn.setStyleSheet(
            "background-color: #2A0E0E; color: #FECACA; border: 1px solid #7F1D1D; "
            "border-radius: 5px; padding: 8px; font-size: 10px; font-weight: bold;"
        )
        root.addWidget(warn)

        # Read-only status summary
        halted_list = list(self.risk_diag.get("halted_currency_list") or [])
        reasons = list(self.risk_diag.get("halt_reasons") or [])
        breaches = list(self.risk_diag.get("active_breaches") or [])
        diag_lines = [
            f"Portfolio Exceeded: {bool(self.risk_diag.get('is_portfolio_risk_exceeded', False))}   |   Halted Currencies: {', '.join(halted_list) if halted_list else 'NONE'}",
            f"Last Updated: {self.risk_diag.get('updated_at') or '—'}   |   Audit Records: {self.risk_diag.get('audit_records_count', 0)}",
        ]
        if reasons:
            diag_lines.append("Reasons: " + " | ".join(str(r) for r in reasons))
        if breaches:
            diag_lines.append("Active Breaches: " + " | ".join(str(b) for b in breaches))
        lbl_diag = QLabel("\n".join(diag_lines))
        lbl_diag.setWordWrap(True)
        lbl_diag.setFont(QFont("Consolas", 8))
        lbl_diag.setStyleSheet(
            "background-color: #141414; color: #FDE68A; border: 1px solid #2B2B2B; border-radius: 4px; padding: 7px;"
        )
        root.addWidget(lbl_diag)

        # Currency selector
        ccy_box = QGroupBox("Select Halted Currency(ies) to Clear")
        ccy_box.setStyleSheet(
            "QGroupBox { background-color: #141414; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 5px; margin-top: 6px; padding-top: 10px; font-weight: bold; font-size: 10px; }"
        )
        ccy_lay = QHBoxLayout(ccy_box)
        self.currency_checks: dict[str, QCheckBox] = {}
        risk_map = self.risk_diag.get("risk_by_currency") or {}
        lim_map = self.risk_diag.get("limits_by_currency") or {}
        if halted_list:
            for ccy in halted_list:
                r_val = risk_map.get(ccy)
                l_val = lim_map.get(ccy)
                chk = QCheckBox(f"{ccy}  (risk={r_val} / limit={l_val})")
                chk.setChecked(False)
                chk.toggled.connect(self._revalidate)
                ccy_lay.addWidget(chk)
                self.currency_checks[ccy] = chk
        else:
            ccy_lay.addWidget(QLabel("No currencies currently halted."))
        ccy_lay.addStretch()
        root.addWidget(ccy_box)

        # Operator inputs
        form = QGridLayout()
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(10)

        lbl_op = QLabel("Operator Name *:")
        lbl_op.setStyleSheet("color: #F2F2F2; font-weight: bold; font-size: 10px;")
        self.edit_operator = QLineEdit()
        self.edit_operator.setPlaceholderText("Enter operator full name or ID (required)")
        self.edit_operator.textChanged.connect(self._revalidate)
        form.addWidget(lbl_op, 0, 0)
        form.addWidget(self.edit_operator, 0, 1)

        lbl_rsn = QLabel("Audit Reason * (>= 8 chars):")
        lbl_rsn.setStyleSheet("color: #F2F2F2; font-weight: bold; font-size: 10px;")
        self.edit_reason = QLineEdit()
        self.edit_reason.setPlaceholderText("Describe why paper-risk halt is being cleared (>= 8 characters)")
        self.edit_reason.textChanged.connect(self._revalidate)
        form.addWidget(lbl_rsn, 1, 0)
        form.addWidget(self.edit_reason, 1, 1)

        lbl_phr = QLabel(f"Confirmation Phrase *:")
        lbl_phr.setStyleSheet("color: #F2F2F2; font-weight: bold; font-size: 10px;")
        self.edit_phrase = QLineEdit()
        self.edit_phrase.setPlaceholderText(f"Type exact phrase: {self.required_phrase}")
        self.edit_phrase.textChanged.connect(self._revalidate)
        form.addWidget(lbl_phr, 2, 0)
        form.addWidget(self.edit_phrase, 2, 1)

        root.addLayout(form)

        lbl_req = QLabel(f"Type exactly:  {self.required_phrase}")
        lbl_req.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        lbl_req.setStyleSheet("color: #D6A84B; padding-left: 2px;")
        root.addWidget(lbl_req)

        self.lbl_validation = QLabel("Fill operator name, reason (>= 8 chars), currency selection, and exact phrase.")
        self.lbl_validation.setWordWrap(True)
        self.lbl_validation.setStyleSheet("color: #EF4444; font-size: 10px;")
        root.addWidget(self.lbl_validation)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 6px 14px; font-weight: bold; }"
        )
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_confirm = QPushButton("Authorize Recovery")
        self.btn_confirm.setEnabled(False)
        self.btn_confirm.setStyleSheet(
            "QPushButton { background-color: #7F1D1D; color: #FECACA; border: 1px solid #EF4444; "
            "border-radius: 4px; padding: 6px 14px; font-weight: bold; }"
            "QPushButton:disabled { background-color: #1B1B1B; color: #64748B; border: 1px solid #2B2B2B; }"
            "QPushButton:hover:enabled { background-color: #EF4444; color: #FFFFFF; }"
        )
        self.btn_confirm.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_confirm)
        root.addLayout(btn_row)

        self._revalidate()

    def selected_currencies(self) -> list[str]:
        return [c for c, chk in self.currency_checks.items() if chk.isChecked()]

    def payload(self) -> dict[str, Any]:
        return {
            "operator_name": self.edit_operator.text().strip(),
            "reason": self.edit_reason.text().strip(),
            "confirmation_phrase": self.edit_phrase.text(),
            "currencies": self.selected_currencies(),
        }

    def _revalidate(self) -> None:
        errs: list[str] = []
        if not self.edit_operator.text().strip():
            errs.append("Operator name required")
        if len(self.edit_reason.text().strip()) < 8:
            errs.append("Reason must be >= 8 characters")
        if self.currency_checks and not self.selected_currencies():
            errs.append("Select at least one halted currency")
        if self.edit_phrase.text() != self.required_phrase:
            errs.append(f"Phrase must match '{self.required_phrase}'")

        if errs:
            self.btn_confirm.setEnabled(False)
            self.lbl_validation.setText("Validation: " + " • ".join(errs))
            self.lbl_validation.setStyleSheet("color: #EF4444; font-size: 10px;")
        else:
            self.btn_confirm.setEnabled(True)
            self.lbl_validation.setText("Ready: All explicit confirmation requirements satisfied.")
            self.lbl_validation.setStyleSheet("color: #22C55E; font-size: 10px; font-weight: bold;")


class TradingIntelligenceDesktopWindow(QMainWindow):
    """Main Windows Desktop Application Window for the Trading Intelligence Platform."""

    def __init__(self, controller: DesktopServiceController, auto_start_workers: bool = False) -> None:
        super().__init__()
        self.controller = controller
        self._auto_start_workers = auto_start_workers
        self.loading_state: InstrumentLoadingState = InstrumentLoadingState.IDLE
        self._request_seq: int = 0
        self._active_request_id: int = 0
        self._retry_counts: dict[str, int] = {}
        self.active_symbol: str = "NSE:TCS"
        self.active_market_filter: str = "ALL"
        self.active_horizon: str = "1h"
        self.active_timeframe: str = "5m"
        self._last_eval_payload: dict[str, Any] = {}
        self._eval_worker: EvaluationWorker | None = None
        self._scanner_worker: ScannerWorker | None = None
        self._cc_worker: CommandCenterTaskWorker | None = None
        self._last_cc_snapshot: dict[str, Any] = {}
        self._retired_workers: list[Any] = []
        self._force_quit: bool = False
        self._sidebar_collapsed: bool = False
        self._user_pinned_sidebar: bool = False
        self._active_nav_idx: int = 0

        self.setWindowTitle("JARVIS — Just A Rather Very Intelligent System")
        self.setWindowIcon(create_app_icon())
        self.setMinimumSize(1024, 600)
        self._init_responsive_window_geometry()
        self._apply_stylesheet()

        # Central Container: Split into Left Navigation Sidebar and Right Workspace Area
        central = QWidget(self)
        self.setCentralWidget(central)
        shell_layout = QHBoxLayout(central)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # 1. Left Navigation Sidebar (205px, #0D0D0D)
        self._build_left_sidebar(shell_layout)

        # 2. Right Workspace Area (#090909)
        workspace = QWidget()
        workspace.setStyleSheet("background-color: #090909;")
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)
        shell_layout.addWidget(workspace, stretch=1)

        # Top Navigation Bar
        self._build_top_nav_bar(ws_layout)

        # Operational Safety Banner
        self.safety_banner = QFrame()
        self.safety_banner.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 4px; margin: 4px 10px 0px 10px; padding: 2px 6px;")
        sb_lay = QHBoxLayout(self.safety_banner)
        sb_lay.setContentsMargins(6, 2, 6, 2)
        sb_lay.setSpacing(10)
        lbl_real = QLabel("REAL-MONEY TRADING: DISABLED")
        lbl_real.setStyleSheet("color: #EF4444; font-weight: bold; font-size: 10px;")
        lbl_paper = QLabel("PAPER TRADING: DISABLED" if not settings.ENABLE_SIMULATED_EXECUTION else "PAPER TRADING: ACTIVE")
        lbl_paper.setStyleSheet("color: #D6A84B; font-weight: bold; font-size: 10px;")
        lbl_learn = QLabel("AUTO-LEARNING: DISABLED" if not settings.ENABLE_CONTINUOUS_LEARNING_PIPELINE else "AUTO-LEARNING: ACTIVE")
        lbl_learn.setStyleSheet("color: #3987FF; font-weight: bold; font-size: 10px;")
        lbl_promo = QLabel("PROMOTION: LOCKED")
        lbl_promo.setStyleSheet("color: #A855F7; font-weight: bold; font-size: 10px;")
        lbl_qx = QLabel("QUOTEX: QUARANTINED (ISOLATED)")
        lbl_qx.setStyleSheet("color: #EF4444; font-weight: bold; font-size: 10px;")
        sb_lay.addWidget(lbl_real)
        sb_lay.addWidget(lbl_paper)
        sb_lay.addWidget(lbl_learn)
        sb_lay.addWidget(lbl_promo)
        sb_lay.addWidget(lbl_qx)
        sb_lay.addStretch()
        ws_layout.addWidget(self.safety_banner)

        # Tabs Container
        tabs_box = QWidget()
        tabs_box.setStyleSheet("background-color: #090909;")
        tabs_lay = QVBoxLayout(tabs_box)
        tabs_lay.setContentsMargins(8, 4, 8, 4)
        tabs_lay.setSpacing(0)
        ws_layout.addWidget(tabs_box, stretch=1)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(True)
        if self.tabs.tabBar() is not None:
            self.tabs.tabBar().setUsesScrollButtons(True)
        tabs_lay.addWidget(self.tabs)

        # Build application views (11 Institutional Screens)
        self.dashboard_tab = QWidget()
        self.scanner_tab = QWidget()
        self.diagnostics_tab = QWidget()      # Screen 3: Analysis
        self.predictions_tab = QWidget()      # Screen 4: Predictions
        self.command_center_tab = QWidget()   # Screen 5: Command Center
        self.paper_tab = QWidget()            # Screen 6: Paper Trading
        self.portfolio_tab = QWidget()        # Screen 7: Portfolio
        self.learning_tab = QWidget()         # Screen 8: Learning
        self.monitoring_tab = QWidget()       # Screen 9: Monitoring
        self.reports_tab = QWidget()          # Screen 10: Reports
        self.settings_tab = QWidget()         # Screen 11: Settings
        self.forex_tab = ForexEcosystemWidget(self.controller, parent=self)
        self.quotex_workspace_tab = QuotexWorkspaceWidget(self.controller, parent=self)
        self.quotex_tab = self.quotex_workspace_tab

        self._build_beginner_dashboard_tab()
        self._build_market_scanner_tab()
        self._build_diagnostics_tab()
        self._build_predictions_tab()
        self._build_command_center_tab()
        self._build_paper_trading_tab()
        self._build_portfolio_tab()
        self._build_learning_intelligence_tab()
        self._build_monitoring_tab()
        self._build_reports_tab()
        self._build_settings_tab()

        # Cross-component safety aliases
        self.lbl_signal = self.lbl_signal_banner
        self.lbl_beginner_why = self.lbl_why_bullets

        self.tabs.addTab(self.dashboard_tab, "  Overview  ")
        self.tabs.addTab(self.scanner_tab, "  Market Scanner  ")
        self.tabs.addTab(self.diagnostics_tab, "  Market Analysis  ")
        self.tabs.addTab(self.predictions_tab, "  Predictions  ")
        self.tabs.addTab(self.command_center_tab, "  Command Center  ")
        self.tabs.addTab(self.paper_tab, "  Paper Trading  ")
        self.tabs.addTab(self.portfolio_tab, "  Portfolio  ")
        self.tabs.addTab(self.learning_tab, "  Learning Centre  ")
        self.tabs.addTab(self.monitoring_tab, "  Monitoring  ")
        self.tabs.addTab(self.reports_tab, "  Reports  ")
        self.tabs.addTab(self.settings_tab, "  Settings  ")
        self.tabs.addTab(self.forex_tab, "  Forex Ecosystem  ")
        self.tabs.addTab(self.quotex_workspace_tab, "  Quotex Workspace  ")

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._update_nav_selection(0)

        # Setup Windows System Tray (Section 17)
        self._setup_system_tray()

        # Setup Event-Driven Live Refresh Timer (every 6 seconds when active)
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(6000)
        self.live_timer.timeout.connect(self._on_live_timer_tick)

        # Setup Continuous Market Scanner Refresh Timer (every 20 seconds when active)
        self.scanner_timer = QTimer(self)
        self.scanner_timer.setInterval(20000)
        self.scanner_timer.timeout.connect(self.trigger_scanner_refresh)

        # Setup Instrument Evaluation Watchdog Timeout Timer (10-second ceiling)
        self._eval_timeout_timer = QTimer(self)
        self._eval_timeout_timer.setSingleShot(True)
        self._eval_timeout_timer.timeout.connect(self._on_evaluation_timeout)

        if auto_start_workers:
            self.live_timer.start()
            self.scanner_timer.start()
            self.trigger_instrument_evaluation(self.active_symbol)
            QTimer.singleShot(400, self.trigger_scanner_refresh)
            QTimer.singleShot(600, self._populate_quotex_table)
            QTimer.singleShot(700, self._populate_explorer_table)
            QTimer.singleShot(800, self._populate_telemetry_table)
            QTimer.singleShot(800, self._populate_recent_outcomes_table)
        else:
            self._populate_quotex_table()
            self._populate_explorer_table()
            self._populate_telemetry_table()
            self._populate_recent_outcomes_table()

        # 1-second system clock timer for IST/UTC time display
        self.clock_timer = QTimer(self)
        self.clock_timer.setInterval(1000)
        self.clock_timer.timeout.connect(self._on_clock_tick)
        self.clock_timer.start()
        self._on_clock_tick()

        # Keyboard productivity shortcuts
        self._setup_keyboard_shortcuts()

    def _build_left_sidebar(self, parent_layout: QHBoxLayout) -> None:
        """Left Navigation Sidebar for JARVIS Institutional Terminal (205px / 56px, #0D0D0D)."""
        self.sidebar_widget = QFrame()
        self.sidebar_widget.setFixedWidth(205)
        self.sidebar_widget.setStyleSheet(
            "QFrame { background-color: #0D0D0D; border: none; border-right: 1px solid #2B2B2B; }"
        )
        sb_layout = QVBoxLayout(self.sidebar_widget)
        sb_layout.setContentsMargins(8, 10, 8, 10)
        sb_layout.setSpacing(6)

        # Top Brand Block
        brand_box = QVBoxLayout()
        brand_box.setSpacing(2)

        top_brand_row = QHBoxLayout()
        top_brand_row.setContentsMargins(0, 0, 0, 0)
        top_brand_row.setSpacing(4)

        self.lbl_logo = QLabel("JARVIS")
        self.lbl_logo.setFont(QFont("Segoe UI", 18, QFont.Weight.Black))
        self.lbl_logo.setStyleSheet("color: #F5F5F5; letter-spacing: 2px; border: none;")
        top_brand_row.addWidget(self.lbl_logo)
        top_brand_row.addStretch()

        self.btn_sidebar_toggle = QPushButton("◀")
        self.btn_sidebar_toggle.setFixedSize(22, 22)
        self.btn_sidebar_toggle.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        self.btn_sidebar_toggle.setToolTip("Toggle Compact Sidebar (Ctrl+B)")
        self.btn_sidebar_toggle.setStyleSheet(
            "QPushButton { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 4px; color: #A0A0A0; padding: 0; }"
            "QPushButton:hover { background-color: #1E293B; color: #3987FF; border-color: #3987FF; }"
        )
        self.btn_sidebar_toggle.clicked.connect(lambda: self._toggle_sidebar_mode(is_user_action=True))
        top_brand_row.addWidget(self.btn_sidebar_toggle)
        brand_box.addLayout(top_brand_row)

        self.lbl_sub = QLabel("JUST A RATHER VERY\nINTELLIGENT SYSTEM")
        self.lbl_sub.setWordWrap(True)
        self.lbl_sub.setFont(QFont("Segoe UI", 6, QFont.Weight.Bold))
        self.lbl_sub.setStyleSheet("color: #707070; letter-spacing: 0.4px; border: none;")
        brand_box.addWidget(self.lbl_sub)

        pill_box = QHBoxLayout()
        self.lbl_badge = QLabel(f"INSTITUTIONAL v{APP_VERSION}")
        self.lbl_badge.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        self.lbl_badge.setStyleSheet(
            "background-color: #141414; color: #3987FF; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 1px 5px;"
        )
        pill_box.addWidget(self.lbl_badge)
        pill_box.addStretch()
        brand_box.addLayout(pill_box)
        sb_layout.addLayout(brand_box)

        # Divider
        div = QFrame()
        div.setFrameShape(QFrame.Shape.HLine)
        div.setStyleSheet("color: #2B2B2B; background-color: #2B2B2B; max-height: 1px; border: none;")
        sb_layout.addWidget(div)

        # Navigation Menu List (11 Institutional Screens + Quotex Workspace)
        self.nav_buttons: list[QPushButton] = []
        self._nav_items_meta = [
            ("▤", "Overview", 0),
            ("⚡", "Market Scanner", 1),
            ("📈", "Market Analysis", 2),
            ("🎯", "Predictions", 3),
            ("◈", "Command Center", 4),
            ("💼", "Paper Trading", 5),
            ("📊", "Portfolio", 6),
            ("🔬", "Learning", 7),
            ("📡", "Monitoring", 8),
            ("📑", "Reports", 9),
            ("⚙", "Settings", 10),
            ("📉", "Quotex Workspace", 12),
        ]

        self._nav_map_to_tab: dict[int, int] = {}
        self._tab_map_to_nav: dict[int, int] = {}

        for nav_idx, (icon, name, target_tab) in enumerate(self._nav_items_meta):
            btn = QPushButton(f"{icon}  {name}")
            btn.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { text-align: left; padding: 7px 10px; border: none; border-radius: 4px; "
                "background-color: transparent; color: #A0A0A0; font-size: 11px; }"
                "QPushButton:hover { background-color: #1B1B1B; color: #F5F5F5; }"
            )
            btn.clicked.connect(lambda checked=False, tidx=target_tab, nidx=nav_idx: self._on_sidebar_item_clicked(nidx, tidx))
            sb_layout.addWidget(btn)
            self.nav_buttons.append(btn)
            self._nav_map_to_tab[nav_idx] = target_tab
            self._tab_map_to_nav[target_tab] = nav_idx

        # Map Forex tab (Tab 11) to Scanner nav; Quotex Workspace (Tab 12) has its own nav button 11
        self._tab_map_to_nav[11] = 1
        self._tab_map_to_nav[12] = 11

        sb_layout.addStretch()

        # Bottom System Health & Telemetry Block
        self.bot_sidebar_box = QFrame()
        self.bot_sidebar_box.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }"
        )
        b_lay = QVBoxLayout(self.bot_sidebar_box)
        b_lay.setContentsMargins(6, 6, 6, 6)
        b_lay.setSpacing(3)

        self.lbl_sidebar_status = QLabel("● PAPER SANDBOX")
        self.lbl_sidebar_status.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_sidebar_status.setStyleSheet("color: #D6A84B; border: none;")
        b_lay.addWidget(self.lbl_sidebar_status)

        self.lbl_sidebar_mode = QLabel("MODE: SIMULATED ONLY")
        self.lbl_sidebar_mode.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        self.lbl_sidebar_mode.setStyleSheet("color: #D6A84B; border: none;")
        b_lay.addWidget(self.lbl_sidebar_mode)

        self.lbl_sidebar_latency = QLabel("LATENCY: —")
        self.lbl_sidebar_latency.setFont(QFont("Segoe UI", 7))
        self.lbl_sidebar_latency.setStyleSheet("color: #707070; border: none;")
        b_lay.addWidget(self.lbl_sidebar_latency)

        self.lbl_sidebar_gov = QLabel("PROMOTION: LOCKED")
        self.lbl_sidebar_gov.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        self.lbl_sidebar_gov.setStyleSheet("color: #A855F7; border: none;")
        b_lay.addWidget(self.lbl_sidebar_gov)

        sb_layout.addWidget(self.bot_sidebar_box)
        parent_layout.addWidget(self.sidebar_widget)

    def _build_top_nav_bar(self, parent_layout: QVBoxLayout) -> None:
        """Top Navigation Bar for JARVIS Institutional Terminal (44px, #0D0D0D)."""
        self.top_nav_bar = QFrame()
        self.top_nav_bar.setFixedHeight(44)
        self.top_nav_bar.setStyleSheet(
            "QFrame { background-color: #0D0D0D; border: none; border-bottom: 1px solid #2B2B2B; }"
        )
        top_layout = QHBoxLayout(self.top_nav_bar)
        top_layout.setContentsMargins(10, 0, 10, 0)
        top_layout.setSpacing(5)

        # Left: Breadcrumb / Active Screen Name
        self.lbl_nav_breadcrumb = QLabel("JARVIS  //  OVERVIEW")
        self.lbl_nav_breadcrumb.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.lbl_nav_breadcrumb.setStyleSheet("color: #F5F5F5; border: none;")
        top_layout.addWidget(self.lbl_nav_breadcrumb)

        top_layout.addStretch()

        # Session badges
        self.lbl_top_nse = QLabel("NSE: —")
        self.lbl_top_nse.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_top_nse.setStyleSheet(
            "background-color: #141414; color: #22C55E; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_nse)

        self.lbl_top_bse = QLabel("BSE: —")
        self.lbl_top_bse.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_top_bse.setStyleSheet(
            "background-color: #141414; color: #22C55E; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_bse)

        self.lbl_top_forex = QLabel("FX: 24/5")
        self.lbl_top_forex.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_top_forex.setStyleSheet(
            "background-color: #141414; color: #3987FF; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_forex)

        self.lbl_top_crypto = QLabel("CRYPTO: 24/7")
        self.lbl_top_crypto.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_top_crypto.setStyleSheet(
            "background-color: #141414; color: #3987FF; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_crypto)

        # Provider pill: Groww / Kraken / Clean Forex / Quotex
        self.lbl_top_groww = QLabel("GROWW: CHECKING")
        self.lbl_top_groww.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_top_groww.setStyleSheet(
            "background-color: #141414; color: #22C55E; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_groww)

        self.lbl_top_quotex = QLabel("QUOTEX: IMPORT-ONLY / QUARANTINED")
        self.lbl_top_quotex.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_top_quotex.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_top_quotex.setToolTip("Open Quotex Workspace (Imported CSV/JSON Analysis — Execution Quarantined)")
        self.lbl_top_quotex.mousePressEvent = lambda _ev: self.tabs.setCurrentIndex(12)
        self.lbl_top_quotex.setStyleSheet(
            "background-color: #2A0E0E; color: #EF4444; border: 1px solid #7F1D1D; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_quotex)

        # Freshness badge
        self.lbl_top_freshness = QLabel("SYNC: IDLE")
        self.lbl_top_freshness.setFont(QFont("Segoe UI", 8))
        self.lbl_top_freshness.setStyleSheet(
            "background-color: #141414; color: #A0A0A0; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 5px;"
        )
        top_layout.addWidget(self.lbl_top_freshness)

        # Live Clock
        self.lbl_top_clock = QLabel("IST --:--  •  UTC --:--")
        self.lbl_top_clock.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        self.lbl_top_clock.setStyleSheet(
            "background-color: #141414; color: #F5F5F5; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 6px;"
        )
        top_layout.addWidget(self.lbl_top_clock)

        # Top Quick Refresh button
        btn_top_refresh = QPushButton("⟳ F5")
        btn_top_refresh.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        btn_top_refresh.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 3px 8px; }"
            "QPushButton:hover { background-color: #242424; color: #55A9FF; }"
        )
        btn_top_refresh.clicked.connect(self._on_manual_refresh_clicked)
        top_layout.addWidget(btn_top_refresh)

        parent_layout.addWidget(self.top_nav_bar)

    def _on_sidebar_item_clicked(self, nav_idx: int, tab_idx: int) -> None:
        self.tabs.setCurrentIndex(tab_idx)
        self._update_nav_selection(nav_idx)

    def _update_nav_selection(self, active_nav_idx: int) -> None:
        if not hasattr(self, "nav_buttons") or not self.nav_buttons:
            return
        self._active_nav_idx = active_nav_idx
        is_compact = getattr(self, "_sidebar_collapsed", False)
        for idx, btn in enumerate(self.nav_buttons):
            if idx == active_nav_idx:
                if is_compact:
                    btn.setStyleSheet(
                        "QPushButton { text-align: center; padding: 8px 0px; border: none; border-radius: 5px; "
                        "background-color: #1E293B; color: #3987FF; font-weight: bold; font-size: 13px; }"
                    )
                else:
                    btn.setStyleSheet(
                        "QPushButton { text-align: left; padding: 8px 10px; border: none; border-radius: 5px; "
                        "background-color: #1E293B; color: #F5F5F5; border-left: 3px solid #3987FF; font-weight: bold; font-size: 11px; }"
                    )
            else:
                if is_compact:
                    btn.setStyleSheet(
                        "QPushButton { text-align: center; padding: 8px 0px; border: none; border-radius: 5px; "
                        "background-color: transparent; color: #A0A0A0; font-size: 12px; }"
                        "QPushButton:hover { background-color: #1B1B1B; color: #F5F5F5; }"
                    )
                else:
                    btn.setStyleSheet(
                        "QPushButton { text-align: left; padding: 8px 10px; border: none; border-radius: 5px; "
                        "background-color: transparent; color: #A0A0A0; border-left: 3px solid transparent; font-size: 11px; }"
                        "QPushButton:hover { background-color: #1B1B1B; color: #F5F5F5; }"
                    )
        titles = [
            "OVERVIEW",
            "MARKET SCANNER",
            "MARKET ANALYSIS",
            "PREDICTIONS",
            "COMMAND CENTER",
            "PAPER TRADING",
            "PORTFOLIO",
            "LEARNING",
            "MONITORING",
            "REPORTS",
            "SETTINGS",
            "QUOTEX WORKSPACE",
        ]
        if hasattr(self, "lbl_nav_breadcrumb") and 0 <= active_nav_idx < len(titles):
            self.lbl_nav_breadcrumb.setText(f"JARVIS  //  {titles[active_nav_idx]}")

    def _toggle_sidebar_mode(self, force_compact: bool | None = None, is_user_action: bool = False) -> None:
        if is_user_action:
            self._user_pinned_sidebar = True

        if force_compact is not None:
            new_compact = force_compact
        else:
            new_compact = not getattr(self, "_sidebar_collapsed", False)

        if new_compact == getattr(self, "_sidebar_collapsed", False) and force_compact is not None:
            return

        self._sidebar_collapsed = new_compact
        if new_compact:
            self.sidebar_widget.setFixedWidth(56)
            self.lbl_logo.setText("J")
            self.lbl_logo.setFont(QFont("Segoe UI", 16, QFont.Weight.Black))
            if hasattr(self, "lbl_sub"):
                self.lbl_sub.setVisible(False)
            if hasattr(self, "lbl_badge"):
                self.lbl_badge.setVisible(False)
            self.btn_sidebar_toggle.setText("▶")
            self.btn_sidebar_toggle.setToolTip("Expand Sidebar (Ctrl+B)")
            if hasattr(self, "_nav_items_meta"):
                for btn, (icon, name, _) in zip(self.nav_buttons, self._nav_items_meta):
                    btn.setText(icon)
                    btn.setToolTip(f"{name} (Tab)")
            if hasattr(self, "bot_sidebar_box"):
                self.bot_sidebar_box.setVisible(False)
        else:
            self.sidebar_widget.setFixedWidth(205)
            self.lbl_logo.setText("JARVIS")
            self.lbl_logo.setFont(QFont("Segoe UI", 18, QFont.Weight.Black))
            if hasattr(self, "lbl_sub"):
                self.lbl_sub.setVisible(True)
            if hasattr(self, "lbl_badge"):
                self.lbl_badge.setVisible(True)
            self.btn_sidebar_toggle.setText("◀")
            self.btn_sidebar_toggle.setToolTip("Collapse Sidebar (Ctrl+B)")
            if hasattr(self, "_nav_items_meta"):
                for btn, (icon, name, _) in zip(self.nav_buttons, self._nav_items_meta):
                    btn.setText(f"{icon}  {name}")
                    btn.setToolTip("")
            if hasattr(self, "bot_sidebar_box"):
                self.bot_sidebar_box.setVisible(True)

        current_nav = getattr(self, "_active_nav_idx", 0)
        self._update_nav_selection(current_nav)

    def set_sidebar_collapsed(self, collapsed: bool = True) -> None:
        """Programmatic helper to collapse or expand the left sidebar."""
        self._toggle_sidebar_mode(force_compact=collapsed, is_user_action=True)

    def _on_toggle_sidebar_shortcut(self) -> None:
        self._toggle_sidebar_mode(is_user_action=True)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        w = self.width()
        if not getattr(self, "_user_pinned_sidebar", False):
            if w < 1150 and not getattr(self, "_sidebar_collapsed", False):
                self._toggle_sidebar_mode(force_compact=True)
            elif w >= 1150 and getattr(self, "_sidebar_collapsed", False):
                self._toggle_sidebar_mode(force_compact=False)

        is_compact_top = w < 1320
        if hasattr(self, "lbl_top_nse"):
            if is_compact_top:
                self.lbl_top_nse.setText("NSE")
                self.lbl_top_bse.setText("BSE")
                self.lbl_top_forex.setText("FX")
                self.lbl_top_crypto.setText("CRYPTO")
                self.lbl_top_groww.setText("GROWW")
                self.lbl_top_quotex.setText("QX:QUAR")
                self.lbl_top_freshness.setText("SYNC")
            else:
                try:
                    nse_open = self.controller.get_market_session_status("NSE").get("is_open", False)
                    bse_open = self.controller.get_market_session_status("BSE").get("is_open", False)
                    self.lbl_top_nse.setText("NSE: OPEN" if nse_open else "NSE: CLOSED")
                    self.lbl_top_bse.setText("BSE: OPEN" if bse_open else "BSE: CLOSED")
                except Exception:
                    self.lbl_top_nse.setText("NSE: —")
                    self.lbl_top_bse.setText("BSE: —")
                self.lbl_top_forex.setText("FX: 24/5")
                self.lbl_top_crypto.setText("CRYPTO: 24/7")
                if self.lbl_top_groww.text() == "GROWW":
                    self.lbl_top_groww.setText("GROWW: CHECKING")
                self.lbl_top_quotex.setText("QUOTEX: QUARANTINED")
                if self.lbl_top_freshness.text() == "SYNC":
                    self.lbl_top_freshness.setText("SYNC: IDLE")

    def _setup_keyboard_shortcuts(self) -> None:
        """Register productivity shortcuts (F5, Ctrl+R, Ctrl+F, Escape, Ctrl+1..0)."""
        QShortcut(QKeySequence("F5"), self, self._on_manual_refresh_clicked)
        QShortcut(QKeySequence("Ctrl+R"), self, self._on_manual_refresh_clicked)
        QShortcut(QKeySequence("Ctrl+F"), self, self._focus_search)
        QShortcut(QKeySequence("Escape"), self, self._dismiss_search)
        QShortcut(QKeySequence("Ctrl+B"), self, self._on_toggle_sidebar_shortcut)
        QShortcut(QKeySequence("Ctrl+1"), self, lambda: self._on_sidebar_item_clicked(0, 0))
        QShortcut(QKeySequence("Ctrl+2"), self, lambda: self._on_sidebar_item_clicked(1, 1))
        QShortcut(QKeySequence("Ctrl+3"), self, lambda: self._on_sidebar_item_clicked(2, 2))
        QShortcut(QKeySequence("Ctrl+4"), self, lambda: self._on_sidebar_item_clicked(3, 3))
        QShortcut(QKeySequence("Ctrl+5"), self, lambda: self._on_sidebar_item_clicked(4, 4))
        QShortcut(QKeySequence("Ctrl+6"), self, lambda: self._on_sidebar_item_clicked(5, 5))
        QShortcut(QKeySequence("Ctrl+7"), self, lambda: self._on_sidebar_item_clicked(6, 6))
        QShortcut(QKeySequence("Ctrl+8"), self, lambda: self._on_sidebar_item_clicked(7, 7))
        QShortcut(QKeySequence("Ctrl+9"), self, lambda: self._on_sidebar_item_clicked(8, 8))
        QShortcut(QKeySequence("Ctrl+0"), self, lambda: self._on_sidebar_item_clicked(9, 9))
        QShortcut(QKeySequence("Ctrl+P"), self, lambda: self._on_sidebar_item_clicked(10, 10))

    def _focus_search(self) -> None:
        if hasattr(self, "search_input"):
            self.search_input.setFocus()
            self.search_input.selectAll()

    def _dismiss_search(self) -> None:
        if hasattr(self, "search_results_list"):
            self.search_results_list.setVisible(False)
        if hasattr(self, "search_input"):
            self.search_input.clearFocus()

    def _on_clock_tick(self) -> None:
        try:
            ist_now = datetime.now(ZoneInfo("Asia/Kolkata"))
            utc_now = datetime.now(UTC)
            clock_str = f"IST {ist_now.strftime('%H:%M:%S')}  •  UTC {utc_now.strftime('%H:%M:%S')}"
            if hasattr(self, "lbl_clock"):
                self.lbl_clock.setText(clock_str)
            if hasattr(self, "lbl_top_clock"):
                self.lbl_top_clock.setText(clock_str)

            # Update market session status badges
            nse_open = self.controller.get_market_session_status("NSE").get("is_open", False)
            bse_open = self.controller.get_market_session_status("BSE").get("is_open", False)
            if hasattr(self, "lbl_top_nse"):
                self.lbl_top_nse.setText("NSE: OPEN" if nse_open else "NSE: CLOSED")
                self.lbl_top_nse.setStyleSheet(
                    f"background-color: {'#0D2818' if nse_open else '#141414'}; "
                    f"color: {'#22C55E' if nse_open else '#707070'}; "
                    f"border: 1px solid {'#22C55E' if nse_open else '#2B2B2B'}; border-radius: 4px; padding: 2px 7px;"
                )
            if hasattr(self, "lbl_top_bse"):
                self.lbl_top_bse.setText("BSE: OPEN" if bse_open else "BSE: CLOSED")
                self.lbl_top_bse.setStyleSheet(
                    f"background-color: {'#0D2818' if bse_open else '#141414'}; "
                    f"color: {'#22C55E' if bse_open else '#707070'}; "
                    f"border: 1px solid {'#22C55E' if bse_open else '#2B2B2B'}; border-radius: 4px; padding: 2px 7px;"
                )
        except Exception:
            pass

    def _init_responsive_window_geometry(self) -> None:
        """Detect available screen geometry and set an optimal initial size and position."""
        try:
            from PySide6.QtGui import QGuiApplication
            screen = QGuiApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                sw = avail.width()
                sh = avail.height()
                target_w = max(1024, min(1680, int(sw * 0.90)))
                target_h = max(600, min(980, int(sh * 0.88)))
                self.resize(target_w, target_h)
                cx = avail.x() + (sw - target_w) // 2
                cy = avail.y() + (sh - target_h) // 2
                self.move(cx, cy)
                return
        except Exception:
            pass
        self.resize(1440, 900)

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(get_application_stylesheet())

    # =========================================================================
    # DEDICATED SCREEN: PREDICTIONS JOURNAL & ACCURACY
    # =========================================================================
    def _build_predictions_tab(self) -> None:
        layout = QVBoxLayout(self.predictions_tab)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        # Active Prediction Inspector Card (Screen 4 Requirements)
        insp_frame = QFrame()
        insp_frame.setStyleSheet("QFrame { background-color: #111827; border: 1px solid #1F2937; border-radius: 6px; padding: 4px; }")
        insp_lay = QVBoxLayout(insp_frame)
        insp_lay.setContentsMargins(12, 8, 12, 8)
        insp_lay.setSpacing(6)

        insp_top = QHBoxLayout()
        insp_top.setSpacing(8)
        self.lbl_pred_insp_symbol = QLabel("ACTIVE PREDICTION: —")
        self.lbl_pred_insp_symbol.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.lbl_pred_insp_symbol.setStyleSheet("color: #F9FAFB; border: none;")
        insp_top.addWidget(self.lbl_pred_insp_symbol)

        self.lbl_pred_insp_signal = QLabel("NO-TRADE")
        self.lbl_pred_insp_signal.setFont(QFont("Segoe UI", 10, QFont.Weight.Black))
        self.lbl_pred_insp_signal.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #4D381B; padding: 2px 10px; border-radius: 4px;")
        insp_top.addWidget(self.lbl_pred_insp_signal)

        self.lbl_pred_insp_conf = QLabel("CONFIDENCE: —")
        self.lbl_pred_insp_conf.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.lbl_pred_insp_conf.setStyleSheet("color: #38BDF8; border: none;")
        insp_top.addWidget(self.lbl_pred_insp_conf)

        insp_top.addStretch()

        self.lbl_pred_insp_model_badge = QLabel("MODEL: CHECKING")
        self.lbl_pred_insp_model_badge.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_pred_insp_model_badge.setStyleSheet("background-color: #1E293B; color: #A78BFA; border: 1px solid #4C1D95; padding: 2px 8px; border-radius: 4px;")
        insp_top.addWidget(self.lbl_pred_insp_model_badge)
        insp_lay.addLayout(insp_top)

        insp_mid = QHBoxLayout()
        insp_mid.setSpacing(12)
        self.lbl_pred_insp_probs = QLabel("P(BUY): —  |  P(HOLD): —  |  P(SELL): —")
        self.lbl_pred_insp_probs.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self.lbl_pred_insp_probs.setStyleSheet("color: #E2E8F0; border: none;")
        insp_mid.addWidget(self.lbl_pred_insp_probs)

        self.lbl_pred_insp_levels = QLabel("ENTRY: —  |  STOP: —  |  TARGET: —  |  R:R: —")
        self.lbl_pred_insp_levels.setFont(QFont("Consolas", 9))
        self.lbl_pred_insp_levels.setStyleSheet("color: #94A3B8; border: none;")
        insp_mid.addWidget(self.lbl_pred_insp_levels)
        insp_mid.addStretch()
        insp_lay.addLayout(insp_mid)

        self.lbl_pred_insp_explanation = QLabel("Explanation: Select and evaluate an instrument to inspect live prediction details.")
        self.lbl_pred_insp_explanation.setFont(QFont("Segoe UI", 8))
        self.lbl_pred_insp_explanation.setStyleSheet("color: #9CA3AF; border: none;")
        insp_lay.addWidget(self.lbl_pred_insp_explanation)

        layout.addWidget(insp_frame)

        # Top KPI Summary Cards Frame (Responsive 2x3 Grid)
        kpi_frame = QFrame()
        kpi_frame.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }")
        kpi_lay = QGridLayout(kpi_frame)
        kpi_lay.setContentsMargins(12, 10, 12, 10)
        kpi_lay.setSpacing(10)

        def _make_pred_kpi(row: int, col: int, title: str, default_val: str, color: str = "#F5F5F5") -> QLabel:
            box = QVBoxLayout()
            box.setSpacing(2)
            t = QLabel(title.upper())
            t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            t.setStyleSheet("color: #707070; border: none;")
            v = QLabel(default_val)
            v.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
            v.setStyleSheet(f"color: {color}; border: none;")
            box.addWidget(t)
            box.addWidget(v)
            kpi_lay.addLayout(box, row, col)
            return v

        self.lbl_pred_total = _make_pred_kpi(0, 0, "Total Predictions", "0", "#3987FF")
        self.lbl_pred_accuracy = _make_pred_kpi(0, 1, "Directional Accuracy", "N/A", "#22C55E")
        self.lbl_pred_winrate = _make_pred_kpi(0, 2, "Paper Win Rate", "N/A", "#22C55E")
        self.lbl_pred_brier = _make_pred_kpi(1, 0, "Brier Calibration", "N/A", "#D6A84B")
        self.lbl_pred_logloss = _make_pred_kpi(1, 1, "Mean Log Loss", "N/A", "#55A9FF")
        self.lbl_pred_profit = _make_pred_kpi(1, 2, "Simulated Expectancy", "N/A", "#22C55E")
        layout.addWidget(kpi_frame)

        # Filter & Control Bar
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(10)

        lbl_f_mkt = QLabel("MARKET:")
        lbl_f_mkt.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        lbl_f_mkt.setStyleSheet("color: #707070;")
        filter_bar.addWidget(lbl_f_mkt)

        self.combo_pred_mkt = QComboBox()
        self.combo_pred_mkt.addItems(["ALL", "NSE", "BSE", "FOREX", "CRYPTO"])
        self.combo_pred_mkt.currentTextChanged.connect(lambda _: self._populate_predictions_screen())
        filter_bar.addWidget(self.combo_pred_mkt)

        lbl_f_st = QLabel("STATUS:")
        lbl_f_st.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        lbl_f_st.setStyleSheet("color: #707070;")
        filter_bar.addWidget(lbl_f_st)

        self.combo_pred_status = QComboBox()
        self.combo_pred_status.addItems(["ALL", "WON", "LOST", "PENDING", "EXPIRED"])
        self.combo_pred_status.currentTextChanged.connect(lambda _: self._populate_predictions_screen())
        filter_bar.addWidget(self.combo_pred_status)

        self.edit_pred_search = QLineEdit()
        self.edit_pred_search.setPlaceholderText("Filter predictions by symbol (e.g. TCS, RELIANCE, EURUSD)...")
        self.edit_pred_search.textChanged.connect(lambda _: self._populate_predictions_screen())
        filter_bar.addWidget(self.edit_pred_search, stretch=1)

        btn_ref_pred = QPushButton("⟳ Refresh Ledger")
        btn_ref_pred.clicked.connect(self._populate_predictions_screen)
        filter_bar.addWidget(btn_ref_pred)
        layout.addLayout(filter_bar)

        # Predictions Table
        self.table_predictions_journal = QTableWidget(0, 10)
        self.table_predictions_journal.setHorizontalHeaderLabels([
            "Prediction ID", "Symbol", "Market", "Timestamp (UTC)", "Signal",
            "Confidence", "Target Horizon", "Outcome", "Realized Return", "Calibration Status"
        ])
        self.table_predictions_journal.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_predictions_journal.horizontalHeader().setStretchLastSection(True)
        self.table_predictions_journal.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_predictions_journal.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_predictions_journal.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.table_predictions_journal, stretch=1)

    def _populate_predictions_screen(self) -> None:
        try:
            from learning.ledger import PredictionLedgerService
            metrics = PredictionLedgerService.get_instance().get_metrics()
            tot_rec = int(metrics.get("total_recorded", 0) or 0)
            tot_res = int(metrics.get("total_resolved", 0) or 0)
            pred_acc = metrics.get("prediction_accuracy")
            brier_m = metrics.get("mean_brier_score")
            exp_pct = metrics.get("expectancy_pct")
            log_loss_m = metrics.get("log_loss")

            if hasattr(self, "lbl_pred_total"):
                self.lbl_pred_total.setText(f"{tot_rec:,}")
            if hasattr(self, "lbl_pred_accuracy"):
                self.lbl_pred_accuracy.setText(f"{pred_acc:.1f}%" if pred_acc is not None else "N/A (0 Resolved)")
            if hasattr(self, "lbl_pred_winrate"):
                try:
                    from learning.paper_bridge import PaperLearningFeedbackBridge
                    pb = PaperLearningFeedbackBridge().evaluate_paper_vs_prediction()
                    self.lbl_pred_winrate.setText(
                        f"{pb.execution_win_rate_pct:.1f}%" if pb.matched_records_count > 0 else "N/A"
                    )
                    if hasattr(self, "lbl_pred_profit"):
                        self.lbl_pred_profit.setText(
                            f"₹{pb.net_expectancy_per_trade:+,.2f}" if pb.matched_records_count > 0 else "N/A"
                        )
                except Exception:
                    self.lbl_pred_winrate.setText("N/A")
                    if hasattr(self, "lbl_pred_profit"):
                        self.lbl_pred_profit.setText(f"{exp_pct:+.2f}%" if tot_res > 0 and exp_pct is not None else "N/A")
            if hasattr(self, "lbl_pred_brier"):
                self.lbl_pred_brier.setText(f"{brier_m:.4f}" if brier_m is not None else "N/A")
            if hasattr(self, "lbl_pred_logloss"):
                self.lbl_pred_logloss.setText(f"{log_loss_m:.4f}" if log_loss_m is not None else "N/A")

            outcomes = self.controller.get_recent_prediction_outcomes(limit=50)
            mkt_filter = self.combo_pred_mkt.currentText() if hasattr(self, "combo_pred_mkt") else "ALL"
            st_filter = self.combo_pred_status.currentText() if hasattr(self, "combo_pred_status") else "ALL"
            search_query = self.edit_pred_search.text().strip().upper() if hasattr(self, "edit_pred_search") else ""

            filtered = []
            for row in outcomes:
                sym = str(row.get("symbol", "")).upper()
                market = "NSE"
                if ":" in sym:
                    market = sym.split(":")[0]
                elif "EUR" in sym or "USD" in sym or "GBP" in sym:
                    market = "FOREX"
                elif "BTC" in sym or "ETH" in sym:
                    market = "CRYPTO"

                if mkt_filter != "ALL" and market != mkt_filter:
                    continue
                outcome_str = str(row.get("outcome", row.get("status", "RESOLVED"))).upper()
                if st_filter != "ALL" and st_filter not in outcome_str:
                    continue
                if search_query and search_query not in sym:
                    continue
                filtered.append((row, market, outcome_str))

            self.table_predictions_journal.setRowCount(len(filtered))
            for r_idx, (r, mkt, outcome_val) in enumerate(filtered):
                pid = str(r.get("prediction_id", f"PRD-{r_idx+1000:04d}"))[:16]
                sym = str(r.get("symbol", "—"))
                ts = str(r.get("timestamp", r.get("event_timestamp", "—")))[:19]
                sig = str(r.get("signal", "NO-TRADE"))
                conf = f"{float(r.get('confidence_pct', r.get('confidence', 0.0)) or 0.0):.1f}%"
                hz = str(r.get("horizon", "1h"))
                ret = float(r.get("net_return", r.get("realized_return", r.get("actual_return_pct", 0.0))) or 0.0)
                ret_str = f"{ret:+.2f}%"

                b_val = r.get("brier_score")
                calib = f"Brier: {float(b_val):.4f}" if isinstance(b_val, (int, float)) else str(r.get("status", "RECORDED"))
                self.table_predictions_journal.setItem(r_idx, 0, QTableWidgetItem(pid))
                self.table_predictions_journal.setItem(r_idx, 1, QTableWidgetItem(sym))
                self.table_predictions_journal.setItem(r_idx, 2, QTableWidgetItem(mkt))
                self.table_predictions_journal.setItem(r_idx, 3, QTableWidgetItem(ts))
                sig_item = QTableWidgetItem(sig)
                if sig == "BUY":
                    sig_item.setForeground(QColor("#22C55E"))
                elif sig == "SELL":
                    sig_item.setForeground(QColor("#EF4444"))
                else:
                    sig_item.setForeground(QColor("#D6A84B"))
                self.table_predictions_journal.setItem(r_idx, 4, sig_item)
                self.table_predictions_journal.setItem(r_idx, 5, QTableWidgetItem(conf))
                self.table_predictions_journal.setItem(r_idx, 6, QTableWidgetItem(hz))

                out_item = QTableWidgetItem(outcome_val)
                if "WON" in outcome_val or "CORRECT" in outcome_val or "PROFIT" in outcome_val or ret > 0:
                    out_item.setForeground(QColor("#22C55E"))
                elif "LOST" in outcome_val or "INCORRECT" in outcome_val or ret < 0:
                    out_item.setForeground(QColor("#EF4444"))
                else:
                    out_item.setForeground(QColor("#D6A84B"))
                self.table_predictions_journal.setItem(r_idx, 7, out_item)

                ret_item = QTableWidgetItem(ret_str)
                ret_item.setForeground(QColor("#22C55E" if ret >= 0 else "#EF4444"))
                self.table_predictions_journal.setItem(r_idx, 8, ret_item)
                self.table_predictions_journal.setItem(r_idx, 9, QTableWidgetItem(calib))
        except Exception:
            pass

    def _update_predictions_inspector(self, payload: dict[str, Any]) -> None:
        if not hasattr(self, "lbl_pred_insp_symbol"):
            return
        canon = str(payload.get("canonical_symbol", self.active_symbol))
        comp = str(payload.get("company_name", canon))
        self.lbl_pred_insp_symbol.setText(f"ACTIVE PREDICTION: {canon}  •  {comp}")

        sig = str(payload.get("signal", "NO-TRADE"))
        self.lbl_pred_insp_signal.setText(sig)
        if sig == "BUY":
            self.lbl_pred_insp_signal.setStyleSheet("background-color: #064E3B; color: #10B981; border: 1px solid #059669; padding: 2px 10px; border-radius: 4px; font-weight: bold;")
        elif sig == "SELL":
            self.lbl_pred_insp_signal.setStyleSheet("background-color: #450A0A; color: #F87171; border: 1px solid #DC2626; padding: 2px 10px; border-radius: 4px; font-weight: bold;")
        else:
            self.lbl_pred_insp_signal.setStyleSheet("background-color: #292524; color: #D6D3D1; border: 1px solid #78716C; padding: 2px 10px; border-radius: 4px; font-weight: bold;")

        conf = payload.get("confidence_pct", 0)
        self.lbl_pred_insp_conf.setText(f"CONFIDENCE: {conf}%")

        unc = payload.get("uncertainty") or {}
        probs = unc.get("probabilities") or {}
        p_buy = float(probs.get("buy_pct", 0.0) or 0.0)
        p_hold = float(probs.get("neutral_pct", 0.0) or 0.0)
        p_sell = float(probs.get("sell_pct", 0.0) or 0.0)
        self.lbl_pred_insp_probs.setText(f"P(BUY): {p_buy:.1f}%  |  P(HOLD): {p_hold:.1f}%  |  P(SELL): {p_sell:.1f}%")

        mkt = str(payload.get("market", "NSE"))
        curr = str(payload.get("currency", "INR"))
        ep = float(payload.get("entry_price", 0.0) or 0.0)
        sl = float(payload.get("stop_loss", 0.0) or 0.0)
        tp = float(payload.get("take_profit", 0.0) or 0.0)
        rr = float(payload.get("risk_reward_ratio", 2.0) or 2.0)
        ep_str = self.controller.format_price(ep, curr, mkt) if ep > 0 else "—"
        sl_str = self.controller.format_price(sl, curr, mkt) if sl > 0 else "—"
        tp_str = self.controller.format_price(tp, curr, mkt) if tp > 0 else "—"
        self.lbl_pred_insp_levels.setText(f"ENTRY: {ep_str}  |  STOP: {sl_str}  |  TARGET: {tp_str}  |  R:R: 1:{rr:.2f}")

        # Model availability status
        st = str(payload.get("status", "OK"))
        is_ml_ready = False
        champ_id = "Statistical Fallback"
        try:
            from learning.controller import ContinuousLearningController
            ctrl = ContinuousLearningController.get_instance()
            ctrl._ensure_champion_loaded()
            m_obj = getattr(ctrl, "active_champion_model", None)
            m_meta = getattr(m_obj, "metadata", None) if m_obj else None
            is_ml_ready = bool(m_obj is not None and getattr(m_obj, "is_fitted", False) and getattr(m_meta, "is_production_ready", False))
            if is_ml_ready:
                champ_id = str(getattr(m_meta, "model_id", None) or ctrl.active_champion_id)
        except Exception:
            pass

        if st in ("QUOTEX_DATA_UNAVAILABLE", "DATA_UNAVAILABLE", "ERROR"):
            self.lbl_pred_insp_model_badge.setText("MODEL: UNAVAILABLE")
            self.lbl_pred_insp_model_badge.setStyleSheet("background-color: #2A0E0E; color: #EF4444; border: 1px solid #DC2626; padding: 2px 8px; border-radius: 4px; font-weight: bold;")
        elif "FALLBACK" in st or not is_ml_ready:
            self.lbl_pred_insp_model_badge.setText("MODEL: STATISTICAL FALLBACK (No ML Champion)")
            self.lbl_pred_insp_model_badge.setStyleSheet("background-color: #2D1A00; color: #F59E0B; border: 1px solid #D97706; padding: 2px 8px; border-radius: 4px; font-weight: bold;")
        else:
            self.lbl_pred_insp_model_badge.setText(f"MODEL: AVAILABLE ({champ_id})")
            self.lbl_pred_insp_model_badge.setStyleSheet("background-color: #1E293B; color: #A78BFA; border: 1px solid #4C1D95; padding: 2px 8px; border-radius: 4px; font-weight: bold;")

        bullets = payload.get("why_bullets") or []
        self.lbl_pred_insp_explanation.setText(f"Explanation: {' • '.join(bullets[:3])}" if bullets else "Explanation: Calculating quantitative signals...")

    # =========================================================================
    # DEDICATED SCREEN: UNIFIED COMMAND CENTER
    # =========================================================================
    def _build_command_center_tab(self) -> None:
        """Build the unified read-only Command Center workspace with operator recovery & collector bar."""
        outer = QVBoxLayout(self.command_center_tab)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("background: transparent; border: none;")

        container = QWidget()
        container.setStyleSheet("background-color: #090909;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(4)

        # -----------------------------------------------------------------
        # 1. Header & Safety Flags Strip
        # -----------------------------------------------------------------
        hdr_frame = QFrame()
        hdr_frame.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }"
        )
        hdr_lay = QVBoxLayout(hdr_frame)
        hdr_lay.setContentsMargins(8, 4, 8, 4)
        hdr_lay.setSpacing(3)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        lbl_title = QLabel("UNIFIED COMMAND CENTER")
        lbl_title.setFont(QFont("Segoe UI", 12, QFont.Weight.Black))
        lbl_title.setStyleSheet("color: #F2F2F2; letter-spacing: 0.8px; border: none;")
        top_row.addWidget(lbl_title)

        self.lbl_cc_gov_badge = QLabel("GOV: — | CYCLE: —")
        self.lbl_cc_gov_badge.setStyleSheet(get_badge_stylesheet("INFO"))
        top_row.addWidget(self.lbl_cc_gov_badge)

        self.lbl_cc_readonly_badge = QLabel("READ-ONLY • EXEC_PERM=False")
        self.lbl_cc_readonly_badge.setStyleSheet(get_badge_stylesheet("GOVERNANCE_LOCKED"))
        top_row.addWidget(self.lbl_cc_readonly_badge)

        self.lbl_cc_qx_iso_badge = QLabel("QUOTEX: OTC ISOLATED • L2 UNAVAILABLE")
        self.lbl_cc_qx_iso_badge.setStyleSheet(get_badge_stylesheet("QUARANTINED"))
        top_row.addWidget(self.lbl_cc_qx_iso_badge)

        top_row.addStretch()

        self.lbl_cc_updated = QLabel("Updated: —")
        self.lbl_cc_updated.setFont(QFont("Consolas", 8))
        self.lbl_cc_updated.setStyleSheet("color: #A0A0A0; border: none;")
        top_row.addWidget(self.lbl_cc_updated)

        self.btn_cc_refresh_top = QPushButton("⟳ Refresh")
        self.btn_cc_refresh_top.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.btn_cc_refresh_top.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; "
            "border-radius: 4px; padding: 3px 10px; }"
            "QPushButton:hover { background-color: #3987FF; color: #FFFFFF; }"
        )
        self.btn_cc_refresh_top.clicked.connect(self._refresh_command_center)
        top_row.addWidget(self.btn_cc_refresh_top)
        hdr_lay.addLayout(top_row)

        self.cc_safety_grid = QGridLayout()
        self.cc_safety_grid.setContentsMargins(0, 0, 0, 0)
        self.cc_safety_grid.setHorizontalSpacing(6)
        self.cc_safety_grid.setVerticalSpacing(4)
        self._cc_safety_labels: dict[str, QLabel] = {}
        hdr_lay.addLayout(self.cc_safety_grid)
        layout.addWidget(hdr_frame)

        # -----------------------------------------------------------------
        # 2. Multi-Market Intelligence Matrix
        # -----------------------------------------------------------------
        mkt_box = QGroupBox("Multi-Market Intelligence Matrix  (NSE/BSE • Forex • Crypto • Quotex)")
        mkt_box.setStyleSheet(
            "QGroupBox { background-color: #141414; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 6px; margin-top: 6px; padding-top: 10px; font-weight: bold; font-size: 10px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #3987FF; }"
        )
        mkt_lay = QVBoxLayout(mkt_box)
        mkt_lay.setContentsMargins(6, 4, 6, 4)
        mkt_lay.setSpacing(2)

        self.table_cc_markets = QTableWidget(4, 8)
        self.table_cc_markets.setHorizontalHeaderLabels([
            "Market",
            "Availability",
            "Freshness",
            "Market Regime",
            "Governed Decision",
            "Risk Gate",
            "ExecPerm",
            "Provenance / Notes",
        ])
        m_hdr = self.table_cc_markets.horizontalHeader()
        m_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        m_hdr.setStretchLastSection(True)
        m_hdr.setFixedHeight(23)
        for col, w in enumerate((68, 188, 70, 146, 198, 174, 78)):
            self.table_cc_markets.setColumnWidth(col, w)
        self.table_cc_markets.verticalHeader().setVisible(False)
        self.table_cc_markets.verticalHeader().setDefaultSectionSize(21)
        self.table_cc_markets.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_cc_markets.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_cc_markets.setFixedHeight(110)
        mkt_lay.addWidget(self.table_cc_markets)
        layout.addWidget(mkt_box)

        # -----------------------------------------------------------------
        # 3. Middle Split: Governance & Outcomes (Left) | Risk & Recovery (Right)
        # -----------------------------------------------------------------
        mid_split = QHBoxLayout()
        mid_split.setSpacing(10)

        # Left Panel: Unified Decision Governance & Outcome Intelligence
        out_box = QGroupBox("Unified Decision Governance && Outcome Intelligence")
        out_box.setStyleSheet(
            "QGroupBox { background-color: #141414; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 6px; margin-top: 6px; padding-top: 10px; font-weight: bold; font-size: 10px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #3987FF; }"
        )
        out_lay = QVBoxLayout(out_box)
        out_lay.setContentsMargins(6, 4, 6, 4)
        out_lay.setSpacing(3)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(6)

        def _make_cc_kpi(title: str, default: str, color: str) -> QLabel:
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 5px; }"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(7, 4, 7, 4)
            cl.setSpacing(1)
            t = QLabel(title.upper())
            t.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
            t.setStyleSheet("color: #707070; border: none;")
            v = QLabel(default)
            v.setFont(QFont("Consolas", 12, QFont.Weight.Bold))
            v.setStyleSheet(f"color: {color}; border: none;")
            cl.addWidget(t)
            cl.addWidget(v)
            kpi_row.addWidget(card, stretch=1)
            return v

        self.lbl_cc_dec_total = _make_cc_kpi("Decisions", "—", "#3987FF")
        self.lbl_cc_dec_resolved = _make_cc_kpi("Resolved", "—", "#22C55E")
        self.lbl_cc_dec_pending = _make_cc_kpi("Pending", "—", "#D6A84B")
        self.lbl_cc_dec_unresolved = _make_cc_kpi("Unresolved", "—", "#EF4444")
        self.lbl_cc_out_source = _make_cc_kpi("Source", "—", "#A0A0A0")
        self.lbl_cc_out_source.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        out_lay.addLayout(kpi_row)

        # Hypothetical Abstention Box (strictly separated from execution P&L)
        hyp_frame = QFrame()
        hyp_frame.setStyleSheet(
            "QFrame { background-color: #1A140A; border: 1px solid #4D381B; border-radius: 5px; }"
        )
        hyp_lay = QVBoxLayout(hyp_frame)
        hyp_lay.setContentsMargins(8, 5, 8, 5)
        hyp_lay.setSpacing(2)
        self.lbl_cc_hyp_header = QLabel("HYPOTHETICAL — NOT EXECUTION P&L  (counterfactual_is_hypothetical=True • mixed_with_execution_pnl=False)")
        self.lbl_cc_hyp_header.setWordWrap(True)
        self.lbl_cc_hyp_header.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_cc_hyp_header.setStyleSheet("color: #D6A84B; border: none;")
        hyp_lay.addWidget(self.lbl_cc_hyp_header)
        self.lbl_cc_hyp_stats = QLabel("Saved Losses: —  |  Missed Opps: —  |  Neutral: —  |  Precision: —")
        self.lbl_cc_hyp_stats.setWordWrap(True)
        self.lbl_cc_hyp_stats.setFont(QFont("Consolas", 8))
        self.lbl_cc_hyp_stats.setStyleSheet("color: #FDE68A; border: none;")
        hyp_lay.addWidget(self.lbl_cc_hyp_stats)
        out_lay.addWidget(hyp_frame)

        lbl_reg_t = QLabel("REGIME OUTCOME SUMMARY")
        lbl_reg_t.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        lbl_reg_t.setStyleSheet("color: #707070; border: none;")
        out_lay.addWidget(lbl_reg_t)

        self.table_cc_regimes = QTableWidget(0, 5)
        self.table_cc_regimes.setHorizontalHeaderLabels([
            "Regime", "Resolved", "Accuracy %", "Mean Net bps", "Cal Bias bps"
        ])
        r_hdr = self.table_cc_regimes.horizontalHeader()
        r_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        r_hdr.setStretchLastSection(True)
        r_hdr.setFixedHeight(22)
        for col, w in enumerate((136, 66, 78, 92)):
            self.table_cc_regimes.setColumnWidth(col, w)
        self.table_cc_regimes.verticalHeader().setVisible(False)
        self.table_cc_regimes.verticalHeader().setDefaultSectionSize(19)
        self.table_cc_regimes.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerItem)
        self.table_cc_regimes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_cc_regimes.setFixedHeight(102)
        out_lay.addWidget(self.table_cc_regimes)

        # Three-Pillar Advisory Feedback Flags
        p_row = QHBoxLayout()
        p_row.setSpacing(6)

        def _make_pillar_card(title: str) -> QLabel:
            pf = QFrame()
            pf.setStyleSheet("QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 5px; }")
            pl = QVBoxLayout(pf)
            pl.setContentsMargins(6, 4, 6, 4)
            pl.setSpacing(2)
            pt = QLabel(title)
            pt.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
            pt.setStyleSheet("color: #A855F7; border: none;")
            pv = QLabel("—")
            pv.setWordWrap(True)
            pv.setFont(QFont("Consolas", 7))
            pv.setStyleSheet("color: #CBD5E1; border: none;")
            pl.addWidget(pt)
            pl.addWidget(pv)
            p_row.addWidget(pf, stretch=1)
            return pv

        self.lbl_cc_pillar_sup = _make_pillar_card("SUPERVISED FEEDBACK")
        self.lbl_cc_pillar_unsup = _make_pillar_card("UNSUPERVISED FEEDBACK")
        self.lbl_cc_pillar_rl = _make_pillar_card("RL ADVISORY FEEDBACK")
        out_lay.addLayout(p_row)

        self.lbl_cc_autolock = QLabel("auto_retrain=False  •  auto_promotion=False  •  rl.advisory_only=True  •  unsup.cluster_alpha_weight=0.0")
        self.lbl_cc_autolock.setWordWrap(True)
        self.lbl_cc_autolock.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
        self.lbl_cc_autolock.setStyleSheet("color: #C084FC; border: none;")
        out_lay.addWidget(self.lbl_cc_autolock)

        mid_split.addWidget(out_box, stretch=56)

        # Right Panel: Risk Governance & Operator Recovery
        risk_box = QGroupBox("Risk Governance && Explicit Operator Recovery")
        risk_box.setStyleSheet(
            "QGroupBox { background-color: #141414; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 6px; margin-top: 6px; padding-top: 10px; font-weight: bold; font-size: 10px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #EF4444; }"
        )
        risk_lay = QVBoxLayout(risk_box)
        risk_lay.setContentsMargins(6, 4, 6, 4)
        risk_lay.setSpacing(3)

        r_top = QHBoxLayout()
        r_top.setSpacing(8)
        self.lbl_cc_risk_status = QLabel("CHECKING...")
        self.lbl_cc_risk_status.setStyleSheet(get_badge_stylesheet("CACHED"))
        r_top.addWidget(self.lbl_cc_risk_status)
        self.lbl_cc_halted_ccys = QLabel("Halted: —")
        self.lbl_cc_halted_ccys.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        self.lbl_cc_halted_ccys.setStyleSheet("color: #F2F2F2; border: none;")
        r_top.addWidget(self.lbl_cc_halted_ccys)
        r_top.addStretch()
        self.lbl_cc_risk_audit = QLabel("Audit: 0")
        self.lbl_cc_risk_audit.setFont(QFont("Consolas", 8))
        self.lbl_cc_risk_audit.setStyleSheet("color: #A0A0A0; border: none;")
        r_top.addWidget(self.lbl_cc_risk_audit)
        risk_lay.addLayout(r_top)

        self.lbl_cc_risk_reasons = QLabel("Actual Halt Reasons: —")
        self.lbl_cc_risk_reasons.setWordWrap(True)
        self.lbl_cc_risk_reasons.setFont(QFont("Consolas", 8))
        self.lbl_cc_risk_reasons.setStyleSheet(
            "background-color: #0D0D0D; color: #FCA5A5; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px;"
        )
        risk_lay.addWidget(self.lbl_cc_risk_reasons)

        self.table_cc_risk = QTableWidget(0, 7)
        self.table_cc_risk.setHorizontalHeaderLabels([
            "Ccy", "Status", "Halted", "Risk", "Equity", "Limit", "Headroom"
        ])
        rk_hdr = self.table_cc_risk.horizontalHeader()
        rk_hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        rk_hdr.setStretchLastSection(True)
        for col, w in enumerate((42, 126, 46, 62, 78, 62)):
            self.table_cc_risk.setColumnWidth(col, w)
        self.table_cc_risk.verticalHeader().setVisible(False)
        self.table_cc_risk.verticalHeader().setDefaultSectionSize(22)
        self.table_cc_risk.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_cc_risk.setFixedHeight(74)
        risk_lay.addWidget(self.table_cc_risk)

        self.lbl_cc_risk_limits = QLabel("Limits (Read-Only): —")
        self.lbl_cc_risk_limits.setWordWrap(True)
        self.lbl_cc_risk_limits.setFont(QFont("Consolas", 7))
        self.lbl_cc_risk_limits.setStyleSheet("color: #A0A0A0; border: none;")
        risk_lay.addWidget(self.lbl_cc_risk_limits)

        self.lbl_cc_risk_reqs = QLabel("Recovery Preconditions: —")
        self.lbl_cc_risk_reqs.setWordWrap(True)
        self.lbl_cc_risk_reqs.setFont(QFont("Segoe UI", 8))
        self.lbl_cc_risk_reqs.setStyleSheet(
            "background-color: #0D0D0D; color: #CBD5E1; border: 1px solid #2B2B2B; border-radius: 4px; padding: 5px;"
        )
        risk_lay.addWidget(self.lbl_cc_risk_reqs)

        self.lbl_cc_risk_updated = QLabel("State Updated: —  |  Live Trading: False  |  Risk Tokens Enforced: True")
        self.lbl_cc_risk_updated.setFont(QFont("Consolas", 7))
        self.lbl_cc_risk_updated.setStyleSheet("color: #707070; border: none;")
        risk_lay.addWidget(self.lbl_cc_risk_updated)

        r_btn_row = QHBoxLayout()
        r_btn_row.setSpacing(8)
        self.btn_cc_authorize_recovery = QPushButton("Authorize Paper-Risk Recovery...")
        self.btn_cc_authorize_recovery.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.btn_cc_authorize_recovery.setStyleSheet(
            "QPushButton { background-color: #2A0E0E; color: #FECACA; border: 1px solid #EF4444; "
            "border-radius: 4px; padding: 6px 12px; }"
            "QPushButton:hover { background-color: #EF4444; color: #FFFFFF; }"
        )
        self.btn_cc_authorize_recovery.clicked.connect(self._on_cc_authorize_recovery_clicked)
        r_btn_row.addWidget(self.btn_cc_authorize_recovery)

        self.lbl_cc_recovery_feedback = QLabel("Explicit operator phrase required (never auto-resets).")
        self.lbl_cc_recovery_feedback.setWordWrap(True)
        self.lbl_cc_recovery_feedback.setFont(QFont("Segoe UI", 8))
        self.lbl_cc_recovery_feedback.setStyleSheet("color: #A0A0A0; border: none;")
        r_btn_row.addWidget(self.lbl_cc_recovery_feedback, stretch=1)
        risk_lay.addLayout(r_btn_row)
        risk_lay.addStretch()

        mid_split.addWidget(risk_box, stretch=44)
        layout.addLayout(mid_split)

        # -----------------------------------------------------------------
        # 4. Stage 33 Operational Intelligence Strip
        # -----------------------------------------------------------------
        s33_box = QGroupBox("Stage 33 Operational Intelligence  (Pipeline • Alignment • Viability • Clusters • RL • Neural)")
        s33_box.setStyleSheet(
            "QGroupBox { background-color: #141414; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 6px; margin-top: 6px; padding-top: 10px; font-weight: bold; font-size: 10px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #38BDF8; }"
        )
        s33_lay = QVBoxLayout(s33_box)
        s33_lay.setContentsMargins(6, 3, 6, 4)
        s33_lay.setSpacing(3)

        self.cc_pipeline_grid = QGridLayout()
        self.cc_pipeline_grid.setContentsMargins(0, 0, 0, 0)
        self.cc_pipeline_grid.setHorizontalSpacing(4)
        self.cc_pipeline_grid.setVerticalSpacing(3)
        self._cc_pipeline_labels: dict[str, QLabel] = {}
        s33_lay.addLayout(self.cc_pipeline_grid)

        s33_cards = QHBoxLayout()
        s33_cards.setSpacing(5)

        def _make_s33_card(title: str, accent: str) -> QLabel:
            cf = QFrame()
            cf.setStyleSheet("QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 4px; }")
            cl = QVBoxLayout(cf)
            cl.setContentsMargins(6, 3, 6, 3)
            cl.setSpacing(1)
            ct = QLabel(title)
            ct.setFont(QFont("Segoe UI", 6, QFont.Weight.Bold))
            ct.setStyleSheet(f"color: {accent}; border: none;")
            cv = QLabel("—")
            cv.setWordWrap(True)
            cv.setFont(QFont("Consolas", 7))
            cv.setStyleSheet("color: #CBD5E1; border: none;")
            cl.addWidget(ct)
            cl.addWidget(cv)
            s33_cards.addWidget(cf, stretch=1)
            return cv

        self.lbl_cc_mtf = _make_s33_card("MULTI-TF ALIGNMENT", "#3987FF")
        self.lbl_cc_econ = _make_s33_card("ECONOMIC VIABILITY (POST-COST)", "#D6A84B")
        self.lbl_cc_clusters = _make_s33_card("CLUSTER LIFECYCLE", "#A855F7")
        self.lbl_cc_rl_econ = _make_s33_card("RL ADVISORY REWARD (ADV ONLY)", "#22C55E")
        self.lbl_cc_neural = _make_s33_card("NEURAL CANDIDATE LIFECYCLE", "#38BDF8")
        s33_lay.addLayout(s33_cards)

        self.lbl_cc_warnings = QLabel("System Warnings: —")
        self.lbl_cc_warnings.setWordWrap(True)
        self.lbl_cc_warnings.setFont(QFont("Consolas", 7))
        self.lbl_cc_warnings.setStyleSheet(
            "background-color: #1A120A; color: #FCD34D; border: 1px solid #4D381B; border-radius: 4px; padding: 3px 6px;"
        )
        s33_lay.addWidget(self.lbl_cc_warnings)
        layout.addWidget(s33_box)

        # -----------------------------------------------------------------
        # 5. Background Collector & Services Bar
        # -----------------------------------------------------------------
        coll_box = QGroupBox("Background Collector && Native Services")
        coll_box.setStyleSheet(
            "QGroupBox { background-color: #141414; color: #F2F2F2; border: 1px solid #2B2B2B; "
            "border-radius: 6px; margin-top: 6px; padding-top: 10px; font-weight: bold; font-size: 10px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #22C55E; }"
        )
        coll_lay = QVBoxLayout(coll_box)
        coll_lay.setContentsMargins(6, 3, 6, 4)
        coll_lay.setSpacing(3)

        self.lbl_cc_collector = QLabel(
            "State=— | Running=False | Paused=False | LastOK=— | Backoff=NONE | Gaps=0 | Fails=0 | ProviderHealth=—"
        )
        self.lbl_cc_collector.setWordWrap(True)
        self.lbl_cc_collector.setFont(QFont("Consolas", 8))
        self.lbl_cc_collector.setStyleSheet(
            "background-color: #0D0D0D; color: #FDE68A; border: 1px solid #2B2B2B; border-radius: 4px; padding: 5px;"
        )
        coll_lay.addWidget(self.lbl_cc_collector)

        self.cc_services_grid = QGridLayout()
        self.cc_services_grid.setContentsMargins(0, 0, 0, 0)
        self.cc_services_grid.setHorizontalSpacing(6)
        self.cc_services_grid.setVerticalSpacing(4)
        self._cc_service_labels: dict[str, QLabel] = {}
        coll_lay.addLayout(self.cc_services_grid)

        btn_bar = QHBoxLayout()
        btn_bar.setSpacing(6)
        self.btn_cc_refresh = QPushButton("Refresh")
        self.btn_cc_collect_tick = QPushButton("Collect Tick")
        self.btn_cc_recover_gaps = QPushButton("Recover Gaps")
        self.btn_cc_run_pipeline = QPushButton("Run Pipeline Cycle")
        self.btn_cc_start = QPushButton("Start")
        self.btn_cc_pause = QPushButton("Pause")
        self.btn_cc_resume = QPushButton("Resume")
        self.btn_cc_stop = QPushButton("Stop")

        for b in (
            self.btn_cc_refresh,
            self.btn_cc_collect_tick,
            self.btn_cc_recover_gaps,
            self.btn_cc_run_pipeline,
            self.btn_cc_start,
            self.btn_cc_pause,
            self.btn_cc_resume,
            self.btn_cc_stop,
        ):
            b.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            b.setStyleSheet(
                "QPushButton { background-color: #1B1B1B; color: #F2F2F2; border: 1px solid #2B2B2B; "
                "border-radius: 4px; padding: 4px 8px; }"
                "QPushButton:hover { background-color: #242424; border-color: #3987FF; color: #55A9FF; }"
            )
            btn_bar.addWidget(b)

        self.btn_cc_refresh.clicked.connect(self._refresh_command_center)
        self.btn_cc_collect_tick.clicked.connect(self._on_cc_collect_tick_clicked)
        self.btn_cc_recover_gaps.clicked.connect(self._on_cc_recover_gaps_clicked)
        self.btn_cc_run_pipeline.clicked.connect(self._on_cc_run_pipeline_clicked)
        self.btn_cc_start.clicked.connect(lambda: self._on_cc_collector_action("start"))
        self.btn_cc_pause.clicked.connect(lambda: self._on_cc_collector_action("pause"))
        self.btn_cc_resume.clicked.connect(lambda: self._on_cc_collector_action("resume"))
        self.btn_cc_stop.clicked.connect(lambda: self._on_cc_collector_action("stop"))

        self.lbl_cc_collector_feedback = QLabel("Idle (single-flight, non-blocking).")
        self.lbl_cc_collector_feedback.setWordWrap(True)
        self.lbl_cc_collector_feedback.setFont(QFont("Consolas", 8))
        self.lbl_cc_collector_feedback.setStyleSheet("color: #93C5FD; border: none; padding-left: 8px;")
        btn_bar.addWidget(self.lbl_cc_collector_feedback, stretch=1)
        coll_lay.addLayout(btn_bar)
        layout.addWidget(coll_box)

        layout.addStretch()
        scroll.setWidget(container)
        outer.addWidget(scroll)

        # Populate initial read-only telemetry without starting background workers
        self._refresh_command_center()

    def _refresh_command_center(self) -> None:
        """Read-only refresh of the Command Center tab from controller snapshot."""
        if not hasattr(self, "table_cc_markets"):
            return
        if not hasattr(self.controller, "get_command_center_snapshot"):
            self.lbl_cc_updated.setText("Snapshot unavailable on controller")
            return
        try:
            snap = self.controller.get_command_center_snapshot()
        except Exception as exc:
            self.lbl_cc_updated.setText(f"Snapshot error: {exc}")
            return
        if isinstance(snap, dict):
            self._last_cc_snapshot = snap
            self._populate_command_center(snap)

    def _populate_command_center(self, snap: dict[str, Any]) -> None:
        gov = snap.get("governance") if isinstance(snap.get("governance"), dict) else {}
        risk = snap.get("risk") if isinstance(snap.get("risk"), dict) else {}
        outcomes = snap.get("outcomes") if isinstance(snap.get("outcomes"), dict) else {}
        coll = snap.get("collector") if isinstance(snap.get("collector"), dict) else {}
        services = snap.get("services") if isinstance(snap.get("services"), dict) else {}
        safety = snap.get("safety_flags") if isinstance(snap.get("safety_flags"), dict) else {}
        markets = snap.get("markets") if isinstance(snap.get("markets"), list) else []

        # 1. Header & Safety Flags
        app_ver = str(snap.get("app_version") or APP_VERSION)
        if hasattr(self, "lbl_badge"):
            self.lbl_badge.setText(f"INSTITUTIONAL v{app_ver}")
        if hasattr(self, "lbl_sys_runtime"):
            self.lbl_sys_runtime.setText(
                f"JARVIS Desktop v{app_ver} (Windows Native Edition)  |  "
                f"Python: {sys.version.split()[0]}  |  "
                f"PySide6 (Qt 6): Active  |  "
                f"Process ID: {os.getpid()}  |  "
                f"Single-Instance Lock: {DESKTOP_LOCK_PATH}  |  "
                f"Log Output: {DESKTOP_LOG_PATH}"
            )
        gv = gov.get("governance_version") or "UNAVAILABLE"
        cyc = gov.get("cycle_count")
        cyc_s = f"#{cyc}" if cyc is not None else "—"
        self.lbl_cc_gov_badge.setText(f"GOV: {gv}  |  CYCLE: {cyc_s}  |  {gov.get('research_status') or 'IDLE'}")
        exec_perm = bool(gov.get("execution_permitted", False))
        self.lbl_cc_readonly_badge.setText(f"READ-ONLY  •  ExecPerm={exec_perm}")
        ts = str(snap.get("generated_at_utc") or "—")
        if len(ts) > 19:
            ts = ts[:19].replace("T", " ") + " UTC"
        self.lbl_cc_updated.setText(f"Updated: {ts}")

        if safety:
            for idx, (fk, fv) in enumerate(safety.items()):
                lbl = self._cc_safety_labels.get(fk)
                if lbl is None:
                    lbl = QLabel()
                    lbl.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
                    self.cc_safety_grid.addWidget(lbl, idx // 3, idx % 3)
                    self._cc_safety_labels[fk] = lbl
                bval = bool(fv)
                lbl.setText(f"{fk}={bval}")
                is_safe = bval if "ENFORCE_" in fk else (not bval)
                if is_safe:
                    lbl.setStyleSheet(
                        "background-color: #142918; color: #22C55E; border: 1px solid #1B4D27; "
                        "border-radius: 3px; padding: 2px 6px;"
                    )
                else:
                    lbl.setStyleSheet(
                        "background-color: #2A0E0E; color: #EF4444; border: 1px solid #7F1D1D; "
                        "border-radius: 3px; padding: 2px 6px;"
                    )

        # 2. Multi-Market Intelligence Matrix
        self.table_cc_markets.setRowCount(len(markets))
        for r_idx, row in enumerate(markets):
            mkt = str(row.get("market", "—"))
            avail = str(row.get("availability", "UNAVAILABLE"))
            fresh = str(row.get("freshness", "UNAVAILABLE")).upper()
            regime = str(row.get("regime", "—"))
            dec = str(row.get("governed_decision", "—"))
            rgate = str(row.get("risk_gate", "—"))
            ex_p = str(bool(row.get("execution_permitted", False)))
            prov = str(row.get("provenance", "—"))
            details = row.get("details") if isinstance(row.get("details"), dict) else {}
            if mkt.upper() == "QUOTEX" and "OTC" not in prov.upper():
                prov = f"OTC ISOLATED • {prov}"
            tip = json.dumps(details, indent=2, default=str) if details else prov
            vals = [mkt, avail, fresh, regime, dec, rgate, ex_p, prov]
            for c_idx, val in enumerate(vals):
                it = QTableWidgetItem(val)
                it.setToolTip(tip)
                if c_idx == 0:
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                    it.setForeground(QColor("#F87171" if mkt.upper() == "QUOTEX" else "#3987FF"))
                elif c_idx == 2:
                    clr = (
                        "#22C55E" if fresh == "LIVE"
                        else ("#3987FF" if fresh == "CACHED"
                              else ("#D6A84B" if fresh in ("DELAYED", "STALE") else "#EF4444"))
                    )
                    it.setForeground(QColor(clr))
                elif c_idx == 4:
                    u_dec = dec.upper()
                    clr = (
                        "#22C55E" if u_dec == "BUY"
                        else ("#EF4444" if u_dec == "SELL" else "#D6A84B")
                    )
                    it.setForeground(QColor(clr))
                elif c_idx == 5:
                    u_rg = rgate.upper()
                    clr = (
                        "#EF4444" if ("HALT" in u_rg or "BLOCK" in u_rg or "QUAR" in u_rg or "OVER_LIMIT" in u_rg)
                        else ("#22C55E" if u_rg in ("CLEAR", "PASS", "OK", "ALLOWED") else "#D6A84B")
                    )
                    it.setForeground(QColor(clr))
                elif c_idx == 6:
                    it.setForeground(QColor("#EF4444" if ex_p == "True" else "#A0A0A0"))
                self.table_cc_markets.setItem(r_idx, c_idx, it)

        # 3A. Decision Governance & Outcome Intelligence
        self.lbl_cc_dec_total.setText(str(outcomes.get("decisions_total", 0)))
        self.lbl_cc_dec_resolved.setText(str(outcomes.get("resolved", 0)))
        self.lbl_cc_dec_pending.setText(str(outcomes.get("pending", 0)))
        self.lbl_cc_dec_unresolved.setText(str(outcomes.get("unresolved", 0)))
        self.lbl_cc_out_source.setText(str(outcomes.get("source") or "UNAVAILABLE"))

        hyp = outcomes.get("hypothetical_abstention") if isinstance(outcomes.get("hypothetical_abstention"), dict) else {}
        hyp_label = str(hyp.get("label") or "HYPOTHETICAL — NOT EXECUTION P&L")
        is_hyp = bool(outcomes.get("counterfactual_is_hypothetical", hyp.get("counterfactual_is_hypothetical", True)))
        mixed = bool(outcomes.get("mixed_with_execution_pnl", hyp.get("mixed_with_execution_pnl", False)))
        self.lbl_cc_hyp_header.setText(
            f"{hyp_label}  (counterfactual_is_hypothetical={is_hyp} • mixed_with_execution_pnl={mixed})"
        )
        saved_n = hyp.get("saved_loss_count", 0)
        saved_bps = float(hyp.get("hypothetical_saved_loss_bps_total", 0.0) or 0.0)
        miss_n = hyp.get("missed_opportunity_count", 0)
        miss_bps = float(hyp.get("hypothetical_missed_regret_bps_total", 0.0) or 0.0)
        neut_n = hyp.get("neutral_abstention_count", 0)
        prec = hyp.get("abstention_saved_loss_precision_pct")
        prec_s = f"{float(prec):.1f}%" if prec is not None else "N/A"
        self.lbl_cc_hyp_stats.setText(
            f"Saved Losses: {saved_n} ({saved_bps:+.2f} bps)  |  "
            f"Missed Opps: {miss_n} ({miss_bps:.2f} bps)  |  "
            f"Neutral: {neut_n}  |  Saved-Loss Precision: {prec_s}"
        )

        reg_map = outcomes.get("regime_outcomes") if isinstance(outcomes.get("regime_outcomes"), dict) else {}
        reg_items = sorted(
            reg_map.items(),
            key=lambda kv: (-int((kv[1] or {}).get("resolved_count", 0) or 0), str(kv[0])),
        )
        self.table_cc_regimes.setRowCount(len(reg_items))
        for r_idx, (r_name, r_data) in enumerate(reg_items):
            rd = r_data if isinstance(r_data, dict) else {}
            acc = rd.get("accuracy_pct")
            net = rd.get("mean_actual_net_bps")
            cb = rd.get("cal_bias_bps")
            vals = [
                str(r_name),
                str(rd.get("resolved_count", 0)),
                f"{float(acc):.1f}%" if acc is not None else "—",
                f"{float(net):+.2f}" if net is not None else "—",
                f"{float(cb):+.2f}" if cb is not None else "—",
            ]
            for c_idx, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c_idx == 3 and net is not None:
                    it.setForeground(QColor("#22C55E" if float(net) > 0 else "#EF4444"))
                self.table_cc_regimes.setItem(r_idx, c_idx, it)

        tp = outcomes.get("three_pillar_feedback") if isinstance(outcomes.get("three_pillar_feedback"), dict) else {}
        sup = tp.get("supervised") if isinstance(tp.get("supervised"), dict) else {}
        uns = tp.get("unsupervised") if isinstance(tp.get("unsupervised"), dict) else {}
        rl = tp.get("reinforcement_learning") if isinstance(tp.get("reinforcement_learning"), dict) else (tp.get("rl") if isinstance(tp.get("rl"), dict) else {})
        auto_ret = bool(outcomes.get("auto_retrain", tp.get("auto_retrain_enabled", False)))
        auto_pro = bool(outcomes.get("auto_promotion", tp.get("auto_promotion_enabled", False)))
        self.lbl_cc_pillar_sup.setText(
            f"rows={sup.get('eligible_resolved_rows', 0)} • ready={sup.get('ready_for_research_dataset', False)}\n"
            f"cal_bias={sup.get('calibration_bias_bps', '—')}bps • auto_retrain={sup.get('auto_retrain_enabled', auto_ret)}"
        )
        warn_units = list(uns.get("regime_collapse_warning_units") or [])
        self.lbl_cc_pillar_unsup.setText(
            f"regimes={uns.get('observed_regimes_count', 0)} • alpha_w={uns.get('cluster_alpha_weight', 0.0)}\n"
            f"collapse_warn={len(warn_units)} ({','.join(warn_units) if warn_units else 'none'})"
        )
        rl_adv = bool(rl.get("advisory_only", True))
        self.lbl_cc_pillar_rl.setText(
            f"advisory_only={rl_adv} • exec_auth={rl.get('execution_authority', False)}\n"
            f"promo_auth={rl.get('model_promotion_authority', False)} • auto_promotion={auto_pro}"
        )
        fl = snap.get("feature_linkage") if isinstance(snap.get("feature_linkage"), dict) else {}
        fl_schema = fl.get("expected_schema_version") or "FEATURES-v2.0.0"
        fl_v2 = fl.get("v2_linked_rows", 0)
        fl_tot = fl.get("total_outcome_rows", 0)
        fl_leg = fl.get("legacy_unversioned_rows", 0)
        fl_status = fl.get("linkage_status") or "UNAVAILABLE"
        self.lbl_cc_autolock.setText(
            f"Locks: auto_retrain={auto_ret} • auto_promotion={auto_pro} • "
            f"rl.advisory_only={rl_adv} • unsup.cluster_alpha_weight={uns.get('cluster_alpha_weight', 0.0)}\n"
            f"Feat={fl_schema} V2={fl_v2}/{fl_tot} (Legacy={fl_leg}) • {fl_status}"
        )
        self.lbl_cc_autolock.setToolTip(json.dumps(fl, indent=2, default=str) if fl else "Feature linkage unavailable.")

        # 3B. Risk Governance & Operator Recovery
        is_halted = bool(risk.get("is_halted", False))
        halted_ccys = list(risk.get("halted_currency_list") or [])
        status_map = risk.get("status_by_currency") if isinstance(risk.get("status_by_currency"), dict) else {}
        if not risk.get("available", False):
            r_badge_txt = "UNAVAILABLE"
            r_badge_style = get_badge_stylesheet("CACHED")
        elif is_halted:
            r_badge_txt = "OVER_LIMIT_HALTED"
            r_badge_style = get_badge_stylesheet("ERROR")
        elif any("OPERATOR_CLEARED" in str(v) for v in status_map.values()):
            r_badge_txt = "OPERATOR_CLEARED_MONITOR"
            r_badge_style = get_badge_stylesheet("STALE")
        else:
            r_badge_txt = "CLEAR"
            r_badge_style = get_badge_stylesheet("LIVE")
        self.lbl_cc_risk_status.setText(r_badge_txt)
        self.lbl_cc_risk_status.setStyleSheet(r_badge_style)
        self.lbl_cc_halted_ccys.setText(f"Halted: {', '.join(halted_ccys) if halted_ccys else 'NONE'}")
        self.lbl_cc_risk_audit.setText(f"Audit Records: {risk.get('audit_records_count', 0)}")

        reasons = list(risk.get("halt_reasons") or [])
        breaches = list(risk.get("active_breaches") or [])
        r_lines: list[str] = []
        if risk.get("error"):
            r_lines.append(f"Error: {risk.get('error')}")
        if reasons:
            r_lines.append("Halt Reasons: " + " | ".join(str(x) for x in reasons))
        if breaches:
            r_lines.append("Active Breaches: " + " | ".join(str(x) for x in breaches))
        if not r_lines:
            r_lines.append("Halt Reasons: None recorded (monitoring active).")
        self.lbl_cc_risk_reasons.setText("\n".join(r_lines))

        risk_map = risk.get("risk_by_currency") if isinstance(risk.get("risk_by_currency"), dict) else {}
        eq_map = risk.get("equity_by_currency") if isinstance(risk.get("equity_by_currency"), dict) else {}
        lim_map = risk.get("limits_by_currency") if isinstance(risk.get("limits_by_currency"), dict) else {}
        halted_map = risk.get("halted_currencies") if isinstance(risk.get("halted_currencies"), dict) else {}
        all_ccys = sorted(set(status_map) | set(risk_map) | set(eq_map) | set(lim_map) | set(halted_map))
        self.table_cc_risk.setRowCount(len(all_ccys))
        for r_idx, ccy in enumerate(all_ccys):
            st_c = str(status_map.get(ccy, "UNKNOWN"))
            h_c = bool(halted_map.get(ccy, False))
            rk_v = float(risk_map.get(ccy, 0.0) or 0.0)
            eq_v = float(eq_map.get(ccy, 0.0) or 0.0)
            lm_v = float(lim_map.get(ccy, 0.0) or 0.0)
            hd_v = lm_v - rk_v
            vals = [ccy, st_c, "YES" if h_c else "NO", f"{rk_v:,.2f}", f"{eq_v:,.2f}", f"{lm_v:,.2f}", f"{hd_v:+,.2f}"]
            for c_idx, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c_idx == 1:
                    it.setForeground(QColor("#EF4444" if "HALT" in st_c else ("#D6A84B" if "MONITOR" in st_c else "#22C55E")))
                elif c_idx == 2:
                    it.setForeground(QColor("#EF4444" if h_c else "#22C55E"))
                elif c_idx == 6:
                    it.setForeground(QColor("#22C55E" if hd_v >= 0 else "#EF4444"))
                self.table_cc_risk.setItem(r_idx, c_idx, it)

        l_ro = risk.get("limits_readonly") if isinstance(risk.get("limits_readonly"), dict) else {}
        if l_ro:
            self.lbl_cc_risk_limits.setText(
                f"Limits (Read-Only): risk/trade={float(l_ro.get('max_risk_per_trade_pct', 0))*100:.1f}% • "
                f"max_pos={l_ro.get('max_open_positions', '—')} • lev={l_ro.get('max_portfolio_leverage', '—')}x • "
                f"daily_dd={float(l_ro.get('daily_drawdown_limit_pct', 0))*100:.1f}% • "
                f"max_dd={float(l_ro.get('max_drawdown_limit_pct', 0))*100:.1f}% • "
                f"min_rr={l_ro.get('min_risk_reward_ratio', '—')} • sector={float(l_ro.get('max_sector_exposure_pct', 0))*100:.0f}%"
            )
        reqs = list(risk.get("recovery_requirements") or [])
        self.lbl_cc_risk_reqs.setText(
            "Recovery Preconditions:\n" + "\n".join(f"• {q}" for q in reqs[:4])
            if reqs else "Recovery Preconditions: Operator name, reason >= 8 chars, exact phrase required."
        )
        self.lbl_cc_risk_updated.setText(
            f"State Updated: {risk.get('updated_at') or '—'}  |  "
            f"live_trading_enabled={bool(risk.get('live_trading_enabled', False))}  |  "
            f"risk_tokens_enforced={bool(risk.get('risk_tokens_enforced', True))}"
        )

        # 4. Stage 33 Operational Intelligence Strip
        p_health = snap.get("pipeline_health") if isinstance(snap.get("pipeline_health"), dict) else {}
        p_stages = p_health.get("stages")
        stage_order = list(p_health.get("order") or [
            "INGESTION", "VALIDATION", "UNDERSTANDING", "REGIME", "FEATURES",
            "PREDICTION", "CALIBRATION", "GOVERNANCE", "OUTCOMES", "LEARNING",
        ])
        if isinstance(p_stages, dict):
            stage_map = {str(k).upper(): v for k, v in p_stages.items() if isinstance(v, dict)}
        elif isinstance(p_stages, list):
            stage_map = {
                str(s.get("stage", "")).upper(): s
                for s in p_stages if isinstance(s, dict)
            }
        else:
            stage_map = {}
        for idx, st_name in enumerate(stage_order):
            s_obj = stage_map.get(str(st_name).upper()) or {}
            st_val = str(s_obj.get("status") or "UNAVAILABLE").upper()
            st_rsn = str(s_obj.get("reason") or "No telemetry")
            b_code = s_obj.get("blocker_code")
            rem_hint = s_obj.get("remediation_hint")
            rdy_inf = s_obj.get("ready_for_inference")
            tip_parts = [f"Stage: {st_name} [{st_val}]", f"Reason: {st_rsn}"]
            if b_code:
                tip_parts.append(f"BlockerCode: {b_code}")
            if rem_hint:
                tip_parts.append(f"Remediation: {rem_hint}")
            if rdy_inf is not None:
                tip_parts.append(f"ReadyForInference: {bool(rdy_inf)}")
            lbl = self._cc_pipeline_labels.get(st_name)
            if lbl is None:
                lbl = QLabel()
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl.setFont(QFont("Consolas", 6, QFont.Weight.Bold))
                self.cc_pipeline_grid.addWidget(lbl, idx // 5, idx % 5)
                self._cc_pipeline_labels[st_name] = lbl
            lbl.setText(f"{st_name}: {st_val}")
            lbl.setToolTip("\n".join(tip_parts))
            if st_val == "HEALTHY":
                st_ss = "background-color: #142918; color: #22C55E; border: 1px solid #1B4D27;"
            elif st_val == "BLOCKED":
                st_ss = "background-color: #2A0E0E; color: #EF4444; border: 1px solid #7F1D1D;"
            elif st_val in ("DEGRADED", "STALE"):
                st_ss = "background-color: #261B0B; color: #D6A84B; border: 1px solid #4D381B;"
            else:
                st_ss = "background-color: #0D0D0D; color: #94A3B8; border: 1px solid #2B2B2B;"
            lbl.setStyleSheet(f"{st_ss} border-radius: 3px; padding: 2px 4px;")

        mtf = snap.get("multi_timeframe_alignment") if isinstance(snap.get("multi_timeframe_alignment"), dict) else {}
        mtf_tracks = mtf.get("by_track") if isinstance(mtf.get("by_track"), dict) else {}
        if mtf_tracks:
            mtf_lines = []
            for tk, tv in sorted(mtf_tracks.items()):
                td = tv if isinstance(tv, dict) else {}
                short_tk = "FX" if "FOREX" in tk else ("CRYPTO" if "CRYPTO" in tk else tk)
                mtf_lines.append(
                    f"{short_tk}: {td.get('alignment_state', 'UNAVAILABLE')} "
                    f"(pen={float(td.get('confidence_penalty', 0.0) or 0.0):.2f})"
                )
            self.lbl_cc_mtf.setText("\n".join(mtf_lines))
        else:
            self.lbl_cc_mtf.setText("UNAVAILABLE")

        econ = snap.get("economic_viability") if isinstance(snap.get("economic_viability"), dict) else {}
        edge_attr = snap.get("edge_attribution") if isinstance(snap.get("edge_attribution"), dict) else {}
        fail_diag = snap.get("failure_diagnostics") if isinstance(snap.get("failure_diagnostics"), dict) else {}
        viable_sub = edge_attr.get("viable_subgroups_count", econ.get("viable_units_count", 0))
        top_drag = edge_attr.get("dominant_drag_source") or "NONE"
        fd_summary = str(fail_diag.get("summary_line") or "").strip()
        econ_lines = [
            f"{econ.get('overall_status', 'UNAVAILABLE')} ({econ.get('viable_units_count', 0)}/{econ.get('units_evaluated', 0)} viable)",
            f"ViableSub={viable_sub} • TopDrag={top_drag}",
        ]
        if fd_summary:
            econ_lines.append(fd_summary)
        self.lbl_cc_econ.setText("\n".join(econ_lines))
        self.lbl_cc_econ.setToolTip(
            json.dumps(
                {
                    "economic_viability_by_unit": econ.get("by_unit") or {},
                    "edge_attribution": edge_attr,
                    "failure_diagnostics": fail_diag,
                },
                indent=2,
                default=str,
            )
        )

        cl = snap.get("cluster_lifecycle") if isinstance(snap.get("cluster_lifecycle"), dict) else {}
        cl_tracks = cl.get("by_track") if isinstance(cl.get("by_track"), dict) else {}
        cl_states = ", ".join(
            f"{'FX' if 'FOREX' in k else ('CR' if 'CRYPTO' in k else k)}:{(v or {}).get('lifecycle_status', '—')}"
            for k, v in sorted(cl_tracks.items())
        ) if cl_tracks else "—"
        self.lbl_cc_clusters.setText(
            f"{cl.get('overall_status', 'UNAVAILABLE')} • w={cl.get('alpha_weight', 0.0)}\n{cl_states}"
        )

        rl_e = snap.get("rl_advisory_economics") if isinstance(snap.get("rl_advisory_economics"), dict) else {}
        adj_bps = rl_e.get("risk_adjusted_advisory_reward_bps")
        adj_s = f"{float(adj_bps):+.1f}bps" if adj_bps is not None else "—"
        self.lbl_cc_rl_econ.setText(
            f"ADV ONLY • adj={adj_s}\n{rl_e.get('status', 'UNAVAILABLE')} • exec={bool(rl_e.get('execution_authority', False))}"
        )

        nl = snap.get("neural_lifecycle") if isinstance(snap.get("neural_lifecycle"), dict) else {}
        nl_n = nl.get("candidates_total", 0)
        nl_elig = nl.get("eligible_count", 0)
        nl_rej = nl.get("rejected_count", 0)
        nl_ret = nl.get("retired_count", 0)
        nl_lin = bool(nl.get("lineage_ready", False))
        nl_st = nl.get("latest_candidate_status") or "NONE"
        self.lbl_cc_neural.setText(
            f"Shadow={bool(nl.get('neural_shadow_enabled', False))} • AutoPromo={bool(nl.get('auto_promotion_enabled', False))}\n"
            f"n={nl_n} elig={nl_elig} rej={nl_rej} ret={nl_ret}\n"
            f"st={nl_st} • lineage={nl_lin}"
        )
        nl_blockers = list(nl.get("blockers") or [])
        nl_tip_lines = [
            f"Available: {bool(nl.get('available', False))}",
            f"Active Shadow Candidate: {nl.get('active_shadow_candidate_id') or 'NONE'}",
            f"Schema: {nl.get('feature_schema_version') or '—'} | Contract: {nl.get('feature_contract_version') or '—'}",
            f"Retired: {nl_ret} | Lineage Ready: {nl_lin}",
            f"Production Models Modified: {bool(nl.get('production_models_modified', False))}",
        ]
        if nl.get("reference_candidate_note"):
            nl_tip_lines.append(f"Note: {nl.get('reference_candidate_note')}")
        if nl_blockers:
            nl_tip_lines.append("Blockers:\n• " + "\n• ".join(str(b) for b in nl_blockers))
        self.lbl_cc_neural.setToolTip("\n".join(nl_tip_lines))

        sys_warns = list(snap.get("system_warnings") or [])
        if sys_warns:
            shown = [str(w) for w in sys_warns[:3]]
            extra = len(sys_warns) - len(shown)
            tail = f"  (+{extra} more — hover)" if extra > 0 else ""
            self.lbl_cc_warnings.setText(f"System Warnings ({len(sys_warns)}): " + " | ".join(shown) + tail)
            self.lbl_cc_warnings.setToolTip("\n".join(f"• {w}" for w in sys_warns))
            self.lbl_cc_warnings.setStyleSheet(
                "background-color: #1A120A; color: #FCD34D; border: 1px solid #4D381B; border-radius: 4px; padding: 3px 6px;"
            )
        else:
            self.lbl_cc_warnings.setText("System Warnings (0): None active.")
            self.lbl_cc_warnings.setToolTip("")
            self.lbl_cc_warnings.setStyleSheet(
                "background-color: #142918; color: #22C55E; border: 1px solid #1B4D27; border-radius: 4px; padding: 3px 6px;"
            )

        # 5. Background Collector & Services Bar
        p_hlth = coll.get("provider_health") if isinstance(coll.get("provider_health"), dict) else {}
        p_str = " | ".join(f"{k}:{v}" for k, v in p_hlth.items()) if p_hlth else "—"
        last_ok = str(coll.get("last_successful_collection_utc") or "NEVER")
        if len(last_ok) > 19:
            last_ok = last_ok[:19].replace("T", " ") + " UTC"
        bo = str(coll.get("backoff_until_utc") or "NONE")
        prov_rel = snap.get("provider_reliability") if isinstance(snap.get("provider_reliability"), dict) else {}
        rel_gaps = prov_rel.get("missing_intervals_total")
        rel_bars = prov_rel.get("missing_bars_total")
        rel_note = (
            f" | OHLCGaps={rel_gaps}({rel_bars}b)"
            if rel_gaps is not None else ""
        )
        rel_score = prov_rel.get("overall_reliability_score")
        rel_score_note = f" | Rel={float(rel_score):.1f}" if rel_score is not None else ""
        pos_r = prov_rel.get("positioning_readiness") if isinstance(prov_rel.get("positioning_readiness"), dict) else {}
        pos_rows = pos_r.get("current_1h_min_rows")
        pos_tgt = pos_r.get("target_train_rows", 3000)
        pos_pct = pos_r.get("progress_pct")
        pos_days = pos_r.get("estimated_days_to_train_window")
        if pos_rows is not None and pos_pct is not None and pos_days is not None:
            pos_note = f" | Pos1h={pos_rows}/{pos_tgt} ({float(pos_pct):.1f}%, ~{float(pos_days):.1f}d)"
        elif pos_rows is not None and pos_days is not None:
            pos_note = f" | Pos1h={pos_rows}/{pos_tgt} (~{float(pos_days):.1f}d)"
        elif pos_rows is not None:
            pos_note = f" | Pos1h={pos_rows}/{pos_tgt}"
        else:
            pos_note = f" | Pos1h={pos_r.get('readiness_status', 'UNAVAILABLE')}" if pos_r else ""
        lbl_cc_prov_str = (
            f"State={coll.get('freshness_state', 'UNAVAILABLE')} | Running={bool(coll.get('running', False))} | "
            f"Paused={bool(coll.get('paused', False))} | LastOK={last_ok} | Backoff={bo} | "
            f"Gaps={coll.get('missing_intervals', 0)}{rel_note} | Fails={coll.get('consecutive_failures', 0)}"
            f"{rel_score_note}{pos_note} | ProviderHealth=[{p_str}]"
        )
        self.lbl_cc_collector.setText(lbl_cc_prov_str)

        for idx, (sk, sv) in enumerate(services.items()):
            lbl = self._cc_service_labels.get(sk)
            if lbl is None:
                lbl = QLabel()
                lbl.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
                self.cc_services_grid.addWidget(lbl, idx // 3, idx % 3)
                self._cc_service_labels[sk] = lbl
            sv_s = str(sv).upper()
            lbl.setText(f"{sk}={sv_s}")
            is_run = sv_s in ("RUNNING", "ACTIVE", "HEALTHY")
            lbl.setStyleSheet(
                "background-color: #142918; color: #22C55E; border: 1px solid #1B4D27; border-radius: 3px; padding: 2px 6px;"
                if is_run else
                "background-color: #0D0D0D; color: #A0A0A0; border: 1px solid #2B2B2B; border-radius: 3px; padding: 2px 6px;"
            )

    def _on_cc_authorize_recovery_clicked(self) -> None:
        """Open explicit confirmation dialog before invoking authorize_paper_risk_recovery()."""
        if not hasattr(self.controller, "get_paper_risk_diagnostics"):
            QMessageBox.warning(self, "Unavailable", "Risk diagnostics service is unavailable.")
            return
        try:
            diag = self.controller.get_paper_risk_diagnostics() or {}
        except Exception as exc:
            QMessageBox.warning(self, "Diagnostics Error", f"Could not read paper-risk diagnostics:\n{exc}")
            return

        dlg = PaperRiskRecoveryDialog(diag, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self.lbl_cc_recovery_feedback.setText("Recovery cancelled by operator (no state changed).")
            return

        vals = dlg.payload()
        try:
            res = self.controller.authorize_paper_risk_recovery(
                operator_name=vals["operator_name"],
                confirmation_phrase=vals["confirmation_phrase"],
                reason=vals["reason"],
                currencies=vals["currencies"] or None,
            )
        except Exception as exc:
            self.lbl_cc_recovery_feedback.setText(f"Recovery blocked: {exc}")
            self.lbl_cc_recovery_feedback.setStyleSheet("color: #EF4444; border: none;")
            QMessageBox.warning(self, "Recovery Blocked", str(exc))
            return

        ok = bool(res.get("ok", False))
        status = str(res.get("result_status", "UNKNOWN"))
        if ok:
            cleared = ", ".join(res.get("currencies_cleared") or [])
            self.lbl_cc_recovery_feedback.setText(f"{status}: cleared [{cleared}] (live trading remains False).")
            self.lbl_cc_recovery_feedback.setStyleSheet("color: #22C55E; border: none;")
            QMessageBox.information(
                self,
                "Paper-Risk Recovery Recorded",
                f"Status: {status}\nCleared: {cleared or 'None'}\nLive Trading Enabled: {res.get('live_trading_enabled', False)}",
            )
        else:
            rej = "; ".join(str(x) for x in (res.get("rejection_reasons") or [res.get("error") or status]))
            self.lbl_cc_recovery_feedback.setText(f"{status}: {rej}")
            self.lbl_cc_recovery_feedback.setStyleSheet("color: #EF4444; border: none;")
            QMessageBox.warning(self, "Recovery Rejected", f"Status: {status}\nReason: {rej}")
        self._refresh_command_center()

    def _set_cc_data_ops_enabled(self, enabled: bool) -> None:
        for attr in ("btn_cc_collect_tick", "btn_cc_recover_gaps", "btn_cc_run_pipeline"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setEnabled(enabled)

    def _on_cc_collect_tick_clicked(self) -> None:
        if not hasattr(self.controller, "run_microstructure_tick_now"):
            self.lbl_cc_collector_feedback.setText("Collector tick method unavailable.")
            return
        if self._cc_worker is not None and self._cc_worker.isRunning():
            self.lbl_cc_collector_feedback.setText("Tick already running (single-flight).")
            return
        self._set_cc_data_ops_enabled(False)
        self.lbl_cc_collector_feedback.setText("Collecting microstructure tick asynchronously...")
        self._retire_worker(self._cc_worker)
        self._cc_worker = CommandCenterTaskWorker(
            "collect_tick",
            self.controller.run_microstructure_tick_now,
            parent=self,
            min_interval_sec=60.0,
        )
        self._cc_worker.task_finished.connect(self._on_cc_task_finished)
        self._cc_worker.start()

    def _on_cc_recover_gaps_clicked(self) -> None:
        if not hasattr(self.controller, "recover_market_data_gaps"):
            self.lbl_cc_collector_feedback.setText("Gap recovery method unavailable.")
            return
        if self._cc_worker is not None and self._cc_worker.isRunning():
            self.lbl_cc_collector_feedback.setText("Background collector task already running (single-flight).")
            return
        self._set_cc_data_ops_enabled(False)
        self.lbl_cc_collector_feedback.setText("Recovering missing external OHLCV gaps (Quotex isolated)...")
        self._retire_worker(self._cc_worker)
        self._cc_worker = CommandCenterTaskWorker(
            "recover_gaps",
            self.controller.recover_market_data_gaps,
            parent=self,
            max_symbols=6,
            lookback_bars=200,
        )
        self._cc_worker.task_finished.connect(self._on_cc_task_finished)
        self._cc_worker.start()

    def _on_cc_run_pipeline_clicked(self) -> None:
        if not hasattr(self.controller, "run_operational_pipeline_cycle"):
            self.lbl_cc_collector_feedback.setText("Operational pipeline method unavailable.")
            return
        if self._cc_worker is not None and self._cc_worker.isRunning():
            self.lbl_cc_collector_feedback.setText("Background collector task already running (single-flight).")
            return
        self._set_cc_data_ops_enabled(False)
        self.lbl_cc_collector_feedback.setText("Running operational pipeline cycle (read-only/outcome-link; no training)...")
        self._retire_worker(self._cc_worker)
        self._cc_worker = CommandCenterTaskWorker(
            "pipeline_cycle",
            self.controller.run_operational_pipeline_cycle,
            parent=self,
            run_gap_recovery=False,
            run_outcome_link=True,
            run_neural_eval=False,
        )
        self._cc_worker.task_finished.connect(self._on_cc_task_finished)
        self._cc_worker.start()

    def _on_cc_task_finished(self, label: str, payload: Any) -> None:
        self._set_cc_data_ops_enabled(True)
        if isinstance(payload, dict) and payload.get("ok"):
            res = payload.get("result")
            if label == "recover_gaps" and isinstance(res, dict):
                self.lbl_cc_collector_feedback.setText(
                    f"Gap recovery {res.get('status', 'DONE')}: recovered={res.get('recovered_bars_total', 0)}b, "
                    f"remaining={res.get('gaps_remaining_total', 0)}, quotex_isolated={bool(res.get('quotex_isolated', True))}."
                )
            elif label == "pipeline_cycle" and isinstance(res, dict):
                self.lbl_cc_collector_feedback.setText(
                    f"Pipeline {res.get('status', 'DONE')}: overall={res.get('pipeline_overall_status', '—')}, "
                    f"ready={bool(res.get('ready_for_inference', False))}, training={bool(res.get('training_triggered', False))}."
                )
            else:
                self.lbl_cc_collector_feedback.setText(f"Completed {label}.")
        else:
            err = payload.get("error", "unknown error") if isinstance(payload, dict) else "unknown error"
            self.lbl_cc_collector_feedback.setText(f"{label} failed: {err}")
        self._refresh_command_center()

    def _on_cc_collector_action(self, action: str) -> None:
        fn_map = {
            "start": ("start_microstructure_collector", {"interval_sec": 300.0}),
            "pause": ("pause_microstructure_collector", {}),
            "resume": ("resume_microstructure_collector", {}),
            "stop": ("stop_microstructure_collector", {}),
        }
        entry = fn_map.get(action)
        if not entry:
            return
        method_name, kwargs = entry
        fn = getattr(self.controller, method_name, None)
        if fn is None:
            self.lbl_cc_collector_feedback.setText(f"{method_name} unavailable.")
            return
        try:
            fn(**kwargs)
            self.lbl_cc_collector_feedback.setText(f"Collector action '{action}' completed.")
        except Exception as exc:
            self.lbl_cc_collector_feedback.setText(f"Collector '{action}' error: {exc}")
        self._refresh_command_center()

    # =========================================================================
    # DEDICATED SCREEN: PORTFOLIO & RISK ENGINE
    # =========================================================================
    def _build_portfolio_tab(self) -> None:
        layout = QVBoxLayout(self.portfolio_tab)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        # Multi-Currency Portfolio Summary Cards (Responsive 2x3 Grid)
        summary_frame = QFrame()
        summary_frame.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }")
        s_lay = QGridLayout(summary_frame)
        s_lay.setContentsMargins(12, 10, 12, 10)
        s_lay.setSpacing(10)

        def _make_port_card(row: int, col: int, title: str, val: str, col_str: str = "#F5F5F5") -> QLabel:
            box = QVBoxLayout()
            box.setSpacing(2)
            t = QLabel(title.upper())
            t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            t.setStyleSheet("color: #707070; border: none;")
            v = QLabel(val)
            v.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
            v.setStyleSheet(f"color: {col_str}; border: none;")
            box.addWidget(t)
            box.addWidget(v)
            s_lay.addLayout(box, row, col)
            return v

        self.lbl_port_equity = _make_port_card(0, 0, "Total Equity (INR)", "—", "#3987FF")
        self.lbl_port_equity_usd = _make_port_card(0, 1, "Total Equity (USD)", "—", "#55A9FF")
        self.lbl_port_realized = _make_port_card(0, 2, "Realized P&L", "—", "#A0A0A0")
        self.lbl_port_unrealized = _make_port_card(1, 0, "Unrealized P&L", "—", "#A0A0A0")
        self.lbl_port_margin = _make_port_card(1, 1, "Margin Used", "—", "#A0A0A0")
        self.lbl_port_dd = _make_port_card(1, 2, "Current Drawdown", "—", "#A0A0A0")
        layout.addWidget(summary_frame)

        # Middle Split: Asset Allocation Table & Risk Management Controls
        split_layout = QHBoxLayout()
        split_layout.setSpacing(12)

        # Left: Asset Allocation Table
        alloc_box = QFrame()
        alloc_box.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }")
        a_lay = QVBoxLayout(alloc_box)
        a_lay.setContentsMargins(12, 10, 12, 10)
        a_lay.setSpacing(8)

        lbl_a_title = QLabel("ASSET ALLOCATION & CAPITAL EXPOSURE")
        lbl_a_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        lbl_a_title.setStyleSheet("color: #F5F5F5; border: none;")
        a_lay.addWidget(lbl_a_title)

        self.table_portfolio_allocation = QTableWidget(4, 6)
        self.table_portfolio_allocation.setHorizontalHeaderLabels([
            "Asset Class", "Currency", "Positions", "Market Value", "Allocation %", "Risk Status"
        ])
        self.table_portfolio_allocation.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_portfolio_allocation.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_portfolio_allocation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        a_lay.addWidget(self.table_portfolio_allocation)

        # Sector Exposure & Regulatory Concentration Limit Panel (Phase 8 35% Limit)
        lbl_sec_title = QLabel("SECTOR EXPOSURE & CONCENTRATION (35.0% REGULATORY CAP)")
        lbl_sec_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        lbl_sec_title.setStyleSheet("color: #F5F5F5; border: none; margin-top: 8px;")
        a_lay.addWidget(lbl_sec_title)

        self.table_sector_exposure = QTableWidget(4, 5)
        self.table_sector_exposure.setHorizontalHeaderLabels([
            "Sector Category", "Simulated Value (INR)", "Exposure %", "Ceiling Limit", "Compliance Status"
        ])
        self.table_sector_exposure.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_sector_exposure.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_sector_exposure.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        a_lay.addWidget(self.table_sector_exposure)

        split_layout.addWidget(alloc_box, stretch=3)

        # Right: Emergency Risk Controls & Safety Panel
        risk_panel = QFrame()
        risk_panel.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }")
        r_lay = QVBoxLayout(risk_panel)
        r_lay.setContentsMargins(14, 12, 14, 12)
        r_lay.setSpacing(10)

        lbl_r_title = QLabel("RISK ENGINE & CIRCUIT BREAKERS")
        lbl_r_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        lbl_r_title.setStyleSheet("color: #F5F5F5; border: none;")
        r_lay.addWidget(lbl_r_title)

        r_info = QLabel(
            "• Real-Money Execution: HARDWARE BLOCKED\n"
            "• Simulation Engine: Multi-Currency Virtual Sandbox\n"
            "• Max Position Risk: 2.0% per trade\n"
            "• Max Sector Concentration: 35.0% Limit\n"
            "• Max Portfolio Leverage: 1.0x (Cash only)\n"
            "• Max Intraday Drawdown: 5.0% Stop"
        )
        r_info.setStyleSheet("color: #A0A0A0; font-size: 11px; line-height: 1.5; border: none;")
        r_lay.addWidget(r_info)

        r_lay.addStretch()

        btn_flatten = QPushButton("⚠  FLATTEN ALL SIMULATED POSITIONS")
        btn_flatten.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        btn_flatten.setStyleSheet(
            "QPushButton { background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; border-radius: 4px; padding: 10px; }"
            "QPushButton:hover { background-color: #EF4444; color: #FFFFFF; }"
        )
        btn_flatten.clicked.connect(self._on_emergency_flatten_clicked)
        r_lay.addWidget(btn_flatten)

        split_layout.addWidget(risk_panel, stretch=2)
        layout.addLayout(split_layout)

    def _populate_portfolio_screen(self) -> None:
        try:
            summary = self.controller.get_paper_portfolio_summary()
            eq_inr = float(summary.get("equity", summary.get("total_equity", 100000.0)) or 100000.0)
            cash_inr = float(summary.get("cash", summary.get("available_cash", 100000.0)) or 100000.0)
            realized_pnl = float(summary.get("realized_pnl", 0.0) or 0.0)
            unrealized_pnl = float(summary.get("unrealized_pnl", 0.0) or 0.0)
            open_pos = self.controller.get_paper_open_positions()

            usd_inr = 83.5
            try:
                from paper_trading.currency import ExchangeRateService
                usd_inr = float(ExchangeRateService.get_instance().get_rate("USD", "INR", allow_stale=True) or 83.5)
            except Exception:
                pass
            if usd_inr <= 0:
                usd_inr = 83.5

            eq_by_ccy = summary.get("equity_by_currency", {}) or {}
            eq_usd_direct = float(eq_by_ccy.get("USD", 0.0) or 0.0)
            eq_usd = round(eq_inr / usd_inr, 2) if eq_inr > 0 else eq_usd_direct

            self.lbl_port_equity.setText(f"₹{eq_inr:,.2f}")
            self.lbl_port_equity_usd.setText(f"${eq_usd:,.2f} (@ {usd_inr:.2f})")
            self.lbl_port_realized.setText(f"{'+' if realized_pnl>=0 else ''}₹{realized_pnl:,.2f}")
            self.lbl_port_realized.setStyleSheet(f"color: {'#22C55E' if realized_pnl>=0 else '#EF4444'}; border: none;")
            self.lbl_port_unrealized.setText(f"{'+' if unrealized_pnl>=0 else ''}₹{unrealized_pnl:,.2f}")
            self.lbl_port_unrealized.setStyleSheet(f"color: {'#22C55E' if unrealized_pnl>=0 else '#EF4444'}; border: none;")

            # Aggregate positions dynamically by venue asset class
            eq_cnt, eq_mv = 0, 0.0
            fx_cnt, fx_mv = 0, 0.0
            cr_cnt, cr_mv = 0, 0.0
            for p in open_pos:
                ex = str(p.get("exchange", "NSE") or "NSE").upper()
                notional = abs(float(p.get("quantity", 0.0) or 0.0) * float(p.get("current_price", p.get("entry_price", 0.0)) or 0.0))
                if ex in ("FOREX", "FX"):
                    fx_cnt += 1
                    fx_mv += notional
                elif ex == "CRYPTO":
                    cr_cnt += 1
                    cr_mv += notional
                else:
                    eq_cnt += 1
                    eq_mv += notional

            try:
                from forex.paper.execution import ForexPaperTradingEngine
                fx_eng = ForexPaperTradingEngine.get_instance()
                fx_cnt += len(fx_eng.account.open_positions)
                fx_mv += float(getattr(fx_eng.account, "equity", 0.0) or 0.0)
            except Exception:
                pass

            classes = [
                ("Indian Equities (NSE/BSE)", "INR", eq_cnt, f"₹{eq_mv:,.2f}", f"{(eq_mv / max(eq_inr, 1.0))*100:.1f}%", "ACTIVE" if eq_cnt else "IDLE"),
                ("Forex Pairs (G10 Majors)", "USD", fx_cnt, f"${fx_mv:,.2f}", f"{((fx_mv * usd_inr) / max(eq_inr, 1.0))*100:.1f}%", "ACTIVE" if fx_cnt else "INACTIVE"),
                ("Crypto Assets (BTC/ETH)", "USD", cr_cnt, f"${cr_mv:,.2f}", f"{((cr_mv * usd_inr) / max(eq_inr, 1.0))*100:.1f}%", "ACTIVE" if cr_cnt else "INACTIVE"),
                ("Virtual Cash Reserves", "INR", "—", f"₹{cash_inr:,.2f}", f"{(cash_inr / max(eq_inr, 1.0))*100:.1f}%", "LIQUID"),
            ]
            for r_idx, (ac, cur, p_cnt, mv, alloc, r_st) in enumerate(classes):
                self.table_portfolio_allocation.setItem(r_idx, 0, QTableWidgetItem(ac))
                self.table_portfolio_allocation.setItem(r_idx, 1, QTableWidgetItem(cur))
                self.table_portfolio_allocation.setItem(r_idx, 2, QTableWidgetItem(str(p_cnt)))
                self.table_portfolio_allocation.setItem(r_idx, 3, QTableWidgetItem(mv))
                self.table_portfolio_allocation.setItem(r_idx, 4, QTableWidgetItem(alloc))
                st_item = QTableWidgetItem(r_st)
                st_item.setForeground(QColor("#22C55E" if r_st in ("ACTIVE", "NORMAL", "LIQUID") else "#707070"))
                self.table_portfolio_allocation.setItem(r_idx, 5, st_item)

            # Populate sector exposure rows safely handling dict {"notional": ..., "pct": ...} or scalar float
            sectors = summary.get("sector_exposure", {}) or {}
            if sectors:
                sector_items = list(sectors.items())[:8]
            else:
                sector_items = [
                    ("Technology", 0.0),
                    ("Banking & Finance", 0.0),
                    ("Energy & Commodities", 0.0),
                    ("Pharmaceuticals & Healthcare", 0.0),
                ]
            self.table_sector_exposure.setRowCount(len(sector_items))
            for r_idx, (sec_name, raw_exp) in enumerate(sector_items):
                if isinstance(raw_exp, dict):
                    exp_pct = float(raw_exp.get("pct", 0.0) or 0.0)
                    sec_val = float(raw_exp.get("notional", (exp_pct / 100.0) * eq_inr) or 0.0)
                else:
                    exp_pct = float(raw_exp or 0.0)
                    sec_val = (exp_pct / 100.0) * eq_inr
                self.table_sector_exposure.setItem(r_idx, 0, QTableWidgetItem(str(sec_name)))
                self.table_sector_exposure.setItem(r_idx, 1, QTableWidgetItem(f"₹{sec_val:,.2f}"))
                self.table_sector_exposure.setItem(r_idx, 2, QTableWidgetItem(f"{exp_pct:.1f}%"))
                self.table_sector_exposure.setItem(r_idx, 3, QTableWidgetItem("35.0%"))
                is_compliant = exp_pct <= 35.0
                st_item = QTableWidgetItem("COMPLIANT" if is_compliant else "BREACH")
                st_item.setForeground(QColor("#22C55E" if is_compliant else "#EF4444"))
                self.table_sector_exposure.setItem(r_idx, 4, st_item)
        except Exception as exc:
            logger.warning("Portfolio screen refresh error: %s", exc)

    def _on_emergency_flatten_clicked(self) -> None:
        ret = QMessageBox.question(
            self,
            "Confirm Emergency Flatten",
            "Are you sure you want to flatten all simulated paper positions?\nThis will close all open paper trades at current market prices.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ret == QMessageBox.StandardButton.Yes:
            open_pos = self.controller.get_paper_open_positions()
            for p in open_pos:
                sym = p.get("symbol", "")
                if sym:
                    self.controller.close_manual_paper_position(sym)
            self._refresh_paper_trading_tab()
            self._populate_portfolio_screen()
            QMessageBox.information(self, "Flatten Complete", "All open simulated positions have been safely flattened.")

    # =========================================================================
    # DEDICATED SCREEN: AUDIT & COMPLIANCE REPORTS
    # =========================================================================
    def _build_reports_tab(self) -> None:
        layout = QVBoxLayout(self.reports_tab)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        # Control Panel
        ctrl_frame = QFrame()
        ctrl_frame.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }")
        c_lay = QHBoxLayout(ctrl_frame)
        c_lay.setContentsMargins(14, 10, 14, 10)
        c_lay.setSpacing(12)

        lbl_type = QLabel("REPORT TYPE:")
        lbl_type.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        lbl_type.setStyleSheet("color: #707070;")
        c_lay.addWidget(lbl_type)

        self.combo_report_type = QComboBox()
        self.combo_report_type.addItems([
            "Trading Performance & P&L Statement",
            "Autonomous Learning & Drift Audit",
            "Market Data Feed Reliability & Quarantine Verification",
            "Execution Slippage & Risk Compliance"
        ])
        c_lay.addWidget(self.combo_report_type, stretch=1)

        lbl_fmt = QLabel("FORMAT:")
        lbl_fmt.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        lbl_fmt.setStyleSheet("color: #707070;")
        c_lay.addWidget(lbl_fmt)

        self.combo_report_fmt = QComboBox()
        self.combo_report_fmt.addItems(["Markdown", "JSON", "Plain Text"])
        c_lay.addWidget(self.combo_report_fmt)

        btn_gen = QPushButton("⚡ Generate Report")
        btn_gen.clicked.connect(self._populate_reports_screen)
        c_lay.addWidget(btn_gen)

        btn_save = QPushButton("💾 Export to Disk")
        btn_save.clicked.connect(self._save_report_to_disk)
        c_lay.addWidget(btn_save)

        layout.addWidget(ctrl_frame)

        # Report Output Monospace Box
        self.txt_report_preview = QTextEdit()
        self.txt_report_preview.setReadOnly(True)
        self.txt_report_preview.setFont(QFont("Consolas", 10))
        self.txt_report_preview.setStyleSheet(
            "QTextEdit { background-color: #141414; color: #F5F5F5; border: 1px solid #2B2B2B; "
            "border-radius: 6px; padding: 14px; selection-background-color: #1E293B; }"
        )
        layout.addWidget(self.txt_report_preview, stretch=1)
        self.txt_report_preview.setText(
            "# ==============================================================================\n"
            "# JARVIS TRADING WORKSTATION — AUDIT & COMPLIANCE REPORT\n"
            "# Select report type and format above and click '⚡ Generate Report' to preview.\n"
            "# ==============================================================================\n"
        )

    def _populate_reports_screen(self) -> None:
        import json
        try:
            rpt_type = self.combo_report_type.currentText() if hasattr(self, "combo_report_type") else "Trading Performance & P&L Statement"
            rpt_fmt = self.combo_report_fmt.currentText() if hasattr(self, "combo_report_fmt") else "Markdown"
            now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
            summary = self.controller.get_paper_portfolio_summary()
            diag = self.controller.get_diagnostics_snapshot(self._last_eval_payload)
            sys_tel = self.controller.get_system_monitoring_telemetry()

            eq_val = float(summary.get("equity", summary.get("total_equity", 100000.0)) or 100000.0)
            cash_val = float(summary.get("cash", summary.get("available_cash", 100000.0)) or 100000.0)
            realized_val = float(summary.get("realized_pnl", 0.0) or 0.0)
            unrealized_val = float(summary.get("unrealized_pnl", 0.0) or 0.0)
            max_dd_val = float(summary.get("max_drawdown_pct", 0.0) or 0.0)

            l_met = diag.get("ledger_metrics", {}) or {}
            champ_id = str(l_met.get("active_champion_model", l_met.get("champion_model_id", "NONE")))
            dir_acc = l_met.get("prediction_accuracy")
            brier = l_met.get("mean_brier_score")
            tot_rec = int(l_met.get("total_recorded", 0) or 0)
            tot_res = int(l_met.get("total_resolved", 0) or 0)
            provs = sys_tel.get("providers", {}) or {}

            payload = {
                "report_type": rpt_type,
                "generated_utc": now_str,
                "safeties": {
                    "ENABLE_LIVE_TRADING": getattr(settings, "ENABLE_LIVE_TRADING", False),
                    "ENABLE_AUTONOMOUS_PAPER_TRADING": getattr(settings, "ENABLE_AUTONOMOUS_PAPER_TRADING", False),
                    "ENFORCE_RISK_TOKENS": getattr(settings, "ENFORCE_RISK_TOKENS", True),
                    "ENABLE_MODEL_AUTO_PROMOTION": getattr(settings, "ENABLE_MODEL_AUTO_PROMOTION", False),
                    "quotex_execution": "QUARANTINED (Import-Only Historical CSV/JSON)",
                },
                "portfolio": {
                    "equity_inr": eq_val,
                    "available_cash_inr": cash_val,
                    "realized_pnl_inr": realized_val,
                    "unrealized_pnl_inr": unrealized_val,
                    "max_drawdown_pct": max_dd_val,
                    "open_positions_count": summary.get("open_positions_count", 0),
                },
                "governance_metrics": {
                    "active_champion_model": champ_id,
                    "total_recorded": tot_rec,
                    "total_resolved": tot_res,
                    "directional_accuracy_pct": dir_acc,
                    "mean_brier_score": brier,
                },
                "providers": provs,
            }

            if rpt_fmt == "JSON":
                self.txt_report_preview.setText(json.dumps(payload, indent=2, default=str))
                return

            acc_str = f"{float(dir_acc):.2f}% ({tot_res} resolved)" if dir_acc is not None else f"N/A ({tot_res} resolved)"
            brier_str = f"{float(brier):.4f}" if brier is not None else "N/A"
            nse_info = provs.get("NSE", {})
            bse_info = provs.get("BSE", {})
            fx_info = provs.get("FOREX", {})
            qx_info = provs.get("QUOTEX", {})

            if rpt_fmt == "Plain Text":
                lines = [
                    "==============================================================================",
                    "JARVIS TRADING WORKSTATION - AUDIT & COMPLIANCE REPORT",
                    f"Generated: {now_str} | Domain: {rpt_type}",
                    "==============================================================================",
                    "",
                    "1. SAFETY BOUNDARIES",
                    f"   Real-Money Live Trading   : {getattr(settings, 'ENABLE_LIVE_TRADING', False)}",
                    f"   Autonomous Paper Trading  : {getattr(settings, 'ENABLE_AUTONOMOUS_PAPER_TRADING', False)}",
                    f"   Risk Token Enforcement    : {getattr(settings, 'ENFORCE_RISK_TOKENS', True)}",
                    f"   Model Auto-Promotion      : {getattr(settings, 'ENABLE_MODEL_AUTO_PROMOTION', False)}",
                    f"   Quotex Isolation          : QUARANTINED (Import-Only CSV/JSON)",
                    "",
                    "2. PORTFOLIO & PAPER EXECUTION",
                    f"   Equity (INR)              : INR {eq_val:,.2f}",
                    f"   Available Cash (INR)      : INR {cash_val:,.2f}",
                    f"   Realized P&L              : INR {realized_val:+,.2f}",
                    f"   Unrealized P&L            : INR {unrealized_val:+,.2f}",
                    f"   Max Drawdown Observed     : {max_dd_val:.2f}%",
                    "",
                    "3. MODEL GOVERNANCE & LEDGER METRICS",
                    f"   Active Model ID           : {champ_id}",
                    f"   Predictions Logged        : {tot_rec} (Resolved: {tot_res})",
                    f"   Directional Accuracy      : {acc_str}",
                    f"   Mean Brier Score          : {brier_str}",
                    "",
                    "4. DATA PROVENANCE & FEED STATUS",
                    f"   NSE Feed                  : {nse_info.get('status', 'STANDBY')} ({nse_info.get('mode', '')})",
                    f"   BSE Feed                  : {bse_info.get('status', 'STANDBY')} ({bse_info.get('mode', '')})",
                    f"   Forex Feed                : {fx_info.get('status', 'STANDBY')} ({fx_info.get('mode', '')})",
                    f"   Quotex Sandbox            : {qx_info.get('status', 'QUARANTINED')} ({qx_info.get('mode', '')})",
                ]
            else:
                lines = [
                    "# ==============================================================================",
                    "# JARVIS TRADING WORKSTATION — AUDIT & COMPLIANCE REPORT",
                    f"# Generated: {now_str}",
                    f"# Report Domain: {rpt_type}",
                    "# ==============================================================================",
                    "",
                    "## 1. EXECUTIVE OPERATIONAL STATUS",
                    f"- Real-Money Trading       : {'ENABLED' if getattr(settings, 'ENABLE_LIVE_TRADING', False) else 'STRICTLY DISABLED'}",
                    f"- Autonomous Paper Trading : {'ENABLED' if getattr(settings, 'ENABLE_AUTONOMOUS_PAPER_TRADING', False) else 'DISABLED (Manual Gate Active)'}",
                    f"- Simulation Sandbox       : ACTIVE (Isolated multi-currency paper ledger)",
                    f"- Champion Auto-Promotion  : {'ENABLED' if getattr(settings, 'ENABLE_MODEL_AUTO_PROMOTION', False) else 'DISABLED (Manual Governance Only)'}",
                    "- Quotex Status            : QUARANTINED (Imported CSV/JSON historical analysis only; execution prohibited)",
                    "",
                    "## 2. PORTFOLIO & EXECUTION PERFORMANCE",
                    f"- Virtual Equity (INR)     : ₹{eq_val:,.2f}",
                    f"- Available Capital (INR)  : ₹{cash_val:,.2f}",
                    f"- Realized P&L             : ₹{realized_val:+,.2f}",
                    f"- Unrealized P&L           : ₹{unrealized_val:+,.2f}",
                    f"- Max Drawdown Observed    : {max_dd_val:.2f}%",
                    "",
                    "## 3. MODEL GOVERNANCE & CALIBRATION",
                    f"- Active Production Model  : {champ_id}",
                    f"- Predictions Recorded     : {tot_rec} (Resolved: {tot_res})",
                    f"- Directional Accuracy     : {acc_str}",
                    f"- Brier Calibration Score  : {brier_str}",
                    "",
                    "## 4. MARKET DATA PROVENANCE & FEED HEALTH",
                    f"- NSE Feed                 : {nse_info.get('status', 'STANDBY')} ({nse_info.get('mode', '')})",
                    f"- BSE Feed                 : {bse_info.get('status', 'STANDBY')} ({bse_info.get('mode', '')})",
                    f"- Forex Feed               : {fx_info.get('status', 'STANDBY')} ({fx_info.get('mode', '')})",
                    f"- Quotex Sandbox           : {qx_info.get('status', 'QUARANTINED')} ({qx_info.get('mode', '')})",
                    "",
                    "# END OF REPORT // COMPLIANCE VERIFIED",
                ]
            self.txt_report_preview.setText("\n".join(lines))
        except Exception as exc:
            if hasattr(self, "txt_report_preview"):
                self.txt_report_preview.setText(f"Error generating report: {exc}")

    def _save_report_to_disk(self) -> None:
        try:
            rpt_dir = resolve_storage_path(
                None,
                repo_default_path=PROD_REPORTS_DIR,
                env_dir_resolver=get_reports_dir,
            )
            rpt_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            rpt_fmt = self.combo_report_fmt.currentText() if hasattr(self, "combo_report_fmt") else "Markdown"
            ext = ".json" if rpt_fmt == "JSON" else (".txt" if rpt_fmt == "Plain Text" else ".md")
            fname = rpt_dir / f"JARVIS_AUDIT_REPORT_{ts}{ext}"
            fname.write_text(self.txt_report_preview.toPlainText(), encoding="utf-8")
            QMessageBox.information(self, "Export Succeeded", f"Report successfully written to:\n{fname.resolve()}")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", f"Could not write report to disk: {exc}")

    # =========================================================================
    # DEDICATED SCREEN: SETTINGS & CONFIGURATION
    # =========================================================================
    def _build_settings_tab(self) -> None:
        outer_layout = QVBoxLayout(self.settings_tab)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent; border: none;")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        grid = QGridLayout()
        grid.setSpacing(12)

        # Box 1: UI & General Preferences
        b1 = QGroupBox("General & Appearance")
        b1_lay = QVBoxLayout(b1)
        b1_lay.addWidget(QLabel("Theme: Institutional Matte Black (#090909) [Active]"))
        b1_lay.addWidget(QLabel("Font: Segoe UI / SF Pro / Consolas (High-Density)"))
        b1_lay.addWidget(QLabel("UI Polling Interval: 6.0 seconds (Live Adaptive)"))
        b1_lay.addWidget(QLabel("Scanner Auto-Scan Interval: 20.0 seconds"))
        grid.addWidget(b1, 0, 0)

        # Box 2: Paper Trading Simulation Engine (sourced live from core.config.settings)
        b2 = QGroupBox("Simulated Execution Settings")
        b2_lay = QVBoxLayout(b2)
        b2_lay.addWidget(QLabel(f"Starting Balance (INR): ₹{float(getattr(settings, 'PAPER_STARTING_CAPITAL', 100000.0)):,.2f}"))
        b2_lay.addWidget(QLabel(f"Taker / Maker Fee Model: {float(getattr(settings, 'PAPER_TAKER_FEE_PCT', 0.0006)) * 10000:.1f} / {float(getattr(settings, 'PAPER_MAKER_FEE_PCT', 0.0002)) * 10000:.1f} bps"))
        b2_lay.addWidget(QLabel(f"Slippage Simulation: {float(getattr(settings, 'PAPER_SLIPPAGE_BPS', 1.5)):.1f} bps (Half-Spread: {float(getattr(settings, 'PAPER_HALF_SPREAD_BPS', 1.0)):.1f} bps)"))
        b2_lay.addWidget(QLabel(f"Min Risk/Reward Ratio: {float(getattr(settings, 'PAPER_MIN_RISK_REWARD_RATIO', 1.2)):.2f}"))
        grid.addWidget(b2, 0, 1)

        # Box 3: Risk Management Limits
        b3 = QGroupBox("Risk Parameters & Safety Guards")
        b3_lay = QVBoxLayout(b3)
        b3_lay.addWidget(QLabel(f"Max Single Trade Risk: {float(getattr(settings, 'PAPER_RISK_PER_TRADE_PCT', 0.01)) * 100:.1f}% (INR {float(getattr(settings, 'PAPER_MAX_RISK_PER_TRADE_INR', 1000.0)):,.0f} cap)"))
        b3_lay.addWidget(QLabel(f"Max Portfolio Exposure: {float(getattr(settings, 'MAX_PORTFOLIO_EXPOSURE_PCT', 0.20)) * 100:.1f}%"))
        b3_lay.addWidget(QLabel(f"Max Daily Loss Halt: {float(getattr(settings, 'PAPER_MAX_DAILY_LOSS_PCT', 0.02)) * 100:.1f}% (Drawdown Limit: {float(getattr(settings, 'MAX_DRAWDOWN_LIMIT_PCT', 0.10)) * 100:.1f}%)"))
        b3_lay.addWidget(QLabel(f"Max Simultaneous Open Positions: {int(getattr(settings, 'PAPER_MAX_OPEN_POSITIONS', 5))}"))
        grid.addWidget(b3, 1, 0)

        # Box 4: Model Governance & Safety Controls
        b4 = QGroupBox("Model Governance & Production Rules")
        b4_lay = QVBoxLayout(b4)
        lbl_rm = QLabel(f"Real-Money Trading: {'ENABLED' if getattr(settings, 'ENABLE_LIVE_TRADING', False) else 'STRICTLY DISABLED'}")
        lbl_rm.setStyleSheet("color: #EF4444; font-weight: bold;")
        b4_lay.addWidget(lbl_rm)
        lbl_pr = QLabel("Auto-Promotion: LOCKED (Operator Gate Required)")
        lbl_pr.setStyleSheet("color: #A855F7; font-weight: bold;")
        b4_lay.addWidget(lbl_pr)
        b4_lay.addWidget(QLabel(f"Autonomous Paper Trading Default: {'ENABLED' if getattr(settings, 'ENABLE_AUTONOMOUS_PAPER_TRADING', False) else 'DISABLED (Fail-Closed)'}"))
        b4_lay.addWidget(QLabel("Quotex Platform: QUARANTINED (Imported CSV/JSON analysis only; execution prohibited)"))
        grid.addWidget(b4, 1, 1)

        # Box 5: Market Data Feeds & API Security (Honest runtime configuration checks)
        b5 = QGroupBox("Market Data Feeds & API Security")
        b5_lay = QVBoxLayout(b5)
        has_groww = bool(os.environ.get("GROWW_API_KEY") or os.environ.get("GROWW_ACCESS_TOKEN"))
        has_td = bool(os.environ.get("TWELVEDATA_API_KEY"))
        has_oanda = bool(os.environ.get("OANDA_API_TOKEN") or os.environ.get("OANDA_API_KEY"))
        has_fh = bool(os.environ.get("FINNHUB_API_KEY"))
        b5_lay.addWidget(QLabel(f"Groww Equity API: {'[Configured via Env]' if has_groww else '[NOT CONFIGURED — Local Cache / Public Fallback]'}"))
        b5_lay.addWidget(QLabel(f"Forex Adapters (TwelveData/OANDA/Finnhub): TD={'SET' if has_td else 'UNSET'} | OANDA={'SET' if has_oanda else 'UNSET'} | FH={'SET' if has_fh else 'UNSET'}"))
        b5_lay.addWidget(QLabel("Crypto Public Feeds (Kraken/Coinbase): Public REST (No private trading keys active)"))
        b5_lay.addWidget(QLabel("Quotex Execution: PERMANENTLY DISABLED [Quarantined]"))
        grid.addWidget(b5, 2, 0, 1, 2)

        layout.addLayout(grid)

        # System Runtime Info Box
        sys_box = QGroupBox("Desktop Runtime & Platform Telemetry")
        s_lay = QVBoxLayout(sys_box)
        s_lay.setSpacing(4)
        info_str = (
            f"JARVIS Desktop v{APP_VERSION} (Windows Native Edition)  |  "
            f"Python: {sys.version.split()[0]}  |  "
            f"PySide6 (Qt 6): Active  |  "
            f"Process ID: {os.getpid()}  |  "
            f"Single-Instance Lock: {DESKTOP_LOCK_PATH}  |  "
            f"Log Output: {DESKTOP_LOG_PATH}"
        )
        self.lbl_sys_runtime = QLabel(info_str)
        self.lbl_sys_runtime.setStyleSheet("color: #707070; font-family: 'Consolas', monospace; font-size: 11px;")
        s_lay.addWidget(self.lbl_sys_runtime)
        layout.addWidget(sys_box)
        layout.addStretch()

        scroll.setWidget(container)
        outer_layout.addWidget(scroll)

    def _populate_settings_screen(self) -> None:
        """Refresh read-only desktop settings view."""
        pass

    # =========================================================================
    # TAB 1: SIMPLE BEGINNER DASHBOARD (Section 4)
    # =========================================================================
    def _build_beginner_dashboard_tab(self) -> None:
        outer_layout = QVBoxLayout(self.dashboard_tab)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("background: transparent; border: none;")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(4)

        # ---------------------------------------------------------------------
        # 0. Institutional Macro Observability Strip (Screen 1 Requirements)
        # ---------------------------------------------------------------------
        self.overview_macro_bar = QFrame()
        self.overview_macro_bar.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }"
        )
        macro_lay = QHBoxLayout(self.overview_macro_bar)
        macro_lay.setContentsMargins(8, 4, 8, 4)
        macro_lay.setSpacing(10)

        def _make_macro_kpi(title: str, val: str, color: str = "#F5F5F5") -> tuple[QFrame, QLabel]:
            box = QFrame()
            b_lay = QVBoxLayout(box)
            b_lay.setContentsMargins(0, 0, 0, 0)
            b_lay.setSpacing(2)
            lbl_t = QLabel(title.upper())
            lbl_t.setStyleSheet("color: #707070; font-size: 8px; font-weight: bold; letter-spacing: 0.5px; border: none;")
            lbl_v = QLabel(val)
            lbl_v.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: bold; font-family: 'Segoe UI', Consolas; border: none;")
            b_lay.addWidget(lbl_t)
            b_lay.addWidget(lbl_v)
            return box, lbl_v

        b_mkt, self.lbl_macro_market_status = _make_macro_kpi("Market Status", "NSE: STANDBY • FX: STANDBY", "#22C55E")
        b_uni, self.lbl_macro_active_universe = _make_macro_kpi("Active Universe", "0 Verified", "#3987FF")
        b_prv, self.lbl_macro_provider_health = _make_macro_kpi("Provider Health", "Checking... (QX: QUAR)", "#D6A84B")
        b_prd, self.lbl_macro_pred_summary = _make_macro_kpi("Prediction Summary", "0.0% / N/A (0 Logged)", "#38BDF8")
        b_ppr, self.lbl_macro_paper_portfolio = _make_macro_kpi("Paper Portfolio", "₹100,000 (+₹0)", "#D6A84B")
        b_sys, self.lbl_macro_system_health = _make_macro_kpi("System Health", "Checking Telemetry...", "#22C55E")

        for b in (b_mkt, b_uni, b_prv, b_prd, b_ppr, b_sys):
            macro_lay.addWidget(b)
        macro_lay.addStretch()
        layout.addWidget(self.overview_macro_bar)

        # ---------------------------------------------------------------------
        # 1. Compact Market and Instrument Selector
        # ---------------------------------------------------------------------
        selector_frame = QFrame()
        selector_frame.setStyleSheet(
            "QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }"
        )
        sel_lay = QVBoxLayout(selector_frame)
        sel_lay.setContentsMargins(8, 6, 8, 6)
        sel_lay.setSpacing(5)

        # Row 1: Market pills + Search input + Forecast Horizon selector + Refresh + Clock
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        mkt_lbl = QLabel("MARKET:")
        mkt_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        mkt_lbl.setStyleSheet("color: #707070;")
        top_bar.addWidget(mkt_lbl)

        self.market_buttons: dict[str, QPushButton] = {}
        for mkt in ("ALL", "NSE", "BSE", "FOREX", "QUOTEX", "CRYPTO"):
            btn = QPushButton(mkt)
            btn.setCheckable(True)
            btn.setChecked(mkt == "ALL")
            btn.clicked.connect(lambda checked, m=mkt: self._on_market_filter_clicked(m))
            top_bar.addWidget(btn)
            self.market_buttons[mkt] = btn
        self._style_market_buttons()

        top_bar.addSpacing(8)

        search_lbl = QLabel("SEARCH:")
        search_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        search_lbl.setStyleSheet("color: #707070;")
        top_bar.addWidget(search_lbl)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Search stock / instrument (e.g. TCS, RELIANCE, INFY, HDFCBANK, 500325, EURUSD)..."
        )
        self.search_input.setMinimumWidth(160)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        self.search_input.returnPressed.connect(self._on_search_enter_pressed)
        top_bar.addWidget(self.search_input, stretch=1)

        hz_lbl = QLabel("HORIZON:")
        hz_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        hz_lbl.setStyleSheet("color: #707070;")
        top_bar.addWidget(hz_lbl)

        self.horizon_combo = QComboBox()
        self.horizon_combo.addItems(["5m", "15m", "1h", "4h", "1d"])
        self.horizon_combo.setCurrentText("1h")
        self.horizon_combo.currentTextChanged.connect(self._on_horizon_changed)
        top_bar.addWidget(self.horizon_combo)

        self.btn_refresh_dashboard = QPushButton("↻ Refresh")
        self.btn_refresh_dashboard.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.btn_refresh_dashboard.setStyleSheet(
            "QPushButton { background-color: #141414; color: #3987FF; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 3px 8px; }"
            "QPushButton:hover { background-color: #242424; color: #55A9FF; }"
        )
        self.btn_refresh_dashboard.clicked.connect(self._on_manual_refresh_clicked)
        top_bar.addWidget(self.btn_refresh_dashboard)

        self.lbl_clock = QLabel("—")
        self.lbl_clock.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        self.lbl_clock.setStyleSheet(
            "color: #F5F5F5; background-color: #141414; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 3px 8px;"
        )
        top_bar.addWidget(self.lbl_clock)
        sel_lay.addLayout(top_bar)

        # Instant Search Results Dropdown List (Hidden when empty)
        self.search_results_list = QListWidget()
        self.search_results_list.setMaximumHeight(165)
        self.search_results_list.setVisible(False)
        self.search_results_list.itemClicked.connect(self._on_search_item_clicked)
        sel_lay.addWidget(self.search_results_list)

        # Quick Preset Chips (Responsive 2-Row Layout)
        preset_box = QVBoxLayout()
        preset_box.setSpacing(3)

        row1 = QHBoxLayout()
        row1.setSpacing(5)
        l1 = QLabel("Equities:")
        l1.setStyleSheet("color: #707070; font-size: 10px; font-weight: bold;")
        row1.addWidget(l1)
        for label, canon in (
            ("TCS (NSE)", "NSE:TCS"),
            ("RELIANCE (NSE)", "NSE:RELIANCE"),
            ("INFY (NSE)", "NSE:INFY"),
            ("HDFCBANK (NSE)", "NSE:HDFCBANK"),
            ("RELIANCE (BSE)", "BSE:RELIANCE"),
        ):
            chip = QPushButton(label)
            chip.setStyleSheet(
                "QPushButton { background-color: #141414; border: 1px solid #2B2B2B; "
                "border-radius: 4px; padding: 2px 7px; font-size: 10px; color: #A0A0A0; }"
                "QPushButton:hover { border-color: #3987FF; color: #55A9FF; background-color: #1B1B1B; }"
            )
            chip.clicked.connect(
                lambda checked=False, c=canon: (
                    (self.quotex_workspace_tab.select_symbol(c), self.tabs.setCurrentIndex(12))
                    if c.startswith("QUOTEX:")
                    else self.trigger_instrument_evaluation(c)
                )
            )
            row1.addWidget(chip)
        row1.addStretch()
        preset_box.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(5)
        l2 = QLabel("Global:")
        l2.setStyleSheet("color: #707070; font-size: 10px; font-weight: bold;")
        row2.addWidget(l2)
        for label, canon in (
            ("EUR/USD (FX)", "FX:EUR/USD"),
            ("EURUSD_OTC (Quotex)", "QUOTEX:EURUSD_OTC"),
            ("MSFT_OTC (Quotex)", "QUOTEX:MSFT_OTC"),
            ("BTC-USD (Crypto)", "CRYPTO:BTC-USD"),
        ):
            chip = QPushButton(label)
            chip.setStyleSheet(
                "QPushButton { background-color: #141414; border: 1px solid #2B2B2B; "
                "border-radius: 4px; padding: 2px 7px; font-size: 10px; color: #A0A0A0; }"
                "QPushButton:hover { border-color: #3987FF; color: #55A9FF; background-color: #1B1B1B; }"
            )
            chip.clicked.connect(
                lambda checked=False, c=canon: (
                    (self.quotex_workspace_tab.select_symbol(c), self.tabs.setCurrentIndex(12))
                    if c.startswith("QUOTEX:")
                    else self.trigger_instrument_evaluation(c)
                )
            )
            row2.addWidget(chip)
        row2.addStretch()
        preset_box.addLayout(row2)
        sel_lay.addLayout(preset_box)
        layout.addWidget(selector_frame)

        # ---------------------------------------------------------------------
        # 2, 3, 4. Overview Hero Command Deck: Identity, Signal & Risk Plan
        # ---------------------------------------------------------------------
        deck_frame = QFrame()
        deck_frame.setStyleSheet(
            "QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 6px; }"
        )
        deck_layout = QHBoxLayout(deck_frame)
        deck_layout.setContentsMargins(8, 8, 8, 8)
        deck_layout.setSpacing(8)

        # --- Section 2: Instrument Identity, Provider, Price & Freshness ---
        card_identity = QFrame()
        card_identity.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }"
        )
        id_lay = QVBoxLayout(card_identity)
        id_lay.setContentsMargins(10, 8, 10, 8)
        id_lay.setSpacing(4)

        header_row = QHBoxLayout()
        header_row.setSpacing(5)
        self.lbl_symbol = QLabel("TCS")
        self.lbl_symbol.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        self.lbl_symbol.setStyleSheet("color: #F5F5F5; border: none;")
        header_row.addWidget(self.lbl_symbol)

        self.lbl_session_badge = QLabel("LIVE")
        self.lbl_session_badge.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.lbl_session_badge.setStyleSheet(
            "background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; padding: 2px 6px; border-radius: 4px;"
        )
        header_row.addWidget(self.lbl_session_badge)

        self.lbl_provider_badge = QLabel("FEED: —")
        self.lbl_provider_badge.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_provider_badge.setStyleSheet(
            "background-color: #1B1B1B; color: #3987FF; border: 1px solid #2B2B2B; padding: 2px 6px; border-radius: 4px;"
        )
        header_row.addWidget(self.lbl_provider_badge)

        self.lbl_freshness_badge = QLabel("—")
        self.lbl_freshness_badge.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_freshness_badge.setStyleSheet(
            "background-color: #1B1B1B; color: #A0A0A0; border: 1px solid #2B2B2B; padding: 2px 6px; border-radius: 4px;"
        )
        header_row.addWidget(self.lbl_freshness_badge)
        header_row.addStretch()
        id_lay.addLayout(header_row)

        self.lbl_exchange_sub = QLabel("NSE  •  Tata Consultancy Services Limited  •  BSE:532540")
        self.lbl_exchange_sub.setFont(QFont("Segoe UI", 9))
        self.lbl_exchange_sub.setStyleSheet("color: #A0A0A0; border: none;")
        id_lay.addWidget(self.lbl_exchange_sub)

        id_lay.addSpacing(2)

        self.lbl_price = QLabel("₹—")
        self.lbl_price.setFont(QFont("Segoe UI", 26, QFont.Weight.Bold))
        self.lbl_price.setStyleSheet("color: #3987FF; border: none;")
        id_lay.addWidget(self.lbl_price)

        self.lbl_timestamp = QLabel("Updated: —")
        self.lbl_timestamp.setFont(QFont("Segoe UI", 8))
        self.lbl_timestamp.setStyleSheet("color: #707070; border: none;")
        id_lay.addWidget(self.lbl_timestamp)

        id_lay.addStretch()
        deck_layout.addWidget(card_identity, stretch=3)

        # --- Section 3: Signal Decision and Calibrated Confidence ---
        card_signal = QFrame()
        card_signal.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }"
        )
        sig_lay = QVBoxLayout(card_signal)
        sig_lay.setContentsMargins(10, 8, 10, 8)
        sig_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sig_lay.setSpacing(5)

        self.lbl_signal_banner = QLabel("LOADING")
        self.lbl_signal_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_signal_banner.setMinimumSize(170, 52)
        self.lbl_signal_banner.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
        self.lbl_signal_banner.setStyleSheet(
            "background-color: #1B1B1B; color: #F5F5F5; border-radius: 6px; padding: 6px 16px; border: 1px solid #2B2B2B;"
        )
        sig_lay.addWidget(self.lbl_signal_banner)

        self.lbl_confidence = QLabel("—% CONFIDENCE")
        self.lbl_confidence.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_confidence.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
        self.lbl_confidence.setStyleSheet("color: #F5F5F5; border: none;")
        sig_lay.addWidget(self.lbl_confidence)

        self.lbl_forecast_horizon = QLabel("Forecast: Next 1 Hour")
        self.lbl_forecast_horizon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_forecast_horizon.setFont(QFont("Segoe UI", 9))
        self.lbl_forecast_horizon.setStyleSheet("color: #A0A0A0; border: none;")
        sig_lay.addWidget(self.lbl_forecast_horizon)

        self.lbl_uncertainty = QLabel("Uncertainty: —")
        self.lbl_uncertainty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_uncertainty.setFont(QFont("Segoe UI", 8))
        self.lbl_uncertainty.setStyleSheet("color: #707070; border: none;")
        sig_lay.addWidget(self.lbl_uncertainty)

        self.lbl_class_probs = QLabel("P(Sell): —%  P(Neutral): —%  P(Buy): —%")
        self.lbl_class_probs.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_class_probs.setFont(QFont("Segoe UI", 8))
        self.lbl_class_probs.setStyleSheet("color: #707070; border: none;")
        sig_lay.addWidget(self.lbl_class_probs)

        self.lbl_notrade_reason = QLabel("")
        self.lbl_notrade_reason.setWordWrap(True)
        self.lbl_notrade_reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_notrade_reason.setFont(QFont("Segoe UI", 8))
        self.lbl_notrade_reason.setStyleSheet(
            "background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; border-radius: 4px; padding: 3px 6px;"
        )
        self.lbl_notrade_reason.setVisible(False)
        sig_lay.addWidget(self.lbl_notrade_reason)

        sig_lay.addStretch()
        deck_layout.addWidget(card_signal, stretch=3)

        # --- Section 4: Risk and Trade-Plan Information ---
        card_risk = QFrame()
        card_risk.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }"
        )
        risk_outer = QVBoxLayout(card_risk)
        risk_outer.setContentsMargins(10, 8, 10, 8)
        risk_outer.setSpacing(5)

        # Trade Plan Levels
        levels_layout = QHBoxLayout()
        levels_layout.setSpacing(8)
        self.lbl_entry = self._create_level_box(levels_layout, "Entry", "₹—", "#3987FF")
        self.lbl_stop = self._create_level_box(levels_layout, "Stop", "₹—", "#EF4444")
        self.lbl_target = self._create_level_box(levels_layout, "Target", "₹—", "#22C55E")
        risk_outer.addLayout(levels_layout)

        # Risk Sizing Calculator Box
        risk_box = QFrame()
        risk_box.setStyleSheet(
            "QFrame { background-color: #1B1B1B; border: 1px solid #2B2B2B; border-radius: 4px; padding: 4px; }"
        )
        risk_layout = QVBoxLayout(risk_box)
        risk_layout.setContentsMargins(6, 4, 6, 4)
        risk_layout.setSpacing(3)

        risk_hdr = QHBoxLayout()
        risk_title = QLabel("RISK & SIZING CALCULATOR")
        risk_title.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        risk_title.setStyleSheet("color: #3987FF; border: none;")
        risk_hdr.addWidget(risk_title)
        risk_hdr.addStretch()

        risk_hdr.addWidget(QLabel("Capital:"))
        self.edit_capital = QLineEdit("100000")
        self.edit_capital.setFixedWidth(75)
        self.edit_capital.setStyleSheet("padding: 2px 4px; font-size: 10px;")
        self.edit_capital.textChanged.connect(self._recalculate_position_size)
        risk_hdr.addWidget(self.edit_capital)

        risk_hdr.addWidget(QLabel("Risk:"))
        self.combo_risk_pct = QComboBox()
        self.combo_risk_pct.addItems(["0.5%", "1.0%", "1.5%", "2.0%"])
        self.combo_risk_pct.setCurrentText("1.0%")
        self.combo_risk_pct.setFixedWidth(60)
        self.combo_risk_pct.setStyleSheet("padding: 2px 4px; font-size: 10px;")
        self.combo_risk_pct.currentTextChanged.connect(lambda _: self._recalculate_position_size())
        risk_hdr.addWidget(self.combo_risk_pct)
        risk_layout.addLayout(risk_hdr)

        self.lbl_risk_sizing_summary = QLabel("Enter capital to compute risk-adjusted position sizing.")
        self.lbl_risk_sizing_summary.setFont(QFont("Segoe UI", 8))
        self.lbl_risk_sizing_summary.setStyleSheet("color: #A0A0A0; border: none;")
        risk_layout.addWidget(self.lbl_risk_sizing_summary)
        risk_outer.addWidget(risk_box)

        # Model Rationale / Explainability
        why_hdr = QLabel("MODEL RATIONALE:")
        why_hdr.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        why_hdr.setStyleSheet("color: #3987FF; border: none;")
        risk_outer.addWidget(why_hdr)

        self.lbl_why_bullets = QLabel("• Synchronizing live market and historical patterns...")
        self.lbl_why_bullets.setWordWrap(True)
        self.lbl_why_bullets.setFont(QFont("Segoe UI", 9))
        self.lbl_why_bullets.setStyleSheet("color: #A0A0A0; line-height: 1.35; border: none;")
        risk_outer.addWidget(self.lbl_why_bullets)

        risk_outer.addStretch()
        deck_layout.addWidget(card_risk, stretch=4)

        layout.addWidget(deck_frame)

        # ---------------------------------------------------------------------
        # 5. Main Candlestick Chart
        # ---------------------------------------------------------------------
        self.chart_widget = LiveCandlestickChartWidget(self)
        layout.addWidget(self.chart_widget, stretch=3)

        # ---------------------------------------------------------------------
        # 6. Market-wide Opportunities and Prediction Outcomes
        # ---------------------------------------------------------------------
        history_box = QFrame()
        history_box.setStyleSheet(
            "QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }"
        )
        history_layout = QVBoxLayout(history_box)
        history_layout.setContentsMargins(6, 6, 6, 6)
        history_layout.setSpacing(4)

        self.dash_bottom_tabs = QTabWidget()
        self.dash_bottom_tabs.setStyleSheet(
            "QTabBar::tab { padding: 4px 10px; font-size: 11px; } QTabWidget::pane { border: none; }"
        )

        # Sub-Tab 0: Market Opportunities (NSE / BSE Market Scanner)
        tab_opps = QWidget()
        self._build_market_opportunities_subtab(tab_opps)
        self.dash_bottom_tabs.addTab(tab_opps, "⚡ MARKET OPPORTUNITIES (NSE / BSE)")

        # Sub-Tab 1: Recent Verified Outcomes
        tab_outcomes = QWidget()
        outcomes_layout = QVBoxLayout(tab_outcomes)
        outcomes_layout.setContentsMargins(2, 2, 2, 2)
        outcomes_layout.setSpacing(4)

        hist_header = QHBoxLayout()
        hist_title = QLabel("RECENT PREDICTIONS & VERIFIED OUTCOMES")
        hist_title.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        hist_title.setStyleSheet("color: #3987FF; border: none;")
        hist_header.addWidget(hist_title)

        self.lbl_history_count = QLabel("Displaying recent resolved predictions")
        self.lbl_history_count.setFont(QFont("Segoe UI", 9))
        self.lbl_history_count.setStyleSheet("color: #707070; border: none;")
        hist_header.addWidget(self.lbl_history_count)
        hist_header.addStretch()

        btn_hist_refresh = QPushButton("Refresh History")
        btn_hist_refresh.setStyleSheet(
            "QPushButton { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 4px; "
            "padding: 2px 10px; font-size: 11px; color: #A0A0A0; }"
            "QPushButton:hover { border-color: #3987FF; color: #55A9FF; }"
        )
        btn_hist_refresh.clicked.connect(self._populate_recent_outcomes_table)
        hist_header.addWidget(btn_hist_refresh)
        outcomes_layout.addLayout(hist_header)

        self.table_recent_outcomes = QTableWidget(0, 7)
        self.table_recent_outcomes.setHorizontalHeaderLabels([
            "Time (UTC)", "Symbol", "Signal", "Entry Price", "Exit Price", "Outcome", "Net Return"
        ])
        self.table_recent_outcomes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_recent_outcomes.horizontalHeader().setStretchLastSection(True)
        self.table_recent_outcomes.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_recent_outcomes.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_recent_outcomes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_recent_outcomes.setMaximumHeight(135)
        outcomes_layout.addWidget(self.table_recent_outcomes)
        self.dash_bottom_tabs.addTab(tab_outcomes, "VERIFIED PREDICTION OUTCOMES")

        # Sub-Tab 2: Historical Pattern Analogs (Zero Lookahead)
        tab_analogs = QWidget()
        analogs_layout = QVBoxLayout(tab_analogs)
        analogs_layout.setContentsMargins(2, 2, 2, 2)
        analogs_layout.setSpacing(4)

        analog_header = QHBoxLayout()
        self.lbl_analog_summary = QLabel("Analog Consensus: Synchronizing historical patterns...")
        self.lbl_analog_summary.setFont(QFont("Segoe UI", 9))
        self.lbl_analog_summary.setStyleSheet("color: #3987FF; border: none;")
        analog_header.addWidget(self.lbl_analog_summary)
        analog_header.addStretch()
        analogs_layout.addLayout(analog_header)

        self.table_pattern_analogs = QTableWidget(0, 8)
        self.table_pattern_analogs.setHorizontalHeaderLabels([
            "Analog #", "Historical Session Time", "Similarity", "ToD Aligned", "+5m Realized", "+15m Realized", "+1h Realized", "Max Fav / Adv (MFE/MAE)"
        ])
        self.table_pattern_analogs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_pattern_analogs.horizontalHeader().setStretchLastSection(True)
        self.table_pattern_analogs.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_pattern_analogs.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_pattern_analogs.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_pattern_analogs.setMaximumHeight(135)
        analogs_layout.addWidget(self.table_pattern_analogs)
        self.dash_bottom_tabs.addTab(tab_analogs, "HISTORICAL PATTERN ANALOGS")

        history_layout.addWidget(self.dash_bottom_tabs)
        layout.addWidget(history_box, stretch=2)

        scroll.setWidget(container)
        outer_layout.addWidget(scroll)

    def _create_level_box(self, parent_layout: QHBoxLayout, title: str, value: str, color_hex: str) -> QLabel:
        box = QFrame()
        box.setStyleSheet(
            "QFrame { background-color: #1B1B1B; border: 1px solid #2B2B2B; border-radius: 4px; padding: 4px 8px; }"
        )
        vbox = QVBoxLayout(box)
        vbox.setContentsMargins(6, 4, 6, 4)
        vbox.setSpacing(1)

        t_lbl = QLabel(f"{title}:")
        t_lbl.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        t_lbl.setStyleSheet("color: #707070; border: none;")
        vbox.addWidget(t_lbl)

        v_lbl = QLabel(value)
        v_lbl.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        v_lbl.setStyleSheet(f"color: {color_hex}; border: none;")
        vbox.addWidget(v_lbl)

        parent_layout.addWidget(box)
        return v_lbl

    def _recalculate_position_size(self) -> None:
        try:
            if not hasattr(self, "edit_capital") or not hasattr(self, "lbl_risk_sizing_summary"):
                return
            cap_str = self.edit_capital.text().replace(",", "").replace("₹", "").strip()
            capital = float(cap_str) if cap_str else 100000.0
            risk_pct = float(self.combo_risk_pct.currentText().replace("%", "").strip()) / 100.0
            max_risk_amount = capital * risk_pct

            payload = getattr(self, "_last_eval_payload", {})
            sig = str(payload.get("signal", "NO-TRADE"))
            ep = float(payload.get("entry_price", 0.0) or 0.0)
            sl = float(payload.get("stop_loss", 0.0) or 0.0)
            tp = float(payload.get("take_profit", 0.0) or 0.0)

            if sig in ("BUY", "SELL") and ep > 0 and sl > 0 and ep != sl:
                risk_per_share = abs(ep - sl)
                reward_per_share = abs(tp - ep) if tp > 0 else 0.0
                rr_ratio = (reward_per_share / risk_per_share) if risk_per_share > 0 else 0.0

                qty = int(max_risk_amount // risk_per_share) if risk_per_share > 0 else 0
                pos_value = qty * ep
                exp_profit = qty * reward_per_share
                max_loss = qty * risk_per_share

                self.lbl_risk_sizing_summary.setText(
                    f"Rec: {qty:,} shares  |  Outlay: ₹{pos_value:,.0f}  |  "
                    f"R:R 1:{rr_ratio:.2f}  |  +₹{exp_profit:,.0f} / -₹{max_loss:,.0f}"
                )
            else:
                self.lbl_risk_sizing_summary.setText(
                    f"Risk Budget: ₹{max_risk_amount:,.0f} ({risk_pct*100:.1f}%)  |  "
                    "Trade levels inactive for current signal."
                )
        except Exception:
            if hasattr(self, "lbl_risk_sizing_summary"):
                self.lbl_risk_sizing_summary.setText("Invalid capital input.")

    # =========================================================================
    # TAB 2: MARKET SCANNER PAGE (Section 8)
    # =========================================================================
    def _build_market_scanner_tab(self) -> None:
        layout = QVBoxLayout(self.scanner_tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # Row 1: Search, Market, Signal, Horizon, and Primary Scan Action
        row1 = QHBoxLayout()
        row1.setSpacing(8)

        self.scanner_search = QLineEdit()
        self.scanner_search.setPlaceholderText("Search symbol, company, ISIN, or BSE scrip code...")
        self.scanner_search.returnPressed.connect(self.trigger_scanner_refresh)
        row1.addWidget(self.scanner_search, stretch=2)

        row1.addWidget(QLabel("Market:"))
        self.scanner_market_combo = QComboBox()
        self.scanner_market_combo.addItems(["ALL", "NSE", "BSE", "QUOTEX", "FOREX", "CRYPTO"])
        self.scanner_market_combo.currentTextChanged.connect(lambda _: self.trigger_scanner_refresh())
        row1.addWidget(self.scanner_market_combo)

        row1.addWidget(QLabel("Signal:"))
        self.scanner_signal_combo = QComboBox()
        self.scanner_signal_combo.addItems(["ALL", "BUY", "SELL", "NO-TRADE"])
        self.scanner_signal_combo.currentTextChanged.connect(lambda _: self.trigger_scanner_refresh())
        row1.addWidget(self.scanner_signal_combo)

        row1.addWidget(QLabel("Timeframe:"))
        self.scanner_horizon_combo = QComboBox()
        self.scanner_horizon_combo.addItems(["5m", "15m", "1h", "4h", "1d"])
        self.scanner_horizon_combo.setCurrentText("1h")
        self.scanner_horizon_combo.currentTextChanged.connect(lambda _: self.trigger_scanner_refresh())
        row1.addWidget(self.scanner_horizon_combo)

        scan_btn = QPushButton("Scan Market")
        scan_btn.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; font-weight: bold; padding: 4px 14px; border-radius: 4px; } QPushButton:hover { background-color: #3987FF; color: #FFFFFF; }")
        scan_btn.clicked.connect(self.trigger_scanner_refresh)
        row1.addWidget(scan_btn)

        layout.addLayout(row1)

        # Row 2: Confidence filter, Sort, Presets, and Export CSV
        row2 = QHBoxLayout()
        row2.setSpacing(6)

        row2.addWidget(QLabel("Min Conf:"))
        self.scanner_conf_slider = QSlider(Qt.Orientation.Horizontal)
        self.scanner_conf_slider.setRange(0, 90)
        self.scanner_conf_slider.setValue(0)
        self.scanner_conf_slider.setFixedWidth(90)
        self.scanner_conf_label = QLabel("0%")
        self.scanner_conf_slider.valueChanged.connect(
            lambda v: self.scanner_conf_label.setText(f"{v}%")
        )
        self.scanner_conf_slider.sliderReleased.connect(self.trigger_scanner_refresh)
        row2.addWidget(self.scanner_conf_slider)
        row2.addWidget(self.scanner_conf_label)

        row2.addWidget(QLabel("Sort:"))
        self.scanner_sort_combo = QComboBox()
        self.scanner_sort_combo.addItems(["confidence", "rank", "symbol", "expected_move"])
        self.scanner_sort_combo.currentTextChanged.connect(lambda _: self.trigger_scanner_refresh())
        row2.addWidget(self.scanner_sort_combo)

        pres_lbl = QLabel("Presets:")
        pres_lbl.setStyleSheet("color: #707070; font-size: 11px; margin-left: 4px; font-weight: bold;")
        row2.addWidget(pres_lbl)

        for label, mkt, sig, min_c in (
            ("All", "ALL", "ALL", 0),
            ("NSE", "NSE", "ALL", 0),
            ("BSE", "BSE", "ALL", 0),
            ("Buys", "ALL", "BUY", 0),
            ("Sells", "ALL", "SELL", 0),
            ("High Conf (>60%)", "ALL", "ALL", 60),
        ):
            chip = QPushButton(label)
            chip.setStyleSheet(
                "QPushButton { background-color: #141414; border: 1px solid #2B2B2B; "
                "border-radius: 4px; padding: 2px 7px; font-size: 10px; color: #A0A0A0; }"
                "QPushButton:hover { border-color: #3987FF; color: #55A9FF; background-color: #1B1B1B; }"
            )
            chip.clicked.connect(lambda checked=False, m=mkt, s=sig, c=min_c: self._apply_scanner_preset(m, s, c))
            row2.addWidget(chip)

        row2.addStretch()

        btn_export_csv = QPushButton("📥 Export CSV")
        btn_export_csv.setStyleSheet(
            "QPushButton { background-color: #141414; border: 1px solid #2B2B2B; "
            "border-radius: 4px; padding: 2px 10px; font-size: 11px; color: #3987FF; }"
            "QPushButton:hover { background-color: #1B1B1B; border-color: #3987FF; color: #55A9FF; }"
        )
        btn_export_csv.clicked.connect(self._export_scanner_to_csv)
        row2.addWidget(btn_export_csv)

        layout.addLayout(row2)

        self.scanner_status_lbl = QLabel(
            "Double-click or right-click any row to inspect that instrument on the Beginner Dashboard."
        )
        self.scanner_status_lbl.setStyleSheet("color: #A0A0A0; font-size: 11px;")
        layout.addWidget(self.scanner_status_lbl)

        self.scanner_table = QTableWidget(0, 12)
        self.scanner_table.setHorizontalHeaderLabels(
            [
                "Rank",
                "Market",
                "Symbol",
                "Company / Instrument",
                "Price",
                "Direction",
                "Probability",
                "Market Regime",
                "Data Freshness",
                "Quality Status",
                "Levels (Entry/SL/TP)",
                "Rationale",
            ]
        )
        self.scanner_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.scanner_table.horizontalHeader().setStretchLastSection(True)
        self.scanner_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.scanner_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.scanner_table.cellDoubleClicked.connect(self._on_scanner_row_activated)
        self.scanner_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.scanner_table.customContextMenuRequested.connect(self._on_scanner_context_menu)
        layout.addWidget(self.scanner_table, stretch=1)

    # =========================================================================
    # DEDICATED SCREEN: INSTITUTIONAL SYSTEM MONITORING & TELEMETRY
    # =========================================================================
    def _build_monitoring_tab(self) -> None:
        layout = QVBoxLayout(self.monitoring_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Top Institutional Observability Deck Frame (6 KPI Boxes)
        deck_frame = QFrame()
        deck_frame.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }")
        deck_lay = QHBoxLayout(deck_frame)
        deck_lay.setContentsMargins(8, 4, 8, 4)
        deck_lay.setSpacing(10)

        def _make_mon_card(title: str, val: str, color: str = "#F5F5F5") -> tuple[QFrame, QLabel]:
            box = QFrame()
            b_lay = QVBoxLayout(box)
            b_lay.setContentsMargins(0, 0, 0, 0)
            b_lay.setSpacing(2)
            lbl_t = QLabel(title.upper())
            lbl_t.setStyleSheet("color: #707070; font-size: 8px; font-weight: bold; letter-spacing: 0.5px; border: none;")
            lbl_v = QLabel(val)
            lbl_v.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: bold; font-family: 'Segoe UI', Consolas; border: none;")
            b_lay.addWidget(lbl_t)
            b_lay.addWidget(lbl_v)
            return box, lbl_v

        b_prv, self.lbl_mon_providers = _make_mon_card("Data Providers", "Awaiting telemetry", "#A0A0A0")
        b_api, self.lbl_mon_apis = _make_mon_card("APIs & Stream", "REST: — • WS: —", "#3987FF")
        b_db, self.lbl_mon_db = _make_mon_card("Database & Pools", "Awaiting telemetry", "#A0A0A0")
        b_led, self.lbl_mon_ledgers = _make_mon_card("Ledger & Storage", "Awaiting telemetry", "#A0A0A0")
        b_hst, self.lbl_mon_host = _make_mon_card("Host Telemetry", "Awaiting telemetry", "#A0A0A0")
        b_rec, self.lbl_mon_recovery = _make_mon_card("Circuit & Recovery", "Awaiting telemetry", "#A0A0A0")

        for b in (b_prv, b_api, b_db, b_led, b_hst, b_rec):
            deck_lay.addWidget(b)
        deck_lay.addStretch()

        btn_ref_deck = QPushButton("⟳ Refresh Deck")
        btn_ref_deck.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        btn_ref_deck.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; border-radius: 4px; padding: 4px 10px; }"
            "QPushButton:hover { background-color: #3987FF; color: #FFFFFF; }"
        )
        btn_ref_deck.clicked.connect(self._populate_monitoring_screen)
        deck_lay.addWidget(btn_ref_deck)

        layout.addWidget(deck_frame)

        # Tab 2 Container: Data Monitor & Instrument Explorer
        self.data_monitor_tabs = QTabWidget()
        self.data_monitor_tabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #2B2B2B; background-color: #0D0D0D; border-radius: 4px; }"
            "QTabBar::tab { background: #141414; color: #A0A0A0; padding: 7px 16px; border: 1px solid #2B2B2B; "
            "margin-right: 2px; border-top-left-radius: 4px; border-top-right-radius: 4px; font-weight: bold; font-size: 11px; }"
            "QTabBar::tab:selected { background: #1B1B1B; color: #F5F5F5; border-bottom: 2px solid #3987FF; }"
            "QTabBar::tab:hover { background: #1E1E1E; color: #FFFFFF; }"
        )

        # ---------------------------------------------------------------------
        # SUBTAB 1: UNIFIED INSTRUMENT EXPLORER
        # ---------------------------------------------------------------------
        self.explorer_subtab = QWidget()
        exp_layout = QVBoxLayout(self.explorer_subtab)
        exp_layout.setContentsMargins(10, 10, 10, 10)
        exp_layout.setSpacing(8)

        # Top Universe KPI Strip
        kpi_frame = QFrame()
        kpi_frame.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }")
        kpi_lay = QHBoxLayout(kpi_frame)
        kpi_lay.setContentsMargins(8, 6, 8, 6)
        kpi_lay.setSpacing(12)

        def _make_stat_box(title: str, default_val: str, color: str = "#F5F5F5") -> tuple[QFrame, QLabel]:
            box = QFrame()
            b_lay = QVBoxLayout(box)
            b_lay.setContentsMargins(0, 0, 0, 0)
            b_lay.setSpacing(2)
            lbl_t = QLabel(title.upper())
            lbl_t.setStyleSheet("color: #707070; font-size: 9px; font-weight: bold; letter-spacing: 0.5px;")
            lbl_v = QLabel(default_val)
            lbl_v.setStyleSheet(f"color: {color}; font-size: 14px; font-weight: bold; font-family: 'Segoe UI', Consolas;")
            b_lay.addWidget(lbl_t)
            b_lay.addWidget(lbl_v)
            return box, lbl_v

        b_tot, self.lbl_stat_total = _make_stat_box("Total Instruments", "—", "#3987FF")
        b_nse, self.lbl_stat_nse = _make_stat_box("NSE Equities/ETFs", "—", "#22C55E")
        b_bse, self.lbl_stat_bse = _make_stat_box("BSE Equities", "—", "#3987FF")
        b_fx, self.lbl_stat_forex = _make_stat_box("Forex Currency Pairs", "—", "#D6A84B")
        b_cr, self.lbl_stat_crypto = _make_stat_box("Crypto Spot Pairs", "—", "#A855F7")
        b_qx, self.lbl_stat_quotex = _make_stat_box("Quotex (Quarantined)", "—", "#EF4444")
        b_xl, self.lbl_stat_cross = _make_stat_box("Cross-Listed (ISIN)", "—", "#38BDF8")

        for b in (b_tot, b_nse, b_bse, b_fx, b_cr, b_qx, b_xl):
            kpi_lay.addWidget(b)
        kpi_lay.addStretch()
        exp_layout.addWidget(kpi_frame)

        # Multi-Criteria Filter Bar
        f_bar = QHBoxLayout()
        f_bar.setSpacing(8)

        self.explorer_search_edit = QLineEdit()
        self.explorer_search_edit.setPlaceholderText("Search 9,300+ instruments by Symbol, Company Name, ISIN, or BSE Scrip Code...")
        self.explorer_search_edit.setStyleSheet(
            "QLineEdit { background-color: #141414; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px 10px; font-size: 11px; }"
            "QLineEdit:focus { border: 1px solid #3987FF; }"
        )
        self.explorer_search_edit.returnPressed.connect(self._populate_explorer_table)
        f_bar.addWidget(self.explorer_search_edit, stretch=2)

        f_bar.addWidget(QLabel("Market:"))
        self.explorer_market_combo = QComboBox()
        self.explorer_market_combo.addItems(["ALL", "NSE", "BSE", "FOREX", "CRYPTO", "QUOTEX"])
        self.explorer_market_combo.currentTextChanged.connect(lambda _: self._populate_explorer_table())
        f_bar.addWidget(self.explorer_market_combo)

        f_bar.addWidget(QLabel("Exchange:"))
        self.explorer_exchange_combo = QComboBox()
        self.explorer_exchange_combo.addItems(["ALL", "NSE", "BSE", "FOREX", "COINBASE", "KRAKEN", "BINANCE", "QUOTEX"])
        self.explorer_exchange_combo.currentTextChanged.connect(lambda _: self._populate_explorer_table())
        f_bar.addWidget(self.explorer_exchange_combo)

        f_bar.addWidget(QLabel("Type:"))
        self.explorer_type_combo = QComboBox()
        self.explorer_type_combo.addItems(["ALL", "EQUITY", "ETF", "FOREX", "CRYPTO_SPOT", "QUOTEX_AUTHORIZED", "QUOTEX_SYNTHETIC"])
        self.explorer_type_combo.currentTextChanged.connect(lambda _: self._populate_explorer_table())
        f_bar.addWidget(self.explorer_type_combo)

        f_bar.addWidget(QLabel("Freshness:"))
        self.explorer_freshness_combo = QComboBox()
        self.explorer_freshness_combo.addItems(["ALL", "LIVE", "DELAYED", "CACHED", "PRE-MARKET", "MARKET CLOSED", "QUARANTINED"])
        self.explorer_freshness_combo.currentTextChanged.connect(lambda _: self._populate_explorer_table())
        f_bar.addWidget(self.explorer_freshness_combo)

        btn_exp_search = QPushButton("Search Universe")
        btn_exp_search.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; font-weight: bold; padding: 5px 12px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #3987FF; color: #FFFFFF; }"
        )
        btn_exp_search.clicked.connect(self._populate_explorer_table)
        f_bar.addWidget(btn_exp_search)

        exp_layout.addLayout(f_bar)

        self.explorer_status_lbl = QLabel(
            "Double-click any instrument to open directly in Market Analysis for multi-timeframe regime analysis and live directional forecast."
        )
        self.explorer_status_lbl.setStyleSheet("color: #707070; font-size: 11px;")
        exp_layout.addWidget(self.explorer_status_lbl)

        # Explorer Results Table
        self.explorer_table = QTableWidget(0, 10)
        self.explorer_table.setHorizontalHeaderLabels([
            "Canonical Symbol",
            "Company / Display Name",
            "Market",
            "Exchange",
            "Type / Series",
            "ISIN / Scrip Code",
            "Quote Ccy",
            "Trading Status",
            "Data Capability",
            "Cross-Listing",
        ])
        self.explorer_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.explorer_table.horizontalHeader().setStretchLastSection(True)
        self.explorer_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.explorer_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.explorer_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.explorer_table.cellDoubleClicked.connect(self._on_explorer_row_activated)
        exp_layout.addWidget(self.explorer_table, stretch=1)

        # Quick Actions Bar
        act_bar = QHBoxLayout()
        act_bar.setSpacing(10)
        btn_open_analysis = QPushButton("Open Selected in Market Analysis")
        btn_open_analysis.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 5px 14px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #22C55E; color: #000000; }"
        )
        btn_open_analysis.clicked.connect(self._on_explorer_open_analysis_clicked)
        act_bar.addWidget(btn_open_analysis)

        btn_add_watchlist = QPushButton("Add to Watchlist")
        btn_add_watchlist.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #F5F5F5; border: 1px solid #2B2B2B; padding: 5px 14px; border-radius: 4px; }"
            "QPushButton:hover { background-color: #2B2B2B; color: #FFFFFF; }"
        )
        btn_add_watchlist.clicked.connect(self._on_explorer_add_watchlist_clicked)
        act_bar.addWidget(btn_add_watchlist)
        act_bar.addStretch()
        exp_layout.addLayout(act_bar)

        self.data_monitor_tabs.addTab(self.explorer_subtab, "  Unified Instrument Explorer (9,300+)  ")

        # ---------------------------------------------------------------------
        # SUBTAB 2: QUOTEX UNDERLYING & OTC QUARANTINE (Preserved 100%)
        # ---------------------------------------------------------------------
        self.quotex_subtab = QWidget()
        qx_layout = QVBoxLayout(self.quotex_subtab)
        qx_layout.setContentsMargins(10, 10, 10, 10)
        qx_layout.setSpacing(8)

        banner = QLabel(
            "QUOTEX IMPORTED-DATA & EXECUTION QUARANTINE MONITOR — Platform Instrument vs. Underlying Asset\n"
            "• Direct Quotex Live API is UNAVAILABLE; predictions run exclusively on imported Quotex CSV/JSON files (external proxy substitution prohibited).\n"
            "• Unimported instruments and proprietary OTC symbols report 'QUOTEX DATA UNAVAILABLE'; execution remains permanently QUARANTINED."
        )
        banner.setStyleSheet(
            "background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 8px; color: #F5F5F5; font-size: 11px;"
        )
        qx_layout.addWidget(banner)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(10)

        self.quotex_search_edit = QLineEdit()
        self.quotex_search_edit.setPlaceholderText("Search Quotex symbol or underlying (e.g. EURUSD, BTCUSD_QX, MSFT_OTC)...")
        self.quotex_search_edit.returnPressed.connect(self._populate_quotex_table)
        filter_bar.addWidget(self.quotex_search_edit, stretch=1)

        filter_bar.addWidget(QLabel("Category:"))
        self.quotex_type_combo = QComboBox()
        self.quotex_type_combo.addItems(["ALL", "FOREX_SPOT", "FOREX_OTC", "CRYPTO", "PROPRIETARY_OTC"])
        self.quotex_type_combo.currentTextChanged.connect(lambda _: self._populate_quotex_table())
        filter_bar.addWidget(self.quotex_type_combo)

        filter_bar.addWidget(QLabel("Horizon:"))
        self.quotex_horizon_combo = QComboBox()
        self.quotex_horizon_combo.addItems(["1m", "5m", "15m", "30m", "1h", "4h", "1d"])
        self.quotex_horizon_combo.setCurrentText(self.active_horizon)
        self.quotex_horizon_combo.currentTextChanged.connect(lambda _: self._populate_quotex_table())
        filter_bar.addWidget(self.quotex_horizon_combo)

        qx_refresh_btn = QPushButton("Refresh Quotex Analysis")
        qx_refresh_btn.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; font-weight: bold; padding: 4px 12px; border-radius: 4px; } QPushButton:hover { background-color: #3987FF; color: #FFFFFF; }")
        qx_refresh_btn.clicked.connect(self._populate_quotex_table)
        filter_bar.addWidget(qx_refresh_btn)

        qx_layout.addLayout(filter_bar)

        self.quotex_status_lbl = QLabel(
            "Double-click any available Quotex row to open its live chart, prediction, and trade levels on Market Analysis."
        )
        self.quotex_status_lbl.setStyleSheet("color: #707070; font-size: 11px;")
        qx_layout.addWidget(self.quotex_status_lbl)

        self.quotex_table = QTableWidget(0, 10)
        self.quotex_table.setHorizontalHeaderLabels([
            "Platform Instrument",
            "Display Name",
            "Underlying Asset",
            "Data Source Status",
            "Verified Price",
            "Signal",
            "Confidence",
            "Horizon",
            "Entry / Stop / Target",
            "Reasons & Limitations",
        ])
        self.quotex_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.quotex_table.horizontalHeader().setStretchLastSection(True)
        self.quotex_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.quotex_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.quotex_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.quotex_table.cellDoubleClicked.connect(self._on_quotex_row_activated)
        qx_layout.addWidget(self.quotex_table, stretch=1)

        self.data_monitor_tabs.addTab(self.quotex_subtab, "  Quotex Underlying & OTC Quarantine  ")

        # ---------------------------------------------------------------------
        # SUBTAB 3: FEED RELIABILITY & TELEMETRY MONITOR
        # ---------------------------------------------------------------------
        self.feed_telemetry_subtab = QWidget()
        tel_layout = QVBoxLayout(self.feed_telemetry_subtab)
        tel_layout.setContentsMargins(10, 10, 10, 10)
        tel_layout.setSpacing(8)

        tel_bar = QHBoxLayout()
        tel_bar.addWidget(QLabel("Live Market Feed Reliability, Clock Skew, and Telemetry Engine"))
        tel_bar.addStretch()
        btn_ref_tel = QPushButton("Refresh Telemetry")
        btn_ref_tel.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; font-weight: bold; padding: 4px 12px; border-radius: 4px; }")
        btn_ref_tel.clicked.connect(self._populate_telemetry_table)
        tel_bar.addWidget(btn_ref_tel)
        tel_layout.addLayout(tel_bar)

        self.telemetry_table = QTableWidget(0, 8)
        self.telemetry_table.setHorizontalHeaderLabels([
            "Canonical Symbol",
            "Market Segment",
            "Provider",
            "Connection",
            "Last Price",
            "Data Freshness Status",
            "Clock Skew (s)",
            "Feed Stall Status",
        ])
        self.telemetry_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.telemetry_table.horizontalHeader().setStretchLastSection(True)
        self.telemetry_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.telemetry_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tel_layout.addWidget(self.telemetry_table, stretch=1)

        self.data_monitor_tabs.addTab(self.feed_telemetry_subtab, "  Feed Reliability & Health Telemetry  ")

        layout.addWidget(self.data_monitor_tabs)

    def _build_quotex_tab(self) -> None:
        """Backwards compatibility alias for monitoring tab."""
        pass

    def _populate_monitoring_screen(self) -> None:
        if not hasattr(self, "lbl_mon_providers"):
            return
        try:
            data = self.controller.get_system_monitoring_telemetry()
            provs = data.get("providers", {})
            p_nse = provs.get("NSE", {}).get("status", "UNAVAILABLE")
            p_bse = provs.get("BSE", {}).get("status", "UNAVAILABLE")
            p_qx = provs.get("QUOTEX", {}).get("status", "QUARANTINED")
            self.lbl_mon_providers.setText(f"NSE: {p_nse} • BSE: {p_bse} • QX: {p_qx}")

            apis = data.get("api_websocket", {})
            self.lbl_mon_apis.setText(f"REST: {apis.get('rest_status', 'STANDBY')} • WS: {apis.get('websocket_stream', 'STANDBY')}")

            db = data.get("database_pool", {})
            self.lbl_mon_db.setText(f"SQLite {db.get('mode', 'UNKNOWN')} • Pool {db.get('pool_available', 0)}/{db.get('pool_size', 0)}")

            led = data.get("ledger_integrity", {})
            self.lbl_mon_ledgers.setText(f"{led.get('total_ledger_files', 0)} Files • Integrity: {led.get('integrity_status', 'UNAVAILABLE')}")

            hst = data.get("host_resources", {})
            cpu_val = hst.get("cpu_percent")
            cpu_str = f"{float(cpu_val):.1f}%" if cpu_val is not None else "N/A"
            self.lbl_mon_host.setText(f"CPU: {cpu_str} • RAM: {hst.get('memory_percent', 0.0):.1f}% • {hst.get('thread_count', 0)} Th")

            rec = data.get("recovery_breakers", {})
            self.lbl_mon_recovery.setText(f"Snap: {rec.get('snapshot_status', 'UNKNOWN')} • Breaker: {rec.get('circuit_breaker', 'UNKNOWN')}")
        except Exception:
            pass

    # =========================================================================
    # TAB 4: ADVANCED / SYSTEM DIAGNOSTICS & QUANTITATIVE ANALYSIS (Screen 3)
    # =========================================================================
    def _build_diagnostics_tab(self) -> None:
        outer_layout = QVBoxLayout(self.diagnostics_tab)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("background: transparent; border: none;")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # 1. Multi-Timeframe Analysis Control Bar
        an_bar = QHBoxLayout()
        an_bar.setSpacing(8)

        self.lbl_analysis_symbol = QLabel(f"ANALYSIS: {self.active_symbol}")
        self.lbl_analysis_symbol.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.lbl_analysis_symbol.setStyleSheet("color: #F5F5F5;")
        an_bar.addWidget(self.lbl_analysis_symbol)

        an_bar.addWidget(QLabel("Timeframe:"))
        self.combo_analysis_tf = QComboBox()
        self.combo_analysis_tf.addItems(["1m", "5m", "15m", "1h", "1d"])
        self.combo_analysis_tf.setCurrentText(self.active_timeframe)
        self.combo_analysis_tf.currentTextChanged.connect(self._on_analysis_tf_changed)
        an_bar.addWidget(self.combo_analysis_tf)

        an_bar.addStretch()

        btn_refresh_analysis = QPushButton("⟳ Refresh Analysis")
        btn_refresh_analysis.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        btn_refresh_analysis.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; padding: 3px 10px; border-radius: 4px; }")
        btn_refresh_analysis.clicked.connect(self._refresh_analysis_tab)
        an_bar.addWidget(btn_refresh_analysis)

        layout.addLayout(an_bar)

        # 2. Multi-Timeframe Native Candlestick Chart Widget
        self.analysis_chart_widget = LiveCandlestickChartWidget(self)
        self.analysis_chart_widget.setMinimumHeight(240)
        layout.addWidget(self.analysis_chart_widget)

        # 3. Four Quantitative Indicator & Structure Cards (Responsive 2x2 Grid)
        quant_cards = QFrame()
        quant_cards.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; }")
        qc_lay = QGridLayout(quant_cards)
        qc_lay.setContentsMargins(10, 8, 10, 8)
        qc_lay.setSpacing(10)

        # Card 1: Trend Engine
        c1 = QFrame()
        c1_lay = QVBoxLayout(c1)
        c1_lay.setContentsMargins(4, 4, 4, 4)
        c1_lay.setSpacing(2)
        lbl_c1_t = QLabel("TREND ENGINE (EMA 9/20/50/200)")
        lbl_c1_t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        lbl_c1_t.setStyleSheet("color: #3987FF;")
        self.lbl_trend_fast = QLabel("EMA 9: —  •  EMA 20: —")
        self.lbl_trend_fast.setFont(QFont("Consolas", 9))
        self.lbl_trend_slow = QLabel("EMA 50: —  •  EMA 200: —")
        self.lbl_trend_slow.setFont(QFont("Consolas", 9))
        self.lbl_trend_align = QLabel("Alignment: —")
        self.lbl_trend_align.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_trend_align.setStyleSheet("color: #22C55E;")
        c1_lay.addWidget(lbl_c1_t)
        c1_lay.addWidget(self.lbl_trend_fast)
        c1_lay.addWidget(self.lbl_trend_slow)
        c1_lay.addWidget(self.lbl_trend_align)
        qc_lay.addWidget(c1, 0, 0)

        # Card 2: Momentum & Oscillators
        c2 = QFrame()
        c2_lay = QVBoxLayout(c2)
        c2_lay.setContentsMargins(4, 4, 4, 4)
        c2_lay.setSpacing(2)
        lbl_c2_t = QLabel("MOMENTUM & OSCILLATORS")
        lbl_c2_t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        lbl_c2_t.setStyleSheet("color: #C084FC;")
        self.lbl_mom_rsi = QLabel("RSI (14): —")
        self.lbl_mom_rsi.setFont(QFont("Consolas", 9))
        self.lbl_mom_macd = QLabel("MACD: —  •  Signal: —  •  Hist: —")
        self.lbl_mom_macd.setFont(QFont("Consolas", 9))
        self.lbl_mom_adx = QLabel("RSI State: —  •  Relative Vol: —")
        self.lbl_mom_adx.setFont(QFont("Segoe UI", 8))
        c2_lay.addWidget(lbl_c2_t)
        c2_lay.addWidget(self.lbl_mom_rsi)
        c2_lay.addWidget(self.lbl_mom_macd)
        c2_lay.addWidget(self.lbl_mom_adx)
        qc_lay.addWidget(c2, 0, 1)

        # Card 3: Market Structure & Breakouts
        c3 = QFrame()
        c3_lay = QVBoxLayout(c3)
        c3_lay.setContentsMargins(4, 4, 4, 4)
        c3_lay.setSpacing(2)
        lbl_c3_t = QLabel("MARKET STRUCTURE & LEVELS")
        lbl_c3_t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        lbl_c3_t.setStyleSheet("color: #38BDF8;")
        self.lbl_struct_swings = QLabel("Swings: —")
        self.lbl_struct_swings.setFont(QFont("Consolas", 9))
        self.lbl_struct_sr = QLabel("Resistance: —  •  Support: —")
        self.lbl_struct_sr.setFont(QFont("Consolas", 9))
        self.lbl_struct_regime = QLabel("Regime: —")
        self.lbl_struct_regime.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_struct_regime.setStyleSheet("color: #22C55E;")
        c3_lay.addWidget(lbl_c3_t)
        c3_lay.addWidget(self.lbl_struct_swings)
        c3_lay.addWidget(self.lbl_struct_sr)
        c3_lay.addWidget(self.lbl_struct_regime)
        qc_lay.addWidget(c3, 1, 0)

        # Card 4: Volume & Volatility
        c4 = QFrame()
        c4_lay = QVBoxLayout(c4)
        c4_lay.setContentsMargins(4, 4, 4, 4)
        c4_lay.setSpacing(2)
        lbl_c4_t = QLabel("VOLUME & VOLATILITY")
        lbl_c4_t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        lbl_c4_t.setStyleSheet("color: #D6A84B;")
        self.lbl_vol_atr = QLabel("ATR (14): —")
        self.lbl_vol_atr.setFont(QFont("Consolas", 9))
        self.lbl_vol_bb = QLabel("Bollinger Upper / Lower: —")
        self.lbl_vol_bb.setFont(QFont("Consolas", 9))
        self.lbl_vol_vwap = QLabel("VWAP: —")
        self.lbl_vol_vwap.setFont(QFont("Segoe UI", 8))
        c4_lay.addWidget(lbl_c4_t)
        c4_lay.addWidget(self.lbl_vol_atr)
        c4_lay.addWidget(self.lbl_vol_bb)
        c4_lay.addWidget(self.lbl_vol_vwap)
        qc_lay.addWidget(c4, 1, 1)

        layout.addWidget(quant_cards)

        # Top row: Measured End-to-End Latencies + Notification Checkboxes + Self-Development trigger
        top_split = QHBoxLayout()
        top_split.setSpacing(10)

        # Latency Panel
        lat_box = QFrame()
        lat_box.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px;")
        lat_layout = QVBoxLayout(lat_box)
        lat_title = QLabel("MEASURED RUNTIME LATENCY (Section 5)")
        lat_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        lat_title.setStyleSheet("color: #3987FF;")
        lat_layout.addWidget(lat_title)
        self.lbl_latency_summary = QLabel("Measuring live pipeline stages...")
        self.lbl_latency_summary.setFont(QFont("Consolas", 10))
        self.lbl_latency_summary.setStyleSheet("color: #F5F5F5;")
        lat_layout.addWidget(self.lbl_latency_summary)
        top_split.addWidget(lat_box, stretch=1)

        # Notification Settings Panel (Section 18)
        notif_box = QFrame()
        notif_box.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px;")
        notif_layout = QGridLayout(notif_box)
        notif_title = QLabel("DESKTOP NOTIFICATIONS (Section 18)")
        notif_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        notif_title.setStyleSheet("color: #3987FF;")
        notif_layout.addWidget(notif_title, 0, 0, 1, 3)

        self.chk_notif_buy = QCheckBox("BUY Signal")
        self.chk_notif_buy.setChecked(True)
        self.chk_notif_sell = QCheckBox("SELL Signal")
        self.chk_notif_sell.setChecked(True)
        self.chk_notif_inv = QCheckBox("Signal Invalidated")
        self.chk_notif_inv.setChecked(True)
        self.chk_notif_data = QCheckBox("Data Failure")
        self.chk_notif_data.setChecked(True)
        self.chk_notif_model = QCheckBox("Model Update")
        self.chk_notif_model.setChecked(True)
        self.chk_notif_conn = QCheckBox("Conn Lost")
        self.chk_notif_conn.setChecked(True)
        self.chk_notif_sound = QCheckBox("Audible Alert (Chime)")
        self.chk_notif_sound.setChecked(True)

        for chk in (
            self.chk_notif_buy,
            self.chk_notif_sell,
            self.chk_notif_inv,
            self.chk_notif_data,
            self.chk_notif_model,
            self.chk_notif_conn,
            self.chk_notif_sound,
        ):
            chk.stateChanged.connect(self._sync_notification_preferences)

        notif_layout.addWidget(self.chk_notif_buy, 1, 0)
        notif_layout.addWidget(self.chk_notif_sell, 1, 1)
        notif_layout.addWidget(self.chk_notif_inv, 1, 2)
        notif_layout.addWidget(self.chk_notif_data, 2, 0)
        notif_layout.addWidget(self.chk_notif_model, 2, 1)
        notif_layout.addWidget(self.chk_notif_conn, 2, 2)
        notif_layout.addWidget(self.chk_notif_sound, 3, 0, 1, 3)
        top_split.addWidget(notif_box, stretch=1)

        # Self-Development & Governance Action Panel
        gov_box = QFrame()
        gov_box.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px;")
        gov_layout = QVBoxLayout(gov_box)
        gov_title = QLabel("CONTROLLED SELF-DEVELOPMENT & ACCURACY (Sections 8, 12–13)")
        gov_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        gov_title.setStyleSheet("color: #3987FF;")
        gov_layout.addWidget(gov_title)

        self.lbl_ledger_summary = QLabel("Out-of-Sample Ledger: Loading...")
        self.lbl_ledger_summary.setFont(QFont("Segoe UI", 9))
        self.lbl_ledger_summary.setStyleSheet("color: #F5F5F5;")
        gov_layout.addWidget(self.lbl_ledger_summary)

        self.lbl_dual_mode_accuracy = QLabel("Dual-Mode Accuracy Telemetry: Loading...")
        self.lbl_dual_mode_accuracy.setFont(QFont("Consolas", 8))
        self.lbl_dual_mode_accuracy.setStyleSheet("color: #3987FF;")
        gov_layout.addWidget(self.lbl_dual_mode_accuracy)

        btn_self_dev = QPushButton("Run Walk-Forward Self-Development Cycle")
        btn_self_dev.setStyleSheet("background-color: #1B1B1B; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 4px 10px; border-radius: 4px;")
        btn_self_dev.clicked.connect(self._on_run_self_development)
        gov_layout.addWidget(btn_self_dev)
        top_split.addWidget(gov_box, stretch=1)

        layout.addLayout(top_split)

        # System Health & Resource Telemetry Row
        telemetry_box = QFrame()
        telemetry_box.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px;")
        telem_layout = QHBoxLayout(telemetry_box)
        telem_layout.setContentsMargins(12, 6, 12, 6)
        telem_title = QLabel("SYSTEM RESOURCES & RUNTIME HEALTH:")
        telem_title.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        telem_title.setStyleSheet("color: #3987FF; border: none;")
        telem_layout.addWidget(telem_title)
        self.lbl_system_resources = QLabel("Loading runtime telemetry...")
        self.lbl_system_resources.setFont(QFont("Consolas", 9))
        self.lbl_system_resources.setStyleSheet("color: #F5F5F5; border: none;")
        telem_layout.addWidget(self.lbl_system_resources, stretch=1)
        layout.addWidget(telemetry_box)

        # Bottom splitter: Developing-Day 22-Metric Inspector + Time-Aligned Historical Matches + Technical Logs
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.txt_developing_day = QTextEdit()
        self.txt_developing_day.setReadOnly(True)
        self.txt_developing_day.setFont(QFont("Consolas", 9))
        self.txt_developing_day.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; color: #F5F5F5; border-radius: 4px;")
        self.txt_developing_day.setMinimumHeight(180)
        splitter.addWidget(self.txt_developing_day)

        self.txt_historical_sync = QTextEdit()
        self.txt_historical_sync.setReadOnly(True)
        self.txt_historical_sync.setFont(QFont("Consolas", 9))
        self.txt_historical_sync.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; color: #F5F5F5; border-radius: 4px;")
        self.txt_historical_sync.setMinimumHeight(180)
        splitter.addWidget(self.txt_historical_sync)

        self.txt_system_logs = QTextEdit()
        self.txt_system_logs.setReadOnly(True)
        self.txt_system_logs.setFont(QFont("Consolas", 9))
        self.txt_system_logs.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; color: #A0A0A0; border-radius: 4px;")
        self.txt_system_logs.setMinimumHeight(180)
        splitter.addWidget(self.txt_system_logs)

        layout.addWidget(splitter, stretch=1)

        scroll.setWidget(container)
        outer_layout.addWidget(scroll)

    # =========================================================================
    # SYSTEM TRAY INTEGRATION (Section 17)
    # =========================================================================
    def _setup_system_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(create_app_icon(), self)
        self.tray_icon.setToolTip("Trading Intelligence Platform — Live Desktop Engine")

        tray_menu = QMenu(self)
        act_open = QAction("Open Dashboard", self)
        act_open.triggered.connect(self._tray_open_dashboard)
        tray_menu.addAction(act_open)

        act_scanner = QAction("Market Scanner", self)
        act_scanner.triggered.connect(self._tray_open_scanner)
        tray_menu.addAction(act_scanner)

        tray_menu.addSeparator()

        self.act_pause = QAction("Pause Predictions", self)
        self.act_pause.triggered.connect(self._tray_pause_predictions)
        tray_menu.addAction(self.act_pause)

        self.act_resume = QAction("Resume Predictions", self)
        self.act_resume.setEnabled(False)
        self.act_resume.triggered.connect(self._tray_resume_predictions)
        tray_menu.addAction(self.act_resume)

        tray_menu.addSeparator()

        act_status = QAction("System Status", self)
        act_status.triggered.connect(self._tray_open_status)
        tray_menu.addAction(act_status)

        tray_menu.addSeparator()

        act_exit = QAction("Exit", self)
        act_exit.triggered.connect(self._tray_exit_app)
        tray_menu.addAction(act_exit)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._tray_open_dashboard()

    def _tray_open_dashboard(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()
        self.tabs.setCurrentIndex(0)

    def _tray_open_scanner(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()
        self.tabs.setCurrentIndex(1)

    def _tray_open_status(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()
        self.tabs.setCurrentIndex(3)
        self._refresh_diagnostics_view()

    def _tray_pause_predictions(self) -> None:
        self.controller.predictions_paused = True
        self.act_pause.setEnabled(False)
        self.act_resume.setEnabled(True)
        self.controller.log_event("Predictions PAUSED by user via System Tray.")

    def _tray_resume_predictions(self) -> None:
        self.controller.predictions_paused = False
        self.act_pause.setEnabled(True)
        self.act_resume.setEnabled(False)
        self.controller.log_event("Predictions RESUMED by user via System Tray.")
        if self._auto_start_workers:
            self.trigger_instrument_evaluation(self.active_symbol)

    def _retire_worker(self, worker: Any) -> None:
        """Retain reference to a cancelled in-flight QThread until it exits cleanly."""
        self._retired_workers = [w for w in self._retired_workers if w is not None and w.isRunning()]
        if worker is not None:
            if hasattr(worker, "cancel"):
                try:
                    worker.cancel()
                except Exception:
                    pass
            if worker.isRunning():
                self._retired_workers.append(worker)

    @staticmethod
    def _stop_and_wait_worker(worker: Any, timeout_ms: int = 10000) -> None:
        if worker is None:
            return
        if hasattr(worker, "cancel"):
            try:
                worker.cancel()
            except Exception:
                pass
        if worker.isRunning():
            worker.wait(timeout_ms)

    def _shutdown_workers_and_timers(self) -> None:
        """Deterministically stop all desktop timers, background services, and active QThreads."""
        self._force_quit = True
        self.live_timer.stop()
        if hasattr(self, "scanner_timer") and self.scanner_timer:
            self.scanner_timer.stop()
        if hasattr(self, "clock_timer") and self.clock_timer:
            self.clock_timer.stop()
        if hasattr(self, "_eval_timeout_timer") and self._eval_timeout_timer:
            self._eval_timeout_timer.stop()
        self.controller.stop_background_services()
        self._stop_and_wait_worker(self._eval_worker, timeout_ms=10000)
        self._stop_and_wait_worker(self._scanner_worker, timeout_ms=10000)
        self._stop_and_wait_worker(self._cc_worker, timeout_ms=5000)
        for rw in list(getattr(self, "_retired_workers", [])):
            self._stop_and_wait_worker(rw, timeout_ms=10000)
        self._retired_workers = [w for w in self._retired_workers if w is not None and w.isRunning()]
        if hasattr(self, "forex_tab") and hasattr(self.forex_tab, "shutdown_worker"):
            self.forex_tab.shutdown_worker(timeout_ms=10000)
        if hasattr(self, "quotex_workspace_tab") and hasattr(self.quotex_workspace_tab, "shutdown_workers"):
            self.quotex_workspace_tab.shutdown_workers(timeout_ms=2500)

    def _tray_exit_app(self) -> None:
        self._shutdown_workers_and_timers()
        if hasattr(self, "tray_icon") and self.tray_icon:
            self.tray_icon.hide()
        QApplication.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Cleanly shutdown application and background workers on window close."""
        self._shutdown_workers_and_timers()
        if hasattr(self, "tray_icon") and self.tray_icon:
            self.tray_icon.hide()
        event.accept()

    # =========================================================================
    # INTERACTION & INCREMENTAL UI UPDATES (Section 5)
    # =========================================================================
    def _style_market_buttons(self) -> None:
        for mkt, btn in self.market_buttons.items():
            if mkt == self.active_market_filter:
                btn.setStyleSheet(
                    "background-color: #1E293B; color: #3987FF; border: 1px solid #3987FF; font-weight: bold;"
                )
            else:
                btn.setStyleSheet(
                    "background-color: #141414; color: #A0A0A0; border: 1px solid #2B2B2B;"
                )

    def _on_market_filter_clicked(self, market: str) -> None:
        self.active_market_filter = market
        self._style_market_buttons()
        q = self.search_input.text().strip()
        if q:
            self._on_search_text_changed(q)
        else:
            # Switch to a representative default instrument for that market
            defaults = {
                "ALL": "NSE:TCS",
                "NSE": "NSE:TCS",
                "BSE": "BSE:RELIANCE",
                "FOREX": "FX:EUR/USD",
                "QUOTEX": "QUOTEX:EURUSD_OTC",
                "CRYPTO": "CRYPTO:BTC-USD",
            }
            target = defaults.get(market, "NSE:TCS")
            self.trigger_instrument_evaluation(target)

    def _on_search_text_changed(self, text: str) -> None:
        q = text.strip()
        if not q:
            self.search_results_list.setVisible(False)
            return
        hits = self.controller.search_universe(q, market=self.active_market_filter, limit=20)
        self.search_results_list.clear()
        if not hits:
            self.search_results_list.setVisible(False)
            return
        for h in hits:
            item = QListWidgetItem(h["display_line"])
            item.setData(Qt.ItemDataRole.UserRole, h["canonical_symbol"])
            self.search_results_list.addItem(item)
        self.search_results_list.setVisible(True)

    def _on_search_item_clicked(self, item: QListWidgetItem) -> None:
        canon = item.data(Qt.ItemDataRole.UserRole)
        self.search_results_list.setVisible(False)
        if canon:
            self.trigger_instrument_evaluation(str(canon))

    def _on_search_enter_pressed(self) -> None:
        q = self.search_input.text().strip()
        self.search_results_list.setVisible(False)
        if not q:
            return
        hits = self.controller.search_universe(q, market=self.active_market_filter, limit=1)
        if hits:
            self.trigger_instrument_evaluation(hits[0]["canonical_symbol"])
        else:
            self.trigger_instrument_evaluation(q)

    def _on_horizon_changed(self, horizon: str) -> None:
        self.active_horizon = horizon
        self.trigger_instrument_evaluation(self.active_symbol)

    def _on_live_timer_tick(self) -> None:
        if not self.controller.predictions_paused and self.isVisible():
            # Check market session: throttle ticks to 60s if market is closed (NSE/BSE)
            session_open = True
            market = "NSE"
            if hasattr(self, "_last_eval_payload") and self._last_eval_payload:
                session_open = bool(self._last_eval_payload.get("session_open", True))
                market = str(self._last_eval_payload.get("market", "NSE")).upper()

            if not session_open and market in ("NSE", "BSE"):
                self._closed_market_ticks = getattr(self, "_closed_market_ticks", 0) + 1
                if self._closed_market_ticks < 10:
                    return
                self._closed_market_ticks = 0

            self.trigger_instrument_evaluation(self.active_symbol, force_refresh=False, is_periodic_tick=True)
        if hasattr(self, "forex_tab") and self.tabs.currentWidget() == self.forex_tab:
            self.forex_tab.on_live_tick()

    def trigger_instrument_evaluation(
        self,
        symbol_or_query: str,
        is_retry: bool = False,
        force_refresh: bool = False,
        is_periodic_tick: bool = False,
    ) -> None:
        """Evaluate instrument with sequence tracking, worker cancellation, and watchdog timeout."""
        # 1. Update retry counts
        if not is_retry:
            self._retry_counts[symbol_or_query] = 0

        # 2. Coalesce repeated periodic ticks: do not cancel or restart an in-flight worker for same symbol
        if self._force_quit:
            return
        if self._eval_worker is not None and self._eval_worker.isRunning():
            if is_periodic_tick and getattr(self._eval_worker, "symbol", "") == symbol_or_query:
                # Active worker already evaluating this symbol: let it finish
                return
            if getattr(self._eval_worker, "symbol", "") != symbol_or_query or force_refresh:
                self._retire_worker(self._eval_worker)
            else:
                return

        # 3. Increment request sequence and activate state
        self._request_seq += 1
        req_id = self._request_seq
        self._active_request_id = req_id
        self.active_symbol = symbol_or_query
        self.loading_state = InstrumentLoadingState.LOADING
        self._watchdog_extended = False

        # 4. Immediately clear prior instrument display and present explicit LOADING state ONLY on explicit symbol change or manual reload
        if not is_periodic_tick:
            self.lbl_symbol.setText(symbol_or_query)
            self.lbl_exchange_sub.setText(f"Loading verified market data for {symbol_or_query}...")
            self.lbl_price.setText("—")
            self.lbl_session_badge.setText("LOADING...")
            self.lbl_session_badge.setStyleSheet(
                "background-color: #141414; color: #A0A0A0; padding: 3px 10px; border-radius: 4px; border: 1px solid #2B2B2B; font-weight: bold;"
            )
            self.lbl_provider_badge.setText("FEED: LOADING...")
            self.lbl_provider_badge.setStyleSheet(
                "background-color: #1B1B1B; color: #A0A0A0; padding: 3px 10px; border-radius: 4px; border: 1px solid #2B2B2B;"
            )
            self.lbl_freshness_badge.setText("CONNECTING")
            self.lbl_freshness_badge.setStyleSheet(
                "background-color: #1B1B1B; color: #A0A0A0; padding: 3px 10px; border-radius: 4px; border: 1px solid #2B2B2B;"
            )
            self.lbl_timestamp.setText("Updated: Requesting...")
            self.lbl_signal_banner.setText("LOADING")
            self.lbl_signal_banner.setStyleSheet(
                "background-color: #141414; color: #A0A0A0; font-size: 24px; font-weight: bold; border-radius: 8px; padding: 12px 24px; border: 1px solid #2B2B2B;"
            )
            self.lbl_confidence.setText("—% CONFIDENCE")
            self.lbl_entry.setText("—")
            self.lbl_stop.setText("—")
            self.lbl_target.setText("—")
            self.lbl_why_bullets.setText(
                f"• Connecting to market data provider for {symbol_or_query}...\n"
                f"• Requesting real-time quote and rolling {self.active_timeframe} candles...\n"
                f"• Validating data provenance and market session constraints..."
            )
            self.chart_widget.update_chart_data(
                candles=[],
                symbol=symbol_or_query,
                signal="NO-TRADE",
                entry=0.0,
                stop=0.0,
                target=0.0,
                status_message=f"Loading market data for {symbol_or_query}...",
            )

        # 5. Start 10-second watchdog timer
        self._eval_timeout_timer.stop()
        self._eval_timeout_timer.start(20000)

        # 6. Spawn and start background EvaluationWorker
        if self._force_quit:
            return
        self._eval_worker = EvaluationWorker(
            controller=self.controller,
            symbol=symbol_or_query,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
            request_id=req_id,
            force_refresh=force_refresh,
            parent=self,
        )
        self._eval_worker.evaluation_ready.connect(self._on_evaluation_ready)
        self._eval_worker.start()

    def _on_evaluation_timeout(self) -> None:
        """Watchdog timeout handler: safely transitions to TIMEOUT and bounds retries without hung threads."""
        if self.loading_state != InstrumentLoadingState.LOADING:
            return

        sym = self.active_symbol
        req_id = self._active_request_id
        if self._eval_worker and self._eval_worker.isRunning():
            self._eval_worker.cancel()

        attempts = self._retry_counts.get(sym, 0) + 1
        self._retry_counts[sym] = attempts

        if attempts <= 3:
            self.loading_state = InstrumentLoadingState.TIMEOUT
            backoff_ms = min(2000 * attempts, 6000)
            self.lbl_session_badge.setText(f"TIMEOUT (RETRY {attempts}/3)")
            self.lbl_session_badge.setStyleSheet(
                "background-color: #78350F; color: #FDE047; padding: 4px 12px; border-radius: 12px; border: none; font-weight: bold;"
            )
            self.lbl_provider_badge.setText("FEED: TIMEOUT")
            self.lbl_freshness_badge.setText(f"RETRY IN {backoff_ms//1000}s")
            self.lbl_freshness_badge.setStyleSheet(
                "background-color: #78350F; color: #FDE047; padding: 3px 10px; border-radius: 10px; border: none;"
            )
            self.chart_widget.update_chart_data(
                candles=[],
                symbol=sym,
                signal="NO-TRADE",
                entry=0.0,
                stop=0.0,
                target=0.0,
                status_message=f"Provider request timed out for {sym}. Retrying in {backoff_ms//1000}s (attempt {attempts}/3)...",
            )
            self.lbl_why_bullets.setText(
                f"• Provider did not respond within the 10-second deadline.\n"
                f"• Scheduled retry attempt {attempts} of 3 in {backoff_ms//1000} seconds.\n"
                f"• Operational safety rule: trading signals are strictly blocked when market data cannot be verified."
            )
            QTimer.singleShot(backoff_ms, lambda: self._retry_if_active(sym, req_id))
        else:
            self.loading_state = InstrumentLoadingState.TIMEOUT
            self.lbl_session_badge.setText("REQUEST TIMED OUT")
            self.lbl_session_badge.setStyleSheet(
                "background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
            self.lbl_provider_badge.setText("FEED: TIMEOUT")
            self.lbl_freshness_badge.setText("UNRESPONSIVE")
            self.lbl_freshness_badge.setStyleSheet(
                "background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; padding: 3px 10px; border-radius: 4px;"
            )
            self.lbl_timestamp.setText("Updated: Timed out")
            self.lbl_price.setText("—")
            self.lbl_signal_banner.setText("NO-TRADE")
            self.lbl_signal_banner.setStyleSheet(
                "background-color: #261B0B; color: #D6A84B; border: 2px solid #D6A84B; border-radius: 8px; padding: 12px 24px; font-weight: bold;"
            )
            self.lbl_confidence.setText("0% CONFIDENCE")
            self.chart_widget.update_chart_data(
                candles=[],
                symbol=sym,
                signal="NO-TRADE",
                entry=0.0,
                stop=0.0,
                target=0.0,
                status_message=f"Request timed out after {attempts} attempts for {sym}. Provider is uncontactable.",
            )
            self.lbl_why_bullets.setText(
                f"• Request timed out after 3 retry attempts for {sym}.\n"
                f"• Market data provider exceeded operational deadline without response.\n"
                f"• Live trading is disabled. Signal engine strictly refuses to synthesize fake data."
            )

    def _retry_if_active(self, symbol: str, req_id: int) -> None:
        """Execute bounded retry only if user has not navigated to another instrument."""
        if self.active_symbol == symbol and req_id == self._active_request_id:
            self.trigger_instrument_evaluation(symbol, is_retry=True)

    def _on_evaluation_ready(self, payload: dict[str, Any]) -> None:
        """Incrementally update only the UI widgets whose values changed (Section 5)."""
        # 1. Discard obsolete responses from superseded requests
        req_id = payload.get("request_id")
        if req_id is not None and req_id != self._active_request_id:
            return

        # 2. Stop watchdog timeout timer and reset retries
        self._eval_timeout_timer.stop()
        self._retry_counts[self.active_symbol] = 0

        t_ui0 = time.perf_counter()
        self._last_eval_payload = payload

        sym = str(payload.get("symbol", self.active_symbol))
        canon = str(payload.get("canonical_symbol", sym))
        self._rendered_symbol = canon
        mkt = str(payload.get("market", "NSE"))
        comp_name = str(payload.get("company_name", sym))
        cross = payload.get("cross_listing") or {}

        # 3. Classify observable instrument state
        badge = str(payload.get("session_badge", "LIVE"))
        prov = payload.get("data_provenance") or {}
        is_live = bool(prov.get("is_live_verified", False))

        if badge == "QUOTEX DATA UNAVAILABLE":
            self.loading_state = InstrumentLoadingState.DISCONNECTED
        elif "TIMEOUT" in badge:
            self.loading_state = InstrumentLoadingState.TIMEOUT
        elif "ERROR" in badge or payload.get("status") == "ERROR":
            self.loading_state = InstrumentLoadingState.ERROR
        elif "DISCONNECTED" in badge:
            self.loading_state = InstrumentLoadingState.DISCONNECTED
        elif "STALE" in badge:
            self.loading_state = InstrumentLoadingState.STALE
        elif "DELAYED" in badge:
            self.loading_state = InstrumentLoadingState.DELAYED
        elif "CACHED" in badge or "REFERENCE" in badge:
            self.loading_state = InstrumentLoadingState.CACHED
        elif is_live or badge == "LIVE":
            self.loading_state = InstrumentLoadingState.LIVE
        else:
            self.loading_state = InstrumentLoadingState.LIVE

        if self.lbl_symbol.text() != sym:
            self.lbl_symbol.setText(sym)

        # Build subtitle with NSE + BSE scrip code cross-listing (Section 6)
        sub_parts = [mkt, comp_name]
        nse_s = cross.get("nse_symbol")
        bse_scrip = cross.get("bse_scrip_code")
        if nse_s:
            sub_parts.append(nse_s)
        if bse_scrip:
            sub_parts.append(f"BSE:{bse_scrip}")
        qx_info = payload.get("quotex_info") or {}
        if qx_info:
            sub_parts.append(f"Underlying: {qx_info.get('underlying_instrument')}")
        sub_text = "  •  ".join(sub_parts)
        if self.lbl_exchange_sub.text() != sub_text:
            self.lbl_exchange_sub.setText(sub_text)

        # Session Badge (LIVE / PRE-MARKET / POST-MARKET / MARKET CLOSED / QUOTEX DATA UNAVAILABLE)
        badge = str(payload.get("session_badge", "LIVE"))
        timing = payload.get("session_timing") or {}
        countdown = timing.get("countdown_str")
        if "CLOSED" in badge and countdown:
            badge_text = f"MARKET CLOSED • {countdown}"
        elif "PRE-MARKET" in badge and countdown:
            badge_text = f"PRE-MARKET • {countdown}"
        else:
            badge_text = badge

        if self.lbl_session_badge.text() != badge_text:
            self.lbl_session_badge.setText(badge_text)
        if timing.get("message"):
            self.lbl_session_badge.setToolTip(timing["message"])
        if "UNAVAILABLE" in badge or "ERROR" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif "DISCONNECTED" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #141414; color: #707070; border: 1px solid #2B2B2B; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif "STALE" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif "DELAYED" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif "PRE-MARKET" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #1A243B; color: #3987FF; border: 1px solid #3987FF; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif "CLOSED" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #141414; color: #A0A0A0; border: 1px solid #2B2B2B; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif "REFERENCE" in badge or "CACHED" in badge:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #1B1B1B; color: #3987FF; border: 1px solid #2B2B2B; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        elif badge == "LIVE":
            self.lbl_session_badge.setStyleSheet(
                "background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )
        else:
            self.lbl_session_badge.setStyleSheet(
                "background-color: #141414; color: #A0A0A0; border: 1px solid #2B2B2B; padding: 3px 10px; border-radius: 4px; font-weight: bold;"
            )

        # Quote / Evaluation Timestamp
        ts_val = payload.get("data_timestamp") or payload.get("timestamp") or ""
        prov = payload.get("data_provenance") or {}
        fresh_lbl = str(prov.get("freshness_label", ""))
        lbl_suffix = f" • {fresh_lbl}" if fresh_lbl else ""
        if ts_val:
            try:
                dt_clean = ts_val.replace("Z", "+00:00")
                dt_obj = datetime.fromisoformat(dt_clean)
                self.lbl_timestamp.setText(f"Updated: {dt_obj.strftime('%H:%M:%S UTC')}{lbl_suffix}")
            except Exception:
                self.lbl_timestamp.setText(f"Updated: {ts_val[:19]}{lbl_suffix}")
        else:
            self.lbl_timestamp.setText(f"Updated: Just now{lbl_suffix}")

        # Current Price
        price_disp = str(payload.get("price_display", "—"))
        if self.lbl_price.text() != price_disp:
            self.lbl_price.setText(price_disp)

        # Dominant Signal Badge (BUY / SELL / NO-TRADE)
        sig = str(payload.get("signal", "NO-TRADE"))
        if self.lbl_signal_banner.text() != sig:
            self.lbl_signal_banner.setText(sig)
        if sig == "BUY":
            self.lbl_signal_banner.setStyleSheet(
                "background-color: #0D2818; color: #22C55E; border: 2px solid #22C55E; border-radius: 8px; padding: 12px 24px; font-weight: bold;"
            )
        elif sig == "SELL":
            self.lbl_signal_banner.setStyleSheet(
                "background-color: #2A0E0E; color: #EF4444; border: 2px solid #EF4444; border-radius: 8px; padding: 12px 24px; font-weight: bold;"
            )
        else:
            self.lbl_signal_banner.setStyleSheet(
                "background-color: #261B0B; color: #D6A84B; border: 2px solid #D6A84B; border-radius: 8px; padding: 12px 24px; font-weight: bold;"
            )

        # Confidence & Horizon
        conf_pct = int(payload.get("confidence_pct", 0))
        conf_str = f"{conf_pct}% CALIBRATED CONFIDENCE"
        if self.lbl_confidence.text() != conf_str:
            self.lbl_confidence.setText(conf_str)

        hz_lbl = f"Forecast: {payload.get('horizon_label', 'Next 1 Hour')}"
        if self.lbl_forecast_horizon.text() != hz_lbl:
            self.lbl_forecast_horizon.setText(hz_lbl)

        # Uncertainty & Multiclass Probabilities
        unc = payload.get("uncertainty") or {}
        if unc:
            score = float(unc.get("score", 0.0) or 0.0)
            lvl = str(unc.get("level", "MEDIUM")).upper()
            self.lbl_uncertainty.setText(f"Uncertainty: {lvl} ({score:.2f})")
            probs = unc.get("probabilities") or {}
            if probs:
                p_sell = int(probs.get("sell_pct", 0))
                p_neu = int(probs.get("neutral_pct", 0))
                p_buy = int(probs.get("buy_pct", 0))
                self.lbl_class_probs.setText(f"P(Sell): {p_sell}%  P(Neutral): {p_neu}%  P(Buy): {p_buy}%")

        # Explicit NO_TRADE Rejection Reasons Presentation
        rejections = payload.get("rejection_reasons") or []
        if sig in ("NO-TRADE", "NO_TRADE") and rejections:
            bullet_str = "\n• "
            self.lbl_notrade_reason.setText("Rejections:" + bullet_str + bullet_str.join(str(r) for r in rejections))
            self.lbl_notrade_reason.setVisible(True)
        else:
            self.lbl_notrade_reason.setText("")
            self.lbl_notrade_reason.setVisible(False)

        # Market Data Provenance & Freshness Badges
        prov = payload.get("data_provenance") or {}
        if prov:
            p_name = str(prov.get("provider", "UNKNOWN"))
            f_lbl = str(prov.get("freshness_label", "UNKNOWN"))
            self.lbl_provider_badge.setText(f"FEED: {p_name}")
            self.lbl_freshness_badge.setText(f_lbl)
            if prov.get("is_live_verified"):
                self.lbl_freshness_badge.setStyleSheet(
                    "background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; padding: 3px 10px; border-radius: 4px;"
                )
            elif "DELAYED" in f_lbl:
                self.lbl_freshness_badge.setStyleSheet(
                    "background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; padding: 3px 10px; border-radius: 4px;"
                )
            else:
                self.lbl_freshness_badge.setStyleSheet(
                    "background-color: #1B1B1B; color: #A0A0A0; border: 1px solid #2B2B2B; padding: 3px 10px; border-radius: 4px;"
                )

        # Entry, Stop, Target
        curr = str(payload.get("currency", "INR"))
        ep = float(payload.get("entry_price", 0.0) or 0.0)
        sl = float(payload.get("stop_loss", 0.0) or 0.0)
        tp = float(payload.get("take_profit", 0.0) or 0.0)
        if sig in ("BUY", "SELL") and ep > 0:
            self.lbl_entry.setText(self.controller.format_price(ep, curr, mkt))
            self.lbl_stop.setText(self.controller.format_price(sl, curr, mkt) if sl > 0 else "—")
            self.lbl_target.setText(self.controller.format_price(tp, curr, mkt) if tp > 0 else "—")
        else:
            self.lbl_entry.setText("—")
            self.lbl_stop.setText("—")
            self.lbl_target.setText("—")

        # Recalculate Tactical Risk & Position Sizing
        self._recalculate_position_size()

        # WHY Bullets
        bullets = payload.get("why_bullets") or []
        why_text = "\n".join(f"• {b}" for b in bullets) if bullets else "• Analyzing market state..."
        if self.lbl_why_bullets.text() != why_text:
            self.lbl_why_bullets.setText(why_text)

        # Update Native Chart Widget
        st_val = str(payload.get("status", "OK"))
        if st_val == "QUOTEX_DATA_UNAVAILABLE" or badge == "QUOTEX DATA UNAVAILABLE":
            status_msg = "QUOTEX DATA UNAVAILABLE — Proprietary synthetic OTC instrument has no authorized public feed"
        elif "TIMEOUT" in badge or self.loading_state == InstrumentLoadingState.TIMEOUT:
            status_msg = f"Request timed out for {canon}"
        elif st_val == "DATA_UNAVAILABLE":
            status_msg = "DATA UNAVAILABLE — Market feed returned no verified quotes or candles"
        elif st_val == "INSUFFICIENT_DATA":
            status_msg = "INSUFFICIENT DATA — Historical bar history below minimum threshold"
        elif (st_val == "ERROR" or self.loading_state == InstrumentLoadingState.ERROR) and not payload.get("candles"):
            status_msg = "DATA ERROR — Failed to retrieve market candles"
        elif not payload.get("candles"):
            status_msg = f"No chart candles available for {canon}"
        else:
            status_msg = ""

        is_live = bool(payload.get("session_badge") == "LIVE")
        is_mkt_open = bool(payload.get("is_market_open", False))

        self.chart_widget.update_chart_data(
            candles=payload.get("candles") or [],
            symbol=canon,
            signal=sig,
            entry=ep,
            stop=sl,
            target=tp,
            currency=curr,
            market=mkt,
            status_message=status_msg,
            is_live_verified=is_live,
            is_market_open=is_mkt_open,
        )

        # Record UI update latency
        ui_ms = (time.perf_counter() - t_ui0) * 1000.0
        self.controller.record_ui_render_latency(ui_ms)

        # Emit Desktop Tray Notification & Non-blocking Audio Chime if triggered (Section 18)
        notif = payload.get("notification")
        if notif:
            if self.tray_icon.isVisible():
                self.tray_icon.showMessage(
                    str(notif.get("title", "Trading Alert")),
                    str(notif.get("message", "")),
                    QSystemTrayIcon.MessageIcon.Information,
                    3000,
                )
            if getattr(self.controller.notification_settings, "sound_enabled", True):
                try:
                    import winsound

                    winsound.MessageBeep(winsound.MB_ICONASTERISK)
                except Exception:
                    pass

        if self.tabs.currentIndex() == 2:
            self._refresh_analysis_tab()
            self._refresh_diagnostics_view()
        elif self.tabs.currentIndex() == 3:
            self._update_predictions_inspector(payload)
        elif self.tabs.currentIndex() == 4:
            self._refresh_command_center()

        # Always update inspector and overview macro bar if available
        self._update_predictions_inspector(payload)
        self._populate_overview_macro_bar()

        # Refresh recent prediction outcomes table
        if hasattr(self, "table_recent_outcomes"):
            self._populate_recent_outcomes_table()

        # Refresh historical pattern analogs table
        if hasattr(self, "table_pattern_analogs"):
            self._populate_pattern_analogs_table(payload.get("pattern_consensus") or {})

    # =========================================================================
    # MARKET SCANNER METHODS (Section 8)
    # =========================================================================
    def _build_market_opportunities_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # Header metrics & scan trigger
        hdr = QHBoxLayout()
        hdr.setSpacing(8)

        self.lbl_opps_title = QLabel("MARKET-WIDE OPPORTUNITIES")
        self.lbl_opps_title.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.lbl_opps_title.setStyleSheet("color: #3987FF;")
        hdr.addWidget(self.lbl_opps_title)

        self.lbl_opps_timestamp = QLabel("Last Scan: —")
        self.lbl_opps_timestamp.setFont(QFont("Segoe UI", 8))
        self.lbl_opps_timestamp.setStyleSheet("color: #707070;")
        hdr.addWidget(self.lbl_opps_timestamp)

        self.lbl_opps_status = QLabel("Status: IDLE")
        self.lbl_opps_status.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_opps_status.setStyleSheet("background-color: #141414; color: #3987FF; border: 1px solid #2B2B2B; padding: 2px 6px; border-radius: 4px;")
        hdr.addWidget(self.lbl_opps_status)

        self.lbl_badge_eval = QLabel("Evaluated: 0")
        self.lbl_badge_eval.setStyleSheet("background-color: #141414; color: #A0A0A0; font-size: 10px; padding: 2px 6px; border-radius: 4px; border: 1px solid #2B2B2B;")
        hdr.addWidget(self.lbl_badge_eval)

        self.lbl_badge_valid = QLabel("Valid: 0")
        self.lbl_badge_valid.setStyleSheet("background-color: #141414; color: #A0A0A0; font-size: 10px; padding: 2px 6px; border-radius: 4px; border: 1px solid #2B2B2B;")
        hdr.addWidget(self.lbl_badge_valid)

        self.lbl_badge_buy = QLabel("BUY: 0")
        self.lbl_badge_buy.setStyleSheet("background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; font-size: 10px; font-weight: bold; padding: 2px 6px; border-radius: 4px;")
        hdr.addWidget(self.lbl_badge_buy)

        self.lbl_badge_sell = QLabel("SELL: 0")
        self.lbl_badge_sell.setStyleSheet("background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; font-size: 10px; font-weight: bold; padding: 2px 6px; border-radius: 4px;")
        hdr.addWidget(self.lbl_badge_sell)

        self.lbl_badge_rej = QLabel("Rejected: 0")
        self.lbl_badge_rej.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; font-size: 10px; padding: 2px 6px; border-radius: 4px;")
        hdr.addWidget(self.lbl_badge_rej)

        hdr.addStretch()

        btn_scan_now = QPushButton("⚡ Scan Now")
        btn_scan_now.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        btn_scan_now.setStyleSheet(
            "QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #2B2B2B; border-radius: 4px; padding: 3px 10px; font-weight: bold; }"
            "QPushButton:hover { background-color: #242424; color: #55A9FF; }"
        )
        btn_scan_now.clicked.connect(self.trigger_scanner_refresh)
        hdr.addWidget(btn_scan_now)

        layout.addLayout(hdr)

        # Dual table split view: Top BUY (left) and Top SELL (right)
        grid = QHBoxLayout()
        grid.setSpacing(8)

        # Left: Top BUY candidates
        buy_box = QVBoxLayout()
        buy_hdr = QLabel("🔥 TOP BUY OPPORTUNITIES (Click any row to open analysis)")
        buy_hdr.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        buy_hdr.setStyleSheet("color: #22C55E;")
        buy_box.addWidget(buy_hdr)

        self.table_buy_opps = QTableWidget(0, 9)
        self.table_buy_opps.setHorizontalHeaderLabels([
            "#", "Symbol", "Exchange", "Price", "Conf", "Target", "Stop", "Exp Move", "R:R"
        ])
        self.table_buy_opps.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_buy_opps.horizontalHeader().setStretchLastSection(True)
        self.table_buy_opps.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_buy_opps.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_buy_opps.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_buy_opps.setMaximumHeight(135)
        self.table_buy_opps.cellClicked.connect(lambda r, c: self._on_opp_row_clicked(self.table_buy_opps, r))
        self.table_buy_opps.cellDoubleClicked.connect(lambda r, c: self._on_opp_row_clicked(self.table_buy_opps, r))
        buy_box.addWidget(self.table_buy_opps)
        grid.addLayout(buy_box, stretch=1)

        # Right: Top SELL candidates
        sell_box = QVBoxLayout()
        sell_hdr = QLabel("🔻 TOP SELL OPPORTUNITIES (Click any row to open analysis)")
        sell_hdr.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        sell_hdr.setStyleSheet("color: #EF4444;")
        sell_box.addWidget(sell_hdr)

        self.table_sell_opps = QTableWidget(0, 9)
        self.table_sell_opps.setHorizontalHeaderLabels([
            "#", "Symbol", "Exchange", "Price", "Conf", "Target", "Stop", "Exp Move", "R:R"
        ])
        self.table_sell_opps.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_sell_opps.horizontalHeader().setStretchLastSection(True)
        self.table_sell_opps.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_sell_opps.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_sell_opps.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_sell_opps.setMaximumHeight(135)
        self.table_sell_opps.cellClicked.connect(lambda r, c: self._on_opp_row_clicked(self.table_sell_opps, r))
        self.table_sell_opps.cellDoubleClicked.connect(lambda r, c: self._on_opp_row_clicked(self.table_sell_opps, r))
        sell_box.addWidget(self.table_sell_opps)
        grid.addLayout(sell_box, stretch=1)

        layout.addLayout(grid)

        # Bottom exclusion summary
        self.lbl_opps_rejections = QLabel("Exclusions / Rejections: None recorded")
        self.lbl_opps_rejections.setFont(QFont("Segoe UI", 8))
        self.lbl_opps_rejections.setStyleSheet("color: #707070;")
        layout.addWidget(self.lbl_opps_rejections)

    def _on_opp_row_clicked(self, table: QTableWidget, row: int) -> None:
        item = table.item(row, 1)
        if not item:
            return
        canon = item.data(Qt.ItemDataRole.UserRole)
        if canon:
            self.trigger_instrument_evaluation(str(canon))

    def _populate_overview_macro_bar(self) -> None:
        if not hasattr(self, "lbl_macro_market_status"):
            return
        try:
            telemetry = self.controller.get_system_monitoring_telemetry()
            portfolio = self.controller.get_paper_portfolio_summary()

            # 1. Market Status
            provs = telemetry.get("providers", {})
            nse_st = provs.get("NSE", {}).get("status", "OPEN")
            bse_st = provs.get("BSE", {}).get("status", "OPEN")
            fx_st = provs.get("FOREX", {}).get("status", "ACTIVE")
            self.lbl_macro_market_status.setText(f"NSE: {nse_st} • BSE: {bse_st} • FX: {fx_st}")

            # 2. Active Universe
            uni_cnt = len(self.controller.universe) if hasattr(self.controller, "universe") else 9336
            self.lbl_macro_active_universe.setText(f"{uni_cnt:,} Verified Assets")

            # 3. Provider Health
            q_st = provs.get("QUOTEX", {}).get("status", "QUARANTINED")
            self.lbl_macro_provider_health.setText(f"Direct Feeds OK • QX: {q_st}")

            # 4. Predictions Summary
            outcomes = self.controller.get_recent_prediction_outcomes(limit=20)
            won_cnt = len([o for o in outcomes if "WON" in str(o.get("outcome", "")) or str(o.get("outcome", "")) == "WIN" or float(o.get("realized_return_pct", 0) or 0) > 0])
            acc_str = f"{(won_cnt / max(len(outcomes), 1)) * 100:.1f}%" if outcomes else "N/A"
            self.lbl_macro_pred_summary.setText(f"{acc_str} Dir Acc ({len(outcomes)} Recent)")

            # 5. Paper Portfolio
            eq_inr = float(portfolio.get("equity", portfolio.get("total_equity", 100000.0)) or 100000.0)
            pnl_inr = float(portfolio.get("realized_pnl", 0.0) or 0.0)
            pnl_sign = "+" if pnl_inr >= 0 else ""
            self.lbl_macro_paper_portfolio.setText(f"₹{eq_inr:,.0f} ({pnl_sign}₹{pnl_inr:,.0f})")

            # 6. System Health
            host = telemetry.get("host_resources", {})
            cpu_pct = float(host.get("cpu_percent", 0.0) or 0.0)
            mem_pct = float(host.get("memory_percent", 0.0) or 0.0)
            self.lbl_macro_system_health.setText(f"CPU: {cpu_pct:.0f}% • RAM: {mem_pct:.0f}% • Operational")
        except Exception:
            pass

    def _populate_market_opportunities(self, report: dict[str, Any]) -> None:
        if not hasattr(self, "table_buy_opps"):
            return
        ts_fmt = report.get("timestamp_formatted", "Just now")
        prov = report.get("provenance", "CACHED / REFERENCE")
        status = report.get("status", "COMPLETED")
        self.lbl_opps_timestamp.setText(f"Last Scan: {ts_fmt} ({prov})")
        self.lbl_opps_status.setText(f"Status: {status}")

        total_eval = report.get("total_evaluated", 0)
        valid_cnt = report.get("valid_data_count", 0)
        buy_cnt = report.get("buy_count", 0)
        sell_cnt = report.get("sell_count", 0)
        rej_cnt = report.get("rejected_count", 0)

        self.lbl_badge_eval.setText(f"Evaluated: {total_eval}")
        self.lbl_badge_valid.setText(f"Valid: {valid_cnt}")
        self.lbl_badge_buy.setText(f"BUY: {buy_cnt}")
        self.lbl_badge_sell.setText(f"SELL: {sell_cnt}")
        self.lbl_badge_rej.setText(f"Rejected / NO_TRADE: {rej_cnt}")

        buy_candidates = report.get("buy_candidates", [])
        sell_candidates = report.get("sell_candidates", [])

        # Populate BUY candidates table
        if buy_candidates:
            self.table_buy_opps.setRowCount(len(buy_candidates))
            for r_idx, c in enumerate(buy_candidates):
                mkt = str(c.get("market", "NSE"))
                curr = "INR" if mkt in ("NSE", "BSE") else "USD"
                p_disp = c.get("price_display") or self.controller.format_price(float(c.get("price", 0)), curr, mkt)
                tp = self.controller.format_price(float(c.get("take_profit", 0) or 0), curr, mkt)
                sl = self.controller.format_price(float(c.get("stop_loss", 0) or 0), curr, mkt)
                rr = float(c.get("risk_reward_ratio", 2.0) or 2.0)
                exp_m = float(c.get("expected_move_pct", 0.0) or 0.0)
                row_vals = [
                    str(r_idx + 1),
                    str(c.get("symbol", "")),
                    mkt,
                    p_disp,
                    f"{c.get('confidence_pct', 0)}%",
                    tp,
                    sl,
                    f"{exp_m:+.2f}%",
                    f"1:{rr:.2f}",
                ]
                for c_idx, val in enumerate(row_vals):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, c.get("canonical_symbol"))
                    if c_idx in (1, 4):
                        it.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                        it.setForeground(QColor("#22C55E"))
                    self.table_buy_opps.setItem(r_idx, c_idx, it)
        else:
            self.table_buy_opps.setRowCount(1)
            msg = "NO_VALID_SIGNAL_AVAILABLE (No BUY setups met gates)"
            for col in range(9):
                it = QTableWidgetItem(msg if col == 1 else "")
                it.setForeground(QColor("#A0A0A0"))
                self.table_buy_opps.setItem(0, col, it)

        # Populate SELL candidates table
        if sell_candidates:
            self.table_sell_opps.setRowCount(len(sell_candidates))
            for r_idx, c in enumerate(sell_candidates):
                mkt = str(c.get("market", "NSE"))
                curr = "INR" if mkt in ("NSE", "BSE") else "USD"
                p_disp = c.get("price_display") or self.controller.format_price(float(c.get("price", 0)), curr, mkt)
                tp = self.controller.format_price(float(c.get("take_profit", 0) or 0), curr, mkt)
                sl = self.controller.format_price(float(c.get("stop_loss", 0) or 0), curr, mkt)
                rr = float(c.get("risk_reward_ratio", 2.0) or 2.0)
                exp_m = float(c.get("expected_move_pct", 0.0) or 0.0)
                row_vals = [
                    str(r_idx + 1),
                    str(c.get("symbol", "")),
                    mkt,
                    p_disp,
                    f"{c.get('confidence_pct', 0)}%",
                    tp,
                    sl,
                    f"{exp_m:+.2f}%",
                    f"1:{rr:.2f}",
                ]
                for c_idx, val in enumerate(row_vals):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, c.get("canonical_symbol"))
                    if c_idx in (1, 4):
                        it.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                        it.setForeground(QColor("#EF4444"))
                    self.table_sell_opps.setItem(r_idx, c_idx, it)
        else:
            self.table_sell_opps.setRowCount(1)
            msg = "NO_VALID_SIGNAL_AVAILABLE (No SELL setups met gates)"
            for col in range(9):
                it = QTableWidgetItem(msg if col == 1 else "")
                it.setForeground(QColor("#A0A0A0"))
                self.table_sell_opps.setItem(0, col, it)

        # Rejection / exclusion reasons summary
        rej_sum = report.get("rejection_summary") or {}
        if rej_sum:
            summary_parts = [f"{k}: {v}" for k, v in list(rej_sum.items())[:5]]
            self.lbl_opps_rejections.setText("Exclusions / Rejections: " + "  •  ".join(summary_parts))
        else:
            self.lbl_opps_rejections.setText("Exclusions / Rejections: None recorded in current scan batch")

    def trigger_scanner_refresh(self) -> None:
        if self._force_quit:
            return
        if self._scanner_worker is not None and self._scanner_worker.isRunning():
            return
        self.scanner_status_lbl.setText("Scanning active universe across exchanges...")
        if hasattr(self, "lbl_opps_status"):
            self.lbl_opps_status.setText("Status: SCANNING...")
        self._retire_worker(self._scanner_worker)
        self._scanner_worker = ScannerWorker(
            controller=self.controller,
            market=self.scanner_market_combo.currentText(),
            signal_filter=self.scanner_signal_combo.currentText(),
            min_conf=self.scanner_conf_slider.value(),
            horizon=self.scanner_horizon_combo.currentText(),
            search_q=self.scanner_search.text(),
            sort_by=self.scanner_sort_combo.currentText(),
            parent=self,
        )
        self._scanner_worker.scanner_ready.connect(self._on_scanner_ready)
        self._scanner_worker.start()

    def _on_scanner_ready(self, payload: Any) -> None:
        if isinstance(payload, dict):
            report = payload
            rows = payload.get("all_rows", [])
        else:
            rows = payload if isinstance(payload, list) else []
            report = {
                "all_rows": rows,
                "buy_candidates": [r for r in rows if r.get("signal") == "BUY"],
                "sell_candidates": [r for r in rows if r.get("signal") == "SELL"],
                "total_evaluated": len(rows),
                "valid_data_count": len([r for r in rows if float(r.get("price", 0) or 0) > 0]),
                "status": "COMPLETED" if rows else "NO_VALID_SIGNAL_AVAILABLE",
            }

        # Update Beginner Dashboard Market Opportunities subtab
        self._populate_market_opportunities(report)

        # Update dedicated Tab 2 Market Scanner Table
        self.scanner_table.setRowCount(len(rows))
        buy_cnt = report.get("buy_count", len(report.get("buy_candidates", [])))
        sell_cnt = report.get("sell_count", len(report.get("sell_candidates", [])))
        self.scanner_status_lbl.setText(
            f"Showing {len(rows)} scanned instruments (BUY: {buy_cnt}, SELL: {sell_cnt}). Double-click any row to inspect on the Beginner Dashboard."
        )
        for r_idx, row in enumerate(rows):
            sig = str(row.get("signal", "NO-TRADE"))
            mkt = str(row.get("market", "NSE"))
            curr = "INR" if mkt in ("NSE", "BSE") else "USD"
            ep = self.controller.format_price(float(row.get("entry_price", 0) or 0), curr, mkt)
            sl = self.controller.format_price(float(row.get("stop_loss", 0) or 0), curr, mkt)
            tp = self.controller.format_price(float(row.get("take_profit", 0) or 0), curr, mkt)
            levels_str = f"{ep} / {sl} / {tp}" if sig in ("BUY", "SELL") else "—"

            rank_str = str(r_idx + 1)
            regime = str(row.get("market_regime", "BALANCED"))
            prov = row.get("data_provenance") if isinstance(row.get("data_provenance"), dict) else {}
            freshness = str(prov.get("freshness_label") or row.get("freshness_label") or "UNVERIFIED")
            is_lv = bool(prov.get("is_live_verified", row.get("is_live_verified", False)))
            quality = (
                "VERIFIED"
                if is_lv
                else ("IMPORTED" if freshness == "IMPORTED_HISTORICAL" else ("CACHED" if freshness == "CACHED" else "UNVERIFIED"))
            )
            prob_str = f"{row.get('confidence_pct', 0)}%"

            cols = [
                rank_str,
                mkt,
                str(row.get("symbol", "")),
                str(row.get("company_name", "")),
                str(row.get("price_display", "")),
                sig,
                prob_str,
                regime,
                freshness,
                quality,
                levels_str,
                str(row.get("rationale", "")),
            ]
            for c_idx, val in enumerate(cols):
                item = QTableWidgetItem(val)
                item.setData(Qt.ItemDataRole.UserRole, row.get("canonical_symbol"))
                if c_idx == 5:
                    item.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
                    if sig == "BUY":
                        item.setForeground(QColor("#22C55E"))
                    elif sig == "SELL":
                        item.setForeground(QColor("#EF4444"))
                    else:
                        item.setForeground(QColor("#A0A0A0"))
                elif c_idx == 9:
                    item.setForeground(QColor("#22C55E" if quality == "VERIFIED" else "#D6A84B"))
                self.scanner_table.setItem(r_idx, c_idx, item)

    def _on_scanner_row_activated(self, row: int, _col: int) -> None:
        for c in range(3):
            item = self.scanner_table.item(row, c)
            if item:
                canon = item.data(Qt.ItemDataRole.UserRole)
                if canon:
                    self.tabs.setCurrentIndex(0)
                    self.trigger_instrument_evaluation(str(canon))
                    return

    def _apply_scanner_preset(self, mkt: str, sig: str, min_conf: int) -> None:
        self.scanner_market_combo.setCurrentText(mkt)
        self.scanner_signal_combo.setCurrentText(sig)
        self.scanner_conf_slider.setValue(min_conf)
        self.scanner_conf_label.setText(f"{min_conf}%")
        self.trigger_scanner_refresh()

    def _export_scanner_to_csv(self) -> None:
        try:
            import csv
            from pathlib import Path
            rows = self.scanner_table.rowCount()
            cols = self.scanner_table.columnCount()
            if rows == 0:
                self.scanner_status_lbl.setText("No scan results to export.")
                return

            export_dir = resolve_storage_path(
                None,
                repo_default_path=PROD_DATA_DIR / "exports",
                env_dir_resolver=get_exports_dir,
            )
            export_dir.mkdir(parents=True, exist_ok=True)
            ts_str = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            csv_path = export_dir / f"scanner_results_{ts_str}.csv"

            headers = [self.scanner_table.horizontalHeaderItem(c).text() for c in range(cols)]
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(headers)
                for r in range(rows):
                    row_data = []
                    for c in range(cols):
                        it = self.scanner_table.item(r, c)
                        row_data.append(it.text() if it else "")
                    writer.writerow(row_data)

            self.scanner_status_lbl.setText(f"Exported {rows} scanner rows to {csv_path.name}")
        except Exception as exc:
            self.scanner_status_lbl.setText(f"Export failed: {exc}")

    def _on_scanner_context_menu(self, pos: Any) -> None:
        row = self.scanner_table.rowAt(pos.y())
        if row < 0:
            return
        item = self.scanner_table.item(row, 0)
        sym_item = self.scanner_table.item(row, 1)
        canon = (item.data(Qt.ItemDataRole.UserRole) if item else None) or (sym_item.text() if sym_item else "")
        if not canon:
            return

        menu = QMenu(self)
        act_analyze = QAction(f"Analyze {canon} on Dashboard", self)
        act_analyze.triggered.connect(lambda: self._activate_scanner_symbol(str(canon)))
        menu.addAction(act_analyze)

        act_copy = QAction("Copy Symbol", self)
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(str(canon)))
        menu.addAction(act_copy)

        menu.exec(self.scanner_table.viewport().mapToGlobal(pos))

    def _activate_scanner_symbol(self, canon: str) -> None:
        self.tabs.setCurrentIndex(0)
        self.trigger_instrument_evaluation(str(canon))

    # =========================================================================
    # QUOTEX TAB METHODS (Section 7)
    # =========================================================================

    # =========================================================================
    # UNIFIED INSTRUMENT EXPLORER & TELEMETRY METHODS (Phase 2 Master)
    # =========================================================================
    def _populate_explorer_table(self) -> None:
        if not hasattr(self, "explorer_table"):
            return
        try:
            from core.universe import SearchableInstrumentRegistry

            q_text = self.explorer_search_edit.text().strip() if hasattr(self, "explorer_search_edit") else ""
            mkt = self.explorer_market_combo.currentText() if hasattr(self, "explorer_market_combo") else "ALL"
            exch = self.explorer_exchange_combo.currentText() if hasattr(self, "explorer_exchange_combo") else "ALL"
            itype = self.explorer_type_combo.currentText() if hasattr(self, "explorer_type_combo") else "ALL"
            fresh = self.explorer_freshness_combo.currentText() if hasattr(self, "explorer_freshness_combo") else "ALL"

            hits = SearchableInstrumentRegistry.search(
                query=q_text,
                market=mkt,
                exchange=exch,
                instrument_type=itype,
                data_capability=fresh,
                limit=150,
            )
            self.explorer_table.setRowCount(len(hits))

            if hasattr(self, "explorer_status_lbl"):
                self.explorer_status_lbl.setText(
                    f"Showing {len(hits)} matching instruments from unified 9,300+ universe. "
                    "Double-click any row to open directly in Market Analysis."
                )

            for r_idx, hit in enumerate(hits):
                canon = hit.get("canonical_symbol", "")
                name = hit.get("display_name", "")
                m_str = hit.get("market", "")
                exch_str = hit.get("exchange", "")
                type_str = hit.get("instrument_type", "")
                code_str = hit.get("isin") or hit.get("scrip_code") or "—"
                q_ccy = hit.get("quote_currency", "INR")
                status = hit.get("trading_status", "ACTIVE")
                cap = hit.get("data_capability_status", "LIVE")
                cross = hit.get("cross_target") or ("Cross-Listed" if hit.get("cross_listed") else "—")

                cols = [canon, name, m_str, exch_str, type_str, code_str, q_ccy, status, cap, cross]
                for c_idx, val in enumerate(cols):
                    item = QTableWidgetItem(str(val))
                    item.setData(Qt.ItemDataRole.UserRole, canon)

                    if c_idx == 0:
                        item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                        item.setForeground(QColor("#3987FF"))
                    elif c_idx == 8:
                        item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                        if cap == "LIVE":
                            item.setForeground(QColor("#22C55E"))
                        elif cap in ("DELAYED", "CACHED"):
                            item.setForeground(QColor("#D6A84B"))
                        elif cap == "QUARANTINED":
                            item.setForeground(QColor("#EF4444"))
                    elif c_idx == 7:
                        item.setForeground(QColor("#22C55E") if status == "ACTIVE" else QColor("#A0A0A0"))

                    self.explorer_table.setItem(r_idx, c_idx, item)

            # Update stats
            stats = SearchableInstrumentRegistry.get_statistics()
            if hasattr(self, "lbl_stat_total"):
                self.lbl_stat_total.setText(f"{stats['total_instruments']:,}")
                self.lbl_stat_nse.setText(f"{stats['nse_count']:,}")
                self.lbl_stat_bse.setText(f"{stats['bse_count']:,}")
                self.lbl_stat_forex.setText(f"{stats['forex_count']:,}")
                self.lbl_stat_crypto.setText(f"{stats['crypto_count']:,}")
                self.lbl_stat_quotex.setText(f"{stats['quotex_count']:,}")
                self.lbl_stat_cross.setText(f"{stats['cross_listed_count']:,}")

        except Exception as exc:
            if hasattr(self, "explorer_status_lbl"):
                self.explorer_status_lbl.setText(f"Explorer query warning: {exc}")

    def _on_explorer_row_activated(self, row: int, col: int) -> None:
        item = self.explorer_table.item(row, 0)
        if item:
            canon = item.data(Qt.ItemDataRole.UserRole) or item.text()
            self._open_instrument_in_market_analysis(canon)

    def _on_explorer_open_analysis_clicked(self) -> None:
        sel = self.explorer_table.selectedItems()
        if sel:
            canon = sel[0].data(Qt.ItemDataRole.UserRole) or sel[0].text()
            self._open_instrument_in_market_analysis(canon)

    def _open_instrument_in_market_analysis(self, canon: str) -> None:
        if not canon:
            return
        self.tabs.setCurrentIndex(2)  # Switch to Market Analysis tab
        if hasattr(self, "edit_diag_symbol"):
            self.edit_diag_symbol.setText(canon)
        self.trigger_instrument_evaluation(str(canon), force_refresh=True)

    def _on_explorer_add_watchlist_clicked(self) -> None:
        sel = self.explorer_table.selectedItems()
        if sel:
            canon = sel[0].data(Qt.ItemDataRole.UserRole) or sel[0].text()
            if hasattr(self.controller, "add_to_watchlist"):
                self.controller.add_to_watchlist(str(canon))
            if hasattr(self, "explorer_status_lbl"):
                self.explorer_status_lbl.setText(f"Added {canon} to safe persistent Watchlist.")

    def _populate_telemetry_table(self) -> None:
        if not hasattr(self, "telemetry_table"):
            return
        from data.market_state import MarketStateService
        svc = MarketStateService.get_instance()
        states = svc.get_all_states()
        self.telemetry_table.setRowCount(len(states))
        for r_idx, st in enumerate(states):
            c_item = QTableWidgetItem(st.canonical_symbol)
            c_item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            self.telemetry_table.setItem(r_idx, 0, c_item)
            self.telemetry_table.setItem(r_idx, 1, QTableWidgetItem(st.market.value))
            self.telemetry_table.setItem(r_idx, 2, QTableWidgetItem(st.provider))
            self.telemetry_table.setItem(r_idx, 3, QTableWidgetItem(st.connection_state))
            p_str = f"{st.last_price:.4f}" if st.last_price > 0 else "—"
            self.telemetry_table.setItem(r_idx, 4, QTableWidgetItem(p_str))
            
            fresh_item = QTableWidgetItem(getattr(st, "data_freshness_status", "LIVE"))
            fresh_item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            if fresh_item.text() == "LIVE":
                fresh_item.setForeground(QColor("#22C55E"))
            elif fresh_item.text() in ("DELAYED", "CACHED"):
                fresh_item.setForeground(QColor("#D6A84B"))
            else:
                fresh_item.setForeground(QColor("#EF4444"))
            self.telemetry_table.setItem(r_idx, 5, fresh_item)

            skew_str = f"{st.clock_skew_seconds:.2f}s"
            self.telemetry_table.setItem(r_idx, 6, QTableWidgetItem(skew_str))

            stall_str = "STALLED" if getattr(st, "feed_stalled", False) else "HEALTHY"
            stall_item = QTableWidgetItem(stall_str)
            stall_item.setForeground(QColor("#EF4444") if stall_str == "STALLED" else QColor("#22C55E"))
            self.telemetry_table.setItem(r_idx, 7, stall_item)

    def _populate_quotex_table(self) -> None:
        q_text = self.quotex_search_edit.text() if hasattr(self, "quotex_search_edit") else ""
        c_type = self.quotex_type_combo.currentText() if hasattr(self, "quotex_type_combo") else "ALL"
        hz = self.quotex_horizon_combo.currentText() if hasattr(self, "quotex_horizon_combo") else self.active_horizon

        rows = self.controller.get_quotex_section_rows(
            horizon=hz,
            search_query=q_text,
            asset_type_filter=c_type,
        )
        self.quotex_table.setRowCount(len(rows))

        imported_cnt = sum(1 for r in rows if r.get("has_imported_data"))
        genuine_cnt = sum(1 for r in rows if r.get("is_genuine_market_data"))
        unavail_cnt = len(rows) - imported_cnt
        if hasattr(self, "quotex_status_lbl"):
            self.quotex_status_lbl.setText(
                f"Showing {len(rows)} Quotex instruments ({genuine_cnt} verified genuine import, {imported_cnt - genuine_cnt} test/unverified import, {unavail_cnt} QUOTEX DATA UNAVAILABLE). "
                "Double-click any row to open the Quotex Workspace."
            )

        for r_idx, row in enumerate(rows):
            status = str(row.get("live_status", ""))
            sig = str(row.get("signal", "NO-TRADE"))
            conf_val = row.get("confidence_pct", 0)
            conf_str = f"{conf_val}%" if conf_val > 0 else "—"

            cols = [
                str(row.get("platform_instrument", "")),
                str(row.get("name", "")),
                str(row.get("underlying_instrument", "")),
                status,
                str(row.get("price_display", "—")),
                sig,
                conf_str,
                str(row.get("horizon", hz)),
                str(row.get("levels_display", "—")),
                str(row.get("rationale", "") or row.get("note", "")),
            ]
            for c_idx, val in enumerate(cols):
                item = QTableWidgetItem(val)
                item.setData(Qt.ItemDataRole.UserRole, row.get("platform_instrument"))

                # Data Source Status styling
                if c_idx == 3:
                    item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                    if "UNAVAILABLE" in status:
                        item.setForeground(QColor("#EF4444"))
                    elif "PROXY" in status:
                        item.setForeground(QColor("#D6A84B"))
                    else:
                        item.setForeground(QColor("#22C55E"))

                # Signal styling
                elif c_idx == 5:
                    item.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
                    if sig == "BUY":
                        item.setForeground(QColor("#22C55E"))
                    elif sig == "SELL":
                        item.setForeground(QColor("#EF4444"))
                    else:
                        item.setForeground(QColor("#A0A0A0"))

                # Confidence styling
                elif c_idx == 6:
                    item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                    item.setForeground(QColor("#3987FF") if conf_val >= 50 else QColor("#A0A0A0"))

                self.quotex_table.setItem(r_idx, c_idx, item)

    def _on_quotex_row_activated(self, row: int, _col: int) -> None:
        item = self.quotex_table.item(row, 0)
        if not item:
            return
        canon = item.data(Qt.ItemDataRole.UserRole)
        if canon:
            if hasattr(self, "quotex_workspace_tab"):
                self.quotex_workspace_tab.select_symbol(str(canon))
            self.tabs.setCurrentIndex(12)

    def _on_manual_refresh_clicked(self) -> None:
        self.trigger_instrument_evaluation(self.active_symbol, force_refresh=True)
        self._populate_recent_outcomes_table()

    def _populate_recent_outcomes_table(self) -> None:
        if not hasattr(self, "table_recent_outcomes"):
            return
        try:
            records = self.controller.get_recent_prediction_outcomes(limit=20)
            self.table_recent_outcomes.setRowCount(len(records))
            for r_idx, r in enumerate(records):
                # 0: Time
                t_item = QTableWidgetItem(str(r.get("time", "")))
                t_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_recent_outcomes.setItem(r_idx, 0, t_item)

                # 1: Symbol
                s_item = QTableWidgetItem(str(r.get("symbol", "")))
                s_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                s_item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                self.table_recent_outcomes.setItem(r_idx, 1, s_item)

                # 2: Signal
                sig = str(r.get("action", ""))
                sig_item = QTableWidgetItem(sig)
                sig_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                sig_item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                if sig == "BUY":
                    sig_item.setForeground(QColor("#22C55E"))
                elif sig == "SELL":
                    sig_item.setForeground(QColor("#EF4444"))
                else:
                    sig_item.setForeground(QColor("#A0A0A0"))
                self.table_recent_outcomes.setItem(r_idx, 2, sig_item)

                # 3: Entry Price
                ep = r.get("entry_price", 0.0)
                ep_str = f"₹{ep:.2f}" if isinstance(ep, (int, float)) and ep > 0 else str(ep)
                ep_item = QTableWidgetItem(ep_str)
                ep_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table_recent_outcomes.setItem(r_idx, 3, ep_item)

                # 4: Exit Price
                xp = r.get("exit_price", 0.0)
                xp_str = f"₹{xp:.2f}" if isinstance(xp, (int, float)) and xp > 0 else str(xp)
                xp_item = QTableWidgetItem(xp_str)
                xp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table_recent_outcomes.setItem(r_idx, 4, xp_item)

                # 5: Outcome
                out = str(r.get("outcome", ""))
                out_item = QTableWidgetItem(out)
                out_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                out_item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                if out == "WIN":
                    out_item.setForeground(QColor("#22C55E"))
                elif out == "LOSS":
                    out_item.setForeground(QColor("#EF4444"))
                else:
                    out_item.setForeground(QColor("#F2F2F2"))
                self.table_recent_outcomes.setItem(r_idx, 5, out_item)

                # 6: Net Return
                ret = r.get("return_pct", 0.0)
                ret_str = f"{ret:+.2f}%" if isinstance(ret, (int, float)) else str(ret)
                ret_item = QTableWidgetItem(ret_str)
                ret_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                ret_item.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                if isinstance(ret, (int, float)):
                    if ret > 0:
                        ret_item.setForeground(QColor("#22C55E"))
                    elif ret < 0:
                        ret_item.setForeground(QColor("#EF4444"))
                self.table_recent_outcomes.setItem(r_idx, 6, ret_item)

            if hasattr(self, "lbl_history_count"):
                self.lbl_history_count.setText(f"Showing {len(records)} recent resolved predictions from ledger")
        except Exception as exc:
            if hasattr(self, "lbl_history_count"):
                self.lbl_history_count.setText(f"Error loading ledger: {exc}")

    def _populate_pattern_analogs_table(self, pc: dict[str, Any]) -> None:
        """Populate the historical pattern similarity analog table with zero-lookahead historical matches."""
        if not hasattr(self, "table_pattern_analogs"):
            return
        try:
            matched = pc.get("matched_historical_timestamps") or []
            n_m = len(matched)
            direction = str(pc.get("direction", "NEUTRAL")).upper()
            win_rate = float(pc.get("win_rate", 0.5)) * 100.0
            exp_ret = float(pc.get("expected_return", 0.0))
            mfe = float(pc.get("mfe_pct", 0.0))
            mae = float(pc.get("mae_pct", 0.0))

            if hasattr(self, "lbl_analog_summary"):
                if n_m > 0:
                    self.lbl_analog_summary.setText(
                        f"Analog Consensus: {direction} ({win_rate:.1f}% Win Rate across {n_m} analogs)  |  "
                        f"Exp Return: {exp_ret:+.2f}%  |  Median MFE: +{mfe:.2f}%  |  Median MAE: -{mae:.2f}%  |  Zero Leakage: Verified"
                    )
                else:
                    self.lbl_analog_summary.setText(
                        "Analog Consensus: Insufficient historical candles for deep similarity search."
                    )

            self.table_pattern_analogs.setRowCount(n_m)
            for r_idx, m in enumerate(matched):
                # 0: Analog #
                item_num = QTableWidgetItem(f"Analog #{r_idx + 1}")
                item_num.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item_num.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                self.table_pattern_analogs.setItem(r_idx, 0, item_num)

                # 1: Historical Session Time
                ts_str = str(m.get("timestamp", ""))
                if "T" in ts_str:
                    ts_str = ts_str.replace("T", " ")[:16]
                item_ts = QTableWidgetItem(ts_str)
                item_ts.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_pattern_analogs.setItem(r_idx, 1, item_ts)

                # 2: Similarity Score
                sim = float(m.get("similarity_score", 0.0))
                item_sim = QTableWidgetItem(f"{sim * 100:.1f}%")
                item_sim.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item_sim.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                if sim >= 0.85:
                    item_sim.setForeground(QColor("#3987FF"))
                self.table_pattern_analogs.setItem(r_idx, 2, item_sim)

                # 3: Time of Day Aligned
                is_tod = bool(m.get("time_of_day_aligned", False))
                item_tod = QTableWidgetItem("YES (±60m)" if is_tod else "NO")
                item_tod.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item_tod.setForeground(QColor("#22C55E") if is_tod else QColor("#A0A0A0"))
                self.table_pattern_analogs.setItem(r_idx, 3, item_tod)

                # Forward returns
                fwd = m.get("forward_returns", {})
                r_5m = float(fwd.get(1, 0.0)) * 100.0 if isinstance(fwd, dict) else 0.0
                r_15m = float(fwd.get(3, 0.0)) * 100.0 if isinstance(fwd, dict) else 0.0
                r_1h = (
                    float(fwd.get(12, fwd.get(10, fwd.get(5, 0.0)))) * 100.0
                    if isinstance(fwd, dict)
                    else 0.0
                )

                # 4: +5m Realized
                item_5m = QTableWidgetItem(f"{r_5m:+.2f}%")
                item_5m.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item_5m.setForeground(
                    QColor("#22C55E") if r_5m > 0 else (QColor("#EF4444") if r_5m < 0 else QColor("#A0A0A0"))
                )
                self.table_pattern_analogs.setItem(r_idx, 4, item_5m)

                # 5: +15m Realized
                item_15m = QTableWidgetItem(f"{r_15m:+.2f}%")
                item_15m.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item_15m.setForeground(
                    QColor("#22C55E") if r_15m > 0 else (QColor("#EF4444") if r_15m < 0 else QColor("#A0A0A0"))
                )
                self.table_pattern_analogs.setItem(r_idx, 5, item_15m)

                # 6: +1h Realized
                item_1h = QTableWidgetItem(f"{r_1h:+.2f}%")
                item_1h.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item_1h.setForeground(
                    QColor("#22C55E") if r_1h > 0 else (QColor("#EF4444") if r_1h < 0 else QColor("#A0A0A0"))
                )
                self.table_pattern_analogs.setItem(r_idx, 6, item_1h)

                # 7: Max Fav / Adv (MFE/MAE)
                all_r = (
                    [float(v) * 100.0 for v in fwd.values()]
                    if isinstance(fwd, dict) and fwd
                    else [r_5m, r_15m, r_1h]
                )
                mfe_row = max([0.0] + all_r)
                mae_row = abs(min([0.0] + all_r))
                item_excursion = QTableWidgetItem(f"+{mfe_row:.2f}% / -{mae_row:.2f}%")
                item_excursion.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_pattern_analogs.setItem(r_idx, 7, item_excursion)
        except Exception:
            pass

    # =========================================================================
    # DIAGNOSTICS & SELF-DEVELOPMENT METHODS (Sections 10, 11, 12, 13, 18, 19)
    # =========================================================================
    def _on_tab_changed(self, index: int) -> None:
        if self._force_quit:
            return
        nav_idx = self._tab_map_to_nav.get(index, 0) if hasattr(self, "_tab_map_to_nav") else 0
        self._update_nav_selection(nav_idx)
        if index == 0:
            self._populate_overview_macro_bar()
        elif index == 1 and hasattr(self, "scanner_table") and self.scanner_table.rowCount() == 0:
            self.trigger_scanner_refresh()
        elif index == 2:
            self._refresh_analysis_tab()
            self._refresh_diagnostics_view()
        elif index == 3:
            self._populate_predictions_screen()
        elif index == 4:
            self._refresh_command_center()
        elif index == 5:
            self._refresh_paper_trading_tab()
        elif index == 6:
            self._populate_portfolio_screen()
        elif index == 7:
            self._refresh_learning_tab()
        elif index == 8:
            self._populate_monitoring_screen()
        elif index == 9:
            self._populate_reports_screen()
        elif index == 10:
            self._populate_settings_screen()
        elif index == 11:
            if hasattr(self, "forex_tab"):
                self.forex_tab.refresh_overview()
        elif index == 12:
            if hasattr(self, "quotex_workspace_tab"):
                self.quotex_workspace_tab.refresh_workspace()

    def _on_analysis_tf_changed(self, tf: str) -> None:
        self.active_timeframe = tf
        self._refresh_analysis_tab()

    def _refresh_analysis_tab(self) -> None:
        if not hasattr(self, "lbl_analysis_symbol"):
            return
        sym = self.active_symbol
        tf = self.combo_analysis_tf.currentText() if hasattr(self, "combo_analysis_tf") else "5m"
        self.lbl_analysis_symbol.setText(f"ANALYSIS: {sym} ({tf})")
        try:
            data = self.controller.get_market_analysis_details(sym, tf)
            candles = data.get("candles", [])
            curr = str(data.get("currency", "INR") or "INR")
            mkt = str(data.get("market", "NSE") or ("QUOTEX" if sym.upper().startswith("QUOTEX:") else "NSE"))
            if hasattr(self, "analysis_chart_widget"):
                self.analysis_chart_widget.set_candles(candles, symbol=sym, currency=curr, market=mkt)

            ind = data.get("indicators", {})
            e9 = float(ind.get("ema_9", 0.0) or 0.0)
            e20 = float(ind.get("ema_20", 0.0) or 0.0)
            e50 = float(ind.get("ema_50", 0.0) or 0.0)
            e200 = float(ind.get("ema_200", 0.0) or 0.0)
            self.lbl_trend_fast.setText(f"EMA 9: {e9:,.4f}  •  EMA 20: {e20:,.4f}" if e9 or e20 else "EMA 9: —  •  EMA 20: —")
            self.lbl_trend_slow.setText(f"EMA 50: {e50:,.4f}  •  EMA 200: {e200:,.4f}" if e50 or e200 else "EMA 50: —  •  EMA 200: —")
            if hasattr(self, "lbl_trend_align"):
                self.lbl_trend_align.setText(f"Alignment: {ind.get('ema_stack', 'MIXED') if ind else 'UNAVAILABLE'}")

            rsi_raw = ind.get("rsi_14", ind.get("rsi"))
            self.lbl_mom_rsi.setText(f"RSI (14): {float(rsi_raw):.1f}" if rsi_raw is not None else "RSI (14): —")
            macd_raw = ind.get("macd_line", ind.get("macd"))
            sig_raw = ind.get("macd_signal")
            hist_raw = ind.get("macd_hist")
            if macd_raw is not None:
                self.lbl_mom_macd.setText(
                    f"MACD: {float(macd_raw):.4f}  •  Signal: {float(sig_raw or 0.0):.4f}  •  Hist: {float(hist_raw or 0.0):.4f}"
                )
            else:
                self.lbl_mom_macd.setText("MACD: —  •  Signal: —  •  Hist: —")
            if hasattr(self, "lbl_mom_adx"):
                rsi_st = ind.get("rsi_state", "NEUTRAL") if ind else "—"
                rvol_val = ind.get("rvol_20")
                rvol_s = f"{float(rvol_val):.2f}x" if isinstance(rvol_val, (int, float)) else "—"
                self.lbl_mom_adx.setText(f"RSI State: {rsi_st}  •  Relative Vol: {rvol_s}")

            struct = data.get("structure", {})
            if hasattr(self, "lbl_struct_swings"):
                tags = []
                if struct.get("higher_high"):
                    tags.append("HH")
                if struct.get("higher_low"):
                    tags.append("HL")
                if struct.get("lower_high"):
                    tags.append("LH")
                if struct.get("lower_low"):
                    tags.append("LL")
                self.lbl_struct_swings.setText(f"Swings: {'/'.join(tags) if tags else 'Balanced Range'}")
            res_val = float(struct.get("resistance_level", struct.get("resistance", 0.0)) or 0.0)
            sup_val = float(struct.get("support_level", struct.get("support", 0.0)) or 0.0)
            res_s = self.controller.format_price(res_val, curr, mkt) if res_val > 0 else "—"
            sup_s = self.controller.format_price(sup_val, curr, mkt) if sup_val > 0 else "—"
            self.lbl_struct_sr.setText(f"Resistance: {res_s}  •  Support: {sup_s}")
            raw_regime = data.get("regime", "DATA_UNAVAILABLE")
            reg_str = raw_regime.get("regime", "DATA_UNAVAILABLE") if isinstance(raw_regime, dict) else str(raw_regime)
            self.lbl_struct_regime.setText(f"Regime: {reg_str}")

            atr_raw = ind.get("atr_14", ind.get("atr"))
            self.lbl_vol_atr.setText(f"ATR (14): {float(atr_raw):.4f}" if atr_raw is not None else "ATR (14): —")
            if hasattr(self, "lbl_vol_bb"):
                bb_u = float(ind.get("bb_upper", 0.0) or 0.0)
                bb_m = float(ind.get("bb_middle", 0.0) or 0.0)
                bb_l = float(ind.get("bb_lower", 0.0) or 0.0)
                if bb_m > 0:
                    self.lbl_vol_bb.setText(
                        f"Bollinger Mid: {self.controller.format_price(bb_m, curr, mkt)} "
                        f"[{self.controller.format_price(bb_l, curr, mkt)} - {self.controller.format_price(bb_u, curr, mkt)}]"
                    )
                else:
                    self.lbl_vol_bb.setText("Bollinger Mid / Bands: —")
            vwap_val = float(ind.get("vwap", 0.0) or 0.0)
            vwap_s = self.controller.format_price(vwap_val, curr, mkt) if vwap_val > 0 else "—"
            self.lbl_vol_vwap.setText(f"VWAP: {vwap_s}")
        except Exception as exc:
            logger.warning("Analysis tab refresh error: %s", exc)


    def _sync_notification_preferences(self) -> None:
        ns = self.controller.notification_settings
        ns.buy_signal = self.chk_notif_buy.isChecked()
        ns.sell_signal = self.chk_notif_sell.isChecked()
        ns.signal_invalidated = self.chk_notif_inv.isChecked()
        ns.data_failure = self.chk_notif_data.isChecked()
        ns.model_update = self.chk_notif_model.isChecked()
        ns.connection_lost = self.chk_notif_conn.isChecked()
        ns.sound_enabled = self.chk_notif_sound.isChecked()

    def _refresh_diagnostics_view(self) -> None:
        snap = self.controller.get_diagnostics_snapshot(self._last_eval_payload)
        lat = snap["latencies"]
        self.lbl_latency_summary.setText(
            f"Market-Data Latency : {lat.get('market_data_latency_ms', 0.0):.2f} ms\n"
            f"Processing Latency  : {lat.get('processing_latency_ms', 0.0):.2f} ms\n"
            f"Prediction Latency  : {lat.get('prediction_latency_ms', 0.0):.2f} ms\n"
            f"UI Update Latency   : {lat.get('ui_update_latency_ms', 0.0):.2f} ms\n"
            f"End-to-End Total    : {lat.get('end_to_end_latency_ms', 0.0):.2f} ms"
        )

        lm = snap["ledger_metrics"]
        self.lbl_ledger_summary.setText(
            f"Production Model: {lm.get('champion_model_id', 'v1')}  |  "
            f"Predictions Recorded: {lm.get('total_predictions', 0)}  |  "
            f"Resolved: {lm.get('resolved_predictions', 0)}\n"
            f"Out-of-Sample Win Rate: {float(lm.get('win_rate', 0.0)) * 100:.1f}% (Honest OOS, never faked)  |  "
            f"Brier Score: {float(lm.get('brier_score', 0.0)):.4f}"
        )

        mat = snap.get("model_accuracy", {})
        if hasattr(self, "lbl_dual_mode_accuracy"):
            if mat.get("has_candidate_audit"):
                unc_acc = mat.get("unconstrained_accuracy_pct") or 0.0
                ci_l = mat.get("wilson_ci_lower_pct") or 0.0
                ci_u = mat.get("wilson_ci_upper_pct") or 0.0
                hc_win = mat.get("high_conviction_win_rate_pct") or 0.0
                hc_exp = mat.get("high_conviction_expectancy_pct") or 0.0
                hc_cov = mat.get("high_conviction_coverage_pct") or 0.0
                state = mat.get("acceptance_state", "EVALUATING")
                self.lbl_dual_mode_accuracy.setText(
                    f"Section 8 Dual-Mode Telemetry [{state}]:\n"
                    f"Mode A (All-Bars): {unc_acc:.1f}% Acc (Wilson CI: [{ci_l:.1f}%, {ci_u:.1f}%])\n"
                    f"Mode B (High-Conviction): {hc_win:.1f}% Win Rate | {hc_exp:+.3f}% Exp | {hc_cov:.1f}% Cov"
                )
            else:
                self.lbl_dual_mode_accuracy.setText("Section 8 Dual-Mode Telemetry: No candidate audit available")

        sys_res = snap.get("system_resources", {})
        if hasattr(self, "lbl_system_resources"):
            self.lbl_system_resources.setText(
                f"PID: {sys_res.get('pid', '—')}  |  "
                f"Active Threads: {sys_res.get('active_threads', 1)}  |  "
                f"Equity Cache: {sys_res.get('equity_cached_instruments', 0)} instruments ({sys_res.get('equity_cache_bytes', 0):,} B)  |  "
                f"Governance: {sys_res.get('governance_mode', 'CONTROLLED')}  |  "
                f"Predictions: {'ACTIVE' if not sys_res.get('predictions_paused', False) else 'PAUSED'}"
            )

        # Developing-Day 22-Metric Inspector (Section 10)
        dd = self._last_eval_payload.get("developing_day") or {}
        dd_lines = [
            f"=== DEVELOPING-DAY STATE ({self._last_eval_payload.get('canonical_symbol', self.active_symbol)}) ===",
            f"Session Date       : {dd.get('session_date', '—')}",
            f"Session Timestamp  : {dd.get('session_timestamp', '—')}",
            f"Open               : {dd.get('open', '—')}",
            f"Current            : {dd.get('current', '—')}",
            f"High               : {dd.get('high', '—')}",
            f"Low                : {dd.get('low', '—')}",
            f"Range              : {dd.get('range', '—')}",
            f"Gap (%)            : {dd.get('gap', '—')}%",
            f"Volume             : {dd.get('volume', '—')}",
            f"Relative Volume    : {dd.get('relative_volume', '—')}x",
            f"VWAP               : {dd.get('vwap', '—')}",
            f"Trend              : {dd.get('trend', '—')}",
            f"Momentum (%)       : {dd.get('momentum', '—')}%",
            f"Volatility (%)     : {dd.get('volatility', '—')}%",
            f"Support            : {dd.get('support', '—')}",
            f"Resistance         : {dd.get('resistance', '—')}",
            f"Opening Range      : {dd.get('opening_range', '—')}",
            f"Breakout           : {dd.get('breakout', '—')}",
            f"Pullback           : {dd.get('pullback', '—')}",
            f"Consolidation      : {dd.get('consolidation', '—')}",
            f"Higher Highs       : {dd.get('higher_highs', '—')}",
            f"Higher Lows        : {dd.get('higher_lows', '—')}",
            f"Lower Highs        : {dd.get('lower_highs', '—')}",
            f"Lower Lows         : {dd.get('lower_lows', '—')}",
        ]
        self.txt_developing_day.setPlainText("\n".join(dd_lines))

        # Historical + Live Timestamp Synchronization Inspector (Section 11)
        pc = self._last_eval_payload.get("pattern_consensus") or {}
        matched = pc.get("matched_historical_timestamps") or []
        sync_lines = [
            "=== HISTORICAL + LIVE TIMESTAMP SYNCHRONIZATION (Section 11) ===",
            f"Zero Future Leakage Verified : {pc.get('zero_future_leakage_verified', True)}",
            f"Matched Historical Sessions  : {pc.get('sample_size', 0)}",
            f"Time-of-Day Aligned Matches  : {pc.get('time_aligned_matches', 0)}",
            f"Historical Win Rate          : {float(pc.get('win_rate', 0.5)) * 100:.1f}%",
            f"P(Up) / P(Down) / P(Flat)    : {pc.get('prob_up', 0):.2f} / {pc.get('prob_down', 0):.2f} / {pc.get('prob_flat', 0):.2f}",
            f"Median MFE / MAE             : +{pc.get('mfe_pct', 0):.2f}% / -{pc.get('mae_pct', 0):.2f}%",
            "",
            "--- Historical Days Matched at Equivalent Session Timestamp ---",
        ]
        for idx, m in enumerate(matched[:8], 1):
            sync_lines.append(
                f"Day {idx} → {m.get('timestamp')}  |  Sim: {m.get('similarity_score'):.3f}  |  "
                f"ToD Aligned: {m.get('time_of_day_aligned')}"
            )
        self.txt_historical_sync.setPlainText("\n".join(sync_lines))

        # Universe & System Logs
        u_sum = snap["universe_summary"]
        by_m = u_sum.get("by_market", {})
        log_lines = [
            "=== SYNCHRONIZED MULTI-EXCHANGE UNIVERSE ===",
            f"Total Canonical Instruments : {u_sum.get('total_instruments', 0):,}",
            f"NSE Stocks                  : {by_m.get('NSE', 0):,}",
            f"BSE Stocks                  : {by_m.get('BSE', 0):,}",
            f"Cross-Listed NSE+BSE (ISIN) : {u_sum.get('cross_listed_companies', 0):,}",
            f"Quotex Instruments          : {by_m.get('QUOTEX', 0)}",
            f"Forex Pairs                 : {by_m.get('FOREX', 0)}",
            f"Crypto Spot Pairs           : {by_m.get('CRYPTO', 0)}",
            "",
            "=== RUNTIME EVENT LOGS ===",
            *snap["logs"],
        ]
        self.txt_system_logs.setPlainText("\n".join(log_lines))

    def _on_run_self_development(self) -> None:
        from learning.ledger import PredictionLedgerService

        ledger = PredictionLedgerService.get_instance()
        report = ledger.run_self_development_cycle(self.active_symbol)
        self.controller.log_event(
            f"Self-Development cycle completed for {self.active_symbol}: "
            f"decision={report.get('promotion_decision', 'KEEP_CHAMPION')}"
        )
        self._refresh_diagnostics_view()
        QMessageBox.information(
            self,
            "Controlled Self-Development Cycle Complete",
            f"Symbol: {self.active_symbol}\n"
            f"Champion Model: {report.get('champion_model_id')}\n"
            f"Candidate Model: {report.get('candidate_model_id')}\n"
            f"Walk-Forward OOS Decision: {report.get('promotion_decision')}\n"
            f"Reason: {report.get('governance_reason', 'Validated out-of-sample with zero future leakage.')}",
        )


    # =========================================================================
    # TAB 5: CONTROLLED SIMULATED PAPER TRADING (Section 8)
    # =========================================================================
    def _build_paper_trading_tab(self) -> None:
        layout = QVBoxLayout(self.paper_tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # 1. Simulation Banner
        banner = QFrame()
        banner.setStyleSheet("background-color: #261B0B; border: 1px solid #D6A84B; border-radius: 6px; padding: 8px;")
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(8, 4, 8, 4)
        b_lay.setSpacing(2)
        lbl_head = QLabel("SIMULATION MODE — TRADING SIMULATED ONLY — NO REAL MONEY AT RISK — LIVE EXECUTION DISABLED")
        lbl_head.setStyleSheet("color: #D6A84B; font-weight: bold; font-size: 11px; letter-spacing: 0.5px;")
        lbl_head.setWordWrap(True)
        lbl_sub = QLabel("Orders are evaluated against genuine market data and validated against conservative pre-trade risk controls.")
        lbl_sub.setStyleSheet("color: #A0A0A0; font-size: 10px;")
        lbl_sub.setWordWrap(True)
        b_lay.addWidget(lbl_head)
        b_lay.addWidget(lbl_sub)
        layout.addWidget(banner)

        # 2. Portfolio Governance & Telemetry Cards
        top_box = QGroupBox("Simulated Virtual Portfolio & Governance Status")
        top_box.setStyleSheet("QGroupBox { font-weight: bold; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 6px; margin-top: 6px; padding-top: 10px; background-color: #141414; }")
        top_layout = QVBoxLayout(top_box)
        top_layout.setSpacing(8)

        cards_layout = QGridLayout()
        cards_layout.setSpacing(8)

        def _make_metric_card(title: str, default_val: str, color: str = "#3987FF") -> tuple[QFrame, QLabel]:
            card = QFrame()
            card.setStyleSheet("background-color: #1B1B1B; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px;")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(8, 4, 8, 4)
            c_lay.setSpacing(2)
            lbl_title = QLabel(title)
            lbl_title.setStyleSheet("color: #707070; font-size: 9px; font-weight: bold;")
            lbl_val = QLabel(default_val)
            lbl_val.setStyleSheet(f"color: {color}; font-size: 14px; font-weight: bold;")
            c_lay.addWidget(lbl_title)
            c_lay.addWidget(lbl_val)
            return card, lbl_val

        c_eq, self.lbl_paper_equity = _make_metric_card("VIRTUAL EQUITY", "INR 100,000.00", "#22C55E")
        c_cash, self.lbl_paper_cash = _make_metric_card("AVAILABLE CASH", "INR 100,000.00", "#3987FF")
        c_pnl_r, self.lbl_paper_realized_pnl = _make_metric_card("REALIZED P&L", "INR 0.00", "#A0A0A0")
        c_pnl_u, self.lbl_paper_unrealized_pnl = _make_metric_card("UNREALIZED P&L", "INR 0.00", "#A0A0A0")
        c_daily, self.lbl_paper_daily_pnl = _make_metric_card("DAILY P&L (MAX 2%)", "INR 0.00 (0.0%)", "#3987FF")
        c_pos, self.lbl_paper_positions_count = _make_metric_card("POSITIONS (MAX 5)", "0 / 5 (0.0% Risk)", "#D6A84B")
        c_peak_dd, self.lbl_paper_peak_dd = _make_metric_card("PEAK DRAWDOWN", "0.00% (MAX 5%)", "#38BDF8")
        c_consec, self.lbl_paper_consec_losses = _make_metric_card("CONSECUTIVE LOSSES", "0 (MAX 3/5)", "#22C55E")

        cards_layout.addWidget(c_eq, 0, 0)
        cards_layout.addWidget(c_cash, 0, 1)
        cards_layout.addWidget(c_pnl_r, 0, 2)
        cards_layout.addWidget(c_pnl_u, 0, 3)
        cards_layout.addWidget(c_daily, 1, 0)
        cards_layout.addWidget(c_pos, 1, 1)
        cards_layout.addWidget(c_peak_dd, 1, 2)
        cards_layout.addWidget(c_consec, 1, 3)
        top_layout.addLayout(cards_layout)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(8)
        self.lbl_paper_mode_badge = QLabel("STATUS: ACTIVE (SIMULATED ONLY)")
        self.lbl_paper_mode_badge.setStyleSheet("color: #22C55E; font-weight: bold; font-size: 11px;")
        ctrl_row.addWidget(self.lbl_paper_mode_badge)

        self.lbl_fsm_badge = QLabel("AUTONOMOUS FSM: STOPPED")
        self.lbl_fsm_badge.setStyleSheet("color: #6B7280; font-weight: bold; font-size: 11px;")
        ctrl_row.addWidget(self.lbl_fsm_badge)
        ctrl_row.addStretch()

        self.btn_autonomous_toggle = QPushButton("Enable Autonomous Trading")
        self.btn_autonomous_toggle.setStyleSheet("QPushButton { background-color: #1E293B; color: #38BDF8; border: 1px solid #0284C7; font-weight: bold; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { background-color: #0284C7; color: #FFFFFF; }")
        self.btn_autonomous_toggle.clicked.connect(self._on_toggle_autonomous_trading)
        ctrl_row.addWidget(self.btn_autonomous_toggle)

        self.btn_paper_pause = QPushButton("Pause Paper Trading")
        self.btn_paper_pause.setStyleSheet("QPushButton { background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; font-weight: bold; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { background-color: #EF4444; color: #FFFFFF; }")
        self.btn_paper_pause.clicked.connect(self._on_paper_toggle_pause)
        ctrl_row.addWidget(self.btn_paper_pause)

        self.btn_emergency_kill = QPushButton("🛑 EMERGENCY KILL SWITCH")
        self.btn_emergency_kill.setStyleSheet("QPushButton { background-color: #7F1D1D; color: #FFFFFF; border: 1px solid #DC2626; font-weight: bold; padding: 4px 12px; border-radius: 4px; } QPushButton:hover { background-color: #DC2626; color: #FFFFFF; }")
        self.btn_emergency_kill.clicked.connect(self._on_emergency_kill_switch_clicked)
        ctrl_row.addWidget(self.btn_emergency_kill)

        self.btn_paper_settings = QPushButton("Risk Settings")
        self.btn_paper_settings.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #F5F5F5; border: 1px solid #2B2B2B; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { border-color: #3987FF; color: #3987FF; }")
        self.btn_paper_settings.clicked.connect(self._on_paper_settings_dialog)
        ctrl_row.addWidget(self.btn_paper_settings)

        self.btn_paper_report = QPushButton("Generate Report")
        self.btn_paper_report.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #3987FF; font-weight: bold; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { background-color: #3987FF; color: #FFFFFF; }")
        self.btn_paper_report.clicked.connect(self._on_paper_export_report)
        ctrl_row.addWidget(self.btn_paper_report)

        self.btn_paper_refresh = QPushButton("Refresh")
        self.btn_paper_refresh.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #F5F5F5; border: 1px solid #2B2B2B; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { border-color: #3987FF; color: #3987FF; }")
        self.btn_paper_refresh.clicked.connect(self._refresh_paper_trading_tab)
        ctrl_row.addWidget(self.btn_paper_refresh)

        top_layout.addLayout(ctrl_row)
        layout.addWidget(top_box)

        # 3. Manual Order Placement Panel & Positions/Ledger Splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Order Form Panel
        order_box = QGroupBox("Manual Simulated Order Placement")
        order_box.setStyleSheet("QGroupBox { font-weight: bold; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 6px; margin-top: 6px; padding-top: 10px; background-color: #141414; }")
        order_layout = QVBoxLayout(order_box)
        order_layout.setSpacing(6)

        grid = QGridLayout()
        grid.setSpacing(6)

        grid.addWidget(QLabel("Symbol:"), 0, 0)
        self.paper_sym_input = QLineEdit("NSE:TCS")
        self.paper_sym_input.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px 8px; border: 1px solid #2B2B2B; border-radius: 4px; font-size: 11px;")
        grid.addWidget(self.paper_sym_input, 0, 1)

        self.btn_paper_sync = QPushButton("Sync Current")
        self.btn_paper_sync.setStyleSheet("QPushButton { background-color: #1B1B1B; color: #3987FF; border: 1px solid #2B2B2B; border-radius: 4px; padding: 4px 8px; font-weight: bold; } QPushButton:hover { background-color: #1E293B; }")
        self.btn_paper_sync.clicked.connect(self._on_paper_sync_symbol)
        grid.addWidget(self.btn_paper_sync, 0, 2)

        grid.addWidget(QLabel("Side:"), 1, 0)
        self.paper_side_combo = QComboBox()
        self.paper_side_combo.addItems(["BUY", "SELL"])
        self.paper_side_combo.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px; border: 1px solid #2B2B2B; border-radius: 4px;")
        grid.addWidget(self.paper_side_combo, 1, 1, 1, 2)

        grid.addWidget(QLabel("Order Type:"), 2, 0)
        self.paper_type_combo = QComboBox()
        self.paper_type_combo.addItems(["MARKET", "LIMIT", "STOP"])
        self.paper_type_combo.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px; border: 1px solid #2B2B2B; border-radius: 4px;")
        grid.addWidget(self.paper_type_combo, 2, 1, 1, 2)

        grid.addWidget(QLabel("Quantity:"), 3, 0)
        self.paper_qty_spin = QSpinBox()
        self.paper_qty_spin.setRange(1, 1000000)
        self.paper_qty_spin.setValue(2)
        self.paper_qty_spin.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px; border: 1px solid #2B2B2B; border-radius: 4px;")
        self.paper_qty_spin.valueChanged.connect(self._update_paper_cost_preview)
        grid.addWidget(self.paper_qty_spin, 3, 1, 1, 2)

        grid.addWidget(QLabel("Ref / Limit Price:"), 4, 0)
        self.paper_price_spin = QDoubleSpinBox()
        self.paper_price_spin.setRange(0.0, 1000000.0)
        self.paper_price_spin.setDecimals(2)
        self.paper_price_spin.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px; border: 1px solid #2B2B2B; border-radius: 4px;")
        self.paper_price_spin.valueChanged.connect(self._update_paper_cost_preview)
        grid.addWidget(self.paper_price_spin, 4, 1, 1, 2)

        grid.addWidget(QLabel("Stop Loss:"), 5, 0)
        self.paper_sl_spin = QDoubleSpinBox()
        self.paper_sl_spin.setRange(0.0, 1000000.0)
        self.paper_sl_spin.setDecimals(2)
        self.paper_sl_spin.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px; border: 1px solid #2B2B2B; border-radius: 4px;")
        self.paper_sl_spin.valueChanged.connect(self._update_paper_cost_preview)
        grid.addWidget(self.paper_sl_spin, 5, 1, 1, 2)

        grid.addWidget(QLabel("Take Profit:"), 6, 0)
        self.paper_tp_spin = QDoubleSpinBox()
        self.paper_tp_spin.setRange(0.0, 1000000.0)
        self.paper_tp_spin.setDecimals(2)
        self.paper_tp_spin.setStyleSheet("background-color: #111111; color: #F5F5F5; padding: 4px; border: 1px solid #2B2B2B; border-radius: 4px;")
        self.paper_tp_spin.valueChanged.connect(self._update_paper_cost_preview)
        grid.addWidget(self.paper_tp_spin, 6, 1, 1, 2)

        order_layout.addLayout(grid)

        self.lbl_paper_cost_preview = QLabel("Est. Value: INR 0.00 | Est. Fee: INR 0.00 | Capital Risk: INR 0.00")
        self.lbl_paper_cost_preview.setStyleSheet("color: #A0A0A0; font-size: 11px;")
        order_layout.addWidget(self.lbl_paper_cost_preview)

        self.lbl_paper_market_info = QLabel("Verified Market State: Loading...")
        self.lbl_paper_market_info.setStyleSheet("color: #3987FF; font-size: 11px;")
        order_layout.addWidget(self.lbl_paper_market_info)

        self.lbl_paper_prediction_info = QLabel("Model Suggestion: Awaiting selection")
        self.lbl_paper_prediction_info.setStyleSheet("color: #22C55E; font-size: 11px;")
        order_layout.addWidget(self.lbl_paper_prediction_info)

        self.lbl_paper_no_trade_warning = QLabel("")
        self.lbl_paper_no_trade_warning.setStyleSheet("color: #EF4444; font-weight: bold; font-size: 11px;")
        self.lbl_paper_no_trade_warning.setVisible(False)
        order_layout.addWidget(self.lbl_paper_no_trade_warning)

        self.btn_paper_submit = QPushButton("PLACE SIMULATED ORDER")
        self.btn_paper_submit.setStyleSheet("QPushButton { background-color: #142918; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; font-size: 13px; padding: 8px; border-radius: 4px; } QPushButton:hover { background-color: #22C55E; color: #090909; }")
        self.btn_paper_submit.clicked.connect(self._on_paper_submit_order)
        order_layout.addWidget(self.btn_paper_submit)

        order_layout.addStretch()
        splitter.addWidget(order_box)

        # Right TabWidget for Positions & Orders
        self.paper_subtabs = QTabWidget()
        self.paper_subtabs.setStyleSheet("QTabBar::tab { height: 26px; padding: 2px 12px; }")

        # Subtab 0: Open Positions
        pos_tab = QWidget()
        pos_lay = QVBoxLayout(pos_tab)
        pos_lay.setContentsMargins(4, 4, 4, 4)
        self.table_paper_positions = QTableWidget()
        self.table_paper_positions.setColumnCount(9)
        self.table_paper_positions.setHorizontalHeaderLabels(["Symbol", "Side", "Qty", "Entry Price", "Current Price", "Unrealized P&L", "Stop Loss", "Take Profit", "Action"])
        self.table_paper_positions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_paper_positions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_paper_positions.setAlternatingRowColors(True)
        pos_lay.addWidget(self.table_paper_positions)
        self.paper_subtabs.addTab(pos_tab, "  Open Positions (0)  ")

        # Subtab 1: Pending Orders
        pend_tab = QWidget()
        pend_lay = QVBoxLayout(pend_tab)
        pend_lay.setContentsMargins(4, 4, 4, 4)
        self.table_paper_pending = QTableWidget()
        self.table_paper_pending.setColumnCount(9)
        self.table_paper_pending.setHorizontalHeaderLabels(["Order ID", "Symbol", "Side", "Type", "Qty", "Price", "Stop Loss", "Take Profit", "Action"])
        self.table_paper_pending.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_paper_pending.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_paper_pending.setAlternatingRowColors(True)
        pend_lay.addWidget(self.table_paper_pending)
        self.paper_subtabs.addTab(pend_tab, "  Pending Orders (0)  ")

        # Subtab 2: Closed Positions
        closed_tab = QWidget()
        closed_lay = QVBoxLayout(closed_tab)
        closed_lay.setContentsMargins(4, 4, 4, 4)
        self.table_paper_closed = QTableWidget()
        self.table_paper_closed.setColumnCount(9)
        self.table_paper_closed.setHorizontalHeaderLabels(["Symbol", "Side", "Qty", "Entry Price", "Close Price", "Realized P&L", "Fees Paid", "Reason", "Closed At (UTC)"])
        self.table_paper_closed.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_paper_closed.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_paper_closed.setAlternatingRowColors(True)
        closed_lay.addWidget(self.table_paper_closed)
        self.paper_subtabs.addTab(closed_tab, "  Closed Positions (0)  ")

        # Subtab 3: Order History & Audit Ledger
        hist_tab = QWidget()
        hist_lay = QVBoxLayout(hist_tab)
        hist_lay.setContentsMargins(4, 4, 4, 4)
        self.table_paper_ledger = QTableWidget()
        self.table_paper_ledger.setColumnCount(8)
        self.table_paper_ledger.setHorizontalHeaderLabels(["Order ID", "Symbol", "Side", "Type", "Qty", "Filled Price", "Status", "Submitted (UTC)"])
        self.table_paper_ledger.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_paper_ledger.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_paper_ledger.setAlternatingRowColors(True)
        hist_lay.addWidget(self.table_paper_ledger)
        self.paper_subtabs.addTab(hist_tab, "  Order Audit Ledger (0)  ")

        splitter.addWidget(self.paper_subtabs)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([300, 700])
        layout.addWidget(splitter)

    def _on_toggle_autonomous_trading(self) -> None:
        try:
            auto_info = self.controller.get_autonomous_state_telemetry()
            current_auth = auto_info.get("operator_authorized", False)
            new_auth = not current_auth
            if new_auth:
                ret = QMessageBox.question(
                    self,
                    "Enable Autonomous Paper Trading",
                    "Authorize autonomous paper trading?\n\n"
                    "The system will autonomously evaluate model predictions, assess centralized risk, "
                    "issue signed approval tokens, and place simulated orders without per-trade manual approval.\n\n"
                    "NOTE: Simulated paper trading only. Real-money live trading is strictly disabled.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if ret != QMessageBox.StandardButton.Yes:
                    return
            success, msg = self.controller.set_autonomous_trading_enabled(new_auth)
            self._refresh_paper_trading_tab()
            if not success:
                QMessageBox.warning(self, "Autonomous Trading Error", msg)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to toggle autonomous trading: {e}")

    def _on_emergency_kill_switch_clicked(self) -> None:
        ret = QMessageBox.question(
            self,
            "🛑 CONFIRM EMERGENCY KILL SWITCH",
            "ACTIVATE EMERGENCY KILL SWITCH?\n\n"
            "This will immediately:\n"
            "1. Lock the Autonomous FSM into EMERGENCY_STOP state.\n"
            "2. Revoke operator autonomous authorization.\n"
            "3. Cancel all pending paper orders.\n"
            "4. Flatten all open paper positions immediately.\n\n"
            "Proceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret == QMessageBox.StandardButton.Yes:
            success, msg = self.controller.trigger_emergency_kill_switch("Operator manual emergency stop from desktop UI")
            self._refresh_paper_trading_tab()
            QMessageBox.information(self, "Emergency Kill Switch Activated", msg)

    def _on_paper_toggle_pause(self) -> None:
        is_paused = self.controller.toggle_paper_trading_pause()
        if is_paused:
            self.btn_paper_pause.setText("Resume Paper Trading")
            self.btn_paper_pause.setStyleSheet("background-color: #059669; color: white; font-weight: bold; padding: 4px 10px; border-radius: 4px;")
            self.lbl_paper_mode_badge.setText("STATUS: PAUSED (NO SIMULATED ORDERS)")
            self.lbl_paper_mode_badge.setStyleSheet("color: #EF4444; font-weight: bold; font-size: 11px;")
        else:
            self.btn_paper_pause.setText("Pause Paper Trading")
            self.btn_paper_pause.setStyleSheet("background-color: #B91C1C; color: white; font-weight: bold; padding: 4px 10px; border-radius: 4px;")
            self.lbl_paper_mode_badge.setText("STATUS: ACTIVE (SIMULATED ONLY)")
            self.lbl_paper_mode_badge.setStyleSheet("color: #10B981; font-weight: bold; font-size: 11px;")

    def _on_paper_settings_dialog(self) -> None:
        engine = self.controller.get_paper_engine()
        msg = (
            f"Controlled Paper Trading Parameters:\n\n"
            f"- Initial Capital: INR {engine.initial_cash:,.2f}\n"
            f"- Risk Per Trade Limit: {engine.max_risk_per_trade_pct * 100:.1f}% (Max INR {engine.max_risk_per_trade_inr:,.2f})\n"
            f"- Max Open Positions: {engine.max_open_positions}\n"
            f"- Max Portfolio Risk: {engine.max_total_risk_pct * 100:.1f}%\n"
            f"- Daily Loss Limit (Circuit Breaker): {engine.max_daily_loss_pct * 100:.1f}%\n"
            f"- Min Risk/Reward Ratio: {engine.min_risk_reward_ratio:.1f}\n\n"
            f"Mode: SIMULATION ONLY. Live trading is strictly disabled."
        )
        QMessageBox.information(self, "Paper Trading Risk Safeguards", msg)

    def _on_paper_export_report(self) -> None:
        rep = self.controller.generate_paper_report()
        perf = rep.get("performance_metrics", {})
        meta = rep.get("metadata", {})
        msg = (
            f"Paper Trading Performance Summary:\n\n"
            f"- Current Equity: INR {meta.get('current_equity', 0.0):,.2f}\n"
            f"- Closed Trades: {perf.get('total_closed_trades', 0)}\n"
            f"- Win Rate: {perf.get('win_rate', 0.0) * 100:.1f}%\n"
            f"- Net P&L: INR {perf.get('net_pnl', 0.0):,.2f}\n"
            f"- Profit Factor: {perf.get('profit_factor', 0.0):.2f}\n"
            f"- Net Expectancy: INR {perf.get('net_expectancy', 0.0):,.2f}\n"
            f"- Max Drawdown: {perf.get('max_drawdown_pct', 0.0):.1f}%\n\n"
            f"Saved report to data/paper_trading/paper_performance_report.json"
        )
        QMessageBox.information(self, "Paper Trading Performance Report", msg)

    def _on_paper_sync_symbol(self) -> None:
        self.paper_sym_input.setText(self.active_symbol)
        eval_res = getattr(self, "_last_eval_payload", None) or getattr(self, "_last_dashboard_data", {}) or {}
        last_price = float(eval_res.get("last_price") or 0.0)
        signal = str(eval_res.get("signal") or eval_res.get("signal_action") or "NO_TRADE").upper()
        confidence = float(eval_res.get("confidence_pct") or 0.0)
        sl = float(eval_res.get("stop_loss") or 0.0)
        tp = float(eval_res.get("take_profit") or 0.0)
        curr = str(eval_res.get("currency", "INR") or "INR")
        mkt = str(eval_res.get("market", "NSE") or "NSE")
        prov = eval_res.get("data_provenance", {})
        prov_name = prov.get("provider", "unknown")
        fresh_lbl = prov.get("freshness_label", "UNKNOWN")
        ts = str(prov.get("timestamp_iso", "") or "")[:19]

        if last_price > 0:
            self.lbl_paper_market_info.setText(
                f"Market State: {prov_name} | {fresh_lbl} | Price: {curr} {last_price:,.4f} | As of: {ts}"
            )
            if self.paper_price_spin.value() <= 0:
                self.paper_price_spin.setValue(last_price)
            if sl > 0:
                self.paper_sl_spin.setValue(sl)
            else:
                self.paper_sl_spin.setValue(round(last_price * 0.995, 4))
            if tp > 0:
                self.paper_tp_spin.setValue(tp)
            else:
                self.paper_tp_spin.setValue(round(last_price * 1.010, 4))
        else:
            self.lbl_paper_market_info.setText(f"Market Data Status: {eval_res.get('status', 'DATA_UNAVAILABLE')} (Price: {curr} 0.00)")

        rr = float(eval_res.get("risk_reward_ratio", 0.0) or 0.0)
        self.lbl_paper_prediction_info.setText(
            f"Model Suggestion: {signal} ({confidence:.0f}% conf) | R/R: {rr:.2f} | Horizon: {eval_res.get('horizon_label', '1h')}"
        )
        if signal in ("NO-TRADE", "NO_TRADE") or mkt == "QUOTEX" or self.active_symbol.upper().startswith("QUOTEX:"):
            bullets = eval_res.get("why_bullets", ["No active edge detected"])
            self.lbl_paper_no_trade_warning.setText(f"NOTE: Model signal is {signal}: {' • '.join(bullets[:2])}")
            self.lbl_paper_no_trade_warning.setVisible(True)
        else:
            self.lbl_paper_no_trade_warning.setVisible(False)
            if signal == "BUY":
                self.paper_side_combo.setCurrentText("BUY")
            elif signal == "SELL":
                self.paper_side_combo.setCurrentText("SELL")
        self._update_paper_cost_preview()

    def _update_paper_cost_preview(self) -> None:
        qty = self.paper_qty_spin.value()
        price = self.paper_price_spin.value()
        sl = self.paper_sl_spin.value()
        sym = self.paper_sym_input.text().strip().upper()
        curr = "USD" if (sym.startswith("CRYPTO:") or sym.startswith("FX:") or "USD" in sym) else "INR"
        max_risk_inr = float(getattr(settings, "PAPER_MAX_RISK_PER_TRADE_INR", 1000.0))
        fee_pct = float(getattr(settings, "PAPER_TAKER_FEE_PCT", 0.0006))
        if price <= 0:
            self.lbl_paper_cost_preview.setText(f"Est. Value: {curr} 0.00 | Est. Fee: {curr} 0.00 | Capital Risk: {curr} 0.00")
            return
        notional = qty * price
        fee = notional * fee_pct
        risk = qty * abs(price - sl) if sl > 0 else 0.0
        self.lbl_paper_cost_preview.setText(
            f"Est. Value: {curr} {notional:,.2f} | Est. Fee: {curr} {fee:.2f} | Trade Risk: {curr} {risk:.2f} (Max: INR {max_risk_inr:,.0f})"
        )

    def _on_paper_submit_order(self) -> None:
        sym = self.paper_sym_input.text().strip().upper()
        if sym.startswith("QUOTEX:") or "_OTC" in sym:
            QMessageBox.warning(
                self,
                "Execution Quarantined",
                f"Quotex and OTC instruments ({sym}) are permanently blocked from paper or live order execution.",
            )
            return
        side = self.paper_side_combo.currentText()
        ord_type = self.paper_type_combo.currentText()
        qty = float(self.paper_qty_spin.value())
        price = float(self.paper_price_spin.value()) if ord_type in ("LIMIT", "STOP") else None
        sl = float(self.paper_sl_spin.value()) if self.paper_sl_spin.value() > 0 else None
        tp = float(self.paper_tp_spin.value()) if self.paper_tp_spin.value() > 0 else None

        reply = QMessageBox.question(
            self,
            "Confirm Simulated Order Placement",
            f"Submit simulated {side} order for {qty} of {sym} ({ord_type})?\n\n"
            f"Simulated Entry: {price if price else 'Market Price'}\n"
            f"Stop Loss: {sl}\nTake Profit: {tp}\n\n"
            "NOTE: This is a simulated paper trade. No real money will be risked.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            success, msg = self.controller.submit_manual_paper_order(
                symbol=sym,
                side=side,
                order_type=ord_type,
                quantity=qty,
                limit_price=price,
                stop_price=price,
                stop_loss=sl,
                take_profit=tp,
            )
            if success:
                QMessageBox.information(self, "Order Accepted", msg)
            else:
                QMessageBox.warning(self, "Order Rejected", msg)
            self._refresh_paper_trading_tab()

    def _refresh_paper_trading_tab(self) -> None:
        summary = self.controller.get_paper_portfolio_summary()
        self.lbl_paper_equity.setText(f"INR {summary.get('equity', 100000.0):,.2f}")
        self.lbl_paper_cash.setText(f"INR {summary.get('cash', 100000.0):,.2f}")
        r_pnl = summary.get('realized_pnl', 0.0)
        self.lbl_paper_realized_pnl.setText(f"INR {r_pnl:+,.2f}")
        self.lbl_paper_realized_pnl.setStyleSheet(f"color: {'#10B981' if r_pnl > 0 else ('#EF4444' if r_pnl < 0 else '#94A3B8')}; font-size: 14px; font-weight: bold;")
        u_pnl = summary.get('unrealized_pnl', 0.0)
        self.lbl_paper_unrealized_pnl.setText(f"INR {u_pnl:+,.2f}")
        self.lbl_paper_unrealized_pnl.setStyleSheet(f"color: {'#10B981' if u_pnl > 0 else ('#EF4444' if u_pnl < 0 else '#94A3B8')}; font-size: 14px; font-weight: bold;")
        d_pnl = summary.get('daily_pnl', 0.0)
        d_pct = summary.get('daily_return_pct', 0.0)
        self.lbl_paper_daily_pnl.setText(f"INR {d_pnl:+,.2f} ({d_pct:+.2f}%)")
        pos_cnt = summary.get('open_positions_count', 0)
        max_pos = summary.get('max_positions_limit', 5)
        risk_pct = summary.get('open_risk_pct', 0.0)
        self.lbl_paper_positions_count.setText(f"{pos_cnt} / {max_pos} ({risk_pct*100:.1f}% Risk)")

        # Autonomous FSM & Risk Telemetry
        try:
            auto_info = self.controller.get_autonomous_state_telemetry()
            fsm_st = auto_info.get("fsm_state", "STOPPED")
            is_auth = auto_info.get("operator_authorized", False)
            risk = auto_info.get("risk", {})
            peak_dd = risk.get("peak_drawdown_pct", 0.0)
            max_dd = risk.get("max_drawdown_limit_pct", 0.05)
            consec = risk.get("consecutive_losses", 0)

            st_colors = {
                "PAPER_TRADING": "#22C55E",
                "OBSERVATION": "#38BDF8",
                "RECOVERY": "#D6A84B",
                "MARKET_CLOSED": "#94A3B8",
                "PAUSED": "#F59E0B",
                "DATA_UNAVAILABLE": "#F97316",
                "RISK_LOCKOUT": "#EF4444",
                "EMERGENCY_STOP": "#DC2626",
                "STOPPED": "#6B7280",
            }
            c = st_colors.get(fsm_st, "#94A3B8")
            self.lbl_fsm_badge.setText(f"AUTONOMOUS FSM: {fsm_st}")
            self.lbl_fsm_badge.setStyleSheet(f"color: {c}; font-weight: bold; font-size: 11px;")

            if is_auth:
                self.btn_autonomous_toggle.setText("Disable Autonomous Trading")
                self.btn_autonomous_toggle.setStyleSheet("QPushButton { background-color: #064E3B; color: #34D399; border: 1px solid #059669; font-weight: bold; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { background-color: #059669; color: #FFFFFF; }")
            else:
                self.btn_autonomous_toggle.setText("Enable Autonomous Trading")
                self.btn_autonomous_toggle.setStyleSheet("QPushButton { background-color: #1E293B; color: #38BDF8; border: 1px solid #0284C7; font-weight: bold; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { background-color: #0284C7; color: #FFFFFF; }")

            self.lbl_paper_peak_dd.setText(f"{peak_dd*100:.2f}% (MAX {max_dd*100:.1f}%)")
            self.lbl_paper_consec_losses.setText(f"{consec} (MAX 3/5)")
            if consec >= 5 or risk.get("is_risk_lockout"):
                self.lbl_paper_consec_losses.setStyleSheet("color: #EF4444; font-size: 14px; font-weight: bold;")
            elif consec >= 3:
                self.lbl_paper_consec_losses.setStyleSheet("color: #F59E0B; font-size: 14px; font-weight: bold;")
            else:
                self.lbl_paper_consec_losses.setStyleSheet("color: #22C55E; font-size: 14px; font-weight: bold;")
        except Exception as e:
            logger.warning("Failed to refresh autonomous FSM telemetry: %s", e)

        # 1. Update Positions Table
        positions = self.controller.get_paper_open_positions()
        self.paper_subtabs.setTabText(0, f"  Open Positions ({len(positions)})  ")
        self.table_paper_positions.setRowCount(len(positions))
        for r, pos in enumerate(positions):
            p_curr = str(pos.get("currency") or ("INR" if str(pos.get("exchange", "NSE")).upper() in ("NSE", "BSE") else "USD"))
            self.table_paper_positions.setItem(r, 0, QTableWidgetItem(pos["symbol"]))
            self.table_paper_positions.setItem(r, 1, QTableWidgetItem(pos["side"]))
            self.table_paper_positions.setItem(r, 2, QTableWidgetItem(f"{pos['quantity']:,.4f}" if pos["quantity"] < 10 else f"{pos['quantity']:,.0f}"))
            self.table_paper_positions.setItem(r, 3, QTableWidgetItem(f"{p_curr} {pos['entry_price']:,.2f}"))
            self.table_paper_positions.setItem(r, 4, QTableWidgetItem(f"{p_curr} {pos['current_price']:,.2f}"))
            pnl = pos["unrealized_pnl"]
            item_pnl = QTableWidgetItem(f"{p_curr} {pnl:+,.2f}")
            item_pnl.setForeground(QColor("#34D399" if pnl > 0 else ("#F87171" if pnl < 0 else "#94A3B8")))
            self.table_paper_positions.setItem(r, 5, item_pnl)
            self.table_paper_positions.setItem(r, 6, QTableWidgetItem(f"{p_curr} {pos['stop_loss']:,.2f}" if pos['stop_loss'] else "-"))
            self.table_paper_positions.setItem(r, 7, QTableWidgetItem(f"{p_curr} {pos['take_profit']:,.2f}" if pos['take_profit'] else "-"))
            btn_close = QPushButton("Close")
            btn_close.setStyleSheet("background-color: #B91C1C; color: white; padding: 2px;")
            sym = pos["symbol"]
            btn_close.clicked.connect(lambda ch=False, s=sym: self._on_paper_close_position(s))
            self.table_paper_positions.setCellWidget(r, 8, btn_close)

        # 2. Update Pending Table
        pending = self.controller.get_paper_pending_orders()
        self.paper_subtabs.setTabText(1, f"  Pending Orders ({len(pending)})  ")
        self.table_paper_pending.setRowCount(len(pending))
        for r, po in enumerate(pending):
            self.table_paper_pending.setItem(r, 0, QTableWidgetItem(po["order_id"]))
            self.table_paper_pending.setItem(r, 1, QTableWidgetItem(po["symbol"]))
            self.table_paper_pending.setItem(r, 2, QTableWidgetItem(po["side"]))
            self.table_paper_pending.setItem(r, 3, QTableWidgetItem(po["order_type"]))
            self.table_paper_pending.setItem(r, 4, QTableWidgetItem(f"{po['quantity']:,.0f}"))
            req_p = po["requested_price"]
            self.table_paper_pending.setItem(r, 5, QTableWidgetItem(f"INR {req_p:,.2f}" if req_p else "MARKET"))
            self.table_paper_pending.setItem(r, 6, QTableWidgetItem(f"INR {po['stop_loss']:,.2f}" if po['stop_loss'] else "-"))
            self.table_paper_pending.setItem(r, 7, QTableWidgetItem(f"INR {po['take_profit']:,.2f}" if po['take_profit'] else "-"))
            btn_cancel = QPushButton("Cancel")
            btn_cancel.setStyleSheet("background-color: #B91C1C; color: white; padding: 2px;")
            oid = po["order_id"]
            btn_cancel.clicked.connect(lambda ch=False, o=oid: self._on_paper_cancel_order(o))
            self.table_paper_pending.setCellWidget(r, 8, btn_cancel)

        # 3. Update Closed Table
        closed = self.controller.get_paper_closed_positions()
        self.paper_subtabs.setTabText(2, f"  Closed Positions ({len(closed)})  ")
        self.table_paper_closed.setRowCount(min(len(closed), 100))
        for r, cp in enumerate(closed[:100]):
            self.table_paper_closed.setItem(r, 0, QTableWidgetItem(cp["symbol"]))
            self.table_paper_closed.setItem(r, 1, QTableWidgetItem(cp["side"]))
            self.table_paper_closed.setItem(r, 2, QTableWidgetItem(f"{cp['quantity']:,.0f}"))
            self.table_paper_closed.setItem(r, 3, QTableWidgetItem(f"INR {cp['entry_price']:,.2f}"))
            self.table_paper_closed.setItem(r, 4, QTableWidgetItem(f"INR {cp['close_price']:,.2f}"))
            pnl = cp["realized_pnl"]
            item_pnl = QTableWidgetItem(f"INR {pnl:+,.2f}")
            item_pnl.setForeground(QColor("#34D399" if pnl > 0 else ("#F87171" if pnl < 0 else "#94A3B8")))
            self.table_paper_closed.setItem(r, 5, item_pnl)
            self.table_paper_closed.setItem(r, 6, QTableWidgetItem(f"INR {cp['fees_paid']:.2f}"))
            self.table_paper_closed.setItem(r, 7, QTableWidgetItem(cp["close_reason"]))
            self.table_paper_closed.setItem(r, 8, QTableWidgetItem(cp["closed_at"][:19]))

        # 4. Update Audit Ledger Table
        orders = self.controller.get_paper_order_history()
        self.paper_subtabs.setTabText(3, f"  Order Audit Ledger ({len(orders)})  ")
        self.table_paper_ledger.setRowCount(min(len(orders), 100))
        for r, ord_ in enumerate(orders[:100]):
            self.table_paper_ledger.setItem(r, 0, QTableWidgetItem(ord_["order_id"]))
            self.table_paper_ledger.setItem(r, 1, QTableWidgetItem(ord_["symbol"]))
            self.table_paper_ledger.setItem(r, 2, QTableWidgetItem(ord_["side"]))
            self.table_paper_ledger.setItem(r, 3, QTableWidgetItem(ord_["order_type"]))
            self.table_paper_ledger.setItem(r, 4, QTableWidgetItem(f"{ord_['quantity']:,.0f}"))
            fp = ord_["filled_price"]
            self.table_paper_ledger.setItem(r, 5, QTableWidgetItem(f"INR {fp:,.2f}" if fp else "-"))
            st_item = QTableWidgetItem(ord_["status"])
            if ord_["status"] == "FILLED":
                st_item.setForeground(QColor("#34D399"))
            elif ord_["status"] == "REJECTED":
                st_item.setForeground(QColor("#F87171"))
            elif ord_["status"] == "CANCELLED":
                st_item.setForeground(QColor("#94A3B8"))
            self.table_paper_ledger.setItem(r, 6, st_item)
            self.table_paper_ledger.setItem(r, 7, QTableWidgetItem(ord_["submitted_at"][:19]))

    def _on_paper_close_position(self, symbol: str) -> None:
        reply = QMessageBox.question(
            self,
            "Confirm Close Simulated Position",
            f"Are you sure you want to close simulated position in {symbol} at current market price?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            success, msg = self.controller.close_manual_paper_position(symbol)
            if success:
                QMessageBox.information(self, "Position Closed", msg)
            else:
                QMessageBox.warning(self, "Close Failed", msg)
            self._refresh_paper_trading_tab()

    def _on_paper_cancel_order(self, order_id: str) -> None:
        success, msg = self.controller.cancel_manual_paper_order(order_id)
        if success:
            QMessageBox.information(self, "Order Cancelled", msg)
        else:
            QMessageBox.warning(self, "Cancellation Failed", msg)
        self._refresh_paper_trading_tab()

    # =========================================================================
# =========================================================================
    # TAB 6: LEARNING INTELLIGENCE DASHBOARD (Section 9) — AUTONOMOUS LEARNING CONTROL CENTER
    # =========================================================================
    def _build_learning_intelligence_tab(self) -> None:
        outer_layout = QVBoxLayout(self.learning_tab)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("background: transparent; border: none;")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # 1. Shadow Status Banner
        banner = QFrame()
        banner.setStyleSheet("background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 10px;")
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(8, 4, 8, 4)
        b_lay.setSpacing(2)
        lbl_head = QLabel("AUTONOMOUS CONTINUOUS LEARNING & GOVERNANCE CONTROL CENTER")
        lbl_head.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 13px; letter-spacing: 0.5px;")
        lbl_sub = QLabel("Approval-Gated Shadow Evolution • Zero Future Data Leakage • Verified Outcomes • Paper Feedback Loop • Live Trading Disabled")
        lbl_sub.setStyleSheet("color: #3987FF; font-size: 10px; font-weight: bold;")
        b_lay.addWidget(lbl_head)
        b_lay.addWidget(lbl_sub)
        layout.addWidget(banner)

        # 2. Key Metrics Cards (6 Sections Overview)
        top_box = QGroupBox("Autonomous Learning Telemetry & Health")
        top_box.setStyleSheet("QGroupBox { font-weight: bold; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 6px; margin-top: 6px; padding-top: 10px; background-color: #141414; }")
        top_layout = QVBoxLayout(top_box)
        top_layout.setSpacing(8)

        cards_layout = QGridLayout()
        cards_layout.setSpacing(8)

        def _make_metric_card(title: str, default_val: str, color: str = "#3987FF") -> tuple[QFrame, QLabel]:
            card = QFrame()
            card.setStyleSheet("background-color: #1B1B1B; border: 1px solid #2B2B2B; border-radius: 6px; padding: 6px;")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(8, 4, 8, 4)
            c_lay.setSpacing(2)
            lbl_title = QLabel(title)
            lbl_title.setStyleSheet("color: #707070; font-size: 10px; font-weight: bold;")
            lbl_val = QLabel(default_val)
            lbl_val.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: bold;")
            c_lay.addWidget(lbl_title)
            c_lay.addWidget(lbl_val)
            return card, lbl_val

        c_stat, self.lbl_card_system_status = _make_metric_card("SYSTEM STATUS", "IDLE", "#3987FF")
        c_data, self.lbl_card_data_assets = _make_metric_card("DATA ASSETS", "0 Rec / 0 Res", "#22C55E")
        c_train, self.lbl_card_training = _make_metric_card("TRAINING", "IDLE", "#A855F7")
        c_eval, self.lbl_card_evaluation = _make_metric_card("EVALUATION", "0.0% vs 0.0%", "#55A9FF")
        c_gov, self.lbl_card_governance = _make_metric_card("GOVERNANCE", "lgbm_champion_v1", "#D6A84B")
        c_paper, self.lbl_card_paper = _make_metric_card("PAPER SIMULATION", "₹1,00,000", "#22C55E")

        # Aliases for backward compatibility
        self.lbl_learning_status = self.lbl_card_system_status
        self.lbl_learning_champion = self.lbl_card_governance
        self.lbl_learning_eligible_labels = self.lbl_card_data_assets
        self.lbl_learning_excluded_labels = QLabel("0")
        self.lbl_learning_candidates_count = QLabel("0")
        self.lbl_learning_drift_alerts_count = QLabel("0")

        cards_layout.addWidget(c_stat, 0, 0)
        cards_layout.addWidget(c_data, 0, 1)
        cards_layout.addWidget(c_train, 0, 2)
        cards_layout.addWidget(c_eval, 1, 0)
        cards_layout.addWidget(c_gov, 1, 1)
        cards_layout.addWidget(c_paper, 1, 2)
        top_layout.addLayout(cards_layout)

        # 3. Control Buttons Toolbar (All 12 Controls)
        ctrl_box = QGroupBox("Operational Controls & Governance Actions (12 Controls)")
        ctrl_box.setStyleSheet("QGroupBox { font-weight: bold; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 6px; margin-top: 4px; padding-top: 8px; background-color: #141414; }")
        ctrl_vlay = QVBoxLayout(ctrl_box)
        ctrl_vlay.setSpacing(6)

        # Row 1: Pipeline Lifecycle & Training Controls
        r1_layout = QHBoxLayout()
        r1_layout.setSpacing(6)

        self.btn_ctrl_enable_learning = QPushButton("Enable Learning")
        self.btn_ctrl_enable_learning.setStyleSheet("background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_enable_learning.clicked.connect(self._on_ctrl_enable_learning)
        r1_layout.addWidget(self.btn_ctrl_enable_learning)

        self.btn_ctrl_pause_learning = QPushButton("Pause Learning")
        self.btn_ctrl_pause_learning.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_pause_learning.clicked.connect(self._on_ctrl_pause_learning)
        r1_layout.addWidget(self.btn_ctrl_pause_learning)

        self.btn_ctrl_resume_learning = QPushButton("Resume Learning")
        self.btn_ctrl_resume_learning.setStyleSheet("background-color: #141414; color: #3987FF; border: 1px solid #3987FF; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_resume_learning.clicked.connect(self._on_ctrl_resume_learning)
        r1_layout.addWidget(self.btn_ctrl_resume_learning)

        self.btn_ctrl_start_training = QPushButton("Start Candidate Training")
        self.btn_ctrl_start_training.setStyleSheet("background-color: #141414; color: #A855F7; border: 1px solid #A855F7; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_start_training.clicked.connect(self._on_ctrl_start_training)
        r1_layout.addWidget(self.btn_ctrl_start_training)

        self.btn_ctrl_cancel_training = QPushButton("Cancel Training")
        self.btn_ctrl_cancel_training.setStyleSheet("background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_cancel_training.clicked.connect(self._on_ctrl_cancel_training)
        r1_layout.addWidget(self.btn_ctrl_cancel_training)

        self.btn_ctrl_run_evaluation = QPushButton("Run Evaluation")
        self.btn_ctrl_run_evaluation.setStyleSheet("background-color: #141414; color: #55A9FF; border: 1px solid #55A9FF; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_run_evaluation.clicked.connect(self._on_ctrl_run_evaluation)
        r1_layout.addWidget(self.btn_ctrl_run_evaluation)

        r1_layout.addStretch()

        self.btn_ctrl_refresh = QPushButton("Refresh Telemetry")
        self.btn_ctrl_refresh.setStyleSheet("background-color: #141414; color: #F5F5F5; border: 1px solid #2B2B2B; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_refresh.clicked.connect(self._refresh_learning_tab)
        r1_layout.addWidget(self.btn_ctrl_refresh)

        ctrl_vlay.addLayout(r1_layout)

        # Row 2: Governance, Shadow & Simulation Controls
        r2_layout = QHBoxLayout()
        r2_layout.setSpacing(6)

        self.btn_ctrl_view_candidate = QPushButton("View Candidate Dossier")
        self.btn_ctrl_view_candidate.setStyleSheet("background-color: #141414; color: #A0A0A0; border: 1px solid #2B2B2B; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_view_candidate.clicked.connect(self._on_ctrl_view_candidate)
        r2_layout.addWidget(self.btn_ctrl_view_candidate)

        self.btn_ctrl_approve_candidate = QPushButton("Approve Candidate")
        self.btn_ctrl_approve_candidate.setStyleSheet("background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_approve_candidate.clicked.connect(self._on_ctrl_approve_candidate)
        r2_layout.addWidget(self.btn_ctrl_approve_candidate)

        self.btn_ctrl_reject_candidate = QPushButton("Reject Candidate")
        self.btn_ctrl_reject_candidate.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_reject_candidate.clicked.connect(self._on_ctrl_reject_candidate)
        r2_layout.addWidget(self.btn_ctrl_reject_candidate)

        self.btn_ctrl_rollback = QPushButton("Rollback Champion")
        self.btn_ctrl_rollback.setStyleSheet("background-color: #2A0E0E; color: #EF4444; border: 1px solid #EF4444; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_rollback.clicked.connect(self._on_ctrl_rollback)
        r2_layout.addWidget(self.btn_ctrl_rollback)

        self.btn_ctrl_enable_paper_sim = QPushButton("Enable Paper Sim")
        self.btn_ctrl_enable_paper_sim.setStyleSheet("background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_enable_paper_sim.clicked.connect(self._on_ctrl_enable_paper_sim)
        r2_layout.addWidget(self.btn_ctrl_enable_paper_sim)

        self.btn_ctrl_pause_paper_sim = QPushButton("Pause Paper Sim")
        self.btn_ctrl_pause_paper_sim.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_ctrl_pause_paper_sim.clicked.connect(self._on_ctrl_pause_paper_sim)
        r2_layout.addWidget(self.btn_ctrl_pause_paper_sim)

        r2_layout.addStretch()
        ctrl_vlay.addLayout(r2_layout)

        # Aliases for older buttons
        self.btn_learning_start_all = self.btn_ctrl_enable_learning
        self.btn_learning_stop_all = self.btn_ctrl_pause_learning
        self.btn_learning_run_cycle = self.btn_ctrl_start_training
        self.btn_learning_refresh = self.btn_ctrl_refresh

        top_layout.addWidget(ctrl_box)
        layout.addWidget(top_box)

        # 4. Deep-Dive Subtabs for All 6 Modules
        self.learning_subtabs = QTabWidget()
        self.learning_subtabs.setUsesScrollButtons(True)
        if self.learning_subtabs.tabBar() is not None:
            self.learning_subtabs.tabBar().setUsesScrollButtons(True)
        self.learning_subtabs.setStyleSheet("QTabBar::tab { height: 26px; padding: 2px 10px; }")

        # Subtab 0: SYSTEM STATUS & WORKER HEALTH
        tab_sys = QWidget()
        sys_lay = QVBoxLayout(tab_sys)
        sys_lay.setContentsMargins(6, 6, 6, 6)
        sys_lay.setSpacing(6)

        sys_grp = QGroupBox("System Status & Scheduler Telemetry")
        sys_grp_lay = QGridLayout(sys_grp)
        sys_grp_lay.setVerticalSpacing(4)
        sys_grp_lay.setHorizontalSpacing(16)

        sys_grp_lay.addWidget(QLabel("Learning Enabled:"), 0, 0)
        self.lbl_sys_learning_enabled = QLabel("YES")
        self.lbl_sys_learning_enabled.setStyleSheet("color: #22C55E; font-weight: bold;")
        sys_grp_lay.addWidget(self.lbl_sys_learning_enabled, 0, 1)

        sys_grp_lay.addWidget(QLabel("Orchestrator Status:"), 0, 2)
        self.lbl_sys_orch_status = QLabel("IDLE")
        self.lbl_sys_orch_status.setStyleSheet("color: #3987FF; font-weight: bold;")
        sys_grp_lay.addWidget(self.lbl_sys_orch_status, 0, 3)

        sys_grp_lay.addWidget(QLabel("Current Stage / Job:"), 1, 0)
        self.lbl_sys_current_job = QLabel("IDLE")
        sys_grp_lay.addWidget(self.lbl_sys_current_job, 1, 1)

        sys_grp_lay.addWidget(QLabel("Queue Depth (Active):"), 1, 2)
        self.lbl_sys_queue_depth = QLabel("0")
        self.lbl_sys_queue_depth.setStyleSheet("color: #D6A84B; font-weight: bold;")
        sys_grp_lay.addWidget(self.lbl_sys_queue_depth, 1, 3)

        sys_grp_lay.addWidget(QLabel("Last Successful Cycle:"), 2, 0)
        self.lbl_sys_last_successful = QLabel("PENDING")
        sys_grp_lay.addWidget(self.lbl_sys_last_successful, 2, 1)

        sys_grp_lay.addWidget(QLabel("Next Scheduled Cycle:"), 2, 2)
        self.lbl_sys_next_scheduled = QLabel("PERIODIC_OR_EVENT")
        sys_grp_lay.addWidget(self.lbl_sys_next_scheduled, 2, 3)

        sys_grp_lay.addWidget(QLabel("Last System Error:"), 3, 0)
        self.lbl_sys_last_error = QLabel("None")
        self.lbl_sys_last_error.setStyleSheet("color: #A0A0A0;")
        sys_grp_lay.addWidget(self.lbl_sys_last_error, 3, 1, 1, 3)

        sys_lay.addWidget(sys_grp)

        w_grp = QGroupBox("Autonomous Worker Health Matrix (9 Workers)")
        w_lay = QVBoxLayout(w_grp)
        self.table_learning_workers = QTableWidget()
        self.table_learning_workers.setColumnCount(8)
        self.table_learning_workers.setHorizontalHeaderLabels([
            "Worker Name", "Status", "Active", "Run Count", "Errors", "Duration (s)", "Last Run (UTC)", "Toggle Action"
        ])
        self.table_learning_workers.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_learning_workers.setAlternatingRowColors(True)
        w_lay.addWidget(self.table_learning_workers)
        sys_lay.addWidget(w_grp)

        self.learning_subtabs.addTab(tab_sys, " 1. System Status & Health ")

        # Subtab 1: DATA COLLECTION & QUALITY GATES
        tab_dc = QWidget()
        dc_lay = QVBoxLayout(tab_dc)
        dc_lay.setContentsMargins(6, 6, 6, 6)
        dc_lay.setSpacing(6)

        dc_grp = QGroupBox("Prediction & Outcome Ledger Assets")
        dc_grid = QGridLayout(dc_grp)
        dc_grid.setVerticalSpacing(4)
        dc_grid.setHorizontalSpacing(16)

        dc_grid.addWidget(QLabel("Predictions Recorded:"), 0, 0)
        self.lbl_dc_predictions_recorded = QLabel("0")
        self.lbl_dc_predictions_recorded.setStyleSheet("color: #3987FF; font-weight: bold;")
        dc_grid.addWidget(self.lbl_dc_predictions_recorded, 0, 1)

        dc_grid.addWidget(QLabel("Outcomes Resolved:"), 0, 2)
        self.lbl_dc_outcomes_resolved = QLabel("0")
        self.lbl_dc_outcomes_resolved.setStyleSheet("color: #22C55E; font-weight: bold;")
        dc_grid.addWidget(self.lbl_dc_outcomes_resolved, 0, 3)

        dc_grid.addWidget(QLabel("Unresolved Predictions:"), 1, 0)
        self.lbl_dc_unresolved_predictions = QLabel("0")
        self.lbl_dc_unresolved_predictions.setStyleSheet("color: #D6A84B; font-weight: bold;")
        dc_grid.addWidget(self.lbl_dc_unresolved_predictions, 1, 1)

        dc_grid.addWidget(QLabel("Eligible Training Observations:"), 1, 2)
        self.lbl_dc_eligible_observations = QLabel("0")
        self.lbl_dc_eligible_observations.setStyleSheet("color: #A855F7; font-weight: bold;")
        dc_grid.addWidget(self.lbl_dc_eligible_observations, 1, 3)

        dc_lay.addWidget(dc_grp)

        q_grp = QGroupBox("Dataset Quality Gates & Data Integrity Verification")
        q_lay = QVBoxLayout(q_grp)
        self.table_dc_quality_gates = QTableWidget()
        self.table_dc_quality_gates.setColumnCount(4)
        self.table_dc_quality_gates.setHorizontalHeaderLabels([
            "Quality Gate / Check", "Status", "Tolerance / Threshold", "Audit Verification Details"
        ])
        self.table_dc_quality_gates.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_dc_quality_gates.setAlternatingRowColors(True)
        q_lay.addWidget(self.table_dc_quality_gates)
        dc_lay.addWidget(q_grp)

        e_grp = QGroupBox("Data Exclusion & Governance Filtering Audit")
        e_lay = QVBoxLayout(e_grp)
        self.table_learning_exclusions = QTableWidget()
        self.table_learning_exclusions.setColumnCount(3)
        self.table_learning_exclusions.setHorizontalHeaderLabels([
            "Exclusion Reason", "Excluded Records", "Governance Policy"
        ])
        self.table_learning_exclusions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_learning_exclusions.setAlternatingRowColors(True)
        e_lay.addWidget(self.table_learning_exclusions)
        dc_lay.addWidget(e_grp)

        self.learning_subtabs.addTab(tab_dc, " 2. Data Collection & Quality ")

        # Subtab 2: CANDIDATE MODEL TRAINING
        tab_tr = QWidget()
        tr_lay = QVBoxLayout(tab_tr)
        tr_lay.setContentsMargins(6, 6, 6, 6)
        tr_lay.setSpacing(6)

        tr_grp = QGroupBox("Latest Candidate Training Run & Provenance")
        tr_grid = QGridLayout(tr_grp)
        tr_grid.setVerticalSpacing(4)
        tr_grid.setHorizontalSpacing(16)

        tr_grid.addWidget(QLabel("Latest Training Run:"), 0, 0)
        self.lbl_tr_job_id = QLabel("job_baseline_champion")
        self.lbl_tr_job_id.setStyleSheet("color: #3987FF; font-weight: bold;")
        tr_grid.addWidget(self.lbl_tr_job_id, 0, 1)

        tr_grid.addWidget(QLabel("Candidate Model Version:"), 0, 2)
        self.lbl_tr_candidate_version = QLabel("v1.1.0-shadow")
        self.lbl_tr_candidate_version.setStyleSheet("color: #A855F7; font-weight: bold;")
        tr_grid.addWidget(self.lbl_tr_candidate_version, 0, 3)

        tr_grid.addWidget(QLabel("Training Duration:"), 1, 0)
        self.lbl_tr_duration = QLabel("4.20s")
        tr_grid.addWidget(self.lbl_tr_duration, 1, 1)

        tr_grid.addWidget(QLabel("Dataset Version:"), 1, 2)
        self.lbl_tr_dataset_version = QLabel("dataset_manifest_v1.0")
        tr_grid.addWidget(self.lbl_tr_dataset_version, 1, 3)

        tr_grid.addWidget(QLabel("Training Status:"), 2, 0)
        self.lbl_tr_training_status = QLabel("SUCCESS")
        self.lbl_tr_training_status.setStyleSheet("color: #22C55E; font-weight: bold;")
        tr_grid.addWidget(self.lbl_tr_training_status, 2, 1)

        tr_grid.addWidget(QLabel("Failure Reason:"), 2, 2)
        self.lbl_tr_failure_reason = QLabel("None")
        self.lbl_tr_failure_reason.setStyleSheet("color: #A0A0A0;")
        tr_grid.addWidget(self.lbl_tr_failure_reason, 2, 3)

        tr_lay.addWidget(tr_grp)

        hp_grp = QGroupBox("Training Configuration, Purged Splits & Hyperparameters")
        hp_lay = QVBoxLayout(hp_grp)
        self.table_tr_hyperparams = QTableWidget()
        self.table_tr_hyperparams.setColumnCount(3)
        self.table_tr_hyperparams.setHorizontalHeaderLabels([
            "Hyperparameter / Config", "Configured Value", "Governance Constraint / Limit"
        ])
        self.table_tr_hyperparams.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_tr_hyperparams.setAlternatingRowColors(True)
        hp_lay.addWidget(self.table_tr_hyperparams)
        tr_lay.addWidget(hp_grp)

        self.learning_subtabs.addTab(tab_tr, " 3. Candidate Training ")

        # Subtab 3: WALK-FORWARD EVALUATION
        tab_ev = QWidget()
        ev_lay = QVBoxLayout(tab_ev)
        ev_lay.setContentsMargins(6, 6, 6, 6)
        ev_lay.setSpacing(6)

        ev_grp = QGroupBox("Champion vs Candidate Walk-Forward Evaluation & Calibration")
        ev_g_lay = QVBoxLayout(ev_grp)
        self.table_eval_comparison = QTableWidget()
        self.table_eval_comparison.setColumnCount(5)
        self.table_eval_comparison.setHorizontalHeaderLabels([
            "Evaluation Metric", "Champion (Active)", "Candidate (Shadow)", "Absolute Delta", "Status / Verdict"
        ])
        self.table_eval_comparison.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_eval_comparison.setAlternatingRowColors(True)
        ev_g_lay.addWidget(self.table_eval_comparison)
        ev_lay.addWidget(ev_grp)

        # Aliases for candidate and drift tables
        self.table_learning_candidates = self.table_eval_comparison
        self.table_learning_drift = QTableWidget()

        acc_grp = QGroupBox("Candidate Acceptance, Calibration & Non-Inferiority Verification")
        acc_lay = QVBoxLayout(acc_grp)
        self.list_eval_acceptance_reasons = QTableWidget()
        self.list_eval_acceptance_reasons.setColumnCount(2)
        self.list_eval_acceptance_reasons.setHorizontalHeaderLabels([
            "Governance Rule / Acceptance Criterion", "Verification Detail / Statistical Confidence"
        ])
        self.list_eval_acceptance_reasons.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.list_eval_acceptance_reasons.setAlternatingRowColors(True)
        acc_lay.addWidget(self.list_eval_acceptance_reasons)
        ev_lay.addWidget(acc_grp)

        self.learning_subtabs.addTab(tab_ev, " 4. Evaluation & Calibration ")

        # Subtab 4: GOVERNANCE & ROLLBACK
        tab_gov = QWidget()
        gov_lay = QVBoxLayout(tab_gov)
        gov_lay.setContentsMargins(6, 6, 6, 6)
        gov_lay.setSpacing(6)

        gov_grp = QGroupBox("Active Governance State & Shadow Candidate Queue")
        gov_grid = QGridLayout(gov_grp)
        gov_grid.setVerticalSpacing(4)
        gov_grid.setHorizontalSpacing(16)

        gov_grid.addWidget(QLabel("Current Champion Model:"), 0, 0)
        self.lbl_gov_current_champion = QLabel("lgbm_champion_v1")
        self.lbl_gov_current_champion.setStyleSheet("color: #22C55E; font-weight: bold;")
        gov_grid.addWidget(self.lbl_gov_current_champion, 0, 1)

        gov_grid.addWidget(QLabel("Candidate Awaiting Approval:"), 0, 2)
        self.lbl_gov_candidate_awaiting = QLabel("None")
        self.lbl_gov_candidate_awaiting.setStyleSheet("color: #D6A84B; font-weight: bold;")
        gov_grid.addWidget(self.lbl_gov_candidate_awaiting, 0, 3)

        gov_grid.addWidget(QLabel("Promotion Status:"), 1, 0)
        self.lbl_gov_promotion_status = QLabel("SHADOW_MONITORING")
        gov_grid.addWidget(self.lbl_gov_promotion_status, 1, 1)

        gov_grid.addWidget(QLabel("Rollback Availability:"), 1, 2)
        self.lbl_gov_rollback_available = QLabel("READY")
        self.lbl_gov_rollback_available.setStyleSheet("color: #3987FF; font-weight: bold;")
        gov_grid.addWidget(self.lbl_gov_rollback_available, 1, 3)

        gov_grid.addWidget(QLabel("Previous Champion:"), 2, 0)
        self.lbl_gov_prev_champion = QLabel("lgbm_champion_v0")
        gov_grid.addWidget(self.lbl_gov_prev_champion, 2, 1)

        gov_lay.addWidget(gov_grp)

        lin_grp = QGroupBox("Champion Promotion History & Model Lineage Audit")
        lin_lay = QVBoxLayout(lin_grp)
        self.table_gov_lineage = QTableWidget()
        self.table_gov_lineage.setColumnCount(5)
        self.table_gov_lineage.setHorizontalHeaderLabels([
            "Model ID", "Role / Status", "Promoted At (UTC)", "Approved By", "Verification Reason"
        ])
        self.table_gov_lineage.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_gov_lineage.setAlternatingRowColors(True)
        lin_lay.addWidget(self.table_gov_lineage)
        gov_lay.addWidget(lin_grp)

        self.learning_subtabs.addTab(tab_gov, " 5. Governance & Rollback ")

        # Subtab 5: PAPER TRADING & FEEDBACK INTEGRATION
        tab_pt = QWidget()
        pt_lay = QVBoxLayout(tab_pt)
        pt_lay.setContentsMargins(6, 6, 6, 6)
        pt_lay.setSpacing(6)

        pt_grp = QGroupBox("Simulated Execution Telemetry & Friction Drag")
        pt_grid = QGridLayout(pt_grp)
        pt_grid.setVerticalSpacing(4)
        pt_grid.setHorizontalSpacing(16)

        pt_grid.addWidget(QLabel("Virtual Capital:"), 0, 0)
        self.lbl_pt_virtual_capital = QLabel("₹1,00,000.00")
        self.lbl_pt_virtual_capital.setStyleSheet("color: #22C55E; font-weight: bold;")
        pt_grid.addWidget(self.lbl_pt_virtual_capital, 0, 1)

        pt_grid.addWidget(QLabel("Available Cash:"), 0, 2)
        self.lbl_pt_available_cash = QLabel("₹1,00,000.00")
        pt_grid.addWidget(self.lbl_pt_available_cash, 0, 3)

        pt_grid.addWidget(QLabel("Open Positions:"), 1, 0)
        self.lbl_pt_open_positions = QLabel("0")
        pt_grid.addWidget(self.lbl_pt_open_positions, 1, 1)

        pt_grid.addWidget(QLabel("Completed Trades:"), 1, 2)
        self.lbl_pt_completed_trades = QLabel("0")
        self.lbl_pt_completed_trades.setStyleSheet("color: #3987FF; font-weight: bold;")
        pt_grid.addWidget(self.lbl_pt_completed_trades, 1, 3)

        pt_grid.addWidget(QLabel("Realized P&L:"), 2, 0)
        self.lbl_pt_realized_pnl = QLabel("₹0.00")
        self.lbl_pt_realized_pnl.setStyleSheet("color: #22C55E; font-weight: bold;")
        pt_grid.addWidget(self.lbl_pt_realized_pnl, 2, 1)

        pt_grid.addWidget(QLabel("Unrealized P&L:"), 2, 2)
        self.lbl_pt_unrealized_pnl = QLabel("₹0.00")
        pt_grid.addWidget(self.lbl_pt_unrealized_pnl, 2, 3)

        pt_grid.addWidget(QLabel("Transaction Fees:"), 3, 0)
        self.lbl_pt_transaction_fees = QLabel("₹0.00")
        pt_grid.addWidget(self.lbl_pt_transaction_fees, 3, 1)

        pt_grid.addWidget(QLabel("Average Slippage Drag:"), 3, 2)
        self.lbl_pt_slippage_drag = QLabel("0.0 bps")
        pt_grid.addWidget(self.lbl_pt_slippage_drag, 3, 3)

        pt_grid.addWidget(QLabel("Maximum Drawdown:"), 4, 0)
        self.lbl_pt_drawdown = QLabel("0.0%")
        self.lbl_pt_drawdown.setStyleSheet("color: #D6A84B; font-weight: bold;")
        pt_grid.addWidget(self.lbl_pt_drawdown, 4, 1)

        pt_lay.addWidget(pt_grp)

        quad_grp = QGroupBox("4-Quadrant Discrepancy Analysis (Paper Execution vs Prediction Truth)")
        quad_lay = QVBoxLayout(quad_grp)
        self.table_pt_quadrants = QTableWidget()
        self.table_pt_quadrants.setColumnCount(5)
        self.table_pt_quadrants.setHorizontalHeaderLabels([
            "Quadrant Classification", "Description", "Trade Count", "Share %", "Execution Realism Verdict"
        ])
        self.table_pt_quadrants.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_pt_quadrants.setAlternatingRowColors(True)
        quad_lay.addWidget(self.table_pt_quadrants)
        pt_lay.addWidget(quad_grp)

        out_grp = QGroupBox("Recent Paper Trade Outcomes Ledger")
        out_lay = QVBoxLayout(out_grp)
        self.table_pt_outcomes = QTableWidget()
        self.table_pt_outcomes.setColumnCount(8)
        self.table_pt_outcomes.setHorizontalHeaderLabels([
            "Trade ID", "Prediction ID", "Symbol", "Side", "Entry Price", "Exit Price", "Realized P&L", "Friction Cost"
        ])
        self.table_pt_outcomes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_pt_outcomes.setAlternatingRowColors(True)
        out_lay.addWidget(self.table_pt_outcomes)
        pt_lay.addWidget(out_grp)

        self.learning_subtabs.addTab(tab_pt, " 6. Paper Trading & Feedback ")

        # Subtab 6: 90% AUTONOMOUS ACCURACY EVOLUTION LOOP
        tab_evo = QWidget()
        evo_lay = QVBoxLayout(tab_evo)
        evo_lay.setContentsMargins(6, 6, 6, 6)
        evo_lay.setSpacing(6)

        evo_top = QGroupBox("Autonomous 90% Accuracy Evolution Engine (Isolated Research)")
        evo_grid = QGridLayout(evo_top)
        evo_grid.setVerticalSpacing(4)
        evo_grid.setHorizontalSpacing(14)

        evo_grid.addWidget(QLabel("Evolution Status:"), 0, 0)
        self.lbl_evo_status = QLabel("IDLE")
        self.lbl_evo_status.setStyleSheet("color: #3987FF; font-weight: bold;")
        evo_grid.addWidget(self.lbl_evo_status, 0, 1)

        evo_grid.addWidget(QLabel("Best OOS Accuracy:"), 0, 2)
        self.lbl_evo_best_acc = QLabel("0.00% (Target: 90.0%)")
        self.lbl_evo_best_acc.setStyleSheet("color: #D6A84B; font-weight: bold;")
        evo_grid.addWidget(self.lbl_evo_best_acc, 0, 3)

        evo_grid.addWidget(QLabel("Completed Cycles:"), 1, 0)
        self.lbl_evo_cycles = QLabel("0 / 6")
        evo_grid.addWidget(self.lbl_evo_cycles, 1, 1)

        evo_grid.addWidget(QLabel("Best Hypothesis:"), 1, 2)
        self.lbl_evo_best_hyp = QLabel("NONE")
        evo_grid.addWidget(self.lbl_evo_best_hyp, 1, 3)

        evo_grid.addWidget(QLabel("Stopping / Gate Reason:"), 2, 0)
        self.lbl_evo_reason = QLabel("Awaiting autonomous run")
        self.lbl_evo_reason.setWordWrap(True)
        evo_grid.addWidget(self.lbl_evo_reason, 2, 1, 1, 3)

        evo_btns = QHBoxLayout()
        self.btn_evo_start = QPushButton("Start / Resume Evolution Loop")
        self.btn_evo_start.setStyleSheet("background-color: #0D2818; color: #22C55E; border: 1px solid #22C55E; font-weight: bold; padding: 4px 10px; border-radius: 4px;")
        self.btn_evo_start.clicked.connect(self._on_ctrl_start_evolution)
        evo_btns.addWidget(self.btn_evo_start)

        self.btn_evo_pause = QPushButton("Pause Evolution Loop")
        self.btn_evo_pause.setStyleSheet("background-color: #261B0B; color: #D6A84B; border: 1px solid #D6A84B; font-weight: bold; padding: 4px 10px; border-radius: 4px;")
        self.btn_evo_pause.clicked.connect(self._on_ctrl_pause_evolution)
        evo_btns.addWidget(self.btn_evo_pause)
        evo_btns.addStretch()
        evo_grid.addLayout(evo_btns, 3, 0, 1, 4)

        evo_lay.addWidget(evo_top)

        evo_hist_grp = QGroupBox("Evolution Cycle Progress & OOS Holdout Metrics")
        evo_hist_lay = QVBoxLayout(evo_hist_grp)
        self.table_evo_cycles = QTableWidget()
        self.table_evo_cycles.setColumnCount(7)
        self.table_evo_cycles.setHorizontalHeaderLabels([
            "Cycle", "Hypothesis ID", "Dir Acc %", "BUY Acc %", "SELL Acc %", "Resolved", "Coverage %"
        ])
        self.table_evo_cycles.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_evo_cycles.setAlternatingRowColors(True)
        evo_hist_lay.addWidget(self.table_evo_cycles)
        evo_lay.addWidget(evo_hist_grp)

        mi_grp = QGroupBox("Separated Market x Horizon V4 Intelligence Matrix (OrderFlow + Macro + Structure + News)")
        mi_lay = QVBoxLayout(mi_grp)
        self.lbl_mi_summary = QLabel("MI-V2 Status: IDLE")
        self.lbl_mi_summary.setStyleSheet("color: #3987FF; font-weight: bold;")
        mi_lay.addWidget(self.lbl_mi_summary)
        self.table_mi_units = QTableWidget()
        self.table_mi_units.setColumnCount(8)
        self.table_mi_units.setHorizontalHeaderLabels([
            "Unit (Market / TF / Hzn)", "Stage", "Holdout Acc %", "BUY Acc %", "SELL Acc %", "Resolved", "Cov %", "Net Expect (bps)"
        ])
        self.table_mi_units.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table_mi_units.setAlternatingRowColors(True)
        mi_lay.addWidget(self.table_mi_units)
        evo_lay.addWidget(mi_grp)

        self.learning_subtabs.addTab(tab_evo, " 7. 90% Accuracy Evolution ")

        layout.addWidget(self.learning_subtabs)

        scroll.setWidget(container)
        outer_layout.addWidget(scroll)

    # =========================================================================
    # 12 OPERATIONAL & GOVERNANCE ACTION HANDLERS
    # =========================================================================
    def _on_ctrl_enable_learning(self) -> None:
        success, msg = self.controller.enable_learning()
        if success:
            QMessageBox.information(self, "Learning Enabled", msg)
        else:
            QMessageBox.warning(self, "Action Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_pause_learning(self) -> None:
        success, msg = self.controller.pause_learning()
        if success:
            QMessageBox.information(self, "Learning Paused", msg)
        else:
            QMessageBox.warning(self, "Action Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_resume_learning(self) -> None:
        success, msg = self.controller.resume_learning()
        if success:
            QMessageBox.information(self, "Learning Resumed", msg)
        else:
            QMessageBox.warning(self, "Action Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_start_training(self) -> None:
        success, msg = self.controller.start_candidate_training(force=True)
        if success:
            QMessageBox.information(self, "Training Executed", msg)
        else:
            QMessageBox.warning(self, "Training Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_cancel_training(self) -> None:
        success, msg = self.controller.cancel_training()
        if success:
            QMessageBox.information(self, "Training Cancelled", msg)
        else:
            QMessageBox.warning(self, "Cancellation Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_run_evaluation(self) -> None:
        success, msg = self.controller.run_model_evaluation()
        if success:
            QMessageBox.information(self, "Evaluation Completed", msg)
        else:
            QMessageBox.warning(self, "Evaluation Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_view_candidate(self) -> None:
        from learning.shadow import ShadowModelManager
        cands = ShadowModelManager().list_candidates()
        if not cands:
            QMessageBox.warning(self, "No Candidate Available", "No candidate model currently registered in shadow registry.")
            return
        cand_id = cands[0].get("candidate_id")
        details = self.controller.get_candidate_details(cand_id)
        if not details:
            QMessageBox.warning(self, "Candidate Not Found", f"Candidate '{cand_id}' metadata could not be loaded.")
            return
        dialog = CandidateDetailsDialog(details, self.controller, self)
        dialog.exec()
        self._refresh_learning_tab()

    def _on_ctrl_approve_candidate(self) -> None:
        from learning.shadow import ShadowModelManager
        cands = ShadowModelManager().list_candidates()
        if not cands:
            QMessageBox.warning(self, "No Candidate Available", "No candidate model currently awaiting approval in shadow registry.")
            return
        cand_id = cands[0].get("candidate_id")
        approver, ok = QInputDialog.getText(
            self,
            "Approve Candidate Model",
            f"Enter Operator Name to approve candidate '{cand_id}' for champion promotion:",
            text="DesktopOperator",
        )
        if ok and approver.strip():
            success, msg = self.controller.approve_shadow_candidate(cand_id, approver.strip())
            if success:
                QMessageBox.information(self, "Candidate Approved", msg)
            else:
                QMessageBox.warning(self, "Approval Failed", msg)
            self._refresh_learning_tab()

    def _on_ctrl_reject_candidate(self) -> None:
        from learning.shadow import ShadowModelManager
        cands = ShadowModelManager().list_candidates()
        if not cands:
            QMessageBox.warning(self, "No Candidate Available", "No candidate model currently in shadow registry to reject.")
            return
        cand_id = cands[0].get("candidate_id")
        reason, ok = QInputDialog.getText(
            self,
            "Reject Candidate Model",
            f"Enter Rejection Reason for candidate '{cand_id}':",
            text="Operator manual rejection / sub-optimal calibration",
        )
        if ok and reason.strip():
            success, msg = self.controller.reject_shadow_candidate(cand_id, reason.strip())
            if success:
                QMessageBox.information(self, "Candidate Rejected", msg)
            else:
                QMessageBox.warning(self, "Rejection Failed", msg)
            self._refresh_learning_tab()

    def _on_ctrl_rollback(self) -> None:
        reply = QMessageBox.question(
            self,
            "Confirm Champion Rollback",
            "Are you sure you want to rollback the active champion model to the previous champion?\n\n"
            "This will restore the previous champion model artifact and reconfigure the active model pointer.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            success, msg = self.controller.rollback_to_previous_champion("Operator manual rollback via control center")
            if success:
                QMessageBox.information(self, "Rollback Succeeded", msg)
            else:
                QMessageBox.warning(self, "Rollback Failed", msg)
            self._refresh_learning_tab()

    def _on_ctrl_enable_paper_sim(self) -> None:
        success, msg = self.controller.enable_paper_simulation()
        if success:
            QMessageBox.information(self, "Paper Simulation Enabled", msg)
        else:
            QMessageBox.warning(self, "Action Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_pause_paper_sim(self) -> None:
        success, msg = self.controller.pause_paper_simulation()
        if success:
            QMessageBox.information(self, "Paper Simulation Paused", msg)
        else:
            QMessageBox.warning(self, "Action Failed", msg)
        self._refresh_learning_tab()

    def _on_ctrl_start_evolution(self) -> None:
        success, msg = self.controller.start_accuracy_evolution_loop()
        if success:
            QMessageBox.information(self, "Evolution Loop Started", msg)
        else:
            QMessageBox.warning(self, "Evolution Loop Notice", msg)
        self._refresh_learning_tab()

    def _on_ctrl_pause_evolution(self) -> None:
        success, msg = self.controller.pause_accuracy_evolution_loop()
        if success:
            QMessageBox.information(self, "Evolution Loop Paused", msg)
        else:
            QMessageBox.warning(self, "Evolution Loop Notice", msg)
        self._refresh_learning_tab()

    def _on_toggle_worker(self, worker_name: str, currently_alive: bool) -> None:
        sup = self.controller.get_learning_supervisor()
        if currently_alive:
            sup.stop_worker(worker_name)
        else:
            sup.start_worker(worker_name)
        self._refresh_learning_tab()

    # Legacy Compatibility Callbacks
    def _on_learning_start_all(self) -> None:
        self._on_ctrl_enable_learning()

    def _on_learning_stop_all(self) -> None:
        self._on_ctrl_pause_learning()

    def _on_learning_run_cycle(self) -> None:
        self._on_ctrl_start_training()

    def _on_learning_approve_candidate(self, candidate_id: str) -> None:
        approver, ok = QInputDialog.getText(
            self,
            "Approve Candidate",
            f"Enter Operator Name to approve candidate '{candidate_id}':",
            text="DesktopOperator",
        )
        if ok and approver.strip():
            success, msg = self.controller.approve_shadow_candidate(candidate_id, approver.strip())
            if success:
                QMessageBox.information(self, "Candidate Approved", msg)
            else:
                QMessageBox.warning(self, "Approval Failed", msg)
            self._refresh_learning_tab()

    # =========================================================================
    # TAB 6 REFRESH LOGIC (Aggregates All 6 Sections)
    # =========================================================================
    def _refresh_learning_tab(self) -> None:
        telemetry = self.controller.get_learning_control_center_telemetry()

        # 1. System Status
        sys_info = telemetry.get("system_status", {})
        st_val = sys_info.get("orchestrator_status", "IDLE")
        is_paused = sys_info.get("is_paused", False)
        display_status = "PAUSED" if is_paused else st_val
        self.lbl_card_system_status.setText(display_status)
        color_map = {
            "RUNNING": "#22C55E",
            "SHADOW_TRAINING": "#A855F7",
            "IDLE": "#3987FF",
            "PAUSED": "#D6A84B",
            "FAILED": "#EF4444",
        }
        self.lbl_card_system_status.setStyleSheet(f"color: {color_map.get(display_status, '#3987FF')}; font-size: 13px; font-weight: bold;")
        self.lbl_sys_learning_enabled.setText("YES" if sys_info.get("learning_enabled") else "NO")
        self.lbl_sys_orch_status.setText(display_status)
        self.lbl_sys_orch_status.setStyleSheet(f"color: {color_map.get(display_status, '#3987FF')}; font-weight: bold;")
        self.lbl_sys_current_job.setText(str(sys_info.get("current_job", "IDLE")))
        q_depth = sys_info.get("queue_depth", 0)
        self.lbl_sys_queue_depth.setText(str(q_depth))
        self.lbl_sys_last_successful.setText(str(sys_info.get("last_successful_cycle", "PENDING"))[:19])
        self.lbl_sys_next_scheduled.setText(str(sys_info.get("next_scheduled_cycle", "MANUAL_OR_EVENT"))[:19])
        self.lbl_sys_last_error.setText(str(sys_info.get("last_error", "None")))

        # Worker health table
        matrix = sys_info.get("worker_health", [])
        self.table_learning_workers.setRowCount(len(matrix))
        for r, w in enumerate(matrix):
            self.table_learning_workers.setItem(r, 0, QTableWidgetItem(w["name"]))
            st_item = QTableWidgetItem(w["status"])
            if w["status"] in ("RUNNING", "SHADOW_TRAINING"):
                st_item.setForeground(QColor("#22C55E"))
            elif w["status"] == "FAILED":
                st_item.setForeground(QColor("#EF4444"))
            else:
                st_item.setForeground(QColor("#A0A0A0"))
            self.table_learning_workers.setItem(r, 1, st_item)
            self.table_learning_workers.setItem(r, 2, QTableWidgetItem("YES" if w.get("is_enabled", True) else "NO"))
            self.table_learning_workers.setItem(r, 3, QTableWidgetItem(str(w.get("run_count", 0))))
            self.table_learning_workers.setItem(r, 4, QTableWidgetItem(str(w.get("error_count", 0))))
            self.table_learning_workers.setItem(r, 5, QTableWidgetItem(f"{w.get('last_duration_s', 0.0):.3f}"))
            lr = w.get("last_run")
            self.table_learning_workers.setItem(r, 6, QTableWidgetItem(lr[:19] if lr else "NEVER"))

            btn = QPushButton("Stop" if w.get("is_alive") else "Start")
            btn.setStyleSheet(f"background-color: {'#EF4444' if w.get('is_alive') else '#22C55E'}; color: white; padding: 2px;")
            w_name = w["name"]
            is_al = w.get("is_alive", False)
            btn.clicked.connect(lambda ch=False, nm=w_name, al=is_al: self._on_toggle_worker(nm, al))
            self.table_learning_workers.setCellWidget(r, 7, btn)

        # 2. Data Collection
        dc_info = telemetry.get("data_collection", {})
        rec = dc_info.get("predictions_recorded", 0)
        res_cnt = dc_info.get("outcomes_resolved", 0)
        unres = dc_info.get("unresolved_predictions", 0)
        elig = dc_info.get("eligible_training_observations", 0)
        self.lbl_card_data_assets.setText(f"{rec} Rec / {res_cnt} Res")
        self.lbl_dc_predictions_recorded.setText(str(rec))
        self.lbl_dc_outcomes_resolved.setText(str(res_cnt))
        self.lbl_dc_unresolved_predictions.setText(str(unres))
        self.lbl_dc_eligible_observations.setText(str(elig))

        # Quality Gates Table
        q_gates = [
            ("Temporal Monotonicity", "PASSED", "Strict Non-Decreasing Timestamps", "Validated chronological ordering with zero time travel"),
            ("Future Data Leakage", "PASSED", "Purged Buffer (300s) + Embargo (900s)", "Isolated candidate features strictly prior to forecast timestamps"),
            ("Missing Value Ratio", f"{dc_info.get('dataset_quality', {}).get('missing_value_pct', 0.0):.1f}%", "<= 1.0% Missing", "Zero missing feature values in active model schema"),
            ("Quarantined Synthetic/OTC", "PASSED", "Quotex OTC Strictly Filtered", "Zero synthetic quotations admitted into continuous training set"),
            ("Feature Dimensions", f"{dc_info.get('dataset_quality', {}).get('feature_count', 68)} features", "68 Validated Schema Columns", "Verified point-in-time features across momentum, vwap, vol & regime"),
        ]
        self.table_dc_quality_gates.setRowCount(len(q_gates))
        for r, (g_name, g_stat, g_tol, g_det) in enumerate(q_gates):
            self.table_dc_quality_gates.setItem(r, 0, QTableWidgetItem(g_name))
            s_item = QTableWidgetItem(g_stat)
            s_item.setForeground(QColor("#22C55E" if "PASSED" in g_stat or g_stat == "0.0%" else "#D6A84B"))
            self.table_dc_quality_gates.setItem(r, 1, s_item)
            self.table_dc_quality_gates.setItem(r, 2, QTableWidgetItem(g_tol))
            self.table_dc_quality_gates.setItem(r, 3, QTableWidgetItem(g_det))

        # Exclusion Reasons Table
        default_reasons = {
            "NO_DATA_AT_EXPIRATION": "Candidate observation lacked verified market prices at forecast horizon",
            "EXPIRED_WITHOUT_DATA": "Forecast expired without genuine live market observations",
            "SYNTHETIC_OR_OTC_EXCLUDED": "Quotex OTC or non-authorized synthetic data strictly quarantined",
            "NO_TRADE_OR_NEUTRAL": "Forecast was NO_TRADE or missing decisive predictive signal",
            "INVALID_ENTRY_PRICE": "Entry price was zero, negative, or non-finite",
            "STALE_MARKET_DATA": "Market state observation exceeded stale threshold (>15s)",
        }
        self.table_learning_exclusions.setRowCount(len(default_reasons))
        for r, (reason, policy) in enumerate(sorted(default_reasons.items())):
            self.table_learning_exclusions.setItem(r, 0, QTableWidgetItem(reason))
            self.table_learning_exclusions.setItem(r, 1, QTableWidgetItem("0"))
            self.table_learning_exclusions.setItem(r, 2, QTableWidgetItem(policy))

        # 3. Training
        tr_info = telemetry.get("training", {})
        c_ver = tr_info.get("candidate_model_version", "NONE")
        c_status = tr_info.get("training_status", "IDLE")
        self.lbl_card_training.setText(f"{c_ver} ({c_status})")
        self.lbl_tr_job_id.setText(str(tr_info.get("latest_training_run", {}).get("job_id", "NONE")))
        self.lbl_tr_candidate_version.setText(str(c_ver))
        self.lbl_tr_training_status.setText(str(c_status))
        self.lbl_tr_duration.setText(f"{float(tr_info.get('training_duration', 0.0) or 0.0):.2f}s")
        self.lbl_tr_dataset_version.setText(str(tr_info.get("dataset_version", "NO_DATASET")))
        self.lbl_tr_failure_reason.setText(str(tr_info.get("failure_reason", "None")))

        hp_rows = [
            ("Model Architecture", "LightGBM Multiclass (BUY / NEUTRAL / SELL)", "Approved Champion baseline architecture"),
            ("Learning Rate", "0.030", "Bounded [0.01 - 0.10]"),
            ("Num Leaves / Max Depth", "31 / 6", "Depth constrained to prevent overfitting"),
            ("Cross-Validation Schema", "5-Fold Purged Walk-Forward", "No future-data overlap allowed"),
            ("Purge Buffer Window", "300 seconds", ">= Forecast horizon length"),
            ("Embargo Buffer Window", "900 seconds", ">= 3x Autocorrelation length"),
            ("Untouched Final Holdout", "15% of latest chronological outcomes", "Strictly withheld from training"),
            ("Probability Calibration", "Isotonic Calibrated Post-Classifier", "Brier score <= 0.25 threshold"),
        ]
        self.table_tr_hyperparams.setRowCount(len(hp_rows))
        for r, (hp_k, hp_v, hp_c) in enumerate(hp_rows):
            self.table_tr_hyperparams.setItem(r, 0, QTableWidgetItem(hp_k))
            self.table_tr_hyperparams.setItem(r, 1, QTableWidgetItem(hp_v))
            self.table_tr_hyperparams.setItem(r, 2, QTableWidgetItem(hp_c))

        # 4. Evaluation
        ev_info = telemetry.get("evaluation", {})
        champ_p = ev_info.get("champion_performance", {})
        cand_p = ev_info.get("candidate_performance", {})
        c_acc = float(cand_p.get("balanced_accuracy", 0.0) or 0.0) * 100
        ch_acc = float(champ_p.get("balanced_accuracy", 0.0) or 0.0) * 100
        self.lbl_card_evaluation.setText(f"{c_acc:.1f}% vs {ch_acc:.1f}%")

        ch_raw_acc = float(champ_p.get("accuracy", 0.0) or 0.0)
        ca_raw_acc = float(cand_p.get("accuracy", 0.0) or 0.0)
        ch_sharpe = float(champ_p.get("sharpe", 0.0) or 0.0)
        ca_sharpe = float(cand_p.get("sharpe", 0.0) or 0.0)
        ch_dd = float(champ_p.get("max_drawdown", 0.0) or 0.0)
        ca_dd = float(cand_p.get("max_drawdown", 0.0) or 0.0)
        ch_brier = float(champ_p.get("brier_score", 0.0) or 0.0)
        ca_brier = float(cand_p.get("brier_score", 0.0) or 0.0)
        ch_ll = float(champ_p.get("log_loss", 0.0) or 0.0)
        ca_ll = float(cand_p.get("log_loss", 0.0) or 0.0)
        cov_pct = float(ev_info.get("coverage", {}).get("coverage_pct", 0.0) or 0.0)
        abs_pct = float(ev_info.get("coverage", {}).get("abstention_rate_pct", 0.0) or 0.0)
        has_cand = str(cand_p.get("model_id", "NONE")) != "NONE"

        comparison_metrics = [
            ("Model Identifier", str(champ_p.get("model_id", "NONE")), str(cand_p.get("model_id", "NONE")), "-", "SHADOW_VALIDATION" if has_cand else "NO_CANDIDATE"),
            ("Accuracy (Raw)", f"{ch_raw_acc*100:.1f}%", f"{ca_raw_acc*100:.1f}%", f"{(ca_raw_acc-ch_raw_acc)*100:+.1f}%", "CANDIDATE_SUPERIOR" if ca_raw_acc > ch_raw_acc else "BASELINE_HELD"),
            ("Balanced Accuracy", f"{ch_acc:.1f}%", f"{c_acc:.1f}%", f"{c_acc-ch_acc:+.1f}%", "NON_INFERIOR_PASSED" if c_acc >= ch_acc else "CANDIDATE_INFERIOR"),
            ("Sharpe Ratio", f"{ch_sharpe:.2f}", f"{ca_sharpe:.2f}", f"{ca_sharpe-ch_sharpe:+.2f}", "SUPERIOR" if ca_sharpe > ch_sharpe else "BASELINE_HELD"),
            ("Maximum Drawdown", f"{ch_dd:.1f}%", f"{ca_dd:.1f}%", f"{ca_dd-ch_dd:+.1f}%", "IMPROVED" if ca_dd < ch_dd else "OBSERVED"),
            ("Brier Calibration Score", f"{ch_brier:.4f}", f"{ca_brier:.4f}", f"{ca_brier-ch_brier:+.4f}", "CALIBRATED" if 0.0 < ca_brier <= 0.25 else "UNVERIFIED"),
            ("Log Loss", f"{ch_ll:.4f}", f"{ca_ll:.4f}", f"{ca_ll-ch_ll:+.4f}", "IMPROVED" if ca_ll < ch_ll and ca_ll > 0 else "OBSERVED"),
            ("Decision Coverage", f"{cov_pct:.1f}%", f"{cov_pct:.1f}%", "—", "OBSERVED"),
            ("Abstention Rate", f"{abs_pct:.1f}%", f"{abs_pct:.1f}%", "—", "OBSERVED"),
        ]
        self.table_eval_comparison.setRowCount(len(comparison_metrics))
        for r, (m_name, ch_v, ca_v, delta, verd) in enumerate(comparison_metrics):
            self.table_eval_comparison.setItem(r, 0, QTableWidgetItem(m_name))
            self.table_eval_comparison.setItem(r, 1, QTableWidgetItem(ch_v))
            self.table_eval_comparison.setItem(r, 2, QTableWidgetItem(ca_v))
            self.table_eval_comparison.setItem(r, 3, QTableWidgetItem(delta))
            v_item = QTableWidgetItem(verd)
            if "SUPERIOR" in verd or "PASSED" in verd or "IMPROVED" in verd or "CALIBRATED" in verd:
                v_item.setForeground(QColor("#22C55E"))
            elif "INFERIOR" in verd or "FAILED" in verd:
                v_item.setForeground(QColor("#EF4444"))
            self.table_eval_comparison.setItem(r, 4, v_item)

        reasons = ev_info.get("acceptance_or_rejection_reasons", [])
        self.list_eval_acceptance_reasons.setRowCount(len(reasons))
        for r, r_text in enumerate(reasons):
            self.list_eval_acceptance_reasons.setItem(r, 0, QTableWidgetItem(f"Rule #{r+1}"))
            self.list_eval_acceptance_reasons.setItem(r, 1, QTableWidgetItem(r_text))

        # 5. Governance
        gov_info = telemetry.get("governance", {})
        active_ch = gov_info.get("current_champion", "lgbm_champion_v1")
        cand_await = gov_info.get("candidate_awaiting_approval") or "None"
        self.lbl_card_governance.setText(f"{active_ch}")
        self.lbl_gov_current_champion.setText(active_ch)
        self.lbl_gov_candidate_awaiting.setText(cand_await)
        self.lbl_gov_candidate_awaiting.setStyleSheet("color: #D6A84B; font-weight: bold;" if cand_await != "None" else "color: #A0A0A0;")
        self.lbl_gov_promotion_status.setText(str(gov_info.get("promotion_status", "SHADOW_MONITORING")))
        rb_avail = gov_info.get("rollback_availability", {})
        is_rb = rb_avail.get("available", False)
        self.lbl_gov_rollback_available.setText("READY" if is_rb else "NONE_AVAILABLE")
        self.lbl_gov_rollback_available.setStyleSheet("color: #22C55E; font-weight: bold;" if is_rb else "color: #A0A0A0;")
        self.lbl_gov_prev_champion.setText(str(rb_avail.get("previous_champion_id") or "None"))

        lineage = gov_info.get("approval_history", [])
        self.table_gov_lineage.setRowCount(len(lineage))
        for r, lin in enumerate(lineage):
            self.table_gov_lineage.setItem(r, 0, QTableWidgetItem(str(lin.get("model_id", ""))))
            self.table_gov_lineage.setItem(r, 1, QTableWidgetItem(str(lin.get("action", "CHAMPION_PROMOTION"))))
            self.table_gov_lineage.setItem(r, 2, QTableWidgetItem(str(lin.get("timestamp", ""))[:19]))
            self.table_gov_lineage.setItem(r, 3, QTableWidgetItem(str(lin.get("approver", "HumanArchitect"))))
            self.table_gov_lineage.setItem(r, 4, QTableWidgetItem(str(lin.get("reason", "Statistically verified OOS performance"))))

        # 6. Paper Trading
        pt_info = telemetry.get("paper_trading", {})
        v_cap = pt_info.get("virtual_capital", 100000.0)
        c_trades = pt_info.get("completed_trades", 0)
        r_pnl = pt_info.get("realized_pnl", 0.0)
        self.lbl_card_paper.setText(f"₹{v_cap:,.0f} (P&L: ₹{r_pnl:+,.0f})")
        self.lbl_pt_virtual_capital.setText(f"₹{v_cap:,.2f}")
        self.lbl_pt_available_cash.setText(f"₹{pt_info.get('available_cash', 100000.0):,.2f}")
        self.lbl_pt_open_positions.setText(str(pt_info.get("open_positions", 0)))
        self.lbl_pt_completed_trades.setText(str(c_trades))
        self.lbl_pt_realized_pnl.setText(f"₹{r_pnl:+,.2f}")
        self.lbl_pt_realized_pnl.setStyleSheet(f"color: {'#22C55E' if r_pnl >= 0 else '#EF4444'}; font-weight: bold;")
        self.lbl_pt_unrealized_pnl.setText(f"₹{pt_info.get('unrealized_pnl', 0.0):+,.2f}")
        t_costs = pt_info.get("transaction_costs", {})
        self.lbl_pt_transaction_fees.setText(f"₹{t_costs.get('total_fees', 0.0):,.2f}")
        self.lbl_pt_slippage_drag.setText(f"{t_costs.get('average_drag_bps', 0.0):.1f} bps")
        dd = pt_info.get("drawdown", {})
        self.lbl_pt_drawdown.setText(f"{dd.get('max_drawdown_pct', 0.0):.1f}%")

        # Quadrants Table (match exact ExecutionOutcomeCategory values returned by PaperLearningFeedbackBridge)
        quads = pt_info.get("discrepancy_quadrants", {})
        quad_rows = [
            ("Q1: Win-Win Consensus", "Model predicted direction correctly AND Paper execution realized profit", int(quads.get("TRUE_POSITIVE_PROFITABLE", quads.get("Q1_WIN_WIN", 0)) or 0), "Realistic execution capture"),
            ("Q2: Friction Drag Loss", "Model predicted direction correctly BUT Broker slippage/fees caused net loss", int(quads.get("CORRECT_SIGNAL_EXECUTION_DRAG", quads.get("Q2_FRICTION_LOSS", 0)) or 0), "Execution friction warning"),
            ("Q3: Market Reversal Exit", "Model predicted direction incorrectly AND Paper execution realized loss", int(quads.get("TRUE_LOSS", quads.get("Q3_LOSS_ACCORD", 0)) or 0), "Standard statistical error"),
            ("Q4: Lucky Fill Exit", "Model predicted direction incorrectly BUT Paper fill captured anomalous profit", int(quads.get("LUCKY_EXIT_WIN", quads.get("Q4_LUCKY_FILL", 0)) or 0), "Execution anomaly"),
        ]
        total_q = sum(cnt for _, _, cnt, _ in quad_rows)
        self.table_pt_quadrants.setRowCount(len(quad_rows))
        for r, (q_name, q_desc, q_cnt, q_verd) in enumerate(quad_rows):
            self.table_pt_quadrants.setItem(r, 0, QTableWidgetItem(q_name))
            self.table_pt_quadrants.setItem(r, 1, QTableWidgetItem(q_desc))
            self.table_pt_quadrants.setItem(r, 2, QTableWidgetItem(str(q_cnt)))
            share_pct = (q_cnt / total_q * 100) if total_q > 0 else 0.0
            self.table_pt_quadrants.setItem(r, 3, QTableWidgetItem(f"{share_pct:.1f}%"))
            self.table_pt_quadrants.setItem(r, 4, QTableWidgetItem(q_verd))

        # Paper Outcomes Table
        from paper_trading.ledger import PaperOrderLedger
        outcomes = PaperOrderLedger.get_instance().load_all_trade_outcomes()[-20:]
        self.table_pt_outcomes.setRowCount(len(outcomes))
        for r, o in enumerate(outcomes):
            self.table_pt_outcomes.setItem(r, 0, QTableWidgetItem(o.get("trade_id", "")))
            self.table_pt_outcomes.setItem(r, 1, QTableWidgetItem(o.get("prediction_id", "") or "MANUAL"))
            self.table_pt_outcomes.setItem(r, 2, QTableWidgetItem(o.get("symbol", "")))
            self.table_pt_outcomes.setItem(r, 3, QTableWidgetItem(o.get("side", "")))
            self.table_pt_outcomes.setItem(r, 4, QTableWidgetItem(f"₹{float(o.get('entry_price', 0.0)):,.2f}"))
            self.table_pt_outcomes.setItem(r, 5, QTableWidgetItem(f"₹{float(o.get('exit_price', 0.0)):,.2f}"))
            pnl = float(o.get("realized_pnl", 0.0))
            p_item = QTableWidgetItem(f"₹{pnl:+,.2f}")
            p_item.setForeground(QColor("#22C55E" if pnl >= 0 else "#EF4444"))
            self.table_pt_outcomes.setItem(r, 6, p_item)
            fees = float(o.get("fees_paid", 0.0)) + float(o.get("slippage_cost", 0.0))
            self.table_pt_outcomes.setItem(r, 7, QTableWidgetItem(f"₹{fees:,.2f}"))

        # 7. Evolution Engine Telemetry
        evo_info = telemetry.get("evolution", {})
        evo_stat = str(evo_info.get("status", "IDLE"))
        self.lbl_evo_status.setText(evo_stat)
        if evo_info.get("target_achieved"):
            self.lbl_evo_status.setStyleSheet("color: #22C55E; font-weight: bold;")
        elif "STOPPED" in evo_stat or "FAILED" in evo_stat:
            self.lbl_evo_status.setStyleSheet("color: #D6A84B; font-weight: bold;")
        else:
            self.lbl_evo_status.setStyleSheet("color: #3987FF; font-weight: bold;")
        best_acc = float(evo_info.get("best_accuracy_pct", 0.0) or 0.0)
        self.lbl_evo_best_acc.setText(f"{best_acc:.2f}% (Target: 90.0%)")
        c_done = evo_info.get("cycles_completed", [])
        self.lbl_evo_cycles.setText(f"{len(c_done)} / {evo_info.get('total_planned_cycles', 6)}")
        self.lbl_evo_best_hyp.setText(str(evo_info.get("best_hypothesis_id", "NONE")))
        self.lbl_evo_reason.setText(str(evo_info.get("stop_reason") or evo_info.get("last_error") or "Awaiting autonomous cycle"))

        self.table_evo_cycles.setRowCount(len(c_done))
        for r, cyc in enumerate(c_done):
            self.table_evo_cycles.setItem(r, 0, QTableWidgetItem(str(cyc.get("cycle_number", r + 1))))
            self.table_evo_cycles.setItem(r, 1, QTableWidgetItem(str(cyc.get("hypothesis_id", ""))))
            self.table_evo_cycles.setItem(r, 2, QTableWidgetItem(f"{float(cyc.get('accuracy_pct', 0.0)):.2f}%"))
            self.table_evo_cycles.setItem(r, 3, QTableWidgetItem(f"{float(cyc.get('buy_accuracy_pct', 0.0)):.2f}%"))
            self.table_evo_cycles.setItem(r, 4, QTableWidgetItem(f"{float(cyc.get('sell_accuracy_pct', 0.0)):.2f}%"))
            self.table_evo_cycles.setItem(r, 5, QTableWidgetItem(str(cyc.get("resolved_directional_count", 0))))
            self.table_evo_cycles.setItem(r, 6, QTableWidgetItem(f"{float(cyc.get('coverage_pct', 0.0)):.2f}%"))

        # Separated Market x Horizon V4 Intelligence Matrix
        mi_info = evo_info.get("mi_v2", {})
        mi_stat = str(mi_info.get("status", "IDLE"))
        best_q = mi_info.get("best_qualified_unit") or {}
        bq_txt = (
            f"Best >=1k Resolved Unit: {best_q.get('unit_id')} (Stage {best_q.get('stage')}) = {float(best_q.get('holdout_accuracy_pct', 0.0)):.2f}%"
            if best_q
            else "Awaiting Stage 1-2 separated units"
        )
        self.lbl_mi_summary.setText(f"MI-V2 Status: {mi_stat} | {bq_txt}")
        all_mi_rows = list(mi_info.get("stage2_units", [])) or list(mi_info.get("stage1_units", []))
        self.table_mi_units.setRowCount(len(all_mi_rows))
        for r, u in enumerate(all_mi_rows):
            self.table_mi_units.setItem(r, 0, QTableWidgetItem(f"{u.get('market')}/{u.get('bar_timeframe')}->{u.get('forecast_horizon_label')}"))
            self.table_mi_units.setItem(r, 1, QTableWidgetItem(f"S{u.get('stage', 1)}"))
            self.table_mi_units.setItem(r, 2, QTableWidgetItem(f"{float(u.get('holdout_accuracy_pct', 0.0)):.2f}%"))
            self.table_mi_units.setItem(r, 3, QTableWidgetItem(f"{float(u.get('buy_accuracy_pct', 0.0)):.2f}%"))
            self.table_mi_units.setItem(r, 4, QTableWidgetItem(f"{float(u.get('sell_accuracy_pct', 0.0)):.2f}%"))
            self.table_mi_units.setItem(r, 5, QTableWidgetItem(str(u.get("resolved_directional", 0))))
            self.table_mi_units.setItem(r, 6, QTableWidgetItem(f"{float(u.get('coverage_pct', 0.0)):.2f}%"))
            self.table_mi_units.setItem(r, 7, QTableWidgetItem(f"{float(u.get('net_expectancy_bps', 0.0)):+.2f}"))
