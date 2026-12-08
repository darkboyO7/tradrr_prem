"""European Central Bank (ECB) SDMX Reference Rate Provider.

Fetches official daily Euro reference exchange rates from the European Central Bank SDMX REST API.
Operates as the authoritative institutional reference rate benchmark (PriceBasis.REFERENCE_FIXING).
"""

from __future__ import annotations

import csv
import io
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import requests

from data.contracts.forex_contract import (
    PriceBasis,
    ForexCandleContractV1,
)
from forex.providers.base import (
    BaseForexProvider,
    ForexQuote,
    ProviderCapability,
    ProviderConnectionState,
)
from forex.registry import ForexRegistry

logger = logging.getLogger("forex.providers.ecb")

ECB_SDMX_BASE_URL = "https://data-api.ecb.europa.eu/service/data/EXR"


class ECBSDMXProvider(BaseForexProvider):
    """Institutional daily reference rate provider via ECB SDMX REST API."""

    def __init__(self, timeout: float = 6.0) -> None:
        super().__init__(
            name="ECB_SDMX_OFFICIAL",
            capabilities={
                ProviderCapability.DAILY_CANDLES,
                ProviderCapability.HISTORICAL_ARCHIVE,
            },
            rate_limit_per_second=5.0,
            timeout=timeout,
        )
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": "Tradrr-Forex-Engine/1.0",
            "Accept": "text/csv",
        })

    def test_connection(self) -> tuple[bool, str, float]:
        """Test ECB SDMX endpoint availability for EUR/USD."""
        t0 = time.perf_counter()
        try:
            self._apply_rate_limit()
            url = f"{ECB_SDMX_BASE_URL}/D.USD.EUR.SP00.A?lastNObservations=1&format=csvdata"
            resp = self._session.get(url, timeout=self.timeout)
            lat_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code == 200 and resp.text:
                self.connection_state = ProviderConnectionState.CONNECTED
                self.last_successful_fetch = datetime.now(UTC)
                return True, "ECB SDMX reference API connected", round(lat_ms, 2)
            self.connection_state = ProviderConnectionState.ERROR
            self.last_error = f"HTTP {resp.status_code}"
            return False, f"ECB API returned HTTP {resp.status_code}", round(lat_ms, 2)
        except Exception as exc:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            self.connection_state = ProviderConnectionState.DISCONNECTED
            self.last_error = str(exc)
            return False, f"ECB API connection failed: {exc}", round(lat_ms, 2)

    def fetch_live_quote(self, symbol: str) -> ForexQuote | None:
        """Fetch latest daily official reference fixing rate as a reference quote."""
        spec = ForexRegistry.get(symbol)
        if not spec or (spec.base_currency != "EUR" and spec.quote_currency != "EUR"):
            return None

        # ECB quote is base EUR
        target_currency = spec.quote_currency if spec.base_currency == "EUR" else spec.base_currency
        self._apply_rate_limit()
        t0 = time.perf_counter()
        now_dt = datetime.now(UTC)

        try:
            url = f"{ECB_SDMX_BASE_URL}/D.{target_currency}.EUR.SP00.A?lastNObservations=1&format=csvdata"
            resp = self._session.get(url, timeout=self.timeout)
            lat_ms = (time.perf_counter() - t0) * 1000.0

            if resp.status_code == 200 and resp.text:
                reader = csv.DictReader(io.StringIO(resp.text))
                for row in reader:
                    val_str = row.get("OBS_VALUE")
                    time_period = row.get("TIME_PERIOD")
                    if val_str and time_period:
                        rate = float(val_str)
                        if spec.base_currency != "EUR":
                            rate = 1.0 / rate  # Invert if EUR is quote

                        self.connection_state = ProviderConnectionState.CONNECTED
                        self.last_successful_fetch = now_dt
                        return ForexQuote(
                            symbol=spec.symbol,
                            canonical_symbol=spec.canonical_symbol,
                            provider=self.name,
                            timestamp_utc=f"{time_period}T14:15:00+00:00",  # ECB fixing at 14:15 CET
                            received_at_utc=now_dt.isoformat(),
                            bid=rate,
                            ask=rate,
                            mid=rate,
                            spread=0.0,
                            spread_pips=0.0,
                            volume=None,
                            is_live=False,  # Reference fixing is not an executable live tick
                            latency_ms=round(lat_ms, 2),
                        )
            self.failed_requests += 1
            return None
        except Exception as exc:
            self.failed_requests += 1
            self.last_error = str(exc)
            return None

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "1d",
        limit: int = 240,
    ) -> list[ForexCandleContractV1]:
        """Fetch historical daily reference fixings adhering to ForexCandleContractV1."""
        if timeframe != "1d":
            return []  # ECB only supplies daily reference rates

        spec = ForexRegistry.get(symbol)
        if not spec or (spec.base_currency != "EUR" and spec.quote_currency != "EUR"):
            return []

        target_currency = spec.quote_currency if spec.base_currency == "EUR" else spec.base_currency
        self._apply_rate_limit()
        now_dt = datetime.now(UTC)

        try:
            url = f"{ECB_SDMX_BASE_URL}/D.{target_currency}.EUR.SP00.A?lastNObservations={limit}&format=csvdata"
            resp = self._session.get(url, timeout=self.timeout + 3.0)
            if resp.status_code == 200 and resp.text:
                reader = csv.DictReader(io.StringIO(resp.text))
                contracts: list[ForexCandleContractV1] = []
                for row in reader:
                    val_str = row.get("OBS_VALUE")
                    time_period = row.get("TIME_PERIOD")
                    if val_str and time_period:
                        rate = float(val_str)
                        if spec.base_currency != "EUR":
                            rate = 1.0 / rate

                        contract = ForexCandleContractV1(
                            schema_version="FX-DATA-CONTRACT-v1.0.0",
                            symbol=spec.symbol,
                            provider=self.name,
                            native_interval="1d",
                            price_basis=PriceBasis.REFERENCE_FIXING,
                            timestamp_utc=f"{time_period}T14:15:00+00:00",
                            retrieved_at_utc=now_dt.isoformat(),
                            open=rate,
                            high=rate,
                            low=rate,
                            close=rate,
                            volume=None,
                            is_closed=True,
                            source_record_id=f"ecb_{time_period}",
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
            return []
