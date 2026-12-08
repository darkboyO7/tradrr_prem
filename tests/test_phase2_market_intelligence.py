"""Phase 2 Master Acceptance Test Suite — Market Intelligence & Live Data Reliability.

Validates:
1. Complete Multi-Market Universe Discovery:
   - Full NSE equities, ETFs, and indices (~3,550+ instruments)
   - Full BSE equities with 6-digit scrip codes (~5,580+ instruments)
   - Cross-listed NSE/BSE mappings (~2,770+ companies linked by ISIN)
   - Expanded liquid Forex pairs (50 pairs: 30 core + 20 liquid crosses/exotics)
   - Expanded Crypto spot universe (66 pairs with Coinbase/Kraken/Binance venue attribution)
   - Quotex platform instrument separation and synthetic OTC quarantine
2. SearchableInstrumentRegistry query interface and statistics aggregation.
3. Strict live market data freshness classification (9 standard states).
4. Consecutive observation monitoring, clock skew, and feed stall detection.
5. Strict cross-exchange proxy substitution rejection (NSE != BSE).
6. Multi-market opportunity scanning and probabilistic ranking.
7. Desktop Unified Instrument Explorer view and subtab navigation.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
import pytest
from PySide6.QtWidgets import QApplication

from core.events import NormalizedQuoteEvent, NormalizedTradeEvent
from core.exceptions import DataIntegrityError
from core.instrument import MarketType
from core.symbol_resolver import SymbolResolver
from core.universe import CanonicalInstrumentRegistry, SearchableInstrumentRegistry, UniverseService
from data.market_state import DataFreshnessStatus, InstrumentMarketState, MarketStateService
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController
from forex.registry import ForexRegistry
from models.base import SignalAction
from signals.scanner import MarketScannerService


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


def test_complete_universe_counts_and_discovery() -> None:
    """Verify authoritative multi-market universe sizing and coverage."""
    stats = SearchableInstrumentRegistry.get_statistics()
    assert stats["total_instruments"] >= 9300
    assert stats["nse_count"] >= 3550
    assert stats["bse_count"] >= 5500
    assert stats["forex_count"] >= 50
    assert stats["crypto_count"] >= 60
    assert stats["quotex_count"] >= 35
    assert stats["cross_listed_count"] >= 2700


def test_forex_core_and_expanded_specifications() -> None:
    """Verify that core 30 pairs and expanded crosses/exotics resolve cleanly."""
    core = ForexRegistry.get_all_pairs()
    assert len(core) == 30

    expanded = ForexRegistry.get_all_expanded()
    assert len(expanded) >= 50

    gbpinr = ForexRegistry.get("GBPINR")
    assert gbpinr is not None
    assert gbpinr.display_name == "GBP/INR"
    assert gbpinr.pip_size == 0.01

    usdmxn = ForexRegistry.get("USDMXN")
    assert usdmxn is not None
    assert usdmxn.display_name == "USD/MXN"
    assert usdmxn.pip_size == 0.0001


def test_crypto_multi_venue_attribution() -> None:
    """Verify Crypto spot universe carries explicit venue mapping."""
    btc = SymbolResolver.resolve("CRYPTO:BTC-USD")
    assert btc is not None
    assert btc.metadata.get("coinbase_symbol") == "BTC-USD"
    assert btc.metadata.get("kraken_symbol") == "XXBTZUSD"
    assert btc.metadata.get("binance_symbol") == "BTCUSDT"
    assert btc.quote_currency == "USD"

    soleur = SymbolResolver.resolve("CRYPTO:SOL-EUR")
    assert soleur is not None
    assert soleur.quote_currency == "EUR"


def test_cross_listed_isin_linking_without_data_leakage() -> None:
    """Verify TCS is cross-listed on NSE and BSE via ISIN with separate canonical records."""
    tcs_nse = SymbolResolver.resolve("NSE:TCS")
    tcs_bse = SymbolResolver.resolve("BSE:532540")
    assert tcs_nse is not None
    assert tcs_bse is not None
    assert tcs_nse.market == MarketType.NSE
    assert tcs_bse.market == MarketType.BSE
    assert tcs_nse.canonical_symbol != tcs_bse.canonical_symbol

    company = CanonicalInstrumentRegistry.get_company(tcs_nse.metadata["isin"])
    assert company is not None
    assert "NSE" in company.exchanges
    assert "BSE" in company.exchanges
    assert "TCS" in company.nse_symbol
    assert company.bse_scrip_code == "532540"


def test_strict_cross_exchange_substitution_rejection() -> None:
    """Verify that attempting to feed BSE data into an NSE instrument is rejected."""
    svc = MarketStateService()
    now = datetime.now(UTC)

    bad_trade = NormalizedTradeEvent(
        trade_id="err_trade_001",
        symbol="NSE:TCS",
        price=3500.0,
        size=10.0,
        timestamp=now,
        received_at=now,
        provider="BSE_DATA_FEED",
    )
    with pytest.raises(DataIntegrityError) as exc_info:
        svc.on_trade(bad_trade)

    assert "Cross-exchange substitution rejected" in str(exc_info.value)


def test_data_freshness_classification_states() -> None:
    """Verify standard freshness classifier across multiple operational scenarios."""
    now = datetime.now(UTC)

    # 1. Invalid price
    s_inv, _ = MarketStateService.classify_data_freshness(
        MarketType.NSE, "NSE", now, True, last_price=-10.0
    )
    assert s_inv == DataFreshnessStatus.INVALID

    # 2. Inverted spread
    s_spread, _ = MarketStateService.classify_data_freshness(
        MarketType.FOREX, "FOREX", now, True, last_price=1.10, bid_price=1.12, ask_price=1.10
    )
    assert s_spread == DataFreshnessStatus.INVALID

    # 3. Future clock skew > 15s
    s_skew, _ = MarketStateService.classify_data_freshness(
        MarketType.CRYPTO, "COINBASE", now + timedelta(seconds=20), True, last_price=50000.0, now=now
    )
    assert s_skew == DataFreshnessStatus.INVALID

    # 4. Disconnected provider
    s_disc, _ = MarketStateService.classify_data_freshness(
        MarketType.NSE, "NSE", now, True, last_price=2500.0, connection_state="DISCONNECTED"
    )
    assert s_disc == DataFreshnessStatus.DISCONNECTED

    # 5. Closed market session
    s_closed, _ = MarketStateService.classify_data_freshness(
        MarketType.NSE, "NSE", now, False, last_price=2500.0
    )
    assert s_closed == DataFreshnessStatus.MARKET_CLOSED

    # 6. Feed stalled (5 unchanged cycles during open market)
    s_stall, _ = MarketStateService.classify_data_freshness(
        MarketType.CRYPTO, "COINBASE", now, True, last_price=50000.0, consecutive_unchanged_count=5
    )
    assert s_stall == DataFreshnessStatus.FEED_STALLED

    # 7. Live verified feed
    s_live, _ = MarketStateService.classify_data_freshness(
        MarketType.CRYPTO, "COINBASE", now, True, last_price=50000.0, consecutive_unchanged_count=0
    )
    assert s_live == DataFreshnessStatus.LIVE


def test_searchable_instrument_registry_filters() -> None:
    """Verify multi-criteria search filtering in SearchableInstrumentRegistry."""
    # Market filter
    nse_hits = SearchableInstrumentRegistry.search(market="NSE", limit=20)
    assert len(nse_hits) > 0
    assert all(h["market"] == "NSE" for h in nse_hits)

    # Forex filter
    fx_hits = SearchableInstrumentRegistry.search(market="FOREX", limit=30)
    assert len(fx_hits) >= 30
    assert all(h["market"] == "FOREX" for h in fx_hits)

    # Quotex quarantined filter
    qx_quarantined = SearchableInstrumentRegistry.search(query="MSFT_OTC", limit=1)
    assert len(qx_quarantined) == 1
    assert qx_quarantined[0]["data_capability_status"] == "QUARANTINED"
    assert qx_quarantined[0]["instrument_type"] == "QUOTEX_SYNTHETIC"


def test_multi_market_scanner_traversal() -> None:
    """Verify scanner evaluates opportunities across markets with probability breakdowns."""
    scanner = MarketScannerService()
    report = scanner.scan_market(market="ALL", limit=10, include_no_trade=True, record_predictions=False)
    assert report.total_scanned > 50
    assert len(report.all_evaluated) > 0

    first = report.all_evaluated[0]
    assert hasattr(first, "prob_up")
    assert hasattr(first, "prob_down")
    assert hasattr(first, "prob_neutral")
    assert hasattr(first, "risk_reward_ratio")
    assert isinstance(first.reasons, list)


def test_desktop_unified_instrument_explorer_gui() -> None:
    """Verify that the desktop window renders the 3-subtab container and populates the explorer table."""
    app = _get_qapp()
    ctrl = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(ctrl, auto_start_workers=False)

    try:
        assert hasattr(win, "data_monitor_tabs")
        assert win.data_monitor_tabs.count() == 3
        assert "Instrument Explorer" in win.data_monitor_tabs.tabText(0)
        assert "Quotex Underlying" in win.data_monitor_tabs.tabText(1)
        assert "Feed Reliability" in win.data_monitor_tabs.tabText(2)

        win._populate_explorer_table()
        assert win.explorer_table.rowCount() > 0
        assert win.explorer_table.columnCount() == 10

        win._populate_telemetry_table()
        assert hasattr(win, "telemetry_table")

    finally:
        win.close()
