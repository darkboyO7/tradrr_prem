"""Trading Intelligence Platform - Symbol & Instrument Resolution Engine.

Resolves broker aliases, exchange tickers, ISINs, BSE scrip codes, historical symbol changes,
and user search queries to canonical instruments across NSE, BSE, Forex, Quotex, and Crypto markets.
"""

import re
import threading
from typing import ClassVar

from core.exceptions import DataIntegrityError
from core.instrument import AssetClass, Instrument, MarketType, SettlementType, TradingSession
from core.logging import get_logger

logger = get_logger(__name__)


class SymbolResolver:
    """Central repository and resolver for canonical instruments and aliases across venues."""

    _lock: ClassVar[threading.RLock] = threading.RLock()
    _instruments: ClassVar[dict[str, Instrument]] = {}
    _alias_to_canonical: ClassVar[dict[str, str]] = {}
    _sessions: ClassVar[dict[MarketType, TradingSession]] = {}
    _historical_symbol_map: ClassVar[dict[str, str]] = {
        # Authoritative NSE/BSE corporate symbol change history (old -> current)
        "ZOMATO": "ETERNAL",
        "NSE:ZOMATO": "NSE:ETERNAL",
        "BSE:ZOMATO": "BSE:ETERNAL",
        "MINDTREE": "LTM",
        "LTIM": "LTM",
        "INFOSYSTCH": "INFY",
        "TATAGLOBAL": "TATACONSUM",
        "MOTHERSUMI": "MOTHERSON",
        "WELSPUNIND": "WELSPUNLIV",
        "AMARAJABAT": "ARE&M",
        "SRTRANSFIN": "SHRIRAMFIN",
        "HDFC": "HDFCBANK",
        "CADILAHC": "ZYDUSLIFE",
        "PIRAMAL": "PEL",
        "UTIBANK": "AXISBANK",
        "ICICI": "ICICIBANK",
        "BHARTI": "BHARTIARTL",
        "HEROHONDA": "HEROMOTOCO",
        "BAJAJAUTO": "BAJAJ-AUTO",
        "SATYAMCOMP": "TECHM",
        "SESAGOA": "VEDL",
        "STER": "VEDL",
        "RANBAXY": "SUNPHARMA",
    }

    @classmethod
    def _init_sessions(cls) -> None:
        """Configure authoritative exchange trading sessions."""
        with cls._lock:
            cls._sessions[MarketType.NSE] = TradingSession(
                market=MarketType.NSE,
                timezone="Asia/Kolkata",
                start_time="09:15",
                end_time="15:30",
                trading_days=[0, 1, 2, 3, 4],
                is_24_7=False,
            )
            cls._sessions[MarketType.BSE] = TradingSession(
                market=MarketType.BSE,
                timezone="Asia/Kolkata",
                start_time="09:15",
                end_time="15:30",
                trading_days=[0, 1, 2, 3, 4],
                is_24_7=False,
            )
            cls._sessions[MarketType.FOREX] = TradingSession(
                market=MarketType.FOREX,
                timezone="America/New_York",
                start_time="17:00",  # Sunday 5pm to Friday 5pm EST
                end_time="17:00",
                trading_days=[0, 1, 2, 3, 4],
                is_24_7=False,
            )
            cls._sessions[MarketType.QUOTEX] = TradingSession(
                market=MarketType.QUOTEX,
                timezone="UTC",
                start_time="00:00",
                end_time="23:59",
                trading_days=[0, 1, 2, 3, 4, 5, 6],
                is_24_7=True,
            )
            cls._sessions[MarketType.CRYPTO] = TradingSession(
                market=MarketType.CRYPTO,
                timezone="UTC",
                start_time="00:00",
                end_time="23:59",
                trading_days=[0, 1, 2, 3, 4, 5, 6],
                is_24_7=True,
            )

    @classmethod
    def initialize_defaults(cls) -> None:
        """Initialize trading sessions and populate from the dynamic exchange universe cache."""
        with cls._lock:
            cls._instruments.clear()
            cls._alias_to_canonical.clear()
            cls._sessions.clear()
            cls._init_sessions()

            # 1. Forex Institutional Universe (Majors, Minors, Crosses, Liquid Exotics & INR Pairs)
            from forex.registry import ForexRegistry
            for spec in ForexRegistry.get_all_expanded():
                canon = spec.canonical_symbol
                inst = Instrument(
                    symbol=spec.symbol,
                    canonical_symbol=canon,
                    market=MarketType.FOREX,
                    exchange="FOREX",
                    asset_class=AssetClass.FOREX,
                    base_currency=spec.base_currency,
                    quote_currency=spec.quote_currency,
                    tick_size=spec.tick_size,
                    lot_size=1000.0,
                    price_precision=spec.price_precision,
                    quantity_precision=0,
                    contract_multiplier=1.0,
                    settlement_type=SettlementType.T_PLUS_2,
                    maker_fee_pct=0.00002,
                    taker_fee_pct=0.00002,
                    metadata={
                        "name": spec.display_name,
                        "category": spec.category.value if hasattr(spec.category, "value") else str(spec.category),
                        "pip_size": spec.pip_size,
                        "active": True,
                        "trading_status": "ACTIVE",
                        "listing_status": "LISTED",
                        "source": "FOREX_INTERBANK_MASTER",
                        "provider_symbols": spec.provider_symbols,
                    },
                )
                cls.register_instrument(
                    inst,
                    aliases=[
                        canon,
                        spec.symbol,
                        f"FOREX:{spec.symbol}",
                        f"{spec.base_currency}/{spec.quote_currency}",
                        f"{spec.base_currency}-{spec.quote_currency}",
                        f"FX_{spec.symbol}",
                        f"OANDA:{spec.symbol}",
                        f"KRAKEN:{spec.symbol}",
                    ],
                )

            # 2. Crypto Spot Universe with Dynamic Multi-Venue Attribution (Coinbase, Kraken, Binance)
            crypto_pairs = [
                ("BTC-USD", "BTC", "USD", 0.01, 0.00001, 2, 5, "XXBTZUSD", "BTCUSDT"),
                ("BTCUSDT", "BTC", "USDT", 0.01, 0.00001, 2, 5, "XBTUSDT", "BTCUSDT"),
                ("BTC-EUR", "BTC", "EUR", 0.01, 0.00001, 2, 5, "XXBTZEUR", "BTCEUR"),
                ("ETH-USD", "ETH", "USD", 0.01, 0.0001, 2, 4, "XETHZUSD", "ETHUSDT"),
                ("ETHUSDT", "ETH", "USDT", 0.01, 0.0001, 2, 4, "ETHUSDT", "ETHUSDT"),
                ("ETH-EUR", "ETH", "EUR", 0.01, 0.0001, 2, 4, "XETHZEUR", "ETHEUR"),
                ("SOL-USD", "SOL", "USD", 0.01, 0.01, 2, 2, "SOLUSD", "SOLUSDT"),
                ("SOLUSDT", "SOL", "USDT", 0.01, 0.01, 2, 2, "SOLUSDT", "SOLUSDT"),
                ("SOL-EUR", "SOL", "EUR", 0.01, 0.01, 2, 2, "SOLEUR", "SOLEUR"),
                ("BNB-USD", "BNB", "USD", 0.01, 0.01, 2, 2, "BNBUSD", "BNBUSDT"),
                ("BNBUSDT", "BNB", "USDT", 0.01, 0.01, 2, 2, "BNBUSDT", "BNBUSDT"),
                ("XRP-USD", "XRP", "USD", 0.0001, 1.0, 4, 0, "XXRPZUSD", "XRPUSDT"),
                ("XRPUSDT", "XRP", "USDT", 0.0001, 1.0, 4, 0, "XRPUSDT", "XRPUSDT"),
                ("XRP-EUR", "XRP", "EUR", 0.0001, 1.0, 4, 0, "XXRPZEUR", "XRPEUR"),
                ("ADA-USD", "ADA", "USD", 0.0001, 1.0, 4, 0, "ADAUSD", "ADAUSDT"),
                ("ADAUSDT", "ADA", "USDT", 0.0001, 1.0, 4, 0, "ADAUSDT", "ADAUSDT"),
                ("ADA-EUR", "ADA", "EUR", 0.0001, 1.0, 4, 0, "ADAEUR", "ADAEUR"),
                ("DOGE-USD", "DOGE", "USD", 0.00001, 1.0, 5, 0, "XDGUSD", "DOGEUSDT"),
                ("DOGEUSDT", "DOGE", "USDT", 0.00001, 1.0, 5, 0, "DOGEUSDT", "DOGEUSDT"),
                ("AVAX-USD", "AVAX", "USD", 0.01, 0.1, 2, 1, "AVAXUSD", "AVAXUSDT"),
                ("AVAXUSDT", "AVAX", "USDT", 0.01, 0.1, 2, 1, "AVAXUSDT", "AVAXUSDT"),
                ("LINK-USD", "LINK", "USD", 0.001, 0.1, 3, 1, "LINKUSD", "LINKUSDT"),
                ("LINKUSDT", "LINK", "USDT", 0.001, 0.1, 3, 1, "LINKUSDT", "LINKUSDT"),
                ("DOT-USD", "DOT", "USD", 0.001, 0.1, 3, 1, "DOTUSD", "DOTUSDT"),
                ("DOTUSDT", "DOT", "USDT", 0.001, 0.1, 3, 1, "DOTUSDT", "DOTUSDT"),
                ("LTC-USD", "LTC", "USD", 0.01, 0.01, 2, 2, "XLTCZUSD", "LTCUSDT"),
                ("LTCUSDT", "LTC", "USDT", 0.01, 0.01, 2, 2, "LTCUSDT", "LTCUSDT"),
                ("MATIC-USD", "MATIC", "USD", 0.0001, 1.0, 4, 0, "MATICUSD", "MATICUSDT"),
                ("MATICUSDT", "MATIC", "USDT", 0.0001, 1.0, 4, 0, "MATICUSDT", "MATICUSDT"),
                ("POL-USD", "POL", "USD", 0.0001, 1.0, 4, 0, "POLUSD", "POLUSDT"),
                ("UNI-USD", "UNI", "USD", 0.001, 0.1, 3, 1, "UNIUSD", "UNIUSDT"),
                ("UNIUSDT", "UNI", "USDT", 0.001, 0.1, 3, 1, "UNIUSDT", "UNIUSDT"),
                ("NEAR-USD", "NEAR", "USD", 0.001, 0.1, 3, 1, "NEARUSD", "NEARUSDT"),
                ("NEARUSDT", "NEAR", "USDT", 0.001, 0.1, 3, 1, "NEARUSDT", "NEARUSDT"),
                ("SUI-USD", "SUI", "USD", 0.0001, 1.0, 4, 0, "SUIUSD", "SUIUSDT"),
                ("SUIUSDT", "SUI", "USDT", 0.0001, 1.0, 4, 0, "SUIUSDT", "SUIUSDT"),
                ("APT-USD", "APT", "USD", 0.01, 0.1, 2, 1, "APTUSD", "APTUSDT"),
                ("APTUSDT", "APT", "USDT", 0.01, 0.1, 2, 1, "APTUSDT", "APTUSDT"),
                ("ATOM-USD", "ATOM", "USD", 0.001, 0.1, 3, 1, "ATOMUSD", "ATOMUSDT"),
                ("ATOMUSDT", "ATOM", "USDT", 0.001, 0.1, 3, 1, "ATOMUSDT", "ATOMUSDT"),
                ("BCH-USD", "BCH", "USD", 0.01, 0.01, 2, 2, "BCHUSD", "BCHUSDT"),
                ("BCHUSDT", "BCH", "USDT", 0.01, 0.01, 2, 2, "BCHUSDT", "BCHUSDT"),
                ("XLM-USD", "XLM", "USD", 0.00001, 1.0, 5, 0, "XXLMZUSD", "XLMUSDT"),
                ("XLMUSDT", "XLM", "USDT", 0.00001, 1.0, 5, 0, "XLMUSDT", "XLMUSDT"),
                ("ICP-USD", "ICP", "USD", 0.001, 0.1, 3, 1, "ICPUSD", "ICPUSDT"),
                ("ICPUSDT", "ICP", "USDT", 0.001, 0.1, 3, 1, "ICPUSDT", "ICPUSDT"),
                ("SHIB-USD", "SHIB", "USD", 0.00000001, 1000.0, 8, 0, "SHIBUSD", "SHIBUSDT"),
                ("SHIBUSDT", "SHIB", "USDT", 0.00000001, 1000.0, 8, 0, "SHIBUSDT", "SHIBUSDT"),
                ("PEPE-USD", "PEPE", "USD", 0.00000001, 1000.0, 8, 0, "PEPEUSD", "PEPEUSDT"),
                ("PEPEUSDT", "PEPE", "USDT", 0.00000001, 1000.0, 8, 0, "PEPEUSDT", "PEPEUSDT"),
                ("ARB-USD", "ARB", "USD", 0.0001, 1.0, 4, 0, "ARBUSD", "ARBUSDT"),
                ("ARBUSDT", "ARB", "USDT", 0.0001, 1.0, 4, 0, "ARBUSDT", "ARBUSDT"),
                ("OP-USD", "OP", "USD", 0.0001, 1.0, 4, 0, "OPUSD", "OPUSDT"),
                ("OPUSDT", "OP", "USDT", 0.0001, 1.0, 4, 0, "OPUSDT", "OPUSDT"),
                ("AAVE-USD", "AAVE", "USD", 0.01, 0.01, 2, 2, "AAVEUSD", "AAVEUSDT"),
                ("AAVEUSDT", "AAVE", "USDT", 0.01, 0.01, 2, 2, "AAVEUSDT", "AAVEUSDT"),
                ("RENDER-USD", "RENDER", "USD", 0.001, 0.1, 3, 1, "RENDERUSD", "RENDERUSDT"),
                ("RENDERUSDT", "RENDER", "USDT", 0.001, 0.1, 3, 1, "RENDERUSDT", "RENDERUSDT"),
                ("INJ-USD", "INJ", "USD", 0.001, 0.1, 3, 1, "INJUSD", "INJUSDT"),
                ("INJUSDT", "INJ", "USDT", 0.001, 0.1, 3, 1, "INJUSDT", "INJUSDT"),
                ("TIA-USD", "TIA", "USD", 0.001, 0.1, 3, 1, "TIAUSD", "TIAUSDT"),
                ("TIAUSDT", "TIA", "USDT", 0.001, 0.1, 3, 1, "TIAUSDT", "TIAUSDT"),
                ("FET-USD", "FET", "USD", 0.0001, 1.0, 4, 0, "FETUSD", "FETUSDT"),
                ("FETUSDT", "FET", "USDT", 0.0001, 1.0, 4, 0, "FETUSDT", "FETUSDT"),
                ("FIL-USD", "FIL", "USD", 0.001, 0.1, 3, 1, "FILUSD", "FILUSDT"),
                ("FILUSDT", "FIL", "USDT", 0.001, 0.1, 3, 1, "FILUSDT", "FILUSDT"),
            ]
            for sym, base, quote, tick, lot, p_prec, q_prec, kraken_sym, binance_sym in crypto_pairs:
                canon = f"CRYPTO:{sym}"
                inst = Instrument(
                    symbol=sym,
                    canonical_symbol=canon,
                    market=MarketType.CRYPTO,
                    exchange="CRYPTO",
                    asset_class=AssetClass.CRYPTO,
                    base_currency=base,
                    quote_currency=quote,
                    tick_size=tick,
                    lot_size=lot,
                    price_precision=p_prec,
                    quantity_precision=q_prec,
                    contract_multiplier=1.0,
                    settlement_type=SettlementType.INSTANT,
                    maker_fee_pct=0.001,
                    taker_fee_pct=0.002,
                    metadata={
                        "name": f"{base}/{quote} Crypto Spot",
                        "active": True,
                        "trading_status": "ACTIVE",
                        "listing_status": "LISTED",
                        "source": "CRYPTO_EXCHANGE_MASTER",
                        "coinbase_symbol": sym if "-" in sym else f"{base}-{quote}",
                        "kraken_symbol": kraken_sym,
                        "binance_symbol": binance_sym,
                        "quote_currency": quote,
                    },
                )
                aliases = [
                    canon,
                    sym,
                    sym.replace("-", "/"),
                    sym.replace("-", ""),
                    f"COINBASE:{sym}",
                    f"BINANCE:{binance_sym}",
                    f"KRAKEN:{kraken_sym}",
                ]
                cls.register_instrument(inst, aliases=aliases)

            # 3. Restore or synchronize dynamic NSE, BSE, and Quotex universes via UniverseService
            try:
                from core.universe import UniverseService

                UniverseService.populate_resolver_from_cache_or_sync()
            except Exception as exc:
                logger.debug("UniverseService deferred initialization during bootstrap", error=str(exc))

    @classmethod
    def register_instrument(cls, instrument: Instrument, aliases: list[str] | None = None) -> None:
        """Register an instrument and its aliases, preventing conflicting market registrations."""
        with cls._lock:
            if instrument.canonical_symbol in cls._instruments:
                existing = cls._instruments[instrument.canonical_symbol]
                if existing.market != instrument.market:
                    raise DataIntegrityError(
                        f"Conflicting market type for canonical symbol '{instrument.canonical_symbol}': "
                        f"existing market {existing.market.value} vs new {instrument.market.value}",
                        details={"canonical_symbol": instrument.canonical_symbol, "existing": existing.market.value, "new": instrument.market.value},
                    )

            cls._instruments[instrument.canonical_symbol] = instrument
            cls._alias_to_canonical[instrument.canonical_symbol.upper()] = instrument.canonical_symbol

            # Give priority to NSE for unqualified Indian equity symbols
            sym_key = instrument.symbol.upper()
            if sym_key not in cls._alias_to_canonical or instrument.market == MarketType.NSE:
                cls._alias_to_canonical[sym_key] = instrument.canonical_symbol

            if aliases:
                for alias in aliases:
                    if not alias:
                        continue
                    upper_alias = alias.upper()
                    if upper_alias not in cls._alias_to_canonical or instrument.market == MarketType.NSE:
                        cls._alias_to_canonical[upper_alias] = instrument.canonical_symbol
                    norm_key = cls._normalize_key(alias)
                    if norm_key and (norm_key not in cls._alias_to_canonical or instrument.market == MarketType.NSE):
                        cls._alias_to_canonical[norm_key] = instrument.canonical_symbol

    @classmethod
    def _normalize_key(cls, key: str) -> str:
        """Strip delimiters for robust case-insensitive lookup."""
        return re.sub(r"[\s\-_/:]", "", key.upper())

    @classmethod
    def resolve(cls, query: str) -> Instrument | None:
        """Resolve any ticker string, alias, ISIN, BSE scrip code, or historical symbol to a canonical Instrument."""
        if not query:
            return None

        clean_q = query.strip()
        upper_query = clean_q.upper()
        norm_query = cls._normalize_key(clean_q)

        with cls._lock:
            if not cls._instruments:
                cls.initialize_defaults()

            # Direct canonical lookup
            if upper_query in cls._instruments:
                return cls._instruments[upper_query]
            if clean_q in cls._instruments:
                return cls._instruments[clean_q]

            # Exact upper alias lookup
            if upper_query in cls._alias_to_canonical:
                canon = cls._alias_to_canonical[upper_query]
                if canon in cls._instruments:
                    return cls._instruments[canon]

            # Normalized key lookup
            if norm_query in cls._alias_to_canonical:
                canon = cls._alias_to_canonical[norm_query]
                if canon in cls._instruments:
                    return cls._instruments[canon]

            # Check historical corporate symbol changes (e.g. ZOMATO -> ETERNAL, MINDTREE -> LTIM)
            if upper_query in cls._historical_symbol_map:
                mapped = cls._historical_symbol_map[upper_query]
                if mapped in cls._instruments:
                    return cls._instruments[mapped]
                if mapped in cls._alias_to_canonical:
                    return cls._instruments.get(cls._alias_to_canonical[mapped])

            # Fallback scan over atomic snapshot
            for inst in list(cls._instruments.values()):
                if inst.symbol.upper() == upper_query or inst.symbol.replace("-", "").upper() == norm_query:
                    return inst

            return None

    @classmethod
    def get_session(cls, market: MarketType) -> TradingSession | None:
        """Get the trading session definition for a given market."""
        with cls._lock:
            if not cls._sessions:
                cls._init_sessions()
            return cls._sessions.get(market)

    @classmethod
    def get_all_instruments(cls, market: MarketType | None = None) -> list[Instrument]:
        """List all registered instruments, optionally filtered by market segment."""
        with cls._lock:
            if not cls._instruments:
                cls.initialize_defaults()
            snapshot = list(cls._instruments.values())
        if market is None:
            return snapshot
        return [inst for inst in snapshot if inst.market == market]


# Auto-initialize on module load
SymbolResolver.initialize_defaults()
