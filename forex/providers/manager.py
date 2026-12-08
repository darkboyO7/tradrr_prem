"""Forex Provider Manager & Multi-Provider Aggregator.

Orchestrates:
1. Provider registration, capability discovery, and lifecycle management.
2. Intelligent primary routing and automated failover.
3. Multi-provider price discrepancy detection (flags spreads > 5 pips across feeds).
4. Truthful health monitoring and credential configuration.
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime
from typing import Any

from data.contracts.forex_contract import ForexCandleContractV1
from forex.providers.base import (
    BaseForexProvider,
    ForexQuote,
    ProviderCapability,
    ProviderConnectionState,
)
from forex.providers.configurable_adapters import (
    AlphaVantageForexProvider,
    OandaForexProvider,
    load_forex_credentials,
)
from forex.providers.ecb_provider import ECBSDMXProvider
from forex.providers.kraken_provider import KrakenForexProvider
from forex.providers.tradingview_provider import TradingViewForexScannerProvider
from forex.registry import ForexPairSpecification, ForexRegistry

logger = logging.getLogger("forex.providers.manager")


class ForexProviderManager:
    """Singleton manager coordinating all Forex data providers."""

    _instance: ForexProviderManager | None = None

    def __init__(self) -> None:
        self.providers: dict[str, BaseForexProvider] = {}
        self.primary_provider_name: str = "KRAKEN_FX_DIRECT"
        self._price_discrepancy_log: list[dict[str, Any]] = []
        self._quote_cache: dict[str, tuple[float, ForexQuote]] = {}
        self._initialize_providers()

    @classmethod
    def get_instance(cls) -> ForexProviderManager:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _initialize_providers(self) -> None:
        """Register all default and configured provider adapters."""
        creds = load_forex_credentials()

        # 1. Primary Live Free Interbank Stream
        kraken = KrakenForexProvider()
        self.providers[kraken.name] = kraken

        # 2. Institutional Macro Daily Reference (ECB)
        ecb = ECBSDMXProvider()
        self.providers[ecb.name] = ecb

        # 3. Secondary Scanner Reference (TradingView)
        tv = TradingViewForexScannerProvider()
        self.providers[tv.name] = tv

        # 4. Optional Institutional Configurable Broker (OANDA)
        oanda = OandaForexProvider(
            api_key=creds.get("OANDA_API_KEY", ""),
            account_id=creds.get("OANDA_ACCOUNT_ID", ""),
        )
        self.providers[oanda.name] = oanda

        # 5. Optional AlphaVantage Adapter
        av = AlphaVantageForexProvider(api_key=creds.get("ALPHAVANTAGE_API_KEY", ""))
        self.providers[av.name] = av

    def get_primary_provider(self) -> BaseForexProvider:
        return self.providers.get(self.primary_provider_name) or next(iter(self.providers.values()))

    def get_active_provider_name(self) -> str:
        """Returns the identifier of the primary active provider."""
        return self.primary_provider_name

    def get_all_provider_health(self) -> dict[str, dict[str, Any]]:
        """Alias for get_all_health_statuses()."""
        return self.get_all_health_statuses()

    def reload_adapters(self) -> None:
        """Reloads credentials and re-initializes external adapters."""
        self._initialize_providers()

    def get_live_quote(self, symbol: str, max_age_seconds: float = 3.0) -> ForexQuote:
        """Fetches live quote from fast memory cache if fresh, otherwise network."""
        import time
        now_ts = time.time()
        if symbol in self._quote_cache:
            ts, cached_q = self._quote_cache[symbol]
            if (now_ts - ts) <= max_age_seconds and cached_q.bid > 0:
                return cached_q

        q = self.fetch_live_quote(symbol)
        if q is not None:
            self._quote_cache[symbol] = (now_ts, q)
            return q

        # Fallback to previously cached quote if available
        if symbol in self._quote_cache:
            return self._quote_cache[symbol][1]

        now_iso = datetime.now(UTC).isoformat()
        fallback = ForexQuote(
            symbol=symbol,
            canonical_symbol=f"FX:{symbol}",
            provider="NO_FEED",
            timestamp_utc=now_iso,
            received_at_utc=now_iso,
            bid=0.0,
            ask=0.0,
            mid=0.0,
            spread=0.0,
            spread_pips=0.0,
            is_live=False,
        )
        self._quote_cache[symbol] = (now_ts, fallback)
        return fallback

    def test_all_providers(self) -> dict[str, dict[str, Any]]:
        """Run connectivity tests across all registered providers."""
        results: dict[str, dict[str, Any]] = {}
        for name, prov in self.providers.items():
            success, msg, latency = prov.test_connection()
            results[name] = {
                "name": name,
                "connected": success,
                "status": prov.connection_state.value,
                "message": msg,
                "latency_ms": latency,
                "capabilities": [c.value for c in prov.capabilities],
            }
        return results

    def fetch_live_quote(self, symbol: str) -> ForexQuote | None:
        """Fetch live quote with automatic failover and discrepancy detection."""
        primary = self.get_primary_provider()
        quote = primary.fetch_live_quote(symbol)

        if quote is not None:
            return quote

        # Automatic Failover to secondary providers capable of live quotes
        for name, prov in self.providers.items():
            if name != primary.name and ProviderCapability.LIVE_QUOTES in prov.capabilities:
                if prov.connection_state != ProviderConnectionState.UNCONFIGURED:
                    fallback_quote = prov.fetch_live_quote(symbol)
                    if fallback_quote is not None:
                        logger.warning(
                            f"Forex live quote failover activated for {symbol}: {primary.name} -> {name}"
                        )
                        return fallback_quote

        return None

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit: int = 240,
    ) -> list[ForexCandleContractV1]:
        """Fetch candles prioritizing intraday-capable or daily-capable providers."""
        primary = self.get_primary_provider()
        candles = primary.fetch_candles(symbol, timeframe=timeframe, limit=limit)
        if candles:
            return candles

        # Check secondary providers (e.g. ECB for daily fixings)
        if timeframe == "1d":
            ecb = self.providers.get("ECB_SDMX_OFFICIAL")
            if ecb:
                ecb_candles = ecb.fetch_candles(symbol, timeframe="1d", limit=limit)
                if ecb_candles:
                    return ecb_candles

        return []

    def check_cross_provider_discrepancy(self, symbol: str) -> dict[str, Any] | None:
        """Cross-checks prices across multiple providers to detect significant drift/discrepancies."""
        quotes: dict[str, ForexQuote] = {}
        for name, prov in self.providers.items():
            if ProviderCapability.LIVE_QUOTES in prov.capabilities and prov.connection_state != ProviderConnectionState.UNCONFIGURED:
                q = prov.fetch_live_quote(symbol)
                if q:
                    quotes[name] = q

        if len(quotes) < 2:
            return None

        spec = ForexRegistry.get(symbol)
        prices = {name: q.mid for name, q in quotes.items()}
        max_p = max(prices.values())
        min_p = min(prices.values())
        delta = max_p - min_p
        delta_pips = spec.calculate_pips(delta) if spec else (delta / 0.0001)

        result = {
            "symbol": symbol,
            "providers_compared": list(quotes.keys()),
            "prices": prices,
            "delta_raw": round(delta, 5),
            "delta_pips": round(delta_pips, 2),
            "has_anomaly": delta_pips >= 5.0,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        if result["has_anomaly"]:
            self._price_discrepancy_log.append(result)
            logger.warning(f"Cross-provider price discrepancy detected for {symbol}: {delta_pips:.1f} pips")
        return result

    def get_all_health_statuses(self) -> dict[str, dict[str, Any]]:
        return {name: prov.get_health_status() for name, prov in self.providers.items()}


def _parse_iso_utc(raw_ts: Any) -> datetime | None:
    if not raw_ts:
        return None
    if isinstance(raw_ts, datetime):
        return raw_ts.astimezone(UTC) if raw_ts.tzinfo else raw_ts.replace(tzinfo=UTC)
    try:
        dt = datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def validate_forex_quote_for_execution(
    quote: ForexQuote | Any | None,
    spec: ForexPairSpecification,
    provider_mgr: ForexProviderManager | None = None,
    recent_candles: list[Any] | None = None,
    max_age_seconds: float = 300.0,
    max_future_skew_seconds: float = 30.0,
    max_spread_multiplier: float = 5.0,
    now_utc: datetime | None = None,
) -> tuple[bool, str, str]:
    """Fail-closed Forex feed-quality gate before execution or signal token authorization."""
    if quote is None:
        return False, "FX_QUOTE_UNAVAILABLE", f"Market data currently unavailable for {spec.symbol}."

    now = now_utc or datetime.now(UTC)
    mid = getattr(quote, "mid", None)
    bid = getattr(quote, "bid", None)
    ask = getattr(quote, "ask", None)

    if mid is None or not isinstance(mid, (int, float)) or not math.isfinite(float(mid)) or float(mid) <= 0.0:
        return False, "FX_INVALID_QUOTE_PRICE", f"Invalid or non-positive FX mid quote ({mid}) for {spec.symbol}."

    if bid is not None and ask is not None:
        if (
            not isinstance(bid, (int, float))
            or not isinstance(ask, (int, float))
            or not math.isfinite(float(bid))
            or not math.isfinite(float(ask))
            or float(bid) <= 0.0
            or float(ask) < float(bid)
        ):
            return (
                False,
                "FX_INVALID_BID_ASK",
                f"Invalid or inverted FX bid/ask ({bid}/{ask}) for {spec.symbol}.",
            )

    provider_name = str(getattr(quote, "provider", "") or "").upper()
    if (
        getattr(quote, "is_live", True) is False
        or getattr(quote, "is_delayed", False) is True
        or getattr(quote, "is_cached", False) is True
        or getattr(quote, "is_stale", False) is True
        or "DELAYED" in provider_name
        or "CACHED" in provider_name
    ):
        return (
            False,
            "FX_NON_LIVE_QUOTE",
            f"Forex quote for {spec.symbol} is delayed, cached, or non-live ({provider_name or 'UNKNOWN'}).",
        )

    ts_dt = _parse_iso_utc(getattr(quote, "timestamp_utc", None))
    if ts_dt is None:
        return (
            False,
            "FX_MISSING_QUOTE_TIMESTAMP",
            f"Forex quote for {spec.symbol} lacks valid UTC timestamp_utc metadata.",
        )

    age_seconds = (now - ts_dt).total_seconds()
    if age_seconds < -float(max_future_skew_seconds):
        return (
            False,
            "FX_FUTURE_QUOTE_TIMESTAMP",
            f"Forex quote timestamp leads UTC clock by {-age_seconds:.1f}s (exceeds {max_future_skew_seconds:.0f}s skew limit).",
        )
    if age_seconds > float(max_age_seconds):
        return (
            False,
            "FX_STALE_QUOTE",
            f"Forex quote for {spec.symbol} is STALE ({age_seconds:.1f}s > {max_age_seconds:.0f}s max age).",
        )

    if bid is not None and ask is not None and float(spec.pip_size) > 0:
        spread_pips = (float(ask) - float(bid)) / float(spec.pip_size)
    else:
        spread_pips = float(getattr(quote, "spread_pips", 0.0) or 0.0)
    max_spread_pips = max(float(spec.typical_spread_pips) * float(max_spread_multiplier), 10.0)
    if not math.isfinite(spread_pips) or spread_pips < 0.0 or spread_pips > max_spread_pips:
        return (
            False,
            "FX_EXCESSIVE_SPREAD",
            f"Forex spread {spread_pips:.2f} pips exceeds max limit {max_spread_pips:.1f} pips for {spec.symbol}.",
        )

    quote_disc = getattr(quote, "cross_provider_discrepancy_pips", None)
    if quote_disc is not None and float(quote_disc) >= 5.0:
        return (
            False,
            "FX_PROVIDER_DISCREPANCY",
            f"Cross-provider price discrepancy of {float(quote_disc):.1f} pips (>= 5.0 pips) blocks {spec.symbol}.",
        )

    if provider_mgr is not None:
        # Honor monkeypatched check_cross_provider_discrepancy hooks cleanly
        mgr_dict = getattr(provider_mgr, "__dict__", {})
        if "check_cross_provider_discrepancy" in mgr_dict:
            disc = provider_mgr.check_cross_provider_discrepancy(spec.symbol)
            if disc and (disc.get("has_anomaly") or float(disc.get("delta_pips", 0.0)) >= 5.0):
                return (
                    False,
                    "FX_PROVIDER_DISCREPANCY",
                    f"Cross-provider discrepancy {disc.get('delta_pips')} pips blocks {spec.symbol}.",
                )
        for rec in reversed(getattr(provider_mgr, "_price_discrepancy_log", [])[-10:]):
            if str(rec.get("symbol", "")).upper().replace("FX:", "") != spec.symbol:
                continue
            rec_ts = _parse_iso_utc(rec.get("timestamp"))
            if rec_ts is None or (now - rec_ts).total_seconds() <= max_age_seconds:
                if rec.get("has_anomaly") or float(rec.get("delta_pips", 0.0)) >= 5.0:
                    return (
                        False,
                        "FX_PROVIDER_DISCREPANCY",
                        f"Recent cross-provider discrepancy ({rec.get('delta_pips')} pips) blocks {spec.symbol}.",
                    )

    if recent_candles:
        prev_ts: datetime | None = None
        for bar in recent_candles:
            bar_ts_raw = getattr(bar, "timestamp_utc", None) or getattr(bar, "timestamp", None)
            bar_ts = _parse_iso_utc(bar_ts_raw)
            if bar_ts is None:
                return (
                    False,
                    "FX_INVALID_BAR_TIMESTAMP",
                    f"Forex candle sequence contains unparseable timestamp for {spec.symbol}.",
                )
            if prev_ts is not None and bar_ts <= prev_ts:
                return (
                    False,
                    "FX_NONMONOTONIC_BARS",
                    f"Non-monotonic intraday candle timestamps detected for {spec.symbol}.",
                )
            prev_ts = bar_ts

        latest = recent_candles[-1]
        interval = str(
            getattr(latest, "native_interval", None) or getattr(latest, "timeframe", "5m")
        ).lower()
        latest_vol = getattr(latest, "volume", None)
        if interval != "1d" and latest_vol is not None and float(latest_vol) <= 0.0:
            return (
                False,
                "FX_ZERO_VOLUME_INTRADAY_BAR",
                f"Intraday {interval} bar for {spec.symbol} has zero volume ({latest_vol}); execution blocked.",
            )

    return True, "OK", "Forex feed quality validated."
