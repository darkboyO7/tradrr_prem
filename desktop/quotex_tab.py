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

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from desktop.chart_widget import LiveCandlestickChartWidget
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
        self._setup_ui()
        self.refresh_workspace()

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
        self.cmb_qx_tf.addItems(["1m", "5m", "15m", "1h", "4h", "1d"])
        self.cmb_qx_tf.setCurrentText(self.active_timeframe)
        self.cmb_qx_tf.currentTextChanged.connect(self._on_tf_changed)
        c_lay.addWidget(self.cmb_qx_tf)

        c_lay.addWidget(QLabel("Horizon:"))
        self.cmb_qx_horizon = QComboBox()
        self.cmb_qx_horizon.addItems(["5m", "15m", "1h", "4h", "1d"])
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

        self.btn_run_analysis = QPushButton("Run JARVIS Analysis")
        self.btn_run_analysis.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.btn_run_analysis.setStyleSheet(
            "QPushButton { background-color: #064E3B; color: #D1FAE5; border: 1px solid #10B981; "
            "border-radius: 4px; padding: 5px 12px; }"
            "QPushButton:hover { background-color: #059669; color: #FFFFFF; }"
        )
        self.btn_run_analysis.clicked.connect(self.run_analysis)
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
        self.txt_qx_reasoning.setMaximumHeight(110)
        self.txt_qx_reasoning.setFont(QFont("Consolas", 9))
        self.txt_qx_reasoning.setStyleSheet(
            "background-color: #090909; color: #CBD5E1; border: 1px solid #2B2B2B; border-radius: 4px;"
        )
        self.txt_qx_reasoning.setText("Import historical Quotex CSV/JSON candles and click 'Run JARVIS Analysis'.")
        a_lay.addWidget(self.txt_qx_reasoning)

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

        self.table_qx_prediction_history = QTableWidget(0, 8)
        self.table_qx_prediction_history.setHorizontalHeaderLabels([
            "Timestamp (UTC)", "Symbol", "TF", "Horizon", "Research Bias", "Execution Action", "Conf / Uncert", "Provenance"
        ])
        self.table_qx_prediction_history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table_qx_prediction_history.horizontalHeader().setStretchLastSection(True)
        self.table_qx_prediction_history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tp_lay.addWidget(self.table_qx_prediction_history)
        self.qx_subtabs.addTab(tab_pred_hist, "  Prediction History  ")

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
            self.run_analysis()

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
            f"Import Quotex Historical CSV / JSON for {self.active_symbol} ({self.active_timeframe})",
            "",
            "Market Data Files (*.csv *.json);;All Files (*)",
        )
        if not path_str:
            return
        try:
            rec = self.import_file(path_str, self.active_symbol, self.active_timeframe)
            QMessageBox.information(
                self,
                "Quotex Import Complete",
                f"Symbol: {rec.get('canonical_symbol')} ({rec.get('timeframe')})\n"
                f"Status: {rec.get('status')}\n"
                f"Imported Bars: {rec.get('imported_count')} (Total Stored: {rec.get('total_stored')})\n"
                f"Duplicates: {rec.get('duplicate_count')} | Gaps: {rec.get('gap_count')} | Row Errors: {rec.get('error_count')}\n"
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
    ) -> dict[str, Any]:
        """Import CSV/JSON into the compliant Quotex store and refresh workspace state."""
        sym = symbol or self.active_symbol
        tf = timeframe or self.active_timeframe
        rec = self.controller.import_quotex_file(
            file_path=str(file_path),
            symbol=sym,
            timeframe=tf,
            skip_invalid_rows=skip_invalid_rows,
        )
        self.active_symbol = rec.get("canonical_symbol", sym)
        self.active_timeframe = rec.get("timeframe", tf)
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

    def refresh_workspace(self) -> None:
        self.refresh_catalog()
        self.refresh_selected_symbol()
        self.refresh_import_history()
        self.refresh_prediction_history()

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
            self.lbl_qx_mode_badge.setText("MODE: IMPORTED HISTORICAL (READ-ONLY)")
            self.lbl_qx_mode_badge.setStyleSheet(
                "background-color: #0C4A6E; color: #38BDF8; border: 1px solid #0284C7; border-radius: 4px; padding: 3px 8px;"
            )
            vol_note = "Real Volume Included" if detail.get("has_volume") else "No Volume in Export (Zero-Volume Rendered Honestly)"
            self.lbl_qx_provenance.setStyleSheet(
                "background-color: #0F172A; color: #BAE6FD; border: 1px solid #0284C7; border-radius: 6px; padding: 8px;"
            )
            self.lbl_qx_provenance.setText(
                f"IMPORTED HISTORICAL DATA (NON-LIVE, NO PROXY)  •  {canon} [{self.active_timeframe}]  •  "
                f"Bars: {len(candles)}  •  Range: {detail.get('min_timestamp_utc', '—')[:19]} → "
                f"{detail.get('max_timestamp_utc', '—')[:19]} UTC  •  Gaps: {detail.get('gap_count', 0)}  •  "
                f"{vol_note}  •  Execution: QUARANTINED"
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

        # Auto-run quantitative analysis when imported data is present, else reset cards honestly
        if has_data:
            self.run_analysis()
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

    @staticmethod
    def _num(val: Any, default: float = 0.0) -> float:
        try:
            if isinstance(val, bool) or val is None:
                return default
            return float(val)
        except (TypeError, ValueError):
            return default

    def run_analysis(self) -> dict[str, Any]:
        """Run full quantitative analysis + prediction/uncertainty strictly on imported Quotex bars."""
        raw_res = self.controller.analyze_quotex_imported(
            symbol=self.active_symbol,
            timeframe=self.active_timeframe,
            horizon=self.active_horizon,
        )
        res = raw_res if isinstance(raw_res, dict) else {}
        self._last_analysis = res
        if not res.get("has_imported_data"):
            self.lbl_qx_outlook.setText("Bias: NO-TRADE / QUOTEX DATA UNAVAILABLE | Confidence: 0%")
            self.txt_qx_reasoning.setText(str(res.get("message", "No imported data available for selected instrument.")))
            return res

        outlook = res.get("analytical_outlook") if isinstance(res.get("analytical_outlook"), dict) else {}
        unc = res.get("uncertainty") if isinstance(res.get("uncertainty"), dict) else {}
        ind = res.get("indicators") if isinstance(res.get("indicators"), dict) else {}
        struct = res.get("structure") if isinstance(res.get("structure"), dict) else {}
        reg = res.get("regime") if isinstance(res.get("regime"), dict) else {}
        probs = unc.get("probabilities") if isinstance(unc.get("probabilities"), dict) else {}

        self.lbl_qx_outlook.setText(
            f"Research Bias: {outlook.get('bias', 'NEUTRAL')} ({int(self._num(outlook.get('confidence_pct'), 0))}% str)  |  "
            f"Actionable Execution: DISABLED (NO-TRADE)\n"
            f"P(UP): {self._num(probs.get('buy_pct'), 0.0):.1f}%  |  P(FLAT): {self._num(probs.get('neutral_pct'), 100.0):.1f}%  |  "
            f"P(DOWN): {self._num(probs.get('sell_pct'), 0.0):.1f}%  |  Uncertainty: {unc.get('level', 'HIGH')} ({self._num(unc.get('score'), 1.0):.2f})"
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
            f"Regime: {reg.get('regime', reg.get('regime_code', 'UNKNOWN'))} (Conf: {self._num(reg.get('confidence'), 0.0)*100:.0f}%)\n"
            f"Support: {self._num(struct.get('support_level'), 0.0):.5f}  |  Resistance: {self._num(struct.get('resistance_level'), 0.0):.5f}  |  "
            f"Structure Score: {self._num(struct.get('trend_structure_score'), 0.0):.2f}"
        )
        self.lbl_qx_ml_status.setText(
            f"ML Model: {res.get('ml_model_status', 'UNAVAILABLE (Statistical/Technical Analysis Only)')}\n"
            f"Provenance: {res.get('data_provenance_label', 'IMPORTED CSV/JSON')} | "
            f"Bars: {int(self._num(res.get('bar_count'), 0))} | Quarantine: ENFORCED"
        )
        raw_bullets = res.get("why_bullets", [])
        bullets = raw_bullets if isinstance(raw_bullets, list) else []
        self.txt_qx_reasoning.setText("\n".join(f"• {b}" for b in bullets) if bullets else "Analysis completed.")
        self.refresh_prediction_history()
        return res

    def refresh_prediction_history(self) -> None:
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
                str(rec.get("provenance", "IMPORTED_HISTORICAL")),
            ]
            for c_idx, val in enumerate(cols):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, rec)
                if c_idx == 7:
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
