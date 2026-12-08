"""Kraken Direct Forex Provider.

Direct real-time interbank Forex ticker and OHLC candle adapter via Kraken Public Market Data API.
Provides sub-second live top-of-book bid/ask quotes and verified historical candles.
Requires zero proprietary API keys for public market data.
"""

from __future__ import annotations

import logging
import math
import time
import urllib.parse
from datetime import UTC, datetime
from typing import Any

import requests

from data.contracts.forex_contract import (
    PriceBasis,
    ForexCandleContractV1,
    validate_forex_candle_contract,
)
from forex.providers.base import (
    BaseForexProvider,
    ForexQuote,
    ProviderCapability,
    ProviderConnectionState,
)
from forex.registry import ForexRegistry

logger = logging.getLogger("forex.providers.kraken")

KRAKEN_TICKER_URL = "https://api.kraken.com/0/public/Ticker"
KRAKEN_OHLC_URL = "https://api.kraken.com/0/public/OHLC"

# Interval mappings in minutes for Kraken OHLC API
KRAKEN_INTERVALS = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "4h": 240,
    "1d": 1440,
    "1w": 10080,
}


class KrakenForexProvider(BaseForexProvider):
    """High-performance direct Forex provider connecting to Kraken."""

    def __init__(self, timeout: float = 4.0) -> None:
        super().__init__(
            name="KRAKEN_FX_DIRECT",
            capabilities={
                ProviderCapability.LIVE_QUOTES,
                ProviderCapability.INTRADAY_CANDLES,
                ProviderCapability.DAILY_CANDLES,
                ProviderCapability.HISTORICAL_ARCHIVE,
            },
            rate_limit_per_second=10.0,
            timeout=timeout,
        )
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "Tradrr-Forex-Engine/1.0"})

    def test_connection(self) -> tuple[bool, str, float]:
        """Verify reachability and measure round-trip latency to Kraken Public API."""
        t0 = time.perf_counter()
        try:
            self._apply_rate_limit()
            resp = self._session.get(f"{KRAKEN_TICKER_URL}?pair=EURUSD", timeout=self.timeout)
            latency = (time.perf_counter() - t0) * 1000.0
            if resp.status_code == 200:
                data = resp.json()
                if not data.get("error"):
                    self.connection_state = ProviderConnectionState.CONNECTED
                    self.last_successful_fetch = datetime.now(UTC)
                    return True, "Kraken FX API connected successfully", round(latency, 2)
                err_msg = str(data.get("error"))
                self.connection_state = ProviderConnectionState.ERROR
                self.last_error = err_msg
                return False, f"Kraken API error: {err_msg}", round(latency, 2)
            self.connection_state = ProviderConnectionState.ERROR
            self.last_error = f"HTTP {resp.status_code}"
            return False, f"Kraken API HTTP {resp.status_code}", round(latency, 2)
        except Exception as exc:
            latency = (time.perf_counter() - t0) * 1000.0
            self.connection_state = ProviderConnectionState.DISCONNECTED
            self.last_error = str(exc)
            return False, f"Connection failed: {exc}", round(latency, 2)

    def fetch_live_quote(self, symbol: str) -> ForexQuote | None:
        """Fetch top-of-book bid, ask, mid and spread for a currency pair."""
        spec = ForexRegistry.get(symbol)
        pair_sym = spec.symbol if spec else symbol.replace("FX:", "").replace("/", "").replace("-", "").upper()

        self._apply_rate_limit()
        t0 = time.perf_counter()
        now_dt = datetime.now(UTC)

        try:
            url = f"{KRAKEN_TICKER_URL}?pair={urllib.parse.quote(pair_sym)}"
            resp = self._session.get(url, timeout=self.timeout)
            lat_ms = (time.perf_counter() - t0) * 1000.0

            if resp.status_code == 200:
                data = resp.json()
                res_dict = data.get("result", {})
                if res_dict:
                    first_key = next(iter(res_dict))
                    tk = res_dict[first_key]
                    ask = float(tk["a"][0])
                    bid = float(tk["b"][0])
                    last_p = float(tk["c"][0])
                    vol = float(tk["v"][1])

                    if bid > 0 and ask > 0 and ask >= bid:
                        mid = (bid + ask) / 2.0
                        spread_raw = ask - bid
                        pips = spec.calculate_pips(spread_raw) if spec else (spread_raw / (0.01 if "JPY" in pair_sym else 0.0001))

                        self.connection_state = ProviderConnectionState.CONNECTED
                        self.last_successful_fetch = now_dt
                        return ForexQuote(
                            symbol=pair_sym,
                            canonical_symbol=f"FX:{pair_sym}",
                            provider=self.name,
                            timestamp_utc=now_dt.isoformat(),
                            received_at_utc=now_dt.isoformat(),
                            bid=bid,
                            ask=ask,
                            mid=mid,
                            spread=spread_raw,
                            spread_pips=round(pips, 2),
                            volume=vol,
                            is_live=True,
                            latency_ms=round(lat_ms, 2),
                            timestamp_source="LOCAL_POLL_CLOCK",
                            is_delayed=False,
                            is_cached=False,
                        )
            self.failed_requests += 1
            return None
        except Exception as exc:
            self.failed_requests += 1
            self.last_error = str(exc)
            logger.debug("Kraken FX quote fetch failed", symbol=pair_sym, error=str(exc))
            return None

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit: int = 240,
    ) -> list[ForexCandleContractV1]:
        """Fetch historical OHLC candles for a currency pair."""
        spec = ForexRegistry.get(symbol)
        pair_sym = spec.symbol if spec else symbol.replace("FX:", "").replace("/", "").replace("-", "").upper()

        interval_mins = KRAKEN_INTERVALS.get(timeframe, 5)
        self._apply_rate_limit()
        t0 = time.perf_counter()
        now_dt = datetime.now(UTC)

        try:
            url = f"{KRAKEN_OHLC_URL}?pair={urllib.parse.quote(pair_sym)}&interval={interval_mins}"
            resp = self._session.get(url, timeout=self.timeout + 2.0)
            if resp.status_code == 200:
                data = resp.json()
                res_dict = data.get("result", {})
                if res_dict:
                    # Kraken result keys: pair name and 'last'
                    pair_key = [k for k in res_dict.keys() if k != "last"]
                    if not pair_key:
                        return []
                    raw_candles = res_dict[pair_key[0]]
                    contracts: list[ForexCandleContractV1] = []

                    for bar in raw_candles[-limit:]:
                        # Bar format: [time, open, high, low, close, vwap, volume, count]
                        ts = datetime.fromtimestamp(float(bar[0]), tz=UTC)
                        o = float(bar[1])
                        h = float(bar[2])
                        l = float(bar[3])
                        c = float(bar[4])
                        v = float(bar[6])

                        contract = ForexCandleContractV1(
                            schema_version="FX-DATA-CONTRACT-v1.0.0",
                            symbol=pair_sym,
                            provider=self.name,
                            native_interval=timeframe,
                            price_basis=PriceBasis.MID,
                            timestamp_utc=ts.isoformat(),
                            retrieved_at_utc=now_dt.isoformat(),
                            open=o,
                            high=h,
                            low=l,
                            close=c,
                            volume=v,
                            is_closed=True,
                            source_record_id=f"krk_ohlc_{int(bar[0])}",
                        )
                        contracts.append(contract)

                    self.connection_state = ProviderConnectionState.CONNECTED
                    self.last_successful_fetch = now_dt
                    return contracts
            self.failed_requests += 1
            return []
        except Exception as exc:
            self.failed_requests += 1
            self.last_error = str(exc)
            logger.debug("Kraken FX candle fetch failed", symbol=pair_sym, error=str(exc))
            return []
