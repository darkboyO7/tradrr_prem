"""Trading Intelligence Platform - NSE (National Stock Exchange of India) Provider.

Institutional market data adapter for Indian equities with market session tracking,
IST timezone alignment, tick validation, and historical candle retrieval.
"""

import json
import os
import urllib.parse
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from core.events import Candle, DataSourceState, ProviderState, RawMarketEvent
from core.instrument import MarketType
from core.logging import get_logger
from core.storage_paths import (
    PROD_DATA_DIR,
    assert_isolated_storage_write,
    get_universe_dir,
    resolve_storage_path,
)
from core.symbol_resolver import SymbolResolver
from data.ingestion.base import MarketDataProvider

logger = get_logger(__name__)

_SHARED_HTTP_CLIENT: httpx.Client | None = None


def _get_http_client() -> httpx.Client:
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        _SHARED_HTTP_CLIENT = httpx.Client(
            timeout=6.0,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json",
            },
        )
    return _SHARED_HTTP_CLIENT


def close_shared_http_client() -> None:
    """Cleanly close the shared synchronous HTTP client on shutdown."""
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is not None and not _SHARED_HTTP_CLIENT.is_closed:
        try:
            _SHARED_HTTP_CLIENT.close()
        except Exception as exc:
            logger.debug("Error closing shared NSE HTTP client", error=str(exc))
    _SHARED_HTTP_CLIENT = None


_DEFAULT_EQUITY_CACHE_FILE = Path(__file__).resolve().parent.parent / "universe" / "equity_candles_cache.json"
_EQUITY_CACHE_FILE = _DEFAULT_EQUITY_CACHE_FILE


def _resolve_equity_cache_path() -> Path:
    return resolve_storage_path(
        None,
        current_module_path=_EQUITY_CACHE_FILE,
        repo_default_path=PROD_DATA_DIR / "universe" / "equity_candles_cache.json",
        priority_env_file_vars=("JARVIS_EQUITY_CACHE_PATH",),
        env_dir_resolver=get_universe_dir,
        filename="equity_candles_cache.json",
    )


def _load_equity_cache(key: str) -> list[Candle]:
    """Load cached historical candles for offline and fast recovery."""
    try:
        cache_file = _resolve_equity_cache_path()
        if not cache_file.exists():
            seed_env = os.environ.get("JARVIS_EQUITY_CACHE_SEED", "").strip()
            if seed_env:
                seed_path = Path(seed_env)
                if seed_path.exists():
                    cache_file = seed_path
        if not cache_file.exists():
            return []
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        records = data.get(key, [])
        candles = []
        now_utc = datetime.now(UTC)
        for r in records:
            ts = datetime.fromisoformat(r["timestamp"])
            candles.append(
                Candle(
                    symbol=r["symbol"],
                    timeframe=r["timeframe"],
                    timestamp=ts,
                    open=float(r["open"]),
                    high=float(r["high"]),
                    low=float(r["low"]),
                    close=float(r["close"]),
                    volume=float(r.get("volume", 0.0)),
                    is_closed=True,
                    source_provider=r.get("source_provider", "CACHE_NSE"),
                    source_interval=r["timeframe"],
                    retrieved_at=now_utc,
                    source_state=DataSourceState.CACHED,
                )
            )
        return candles
    except Exception as exc:
        logger.debug("NSE equity cache load failed", key=key, error=str(exc))
        return []


def _save_equity_cache(key: str, candles: list[Candle], force: bool = False) -> None:
    """Save authentic fetched candles to local persistent equity cache."""
    if not candles or (os.environ.get("PYTEST_CURRENT_TEST") and not force):
        return
    cache_file = _resolve_equity_cache_path()
    assert_isolated_storage_write(cache_file)
    try:
        data: dict[str, Any] = {}
        if cache_file.exists():
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        records = []
        for c in candles[-180:]:
            records.append({
                "symbol": c.symbol,
                "timeframe": c.timeframe,
                "timestamp": c.timestamp.isoformat(),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
                "source_provider": c.source_provider,
            })
        data[key] = records
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file = cache_file.with_suffix(".tmp")
        temp_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temp_file.replace(cache_file)
    except PermissionError:
        raise
    except Exception as exc:
        logger.debug("NSE equity cache save failed", key=key, error=str(exc))


class NSEDataProvider(MarketDataProvider):
    """Institutional Market Data Provider for National Stock Exchange of India (NSE)."""

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        stale_threshold_seconds: float = 60.0,
        persist_history_cache: bool = True,
    ) -> None:
        super().__init__(name="nse_provider", stale_threshold_seconds=stale_threshold_seconds)
        self.api_key = api_key
        self.api_secret = api_secret
        self.persist_history_cache = persist_history_cache
        self.market_type = MarketType.NSE
        self.session_info = SymbolResolver.get_session(MarketType.NSE)
        self.ist_tz = ZoneInfo("Asia/Kolkata")
        self._raw_queue: list[RawMarketEvent] = []

    def is_market_open(self, dt: datetime | None = None) -> bool:
        """Check if NSE trading session is active (09:15 - 15:30 IST Mon-Fri)."""
        if self.session_info:
            return self.session_info.is_open(dt)
        eval_dt = dt or datetime.now(UTC)
        ist_now = eval_dt.astimezone(self.ist_tz)
        if ist_now.weekday() >= 5:  # Saturday or Sunday
            return False
        return time(9, 15) <= ist_now.time() <= time(15, 30)

    async def connect(self) -> None:
        """Connect to the exchange/broker stream."""
        self.set_state(ProviderState.CONNECTING)
        logger.info("Connecting to NSE market data gateway", provider=self.name)
        self.set_state(ProviderState.CONNECTED)
        self.start_watchdog()
        self.touch_event()

    async def disconnect(self) -> None:
        """Cleanly terminate NSE gateway connection."""
        self.stop_watchdog()
        self.set_state(ProviderState.DISCONNECTED)
        logger.info("Disconnected from NSE market data gateway", provider=self.name)

    async def subscribe(self, symbols: list[str], channels: list[str]) -> None:
        """Subscribe to NSE equity instruments."""
        for sym in symbols:
            resolved = SymbolResolver.resolve(sym)
            canonical = resolved.symbol if resolved else sym
            self._subscribed_symbols.add(canonical)
        for ch in channels:
            self._subscribed_channels.add(ch)
        logger.info(
            "Subscribed to NSE feeds",
            symbols=list(self._subscribed_symbols),
            channels=list(self._subscribed_channels),
        )

    async def unsubscribe(self, symbols: list[str], channels: list[str]) -> None:
        """Unsubscribe from NSE feeds."""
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
                "exchange": "NSE",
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
        """Fetch real-time NSE quote prioritizing direct live exchange feeds with exact trade timestamps.
        
        Order of resolution:
        1. Groww Live NSE Quote API (direct LTP, volume, and exact trade execution timestamp)
        2. Moneycontrol Live Equityfeed API (LTP, volume, and official last update time)
        3. TradingView India Scanner (reference / delayed fallback with explicit provenance)
        4. Verified historical candle fallback (preserving true bar timestamp)
        """
        # Strict exchange separation: NSE provider must never process or substitute BSE requests
        clean_upper = symbol.strip().upper()
        if clean_upper.startswith("BSE:"):
            logger.warning("NSE provider rejected BSE instrument request", symbol=symbol)
            return None

        resolved = SymbolResolver.resolve(symbol)
        if resolved and resolved.market != MarketType.NSE:
            logger.warning("NSE provider rejected non-NSE instrument", symbol=symbol, market=resolved.market)
            return None

        clean_sym = resolved.symbol if resolved else symbol.replace("NSE:", "").strip().upper()
        mapped_sym = SymbolResolver._historical_symbol_map.get(clean_sym)
        candidate_syms = [clean_sym]
        if mapped_sym and mapped_sym != clean_sym:
            candidate_syms.append(mapped_sym)
        client = _get_http_client()
        now_dt = now_dt or datetime.now(UTC)

        # 1. Primary: Direct Groww Live NSE Quote (<100ms latency, exact trade timestamp)
        for cand_sym in candidate_syms:
            try:
                encoded_sym = urllib.parse.quote(cand_sym)
                groww_url = (
                    f"https://groww.in/v1/api/stocks_data/v1/accord_points/exchange/NSE/segment/CASH/"
                    f"latest_prices_ohlc/{encoded_sym}"
                )
                resp = client.get(groww_url, timeout=min(timeout, 3.5))
                if resp.status_code == 200:
                    d = resp.json()
                    resp_sym = str(d.get("symbol", "") or "").strip().upper()
                    if resp_sym and resp_sym != cand_sym.upper():
                        logger.warning("NSE Groww quote symbol mismatch", requested=cand_sym, received=resp_sym)
                        continue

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
                                "exchange": "NSE",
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
                                "source": "GROWW_NSE_LIVE",
                                "source_state": src_state,
                            },
                        )
                        self._raw_queue.append(raw_event)
                        self.touch_event()
                        return raw_event
            except Exception as exc:
                logger.debug("Groww NSE live quote attempt failed", symbol=cand_sym, error=str(exc))

        # 2. Secondary: Moneycontrol Live Pricefeed
        for cand_sym in candidate_syms:
            try:
                mc_url = f"https://priceapi.moneycontrol.com/pricefeed/nse/equitycash/{urllib.parse.quote(cand_sym)}"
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
                                    "Failed to parse NSE exchange quote timestamp",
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
                                "exchange": "NSE",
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
                                "source": "MONEYCONTROL_NSE_LIVE",
                                "source_state": src_state,
                            },
                        )
                        self._raw_queue.append(raw_event)
                        self.touch_event()
                        return raw_event
            except Exception as exc:
                logger.debug("Moneycontrol NSE live quote attempt failed", symbol=cand_sym, error=str(exc))

        # 3. Tertiary: TradingView Scanner Reference (with explicit delay detection)
        tickers = [f"NSE:{clean_sym}"]
        if mapped_sym and mapped_sym != clean_sym:
            tickers.append(f"NSE:{mapped_sym}")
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
                    if not row_sym.startswith("NSE:"):
                        continue
                    row_ticker = row_sym.replace("NSE:", "").strip().upper()
                    if row_ticker != clean_sym and row_ticker != mapped_sym:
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
                                    "exchange": "NSE",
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
            logger.debug("TradingView NSE quote fallback triggered", symbol=clean_sym, error=str(exc))

        candles = self.fetch_historical_candles_sync(clean_sym, timeframe="5m", limit=5, timeout=timeout)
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
                    "exchange": "NSE",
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
                    "source": "GROWW_NSE_HISTORICAL_FALLBACK",
                    "source_state": DataSourceState.CACHED.value,
                },
            )
            self._raw_queue.append(raw_event)
            self.touch_event()
            return raw_event

        return None

        return None

    def fetch_historical_candles_sync(
        self,
        symbol: str,
        timeframe: str = "5m",
        limit: int = 240,
        timeout: float = 6.0,
    ) -> list[Candle]:
        """Synchronously fetch real NSE OHLCV candles from Groww / Moneycontrol APIs."""
        # Strict exchange separation: NSE provider must never fetch or substitute BSE requests
        clean_upper = symbol.strip().upper()
        if clean_upper.startswith("BSE:"):
            logger.warning("NSE provider rejected BSE historical candle request", symbol=symbol)
            return []

        resolved = SymbolResolver.resolve(symbol)
        if resolved and resolved.market != MarketType.NSE:
            logger.warning("NSE provider rejected non-NSE instrument", symbol=symbol, market=resolved.market)
            return []
        clean_sym = resolved.symbol if resolved else symbol.replace("NSE:", "").strip().upper()
        mapped_sym = SymbolResolver._historical_symbol_map.get(clean_sym)
        candidate_syms = [clean_sym]
        if mapped_sym and mapped_sym != clean_sym:
            candidate_syms.append(mapped_sym)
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

        for cand_sym in candidate_syms:
            encoded_sym = urllib.parse.quote(cand_sym)
            for range_str, interval_min in specs_to_try:
                url = (
                    f"https://groww.in/v1/api/charting_service/v2/chart/exchange/NSE/segment/CASH/"
                    f"{encoded_sym}/{range_str}?intervalInMinutes={interval_min}"
                )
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
                                            source_provider="GROWW_NSE",
                                            source_interval=timeframe,
                                            retrieved_at=now_utc,
                                            source_state=DataSourceState.CACHED,
                                        )
                                    )
                        if len(batch) >= 20:
                            self.touch_event()
                            if self.persist_history_cache:
                                _save_equity_cache(f"NSE:{clean_sym}:{timeframe}", batch)
                            return batch
                        elif len(batch) > len(candles):
                            candles = batch
                except Exception as exc:
                    logger.debug("Groww NSE candle fetch failed, trying backup", symbol=cand_sym, error=str(exc))

        if candles:
            self.touch_event()
            if self.persist_history_cache:
                _save_equity_cache(f"NSE:{clean_sym}:{timeframe}", candles)
            return candles
        encoded_sym = urllib.parse.quote(clean_sym)

        # Backup: Moneycontrol TechCharts API
        try:
            mc_res_map = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "60", "1d": "1D"}
            mc_res = mc_res_map.get(timeframe, "5")
            end_ts = int(datetime.now(UTC).timestamp())
            start_ts = end_ts - (86400 * 30 if mc_res != "1D" else 86400 * 365)
            mc_url = (
                f"https://priceapi.moneycontrol.com/techCharts/indianMarket/stock/history"
                f"?symbol={encoded_sym}&resolution={mc_res}&from={start_ts}&to={end_ts}&countback={limit}"
            )
            resp = client.get(mc_url, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("s") == "ok" and data.get("t"):
                    t_arr = data["t"]
                    o_arr = data["o"]
                    h_arr = data["h"]
                    l_arr = data["l"]
                    c_arr = data["c"]
                    v_arr = data.get("v", [0.0] * len(t_arr))
                    for i in range(max(0, len(t_arr) - limit), len(t_arr)):
                        ts = datetime.fromtimestamp(float(t_arr[i]), tz=UTC)
                        o_p = float(o_arr[i])
                        h_p = float(h_arr[i])
                        l_p = float(l_arr[i])
                        c_p = float(c_arr[i])
                        vol = float(v_arr[i]) if i < len(v_arr) and v_arr[i] is not None else 0.0
                        if o_p > 0 and c_p > 0:
                            is_closed = now_utc.timestamp() >= (ts.timestamp() + tf_seconds)
                            candles.append(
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
                                    source_provider="MONEYCONTROL_NSE",
                                    source_interval=timeframe,
                                    retrieved_at=now_utc,
                                    source_state=DataSourceState.CACHED,
                                )
                            )
                    if candles:
                        self.touch_event()
                        if self.persist_history_cache:
                            _save_equity_cache(f"NSE:{clean_sym}:{timeframe}", candles)
                        return candles
        except Exception as exc:
            logger.warning("NSE historical candle retrieval failed across all providers", symbol=clean_sym, error=str(exc))

        cached = _load_equity_cache(f"NSE:{clean_sym}:{timeframe}")
        if cached:
            self.touch_event()
            return cached[-limit:]

        return candles

    async def stream_raw_events(self) -> AsyncGenerator[RawMarketEvent, None]:
        """Stream real-time raw NSE ticks and market depth."""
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
        """Fetch real historical NSE candles (never generates synthetic prices)."""
        import asyncio

        return await asyncio.to_thread(
            self.fetch_historical_candles_sync,
            symbol=symbol,
            timeframe=timeframe,
            limit=240,
        )
