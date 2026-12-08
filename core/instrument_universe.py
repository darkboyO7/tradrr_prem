"""Trading Intelligence Platform - Authoritative Instrument Identity & Universe Layer (Phase 4).

Establishes an extensible, authoritative instrument identity model with explicit lifecycle states:
- DISCOVERED: Discovered via raw exchange master or listing, basic attributes known.
- VERIFIED: Validated contract parameters (lot size, tick size, precision, settlement, exchange session).
- LIVE_AVAILABLE: Verified live feeds continuously streaming real-time observations.
- STALE: Previously live, but observations lapsed beyond freshness thresholds.
- UNSUPPORTED: Recognized symbol but unsupported asset class or unverified trading venue.
- UNAVAILABLE: Feed disconnected, permanently delisted, or quarantined (e.g. Quotex synthetic OTC).

Strictly eliminates unsafe assumptions and unknown-symbol substitutions:
If an instrument cannot be resolved by exact canonical symbol, ticker, scrip code, ISIN,
or registered alias, resolution fails closed and returns None/UNSUPPORTED.
Never substitutes random fuzzy matches.
"""

from __future__ import annotations

import abc
import re
import threading
from datetime import UTC, datetime
from enum import Enum
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from core.instrument import AssetClass, MarketType, SettlementType
from core.logging import get_logger

logger = get_logger(__name__)


class InstrumentLifecycleState(str, Enum):
    """Explicit lifecycle states for all universe instruments."""

    DISCOVERED = "DISCOVERED"
    VERIFIED = "VERIFIED"
    LIVE_AVAILABLE = "LIVE_AVAILABLE"
    STALE = "STALE"
    UNSUPPORTED = "UNSUPPORTED"
    UNAVAILABLE = "UNAVAILABLE"


class AuthoritativeInstrument(BaseModel):
    """Institutional canonical instrument identity model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(..., description="Local trading symbol, e.g. 'TCS'")
    canonical_symbol: str = Field(..., description="Qualified canonical symbol, e.g. 'NSE:TCS'")
    market: MarketType = Field(..., description="Market segment")
    exchange: str = Field(..., description="Operating exchange, e.g. 'NSE', 'BSE', 'KRAKEN'")
    asset_class: AssetClass = Field(..., description="Institutional asset classification")
    base_currency: str = Field(default="INR", description="Base asset currency")
    quote_currency: str = Field(default="INR", description="Quote currency")
    isin: str = Field(default="", description="International Securities Identification Number")
    scrip_code: str = Field(default="", description="Exchange scrip or security code (e.g. BSE 532540)")
    series: str = Field(default="EQ", description="Security series/group (e.g. EQ, BE, SM)")
    tick_size: float = Field(default=0.05, gt=0.0, description="Minimum price movement increment")
    lot_size: float = Field(default=1.0, gt=0.0, description="Trading lot size")
    price_precision: int = Field(default=2, ge=0, description="Decimal places for price")
    quantity_precision: int = Field(default=0, ge=0, description="Decimal places for order size")
    settlement_type: SettlementType = Field(default=SettlementType.T_PLUS_1, description="Settlement cycle")
    lifecycle_state: InstrumentLifecycleState = Field(
        default=InstrumentLifecycleState.DISCOVERED,
        description="Operational lifecycle state",
    )
    trading_status: str = Field(default="ACTIVE", description="ACTIVE, SUSPENDED, DELISTED")
    data_provider: str = Field(default="unknown", description="Primary market data feed provider")
    quarantined: bool = Field(default=False, description="True if feed is quarantined from execution")
    last_verified_at: datetime | None = Field(default=None, description="Timestamp of contract verification")
    last_live_at: datetime | None = Field(default=None, description="Timestamp of most recent verified live tick")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Exchange-specific metadata")


class BaseExchangeAdapter(abc.ABC):
    """Extensible base adapter for exchange-specific symbol formatting and rules."""

    @property
    @abc.abstractmethod
    def market_type(self) -> MarketType:
        """Market type for this adapter."""

    @property
    @abc.abstractmethod
    def exchange_name(self) -> str:
        """Name of the exchange."""

    @abc.abstractmethod
    def validate_symbol(self, symbol: str) -> str:
        """Validate and clean local symbol."""

    @abc.abstractmethod
    def format_canonical(self, symbol: str) -> str:
        """Format symbol to authoritative canonical string."""

    @abc.abstractmethod
    def create_instrument(self, symbol: str, **kwargs: Any) -> AuthoritativeInstrument:
        """Construct a validated AuthoritativeInstrument instance."""


class NSEExchangeAdapter(BaseExchangeAdapter):
    """Adapter for National Stock Exchange of India (NSE)."""

    @property
    def market_type(self) -> MarketType:
        return MarketType.NSE

    @property
    def exchange_name(self) -> str:
        return "NSE"

    def validate_symbol(self, symbol: str) -> str:
        clean = symbol.strip().upper().replace("NSE:", "")
        if not clean or not re.fullmatch(r"^[A-Z0-9_\-&]{1,30}$", clean):
            raise ValueError(f"Invalid NSE symbol format: {symbol!r}")
        return clean

    def format_canonical(self, symbol: str) -> str:
        clean = self.validate_symbol(symbol)
        return f"NSE:{clean}"

    def create_instrument(self, symbol: str, **kwargs: Any) -> AuthoritativeInstrument:
        clean = self.validate_symbol(symbol)
        canon = f"NSE:{clean}"
        return AuthoritativeInstrument(
            symbol=clean,
            canonical_symbol=canon,
            market=MarketType.NSE,
            exchange="NSE",
            asset_class=kwargs.get("asset_class", AssetClass.EQUITY),
            base_currency=kwargs.get("base_currency", "INR"),
            quote_currency="INR",
            isin=kwargs.get("isin", ""),
            scrip_code=kwargs.get("scrip_code", ""),
            series=kwargs.get("series", "EQ"),
            tick_size=float(kwargs.get("tick_size", 0.05)),
            lot_size=float(kwargs.get("lot_size", 1.0)),
            price_precision=2,
            quantity_precision=0,
            settlement_type=SettlementType.T_PLUS_1,
            lifecycle_state=kwargs.get("lifecycle_state", InstrumentLifecycleState.VERIFIED),
            trading_status=kwargs.get("trading_status", "ACTIVE"),
            data_provider=kwargs.get("data_provider", "groww_nse"),
            quarantined=False,
            last_verified_at=datetime.now(UTC),
            metadata=kwargs.get("metadata", {}),
        )


class BSEExchangeAdapter(BaseExchangeAdapter):
    """Adapter for Bombay Stock Exchange (BSE)."""

    @property
    def market_type(self) -> MarketType:
        return MarketType.BSE

    @property
    def exchange_name(self) -> str:
        return "BSE"

    def validate_symbol(self, symbol: str) -> str:
        clean = symbol.strip().upper().replace("BSE:", "")
        if not clean or not re.fullmatch(r"^[A-Z0-9_\-&]{1,30}$", clean):
            raise ValueError(f"Invalid BSE symbol format: {symbol!r}")
        return clean

    def format_canonical(self, symbol: str) -> str:
        clean = self.validate_symbol(symbol)
        return f"BSE:{clean}"

    def create_instrument(self, symbol: str, **kwargs: Any) -> AuthoritativeInstrument:
        clean = self.validate_symbol(symbol)
        canon = f"BSE:{clean}"
        return AuthoritativeInstrument(
            symbol=clean,
            canonical_symbol=canon,
            market=MarketType.BSE,
            exchange="BSE",
            asset_class=kwargs.get("asset_class", AssetClass.EQUITY),
            base_currency=kwargs.get("base_currency", "INR"),
            quote_currency="INR",
            isin=kwargs.get("isin", ""),
            scrip_code=str(kwargs.get("scrip_code", "")),
            series=kwargs.get("series", "EQ"),
            tick_size=float(kwargs.get("tick_size", 0.05)),
            lot_size=float(kwargs.get("lot_size", 1.0)),
            price_precision=2,
            quantity_precision=0,
            settlement_type=SettlementType.T_PLUS_1,
            lifecycle_state=kwargs.get("lifecycle_state", InstrumentLifecycleState.VERIFIED),
            trading_status=kwargs.get("trading_status", "ACTIVE"),
            data_provider=kwargs.get("data_provider", "groww_bse"),
            quarantined=False,
            last_verified_at=datetime.now(UTC),
            metadata=kwargs.get("metadata", {}),
        )


class ForexExchangeAdapter(BaseExchangeAdapter):
    """Adapter for Foreign Exchange (Forex) Over-The-Counter Markets."""

    @property
    def market_type(self) -> MarketType:
        return MarketType.FOREX

    @property
    def exchange_name(self) -> str:
        return "FOREX"

    def validate_symbol(self, symbol: str) -> str:
        clean = symbol.strip().upper().replace("FOREX:", "").replace("FX:", "").replace("/", "")
        if not clean or not re.fullmatch(r"^[A-Z]{6}$", clean):
            raise ValueError(f"Invalid Forex pair format (must be 6 alpha characters, e.g. EURUSD): {symbol!r}")
        return clean

    def format_canonical(self, symbol: str) -> str:
        clean = self.validate_symbol(symbol)
        return f"FOREX:{clean}"

    def create_instrument(self, symbol: str, **kwargs: Any) -> AuthoritativeInstrument:
        clean = self.validate_symbol(symbol)
        base = clean[:3]
        quote = clean[3:]
        canon = f"FOREX:{clean}"
        is_jpy = quote == "JPY"
        return AuthoritativeInstrument(
            symbol=clean,
            canonical_symbol=canon,
            market=MarketType.FOREX,
            exchange="KRAKEN_FX",
            asset_class=AssetClass.FOREX,
            base_currency=base,
            quote_currency=quote,
            tick_size=0.001 if is_jpy else 0.00001,
            lot_size=1000.0,
            price_precision=3 if is_jpy else 5,
            quantity_precision=2,
            settlement_type=SettlementType.T_PLUS_2,
            lifecycle_state=kwargs.get("lifecycle_state", InstrumentLifecycleState.VERIFIED),
            trading_status="ACTIVE",
            data_provider="kraken_forex",
            quarantined=False,
            last_verified_at=datetime.now(UTC),
            metadata={"base_pair": f"{base}/{quote}"},
        )


class CryptoExchangeAdapter(BaseExchangeAdapter):
    """Adapter for Spot Cryptocurrency Markets."""

    @property
    def market_type(self) -> MarketType:
        return MarketType.CRYPTO

    @property
    def exchange_name(self) -> str:
        return "CRYPTO"

    def validate_symbol(self, symbol: str) -> str:
        clean = symbol.strip().upper().replace("CRYPTO:", "").replace("/", "").replace("-", "")
        if not clean or not re.fullmatch(r"^[A-Z0-9]{4,15}$", clean):
            raise ValueError(f"Invalid Crypto pair format: {symbol!r}")
        return clean

    def format_canonical(self, symbol: str) -> str:
        clean = self.validate_symbol(symbol)
        return f"CRYPTO:{clean}"

    def create_instrument(self, symbol: str, **kwargs: Any) -> AuthoritativeInstrument:
        clean = self.validate_symbol(symbol)
        canon = f"CRYPTO:{clean}"
        quote = "USDT" if "USDT" in clean else ("USD" if clean.endswith("USD") else "BTC")
        base = clean.replace(quote, "")
        return AuthoritativeInstrument(
            symbol=clean,
            canonical_symbol=canon,
            market=MarketType.CRYPTO,
            exchange="COINBASE",
            asset_class=AssetClass.CRYPTO,
            base_currency=base,
            quote_currency=quote,
            tick_size=0.01,
            lot_size=0.0001,
            price_precision=2,
            quantity_precision=6,
            settlement_type=SettlementType.INSTANT,
            lifecycle_state=kwargs.get("lifecycle_state", InstrumentLifecycleState.VERIFIED),
            trading_status="ACTIVE",
            data_provider="coinbase_public",
            quarantined=False,
            last_verified_at=datetime.now(UTC),
            metadata=kwargs.get("metadata", {}),
        )


class QuotexExchangeAdapter(BaseExchangeAdapter):
    """Adapter for Quotex Platform - strictly quarantined and fail-closed."""

    @property
    def market_type(self) -> MarketType:
        return MarketType.QUOTEX

    @property
    def exchange_name(self) -> str:
        return "QUOTEX"

    def validate_symbol(self, symbol: str) -> str:
        clean = symbol.strip().upper().replace("QUOTEX:", "")
        return clean

    def format_canonical(self, symbol: str) -> str:
        clean = self.validate_symbol(symbol)
        return f"QUOTEX:{clean}"

    def create_instrument(self, symbol: str, **kwargs: Any) -> AuthoritativeInstrument:
        clean = self.validate_symbol(symbol)
        canon = f"QUOTEX:{clean}"
        return AuthoritativeInstrument(
            symbol=clean,
            canonical_symbol=canon,
            market=MarketType.QUOTEX,
            exchange="QUOTEX_PLATFORM",
            asset_class=AssetClass.BINARY_OPTION,
            base_currency="USD",
            quote_currency="USD",
            tick_size=0.0001,
            lot_size=1.0,
            price_precision=4,
            quantity_precision=0,
            settlement_type=SettlementType.INSTANT,
            lifecycle_state=InstrumentLifecycleState.UNAVAILABLE,  # Quarantined & fail-closed
            trading_status="QUARANTINED",
            data_provider="NONE",
            quarantined=True,
            last_verified_at=datetime.now(UTC),
            metadata={"quarantine_reason": "Quotex platform execution API is blocked / non-existent"},
        )


class AuthoritativeInstrumentRegistry:
    """Institutional registry maintaining verified instruments and strict no-guess resolution."""

    _lock: ClassVar[threading.RLock] = threading.RLock()
    _instruments: ClassVar[dict[str, AuthoritativeInstrument]] = {}
    _alias_map: ClassVar[dict[str, str]] = {}
    _isin_map: ClassVar[dict[str, str]] = {}
    _scrip_map: ClassVar[dict[str, str]] = {}
    _adapters: ClassVar[dict[MarketType, BaseExchangeAdapter]] = {
        MarketType.NSE: NSEExchangeAdapter(),
        MarketType.BSE: BSEExchangeAdapter(),
        MarketType.FOREX: ForexExchangeAdapter(),
        MarketType.CRYPTO: CryptoExchangeAdapter(),
        MarketType.QUOTEX: QuotexExchangeAdapter(),
    }

    @classmethod
    def clear(cls) -> None:
        """Clear all registered instruments and indexes (for testing or re-initialization)."""
        with cls._lock:
            cls._instruments.clear()
            cls._alias_map.clear()
            cls._isin_map.clear()
            cls._scrip_map.clear()

    @classmethod
    def register_instrument(
        cls,
        instrument: AuthoritativeInstrument,
        aliases: list[str] | None = None,
    ) -> None:
        """Register an authoritative instrument into the verified security master."""
        with cls._lock:
            canon = instrument.canonical_symbol.upper()
            cls._instruments[canon] = instrument

            # Index by raw symbol if unique or tagged
            cls._alias_map[canon] = canon
            if aliases:
                for a in aliases:
                    cls._alias_map[a.strip().upper()] = canon

            if instrument.isin:
                cls._isin_map[instrument.isin.strip().upper()] = canon

            if instrument.scrip_code:
                cls._scrip_map[instrument.scrip_code.strip().upper()] = canon

    @classmethod
    def update_lifecycle_state(
        cls,
        canonical_symbol: str,
        new_state: InstrumentLifecycleState,
        *,
        last_live_time: datetime | None = None,
    ) -> bool:
        """Atomically update the operational lifecycle state of an instrument."""
        with cls._lock:
            canon = canonical_symbol.strip().upper()
            inst = cls._instruments.get(canon)
            if not inst:
                return False

            # Create updated frozen copy
            updated = AuthoritativeInstrument(
                symbol=inst.symbol,
                canonical_symbol=inst.canonical_symbol,
                market=inst.market,
                exchange=inst.exchange,
                asset_class=inst.asset_class,
                base_currency=inst.base_currency,
                quote_currency=inst.quote_currency,
                isin=inst.isin,
                scrip_code=inst.scrip_code,
                series=inst.series,
                tick_size=inst.tick_size,
                lot_size=inst.lot_size,
                price_precision=inst.price_precision,
                quantity_precision=inst.quantity_precision,
                settlement_type=inst.settlement_type,
                lifecycle_state=new_state,
                trading_status=inst.trading_status,
                data_provider=inst.data_provider,
                quarantined=inst.quarantined,
                last_verified_at=inst.last_verified_at,
                last_live_at=last_live_time or (datetime.now(UTC) if new_state == InstrumentLifecycleState.LIVE_AVAILABLE else inst.last_live_at),
                metadata=inst.metadata,
            )
            cls._instruments[canon] = updated
            return True

    @classmethod
    def resolve(
        cls,
        query: str,
        preferred_market: MarketType | str | None = None,
    ) -> AuthoritativeInstrument | None:
        """Strictly resolve an instrument identifier without unsafe fuzzy guessing.

        Resolution Order:
        1. Exact Canonical Symbol (e.g. 'NSE:TCS', 'BSE:532540', 'FOREX:EURUSD')
        2. ISIN Match (e.g. 'INE467B01029')
        3. BSE Scrip Code Match (e.g. '532540')
        4. Exact Registered Alias (e.g. 'TCS.NS', 'TCS.BO')
        5. Exact Local Symbol with Preferred Market Qualifier (e.g. query='TCS', pref='NSE' -> 'NSE:TCS')

        Returns None if instrument is not verified. Never returns an unrelated stock match.
        """
        if not query:
            return None

        clean_q = query.strip().upper()
        with cls._lock:
            # 1. Exact canonical
            if clean_q in cls._instruments:
                return cls._instruments[clean_q]

            # 2. ISIN match
            if clean_q in cls._isin_map:
                canon = cls._isin_map[clean_q]
                return cls._instruments.get(canon)

            # 3. BSE Scrip Code match
            if clean_q in cls._scrip_map:
                canon = cls._scrip_map[clean_q]
                return cls._instruments.get(canon)

            # 4. Registered alias match
            if clean_q in cls._alias_map:
                canon = cls._alias_map[clean_q]
                return cls._instruments.get(canon)

            # 5. Preferred market qualified attempt
            if preferred_market and ":" not in clean_q:
                pref_str = preferred_market.value if hasattr(preferred_market, "value") else str(preferred_market).upper()
                candidate = f"{pref_str}:{clean_q}"
                if candidate in cls._instruments:
                    return cls._instruments[candidate]
                if candidate in cls._alias_map:
                    return cls._instruments.get(cls._alias_map[candidate])

            # 6. Default NSE check for unqualified Indian equity symbols
            if ":" not in clean_q and not clean_q.isdigit():
                candidate = f"NSE:{clean_q}"
                if candidate in cls._instruments:
                    return cls._instruments[candidate]

            # No exact match found — fail closed rather than guessing!
            return None

    @classmethod
    def get_instruments_by_state(
        cls,
        state: InstrumentLifecycleState,
        market: MarketType | None = None,
    ) -> list[AuthoritativeInstrument]:
        """Filter verified instruments by their current operational lifecycle state."""
        with cls._lock:
            return [
                inst for inst in cls._instruments.values()
                if inst.lifecycle_state == state and (market is None or inst.market == market)
            ]

    @classmethod
    def initialize_core_universe(cls) -> None:
        """Seed the authoritative registry with foundational institutional symbols."""
        with cls._lock:
            if cls._instruments:
                return

            # NSE Core Liquid Basket
            nse = cls._adapters[MarketType.NSE]
            core_nse = [
                ("RELIANCE", "INE002A01018", 2845.0, 0.05),
                ("TCS", "INE467B01029", 4120.0, 0.05),
                ("INFY", "INE009A01021", 1850.0, 0.05),
                ("HDFCBANK", "INE040A01034", 1720.0, 0.05),
                ("ICICIBANK", "INE090A01021", 1260.0, 0.05),
                ("SBIN", "INE062A01020", 815.0, 0.05),
                ("BHARTIARTL", "INE397D01024", 1580.0, 0.05),
                ("ITC", "INE154A01025", 475.0, 0.05),
                ("LT", "INE018A01030", 3640.0, 0.05),
                ("KOTAKBANK", "INE237A01028", 1790.0, 0.05),
            ]
            for sym, isin, _, tick in core_nse:
                inst = nse.create_instrument(
                    sym,
                    isin=isin,
                    tick_size=tick,
                    lifecycle_state=InstrumentLifecycleState.LIVE_AVAILABLE,
                )
                cls.register_instrument(inst, aliases=[f"{sym}.NS", sym])

            # BSE Core Cross-Listed
            bse = cls._adapters[MarketType.BSE]
            core_bse = [
                ("RELIANCE", "500325", "INE002A01018"),
                ("TCS", "532540", "INE467B01029"),
                ("INFY", "500209", "INE009A01021"),
                ("HDFCBANK", "500180", "INE040A01034"),
                ("ICICIBANK", "532174", "INE090A01021"),
            ]
            for sym, scrip, isin in core_bse:
                inst = bse.create_instrument(
                    sym,
                    scrip_code=scrip,
                    isin=isin,
                    lifecycle_state=InstrumentLifecycleState.LIVE_AVAILABLE,
                )
                cls.register_instrument(inst, aliases=[f"{sym}.BO", scrip])

            # Forex Majors
            forex = cls._adapters[MarketType.FOREX]
            core_fx = ["EURUSD", "GBPUSD", "USDJPY", "USDINR", "AUDUSD", "USDCAD", "USDCHF"]
            for pair in core_fx:
                inst = forex.create_instrument(pair, lifecycle_state=InstrumentLifecycleState.LIVE_AVAILABLE)
                cls.register_instrument(inst, aliases=[f"{pair[:3]}/{pair[3:]}", pair])

            # Crypto Majors
            crypto = cls._adapters[MarketType.CRYPTO]
            core_crypto = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
            for pair in core_crypto:
                inst = crypto.create_instrument(pair, lifecycle_state=InstrumentLifecycleState.LIVE_AVAILABLE)
                cls.register_instrument(inst, aliases=[f"{pair.replace('USDT', '')}/USDT", pair])

            # Quotex Quarantined
            quotex = cls._adapters[MarketType.QUOTEX]
            inst_qx = quotex.create_instrument("EURUSD_OTC")
            cls.register_instrument(inst_qx, aliases=["EURUSD_OTC"])


# Initialize on module import
AuthoritativeInstrumentRegistry.initialize_core_universe()
