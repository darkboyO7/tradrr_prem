"""JARVIS Desktop Design System & Theme Engine.

Centralized professional institutional matte-black design tokens, typography,
component styles, and master Qt stylesheet for the JARVIS Trading Terminal.
"""

from __future__ import annotations

from enum import Enum
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QTableWidget, QWidget


# =============================================================================
# 1. COLOR PALETTE DESIGN TOKENS (Section 2.1)
# =============================================================================

class JarvisColors:
    # Canvas & Surface
    CANVAS = "#090909"
    SIDEBAR = "#0D0D0D"
    TOP_NAV = "#0D0D0D"
    PANEL = "#141414"
    PANEL_ELEVATED = "#1B1B1B"
    INPUT_BG = "#111111"
    INPUT_FOCUS = "#181818"
    BORDER = "#2B2B2B"
    BORDER_SUBTLE = "#1F1F1F"
    BORDER_ACTIVE = "#3987FF"

    # Typography
    TEXT_PRIMARY = "#F2F2F2"
    TEXT_SECONDARY = "#A0A0A0"
    TEXT_MUTED = "#707070"
    TEXT_INVERTED = "#090909"

    # Accents & Signal Directives
    BLUE_ACCENT = "#3987FF"
    BLUE_HOVER = "#55A9FF"
    BLUE_SELECTED = "#1E293B"

    BUY = "#22C55E"
    BUY_BG = "#142918"
    BUY_BORDER = "#1B4D27"

    SELL = "#EF4444"
    SELL_BG = "#2A0E0E"
    SELL_BORDER = "#4D1B1B"

    NO_TRADE = "#D6A84B"
    NO_TRADE_BG = "#261B0B"
    NO_TRADE_BORDER = "#4D381B"

    # Safety & Governance
    LOCKED = "#A855F7"
    LOCKED_BG = "#241238"


# =============================================================================
# 2. TYPOGRAPHY HIERARCHY (Section 2.2)
# =============================================================================

class JarvisFonts:
    FONT_FAMILY = "Segoe UI"
    FONT_FAMILY_MONO = "Consolas"

    @staticmethod
    def app_title() -> QFont:
        f = QFont("Segoe UI", 16, QFont.Weight.Black)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.5)
        return f

    @staticmethod
    def workspace_title() -> QFont:
        return QFont("Segoe UI", 14, QFont.Weight.Bold)

    @staticmethod
    def panel_title() -> QFont:
        return QFont("Segoe UI", 11, QFont.Weight.Bold)

    @staticmethod
    def hero_price() -> QFont:
        f = QFont("Consolas", 24, QFont.Weight.Bold)
        return f

    @staticmethod
    def metric_value() -> QFont:
        f = QFont("Consolas", 16, QFont.Weight.Bold)
        return f

    @staticmethod
    def standard_body() -> QFont:
        return QFont("Segoe UI", 10)

    @staticmethod
    def secondary_label() -> QFont:
        return QFont("Segoe UI", 9)

    @staticmethod
    def badge() -> QFont:
        return QFont("Segoe UI", 8, QFont.Weight.Bold)

    @staticmethod
    def mono_tabular() -> QFont:
        return QFont("Consolas", 9)


# =============================================================================
# 3. STATUS BADGE VISUAL VOCABULARY (Section 2.5)
# =============================================================================

class StatusBadgeStyle(str, Enum):
    LIVE = "LIVE"
    CACHED = "CACHED"
    DELAYED = "DELAYED"
    STALE = "STALE"
    CLOSED = "CLOSED"
    DISCONNECTED = "DISCONNECTED"
    QUARANTINED = "QUARANTINED"
    SIMULATED = "SIMULATED"
    GOVERNANCE_LOCKED = "GOVERNANCE_LOCKED"
    BUY = "BUY"
    SELL = "SELL"
    NO_TRADE = "NO_TRADE"


def get_badge_stylesheet(style: StatusBadgeStyle | str) -> str:
    """Return standard badge QSS stylesheet for given status."""
    st = str(style).upper()
    if "LIVE" in st or st == "BUY":
        return (
            f"background-color: {JarvisColors.BUY_BG}; color: {JarvisColors.BUY}; "
            f"border: 1px solid {JarvisColors.BUY_BORDER}; border-radius: 4px; padding: 2px 7px; font-weight: bold; font-size: 10px;"
        )
    elif "QUARANTINE" in st or "DISCONNECT" in st or "ERROR" in st or st == "SELL":
        return (
            f"background-color: {JarvisColors.SELL_BG}; color: {JarvisColors.SELL}; "
            f"border: 1px solid {JarvisColors.SELL_BORDER}; border-radius: 4px; padding: 2px 7px; font-weight: bold; font-size: 10px;"
        )
    elif "STALE" in st or "DELAY" in st or "CLOSED" in st or "NO_TRADE" in st or "NO-TRADE" in st:
        return (
            f"background-color: {JarvisColors.NO_TRADE_BG}; color: {JarvisColors.NO_TRADE}; "
            f"border: 1px solid {JarvisColors.NO_TRADE_BORDER}; border-radius: 4px; padding: 2px 7px; font-weight: bold; font-size: 10px;"
        )
    elif "LOCK" in st or "GOVERNANCE" in st:
        return (
            f"background-color: {JarvisColors.LOCKED_BG}; color: {JarvisColors.LOCKED}; "
            f"border: 1px solid #4A1D6D; border-radius: 4px; padding: 2px 7px; font-weight: bold; font-size: 10px;"
        )
    elif "SIMULAT" in st or "INFO" in st or "ACTIVE" in st:
        return (
            f"background-color: #0F1E36; color: {JarvisColors.BLUE_ACCENT}; "
            f"border: 1px solid #1E3A6E; border-radius: 4px; padding: 2px 7px; font-weight: bold; font-size: 10px;"
        )
    else:  # CACHED / REFERENCE / NEUTRAL
        return (
            f"background-color: {JarvisColors.PANEL}; color: {JarvisColors.TEXT_SECONDARY}; "
            f"border: 1px solid {JarvisColors.BORDER}; border-radius: 4px; padding: 2px 7px; font-weight: bold; font-size: 10px;"
        )


# =============================================================================
# 4. MASTER QSS STYLESHEET (Section 2.1 - 2.4)
# =============================================================================

def get_application_stylesheet() -> str:
    """Return the complete institutional matte-black application stylesheet."""
    return f"""
    /* Core Application Canvas */
    QMainWindow, QWidget {{
        background-color: {JarvisColors.CANVAS};
        color: {JarvisColors.TEXT_PRIMARY};
        font-family: '{JarvisFonts.FONT_FAMILY}', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
        font-size: 12px;
    }}

    QFrame {{
        border: none;
    }}

    /* Tab Controls */
    QTabWidget::pane {{
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 6px;
        background-color: {JarvisColors.CANVAS};
    }}

    QTabBar::tab {{
        background-color: {JarvisColors.SIDEBAR};
        color: {JarvisColors.TEXT_SECONDARY};
        padding: 6px 14px;
        margin-right: 3px;
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
        font-weight: 600;
        font-size: 11px;
        border: 1px solid {JarvisColors.BORDER};
        border-bottom: none;
    }}

    QTabBar::tab:selected {{
        background-color: {JarvisColors.PANEL};
        color: {JarvisColors.BLUE_ACCENT};
        border-bottom: 2px solid {JarvisColors.BLUE_ACCENT};
    }}

    QTabBar::tab:hover:!selected {{
        background-color: {JarvisColors.PANEL_ELEVATED};
        color: {JarvisColors.TEXT_PRIMARY};
    }}

    /* Form Inputs */
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {JarvisColors.INPUT_BG};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 4px;
        padding: 5px 8px;
        color: {JarvisColors.TEXT_PRIMARY};
        font-size: 11px;
        selection-background-color: {JarvisColors.BLUE_ACCENT};
        selection-color: {JarvisColors.TEXT_PRIMARY};
    }}

    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {JarvisColors.BLUE_ACCENT};
        background-color: {JarvisColors.INPUT_FOCUS};
    }}

    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 18px;
        border-left: 1px solid {JarvisColors.BORDER};
    }}

    QComboBox QAbstractItemView {{
        background-color: {JarvisColors.PANEL};
        border: 1px solid {JarvisColors.BORDER};
        color: {JarvisColors.TEXT_PRIMARY};
        selection-background-color: {JarvisColors.BLUE_SELECTED};
        selection-color: {JarvisColors.BLUE_ACCENT};
    }}

    /* Buttons */
    QPushButton {{
        background-color: {JarvisColors.PANEL};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 4px;
        padding: 5px 12px;
        color: {JarvisColors.TEXT_PRIMARY};
        font-weight: 600;
        font-size: 11px;
    }}

    QPushButton:hover {{
        background-color: #202020;
        border-color: {JarvisColors.BLUE_ACCENT};
        color: {JarvisColors.BLUE_HOVER};
    }}

    QPushButton:pressed {{
        background-color: {JarvisColors.BLUE_SELECTED};
    }}

    QPushButton:disabled {{
        background-color: {JarvisColors.SIDEBAR};
        color: {JarvisColors.TEXT_MUTED};
        border-color: {JarvisColors.BORDER_SUBTLE};
    }}

    /* Tables */
    QTableWidget {{
        background-color: {JarvisColors.PANEL};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 4px;
        gridline-color: {JarvisColors.BORDER_SUBTLE};
        color: {JarvisColors.TEXT_PRIMARY};
        font-size: 11px;
        selection-background-color: {JarvisColors.BLUE_SELECTED};
        selection-color: {JarvisColors.TEXT_PRIMARY};
    }}

    QTableWidget::item {{
        padding: 4px 6px;
        border-bottom: 1px solid {JarvisColors.BORDER_SUBTLE};
    }}

    QTableWidget::item:selected {{
        background-color: {JarvisColors.BLUE_SELECTED};
        color: {JarvisColors.TEXT_PRIMARY};
    }}

    QHeaderView::section {{
        background-color: {JarvisColors.SIDEBAR};
        color: {JarvisColors.TEXT_SECONDARY};
        padding: 5px 6px;
        border: none;
        border-bottom: 1px solid {JarvisColors.BORDER};
        border-right: 1px solid {JarvisColors.BORDER_SUBTLE};
        font-weight: 700;
        font-size: 11px;
    }}

    /* Scrollbars */
    QScrollBar:vertical {{
        background-color: {JarvisColors.SIDEBAR};
        width: 7px;
        margin: 0;
    }}

    QScrollBar::handle:vertical {{
        background-color: {JarvisColors.BORDER};
        border-radius: 3px;
        min-height: 24px;
    }}

    QScrollBar::handle:vertical:hover {{
        background-color: {JarvisColors.BLUE_ACCENT};
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0;
    }}

    QScrollBar:horizontal {{
        background-color: {JarvisColors.SIDEBAR};
        height: 7px;
        margin: 0;
    }}

    QScrollBar::handle:horizontal {{
        background-color: {JarvisColors.BORDER};
        border-radius: 3px;
        min-width: 24px;
    }}

    QScrollBar::handle:horizontal:hover {{
        background-color: {JarvisColors.BLUE_ACCENT};
    }}

    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0;
    }}

    /* Group Boxes */
    QGroupBox {{
        font-weight: bold;
        color: {JarvisColors.TEXT_PRIMARY};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 6px;
        margin-top: 10px;
        padding-top: 12px;
        background-color: {JarvisColors.PANEL};
        font-size: 11px;
    }}

    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        padding: 0 6px;
        color: {JarvisColors.BLUE_ACCENT};
    }}

    /* Text Edits */
    QTextEdit {{
        background-color: {JarvisColors.PANEL};
        color: {JarvisColors.TEXT_PRIMARY};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 4px;
        padding: 8px;
        font-family: '{JarvisFonts.FONT_FAMILY_MONO}', Consolas, monospace;
        font-size: 11px;
        selection-background-color: {JarvisColors.BLUE_SELECTED};
    }}

    /* Progress Bars */
    QProgressBar {{
        background-color: {JarvisColors.PANEL};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 3px;
        text-align: center;
        color: {JarvisColors.TEXT_PRIMARY};
        font-size: 10px;
        font-weight: bold;
    }}

    QProgressBar::chunk {{
        background-color: {JarvisColors.BLUE_ACCENT};
        border-radius: 2px;
    }}

    /* Splitter */
    QSplitter::handle {{
        background-color: {JarvisColors.BORDER};
    }}
    QSplitter::handle:hover {{
        background-color: {JarvisColors.BLUE_ACCENT};
    }}

    /* Tooltips */
    QToolTip {{
        background-color: {JarvisColors.PANEL_ELEVATED};
        color: {JarvisColors.TEXT_PRIMARY};
        border: 1px solid {JarvisColors.BORDER};
        border-radius: 4px;
        padding: 4px 8px;
        font-size: 11px;
    }}
    """
