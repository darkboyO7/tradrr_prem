"""Trading Intelligence Platform - Truthful Freshness & Quotex Quarantine Engine (Phase 4).

Core Invariants:
1. Truthful Freshness Classification:
   - LIVE: Verified real-time observation within strict freshness threshold (< 5-15s).
   - CACHED: Historical or cached data replayed from local disk/store. NEVER labeled LIVE.
   - DELAYED: Explicitly delayed feed (e.g. 15-minute exchange delayed quotes).
   - STALE: Silence exceeding freshness threshold during an active open trading session.
   - CLOSED: Market is outside operating hours, on weekend, or observing an exchange holiday.
   - UNAVAILABLE: Provider offline, error, or feed quarantined.

2. Quotex Platform Quarantine & Zero Proxy Substitution:
   - Quotex binary options feed is strictly quarantined from execution and intelligence fusion.
   - Immediately returns UNAVAILABLE with code QUOTEX_DATA_UNAVAILABLE.
   - Strictly prohibits fuzzy or proxy substitution: Under no circumstance may real Forex or Crypto
     market data be silently substituted for Quotex proprietary synthetic OTC pairs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.instrument import AssetClass, MarketType
from core.instrument_universe import AuthoritativeInstrument, AuthoritativeInstrumentRegistry, InstrumentLifecycleState
from core.logging import get_logger
from data.market_calendar import MultiExchangeMarketCalendar

logger = get_logger(__name__)


class FreshnessState(str, Enum):
    """Authoritative freshness state classification."""

    LIVE = "LIVE"                    # Real-time streaming observation received within freshness threshold
    CACHED = "CACHED"                # Loaded from disk/database cache. NEVER labeled LIVE.
    DELAYED = "DELAYED"              # 15-minute standard exchange delayed data
    STALE = "STALE"                  # Stream silence exceeding threshold during open market session
    CLOSED = "CLOSED"                # Market is currently closed (weekend, holiday, or non-operating hours)
    UNAVAILABLE = "UNAVAILABLE"      # Feed disconnected, failed, or quarantined


class FreshnessEvaluation(BaseModel):
    """Detailed audit verdict of market data observation freshness."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_symbol: str
    market: MarketType
    state: FreshnessState
    observation_timestamp_utc: datetime
    evaluated_at_utc: datetime
    age_seconds: float
    stale_threshold_seconds: float
    is_live_usable: bool = Field(..., description="True ONLY if state is LIVE and market is open")
    is_cached: bool = Field(default=False, description="True if loaded from historical cache")
    quarantined: bool = Field(default=False, description="True if source feed is quarantined")
    status_reason: str = Field(default="OK")


class QuotexQuarantineViolation(Exception):
    """Raised when an illegal attempt is made to substitute or un-quarantine Quotex feeds."""


class TruthfulFreshnessClassifier:
    """Institutional freshness evaluation engine enforcing truthful audit standards."""

    DEFAULT_STALE_THRESHOLD_SECONDS = 15.0

    @classmethod
    def evaluate_freshness(
        cls,
        canonical_symbol: str,
        observation_timestamp_utc: datetime,
        source_type: str = "live_stream",  # 'live_stream', 'disk_cache', 'historical_db', 'delayed_feed'
        market: MarketType | None = None,
        stale_threshold_seconds: float | None = None,
        now_dt: datetime | None = None,
    ) -> FreshnessEvaluation:
        """Evaluate observation freshness with strict truthful classification and zero-leakage rules."""
        now_utc = now_dt.astimezone(UTC) if now_dt else datetime.now(UTC)
        obs_utc = observation_timestamp_utc.astimezone(UTC)
        threshold = stale_threshold_seconds or cls.DEFAULT_STALE_THRESHOLD_SECONDS
        age_sec = max(0.0, (now_utc - obs_utc).total_seconds())

        # Resolve market and instrument
        clean_canon = canonical_symbol.strip().upper()
        if market is None:
            if clean_canon.startswith("NSE:"):
                market = MarketType.NSE
            elif clean_canon.startswith("BSE:"):
                market = MarketType.BSE
            elif clean_canon.startswith("FOREX:"):
                market = MarketType.FOREX
            elif clean_canon.startswith("CRYPTO:"):
                market = MarketType.CRYPTO
            elif clean_canon.startswith("QUOTEX:"):
                market = MarketType.QUOTEX
            else:
                market = MarketType.NSE

        # 1. Quotex Platform Quarantine Check
        if market == MarketType.QUOTEX or "QUOTEX:" in clean_canon:
            return FreshnessEvaluation(
                canonical_symbol=clean_canon,
                market=MarketType.QUOTEX,
                state=FreshnessState.UNAVAILABLE,
                observation_timestamp_utc=obs_utc,
                evaluated_at_utc=now_utc,
                age_seconds=round(age_sec, 2),
                stale_threshold_seconds=threshold,
                is_live_usable=False,
                is_cached=False,
                quarantined=True,
                status_reason="QUOTEX_DATA_UNAVAILABLE: Synthetic broker feed quarantined. Real-money execution disabled.",
            )

        # 2. Strict Disk/Cache Invariant: Disk cached observations MUST be labeled CACHED
        if source_type in ("disk_cache", "historical_db", "parquet_store", "replayed_cache"):
            return FreshnessEvaluation(
                canonical_symbol=clean_canon,
                market=market,
                state=FreshnessState.CACHED,
                observation_timestamp_utc=obs_utc,
                evaluated_at_utc=now_utc,
                age_seconds=round(age_sec, 2),
                stale_threshold_seconds=threshold,
                is_live_usable=False,
                is_cached=True,
                quarantined=False,
                status_reason="Observation loaded from historical/disk cache. Never labeled LIVE.",
            )

        # 3. Explicit Delayed Stream
        if source_type == "delayed_feed":
            return FreshnessEvaluation(
                canonical_symbol=clean_canon,
                market=market,
                state=FreshnessState.DELAYED,
                observation_timestamp_utc=obs_utc,
                evaluated_at_utc=now_utc,
                age_seconds=round(age_sec, 2),
                stale_threshold_seconds=threshold,
                is_live_usable=False,
                is_cached=False,
                quarantined=False,
                status_reason="Exchange delayed feed (15-minute standard delay).",
            )

        # 4. Market Operating Hours Check
        is_open = MultiExchangeMarketCalendar.is_market_open(market, now_utc)
        if not is_open:
            return FreshnessEvaluation(
                canonical_symbol=clean_canon,
                market=market,
                state=FreshnessState.CLOSED,
                observation_timestamp_utc=obs_utc,
                evaluated_at_utc=now_utc,
                age_seconds=round(age_sec, 2),
                stale_threshold_seconds=threshold,
                is_live_usable=False,
                is_cached=False,
                quarantined=False,
                status_reason=f"Market {market.value} is currently CLOSED (weekend, holiday, or post-session).",
            )

        # 5. Live Stream Evaluation (Market is OPEN)
        if age_sec <= threshold:
            return FreshnessEvaluation(
                canonical_symbol=clean_canon,
                market=market,
                state=FreshnessState.LIVE,
                observation_timestamp_utc=obs_utc,
                evaluated_at_utc=now_utc,
                age_seconds=round(age_sec, 2),
                stale_threshold_seconds=threshold,
                is_live_usable=True,
                is_cached=False,
                quarantined=False,
                status_reason="Live streaming observation within acceptable threshold.",
            )
        else:
            return FreshnessEvaluation(
                canonical_symbol=clean_canon,
                market=market,
                state=FreshnessState.STALE,
                observation_timestamp_utc=obs_utc,
                evaluated_at_utc=now_utc,
                age_seconds=round(age_sec, 2),
                stale_threshold_seconds=threshold,
                is_live_usable=False,
                is_cached=False,
                quarantined=False,
                status_reason=f"Observation silence ({age_sec:.1f}s) exceeded stale threshold ({threshold:.1f}s) during open market.",
            )

    @classmethod
    def assert_no_quotex_proxy_substitution(cls, target_symbol: str, source_provider_symbol: str) -> None:
        """Enforce zero proxy substitution for Quotex feeds. Raises QuotexQuarantineViolation on attempt."""
        target_clean = target_symbol.strip().upper()
        source_clean = source_provider_symbol.strip().upper()

        if "QUOTEX" in target_clean:
            if "FOREX" in source_clean or "CRYPTO" in source_clean or "BINANCE" in source_clean or "KRAKEN" in source_clean:
                msg = (
                    f"CRITICAL SAFETY VIOLATION: Illegal proxy substitution attempted! "
                    f"Target {target_symbol!r} cannot be populated by real-market feed {source_provider_symbol!r}."
                )
                logger.error("Quotex proxy substitution blocked", target=target_symbol, source=source_provider_symbol)
                raise QuotexQuarantineViolation(msg)
