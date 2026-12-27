"""Dedicated Quotex Imported-Data & Read-Only Quantitative Research Workspace (OMEGA Section 5B).

Safety & Provenance Invariants:
- Quotex remains strictly imported-data-only (CSV / JSON files).
- No browser automation, scraping, credentials, login, undocumented APIs, or execution.
- Unimported Quotex instruments strictly report QUOTEX DATA UNAVAILABLE without proxy fallback.
- Imported historical bars drive quantitative indicators, structure, uncertainty, and analysis ONLY.
- All risk token issuance and simulated/live order execution remain permanently disabled.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.config import settings
from desktop.chart_widget import LiveCandlestickChartWidget
from desktop.quotex_async_worker import QuotexTaskCoordinator
from market_data.providers.quotex.symbols import QuotexSymbolRegistry

logger = logging.getLogger("desktop.quotex_tab")


class QuotexWorkspaceWidget(QWidget):
    """Dedicated Quotex Workspace supporting compliant file import, audit, charting & read-only analysis."""

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.active_symbol: str = "QUOTEX:EURUSD_OTC"
        self.active_timeframe: str = "5m"
        self.active_horizon: str = "1h"
        self._last_analysis: dict[str, Any] = {}
        self._task_coordinator = QuotexTaskCoordinator(parent=self)
        self._task_coordinator.job_started.connect(self._on_async_job_started)
        self._task_coordinator.job_progress.connect(self._on_async_job_progress)
        self._task_coordinator.job_finished.connect(self._on_async_job_finished)
        self._task_coordinator.job_failed.connect(self._on_async_job_failed)
        self._task_coordinator.job_cancelled.connect(self._on_async_job_cancelled)
        self._lifecycle_timer = QTimer(self)
        self._lifecycle_timer.setInterval(120_000)
        self._lifecycle_timer.timeout.connect(self._on_auto_lifecycle_tick)
        self._setup_ui()
        self.refresh_workspace()

    def closeEvent(self, event: Any) -> None:
        self.shutdown_workers(timeout_ms=2500)
        super().closeEvent(event)

    def shutdown_workers(self, timeout_ms: int = 2500) -> int:
        """Stop all background Quotex workers and wait cleanly before application exit."""
        if hasattr(self, "_lifecycle_timer") and self._lifecycle_timer.isActive():
            self._lifecycle_timer.stop()
        if hasattr(self, "_task_coordinator"):
            return int(self._task_coordinator.shutdown_all(timeout_ms=timeout_ms))
        return 0

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        # 1. Permanent Execution Quarantine & Integrity Banner
        banner = QFrame()
        banner.setStyleSheet(
            "QFrame { background-color: #1A0B0E; border: 1px solid #7F1D1D; border-radius: 6px; padding: 6px; }"
        )
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(10, 4, 10, 4)
        b_lay.setSpacing(10)

        lbl_title = QLabel("QUOTEX IMPORTED-DATA WORKSPACE")
        lbl_title.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        lbl_title.setStyleSheet("color: #F87171; border: none;")
        b_lay.addWidget(lbl_title)

        self.lbl_quarantine_lock = QLabel(
            "EXECUTION PERMANENTLY PROHIBITED — READ-ONLY CSV/JSON IMPORT & RESEARCH ANALYSIS"
        )
        self.lbl_quarantine_lock.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_quarantine_lock.setStyleSheet(
            "background-color: #450A0A; color: #FECACA; border: 1px solid #DC2626; "
            "border-radius: 4px; padding: 3px 8px;"
        )
        b_lay.addWidget(self.lbl_quarantine_lock)
        b_lay.addStretch()

        self.lbl_qx_live_status = QLabel("LIVE MODE: UNAVAILABLE (NO OFFICIAL API)")
        self.lbl_qx_live_status.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_qx_live_status.setStyleSheet(
            "background-color: #1F1F23; color: #F87171; border: 1px solid #7F1D1D; "
            "border-radius: 4px; padding: 3px 8px;"
        )
        b_lay.addWidget(self.lbl_qx_live_status)

        self.lbl_qx_mode_badge = QLabel("MODE: QUOTEX DATA UNAVAILABLE")
        self.lbl_qx_mode_badge.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self.lbl_qx_mode_badge.setStyleSheet(
            "background-color: #27272A; color: #F59E0B; border: 1px solid #78350F; "
            "border-radius: 4px; padding: 3px 8px;"
        )
        b_lay.addWidget(self.lbl_qx_mode_badge)
        root.addWidget(banner)

        # 2. Interactive Controls Toolbar (Symbol, Filter, TF, Horizon, File Import, Run Analysis)
        ctrl = QFrame()
        ctrl.setStyleSheet(
            "QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 6px; padding: 4px; }"
        )
        c_lay = QHBoxLayout(ctrl)
        c_lay.setContentsMargins(8, 6, 8, 6)
        c_lay.setSpacing(8)

        c_lay.addWidget(QLabel("Instrument:"))
        self.cmb_qx_symbol = QComboBox()
        for m in QuotexSymbolRegistry.get_all_mappings():
            a_lbl = getattr(m.asset_type, "value", str(m.asset_type))
            self.cmb_qx_symbol.addItem(f"{m.provider_symbol}  [{a_lbl}]", m.canonical_symbol)
        idx_def = self.cmb_qx_symbol.findData(self.active_symbol)
        if idx_def >= 0:
            self.cmb_qx_symbol.setCurrentIndex(idx_def)
        self.cmb_qx_symbol.currentIndexChanged.connect(self._on_symbol_combo_changed)
        c_lay.addWidget(self.cmb_qx_symbol, stretch=1)

        c_lay.addWidget(QLabel("Filter:"))
        self.cmb_qx_filter = QComboBox()
        self.cmb_qx_filter.addItems([
            "ALL",
            "IMPORTED_ONLY",
            "UNIMPORTED_ONLY",
            "FOREX_OTC",
            "PROPRIETARY_OTC",
            "FOREX_SPOT",
            "CRYPTO",
        ])
        self.cmb_qx_filter.currentTextChanged.connect(lambda _: self.refresh_catalog())
        c_lay.addWidget(self.cmb_qx_filter)

        c_lay.addWidget(QLabel("Timeframe:"))
        self.cmb_qx_tf = QComboBox()
        self.cmb_qx_tf.addItems(["1m", "5m", "15m", "30m", "1h", "4h", "1d"])
        self.cmb_qx_tf.setCurrentText(self.active_timeframe)
        self.cmb_qx_tf.currentTextChanged.connect(self._on_tf_changed)
        c_lay.addWidget(self.cmb_qx_tf)

        c_lay.addWidget(QLabel("Horizon:"))
        self.cmb_qx_horizon = QComboBox()
        self.cmb_qx_horizon.addItems(["1m", "5m", "15m", "30m", "1h", "4h", "1d"])
        self.cmb_qx_horizon.setCurrentText(self.active_horizon)
        self.cmb_qx_horizon.currentTextChanged.connect(self._on_horizon_changed)
        c_lay.addWidget(self.cmb_qx_horizon)

        self.btn_import_file = QPushButton("Import CSV / JSON...")
        self.btn_import_file.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.btn_import_file.setStyleSheet(
            "QPushButton { background-color: #0C4A6E; color: #E0F2FE; border: 1px solid #0284C7; "
            "border-radius: 4px; padding: 5px 12px; }"
            "QPushButton:hover { background-color: #0284C7; color: #FFFFFF; }"
        )
        self.btn_import_file.clicked.connect(self._on_import_clicked)
        c_lay.addWidget(self.btn_import_file)

        self.chk_qx_attest_genuine = QCheckBox("Attest Genuine Export")
        self.chk_qx_attest_genuine.setChecked(False)
        self.chk_qx_attest_genuine.setToolTip(
            "Confirm selected CSV/JSON is an authentic user-exported Quotex dataset (path alone never establishes genuine provenance)."
        )
        self.chk_qx_attest_genuine.setStyleSheet("color: #CBD5E1; font-size: 11px;")
        c_lay.addWidget(self.chk_qx_attest_genuine)

        self.btn_run_analysis = QPushButton("Generate Quotex Prediction")
        self.btn_run_analysis.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.btn_run_analysis.setStyleSheet(
            "QPushButton { background-color: #064E3B; color: #D1FAE5; border: 1px solid #10B981; "
            "border-radius: 4px; padding: 5px 12px; }"
            "QPushButton:hover { background-color: #059669; color: #FFFFFF; }"
        )
        self.btn_run_analysis.clicked.connect(lambda: self.run_analysis(persist=True))
        c_lay.addWidget(self.btn_run_analysis)

        self.btn_refresh_qx = QPushButton("Refresh")
        self.btn_refresh_qx.clicked.connect(self.refresh_workspace)
        c_lay.addWidget(self.btn_refresh_qx)
        root.addWidget(ctrl)

        # 3. Main Workspace Splitter: Left (All 39 Instruments Catalog) | Right (Chart, Analysis, Candles, Audit)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_box = QFrame()
        left_box.setStyleSheet("QFrame { background-color: #0D0D0D; border: 1px solid #2B2B2B; border-radius: 6px; }")
        l_lay = QVBoxLayout(left_box)
        l_lay.setContentsMargins(8, 8, 8, 8)
        l_lay.setSpacing(6)

        self.edit_qx_search = QLineEdit()
        self.edit_qx_search.setPlaceholderText("Filter Quotex symbols (e.g. EURUSD_OTC, MSFT_OTC, BTC)...")
        self.edit_qx_search.textChanged.connect(lambda _: self.refresh_catalog())
        l_lay.addWidget(self.edit_qx_search)

        self.lbl_catalog_summary = QLabel("Catalog: 39 Quotex symbols (0 imported)")
        self.lbl_catalog_summary.setStyleSheet("color: #A0A0A0; font-size: 11px; border: none;")
        l_lay.addWidget(self.lbl_catalog_summary)

        self.table_qx_catalog = QTableWidget(0, 6)
        self.table_qx_catalog.setHorizontalHeaderLabels([
            "Symbol", "Class", "Source Status", "Bars", "Last Close", "Last Timestamp (UTC)"
        ])
        self.table_qx_catalog.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_catalog.horizontalHeader().setStretchLastSection(True)
        self.table_qx_catalog.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_qx_catalog.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_catalog.cellClicked.connect(self._on_catalog_row_clicked)
        l_lay.addWidget(self.table_qx_catalog, stretch=1)
        splitter.addWidget(left_box)

        right_box = QWidget()
        r_lay = QVBoxLayout(right_box)
        r_lay.setContentsMargins(0, 0, 0, 0)
        r_lay.setSpacing(8)

        # Provenance & Data Status Header Card
        self.lbl_qx_provenance = QLabel(
            "QUOTEX DATA UNAVAILABLE — Select an instrument and import CSV/JSON OHLC bars to inspect & analyze."
        )
        self.lbl_qx_provenance.setWordWrap(True)
        self.lbl_qx_provenance.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        self.lbl_qx_provenance.setStyleSheet(
            "background-color: #141414; color: #F59E0B; border: 1px solid #2B2B2B; border-radius: 6px; padding: 8px;"
        )
        r_lay.addWidget(self.lbl_qx_provenance)

        # Candlestick Chart Widget
        self.qx_chart_widget = LiveCandlestickChartWidget(self)
        self.qx_chart_widget.setMinimumHeight(230)
        r_lay.addWidget(self.qx_chart_widget)

        # Lower Subtabs: Analysis & Uncertainty | Imported Candles | Import Audit & Errors
        self.qx_subtabs = QTabWidget()
        self.qx_subtabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #2B2B2B; background-color: #0D0D0D; border-radius: 4px; }"
            "QTabBar::tab { background: #141414; color: #A0A0A0; padding: 6px 14px; border: 1px solid #2B2B2B; "
            "font-weight: bold; font-size: 11px; }"
            "QTabBar::tab:selected { background: #1B1B1B; color: #F5F5F5; border-bottom: 2px solid #3987FF; }"
        )

        # Subtab 1: Quantitative Analysis, Uncertainty, ML Status & Quarantine Gate
        tab_analysis = QWidget()
        a_lay = QVBoxLayout(tab_analysis)
        a_lay.setContentsMargins(10, 8, 10, 8)
        a_lay.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(8)

        def _make_card(title: str, default_txt: str) -> tuple[QFrame, QLabel]:
            f = QFrame()
            f.setStyleSheet("QFrame { background-color: #141414; border: 1px solid #2B2B2B; border-radius: 5px; }")
            fl = QVBoxLayout(f)
            fl.setContentsMargins(8, 6, 8, 6)
            fl.setSpacing(3)
            t = QLabel(title.upper())
            t.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            t.setStyleSheet("color: #707070; border: none;")
            v = QLabel(default_txt)
            v.setWordWrap(True)
            v.setFont(QFont("Consolas", 9))
            v.setStyleSheet("color: #E2E8F0; border: none;")
            fl.addWidget(t)
            fl.addWidget(v)
            return f, v

        f_bias, self.lbl_qx_outlook = _make_card(
            "Analytical Outlook & Uncertainty",
            "Bias: NO-TRADE / UNAVAILABLE | Confidence: 0% | Uncertainty: 100%",
        )
        f_ind, self.lbl_qx_indicators = _make_card(
            "Imported Technical Indicators",
            "RSI-14: — | MACD: — | EMA 20/50: — | ATR-14: —",
        )
        f_struct, self.lbl_qx_structure = _make_card(
            "Market Structure & Regime",
            "Regime: UNAVAILABLE | Support: — | Resistance: —",
        )
        f_ml, self.lbl_qx_ml_status = _make_card(
            "ML Model & Data Provenance",
            "ML Model: UNAVAILABLE (Quotex uses quantitative indicators on imported bars only)",
        )
        grid.addWidget(f_bias, 0, 0)
        grid.addWidget(f_ind, 0, 1)
        grid.addWidget(f_struct, 1, 0)
        grid.addWidget(f_ml, 1, 1)
        a_lay.addLayout(grid)

        self.txt_qx_reasoning = QTextEdit()
        self.txt_qx_reasoning.setReadOnly(True)
        self.txt_qx_reasoning.setMaximumHeight(95)
        self.txt_qx_reasoning.setFont(QFont("Consolas", 9))
        self.txt_qx_reasoning.setStyleSheet(
            "background-color: #090909; color: #CBD5E1; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_reasoning.setText("Import historical Quotex CSV/JSON candles and click 'Run JARVIS Analysis'.")
        a_lay.addWidget(self.txt_qx_reasoning)

        self.lbl_qx_multi_horizon_summary = QLabel(
            "Multi-Horizon Outlook (5m / 15m / 30m / 1h): Run analysis on imported bars to populate independent horizon forecasts."
        )
        self.lbl_qx_multi_horizon_summary.setFont(QFont("Consolas", 8))
        self.lbl_qx_multi_horizon_summary.setStyleSheet("color: #93C5FD; border: none;")
        a_lay.addWidget(self.lbl_qx_multi_horizon_summary)

        self.table_qx_multi_horizon = QTableWidget(0, 6)
        self.table_qx_multi_horizon.setHorizontalHeaderLabels([
            "Horizon", "Signal", "Conf %", "P(BUY) / P(SELL)", "Expiry (UTC)", "Condition / Advisory"
        ])
        self.table_qx_multi_horizon.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_multi_horizon.horizontalHeader().setStretchLastSection(True)
        self.table_qx_multi_horizon.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_multi_horizon.setMaximumHeight(118)
        a_lay.addWidget(self.table_qx_multi_horizon)

        # Execution Quarantine Lock Controls
        lock_row = QHBoxLayout()
        self.btn_qx_exec_disabled = QPushButton("Execution Disabled (Quotex Quarantine Active)")
        self.btn_qx_exec_disabled.setEnabled(False)
        self.btn_qx_exec_disabled.setStyleSheet(
            "background-color: #2A0E0E; color: #FCA5A5; border: 1px solid #7F1D1D; padding: 6px 12px; font-weight: bold;"
        )
        lock_row.addWidget(self.btn_qx_exec_disabled)

        self.btn_qx_verify_block = QPushButton("Verify Risk/Execution Block")
        self.btn_qx_verify_block.setStyleSheet(
            "QPushButton { background-color: #1F2937; color: #F87171; border: 1px solid #DC2626; padding: 6px 12px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_qx_verify_block.clicked.connect(self._on_verify_quarantine_clicked)
        lock_row.addWidget(self.btn_qx_verify_block)
        lock_row.addStretch()
        a_lay.addLayout(lock_row)
        self.qx_subtabs.addTab(tab_analysis, "  Analysis & Quarantine  ")

        # Subtab 2: Imported Candles Table
        tab_candles = QWidget()
        tc_lay = QVBoxLayout(tab_candles)
        tc_lay.setContentsMargins(6, 6, 6, 6)
        self.table_qx_candles = QTableWidget(0, 7)
        self.table_qx_candles.setHorizontalHeaderLabels([
            "Timestamp (UTC)", "Open", "High", "Low", "Close", "Volume", "Source / State"
        ])
        self.table_qx_candles.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_candles.horizontalHeader().setStretchLastSection(True)
        self.table_qx_candles.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tc_lay.addWidget(self.table_qx_candles)
        self.qx_subtabs.addTab(tab_candles, "  Imported Candles  ")

        # Subtab 3: Import History & Validation Audit Viewer
        tab_audit = QWidget()
        ta_lay = QVBoxLayout(tab_audit)
        ta_lay.setContentsMargins(6, 6, 6, 6)
        ta_lay.setSpacing(6)
        self.table_qx_import_history = QTableWidget(0, 10)
        self.table_qx_import_history.setHorizontalHeaderLabels([
            "Timestamp (UTC)", "File", "Symbol", "TF", "Status", "Imported", "Duplicates", "Gaps", "Errors", "SHA-256"
        ])
        self.table_qx_import_history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_import_history.horizontalHeader().setStretchLastSection(True)
        self.table_qx_import_history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_import_history.cellClicked.connect(self._on_history_row_clicked)
        ta_lay.addWidget(self.table_qx_import_history, stretch=1)

        self.txt_qx_audit_details = QTextEdit()
        self.txt_qx_audit_details.setReadOnly(True)
        self.txt_qx_audit_details.setMaximumHeight(95)
        self.txt_qx_audit_details.setFont(QFont("Consolas", 8))
        self.txt_qx_audit_details.setStyleSheet(
            "background-color: #090909; color: #FCD34D; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_audit_details.setText("Click any import audit record above to inspect row validation errors and timestamp gaps.")
        ta_lay.addWidget(self.txt_qx_audit_details)
        self.qx_subtabs.addTab(tab_audit, "  Import History & Gaps/Errors  ")

        # Subtab 3B: Dataset Readiness, Data Quality & Quarantined Anomalies (Stage 09)
        tab_readiness = QWidget()
        tr_lay = QVBoxLayout(tab_readiness)
        tr_lay.setContentsMargins(6, 6, 6, 6)
        tr_lay.setSpacing(6)

        rd_top = QHBoxLayout()
        self.lbl_qx_readiness_summary = QLabel(
            "Dataset Readiness & Authenticity: Refreshing isolated Quotex readiness..."
        )
        self.lbl_qx_readiness_summary.setWordWrap(True)
        self.lbl_qx_readiness_summary.setFont(QFont("Consolas", 8))
        self.lbl_qx_readiness_summary.setStyleSheet(
            "background-color: #141414; color: #E2E8F0; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px;"
        )
        rd_top.addWidget(self.lbl_qx_readiness_summary, stretch=1)

        self.cmb_qx_source_tz = QComboBox()
        self.cmb_qx_source_tz.addItems(["UTC", "Asia/Kolkata", "America/New_York", "Europe/London"])
        self.cmb_qx_source_tz.setToolTip("Source timezone assumption for timezone-naive historical CSV/JSON exports")
        rd_top.addWidget(self.cmb_qx_source_tz)

        self.btn_qx_auto_import = QPushButton("Auto-Detect Export Import...")
        self.btn_qx_auto_import.setStyleSheet(
            "QPushButton { background-color: #1E3A8A; color: #DBEAFE; border: 1px solid #3B82F6; padding: 6px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_qx_auto_import.clicked.connect(self._on_auto_detect_import_clicked)
        rd_top.addWidget(self.btn_qx_auto_import)

        self.btn_qx_scan_inbox = QPushButton("Scan Inbox & Acquire (Async)")
        self.btn_qx_scan_inbox.setStyleSheet(
            "QPushButton { background-color: #064E3B; color: #D1FAE5; border: 1px solid #10B981; padding: 6px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_qx_scan_inbox.clicked.connect(self._on_scan_inbox_clicked)
        rd_top.addWidget(self.btn_qx_scan_inbox)
        tr_lay.addLayout(rd_top)

        self.lbl_qx_inbox_status = QLabel(
            "Monitored Inbox & External Boundary: Pending refresh | Quotex OTC/NON_OTC isolated from external FX/Crypto (Live API UNAVAILABLE)."
        )
        self.lbl_qx_inbox_status.setWordWrap(True)
        self.lbl_qx_inbox_status.setFont(QFont("Consolas", 8))
        self.lbl_qx_inbox_status.setStyleSheet(
            "background-color: #0F172A; color: #93C5FD; border: 1px solid #1E3A8A; border-radius: 4px; padding: 5px;"
        )
        tr_lay.addWidget(self.lbl_qx_inbox_status)

        self.table_qx_readiness = QTableWidget(0, 9)
        self.table_qx_readiness.setHorizontalHeaderLabels([
            "Instrument", "Track", "Verified Bars", "User-Attested", "Resolved / Pend",
            "Quality %", "Readiness State", "Primary Bottleneck", "Paradigm Eligibility"
        ])
        self.table_qx_readiness.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_readiness.horizontalHeader().setStretchLastSection(True)
        self.table_qx_readiness.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_readiness.setMaximumHeight(135)
        tr_lay.addWidget(self.table_qx_readiness)

        self.lbl_qx_quarantine_summary = QLabel(
            "Quarantined Candles / Corrupted Sequences (preserved non-destructively): 0"
        )
        self.lbl_qx_quarantine_summary.setFont(QFont("Consolas", 8))
        self.lbl_qx_quarantine_summary.setStyleSheet("color: #FCD34D; border: none;")
        tr_lay.addWidget(self.lbl_qx_quarantine_summary)

        self.table_qx_quarantine = QTableWidget(0, 6)
        self.table_qx_quarantine.setHorizontalHeaderLabels([
            "Timestamp (UTC)", "Symbol", "TF", "Reason", "OHLC / Detail", "Action"
        ])
        self.table_qx_quarantine.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_quarantine.horizontalHeader().setStretchLastSection(True)
        self.table_qx_quarantine.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_quarantine.setMaximumHeight(115)
        tr_lay.addWidget(self.table_qx_quarantine)
        self.qx_subtabs.addTab(tab_readiness, "  Data Readiness & Quarantine  ")

        # Subtab 3C: Stage 10 Deep Market Understanding, Discovery & Decision Rationale
        tab_disc = QWidget()
        td_lay = QVBoxLayout(tab_disc)
        td_lay.setContentsMargins(6, 6, 6, 6)
        td_lay.setSpacing(6)

        disc_top = QHBoxLayout()
        self.lbl_qx_deep_structure = QLabel(
            "Deep Market Structure & Regime Transition: Import candles and run analysis to populate causal Phase, MTF & Transition telemetry."
        )
        self.lbl_qx_deep_structure.setWordWrap(True)
        self.lbl_qx_deep_structure.setFont(QFont("Consolas", 8))
        self.lbl_qx_deep_structure.setStyleSheet(
            "background-color: #141414; color: #E2E8F0; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px;"
        )
        disc_top.addWidget(self.lbl_qx_deep_structure, stretch=1)

        self.btn_run_qx_discovery = QPushButton("Run Causal Discovery (Async)")
        self.btn_run_qx_discovery.setStyleSheet(
            "QPushButton { background-color: #0F766E; color: #CCFBF1; border: 1px solid #14B8A6; padding: 6px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_run_qx_discovery.clicked.connect(self._on_run_discovery_clicked)
        disc_top.addWidget(self.btn_run_qx_discovery)
        td_lay.addLayout(disc_top)

        self.txt_qx_deep_rationale = QTextEdit()
        self.txt_qx_deep_rationale.setReadOnly(True)
        self.txt_qx_deep_rationale.setMaximumHeight(110)
        self.txt_qx_deep_rationale.setFont(QFont("Consolas", 8))
        self.txt_qx_deep_rationale.setStyleSheet(
            "background-color: #090909; color: #BAE6FD; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_deep_rationale.setText(
            "Prediction Rationale, Expert Disagreement, Unexplained Errors & Autonomous Opportunities will appear here."
        )
        td_lay.addWidget(self.txt_qx_deep_rationale)

        self.table_qx_discovered_candidates = QTableWidget(0, 6)
        self.table_qx_discovered_candidates.setHorizontalHeaderLabels([
            "Candidate ID / Motif", "Track", "Category", "Causal Check / Detail", "OOS Lift / Edge", "Status"
        ])
        self.table_qx_discovered_candidates.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_discovered_candidates.horizontalHeader().setStretchLastSection(True)
        self.table_qx_discovered_candidates.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_discovered_candidates.setMaximumHeight(125)
        td_lay.addWidget(self.table_qx_discovered_candidates)
        self.qx_subtabs.addTab(tab_disc, "  Market Discovery & Rationale  ")

        # Subtab 4: Persisted JARVIS Historical Analysis & Prediction History
        tab_pred_hist = QWidget()
        tp_lay = QVBoxLayout(tab_pred_hist)
        tp_lay.setContentsMargins(6, 6, 6, 6)
        tp_lay.setSpacing(6)
        self.lbl_qx_pred_note = QLabel(
            "Read-Only Imported Historical Analysis & Prediction History (persisted inside isolated Quotex store; execution permanently quarantined)."
        )
        self.lbl_qx_pred_note.setStyleSheet("color: #94A3B8; font-size: 11px; border: none;")
        tp_lay.addWidget(self.lbl_qx_pred_note)

        self.table_qx_prediction_history = QTableWidget(0, 9)
        self.table_qx_prediction_history.setHorizontalHeaderLabels([
            "Timestamp (UTC)", "Symbol", "TF", "Horizon", "Research Bias", "Execution Action", "Conf / Uncert", "Lifecycle", "Provenance"
        ])
        self.table_qx_prediction_history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_prediction_history.horizontalHeader().setStretchLastSection(True)
        self.table_qx_prediction_history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tp_lay.addWidget(self.table_qx_prediction_history)
        self.qx_subtabs.addTab(tab_pred_hist, "  Prediction History  ")

        # Subtab 5: Quotex Accuracy Intelligence Dashboard (Section 8 & 9E)
        tab_acc = QWidget()
        acc_lay = QVBoxLayout(tab_acc)
        acc_lay.setContentsMargins(8, 8, 8, 8)
        acc_lay.setSpacing(6)

        acc_top = QHBoxLayout()
        self.lbl_qx_acc_summary = QLabel(
            "Quotex Accuracy: No resolved predictions yet. Run analysis & resolve outcomes against subsequent Quotex candles."
        )
        self.lbl_qx_acc_summary.setWordWrap(True)
        self.lbl_qx_acc_summary.setFont(QFont("Consolas", 9))
        self.lbl_qx_acc_summary.setStyleSheet(
            "background-color: #141414; color: #E2E8F0; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px;"
        )
        acc_top.addWidget(self.lbl_qx_acc_summary, stretch=1)

        self.cmb_qx_acc_group = QComboBox()
        self.cmb_qx_acc_group.addItems([
            "By Instrument",
            "By OTC Classification",
            "By Timeframe",
            "By Market Regime",
            "By Horizon",
            "Calibration Bins",
        ])
        self.cmb_qx_acc_group.currentTextChanged.connect(lambda _: self.refresh_accuracy_dashboard())
        acc_top.addWidget(self.cmb_qx_acc_group)

        self.btn_resolve_qx_outcomes = QPushButton("Resolve Pending Outcomes")
        self.btn_resolve_qx_outcomes.setStyleSheet(
            "QPushButton { background-color: #0C4A6E; color: #E0F2FE; border: 1px solid #0284C7; padding: 6px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_resolve_qx_outcomes.clicked.connect(self._on_resolve_outcomes_clicked)
        acc_top.addWidget(self.btn_resolve_qx_outcomes)
        acc_lay.addLayout(acc_top)

        acc_split = QSplitter(Qt.Orientation.Vertical)
        self.table_qx_accuracy_breakdown = QTableWidget(0, 7)
        self.table_qx_accuracy_breakdown.setHorizontalHeaderLabels([
            "Bucket", "Resolved Dir", "Dir Acc %", "BUY (Acc%)", "SELL (Acc%)", "HOLD Count", "Notes / Info"
        ])
        self.table_qx_accuracy_breakdown.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_accuracy_breakdown.horizontalHeader().setStretchLastSection(True)
        self.table_qx_accuracy_breakdown.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        acc_split.addWidget(self.table_qx_accuracy_breakdown)

        self.table_qx_outcomes_ledger = QTableWidget(0, 8)
        self.table_qx_outcomes_ledger.setHorizontalHeaderLabels([
            "Resolved (UTC)", "Instrument", "TF / Hz", "Signal", "Entry Px", "Exit Px", "Result", "Resolution Source"
        ])
        self.table_qx_outcomes_ledger.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_outcomes_ledger.horizontalHeader().setStretchLastSection(True)
        self.table_qx_outcomes_ledger.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        acc_split.addWidget(self.table_qx_outcomes_ledger)
        acc_lay.addWidget(acc_split, stretch=1)
        self.qx_subtabs.addTab(tab_acc, "  Accuracy Intelligence  ")

        # Subtab 6: Quotex Autonomous Learning & Evolution (Section 7 & 9F)
        tab_evo = QWidget()
        evo_lay = QVBoxLayout(tab_evo)
        evo_lay.setContentsMargins(8, 8, 8, 8)
        evo_lay.setSpacing(6)

        evo_bar = QHBoxLayout()
        self.lbl_qx_evo_summary = QLabel(
            "Quotex Evolution: Status IDLE | Auto-Promotion: DISABLED | Separated OTC vs Non-OTC tracks."
        )
        self.lbl_qx_evo_summary.setWordWrap(True)
        self.lbl_qx_evo_summary.setFont(QFont("Consolas", 9))
        self.lbl_qx_evo_summary.setStyleSheet(
            "background-color: #141414; color: #CBD5E1; border: 1px solid #2B2B2B; border-radius: 4px; padding: 6px;"
        )
        evo_bar.addWidget(self.lbl_qx_evo_summary, stretch=1)

        self.btn_run_qx_evolution = QPushButton("Run Isolated Quotex Evolution Cycle")
        self.btn_run_qx_evolution.setStyleSheet(
            "QPushButton { background-color: #3B0764; color: #F3E8FF; border: 1px solid #9333EA; padding: 6px 12px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_run_qx_evolution.clicked.connect(self._on_run_evolution_clicked)
        evo_bar.addWidget(self.btn_run_qx_evolution)

        self.btn_run_qx_auto_step = QPushButton("Run Controlled Auto-Step")
        self.btn_run_qx_auto_step.setStyleSheet(
            "QPushButton { background-color: #064E3B; color: #D1FAE5; border: 1px solid #10B981; padding: 6px 12px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_run_qx_auto_step.clicked.connect(self._on_run_autonomous_step_clicked)
        evo_bar.addWidget(self.btn_run_qx_auto_step)

        self.btn_run_qx_unified = QPushButton("Run Unified Learning (Async)")
        self.btn_run_qx_unified.setStyleSheet(
            "QPushButton { background-color: #1E3A8A; color: #DBEAFE; border: 1px solid #3B82F6; padding: 6px 12px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_run_qx_unified.clicked.connect(self._on_run_unified_clicked)
        evo_bar.addWidget(self.btn_run_qx_unified)

        self.btn_run_qx_lifecycle = QPushButton("Run Continuous Lifecycle (Async)")
        self.btn_run_qx_lifecycle.setStyleSheet(
            "QPushButton { background-color: #0F766E; color: #CCFBF1; border: 1px solid #14B8A6; padding: 6px 12px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_run_qx_lifecycle.clicked.connect(self._on_run_lifecycle_clicked)
        evo_bar.addWidget(self.btn_run_qx_lifecycle)

        self.chk_qx_auto_lifecycle = QCheckBox("Auto-Lifecycle (120s)")
        self.chk_qx_auto_lifecycle.setChecked(False)
        self.chk_qx_auto_lifecycle.setStyleSheet("color: #CBD5E1;")
        self.chk_qx_auto_lifecycle.toggled.connect(self._on_auto_lifecycle_toggled)
        evo_bar.addWidget(self.chk_qx_auto_lifecycle)

        self.btn_cancel_qx_job = QPushButton("Cancel Job")
        self.btn_cancel_qx_job.setEnabled(False)
        self.btn_cancel_qx_job.setStyleSheet(
            "QPushButton { background-color: #450A0A; color: #FECACA; border: 1px solid #DC2626; padding: 6px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_cancel_qx_job.clicked.connect(self._on_cancel_async_clicked)
        evo_bar.addWidget(self.btn_cancel_qx_job)
        evo_lay.addLayout(evo_bar)

        async_bar = QHBoxLayout()
        self.lbl_qx_worker_status = QLabel("Async Worker: IDLE | Hardware / Compute Resource Telemetry pending refresh.")
        self.lbl_qx_worker_status.setFont(QFont("Consolas", 8))
        self.lbl_qx_worker_status.setStyleSheet("color: #93C5FD; border: none;")
        async_bar.addWidget(self.lbl_qx_worker_status, stretch=1)

        self.pbar_qx_worker = QProgressBar()
        self.pbar_qx_worker.setRange(0, 100)
        self.pbar_qx_worker.setValue(0)
        self.pbar_qx_worker.setMaximumWidth(180)
        self.pbar_qx_worker.setMaximumHeight(16)
        async_bar.addWidget(self.pbar_qx_worker)

        self.cmb_qx_rollback_target = QComboBox()
        self.cmb_qx_rollback_target.setMinimumWidth(165)
        self.cmb_qx_rollback_target.addItem("v0000_baseline")
        async_bar.addWidget(self.cmb_qx_rollback_target)

        self.btn_qx_rollback = QPushButton("Rollback Policy")
        self.btn_qx_rollback.setStyleSheet(
            "QPushButton { background-color: #78350F; color: #FEF3C7; border: 1px solid #D97706; padding: 3px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_qx_rollback.clicked.connect(self._on_rollback_candidate_clicked)
        async_bar.addWidget(self.btn_qx_rollback)
        evo_lay.addLayout(async_bar)

        self.lbl_qx_paradigms_panel = QLabel(
            "Unified Paradigms — Supervised: IDLE | Unsupervised Discovery: UNAVAILABLE | RL Research: UNAVAILABLE | Resources: —"
        )
        self.lbl_qx_paradigms_panel.setWordWrap(True)
        self.lbl_qx_paradigms_panel.setFont(QFont("Consolas", 8))
        self.lbl_qx_paradigms_panel.setStyleSheet(
            "background-color: #0E131F; color: #E0F2FE; border: 1px solid #1E3A5F; border-radius: 4px; padding: 5px;"
        )
        evo_lay.addWidget(self.lbl_qx_paradigms_panel)

        self.table_qx_evo_units = QTableWidget(0, 8)
        self.table_qx_evo_units.setHorizontalHeaderLabels([
            "Unit / Track", "OTC Class", "TF / Horizon", "Holdout Acc %", "BUY / SELL %", "Coverage %", "Status", "Promotion Lock"
        ])
        self.table_qx_evo_units.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_evo_units.horizontalHeader().setStretchLastSection(True)
        self.table_qx_evo_units.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        self.table_qx_adaptive_trust = QTableWidget(0, 7)
        self.table_qx_adaptive_trust.setHorizontalHeaderLabels([
            "Track | Component", "Maturity", "Genuine N", "Acc % (Post%)", "Brier / Drop", "Multiplier", "Rationale"
        ])
        self.table_qx_adaptive_trust.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_adaptive_trust.horizontalHeader().setStretchLastSection(True)
        self.table_qx_adaptive_trust.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        evo_tables = QSplitter(Qt.Orientation.Vertical)
        evo_tables.addWidget(self.table_qx_evo_units)
        evo_tables.addWidget(self.table_qx_adaptive_trust)
        evo_lay.addWidget(evo_tables, stretch=1)

        self.txt_qx_evo_diagnosis = QTextEdit()
        self.txt_qx_evo_diagnosis.setReadOnly(True)
        self.txt_qx_evo_diagnosis.setMaximumHeight(135)
        self.txt_qx_evo_diagnosis.setFont(QFont("Consolas", 8))
        self.txt_qx_evo_diagnosis.setStyleSheet(
            "background-color: #090909; color: #A7F3D0; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_evo_diagnosis.setText("Evolution diagnostics will appear here when Quotex evolution telemetry is loaded.")
        evo_lay.addWidget(self.txt_qx_evo_diagnosis)
        self.qx_subtabs.addTab(tab_evo, "  Autonomous Learning  ")

        # Subtab 9: Stage 12 External Market Intelligence & Cross-Market Context
        tab_ext = QWidget()
        ext_lay = QVBoxLayout(tab_ext)
        ext_bar = QHBoxLayout()
        btn_ext_cache = QPushButton("Refresh Cache Context")
        btn_ext_cache.clicked.connect(self.refresh_external_intelligence_view)
        btn_ext_live = QPushButton("Refresh Live External Providers (Async)")
        btn_ext_live.clicked.connect(self._on_refresh_external_clicked)
        self.btn_ext_public_research = QPushButton("Acquire Public Feeds & Run External Research (Async)")
        self.btn_ext_public_research.setStyleSheet(
            "QPushButton { background-color: #064E3B; color: #D1FAE5; border: 1px solid #10B981; padding: 5px 10px; border-radius: 4px; font-weight: bold; }"
        )
        self.btn_ext_public_research.clicked.connect(self._on_run_external_research_clicked)
        ext_bar.addWidget(btn_ext_cache)
        ext_bar.addWidget(btn_ext_live)
        ext_bar.addWidget(self.btn_ext_public_research)
        ext_bar.addStretch()
        ext_lay.addLayout(ext_bar)

        # Stage 30: Single-flight background collector lifecycle & outcome-intelligence controls
        coll_bar = QHBoxLayout()
        self.btn_qx_coll_tick = QPushButton("Collect Microstructure Tick")
        self.btn_qx_coll_tick.clicked.connect(self._on_collect_micro_tick_clicked)
        self.btn_qx_coll_start = QPushButton("Start Collector")
        self.btn_qx_coll_start.clicked.connect(self._on_start_micro_collector_clicked)
        self.btn_qx_coll_pause = QPushButton("Pause")
        self.btn_qx_coll_pause.clicked.connect(self._on_pause_micro_collector_clicked)
        self.btn_qx_coll_resume = QPushButton("Resume")
        self.btn_qx_coll_resume.clicked.connect(self._on_resume_micro_collector_clicked)
        self.btn_qx_coll_stop = QPushButton("Stop")
        self.btn_qx_coll_stop.clicked.connect(self._on_stop_micro_collector_clicked)
        self.btn_qx_eval_outcomes = QPushButton("Evaluate Decision Outcomes")
        self.btn_qx_eval_outcomes.clicked.connect(self._on_evaluate_outcomes_clicked)
        for _btn in (
            self.btn_qx_coll_tick,
            self.btn_qx_coll_start,
            self.btn_qx_coll_pause,
            self.btn_qx_coll_resume,
            self.btn_qx_coll_stop,
            self.btn_qx_eval_outcomes,
        ):
            coll_bar.addWidget(_btn)
        coll_bar.addStretch()
        ext_lay.addLayout(coll_bar)

        self.lbl_qx_ext_identity = QLabel(
            "External Identity Mapping: Context-Only (NEVER substitutes Quotex prices; OTC proxy direction blocked)"
        )
        self.lbl_qx_ext_identity.setWordWrap(True)
        self.lbl_qx_ext_identity.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self.lbl_qx_ext_identity.setStyleSheet(
            "background-color: #0F172A; color: #38BDF8; border: 1px solid #0369A1; border-radius: 5px; padding: 6px;"
        )
        ext_lay.addWidget(self.lbl_qx_ext_identity)

        self.lbl_qx_ext_summary = QLabel(
            "Cross-Market & Macro/News/Event Context: awaiting refresh."
        )
        self.lbl_qx_ext_summary.setWordWrap(True)
        self.lbl_qx_ext_summary.setFont(QFont("Consolas", 8))
        self.lbl_qx_ext_summary.setStyleSheet(
            "background-color: #090D16; color: #E2E8F0; border: 1px solid #334155; border-radius: 4px; padding: 6px;"
        )
        ext_lay.addWidget(self.lbl_qx_ext_summary)

        self.table_qx_ext_providers = QTableWidget(0, 6)
        self.table_qx_ext_providers.setHorizontalHeaderLabels([
            "External Provider / Feed", "Category", "Auth Tier", "State", "Updated / Latency", "Capabilities & Notes"
        ])
        self.table_qx_ext_providers.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_ext_providers.horizontalHeader().setStretchLastSection(True)
        self.table_qx_ext_providers.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        ext_lay.addWidget(self.table_qx_ext_providers, stretch=1)

        self.lbl_qx_ext_micro = QLabel(
            "Microstructure Availability: awaiting telemetry (SNAPSHOT != HISTORY; Quotex L2=UNAVAILABLE)."
        )
        self.lbl_qx_ext_micro.setWordWrap(True)
        self.lbl_qx_ext_micro.setFont(QFont("Consolas", 8))
        self.lbl_qx_ext_micro.setStyleSheet(
            "background-color: #111827; color: #FDE68A; border: 1px solid #92400E; border-radius: 4px; padding: 4px;"
        )
        ext_lay.addWidget(self.lbl_qx_ext_micro)

        self.lbl_qx_ext_research_summary = QLabel(
            "EXTERNAL RESEARCH ONLY (EXTERNAL_FOREX / EXTERNAL_CRYPTO — Isolated from Genuine Quotex Accuracy): Awaiting external acquisition/research."
        )
        self.lbl_qx_ext_research_summary.setWordWrap(True)
        self.lbl_qx_ext_research_summary.setFont(QFont("Consolas", 8))
        self.lbl_qx_ext_research_summary.setStyleSheet(
            "background-color: #0A141E; color: #A7F3D0; border: 1px solid #047857; border-radius: 4px; padding: 5px;"
        )
        ext_lay.addWidget(self.lbl_qx_ext_research_summary)

        self.table_qx_ext_units = QTableWidget(0, 12)
        self.table_qx_ext_units.setHorizontalHeaderLabels([
            "Unit ID", "Track [EXTERNAL]", "TF / Horizon", "N (n_eff)", "Holdout Acc (Dep 95% CI)",
            "Net Exp 1x / 2x", "Econ: CostEaten% / ExpNet", "BUY / SELL %", "Cov / Abst %",
            "BinBrier / ECE", "Top / Worst Regime", "Candidate & Unsup/RL",
        ])
        self.table_qx_ext_units.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_ext_units.horizontalHeader().setStretchLastSection(True)
        self.table_qx_ext_units.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_qx_ext_units.setMaximumHeight(135)
        ext_lay.addWidget(self.table_qx_ext_units)

        self.txt_qx_ext_notes = QTextEdit()
        self.txt_qx_ext_notes.setReadOnly(True)
        self.txt_qx_ext_notes.setMaximumHeight(115)
        self.txt_qx_ext_notes.setFont(QFont("Consolas", 8))
        self.txt_qx_ext_notes.setStyleSheet(
            "background-color: #090909; color: #CBD5E1; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_ext_notes.setText("External supporting & caution notes will appear here.")
        ext_lay.addWidget(self.txt_qx_ext_notes)
        self.qx_subtabs.addTab(tab_ext, "  External Market Intelligence  ")

        # Subtab 10: Stage 13 Predictive Intelligence Fusion & Decision Optimization
        tab_fusion = QWidget()
        fus_lay = QVBoxLayout(tab_fusion)
        fus_bar = QHBoxLayout()
        btn_fus_refresh = QPushButton("Refresh Fusion View")
        btn_fus_refresh.clicked.connect(lambda: self.refresh_fusion_view())
        btn_fus_async = QPushButton("Run Fusion Analysis (Async)")
        btn_fus_async.clicked.connect(self._on_run_fusion_clicked)
        fus_bar.addWidget(btn_fus_refresh)
        fus_bar.addWidget(btn_fus_async)
        fus_bar.addStretch()
        fus_lay.addLayout(fus_bar)

        self.lbl_qx_fusion_banner = QLabel(
            "Predictive Fusion Decision: NO-TRADE / AWAITING ANALYSIS | Decision Category: INSUFFICIENT_EVIDENCE | Calibration: CONSERVATIVE"
        )
        self.lbl_qx_fusion_banner.setWordWrap(True)
        self.lbl_qx_fusion_banner.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self.lbl_qx_fusion_banner.setStyleSheet(
            "background-color: #0F172A; color: #38BDF8; border: 1px solid #0284C7; border-radius: 5px; padding: 6px;"
        )
        fus_lay.addWidget(self.lbl_qx_fusion_banner)

        self.lbl_qx_fusion_summary = QLabel(
            "Equal-Weight Baseline: — | Calibration CI & Drift: — | Multi-Horizon Role: — | Coverage/Abstention: —"
        )
        self.lbl_qx_fusion_summary.setWordWrap(True)
        self.lbl_qx_fusion_summary.setFont(QFont("Consolas", 8))
        self.lbl_qx_fusion_summary.setStyleSheet(
            "background-color: #090D16; color: #E2E8F0; border: 1px solid #334155; border-radius: 4px; padding: 6px;"
        )
        fus_lay.addWidget(self.lbl_qx_fusion_summary)

        self.table_qx_fusion_experts = QTableWidget(0, 7)
        self.table_qx_fusion_experts.setHorizontalHeaderLabels([
            "Expert", "Direction", "P(UP)", "Confidence", "Eff Weight (Share %)", "Status / n_eff", "Contextual Rationale"
        ])
        self.table_qx_fusion_experts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_fusion_experts.horizontalHeader().setStretchLastSection(True)
        self.table_qx_fusion_experts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        self.table_qx_fusion_conflicts = QTableWidget(0, 3)
        self.table_qx_fusion_conflicts.setHorizontalHeaderLabels([
            "Contradiction Channel", "Severity", "Observed Conflict / Agreement Note"
        ])
        self.table_qx_fusion_conflicts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_fusion_conflicts.horizontalHeader().setStretchLastSection(True)
        self.table_qx_fusion_conflicts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        fus_split = QSplitter(Qt.Orientation.Vertical)
        fus_split.addWidget(self.table_qx_fusion_experts)
        fus_split.addWidget(self.table_qx_fusion_conflicts)
        fus_lay.addWidget(fus_split, stretch=1)

        self.txt_qx_fusion_explanation = QTextEdit()
        self.txt_qx_fusion_explanation.setReadOnly(True)
        self.txt_qx_fusion_explanation.setMaximumHeight(115)
        self.txt_qx_fusion_explanation.setFont(QFont("Consolas", 8))
        self.txt_qx_fusion_explanation.setStyleSheet(
            "background-color: #090909; color: #A7F3D0; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_fusion_explanation.setText("Evidence-grounded fusion explanation & abstention trace will appear here.")
        fus_lay.addWidget(self.txt_qx_fusion_explanation)
        self.qx_subtabs.addTab(tab_fusion, "  Predictive Fusion  ")

        r_lay.addWidget(self.qx_subtabs, stretch=1)
        splitter.addWidget(right_box)
        splitter.setSizes([430, 770])
        root.addWidget(splitter, stretch=1)

    def select_instrument(self, canonical_or_sym: str) -> None:
        """Select a Quotex symbol cleanly from external tabs or overview chips."""
        try:
            canon = QuotexSymbolRegistry.resolve_symbol(canonical_or_sym).canonical_symbol
        except Exception:
            canon = canonical_or_sym
        idx = self.cmb_qx_symbol.findData(canon)
        if idx >= 0:
            self.cmb_qx_symbol.setCurrentIndex(idx)
        else:
            self.active_symbol = canon
            self.refresh_selected_symbol()

    select_symbol = select_instrument

    def _on_symbol_combo_changed(self, _idx: int) -> None:
        canon = self.cmb_qx_symbol.currentData()
        if canon:
            self.active_symbol = str(canon)
            self.refresh_selected_symbol()

    def _on_tf_changed(self, tf: str) -> None:
        self.active_timeframe = tf
        self.refresh_selected_symbol()

    def _on_horizon_changed(self, hz: str) -> None:
        self.active_horizon = hz
        if self._last_analysis.get("has_imported_data"):
            self.run_analysis(persist=False)

    def _on_catalog_row_clicked(self, row: int, _col: int) -> None:
        item = self.table_qx_catalog.item(row, 0)
        if not item:
            return
        canon = item.data(Qt.ItemDataRole.UserRole)
        if canon:
            self.select_instrument(str(canon))

    def _on_import_clicked(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            f"Import Quotex Historical CSV / JSON / ZIP for {self.active_symbol} ({self.active_timeframe})",
            "",
            "Market Data Files (*.csv *.json *.zip);;All Files (*)",
        )
        if not path_str:
            return
        attest = self.chk_qx_attest_genuine.isChecked()
        if str(path_str).lower().endswith(".zip") and hasattr(self.controller, "ingest_quotex_acquisition"):
            tz = self.cmb_qx_source_tz.currentText() if hasattr(self, "cmb_qx_source_tz") else None
            sub = self._task_coordinator.submit(
                "quotex_import_acquisition",
                self.controller.ingest_quotex_acquisition,
                file_path=path_str,
                symbol=self.active_symbol,
                timeframe=self.active_timeframe,
                attest_genuine_export=attest,
                source_timezone=tz,
            )
            if not sub.get("submitted"):
                QMessageBox.information(self, "Quotex Import Worker", str(sub.get("reason", "Import already running.")))
            return
        if hasattr(self.controller, "ingest_quotex_acquisition") and hasattr(self, "_task_coordinator"):
            tz = self.cmb_qx_source_tz.currentText() if hasattr(self, "cmb_qx_source_tz") else None
            sub = self._task_coordinator.submit(
                "quotex_import_acquisition",
                self.controller.ingest_quotex_acquisition,
                file_path=path_str,
                symbol=self.active_symbol,
                timeframe=self.active_timeframe,
                attest_genuine_export=attest,
                source_timezone=tz,
            )
            if not sub.get("submitted"):
                QMessageBox.information(self, "Quotex Import Worker", str(sub.get("reason", "Import already running.")))
            return
        try:
            rec = self.import_file(
                path_str,
                self.active_symbol,
                self.active_timeframe,
                attest_genuine_export=attest,
            )
            QMessageBox.information(
                self,
                "Quotex Import Complete",
                f"Symbol: {rec.get('canonical_symbol')} ({rec.get('timeframe')})\n"
                f"Status: {rec.get('status')} | Provenance: {rec.get('provenance_tier', 'UNKNOWN')}\n"
                f"Imported Bars: {rec.get('imported_count')} (Total Stored: {rec.get('total_stored')})\n"
                f"Duplicates: {rec.get('duplicate_count')} | Gaps: {rec.get('gap_count')} | Row Errors: {rec.get('error_count')}\n"
                f"Pending Outcomes Auto-Resolved: {rec.get('auto_resolved_outcomes', 0)} (Pending: {rec.get('still_pending_outcomes', 0)})\n"
                f"File SHA-256: {rec.get('file_sha256')}",
            )
        except Exception as exc:
            self.refresh_import_history()
            QMessageBox.warning(self, "Quotex Import Rejected", str(exc))

    def import_file(
        self,
        file_path: str | Path,
        symbol: str | None = None,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str = "",
        auto_detect: bool = False,
    ) -> dict[str, Any]:
        """Import CSV/JSON into the compliant Quotex store and refresh workspace state."""
        sym = symbol if auto_detect else (symbol or self.active_symbol)
        tf = timeframe if auto_detect else (timeframe or self.active_timeframe)
        tz = source_timezone or (
            self.cmb_qx_source_tz.currentText()
            if hasattr(self, "cmb_qx_source_tz")
            else None
        )
        if str(file_path).lower().endswith(".zip") and hasattr(self.controller, "ingest_quotex_acquisition"):
            rec = self.controller.ingest_quotex_acquisition(
                file_path=str(file_path),
                symbol=None if auto_detect else sym,
                timeframe=tf,
                attest_genuine_export=attest_genuine_export,
                source_timezone=tz,
                source_evidence=source_evidence,
            )
        elif hasattr(self.controller, "import_quotex_export"):
            rec = self.controller.import_quotex_export(
                file_path=str(file_path),
                symbol=sym,
                timeframe=tf,
                skip_invalid_rows=skip_invalid_rows,
                attest_genuine_export=attest_genuine_export,
                source_timezone=tz,
                source_evidence=source_evidence,
            )
        else:
            rec = self.controller.import_quotex_file(
                file_path=str(file_path),
                symbol=sym or self.active_symbol,
                timeframe=tf or self.active_timeframe,
                skip_invalid_rows=skip_invalid_rows,
                attest_genuine_export=attest_genuine_export,
            )
        self.active_symbol = str(rec.get("canonical_symbol") or sym or self.active_symbol)
        self.active_timeframe = str(rec.get("timeframe") or tf or self.active_timeframe)
        idx = self.cmb_qx_symbol.findData(self.active_symbol)
        if idx >= 0:
            self.cmb_qx_symbol.blockSignals(True)
            self.cmb_qx_symbol.setCurrentIndex(idx)
            self.cmb_qx_symbol.blockSignals(False)
        self.cmb_qx_tf.blockSignals(True)
        self.cmb_qx_tf.setCurrentText(self.active_timeframe)
        self.cmb_qx_tf.blockSignals(False)
        self.refresh_workspace()
        return rec

    def _on_auto_detect_import_clicked(self) -> None:
        from PySide6.QtWidgets import QFileDialog, QInputDialog
        from market_data.providers.quotex.exceptions import QuotexClarificationRequiredError

        f_path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Quotex Historical CSV/JSON (Auto-Detect)",
            "",
            "Market Data (*.csv *.json);;All Files (*)",
        )
        if not f_path:
            return
        attest = (
            QMessageBox.question(
                self,
                "Source Provenance Attestation",
                "Are you attesting this file is a genuine unmodified export from Quotex?\n"
                "(Note: User attestation marks data as USER_ATTESTED only — NEVER independently verified VERIFIED_SOURCE.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            == QMessageBox.StandardButton.Yes
        )
        try:
            self.import_file(f_path, attest_genuine_export=attest, auto_detect=True)
        except QuotexClarificationRequiredError as clar_exc:
            cinfo = getattr(clar_exc, "clarification", {}) or {}
            sym_in, ok_s = QInputDialog.getText(
                self,
                "Instrument Clarification Required",
                f"{cinfo.get('clarification_message', str(clar_exc))}\nEnter Quotex symbol (e.g. EURUSD or EURUSD_OTC):",
                text=str(cinfo.get("inferred_symbol") or self.active_symbol),
            )
            if not ok_s or not sym_in.strip():
                return
            tf_in, ok_t = QInputDialog.getText(
                self,
                "Timeframe Clarification",
                "Confirm candle timeframe (1m, 5m, 15m, 30m, 1h):",
                text=str(cinfo.get("inferred_timeframe") or self.active_timeframe),
            )
            if not ok_t or not tf_in.strip():
                return
            self.import_file(
                f_path,
                symbol=sym_in.strip(),
                timeframe=tf_in.strip(),
                attest_genuine_export=attest,
                auto_detect=False,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Quotex Import Error", str(exc))

    def refresh_workspace(self) -> None:
        self.refresh_catalog()
        self.refresh_selected_symbol()
        self.refresh_import_history()
        self.refresh_readiness_and_quality()
        self.refresh_prediction_history()
        self.refresh_accuracy_dashboard()
        self.refresh_evolution_dashboard()
        self.refresh_discovery_view()
        self.refresh_external_intelligence_view()
        self.refresh_fusion_view()

    def refresh_readiness_and_quality(self) -> None:
        """Render Stage 09 Authenticity breakdown, Dataset Readiness & Quarantine anomalies."""
        if not hasattr(self, "table_qx_readiness"):
            return
        payload: dict[str, Any] = {}
        if hasattr(self.controller, "get_quotex_readiness_and_quality"):
            try:
                res = self.controller.get_quotex_readiness_and_quality()
                payload = res if isinstance(res, dict) else {}
            except Exception:
                payload = {}

        rd = payload.get("readiness") if isinstance(payload.get("readiness"), dict) else {}
        acq = payload.get("acquisition") if isinstance(payload.get("acquisition"), dict) else {}
        ext_b = payload.get("external_boundary") if isinstance(payload.get("external_boundary"), dict) else {}
        q_recs = payload.get("quarantined_records") if isinstance(payload.get("quarantined_records"), list) else []
        tracks = rd.get("tracks") if isinstance(rd.get("tracks"), dict) else {}
        otc_t = tracks.get("OTC") or {}
        non_t = tracks.get("NON_OTC") or {}
        mem_s = rd.get("market_memory_stats") if isinstance(rd.get("market_memory_stats"), dict) else {}
        lc_sum = rd.get("lifecycle_summary") if isinstance(rd.get("lifecycle_summary"), dict) else {}

        pil_by_trk = rd.get("pillar_readiness_by_track") if isinstance(rd.get("pillar_readiness_by_track"), dict) else {}
        otc_pil = pil_by_trk.get("OTC") or otc_t.get("pillar_readiness") or {}
        non_pil = pil_by_trk.get("NON_OTC") or non_t.get("pillar_readiness") or {}
        tot_inst = int(rd.get("imported_instrument_count", otc_t.get("instrument_count", 0) + non_t.get("instrument_count", 0)) or 0)
        tot_eff_res = self._num(rd.get("genuine_effective_independent_total"), 0.0)
        otc_rl = otc_pil.get("rl") or {}
        non_rl = non_pil.get("rl") or {}
        otc_gen_bars = int(
            otc_t.get("genuine_bars", int(otc_t.get("verified_source_bars", 0) or 0) + int(otc_t.get("user_attested_bars", 0) or 0))
            or 0
        )
        non_gen_bars = int(
            non_t.get("genuine_bars", int(non_t.get("verified_source_bars", 0) or 0) + int(non_t.get("user_attested_bars", 0) or 0))
            or 0
        )
        wait_banner = (
            "STATUS: WAITING FOR GENUINE QUOTEX DATA — Export Quotex CSV/JSON/ZIP via Inbox or Import dialog "
            "(min genuine bars: Memory>=45, Unsup/RL>=280 w/ >=12 eff traj, Supervised>=380; >=25 resolved outcomes).\n"
            if (otc_gen_bars + non_gen_bars) == 0
            else ""
        )
        self.lbl_qx_readiness_summary.setText(
            f"{wait_banner}"
            f"Imported Instruments: {tot_inst} (OTC={otc_t.get('instrument_count', 0)}, NON_OTC={non_t.get('instrument_count', 0)}) | "
            f"Genuine Independent Resolved: {tot_eff_res:.1f} | Expired Awaiting Bars: {lc_sum.get('EXPIRED_AWAITING_BARS', 0)}\n"
            f"OTC [{otc_t.get('readiness_state', 'NO_DATA')}]: verified={otc_t.get('verified_source_bars', 0)} | user_attested={otc_t.get('user_attested_bars', 0)} | "
            f"unknown={otc_t.get('unknown_provenance_bars', 0)} | fixture={otc_t.get('test_fixture_bars', 0)} | "
            f"resolved={otc_t.get('resolved_directional_outcomes', 0)} (pend={otc_t.get('unresolved_pending_predictions', 0)}) | gate={otc_t.get('primary_limitation', 'N/A')}\n"
            f"NON_OTC [{non_t.get('readiness_state', 'NO_DATA')}]: verified={non_t.get('verified_source_bars', 0)} | user_attested={non_t.get('user_attested_bars', 0)} | "
            f"unknown={non_t.get('unknown_provenance_bars', 0)} | fixture={non_t.get('test_fixture_bars', 0)} | "
            f"resolved={non_t.get('resolved_directional_outcomes', 0)} (pend={non_t.get('unresolved_pending_predictions', 0)}) | "
            f"Memory Genuine (OTC/NON): {(mem_s.get('otc') or {}).get('genuine', 0)}/{(mem_s.get('non_otc') or {}).get('genuine', 0)}\n"
            f"Pillars OTC [Sup={(otc_pil.get('supervised') or {}).get('status', 'UNKNOWN')} | Unsup={(otc_pil.get('unsupervised') or {}).get('status', 'UNKNOWN')} | "
            f"RL={otc_rl.get('status', 'UNKNOWN')} ({self._num(otc_rl.get('effective_independent_trajectories'), 0.0):.1f}/12)] || "
            f"NON_OTC [Sup={(non_pil.get('supervised') or {}).get('status', 'UNKNOWN')} | Unsup={(non_pil.get('unsupervised') or {}).get('status', 'UNKNOWN')} | "
            f"RL={non_rl.get('status', 'UNKNOWN')} ({self._num(non_rl.get('effective_independent_trajectories'), 0.0):.1f}/12)]"
        )
        if hasattr(self, "lbl_qx_inbox_status"):
            inbox_d = str(acq.get("inbox_dir", "N/A"))
            pend_c = int(acq.get("pending_inbox_count", 0) or 0)
            clar_c = int(acq.get("awaiting_clarification_count", 0) or 0)
            q_inb = int(acq.get("quarantined_inbox_files_count", 0) or 0)
            last_f = str(acq.get("last_successful_file") or "NONE")
            last_ts = str(acq.get("last_successful_ingestion_utc") or "NEVER")[:19]
            live_st = str(ext_b.get("live_mode_status", "UNAVAILABLE"))
            clar_map = acq.get("awaiting_clarification") if isinstance(acq.get("awaiting_clarification"), dict) else {}
            clar_hint = f" NeedClarify={list(clar_map.keys())[:3]} |" if clar_map else ""
            self.lbl_qx_inbox_status.setText(
                f"Inbox: {inbox_d} (Formats: CSV/JSON/ZIP | Pending={pend_c}, Ambiguous/Quarantined={clar_c}/{q_inb},{clar_hint} "
                f"Archived={acq.get('processed_files_archived', 0)}, Recovery={bool(acq.get('interrupted_recovery_safe', True))}) | "
                f"VerifiedFiles={acq.get('verified_source_files_count', 0)}, AttestedFiles={acq.get('user_attested_files_count', 0)} | "
                f"Last Ingest: {last_f} @ {last_ts} | Live API={live_st}"
            )

        inst_map = rd.get("instruments") if isinstance(rd.get("instruments"), dict) else {}
        inst_rows = sorted(inst_map.values(), key=lambda x: str(x.get("canonical_symbol", ""))) if inst_map else []
        self.table_qx_readiness.setRowCount(len(inst_rows))
        for r_idx, ir in enumerate(inst_rows):
            elig = ir.get("learning_eligibility") or {}
            elig_tags = [k for k in ("supervised", "unsupervised", "rl", "discovery") if elig.get(k)]
            res_p = f"{ir.get('resolved_directional_outcomes', 0)} / {ir.get('unresolved_pending_predictions', 0)}"
            r_state = str(ir.get("readiness_state", "INSUFFICIENT_DATA"))
            cols = [
                str(ir.get("canonical_symbol", "")),
                str(ir.get("otc_classification", "")),
                str(ir.get("verified_source_bars", 0)),
                str(ir.get("user_attested_bars", 0)),
                res_p,
                f"{self._num(ir.get('quality_score'), 0.0):.1f}%",
                r_state,
                str(ir.get("primary_limitation", "")),
                ", ".join(elig_tags) if elig_tags else "NONE (INSUFFICIENT/VALIDATION_REQ)",
            ]
            for c_idx, val in enumerate(cols):
                it = QTableWidgetItem(val)
                if c_idx in (6, 7):
                    clr = "#22C55E" if "READY_FOR_WALK_FORWARD" in val or "READY_FOR_MODEL" in val else (
                        "#38BDF8" if "READY_FOR_RESEARCH" in val else ("#EF4444" if "VALIDATION" in val or "CORRUPT" in val or "PROVENANCE" in val else "#F59E0B")
                    )
                    it.setForeground(QColor(clr))
                self.table_qx_readiness.setItem(r_idx, c_idx, it)

        q_tot = int(rd.get("quarantined_total", len(q_recs)) or 0)
        self.lbl_qx_quarantine_summary.setText(
            f"Quarantined Candles / Corrupted Sequences (non-destructively preserved): {q_tot} (showing {len(q_recs)})"
        )
        self.table_qx_quarantine.setRowCount(len(q_recs))
        for r_idx, qr in enumerate(q_recs):
            cols = [
                str(qr.get("timestamp_utc", qr.get("detected_at_utc", "")))[:19],
                str(qr.get("canonical_symbol", "")),
                str(qr.get("timeframe", "")),
                str(qr.get("reason", qr.get("category", ""))),
                str(qr.get("detail", qr.get("raw_record", "")))[:90],
                "QUARANTINED",
            ]
            for c_idx, val in enumerate(cols):
                it = QTableWidgetItem(val)
                if c_idx == 5:
                    it.setForeground(QColor("#F59E0B"))
                self.table_qx_quarantine.setItem(r_idx, c_idx, it)

    def refresh_catalog(self) -> None:
        q_text = self.edit_qx_search.text().strip() if hasattr(self, "edit_qx_search") else ""
        ftype = self.cmb_qx_filter.currentText() if hasattr(self, "cmb_qx_filter") else "ALL"
        raw_rows = self.controller.get_quotex_section_rows(
            horizon=self.active_horizon,
            search_query=q_text,
            asset_type_filter=ftype,
            timeframe=self.active_timeframe,
        )
        rows = [r for r in raw_rows if isinstance(r, dict)] if isinstance(raw_rows, list) else []
        imported_cnt = sum(1 for r in rows if r.get("has_imported_data"))
        self.lbl_catalog_summary.setText(
            f"Catalog: {len(rows)} Quotex symbols ({imported_cnt} imported for analysis; {len(rows) - imported_cnt} unavailable/unimported)"
        )
        self.table_qx_catalog.setRowCount(len(rows))
        for r_idx, r in enumerate(rows):
            canon = str(r.get("platform_instrument", ""))
            src_st = str(r.get("live_status", "QUOTEX DATA UNAVAILABLE"))
            bars = int(r.get("imported_bar_count", 0) or 0)
            px_disp = str(r.get("price_display", "QUOTEX DATA UNAVAILABLE"))
            ts_disp = str(r.get("last_timestamp_utc") or "—")[:19]
            cols = [
                str(r.get("symbol", canon)),
                str(r.get("asset_type", "")),
                src_st,
                str(bars) if bars > 0 else "0",
                px_disp,
                ts_disp,
            ]
            for c_idx, val in enumerate(cols):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, canon)
                if c_idx == 2:
                    it.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
                    it.setForeground(QColor("#38BDF8") if r.get("has_imported_data") else QColor("#EF4444"))
                self.table_qx_catalog.setItem(r_idx, c_idx, it)

    def refresh_selected_symbol(self) -> None:
        raw_live = (
            self.controller.get_quotex_live_mode_status()
            if hasattr(self.controller, "get_quotex_live_mode_status")
            else {}
        )
        live_info = raw_live if isinstance(raw_live, dict) else {}
        live_st = str(live_info.get("live_mode_status", "UNAVAILABLE") or "UNAVAILABLE").upper()
        self.lbl_qx_live_status.setText(f"LIVE MODE: {live_st} (NO OFFICIAL API)")

        raw_detail = self.controller.get_quotex_symbol_data(
            self.active_symbol, timeframe=self.active_timeframe
        )
        detail = raw_detail if isinstance(raw_detail, dict) else {}
        raw_candles = detail.get("candles", [])
        candles = raw_candles if isinstance(raw_candles, list) else []
        has_data = bool(candles)
        canon = str(detail.get("canonical_symbol", self.active_symbol) or self.active_symbol)

        if has_data:
            is_genuine = bool(detail.get("is_genuine_market_data", False))
            p_tier = str(detail.get("authenticity_tier") or detail.get("provenance_tier") or "UNKNOWN_PROVENANCE")
            is_ind_ver = bool(detail.get("is_independently_verified", p_tier == "VERIFIED_SOURCE"))
            is_usr_att = bool(detail.get("is_user_attested", p_tier in ("USER_ATTESTED", "VERIFIED_GENUINE")))
            p_det = str(detail.get("provenance_detail", ""))
            q_score = self._num(detail.get("quality_score"), 0.0)
            m_pct = self._num(detail.get("missing_data_pct"), 0.0)
            q_cnt = int(detail.get("quarantined_count", 0) or 0)

            if is_ind_ver:
                self.lbl_qx_mode_badge.setText("PROVENANCE: VERIFIED_SOURCE (IMPORTED)")
                self.lbl_qx_mode_badge.setStyleSheet(
                    "background-color: #064E3B; color: #34D399; border: 1px solid #10B981; border-radius: 4px; padding: 3px 8px;"
                )
                self.lbl_qx_provenance.setStyleSheet(
                    "background-color: #0F172A; color: #BAE6FD; border: 1px solid #0284C7; border-radius: 6px; padding: 8px;"
                )
            elif is_usr_att and is_genuine:
                self.lbl_qx_mode_badge.setText("PROVENANCE: USER_ATTESTED (NOT INDEPENDENTLY VERIFIED)")
                self.lbl_qx_mode_badge.setStyleSheet(
                    "background-color: #0C4A6E; color: #7DD3FC; border: 1px solid #0284C7; border-radius: 4px; padding: 3px 8px;"
                )
                self.lbl_qx_provenance.setStyleSheet(
                    "background-color: #0F172A; color: #E0F2FE; border: 1px solid #0369A1; border-radius: 6px; padding: 8px;"
                )
            else:
                self.lbl_qx_mode_badge.setText(f"PROVENANCE: {p_tier} (UNVERIFIED / EXCLUDED)")
                self.lbl_qx_mode_badge.setStyleSheet(
                    "background-color: #451A03; color: #FCD34D; border: 1px solid #D97706; border-radius: 4px; padding: 3px 8px;"
                )
                self.lbl_qx_provenance.setStyleSheet(
                    "background-color: #1C1917; color: #FCD34D; border: 1px solid #D97706; border-radius: 6px; padding: 8px;"
                )
            vol_note = "Real Volume Included" if detail.get("has_volume") else "No Volume in Export (Zero-Volume Rendered Honestly)"
            self.lbl_qx_provenance.setText(
                f"{p_tier} ({detail.get('source_class', 'USER_IMPORTED')} / {detail.get('freshness_state', 'HISTORICAL')})  •  {canon} [{self.active_timeframe}]  •  "
                f"Bars: {len(candles)}  •  Quality: {q_score:.1f}/100 (Missing: {m_pct:.1f}%, Quarantined: {q_cnt})  •  "
                f"Range: {detail.get('min_timestamp_utc', '—')[:19]} → {detail.get('max_timestamp_utc', '—')[:19]} UTC  •  "
                f"Gaps: {detail.get('gap_count', 0)}  •  {vol_note}  •  {p_det}  •  Execution: QUARANTINED"
            )
            self.qx_chart_widget.update_chart_data(
                candles=candles,
                symbol=canon,
                signal="NO-TRADE",
                entry=float(candles[-1]["close"]),
                stop=0.0,
                target=0.0,
                currency="USD",
                market="QUOTEX",
                status_message="",
                is_live_verified=False,
                is_market_open=False,
            )
        else:
            self.lbl_qx_mode_badge.setText("MODE: QUOTEX DATA UNAVAILABLE")
            self.lbl_qx_mode_badge.setStyleSheet(
                "background-color: #27272A; color: #F59E0B; border: 1px solid #78350F; border-radius: 4px; padding: 3px 8px;"
            )
            self.lbl_qx_provenance.setStyleSheet(
                "background-color: #141414; color: #F59E0B; border: 1px solid #78350F; border-radius: 6px; padding: 8px;"
            )
            self.lbl_qx_provenance.setText(
                f"QUOTEX DATA UNAVAILABLE — No CSV/JSON file imported for {canon} ({self.active_timeframe}). "
                "No direct Quotex API exists and FX/Crypto proxy substitution is strictly prohibited."
            )
            self.qx_chart_widget.update_chart_data(
                candles=[],
                symbol=canon,
                signal="NO-TRADE",
                entry=0.0,
                stop=0.0,
                target=0.0,
                currency="USD",
                market="QUOTEX",
                status_message=f"QUOTEX DATA UNAVAILABLE ({canon} {self.active_timeframe}) — Import CSV/JSON to inspect chart",
                is_live_verified=False,
                is_market_open=False,
            )

        # Populate Candles Table
        disp_bars = list(reversed(candles[-200:]))
        self.table_qx_candles.setRowCount(len(disp_bars))
        for r_idx, c in enumerate(disp_bars):
            vol = float(c.get("volume", 0.0) or 0.0)
            vol_str = f"{vol:,.2f}" if vol > 0 else "N/A"
            vals = [
                str(c.get("timestamp", ""))[:22],
                f"{float(c.get('open', 0.0)):.6f}",
                f"{float(c.get('high', 0.0)):.6f}",
                f"{float(c.get('low', 0.0)):.6f}",
                f"{float(c.get('close', 0.0)):.6f}",
                vol_str,
                str(c.get("source_provider", "quotex_import")),
            ]
            for c_idx, v in enumerate(vals):
                self.table_qx_candles.setItem(r_idx, c_idx, QTableWidgetItem(v))

        # Preview quantitative structure/prediction without polluting immutable ledger during browsing
        if has_data:
            self.run_analysis(persist=False)
        else:
            self._last_analysis = {}
            self.lbl_qx_outlook.setText("Bias: NO-TRADE / QUOTEX DATA UNAVAILABLE | Confidence: 0% | Uncertainty: 100%")
            self.lbl_qx_indicators.setText("RSI-14: — | MACD: — | EMA 20/50: — | ATR-14: — | BB %B: —")
            self.lbl_qx_structure.setText("Regime: QUOTEX_DATA_UNAVAILABLE | Support: — | Resistance: —")
            self.lbl_qx_ml_status.setText("ML Model: UNAVAILABLE | Provenance: NO IMPORTED FILE FOR SELECTION")
            self.txt_qx_reasoning.setText(
                f"No imported CSV/JSON dataset available for {canon} ({self.active_timeframe}). "
                "Use 'Import CSV / JSON...' to load historical Quotex bars."
            )
            self.lbl_qx_multi_horizon_summary.setText(
                "Multi-Horizon Outlook: UNAVAILABLE — no imported bars for selected instrument."
            )
            self.table_qx_multi_horizon.setRowCount(0)

        self.refresh_external_intelligence_view()

    @staticmethod
    def _num(val: Any, default: float = 0.0) -> float:
        try:
            if isinstance(val, bool) or val is None:
                return default
            return float(val)
        except (TypeError, ValueError):
            return default

    def run_analysis(self, *, persist: bool = True) -> dict[str, Any]:
        """Run full quantitative analysis + prediction/uncertainty strictly on imported Quotex bars."""
        raw_res = self.controller.analyze_quotex_imported(
            symbol=self.active_symbol,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
            persist=persist,
        )
        res = raw_res if isinstance(raw_res, dict) else {}
        self._last_analysis = res
        if not res.get("has_imported_data"):
            self.lbl_qx_outlook.setText("Bias: NO-TRADE / QUOTEX DATA UNAVAILABLE | Confidence: 0%")
            self.txt_qx_reasoning.setText(str(res.get("message", "No imported data available for selected instrument.")))
            self.lbl_qx_multi_horizon_summary.setText("Multi-Horizon Outlook: UNAVAILABLE")
            self.table_qx_multi_horizon.setRowCount(0)
            return res

        outlook = res.get("analytical_outlook") if isinstance(res.get("analytical_outlook"), dict) else {}
        unc = res.get("uncertainty") if isinstance(res.get("uncertainty"), dict) else {}
        ind = res.get("indicators") if isinstance(res.get("indicators"), dict) else {}
        struct = res.get("structure") if isinstance(res.get("structure"), dict) else {}
        reg = res.get("regime") if isinstance(res.get("regime"), dict) else {}
        mtf = res.get("mtf_confluence") if isinstance(res.get("mtf_confluence"), dict) else {}
        probs = unc.get("probabilities") if isinstance(unc.get("probabilities"), dict) else {}
        exp_str = str(res.get("expected_expiry_utc", ""))[:19]
        otc_cls = str(res.get("otc_classification", "UNKNOWN"))
        mkt_cond = str(res.get("market_condition") or struct.get("market_condition", "NORMAL"))
        liq_state = str(res.get("liquidity_state") or struct.get("liquidity_state", "UNKNOWN"))
        vol_trans = str(res.get("volatility_transition") or struct.get("volatility_transition", "STABLE"))
        stab_score = self._num(res.get("regime_stability_score") if res.get("regime_stability_score") is not None else struct.get("regime_stability_score"), 0.5)
        exp_band = self._num(res.get("expected_move_atr_band_pct"), 0.0)
        aleatoric = self._num(res.get("aleatoric_uncertainty") if res.get("aleatoric_uncertainty") is not None else unc.get("aleatoric_uncertainty"), unc.get("score", 0.5))
        epistemic = self._num(res.get("epistemic_uncertainty") if res.get("epistemic_uncertainty") is not None else unc.get("epistemic_uncertainty"), unc.get("score", 0.5))
        adv_ctx = res.get("advisory_context") if isinstance(res.get("advisory_context"), dict) else {}
        cal_info = res.get("calibration_info") if isinstance(res.get("calibration_info"), dict) else {}
        pat_info = res.get("market_patterns") if isinstance(res.get("market_patterns"), dict) else {}
        mem_info = res.get("market_memory") if isinstance(res.get("market_memory"), dict) else {}
        exp_info = res.get("multi_expert_summary") if isinstance(res.get("multi_expert_summary"), dict) else {}
        uni_info = res.get("unified_intelligence") if isinstance(res.get("unified_intelligence"), dict) else {}
        opt_hz = str(res.get("recommended_optimal_horizon", res.get("horizon", "")))

        dom_pats = ", ".join((pat_info.get("dominant_pattern_ids") or [])[:2]) or "NONE"
        mem_cnt = int(self._num(mem_info.get("match_count"), 0))
        mem_ess = self._num(mem_info.get("effective_sample_size"), 0.0)
        cal_unc = self._num(cal_info.get("calibration_uncertainty"), 1.0)
        obs_acc = cal_info.get("observed_directional_accuracy_pct")
        raw_ci = cal_info.get("accuracy_ci_95_pct")
        ci_disp = (
            f"[{self._num(raw_ci[0], 0.0):.2f}%, {self._num(raw_ci[1], 0.0):.2f}%]"
            if isinstance(raw_ci, (list, tuple)) and len(raw_ci) == 2
            else "UNAVAILABLE (n=0)"
        )
        raw_b_pct = self._num(cal_info.get("raw_model_buy_prob"), self._num(probs.get("buy_pct"), 50.0) / 100.0) * 100.0
        obs_acc_s = f"{self._num(obs_acc, 0.0):.1f}%" if obs_acc is not None else "UNAVAILABLE"
        cal_tag = (
            f"{cal_info.get('calibration_source', 'RAW')} (n={int(self._num(cal_info.get('calibration_sample_n'), 0))}, "
            f"Rel={bool(cal_info.get('calibration_reliable', False))}, CalUnc={cal_unc:.2f}, ObsAcc={obs_acc_s} CI95={ci_disp})"
        )
        uni_dom = str(uni_info.get("dominant_paradigm", "SUPERVISED_ENSEMBLE"))
        uni_agree = self._num(uni_info.get("paradigm_agreement_score"), 1.0)
        rl_sub = uni_info.get("rl") if isinstance(uni_info.get("rl"), dict) else {}
        rl_rec_act = str(rl_sub.get("recommended_action", "UNAVAILABLE"))
        abs_why = str(res.get("abstention_reason") or "").strip()
        abs_tail = f" | Abstention Reason: {abs_why}" if abs_why else ""
        comp_vers = res.get("component_versions") if isinstance(res.get("component_versions"), dict) else {}
        pol_tag = str(comp_vers.get("candidate_policy_version", "v0000_baseline"))
        sch_tag = str(comp_vers.get("feature_schema", ""))
        det_tag = str(res.get("deterioration_classification", "NONE"))

        self.lbl_qx_outlook.setText(
            f"Signal: {outlook.get('bias', 'NO_TRADE')} ({int(self._num(outlook.get('confidence_pct'), 0))}% [{outlook.get('confidence_tier', 'LOW')}])  |  "
            f"Expiry: {exp_str or '—'} UTC  |  Action: DISABLED (QUARANTINED)\n"
            f"Calibrated P(BUY): {self._num(probs.get('buy_pct'), 0.0):.1f}% (Raw {raw_b_pct:.1f}%)  |  P(SELL): {self._num(probs.get('sell_pct'), 0.0):.1f}%  |  "
            f"Uncert: {unc.get('level', 'HIGH')} (Tot {self._num(unc.get('score'), 1.0):.2f} | Alea {aleatoric:.2f} / Epist {epistemic:.2f}) | OptHz: {opt_hz}\n"
            f"Calibration: {cal_tag} | Unified: {uni_dom} (Agree {uni_agree:.2f}, RL {rl_rec_act}, Trans={bool((uni_info.get('unsupervised') or {}).get('regime_transition_detected'))}) | AdvAuth: {bool(adv_ctx.get('trade_authorized', False))}{abs_tail}"
        )
        rsi_val = self._num(ind.get("rsi_14"), 0.0)
        macd_val = self._num(ind.get("macd", ind.get("macd_line")), 0.0)
        macds_val = self._num(ind.get("macd_signal"), 0.0)
        e20 = self._num(ind.get("ema_20"), 0.0)
        e50 = self._num(ind.get("ema_50"), 0.0)
        atr = self._num(ind.get("atr_14"), 0.0)
        bb = self._num(ind.get("bb_pct_b_20", ind.get("bb_pct_b")), 0.5)
        self.lbl_qx_indicators.setText(
            f"Close: {self._num(res.get('last_price'), 0.0):.5f}  |  RSI-14: {rsi_val:.2f}  |  MACD: {macd_val:.5f} / {macds_val:.5f}\n"
            f"EMA 20/50: {e20:.5f} / {e50:.5f}  |  ATR-14: {atr:.5f}  |  BB %B: {bb:.3f}"
        )
        self.lbl_qx_structure.setText(
            f"Regime: {reg.get('regime', reg.get('regime_code', 'UNKNOWN'))} (Stab {stab_score:.2f} | Vol {vol_trans}) | Track: {otc_cls}\n"
            f"Condition: {mkt_cond} | Liquidity: {liq_state} | Breakout: {struct.get('breakout_state', 'NONE')} | Patterns: {dom_pats}\n"
            f"Memory: n={mem_cnt} (ESS={mem_ess:.1f}) | Experts: {len(exp_info.get('aligned_experts', []))} aligned / {len(exp_info.get('dissenting_experts', []))} dissent | Band +/-{exp_band:.3f}%"
        )
        self.lbl_qx_ml_status.setText(
            f"Model: {res.get('ml_model_status', 'UNAVAILABLE')} (DomExpert: {exp_info.get('dominant_expert', 'structure')}) | Policy={pol_tag} | Schema={sch_tag}\n"
            f"Provenance: {res.get('data_provenance_label', 'USER_IMPORTED / HISTORICAL')} | "
            f"Quality: {res.get('data_quality', 'HISTORICAL')} | Monitor: {det_tag} | Bars: {int(self._num(res.get('bar_count'), 0))}"
        )
        raw_bullets = res.get("why_bullets", [])
        bullets = raw_bullets if isinstance(raw_bullets, list) else []
        self.txt_qx_reasoning.setText("\n".join(f"• {b}" for b in bullets) if bullets else "Analysis completed.")

        mh = res.get("multi_horizon") if isinstance(res.get("multi_horizon"), dict) else {}
        mh_map = mh.get("predictions_by_horizon") if isinstance(mh.get("predictions_by_horizon"), dict) else {}
        if mh_map:
            cons = str(mh.get("horizon_consistency", "UNKNOWN"))
            agree_r = self._num(mh.get("directional_agreement_ratio"), 0.0) * 100.0
            self.lbl_qx_multi_horizon_summary.setText(
                f"Multi-Horizon Alignment: {cons} | Recommended Optimal Horizon: {opt_hz} | Agreement: {agree_r:.0f}% | Horizons: {len(mh_map)}"
            )
            hz_items = list(mh_map.items())
            self.table_qx_multi_horizon.setRowCount(len(hz_items))
            for r_idx, (hz_lbl, h_res) in enumerate(hz_items):
                h_d = h_res if isinstance(h_res, dict) else {}
                p_b = self._num(h_d.get("buy_probability"), 0.0) * 100.0
                p_s = self._num(h_d.get("sell_probability"), 0.0) * 100.0
                h_adv = h_d.get("advisory_context") if isinstance(h_d.get("advisory_context"), dict) else {}
                cond_s = f"{h_d.get('market_condition', 'NORMAL')} | {h_d.get('liquidity_state', 'UNKNOWN')} | Adv:{h_adv.get('verdict', 'CAUTION')}"
                vals = [
                    str(hz_lbl),
                    str(h_d.get("signal", "NO_TRADE")),
                    f"{int(self._num(h_d.get('confidence_pct'), 0))}%",
                    f"{p_b:.1f}% / {p_s:.1f}%",
                    str(h_d.get("expected_expiry_utc", ""))[:19],
                    cond_s,
                ]
                for c_idx, v in enumerate(vals):
                    it = QTableWidgetItem(v)
                    if c_idx == 1:
                        it.setForeground(
                            QColor("#22C55E") if v == "BUY" else (QColor("#EF4444") if v == "SELL" else QColor("#94A3B8"))
                        )
                    self.table_qx_multi_horizon.setItem(r_idx, c_idx, it)
        else:
            self.lbl_qx_multi_horizon_summary.setText("Multi-Horizon Outlook: Single-horizon mode.")
            self.table_qx_multi_horizon.setRowCount(0)

        self.refresh_discovery_view(analysis_result=res)
        self.refresh_fusion_view(analysis_result=res)

        if persist:
            self.refresh_prediction_history()
            self.refresh_accuracy_dashboard()
        return res

    def refresh_prediction_history(self) -> None:
        if hasattr(self.controller, "get_quotex_prediction_lifecycle"):
            try:
                lc_res = self.controller.get_quotex_prediction_lifecycle(limit=50)
            except Exception:
                lc_res = {}
        else:
            lc_res = {}

        if isinstance(lc_res, dict) and isinstance(lc_res.get("records"), list):
            hist = [rec for rec in lc_res["records"] if isinstance(rec, dict)]
            counts = (
                lc_res.get("summary")
                if isinstance(lc_res.get("summary"), dict)
                else (lc_res.get("counts") if isinstance(lc_res.get("counts"), dict) else {})
            )
            if hasattr(self, "lbl_qx_pred_note"):
                self.lbl_qx_pred_note.setText(
                    f"Prediction Lifecycle (Execution Quarantined) — Active Pending: {counts.get('PENDING_ACTIVE', 0)} | "
                    f"Overdue Awaiting Bars: {counts.get('EXPIRED_AWAITING_BARS', 0)} | "
                    f"Resolved: {counts.get('RESOLVED_WIN', 0) + counts.get('RESOLVED_LOSS', 0) + counts.get('RESOLVED_HOLD', 0)} | "
                    f"Guarded NO_TRADE: {counts.get('NO_TRADE_GUARDED', 0)}"
                )
            self.table_qx_prediction_history.setRowCount(len(hist))
            for r_idx, rec in enumerate(hist):
                conf_v = int(self._num(rec.get("confidence_pct"), 0))
                unc_v = self._num(rec.get("uncertainty_score"), 0.5)
                lstate = str(rec.get("lifecycle_status", "PENDING_ACTIVE"))
                cols = [
                    str(rec.get("prediction_timestamp_utc", rec.get("recorded_at_utc", "")))[:19],
                    str(rec.get("instrument", rec.get("canonical_symbol", ""))),
                    str(rec.get("timeframe", "")),
                    str(rec.get("prediction_horizon", rec.get("horizon", ""))),
                    str(rec.get("signal", rec.get("research_bias", "NEUTRAL"))),
                    "NO-TRADE (QUARANTINED)",
                    f"{conf_v}% / {unc_v:.2f}",
                    lstate,
                    f"{rec.get('otc_classification', '')} [{rec.get('provenance_tier', rec.get('provenance', 'IMPORTED_HISTORICAL'))}]",
                ]
                for c_idx, val in enumerate(cols):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, rec)
                    if c_idx == 7:
                        clr = (
                            "#22C55E" if lstate == "RESOLVED_WIN"
                            else ("#EF4444" if lstate == "RESOLVED_LOSS"
                                  else ("#F59E0B" if lstate == "EXPIRED_AWAITING_BARS" else "#94A3B8"))
                        )
                        it.setForeground(QColor(clr))
                    elif c_idx == 8:
                        it.setForeground(QColor("#38BDF8"))
                    self.table_qx_prediction_history.setItem(r_idx, c_idx, it)
            return

        raw_hist = (
            self.controller.get_quotex_prediction_history(limit=50)
            if hasattr(self.controller, "get_quotex_prediction_history")
            else []
        )
        hist = [rec for rec in raw_hist if isinstance(rec, dict)] if isinstance(raw_hist, list) else []
        self.table_qx_prediction_history.setRowCount(len(hist))
        for r_idx, rec in enumerate(hist):
            conf_v = int(self._num(rec.get("confidence_pct"), 0))
            unc_v = self._num(rec.get("uncertainty_score"), 0.0)
            cols = [
                str(rec.get("recorded_at_utc", ""))[:19],
                str(rec.get("canonical_symbol", "")),
                str(rec.get("timeframe", "")),
                str(rec.get("horizon", "")),
                str(rec.get("research_bias", "NEUTRAL")),
                str(rec.get("action", "NO-TRADE (QUARANTINED)")),
                f"{conf_v}% / {unc_v:.2f}",
                str(rec.get("lifecycle_status", "RECORDED")),
                str(rec.get("provenance", "IMPORTED_HISTORICAL")),
            ]
            for c_idx, val in enumerate(cols):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, rec)
                if c_idx == 8:
                    it.setForeground(QColor("#38BDF8"))
                self.table_qx_prediction_history.setItem(r_idx, c_idx, it)

    def refresh_import_history(self) -> None:
        raw_hist = self.controller.get_quotex_import_history(limit=50)
        hist = [rec for rec in raw_hist if isinstance(rec, dict)] if isinstance(raw_hist, list) else []
        self.table_qx_import_history.setRowCount(len(hist))
        for r_idx, rec in enumerate(hist):
            cols = [
                str(rec.get("timestamp_utc", ""))[:19],
                str(rec.get("filename", "")),
                str(rec.get("canonical_symbol", "")),
                str(rec.get("timeframe", "")),
                str(rec.get("status", "")),
                str(rec.get("imported_count", 0)),
                str(rec.get("duplicate_count", 0)),
                str(rec.get("gap_count", 0)),
                str(rec.get("error_count", 0)),
                str(rec.get("file_sha256", "")),
            ]
            for c_idx, val in enumerate(cols):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, rec)
                if c_idx == 4:
                    st_u = val.upper()
                    it.setForeground(QColor("#22C55E" if st_u == "SUCCESS" else ("#F59E0B" if st_u == "PARTIAL" else "#EF4444")))
                self.table_qx_import_history.setItem(r_idx, c_idx, it)

    def _on_history_row_clicked(self, row: int, _col: int) -> None:
        it = self.table_qx_import_history.item(row, 0)
        if not it:
            return
        rec = it.data(Qt.ItemDataRole.UserRole) or {}
        lines = [
            f"Import ID: {rec.get('import_id')}  |  Status: {rec.get('status')}  |  SHA-256: {rec.get('file_sha256')}",
            f"Range: {rec.get('min_ts')} -> {rec.get('max_ts')} (TZ: {rec.get('timezone', 'UTC')}) | Has Volume: {rec.get('has_volume')}",
        ]
        errs = rec.get("errors") or []
        gaps = rec.get("gaps") or []
        if errs:
            lines.append("Row Errors: " + " | ".join(str(e) for e in errs[:5]))
        if gaps:
            lines.append("Detected Timestamp Gaps: " + " | ".join(f"{g[1]} -> {g[2]} ({g[3]:.0f}s)" for g in gaps[:5]))
        if not errs and not gaps:
            lines.append("Clean import: zero row validation errors and zero sequence gaps.")
        self.txt_qx_audit_details.setText("\n".join(lines))

    def _on_verify_quarantine_clicked(self) -> None:
        from risk.engine import RiskEngine
        from models.base import SignalAction
        from signals.fusion import FinalSignalDecision

        risk_eng = RiskEngine()
        sig = FinalSignalDecision(
            symbol=self.active_symbol,
            action=SignalAction.BUY,
            confidence=0.90,
            entry_price=1.0850,
            stop_loss=1.0800,
            take_profit=1.0950,
            risk_reward_ratio=2.0,
        )
        r_dec = risk_eng.evaluate_trade(sig, requested_quantity=100.0)
        QMessageBox.information(
            self,
            "Quotex Quarantine Verified",
            f"Instrument: {self.active_symbol}\n"
            f"RiskEngine Status: {r_dec.status.value} ({r_dec.rejection_code})\n"
            f"Token Issued: {r_dec.approval_token is not None}\n"
            f"Reason: {r_dec.rejection_reason}",
        )

    def refresh_accuracy_dashboard(self) -> None:
        """Render verified Quotex accuracy telemetry from immutable outcome ledger."""
        if not hasattr(self.controller, "get_quotex_accuracy_telemetry"):
            return
        try:
            raw = self.controller.get_quotex_accuracy_telemetry()
            m = raw if isinstance(raw, dict) else {}
        except Exception:
            m = {}

        n_dir = int(m.get("resolved_directional_predictions", 0) or 0)
        eff_n = self._num(m.get("effective_independent_sample_size"), 0.0)
        acc_val = m.get("directional_accuracy_pct")
        acc_str = f"{self._num(acc_val, 0.0):.2f}% ({m.get('correct_directional_predictions', 0)}/{n_dir})" if acc_val is not None and n_dir > 0 else "UNAVAILABLE (n=0)"
        raw_ci = m.get("wilson_ci_95_pct")
        ci_str = (
            f"[{self._num(raw_ci[0], 0.0):.2f}%, {self._num(raw_ci[1], 0.0):.2f}%]"
            if isinstance(raw_ci, (list, tuple)) and len(raw_ci) == 2
            else "UNAVAILABLE (n=0)"
        )
        cov_val = m.get("directional_coverage_pct")
        cov_str = f"{self._num(cov_val, 0.0):.1f}%" if cov_val is not None else "UNAVAILABLE"
        abs_val = m.get("abstention_rate_pct")
        abs_str = f"{self._num(abs_val, 0.0):.1f}%" if abs_val is not None else "UNAVAILABLE"
        buy_val = m.get("buy_accuracy_pct")
        buy_str = f"{self._num(buy_val, 0.0):.2f}% ({m.get('resolved_buy_predictions', 0)})" if buy_val is not None else "UNAVAILABLE (0)"
        sell_val = m.get("sell_accuracy_pct")
        sell_str = f"{self._num(sell_val, 0.0):.2f}% ({m.get('resolved_sell_predictions', 0)})" if sell_val is not None else "UNAVAILABLE (0)"
        ece_val = m.get("calibration_ece")
        brier_val = m.get("brier_score")
        ece_str = f"{self._num(ece_val, 0.0):.4f}" if ece_val is not None else "UNAVAILABLE"
        brier_str = f"{self._num(brier_val, 0.0):.4f}" if brier_val is not None else "UNAVAILABLE"
        raw_p_m = m.get("mean_raw_model_probability")
        cal_p_m = m.get("mean_calibrated_probability")
        cal_u_m = m.get("mean_calibration_uncertainty")
        prob_str = (
            f"Raw={self._num(raw_p_m, 0.5)*100:.1f}%/Cal={self._num(cal_p_m, 0.5)*100:.1f}% (CalUnc={self._num(cal_u_m, 1.0):.2f})"
            if raw_p_m is not None
            else "UNAVAILABLE"
        )
        qual = str(m.get("qualification_status", "UNVERIFIED"))

        excl_o = int(m.get("excluded_non_genuine_outcomes", 0) or 0)
        wait_acc_note = " — WAITING FOR GENUINE RESOLVED OUTCOMES (non-genuine excluded)" if n_dir == 0 else ""
        self.lbl_qx_acc_summary.setText(
            f"Status: {qual} (Genuine Only){wait_acc_note} | Obs Dir Acc: {acc_str} | 95% Wilson CI: {ci_str} | Eff Indep N: {eff_n:.1f} | Net Expectancy: UNAVAILABLE (Quarantined)\n"
            f"Coverage: {cov_str} | Abstention: {abs_str} | BUY Acc: {buy_str} | SELL Acc: {sell_str} | Target: 90.0% Research Gate (>=1,000 resolved)\n"
            f"Probs: {prob_str} | ECE: {ece_str} | Brier: {brier_str} | Pending: {m.get('pending_predictions', 0)} | HOLD: {m.get('hold_predictions', 0)} | Excluded Fixtures: {excl_o}"
        )

        group_choice = self.cmb_qx_acc_group.currentText() if hasattr(self, "cmb_qx_acc_group") else "By Instrument"
        if group_choice == "Calibration Bins":
            bins = m.get("calibration_bins", []) or []
            self.table_qx_accuracy_breakdown.setRowCount(len(bins))
            for r_idx, b in enumerate(bins):
                vals = [
                    str(b.get("range", "")),
                    str(b.get("count", 0)),
                    f"{self._num(b.get('empirical_accuracy_pct'), 0.0):.1f}%",
                    f"Avg Conf {self._num(b.get('avg_confidence_pct'), 0.0):.1f}%",
                    "—",
                    "0",
                    "Reliability Bin",
                ]
                for c_idx, v in enumerate(vals):
                    self.table_qx_accuracy_breakdown.setItem(r_idx, c_idx, QTableWidgetItem(v))
        else:
            key_map = {
                "By Instrument": "by_instrument",
                "By OTC Classification": "by_otc_classification",
                "By Timeframe": "by_timeframe",
                "By Market Regime": "by_market_regime",
                "By Horizon": "by_prediction_horizon",
            }
            grp = m.get(key_map.get(group_choice, "by_instrument"), {}) or {}
            items = sorted(grp.items(), key=lambda kv: str(kv[0]))
            self.table_qx_accuracy_breakdown.setRowCount(len(items))
            for r_idx, (bucket, stats) in enumerate(items):
                g_acc = stats.get("directional_accuracy_pct")
                g_buy = stats.get("buy_accuracy_pct")
                g_sell = stats.get("sell_accuracy_pct")
                vals = [
                    str(bucket),
                    f"{stats.get('resolved_directional', 0)} (n_eff={self._num(stats.get('effective_independent_sample_size'), 0.0):.1f})",
                    f"{self._num(g_acc, 0.0):.1f}%" if g_acc is not None else "UNAVAILABLE",
                    f"{stats.get('buy_correct', 0)}/{stats.get('buy_count', 0)} ({f'{self._num(g_buy, 0.0):.1f}%' if g_buy is not None else 'UNAVAIL'})",
                    f"{stats.get('sell_correct', 0)}/{stats.get('sell_count', 0)} ({f'{self._num(g_sell, 0.0):.1f}%' if g_sell is not None else 'UNAVAIL'})",
                    str(stats.get("hold_resolved", 0)),
                    f"Total {stats.get('resolved_total', 0)}",
                ]
                for c_idx, v in enumerate(vals):
                    self.table_qx_accuracy_breakdown.setItem(r_idx, c_idx, QTableWidgetItem(v))

        outcomes = m.get("recent_outcomes", []) or []
        self.table_qx_outcomes_ledger.setRowCount(len(outcomes))
        for r_idx, o in enumerate(outcomes):
            res_str = "HOLD (EXCL)" if not o.get("is_directional") else ("WIN" if o.get("correct") else "LOSS")
            src_txt = f"{o.get('otc_classification', '')} | {o.get('resolution_source', '')} [{o.get('resolution_provenance_tier', '')}]"
            vals = [
                str(o.get("resolved_bar_timestamp_utc", ""))[:19],
                str(o.get("instrument", "")),
                f"{o.get('timeframe', '')} / {o.get('prediction_horizon', '')}",
                str(o.get("signal", "")),
                f"{self._num(o.get('entry_price'), 0.0):.6f}",
                f"{self._num(o.get('exit_price'), 0.0):.6f}",
                res_str,
                src_txt,
            ]
            for c_idx, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c_idx == 6:
                    it.setForeground(QColor("#22C55E") if res_str == "WIN" else (QColor("#EF4444") if res_str == "LOSS" else QColor("#94A3B8")))
                self.table_qx_outcomes_ledger.setItem(r_idx, c_idx, it)

    def _on_resolve_outcomes_clicked(self) -> None:
        if not hasattr(self.controller, "resolve_quotex_outcomes"):
            return
        if hasattr(self, "_task_coordinator"):
            sub = self._task_coordinator.submit(
                "quotex_resolve_outcomes",
                self.controller.resolve_quotex_outcomes,
            )
            if not sub.get("submitted"):
                QMessageBox.information(self, "Quotex Outcome Resolver", str(sub.get("reason", "Resolution already running.")))
            return
        res = self.controller.resolve_quotex_outcomes()
        self.refresh_prediction_history()
        self.refresh_accuracy_dashboard()
        self.refresh_evolution_dashboard()
        self.refresh_discovery_view()
        self.refresh_external_intelligence_view()
        self.refresh_fusion_view()
        QMessageBox.information(
            self,
            "Quotex Outcomes Resolved",
            f"Inspected: {res.get('total_predictions_inspected', 0)}\n"
            f"Newly Resolved: {res.get('newly_resolved', 0)}\n"
            f"Still Pending: {res.get('still_pending', 0)}\n"
            f"Skipped NO_TRADE: {res.get('skipped_no_trade', 0)}",
        )

    def refresh_evolution_dashboard(self, *, unified_telemetry: dict[str, Any] | None = None) -> dict[str, Any]:
        """Render isolated Quotex Autonomous Evolution, Candidate Compatibility & Quality Monitoring."""
        if not hasattr(self.controller, "get_quotex_evolution_telemetry"):
            return {}
        try:
            raw = self.controller.get_quotex_evolution_telemetry()
            st = raw if isinstance(raw, dict) else {}
        except Exception:
            st = {}

        auto_st = st.get("autonomous_controller")
        if not isinstance(auto_st, dict) and hasattr(self.controller, "get_quotex_autonomous_status"):
            try:
                auto_st = self.controller.get_quotex_autonomous_status()
            except Exception:
                auto_st = {}
        auto_st = auto_st if isinstance(auto_st, dict) else {}

        best = st.get("best_candidate") if isinstance(st.get("best_candidate"), dict) else {}
        best_acc = self._num(best.get("holdout_accuracy_pct"), 0.0) if best else 0.0
        auto_prom = "ENABLED (BLOCKED!)" if st.get("auto_promotion_enabled") else "DISABLED"
        pol_ver = str(auto_st.get("active_policy_version", "v0000_baseline"))
        c_sum = auto_st.get("candidate_summary") if isinstance(auto_st.get("candidate_summary"), dict) else {}
        compat_blk = c_sum.get("active_compatibility") if isinstance(c_sum.get("active_compatibility"), dict) else {}
        compat_ok = bool(compat_blk.get("compatible", True))

        lc_now: dict[str, Any] = {}
        if hasattr(self.controller, "get_quotex_continuous_lifecycle_status"):
            try:
                raw_lc = self.controller.get_quotex_continuous_lifecycle_status()
                lc_now = raw_lc if isinstance(raw_lc, dict) else {}
            except Exception:
                lc_now = {}
        lc_health = str(lc_now.get("operational_health", "READY"))
        lc_cycle = int(self._num(lc_now.get("cycle_count"), 0))
        lc_rec = int(self._num(lc_now.get("interrupted_recovery_count"), 0))
        diag_pre = st.get("diagnostics") or st.get("latest_diagnosis")
        if not isinstance(diag_pre, dict) and hasattr(self.controller, "get_quotex_diagnostics"):
            try:
                diag_pre = self.controller.get_quotex_diagnostics()
            except Exception:
                diag_pre = {}
        diag_pre = diag_pre if isinstance(diag_pre, dict) else {}
        mon_now = (
            diag_pre.get("intelligence_monitoring")
            if isinstance(diag_pre.get("intelligence_monitoring"), dict)
            else (lc_now.get("intelligence_monitoring") if isinstance(lc_now.get("intelligence_monitoring"), dict) else {})
        )
        mon_cls = str(mon_now.get("deterioration_classification", "HEALTHY"))
        mon_abs = bool(mon_now.get("conservative_abstention_recommended", False))

        if hasattr(self, "cmb_qx_rollback_target"):
            cur_sel = self.cmb_qx_rollback_target.currentText()
            rb_targets = list(c_sum.get("rollback_targets") or ["v0000_baseline"])
            if "v0000_baseline" not in rb_targets:
                rb_targets.insert(0, "v0000_baseline")
            self.cmb_qx_rollback_target.blockSignals(True)
            self.cmb_qx_rollback_target.clear()
            for t_ver in rb_targets:
                self.cmb_qx_rollback_target.addItem(str(t_ver))
            idx_keep = self.cmb_qx_rollback_target.findText(cur_sel)
            if idx_keep >= 0:
                self.cmb_qx_rollback_target.setCurrentIndex(idx_keep)
            self.cmb_qx_rollback_target.blockSignals(False)

        self.lbl_qx_evo_summary.setText(
            f"Evolution: {st.get('status', 'IDLE')} | Cycles: {st.get('cycle_count', 0)} | Best Holdout: {best_acc:.2f}% | "
            f"Auto-Controller: {auto_st.get('status', 'IDLE')} [{pol_ver}] (Compat={compat_ok} | Iter {auto_st.get('iteration_count', 0)} | "
            f"Acc/Rej={auto_st.get('accepted_count', 0)}/{auto_st.get('rejected_count', 0)}) | Auto-Promotion: {auto_prom}\n"
            f"Continuous Lifecycle: {lc_now.get('status', 'IDLE')} (Cycle #{lc_cycle}, Health={lc_health}, Monitor={mon_cls}, AbstainRec={mon_abs}, "
            f"Phase={lc_now.get('last_completed_phase', 'NONE')}, Recoveries={lc_rec}) | "
            f"Next Opportunity: {auto_st.get('next_opportunity') or st.get('next_improvement_plan', '—')}"
        )

        units = list((st.get("units") or {}).values()) if isinstance(st.get("units"), dict) else []
        self.table_qx_evo_units.setRowCount(len(units))
        for r_idx, u in enumerate(units):
            buy_a = self._num(u.get("buy_accuracy_pct"), 0.0)
            sell_a = self._num(u.get("sell_accuracy_pct"), 0.0)
            vals = [
                str(u.get("unit_id", "")),
                str(u.get("otc_track", "")),
                f"{u.get('timeframe', '')} / {u.get('horizon_label', '')}",
                f"{self._num(u.get('holdout_accuracy_pct'), 0.0):.2f}%" if "holdout_accuracy_pct" in u else "—",
                f"{buy_a:.1f}% / {sell_a:.1f}%" if "buy_accuracy_pct" in u else "—",
                f"{self._num(u.get('coverage_pct'), 0.0):.1f}%" if "coverage_pct" in u else "—",
                str(u.get("status", "")),
                str(u.get("promotion_status", "NO_AUTO_PROMOTION")),
            ]
            for c_idx, v in enumerate(vals):
                self.table_qx_evo_units.setItem(r_idx, c_idx, QTableWidgetItem(v))

        diag = diag_pre
        tier = str(diag.get("readiness_tier", "UNKNOWN"))
        lines = [f"Research Root: {st.get('research_root', '—')} | Readiness Tier: {tier}"]
        if mon_now:
            d_flags = ", ".join(mon_now.get("data_defect_flags") or []) or "NONE"
            m_flags = ", ".join(mon_now.get("market_shift_flags") or []) or "NONE"
            lines.append(
                f"[MONITORING] Class={mon_cls} | AbstainRec={mon_abs} | DataDefects=[{d_flags}] | MarketShifts=[{m_flags}] | "
                f"FeatDrift={self._num(mon_now.get('feature_distribution_drift_score'), 0.0):.2f} | "
                f"CycleLat={self._num(mon_now.get('lifecycle_last_duration_s'), 0.0):.2f}s"
            )
        if auto_st.get("current_weakness"):
            cw = auto_st["current_weakness"]
            if isinstance(cw, dict):
                lines.append(f"[AUTO_WEAKNESS] {cw.get('primary_component', '')}: {cw.get('detail', '')}")
        if auto_st.get("last_hypothesis"):
            lh = auto_st["last_hypothesis"]
            if isinstance(lh, dict):
                lh_dec = str(lh.get("decision") or ("ACCEPTED" if lh.get("accepted") else "REJECTED"))
                c_ver = str(lh.get("candidate_version") or "N/A")
                lines.append(f"[LAST_HYPOTHESIS/{c_ver}] {lh.get('hypothesis_id', '')} -> {lh_dec} ({lh.get('reason', '')})")
        c_sum = auto_st.get("candidate_summary") if isinstance(auto_st.get("candidate_summary"), dict) else {}
        if c_sum:
            lines.append(
                f"[CANDIDATES] Active={c_sum.get('active_policy_version', 'v0000_baseline')} (Compat={compat_ok}) | "
                f"Total={c_sum.get('total_candidates', 0)} (Acc={c_sum.get('accepted_candidates_count', 0)}, Rej={c_sum.get('rejected_candidates_count', 0)}) | "
                f"RollbackAvail={bool(c_sum.get('rollback_available', False))}"
            )
            for c_row in list(c_sum.get("recent_candidates") or [])[:4]:
                if isinstance(c_row, dict):
                    st_c = "ACCEPTED" if c_row.get("accepted") else "REJECTED"
                    lines.append(
                        f"  - {c_row.get('candidate_version', '')} [{st_c}/Compat={bool(c_row.get('compatible', True))}] {c_row.get('hypothesis_id', '')}: "
                        f"accDelta={self._num(c_row.get('accuracy_delta'), 0.0):+.2f}pp brierDelta={self._num(c_row.get('brier_delta'), 0.0):+.4f} "
                        f"[{c_row.get('calibration_version', '')}]"
                    )
            for rb_row in list(c_sum.get("rollback_history") or [])[:2]:
                if isinstance(rb_row, dict):
                    lines.append(
                        f"[ROLLBACK] {rb_row.get('from_version', '')} -> {rb_row.get('to_version', '')} @ {str(rb_row.get('timestamp_utc', ''))[:19]}"
                    )
        if "genuine_series_count" in diag:
            lines.append(
                f"Genuine Series: {diag.get('genuine_series_count', 0)} (OTC bars={diag.get('otc_genuine_bars', 0)}, "
                f"NON_OTC bars={diag.get('non_otc_genuine_bars', 0)}) | Excluded Fixture Series: {diag.get('excluded_fixture_series_count', 0)} | "
                f"Unreliable Guards Triggered: {diag.get('unreliable_blocks_count', 0)}"
            )
        mem_st = diag.get("market_memory_stats") if isinstance(diag.get("market_memory_stats"), dict) else {}
        if mem_st:
            otc_m = mem_st.get("otc") if isinstance(mem_st.get("otc"), dict) else {}
            non_m = mem_st.get("non_otc") if isinstance(mem_st.get("non_otc"), dict) else {}
            lines.append(
                f"Historical Market Memory: OTC={otc_m.get('total', 0)} (genuine={otc_m.get('genuine', 0)}) | "
                f"NON_OTC={non_m.get('total', 0)} (genuine={non_m.get('genuine', 0)})"
            )
        for f_item in diag.get("findings", []) or []:
            if isinstance(f_item, dict):
                lines.append(f"[{f_item.get('severity', 'INFO')}/{f_item.get('category', 'GEN')}] {f_item.get('detail', '')}")
        for cl in diag.get("weak_error_clusters", []) or []:
            if isinstance(cl, dict):
                win_pct = self._num(cl.get("empirical_win_rate"), 0.0) * 100.0
                lines.append(f"[WEAK_CLUSTER] {cl.get('cluster', '')}: win_rate={win_pct:.1f}% (n={cl.get('n', 0)})")
        recs = diag.get("prioritized_recommendations") or diag.get("recommended_actions") or []
        for idx_r, r in enumerate(recs[:6], 1):
            lines.append(f"[REC #{idx_r}] {r}")
        if not recs and not diag.get("findings"):
            for g in diag.get("identified_gaps", []) or []:
                lines.append(f"[GAP] {g}")
        self.txt_qx_evo_diagnosis.setText("\n".join(lines))

        # Render Unified Learning (Sup + Unsup + RL) & Resource Telemetry cleanly
        uni_t: dict[str, Any] = unified_telemetry if isinstance(unified_telemetry, dict) else {}
        if not uni_t and hasattr(self.controller, "get_quotex_unified_telemetry"):
            try:
                raw_u = self.controller.get_quotex_unified_telemetry()
                uni_t = raw_u if isinstance(raw_u, dict) else {}
            except Exception:
                uni_t = {}
        unsup_sum = uni_t.get("unsupervised_summary") if isinstance(uni_t.get("unsupervised_summary"), dict) else {}
        rl_sum = uni_t.get("rl_status") if isinstance(uni_t.get("rl_status"), dict) else {}
        res_sum = uni_t.get("resource_telemetry") if isinstance(uni_t.get("resource_telemetry"), dict) else {}
        hw = res_sum.get("hardware") if isinstance(res_sum.get("hardware"), dict) else {}
        un_tracks = unsup_sum.get("tracks") if isinstance(unsup_sum.get("tracks"), dict) else {}
        rl_tracks = rl_sum.get("tracks") if isinstance(rl_sum.get("tracks"), dict) else {}
        otc_un = un_tracks.get("OTC") or unsup_sum.get("otc") or {}
        non_un = un_tracks.get("NON_OTC") or unsup_sum.get("non_otc") or {}
        otc_rl = rl_tracks.get("OTC") or rl_sum.get("otc") or {}
        non_rl = rl_tracks.get("NON_OTC") or rl_sum.get("non_otc") or {}
        res_summary = res_sum.get("summary") if isinstance(res_sum.get("summary"), dict) else {}
        oi_sum = uni_t.get("outcome_intelligence") if isinstance(uni_t.get("outcome_intelligence"), dict) else {}
        trust_root = uni_t.get("adaptive_trust") if isinstance(uni_t.get("adaptive_trust"), dict) else {}
        trust_tracks = trust_root.get("tracks") if isinstance(trust_root.get("tracks"), dict) else {}
        sp_cnt = len(uni_t.get("instrument_specialists") or {})
        gen_res_n = int(self._num(oi_sum.get("genuine_resolved_directional_total"), 0))
        pil_map = uni_t.get("pillar_readiness") if isinstance(uni_t.get("pillar_readiness"), dict) else {}
        otc_p = pil_map.get("OTC") or {}
        non_p = pil_map.get("NON_OTC") or {}
        self.lbl_qx_paradigms_panel.setText(
            f"[GENUINE OUTCOME EVIDENCE: {gen_res_n} resolved directional | Mode={oi_sum.get('evidence_mode', 'VERIFIED_GENUINE_ONLY')}]\n"
            f"[ISOLATED RESEARCH STATUS: {uni_t.get('status', 'IDLE')} | Cycles={uni_t.get('unified_cycle_count', 0)}, Specialists={sp_cnt}] | "
            f"Hardware: {hw.get('cpu_count', '?')} CPUs, {hw.get('available_ram_mb', '?')}/{hw.get('total_ram_mb', '?')} MB RAM ({hw.get('device_target', 'CPU')}) | "
            f"CacheHits={res_summary.get('total_skipped_cached', 0)}\n"
            f"Supervised Readiness: OTC={(otc_p.get('supervised') or {}).get('status', 'UNKNOWN')} | NON_OTC={(non_p.get('supervised') or {}).get('status', 'UNKNOWN')}\n"
            f"Unsupervised (Research): OTC ready={bool((otc_p.get('unsupervised') or {}).get('ready'))} / avail={bool(otc_un.get('available'))} (Util={bool(otc_un.get('cluster_predictive_utility_verified'))}, Drift={self._num(otc_un.get('structural_drift_score'), 0.0):.2f}) | "
            f"NON_OTC ready={bool((non_p.get('unsupervised') or {}).get('ready'))} / avail={bool(non_un.get('available'))} (Util={bool(non_un.get('cluster_predictive_utility_verified'))}, Drift={self._num(non_un.get('structural_drift_score'), 0.0):.2f})\n"
            f"RL Research: OTC ready={bool((otc_p.get('rl') or {}).get('ready'))} (Traj={((otc_p.get('rl') or {}).get('effective_independent_trajectories', 0.0)):.1f}/12, R={self._num(otc_rl.get('eval_avg_reward'), 0.0):.3f}) | "
            f"NON_OTC ready={bool((non_p.get('rl') or {}).get('ready'))} (Traj={((non_p.get('rl') or {}).get('effective_independent_trajectories', 0.0)):.1f}/12, R={self._num(non_rl.get('eval_avg_reward'), 0.0):.3f})"
        )

        # Populate Adaptive Trust table (genuine-only track accountability, never inflated by synthetic data)
        trust_rows: list[list[str]] = []
        for trk_name in ("OTC", "NON_OTC"):
            t_blk = trust_tracks.get(trk_name) if isinstance(trust_tracks.get(trk_name), dict) else {}
            for section, prefix in (("experts", "Expert"), ("specialists", "Specialist"), ("horizons", "Horizon"), ("clusters", "Cluster")):
                sec_map = t_blk.get(section) if isinstance(t_blk.get(section), dict) else {}
                for comp_name, c_info in sorted(sec_map.items()):
                    if not isinstance(c_info, dict):
                        continue
                    c_acc = c_info.get("directional_accuracy_pct")
                    c_bri = c_info.get("brier_score")
                    acc_disp = f"{self._num(c_acc, 0.0):.1f}%" if c_acc is not None else "UNAVAIL"
                    bri_disp = f"{self._num(c_bri, 0.25):.3f}" if c_bri is not None else "UNAVAIL"
                    trust_rows.append([
                        f"{trk_name} | {prefix}:{comp_name}",
                        str(c_info.get("status", "EXPERIMENTAL")),
                        str(int(self._num(c_info.get("n_resolved"), 0))),
                        f"{acc_disp} ({self._num(c_info.get('posterior_accuracy_pct'), 50.0):.1f}%)",
                        f"{bri_disp} / {self._num(c_info.get('recent_deterioration_pp'), 0.0):+.1f}pp",
                        f"{self._num(c_info.get('multiplier'), 1.0):.2f}x",
                        str(c_info.get("reason", "")),
                    ])
        self.table_qx_adaptive_trust.setRowCount(len(trust_rows))
        for r_idx, row_vals in enumerate(trust_rows):
            for c_idx, val_s in enumerate(row_vals):
                it = QTableWidgetItem(val_s)
                if c_idx == 1:
                    it.setForeground(
                        QColor("#22C55E") if val_s in ("PROVEN", "HIGH_TRUST")
                        else (QColor("#EF4444") if val_s == "DEGRADED" else QColor("#F59E0B"))
                    )
                self.table_qx_adaptive_trust.setItem(r_idx, c_idx, it)

        self._last_evo_unified = uni_t if isinstance(uni_t, dict) else {}
        return self._last_evo_unified

    def _on_async_job_started(self, job_key: str) -> None:
        self.btn_cancel_qx_job.setEnabled(True)
        self.pbar_qx_worker.setValue(5)
        self.lbl_qx_worker_status.setText(f"Async Worker: RUNNING {job_key}...")

    def _on_async_job_progress(self, job_key: str, pct: int, message: str) -> None:
        self.pbar_qx_worker.setValue(pct)
        self.lbl_qx_worker_status.setText(f"Async Worker [{job_key}] {pct}%: {message}")

    def refresh_discovery_view(self, analysis_result: dict[str, Any] | None = None, *, unified_telemetry: dict[str, Any] | None = None) -> None:
        """Render Stage 10 deep structure, MTF relationships, rationale, error diagnosis & discovered candidates."""
        if not hasattr(self, "table_qx_discovered_candidates"):
            return
        res = analysis_result if isinstance(analysis_result, dict) else (getattr(self, "_last_analysis", {}) or {})
        struct = res.get("structure") if isinstance(res.get("structure"), dict) else {}
        mtf = res.get("mtf_confluence") if isinstance(res.get("mtf_confluence"), dict) else {}
        exp_b = res.get("explanation_breakdown") if isinstance(res.get("explanation_breakdown"), dict) else {}
        mem = res.get("market_memory") if isinstance(res.get("market_memory"), dict) else {}
        inf_b = struct.get("inferred_candle_behavior") if isinstance(struct.get("inferred_candle_behavior"), dict) else {}

        phase_s = struct.get("market_phase_state", exp_b.get("market_phase_state", "UNAVAILABLE"))
        trans_s = struct.get("regime_transition_state", exp_b.get("regime_transition_state", "STABLE_REGIME"))
        htf_ltf = mtf.get("htf_vs_ltf_relationship", exp_b.get("mtf_relationship", "SINGLE_TIMEFRAME_ONLY"))
        vol_prop = mtf.get("volatility_propagation", "N/A")
        liq_basis = inf_b.get("liquidity_inference_basis", "CANDLE_ONLY_OHLC_INFERENCE_NO_L2_DEPTH")

        self.lbl_qx_deep_structure.setText(
            f"Phase: {phase_s} | Regime Transition: {trans_s} (Break={bool(struct.get('structural_break_detected', False))}) | Channel: {struct.get('sr_channel_migration', 'N/A')}\n"
            f"MTF Relationship: {htf_ltf} (VolProp={vol_prop}, Agree={mtf.get('supportive_timeframes', [])}, Dissent={mtf.get('contradictory_timeframes', [])})\n"
            f"Liquidity Basis: {struct.get('liquidity_state', 'UNKNOWN')} [{liq_basis}] | Unfamiliar={bool(exp_b.get('is_unfamiliar_regime', False))}"
        )

        telem: dict[str, Any] = unified_telemetry if isinstance(unified_telemetry, dict) else {}
        if not telem and hasattr(self.controller, "get_quotex_unified_telemetry"):
            try:
                raw_t = self.controller.get_quotex_unified_telemetry()
                telem = raw_t if isinstance(raw_t, dict) else {}
            except Exception:
                telem = {}
        fd = telem.get("feature_discovery") if isinstance(telem.get("feature_discovery"), dict) else {}
        evo_telem: dict[str, Any] = {}
        if hasattr(self.controller, "get_quotex_evolution_telemetry"):
            try:
                raw_ev = self.controller.get_quotex_evolution_telemetry()
                evo_telem = raw_ev if isinstance(raw_ev, dict) else {}
            except Exception:
                evo_telem = {}
        auto_st = evo_telem.get("autonomous_controller") if isinstance(evo_telem.get("autonomous_controller"), dict) else {}
        unexp = auto_st.get("unexplained_errors") if isinstance(auto_st.get("unexplained_errors"), dict) else {}

        rationale_lines: list[str] = []
        if exp_b:
            rationale_lines.append(
                f"Decision: {exp_b.get('decision')} ({exp_b.get('confidence_pct')}% {exp_b.get('confidence_tier')}) | Horizon={exp_b.get('horizon_selected')}"
            )
            rationale_lines.append(
                f"Experts Aligned={exp_b.get('aligned_experts', [])} | Dissent={exp_b.get('dissenting_experts', [])} (Disagree={exp_b.get('expert_disagreement', 0.0)})"
            )
            rationale_lines.append(
                f"Patterns={exp_b.get('relevant_patterns', [])} | Uncertainty(A/E/Tot)={exp_b.get('remaining_uncertainty', {})}"
            )
            if exp_b.get("abstention_reason"):
                rationale_lines.append(f"Abstention Rationale: {exp_b.get('abstention_reason')}")
        elif res.get("prediction_explanation"):
            rationale_lines.append(str(res.get("prediction_explanation")))
        if mem.get("expert_performance_summary"):
            rationale_lines.append(f"Memory Expert Accuracy under Comparable Conditions: {mem.get('expert_performance_summary')}")
        if unexp.get("top_failure_condition"):
            rationale_lines.append(f"Top Recurring Error Cluster: {unexp.get('top_failure_condition')}")
        if auto_st.get("next_opportunity"):
            rationale_lines.append(f"Autonomous Next Opportunity: {auto_st.get('next_opportunity')}")
        self.txt_qx_deep_rationale.setText(
            "\n".join(rationale_lines) if rationale_lines else "Run analysis or async causal discovery to inspect deep rationale."
        )

        rows_data: list[list[str]] = []
        for trk_key in ("otc", "non_otc"):
            cat = fd.get(trk_key) if isinstance(fd.get(trk_key), dict) else {}
            trk_lbl = trk_key.upper()
            for r in (cat.get("retained_features") or [])[:12]:
                if not isinstance(r, dict):
                    rows_data.append([str(r), trk_lbl, "FEATURE", "CAUSAL_INVARIANT", "—", "RETAINED_RESEARCH_CANDIDATE"])
                    continue
                rows_data.append([
                    str(r.get("candidate_id", "")),
                    trk_lbl,
                    str(r.get("category", "")),
                    str(r.get("causal_check", "CAUSAL_INVARIANT")),
                    f"LL {self._num(r.get('oos_logloss_lift'), 0.0):+.5f} / Acc {self._num(r.get('val_accuracy_delta_pp'), 0.0):+.2f}pp",
                    str(r.get("status", "RETAINED_RESEARCH_CANDIDATE")),
                ])
            for m in (cat.get("discovered_patterns") or [])[:6]:
                if not isinstance(m, dict):
                    continue
                rows_data.append([
                    str(m.get("pattern_id", "")),
                    trk_lbl,
                    str(m.get("category", "MOTIF")),
                    f"TRAIN n={m.get('train_n', 0)}, VAL n={m.get('val_n', 0)}",
                    f"VAL UP {self._num(m.get('val_up_rate'), 0.5)*100:.1f}%",
                    str(m.get("status", "MOTIF")),
                ])
            for rej in (cat.get("rejected_features") or [])[:6]:
                if not isinstance(rej, dict):
                    continue
                rows_data.append([
                    str(rej.get("candidate_id", "")),
                    trk_lbl,
                    str(rej.get("category", "")),
                    str(rej.get("reason", "REJECTED")),
                    f"LL {self._num(rej.get('oos_logloss_lift'), 0.0):+.5f}",
                    "REJECTED",
                ])

        self.table_qx_discovered_candidates.setRowCount(len(rows_data))
        for r_idx, row_vals in enumerate(rows_data):
            for c_idx, val in enumerate(row_vals):
                it = QTableWidgetItem(val)
                if c_idx == 5:
                    clr = "#22C55E" if "RETAINED" in val else ("#EF4444" if "REJECTED" in val else "#94A3B8")
                    it.setForeground(QColor(clr))
                self.table_qx_discovered_candidates.setItem(r_idx, c_idx, it)

    def _on_async_job_finished(self, job_key: str, _result: object) -> None:
        self.btn_cancel_qx_job.setEnabled(len(self._task_coordinator.active_job_keys()) > 0)
        self.pbar_qx_worker.setValue(100)
        w_stat = self._task_coordinator.get_status()
        extra_note = ""
        if job_key == "quotex_inbox_acquisition" and isinstance(_result, dict):
            ing_c = int(_result.get("ingested_count", 0) or 0)
            clar_c = int(_result.get("clarification_required_count", 0) or 0)
            extra_note = f" | Inbox ingested={ing_c}, clarify={clar_c}"
        self.lbl_qx_worker_status.setText(
            f"Async Worker: COMPLETED {job_key}{extra_note} (done={w_stat.get('completed_count', 0)}, active={w_stat.get('active_count', 0)})."
        )
        uni_shared: dict[str, Any] | None = None
        if hasattr(self.controller, "get_quotex_unified_telemetry"):
            try:
                raw_u = self.controller.get_quotex_unified_telemetry()
                uni_shared = raw_u if isinstance(raw_u, dict) else None
            except Exception:
                uni_shared = None
        self.refresh_evolution_dashboard(unified_telemetry=uni_shared)
        self.refresh_selected_symbol()
        self.refresh_readiness_and_quality()
        self.refresh_prediction_history()
        self.refresh_accuracy_dashboard()
        self.refresh_import_history()
        self.refresh_catalog()
        self.refresh_discovery_view(unified_telemetry=uni_shared)
        self.refresh_external_intelligence_view()
        fusion_arg: dict[str, Any] | None = None
        if isinstance(_result, dict) and isinstance(_result.get("analysis"), dict) and _result["analysis"].get("has_imported_data"):
            fusion_arg = _result["analysis"]
        self.refresh_fusion_view(fusion_arg)

    def _on_async_job_failed(self, job_key: str, err: str) -> None:
        self.btn_cancel_qx_job.setEnabled(len(self._task_coordinator.active_job_keys()) > 0)
        self.pbar_qx_worker.setValue(0)
        self.lbl_qx_worker_status.setText(f"Async Worker FAILED [{job_key}]: {err}")

    def _on_async_job_cancelled(self, job_key: str) -> None:
        self.btn_cancel_qx_job.setEnabled(len(self._task_coordinator.active_job_keys()) > 0)
        self.pbar_qx_worker.setValue(0)
        self.lbl_qx_worker_status.setText(f"Async Worker: CANCELLED {job_key}.")

    def _on_cancel_async_clicked(self) -> None:
        for key in self._task_coordinator.active_job_keys():
            self._task_coordinator.cancel_job(key)

    def _on_run_unified_clicked(self) -> None:
        if not hasattr(self.controller, "run_quotex_unified_cycle"):
            return
        sub = self._task_coordinator.submit(
            "quotex_unified_cycle",
            self.controller.run_quotex_unified_cycle,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
            use_neural=True,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Quotex Unified Worker", str(sub.get("reason", "Job already running.")))

    def _on_run_lifecycle_clicked(self) -> None:
        if not hasattr(self.controller, "run_quotex_continuous_lifecycle"):
            return
        sub = self._task_coordinator.submit(
            "quotex_continuous_lifecycle",
            self.controller.run_quotex_continuous_lifecycle,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
            use_neural=True,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Quotex Continuous Lifecycle", str(sub.get("reason", "Lifecycle cycle already running.")))

    def _on_auto_lifecycle_toggled(self, checked: bool) -> None:
        if not hasattr(self, "_lifecycle_timer"):
            return
        if checked:
            self._lifecycle_timer.start()
        else:
            self._lifecycle_timer.stop()

    def _on_auto_lifecycle_tick(self) -> None:
        if not hasattr(self.controller, "run_quotex_continuous_lifecycle"):
            return
        if hasattr(self, "_task_coordinator") and self._task_coordinator.active_job_keys():
            return  # Single-flight: skip tick if another async Quotex job is already active
        self._task_coordinator.submit(
            "quotex_continuous_lifecycle",
            self.controller.run_quotex_continuous_lifecycle,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
            use_neural=True,
        )

    def _on_rollback_candidate_clicked(self) -> None:
        if not hasattr(self.controller, "rollback_quotex_candidate_policy"):
            return
        if hasattr(self, "_task_coordinator") and self._task_coordinator.active_job_keys():
            QMessageBox.information(
                self,
                "Candidate Rollback Deferred",
                "Cannot roll back candidate artifacts while an asynchronous Quotex job is active.",
            )
            return
        target = self.cmb_qx_rollback_target.currentText().strip() if hasattr(self, "cmb_qx_rollback_target") else "v0000_baseline"
        if not target:
            return
        res = self.controller.rollback_quotex_candidate_policy(target)
        if not res.get("rolled_back"):
            QMessageBox.warning(
                self,
                "Candidate Rollback Blocked",
                str(res.get("error") or "Candidate compatibility verification failed."),
            )
            return
        if hasattr(self, "lbl_qx_worker_status"):
            self.lbl_qx_worker_status.setText(
                f"Rollback -> {target} [{res.get('restoration_mode', 'RESTORED')}] "
                f"(files={res.get('restored_files_count', 0)}, unavail={len(res.get('unavailable_components') or [])})."
            )
        self.refresh_evolution_dashboard()
        self.refresh_selected_symbol()

    def _on_run_evolution_clicked(self) -> None:
        if not hasattr(self.controller, "run_quotex_evolution"):
            return
        sub = self._task_coordinator.submit(
            "quotex_evolution_cycle",
            self.controller.run_quotex_evolution,
            use_neural=True,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Quotex Evolution Worker", str(sub.get("reason", "Job already running.")))

    def _on_run_autonomous_step_clicked(self) -> None:
        if not hasattr(self.controller, "run_quotex_autonomous_step"):
            return
        sub = self._task_coordinator.submit(
            "quotex_autonomous_step",
            self.controller.run_quotex_autonomous_step,
            step_budget=2,
            use_neural=True,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Quotex Autonomous Worker", str(sub.get("reason", "Job already running.")))

    def _on_run_discovery_clicked(self) -> None:
        if not hasattr(self.controller, "run_quotex_discovery"):
            return
        sub = self._task_coordinator.submit(
            "quotex_feature_discovery",
            self.controller.run_quotex_discovery,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
            require_genuine_data=True,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Quotex Discovery Worker", str(sub.get("reason", "Job already running.")))

    def _on_scan_inbox_clicked(self) -> None:
        if not hasattr(self.controller, "scan_quotex_inbox"):
            return
        tz = self.cmb_qx_source_tz.currentText() if hasattr(self, "cmb_qx_source_tz") else None
        attest = bool(self.chk_qx_attest_genuine.isChecked()) if hasattr(self, "chk_qx_attest_genuine") else False
        sub = self._task_coordinator.submit(
            "quotex_inbox_acquisition",
            self.controller.scan_quotex_inbox,
            attest_genuine_export=attest,
            source_timezone=tz,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Quotex Inbox Worker", str(sub.get("reason", "Job already running.")))

    def refresh_external_intelligence_view(self) -> None:
        """Render Stage 12 provider health, strict identity mapping, and cross-market predictive context."""
        if not hasattr(self, "table_qx_ext_providers") or not hasattr(self.controller, "get_quotex_external_context"):
            return
        try:
            struct = (self._last_analysis.get("structure") or {}) if isinstance(self._last_analysis, dict) else {}
            mom = self._num(struct.get("momentum_score"), 0.0) if isinstance(struct, dict) else 0.0
            c_dir = 1 if mom > 0.15 else (-1 if mom < -0.15 else 0)
            payload = self.controller.get_quotex_external_context(
                self.active_symbol,
                candle_direction=c_dir,
                candle_momentum=mom,
            )
        except Exception as exc:
            self.lbl_qx_ext_identity.setText(f"External Intelligence unavailable: {exc}")
            return

        if not isinstance(payload, dict):
            return
        caps = payload.get("capabilities") if isinstance(payload.get("capabilities"), dict) else {}
        ctx = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        ident = ctx.get("identity") if isinstance(ctx.get("identity"), dict) else {}
        macro = ctx.get("macro_and_currency_strength") if isinstance(ctx.get("macro_and_currency_strength"), dict) else {}
        crypto = ctx.get("crypto_orderflow_and_l2") if isinstance(ctx.get("crypto_orderflow_and_l2"), dict) else {}
        ev = ctx.get("economic_events") if isinstance(ctx.get("economic_events"), dict) else {}
        news = ctx.get("news_sentiment") if isinstance(ctx.get("news_sentiment"), dict) else {}

        id_cls = str(ident.get("identity_class", "UNKNOWN"))
        ext_cls = str(ident.get("external_identity_class", "NONE"))
        otc_iso = bool(ident.get("otc_isolated_context_only", True))
        freshness = str(ctx.get("overall_freshness", "OFFLINE_NO_DATA"))
        self.lbl_qx_ext_identity.setText(
            f"Quotex Identity: {ident.get('quotex_symbol', self.active_symbol)} [{id_cls}] -> "
            f"External Map: {ext_cls} ({ident.get('underlying_instrument') or 'PROPRIETARY'}) | "
            f"Proxy Price Substitution: BLOCKED | OTC Proxy Direction Isolated: {otc_iso} | "
            f"Freshness: {freshness}"
        )

        ccy_str = ", ".join(f"{k}:{v:+.2f}" for k, v in sorted((macro.get("currency_strength") or {}).items())) or "—"
        crypto_txt = (
            f"Basis={crypto.get('spot_perp_basis_bps')}bps | Funding={crypto.get('funding_rate')} | "
            f"SpotImb={crypto.get('spot_taker_imbalance'):+.2f} | L2_OBI5={crypto.get('l2_obi_top5')}"
            if crypto.get("applicable") and crypto.get("available")
            else ("ISOLATED_OTC" if otc_iso else "N/A")
        )
        ug_ctx = payload.get("unified_governance") if isinstance(payload.get("unified_governance"), dict) else {}
        ug_line = (
            f"\nGovernance: {ug_ctx.get('governance_version', '—')} | RiskGate={ug_ctx.get('risk_gate_status', '—')} "
            f"({ug_ctx.get('risk_gate_reason', '—')}) | ExecPerm={ug_ctx.get('execution_permitted', False)} | "
            f"DecLedger={ug_ctx.get('decision_ledger_total', 0)}"
            if ug_ctx else ""
        )
        self.lbl_qx_ext_summary.setText(
            f"Bias={self._num(ctx.get('directional_bias_score'), 0.0):+.3f} (Context Action={ctx.get('recommended_context_signal', 'HOLD')}, "
            f"Conf={self._num(ctx.get('context_confidence'), 0.0)*100:.0f}%, Unc={self._num(ctx.get('context_uncertainty'), 1.0)*100:.0f}%) | "
            f"Agreement vs Candles: {ctx.get('candle_vs_external_agreement', 'N/A')} | "
            f"Vol Regime: {ctx.get('volatility_context', 'UNKNOWN')} (VIX={macro.get('vix_level')})\n"
            f"Macro Event: {ev.get('macro_event_state', 'CALM')} (risk={self._num(ev.get('event_risk_score'), 0.0):.2f}, {ev.get('nearest_event_title') or 'None'}) | "
            f"News 24h={news.get('news_24h_count', 0)} (sent={self._num(news.get('news_24h_sentiment'), 0.0):+.2f})\n"
            f"Currency Strength: {ccy_str} | Crypto External: {crypto_txt}{ug_line}"
        )

        provs = caps.get("providers") if isinstance(caps.get("providers"), list) else []
        self.table_qx_ext_providers.setRowCount(len(provs))
        for r_idx, p in enumerate(provs):
            st_s = str(p.get("state", "UNKNOWN"))
            upd = str(p.get("cache_updated_utc") or "")[:19] or f"{self._num(p.get('latency_ms'), 0.0):.0f}ms"
            desc = str(p.get("last_error") or p.get("documented_capabilities") or "")
            vals = [
                str(p.get("provider", "")),
                str(p.get("category", "")),
                str(p.get("auth_type", "")),
                st_s,
                upd,
                desc,
            ]
            for c_idx, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c_idx == 3:
                    clr = (
                        "#22C55E" if st_s in ("HEALTHY", "CACHE_PRESENT", "CREDENTIAL_CONFIGURED")
                        else ("#F59E0B" if "UNCONFIGURED" in st_s else "#EF4444")
                    )
                    it.setForeground(QColor(clr))
                self.table_qx_ext_providers.setItem(r_idx, c_idx, it)

        notes: list[str] = []
        for s_note in ctx.get("supporting_context_notes") or []:
            notes.append(f"[SUPPORT] {s_note}")
        for c_note in ctx.get("caution_context_notes") or []:
            notes.append(f"[CAUTION] {c_note}")
        for f_note in ctx.get("provider_failures") or []:
            notes.append(f"[PROVIDER] {f_note}")
        self.txt_qx_ext_notes.setText(
            "\n".join(notes) if notes else "No external context cautions or provider failures active."
        )

        # Render Separated External Research Performance & Acquisition Coverage
        if hasattr(self, "table_qx_ext_units") and hasattr(self.controller, "get_external_public_research_telemetry"):
            try:
                ext_tel = self.controller.get_external_public_research_telemetry() or {}
            except Exception:
                ext_tel = {}
            micro = ext_tel.get("microstructure_availability") if isinstance(ext_tel.get("microstructure_availability"), dict) else {}
            if hasattr(self, "lbl_qx_ext_micro") and micro:
                mc = micro.get("EXTERNAL_CRYPTO") or {}
                mf = micro.get("EXTERNAL_FOREX") or {}
                c_sn = mc.get("live_l2_snapshots") or {}
                f_sn = mf.get("live_l2_and_tick_snapshots") or {}
                acc = micro.get("accumulation") or {}
                m_coll = ext_tel.get("microstructure_collector") if isinstance(ext_tel.get("microstructure_collector"), dict) else {}
                p_hlth = micro.get("provider_health") or {}
                p_str = (
                    f"C_L2:{p_hlth.get('CRYPTO_L2', '—')}|C_TR:{p_hlth.get('CRYPTO_TRADES', '—')}|"
                    f"C_POS:{p_hlth.get('CRYPTO_POSITIONING', '—')}|FX_L2:{p_hlth.get('FX_KRAKEN_L2', '—')}|"
                    f"QX_L2:{micro.get('quotex_l2_status', 'UNAVAILABLE')}"
                )
                last_ok_s = str(acc.get("last_successful_collection_utc") or acc.get("last_run_utc") or "NEVER")
                bo_s = str(acc.get("backoff_until_utc") or "NONE")
                self.lbl_qx_ext_micro.setText(
                    f"Microstructure [State={micro.get('freshness_state', 'UNAVAILABLE')} | Running={bool(m_coll.get('running', False))} | Paused={bool(acc.get('paused', False))} | "
                    f"LastOK={last_ok_s} | Backoff={bo_s} | Accum={acc.get('batches_collected', 0)} batches, span={acc.get('time_span_hours', 0.0)}h, Gaps={acc.get('missing_intervals', 0)}, Fails={acc.get('consecutive_failures', 0)}, PosMin1h={acc.get('positioning_1h_min_rows', 0)} (~{acc.get('estimated_days_to_train_window', '?')}d to TRAIN)]: "
                    f"ProviderHealth={p_str} | "
                    f"CRYPTO L2Snap={c_sn.get('count', 0)} (spr={c_sn.get('median_spread_bps')}bps, OBI5={c_sn.get('mean_obi_top5')}, age={c_sn.get('age_sec')}s) | "
                    f"FOREX KrakenL2={f_sn.get('count', 0)} (spr={f_sn.get('median_spread_bps')}bps, sess={f_sn.get('fx_session_state')}, age={f_sn.get('age_sec')}s)"
                )
            man = ext_tel.get("acquisition_manifest") if isinstance(ext_tel.get("acquisition_manifest"), dict) else {}
            r_st = ext_tel.get("research_state") if isinstance(ext_tel.get("research_state"), dict) else {}
            pol = ext_tel.get("active_policy") if isinstance(ext_tel.get("active_policy"), dict) else {}
            fx_cov = man.get("external_forex") if isinstance(man.get("external_forex"), dict) else {}
            cr_cov = man.get("external_crypto") if isinstance(man.get("external_crypto"), dict) else {}
            cr_n = sum(len(v) for v in cr_cov.values() if isinstance(v, dict)) if cr_cov else 0
            tsum = r_st.get("track_summaries") if isinstance(r_st.get("track_summaries"), dict) else {}
            cr_sum = tsum.get("EXTERNAL_CRYPTO") or {}
            fx_sum = tsum.get("EXTERNAL_FOREX") or {}
            u_map = r_st.get("units") if isinstance(r_st.get("units"), dict) else {}
            u_eval = [u for u in u_map.values() if isinstance(u, dict) and "holdout_accuracy_pct" in u]
            strong_u = max(u_eval, key=lambda x: float(x.get("holdout_accuracy_pct", 0.0))) if u_eval else None
            weak_u = min(u_eval, key=lambda x: float(x.get("holdout_accuracy_pct", 100.0))) if u_eval else None
            cand_ev = r_st.get("last_candidate_event") if isinstance(r_st.get("last_candidate_event"), dict) else {}
            cand_reasons = cand_ev.get("accept_reasons") or cand_ev.get("reject_reasons") or ([cand_ev.get("reason")] if cand_ev.get("reason") else [])
            cand_msg = (
                f"{cand_ev.get('mutation', '—')} on {cand_ev.get('target_unit', '—')} -> {cand_ev.get('status', '—')} "
                f"(WF d={self._num(cand_ev.get('wf_accuracy_delta_pp'), 0.0):+.2f}pp, HO d={self._num(cand_ev.get('holdout_accuracy_delta_pp'), 0.0):+.2f}pp"
                + (f"; {cand_reasons[0]}" if cand_reasons else "") + ")"
            ) if cand_ev.get("mutation") else str(cand_ev.get("status", "NONE"))
            strong_txt = (
                f"{strong_u.get('unit_id')} ({self._num(strong_u.get('holdout_accuracy_pct'), 0.0):.2f}%, n_eff={self._num(strong_u.get('effective_independent_n'), 0.0):.0f}, {self._num(strong_u.get('net_expectancy_bps'), 0.0):+.2f}bps)"
                if strong_u else "—"
            )
            weak_txt = (
                f"{weak_u.get('unit_id')} ({self._num(weak_u.get('holdout_accuracy_pct'), 0.0):.2f}%, {self._num(weak_u.get('net_expectancy_bps'), 0.0):+.2f}bps)"
                if weak_u else "—"
            )
            pil = r_st.get("pillars") if isinstance(r_st.get("pillars"), dict) else {}
            cr_rl = (pil.get("EXTERNAL_CRYPTO") or {}).get("rl_advisory") or {}
            fx_rl = (pil.get("EXTERNAL_FOREX") or {}).get("rl_advisory") or {}
            ug_sum = ext_tel.get("unified_governance_summary") if isinstance(ext_tel.get("unified_governance_summary"), dict) else (r_st.get("unified_governance_summary") or {})
            rg_snap = ext_tel.get("risk_governance_snapshot") if isinstance(ext_tel.get("risk_governance_snapshot"), dict) else (r_st.get("risk_governance_snapshot") or {})
            dl_sum = ext_tel.get("decision_ledger_summary") if isinstance(ext_tel.get("decision_ledger_summary"), dict) else (r_st.get("decision_ledger_summary") or {})
            dec_cnt_txt = ", ".join(f"{k}:{v}" for k, v in sorted((ug_sum.get("decision_counts") or {}).items())) or "—"
            self.lbl_qx_ext_research_summary.setText(
                f"EXTERNAL RESEARCH ONLY (NEVER MIXED WITH QUOTEX): Status={r_st.get('status', 'IDLE')} (Cycle #{r_st.get('cycle_count', 0)}) | "
                f"Policy={pol.get('version_id', 'ext_v3_0001_baseline')} | Gov={ext_tel.get('governance_version', '—')} | RiskGate={rg_snap.get('risk_gate_status', '—')} | ExecPerm={bool(ug_sum.get('execution_permitted', False))} (BLOCKED) | auto_promotion=False\n"
                f"Strongest Validated: {strong_txt} | Weakest: {weak_txt} | Candidate: {cand_msg}\n"
                f"Coverage & Pillars: FX={len(fx_cov)} series (Unsup={fx_sum.get('unsupervised_status', '—')}, RL={fx_sum.get('rl_advisory_status', '—')} cov={self._num(fx_rl.get('eval_coverage_pct'), 0.0):.0f}%) | "
                f"CRYPTO={cr_n} series (Unsup={cr_sum.get('unsupervised_status', '—')}, RL={cr_sum.get('rl_advisory_status', '—')} cov={self._num(cr_rl.get('eval_coverage_pct'), 0.0):.0f}%) | "
                f"DecLedger={dl_sum.get('total_records', 0)} [{dec_cnt_txt}]"
            )
            u_rows = sorted(u_map.values(), key=lambda x: str(x.get("unit_id", ""))) if u_map else []
            self.table_qx_ext_units.setRowCount(len(u_rows))
            for r_idx, u in enumerate(u_rows):
                dc = str(u.get("data_class", ""))
                p_trk = pil.get(dc) or {}
                unsup_s = (p_trk.get("unsupervised") or {}).get("status", "—")
                rl_blk = p_trk.get("rl_advisory") or {}
                rl_s = f"{rl_blk.get('status', '—')}({self._num(rl_blk.get('eval_coverage_pct'), 0.0):.0f}%)"
                has_ho = "holdout_accuracy_pct" in u
                dep_ci = u.get("dependence_aware_ci_95_pct") or u.get("wilson_ci_95_pct") or [0.0, 0.0]
                econ = u.get("economic_decision_holdout") if isinstance(u.get("economic_decision_holdout"), dict) else {}
                econ_txt = (
                    f"{self._num(econ.get('correct_calls_cost_eaten_pct'), 0.0):.1f}% / {self._num(econ.get('mean_expected_net_edge_bps'), 0.0):+.1f}bps"
                    if econ.get("available") else "—"
                )
                reg_map = u.get("regime_breakdown") if isinstance(u.get("regime_breakdown"), dict) else {}
                reg_valid = [(k, v) for k, v in reg_map.items() if isinstance(v, dict) and (v.get("resolved_directional") or 0) > 0 and v.get("directional_accuracy_pct") is not None]
                if reg_valid:
                    top_r = max(reg_valid, key=lambda kv: float(kv[1]["directional_accuracy_pct"]))
                    bot_r = min(reg_valid, key=lambda kv: float(kv[1]["directional_accuracy_pct"]))
                    reg_txt = f"{top_r[0]} {float(top_r[1]['directional_accuracy_pct']):.1f}% / {bot_r[0]} {float(bot_r[1]['directional_accuracy_pct']):.1f}%"
                else:
                    reg_txt = "—"
                brier_val = u.get("binary_brier", u.get("brier", 0.0))
                ug_col = (u.get("unified_decision_governance") or {}).get("unified_decision", "—")
                cols = [
                    str(u.get("unit_id", "")),
                    dc,
                    f"{u.get('bar_timeframe', '')} / {u.get('forecast_horizon_label', '')}",
                    f"{u.get('resolved_directional', 0)} ({self._num(u.get('effective_independent_n'), 0.0):.0f})" if has_ho else "0",
                    f"{self._num(u.get('holdout_accuracy_pct'), 0.0):.2f}% [{float(dep_ci[0]):.1f}-{float(dep_ci[1]):.1f}%]" if has_ho else "UNAVAIL",
                    f"{self._num(u.get('net_expectancy_bps'), 0.0):+.2f} / {self._num(u.get('net_expectancy_2x_bps'), 0.0):+.2f} bps" if has_ho else "—",
                    econ_txt if has_ho else "—",
                    f"{self._num(u.get('buy_accuracy_pct'), 0.0):.1f}% / {self._num(u.get('sell_accuracy_pct'), 0.0):.1f}%" if has_ho else "—",
                    f"{self._num(u.get('coverage_pct'), 0.0):.1f}% / {self._num(u.get('abstention_rate_pct'), 100.0 - self._num(u.get('coverage_pct'), 0.0)):.1f}%" if has_ho else "—",
                    f"{self._num(brier_val, 0.0):.4f} / {self._num(u.get('ece'), 0.0):.4f}" if has_ho else "—",
                    reg_txt,
                    f"Dec={ug_col} | {u.get('policy_version', '—')} | Unsup={unsup_s} | RL={rl_s}",
                ]
                for c_idx, val in enumerate(cols):
                    self.table_qx_ext_units.setItem(r_idx, c_idx, QTableWidgetItem(val))

            diag_lines: list[str] = []
            for u in u_rows:
                uid_s = str(u.get("unit_id", ""))
                econ_b = ((u.get("economic_decision_holdout") or {}).get("bucket_pcts")) or {}
                no_tr = ", ".join(
                    f"{k}={v:.1f}%" for k, v in sorted(econ_b.items(), key=lambda kv: -float(kv[1]))
                    if k not in ("PROFITABLE_OPPORTUNITY", "INCORRECT_PREDICTION") and float(v) >= 0.5
                )
                ew = u.get("expert_fusion_weights") or {}
                best_exp = u.get("best_expert_reliability") or {}
                best_e_txt = (
                    f"{best_exp.get('name')}(brier={best_exp.get('val_fit_brier')},N_eff_exp={self._num(u.get('effective_expert_count'), 0.0):.2f},base={self._num(u.get('base_pool_effective_expert_count'), 0.0):.2f})"
                    if best_exp.get("name")
                    else ", ".join(
                        f"{k}:{float(v.get('weight', 0.0)):.2f}"
                        for k, v in sorted(ew.items(), key=lambda kv: -float((kv[1] or {}).get("weight", 0.0)))[:3]
                    )
                )
                rnr = u.get("realistic_net_return_holdout") or {}
                alpha_act = len(u.get("active_orthogonal_specialists") or [])
                excl_n = len(u.get("excluded_experts") or [])
                mc_map = u.get("marginal_contributions") or {}
                orth_cands = [(k, v) for k, v in mc_map.items() if isinstance(v, dict) and v.get("pathway_type") == "INDEPENDENT_ALPHA"]
                spec_top = ""
                if orth_cands:
                    sk, sv = max(orth_cands, key=lambda kv: float(kv[1].get("loo_brier_delta", -1.0)))
                    spec_top = f"SpecTop={sk}(orth={self._num(sv.get('domain_orthogonality'), 0.0):.2f},loo={self._num(sv.get('loo_brier_delta'), 0.0):+.5f},st={sv.get('participation_status')})"
                rnr_txt = (
                    f"ExpNet={self._num(rnr.get('mean_expected_net_return_bps'), 0.0):+.2f}bps,DynCost={self._num(rnr.get('mean_dynamic_cost_bps'), 0.0):.2f}bps,Hz={rnr.get('horizon_suitability', '—')}"
                    if rnr.get("horizon_suitability") else ""
                )
                dc_u = str(u.get("data_class", ""))
                unsup_vs = ((pil.get(dc_u) or {}).get("unsupervised") or {}).get("vs_causal_regime_status", "—")
                cv = u.get("conviction_holdout") or {}
                cv_tiers = cv.get("tiers") or {}
                hc = cv_tiers.get("HIGH_CONVICTION") or {}
                lc = cv_tiers.get("LOW_CONVICTION") or {}
                cv_txt = (
                    f"Reg={cv.get('latest_regime', '—')}(conf={self._num(cv.get('latest_regime_confidence'), 0.0):.2f}) "
                    f"HC={hc.get('count', 0)}({self._num(hc.get('accuracy_pct'), 0.0):.1f}%/{self._num(hc.get('net_expectancy_bps'), 0.0):+.1f}bps,{hc.get('validation_tag', '—')}) "
                    f"LC={lc.get('count', 0)}({self._num(lc.get('accuracy_pct'), 0.0):.1f}%)"
                    if cv.get("available") else ""
                )
                if no_tr or best_e_txt or cv_txt or rnr_txt:
                    diag_lines.append(
                        f"[ALPHA/ECON/REGIME {uid_s}] {cv_txt} | Alpha={alpha_act}/8(excl={excl_n}) {spec_top} | {rnr_txt} | UnsupVsReg={unsup_vs} | NO_TRADE: {no_tr or '—'} | BestExp: {best_e_txt or '—'}"
                    )
                opp_ho = u.get("opportunity_intelligence_holdout") or {}
                lex = opp_ho.get("latest_decision_explanation") or {}
                if lex:
                    ci_l = lex.get("cal_net_ci_95_bps") or [0.0, 0.0]
                    diag_lines.append(
                        f"[OPP/EXPLAIN {uid_s}] Sig={lex.get('signal')}({self._num(lex.get('directional_probability'), 0.5)*100:.1f}%) "
                        f"Sel={lex.get('selected')} Cls={lex.get('opportunity_class')} Arch={lex.get('opportunity_archetype')} "
                        f"PRED_Raw={self._num(lex.get('predicted_raw_net_bps'), 0.0):+.2f}bps CAL_Net={self._num(lex.get('expected_net_move_bps'), 0.0):+.2f}bps "
                        f"CI95=[{self._num(ci_l[0], 0.0):+.1f},{self._num(ci_l[1], 0.0):+.1f}] Tail_n_eff={self._num(lex.get('cal_n_eff_group'), 0.0):.1f} "
                        f"Domain={lex.get('tail_domain_support', '—')} Extrap={lex.get('extrapolation_warning', False)}(dM={self._num(lex.get('mahalanobis_distance'), 0.0):.2f}) "
                        f"DirInt={lex.get('directional_integrity_status', '—')} Why={lex.get('economic_rejection_reason')}"
                    )
                rcm = u.get("realized_net_calibration_meta") or {}
                hc = rcm.get("holdout_comparison") or {}
                l_int = r_st.get("ledger_integrity_summary") or {}
                if rcm.get("fitted") and hc:
                    diag_lines.append(
                        f"[CAL/REALIZED {uid_s}] CalEval={rcm.get('independent_cal_eval_status', '—')}(n={rcm.get('cal_eval_rows', 0)},CF={rcm.get('cal_fit_rows', 0)},FB={rcm.get('fallback_applied', False)}) | "
                        f"REAL_Mean={self._num(hc.get('realized_mean_net_bps'), 0.0):+.2f}bps | "
                        f"ErrBias: Raw={self._num(hc.get('raw_bias_bps'), 0.0):+.2f}->{self._num(hc.get('cal_bias_bps'), 0.0):+.2f}bps | "
                        f"WC_Gap: {hc.get('raw_wc_topdec_gap_bps')}->{hc.get('cal_wc_topdec_gap_bps')}bps | "
                        f"Extrap={hc.get('extrapolated_rate_pct', 0.0)}% | Ledger={l_int.get('eligible_rows', 0)}/{l_int.get('total_rows', 0)}"
                    )
                ug = u.get("unified_decision_governance") or {}
                if ug:
                    pis = ug.get("pillar_integration_summary") or {}
                    p_uns = pis.get("unsupervised") or {}
                    p_rl = pis.get("reinforcement_learning") or {}
                    diag_lines.append(
                        f"[UNIFIED/GOV {uid_s}] TS={ug.get('observation_timestamp') or '—'} Dec={ug.get('unified_decision')} "
                        f"RiskGate={ug.get('risk_gate_status') or (ug.get('risk_governance_gate') or {}).get('risk_gate_status', '—')} "
                        f"ExecPerm={ug.get('execution_permitted', False)} ExtrapBlk={ug.get('extrapolation_blocked_ho', 0)} "
                        f"FB={ug.get('calibration_fallback_applied', False)} ActiveCollapsed={ug.get('active_collapsed_regime', False)} "
                        f"RegWarn={ug.get('regime_collapse_warning', False)} "
                        f"Pillars=UNS:{p_uns.get('status')}(w={p_uns.get('alpha_weight')})|RL:{p_rl.get('status')}(adv={p_rl.get('advisory_only')}) "
                        f"Align={pis.get('pillar_agreement_status')} Why={ug.get('unified_reason')}"
                    )
            oi_sum = ext_tel.get("outcome_intelligence_summary") if isinstance(ext_tel.get("outcome_intelligence_summary"), dict) else (r_st.get("outcome_intelligence_summary") or {})
            if oi_sum:
                lc = oi_sum.get("link_status_counts") or {}
                ae = oi_sum.get("abstention_evaluation") or {}
                pq = oi_sum.get("prediction_quality") or {}
                tp = oi_sum.get("three_pillar_feedback") or {}
                sp_fb = tp.get("supervised") or {}
                un_fb = tp.get("unsupervised") or {}
                rl_fb = tp.get("reinforcement_learning") or {}
                dq = oi_sum.get("data_quality_impact") or {}
                diag_lines.append(
                    f"[OUTCOME/LINK {oi_sum.get('outcome_intelligence_version', 'STAGE30')}] "
                    f"Dec={oi_sum.get('decisions_total', 0)} Resolved={lc.get('RESOLVED', 0)} Pending={lc.get('PENDING_HORIZON', 0)} Unres={lc.get('UNRESOLVED_MISSING_OUTCOME', 0)} | "
                    f"HypAbst(HYPOTHETICAL — NOT EXECUTION P&L): Saved={ae.get('saved_loss_count', 0)}({self._num(ae.get('hypothetical_saved_loss_bps_total'), 0.0):.1f}bps) "
                    f"Missed={ae.get('missed_opportunity_count', 0)}({self._num(ae.get('hypothetical_missed_regret_bps_total'), 0.0):.1f}bps) "
                    f"Prec={ae.get('abstention_saved_loss_precision_pct')}% | "
                    f"PredQ(n={pq.get('unique_resolved_observations', 0)}): Acc={pq.get('accuracy_pct')}% CalBias={pq.get('cal_bias_bps')}bps | "
                    f"DQ(dups={dq.get('outcome_duplicates_skipped', 0)},synth={dq.get('outcome_synthetic_rejected', 0)},gaps={dq.get('collector_missing_intervals', 0)})"
                )
                diag_lines.append(
                    f"[PILLAR/FB] SUP:rows={sp_fb.get('eligible_resolved_rows', 0)},ready={sp_fb.get('ready_for_research_dataset', False)},auto_retrain=False | "
                    f"UNS:regimes={un_fb.get('observed_regimes_count', 0)},w={un_fb.get('cluster_alpha_weight', 0.0)},warn={un_fb.get('regime_collapse_warning_units', [])} | "
                    f"RL:adv={rl_fb.get('advisory_only', True)},execAuth={rl_fb.get('execution_authority', False)},netHypAbst={self._num(rl_fb.get('net_hypothetical_abstention_value_bps'), 0.0):+.1f}bps"
                )
                reg_out = oi_sum.get("regime_outcomes") or {}
                if reg_out:
                    reg_parts = [
                        f"{rk}:n={rv.get('resolved_count', 0)},acc={rv.get('accuracy_pct')}%,net={rv.get('mean_actual_net_bps')}bps"
                        for rk, rv in sorted(reg_out.items())[:6]
                    ]
                    diag_lines.append("[REGIME/OUTCOME] " + " | ".join(reg_parts))
            if diag_lines:
                self.txt_qx_ext_notes.setText("\n".join(notes + diag_lines))

    def _on_collect_micro_tick_clicked(self) -> None:
        if not hasattr(self.controller, "run_microstructure_tick_now"):
            return
        sub = self._task_coordinator.submit("microstructure_tick", self.controller.run_microstructure_tick_now, min_interval_sec=60.0)
        if not sub.get("submitted"):
            QMessageBox.information(self, "Microstructure Collector", str(sub.get("reason", "Tick already running.")))

    def _on_start_micro_collector_clicked(self) -> None:
        if hasattr(self.controller, "start_microstructure_collector"):
            self.controller.start_microstructure_collector(interval_sec=300.0)
            self.refresh_external_intelligence_view()

    def _on_pause_micro_collector_clicked(self) -> None:
        if hasattr(self.controller, "pause_microstructure_collector"):
            self.controller.pause_microstructure_collector()
            self.refresh_external_intelligence_view()

    def _on_resume_micro_collector_clicked(self) -> None:
        if hasattr(self.controller, "resume_microstructure_collector"):
            self.controller.resume_microstructure_collector()
            self.refresh_external_intelligence_view()

    def _on_stop_micro_collector_clicked(self) -> None:
        if hasattr(self.controller, "stop_microstructure_collector"):
            self.controller.stop_microstructure_collector()
            self.refresh_external_intelligence_view()

    def _on_evaluate_outcomes_clicked(self) -> None:
        if not hasattr(self.controller, "evaluate_external_outcome_intelligence"):
            return
        sub = self._task_coordinator.submit("outcome_intelligence_eval", self.controller.evaluate_external_outcome_intelligence)
        if not sub.get("submitted"):
            QMessageBox.information(self, "Outcome Intelligence", str(sub.get("reason", "Evaluation already running.")))

    def _on_run_external_research_clicked(self) -> None:
        if not hasattr(self.controller, "run_external_public_research"):
            return
        sub = self._task_coordinator.submit(
            "external_public_research",
            self.controller.run_external_public_research,
            acquire_first=True,
            incremental=True,
            use_neural=bool(getattr(settings, "ENABLE_NEURAL_SHADOW", False)),
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "External Public Research", str(sub.get("reason", "Job already running.")))

    def _on_refresh_external_clicked(self) -> None:
        if not hasattr(self.controller, "refresh_quotex_external_intelligence"):
            return
        sub = self._task_coordinator.submit(
            "quotex_external_refresh",
            self.controller.refresh_quotex_external_intelligence,
            symbol=self.active_symbol,
            refresh_fx_quote=True,
            refresh_crypto_l2=False,
            refresh_macro_news_cal=False,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "External Provider Refresh", str(sub.get("reason", "Job already running.")))

    def refresh_fusion_view(self, analysis_result: dict[str, Any] | None = None) -> None:
        """Render Stage 14 Predictive Fusion matrix, calibrated probabilities, observed accuracy CI, and worker status."""
        if not hasattr(self, "table_qx_fusion_experts"):
            return
        res = analysis_result if isinstance(analysis_result, dict) else (self._last_analysis if isinstance(self._last_analysis, dict) else {})
        fusion = res.get("fusion_intelligence") if isinstance(res.get("fusion_intelligence"), dict) else {}
        cal = res.get("calibration_info") if isinstance(res.get("calibration_info"), dict) else {}
        mh = res.get("multi_horizon") if isinstance(res.get("multi_horizon"), dict) else {}
        mh_intel = mh.get("horizon_intelligence") if isinstance(mh.get("horizon_intelligence"), dict) else {}
        pred_sub = res.get("prediction") if isinstance(res.get("prediction"), dict) else (res.get("quotex_prediction") if isinstance(res.get("quotex_prediction"), dict) else {})
        w_stat = self._task_coordinator.get_status() if hasattr(self, "_task_coordinator") else {}

        # Fallback read from controller telemetry when no symbol prediction ran yet
        tel: dict[str, Any] = {}
        if hasattr(self.controller, "get_quotex_fusion_snapshot"):
            try:
                snap = self.controller.get_quotex_fusion_snapshot(None)
                tel = snap.get("telemetry") if isinstance(snap.get("telemetry"), dict) else {}
            except Exception:
                tel = {}

        if not fusion and not res.get("has_imported_data"):
            tot_f = int(tel.get("total_fusions", 0) or 0)
            cov_p = self._num(tel.get("directional_coverage_pct"), 0.0)
            abs_p = self._num(tel.get("abstention_rate_pct"), 0.0)
            self.lbl_qx_fusion_banner.setText(
                f"Predictive Fusion Ready ({self.active_symbol}) | No imported data active for selection | Prior Fusions: {tot_f}"
            )
            self.lbl_qx_fusion_summary.setText(
                f"Coverage={cov_p:.1f}% | Abstention Rate={abs_p:.1f}% | Workers Active={w_stat.get('active_count', 0)} (Done={w_stat.get('completed_count', 0)}) | Click 'Analyze / Predict Selected' or 'Run Fusion Analysis (Async)'."
            )
            self.table_qx_fusion_experts.setRowCount(0)
            self.table_qx_fusion_conflicts.setRowCount(0)
            return

        bias_s = str(res.get("authoritative_signal") or res.get("signal") or pred_sub.get("signal") or (res.get("analytical_outlook") or {}).get("bias") or "NO_TRADE")
        cat = str(fusion.get("decision_category", "DIRECTIONALLY_PROMISING"))
        cal_rel = bool(cal.get("calibration_reliable", False))
        cal_src = str(cal.get("calibration_source", "CONSERVATIVE_BASELINE"))
        cal_n = int(cal.get("calibration_sample_n", 0) or 0)
        obs_n = int(cal.get("observed_sample_n", cal_n) or 0)
        raw_b = self._num(cal.get("raw_model_buy_prob"), pred_sub.get("raw_buy_probability", 0.5)) * 100.0
        cal_b = self._num(cal.get("calibrated_buy_prob"), pred_sub.get("buy_probability", 0.5)) * 100.0
        cal_unc = self._num(cal.get("calibration_uncertainty"), pred_sub.get("calibration_uncertainty", 1.0))
        obs_acc = cal.get("observed_directional_accuracy_pct")
        raw_ci = cal.get("accuracy_ci_95_pct")
        ci_disp = (
            f"[{self._num(raw_ci[0], 0.0):.2f}%, {self._num(raw_ci[1], 0.0):.2f}%]"
            if isinstance(raw_ci, (list, tuple)) and len(raw_ci) == 2
            else "UNAVAILABLE (n=0)"
        )
        obs_acc_s = f"{self._num(obs_acc, 0.0):.1f}%" if obs_acc is not None else "UNAVAILABLE"
        drift_flag = bool((fusion.get("calibration_drift") or {}).get("calibration_drift_detected") or cal.get("calibration_drift_detected"))
        mon_gov = bool(fusion.get("monitoring_governed", res.get("monitoring_governed", False)))

        self.lbl_qx_fusion_banner.setText(
            f"Fused Prediction: {bias_s} [{cat}] | MonGov={mon_gov} | Calibrated Reliable: {cal_rel} (n={cal_n}, {cal_src}) | Drift: {drift_flag} | CalUnc={cal_unc:.2f}"
        )

        eq_b = fusion.get("equal_weight_baseline") if isinstance(fusion.get("equal_weight_baseline"), dict) else {}
        eq_p = self._num(eq_b.get("equal_weight_p_up"), 0.5) * 100.0
        eq_del = self._num(eq_b.get("fusion_vs_equal_delta"), 0.0) * 100.0
        hz_pat = str(mh_intel.get("horizon_relationship_pattern", mh.get("horizon_consistency", "SINGLE_HORIZON")))
        opt_hz = str(res.get("recommended_optimal_horizon") or mh.get("recommended_optimal_horizon") or self.active_horizon)
        ov_eq = mh_intel.get("overlap_equivalent_independent_obs", "N/A")
        cov_t_val = tel.get("directional_coverage_pct")
        abs_t_val = tel.get("abstention_rate_pct")
        cov_t_s = f"{self._num(cov_t_val, 0.0):.1f}%" if int(tel.get("total_fusions", 0) or 0) > 0 else "UNAVAILABLE"
        abs_t_s = f"{self._num(abs_t_val, 0.0):.1f}%" if int(tel.get("total_fusions", 0) or 0) > 0 else "UNAVAILABLE"
        self.lbl_qx_fusion_summary.setText(
            f"Equal-Weight P(UP)={eq_p:.1f}% (Fusion Delta={eq_del:+.2f}pp) | Raw P(UP)={raw_b:.1f}% -> Cal P(UP)={cal_b:.1f}% | "
            f"Obs Acc={obs_acc_s} (Obs Acc 95% Wilson CI={ci_disp}, n={obs_n})\n"
            f"Recommended Horizon: {opt_hz} | Cross-Horizon: {hz_pat} (Overlap-Adj Indep={ov_eq}) | "
            f"System Coverage={cov_t_s} / Abstention={abs_t_s} | Workers Active={w_stat.get('active_count', 0)}"
        )

        exp_expl = fusion.get("grounded_explanation") if isinstance(fusion.get("grounded_explanation"), dict) else {}
        rows_exp = list(exp_expl.get("active_expert_contributions") or []) + list(exp_expl.get("inactive_or_unavailable_experts") or [])
        self.table_qx_fusion_experts.setRowCount(len(rows_exp))
        for r_idx, row in enumerate(rows_exp):
            p_raw = row.get("probability") if "probability" in row else row.get("p_up")
            is_act = (p_raw is not None) and (str(row.get("availability_status", "ACTIVE")) == "ACTIVE")
            unc_row = self._num(row.get("uncertainty"), 1.0)
            vals = [
                str(row.get("expert", "")),
                str(row.get("direction", "UNAVAILABLE")),
                f"{self._num(p_raw, 0.5)*100:.1f}%" if p_raw is not None else "—",
                f"{self._num(row.get('confidence'), 0.0)*100:.0f}% (U={unc_row:.2f})" if is_act else f"— (U={unc_row:.2f})",
                f"{self._num(row.get('effective_weight'), 0.0):.2f} ({self._num(row.get('weight_share_pct'), 0.0):.1f}%)" if is_act else "0.00",
                f"{row.get('reliability_status', 'UNAVAILABLE')} [{row.get('calibration_status', 'UNAVAILABLE')}] (n={row.get('n_effective_independent', 0)})",
                f"[{row.get('data_provenance', 'UNAVAILABLE')}] {row.get('rationale', '')}",
            ]
            for c_idx, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c_idx == 1:
                    it.setForeground(QColor("#22C55E" if v == "BUY" else ("#EF4444" if v == "SELL" else "#94A3B8")))
                self.table_qx_fusion_experts.setItem(r_idx, c_idx, it)

        c_rep = fusion.get("contradiction_report") if isinstance(fusion.get("contradiction_report"), dict) else {}
        conflicts = list(c_rep.get("conflicts") or [])
        if not conflicts:
            self.table_qx_fusion_conflicts.setRowCount(1)
            for c_idx, v in enumerate([
                "ALL_8_CHANNELS",
                str(c_rep.get("overall_severity", "NONE")),
                f"Agreement={self._num(c_rep.get('agreement_score'), 1.0):.2f}; BenignSpreadOnly={bool(c_rep.get('benign_confidence_spread_only', False))}",
            ]):
                self.table_qx_fusion_conflicts.setItem(0, c_idx, QTableWidgetItem(v))
        else:
            self.table_qx_fusion_conflicts.setRowCount(len(conflicts))
            for r_idx, cf in enumerate(conflicts):
                sev = str(cf.get("severity", "LOW"))
                for c_idx, v in enumerate([str(cf.get("channel", "")), sev, str(cf.get("description", ""))]):
                    it = QTableWidgetItem(v)
                    if c_idx == 1:
                        it.setForeground(QColor("#EF4444" if sev in ("CRITICAL", "HIGH") else ("#F59E0B" if sev == "MODERATE" else "#94A3B8")))
                    self.table_qx_fusion_conflicts.setItem(r_idx, c_idx, it)

        rationale_lines = [
            f"Decision Rationale: {fusion.get('decision_rationale', '')}",
            f"Supporting Experts: {', '.join(exp_expl.get('supporting_experts') or []) or 'NONE'}",
            f"Contradicting Experts: {', '.join(exp_expl.get('contradictory_experts') or []) or 'NONE'}",
            f"Provenance={exp_expl.get('data_provenance', 'UNKNOWN')} | ExternalFreshness={exp_expl.get('external_context_freshness', 'UNAVAILABLE')} (DirUsed={exp_expl.get('external_context_used_directionally', False)})",
        ]
        if exp_expl.get("abstention_reasons"):
            rationale_lines.append("Abstention Trace: " + " | ".join(str(x) for x in exp_expl["abstention_reasons"]))
        self.txt_qx_fusion_explanation.setText("\n".join(rationale_lines))

    def _on_run_fusion_clicked(self) -> None:
        if not hasattr(self.controller, "run_quotex_fusion_analysis"):
            return
        sub = self._task_coordinator.submit(
            "quotex_fusion_analysis",
            self.controller.run_quotex_fusion_analysis,
            symbol=self.active_symbol,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
        )
        if not sub.get("submitted"):
            QMessageBox.information(self, "Predictive Fusion Worker", str(sub.get("reason", "Job already running.")))
