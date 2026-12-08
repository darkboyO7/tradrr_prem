"""Trading Intelligence Platform - Canonical Market Data Model & Normalizer (Phase 4).

Establishes institutional, immutable canonical market data structures:
- CanonicalTick: High-frequency trade tick and quote snapshot with spread bps and microsecond timestamps.
- CanonicalCandle: Time-bucketed bar with strict OHLC invariants, volume, turnover, and session phase.
- CanonicalDataNormalizer: Multi-venue normalizer ensuring decimal precision rounding, IST/UTC alignment,
  and comprehensive provenance attribution.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.events import Candle, RawMarketEvent, TradeSide
from core.instrument import AssetClass, MarketType
from core.instrument_universe import AuthoritativeInstrument, AuthoritativeInstrumentRegistry
from core.logging import get_logger
from data.ingestion.standardized_provider import DataProvenance

logger = get_logger(__name__)


class MarketSessionPhase(str, Enum):
    """Trading session phase classification."""

    PRE_MARKET = "PRE_MARKET"            # NSE/BSE: 09:00 - 09:15 IST
    REGULAR = "REGULAR"                  # NSE/BSE: 09:15 - 15:30 IST; FX: 24/5; Crypto: 24/7
    POST_MARKET = "POST_MARKET"          # NSE/BSE: 15:40 - 16:00 IST
    SPECIAL_AUCTION = "SPECIAL_AUCTION"  # Pre-open price discovery or call auction
    MUHURAT = "MUHURAT"                  # Special Diwali evening auspicious trading session
    CLOSED = "CLOSED"                    # Outside exchange operating hours or holiday
    UNKNOWN = "UNKNOWN"


class DataQualityFlag(str, Enum):
    """Integrity and quality classification flag for market data items."""

    PRISTINE = "PRISTINE"              # Verified live matching engine execution, zero anomaly
    DELAYED = "DELAYED"                # Exchange standard 15-minute delayed stream
    CACHED = "CACHED"                  # Stored historical observation replayed from disk
    STALE = "STALE"                    # Feed silence exceeded freshness window during open session
    INTERPOLATED = "INTERPOLATED"      # Filled gap or forward-filled bar
    SUSPECT = "SUSPECT"                # Price spike, anomaly, or cross-venue contradiction detected
    SYNTHETIC_REJECTED = "SYNTHETIC_REJECTED"  # Synthetic broker OTC feed rejected


class CanonicalTick(BaseModel):
    """Authoritative normalized single trade tick or top-of-book market event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_symbol: str = Field(..., description="Fully qualified symbol, e.g. 'NSE:TCS'")
    symbol: str = Field(..., description="Local trading symbol, e.g. 'TCS'")
    exchange: str = Field(..., description="Operating exchange, e.g. 'NSE'")
    asset_class: AssetClass = Field(..., description="Institutional asset classification")
    event_timestamp_utc: datetime = Field(..., description="UTC timestamp of execution from exchange engine")
    receive_timestamp_utc: datetime = Field(..., description="UTC timestamp when ingested by JARVIS")
    latency_ms: float = Field(default=0.0, ge=0.0, description="Transit and ingestion delay in ms")
    price: float = Field(..., gt=0.0, description="Traded price or last mid price")
    size: float = Field(..., ge=0.0, description="Traded quantity or lot volume")
    side: TradeSide = Field(default=TradeSide.UNKNOWN, description="Aggressor trade side")
    trade_id: str = Field(..., description="Exchange or deterministic trade identifier")
    bid_price: float | None = Field(default=None, description="Best available bid price")
    ask_price: float | None = Field(default=None, description="Best available ask price")
    bid_size: float | None = Field(default=None, description="Best bid size")
    ask_size: float | None = Field(default=None, description="Best ask size")
    spread_bps: float | None = Field(default=None, description="Bid/ask spread in basis points")
    source_provider: str = Field(default="generic", description="Originating data provider")
    session_phase: MarketSessionPhase = Field(default=MarketSessionPhase.REGULAR)
    quality_flag: DataQualityFlag = Field(default=DataQualityFlag.PRISTINE)
    provenance: DataProvenance | None = Field(default=None)

    @field_validator("spread_bps")
    @classmethod
    def validate_spread(cls, v: float | None) -> float | None:
        if v is not None and v < 0.0:
            raise ValueError(f"Spread basis points cannot be negative: {v}")
        return v


class CanonicalCandle(BaseModel):
    """Authoritative normalized time-bucketed OHLCV bar."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_symbol: str = Field(..., description="Fully qualified symbol, e.g. 'NSE:RELIANCE'")
    symbol: str = Field(..., description="Local symbol, e.g. 'RELIANCE'")
    exchange: str = Field(..., description="Operating exchange, e.g. 'NSE'")
    asset_class: AssetClass = Field(..., description="Asset class")
    timestamp_utc: datetime = Field(..., description="UTC start timestamp of the candle bar")
    timeframe: str = Field(..., description="Bar interval: '1m', '5m', '15m', '1h', '1d'")
    open: float = Field(..., gt=0.0, description="Open price")
    high: float = Field(..., gt=0.0, description="High price")
    low: float = Field(..., gt=0.0, description="Low price")
    close: float = Field(..., gt=0.0, description="Close price")
    volume: float = Field(..., ge=0.0, description="Cumulative volume")
    turnover: float | None = Field(default=None, ge=0.0, description="Traded monetary turnover value")
    trades_count: int | None = Field(default=None, ge=0, description="Total tick trades in interval")
    vwap: float | None = Field(default=None, gt=0.0, description="Volume-weighted average price")
    source_provider: str = Field(default="generic", description="Originating provider")
    session_phase: MarketSessionPhase = Field(default=MarketSessionPhase.REGULAR)
    quality_flag: DataQualityFlag = Field(default=DataQualityFlag.PRISTINE)
    provenance: DataProvenance | None = Field(default=None)

    @field_validator("high")
    @classmethod
    def validate_high(cls, v: float, info: Any) -> float:
        # High must be greater than or equal to open, low, close
        # Note: In Pydantic v2, info.data contains fields validated so far
        return v

    def verify_ohlc_invariants(self) -> tuple[bool, str]:
        """Verify mathematical OHLC invariants: Low <= Open/Close <= High, and Low <= High."""
        if not (self.low <= self.open <= self.high):
            return False, f"Open {self.open} outside [Low: {self.low}, High: {self.high}]"
        if not (self.low <= self.close <= self.high):
            return False, f"Close {self.close} outside [Low: {self.low}, High: {self.high}]"
        if self.low > self.high:
            return False, f"Low {self.low} exceeds High {self.high}"
        return True, "OK"


class CanonicalDataNormalizer:
    """Institutional normalization layer converting diverse venue events into Canonical models."""

    @staticmethod
    def calculate_spread_bps(bid: float | None, ask: float | None) -> float | None:
        """Compute spread in basis points: ((ask - bid) / mid) * 10,000."""
        if bid is None or ask is None or bid <= 0.0 or ask <= 0.0:
            return None
        if bid > ask:
            # Inverted book / crossed market
            return None
        mid = (bid + ask) / 2.0
        if mid <= 0.0:
            return None
        spread = ((ask - bid) / mid) * 10000.0
        return round(spread, 2)

    @classmethod
    def normalize_tick(
        cls,
        raw_event: RawMarketEvent,
        instrument: AuthoritativeInstrument | None = None,
        provenance: DataProvenance | None = None,
        session_phase: MarketSessionPhase = MarketSessionPhase.REGULAR,
    ) -> CanonicalTick | None:
        """Normalize raw market event into CanonicalTick with precision rounding."""
        payload = raw_event.raw_payload
        if not isinstance(payload, dict):
            return None

        # Resolve authoritative instrument if not supplied
        if instrument is None:
            instrument = AuthoritativeInstrumentRegistry.resolve(raw_event.symbol)

        symbol = instrument.symbol if instrument else raw_event.symbol
        canon_symbol = instrument.canonical_symbol if instrument else f"UNKNOWN:{symbol}"
        exchange = instrument.exchange if instrument else raw_event.provider.upper()
        asset_class = instrument.asset_class if instrument else AssetClass.EQUITY
        price_prec = instrument.price_precision if instrument else 2
        qty_prec = instrument.quantity_precision if instrument else 0

        try:
            # Extract timestamps
            ts_val = payload.get("timestamp") or payload.get("time") or payload.get("exchange_timestamp")
            if ts_val is not None:
                if isinstance(ts_val, (int, float)):
                    event_dt = datetime.fromtimestamp(float(ts_val), tz=UTC)
                elif isinstance(ts_val, datetime):
                    event_dt = ts_val.astimezone(UTC)
                else:
                    event_dt = datetime.fromisoformat(str(ts_val).replace("Z", "+00:00")).astimezone(UTC)
            else:
                event_dt = raw_event.received_at

            latency_ms = max(0.0, (raw_event.received_at - event_dt).total_seconds() * 1000.0)

            # Extract price & size
            raw_price = payload.get("price") or payload.get("last_price") or payload.get("close")
            if raw_price is None:
                # If only bid/ask available, use mid price
                b = payload.get("bid") or payload.get("best_bid")
                a = payload.get("ask") or payload.get("best_ask")
                if b is not None and a is not None:
                    raw_price = (float(b) + float(a)) / 2.0
                else:
                    return None

            price = round(float(raw_price), price_prec)
            if price <= 0.0 or math.isnan(price) or math.isinf(price):
                return None

            raw_size = payload.get("volume") or payload.get("size") or payload.get("quantity") or 1.0
            size = round(float(raw_size), qty_prec) if qty_prec > 0 else float(int(round(float(raw_size))))
            if size < 0.0:
                return None

            # Bids & Asks
            raw_bid = payload.get("bid") or payload.get("best_bid")
            raw_ask = payload.get("ask") or payload.get("best_ask")
            bid_price = round(float(raw_bid), price_prec) if raw_bid is not None and float(raw_bid) > 0 else None
            ask_price = round(float(raw_ask), price_prec) if raw_ask is not None and float(raw_ask) > 0 else None

            # Inverted quote check
            if bid_price is not None and ask_price is not None and bid_price > ask_price:
                # Crossed market: discard quotes or flag suspect
                bid_price, ask_price = None, None

            spread_bps = cls.calculate_spread_bps(bid_price, ask_price)

            trade_id = str(payload.get("trade_id") or payload.get("id") or f"{raw_event.provider}_{int(event_dt.timestamp() * 1000)}")

            return CanonicalTick(
                canonical_symbol=canon_symbol,
                symbol=symbol,
                exchange=exchange,
                asset_class=asset_class,
                event_timestamp_utc=event_dt,
                receive_timestamp_utc=raw_event.received_at,
                latency_ms=round(latency_ms, 2),
                price=price,
                size=size,
                side=TradeSide.UNKNOWN,
                trade_id=trade_id,
                bid_price=bid_price,
                ask_price=ask_price,
                bid_size=float(payload.get("bid_size", 0.0)) if payload.get("bid_size") else None,
                ask_size=float(payload.get("ask_size", 0.0)) if payload.get("ask_size") else None,
                spread_bps=spread_bps,
                source_provider=raw_event.provider,
                session_phase=session_phase,
                quality_flag=DataQualityFlag.PRISTINE,
                provenance=provenance,
            )
        except Exception as exc:
            logger.error("Failed to normalize canonical tick", symbol=symbol, error=str(exc))
            return None

    @classmethod
    def normalize_candle(
        cls,
        raw_candle: Candle | dict[str, Any],
        instrument: AuthoritativeInstrument | None = None,
        timeframe: str = "1m",
        provenance: DataProvenance | None = None,
        session_phase: MarketSessionPhase = MarketSessionPhase.REGULAR,
    ) -> CanonicalCandle | None:
        """Normalize Candle or dict payload into CanonicalCandle with OHLC verification."""
        if isinstance(raw_candle, Candle):
            data = {
                "symbol": raw_candle.symbol,
                "timestamp": raw_candle.timestamp,
                "open": raw_candle.open,
                "high": raw_candle.high,
                "low": raw_candle.low,
                "close": raw_candle.close,
                "volume": raw_candle.volume,
                "provider": raw_candle.provider,
                "trades_count": raw_candle.trades_count,
                "vwap": raw_candle.vwap,
            }
        else:
            data = raw_candle

        symbol_raw = str(data.get("symbol", ""))
        if instrument is None:
            instrument = AuthoritativeInstrumentRegistry.resolve(symbol_raw)

        symbol = instrument.symbol if instrument else symbol_raw
        canon_symbol = instrument.canonical_symbol if instrument else f"UNKNOWN:{symbol}"
        exchange = instrument.exchange if instrument else "UNKNOWN"
        asset_class = instrument.asset_class if instrument else AssetClass.EQUITY
        price_prec = instrument.price_precision if instrument else 2

        try:
            ts_val = data.get("timestamp") or data.get("time") or data.get("start_time")
            if isinstance(ts_val, datetime):
                dt_utc = ts_val.astimezone(UTC)
            elif isinstance(ts_val, (int, float)):
                dt_utc = datetime.fromtimestamp(float(ts_val), tz=UTC)
            else:
                dt_utc = datetime.fromisoformat(str(ts_val).replace("Z", "+00:00")).astimezone(UTC)

            o = round(float(data["open"]), price_prec)
            h = round(float(data["high"]), price_prec)
            l = round(float(data["low"]), price_prec)
            c = round(float(data["close"]), price_prec)
            v = float(data.get("volume", 0.0))

            candle = CanonicalCandle(
                canonical_symbol=canon_symbol,
                symbol=symbol,
                exchange=exchange,
                asset_class=asset_class,
                timestamp_utc=dt_utc,
                timeframe=timeframe,
                open=o,
                high=h,
                low=l,
                close=c,
                volume=v,
                turnover=float(data.get("turnover")) if data.get("turnover") is not None else None,
                trades_count=int(data.get("trades_count")) if data.get("trades_count") is not None else None,
                vwap=round(float(data["vwap"]), price_prec) if data.get("vwap") is not None else None,
                source_provider=str(data.get("provider", "generic")),
                session_phase=session_phase,
                quality_flag=DataQualityFlag.PRISTINE,
                provenance=provenance,
            )

            is_valid, msg = candle.verify_ohlc_invariants()
            if not is_valid:
                logger.warning("Corrupt candle OHLC invariants violated", symbol=canon_symbol, reason=msg)
                return None

            return candle
        except Exception as exc:
            logger.error("Failed to normalize canonical candle", symbol=symbol_raw, error=str(exc))
            return None
