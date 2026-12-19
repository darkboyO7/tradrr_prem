"""Tradrr Forex Trading & Paper Ecosystem Desktop Workspace.

Provides a unified, professional 7-subtab Forex trading and analysis environment:
1. Forex Overview & Live Watchlist (Sessions clock, 30-pair live quotes, pip spreads)
2. Live Candlestick Charts & Technical Indicators (EMA, BB, RSI, MACD, Pivots)
3. Deep Pair Analysis & Model Signals (Directional signals, confidence, SL/TP, regimes, explainability)
4. Multi-Pair Market Scanner (Ranked opportunities across categories)
5. Simulated Forex Paper Trading (Virtual capital, lot sizing, margin calculator, open positions)
6. Autonomous Learning & Governance (Prediction tracking, win rate %, model safety)
7. Multi-Provider Credentials & Health (Kraken, ECB, TradingView, OANDA, AlphaVantage)
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from desktop.chart_widget import LiveCandlestickChartWidget
from desktop.service_controller import DesktopServiceController
from forex.registry import ForexRegistry

logger = logging.getLogger("desktop.forex_tab")


class ForexWorkerThread(QThread):
    """Background worker for non-blocking Forex data operations."""

    finished_with_result = Signal(str, object)
    failed = Signal(str, str)

    def __init__(self, action: str, func, *args, **kwargs) -> None:
        super().__init__()
        self.action = action
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        if self._cancelled:
            return
        try:
            res = self.func(*self.args, **self.kwargs)
            if self._cancelled:
                return
            self.finished_with_result.emit(self.action, res)
        except Exception as exc:
            if self._cancelled:
                return
            logger.error("Error in Forex background thread (%s): %s", self.action, exc)
            self.failed.emit(self.action, str(exc))


class ForexEcosystemWidget(QWidget):
    """Complete, self-contained desktop UI for Tradrr Forex trading ecosystem."""

    def __init__(self, controller: DesktopServiceController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.active_pair: str = "EURUSD"
        self.active_timeframe: str = "5m"
        self.active_horizon: str = "1h"
        self._active_worker: ForexWorkerThread | None = None
        self._scan_worker: ForexWorkerThread | None = None

        self._init_ui()

    def _init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # 1. Global Header Bar: Session Clock, Market Open Status, Feed Latency
        header_frame = self._build_header_bar()
        main_layout.addWidget(header_frame)

        # 2. Main 7-Subtab Container
        self.subtabs = QTabWidget()
        self.subtabs.setUsesScrollButtons(True)
        if self.subtabs.tabBar() is not None:
            self.subtabs.tabBar().setUsesScrollButtons(True)
        self.subtabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #1B1B1B; background: #141414; border-radius: 6px; } "
            "QTabBar::tab { background: #1B1B1B; color: #A0A0A0; font-weight: bold; font-size: 11px; padding: 7px 14px; margin-right: 3px; border-top-left-radius: 4px; border-top-right-radius: 4px; } "
            "QTabBar::tab:selected { background: #3987FF; color: #FFFFFF; } "
            "QTabBar::tab:hover:!selected { background: #2B2B2B; color: #F5F5F5; }"
        )

        # Build Subtabs
        self.tab_overview = QWidget()
        self.tab_charts = QWidget()
        self.tab_signals = QWidget()
        self.tab_scanner = QWidget()
        self.tab_paper = QWidget()
        self.tab_learning = QWidget()
        self.tab_providers = QWidget()

        self._build_overview_subtab(self.tab_overview)
        self._build_charts_subtab(self.tab_charts)
        self._build_signals_subtab(self.tab_signals)
        self._build_scanner_subtab(self.tab_scanner)
        self._build_paper_subtab(self.tab_paper)
        self._build_learning_subtab(self.tab_learning)
        self._build_providers_subtab(self.tab_providers)

        self.subtabs.addTab(self.tab_overview, "  1. Overview & Watchlist  ")
        self.subtabs.addTab(self.tab_charts, "  2. Live Charts & Indicators  ")
        self.subtabs.addTab(self.tab_signals, "  3. Signals & Analysis  ")
        self.subtabs.addTab(self.tab_scanner, "  4. Market Scanner  ")
        self.subtabs.addTab(self.tab_paper, "  5. Paper Trading (Simulated)  ")
        self.subtabs.addTab(self.tab_learning, "  6. Continuous Learning  ")
        self.subtabs.addTab(self.tab_providers, "  7. Feeds & Credentials  ")

        self.subtabs.currentChanged.connect(self._on_subtab_changed)
        main_layout.addWidget(self.subtabs)

        # Initial trigger
        QTimer.singleShot(200, self.refresh_overview)

    # =========================================================================
    # HEADER BAR (Sessions Clock, Market Status, Feed Ping)
    # =========================================================================

    def _build_header_bar(self) -> QFrame:
        frame = QFrame()
        frame.setStyleSheet("background-color: #141414; border: 1px solid #1B1B1B; border-radius: 6px;")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(12)

        # Title & Market Badge
        title_box = QVBoxLayout()
        title_lbl = QLabel("FOREX TRADING ECOSYSTEM")
        title_lbl.setStyleSheet("color: #55A9FF; font-weight: bold; font-size: 13px; letter-spacing: 1px;")
        self.lbl_market_status = QLabel("● SESSION OPEN (24/5)")
        self.lbl_market_status.setStyleSheet("color: #22C55E; font-weight: bold; font-size: 11px;")
        title_box.addWidget(title_lbl)
        title_box.addWidget(self.lbl_market_status)
        layout.addLayout(title_box)

        layout.addSpacing(16)

        # Global Session Badges (Sydney, Tokyo, London, New York)
        sess_box = QVBoxLayout()
        sess_title = QLabel("GLOBAL INTERBANK SESSIONS (UTC):")
        sess_title.setStyleSheet("color: #707070; font-size: 9px; font-weight: bold;")
        sess_box.addWidget(sess_title)

        sess_row = QHBoxLayout()
        sess_row.setSpacing(6)
        self.pill_sydney = self._create_session_pill("Sydney (21-06)")
        self.pill_tokyo = self._create_session_pill("Tokyo (00-09)")
        self.pill_london = self._create_session_pill("London (07-16)")
        self.pill_newyork = self._create_session_pill("New York (12-21)")
        sess_row.addWidget(self.pill_sydney)
        sess_row.addWidget(self.pill_tokyo)
        sess_row.addWidget(self.pill_london)
        sess_row.addWidget(self.pill_newyork)
        sess_box.addLayout(sess_row)
        layout.addLayout(sess_box)

        layout.addSpacing(16)

        # Overlap Liquidity Badge
        self.lbl_overlap = QLabel("LONDON / NY OVERLAP (Peak Liquidity)")
        self.lbl_overlap.setStyleSheet(
            "background-color: #1B1B1B; color: #D6A84B; font-size: 10px; font-weight: bold; padding: 4px 8px; border-radius: 4px; border: 1px solid #2B2B2B;"
        )
        layout.addWidget(self.lbl_overlap)

        layout.addStretch()

        # Primary Feed & Latency
        feed_box = QVBoxLayout()
        feed_box.setAlignment(Qt.AlignRight)
        self.lbl_primary_feed = QLabel("Feed: KRAKEN_FX_DIRECT")
        self.lbl_primary_feed.setStyleSheet("color: #A0A0A0; font-size: 11px; font-weight: bold;")
        self.lbl_feed_latency = QLabel("Latency: 0.0 ms | Live Verified")
        self.lbl_feed_latency.setStyleSheet("color: #22C55E; font-size: 10px;")
        feed_box.addWidget(self.lbl_primary_feed)
        feed_box.addWidget(self.lbl_feed_latency)
        layout.addLayout(feed_box)

        # Refresh Button
        self.btn_header_refresh = QPushButton("↻ Refresh Feeds")
        self.btn_header_refresh.setStyleSheet(
            "QPushButton { background: #3987FF; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px; } QPushButton:hover { background: #2466CC; }"
        )
        self.btn_header_refresh.clicked.connect(self.refresh_overview)
        layout.addWidget(self.btn_header_refresh)

        return frame

    def _create_session_pill(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            "background-color: #1B1B1B; color: #707070; font-size: 10px; font-weight: bold; padding: 2px 6px; border-radius: 3px;"
        )
        return lbl

    # =========================================================================
    # SUBTAB 1: OVERVIEW & WATCHLIST
    # =========================================================================

    def _build_overview_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # 4 Summary Cards
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(8)

        self.card_total_pairs = self._create_kpi_card("TRACKED PAIRS", "30 Currencies", "Majors, Minors, Crosses, Exotics", "#55A9FF")
        self.card_account_equity = self._create_kpi_card("VIRTUAL EQUITY", "$100,000.00", "Balance: $100,000.00 | Free: $100,000.00", "#22C55E")
        self.card_open_pos = self._create_kpi_card("OPEN POSITIONS", "0 Active", "Floating P&L: $0.00", "#D6A84B")
        self.card_avg_spread = self._create_kpi_card("MARKET SPREAD", "0.9 pips avg", "Institutional Tier-1 ECN", "#A855F7")

        cards_layout.addWidget(self.card_total_pairs)
        cards_layout.addWidget(self.card_account_equity)
        cards_layout.addWidget(self.card_open_pos)
        cards_layout.addWidget(self.card_avg_spread)
        layout.addLayout(cards_layout)

        # Watchlist Table Header & Search Filter
        ctrl_layout = QHBoxLayout()
        lbl_wl_title = QLabel("30-CURRENCY INTERBANK WATCHLIST")
        lbl_wl_title.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 12px;")
        ctrl_layout.addWidget(lbl_wl_title)

        ctrl_layout.addStretch()

        self.btn_wl_majors = QPushButton("Majors (7)")
        self.btn_wl_all = QPushButton("All Pairs (30)")
        for b in (self.btn_wl_majors, self.btn_wl_all):
            b.setStyleSheet(
                "QPushButton { background: #1B1B1B; color: #A0A0A0; padding: 4px 10px; border-radius: 4px; } QPushButton:hover { background: #2B2B2B; }"
            )
        self.btn_wl_majors.clicked.connect(lambda: self._filter_watchlist("MAJOR"))
        self.btn_wl_all.clicked.connect(lambda: self._filter_watchlist("ALL"))
        ctrl_layout.addWidget(self.btn_wl_majors)
        ctrl_layout.addWidget(self.btn_wl_all)

        layout.addLayout(ctrl_layout)

        # Watchlist Table Widget
        self.table_watchlist = QTableWidget()
        self.table_watchlist.setColumnCount(8)
        self.table_watchlist.setHorizontalHeaderLabels([
            "Pair", "Category", "Bid", "Ask", "Spread (Pips)", "Provider", "Timestamp", "Quick Action"
        ])
        self.table_watchlist.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_watchlist.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_watchlist.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeToContents)
        self.table_watchlist.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_watchlist.setAlternatingRowColors(True)
        self.table_watchlist.setStyleSheet(
            "QTableWidget { background-color: #141414; alternate-background-color: #1B1B1B; gridline-color: #2B2B2B; color: #F5F5F5; border: 1px solid #1B1B1B; } "
            "QHeaderView::section { background-color: #1B1B1B; color: #A0A0A0; font-weight: bold; font-size: 11px; padding: 4px; border: 1px solid #2B2B2B; }"
        )
        layout.addWidget(self.table_watchlist)

    def _create_kpi_card(self, title: str, value: str, subtext: str, color_hex: str) -> QFrame:
        f = QFrame()
        f.setStyleSheet(f"background-color: #141414; border: 1px solid #1B1B1B; border-left: 3px solid {color_hex}; border-radius: 6px;")
        l = QVBoxLayout(f)
        l.setContentsMargins(10, 8, 10, 8)
        l.setSpacing(2)

        t_lbl = QLabel(title)
        t_lbl.setStyleSheet("color: #707070; font-size: 10px; font-weight: bold;")
        v_lbl = QLabel(value)
        v_lbl.setObjectName("kpi_val")
        v_lbl.setStyleSheet(f"color: {color_hex}; font-size: 14px; font-weight: bold;")
        s_lbl = QLabel(subtext)
        s_lbl.setObjectName("kpi_sub")
        s_lbl.setStyleSheet("color: #A0A0A0; font-size: 9px;")

        l.addWidget(t_lbl)
        l.addWidget(v_lbl)
        l.addWidget(s_lbl)
        return f

    # =========================================================================
    # SUBTAB 2: LIVE CHARTS & TECHNICAL INDICATORS
    # =========================================================================

    def _build_charts_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Top Controls: Pair Selector, Timeframe Buttons, Refresh
        ctrl_bar = QHBoxLayout()
        ctrl_bar.setSpacing(8)

        lbl_pair = QLabel("Active Pair:")
        lbl_pair.setStyleSheet("color: #A0A0A0; font-weight: bold; font-size: 11px;")
        ctrl_bar.addWidget(lbl_pair)

        self.cmb_chart_pair = QComboBox()
        self.cmb_chart_pair.setStyleSheet(
            "QComboBox { background-color: #1B1B1B; color: #FFFFFF; font-weight: bold; font-size: 12px; padding: 4px 10px; border-radius: 4px; border: 1px solid #2B2B2B; } "
            "QComboBox QAbstractItemView { background-color: #141414; color: #FFFFFF; selection-background-color: #3987FF; }"
        )
        for p in ForexRegistry.get_all_pairs():
            self.cmb_chart_pair.addItem(f"{p.base}/{p.quote} ({p.symbol})", p.symbol)
        self.cmb_chart_pair.currentIndexChanged.connect(self._on_chart_pair_changed)
        ctrl_bar.addWidget(self.cmb_chart_pair)

        ctrl_bar.addSpacing(12)

        lbl_tf = QLabel("Timeframe:")
        lbl_tf.setStyleSheet("color: #A0A0A0; font-weight: bold; font-size: 11px;")
        ctrl_bar.addWidget(lbl_tf)

        self.btn_tfs: dict[str, QPushButton] = {}
        for tf in ("1m", "5m", "15m", "1h", "4h", "1d"):
            b = QPushButton(tf.upper())
            b.setCheckable(True)
            if tf == self.active_timeframe:
                b.setChecked(True)
            b.setStyleSheet(
                "QPushButton { background: #1B1B1B; color: #A0A0A0; font-weight: bold; padding: 4px 10px; border-radius: 4px; } "
                "QPushButton:checked { background: #3987FF; color: white; }"
            )
            b.clicked.connect(lambda _, t=tf: self._set_chart_timeframe(t))
            self.btn_tfs[tf] = b
            ctrl_bar.addWidget(b)

        ctrl_bar.addStretch()

        self.btn_refresh_chart = QPushButton("↻ Refresh Chart")
        self.btn_refresh_chart.setStyleSheet(
            "QPushButton { background: #3987FF; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px; } QPushButton:hover { background: #2466CC; }"
        )
        self.btn_refresh_chart.clicked.connect(self.refresh_chart_and_indicators)
        ctrl_bar.addWidget(self.btn_refresh_chart)

        layout.addLayout(ctrl_bar)

        # Splitter: Left Candlestick Chart (70%), Right Indicator Panels (30%)
        splitter = QSplitter(Qt.Horizontal)

        # Left: Native Candlestick Chart Widget
        chart_box = QFrame()
        chart_box.setStyleSheet("background-color: #141414; border: 1px solid #1B1B1B; border-radius: 6px;")
        chart_box_layout = QVBoxLayout(chart_box)
        chart_box_layout.setContentsMargins(4, 4, 4, 4)
        self.forex_chart_widget = LiveCandlestickChartWidget(self)
        chart_box_layout.addWidget(self.forex_chart_widget)
        splitter.addWidget(chart_box)

        # Right: Indicator Snapshot Grid
        ind_box = QFrame()
        ind_box.setStyleSheet("background-color: #141414; border: 1px solid #1B1B1B; border-radius: 6px;")
        ind_layout = QVBoxLayout(ind_box)
        ind_layout.setContentsMargins(8, 8, 8, 8)
        ind_layout.setSpacing(6)

        ind_title = QLabel("TECHNICAL INDICATORS SNAPSHOT")
        ind_title.setStyleSheet("color: #55A9FF; font-weight: bold; font-size: 11px;")
        ind_layout.addWidget(ind_title)

        self.table_indicators = QTableWidget()
        self.table_indicators.setColumnCount(2)
        self.table_indicators.setHorizontalHeaderLabels(["Indicator", "Value / Signal"])
        self.table_indicators.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_indicators.setStyleSheet(
            "QTableWidget { background-color: #141414; alternate-background-color: #1B1B1B; gridline-color: #2B2B2B; color: #F5F5F5; border: 1px solid #1B1B1B; font-size: 11px; } "
            "QHeaderView::section { background-color: #1B1B1B; color: #A0A0A0; font-weight: bold; padding: 4px; }"
        )
        ind_layout.addWidget(self.table_indicators)

        # Pivots Panel
        pivot_title = QLabel("PIVOT POINTS (CLASSIC & CAMARILLA)")
        pivot_title.setStyleSheet("color: #D6A84B; font-weight: bold; font-size: 11px;")
        ind_layout.addWidget(pivot_title)

        self.lbl_pivots_display = QLabel("PP: — | R1: — | S1: — | Cam R3/S3: —")
        self.lbl_pivots_display.setStyleSheet(
            "background-color: #1B1B1B; color: #A0A0A0; padding: 6px; border-radius: 4px; font-size: 11px;"
        )
        ind_layout.addWidget(self.lbl_pivots_display)

        splitter.addWidget(ind_box)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 3)

        layout.addWidget(splitter)

    # =========================================================================
    # SUBTAB 3: PAIR ANALYSIS & SIGNALS
    # =========================================================================

    def _build_signals_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Splitter: Left Signal Card & Decision (45%), Right Why Bullets & Regime (55%)
        splitter = QSplitter(Qt.Horizontal)

        # Left Pane: Signal & Confidence Card
        left_card = QFrame()
        left_card.setStyleSheet("background-color: #141414; border: 1px solid #1B1B1B; border-radius: 6px;")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(10)

        left_title = QLabel("AI DIRECTIONAL PREDICTION")
        left_title.setStyleSheet("color: #707070; font-size: 10px; font-weight: bold;")
        left_layout.addWidget(left_title)

        # Signal Badge (BUY / SELL / NO_TRADE)
        self.lbl_signal_badge = QLabel("NO_TRADE")
        self.lbl_signal_badge.setAlignment(Qt.AlignCenter)
        self.lbl_signal_badge.setStyleSheet(
            "background-color: #1B1B1B; color: #A0A0A0; font-size: 22px; font-weight: bold; padding: 12px; border-radius: 6px; border: 1px solid #2B2B2B;"
        )
        left_layout.addWidget(self.lbl_signal_badge)

        # Confidence Bar
        self.lbl_confidence_text = QLabel("Confidence: 0% | Entropy: 0.00 (HIGH UNCERTAINTY)")
        self.lbl_confidence_text.setStyleSheet("color: #A0A0A0; font-size: 11px; font-weight: bold;")
        left_layout.addWidget(self.lbl_confidence_text)

        self.bar_confidence = QProgressBar()
        self.bar_confidence.setRange(0, 100)
        self.bar_confidence.setValue(0)
        self.bar_confidence.setTextVisible(False)
        self.bar_confidence.setStyleSheet(
            "QProgressBar { background: #1B1B1B; border-radius: 4px; height: 10px; } "
            "QProgressBar::chunk { background: #3987FF; border-radius: 4px; }"
        )
        left_layout.addWidget(self.bar_confidence)

        # Probabilities
        self.lbl_probabilities = QLabel("P(BUY): 0% | P(NEUTRAL): 100% | P(SELL): 0%")
        self.lbl_probabilities.setStyleSheet("color: #707070; font-size: 10px;")
        left_layout.addWidget(self.lbl_probabilities)

        left_layout.addSpacing(6)

        # Trade Plan Parameters Box
        plan_box = QFrame()
        plan_box.setStyleSheet("background-color: #1B1B1B; border: 1px solid #2B2B2B; border-radius: 6px;")
        plan_layout = QGridLayout(plan_box)
        plan_layout.setContentsMargins(10, 8, 10, 8)
        plan_layout.setSpacing(6)

        self.lbl_plan_entry = QLabel("—")
        self.lbl_plan_sl = QLabel("—")
        self.lbl_plan_tp = QLabel("—")
        self.lbl_plan_rr = QLabel("—")
        self.lbl_plan_lots = QLabel("—")

        plan_layout.addWidget(QLabel("Suggested Entry:"), 0, 0)
        plan_layout.addWidget(self.lbl_plan_entry, 0, 1)
        plan_layout.addWidget(QLabel("Stop-Loss (SL):"), 1, 0)
        plan_layout.addWidget(self.lbl_plan_sl, 1, 1)
        plan_layout.addWidget(QLabel("Take-Profit (TP):"), 2, 0)
        plan_layout.addWidget(self.lbl_plan_tp, 2, 1)
        plan_layout.addWidget(QLabel("Risk-to-Reward:"), 3, 0)
        plan_layout.addWidget(self.lbl_plan_rr, 3, 1)
        plan_layout.addWidget(QLabel("1% Risk Sizing:"), 4, 0)
        plan_layout.addWidget(self.lbl_plan_lots, 4, 1)

        left_layout.addWidget(plan_box)

        # Quick Order Execute Button
        self.btn_quick_paper_order = QPushButton("⚡ Execute Simulated Paper Order")
        self.btn_quick_paper_order.setStyleSheet(
            "QPushButton { background: #22C55E; color: white; font-weight: bold; font-size: 12px; padding: 8px; border-radius: 4px; } "
            "QPushButton:hover { background: #16A34A; }"
        )
        self.btn_quick_paper_order.clicked.connect(self._prefill_and_switch_to_paper)
        left_layout.addWidget(self.btn_quick_paper_order)

        left_layout.addStretch()
        splitter.addWidget(left_card)

        # Right Pane: Institutional "Why" Explanation & Regime
        right_card = QFrame()
        right_card.setStyleSheet("background-color: #141414; border: 1px solid #1B1B1B; border-radius: 6px;")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        # Market Regime Overview
        reg_title = QLabel("MARKET REGIME & SPREAD SAFETY ASSESSMENT")
        reg_title.setStyleSheet("color: #55A9FF; font-size: 10px; font-weight: bold;")
        right_layout.addWidget(reg_title)

        self.lbl_regime_summary = QLabel("Market Regime: Initializing...")
        self.lbl_regime_summary.setWordWrap(True)
        self.lbl_regime_summary.setStyleSheet(
            "background-color: #1B1B1B; color: #A0A0A0; font-size: 11px; padding: 8px; border-radius: 4px;"
        )
        right_layout.addWidget(self.lbl_regime_summary)

        # Institutional Why Explanations
        why_title = QLabel("SIGNAL CONFLUENCE & WHY BULLETS:")
        why_title.setStyleSheet("color: #F5F5F5; font-size: 11px; font-weight: bold;")
        right_layout.addWidget(why_title)

        self.txt_why_bullets = QTextEdit()
        self.txt_why_bullets.setReadOnly(True)
        self.txt_why_bullets.setStyleSheet(
            "QTextEdit { background-color: #1B1B1B; color: #F5F5F5; border: 1px solid #2B2B2B; border-radius: 4px; font-size: 11px; padding: 6px; }"
        )
        right_layout.addWidget(self.txt_why_bullets)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 6)

        layout.addWidget(splitter)

    # =========================================================================
    # SUBTAB 4: MARKET SCANNER
    # =========================================================================

    def _build_scanner_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Controls Bar: Category Filter, Signal Filter, Scan Button
        ctrl_bar = QHBoxLayout()
        ctrl_bar.setSpacing(8)

        lbl_cat = QLabel("Category:")
        lbl_cat.setStyleSheet("color: #A0A0A0; font-weight: bold; font-size: 11px;")
        ctrl_bar.addWidget(lbl_cat)

        self.cmb_scan_cat = QComboBox()
        self.cmb_scan_cat.addItems(["ALL", "MAJOR", "MINOR", "CROSS", "EXOTIC"])
        self.cmb_scan_cat.setStyleSheet(
            "QComboBox { background-color: #1B1B1B; color: #FFFFFF; font-weight: bold; padding: 4px 10px; border-radius: 4px; border: 1px solid #2B2B2B; }"
        )
        ctrl_bar.addWidget(self.cmb_scan_cat)

        lbl_sig = QLabel("Signal Filter:")
        lbl_sig.setStyleSheet("color: #A0A0A0; font-weight: bold; font-size: 11px;")
        ctrl_bar.addWidget(lbl_sig)

        self.cmb_scan_sig = QComboBox()
        self.cmb_scan_sig.addItems(["ALL", "ACTIONABLE", "BUY", "SELL"])
        self.cmb_scan_sig.setStyleSheet(
            "QComboBox { background-color: #1B1B1B; color: #FFFFFF; font-weight: bold; padding: 4px 10px; border-radius: 4px; border: 1px solid #2B2B2B; }"
        )
        ctrl_bar.addWidget(self.cmb_scan_sig)

        ctrl_bar.addStretch()

        self.lbl_scan_status = QLabel("Ready to scan 30 pairs")
        self.lbl_scan_status.setStyleSheet("color: #A0A0A0; font-size: 11px;")
        ctrl_bar.addWidget(self.lbl_scan_status)

        self.btn_run_scan = QPushButton("🔍 Scan Forex Universe")
        self.btn_run_scan.setStyleSheet(
            "QPushButton { background: #3987FF; color: white; font-weight: bold; font-size: 11px; padding: 5px 14px; border-radius: 4px; } QPushButton:hover { background: #2466CC; }"
        )
        self.btn_run_scan.clicked.connect(self.trigger_forex_scan)
        ctrl_bar.addWidget(self.btn_run_scan)

        layout.addLayout(ctrl_bar)

        # Scanner Results Table
        self.table_scanner = QTableWidget()
        self.table_scanner.setColumnCount(9)
        self.table_scanner.setHorizontalHeaderLabels([
            "Rank", "Pair", "Category", "Signal", "Confidence", "Spread (Pips)", "R:R", "Regime", "Action"
        ])
        self.table_scanner.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_scanner.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_scanner.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeToContents)
        self.table_scanner.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_scanner.setAlternatingRowColors(True)
        self.table_scanner.setStyleSheet(
            "QTableWidget { background-color: #141414; alternate-background-color: #1B1B1B; gridline-color: #2B2B2B; color: #F5F5F5; border: 1px solid #1B1B1B; } "
            "QHeaderView::section { background-color: #1B1B1B; color: #A0A0A0; font-weight: bold; font-size: 11px; padding: 4px; }"
        )
        layout.addWidget(self.table_scanner)

    # =========================================================================
    # SUBTAB 5: SIMULATED FOREX PAPER TRADING
    # =========================================================================

    def _build_paper_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Header Cards: Balance, Equity, Margin Used, Free Margin, Margin Level, Realized P&L
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)

        self.card_pt_balance = self._create_kpi_card("BALANCE", "$100,000.00", "Initial: $100,000.00", "#55A9FF")
        self.card_pt_equity = self._create_kpi_card("FLOATING EQUITY", "$100,000.00", "Open P&L: $0.00", "#22C55E")
        self.card_pt_margin = self._create_kpi_card("MARGIN USED", "$0.00", "Free Margin: $100,000.00", "#D6A84B")
        self.card_pt_level = self._create_kpi_card("MARGIN LEVEL", "N/A", "Stop-Out at 50%", "#A855F7")
        self.card_pt_realized = self._create_kpi_card("REALIZED P&L", "$0.00", "Completed Trades: 0", "#22C55E")

        kpi_row.addWidget(self.card_pt_balance)
        kpi_row.addWidget(self.card_pt_equity)
        kpi_row.addWidget(self.card_pt_margin)
        kpi_row.addWidget(self.card_pt_level)
        kpi_row.addWidget(self.card_pt_realized)
        layout.addLayout(kpi_row)

        # Splitter: Order Ticket (Left 35%), Open Positions & Trade Log (Right 65%)
        splitter = QSplitter(Qt.Horizontal)

        # Order Ticket
        order_frame = QFrame()
        order_frame.setStyleSheet("background-color: #141414; border: 1px solid #1B1B1B; border-radius: 6px;")
        order_layout = QVBoxLayout(order_frame)
        order_layout.setContentsMargins(12, 10, 12, 10)
        order_layout.setSpacing(8)

        order_title = QLabel("NEW SIMULATED ORDER TICKET")
        order_title.setStyleSheet("color: #55A9FF; font-weight: bold; font-size: 11px;")
        order_layout.addWidget(order_title)

        form_grid = QGridLayout()
        form_grid.setSpacing(8)

        form_grid.addWidget(QLabel("Currency Pair:"), 0, 0)
        self.cmb_order_pair = QComboBox()
        for p in ForexRegistry.get_all_pairs():
            self.cmb_order_pair.addItem(f"{p.base}/{p.quote} ({p.symbol})", p.symbol)
        self.cmb_order_pair.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        self.cmb_order_pair.currentIndexChanged.connect(self._on_order_pair_changed)
        form_grid.addWidget(self.cmb_order_pair, 0, 1)

        form_grid.addWidget(QLabel("Direction:"), 1, 0)
        dir_box = QHBoxLayout()
        self.rb_buy = QRadioButton("BUY (Long)")
        self.rb_sell = QRadioButton("SELL (Short)")
        self.rb_buy.setChecked(True)
        self.rb_buy.setStyleSheet("color: #22C55E; font-weight: bold;")
        self.rb_sell.setStyleSheet("color: #EF4444; font-weight: bold;")
        dir_box.addWidget(self.rb_buy)
        dir_box.addWidget(self.rb_sell)
        form_grid.addLayout(dir_box, 1, 1)

        form_grid.addWidget(QLabel("Trade Size (Lots):"), 2, 0)
        self.spn_lots = QDoubleSpinBox()
        self.spn_lots.setRange(0.01, 100.0)
        self.spn_lots.setSingleStep(0.01)
        self.spn_lots.setValue(0.10)
        self.spn_lots.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        self.spn_lots.valueChanged.connect(self._recalculate_order_preview)
        form_grid.addWidget(self.spn_lots, 2, 1)

        form_grid.addWidget(QLabel("Stop-Loss Price:"), 3, 0)
        self.spn_sl = QDoubleSpinBox()
        self.spn_sl.setRange(0.0, 999.0)
        self.spn_sl.setDecimals(5)
        self.spn_sl.setValue(0.0)
        self.spn_sl.setSpecialValueText("None (Market Default)")
        self.spn_sl.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        form_grid.addWidget(self.spn_sl, 3, 1)

        form_grid.addWidget(QLabel("Take-Profit Price:"), 4, 0)
        self.spn_tp = QDoubleSpinBox()
        self.spn_tp.setRange(0.0, 999.0)
        self.spn_tp.setDecimals(5)
        self.spn_tp.setValue(0.0)
        self.spn_tp.setSpecialValueText("None (Market Default)")
        self.spn_tp.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        form_grid.addWidget(self.spn_tp, 4, 1)

        order_layout.addLayout(form_grid)

        # Margin & Pip Value Preview
        self.lbl_order_preview = QLabel("Pip Value: $1.00 | Required Margin: $333.33 (30:1)")
        self.lbl_order_preview.setStyleSheet(
            "background-color: #1B1B1B; color: #A0A0A0; padding: 6px; border-radius: 4px; font-size: 10px;"
        )
        order_layout.addWidget(self.lbl_order_preview)

        # Place Order Button
        self.btn_place_order = QPushButton("PLACE SIMULATED PAPER ORDER")
        self.btn_place_order.setStyleSheet(
            "QPushButton { background: #22C55E; color: white; font-weight: bold; font-size: 11px; padding: 8px; border-radius: 4px; } "
            "QPushButton:hover { background: #16A34A; }"
        )
        self.btn_place_order.clicked.connect(self._submit_paper_order)
        order_layout.addWidget(self.btn_place_order)

        # Safety disclaimer
        lbl_safety = QLabel("100% Simulated Paper Trading Engine.\nZero real funds at risk. Live Trading permanently DISABLED.")
        lbl_safety.setStyleSheet("color: #707070; font-size: 9px; font-style: italic;")
        lbl_safety.setAlignment(Qt.AlignCenter)
        order_layout.addWidget(lbl_safety)

        order_layout.addStretch()
        splitter.addWidget(order_frame)

        # Right: Open Positions Table & Completed Orders
        right_panel = QFrame()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(4, 4, 4, 4)
        right_layout.setSpacing(6)

        pos_title = QLabel("ACTIVE OPEN FOREX POSITIONS")
        pos_title.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 11px;")
        right_layout.addWidget(pos_title)

        self.table_positions = QTableWidget()
        self.table_positions.setColumnCount(9)
        self.table_positions.setHorizontalHeaderLabels([
            "ID", "Pair", "Side", "Lots", "Entry", "Mark Price", "SL / TP", "P&L ($)", "Action"
        ])
        self.table_positions.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_positions.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeToContents)
        self.table_positions.setStyleSheet(
            "QTableWidget { background-color: #141414; alternate-background-color: #1B1B1B; gridline-color: #2B2B2B; color: #F5F5F5; border: 1px solid #1B1B1B; font-size: 11px; } "
            "QHeaderView::section { background-color: #1B1B1B; color: #A0A0A0; font-weight: bold; padding: 4px; }"
        )
        self.table_positions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right_layout.addWidget(self.table_positions)

        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 6)

        layout.addWidget(splitter)

    # =========================================================================
    # SUBTAB 6: CONTINUOUS LEARNING & GOVERNANCE
    # =========================================================================

    def _build_learning_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Telemetry Cards: Recorded, Resolved, Win-Rate %, Champion Model
        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)

        self.card_lrn_recorded = self._create_kpi_card("RECORDED PREDICTIONS", "0", "Point-in-Time Immutable", "#55A9FF")
        self.card_lrn_resolved = self._create_kpi_card("RESOLVED OUTCOMES", "0", "Forecast Horizons (15m-1d)", "#22C55E")
        self.card_lrn_winrate = self._create_kpi_card("DIRECTIONAL WIN-RATE", "0.0%", "Out-of-Sample Accuracy", "#D6A84B")
        self.card_lrn_model = self._create_kpi_card("PRODUCTION CHAMPION", "Hierarchical v1", "Shadow Validation Mode", "#A855F7")

        cards_row.addWidget(self.card_lrn_recorded)
        cards_row.addWidget(self.card_lrn_resolved)
        cards_row.addWidget(self.card_lrn_winrate)
        cards_row.addWidget(self.card_lrn_model)
        layout.addLayout(cards_row)

        # Governance Notice
        gov_box = QFrame()
        gov_box.setStyleSheet("background-color: #1B1B1B; border-left: 3px solid #3987FF; border-radius: 4px;")
        gov_layout = QHBoxLayout(gov_box)
        gov_layout.setContentsMargins(10, 6, 10, 6)
        lbl_gov = QLabel(
            "GOVERNANCE POLICY POL-GOV-2026-001: Automatic model promotion is DISABLED (ENABLE_MODEL_AUTO_PROMOTION=False). "
            "Candidate models train and evaluate in isolated shadow mode. Human approval is strictly required before promotion."
        )
        lbl_gov.setStyleSheet("color: #A0A0A0; font-size: 10px;")
        gov_layout.addWidget(lbl_gov)
        layout.addWidget(gov_box)

        # Recent Learning Ledger Table
        lbl_tbl = QLabel("FOREX PREDICTION LEDGER & MATURED OUTCOMES")
        lbl_tbl.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 11px;")
        layout.addWidget(lbl_tbl)

        self.table_learning_ledger = QTableWidget()
        self.table_learning_ledger.setColumnCount(8)
        self.table_learning_ledger.setHorizontalHeaderLabels([
            "Prediction ID", "Timestamp", "Symbol", "Signal", "Confidence", "Entry", "Matured Outcome", "Return %"
        ])
        self.table_learning_ledger.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_learning_ledger.setStyleSheet(
            "QTableWidget { background-color: #141414; alternate-background-color: #1B1B1B; gridline-color: #2B2B2B; color: #F5F5F5; border: 1px solid #1B1B1B; } "
            "QHeaderView::section { background-color: #1B1B1B; color: #A0A0A0; font-weight: bold; font-size: 11px; padding: 4px; }"
        )
        layout.addWidget(self.table_learning_ledger)

    # =========================================================================
    # SUBTAB 7: PROVIDERS & CREDENTIALS
    # =========================================================================

    def _build_providers_subtab(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Provider Configuration Forms
        grid = QGridLayout()
        grid.setSpacing(10)

        # Active Provider Routing
        lbl_routing = QLabel("Primary Market Feed Routing:")
        lbl_routing.setStyleSheet("color: #55A9FF; font-weight: bold; font-size: 12px;")
        grid.addWidget(lbl_routing, 0, 0, 1, 2)

        self.cmb_primary_feed = QComboBox()
        self.cmb_primary_feed.addItems([
            "KRAKEN_FX_DIRECT (Free Live Interbank)",
            "ECB_SDMX_OFFICIAL (Institutional Daily Fixing)",
            "TRADINGVIEW_FX_SCANNER (Market Scanner Reference)",
            "OANDA_V20_REST (Institutional Broker)",
            "ALPHAVANTAGE_FX (Fallback Daily/Intraday)",
        ])
        self.cmb_primary_feed.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        grid.addWidget(self.cmb_primary_feed, 1, 0, 1, 2)

        # OANDA Credentials
        lbl_oanda = QLabel("OANDA v20 Broker Configuration:")
        lbl_oanda.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 11px;")
        grid.addWidget(lbl_oanda, 2, 0, 1, 2)

        grid.addWidget(QLabel("OANDA API Key:"), 3, 0)
        self.txt_oanda_key = QLineEdit()
        self.txt_oanda_key.setEchoMode(QLineEdit.Password)
        self.txt_oanda_key.setPlaceholderText("Enter OANDA Personal Access Token...")
        self.txt_oanda_key.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        grid.addWidget(self.txt_oanda_key, 3, 1)

        grid.addWidget(QLabel("OANDA Account ID:"), 4, 0)
        self.txt_oanda_account = QLineEdit()
        self.txt_oanda_account.setPlaceholderText("e.g. 101-001-xxxxxxx-001")
        self.txt_oanda_account.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        grid.addWidget(self.txt_oanda_account, 4, 1)

        # AlphaVantage API Key
        grid.addWidget(QLabel("AlphaVantage API Key:"), 5, 0)
        self.txt_av_key = QLineEdit()
        self.txt_av_key.setEchoMode(QLineEdit.Password)
        self.txt_av_key.setPlaceholderText("Enter AlphaVantage Key...")
        self.txt_av_key.setStyleSheet("background-color: #1B1B1B; color: white; padding: 4px; border-radius: 4px;")
        grid.addWidget(self.txt_av_key, 5, 1)

        layout.addLayout(grid)

        # Action Buttons: Save Credentials & Test Connections
        btn_box = QHBoxLayout()
        self.btn_save_creds = QPushButton("💾 Save Credentials")
        self.btn_save_creds.setStyleSheet(
            "QPushButton { background: #22C55E; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px; } QPushButton:hover { background: #16A34A; }"
        )
        self.btn_save_creds.clicked.connect(self._save_credentials)

        self.btn_test_providers = QPushButton("🔌 Test Provider Connections")
        self.btn_test_providers.setStyleSheet(
            "QPushButton { background: #3987FF; color: white; font-weight: bold; padding: 6px 14px; border-radius: 4px; } QPushButton:hover { background: #2466CC; }"
        )
        self.btn_test_providers.clicked.connect(self.test_provider_connections)

        btn_box.addWidget(self.btn_save_creds)
        btn_box.addWidget(self.btn_test_providers)
        btn_box.addStretch()
        layout.addLayout(btn_box)

        # Provider Diagnostics Table
        lbl_diag = QLabel("LIVE PROVIDER DIAGNOSTICS & PING TELEMETRY")
        lbl_diag.setStyleSheet("color: #F5F5F5; font-weight: bold; font-size: 11px;")
        layout.addWidget(lbl_diag)

        self.table_providers = QTableWidget()
        self.table_providers.setColumnCount(5)
        self.table_providers.setHorizontalHeaderLabels([
            "Provider", "Connection State", "Latency (ms)", "Capabilities", "Status Detail"
        ])
        self.table_providers.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table_providers.setStyleSheet(
            "QTableWidget { background-color: #141414; alternate-background-color: #1B1B1B; gridline-color: #2B2B2B; color: #F5F5F5; border: 1px solid #1B1B1B; } "
            "QHeaderView::section { background-color: #1B1B1B; color: #A0A0A0; font-weight: bold; font-size: 11px; padding: 4px; }"
        )
        self.table_providers.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.table_providers)

    # =========================================================================
    # EVENT HANDLERS & DATA BINDINGS
    # =========================================================================

    def _on_subtab_changed(self, index: int) -> None:
        if index == 0:
            self.refresh_overview()
        elif index == 1:
            self.refresh_chart_and_indicators()
        elif index == 2:
            self.refresh_signals()
        elif index == 3:
            if self.table_scanner.rowCount() == 0:
                self.trigger_forex_scan()
        elif index == 4:
            self.refresh_paper_trading()
        elif index == 5:
            self.refresh_learning()
        elif index == 6:
            self.test_provider_connections()

    def on_live_tick(self) -> None:
        """Called by main window timer tick (every 6 seconds)."""
        curr = self.subtabs.currentIndex()
        if curr == 0:
            self.refresh_overview()
        elif curr == 1:
            self.refresh_chart_and_indicators()
        elif curr == 4:
            self.refresh_paper_trading()

    def refresh_overview(self) -> None:
        """Refreshes header session status, KPI cards, and watchlist table."""
        try:
            ov = self.controller.get_forex_overview()
            sess = ov.get("active_sessions", [])
            is_open = ov.get("market_open", False)

            # Update Header Badges
            self.lbl_market_status.setText("● SESSION OPEN (24/5)" if is_open else "○ WEEKEND CLOSED")
            self.lbl_market_status.setStyleSheet("color: #22C55E; font-weight: bold;" if is_open else "color: #EF4444; font-weight: bold;")

            self._set_pill_active(self.pill_sydney, "SYDNEY" in sess or "Sydney" in sess)
            self._set_pill_active(self.pill_tokyo, "TOKYO" in sess or "Tokyo" in sess)
            self._set_pill_active(self.pill_london, "LONDON" in sess or "London" in sess)
            self._set_pill_active(self.pill_newyork, "NEW_YORK" in sess or "New York" in sess)

            # Overlap badge
            is_overlap = ("LONDON" in sess and "NEW_YORK" in sess) or ("London" in sess and "New York" in sess)
            self.lbl_overlap.setText("LONDON / NY OVERLAP (Peak Liquidity)" if is_overlap else "INTERBANK SESSION ACTIVE")
            self.lbl_overlap.setStyleSheet(
                "background-color: #1B1B1B; color: #22C55E; font-size: 10px; font-weight: bold; padding: 4px 8px; border-radius: 4px;"
                if is_overlap else
                "background-color: #1B1B1B; color: #A0A0A0; font-size: 10px; font-weight: bold; padding: 4px 8px; border-radius: 4px;"
            )

            # Update KPI Cards
            acct = ov.get("account", {})
            self.card_account_equity.findChild(QLabel, "kpi_val").setText(f"${acct.get('equity', 100000.0):,.2f}")
            self.card_account_equity.findChild(QLabel, "kpi_sub").setText(
                f"Balance: ${acct.get('balance', 100000.0):,.2f} | Free: ${acct.get('free_margin', 100000.0):,.2f}"
            )
            self.card_open_pos.findChild(QLabel, "kpi_val").setText(f"{acct.get('open_positions_count', 0)} Active")
            self.card_open_pos.findChild(QLabel, "kpi_sub").setText(f"Floating P&L: ${acct.get('unrealized_pnl', 0.0):+,.2f}")

            # Populate Watchlist
            wl = self.controller.get_forex_watchlist()
            self._populate_watchlist_table(wl)

        except Exception as exc:
            logger.error("Error refreshing Forex overview: %s", exc)

    def _set_pill_active(self, pill: QLabel, active: bool) -> None:
        if active:
            pill.setStyleSheet("background-color: #142918; color: #22C55E; font-size: 10px; font-weight: bold; padding: 2px 6px; border-radius: 3px;")
        else:
            pill.setStyleSheet("background-color: #1B1B1B; color: #707070; font-size: 10px; font-weight: bold; padding: 2px 6px; border-radius: 3px;")

    def _populate_watchlist_table(self, items: list[dict[str, Any]]) -> None:
        self.table_watchlist.setRowCount(len(items))
        for r, it in enumerate(items):
            sym = it.get("symbol", "")
            disp = it.get("display_symbol", sym)
            cat = it.get("category", "")
            bid = it.get("bid", 0.0)
            ask = it.get("ask", 0.0)
            spread = it.get("spread_pips", 0.0)
            prov = it.get("provider", "KRAKEN_FX_DIRECT")
            ts = it.get("timestamp", "")[:19].replace("T", " ")

            self.table_watchlist.setItem(r, 0, QTableWidgetItem(disp))
            self.table_watchlist.setItem(r, 1, QTableWidgetItem(cat))
            self.table_watchlist.setItem(r, 2, QTableWidgetItem(f"{bid:.5f}" if bid > 0 else "—"))
            self.table_watchlist.setItem(r, 3, QTableWidgetItem(f"{ask:.5f}" if ask > 0 else "—"))

            sp_item = QTableWidgetItem(f"{spread:.1f}")
            if spread > 5.0:
                sp_item.setForeground(QColor("#EF4444"))
            else:
                sp_item.setForeground(QColor("#22C55E"))
            self.table_watchlist.setItem(r, 4, sp_item)

            self.table_watchlist.setItem(r, 5, QTableWidgetItem(prov))
            self.table_watchlist.setItem(r, 6, QTableWidgetItem(ts))

            # Action button
            btn = QPushButton("Analyze")
            btn.setStyleSheet("background: #3987FF; color: white; padding: 2px 6px; border-radius: 3px; font-size: 10px;")
            btn.clicked.connect(lambda _, s=sym: self._select_pair_and_analyze(s))
            self.table_watchlist.setCellWidget(r, 7, btn)

    def _filter_watchlist(self, cat: str) -> None:
        for r in range(self.table_watchlist.rowCount()):
            c_item = self.table_watchlist.item(r, 1)
            if not c_item:
                continue
            show = (cat == "ALL") or (c_item.text().upper() == cat)
            self.table_watchlist.setRowHidden(r, not show)

    def _select_pair_and_analyze(self, symbol: str) -> None:
        self.active_pair = symbol
        # Update ComboBox in Charts tab
        idx = self.cmb_chart_pair.findData(symbol)
        if idx >= 0:
            self.cmb_chart_pair.setCurrentIndex(idx)
        # Switch to Charts or Signals subtab
        self.subtabs.setCurrentIndex(1)
        self.refresh_chart_and_indicators()

    def _on_chart_pair_changed(self, index: int) -> None:
        data = self.cmb_chart_pair.currentData()
        if data:
            self.active_pair = str(data)
            self.refresh_chart_and_indicators()

    def _set_chart_timeframe(self, tf: str) -> None:
        self.active_timeframe = tf
        for k, b in self.btn_tfs.items():
            b.setChecked(k == tf)
        self.refresh_chart_and_indicators()

    def refresh_chart_and_indicators(self) -> None:
        """Evaluates active pair and updates candlestick chart and indicator table."""
        try:
            ev = self.controller.evaluate_forex_pair(
                self.active_pair,
                timeframe=self.active_timeframe,
                horizon=self.active_horizon,
            )
            candles = ev.get("candles", [])
            pred = ev.get("prediction", {})
            sig = pred.get("signal", "NO_TRADE")
            entry = float(pred.get("entry_price", 0.0))
            sl = float(pred.get("stop_loss_price", 0.0))
            tp = float(pred.get("take_profit_price", 0.0))

            # Update Candlestick Chart
            fx_open = ForexRegistry.is_market_open()
            has_bars = bool(candles)
            self.forex_chart_widget.update_chart_data(
                candles=candles,
                symbol=f"FX:{self.active_pair}",
                signal=sig,
                entry=entry,
                stop=sl,
                target=tp,
                currency="USD",
                market="FOREX",
                status_message=(
                    f"{'Live Feed Active' if fx_open else 'Market Closed (Cached)'} | {len(candles)} Candles"
                    if has_bars
                    else "DATA UNAVAILABLE"
                ),
                is_live_verified=bool(fx_open and has_bars),
                is_market_open=fx_open,
            )

            # Update Indicator Table
            ind = ev.get("indicators", {})
            ind_rows = [
                ("RSI (14)", f"{ind.get('rsi_14', 50.0):.2f}"),
                ("MACD (12,26,9)", f"{ind.get('macd', 0.0):.5f} | Hist: {ind.get('macd_hist', 0.0):.5f}"),
                ("ADX (14) Trend", f"{ind.get('adx_14', 25.0):.1f} ({'Strong' if ind.get('adx_14', 0) > 25 else 'Weak'})"),
                ("ATR (14)", f"{ind.get('atr_14', 0.0):.5f} ({ind.get('atr_pips', 0.0):.1f} pips)"),
                ("NATR %", f"{ind.get('natr_14', 0.0):.3f}%"),
                ("EMA 9 / 21", f"{ind.get('ema_9', 0.0):.5f} / {ind.get('ema_21', 0.0):.5f}"),
                ("EMA 50 / 200", f"{ind.get('ema_50', 0.0):.5f} / {ind.get('ema_200', 0.0):.5f}"),
                ("Bollinger Bands", f"Upper: {ind.get('bb_upper', 0.0):.5f} | Lower: {ind.get('bb_lower', 0.0):.5f}"),
                ("Bollinger %B / BandWidth", f"{ind.get('bb_percent_b', 0.0):.2f} / {ind.get('bb_bandwidth', 0.0):.1f}%"),
            ]
            self.table_indicators.setRowCount(len(ind_rows))
            for r, (k, v) in enumerate(ind_rows):
                self.table_indicators.setItem(r, 0, QTableWidgetItem(k))
                self.table_indicators.setItem(r, 1, QTableWidgetItem(v))

            # Update Pivots display
            piv_c = ind.get("pivots_classic", {})
            piv_cam = ind.get("pivots_camarilla", {})
            self.lbl_pivots_display.setText(
                f"PP: {piv_c.get('pp', 0.0):.5f} | R1: {piv_c.get('r1', 0.0):.5f} | S1: {piv_c.get('s1', 0.0):.5f} | "
                f"Cam R3: {piv_cam.get('r3', 0.0):.5f} | Cam S3: {piv_cam.get('s3', 0.0):.5f}"
            )

        except Exception as exc:
            logger.error("Error updating Forex charts and indicators: %s", exc)

    def refresh_signals(self) -> None:
        """Deep evaluation of directional prediction and institutional explainability."""
        try:
            ev = self.controller.evaluate_forex_pair(
                self.active_pair,
                timeframe=self.active_timeframe,
                horizon=self.active_horizon,
            )
            pred = ev.get("prediction", {})
            sig = pred.get("signal", "NO_TRADE")
            conf = int(pred.get("confidence_pct", 0))
            p_buy = float(pred.get("p_buy", 0.0))
            p_neu = float(pred.get("p_neutral", 1.0))
            p_sell = float(pred.get("p_sell", 0.0))
            ent = float(pred.get("entropy", 0.0))
            unc = pred.get("uncertainty_level", "HIGH")

            # Update Badge
            self.lbl_signal_badge.setText(sig)
            if sig == "BUY":
                self.lbl_signal_badge.setStyleSheet(
                    "background-color: #142918; color: #22C55E; font-size: 24px; font-weight: bold; padding: 12px; border-radius: 6px; border: 1px solid #16A34A;"
                )
            elif sig == "SELL":
                self.lbl_signal_badge.setStyleSheet(
                    "background-color: #2E1214; color: #EF4444; font-size: 24px; font-weight: bold; padding: 12px; border-radius: 6px; border: 1px solid #EF4444;"
                )
            else:
                self.lbl_signal_badge.setStyleSheet(
                    "background-color: #1B1B1B; color: #A0A0A0; font-size: 24px; font-weight: bold; padding: 12px; border-radius: 6px; border: 1px solid #2B2B2B;"
                )

            # Confidence & Probabilities
            self.lbl_confidence_text.setText(f"Confidence: {conf}% | Entropy: {ent:.2f} ({unc} UNCERTAINTY)")
            self.bar_confidence.setValue(conf)
            self.lbl_probabilities.setText(f"P(BUY): {p_buy*100:.1f}% | P(NEUTRAL): {p_neu*100:.1f}% | P(SELL): {p_sell*100:.1f}%")

            # Trade Plan
            self.lbl_plan_entry.setText(f"{float(pred.get('entry_price', 0.0)):.5f}")
            sl_pips = float(pred.get("stop_loss_pips", 0.0))
            self.lbl_plan_sl.setText(f"{float(pred.get('stop_loss_price', 0.0)):.5f} ({sl_pips:.1f} pips)")
            tp_pips = float(pred.get("take_profit_pips", 0.0))
            self.lbl_plan_tp.setText(f"{float(pred.get('take_profit_price', 0.0)):.5f} ({tp_pips:.1f} pips)")
            self.lbl_plan_rr.setText(f"1 : {float(pred.get('risk_reward_ratio', 0.0)):.2f}")
            spec_fx = ForexRegistry.get(self.active_pair)
            ep_fx = float(pred.get("entry_price", 0.0) or 0.0)
            if spec_fx and spec_fx.is_jpy_pair:
                pip_per_lot = 1000.0 / ep_fx if ep_fx > 0 else 6.50
            else:
                pip_per_lot = 10.0
            sample_lots = 0.10
            self.lbl_plan_lots.setText(f"{sample_lots:.2f} lots (${sample_lots * pip_per_lot:.2f}/pip)")

            # Market Regime
            reg = ev.get("regime", {})
            self.lbl_regime_summary.setText(
                f"Regime: {reg.get('summary', 'Normal interbank trading')}\n"
                f"Trend: {reg.get('trend', '—')} | Volatility: {reg.get('volatility', '—')} (NATR: {reg.get('natr_pct', 0.0):.3f}%) | "
                f"Spread Guard: {'ABNORMAL (Gated)' if reg.get('is_abnormal_spread') else 'NORMAL'}"
            )

            # Why Bullets
            why_list = pred.get("why_bullets", [])
            rej_list = pred.get("rejection_reasons", [])
            txt = ""
            if sig != "NO_TRADE":
                txt += "=== ACTIONABLE SIGNAL CONFLUENCE ===\n"
                for b in why_list:
                    txt += f"• {b}\n"
            else:
                txt += "=== RISK GUARDRAIL REJECTIONS ===\n"
                for r in (rej_list or why_list):
                    txt += f"• {r}\n"

            self.txt_why_bullets.setText(txt)

        except Exception as exc:
            logger.error("Error refreshing Forex signals: %s", exc)

    def _prefill_and_switch_to_paper(self) -> None:
        """Pre-populates order ticket with suggested parameters and opens Paper tab."""
        idx = self.cmb_order_pair.findData(self.active_pair)
        if idx >= 0:
            self.cmb_order_pair.setCurrentIndex(idx)

        # Read last prediction SL/TP
        ev = self.controller.evaluate_forex_pair(self.active_pair)
        pred = ev.get("prediction", {})
        sig = pred.get("signal", "BUY")
        if sig == "SELL":
            self.rb_sell.setChecked(True)
        else:
            self.rb_buy.setChecked(True)

        sl = float(pred.get("stop_loss_price", 0.0))
        tp = float(pred.get("take_profit_price", 0.0))
        if sl > 0:
            self.spn_sl.setValue(sl)
        if tp > 0:
            self.spn_tp.setValue(tp)

        self.subtabs.setCurrentIndex(4)

    def trigger_forex_scan(self) -> None:
        """Runs the multi-currency scanner in a background thread."""
        cat = self.cmb_scan_cat.currentText()
        sig = self.cmb_scan_sig.currentText()
        self.btn_run_scan.setEnabled(False)
        self.lbl_scan_status.setText("Scanning Forex Universe...")

        self._scan_worker = ForexWorkerThread(
            "SCAN",
            self.controller.scan_forex_market,
            category=cat,
            signal_filter=sig,
            limit=30,
        )
        self._scan_worker.finished_with_result.connect(self._on_scan_completed)
        self._scan_worker.failed.connect(self._on_scan_failed)
        self._scan_worker.start()

    def _on_scan_completed(self, action: str, result: Any) -> None:
        self.btn_run_scan.setEnabled(True)
        if not isinstance(result, dict):
            return

        ms = result.get("scan_duration_ms", 0.0)
        tot = result.get("total_pairs_scanned", 0)
        act = result.get("actionable_opportunities", 0)
        self.lbl_scan_status.setText(f"Scanned {tot} pairs in {ms:.0f} ms | {act} Actionable Opportunities Found")

        rows = result.get("rows", [])
        self.table_scanner.setRowCount(len(rows))
        for r, row in enumerate(rows):
            sym = row.get("symbol", "")
            disp = row.get("display_symbol", sym)
            cat = row.get("category", "")
            sig = row.get("signal", "NO_TRADE")
            conf = row.get("confidence_pct", 0)
            spread = row.get("spread_pips", 0.0)
            rr = row.get("risk_reward_ratio", 0.0)
            reg = row.get("regime", "")

            self.table_scanner.setItem(r, 0, QTableWidgetItem(str(row.get("rank", r + 1))))
            self.table_scanner.setItem(r, 1, QTableWidgetItem(disp))
            self.table_scanner.setItem(r, 2, QTableWidgetItem(cat))

            sig_item = QTableWidgetItem(sig)
            if sig == "BUY":
                sig_item.setForeground(QColor("#22C55E"))
            elif sig == "SELL":
                sig_item.setForeground(QColor("#EF4444"))
            else:
                sig_item.setForeground(QColor("#A0A0A0"))
            self.table_scanner.setItem(r, 3, sig_item)

            self.table_scanner.setItem(r, 4, QTableWidgetItem(f"{conf}%"))
            self.table_scanner.setItem(r, 5, QTableWidgetItem(f"{spread:.1f}"))
            self.table_scanner.setItem(r, 6, QTableWidgetItem(f"1:{rr:.1f}" if rr > 0 else "—"))
            self.table_scanner.setItem(r, 7, QTableWidgetItem(reg))

            btn = QPushButton("Open Chart")
            btn.setStyleSheet("background: #3987FF; color: white; padding: 2px 6px; border-radius: 3px; font-size: 10px;")
            btn.clicked.connect(lambda _, s=sym: self._select_pair_and_analyze(s))
            self.table_scanner.setCellWidget(r, 8, btn)

    def _on_scan_failed(self, action: str, error: str) -> None:
        self.btn_run_scan.setEnabled(True)
        self.lbl_scan_status.setText(f"Scan failed: {error}")

    def refresh_paper_trading(self) -> None:
        """Refreshes paper trading account KPIs, open positions, and margin status."""
        try:
            acct = self.controller.get_forex_paper_account()
            bal = acct.get("balance", 100000.0)
            eq = acct.get("equity", 100000.0)
            m_used = acct.get("margin_used", 0.0)
            f_margin = acct.get("free_margin", 100000.0)
            m_lvl = acct.get("margin_level_pct", 0.0)
            r_pnl = acct.get("realized_pnl", 0.0)
            u_pnl = acct.get("unrealized_pnl", 0.0)

            self.card_pt_balance.findChild(QLabel, "kpi_val").setText(f"${bal:,.2f}")
            self.card_pt_equity.findChild(QLabel, "kpi_val").setText(f"${eq:,.2f}")
            self.card_pt_equity.findChild(QLabel, "kpi_sub").setText(f"Floating P&L: ${u_pnl:+,.2f}")
            self.card_pt_margin.findChild(QLabel, "kpi_val").setText(f"${m_used:,.2f}")
            self.card_pt_margin.findChild(QLabel, "kpi_sub").setText(f"Free: ${f_margin:,.2f}")

            lvl_text = f"{m_lvl:,.1f}%" if m_lvl > 0 else "N/A (No Margin Used)"
            self.card_pt_level.findChild(QLabel, "kpi_val").setText(lvl_text)
            self.card_pt_realized.findChild(QLabel, "kpi_val").setText(f"${r_pnl:+,.2f}")

            # Populate Open Positions Table
            positions = self.controller.get_forex_paper_positions()
            self.table_positions.setRowCount(len(positions))
            for r, pos in enumerate(positions):
                pid = pos.get("position_id", "")
                sym = pos.get("symbol", "")
                side = pos.get("side", "")
                lots = float(pos.get("lots", 0.0))
                entry = float(pos.get("entry_price", 0.0))
                curr = float(pos.get("current_price", 0.0))
                sl = pos.get("stop_loss")
                tp = pos.get("take_profit")
                sl_tp_str = f"SL: {sl:.5f} | TP: {tp:.5f}" if (sl and tp) else "None"
                pnl = float(pos.get("unrealized_pnl_acc", 0.0))

                self.table_positions.setItem(r, 0, QTableWidgetItem(pid))
                self.table_positions.setItem(r, 1, QTableWidgetItem(sym))

                s_item = QTableWidgetItem(side)
                s_item.setForeground(QColor("#22C55E" if side == "BUY" else "#EF4444"))
                self.table_positions.setItem(r, 2, s_item)

                self.table_positions.setItem(r, 3, QTableWidgetItem(f"{lots:.2f}"))
                self.table_positions.setItem(r, 4, QTableWidgetItem(f"{entry:.5f}"))
                self.table_positions.setItem(r, 5, QTableWidgetItem(f"{curr:.5f}"))
                self.table_positions.setItem(r, 6, QTableWidgetItem(sl_tp_str))

                pnl_item = QTableWidgetItem(f"${pnl:+,.2f}")
                pnl_item.setForeground(QColor("#22C55E" if pnl >= 0 else "#EF4444"))
                self.table_positions.setItem(r, 7, pnl_item)

                # Close Button
                btn_close = QPushButton("Close")
                btn_close.setStyleSheet("background: #EF4444; color: white; padding: 2px 8px; border-radius: 3px; font-size: 10px;")
                btn_close.clicked.connect(lambda _, p=pid: self._close_paper_position(p))
                self.table_positions.setCellWidget(r, 8, btn_close)

        except Exception as exc:
            logger.error("Error refreshing paper trading tab: %s", exc)

    def _on_order_pair_changed(self, index: int) -> None:
        self._recalculate_order_preview()

    def _recalculate_order_preview(self) -> None:
        sym = str(self.cmb_order_pair.currentData())
        lots = self.spn_lots.value()
        spec = ForexRegistry.get(sym)
        if spec:
            jpy_rate = 155.0
            if spec.is_jpy_pair:
                try:
                    from paper_trading.currency import ExchangeRateService
                    jpy_rate = float(ExchangeRateService.get_instance().get_rate("USD", "JPY", allow_stale=True) or 155.0)
                except Exception:
                    jpy_rate = 155.0
            pip_val = lots * 10.0 if not spec.is_jpy_pair else (lots * 1000.0 / max(jpy_rate, 1.0))
            margin = (lots * spec.contract_size) / float(spec.max_leverage)
            self.lbl_order_preview.setText(
                f"Pip Value: ${pip_val:.2f} | Required Margin: ${margin:.2f} ({spec.max_leverage}:1 leverage)"
            )

    def _submit_paper_order(self) -> None:
        sym = str(self.cmb_order_pair.currentData())
        side = "BUY" if self.rb_buy.isChecked() else "SELL"
        lots = self.spn_lots.value()
        sl = self.spn_sl.value()
        tp = self.spn_tp.value()

        ok, msg = self.controller.submit_forex_paper_order(
            symbol=sym,
            side=side,
            lots=lots,
            stop_loss=sl,
            take_profit=tp,
        )
        if ok:
            QMessageBox.information(self, "Simulated Order Filled", msg)
            self.refresh_paper_trading()
        else:
            QMessageBox.warning(self, "Order Rejected", msg)

    def _close_paper_position(self, position_id: str) -> None:
        ok, msg = self.controller.close_forex_paper_position(position_id)
        if ok:
            self.refresh_paper_trading()
        else:
            QMessageBox.warning(self, "Close Failed", msg)

    def refresh_learning(self) -> None:
        """Refreshes continuous learning statistics and prediction outcomes."""
        try:
            summary = self.controller.get_forex_learning_summary()
            tot = summary.get("total_predictions", 0)
            res = summary.get("resolved_outcomes", 0)
            wr = summary.get("win_rate_pct", 0.0)

            self.card_lrn_recorded.findChild(QLabel, "kpi_val").setText(str(tot))
            self.card_lrn_resolved.findChild(QLabel, "kpi_val").setText(str(res))
            self.card_lrn_winrate.findChild(QLabel, "kpi_val").setText(f"{wr:.1f}%")

            recent_rows = summary.get("recent_outcomes", [])
            self.table_learning_ledger.setRowCount(len(recent_rows))
            for r, rec in enumerate(recent_rows):
                self.table_learning_ledger.setItem(r, 0, QTableWidgetItem(str(rec.get("prediction_id", ""))[:16]))
                self.table_learning_ledger.setItem(r, 1, QTableWidgetItem(str(rec.get("timestamp", ""))[:19]))
                self.table_learning_ledger.setItem(r, 2, QTableWidgetItem(str(rec.get("symbol", ""))))
                self.table_learning_ledger.setItem(r, 3, QTableWidgetItem(str(rec.get("signal", ""))))
                self.table_learning_ledger.setItem(r, 4, QTableWidgetItem(f"{float(rec.get('confidence_pct', 0.0)):.1f}%"))
                self.table_learning_ledger.setItem(r, 5, QTableWidgetItem(f"{float(rec.get('entry_price', 0.0)):.5f}"))
                out_str = str(rec.get("outcome", "PENDING"))
                out_item = QTableWidgetItem(out_str)
                if out_str == "WIN":
                    out_item.setForeground(QColor("#22C55E"))
                elif out_str == "LOSS":
                    out_item.setForeground(QColor("#EF4444"))
                else:
                    out_item.setForeground(QColor("#D6A84B"))
                self.table_learning_ledger.setItem(r, 6, out_item)
                ret_v = float(rec.get("return_pct", 0.0) or 0.0)
                self.table_learning_ledger.setItem(r, 7, QTableWidgetItem(f"{ret_v:+.2f}%"))

        except Exception as exc:
            logger.error("Error refreshing Forex learning: %s", exc)

    def test_provider_connections(self) -> None:
        """Pings all providers and updates connection diagnostics table."""
        try:
            health = self.controller.test_forex_providers()
            self.table_providers.setRowCount(len(health))
            for r, (name, h) in enumerate(health.items()):
                state = h.get("state", h.get("status", "UNCONFIGURED"))
                lat = h.get("latency_ms", 0.0)
                caps = ", ".join(h.get("capabilities", []))
                err = h.get("last_error", "") or "Operational"

                self.table_providers.setItem(r, 0, QTableWidgetItem(name))

                s_item = QTableWidgetItem(state)
                if state in ("CONNECTED", "ONLINE"):
                    s_item.setForeground(QColor("#22C55E"))
                elif state == "UNCONFIGURED":
                    s_item.setForeground(QColor("#A0A0A0"))
                else:
                    s_item.setForeground(QColor("#EF4444"))
                self.table_providers.setItem(r, 1, s_item)

                self.table_providers.setItem(r, 2, QTableWidgetItem(f"{lat:.1f} ms" if lat > 0 else "—"))
                self.table_providers.setItem(r, 3, QTableWidgetItem(caps))
                self.table_providers.setItem(r, 4, QTableWidgetItem(err))

        except Exception as exc:
            logger.error("Error testing provider connections: %s", exc)

    def _save_credentials(self) -> None:
        """Saves OANDA and AlphaVantage keys securely."""
        creds = {
            "OANDA_API_KEY": self.txt_oanda_key.text().strip(),
            "OANDA_ACCOUNT_ID": self.txt_oanda_account.text().strip(),
            "ALPHAVANTAGE_API_KEY": self.txt_av_key.text().strip(),
        }
        ok = self.controller.save_forex_credentials(creds)
        if ok:
            QMessageBox.information(self, "Credentials Saved", "Forex provider credentials updated successfully.")
            self.test_provider_connections()
        else:
            QMessageBox.critical(self, "Error", "Failed to save Forex provider credentials.")

    def shutdown_worker(self, timeout_ms: int = 5000) -> None:
        """Cancel and join active Forex background QThreads before window destruction."""
        for attr in ("_active_worker", "_scan_worker"):
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    worker.cancel()
                except Exception:
                    pass
                if worker.isRunning():
                    worker.wait(timeout_ms)
