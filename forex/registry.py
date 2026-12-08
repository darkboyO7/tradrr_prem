"""Forex Currency Pair & Instrument Registry.

Defines:
1. Complete currency pair specifications (Majors, Minors, Crosses, Exotics).
2. Pip sizes, tick sizes, price precisions, and lot sizing metrics.
3. JPY vs Non-JPY pair handling.
4. Global 24/5 trading session schedules and interbank market overlaps.
5. Supported timeframes and data availability rules.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from enum import Enum
from typing import Any
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")


class ForexPairCategory(str, Enum):
    MAJOR = "MAJOR"
    MINOR = "MINOR"
    CROSS = "CROSS"
    EXOTIC = "EXOTIC"


@dataclass(frozen=True)
class ForexSessionWindow:
    """Represents a global Forex trading session window in UTC."""

    name: str
    city: str
    open_hour_utc: int
    open_minute_utc: int
    close_hour_utc: int
    close_minute_utc: int
    is_major_liquidity: bool = True

    def is_active(self, now_utc: datetime | None = None) -> bool:
        t = (now_utc or datetime.now(UTC)).time()
        start = time(self.open_hour_utc, self.open_minute_utc)
        end = time(self.close_hour_utc, self.close_minute_utc)
        if start <= end:
            return start <= t < end
        # Overnight wrap (e.g. Sydney 21:00 to 06:00 UTC)
        return t >= start or t < end


# Global Interbank Centers (UTC hours)
FOREX_SESSIONS: dict[str, ForexSessionWindow] = {
    "SYDNEY": ForexSessionWindow("Sydney", "Sydney", 21, 0, 6, 0, is_major_liquidity=False),
    "TOKYO": ForexSessionWindow("Tokyo", "Tokyo", 0, 0, 9, 0, is_major_liquidity=True),
    "LONDON": ForexSessionWindow("London", "London", 7, 0, 16, 0, is_major_liquidity=True),
    "NEW_YORK": ForexSessionWindow("New York", "New York", 12, 0, 21, 0, is_major_liquidity=True),
}


@dataclass(frozen=True)
class ForexPairSpecification:
    """Immutable specification for a traded Forex currency pair."""

    symbol: str                     # Clean pair without separators: e.g. "EURUSD"
    canonical_symbol: str           # Standard Tradrr canonical symbol: e.g. "FX:EURUSD"
    display_name: str               # "EUR/USD"
    base_currency: str              # "EUR"
    quote_currency: str             # "USD"
    category: ForexPairCategory     # MAJOR, MINOR, CROSS, EXOTIC
    pip_size: float                 # 0.0001 (non-JPY) or 0.01 (JPY)
    tick_size: float                # 0.00001 (non-JPY fractional pip) or 0.001 (JPY)
    price_precision: int            # 5 (non-JPY) or 3 (JPY)
    pip_precision: int              # 4 (non-JPY) or 2 (JPY)
    contract_size: float = 100000.0 # Standard lot units (100,000 of base currency)
    min_trade_size: float = 0.01    # Micro-lot (0.01 lot = 1,000 units)
    max_trade_size: float = 100.0   # 100.0 standard lots
    lot_increment: float = 0.01     # 0.01 lot step
    typical_spread_pips: float = 1.2
    max_leverage: int = 30          # Retail ESMA/FCA guideline: 30:1 for majors, 20:1 for minors
    supported_timeframes: tuple[str, ...] = (
        "1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"
    )
    is_active: bool = True
    provider_symbols: dict[str, str] = field(default_factory=dict)

    @property
    def base(self) -> str:
        return self.base_currency

    @property
    def quote(self) -> str:
        return self.quote_currency

    @property
    def is_jpy_pair(self) -> bool:
        return self.quote_currency == "JPY"

    @property
    def is_major(self) -> bool:
        return self.category == ForexPairCategory.MAJOR

    def calculate_pips(self, price_change: float) -> float:
        """Converts raw price change into pips."""
        if self.pip_size <= 0:
            return 0.0
        return round(price_change / self.pip_size, 2)

    def calculate_price_from_pips(self, pips: float) -> float:
        """Converts pips into raw price delta."""
        return round(pips * self.pip_size, self.price_precision)

    def round_price(self, price: float) -> float:
        """Rounds price to correct pair precision."""
        return round(price, self.price_precision)

    CANONICAL_QUANTITY_UNIT = "BASE_CURRENCY_UNITS"

    def round_lots(self, lots: float) -> float:
        """Quantizes lots to valid step and limits."""
        if lots < self.min_trade_size:
            return 0.0
        clamped = min(self.max_trade_size, lots)
        steps = math.floor(clamped / self.lot_increment)
        return round(steps * self.lot_increment, 2)

    def lots_to_units(self, lots: float) -> float:
        """Convert standardized lots to canonical base currency units."""
        return round(float(lots) * float(self.contract_size), 6)

    def units_to_lots(self, units: float) -> float:
        """Convert canonical base currency units into rounded trade lots."""
        if float(self.contract_size) <= 0:
            return 0.0
        return self.round_lots(float(units) / float(self.contract_size))


# Authoritative Specifications for 30 Major, Minor, Cross and Exotic Currency Pairs
_SPEC_DEFINITIONS: list[dict[str, Any]] = [
    # Majors (7 core USD pairs)
    {"symbol": "EURUSD", "base": "EUR", "quote": "USD", "category": ForexPairCategory.MAJOR, "spread": 1.0, "lev": 30},
    {"symbol": "GBPUSD", "base": "GBP", "quote": "USD", "category": ForexPairCategory.MAJOR, "spread": 1.4, "lev": 30},
    {"symbol": "USDJPY", "base": "USD", "quote": "JPY", "category": ForexPairCategory.MAJOR, "spread": 1.2, "lev": 30},
    {"symbol": "USDCHF", "base": "USD", "quote": "CHF", "category": ForexPairCategory.MAJOR, "spread": 1.5, "lev": 30},
    {"symbol": "AUDUSD", "base": "AUD", "quote": "USD", "category": ForexPairCategory.MAJOR, "spread": 1.3, "lev": 30},
    {"symbol": "USDCAD", "base": "USD", "quote": "CAD", "category": ForexPairCategory.MAJOR, "spread": 1.4, "lev": 30},
    {"symbol": "NZDUSD", "base": "NZD", "quote": "USD", "category": ForexPairCategory.MAJOR, "spread": 1.8, "lev": 30},

    # Major Crosses & Minors (EUR, GBP, JPY, AUD)
    {"symbol": "EURGBP", "base": "EUR", "quote": "GBP", "category": ForexPairCategory.MINOR, "spread": 1.5, "lev": 20},
    {"symbol": "EURJPY", "base": "EUR", "quote": "JPY", "category": ForexPairCategory.MINOR, "spread": 1.6, "lev": 20},
    {"symbol": "EURCHF", "base": "EUR", "quote": "CHF", "category": ForexPairCategory.MINOR, "spread": 1.8, "lev": 20},
    {"symbol": "GBPJPY", "base": "GBP", "quote": "JPY", "category": ForexPairCategory.MINOR, "spread": 2.0, "lev": 20},
    {"symbol": "GBPCHF", "base": "GBP", "quote": "CHF", "category": ForexPairCategory.MINOR, "spread": 2.2, "lev": 20},
    {"symbol": "EURAUD", "base": "EUR", "quote": "AUD", "category": ForexPairCategory.CROSS, "spread": 2.0, "lev": 20},
    {"symbol": "EURCAD", "base": "EUR", "quote": "CAD", "category": ForexPairCategory.CROSS, "spread": 2.0, "lev": 20},
    {"symbol": "EURNZD", "base": "EUR", "quote": "NZD", "category": ForexPairCategory.CROSS, "spread": 2.5, "lev": 20},
    {"symbol": "GBPAUD", "base": "GBP", "quote": "AUD", "category": ForexPairCategory.CROSS, "spread": 2.4, "lev": 20},
    {"symbol": "GBPCAD", "base": "GBP", "quote": "CAD", "category": ForexPairCategory.CROSS, "spread": 2.4, "lev": 20},
    {"symbol": "GBPNZD", "base": "GBP", "quote": "NZD", "category": ForexPairCategory.CROSS, "spread": 2.8, "lev": 20},
    {"symbol": "AUDJPY", "base": "AUD", "quote": "JPY", "category": ForexPairCategory.CROSS, "spread": 1.8, "lev": 20},
    {"symbol": "CHFJPY", "base": "CHF", "quote": "JPY", "category": ForexPairCategory.CROSS, "spread": 2.0, "lev": 20},
    {"symbol": "CADJPY", "base": "CAD", "quote": "JPY", "category": ForexPairCategory.CROSS, "spread": 2.0, "lev": 20},
    {"symbol": "NZDJPY", "base": "NZD", "quote": "JPY", "category": ForexPairCategory.CROSS, "spread": 2.2, "lev": 20},
    {"symbol": "AUDCAD", "base": "AUD", "quote": "CAD", "category": ForexPairCategory.CROSS, "spread": 2.0, "lev": 20},
    {"symbol": "AUDCHF", "base": "AUD", "quote": "CHF", "category": ForexPairCategory.CROSS, "spread": 2.0, "lev": 20},
    {"symbol": "AUDNZD", "base": "AUD", "quote": "NZD", "category": ForexPairCategory.CROSS, "spread": 2.2, "lev": 20},
    {"symbol": "CADCHF", "base": "CAD", "quote": "CHF", "category": ForexPairCategory.CROSS, "spread": 2.2, "lev": 20},

    # Emerging & Exotics
    {"symbol": "USDINR", "base": "USD", "quote": "INR", "category": ForexPairCategory.EXOTIC, "spread": 3.5, "lev": 10},
    {"symbol": "EURINR", "base": "EUR", "quote": "INR", "category": ForexPairCategory.EXOTIC, "spread": 4.0, "lev": 10},
    {"symbol": "USDSGD", "base": "USD", "quote": "SGD", "category": ForexPairCategory.EXOTIC, "spread": 2.5, "lev": 20},
    {"symbol": "USDZAR", "base": "USD", "quote": "ZAR", "category": ForexPairCategory.EXOTIC, "spread": 15.0, "lev": 10},
]

# Additional High-Liquidity Crosses, Exotics and Indian Rupee Pairs
_EXPANDED_SPEC_DEFINITIONS: list[dict[str, Any]] = [
    {"symbol": "GBPINR", "base": "GBP", "quote": "INR", "category": ForexPairCategory.EXOTIC, "spread": 4.5, "lev": 10},
    {"symbol": "JPYINR", "base": "JPY", "quote": "INR", "category": ForexPairCategory.EXOTIC, "spread": 5.0, "lev": 10},
    {"symbol": "EURTRY", "base": "EUR", "quote": "TRY", "category": ForexPairCategory.EXOTIC, "spread": 12.0, "lev": 10},
    {"symbol": "USDTRY", "base": "USD", "quote": "TRY", "category": ForexPairCategory.EXOTIC, "spread": 10.0, "lev": 10},
    {"symbol": "USDMXN", "base": "USD", "quote": "MXN", "category": ForexPairCategory.EXOTIC, "spread": 6.0, "lev": 10},
    {"symbol": "EURMXN", "base": "EUR", "quote": "MXN", "category": ForexPairCategory.EXOTIC, "spread": 8.0, "lev": 10},
    {"symbol": "USDHKD", "base": "USD", "quote": "HKD", "category": ForexPairCategory.EXOTIC, "spread": 2.0, "lev": 20},
    {"symbol": "USDSEK", "base": "USD", "quote": "SEK", "category": ForexPairCategory.EXOTIC, "spread": 4.0, "lev": 15},
    {"symbol": "EURSEK", "base": "EUR", "quote": "SEK", "category": ForexPairCategory.EXOTIC, "spread": 4.5, "lev": 15},
    {"symbol": "USDNOK", "base": "USD", "quote": "NOK", "category": ForexPairCategory.EXOTIC, "spread": 4.0, "lev": 15},
    {"symbol": "EURNOK", "base": "EUR", "quote": "NOK", "category": ForexPairCategory.EXOTIC, "spread": 4.5, "lev": 15},
    {"symbol": "NZDCAD", "base": "NZD", "quote": "CAD", "category": ForexPairCategory.CROSS, "spread": 2.5, "lev": 20},
    {"symbol": "NZDCHF", "base": "NZD", "quote": "CHF", "category": ForexPairCategory.CROSS, "spread": 2.5, "lev": 20},
    {"symbol": "SGDJPY", "base": "SGD", "quote": "JPY", "category": ForexPairCategory.CROSS, "spread": 2.8, "lev": 20},
    {"symbol": "USDCNH", "base": "USD", "quote": "CNH", "category": ForexPairCategory.EXOTIC, "spread": 3.0, "lev": 15},
    {"symbol": "EURPLN", "base": "EUR", "quote": "PLN", "category": ForexPairCategory.EXOTIC, "spread": 5.0, "lev": 15},
    {"symbol": "USDHUF", "base": "USD", "quote": "HUF", "category": ForexPairCategory.EXOTIC, "spread": 8.0, "lev": 10},
    {"symbol": "USDCZK", "base": "USD", "quote": "CZK", "category": ForexPairCategory.EXOTIC, "spread": 6.0, "lev": 15},
    {"symbol": "USDILS", "base": "USD", "quote": "ILS", "category": ForexPairCategory.EXOTIC, "spread": 5.0, "lev": 15},
    {"symbol": "USDKRW", "base": "USD", "quote": "KRW", "category": ForexPairCategory.EXOTIC, "spread": 10.0, "lev": 10},
]


class ForexRegistry:
    """Authoritative singleton registry for Forex instruments and market specs."""

    _instances: dict[str, ForexPairSpecification] = {}
    _aliases: dict[str, str] = {}
    _core_symbols: list[str] = []
    _initialized: bool = False

    @classmethod
    def _initialize(cls) -> None:
        if cls._initialized:
            return
        cls._instances.clear()
        cls._aliases.clear()
        cls._core_symbols.clear()

        all_definitions = [(_SPEC_DEFINITIONS, True), (_EXPANDED_SPEC_DEFINITIONS, False)]

        for def_list, is_core in all_definitions:
            for d in def_list:
                sym = d["symbol"]
                base = d["base"]
                quote = d["quote"]
                cat = d["category"]
                spread = float(d.get("spread", 1.5))
                lev = int(d.get("lev", 20))

                if is_core and sym not in cls._core_symbols:
                    cls._core_symbols.append(sym)

                is_jpy = (quote == "JPY")
                is_inr = (quote == "INR")
                is_huf_krw = quote in ("HUF", "KRW")

                if is_jpy:
                    pip = 0.01
                    tick = 0.001
                    prec = 3
                    pip_prec = 2
                elif is_inr:
                    pip = 0.01
                    tick = 0.0025
                    prec = 4
                    pip_prec = 2
                elif is_huf_krw:
                    pip = 0.01
                    tick = 0.01
                    prec = 2
                    pip_prec = 2
                else:
                    pip = 0.0001
                    tick = 0.00001
                    prec = 5
                    pip_prec = 4

                prov_symbols = {
                    "KRAKEN": f"{base}{quote}",
                    "ECB": f"{base}/{quote}",
                    "OANDA": f"{base}_{quote}",
                    "TRADINGVIEW": f"FX:{base}{quote}",
                    "ALPHAVANTAGE": f"{base}/{quote}",
                }

                spec = ForexPairSpecification(
                    symbol=sym,
                    canonical_symbol=f"FX:{sym}",
                    display_name=f"{base}/{quote}",
                    base_currency=base,
                    quote_currency=quote,
                    category=cat,
                    pip_size=pip,
                    tick_size=tick,
                    price_precision=prec,
                    pip_precision=pip_prec,
                    typical_spread_pips=spread,
                    max_leverage=lev,
                    provider_symbols=prov_symbols,
                )
                cls._instances[sym] = spec

                # Register standard aliases
                canon = f"FX:{sym}"
                aliases = [
                    sym,
                    canon,
                    f"{base}/{quote}",
                    f"{base}-{quote}",
                    f"{base}_{quote}",
                    f"FX_{sym}",
                    f"OANDA:{sym}",
                    f"KRAKEN:{sym}",
                ]
                for al in aliases:
                    cls._aliases[al.upper()] = sym

        cls._initialized = True

    @classmethod
    def get(cls, symbol_or_alias: str) -> ForexPairSpecification | None:
        """Resolve any Forex symbol or alias to its authoritative specification."""
        cls._initialize()
        if not symbol_or_alias:
            return None
        cleaned = symbol_or_alias.strip().upper()
        norm_sym = cls._aliases.get(cleaned) or cls._aliases.get(cleaned.replace("FOREX:", "").replace("FX:", "").replace("/", "").replace("-", ""))
        if norm_sym and norm_sym in cls._instances:
            return cls._instances[norm_sym]
        return None

    @classmethod
    def get_all(cls, include_expanded: bool = False) -> list[ForexPairSpecification]:
        """Returns Forex specifications (core 30 by default, or all including expanded pairs)."""
        cls._initialize()
        if include_expanded:
            return list(cls._instances.values())
        return [cls._instances[s] for s in cls._core_symbols if s in cls._instances]

    @classmethod
    def get_all_pairs(cls, include_expanded: bool = False) -> list[ForexPairSpecification]:
        """Alias for get_all(include_expanded=...)."""
        return cls.get_all(include_expanded=include_expanded)

    @classmethod
    def get_all_expanded(cls) -> list[ForexPairSpecification]:
        """Returns all configured Forex specifications including liquid crosses and exotics."""
        return cls.get_all(include_expanded=True)

    @classmethod
    def get_core_pairs(cls) -> list[ForexPairSpecification]:
        """Returns the core 30 authoritative currency pairs."""
        return cls.get_all(include_expanded=False)

    @classmethod
    def get_pair(cls, symbol_or_alias: str) -> ForexPairSpecification | None:
        """Alias for get()."""
        return cls.get(symbol_or_alias)

    @classmethod
    def get_by_category(cls, category: ForexPairCategory | str) -> list[ForexPairSpecification]:
        """Filter pairs by category (MAJOR, MINOR, CROSS, EXOTIC)."""
        cls._initialize()
        cat_str = category.value if hasattr(category, "value") else str(category).upper()
        return [s for s in cls._instances.values() if s.category.value == cat_str]

    # Centralized Explicit Whitelist for Phase 14.1 Autonomous Forex Paper Trading
    AUTONOMOUS_FOREX_WHITELIST: frozenset[str] = frozenset({
        "EURUSD",
        "GBPUSD",
        "USDCHF",
        "AUDUSD",
        "USDCAD",
        "EURGBP",
        "EURCHF",
    })

    @classmethod
    def is_autonomous_trading_eligible(cls, symbol_or_alias: str) -> bool:
        """Determines whether a Forex pair is authorized for autonomous paper trading entry.

        Strictly enforces the Phase 14.1 7-pair liquidity whitelist.
        All other pairs are rejected for autonomous entry while preserving analytical visibility.
        """
        spec = cls.get(symbol_or_alias)
        if not spec:
            return False
        return spec.symbol in cls.AUTONOMOUS_FOREX_WHITELIST

    @classmethod
    def get_autonomous_eligible_pairs(cls) -> list[ForexPairSpecification]:
        """Returns the specifications for the 7 whitelisted autonomous trading pairs."""
        cls._initialize()
        return [cls._instances[s] for s in cls.AUTONOMOUS_FOREX_WHITELIST if s in cls._instances]

    @classmethod
    def is_supported(cls, symbol_or_alias: str) -> bool:
        """Check if an instrument is supported."""
        return cls.get(symbol_or_alias) is not None

    @classmethod
    def get_active_sessions(cls, now_utc: datetime | None = None) -> list[str]:
        """Returns names of global Forex trading sessions currently active in UTC."""
        now = now_utc or datetime.now(UTC)
        return [name for name, sess in FOREX_SESSIONS.items() if sess.is_active(now)]

    @classmethod
    def is_market_open(cls, now_utc: datetime | None = None) -> bool:
        """Determines if the global 24/5 Forex market is currently open.

        Opens Sunday 17:00 NY time, closes Friday 17:00 NY time.
        """
        now = now_utc or datetime.now(UTC)
        ny_dt = now.astimezone(NY_TZ)
        wd = ny_dt.weekday()  # 0=Monday, 4=Friday, 5=Saturday, 6=Sunday
        t = ny_dt.time()
        close_time = time(17, 0)

        if wd == 5:  # Saturday -> Always closed
            return False
        if wd == 6:  # Sunday -> Opens at 17:00 NY
            return t >= close_time
        if wd == 4:  # Friday -> Closes at 17:00 NY
            return t < close_time
        # Mon, Tue, Wed, Thu -> Open 24h
        return True

    @classmethod
    def get_session_status_summary(cls, now_utc: datetime | None = None) -> dict[str, Any]:
        """Returns a comprehensive status summary of market hours, active sessions and liquidity."""
        now = now_utc or datetime.now(UTC)
        is_open = cls.is_market_open(now)
        active = cls.get_active_sessions(now)
        is_overlap = ("LONDON" in active and "NEW_YORK" in active)
        liquidity = "PEAK (London/NY Overlap)" if is_overlap else ("HIGH" if ("LONDON" in active or "NEW_YORK" in active) else ("MODERATE" if "TOKYO" in active else "LOW"))

        return {
            "is_market_open": is_open,
            "status_badge": "OPEN" if is_open else "CLOSED",
            "active_sessions": active,
            "liquidity_regime": liquidity if is_open else "MARKET_CLOSED",
            "timestamp_utc": now.isoformat(),
        }


# Module-level exports for convenient access
AUTONOMOUS_FOREX_WHITELIST = ForexRegistry.AUTONOMOUS_FOREX_WHITELIST
is_autonomous_trading_eligible = ForexRegistry.is_autonomous_trading_eligible
get_autonomous_eligible_pairs = ForexRegistry.get_autonomous_eligible_pairs
ForexInstrumentRegistry = ForexRegistry  # Alias for compatibility

