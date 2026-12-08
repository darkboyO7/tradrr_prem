"""TradingView Forex Scanner Provider.

Multi-pair institutional technical scanner and delayed reference provider.
Automatically flags provider-delayed streams (e.g. 900s / 15m delay).
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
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

logger = logging.getLogger("forex.providers.tradingview")

TV_SCANNER_URL = "https://scanner.tradingview.com/forex/scan"


class TradingViewForexScannerProvider(BaseForexProvider):
    """TradingView Forex scanner and secondary technical reference provider."""

    def __init__(self, timeout: float = 6.0) -> None:
        super().__init__(
            name="TRADINGVIEW_FX_SCANNER",
            capabilities={
                ProviderCapability.LIVE_QUOTES,
                ProviderCapability.DAILY_CANDLES,
            },
            rate_limit_per_second=2.0,
            timeout=timeout,
        )
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Content-Type": "application/json",
        })

    def test_connection(self) -> tuple[bool, str, float]:
        """Test TradingView scanner query."""
        t0 = time.perf_counter()
        try:
            self._apply_rate_limit()
            payload = {
                "symbols": {"tickers": ["FX_IDC:EURUSD"]},
                "columns": ["close", "bid", "ask", "change"],
            }
            resp = self._session.post(TV_SCANNER_URL, json=payload, timeout=self.timeout)
            lat_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code == 200:
                self.connection_state = ProviderConnectionState.CONNECTED
                self.last_successful_fetch = datetime.now(UTC)
                return True, "TradingView Forex scanner connected", round(lat_ms, 2)
            self.connection_state = ProviderConnectionState.ERROR
            self.last_error = f"HTTP {resp.status_code}"
            return False, f"TradingView scanner HTTP {resp.status_code}", round(lat_ms, 2)
        except Exception as exc:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            self.connection_state = ProviderConnectionState.DISCONNECTED
            self.last_error = str(exc)
            return False, f"TradingView scanner failed: {exc}", round(lat_ms, 2)

    def fetch_live_quote(self, symbol: str) -> ForexQuote | None:
        """Fetch quote from TradingView scanner, flagging delayed mode if present."""
        spec = ForexRegistry.get(symbol)
        pair_sym = spec.symbol if spec else symbol.replace("FX:", "").replace("/", "").replace("-", "").upper()
        ticker = f"FX_IDC:{pair_sym}"

        self._apply_rate_limit()
        t0 = time.perf_counter()
        now_dt = datetime.now(UTC)

        try:
            payload = {
                "symbols": {"tickers": [ticker]},
                "columns": ["close", "bid", "ask", "change", "update_mode", "description", "time"],
            }
            resp = self._session.post(TV_SCANNER_URL, json=payload, timeout=self.timeout)
            lat_ms = (time.perf_counter() - t0) * 1000.0

            if resp.status_code == 200:
                data = resp.json()
                rows = data.get("data", [])
                if rows:
                    vals = rows[0].get("d", [])
                    close_p = float(vals[0]) if len(vals) > 0 and vals[0] is not None else 0.0
                    bid_p = float(vals[1]) if len(vals) > 1 and vals[1] is not None else close_p
                    ask_p = float(vals[2]) if len(vals) > 2 and vals[2] is not None else close_p
                    update_mode = str(vals[4]) if len(vals) > 4 and vals[4] else "delayed"
                    raw_time = vals[6] if len(vals) > 6 else None
                    if isinstance(raw_time, (int, float)) and raw_time > 1_000_000_000:
                        quote_dt = datetime.fromtimestamp(float(raw_time), tz=UTC)
                        ts_source = "EXCHANGE"
                    else:
                        quote_dt = now_dt
                        ts_source = "LOCAL_POLL_CLOCK"

                    is_delayed = "delayed" in update_mode.lower()
                    mid = (bid_p + ask_p) / 2.0 if (bid_p > 0 and ask_p > 0) else close_p
                    spread_raw = max(0.0, ask_p - bid_p)
                    pips = spec.calculate_pips(spread_raw) if spec else (spread_raw / (0.01 if "JPY" in pair_sym else 0.0001))

                    self.connection_state = ProviderConnectionState.CONNECTED
                    self.last_successful_fetch = now_dt
                    return ForexQuote(
                        symbol=pair_sym,
                        canonical_symbol=f"FX:{pair_sym}",
                        provider=f"{self.name} (DELAYED 15M)" if is_delayed else self.name,
                        timestamp_utc=quote_dt.isoformat(),
                        received_at_utc=now_dt.isoformat(),
                        bid=bid_p,
                        ask=ask_p,
                        mid=mid,
                        spread=spread_raw,
                        spread_pips=round(pips, 2),
                        volume=None,
                        is_live=not is_delayed,
                        latency_ms=round(lat_ms, 2),
                        timestamp_source=ts_source,
                        is_delayed=is_delayed,
                        is_cached=False,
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
        """TradingView public scan endpoint does not provide raw historical candle series."""
        return []
