"""Trading Intelligence Platform - Real-Time Market State Service.

Maintains live, continuously updated rolling market states for all subscribed instruments:
- Latest price, bid, ask, spread, tick timestamp, and data freshness age
- In-memory rolling multi-timeframe candles (1m, 5m, 15m, 1h, 1d)
- Moving volatility, ATR, and volume velocity
- Automatic staleness detection (flags DATA_STALE)
- Dynamic live & historical synchronization from NSE, BSE, Forex, Quotex, and Crypto providers
"""

import functools
import json
import math
import threading
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import UTC, datetime, time
from enum import Enum
from zoneinfo import ZoneInfo
from typing import Any

from pydantic import BaseModel, Field

from core.config import settings
from core.exceptions import DataIntegrityError
from core.events import Candle, DataSourceState, FeedState, NormalizedQuoteEvent, NormalizedTradeEvent, RawMarketEvent
from core.instrument import Instrument, MarketType
from core.logging import get_logger
from core.symbol_resolver import SymbolResolver
from core.universe import UniverseService
from data.ingestion.bse import BSEDataProvider
from data.ingestion.forex import ForexDataProvider
from data.ingestion.nse import NSEDataProvider
from data.ingestion.quotex import QuotexDataProvider
from data.normalization.normalizer import EventNormalizer

logger = get_logger(__name__)


def _synchronized_state(fn):
    """Ensure re-entrant per-service thread safety for MarketStateService mutations and snapshots."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        lock = getattr(self, "_lock", None)
        if lock is None:
            return fn(self, *args, **kwargs)
        with lock:
            return fn(self, *args, **kwargs)

    return wrapper


class DataFreshnessStatus(str, Enum):
    """Standard data freshness classifications across all market venues."""
    LIVE = "LIVE"
    DELAYED = "DELAYED"
    CACHED = "CACHED"
    HISTORICAL = "HISTORICAL"
    PRE_MARKET = "PRE-MARKET"
    MARKET_CLOSED = "MARKET CLOSED"
    DISCONNECTED = "DISCONNECTED"
    UNAVAILABLE = "UNAVAILABLE"
    INVALID = "INVALID"
    FEED_STALLED = "FEED_STALLED"


class InstrumentMarketState(BaseModel):
    """Live operational telemetry and market state for an instrument."""

    symbol: str
    canonical_symbol: str
    market: MarketType
    provider: str = "unknown"
    connection_state: str = "CONNECTED"
    session_open: bool = True
    last_price: float = 0.0
    bid_price: float | None = None
    ask_price: float | None = None
    spread: float | None = None
    spread_pct: float | None = None
    source_state: str = DataSourceState.LIVE_VERIFIED.value
    feed_state: str = FeedState.UNAVAILABLE.value
    last_tick_time: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_candle_time: datetime | None = None
    event_timestamp: datetime | None = None
    received_at: datetime | None = None
    provider_event_timestamp: datetime | None = None
    provider_publication_timestamp: datetime | None = None
    reception_timestamp: datetime | None = None
    processing_timestamp: datetime | None = None
    storage_timestamp: datetime | None = None
    last_successful_update: datetime | None = None
    last_valid_observation: datetime | None = None
    staleness_reason: str | None = None
    data_age_seconds: float = 0.0
    is_stale: bool = False
    previous_price: float | None = None
    previous_provider_event_timestamp: datetime | None = None
    observation_changed: bool = False
    consecutive_unchanged_count: int = 0
    volume_24h: float = 0.0
    rolling_candles_1m: list[dict[str, Any]] = Field(default_factory=list)
    rolling_candles_5m: list[dict[str, Any]] = Field(default_factory=list)
    rolling_candles_15m: list[dict[str, Any]] = Field(default_factory=list)
    rolling_candles_1h: list[dict[str, Any]] = Field(default_factory=list)
    rolling_candles_4h: list[dict[str, Any]] = Field(default_factory=list)
    rolling_candles_1d: list[dict[str, Any]] = Field(default_factory=list)
    atr_14: float = 0.0
    volatility_pct: float = 0.0
    developing_day: dict[str, Any] = Field(default_factory=dict)
    mtf_context: dict[str, Any] = Field(default_factory=dict)
    clock_skew_seconds: float = 0.0
    clock_skew_detected: bool = False
    timestamp_valid: bool = True
    timestamp_invalid_reason: str | None = None
    venue: str | None = None
    session_phase: str = "REGULAR" 
    data_freshness_status: str = "LIVE"
    feed_stalled: bool = False
    cross_exchange_violation: bool = False
    out_of_order_timestamp_detected: bool = False

    @property
    def last_timestamp(self) -> datetime:
        return self.event_timestamp or self.last_tick_time or (self.last_candle_time if self.last_candle_time else self.last_tick_time)


class MarketStateService:
    """Singleton coordinator storing live continuous market states across venues."""

    _instance: "MarketStateService | None" = None
    _singleton_lock = threading.RLock()
    _CRYPTO_CACHE_LOCK = threading.RLock()
    _CRYPTO_CANDLE_CACHE: dict[tuple[str, str], tuple[float, list[Candle]]] = {}

    @classmethod
    def calculate_observation_age_and_skew(
        cls,
        ev_ts: datetime,
        received_at: datetime | None = None,
        now: datetime | None = None,
        tolerance_seconds: float = 5.0,
    ) -> tuple[float, float, bool, bool, str | None]:
        """Accurately calculate observation age and detect clock skew without silent clamping.

        Returns: (data_age_seconds, clock_skew_seconds, clock_skew_detected, timestamp_valid, invalid_reason)
        """
        now_dt = now or datetime.now(UTC)
        ev_clean = ev_ts if ev_ts.tzinfo else ev_ts.replace(tzinfo=UTC)
        raw_diff = (now_dt - ev_clean).total_seconds()
        if raw_diff < 0:
            clock_skew = abs(raw_diff)
            if clock_skew <= tolerance_seconds:
                rec_dt = received_at or now_dt
                rec_clean = rec_dt if rec_dt.tzinfo else rec_dt.replace(tzinfo=UTC)
                age_sec = max(0.0, (now_dt - rec_clean).total_seconds())
                return age_sec, round(clock_skew, 4), True, True, None
            else:
                return clock_skew, round(clock_skew, 4), True, False, f"Clock skew {clock_skew:.2f}s exceeds tolerance {tolerance_seconds:.1f}s"
        else:
            return raw_diff, 0.0, False, True, None

    def __init__(self, stale_threshold_seconds: float = 60.0) -> None:
        self._lock = threading.RLock()
        self.stale_threshold_seconds = stale_threshold_seconds
        self._states: dict[str, InstrumentMarketState] = {}
        self._raw_ticks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._max_ticks = 1000
        self._max_candles = 300
        self._normalizer = EventNormalizer()
        self._nse_provider = NSEDataProvider(stale_threshold_seconds=stale_threshold_seconds)
        self._bse_provider = BSEDataProvider(stale_threshold_seconds=stale_threshold_seconds)
        self._forex_provider = ForexDataProvider(stale_threshold_seconds=stale_threshold_seconds)
        self._quotex_provider = QuotexDataProvider.get_instance(stale_threshold_seconds=stale_threshold_seconds)

    @classmethod
    def get_instance(cls) -> "MarketStateService":
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = MarketStateService()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None
            with cls._CRYPTO_CACHE_LOCK:
                cls._CRYPTO_CANDLE_CACHE.clear()

    @classmethod
    def classify_data_freshness(
        cls,
        market: MarketType,
        provider: str | None,
        event_timestamp: datetime | None,
        session_open: bool,
        last_price: float | None = None,
        bid_price: float | None = None,
        ask_price: float | None = None,
        connection_state: str = "CONNECTED",
        stale_threshold_seconds: float = 60.0,
        is_delayed_provider: bool = False,
        consecutive_unchanged_count: int = 0,
        now: datetime | None = None,
    ) -> tuple[DataFreshnessStatus, str]:
        """Strictly classify data freshness into one of 9 authoritative states:
        LIVE, DELAYED, CACHED, HISTORICAL, PRE-MARKET, MARKET CLOSED, DISCONNECTED, UNAVAILABLE, INVALID, FEED_STALLED.
        """
        now_dt = now or datetime.now(UTC)
        p_low = (provider or "").lower()

        # 1. Quotex synthetic OTC feeds or unimported feeds (proxy substitution prohibited)
        if market == MarketType.QUOTEX:
            is_imported = "import" in p_low and last_price is not None and math.isfinite(last_price) and last_price > 0.0
            if is_imported:
                return DataFreshnessStatus.HISTORICAL, "Imported CSV/JSON historical data (direct live feed unavailable)"
            return DataFreshnessStatus.UNAVAILABLE, "Quotex platform live feed is unavailable (proxy substitution prohibited)"

        # 2. Corrupt, non-positive, NaN/Inf prices, or inverted bid/ask spreads
        if last_price is None or math.isnan(last_price) or math.isinf(last_price) or last_price <= 0.0:
            return DataFreshnessStatus.INVALID, f"Invalid price observation: {last_price}"
        if bid_price is not None and ask_price is not None and bid_price > ask_price and ask_price > 0.0:
            return DataFreshnessStatus.INVALID, f"Inverted spread: bid {bid_price} > ask {ask_price}"

        # 3. Future clock skew > 15 seconds
        if event_timestamp is not None:
            ev_ts = event_timestamp if event_timestamp.tzinfo else event_timestamp.replace(tzinfo=UTC)
            clock_skew = (ev_ts - now_dt).total_seconds()
            if clock_skew > 15.0:
                return DataFreshnessStatus.INVALID, f"Future clock skew {clock_skew:.2f}s exceeds critical threshold 15.0s"

        # 4. Connection state failures
        if connection_state in ("DISCONNECTED", "RECONNECTING", "ERROR", "FAILED"):
            return DataFreshnessStatus.DISCONNECTED, f"Provider connection dropped or failed ({connection_state})"

        # 5. Pre-market detection for Indian Equities (NSE/BSE 09:00 - 09:15 IST on trading days)
        # Only classify as PRE_MARKET when the observation itself is fresh; previous-day / holiday closes remain CACHED/STALE.
        if market in (MarketType.NSE, MarketType.BSE):
            kolkata_now = now_dt.astimezone(ZoneInfo("Asia/Kolkata"))
            if kolkata_now.weekday() in (0, 1, 2, 3, 4):
                if time(9, 0) <= kolkata_now.time() < time(9, 15):
                    if event_timestamp is not None:
                        ev_clean_pm = event_timestamp if event_timestamp.tzinfo else event_timestamp.replace(tzinfo=UTC)
                        if (now_dt - ev_clean_pm).total_seconds() <= stale_threshold_seconds:
                            return DataFreshnessStatus.PRE_MARKET, "NSE/BSE Pre-market session active (09:00 - 09:15 IST)"

        # 6. Market session closed
        if not session_open:
            return DataFreshnessStatus.MARKET_CLOSED, "Market session closed; displaying last verified historical close"

        # 7. Historical EOD / bhavcopy archive
        if any(w in p_low for w in ("bhavcopy", "eod", "archive")):
            return DataFreshnessStatus.HISTORICAL, "Historical EOD / bhavcopy data"

        # 8. Local cache / fallback
        if any(w in p_low for w in ("cache", "disk", "fallback")):
            return DataFreshnessStatus.CACHED, "Data loaded from local offline cache snapshot"

        # 9. Feed stall detection (consecutive unchanged observations with identical price and timestamp during open market)
        if consecutive_unchanged_count >= 5:
            return DataFreshnessStatus.FEED_STALLED, f"Feed stalled: {consecutive_unchanged_count} consecutive unchanged cycles during open market"

        # 10. Explicitly delayed feeds
        if is_delayed_provider or "delayed" in p_low or any(w in p_low for w in ("reference", "fixer", "ecb")):
            return DataFreshnessStatus.DELAYED, "Feed is delayed by exchange or provider"

        # 11. Stale timestamp calculation
        if event_timestamp is None:
            return DataFreshnessStatus.UNAVAILABLE, "No event timestamp available"

        ev_clean = event_timestamp if event_timestamp.tzinfo else event_timestamp.replace(tzinfo=UTC)
        age_sec = max(0.0, (now_dt - ev_clean).total_seconds())

        if age_sec > stale_threshold_seconds:
            return DataFreshnessStatus.CACHED, f"Data stale ({age_sec:.1f}s > {stale_threshold_seconds:.1f}s); treated as cached snapshot"

        return DataFreshnessStatus.LIVE, f"Verified real-time feed (latency {age_sec:.2f}s)"

    @classmethod
    def derive_feed_state(
        cls,
        market: MarketType,
        provider: str | None,
        event_timestamp: datetime | None,
        session_open: bool,
        last_price: float | None = None,
        connection_state: str = "CONNECTED",
        stale_threshold_seconds: float = 60.0,
        is_delayed_provider: bool = False,
    ) -> tuple[FeedState, str]:
        """Classify every instrument feed into one of seven explicit states.

        - LIVE: genuine verified real-time data within acceptable staleness limits
        - DELAYED: data known to be delayed by exchange or provider
        - CACHED: historical or previous-close data served from cache
        - STALE: live feed that has exceeded its update interval
        - DISCONNECTED: provider connection lost or not responding
        - ERROR: feed returned invalid, corrupt, or unparseable data
        - UNAVAILABLE: no provider configured or instrument not found / unsupported
        """
        p_low = (provider or "").lower()

        # 1. Quotex: Strictly no proxying from crypto or forex. Imported historical CSV/JSON classified CACHED only.
        if market == MarketType.QUOTEX:
            is_imported = "import" in p_low and last_price is not None and math.isfinite(last_price) and last_price > 0.0
            if is_imported:
                return FeedState.CACHED, "Imported CSV/JSON historical data (direct Quotex platform feed unavailable)"
            return FeedState.UNAVAILABLE, "Direct Quotex platform feed is unavailable (proxy substitution prohibited)"

        # 2. Invalid or missing price
        if last_price is None or math.isnan(last_price) or last_price <= 0.0:
            return FeedState.UNAVAILABLE, "No valid positive price observation available"

        # 3. Connection error
        if connection_state in ("ERROR", "FAILED"):
            return FeedState.ERROR, f"Feed error: Provider connection in state {connection_state}"

        # 4. Disconnected / Reconnecting
        if connection_state in ("DISCONNECTED", "RECONNECTING"):
            return FeedState.DISCONNECTED, f"Provider connection state is {connection_state}"

        # 5. Explicitly cached / historical sources
        if any(w in p_low for w in ("cache", "historical", "bhavcopy", "fallback", "disk")):
            return FeedState.CACHED, "Observation served from offline cache or historical fallback"

        # 6. Closed session
        if not session_open:
            return FeedState.CACHED, "Market session closed; displaying last verified historical observation"

        # 7. Explicitly delayed provider or reference feed
        if is_delayed_provider or "delayed" in p_low or any(w in p_low for w in ("reference", "fixer", "ecb")):
            return FeedState.DELAYED, "Feed is delayed by exchange/provider or daily reference only"

        # 8. Freshness verification from actual provider event timestamp
        now = datetime.now(UTC)
        if event_timestamp is None:
            return FeedState.UNAVAILABLE, "No provider event timestamp available"

        ev_ts = event_timestamp if event_timestamp.tzinfo else event_timestamp.replace(tzinfo=UTC)
        raw_diff = (now - ev_ts).total_seconds()
        if raw_diff < -5.0:
            return FeedState.ERROR, f"Future timestamp exceeds tolerance (skew {abs(raw_diff):.2f}s > 5.0s)"
        data_age = max(0.0, raw_diff)

        if data_age > stale_threshold_seconds:
            return FeedState.STALE, f"Feed age ({data_age:.1f}s) exceeded stale threshold ({stale_threshold_seconds:.1f}s)"

        # 9. Verified real-time live data
        return FeedState.LIVE, f"Verified real-time feed (latency {data_age:.2f}s)"

    @classmethod
    def derive_source_state(
        cls,
        market: MarketType,
        provider: str | None,
        is_stale: bool,
        last_price: float | None = None,
        connection_state: str = "CONNECTED",
        session_open: bool = True,
        event_timestamp: datetime | None = None,
        stale_threshold_seconds: float = 60.0,
    ) -> DataSourceState:
        """Derive explicit, standardized source provenance classification aligned with feed state."""
        p_low = (provider or "").lower()
        if last_price is None or math.isnan(last_price) or last_price <= 0.0:
            return DataSourceState.UNAVAILABLE
        if is_stale:
            return DataSourceState.STALE
        if "proxy" in p_low:
            return DataSourceState.PROXY
        if any(w in p_low for w in ("reference", "fixer", "ecb")):
            return DataSourceState.REFERENCE_ONLY
        if any(w in p_low for w in ("cache", "bhavcopy", "historical", "import")):
            return DataSourceState.CACHED

        now = datetime.now(UTC)
        ev_ts = event_timestamp or now
        feed_st, _ = cls.derive_feed_state(
            market=market,
            provider=provider,
            event_timestamp=ev_ts,
            session_open=session_open,
            last_price=last_price,
            connection_state=connection_state,
            stale_threshold_seconds=stale_threshold_seconds,
        )
        if feed_st == FeedState.LIVE:
            return DataSourceState.LIVE_VERIFIED
        if feed_st == FeedState.DELAYED:
            return DataSourceState.DELAYED
        if feed_st == FeedState.CACHED:
            return DataSourceState.CACHED
        if feed_st == FeedState.STALE:
            return DataSourceState.STALE
        if feed_st == FeedState.ERROR:
            return DataSourceState.INVALID
        return DataSourceState.UNAVAILABLE

    def _resolve_with_provider(self, symbol: str, provider: str = "") -> tuple[str, Instrument | None]:
        """Resolve symbol taking provider hint into account for cross-listed NSE/BSE symbols."""
        p_low = provider.lower()
        query = symbol
        if ":" not in symbol:
            if "bse" in p_low:
                query = f"BSE:{symbol}"
            elif "nse" in p_low:
                query = f"NSE:{symbol}"
            elif "forex" in p_low:
                query = f"FX:{symbol}"
            elif "quotex" in p_low:
                query = f"QUOTEX:{symbol}"

        inst = UniverseService.resolve_arbitrary_stock(query) or SymbolResolver.resolve(symbol)
        canon = inst.canonical_symbol if inst else query
        return canon, inst

    @_synchronized_state
    def on_quote(self, quote: NormalizedQuoteEvent) -> None:
        """Process incoming live normalized quote / spread event."""
        canon, inst = self._resolve_with_provider(quote.symbol, quote.provider)
        # Cross-exchange verification (reject cross-exchange proxy substitution)
        prov_u = str(quote.provider or "").upper()
        if (canon.startswith("NSE:") and ("BSE" in prov_u or (quote.symbol.isdigit() and len(quote.symbol) == 6))) or \
           (canon.startswith("BSE:") and "NSE" in prov_u):
            logger.error("Cross-exchange proxy substitution rejected", canon=canon, provider=quote.provider)
            raise DataIntegrityError(
                f"Cross-exchange substitution rejected: received {quote.provider} data for {canon}",
                details={"canonical_symbol": canon, "provider": quote.provider},
            )

        now = datetime.now(UTC)
        has_bid = quote.bid_price is not None and quote.bid_price > 0
        has_ask = quote.ask_price is not None and quote.ask_price > 0

        if has_bid and has_ask and quote.bid_price <= quote.ask_price:
            mid = (quote.bid_price + quote.ask_price) / 2.0
            spread = quote.ask_price - quote.bid_price
            spread_pct = (spread / mid) * 100.0 if mid > 0 else 0.0
        elif has_bid:
            mid = quote.bid_price
            spread = None
            spread_pct = None
        elif has_ask:
            mid = quote.ask_price
            spread = None
            spread_pct = None
        else:
            mid = None
            spread = None
            spread_pct = None

        ev_ts = quote.exchange_timestamp or quote.timestamp
        now = datetime.now(UTC)
        age_sec, skew_sec, skew_det, ts_val, ts_reason = self.calculate_observation_age_and_skew(
            ev_ts, quote.received_at, now
        )

        if canon not in self._states:
            market = inst.market if inst else MarketType.CRYPTO
            self._states[canon] = InstrumentMarketState(
                symbol=inst.symbol if inst else quote.symbol,
                canonical_symbol=canon,
                market=market,
                provider=quote.provider,
                connection_state="CONNECTED",
                last_price=mid if (mid is not None and mid > 0) else 0.0,
                bid_price=quote.bid_price,
                ask_price=quote.ask_price,
                spread=spread,
                spread_pct=round(spread_pct, 4) if spread_pct is not None else None,
                last_tick_time=quote.timestamp,
                event_timestamp=ev_ts,
                received_at=quote.received_at or now,
                provider_event_timestamp=ev_ts,
                reception_timestamp=quote.received_at or now,
                processing_timestamp=now,
                storage_timestamp=now,
                last_successful_update=now,
                last_valid_observation=now if (mid is not None and mid > 0) else None,
                data_age_seconds=age_sec,
                is_stale=age_sec > self.stale_threshold_seconds,
                previous_price=None,
                previous_provider_event_timestamp=None,
                observation_changed=True,
                consecutive_unchanged_count=0,
            )
        else:
            state = self._states[canon]
            state.provider = quote.provider or state.provider
            state.bid_price = quote.bid_price
            state.ask_price = quote.ask_price

            # Observation change tracking
            price_changed = bool(mid is not None and mid > 0 and state.last_price != mid)
            ts_changed = bool(state.provider_event_timestamp != ev_ts)
            state.previous_price = state.last_price
            state.previous_provider_event_timestamp = state.provider_event_timestamp
            state.observation_changed = price_changed or ts_changed
            if state.observation_changed:
                state.consecutive_unchanged_count = 0
            else:
                state.consecutive_unchanged_count += 1

            if mid is not None and mid > 0:
                # On equity markets (NSE/BSE), last traded price (LTP) is authoritative; only update if not yet set
                if state.market in (MarketType.FOREX, MarketType.CRYPTO) or state.last_price <= 0:
                    state.last_price = mid
                state.last_valid_observation = now
            state.spread = spread
            state.spread_pct = round(spread_pct, 4) if spread_pct is not None else None
            state.last_tick_time = quote.timestamp
            state.event_timestamp = ev_ts
            state.received_at = quote.received_at or now
            state.provider_event_timestamp = ev_ts
            state.reception_timestamp = quote.received_at or now
            state.processing_timestamp = now
            state.storage_timestamp = now
            state.last_successful_update = now
            state.data_age_seconds = age_sec
            state.is_stale = age_sec > self.stale_threshold_seconds or not ts_val
            state.clock_skew_seconds = skew_sec
            state.clock_skew_detected = skew_det
            state.timestamp_valid = ts_val
            state.timestamp_invalid_reason = ts_reason or not ts_val
            state.clock_skew_seconds = skew_sec
            state.clock_skew_detected = skew_det
            state.timestamp_valid = ts_val
            state.timestamp_invalid_reason = ts_reason

        st = self._states[canon]
        feed_st, reason = self.derive_feed_state(
            market=st.market,
            provider=st.provider,
            event_timestamp=ev_ts,
            session_open=st.session_open,
            last_price=st.last_price,
            connection_state=st.connection_state,
            stale_threshold_seconds=self.stale_threshold_seconds,
        )
        st.feed_state = feed_st.value
        st.staleness_reason = reason
        st.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
        st.source_state = self.derive_source_state(
            market=st.market,
            provider=st.provider,
            is_stale=st.is_stale,
            last_price=st.last_price,
            connection_state=st.connection_state,
            session_open=st.session_open,
            event_timestamp=ev_ts,
            stale_threshold_seconds=self.stale_threshold_seconds,
        ).value
        fresh_status, fresh_reason = self.classify_data_freshness(
            market=st.market,
            provider=st.provider,
            event_timestamp=ev_ts,
            session_open=st.session_open,
            last_price=st.last_price,
            bid_price=st.bid_price,
            ask_price=st.ask_price,
            connection_state=st.connection_state,
            stale_threshold_seconds=self.stale_threshold_seconds,
            consecutive_unchanged_count=st.consecutive_unchanged_count,
            now=now,
        )
        st.data_freshness_status = fresh_status.value
        st.feed_stalled = (fresh_status == DataFreshnessStatus.FEED_STALLED)

    @_synchronized_state
    def on_trade(self, trade: NormalizedTradeEvent) -> None:
        """Process incoming live normalized trade execution event."""
        canon, inst = self._resolve_with_provider(trade.symbol, trade.provider)
        # Cross-exchange verification (reject cross-exchange proxy substitution)
        prov_u = str(trade.provider or "").upper()
        if (canon.startswith("NSE:") and ("BSE" in prov_u or (trade.symbol.isdigit() and len(trade.symbol) == 6))) or \
           (canon.startswith("BSE:") and "NSE" in prov_u):
            logger.error("Cross-exchange proxy substitution rejected", canon=canon, provider=trade.provider)
            raise DataIntegrityError(
                f"Cross-exchange substitution rejected: received {trade.provider} data for {canon}",
                details={"canonical_symbol": canon, "provider": trade.provider},
            )

        now = datetime.now(UTC)
        market = inst.market if inst else MarketType.CRYPTO
        ev_ts = trade.timestamp
        age_sec, skew_sec, skew_det, ts_val, ts_reason = self.calculate_observation_age_and_skew(
            ev_ts, trade.received_at, now
        )

        if canon not in self._states:
            self._states[canon] = InstrumentMarketState(
                symbol=inst.symbol if inst else trade.symbol,
                canonical_symbol=canon,
                market=market,
                provider=trade.provider,
                connection_state="CONNECTED",
                last_price=trade.price,
                bid_price=None,
                ask_price=None,
                spread=None,
                spread_pct=None,
                last_tick_time=trade.timestamp,
                event_timestamp=ev_ts,
                received_at=trade.received_at or now,
                provider_event_timestamp=ev_ts,
                reception_timestamp=trade.received_at or now,
                processing_timestamp=now,
                storage_timestamp=now,
                last_successful_update=now,
                last_valid_observation=now if trade.price > 0 else None,
                data_age_seconds=age_sec,
                is_stale=age_sec > self.stale_threshold_seconds,
                previous_price=None,
                previous_provider_event_timestamp=None,
                observation_changed=True,
                consecutive_unchanged_count=0,
            )
        else:
            state = self._states[canon]
            state.provider = trade.provider or state.provider

            # Observation change tracking
            price_changed = bool(state.last_price != trade.price)
            ts_changed = bool(state.provider_event_timestamp != ev_ts)
            state.previous_price = state.last_price
            state.previous_provider_event_timestamp = state.provider_event_timestamp
            state.observation_changed = price_changed or ts_changed
            if state.observation_changed:
                state.consecutive_unchanged_count = 0
            else:
                state.consecutive_unchanged_count += 1

            state.last_price = trade.price
            state.last_tick_time = trade.timestamp
            state.event_timestamp = ev_ts
            state.received_at = trade.received_at or now
            state.provider_event_timestamp = ev_ts
            state.reception_timestamp = trade.received_at or now
            state.processing_timestamp = now
            state.storage_timestamp = now
            state.last_successful_update = now
            if trade.price > 0:
                state.last_valid_observation = now
            state.data_age_seconds = age_sec
            state.is_stale = age_sec > self.stale_threshold_seconds

        st_trade = self._states[canon]
        feed_st, reason = self.derive_feed_state(
            market=st_trade.market,
            provider=st_trade.provider,
            event_timestamp=ev_ts,
            session_open=st_trade.session_open,
            last_price=st_trade.last_price,
            connection_state=st_trade.connection_state,
            stale_threshold_seconds=self.stale_threshold_seconds,
        )
        st_trade.feed_state = feed_st.value
        st_trade.staleness_reason = reason
        st_trade.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
        st_trade.source_state = self.derive_source_state(
            market=st_trade.market,
            provider=st_trade.provider,
            is_stale=st_trade.is_stale,
            last_price=st_trade.last_price,
            connection_state=st_trade.connection_state,
            session_open=st_trade.session_open,
            event_timestamp=ev_ts,
            stale_threshold_seconds=self.stale_threshold_seconds,
        ).value
        fresh_status, fresh_reason = self.classify_data_freshness(
            market=st_trade.market,
            provider=st_trade.provider,
            event_timestamp=ev_ts,
            session_open=st_trade.session_open,
            last_price=st_trade.last_price,
            bid_price=st_trade.bid_price,
            ask_price=st_trade.ask_price,
            connection_state=st_trade.connection_state,
            stale_threshold_seconds=self.stale_threshold_seconds,
            consecutive_unchanged_count=st_trade.consecutive_unchanged_count,
            now=now,
        )
        st_trade.data_freshness_status = fresh_status.value
        st_trade.feed_stalled = (fresh_status == DataFreshnessStatus.FEED_STALLED)

        buf = self._raw_ticks[canon]
        buf.append({
            "price": trade.price,
            "size": trade.size,
            "timestamp": trade.timestamp,
            "side": trade.side.value if hasattr(trade.side, "value") else str(trade.side),
        })
        if len(buf) > self._max_ticks:
            buf.pop(0)

        self._update_rolling_candle(canon, trade.price, trade.size, trade.timestamp)

    @_synchronized_state
    def on_candle(self, candle: Candle, canonical_override: str | None = None) -> None:
        """Process confirmed closed or in-progress candle."""
        if canonical_override:
            canon = canonical_override
            inst = UniverseService.resolve_arbitrary_stock(canon)
        else:
            inst = UniverseService.resolve_arbitrary_stock(candle.symbol)
            canon = inst.canonical_symbol if inst else candle.symbol

        now = datetime.now(UTC)
        c_ts = candle.timestamp if candle.timestamp.tzinfo else candle.timestamp.replace(tzinfo=UTC)
        age_sec = max(0.0, (now - c_ts).total_seconds())
        is_stale_flag = age_sec > self.stale_threshold_seconds

        if canon not in self._states:
            market = inst.market if inst else MarketType.CRYPTO
            self._states[canon] = InstrumentMarketState(
                symbol=inst.symbol if inst else candle.symbol,
                canonical_symbol=canon,
                market=market,
                last_price=candle.close,
                bid_price=None,
                ask_price=None,
                spread=None,
                spread_pct=None,
                last_tick_time=c_ts,
                last_candle_time=c_ts,
                event_timestamp=candle.timestamp,
                received_at=getattr(candle, "retrieved_at", now),
                provider_event_timestamp=c_ts,
                reception_timestamp=getattr(candle, "retrieved_at", now),
                processing_timestamp=now,
                storage_timestamp=now,
                last_successful_update=now,
                last_valid_observation=now if candle.close > 0 else None,
                data_age_seconds=age_sec,
                is_stale=is_stale_flag,
            )

        state = self._states[canon]
        state.last_price = candle.close
        state.last_candle_time = c_ts
        if candle.close > 0:
            state.last_valid_observation = now
        state.processing_timestamp = now
        state.storage_timestamp = now
        state.last_successful_update = now
        if state.event_timestamp is None or state.event_timestamp <= candle.timestamp:
            state.event_timestamp = candle.timestamp
            state.provider_event_timestamp = c_ts
        if state.last_tick_time is None or state.last_tick_time <= c_ts:
            state.data_age_seconds = age_sec
            state.is_stale = is_stale_flag

        candle_prov = getattr(candle, "source_provider", None) or state.provider
        feed_st, reason = self.derive_feed_state(
            market=state.market,
            provider=candle_prov,
            event_timestamp=c_ts,
            session_open=state.session_open,
            last_price=state.last_price,
            connection_state=state.connection_state,
            stale_threshold_seconds=self.stale_threshold_seconds,
        )
        state.feed_state = feed_st.value
        state.staleness_reason = reason
        state.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
        state.source_state = self.derive_source_state(
            market=state.market,
            provider=candle_prov,
            is_stale=state.is_stale,
            last_price=state.last_price,
            connection_state=state.connection_state,
            session_open=state.session_open,
            event_timestamp=c_ts,
            stale_threshold_seconds=self.stale_threshold_seconds,
        ).value
        c_dict = {
            "timestamp": candle.timestamp.isoformat(),
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
        }

        target_list = self.get_candles_list(state, candle.timeframe)
        if target_list and target_list[-1]["timestamp"] == c_dict["timestamp"]:
            target_list[-1] = c_dict
        else:
            target_list.append(c_dict)
            if len(target_list) > self._max_candles:
                target_list.pop(0)

        self._recompute_atr_and_volume(state, target_list)

    @staticmethod
    def get_candles_list(state: InstrumentMarketState, timeframe: str) -> list[dict[str, Any]]:
        if timeframe == "1m":
            return state.rolling_candles_1m
        if timeframe == "5m":
            return state.rolling_candles_5m
        if timeframe == "15m":
            return state.rolling_candles_15m
        if timeframe == "4h":
            return state.rolling_candles_4h
        if timeframe in ("1d", "1D"):
            return state.rolling_candles_1d
        return state.rolling_candles_1h

    @_synchronized_state
    def get_candles_snapshot(self, state: InstrumentMarketState, timeframe: str, limit: int | None = None) -> list[dict[str, Any]]:
        """Return a thread-safe copied list of candle dicts for the requested timeframe."""
        bars = self.get_candles_list(state, timeframe)
        if not bars and state.rolling_candles_5m:
            bars = state.rolling_candles_5m
        elif not bars and state.rolling_candles_1m:
            bars = state.rolling_candles_1m
        copied = [dict(c) for c in bars]
        if limit is not None and limit > 0:
            return copied[-limit:]
        return copied

    @staticmethod
    def _aggregate_bars(bars: list[dict[str, Any]], group_size: int) -> list[dict[str, Any]]:
        """Aggregate chronological OHLCV bars into higher-timeframe bars with zero future leakage."""
        if not bars or group_size <= 1:
            return list(bars)
        agg: list[dict[str, Any]] = []
        for idx in range(0, len(bars), group_size):
            chunk = bars[idx : idx + group_size]
            if not chunk:
                continue
            open_p = float(chunk[0]["open"])
            close_p = float(chunk[-1]["close"])
            high_p = max(float(c["high"]) for c in chunk)
            low_p = min(float(c["low"]) for c in chunk)
            # Enforce strict OHLC integrity
            high_p = max(high_p, open_p, close_p)
            low_p = min(low_p, open_p, close_p)
            vol_p = max(0.0, round(sum(float(c.get("volume", 0.0)) for c in chunk), 2))
            agg.append({
                "timestamp": chunk[-1]["timestamp"],
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "volume": vol_p,
            })
        return agg

    @classmethod
    def _synchronize_mtf_and_developing_day(
        cls,
        state: InstrumentMarketState,
        base_candles: list[dict[str, Any]],
        base_tf: str = "5m",
    ) -> None:
        """Synchronize 1m, 5m, 15m, 1h, 4h, 1d candles and compute Developing-Day + Multi-Timeframe context."""
        if not base_candles:
            return

        # 1. Populate all 6 timeframes deterministically from chronological base candles up to T
        if base_tf == "5m":
            state.rolling_candles_5m = list(base_candles)
            if not state.rolling_candles_1m:
                state.rolling_candles_1m = list(base_candles[-120:])
            state.rolling_candles_15m = cls._aggregate_bars(base_candles, 3)
            state.rolling_candles_1h = cls._aggregate_bars(base_candles, 12)
            state.rolling_candles_4h = cls._aggregate_bars(base_candles, 48)
            state.rolling_candles_1d = cls._aggregate_bars(base_candles, 75)
        else:
            if not state.rolling_candles_5m:
                state.rolling_candles_5m = list(base_candles)
            if not state.rolling_candles_1m:
                state.rolling_candles_1m = list(base_candles[-120:])
            if not state.rolling_candles_15m:
                state.rolling_candles_15m = cls._aggregate_bars(state.rolling_candles_5m, 3)
            if not state.rolling_candles_1h:
                state.rolling_candles_1h = cls._aggregate_bars(state.rolling_candles_5m, 12)
            if not state.rolling_candles_4h:
                state.rolling_candles_4h = cls._aggregate_bars(state.rolling_candles_5m, 48)
            if not state.rolling_candles_1d:
                state.rolling_candles_1d = cls._aggregate_bars(state.rolling_candles_5m, 75)

        # Align the active tip of each timeframe with the live price (at timestamp T)
        cur_p = state.last_price
        if cur_p > 0:
            for tf_list in (
                state.rolling_candles_1m,
                state.rolling_candles_5m,
                state.rolling_candles_15m,
                state.rolling_candles_1h,
                state.rolling_candles_4h,
                state.rolling_candles_1d,
            ):
                if tf_list:
                    tf_list[-1]["close"] = cur_p
                    tf_list[-1]["high"] = max(float(tf_list[-1]["high"]), cur_p)
                    tf_list[-1]["low"] = min(float(tf_list[-1]["low"]), cur_p)

        # 2. Multi-Timeframe Synchronization Context (1m, 5m, 15m, 1h, 4h, 1d)
        tf_roles = [
            ("1m", "Immediate movement", state.rolling_candles_1m, 1.0),
            ("5m", "Short-term structure", state.rolling_candles_5m, 1.5),
            ("15m", "Intraday structure", state.rolling_candles_15m, 2.0),
            ("1h", "Broader intraday trend", state.rolling_candles_1h, 2.5),
            ("4h", "Larger context", state.rolling_candles_4h, 1.5),
            ("1d", "Daily context", state.rolling_candles_1d, 1.5),
        ]
        tf_details: dict[str, Any] = {}
        weighted_score = 0.0
        total_weight = 0.0
        bull_count = 0
        bear_count = 0

        for tf_name, role_desc, c_series, weight in tf_roles:
            if len(c_series) >= 2:
                closes = [float(c["close"]) for c in c_series]
                c_now = closes[-1]
                c_prev = closes[max(0, len(closes) - min(5, len(closes)))]
                ret_pct = ((c_now - c_prev) / c_prev * 100.0) if c_prev > 0 else 0.0
                avg_c = sum(closes[-min(10, len(closes)) :]) / min(10, len(closes))
                if c_now > avg_c and ret_pct >= 0:
                    t_dir = "BULLISH"
                    weighted_score += weight
                    bull_count += 1
                elif c_now < avg_c and ret_pct <= 0:
                    t_dir = "BEARISH"
                    weighted_score -= weight
                    bear_count += 1
                else:
                    t_dir = "NEUTRAL"
                tf_details[tf_name] = {
                    "role": role_desc,
                    "trend": t_dir,
                    "return_pct": round(ret_pct, 4),
                    "close": round(c_now, 5),
                    "bars": len(c_series),
                }
                total_weight += weight

        norm_alignment = round(weighted_score / total_weight, 4) if total_weight > 0 else 0.0
        dominant_mtf = (
            "BULLISH"
            if norm_alignment >= 0.20
            else ("BEARISH" if norm_alignment <= -0.20 else "MIXED")
        )
        state.mtf_context = {
            "timeframes": tf_details,
            "alignment_score": norm_alignment,
            "dominant_bias": dominant_mtf,
            "bullish_timeframes": bull_count,
            "bearish_timeframes": bear_count,
        }

        # 3. Developing-Day Analysis (Market Open -> Current Timestamp T)
        bars_5m = state.rolling_candles_5m or base_candles
        latest_date = str(bars_5m[-1].get("timestamp", ""))[:10]
        session_bars = [b for b in bars_5m if str(b.get("timestamp", ""))[:10] == latest_date]
        prior_bars = [b for b in bars_5m if str(b.get("timestamp", ""))[:10] < latest_date]

        if len(session_bars) < 3:
            session_bars = bars_5m[-min(24, len(bars_5m)) :]
            prior_bars = bars_5m[: -len(session_bars)] if len(bars_5m) > len(session_bars) else []
        elif not prior_bars and len(bars_5m) > len(session_bars):
            prior_bars = bars_5m[: -len(session_bars)]

        day_open = float(session_bars[0]["open"])
        prev_close = float(prior_bars[-1]["close"]) if prior_bars else day_open
        cur_price = state.last_price if state.last_price > 0 else float(session_bars[-1]["close"])
        cur_high = max([float(b["high"]) for b in session_bars] + [cur_price])
        cur_low = min([float(b["low"]) for b in session_bars] + [cur_price])

        # Opening range (first 3 5m bars = first 15 minutes of session)
        or_slice = session_bars[: min(3, len(session_bars))]
        or_high = max(float(b["high"]) for b in or_slice)
        or_low = min(float(b["low"]) for b in or_slice)
        if cur_price > or_high:
            or_status = "BROKEN_UP"
        elif cur_price < or_low:
            or_status = "BROKEN_DOWN"
        else:
            or_status = "INSIDE_OPENING_RANGE"

        intraday_ret_pct = ((cur_price - day_open) / day_open * 100.0) if day_open > 0 else 0.0
        intraday_vol_pct = ((cur_high - cur_low) / day_open * 100.0) if day_open > 0 else 0.0

        # Cumulative Session Volume & VWAP
        cum_pv = 0.0
        cum_v = 0.0
        for b in session_bars:
            tp = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
            v = max(0.0, float(b.get("volume", 0.0)))
            cum_pv += tp * v
            cum_v += v
        vwap = (cum_pv / cum_v) if cum_v > 0 else (cur_high + cur_low + cur_price) / 3.0
        price_vs_vwap_pct = ((cur_price - vwap) / vwap * 100.0) if vwap > 0 else 0.0

        prior_avg_vol = (
            sum(float(b.get("volume", 0.0)) for b in prior_bars) / len(prior_bars)
            if prior_bars
            else (cum_v / max(1, len(session_bars)))
        )
        cur_avg_vol = cum_v / max(1, len(session_bars))
        rel_vol = (cur_avg_vol / prior_avg_vol) if prior_avg_vol > 0 else 1.0

        # Support, Resistance & Higher-High / Lower-Low Structure
        recent_slice = session_bars[-min(12, len(session_bars)) :]
        resistance_lvl = max(float(b["high"]) for b in recent_slice)
        support_lvl = min(float(b["low"]) for b in recent_slice)

        half_idx = max(1, len(session_bars) // 2)
        first_half = session_bars[:half_idx]
        second_half = session_bars[half_idx:] or session_bars
        h1, l1 = max(float(b["high"]) for b in first_half), min(float(b["low"]) for b in first_half)
        h2, l2 = max(float(b["high"]) for b in second_half), min(float(b["low"]) for b in second_half)

        if h2 >= h1 and l2 >= l1 and cur_price > day_open:
            trend_struct = "HIGHER_HIGHS_HIGHER_LOWS"
            higher_highs_lows = True
            lower_highs_lows = False
            intraday_trend = "BULLISH_UPTREND"
        elif h2 <= h1 and l2 <= l1 and cur_price < day_open:
            trend_struct = "LOWER_HIGHS_LOWER_LOWS"
            higher_highs_lows = False
            lower_highs_lows = True
            intraday_trend = "BEARISH_DOWNTREND"
        else:
            trend_struct = "CONSOLIDATION"
            higher_highs_lows = False
            lower_highs_lows = False
            intraday_trend = "RANGING_SIDEWAYS"

        if cur_price >= resistance_lvl * 0.999 and or_status == "BROKEN_UP":
            behavior = "BREAKOUT_HOLDING"
        elif cur_price <= support_lvl * 1.001 and or_status == "BROKEN_DOWN":
            behavior = "BREAKDOWN_HOLDING"
        elif cur_price > vwap and trend_struct == "HIGHER_HIGHS_HIGHER_LOWS":
            behavior = "ABOVE_VWAP_TRENDING"
        elif cur_price < vwap and trend_struct == "LOWER_HIGHS_LOWER_LOWS":
            behavior = "BELOW_VWAP_PRESSURED"
        else:
            behavior = "CONSOLIDATING_IN_RANGE"

        # Opening Gap, Range, Momentum, Pullback & Consolidation States (Section 9)
        intraday_range = max(0.0, cur_high - cur_low)
        gap_pct = ((day_open - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        lookback_mom_base = float(session_bars[max(0, len(session_bars) - 6)]["close"])
        intraday_momentum_pct = ((cur_price - lookback_mom_base) / lookback_mom_base * 100.0) if lookback_mom_base > 0 else 0.0

        if higher_highs_lows and cur_price < cur_high * 0.998 and cur_price >= vwap:
            pullback_state = "BULLISH_PULLBACK_ABOVE_VWAP"
        elif lower_highs_lows and cur_price > cur_low * 1.002 and cur_price <= vwap:
            pullback_state = "BEARISH_PULLBACK_BELOW_VWAP"
        elif abs(price_vs_vwap_pct) > 1.25:
            pullback_state = "EXTENDED_FROM_VWAP"
        else:
            pullback_state = "NEAR_EQUILIBRIUM"

        if intraday_vol_pct < 0.45:
            consolidation_state = "TIGHT_CONSOLIDATION"
        elif intraday_vol_pct > 1.80:
            consolidation_state = "WIDE_EXPANSION"
        else:
            consolidation_state = "NORMAL_INTRADAY_RANGE"

        higher_highs = bool(h2 > h1)
        higher_lows = bool(l2 > l1)
        lower_highs = bool(h2 < h1)
        lower_lows = bool(l2 < l1)
        last_bar_ts = str(session_bars[-1].get("timestamp", ""))

        state.developing_day = {
            "session_date": latest_date,
            "session_timestamp": last_bar_ts,
            "bars_in_session": len(session_bars),
            "day_open": round(day_open, 5),
            "open": round(day_open, 5),
            "previous_close": round(prev_close, 5),
            "current_price": round(cur_price, 5),
            "current": round(cur_price, 5),
            "current_high": round(cur_high, 5),
            "high": round(cur_high, 5),
            "current_low": round(cur_low, 5),
            "low": round(cur_low, 5),
            "range": round(intraday_range, 5),
            "gap": round(gap_pct, 4),
            "opening_gap_pct": round(gap_pct, 4),
            "opening_range": f"{round(or_low, 2)} - {round(or_high, 2)}",
            "opening_range_high": round(or_high, 5),
            "opening_range_low": round(or_low, 5),
            "opening_range_breakout": or_status,
            "breakout": or_status,
            "breakout_state": or_status,
            "pullback": pullback_state,
            "pullback_state": pullback_state,
            "consolidation": consolidation_state,
            "consolidation_state": consolidation_state,
            "higher_highs": higher_highs,
            "higher_lows": higher_lows,
            "lower_highs": lower_highs,
            "lower_lows": lower_lows,
            "higher_highs_lows": higher_highs_lows,
            "lower_highs_lows": lower_highs_lows,
            "intraday_return_pct": round(intraday_ret_pct, 4),
            "intraday_volatility_pct": round(intraday_vol_pct, 4),
            "volatility": round(intraday_vol_pct, 4),
            "momentum": round(intraday_momentum_pct, 4),
            "trend": intraday_trend,
            "session_volume": round(cum_v, 2),
            "volume": round(cum_v, 2),
            "relative_volume": round(rel_vol, 2),
            "vwap": round(vwap, 5),
            "price_vs_vwap_pct": round(price_vs_vwap_pct, 4),
            "support": round(support_lvl, 5),
            "support_level": round(support_lvl, 5),
            "resistance": round(resistance_lvl, 5),
            "resistance_level": round(resistance_lvl, 5),
            "trend_structure": trend_struct,
            "breakout_retest_behavior": behavior,
        }

    @staticmethod
    def _recompute_atr_and_volume(state: InstrumentMarketState, target_list: list[dict[str, Any]]) -> None:
        if len(target_list) >= 2:
            trs = []
            for i in range(1, len(target_list)):
                c_prev = target_list[i - 1]
                c_cur = target_list[i]
                tr = max(
                    c_cur["high"] - c_cur["low"],
                    abs(c_cur["high"] - c_prev["close"]),
                    abs(c_cur["low"] - c_prev["close"]),
                )
                trs.append(tr)
            if trs:
                window = min(len(trs), 14)
                state.atr_14 = round(sum(trs[-window:]) / window, 6)
                if state.last_price > 0:
                    state.volatility_pct = round((state.atr_14 / state.last_price) * 100.0, 4)
        if target_list:
            state.volume_24h = round(sum(float(c.get("volume", 0.0)) for c in target_list[-75:]), 2)

    def _update_rolling_candle(
        self,
        canon: str,
        price: float,
        size: float,
        ts: datetime,
    ) -> None:
        state = self._states.get(canon)
        if not state:
            return

        minute_key = ts.replace(second=0, microsecond=0)
        c_list = state.rolling_candles_1m

        if not c_list or c_list[-1].get("minute") != minute_key:
            c_list.append({
                "minute": minute_key,
                "timestamp": ts.isoformat(),
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": size,
            })
            if len(c_list) > self._max_candles:
                c_list.pop(0)
        else:
            cur = c_list[-1]
            cur["high"] = max(cur["high"], price)
            cur["low"] = min(cur["low"], price)
            cur["close"] = price
            cur["volume"] += size

        base_bars = state.rolling_candles_5m or state.rolling_candles_1m
        if base_bars:
            self._synchronize_mtf_and_developing_day(
                state,
                base_bars,
                base_tf="5m" if state.rolling_candles_5m else "1m",
            )

    def _fetch_crypto_candles_and_quote(
        self,
        inst: Instrument,
        timeframe: str = "5m",
        limit: int = 240,
        force_refresh: bool = False,
    ) -> tuple[list[Candle], RawMarketEvent | None]:
        """Fetch real Crypto OHLCV candles & live quote from Kraken / Coinbase / CoinGecko."""
        import httpx
        from data.ingestion.nse import _get_http_client

        now_sec = datetime.now(UTC).timestamp()
        cache_key = (inst.symbol, timeframe)
        with MarketStateService._CRYPTO_CACHE_LOCK:
            if force_refresh:
                MarketStateService._CRYPTO_CANDLE_CACHE.pop(cache_key, None)

            if cache_key in MarketStateService._CRYPTO_CANDLE_CACHE and not force_refresh:
                cached_ts, cached_bars = MarketStateService._CRYPTO_CANDLE_CACHE[cache_key]
                if (now_sec - cached_ts) < 300.0 and len(cached_bars) >= min(limit, 20):
                    candles = list(cached_bars)
                else:
                    candles = []
            else:
                candles = []

        client = _get_http_client()
        fetch_limit = max(limit, 80)

        # 1. Primary Historical Source: Kraken Public OHLC API (exact matching timeframe bars)
        if not candles:
            pair_map = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}
            krk_pair = pair_map.get(inst.symbol, inst.symbol.replace("-", ""))
            interval_map = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
            interval_min = interval_map.get(timeframe, 5)
            try:
                url = f"https://api.kraken.com/0/public/OHLC?pair={urllib.parse.quote(krk_pair)}&interval={interval_min}"
                resp = client.get(url, timeout=3.5)
                if resp.status_code == 200:
                    data = resp.json()
                    res_dict = data.get("result", {})
                    for key, rows in res_dict.items():
                        if key == "last" or not isinstance(rows, list):
                            continue
                        for row in rows[-fetch_limit:]:
                            if len(row) >= 7:
                                ts = datetime.fromtimestamp(float(row[0]), tz=UTC)
                                o_p, h_p, l_p, c_p, vol = (
                                    float(row[1]),
                                    float(row[2]),
                                    float(row[3]),
                                    float(row[4]),
                                    float(row[6]),
                                )
                                if o_p > 0 and c_p > 0:
                                    candles.append(
                                        Candle(
                                            symbol=inst.symbol,
                                            timeframe=timeframe,
                                            timestamp=ts,
                                            open=o_p,
                                            high=max(o_p, h_p, c_p),
                                            low=min(o_p, l_p, c_p),
                                            close=c_p,
                                            volume=max(0.0, vol),
                                            source_provider="kraken_public_ohlc",
                                            source_state=DataSourceState.LIVE_VERIFIED,
                                        )
                                    )
                        break
            except Exception as exc:
                logger.debug("Kraken crypto candle fetch failed, trying Coinbase backup", symbol=inst.symbol, error=str(exc))

        # 2. Secondary Historical Source: Coinbase Exchange Candles API
        if not candles:
            granularity_map = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
            cb_granularity = granularity_map.get(timeframe, 300)
            try:
                cb_sym = inst.symbol  # BTC-USD
                cb_candles_url = f"https://api.exchange.coinbase.com/products/{cb_sym}/candles?granularity={cb_granularity}"
                resp = client.get(cb_candles_url, timeout=3.5)
                if resp.status_code == 200:
                    cb_rows = resp.json()
                    if isinstance(cb_rows, list) and cb_rows:
                        # Coinbase returns newest first; sort chronologically
                        cb_rows_sorted = sorted(cb_rows, key=lambda r: float(r[0]))
                        for row in cb_rows_sorted[-fetch_limit:]:
                            if len(row) >= 6:
                                ts = datetime.fromtimestamp(float(row[0]), tz=UTC)
                                l_p, h_p, o_p, c_p, vol = (
                                    float(row[1]),
                                    float(row[2]),
                                    float(row[3]),
                                    float(row[4]),
                                    float(row[5]),
                                )
                                if o_p > 0 and c_p > 0:
                                    candles.append(
                                        Candle(
                                            symbol=inst.symbol,
                                            timeframe=timeframe,
                                            timestamp=ts,
                                            open=o_p,
                                            high=max(o_p, h_p, c_p),
                                            low=min(o_p, l_p, c_p),
                                            close=c_p,
                                            volume=max(0.0, vol),
                                            source_provider="coinbase_exchange_candles",
                                            source_state=DataSourceState.LIVE_VERIFIED,
                                        )
                                    )
            except Exception as exc:
                logger.debug("Coinbase crypto candle fetch failed, trying CoinGecko fallback", symbol=inst.symbol, error=str(exc))

        # 3. Tertiary Reference Fallback: CoinGecko Daily/4h OHLC Series
        if not candles:
            cg_map = {"BTC-USD": "bitcoin", "ETH-USD": "ethereum", "SOL-USD": "solana"}
            cg_id = cg_map.get(inst.symbol, "bitcoin")
            try:
                with httpx.Client(timeout=4.5, headers={"User-Agent": "Mozilla/5.0"}) as cg_client:
                    cg_url = f"https://api.coingecko.com/api/v3/coins/{cg_id}/ohlc?vs_currency=usd&days=14"
                    resp = cg_client.get(cg_url)
                    if resp.status_code == 200:
                        rows = resp.json()
                        if isinstance(rows, list):
                            for row in rows[-fetch_limit:]:
                                if len(row) >= 5:
                                    ts = datetime.fromtimestamp(float(row[0]) / 1000.0, tz=UTC)
                                    o_p, h_p, l_p, c_p = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                                    if o_p > 0 and c_p > 0:
                                        candles.append(
                                            Candle(
                                                symbol=inst.symbol,
                                                timeframe=timeframe,
                                                timestamp=ts,
                                                open=o_p,
                                                high=max(o_p, h_p, c_p),
                                                low=min(o_p, l_p, c_p),
                                                close=c_p,
                                                volume=0.0,
                                                source_provider="COINGECKO_CRYPTO_RESEARCH",
                                                source_state=DataSourceState.REFERENCE_ONLY,
                                            )
                                        )
            except Exception as exc:
                logger.debug("CoinGecko crypto candle fetch fallback failed", symbol=inst.symbol, error=str(exc))

        if candles:
            with MarketStateService._CRYPTO_CACHE_LOCK:
                MarketStateService._CRYPTO_CANDLE_CACHE[cache_key] = (now_sec, list(candles))

        raw_quote: RawMarketEvent | None = None
        now_dt = datetime.now(UTC)

        # 1. Primary Crypto Quote: Coinbase Exchange Product Ticker API (<150ms latency, true bid/ask/price/time)
        try:
            cb_sym = inst.symbol  # e.g. BTC-USD, ETH-USD, SOL-USD
            cb_url = f"https://api.exchange.coinbase.com/products/{cb_sym}/ticker"
            resp = client.get(cb_url, timeout=2.5)
            if resp.status_code == 200:
                cb_d = resp.json()
                cb_price = float(cb_d.get("price", 0.0) or 0.0)
                if cb_price > 0:
                    cb_bid = float(cb_d.get("bid", cb_price) or cb_price)
                    cb_ask = float(cb_d.get("ask", cb_price) or cb_price)
                    cb_vol = float(cb_d.get("volume", 0.0) or 0.0)
                    time_str = cb_d.get("time")
                    event_dt = datetime.fromisoformat(time_str.replace("Z", "+00:00")) if time_str else now_dt
                    raw_quote = RawMarketEvent(
                        provider="coinbase_exchange_direct",
                        symbol=inst.symbol,
                        channel="quote",
                        received_at=now_dt,
                        raw_payload={
                            "type": "quote",
                            "price": cb_price,
                            "bid": cb_bid,
                            "ask": cb_ask,
                            "mid": (cb_bid + cb_ask) / 2.0,
                            "volume": cb_vol,
                            "timestamp": event_dt.timestamp(),
                            "event_timestamp": event_dt.isoformat(),
                            "exchange_timestamp": event_dt.timestamp(),
                            "source": "COINBASE_TICKER_DIRECT",
                            "source_state": DataSourceState.LIVE_VERIFIED.value,
                        },
                    )
        except Exception as exc:
            logger.debug("Coinbase crypto live quote attempt failed", symbol=inst.symbol, error=str(exc))

        # 2. Secondary Crypto Quote: Kraken Public Ticker API
        if raw_quote is None:
            try:
                pair_map = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}
                krk_pair = pair_map.get(inst.symbol, inst.symbol.replace("-", ""))
                krk_url = f"https://api.kraken.com/0/public/Ticker?pair={urllib.parse.quote(krk_pair)}"
                resp = client.get(krk_url, timeout=2.0)
                if resp.status_code == 200:
                    data = resp.json()
                    res_dict = data.get("result", {})
                    if res_dict:
                        first_k = next(iter(res_dict))
                        tk = res_dict[first_k]
                        ask = float(tk["a"][0])
                        bid = float(tk["b"][0])
                        last_p = float(tk["c"][0])
                        vol = float(tk["v"][1])
                        if bid > 0 and ask > 0:
                            raw_quote = RawMarketEvent(
                                provider="kraken_ticker_direct",
                                symbol=inst.symbol,
                                channel="quote",
                                received_at=now_dt,
                                raw_payload={
                                    "type": "quote",
                                    "price": last_p if last_p > 0 else (bid + ask) / 2.0,
                                    "bid": bid,
                                    "ask": ask,
                                    "mid": (bid + ask) / 2.0,
                                    "volume": vol,
                                    "timestamp": now_dt.timestamp(),
                                    "event_timestamp": now_dt.isoformat(),
                                    "exchange_timestamp": now_dt.timestamp(),
                                    "source": "KRAKEN_CRYPTO_DIRECT",
                                    "source_state": DataSourceState.LIVE_VERIFIED.value,
                                },
                            )
            except Exception as exc:
                logger.debug("Kraken crypto live quote attempt failed", symbol=inst.symbol, error=str(exc))

        # 3. Tertiary Crypto Quote: TradingView Scanner Reference
        if raw_quote is None:
            tv_sym = inst.symbol.replace("-", "")
            try:
                resp = client.post(
                    "https://scanner.tradingview.com/crypto/scan",
                    json={
                        "symbols": {"tickers": [f"COINBASE:{tv_sym}", f"BINANCE:{tv_sym}T"]},
                        "columns": ["close", "open", "high", "low", "volume"],
                    },
                    timeout=3.0,
                )
                if resp.status_code == 200:
                    rows = resp.json().get("data", [])
                    if rows and rows[0].get("d"):
                        d = rows[0]["d"]
                        price = float(d[0]) if d[0] is not None else 0.0
                        vol = float(d[4]) if d[4] is not None else 100.0
                        if price > 0:
                            raw_quote = RawMarketEvent(
                                provider="crypto_research_scanner",
                                symbol=inst.symbol,
                                channel="quote",
                                received_at=now_dt,
                                raw_payload={
                                    "type": "quote",
                                    "price": price,
                                    "open": float(d[1]) if d[1] is not None else price,
                                    "high": float(d[2]) if d[2] is not None else price,
                                    "low": float(d[3]) if d[3] is not None else price,
                                    "volume": vol,
                                    "bid": None,
                                    "ask": None,
                                    "timestamp": now_dt.timestamp(),
                                    "event_timestamp": now_dt.isoformat(),
                                    "exchange_timestamp": now_dt.timestamp(),
                                    "source": "TRADINGVIEW_CRYPTO_SCANNER_RESEARCH",
                                    "source_state": DataSourceState.REFERENCE_ONLY.value,
                                },
                            )
            except Exception as exc:
                logger.debug("TradingView crypto quote backup failed", symbol=inst.symbol, error=str(exc))

        if raw_quote is None and candles:
            latest = candles[-1]
            raw_quote = RawMarketEvent(
                provider="crypto_spot_backup",
                symbol=inst.symbol,
                channel="spread",
                received_at=now_dt,
                raw_payload={
                    "type": "quote",
                    "price": latest.close,
                    "volume": max(1.0, latest.volume),
                    "timestamp": latest.timestamp.timestamp(),
                    "event_timestamp": latest.timestamp.isoformat(),
                    "exchange_timestamp": latest.timestamp.timestamp(),
                    "source": "HISTORICAL_BAR_FALLBACK",
                    "source_state": DataSourceState.CACHED.value,
                },
            )

        return candles, raw_quote

    @_synchronized_state
    def ensure_instrument_state(
        self,
        symbol_or_query: str,
        timeframe: str = "5m",
        force_refresh: bool = False,
    ) -> InstrumentMarketState | None:
        """Ensure real historical OHLCV candles and live quotes are loaded for any instrument.

        Never returns hardcoded or synthetic prices. If no real market data can be fetched,
        returns None so callers can report DATA_UNAVAILABLE.
        """
        inst = UniverseService.resolve_arbitrary_stock(symbol_or_query)
        if not inst:
            return None

        canon = inst.canonical_symbol
        existing = self._states.get(canon)
        now = datetime.now(UTC)

        if not settings.ENABLE_LIVE_MARKET_DATA_FETCH:
            if existing:
                return existing
            # In offline / cache-only mode, load local cached candles from disk without network calls
            cached_disk: list[Candle] = []
            prov_cached = "unknown"
            if inst.market == MarketType.NSE:
                clean_sym = inst.symbol.replace("NSE:", "").strip().upper()
                from data.ingestion.nse import _load_equity_cache
                cached_disk = _load_equity_cache(f"NSE:{clean_sym}:{timeframe}")
                prov_cached = "nse_provider"
            elif inst.market == MarketType.BSE:
                clean_sym = inst.symbol.replace("BSE:", "").strip().upper()
                from data.ingestion.nse import _load_equity_cache
                cached_disk = _load_equity_cache(f"BSE:{clean_sym}:{timeframe}")
                prov_cached = "bse_provider"
            if not cached_disk:
                return existing
            candles = cached_disk
            provider_name = prov_cached
            session_open = False
            raw_quote = None

        else:
            if force_refresh:
                with MarketStateService._CRYPTO_CACHE_LOCK:
                    MarketStateService._CRYPTO_CANDLE_CACHE.pop((inst.symbol, timeframe), None)

            if existing and not force_refresh:
                c_list = self.get_candles_list(existing, timeframe)
                ev_ts_check = existing.provider_event_timestamp or existing.last_tick_time
                age = max(0.0, (now - ev_ts_check).total_seconds()) if ev_ts_check else 999999.0
                prov_str = getattr(existing, "provider", "") or ""
                conn_st = getattr(existing, "connection_state", "")
                feed_st_curr = getattr(existing, "feed_state", "")

                # If disconnected, error, unavailable, or test-mocked, preserve state without hitting network
                if (
                    prov_str.endswith("_TEST")
                    or prov_str.startswith("TEST_")
                    or conn_st == "DISCONNECTED"
                    or feed_st_curr in (FeedState.DISCONNECTED.value, FeedState.ERROR.value, FeedState.UNAVAILABLE.value)
                    or (feed_st_curr == FeedState.STALE.value and existing.data_age_seconds > 300.0)
                    or getattr(existing, "source_state", "") == DataSourceState.UNAVAILABLE.value
                ):
                    return existing

                if len(c_list) >= 20 and age < 3.0:
                    existing.data_age_seconds = age
                    if not existing.developing_day or not existing.mtf_context:
                        self._synchronize_mtf_and_developing_day(existing, c_list, base_tf=timeframe)
                    return existing

                # High-frequency live quote update for existing instruments with active candle history:
                if len(c_list) >= 20:
                    raw_quote = None
                    session_open = existing.session_open
                    provider_name = existing.provider
                    if inst.market == MarketType.NSE:
                        provider_name = self._nse_provider.name
                        session_open = self._nse_provider.is_market_open(now)
                        raw_quote = self._nse_provider.fetch_live_quote_sync(inst.symbol)
                    elif inst.market == MarketType.BSE:
                        provider_name = self._bse_provider.name
                        session_open = self._bse_provider.is_market_open(now)
                        raw_quote = self._bse_provider.fetch_live_quote_sync(inst.canonical_symbol)
                    elif inst.market == MarketType.FOREX:
                        provider_name = self._forex_provider.name
                        session_open = self._forex_provider.is_market_open(now)
                        raw_quote = self._forex_provider.fetch_live_quote_sync(inst.symbol)
                    elif inst.market == MarketType.QUOTEX:
                        self._quotex_provider = QuotexDataProvider.get_instance(
                            stale_threshold_seconds=self.stale_threshold_seconds
                        )
                        provider_name = "quotex_import" if self._quotex_provider.has_imported_data(inst.canonical_symbol, timeframe) else self._quotex_provider.name
                        session_open = False
                        raw_quote = self._quotex_provider.fetch_live_quote_sync(inst.symbol)
                    else:
                        provider_name = "coinbase_exchange_direct"
                        session_open = True
                        _, raw_quote = self._fetch_crypto_candles_and_quote(inst, timeframe=timeframe, limit=1, force_refresh=force_refresh)

                    if raw_quote is not None:
                        norm_ev = self._normalizer.normalize(raw_quote)
                        if isinstance(norm_ev, NormalizedQuoteEvent):
                            self.on_quote(norm_ev)
                        elif isinstance(norm_ev, NormalizedTradeEvent):
                            self.on_trade(norm_ev)
                        existing.provider = provider_name
                        existing.session_open = session_open
                        existing.connection_state = "CONNECTED"
                        ev_ts = existing.provider_event_timestamp or existing.last_tick_time
                        if ev_ts:
                            existing.data_age_seconds = max(0.0, (now - ev_ts).total_seconds())
                        feed_st, reason = self.derive_feed_state(
                            market=existing.market,
                            provider=existing.provider,
                            event_timestamp=ev_ts,
                            session_open=existing.session_open,
                            last_price=existing.last_price,
                            connection_state=existing.connection_state,
                            stale_threshold_seconds=self.stale_threshold_seconds,
                        )
                        existing.feed_state = feed_st.value
                        existing.staleness_reason = reason
                        existing.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
                        existing.source_state = self.derive_source_state(
                            market=existing.market,
                            provider=existing.provider,
                            is_stale=existing.is_stale,
                            last_price=existing.last_price,
                            connection_state=existing.connection_state,
                            session_open=existing.session_open,
                            event_timestamp=ev_ts,
                            stale_threshold_seconds=self.stale_threshold_seconds,
                        ).value

                        tf_minutes = 5
                        if timeframe == "1m":
                            tf_minutes = 1
                        elif timeframe == "15m":
                            tf_minutes = 15
                        elif timeframe == "1h":
                            tf_minutes = 60
                        elif timeframe == "4h":
                            tf_minutes = 240
                        elif timeframe in ("1d", "1D"):
                            tf_minutes = 1440

                        last_c_ts = None
                        try:
                            ts_str = str(c_list[-1].get("timestamp", ""))
                            if ts_str:
                                last_c_ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                                if last_c_ts.tzinfo is None:
                                    last_c_ts = last_c_ts.replace(tzinfo=UTC)
                        except Exception:
                            pass

                        candle_gap_sec = (now - last_c_ts).total_seconds() if last_c_ts else 999999.0
                        candles_behind = bool(session_open and candle_gap_sec > (tf_minutes * 60 * 2))

                        if not candles_behind:
                            p_now = existing.last_price
                            if c_list and p_now > 0:
                                cur_bucket_dt = now.replace(
                                    minute=(now.minute // tf_minutes) * tf_minutes if tf_minutes < 60 else 0,
                                    second=0,
                                    microsecond=0,
                                )
                                if last_c_ts and cur_bucket_dt > last_c_ts and existing.session_open:
                                    c_list.append({
                                        "timestamp": cur_bucket_dt.isoformat(),
                                        "open": p_now,
                                        "high": p_now,
                                        "low": p_now,
                                        "close": p_now,
                                        "volume": 0.0,
                                    })
                                    if len(c_list) > self._max_candles:
                                        c_list.pop(0)
                                else:
                                    c_list[-1]["close"] = p_now
                                    c_list[-1]["high"] = max(float(c_list[-1]["high"]), p_now)
                                    c_list[-1]["low"] = min(float(c_list[-1]["low"]), p_now)
                            self._synchronize_mtf_and_developing_day(existing, c_list, base_tf=timeframe)
                            return existing

            candles: list[Candle] = []
            raw_quote: RawMarketEvent | None = None
            provider_name = "unknown"
            session_open = True

            if inst.market == MarketType.NSE:
                provider_name = self._nse_provider.name
                session_open = self._nse_provider.is_market_open(now)
                candles = self._nse_provider.fetch_historical_candles_sync(inst.symbol, timeframe=timeframe, limit=240)
                raw_quote = self._nse_provider.fetch_live_quote_sync(inst.symbol)
            elif inst.market == MarketType.BSE:
                provider_name = self._bse_provider.name
                session_open = self._bse_provider.is_market_open(now)
                candles = self._bse_provider.fetch_historical_candles_sync(inst.canonical_symbol, timeframe=timeframe, limit=240)
                raw_quote = self._bse_provider.fetch_live_quote_sync(inst.canonical_symbol)
            elif inst.market == MarketType.FOREX:
                provider_name = self._forex_provider.name
                session_open = self._forex_provider.is_market_open(now)
                candles = self._forex_provider.fetch_historical_candles_sync(inst.symbol, timeframe=timeframe, limit=240)
                raw_quote = self._forex_provider.fetch_live_quote_sync(inst.symbol)
            elif inst.market == MarketType.QUOTEX:
                self._quotex_provider = QuotexDataProvider.get_instance(
                    stale_threshold_seconds=self.stale_threshold_seconds
                )
                candles = self._quotex_provider.fetch_historical_candles_sync(inst.symbol, timeframe=timeframe, limit=240)
                provider_name = (candles[-1].source_provider or "quotex_import") if candles else self._quotex_provider.name
                session_open = False
                raw_quote = self._quotex_provider.fetch_live_quote_sync(inst.symbol)
            else:
                provider_name = "kraken_provider"
                session_open = True
                candles, raw_quote = self._fetch_crypto_candles_and_quote(inst, timeframe=timeframe, limit=240, force_refresh=force_refresh)

        if not candles and raw_quote is None:
            return existing

        # Ingest historical candles into rolling state
        if candles:
            if canon in self._states:
                # Replace timeframe candle list cleanly to avoid duplicates
                target_list = self.get_candles_list(self._states[canon], timeframe)
                target_list.clear()
            for c in candles:
                self.on_candle(c, canonical_override=canon)
            # Also populate 5m if a different timeframe was requested and 5m is empty
            state_obj = self._states.get(canon)
            if state_obj and timeframe != "5m" and not state_obj.rolling_candles_5m:
                state_obj.rolling_candles_5m = list(self.get_candles_list(state_obj, timeframe))
            if state_obj and timeframe != "1h" and not state_obj.rolling_candles_1h:
                state_obj.rolling_candles_1h = list(self.get_candles_list(state_obj, timeframe))

        # Normalize and ingest live quote
        if raw_quote is not None:
            norm_ev = self._normalizer.normalize(raw_quote)
            if isinstance(norm_ev, NormalizedQuoteEvent):
                self.on_quote(norm_ev)
            elif isinstance(norm_ev, NormalizedTradeEvent):
                self.on_trade(norm_ev)
            if canon in self._states:
                raw_vol = float(raw_quote.raw_payload.get("volume", 0.0) or 0.0)
                if raw_vol > 0:
                    self._states[canon].volume_24h = raw_vol
                raw_price = float(raw_quote.raw_payload.get("price", 0.0) or 0.0)
                if raw_price > 0 and (self._states[canon].last_price <= 0 or self._states[canon].bid_price is None):
                    self._states[canon].last_price = raw_price
                src_state = raw_quote.raw_payload.get("source_state")
                if src_state:
                    self._states[canon].source_state = src_state

        state = self._states.get(canon)
        if state:
            state.provider = provider_name
            state.connection_state = "CONNECTED"
            state.session_open = session_open
            active_bars = self.get_candles_list(state, timeframe)
            if candles:
                state.last_candle_time = candles[-1].timestamp
                # Ensure ATR14 is computed from the newly loaded candles
                self._recompute_atr_and_volume(state, active_bars)
            if active_bars:
                self._synchronize_mtf_and_developing_day(state, active_bars, base_tf=timeframe)
            now = datetime.now(UTC)
            ev_ts = state.provider_event_timestamp or state.last_tick_time
            if ev_ts:
                age_sec, skew_sec, skew_det, ts_val, ts_reason = self.calculate_observation_age_and_skew(
                    ev_ts, state.reception_timestamp, now
                )
                state.data_age_seconds = age_sec
                state.clock_skew_seconds = skew_sec
                state.clock_skew_detected = skew_det
                state.timestamp_valid = ts_val
                state.timestamp_invalid_reason = ts_reason
            feed_st, reason = self.derive_feed_state(
                market=state.market,
                provider=state.provider,
                event_timestamp=ev_ts,
                session_open=state.session_open,
                last_price=state.last_price,
                connection_state=state.connection_state,
                stale_threshold_seconds=self.stale_threshold_seconds,
            )
            state.feed_state = feed_st.value
            state.staleness_reason = reason
            state.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
            state.source_state = self.derive_source_state(
                market=state.market,
                provider=state.provider,
                is_stale=state.is_stale,
                last_price=state.last_price,
                connection_state=state.connection_state,
                session_open=state.session_open,
                event_timestamp=ev_ts,
                stale_threshold_seconds=self.stale_threshold_seconds,
            ).value

        return state

    @_synchronized_state
    def get_state(self, symbol_or_query: str, auto_fetch: bool = False) -> InstrumentMarketState | None:
        """Get the current live market state for an instrument."""
        inst = UniverseService.resolve_arbitrary_stock(symbol_or_query)
        canon = inst.canonical_symbol if inst else symbol_or_query

        state = self._states.get(canon)
        if state is None and auto_fetch:
            return self.ensure_instrument_state(symbol_or_query)
        if state:
            now = datetime.now(UTC)
            ev_ts = state.provider_event_timestamp or state.last_tick_time
            if ev_ts:
                age_sec, skew_sec, skew_det, ts_val, ts_reason = self.calculate_observation_age_and_skew(
                    ev_ts, state.reception_timestamp, now
                )
                state.data_age_seconds = age_sec
                state.clock_skew_seconds = skew_sec
                state.clock_skew_detected = skew_det
                state.timestamp_valid = ts_val
                state.timestamp_invalid_reason = ts_reason
            feed_st, reason = self.derive_feed_state(
                market=state.market,
                provider=state.provider,
                event_timestamp=ev_ts,
                session_open=state.session_open,
                last_price=state.last_price,
                connection_state=state.connection_state,
                stale_threshold_seconds=self.stale_threshold_seconds,
            )
            state.feed_state = feed_st.value
            state.staleness_reason = reason
            state.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
            state.source_state = self.derive_source_state(
                market=state.market,
                provider=state.provider,
                is_stale=state.is_stale,
                last_price=state.last_price,
                connection_state=state.connection_state,
                session_open=state.session_open,
                event_timestamp=ev_ts,
                stale_threshold_seconds=self.stale_threshold_seconds,
            ).value
            fresh_status, _ = self.classify_data_freshness(
                market=state.market,
                provider=state.provider,
                event_timestamp=ev_ts,
                session_open=state.session_open,
                last_price=state.last_price,
                bid_price=state.bid_price,
                ask_price=state.ask_price,
                connection_state=state.connection_state,
                stale_threshold_seconds=self.stale_threshold_seconds,
                consecutive_unchanged_count=state.consecutive_unchanged_count,
                now=now,
            )
            state.data_freshness_status = fresh_status.value
            state.feed_stalled = (fresh_status == DataFreshnessStatus.FEED_STALLED)
        return state

    @_synchronized_state
    def get_all_states(self, market: MarketType | None = None) -> list[InstrumentMarketState]:
        """Get live market states across all monitored venues."""
        now = datetime.now(UTC)
        res = []
        for state in self._states.values():
            ev_ts = state.provider_event_timestamp or state.last_tick_time
            if ev_ts:
                state.data_age_seconds = max(0.0, (now - ev_ts).total_seconds())
            feed_st, reason = self.derive_feed_state(
                market=state.market,
                provider=state.provider,
                event_timestamp=ev_ts,
                session_open=state.session_open,
                last_price=state.last_price,
                connection_state=state.connection_state,
                stale_threshold_seconds=self.stale_threshold_seconds,
            )
            state.feed_state = feed_st.value
            state.staleness_reason = reason
            state.is_stale = feed_st in (FeedState.STALE, FeedState.UNAVAILABLE, FeedState.ERROR, FeedState.DISCONNECTED)
            state.source_state = self.derive_source_state(
                market=state.market,
                provider=state.provider,
                is_stale=state.is_stale,
                last_price=state.last_price,
                connection_state=state.connection_state,
                session_open=state.session_open,
                event_timestamp=ev_ts,
                stale_threshold_seconds=self.stale_threshold_seconds,
            ).value
            fresh_status, _ = self.classify_data_freshness(
                market=state.market,
                provider=state.provider,
                event_timestamp=ev_ts,
                session_open=state.session_open,
                last_price=state.last_price,
                bid_price=state.bid_price,
                ask_price=state.ask_price,
                connection_state=state.connection_state,
                stale_threshold_seconds=self.stale_threshold_seconds,
                consecutive_unchanged_count=state.consecutive_unchanged_count,
                now=now,
            )
            state.data_freshness_status = fresh_status.value
            state.feed_stalled = (fresh_status == DataFreshnessStatus.FEED_STALLED)
            if market is None or state.market == market:
                res.append(state)
        return res

    @_synchronized_state
    def get_provenance_audit(self, symbol_or_query: str) -> dict[str, Any]:
        """Produce exhaustive runtime provenance telemetry for an instrument."""
        inst = UniverseService.resolve_arbitrary_stock(symbol_or_query)
        if not inst:
            return {"status": "UNKNOWN_INSTRUMENT", "symbol": symbol_or_query}
        canon = inst.canonical_symbol
        st = self._states.get(canon)
        if not st:
            return {
                "symbol": inst.symbol,
                "canonical_symbol": canon,
                "exchange": inst.exchange,
                "market": inst.market.value,
                "status": "UNLOADED",
            }

        prov_ts = st.provider_event_timestamp
        rec_ts = st.reception_timestamp or st.received_at
        store_ts = st.storage_timestamp
        data_age = st.data_age_seconds
        return {
            "symbol": inst.symbol,
            "canonical_symbol": canon,
            "exchange": inst.exchange,
            "market": inst.market.value,
            "provider": st.provider,
            "feed_classification": st.feed_state,
            "connection_state": st.connection_state,
            "session_open": st.session_open,
            "is_stale": st.is_stale,
            "displayed_price": st.last_price,
            "bid_price": st.bid_price,
            "ask_price": st.ask_price,
            "spread": st.spread,
            "data_age_seconds": round(data_age, 2),
            "provider_event_timestamp": prov_ts.isoformat() if prov_ts else None,
            "reception_timestamp": rec_ts.isoformat() if rec_ts else None,
            "stored_observation_timestamp": store_ts.isoformat() if store_ts else None,
            "observation_changed": getattr(st, "observation_changed", False),
            "consecutive_unchanged_count": getattr(st, "consecutive_unchanged_count", 0),
            "rolling_candles_count": len(st.rolling_candles_5m),
        }
