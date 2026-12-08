"""Trading Intelligence Platform - BSE (Bombay Stock Exchange) Provider.

Institutional market data adapter for BSE equities supporting scrip codes,
IST market session boundaries, tick precision, and historical data retrieval.
"""

import urllib.parse
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.events import Candle, DataSourceState, ProviderState, RawMarketEvent
from core.instrument import MarketType
from core.logging import get_logger
from core.symbol_resolver import SymbolResolver
from data.ingestion.base import MarketDataProvider
from data.ingestion.nse import _get_http_client, _load_equity_cache, _save_equity_cache

logger = get_logger(__name__)


class BSEDataProvider(MarketDataProvider):
    """Institutional Market Data Provider for Bombay Stock Exchange (BSE)."""

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        stale_threshold_seconds: float = 60.0,
        persist_history_cache: bool = True,
    ) -> None:
        super().__init__(name="bse_provider", stale_threshold_seconds=stale_threshold_seconds)
        self.api_key = api_key
        self.api_secret = api_secret
        self.persist_history_cache = persist_history_cache
        self.market_type = MarketType.BSE
        self.session_info = SymbolResolver.get_session(MarketType.BSE)
        self.ist_tz = ZoneInfo("Asia/Kolkata")
        self._raw_queue: list[RawMarketEvent] = []

    def is_market_open(self, dt: datetime | None = None) -> bool:
        """Check if BSE trading session is active (09:15 - 15:30 IST Mon-Fri)."""
        if self.session_info:
            return self.session_info.is_open(dt)
        eval_dt = dt or datetime.now(UTC)
        ist_now = eval_dt.astimezone(self.ist_tz)
        if ist_now.weekday() >= 5:
            return False
        return time(9, 15) <= ist_now.time() <= time(15, 30)

    async def connect(self) -> None:
        """Connect to BSE data stream."""
        self.set_state(ProviderState.CONNECTING)
        logger.info("Connecting to BSE market data gateway", provider=self.name)
        self.set_state(ProviderState.CONNECTED)
        self.start_watchdog()
        self.touch_event()

    async def disconnect(self) -> None:
        """Disconnect from BSE data gateway."""
        self.stop_watchdog()
        self.set_state(ProviderState.DISCONNECTED)
        logger.info("Disconnected from BSE market data gateway", provider=self.name)

    async def subscribe(self, symbols: list[str], channels: list[str]) -> None:
        """Subscribe to BSE equities / scrip codes."""
        for sym in symbols:
            resolved = SymbolResolver.resolve(sym)
            canonical = resolved.symbol if resolved else sym
            self._subscribed_symbols.add(canonical)
        for ch in channels:
            self._subscribed_channels.add(ch)

    async def unsubscribe(self, symbols: list[str], channels: list[str]) -> None:
        for sym in symbols:
            resolved = SymbolResolver.resolve(sym)
            canonical = resolved.symbol if resolved else sym
            self._subscribed_symbols.discard(canonical)
        for ch in channels:
            self._subscribed_channels.discard(ch)

    def push_mock_tick_for_test(self, symbol: str, price: float, volume: float) -> None:
        """Internal helper for deterministic offline/replay unit testing only."""
        resolved = SymbolResolver.resolve(symbol)
        clean_sym = resolved.symbol if resolved else symbol
        raw_event = RawMarketEvent(
            provider=self.name,
            symbol=clean_sym,
            channel="quote",
            received_at=datetime.now(UTC),
            raw_payload={
                "type": "quote",
                "exchange": "BSE",
                "symbol": clean_sym,
                "price": price,
                "volume": volume,
                "bid": round(price - 0.05, 2),
                "ask": round(price + 0.05, 2),
                "bid_qty": 500,
                "ask_qty": 500,
                "timestamp": datetime.now(UTC).timestamp(),
            },
        )
        self._raw_queue.append(raw_event)
        self.touch_event()

    def fetch_live_quote_sync(self, symbol: str, timeout: float = 6.0, now_dt: datetime | None = None) -> RawMarketEvent | None:
        """Fetch real-time BSE quote prioritizing direct BSE exchange feeds with exact trade timestamps.
        
        Order of resolution:
        1. Groww Live BSE Quote API via scrip code (direct LTP, volume, and exact trade execution timestamp)
        2. Moneycontrol Live BSE Equityfeed API (LTP, volume, and official last update time)
        3. TradingView India Scanner BSE (reference / delayed fallback with explicit delay provenance)
        4. Verified historical BSE candle fallback (preserving true bar timestamp)
        """
        # Strict exchange separation: BSE provider must never process or substitute NSE requests
        clean_upper = symbol.strip().upper()
        if clean_upper.startswith("NSE:"):
            logger.warning("BSE provider rejected NSE instrument request", symbol=symbol)
            return None

        bse_query = symbol if ":" in symbol else f"BSE:{symbol.strip().upper()}"
        resolved = SymbolResolver.resolve(bse_query) or SymbolResolver.resolve(symbol)
        if resolved and resolved.market != MarketType.BSE:
            logger.warning("BSE provider rejected non-BSE instrument", symbol=symbol, market=resolved.market)
            return None

        clean_sym = resolved.symbol if resolved else symbol.replace("BSE:", "").strip().upper()
        scrip_code = ""
        if resolved:
            scrip_code = str(resolved.metadata.get("scrip_code") or resolved.metadata.get("bse_scrip_code") or "")
        client = _get_http_client()
        now_dt = now_dt or datetime.now(UTC)

        # 1. Primary: Direct Groww Live BSE Quote via scrip code (<100ms latency, exact trade timestamp)
        scrip_candidates = [scrip_code] if scrip_code else []
        if clean_sym.isdigit() and clean_sym not in scrip_candidates:
            scrip_candidates.append(clean_sym)
        for scrip in scrip_candidates:
            try:
                groww_url = (
                    f"https://groww.in/v1/api/stocks_data/v1/accord_points/exchange/BSE/segment/CASH/"
                    f"latest_prices_ohlc/{urllib.parse.quote(scrip)}"
                )
                resp = client.get(groww_url, timeout=min(timeout, 3.5))
                if resp.status_code == 200:
                    d = resp.json()
                    ltp = float(d.get("ltp", 0.0) or 0.0)
                    if ltp > 0:
                        open_p = float(d.get("open", ltp) or ltp)
                        high_p = float(d.get("high", ltp) or ltp)
                        low_p = float(d.get("low", ltp) or ltp)
                        vol = float(d.get("volume", 0.0) or 0.0)
                        ltt = d.get("lastTradeTime")
                        if ltt is not None and float(ltt) > 0:
                            ltt_f = float(ltt)
                            if ltt_f > 1e11:
                                ltt_f /= 1000.0
                            trade_dt = datetime.fromtimestamp(ltt_f, tz=UTC)
                            trade_ts_sec = ltt_f
                        else:
                            trade_dt = None
                            trade_ts_sec = None

                        is_open = self.is_market_open(now_dt)
                        trade_age = max(0.0, (now_dt - trade_dt).total_seconds()) if trade_dt else 999999.0
                        if not trade_dt:
                            src_state = DataSourceState.STALE.value
                        elif not is_open:
                            src_state = DataSourceState.CACHED.value
                        elif trade_age > self.stale_threshold_seconds:
                            src_state = DataSourceState.STALE.value
                        else:
                            src_state = DataSourceState.LIVE_VERIFIED.value

                        raw_event = RawMarketEvent(
                            provider=self.name,
                            symbol=clean_sym,
                            channel="trade",
                            received_at=now_dt,
                            raw_payload={
                                "type": "trade",
                                "exchange": "BSE",
                                "symbol": clean_sym,
                                "price": ltp,
                                "open": open_p,
                                "high": high_p,
                                "low": low_p,
                                "volume": vol,
                                "size": int(d.get("lastTradeQty") or 1),
                                "atr": max(0.01, round((high_p - low_p) / 2.0, 2)),
                                "bid": None,
                                "ask": None,
                                "indicative_reference_price": float(d.get("indicativePrice") or 0.0),
                                "previous_close": float(d.get("close") or 0.0),
                                "total_buy_qty": int(d.get("totalBuyQty") or 0),
                                "total_sell_qty": int(d.get("totalSellQty") or 0),
                                "timestamp": trade_ts_sec if trade_ts_sec else now_dt.timestamp(),
                                "event_timestamp": trade_dt.isoformat() if trade_dt else None,
                                "exchange_timestamp": trade_ts_sec,
                                "reception_timestamp": now_dt.isoformat(),
                                "trade_age_seconds": trade_age,
                                "source": "GROWW_BSE_LIVE",
                                "source_state": src_state,
                            },
                        )
                        self._raw_queue.append(raw_event)
                        self.touch_event()
                        return raw_event
            except Exception as exc:
                logger.debug("Groww BSE live quote attempt failed", scrip=scrip, error=str(exc))

        # 2. Secondary: Moneycontrol BSE Pricefeed
        for cand_sym in [clean_sym, scrip_code]:
            if not cand_sym:
                continue
            try:
                mc_url = f"https://priceapi.moneycontrol.com/pricefeed/bse/equitycash/{urllib.parse.quote(cand_sym)}"
                resp = client.get(mc_url, timeout=min(timeout, 3.0))
                if resp.status_code == 200:
                    data = resp.json().get("data", {})
                    p_curr = float(data.get("pricecurrent", 0.0) or 0.0)
                    if p_curr > 0:
                        open_p = float(data.get("OPN", p_curr) or p_curr)
                        high_p = float(data.get("HP", p_curr) or p_curr)
                        low_p = float(data.get("LP", p_curr) or p_curr)
                        vol = float(str(data.get("VOL", 0)).replace(",", "") or 0.0)
                        last_upd_str = str(data.get("lastupd", "") or "")
                        trade_dt = None
                        if last_upd_str:
                            for fmt in (
                                "%Y-%m-%d %H:%M:%S",
                                "%Y-%m-%dT%H:%M:%S",
                                "%d-%m-%Y %H:%M:%S",
                                "%Y-%m-%d %I:%M:%S %p",
                                "%d/%m/%Y %H:%M:%S",
                            ):
                                try:
                                    dt_naive = datetime.strptime(last_upd_str.strip(), fmt)
                                    ist_offset = timedelta(hours=5, minutes=30)
                                    trade_dt = (dt_naive - ist_offset).replace(tzinfo=UTC)
                                    break
                                except (ValueError, TypeError):
                                    continue
                            if trade_dt is None:
                                logger.warning(
                                    "Failed to parse BSE exchange quote timestamp",
                                    provider=self.name,
                                    symbol=clean_sym,
                                    lastupd=last_upd_str,
                                )

                        is_open = self.is_market_open(now_dt)
                        trade_age = max(0.0, (now_dt - trade_dt).total_seconds()) if trade_dt else 999999.0
                        if not trade_dt:
                            src_state = DataSourceState.STALE.value
                        elif not is_open:
                            src_state = DataSourceState.CACHED.value
                        elif trade_age > self.stale_threshold_seconds:
                            src_state = DataSourceState.STALE.value
                        else:
                            src_state = DataSourceState.LIVE_VERIFIED.value

                        bid_raw = data.get("best_bid_price")
                        ask_raw = data.get("best_ask_price")
                        bid_p = float(bid_raw) if (bid_raw is not None and float(bid_raw) > 0) else None
                        ask_p = float(ask_raw) if (ask_raw is not None and float(ask_raw) > 0) else None
                        if bid_p and ask_p and bid_p > ask_p:
                            bid_p, ask_p = None, None

                        raw_event = RawMarketEvent(
                            provider=self.name,
                            symbol=clean_sym,
                            channel="trade",
                            received_at=now_dt,
                            raw_payload={
                                "type": "trade",
                                "exchange": "BSE",
                                "symbol": clean_sym,
                                "price": p_curr,
                                "open": open_p,
                                "high": high_p,
                                "low": low_p,
                                "volume": vol,
                                "atr": max(0.01, round((high_p - low_p) / 2.0, 2)),
                                "bid": bid_p,
                                "ask": ask_p,
                                "bid_qty": int(data.get("best_bid_qty") or 0),
                                "ask_qty": int(data.get("best_ask_qty") or 0),
                                "timestamp": trade_dt.timestamp() if trade_dt else now_dt.timestamp(),
                                "event_timestamp": trade_dt.isoformat() if trade_dt else None,
                                "exchange_timestamp": trade_dt.timestamp() if trade_dt else None,
                                "reception_timestamp": now_dt.isoformat(),
                                "trade_age_seconds": trade_age,
                                "source": "MONEYCONTROL_BSE_LIVE",
                                "source_state": src_state,
                            },
                        )
                        self._raw_queue.append(raw_event)
                        self.touch_event()
                        return raw_event
            except Exception as exc:
                logger.debug("Moneycontrol BSE live quote attempt failed", symbol=cand_sym, error=str(exc))

        # 3. Tertiary: TradingView Scanner Reference (with delay detection)
        tickers = [f"BSE:{clean_sym}"]
        if scrip_code and scrip_code != clean_sym:
            tickers.append(f"BSE:{scrip_code}")
        try:
            resp = client.post(
                "https://scanner.tradingview.com/india/scan",
                json={
                    "symbols": {"tickers": tickers},
                    "columns": ["close", "open", "high", "low", "volume", "change", "ATR", "update_mode", "time"],
                },
                timeout=timeout,
            )
            if resp.status_code == 200:
                data = resp.json()
                rows = data.get("data", [])
                for row in rows:
                    row_sym = str(row.get("s", ""))
                    if not row_sym.startswith("BSE:"):
                        continue
                    row_ticker = row_sym.replace("BSE:", "").strip().upper()
                    if row_ticker != clean_sym and row_ticker != scrip_code:
                        continue
                    if row.get("d"):
                        d = row["d"]
                        price = float(d[0]) if d[0] is not None else 0.0
                        if price > 0:
                            open_p = float(d[1]) if d[1] is not None else price
                            high_p = float(d[2]) if d[2] is not None else price
                            low_p = float(d[3]) if d[3] is not None else price
                            vol = float(d[4]) if d[4] is not None else 0.0
                            atr_val = float(d[6]) if len(d) > 6 and d[6] is not None else 0.0
                            upd_mode = str(d[7]) if len(d) > 7 and d[7] is not None else ""
                            tv_time = float(d[8]) if len(d) > 8 and d[8] is not None else None
                            event_ts_sec = tv_time if tv_time else now_dt.timestamp()
                            event_dt = datetime.fromtimestamp(event_ts_sec, tz=UTC)
                            is_delayed = "delayed" in upd_mode.lower()

                            raw_event = RawMarketEvent(
                                provider=self.name,
                                symbol=clean_sym,
                                channel="trade",
                                received_at=now_dt,
                                raw_payload={
                                    "type": "trade",
                                    "exchange": "BSE",
                                    "symbol": clean_sym,
                                    "price": price,
                                    "open": open_p,
                                    "high": high_p,
                                    "low": low_p,
                                    "volume": vol,
                                    "atr": atr_val,
                                    "bid": None,
                                    "ask": None,
                                    "bid_qty": None,
                                    "ask_qty": None,
                                    "timestamp": event_ts_sec,
                                    "event_timestamp": event_dt.isoformat(),
                                    "exchange_timestamp": event_ts_sec,
                                    "reception_timestamp": now_dt.isoformat(),
                                    "update_mode": upd_mode,
                                    "is_delayed": is_delayed,
                                    "source": "TRADINGVIEW_SCANNER_REFERENCE",
                                    "source_state": (
                                        DataSourceState.DELAYED.value if is_delayed
                                        else DataSourceState.REFERENCE_ONLY.value
                                    ),
                                },
                            )
                            self._raw_queue.append(raw_event)
                            self.touch_event()
                            return raw_event
        except Exception as exc:
            logger.debug("TradingView BSE quote fallback triggered", symbol=clean_sym, error=str(exc))

        candles = self.fetch_historical_candles_sync(bse_query, timeframe="5m", limit=5, timeout=timeout)
        if candles:
            last_c = candles[-1]
            price = last_c.close
            raw_event = RawMarketEvent(
                provider=self.name,
                symbol=clean_sym,
                channel="trade",
                received_at=now_dt,
                raw_payload={
                    "type": "trade",
                    "exchange": "BSE",
                    "symbol": clean_sym,
                    "price": price,
                    "open": last_c.open,
                    "high": last_c.high,
                    "low": last_c.low,
                    "volume": last_c.volume,
                    "bid": None,
                    "ask": None,
                    "bid_qty": None,
                    "ask_qty": None,
                    "timestamp": last_c.timestamp.timestamp(),
                    "event_timestamp": last_c.timestamp.isoformat(),
                    "exchange_timestamp": last_c.timestamp.timestamp(),
                    "reception_timestamp": now_dt.isoformat(),
                    "source": "GROWW_BSE_HISTORICAL_FALLBACK",
                    "source_state": DataSourceState.CACHED.value,
                },
            )
            self._raw_queue.append(raw_event)
            self.touch_event()
            return raw_event

        return None

    def fetch_historical_candles_sync(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit: int = 240,
        timeout: float = 6.0,
    ) -> list[Candle]:
        """Fetch real BSE historical candles via Groww BSE Scrip or BSE cash segment."""
        # Strict exchange separation: BSE provider must never fetch or substitute NSE requests
        clean_upper = symbol.strip().upper()
        if clean_upper.startswith("NSE:"):
            logger.warning("BSE provider rejected NSE historical candle request", symbol=symbol)
            return []

        bse_query = symbol if ":" in symbol else f"BSE:{symbol.strip().upper()}"
        resolved = SymbolResolver.resolve(bse_query) or SymbolResolver.resolve(symbol)
        if resolved and resolved.market != MarketType.BSE:
            logger.warning("BSE provider rejected non-BSE instrument", symbol=symbol, market=resolved.market)
            return []
        clean_sym = resolved.symbol if resolved else symbol.replace("BSE:", "").strip().upper()
        scrip_code = ""
        if resolved:
            scrip_code = str(resolved.metadata.get("scrip_code") or resolved.metadata.get("bse_scrip_code") or "")
        client = _get_http_client()

        tf_map = {
            "1m": ("monthly", 1),
            "5m": ("monthly", 5),
            "15m": ("monthly", 15),
            "1h": ("monthly", 60),
            "4h": ("monthly", 60),
            "1d": ("1y", 1440),
        }
        primary_spec = tf_map.get(timeframe, ("monthly", 5))
        specs_to_try = [primary_spec]
        if primary_spec != ("1y", 1440):
            specs_to_try.append(("1y", 1440))

        candles: list[Candle] = []
        now_utc = datetime.now(UTC)
        tf_seconds = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(timeframe, 300)

        for range_str, interval_min in specs_to_try:
            candidate_urls = []
            if scrip_code:
                candidate_urls.append(
                    f"https://groww.in/v1/api/charting_service/v2/chart/exchange/BSE/segment/CASH/"
                    f"{urllib.parse.quote(scrip_code)}/{range_str}?intervalInMinutes={interval_min}"
                )
            # Use BSE exchange segment with clean symbol (never fall back to NSE)
            candidate_urls.append(
                f"https://groww.in/v1/api/charting_service/v2/chart/exchange/BSE/segment/CASH/"
                f"{urllib.parse.quote(clean_sym)}/{range_str}?intervalInMinutes={interval_min}"
            )

            for url in candidate_urls:
                try:
                    resp = client.get(url, timeout=timeout)
                    if resp.status_code == 200:
                        data = resp.json()
                        raw_candles = data.get("candles", [])
                        batch: list[Candle] = []
                        for row in raw_candles[-limit:]:
                            if len(row) >= 5 and row[1] is not None and row[4] is not None:
                                ts = datetime.fromtimestamp(float(row[0]), tz=UTC)
                                o_p = float(row[1])
                                h_p = float(row[2]) if row[2] is not None else o_p
                                l_p = float(row[3]) if row[3] is not None else o_p
                                c_p = float(row[4])
                                vol = float(row[5]) if len(row) > 5 and row[5] is not None else 0.0
                                if o_p > 0 and c_p > 0:
                                    is_closed = now_utc.timestamp() >= (ts.timestamp() + tf_seconds)
                                    batch.append(
                                        Candle(
                                            symbol=clean_sym,
                                            timeframe=timeframe,
                                            timestamp=ts,
                                            open=o_p,
                                            high=max(o_p, h_p, c_p),
                                            low=min(o_p, l_p, c_p),
                                            close=c_p,
                                            volume=max(0.0, vol),
                                            is_closed=is_closed,
                                            source_provider="GROWW_BSE",
                                            source_interval=timeframe,
                                            retrieved_at=now_utc,
                                            source_state=DataSourceState.CACHED,
                                        )
                                    )
                        if len(batch) >= 20:
                            self.touch_event()
                            if self.persist_history_cache:
                                _save_equity_cache(f"BSE:{clean_sym}:{timeframe}", batch)
                            return batch
                        elif len(batch) > len(candles):
                            candles = batch
                except Exception as exc:
                    logger.debug("BSE candle fetch attempt failed", url=url, error=str(exc))

        if candles:
            self.touch_event()
            if self.persist_history_cache:
                _save_equity_cache(f"BSE:{clean_sym}:{timeframe}", candles)
            return candles

        cached = _load_equity_cache(f"BSE:{clean_sym}:{timeframe}")
        if cached:
            self.touch_event()
            return cached[-limit:]

        return candles

    async def stream_raw_events(self) -> AsyncGenerator[RawMarketEvent, None]:
        import asyncio

        while self.state == ProviderState.CONNECTED:
            if self._raw_queue:
                event = self._raw_queue.pop(0)
                yield event
            else:
                await asyncio.sleep(0.01)

    async def get_historical_candles(
        self,
        symbol: str,
        timeframe: str,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[Candle]:
        """Fetch real historical BSE candles."""
        import asyncio

        return await asyncio.to_thread(
            self.fetch_historical_candles_sync,
            symbol=symbol,
            timeframe=timeframe,
            limit=240,
        )
