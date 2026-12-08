"""Trading Intelligence Platform - Multi-Currency Exchange Rate and Risk Resolver.

Provides explicit, timestamped currency conversion, staleness detection, and
multi-currency risk segregation. Strictly prohibits ungrounded raw addition across currencies.
"""

from __future__ import annotations

from datetime import UTC, datetime
import math
from typing import Any
import logging
from pydantic import BaseModel, Field

logger = logging.getLogger("paper_trading.currency")


class MissingExchangeRateError(ValueError):
    """Raised when an exchange rate conversion is requested but no rate exists."""
    pass


class UnsupportedCurrencyError(MissingExchangeRateError):
    """Raised when a currency pair is not supported or recognized."""
    pass


class StaleExchangeRateError(ValueError):
    """Raised when an exchange rate exceeds the maximum permitted staleness window."""
    pass


class ExchangeRate(BaseModel):
    """Explicit, timestamped exchange rate quote."""

    base_currency: str  # e.g. "USD"
    quote_currency: str  # e.g. "INR"
    rate: float
    timestamp: datetime
    source: str = "REFERENCE"
    max_age_seconds: float = 86400.0  # 24 hours standard reference window

    @property
    def age_seconds(self) -> float:
        now = datetime.now(UTC)
        ts = self.timestamp if self.timestamp.tzinfo else self.timestamp.replace(tzinfo=UTC)
        return max(0.0, (now - ts).total_seconds())

    @property
    def is_stale(self) -> bool:
        return self.age_seconds > self.max_age_seconds

    def convert(self, amount: float, allow_stale: bool = False) -> float:
        """Convert amount from base_currency to quote_currency."""
        if self.is_stale and not allow_stale:
            raise StaleExchangeRateError(
                f"Exchange rate {self.base_currency}/{self.quote_currency} is stale "
                f"(age: {self.age_seconds:.1f}s > {self.max_age_seconds:.1f}s)."
            )
        return round(amount * self.rate, 4)


class ExchangeRateService:
    """Manages authoritative exchange rates for portfolio risk consolidation."""

    _instance: ExchangeRateService | None = None

    def __init__(self, ref_time: datetime | None = None) -> None:
        # Standard institutional reference rates with explicit dynamic or provided timestamps
        ts = ref_time or datetime.now(UTC)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        self._rates: dict[tuple[str, str], ExchangeRate] = {
            ("USD", "INR"): ExchangeRate(
                base_currency="USD",
                quote_currency="INR",
                rate=84.50,
                timestamp=ts,
                source="AUTHORITATIVE_REFERENCE_RBI",
                max_age_seconds=86400.0 * 30,  # 30-day baseline reference window
            ),
            ("EUR", "INR"): ExchangeRate(
                base_currency="EUR",
                quote_currency="INR",
                rate=92.10,
                timestamp=ts,
                source="AUTHORITATIVE_REFERENCE_RBI",
                max_age_seconds=86400.0 * 30,
            ),
            ("EUR", "USD"): ExchangeRate(
                base_currency="EUR",
                quote_currency="USD",
                rate=1.09,
                timestamp=ts,
                source="AUTHORITATIVE_REFERENCE_ECB",
                max_age_seconds=86400.0 * 30,
            ),
        }

    @classmethod
    def get_instance(cls) -> ExchangeRateService:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def register_rate(
        self,
        base_currency: str,
        quote_currency: str,
        rate: float,
        timestamp: datetime | None = None,
        source: str = "MANUAL",
        max_age_seconds: float = 86400.0,
    ) -> ExchangeRate:
        """Register or update an explicit exchange rate with strict numeric and provenance validation."""
        if not base_currency or not quote_currency or not str(base_currency).strip() or not str(quote_currency).strip():
            raise UnsupportedCurrencyError("Base and quote currencies must be non-empty strings.")

        base_clean = str(base_currency).upper().strip()
        quote_clean = str(quote_currency).upper().strip()

        if rate is None or not math.isfinite(rate) or rate <= 0.0:
            raise ValueError(f"Invalid exchange rate ({rate}): must be a positive finite number.")

        if max_age_seconds is None or not math.isfinite(max_age_seconds) or max_age_seconds <= 0.0:
            raise ValueError(f"Invalid max_age_seconds ({max_age_seconds}): must be a positive finite number.")

        ts = timestamp or datetime.now(UTC)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)

        er = ExchangeRate(
            base_currency=base_clean,
            quote_currency=quote_clean,
            rate=float(rate),
            timestamp=ts,
            source=source,
            max_age_seconds=float(max_age_seconds),
        )
        self._rates[(er.base_currency, er.quote_currency)] = er
        return er

    def get_rate(
        self,
        base_currency: str,
        quote_currency: str,
        allow_stale: bool = False,
    ) -> ExchangeRate:
        """Retrieve exchange rate with automatic inverse calculation and live market check."""
        base = base_currency.upper().strip()
        quote = quote_currency.upper().strip()

        if base == quote:
            return ExchangeRate(
                base_currency=base,
                quote_currency=quote,
                rate=1.0,
                timestamp=datetime.now(UTC),
                source="IDENTITY",
                max_age_seconds=float("inf"),
            )

        # 1. Check live market state if available and verified
        try:
            from data.market_state import DataSourceState, MarketStateService
            state_svc = MarketStateService.get_instance()
            sym_pair = f"{base}{quote}"
            st = state_svc.ensure_instrument_state(sym_pair, "5m")
            if (
                st
                and st.last_price > 0
                and not st.is_stale
                and getattr(st, "source_state", "") != DataSourceState.UNAVAILABLE.value
                and len(getattr(st, "rolling_candles_5m", [])) > 0
            ):
                return ExchangeRate(
                    base_currency=base,
                    quote_currency=quote,
                    rate=float(st.last_price),
                    timestamp=st.last_tick_time if st.last_tick_time.tzinfo else st.last_tick_time.replace(tzinfo=UTC),
                    source=f"MARKET_STATE_{st.provider}",
                    max_age_seconds=3600.0,
                )
        except Exception:
            pass

        # 2. Check registered rates
        if (base, quote) in self._rates:
            er = self._rates[(base, quote)]
            if er.is_stale and not allow_stale:
                raise StaleExchangeRateError(
                    f"Exchange rate {base}/{quote} is stale (age: {er.age_seconds:.1f}s > {er.max_age_seconds:.1f}s)."
                )
            return er

        # 3. Check inverse rate
        if (quote, base) in self._rates:
            inv = self._rates[(quote, base)]
            if inv.is_stale and not allow_stale:
                raise StaleExchangeRateError(
                    f"Inverse exchange rate {quote}/{base} is stale (age: {inv.age_seconds:.1f}s > {inv.max_age_seconds:.1f}s)."
                )
            inv_rate = round(1.0 / inv.rate, 6) if inv.rate > 0 else 0.0
            return ExchangeRate(
                base_currency=base,
                quote_currency=quote,
                rate=inv_rate,
                timestamp=inv.timestamp,
                source=f"INVERSE_{inv.source}",
                max_age_seconds=inv.max_age_seconds,
            )

        raise UnsupportedCurrencyError(f"No exchange rate available for conversion from {base} to {quote}.")


def resolve_instrument_currency(symbol: str, exchange: str = "") -> str:
    """Authoritatively determine the operational pricing currency of an instrument.
    
    Rules:
    - NSE or BSE instruments: 'INR'
    - Crypto symbols (-USD, -USDT, or exchange in ('COINBASE', 'BINANCE')): 'USD'
    - Forex currency pairs: determined by quote currency
    """
    sym = (symbol or "").upper().strip()
    exch = (exchange or "").upper().strip()

    # 1. Resolve via canonical UniverseService if possible
    try:
        from core.universe import UniverseService
        inst = UniverseService.resolve_arbitrary_stock(sym)
        if inst and inst.quote_currency:
            return inst.quote_currency.upper()
    except Exception:
        pass

    # 2. Exchange-based fallback
    if exch in ("NSE", "BSE") or sym.startswith("NSE:") or sym.startswith("BSE:"):
        return "INR"
    if exch in ("COINBASE", "BINANCE", "CRYPTO") or sym.startswith("CRYPTO:"):
        return "USD"

    # 3. Symbol pattern fallback
    if sym.endswith("-USD") or sym.endswith("-USDT") or sym.endswith("USD"):
        return "USD"
    if sym.endswith("INR"):
        return "INR"

    return "INR"
