"""Quotex Canonical Market Data Provider Adapter.

Adheres to Directive Section 5 (Phase Q3):
- Exposes the canonical MarketDataProvider interface.
- Fail-closed against unauthorized live connections (raises/records QUOTEX_UNSUPPORTED_API).
- Provides legitimate file-based import integration (DATA IMPORT MODE).
- Disabled by default.
- Zero synthetic live quotes; honest health and error tracking.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path
import threading
from typing import Any

from core.events import Candle, ProviderState, RawMarketEvent
from core.instrument import MarketType
from core.logging import get_logger
from core.symbol_resolver import SymbolResolver
from data.ingestion.base import MarketDataProvider
from market_data.providers.quotex.config import QuotexProviderConfig
from market_data.providers.quotex.exceptions import (
    QuotexErrorCode,
    QuotexNotConfiguredError,
    QuotexSymbolUnsupportedError,
    QuotexUnsupportedAPIError,
)
from market_data.providers.quotex.health import QuotexProviderHealth
from market_data.providers.quotex.importer import QuotexDataImporter
from market_data.providers.quotex.models import QuotexDataStatus
from market_data.providers.quotex.normalizer import QuotexNormalizer
from market_data.providers.quotex.symbols import QuotexSymbolRegistry

logger = get_logger(__name__)


class QuotexMarketDataProvider(MarketDataProvider):
    """Authoritative Quotex Market Data Provider Adapter."""

    _shared_instance: QuotexMarketDataProvider | None = None
    _singleton_lock = threading.RLock()

    @classmethod
    def get_instance(cls, stale_threshold_seconds: float | None = None) -> QuotexMarketDataProvider:
        """Return shared compliant Quotex import-mode provider synchronized with config."""
        cfg = QuotexProviderConfig.from_env()
        with cls._singleton_lock:
            if (
                cls._shared_instance is None
                or str(cls._shared_instance.config.import_directory) != str(cfg.import_directory)
            ):
                cls._shared_instance = cls(
                    config=cfg,
                    stale_threshold_seconds=stale_threshold_seconds or cfg.stale_threshold_seconds,
                )
            return cls._shared_instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._shared_instance = None

    def __init__(
        self,
        config: QuotexProviderConfig | None = None,
        api_key: str | None = None,
        stale_threshold_seconds: float = 30.0,
    ) -> None:
        self.config = config or QuotexProviderConfig.from_env()
        # Override threshold if passed
        effective_threshold = stale_threshold_seconds or self.config.stale_threshold_seconds
        super().__init__(name="quotex_provider", stale_threshold_seconds=effective_threshold)

        self.market_type = MarketType.QUOTEX
        self.importer = QuotexDataImporter(storage_dir=self.config.import_directory)
        self.health = QuotexProviderHealth(freshness_threshold_seconds=effective_threshold)
        self._raw_queue: list[RawMarketEvent] = []

    def is_market_open(self, dt: datetime | None = None) -> bool:
        """A platform schedule does not establish data availability."""
        return True

    def is_live_data_available(self, symbol: str) -> bool:
        """Quotex direct platform feed is unavailable (proxy substitution prohibited)."""
        return False

    def get_authorized_live_mode_status(self) -> dict[str, Any]:
        """Report honest availability of official authorized Quotex live market-data access."""
        return {
            "provider": "Quotex",
            "live_mode_status": "UNAVAILABLE",
            "official_api_documented": False,
            "authorized": False,
            "api_endpoint": None,
            "historical_import_mode": "ACTIVE",
            "execution_prohibited": True,
            "reason": (
                "Quotex (qxbroker.com) provides no official documented public REST API, WebSocket API, "
                "or developer API keys. Unofficial reverse-engineered protocols, browser automation, "
                "scraping, and binary-options execution are prohibited; Historical CSV/JSON Import mode remains active."
            ),
        }

    def get_external_data_boundary_report(self) -> dict[str, Any]:
        """Stage 11 formal boundary distinguishing Quotex OTC/NON_OTC from external FX & Crypto feeds."""
        base = self.get_authorized_live_mode_status()
        return {
            **base,
            "boundary_schema_version": "QUOTEX-EXTERNAL-BOUNDARY-v1.0",
            "scraping_or_unofficial_prohibited": True,
            "proxy_substitution_prohibited": True,
            "streams": {
                "QUOTEX_OTC": {
                    "source": "USER_HISTORICAL_IMPORT_ONLY",
                    "description": "Proprietary broker synthetic OTC pricing; isolated from external Forex/Crypto.",
                    "external_proxy_permitted": False,
                },
                "QUOTEX_NON_OTC": {
                    "source": "USER_HISTORICAL_IMPORT_ONLY",
                    "description": "Quotex displayed non-OTC instrument stream; never assumed identical to broker-external quotes.",
                    "external_proxy_permitted": False,
                },
                "EXTERNAL_FOREX": {
                    "source": "STANDALONE_FX_PROVIDER",
                    "description": "Authorized external interbank/FX feed kept strictly inside JARVIS Forex subsystem.",
                    "represented_as_quotex_quote": False,
                },
                "EXTERNAL_CRYPTO": {
                    "source": "STANDALONE_CRYPTO_PROVIDER",
                    "description": "Authorized external spot/exchange feed kept strictly outside Quotex OTC/Non-OTC tracks.",
                    "represented_as_quotex_quote": False,
                },
            },
            "acquisition_pathway": "USER_CSV_JSON_ZIP_AND_MONITORED_INBOX",
        }

    def record_analysis_prediction(self, record: dict[str, Any]) -> dict[str, Any]:
        """Persist read-only historical Quotex analysis prediction record into importer store."""
        return self.importer.record_analysis_prediction(record)

    def get_analysis_prediction_history(
        self, symbol: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Retrieve persisted historical Quotex analysis prediction records newest first."""
        return self.importer.get_analysis_prediction_history(symbol=symbol, limit=limit)

    async def connect(self, allow_direct: bool = False) -> None:
        """Connect adapter:
        - If allow_direct is requested: fails closed with QUOTEX_UNSUPPORTED_API.
        - If import mode: connects in DATA IMPORT MODE.
        """
        if allow_direct:
            err = QuotexUnsupportedAPIError("Quotex has no authorized public API for direct streaming.")
            self.health.record_error(err.code.value, err.message)
            self.set_state(ProviderState.DISCONNECTED)
            self.health.set_connection_status("UNSUPPORTED")
            raise err

        if not self.config.enabled:
            logger.warning("Quotex data provider is not enabled by default in config.")
            self.set_state(ProviderState.DISCONNECTED)
            self.health.set_connection_status("DISCONNECTED")
            return

        self.set_state(ProviderState.CONNECTED)
        self.health.set_connection_status("CONNECTED (IMPORT MODE)")
        self.health.reset_reconnection()
        logger.info("Quotex market data provider initialized in compliant DATA IMPORT MODE.")

    async def disconnect(self) -> None:
        """Gracefully disconnect provider and stop watchdog."""
        self.stop_watchdog()
        self.set_state(ProviderState.DISCONNECTED)
        self.health.set_connection_status("DISCONNECTED")
        logger.info("Quotex market data provider disconnected.")

    async def subscribe(self, symbols: list[str], channels: list[str]) -> None:
        """Record requested symbols without claiming a live broker subscription."""
        for s in symbols:
            # Validate against registry
            try:
                mapping = QuotexSymbolRegistry.resolve_symbol(s)
                self._subscribed_symbols.add(mapping.canonical_symbol)
            except QuotexSymbolUnsupportedError as exc:
                self.health.record_error(QuotexErrorCode.QUOTEX_SYMBOL_UNSUPPORTED.value, str(exc))
        self._subscribed_channels.update(channels)

    async def unsubscribe(self, symbols: list[str], channels: list[str]) -> None:
        for s in symbols:
            mapping = QuotexSymbolRegistry.get_mapping(s)
            canon = mapping.canonical_symbol if mapping else s
            self._subscribed_symbols.discard(canon)
        self._subscribed_channels.difference_update(channels)

    def import_csv_data(self, content: str, symbol: str, timeframe: str = "5m") -> int:
        """Import user-provided CSV content into persistent repository."""
        rec = self.importer.import_content_audited(
            content=content,
            fmt="csv",
            symbol=symbol,
            timeframe=timeframe,
            filename="inline_csv.csv",
            skip_invalid_rows=False,
        )
        self.health.record_success(count=int(rec["imported_count"]), symbol=symbol)
        self.touch_event()
        return int(rec["total_stored"])

    def import_json_data(self, content: str, symbol: str, timeframe: str = "5m") -> int:
        """Import user-provided JSON content into persistent repository."""
        rec = self.importer.import_content_audited(
            content=content,
            fmt="json",
            symbol=symbol,
            timeframe=timeframe,
            filename="inline_json.json",
            skip_invalid_rows=False,
        )
        self.health.record_success(count=int(rec["imported_count"]), symbol=symbol)
        self.touch_event()
        return int(rec["total_stored"])

    def import_file(
        self,
        file_path: Path | str,
        symbol: str | None = None,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
    ) -> dict[str, Any]:
        """Import and audit a local CSV or JSON file into the Quotex store."""
        rec = self.importer.import_file(
            file_path=file_path,
            symbol=symbol,
            timeframe=timeframe,
            skip_invalid_rows=skip_invalid_rows,
            attest_genuine_export=attest_genuine_export,
            source_timezone=source_timezone,
            source_evidence=source_evidence,
        )
        self.health.record_success(count=int(rec.get("imported_count", 0)), symbol=str(rec.get("canonical_symbol") or symbol or ""))
        self.touch_event()
        return rec

    def has_imported_data(self, symbol: str, timeframe: str | None = None) -> bool:
        """Return True iff genuine imported CSV/JSON candles exist for symbol (no proxy allowed)."""
        try:
            mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        except QuotexSymbolUnsupportedError:
            return False
        if timeframe:
            return len(self.importer.get_candles(mapping.canonical_symbol, timeframe=timeframe, limit=1)) > 0
        return any(
            len(self.importer.get_candles(mapping.canonical_symbol, timeframe=tf, limit=1)) > 0
            for tf in ("5m", "1m", "15m", "30m", "1h", "4h", "1d")
        )

    def get_imported_series_summary(self) -> list[dict[str, Any]]:
        """List all persisted imported Quotex (symbol, timeframe) datasets."""
        return self.importer.list_imported_series()

    def get_import_audit_history(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent Quotex import audit history records."""
        return self.importer.get_import_history(symbol=symbol, limit=limit)

    def fetch_live_quote_sync(self, symbol: str, timeout: float = 8.0) -> RawMarketEvent | None:
        """Return None rather than substitute an FX/crypto proxy or fabricate prices."""
        self.health.record_error(
            QuotexErrorCode.QUOTEX_DATA_UNAVAILABLE.value,
            f"Direct live quote unavailable for {symbol}",
        )
        return None

    def fetch_historical_candles_sync(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit: int = 240,
        timeout: float = 10.0,
    ) -> list[Candle]:
        """Fetch historical candles from compliant imported data repository."""
        try:
            mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        except QuotexSymbolUnsupportedError as exc:
            self.health.record_error(QuotexErrorCode.QUOTEX_SYMBOL_UNSUPPORTED.value, str(exc))
            return []

        imported = self.importer.get_candles(symbol=mapping.canonical_symbol, timeframe=timeframe, limit=limit)
        if imported:
            self.health.record_success(count=len(imported), symbol=mapping.canonical_symbol)
            return [QuotexNormalizer.to_core_candle(c) for c in imported]

        return []

    def fetch_multi_timeframe_candles_sync(
        self,
        symbol: str,
        timeframes: list[str] | None = None,
        limit: int = 120,
        timeout: float = 8.0,
    ) -> dict[str, list[Candle]]:
        """Fetch multi-timeframe candles from imported data without borrowing underlying proxies."""
        tfs = timeframes or ["5m", "15m", "30m", "1h", "4h", "1d"]
        res: dict[str, list[Candle]] = {}
        for tf in tfs:
            res[tf] = self.fetch_historical_candles_sync(symbol=symbol, timeframe=tf, limit=limit, timeout=timeout)
        return res

    async def get_historical_candles(
        self,
        symbol: str,
        timeframe: str,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[Candle]:
        """Async canonical interface for historical candle retrieval."""
        try:
            mapping = QuotexSymbolRegistry.resolve_symbol(symbol)
        except QuotexSymbolUnsupportedError:
            return []

        imported = self.importer.get_candles(
            symbol=mapping.canonical_symbol,
            timeframe=timeframe,
            start_time=start_time,
            end_time=end_time,
        )
        return [QuotexNormalizer.to_core_candle(c) for c in imported]

    async def stream_raw_events(self) -> AsyncGenerator[RawMarketEvent, None]:
        """Yield queued events (e.g. test fixtures); no live remote stream exists."""
        while self._raw_queue:
            yield self._raw_queue.pop(0)
            await asyncio.sleep(0)

    def push_mock_tick_for_test(self, symbol: str, price: float, payout: float = 0.85) -> None:
        """Queue an explicitly synthetic test fixture; never label it as market data."""
        resolved = SymbolResolver.resolve(symbol)
        clean_symbol = resolved.symbol if resolved else symbol
        now = datetime.now(UTC)
        event = RawMarketEvent(
            provider="synthetic_test_fixture",
            symbol=clean_symbol,
            channel="quote",
            received_at=now,
            raw_payload={
                "type": "test_fixture",
                "source_state": "SYNTHETIC_TEST_FIXTURE",
                "price": price,
                "payout": payout,
                "timestamp": now.timestamp(),
            },
        )
        self._raw_queue.append(event)

    def get_health_status(self) -> dict[str, Any]:
        """Return truthful telemetry dictionary for UI and auditing."""
        snap = self.health.get_telemetry_snapshot()
        all_mappings = QuotexSymbolRegistry.get_all_mappings()
        snap.update({
            "total_supported_instruments": len(all_mappings),
            "verified_mappings_count": len([m for m in all_mappings if m.status.value in ("SUPPORTED", "VERIFIED")]),
            "quarantined_instruments_count": len([m for m in all_mappings if m.status.value == "QUARANTINED"]),
            "is_market_open": self.is_market_open(),
            "provider_state": self._state.value,
        })
        return snap

    def shutdown(self) -> None:
        """Synchronously shutdown provider."""
        self.stop_watchdog()
        self.set_state(ProviderState.DISCONNECTED)
        self.health.set_connection_status("DISCONNECTED")
