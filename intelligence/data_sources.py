"""Verified Multi-Source Market Intelligence Acquisition & Provenance Engine.

Integrates legitimate, officially documented public market-intelligence APIs into
isolated research storage (D:\\ant_neural_research\\intelligence\\) with strict
point-in-time `available_at_utc` publication-lag rules and zero fabricated data:

1. Crypto Order-Flow, Futures Funding & Live L2 Depth:
   - Historical Spot klines w/ Taker Buy Base/Quote Volume & Trade Count
     (https://data-api.binance.vision/api/v3/klines)
   - Historical Perpetual Futures klines & 8h Funding Rates
     (https://fapi.binance.com/fapi/v1/klines, /fapi/v1/fundingRate)
   - Live Derivatives Ratios (/futures/data/openInterestHist, takerlongshortRatio,
     globalLongShortAccountRatio)
   - Live Multi-Venue L2 Depth Snapshots (Binance Vision, Coinbase Level 2, Kraken Depth)
     feeding OrderBookL2 cleanly without fabricating historical L2 depth.

2. Macroeconomic & Cross-Market Series (Federal Reserve Bank of St. Louis FRED & ECB):
   - Daily Yields, Curve Spreads, Risk, Dollar, Commodities, Global Cross-Rates:
     DGS10, DGS2, T10Y2Y, T10YIE, DFF, VIXCLS, DTWEXBGS, DCOILWTICO,
     DEXINUS, NIKKEI225, DEXUSEU, DEXUSUK, DEXSZUS, DEXCAUS, DEXUSAL
   - Monthly Macro Series with strict publication-lag shifts (+35d/+45d):
     CPIAUCSL, UNRATE, FEDFUNDS
   - ECB Official Reference Exchange Rates (https://data-api.ecb.europa.eu)

3. Economic Calendar & Event Windows:
   - Live Economic Calendar JSON (https://nfs.faireconomy.media/ff_calendar_thisweek.json)
   - Deterministic Macro Release & Policy Step Schedule (NFP First-Friday 13:30 UTC,
     Observed Fed DFF Step Events) with causal elapsed/upcoming hour counters.

4. Timestamp-Aware Central-Bank & Market News Sentiment RSS:
   - Federal Reserve Monetary Press, ECB Press, FXStreet News, Cointelegraph RSS
   - Strict `published_at_utc <= prediction_timestamp_utc` point-in-time joins.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import time
from typing import Any, Callable
import xml.etree.ElementTree as ET

import httpx
import numpy as np
import pandas as pd

from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from data.orderbook.l2_book import OrderBookL2

logger = get_logger("intelligence_data_sources")

INTELLIGENCE_ROOT = resolve_default_research_root() / "intelligence"
DEFAULT_DATASETS_RAW_DIR = resolve_default_research_root() / "datasets" / "raw"
ORDERFLOW_DIR = INTELLIGENCE_ROOT / "orderflow"
MACRO_DIR = INTELLIGENCE_ROOT / "macro"
EVENTS_DIR = INTELLIGENCE_ROOT / "events"
NEWS_DIR = INTELLIGENCE_ROOT / "news"
ORDERBOOK_DIR = INTELLIGENCE_ROOT / "orderbook_snapshots"

DEFAULT_PUBLIC_CRYPTO_SYMBOLS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
DEFAULT_PUBLIC_FOREX_SYMBOLS: tuple[str, ...] = (
    "EURUSD",
    "GBPUSD",
    "AUDUSD",
    "EURCHF",
    "EURGBP",
    "USDCAD",
    "USDCHF",
    "USDJPY",
)
_TF_SECONDS: dict[str, int] = {
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

DATA_STATUS_VALUES: tuple[str, ...] = (
    "LIVE",
    "CACHED",
    "DELAYED",
    "STALE",
    "MARKET_CLOSED",
    "UNAVAILABLE",
)

_KRAKEN_CRYPTO_USDT_PAIRS: dict[str, str] = {
    "BTCUSDT": "XBTUSDT",
    "ETHUSDT": "ETHUSDT",
    "SOLUSDT": "SOLUSDT",
}
_KRAKEN_INTERVAL_MINUTES: dict[str, int] = {
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "4h": 240,
    "1d": 1440,
}


def _is_fx_market_closed(now_utc: datetime | None = None) -> bool:
    """Return True during interbank spot FX weekend closure (Fri >=22:00 UTC .. Sun <21:00 UTC)."""
    dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
    dw, hr = dt.weekday(), dt.hour
    return bool((dw == 5) or (dw == 4 and hr >= 22) or (dw == 6 and hr < 21))


def _good_friday_date(year: int) -> tuple[int, int]:
    """Return (month, day) of Good Friday for a Gregorian year (Meeus/Jones/Butcher)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    gf = datetime(year, month, day, tzinfo=UTC) - timedelta(days=2)
    return (gf.month, gf.day)


def _is_known_fx_holiday(dt: datetime) -> bool:
    """True for major global interbank FX settlement holidays (Jan 1, Good Friday, Dec 25, Dec 26)."""
    d = dt.astimezone(UTC)
    md = (d.month, d.day)
    if md in ((1, 1), (12, 25), (12, 26)):
        return True
    return md == _good_friday_date(d.year)


def _gap_windows_are_only_fx_holidays_or_closed(gap_windows: list[dict[str, Any]], timeframe: str) -> bool:
    """Check whether all remaining FX gap windows fall strictly on weekends or major holidays."""
    if not gap_windows:
        return False
    tf_clean = str(timeframe or "1d").strip().lower()
    tf_sec = _TF_SECONDS.get(tf_clean, 86400)
    for win in gap_windows:
        start_raw = win.get("expected_start_utc")
        end_raw = win.get("expected_end_utc")
        if not start_raw or not end_raw:
            return False
        try:
            cur = pd.to_datetime(start_raw, utc=True).to_pydatetime()
            end_dt = pd.to_datetime(end_raw, utc=True).to_pydatetime()
        except Exception:
            return False
        steps = 0
        while cur <= end_dt:
            steps += 1
            if steps > 400:
                return False
            if tf_clean == "1d":
                if cur.weekday() < 5 and not _is_known_fx_holiday(cur):
                    return False
            else:
                if not _is_fx_market_closed(cur) and not _is_known_fx_holiday(cur):
                    return False
            cur += timedelta(seconds=tf_sec)
    return True


def _compute_provider_reliability_score(
    *,
    data_status: str,
    age_sec: float | None,
    has_observed_data: bool,
    failover_count: int = 0,
    rate_limit_hits: int = 0,
    missing_intervals: int = 0,
    consecutive_failures: int = 0,
) -> tuple[float, dict[str, float]]:
    """Compute transparent 0.0-100.0 provider reliability score strictly from real telemetry."""
    if not has_observed_data:
        return 0.0, {"base": 0.0, "freshness": 0.0, "gaps": 0.0, "failovers": 0.0, "rate_limits": 0.0, "failures": 0.0}
    if data_status == "UNAVAILABLE":
        return 0.0, {"base": 0.0, "freshness": 0.0, "gaps": 0.0, "failovers": 0.0, "rate_limits": 0.0, "failures": 0.0}

    fresh_pen = 0.0
    if data_status == "LIVE":
        fresh_pen = 0.0
    elif data_status == "CACHED":
        fresh_pen = 5.0
    elif data_status == "DELAYED":
        fresh_pen = 15.0
    elif data_status == "MARKET_CLOSED":
        fresh_pen = 10.0
        if age_sec is not None and age_sec > 72.0 * 3600.0:
            fresh_pen += 25.0
    elif data_status == "STALE":
        fresh_pen = 45.0 if (age_sec is not None and age_sec > 7.0 * 86400.0) else 35.0
    else:
        fresh_pen = 60.0

    gap_pen = min(25.0, float(max(0, missing_intervals)) * 1.5)
    failover_pen = min(15.0, float(max(0, failover_count)) * 5.0)
    rl_pen = min(15.0, float(max(0, rate_limit_hits)) * 3.0)
    fail_pen = min(20.0, float(max(0, consecutive_failures)) * 10.0)
    score = max(0.0, min(100.0, 100.0 - fresh_pen - gap_pen - failover_pen - rl_pen - fail_pen))
    return round(score, 1), {
        "base": 100.0,
        "freshness": -round(fresh_pen, 1),
        "gaps": -round(gap_pen, 1),
        "failovers": -round(failover_pen, 1),
        "rate_limits": -round(rl_pen, 1),
        "failures": -round(fail_pen, 1),
    }


def _classify_unrecoverable_reason(
    *,
    gaps_remaining: int,
    prefix: str,
    timeframe: str,
    remaining_gap_windows: list[dict[str, Any]],
    rate_limited: bool = False,
    last_error: str | None = None,
    error_class: str | None = None,
    excluded_isolated: bool = False,
) -> str | None:
    """Classify why missing intervals could not be recovered (honest operational label)."""
    if excluded_isolated:
        return "EXCLUDED_ISOLATED_SOURCE"
    if int(gaps_remaining) <= 0:
        return None
    if rate_limited or (error_class in ("RATE_LIMIT_429", "TIMEOUT", "NETWORK_ERROR", "HTTP_5XX")):
        return "OFFLINE_OR_RATE_LIMITED"
    if prefix == "FX" and _gap_windows_are_only_fx_holidays_or_closed(remaining_gap_windows, timeframe):
        return "FX_HOLIDAY_OR_CLOSED_SESSION"
    if last_error:
        return "OFFLINE_OR_RATE_LIMITED"
    return "PROVIDER_NO_DATA_FOR_WINDOW"


def _resolve_raw_dir_for_intelligence(
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> Path:
    """Resolve raw OHLCV parquet root without escaping an explicit isolated intelligence_root."""
    if datasets_raw_dir is not None and str(datasets_raw_dir).strip():
        return Path(datasets_raw_dir)
    env_dir = os.environ.get("JARVIS_EXTERNAL_RAW_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if intelligence_root is not None and str(intelligence_root).strip():
        return Path(intelligence_root).parent / "datasets" / "raw"
    return get_datasets_raw_dir()


def _classify_data_status(
    age_sec: float | None,
    *,
    is_fx: bool = False,
    market_closed: bool = False,
    is_cached: bool = False,
    is_proxy_or_ref: bool = False,
    tf_sec: int | None = None,
) -> str:
    """Classify truthful feed status ∈ LIVE|CACHED|DELAYED|STALE|MARKET_CLOSED|UNAVAILABLE."""
    if is_fx and market_closed:
        return "MARKET_CLOSED"
    if age_sec is None or not math.isfinite(age_sec):
        return "UNAVAILABLE"
    age = max(0.0, float(age_sec))
    if is_proxy_or_ref:
        stale_thresh = max(7200.0, float(tf_sec) * 24.0) if tf_sec else 7200.0
        return "STALE" if age > stale_thresh else "DELAYED"
    if is_cached:
        cached_thresh = max(1800.0, float(tf_sec) * 3.0) if tf_sec else 1800.0
        delayed_thresh = max(7200.0, float(tf_sec) * 12.0) if tf_sec else 7200.0
        if age <= cached_thresh:
            return "CACHED"
        if age <= delayed_thresh:
            return "DELAYED"
        return "STALE"
    if tf_sec is not None:
        if age <= float(tf_sec) * 2.5:
            return "LIVE"
        if age <= float(tf_sec) * 6.0:
            return "CACHED"
        if age <= max(7200.0, float(tf_sec) * 24.0):
            return "DELAYED"
        return "STALE"
    if age <= 600.0:
        return "LIVE"
    if age <= 1800.0:
        return "CACHED"
    if age <= 7200.0:
        return "DELAYED"
    return "STALE"


def _record_failover_event(
    event: dict[str, Any],
    *,
    intelligence_root: Path | str | None = None,
    allow_default_root: bool = True,
) -> None:
    """Persist provider failover telemetry cleanly without breaking primary acquisition flow."""
    if intelligence_root is None and not allow_default_root:
        return
    try:
        root = get_intelligence_root(intelligence_root)
        path = root / "orderbook_snapshots" / "provider_failover_events.jsonl"
        assert_isolated_storage_write(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"timestamp_utc": datetime.now(UTC).isoformat(), **event}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception as exc:
        logger.debug("Failover event write skipped", error=str(exc))


def _tail_jsonl(path: Path, max_lines: int = 200) -> list[dict[str, Any]]:
    """Read up to the last max_lines valid JSON objects from a JSONL file (strictly read-only)."""
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-max_lines:]
        for line in lines:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
    except Exception:
        return []
    return out


def get_intelligence_root(intelligence_root: Path | str | None = None) -> Path:
    """Resolve isolated intelligence root dynamically (honors test/sandbox storage overrides)."""
    if intelligence_root is not None and str(intelligence_root).strip():
        return Path(intelligence_root)
    env_dir = os.environ.get("JARVIS_EXTERNAL_INTELLIGENCE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "intelligence"
    res_dir = get_research_dir()
    if res_dir is not None:
        return res_dir / "intelligence"
    return INTELLIGENCE_ROOT


def get_datasets_raw_dir(datasets_raw_dir: Path | str | None = None) -> Path:
    """Resolve external raw OHLCV parquet root dynamically without touching Quotex stores."""
    if datasets_raw_dir is not None and str(datasets_raw_dir).strip():
        return Path(datasets_raw_dir)
    env_dir = os.environ.get("JARVIS_EXTERNAL_RAW_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "datasets" / "raw"
    res_dir = get_research_dir()
    if res_dir is not None:
        return res_dir / "datasets" / "raw"
    return DEFAULT_DATASETS_RAW_DIR


def _ensure_dirs(intelligence_root: Path | str | None = None) -> Path:
    root = get_intelligence_root(intelligence_root)
    for sub in ("", "orderflow", "macro", "events", "news", "orderbook_snapshots", "external_research"):
        target = root / sub if sub else root
        assert_isolated_storage_write(target)
        target.mkdir(parents=True, exist_ok=True)
    return root


def _atomic_write_json(path: Path, payload: Any) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _atomic_write_parquet(path: Path, df: pd.DataFrame) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.parquet")
    assert_isolated_storage_write(tmp)
    df.to_parquet(tmp, index=False, engine="pyarrow")
    tmp.replace(path)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_and_normalize_ohlcv(
    df: pd.DataFrame,
    timeframe: str,
    *,
    now_utc: datetime | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Enforce UTC timestamps, closed bars, OHLC invariants, deduplication & gap metrics."""
    if df is None or df.empty:
        return pd.DataFrame(), {"valid_rows": 0, "dropped_invalid": 0, "dropped_unclosed": 0, "gap_count": 0}
    tf_clean = str(timeframe or "1h").strip().lower()
    tf_sec = _TF_SECONDS.get(tf_clean, 3600)
    ref_now = now_utc or datetime.now(UTC)
    cutoff_open = ref_now - timedelta(seconds=tf_sec)

    work = df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
    n_init = len(work)
    work = work.dropna(subset=["timestamp", "open", "high", "low", "close"])
    for col in ("open", "high", "low", "close"):
        work[col] = pd.to_numeric(work[col], errors="coerce")
    if "volume" in work.columns:
        work["volume"] = pd.to_numeric(work["volume"], errors="coerce")

    ohlc_ok = (
        work["open"].gt(0.0)
        & work["high"].gt(0.0)
        & work["low"].gt(0.0)
        & work["close"].gt(0.0)
        & (work["high"] >= work[["open", "close"]].max(axis=1) - 1e-12)
        & (work["low"] <= work[["open", "close"]].min(axis=1) + 1e-12)
        & (work["high"] >= work["low"])
    )
    dropped_invalid = int((~ohlc_ok).sum()) + int(n_init - len(work))
    work = work[ohlc_ok].copy()

    closed_mask = work["timestamp"] <= cutoff_open
    dropped_unclosed = int((~closed_mask).sum())
    work = work[closed_mask].copy()

    work = work.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
    gap_count = 0
    if len(work) >= 2:
        diffs = work["timestamp"].diff().dropna().dt.total_seconds()
        # Allow weekend closures for 1h/15m FX (>40h weekend gap logged separately from normal missing intervals)
        if tf_clean in ("5m", "15m", "30m", "1h", "4h"):
            gap_count = int(((diffs > tf_sec * 1.5) & (diffs < 36 * 3600)).sum())
        else:
            gap_count = int((diffs > tf_sec * 3.5).sum())

    return work, {
        "valid_rows": int(len(work)),
        "dropped_invalid": dropped_invalid,
        "dropped_unclosed": dropped_unclosed,
        "gap_count": gap_count,
    }

FRED_DAILY_SERIES: dict[str, str] = {
    "DGS10": "10Y US Treasury Yield (%)",
    "DGS2": "2Y US Treasury Yield (%)",
    "T10Y2Y": "10Y-2Y Treasury Yield Curve Spread (%)",
    "T10YIE": "10Y Breakeven Inflation Rate (%)",
    "DFF": "Effective Federal Funds Rate Daily (%)",
    "VIXCLS": "CBOE VIX Volatility Index Close",
    "DTWEXBGS": "Nominal Broad US Dollar Index (DXY Proxy)",
    "DCOILWTICO": "WTI Crude Oil Spot Price (USD/bbl)",
    "DEXINUS": "Indian Rupees to 1 US Dollar Spot",
    "NIKKEI225": "Nikkei 225 Stock Average Index",
    "DEXUSEU": "US Dollars to 1 Euro Spot",
    "DEXUSUK": "US Dollars to 1 UK Pound Spot",
    "DEXSZUS": "Swiss Francs to 1 US Dollar Spot",
    "DEXCAUS": "Canadian Dollars to 1 US Dollar Spot",
    "DEXUSAL": "US Dollars to 1 Australian Dollar Spot",
}

FRED_MONTHLY_SERIES: dict[str, tuple[str, int]] = {
    "CPIAUCSL": ("US CPI All Urban Consumers (SA)", 45),
    "UNRATE": ("US Unemployment Rate (%)", 45),
    "FEDFUNDS": ("Effective Federal Funds Monthly (%)", 35),
}

RSS_FEEDS: dict[str, tuple[str, str]] = {
    "FED_MONETARY": ("https://www.federalreserve.gov/feeds/press_monetary.xml", "MACRO_USD"),
    "ECB_PRESS": ("https://www.ecb.europa.eu/rss/press.html", "MACRO_EUR"),
    "FXSTREET_NEWS": ("https://www.fxstreet.com/rss/news", "FOREX"),
    "COINTELEGRAPH": ("https://cointelegraph.com/rss", "CRYPTO"),
}

_BULLISH_RISK_ON_LEXICON = {
    "cut", "cuts", "easing", "dovish", "stimulus", "inflow", "inflows", "etf", "approval",
    "rally", "surge", "breakout", "growth", "expansion", "beat", "beats", "strong", "optimism",
    "recovery", "upgrade", "profit", "dividend", "adoption", "institutional", "accumulation",
}
_BEARISH_RISK_OFF_LEXICON = {
    "hike", "hikes", "hawkish", "tightening", "inflation", "recession", "default", "downgrade",
    "outflow", "outflows", "liquidation", "hack", "exploit", "crash", "plunge", "risk-off",
    "slump", "miss", "misses", "contraction", "war", "tariff", "sanction", "ban", "warning",
}
_HAWKISH_TERMS = {"hike", "hikes", "hawkish", "tightening", "restrictive", "inflation", "overheating"}
_DOVISH_TERMS = {"cut", "cuts", "dovish", "easing", "accommodative", "disinflation", "pause"}


def _classify_http_error(exc_or_status: Exception | int | None) -> str:
    """Classify HTTP/network/timeout/rate-limit errors into explicit operational categories."""
    if isinstance(exc_or_status, int):
        if exc_or_status == 429:
            return "RATE_LIMIT_429"
        if exc_or_status >= 500:
            return "HTTP_5XX"
        if exc_or_status >= 400:
            return "HTTP_4XX"
        return "UNKNOWN_ERROR"
    if isinstance(exc_or_status, httpx.HTTPStatusError):
        code = exc_or_status.response.status_code if exc_or_status.response is not None else None
        if code == 429:
            return "RATE_LIMIT_429"
        if code is not None and code >= 500:
            return "HTTP_5XX"
        if code is not None and code >= 400:
            return "HTTP_4XX"
        return "HTTP_ERROR"
    if isinstance(exc_or_status, (httpx.TimeoutException, TimeoutError)):
        return "TIMEOUT"
    if isinstance(exc_or_status, (httpx.NetworkError, httpx.TransportError, ConnectionError, OSError)):
        return "NETWORK_ERROR"
    if isinstance(exc_or_status, ValueError):
        return "INVALID_JSON"
    msg = str(exc_or_status or "").lower()
    if "429" in msg or "rate limit" in msg or "too many requests" in msg:
        return "RATE_LIMIT_429"
    if "timeout" in msg or "timed out" in msg:
        return "TIMEOUT"
    if "connection" in msg or "network" in msg or "dns" in msg or "name or service" in msg:
        return "NETWORK_ERROR"
    return "UNKNOWN_ERROR"


def _parse_retry_after_seconds(headers: Any, *, max_wait_s: float = 15.0) -> float | None:
    """Parse HTTP Retry-After header (numeric delta-seconds or HTTP-date), capped safely."""
    if headers is None:
        return None
    raw = None
    try:
        raw = headers.get("retry-after")
        if raw is None:
            raw = headers.get("Retry-After")
    except Exception:
        return None
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        secs = float(text)
        if math.isfinite(secs):
            return max(0.0, min(float(max_wait_s), secs))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        secs = (dt.astimezone(UTC) - datetime.now(UTC)).total_seconds()
        return max(0.0, min(float(max_wait_s), secs))
    except Exception:
        return None


def _compute_backoff_seconds(
    attempt_idx: int,
    *,
    base_backoff_s: float = 0.4,
    max_backoff_s: float = 8.0,
    jitter_ratio: float = 0.25,
    rand_fn: Callable[[], float] = random.random,
) -> float:
    """Compute bounded jittered exponential backoff delay in seconds (attempt_idx >= 1)."""
    raw_exp = min(float(max_backoff_s), float(base_backoff_s) * (2 ** max(0, int(attempt_idx) - 1)))
    jitter_mult = 1.0 + (float(rand_fn()) * 2.0 - 1.0) * max(0.0, float(jitter_ratio))
    return round(max(0.0, min(float(max_backoff_s), raw_exp * jitter_mult)), 4)


def _http_client() -> httpx.Client:
    return httpx.Client(timeout=12.0, headers={"User-Agent": "Mozilla/5.0 JARVIS-Quant-Research/2.0"})


def _get_with_retry(
    client: httpx.Client,
    url: str,
    retries: int = 3,
    *,
    base_backoff_s: float = 0.4,
    max_backoff_s: float = 8.0,
    jitter_ratio: float = 0.25,
    max_retry_after_s: float = 15.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[], float] = random.random,
) -> httpx.Response:
    """HTTP GET with bounded jittered exponential backoff and HTTP 429 Retry-After support."""
    max_attempts = max(1, int(retries))
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(url)
            status_code = int(getattr(resp, "status_code", 200))
            if status_code == 429:
                ra = _parse_retry_after_seconds(getattr(resp, "headers", None), max_wait_s=max_retry_after_s)
                resp.raise_for_status()
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            err_cls = _classify_http_error(exc)
            if attempt >= max_attempts or err_cls == "HTTP_4XX":
                break
            wait_s: float | None = None
            if err_cls == "RATE_LIMIT_429" and isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                wait_s = _parse_retry_after_seconds(exc.response.headers, max_wait_s=max_retry_after_s)
            if wait_s is None:
                wait_s = _compute_backoff_seconds(
                    attempt,
                    base_backoff_s=base_backoff_s,
                    max_backoff_s=max_backoff_s,
                    jitter_ratio=jitter_ratio,
                    rand_fn=rand_fn,
                )
            sleep_fn(wait_s)
    assert last_exc is not None
    raise last_exc


def _fetch_json_with_retry(
    client: httpx.Client,
    url: str,
    *,
    max_attempts: int = 3,
    base_backoff_s: float = 0.4,
    max_backoff_s: float = 8.0,
    jitter_ratio: float = 0.25,
    max_retry_after_s: float = 15.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[], float] = random.random,
) -> tuple[Any | None, dict[str, Any]]:
    """Fetch JSON with bounded jittered exponential backoff, Retry-After honor & error classification.

    Returns ``(payload_or_none, metadata_dict)`` without silently swallowing failure details.
    """
    t0 = time.perf_counter()
    attempts_limit = max(1, int(max_attempts))
    attempts = 0
    last_error: str | None = None
    error_class: str | None = None
    status_code: int | None = None
    rate_limited = False
    retry_after_honored_s: float | None = None
    backoff_waits_s: list[float] = []

    for attempt in range(1, attempts_limit + 1):
        attempts = attempt
        try:
            resp = client.get(url)
            status_code = int(getattr(resp, "status_code", 200))
            if status_code == 429:
                rate_limited = True
                ra_s = _parse_retry_after_seconds(getattr(resp, "headers", None), max_wait_s=max_retry_after_s)
                if ra_s is not None:
                    retry_after_honored_s = ra_s
                error_class = "RATE_LIMIT_429"
                last_error = f"HTTPStatusError: 429 Too Many Requests ({url})"
                if attempt < attempts_limit:
                    wait_s = ra_s if ra_s is not None else _compute_backoff_seconds(
                        attempt,
                        base_backoff_s=base_backoff_s,
                        max_backoff_s=max_backoff_s,
                        jitter_ratio=jitter_ratio,
                        rand_fn=rand_fn,
                    )
                    backoff_waits_s.append(round(float(wait_s), 4))
                    sleep_fn(wait_s)
                    continue
                break
            resp.raise_for_status()
            payload = resp.json()
            return payload, {
                "ok": True,
                "url": url,
                "attempts": attempts,
                "status_code": status_code,
                "error_class": None,
                "last_error": None,
                "rate_limited": rate_limited,
                "retry_after_honored_s": retry_after_honored_s,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "backoff_waits_s": backoff_waits_s,
            }
        except Exception as exc:
            error_class = _classify_http_error(exc)
            if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                status_code = int(exc.response.status_code)
            if error_class == "RATE_LIMIT_429":
                rate_limited = True
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt >= attempts_limit or error_class in ("HTTP_4XX", "INVALID_JSON"):
                break
            wait_s: float | None = None
            if error_class == "RATE_LIMIT_429" and isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                wait_s = _parse_retry_after_seconds(exc.response.headers, max_wait_s=max_retry_after_s)
                if wait_s is not None:
                    retry_after_honored_s = wait_s
            if wait_s is None:
                wait_s = _compute_backoff_seconds(
                    attempt,
                    base_backoff_s=base_backoff_s,
                    max_backoff_s=max_backoff_s,
                    jitter_ratio=jitter_ratio,
                    rand_fn=rand_fn,
                )
            backoff_waits_s.append(round(float(wait_s), 4))
            sleep_fn(wait_s)

    logger.debug(
        "HTTP JSON fetch failed after bounded retries",
        url=url,
        attempts=attempts,
        error_class=error_class,
        rate_limited=rate_limited,
        last_error=last_error,
    )
    return None, {
        "ok": False,
        "url": url,
        "attempts": attempts,
        "status_code": status_code,
        "error_class": error_class or "UNKNOWN_ERROR",
        "last_error": last_error,
        "rate_limited": rate_limited,
        "retry_after_honored_s": retry_after_honored_s,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "backoff_waits_s": backoff_waits_s,
    }


def detect_missing_intervals(
    df: pd.DataFrame | None,
    timeframe: str,
    *,
    asset_class: str | None = None,
    max_windows: int = 20,
) -> dict[str, Any]:
    """Normalize UTC timestamps, deduplicate strictly, and detect missing OHLCV intervals.

    When ``asset_class`` indicates FX (``FX`` / ``FOREX`` / ``EXTERNAL_FOREX``), interbank
    weekend closures (Fri >=22:00 UTC through Sun <21:00 UTC, or Sat/Sun for ``1d``) are
    reported in ``weekend_closure_gaps_skipped`` rather than counted as missing data outages.
    When ``asset_class`` is None or Crypto, intervals are evaluated on a strict 24/7 schedule.
    """
    tf_clean = str(timeframe or "1h").strip().lower()
    tf_sec = _TF_SECONDS.get(tf_clean, 3600)
    ac_norm = str(asset_class or "").strip().upper()
    is_fx = ac_norm in ("FX", "FOREX", "EXTERNAL_FOREX")

    base_empty: dict[str, Any] = {
        "status": "EMPTY",
        "timeframe": tf_clean,
        "asset_class": ac_norm or "GENERIC_24X7",
        "interval_seconds": tf_sec,
        "input_rows": 0,
        "valid_rows": 0,
        "invalid_timestamps_dropped": 0,
        "duplicates_dropped": 0,
        "start_utc": None,
        "end_utc": None,
        "missing_interval_count": 0,
        "missing_bars_total": 0,
        "weekend_closure_gaps_skipped": 0,
        "gap_windows": [],
        "gap_windows_truncated": False,
    }
    if df is None or df.empty:
        return base_empty
    if "timestamp" not in df.columns:
        base_empty["status"] = "INVALID_SCHEMA"
        base_empty["input_rows"] = int(len(df))
        return base_empty

    ts_raw = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    input_rows = int(len(ts_raw))
    invalid_ts = int(ts_raw.isna().sum())
    ts_valid = ts_raw.dropna()
    if ts_valid.empty:
        base_empty["input_rows"] = input_rows
        base_empty["invalid_timestamps_dropped"] = invalid_ts
        return base_empty

    before_dedup = int(len(ts_valid))
    ts_sorted = ts_valid.sort_values().drop_duplicates(keep="last").reset_index(drop=True)
    duplicates_dropped = before_dedup - int(len(ts_sorted))

    gap_windows: list[dict[str, Any]] = []
    missing_interval_count = 0
    missing_bars_total = 0
    weekend_skipped = 0
    cap = max(1, int(max_windows))

    def _count_fx_open_missing_bars(prev_dt: datetime, cur_dt: datetime) -> tuple[int, bool]:
        """Count missing bar slots occurring during open interbank FX hours."""
        diff_s = (cur_dt - prev_dt).total_seconds()
        raw_missing = max(0, int(math.floor(diff_s / tf_sec + 1e-6)) - 1)
        if raw_missing <= 0:
            return 0, False
        if tf_clean == "1d":
            open_days = 0
            step = prev_dt + timedelta(days=1)
            if raw_missing <= 400:
                while step < cur_dt - timedelta(seconds=tf_sec * 0.5):
                    if step.weekday() < 5:
                        open_days += 1
                    step += timedelta(days=1)
                return open_days, open_days == 0
            # Fast estimate for very large multi-year daily gaps
            est_open = max(0, int(round(raw_missing * (5.0 / 7.0))))
            return est_open, est_open == 0
        if raw_missing <= 720:
            open_slots = 0
            step = prev_dt + timedelta(seconds=tf_sec)
            cutoff = cur_dt - timedelta(seconds=tf_sec * 0.5)
            while step < cutoff:
                if not _is_fx_market_closed(step):
                    open_slots += 1
                step += timedelta(seconds=tf_sec)
            return open_slots, open_slots == 0
        # For huge intraday spans (>720 bars), approximate subtracting 47h/168h weekend closure
        est_open = max(1, int(round(raw_missing * (121.0 / 168.0))))
        return est_open, False

    if len(ts_sorted) >= 2:
        diffs_s = ts_sorted.diff().dt.total_seconds().to_numpy()
        for idx in range(1, len(ts_sorted)):
            diff_s = float(diffs_s[idx])
            if not math.isfinite(diff_s) or diff_s <= tf_sec * 1.5:
                continue
            prev_dt = ts_sorted.iloc[idx - 1].to_pydatetime()
            cur_dt = ts_sorted.iloc[idx].to_pydatetime()
            if is_fx:
                miss_bars, pure_weekend = _count_fx_open_missing_bars(prev_dt, cur_dt)
                if pure_weekend or miss_bars <= 0:
                    weekend_skipped += 1
                    continue
            else:
                miss_bars = max(1, int(math.floor(diff_s / tf_sec + 1e-6)) - 1)
            missing_interval_count += 1
            missing_bars_total += int(miss_bars)
            if len(gap_windows) < cap:
                gap_windows.append({
                    "after_utc": prev_dt.isoformat(),
                    "before_utc": cur_dt.isoformat(),
                    "expected_start_utc": (prev_dt + timedelta(seconds=tf_sec)).isoformat(),
                    "expected_end_utc": (cur_dt - timedelta(seconds=tf_sec)).isoformat(),
                    "gap_seconds": round(diff_s, 1),
                    "missing_bars": int(miss_bars),
                })

    return {
        "status": "GAPS_DETECTED" if missing_interval_count > 0 else "OK",
        "timeframe": tf_clean,
        "asset_class": ac_norm or "GENERIC_24X7",
        "interval_seconds": tf_sec,
        "input_rows": input_rows,
        "valid_rows": int(len(ts_sorted)),
        "invalid_timestamps_dropped": invalid_ts,
        "duplicates_dropped": duplicates_dropped,
        "start_utc": ts_sorted.iloc[0].isoformat(),
        "end_utc": ts_sorted.iloc[-1].isoformat(),
        "missing_interval_count": missing_interval_count,
        "missing_bars_total": missing_bars_total,
        "weekend_closure_gaps_skipped": weekend_skipped,
        "gap_windows": gap_windows,
        "gap_windows_truncated": missing_interval_count > cap,
    }


def _merge_preserving_existing_rows(existing_df: pd.DataFrame, new_df: pd.DataFrame) -> pd.DataFrame:
    """Strictly deduplicate on UTC timestamp, keeping existing richer rows over new backfill rows."""
    if existing_df is None or existing_df.empty:
        out = new_df.copy()
        out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
        return out.dropna(subset=["timestamp"]).sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
    if new_df is None or new_df.empty:
        out = existing_df.copy()
        out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
        return out.dropna(subset=["timestamp"]).sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    ex = existing_df.copy()
    nw = new_df.copy()
    ex["timestamp"] = pd.to_datetime(ex["timestamp"], utc=True, errors="coerce")
    nw["timestamp"] = pd.to_datetime(nw["timestamp"], utc=True, errors="coerce")
    ex = ex.dropna(subset=["timestamp"]).drop_duplicates("timestamp", keep="last")
    nw = nw.dropna(subset=["timestamp"]).drop_duplicates("timestamp", keep="last")
    existing_ts = set(ex["timestamp"].tolist())
    only_missing = nw[~nw["timestamp"].isin(existing_ts)].copy()
    if only_missing.empty:
        return ex.sort_values("timestamp").reset_index(drop=True)
    merged = pd.concat([ex, only_missing], ignore_index=True)
    return merged.sort_values("timestamp").drop_duplicates("timestamp", keep="first").reset_index(drop=True)


def _fetch_crypto_klines_with_failover(
    client: httpx.Client,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    *,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[], float] = random.random,
    now_utc: datetime | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fetch crypto klines from primary BINANCE_VISION with explicit KRAKEN_PUBLIC_OHLC failover.

    Secondary Kraken OHLC provides genuine public OHLCV bars only; Binance-specific
    taker-buy/quote-volume fields are explicitly left NaN (never fabricated).
    """
    clean_sym = symbol.replace("CRYPTO:", "").strip().upper()
    tf_clean = str(timeframe or "1h").strip().lower()
    tf_sec = _TF_SECONDS.get(tf_clean, 3600)
    tf_ms = tf_sec * 1000
    ref_now = now_utc or datetime.now(UTC)

    total_attempts = 0
    rate_limited_any = False
    primary_err: str | None = None
    primary_err_class: str | None = None
    spot_rows: list[list[Any]] = []
    cur_ms = int(start_ms)

    while cur_ms <= end_ms:
        url = f"https://data-api.binance.vision/api/v3/klines?symbol={clean_sym}&interval={tf_clean}&limit=1000&startTime={cur_ms}&endTime={end_ms}"
        payload, meta = _fetch_json_with_retry(
            client,
            url,
            max_attempts=max_attempts,
            sleep_fn=sleep_fn,
            rand_fn=rand_fn,
        )
        total_attempts += int(meta.get("attempts", 1))
        rate_limited_any = rate_limited_any or bool(meta.get("rate_limited", False))
        if not meta.get("ok"):
            primary_err = meta.get("last_error")
            primary_err_class = meta.get("error_class")
            break
        if not isinstance(payload, list) or not payload:
            break
        spot_rows.extend(payload)
        last_open = int(payload[-1][0])
        if len(payload) < 1000 or last_open <= cur_ms:
            break
        cur_ms = last_open + tf_ms
        sleep_fn(0.05)

    if spot_rows:
        df_bin = pd.DataFrame(
            [
                {
                    "timestamp": datetime.fromtimestamp(int(r[0]) / 1000.0, tz=UTC),
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]),
                    "close_time_ms": int(r[6]),
                    "quote_volume": float(r[7]),
                    "num_trades": int(r[8]),
                    "taker_buy_base": float(r[9]),
                    "taker_buy_quote": float(r[10]),
                }
                for r in spot_rows
                if isinstance(r, (list, tuple)) and len(r) >= 11
            ]
        )
        df_bin, q_stats = _validate_and_normalize_ohlcv(df_bin, tf_clean, now_utc=ref_now)
        if not df_bin.empty:
            age_s = max(0.0, (ref_now - df_bin["timestamp"].max().to_pydatetime()).total_seconds())
            d_status = _classify_data_status(age_s, tf_sec=tf_sec)
            return df_bin, {
                "provider_used": "BINANCE_VISION_SPOT",
                "primary_provider": "BINANCE_VISION_SPOT",
                "failover_used": False,
                "attempts": total_attempts,
                "last_error": primary_err,
                "error_class": primary_err_class,
                "rate_limited": rate_limited_any,
                "data_status": d_status,
                "orderflow_fields_available": True,
                "validation": q_stats,
            }

    # Explicit secondary failover only when primary failed (not on empty up-to-date window).
    k_pair = _KRAKEN_CRYPTO_USDT_PAIRS.get(clean_sym)
    k_mins = _KRAKEN_INTERVAL_MINUTES.get(tf_clean)
    if primary_err is not None and k_pair and k_mins:
        since_sec = max(0, int(start_ms // 1000) - tf_sec)
        k_url = f"https://api.kraken.com/0/public/OHLC?pair={k_pair}&interval={k_mins}&since={since_sec}"
        k_payload, k_meta = _fetch_json_with_retry(
            client,
            k_url,
            max_attempts=2,
            sleep_fn=sleep_fn,
            rand_fn=rand_fn,
        )
        total_attempts += int(k_meta.get("attempts", 1))
        rate_limited_any = rate_limited_any or bool(k_meta.get("rate_limited", False))
        last_err = k_meta.get("last_error") or primary_err
        last_err_cls = k_meta.get("error_class") or primary_err_class

        if k_meta.get("ok") and isinstance(k_payload, dict):
            k_errors = k_payload.get("error") or []
            if k_errors:
                last_err = f"KrakenAPIError: {k_errors}"
                last_err_cls = "RATE_LIMIT_429" if "rate limit" in str(k_errors).lower() else "API_ERROR"
                rate_limited_any = rate_limited_any or (last_err_cls == "RATE_LIMIT_429")
            else:
                res_map = k_payload.get("result") or {}
                k_rows = next((v for k, v in res_map.items() if k != "last" and isinstance(v, list)), [])
                parsed_k: list[dict[str, Any]] = []
                for r in k_rows:
                    if not isinstance(r, (list, tuple)) or len(r) < 8:
                        continue
                    ts_ms = int(float(r[0]) * 1000.0)
                    if ts_ms < start_ms or ts_ms > end_ms:
                        continue
                    parsed_k.append({
                        "timestamp": datetime.fromtimestamp(float(r[0]), tz=UTC),
                        "open": float(r[1]),
                        "high": float(r[2]),
                        "low": float(r[3]),
                        "close": float(r[4]),
                        "volume": float(r[6]),
                        "close_time_ms": ts_ms + tf_ms - 1,
                        "quote_volume": np.nan,
                        "num_trades": float(r[7]) if r[7] is not None else np.nan,
                        "taker_buy_base": np.nan,
                        "taker_buy_quote": np.nan,
                    })
                if parsed_k:
                    df_k, q_stats = _validate_and_normalize_ohlcv(pd.DataFrame(parsed_k), tf_clean, now_utc=ref_now)
                    if not df_k.empty:
                        age_s = max(0.0, (ref_now - df_k["timestamp"].max().to_pydatetime()).total_seconds())
                        # Secondary OHLC lacks Binance taker-buy orderflow, so label DELAYED (never LIVE).
                        d_status = _classify_data_status(age_s, is_proxy_or_ref=True, tf_sec=tf_sec)
                        return df_k, {
                            "provider_used": "KRAKEN_PUBLIC_OHLC",
                            "primary_provider": "BINANCE_VISION_SPOT",
                            "failover_used": True,
                            "attempts": total_attempts,
                            "last_error": primary_err,
                            "error_class": primary_err_class,
                            "rate_limited": rate_limited_any,
                            "data_status": d_status,
                            "orderflow_fields_available": False,
                            "validation": q_stats,
                        }
        return pd.DataFrame(), {
            "provider_used": "NONE",
            "primary_provider": "BINANCE_VISION_SPOT",
            "failover_used": True,
            "attempts": total_attempts,
            "last_error": last_err,
            "error_class": last_err_cls,
            "rate_limited": rate_limited_any,
            "data_status": "UNAVAILABLE",
            "orderflow_fields_available": False,
            "validation": {},
        }

    return pd.DataFrame(), {
        "provider_used": "BINANCE_VISION_SPOT" if primary_err is None else "NONE",
        "primary_provider": "BINANCE_VISION_SPOT",
        "failover_used": False,
        "attempts": total_attempts,
        "last_error": primary_err,
        "error_class": primary_err_class,
        "rate_limited": rate_limited_any,
        "data_status": "CACHED" if primary_err is None else "UNAVAILABLE",
        "orderflow_fields_available": False,
        "validation": {},
    }


def _fetch_forex_candles_with_failover(
    symbol: str,
    timeframe: str,
    *,
    limit: int = 720,
    manager: Any | None = None,
    now_utc: datetime | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """Fetch FX candles via ForexProviderManager with explicit primary->secondary failover metadata."""
    ref_now = now_utc or datetime.now(UTC)
    fx_closed = _is_fx_market_closed(ref_now)
    clean_sym = symbol.replace("FX:", "").replace("/", "").strip().upper()
    tf_clean = str(timeframe or "1h").strip().lower()
    tf_sec = _TF_SECONDS.get(tf_clean, 3600)

    if manager is None:
        from forex.providers.manager import ForexProviderManager
        manager = ForexProviderManager.get_instance()

    primary = manager.get_primary_provider()
    primary_name = str(getattr(primary, "name", "KRAKEN_FX_DIRECT"))
    attempts = 0
    last_error: str | None = None
    error_class: str | None = None

    # 1. Attempt primary provider directly so failover state is exact and honest.
    attempts += 1
    try:
        contracts = primary.fetch_candles(clean_sym, timeframe=tf_clean, limit=int(limit)) or []
        if contracts:
            prov_used = str(getattr(contracts[-1], "provider", primary_name))
            latest_ts = pd.to_datetime(getattr(contracts[-1], "timestamp_utc", None), utc=True, errors="coerce")
            age_s = max(0.0, (ref_now - latest_ts.to_pydatetime()).total_seconds()) if pd.notna(latest_ts) else None
            d_status = _classify_data_status(age_s, is_fx=True, market_closed=fx_closed, tf_sec=tf_sec)
            return list(contracts), {
                "provider_used": prov_used,
                "primary_provider": primary_name,
                "failover_used": prov_used != primary_name,
                "attempts": attempts,
                "last_error": None,
                "error_class": None,
                "rate_limited": False,
                "data_status": d_status,
                "price_basis": str(getattr(contracts[-1], "price_basis", "MID")),
            }
        last_error = getattr(primary, "last_error", None) or f"{primary_name} returned no candles for {clean_sym} {tf_clean}"
        error_class = _classify_http_error(last_error) if last_error else "EMPTY_RESPONSE"
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"
        error_class = _classify_http_error(exc)

    # 2. Secondary free provider failover: ECB_SDMX_OFFICIAL for 1d EUR crosses (REFERENCE_FIXING -> DELAYED).
    providers_map = getattr(manager, "providers", {}) or {}
    ecb = providers_map.get("ECB_SDMX_OFFICIAL") if tf_clean == "1d" else None
    if ecb is not None and str(getattr(ecb, "name", "")) != primary_name:
        attempts += 1
        try:
            ecb_contracts = ecb.fetch_candles(clean_sym, timeframe="1d", limit=int(limit)) or []
            if ecb_contracts:
                prov_used = str(getattr(ecb_contracts[-1], "provider", "ECB_SDMX_OFFICIAL"))
                latest_ts = pd.to_datetime(getattr(ecb_contracts[-1], "timestamp_utc", None), utc=True, errors="coerce")
                age_s = max(0.0, (ref_now - latest_ts.to_pydatetime()).total_seconds()) if pd.notna(latest_ts) else None
                d_status = _classify_data_status(
                    age_s,
                    is_fx=True,
                    market_closed=fx_closed,
                    is_proxy_or_ref=True,
                    tf_sec=tf_sec,
                )
                return list(ecb_contracts), {
                    "provider_used": prov_used,
                    "primary_provider": primary_name,
                    "failover_used": True,
                    "attempts": attempts,
                    "last_error": last_error,
                    "error_class": error_class,
                    "rate_limited": error_class == "RATE_LIMIT_429",
                    "data_status": d_status,
                    "price_basis": "REFERENCE_FIXING",
                }
            ecb_err = getattr(ecb, "last_error", None)
            if ecb_err:
                last_error = f"{last_error} | ECB: {ecb_err}"
        except Exception as exc:
            last_error = f"{last_error} | ECB {type(exc).__name__}: {exc}"
            error_class = _classify_http_error(exc)

    return [], {
        "provider_used": "NONE",
        "primary_provider": primary_name,
        "failover_used": attempts > 1,
        "attempts": attempts,
        "last_error": last_error,
        "error_class": error_class,
        "rate_limited": error_class == "RATE_LIMIT_429",
        "data_status": "MARKET_CLOSED" if fx_closed else "UNAVAILABLE",
        "price_basis": None,
    }


# =============================================================================
# 1. CRYPTO HISTORICAL SPOT/PERP ORDER FLOW, FUNDING & LIVE L2 ORDER BOOKS
# =============================================================================


def acquire_crypto_orderflow_and_funding(
    symbols: tuple[str, ...] = DEFAULT_PUBLIC_CRYPTO_SYMBOLS,
    *,
    timeframe: str = "1h",
    start_utc: datetime | None = None,
    force_refresh: bool = False,
    incremental: bool = True,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch incremental Spot OHLCV/order-flow + Perp basis & 8h Funding (EXTERNAL_CRYPTO only)."""
    intel_root = _ensure_dirs(intelligence_root)
    of_dir = intel_root / "orderflow"
    raw_dir = _resolve_raw_dir_for_intelligence(intelligence_root, datasets_raw_dir)
    assert_isolated_storage_write(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)

    tf = timeframe.strip().lower()
    tf_sec = _TF_SECONDS.get(tf, 3600)
    tf_ms = tf_sec * 1000
    default_start = datetime(2026, 8, 1, 0, 0, tzinfo=UTC) if tf in ("5m", "15m", "30m") else datetime(2023, 11, 13, 0, 0, tzinfo=UTC)
    now_dt = datetime.now(UTC)
    cutoff_open = now_dt - timedelta(milliseconds=tf_ms)
    end_ms = int(cutoff_open.timestamp() * 1000)
    report: dict[str, dict[str, Any]] = {}

    def _sync_raw_crypto(canon_sym: str, raw_sym: str, full_df: pd.DataFrame) -> Path | None:
        if full_df.empty or tf not in ("15m", "1h", "4h", "1d"):
            return None
        raw_out = raw_dir / f"CRYPTO_{raw_sym}_{tf}.parquet"
        ohlc_cols = pd.DataFrame({
            "timestamp": pd.to_datetime(full_df["timestamp"], utc=True),
            "open": pd.to_numeric(full_df["open"], errors="coerce"),
            "high": pd.to_numeric(full_df["high"], errors="coerce"),
            "low": pd.to_numeric(full_df["low"], errors="coerce"),
            "close": pd.to_numeric(full_df["close"], errors="coerce"),
            "volume": pd.to_numeric(full_df["volume"], errors="coerce"),
            "timeframe": tf,
            "is_closed": True,
        })
        if raw_out.exists():
            try:
                old_raw = pd.read_parquet(raw_out)
                if not old_raw.empty:
                    old_raw["timestamp"] = pd.to_datetime(old_raw["timestamp"], utc=True)
                    ohlc_cols = pd.concat([old_raw, ohlc_cols], ignore_index=True)
            except Exception:
                pass
        clean_raw, _ = _validate_and_normalize_ohlcv(ohlc_cols, tf, now_utc=now_dt)
        if clean_raw.empty:
            return None
        _atomic_write_parquet(raw_out, clean_raw)
        return raw_out

    with _http_client() as client:
        for sym in symbols:
            clean_sym = sym.replace("CRYPTO:", "").strip().upper()
            out_parquet = of_dir / f"CRYPTO_{clean_sym}_{tf}_orderflow.parquet"
            cached = pd.DataFrame()
            fetch_start = start_utc or default_start

            if out_parquet.exists() and not force_refresh:
                try:
                    cached = pd.read_parquet(out_parquet)
                except Exception:
                    cached = pd.DataFrame()
                if not cached.empty:
                    cached["timestamp"] = pd.to_datetime(cached["timestamp"], utc=True, errors="coerce")
                    cached = cached.dropna(subset=["timestamp"]).sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
                    last_ts = cached["timestamp"].max()
                    if not incremental:
                        synced = _sync_raw_crypto(f"CRYPTO:{clean_sym}", clean_sym, cached)
                        age_s = max(0.0, (now_dt - last_ts.to_pydatetime()).total_seconds())
                        c_status = _classify_data_status(age_s, is_cached=True, tf_sec=tf_sec)
                        report[clean_sym] = {
                            "status": "CACHED",
                            "data_status": c_status,
                            "data_class": "EXTERNAL_CRYPTO",
                            "provider": "BINANCE_VISION_SPOT_AND_FAPI",
                            "provider_used": "CACHE",
                            "failover_used": False,
                            "attempts": 0,
                            "last_error": None,
                            "rows": int(len(cached)),
                            "new_bars_appended": 0,
                            "start_utc": last_ts.isoformat() if pd.isna(cached["timestamp"].min()) else cached["timestamp"].min().isoformat(),
                            "end_utc": last_ts.isoformat(),
                            "path": str(out_parquet),
                            "raw_path": str(synced) if synced else None,
                            "sha256": _file_sha256(out_parquet)[:16],
                        }
                        continue
                    resume_dt = last_ts.to_pydatetime() + timedelta(milliseconds=tf_ms)
                    if resume_dt > fetch_start:
                        fetch_start = resume_dt

            start_ms = int(fetch_start.timestamp() * 1000)
            if start_ms > end_ms and not cached.empty:
                synced = _sync_raw_crypto(f"CRYPTO:{clean_sym}", clean_sym, cached)
                age_s = max(0.0, (now_dt - cached["timestamp"].max().to_pydatetime()).total_seconds())
                c_status = _classify_data_status(age_s, is_cached=True, tf_sec=tf_sec)
                report[clean_sym] = {
                    "status": "CACHED_FRESH",
                    "data_status": c_status,
                    "data_class": "EXTERNAL_CRYPTO",
                    "provider": "BINANCE_VISION_SPOT_AND_FAPI",
                    "provider_used": "CACHE",
                    "failover_used": False,
                    "attempts": 0,
                    "last_error": None,
                    "rows": int(len(cached)),
                    "new_bars_appended": 0,
                    "start_utc": cached["timestamp"].min().isoformat(),
                    "end_utc": cached["timestamp"].max().isoformat(),
                    "path": str(out_parquet),
                    "raw_path": str(synced) if synced else None,
                    "sha256": _file_sha256(out_parquet)[:16],
                }
                continue

            # A. Paginate Spot Klines (BINANCE_VISION primary -> KRAKEN_PUBLIC_OHLC secondary failover)
            spot_df, fetch_meta = _fetch_crypto_klines_with_failover(
                client,
                clean_sym,
                tf,
                start_ms,
                end_ms,
                max_attempts=3,
                now_utc=now_dt,
            )
            if fetch_meta.get("failover_used"):
                _record_failover_event(
                    {
                        "track": "EXTERNAL_CRYPTO",
                        "symbol": f"CRYPTO:{clean_sym}",
                        "timeframe": tf,
                        "primary_provider": fetch_meta.get("primary_provider"),
                        "provider_used": fetch_meta.get("provider_used"),
                        "attempts": fetch_meta.get("attempts"),
                        "last_error": fetch_meta.get("last_error"),
                        "error_class": fetch_meta.get("error_class"),
                        "rate_limited": fetch_meta.get("rate_limited"),
                        "data_status": fetch_meta.get("data_status"),
                    },
                    intelligence_root=intel_root,
                )

            if spot_df.empty:
                if not cached.empty:
                    synced = _sync_raw_crypto(f"CRYPTO:{clean_sym}", clean_sym, cached)
                    age_s = max(0.0, (now_dt - cached["timestamp"].max().to_pydatetime()).total_seconds())
                    c_status = _classify_data_status(age_s, is_cached=True, tf_sec=tf_sec)
                    report[clean_sym] = {
                        "status": "CACHED_UP_TO_DATE" if fetch_meta.get("last_error") is None else "CACHED_FALLBACK_AFTER_ERROR",
                        "data_status": c_status,
                        "data_class": "EXTERNAL_CRYPTO",
                        "provider": "BINANCE_VISION_SPOT_AND_FAPI",
                        "provider_used": "CACHE",
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 0)),
                        "last_error": fetch_meta.get("last_error"),
                        "error_class": fetch_meta.get("error_class"),
                        "rate_limited": bool(fetch_meta.get("rate_limited", False)),
                        "rows": int(len(cached)),
                        "new_bars_appended": 0,
                        "start_utc": cached["timestamp"].min().isoformat(),
                        "end_utc": cached["timestamp"].max().isoformat(),
                        "path": str(out_parquet),
                        "raw_path": str(synced) if synced else None,
                        "sha256": _file_sha256(out_parquet)[:16],
                    }
                else:
                    report[clean_sym] = {
                        "status": "UNAVAILABLE",
                        "data_status": "UNAVAILABLE",
                        "data_class": "EXTERNAL_CRYPTO",
                        "provider": "BINANCE_VISION_SPOT_AND_FAPI",
                        "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 0)),
                        "last_error": fetch_meta.get("last_error"),
                        "error_class": fetch_meta.get("error_class"),
                        "rate_limited": bool(fetch_meta.get("rate_limited", False)),
                        "rows": 0,
                        "new_bars_appended": 0,
                    }
                continue

            q_stats = fetch_meta.get("validation") or {}

            # B. Paginate Perpetual Futures Klines (only when primary spot orderflow succeeded)
            perp_rows: list[list[Any]] = []
            if bool(fetch_meta.get("orderflow_fields_available", True)):
                cur_ms = start_ms
                while cur_ms <= end_ms:
                    url = f"https://fapi.binance.com/fapi/v1/klines?symbol={clean_sym}&interval={tf}&limit=1500&startTime={cur_ms}&endTime={end_ms}"
                    batch, p_meta = _fetch_json_with_retry(client, url, max_attempts=2)
                    if not p_meta.get("ok") or not isinstance(batch, list) or not batch:
                        break
                    perp_rows.extend(batch)
                    last_open = int(batch[-1][0])
                    if len(batch) < 1500 or last_open <= cur_ms:
                        break
                    cur_ms = last_open + tf_ms
                    time.sleep(0.05)

            if perp_rows:
                perp_df = pd.DataFrame(
                    [
                        {
                            "timestamp": datetime.fromtimestamp(int(r[0]) / 1000.0, tz=UTC),
                            "perp_close": float(r[4]),
                            "perp_volume": float(r[5]),
                            "perp_num_trades": int(r[8]),
                            "perp_taker_buy_base": float(r[9]),
                        }
                        for r in perp_rows
                    ]
                ).sort_values("timestamp").drop_duplicates("timestamp", keep="last")
                spot_df = spot_df.merge(perp_df, on="timestamp", how="left")

            # C. Paginate Historical 8h Perpetual Funding Rates (only when primary spot succeeded)
            fund_rows: list[dict[str, Any]] = []
            if bool(fetch_meta.get("orderflow_fields_available", True)):
                cur_ms = max(0, start_ms - 8 * 3600 * 1000)
                while cur_ms <= end_ms + tf_ms:
                    url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={clean_sym}&limit=1000&startTime={cur_ms}&endTime={end_ms + tf_ms}"
                    batch, f_meta = _fetch_json_with_retry(client, url, max_attempts=2)
                    if not f_meta.get("ok") or not isinstance(batch, list) or not batch:
                        break
                    fund_rows.extend(batch)
                    last_ft = int(batch[-1]["fundingTime"])
                    if len(batch) < 1000 or last_ft <= cur_ms:
                        break
                    cur_ms = last_ft + 1
                    time.sleep(0.06)

            if fund_rows:
                fdf = pd.DataFrame(
                    [
                        {
                            "funding_available_at": datetime.fromtimestamp(int(r["fundingTime"]) / 1000.0, tz=UTC),
                            "funding_rate": float(r["fundingRate"]),
                        }
                        for r in fund_rows
                    ]
                ).sort_values("funding_available_at").drop_duplicates("funding_available_at", keep="last")
                spot_df["bar_close_time"] = spot_df["timestamp"] + timedelta(seconds=tf_sec)
                spot_df = pd.merge_asof(
                    spot_df.sort_values("bar_close_time"),
                    fdf,
                    left_on="bar_close_time",
                    right_on="funding_available_at",
                    direction="backward",
                ).drop(columns=["bar_close_time", "funding_available_at"], errors="ignore")
            else:
                spot_df["funding_rate"] = np.nan

            spot_df["canonical_symbol"] = f"CRYPTO:{clean_sym}"
            spot_df["provenance"] = (
                "BINANCE_VISION_SPOT_PLUS_FAPI_ORDERFLOW"
                if not fetch_meta.get("failover_used")
                else "KRAKEN_PUBLIC_OHLC_FAILOVER_NO_ORDERFLOW"
            )

            prev_rows = int(len(cached))
            if not cached.empty:
                if fetch_meta.get("failover_used") and not bool(fetch_meta.get("orderflow_fields_available", False)):
                    merged_of = _merge_preserving_existing_rows(cached, spot_df)
                else:
                    merged_of = pd.concat([cached, spot_df], ignore_index=True)
                    merged_of["timestamp"] = pd.to_datetime(merged_of["timestamp"], utc=True)
                    merged_of = merged_of.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
            else:
                merged_of = spot_df.sort_values("timestamp").reset_index(drop=True)

            _atomic_write_parquet(out_parquet, merged_of)
            synced_raw = _sync_raw_crypto(f"CRYPTO:{clean_sym}", clean_sym, merged_of)
            appended_n = max(0, int(len(merged_of)) - prev_rows)
            gap_info = detect_missing_intervals(merged_of, tf, asset_class="EXTERNAL_CRYPTO")
            report[clean_sym] = {
                "status": "ACQUIRED_INCREMENTAL" if prev_rows > 0 else "ACQUIRED",
                "data_status": str(fetch_meta.get("data_status", "DELAYED")),
                "data_class": "EXTERNAL_CRYPTO",
                "provider": "BINANCE_VISION_SPOT_AND_FAPI" if not fetch_meta.get("failover_used") else str(fetch_meta.get("provider_used")),
                "provider_used": str(fetch_meta.get("provider_used", "BINANCE_VISION_SPOT")),
                "failover_used": bool(fetch_meta.get("failover_used", False)),
                "attempts": int(fetch_meta.get("attempts", 1)),
                "last_error": fetch_meta.get("last_error"),
                "error_class": fetch_meta.get("error_class"),
                "rate_limited": bool(fetch_meta.get("rate_limited", False)),
                "orderflow_fields_available": bool(fetch_meta.get("orderflow_fields_available", True)),
                "rows": int(len(merged_of)),
                "new_bars_appended": appended_n,
                "gap_count": int(q_stats.get("gap_count", gap_info.get("missing_interval_count", 0))),
                "missing_bars_total": int(gap_info.get("missing_bars_total", 0)),
                "start_utc": merged_of["timestamp"].min().isoformat(),
                "end_utc": merged_of["timestamp"].max().isoformat(),
                "funding_rows": int(len(fund_rows)),
                "perp_rows": int(len(perp_rows)),
                "path": str(out_parquet),
                "raw_path": str(synced_raw) if synced_raw else None,
                "sha256": _file_sha256(out_parquet)[:16],
            }

    return report


def acquire_live_l2_orderbook_snapshots(*, intelligence_root: Path | str | None = None) -> list[dict[str, Any]]:
    """Capture verified live L2 order-book depth + derivatives positioning snapshots cleanly."""
    intel_root = _ensure_dirs(intelligence_root)
    snapshots: list[dict[str, Any]] = []
    now_iso = datetime.now(UTC).isoformat()

    venues = [
        ("CRYPTO:BTCUSDT", "BINANCE_VISION", "https://data-api.binance.vision/api/v3/depth?symbol=BTCUSDT&limit=20", "binance"),
        ("CRYPTO:ETHUSDT", "BINANCE_VISION", "https://data-api.binance.vision/api/v3/depth?symbol=ETHUSDT&limit=20", "binance"),
        ("CRYPTO:SOLUSDT", "BINANCE_VISION", "https://data-api.binance.vision/api/v3/depth?symbol=SOLUSDT&limit=20", "binance"),
        ("CRYPTO:BTCUSDT", "COINBASE_EXCHANGE", "https://api.exchange.coinbase.com/products/BTC-USD/book?level=2", "coinbase"),
        ("CRYPTO:BTCUSDT", "KRAKEN", "https://api.kraken.com/0/public/Depth?pair=XBTUSD&count=20", "kraken"),
    ]

    def _parse_l2_snapshot(sym: str, venue: str, kind: str, payload: Any, *, failover_used: bool, attempts: int, last_error: str | None) -> dict[str, Any]:
        bids_raw: list[tuple[float, float]] = []
        asks_raw: list[tuple[float, float]] = []
        if kind == "binance":
            bids_raw = [(float(p), float(q)) for p, q in payload["bids"][:20]]
            asks_raw = [(float(p), float(q)) for p, q in payload["asks"][:20]]
        elif kind == "coinbase":
            bids_raw = [(float(r[0]), float(r[1])) for r in payload["bids"][:20]]
            asks_raw = [(float(r[0]), float(r[1])) for r in payload["asks"][:20]]
        elif kind == "kraken":
            if payload.get("error"):
                raise ValueError(f"Kraken depth error: {payload.get('error')}")
            res_obj = next(iter(payload["result"].values()))
            bids_raw = [(float(r[0]), float(r[1])) for r in res_obj["bids"][:20]]
            asks_raw = [(float(r[0]), float(r[1])) for r in res_obj["asks"][:20]]

        book = OrderBookL2(sym)
        book.apply_snapshot(bids_raw, asks_raw)
        bid20 = sum(q for _, q in bids_raw[:20])
        ask20 = sum(q for _, q in asks_raw[:20])
        obi20 = (bid20 - ask20) / max(1e-12, bid20 + ask20)
        metrics = book.compute_metrics(depth_levels=5)
        if metrics is None:
            raise ValueError("Crossed or empty L2 book snapshot")
        return {
            "timestamp_utc": now_iso,
            "symbol": sym,
            "venue": venue,
            "provider_used": venue,
            "failover_used": bool(failover_used),
            "attempts": int(attempts),
            "last_error": last_error,
            "data_status": "LIVE",
            "best_bid": metrics.best_bid,
            "best_ask": metrics.best_ask,
            "mid_price": metrics.mid_price,
            "micro_price": metrics.micro_price,
            "spread_bps": metrics.spread_bps,
            "bid_depth_top5": metrics.bid_depth_top5,
            "ask_depth_top5": metrics.ask_depth_top5,
            "obi_top5": metrics.order_book_imbalance,
            "obi_top20": round(float(obi20), 6),
            "top_level_bid_concentration": round(float(bids_raw[0][1] / max(1e-12, bid20)), 4) if bids_raw else 0.0,
            "top_level_ask_concentration": round(float(asks_raw[0][1] / max(1e-12, ask20)), 4) if asks_raw else 0.0,
            "provenance": f"LIVE_REST_L2_{venue}",
        }

    with _http_client() as client:
        for sym, venue, url, kind in venues:
            payload, meta = _fetch_json_with_retry(client, url, max_attempts=2)
            attempts = int(meta.get("attempts", 1))
            err_txt = meta.get("last_error")
            rate_lim = bool(meta.get("rate_limited", False))
            err_cls = meta.get("error_class")

            if meta.get("ok") and payload is not None:
                try:
                    snapshots.append(
                        _parse_l2_snapshot(sym, venue, kind, payload, failover_used=False, attempts=attempts, last_error=None)
                    )
                    continue
                except Exception as exc:
                    err_txt = f"{type(exc).__name__}: {exc}"
                    err_cls = _classify_http_error(exc)

            # Secondary public L2 failover when primary BINANCE_VISION fails.
            raw_sym = sym.replace("CRYPTO:", "").strip().upper()
            k_pair = _KRAKEN_CRYPTO_USDT_PAIRS.get(raw_sym)
            if venue == "BINANCE_VISION" and k_pair:
                fb_url = f"https://api.kraken.com/0/public/Depth?pair={k_pair}&count=20"
                fb_payload, fb_meta = _fetch_json_with_retry(client, fb_url, max_attempts=2)
                attempts += int(fb_meta.get("attempts", 1))
                rate_lim = rate_lim or bool(fb_meta.get("rate_limited", False))
                if fb_meta.get("ok") and fb_payload is not None:
                    try:
                        rec_fb = _parse_l2_snapshot(sym, "KRAKEN", "kraken", fb_payload, failover_used=True, attempts=attempts, last_error=err_txt)
                        rec_fb["primary_provider"] = "BINANCE_VISION"
                        rec_fb["error_class"] = err_cls
                        rec_fb["rate_limited"] = rate_lim
                        snapshots.append(rec_fb)
                        _record_failover_event(
                            {
                                "track": "EXTERNAL_CRYPTO_L2",
                                "symbol": sym,
                                "primary_provider": "BINANCE_VISION",
                                "provider_used": "KRAKEN",
                                "attempts": attempts,
                                "last_error": err_txt,
                                "error_class": err_cls,
                                "rate_limited": rate_lim,
                                "data_status": "LIVE",
                            },
                            intelligence_root=intel_root,
                        )
                        continue
                    except Exception as exc:
                        err_txt = f"{err_txt} | KRAKEN_FAILOVER: {type(exc).__name__}: {exc}"
                elif fb_meta.get("last_error"):
                    err_txt = f"{err_txt} | KRAKEN_FAILOVER: {fb_meta.get('last_error')}"

            snapshots.append({
                "timestamp_utc": now_iso,
                "symbol": sym,
                "venue": venue,
                "provider_used": "NONE",
                "failover_used": bool(venue == "BINANCE_VISION" and k_pair),
                "attempts": attempts,
                "status": "UNAVAILABLE",
                "data_status": "UNAVAILABLE",
                "rate_limited": rate_lim,
                "error_class": err_cls,
                "last_error": err_txt,
                "error": err_txt,
            })

        # Capture Kraken FX Live L2 Depth & Recent Tick Microstructure (SNAPSHOT_ONLY, session-tagged!)
        now_dt_fx = datetime.now(UTC)
        fx_session_open = not _is_fx_market_closed(now_dt_fx)
        for fx_sym in ("EURUSD", "GBPUSD", "AUDUSD", "EURCHF", "EURGBP", "USDCAD", "USDCHF"):
            d_payload, d_meta = _fetch_json_with_retry(
                client,
                f"https://api.kraken.com/0/public/Depth?pair={fx_sym}&count=20",
                max_attempts=2,
            )
            attempts_fx = int(d_meta.get("attempts", 1))
            if not d_meta.get("ok") or not isinstance(d_payload, dict):
                err_txt = d_meta.get("last_error")
                snapshots.append({
                    "timestamp_utc": now_iso,
                    "symbol": f"FX:{fx_sym}",
                    "venue": "KRAKEN_FX",
                    "provider_used": "NONE",
                    "failover_used": False,
                    "attempts": attempts_fx,
                    "data_mode": "SNAPSHOT_ONLY",
                    "fx_session_state": "OPEN" if fx_session_open else "CLOSED_WEEKEND_THIN_BOOK",
                    "status": "UNAVAILABLE",
                    "data_status": "MARKET_CLOSED" if not fx_session_open else "UNAVAILABLE",
                    "rate_limited": bool(d_meta.get("rate_limited", False)),
                    "error_class": d_meta.get("error_class"),
                    "last_error": err_txt,
                    "error": err_txt,
                })
                continue
            try:
                if d_payload.get("error"):
                    raise ValueError(f"Kraken FX depth error: {d_payload.get('error')}")
                res_obj = next(iter((d_payload.get("result") or {}).values()))
                bids_raw = [(float(r[0]), float(r[1])) for r in res_obj.get("bids", [])[:20]]
                asks_raw = [(float(r[0]), float(r[1])) for r in res_obj.get("asks", [])[:20]]
                book = OrderBookL2(f"FX:{fx_sym}")
                book.apply_snapshot(bids_raw, asks_raw)
                metrics = book.compute_metrics(depth_levels=5)
                if metrics is None:
                    raise ValueError("Empty or crossed FX L2 book")
                bid20 = sum(q for _, q in bids_raw[:20])
                ask20 = sum(q for _, q in asks_raw[:20])
                obi20 = (bid20 - ask20) / max(1e-12, bid20 + ask20)

                # Recent public tick prints (Trades endpoint) — snapshot only, never backfilled history
                tick_imb, tick_cnt, tick_vol_ratio = 0.0, 0, 0.0
                t_payload, t_meta = _fetch_json_with_retry(
                    client,
                    f"https://api.kraken.com/0/public/Trades?pair={fx_sym}&count=100",
                    max_attempts=1,
                )
                if t_meta.get("ok") and isinstance(t_payload, dict) and not t_payload.get("error"):
                    t_res = t_payload.get("result") or {}
                    t_key = next((k for k in t_res if k != "last"), None)
                    t_rows = t_res.get(t_key, []) if t_key else []
                    buy_v = sum(float(r[1]) for r in t_rows if len(r) >= 4 and r[3] == "b")
                    sell_v = sum(float(r[1]) for r in t_rows if len(r) >= 4 and r[3] == "s")
                    tick_cnt = len(t_rows)
                    tick_imb = (buy_v - sell_v) / max(1e-12, buy_v + sell_v) if (buy_v + sell_v) > 0 else 0.0
                    prices = [float(r[0]) for r in t_rows if len(r) >= 2]
                    if len(prices) >= 2 and prices[0] > 0:
                        tick_vol_ratio = abs(prices[-1] - prices[0]) / prices[0] * 10000.0

                snapshots.append({
                    "timestamp_utc": now_iso,
                    "symbol": f"FX:{fx_sym}",
                    "venue": "KRAKEN_FX",
                    "provider_used": "KRAKEN_FX",
                    "failover_used": False,
                    "attempts": attempts_fx,
                    "last_error": None,
                    "data_mode": "SNAPSHOT_ONLY",
                    "data_status": "LIVE" if fx_session_open else "MARKET_CLOSED",
                    "fx_session_state": "OPEN" if fx_session_open else "CLOSED_WEEKEND_THIN_BOOK",
                    "best_bid": metrics.best_bid,
                    "best_ask": metrics.best_ask,
                    "mid_price": metrics.mid_price,
                    "spread_bps": metrics.spread_bps,
                    "bid_depth_top5": metrics.bid_depth_top5,
                    "ask_depth_top5": metrics.ask_depth_top5,
                    "obi_top5": metrics.order_book_imbalance,
                    "obi_top20": round(float(obi20), 6),
                    "top_level_bid_concentration": round(float(bids_raw[0][1] / max(1e-12, bid20)), 4) if bids_raw else 0.0,
                    "top_level_ask_concentration": round(float(asks_raw[0][1] / max(1e-12, ask20)), 4) if asks_raw else 0.0,
                    "recent_tick_count": tick_cnt,
                    "recent_tick_imbalance": round(float(tick_imb), 4),
                    "recent_tick_move_bps": round(float(tick_vol_ratio), 3),
                    "provenance": "LIVE_REST_L2_AND_TICKS_KRAKEN_FX_SNAPSHOT_ONLY",
                })
            except Exception as exc:
                err_txt = f"{type(exc).__name__}: {exc}"
                snapshots.append({
                    "timestamp_utc": now_iso,
                    "symbol": f"FX:{fx_sym}",
                    "venue": "KRAKEN_FX",
                    "provider_used": "NONE",
                    "failover_used": False,
                    "attempts": attempts_fx,
                    "data_mode": "SNAPSHOT_ONLY",
                    "fx_session_state": "OPEN" if fx_session_open else "CLOSED_WEEKEND_THIN_BOOK",
                    "status": "UNAVAILABLE",
                    "data_status": "MARKET_CLOSED" if not fx_session_open else "UNAVAILABLE",
                    "error_class": _classify_http_error(exc),
                    "last_error": err_txt,
                    "error": err_txt,
                })

        # Capture Binance Futures Live Derivatives Microstructure Snapshot
        for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
            oi, oi_meta = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/openInterestHist?symbol={sym}&period=1h&limit=2", max_attempts=2)
            tk, tk_meta = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={sym}&period=1h&limit=2", max_attempts=2)
            gl, gl_meta = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/globalLongShortAccountRatio?symbol={sym}&period=1h&limit=2", max_attempts=2)
            fapi_attempts = int(oi_meta.get("attempts", 0)) + int(tk_meta.get("attempts", 0)) + int(gl_meta.get("attempts", 0))
            if oi_meta.get("ok") and tk_meta.get("ok") and gl_meta.get("ok"):
                snapshots.append({
                    "timestamp_utc": now_iso,
                    "symbol": f"CRYPTO:{sym}",
                    "venue": "BINANCE_FAPI_DERIVATIVES",
                    "provider_used": "BINANCE_FAPI_DERIVATIVES",
                    "failover_used": False,
                    "attempts": fapi_attempts,
                    "last_error": None,
                    "data_mode": "SNAPSHOT_ONLY",
                    "data_status": "LIVE",
                    "sum_open_interest": float(oi[-1]["sumOpenInterest"]) if oi else None,
                    "oi_change_1h_pct": ((float(oi[-1]["sumOpenInterest"]) / float(oi[0]["sumOpenInterest"]) - 1.0) * 100.0) if len(oi) >= 2 else 0.0,
                    "taker_buy_sell_ratio": float(tk[-1]["buySellRatio"]) if tk else None,
                    "global_long_short_ratio": float(gl[-1]["longShortRatio"]) if gl else None,
                    "provenance": "LIVE_REST_FAPI_DERIVATIVES_SNAPSHOT_ONLY",
                })
            else:
                fapi_err = oi_meta.get("last_error") or tk_meta.get("last_error") or gl_meta.get("last_error")
                logger.warning("FAPI snapshot unavailable", symbol=sym, error=fapi_err)
                snapshots.append({
                    "timestamp_utc": now_iso,
                    "symbol": f"CRYPTO:{sym}",
                    "venue": "BINANCE_FAPI_DERIVATIVES",
                    "provider_used": "NONE",
                    "failover_used": False,
                    "attempts": fapi_attempts,
                    "status": "UNAVAILABLE",
                    "data_status": "UNAVAILABLE",
                    "rate_limited": bool(oi_meta.get("rate_limited") or tk_meta.get("rate_limited") or gl_meta.get("rate_limited")),
                    "error_class": oi_meta.get("error_class") or tk_meta.get("error_class") or gl_meta.get("error_class"),
                    "last_error": fapi_err,
                    "error": fapi_err,
                })

    for s in snapshots:
        s.setdefault("data_mode", "SNAPSHOT_ONLY")

    snap_file = intel_root / "orderbook_snapshots" / "live_l2_snapshots.jsonl"
    assert_isolated_storage_write(snap_file)
    with open(snap_file, "a", encoding="utf-8") as fh:
        for s in snapshots:
            fh.write(json.dumps(s) + "\n")
    return snapshots


def acquire_crypto_derivatives_positioning_history(
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
    *,
    periods: tuple[str, ...] = ("1h", "15m"),
    limit: int = 500,
    intelligence_root: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Acquire genuine Binance Futures historical Open Interest & Long/Short positioning ratios (<=30d REST window)."""
    intel_root = _ensure_dirs(intelligence_root)
    of_dir = intel_root / "orderflow"
    assert_isolated_storage_write(of_dir)
    of_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, Any]] = {}

    with _http_client() as client:
        for sym in symbols:
            for period in periods:
                key = f"{sym}_{period}"
                out_p = of_dir / f"CRYPTO_{sym}_{period}_positioning.parquet"
                oi_raw, m_oi = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/openInterestHist?symbol={sym}&period={period}&limit={int(limit)}", max_attempts=2)
                tk_raw, m_tk = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/takerlongshortRatio?symbol={sym}&period={period}&limit={int(limit)}", max_attempts=2)
                tp_raw, m_tp = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/topLongShortPositionRatio?symbol={sym}&period={period}&limit={int(limit)}", max_attempts=2)
                gl_raw, m_gl = _fetch_json_with_retry(client, f"https://fapi.binance.com/futures/data/globalLongShortAccountRatio?symbol={sym}&period={period}&limit={int(limit)}", max_attempts=2)
                tot_att = sum(int(m.get("attempts", 0)) for m in (m_oi, m_tk, m_tp, m_gl))
                any_rl = any(bool(m.get("rate_limited", False)) for m in (m_oi, m_tk, m_tp, m_gl))
                last_err = next((m.get("last_error") for m in (m_oi, m_tk, m_tp, m_gl) if m.get("last_error")), None)
                err_cls = next((m.get("error_class") for m in (m_oi, m_tk, m_tp, m_gl) if m.get("error_class")), None)
                try:
                    if not (m_oi.get("ok") and m_tk.get("ok") and m_tp.get("ok") and m_gl.get("ok")):
                        raise RuntimeError(last_err or "Binance FAPI positioning request failed")

                    def _to_df(rows: Any, cols: dict[str, str]) -> pd.DataFrame:
                        if not isinstance(rows, list) or not rows:
                            return pd.DataFrame(columns=["timestamp"] + list(cols.values()))
                        out_rows = []
                        for r in rows:
                            ts_ms = r.get("timestamp")
                            if ts_ms is None:
                                continue
                            rec: dict[str, Any] = {"timestamp": pd.to_datetime(int(ts_ms), unit="ms", utc=True)}
                            for src_k, dst_k in cols.items():
                                val = r.get(src_k)
                                rec[dst_k] = float(val) if val is not None else np.nan
                            out_rows.append(rec)
                        return pd.DataFrame(out_rows).sort_values("timestamp").drop_duplicates("timestamp", keep="last")

                    df_oi = _to_df(oi_raw, {"sumOpenInterest": "oi_contracts", "sumOpenInterestValue": "oi_usd"})
                    df_tk = _to_df(tk_raw, {"buySellRatio": "taker_buy_sell_ratio", "buyVol": "taker_buy_vol", "sellVol": "taker_sell_vol"})
                    df_tp = _to_df(tp_raw, {"longShortRatio": "top_trader_ls_ratio", "longAccount": "top_trader_long_share"})
                    df_gl = _to_df(gl_raw, {"longShortRatio": "global_ls_ratio", "longAccount": "global_long_share"})

                    merged = df_oi.merge(df_tk, on="timestamp", how="outer").merge(df_tp, on="timestamp", how="outer").merge(df_gl, on="timestamp", how="outer")
                    merged = merged.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
                    if out_p.exists():
                        try:
                            prev = pd.read_parquet(out_p)
                            prev["timestamp"] = pd.to_datetime(prev["timestamp"], utc=True, errors="coerce")
                            merged = pd.concat([prev, merged], ignore_index=True).dropna(subset=["timestamp"]).sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
                        except Exception:
                            pass
                    if merged.empty:
                        results[key] = {
                            "status": "EMPTY",
                            "data_status": "UNAVAILABLE",
                            "provider_used": "BINANCE_FAPI_DERIVATIVES",
                            "failover_used": False,
                            "attempts": tot_att,
                            "last_error": last_err,
                            "rows": 0,
                        }
                        continue
                    merged["canonical_symbol"] = f"CRYPTO:{sym}"
                    merged["provenance"] = "BINANCE_FAPI_HISTORICAL_POSITIONING"
                    _atomic_write_parquet(out_p, merged)
                    tf_sec_p = _TF_SECONDS.get(period, 3600)
                    age_s = max(0.0, (datetime.now(UTC) - merged["timestamp"].max().to_pydatetime()).total_seconds())
                    results[key] = {
                        "status": "ACQUIRED",
                        "data_status": _classify_data_status(age_s, tf_sec=tf_sec_p),
                        "provider_used": "BINANCE_FAPI_DERIVATIVES",
                        "failover_used": False,
                        "attempts": tot_att,
                        "last_error": None,
                        "rate_limited": any_rl,
                        "rows": int(len(merged)),
                        "start_utc": merged["timestamp"].min().isoformat(),
                        "end_utc": merged["timestamp"].max().isoformat(),
                        "path": str(out_p),
                        "sha256": _file_sha256(out_p)[:16],
                    }
                except Exception as exc:
                    results[key] = {
                        "status": "UNAVAILABLE",
                        "data_status": "UNAVAILABLE",
                        "provider_used": "NONE",
                        "failover_used": False,
                        "attempts": tot_att,
                        "rate_limited": any_rl,
                        "error_class": err_cls or _classify_http_error(exc),
                        "last_error": last_err or f"{type(exc).__name__}: {exc}",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
    return results


def acquire_recent_trade_observations(
    *,
    limit: int = 100,
    intelligence_root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Capture genuine recent public trade-flow aggression stats (SNAPSHOT_ONLY, never continuous tick history)."""
    intel_root = _ensure_dirs(intelligence_root)
    snap_dir = intel_root / "orderbook_snapshots"
    assert_isolated_storage_write(snap_dir)
    snap_dir.mkdir(parents=True, exist_ok=True)
    trades_file = snap_dir / "live_trade_observations.jsonl"
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    fx_closed = _is_fx_market_closed(now_dt)
    fx_session_state = "OPEN" if not fx_closed else "CLOSED_WEEKEND_THIN_BOOK"

    endpoints: list[tuple[str, str, str, str]] = [
        ("CRYPTO:BTCUSDT", "BINANCE_VISION", f"https://data-api.binance.vision/api/v3/trades?symbol=BTCUSDT&limit={int(limit)}", "binance"),
        ("CRYPTO:ETHUSDT", "BINANCE_VISION", f"https://data-api.binance.vision/api/v3/trades?symbol=ETHUSDT&limit={int(limit)}", "binance"),
        ("CRYPTO:SOLUSDT", "BINANCE_VISION", f"https://data-api.binance.vision/api/v3/trades?symbol=SOLUSDT&limit={int(limit)}", "binance"),
        ("CRYPTO:BTCUSDT", "BINANCE_FAPI_DERIVATIVES", f"https://fapi.binance.com/fapi/v1/trades?symbol=BTCUSDT&limit={int(limit)}", "binance"),
        ("FX:EURUSD", "KRAKEN_FX", "https://api.kraken.com/0/public/Trades?pair=EURUSD", "kraken"),
        ("FX:GBPUSD", "KRAKEN_FX", "https://api.kraken.com/0/public/Trades?pair=GBPUSD", "kraken"),
        ("FX:USDCHF", "KRAKEN_FX", "https://api.kraken.com/0/public/Trades?pair=USDCHF", "kraken"),
    ]

    observations: list[dict[str, Any]] = []
    with _http_client() as client:
        for sym, venue, url, kind in endpoints:
            payload, meta = _fetch_json_with_retry(client, url, max_attempts=2)
            attempts_tr = int(meta.get("attempts", 1))
            if not meta.get("ok") or payload is None:
                err_txt = meta.get("last_error")
                observations.append({
                    "timestamp_utc": now_iso,
                    "symbol": sym,
                    "venue": venue,
                    "provider_used": "NONE",
                    "failover_used": False,
                    "attempts": attempts_tr,
                    "status": "UNAVAILABLE",
                    "data_status": "MARKET_CLOSED" if (sym.startswith("FX:") and fx_closed) else "UNAVAILABLE",
                    "rate_limited": bool(meta.get("rate_limited", False)),
                    "error_class": meta.get("error_class"),
                    "last_error": err_txt,
                    "error": err_txt,
                })
                continue
            try:
                buy_vol, sell_vol, vwap_num, vwap_den = 0.0, 0.0, 0.0, 0.0
                prices: list[float] = []
                n_tr = 0
                if kind == "binance" and isinstance(payload, list):
                    for t in payload:
                        px = float(t.get("price", 0.0))
                        qty = float(t.get("qty", 0.0))
                        if px <= 0.0 or qty <= 0.0:
                            continue
                        is_buyer_maker = bool(t.get("isBuyerMaker", False))
                        if is_buyer_maker:
                            sell_vol += qty
                        else:
                            buy_vol += qty
                        vwap_num += px * qty
                        vwap_den += qty
                        prices.append(px)
                        n_tr += 1
                elif kind == "kraken" and isinstance(payload, dict):
                    if payload.get("error"):
                        raise ValueError(f"Kraken trades error: {payload.get('error')}")
                    res_map = payload.get("result") or {}
                    rows = next((v for k, v in res_map.items() if k != "last" and isinstance(v, list)), [])
                    for r in rows[-int(limit):]:
                        px = float(r[0])
                        qty = float(r[1])
                        if px <= 0.0 or qty <= 0.0:
                            continue
                        if str(r[3]).lower() == "b":
                            buy_vol += qty
                        else:
                            sell_vol += qty
                        vwap_num += px * qty
                        vwap_den += qty
                        prices.append(px)
                        n_tr += 1
                if n_tr == 0 or vwap_den <= 0.0:
                    raise ValueError("No valid public trades returned")
                vwap = vwap_num / vwap_den
                last_px = prices[-1]
                tot_vol = buy_vol + sell_vol
                observations.append({
                    "timestamp_utc": now_iso,
                    "symbol": sym,
                    "venue": venue,
                    "provider_used": venue,
                    "failover_used": False,
                    "attempts": attempts_tr,
                    "last_error": None,
                    "data_mode": "SNAPSHOT_ONLY_NOT_HISTORY",
                    "data_status": "MARKET_CLOSED" if (sym.startswith("FX:") and fx_closed) else "LIVE",
                    "trade_count": n_tr,
                    "buy_vol": round(buy_vol, 6),
                    "sell_vol": round(sell_vol, 6),
                    "trade_imbalance": round((buy_vol - sell_vol) / max(1e-12, tot_vol), 5),
                    "vwap": round(vwap, 6),
                    "last_vs_vwap_bps": round((last_px - vwap) / max(1e-12, vwap) * 10000.0, 3),
                    "fx_session_state": fx_session_state if sym.startswith("FX:") else None,
                    "provenance": f"LIVE_REST_TRADES_{venue}",
                })
            except Exception as exc:
                err_txt = f"{type(exc).__name__}: {exc}"
                observations.append({
                    "timestamp_utc": now_iso,
                    "symbol": sym,
                    "venue": venue,
                    "provider_used": "NONE",
                    "failover_used": False,
                    "attempts": attempts_tr,
                    "status": "UNAVAILABLE",
                    "data_status": "MARKET_CLOSED" if (sym.startswith("FX:") and fx_closed) else "UNAVAILABLE",
                    "rate_limited": ("429" in err_txt),
                    "error_class": _classify_http_error(exc),
                    "last_error": err_txt,
                    "error": err_txt,
                })

    with open(trades_file, "a", encoding="utf-8") as fh:
        for o in observations:
            fh.write(json.dumps(o) + "\n")
    return observations


def get_microstructure_availability_summary(*, intelligence_root: Path | str | None = None) -> dict[str, Any]:
    """Return honest availability, provenance, data_mode (HISTORICAL vs SNAPSHOT_ONLY), and freshness telemetry."""
    intel_root = get_intelligence_root(intelligence_root)
    of_dir = intel_root / "orderflow"
    snap_file = intel_root / "orderbook_snapshots" / "live_l2_snapshots.jsonl"
    trades_file = intel_root / "orderbook_snapshots" / "live_trade_observations.jsonl"
    now_dt = datetime.now(UTC)

    of_hist: dict[str, Any] = {}
    pos_hist: dict[str, Any] = {}
    pos_min_rows = 0
    if of_dir.exists():
        for p in sorted(of_dir.glob("*_orderflow.parquet")):
            try:
                d = pd.read_parquet(p, columns=["timestamp"])
                of_hist[p.stem] = {"rows": int(len(d)), "end_utc": pd.to_datetime(d["timestamp"], utc=True).max().isoformat(), "data_mode": "HISTORICAL_ORDERFLOW_BARS"}
            except Exception:
                pass
        pos_row_counts: list[int] = []
        for p in sorted(of_dir.glob("*_positioning.parquet")):
            try:
                d = pd.read_parquet(p, columns=["timestamp"])
                ts_s = pd.to_datetime(d["timestamp"], utc=True)
                rc = int(len(d))
                if "_1h_" in p.stem:
                    pos_row_counts.append(rc)
                span_h = round(max(0.0, (ts_s.max() - ts_s.min()).total_seconds() / 3600.0), 1) if rc >= 2 else 0.0
                pos_hist[p.stem] = {
                    "rows": rc,
                    "span_hours": span_h,
                    "end_utc": ts_s.max().isoformat(),
                    "data_mode": "HISTORICAL_POSITIONING_REST_WINDOW",
                }
            except Exception:
                pass
        pos_min_rows = min(pos_row_counts) if pos_row_counts else 0

    latest_snaps: dict[str, dict[str, Any]] = {}
    if snap_file.exists():
        try:
            for line in snap_file.read_text(encoding="utf-8").splitlines()[-160:]:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("status") == "UNAVAILABLE":
                    continue
                sk = f"{rec.get('venue', '')}|{rec.get('symbol', '')}"
                latest_snaps[sk] = rec
        except Exception:
            pass

    latest_trades: dict[str, dict[str, Any]] = {}
    if trades_file.exists():
        try:
            for line in trades_file.read_text(encoding="utf-8").splitlines()[-120:]:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("status") == "UNAVAILABLE":
                    continue
                sk = f"{rec.get('venue', '')}|{rec.get('symbol', '')}"
                latest_trades[sk] = rec
        except Exception:
            pass

    crypto_snaps = [v for v in latest_snaps.values() if str(v.get("symbol", "")).startswith("CRYPTO:")]
    fx_snaps = [v for v in latest_snaps.values() if str(v.get("symbol", "")).startswith("FX:")]
    crypto_tr = [v for v in latest_trades.values() if str(v.get("symbol", "")).startswith("CRYPTO:")]
    fx_tr = [v for v in latest_trades.values() if str(v.get("symbol", "")).startswith("FX:")]

    def _snap_meta(items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {"available": False, "data_mode": "SNAPSHOT_ONLY", "count": 0, "age_sec": None}
        latest_ts = max(pd.to_datetime(x["timestamp_utc"], utc=True) for x in items if x.get("timestamp_utc"))
        spreads = [float(x["spread_bps"]) for x in items if isinstance(x.get("spread_bps"), (int, float))]
        obis = [float(x["obi_top5"]) for x in items if isinstance(x.get("obi_top5"), (int, float))]
        return {
            "available": True,
            "data_mode": "SNAPSHOT_ONLY_NOT_HISTORY",
            "count": len(items),
            "latest_utc": latest_ts.isoformat(),
            "age_sec": round(max(0.0, (now_dt - latest_ts).total_seconds()), 1),
            "median_spread_bps": round(float(np.median(spreads)), 3) if spreads else None,
            "mean_obi_top5": round(float(np.mean(obis)), 4) if obis else None,
            "venues": sorted({str(x.get("venue", "")) for x in items}),
            "fx_session_state": items[-1].get("fx_session_state") if items else None,
        }

    def _trade_meta(items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {"available": False, "data_mode": "SNAPSHOT_ONLY_NOT_HISTORY", "count": 0, "mean_trade_imbalance": None}
        imbs = [float(x["trade_imbalance"]) for x in items if isinstance(x.get("trade_imbalance"), (int, float))]
        latest_ts = max(pd.to_datetime(x["timestamp_utc"], utc=True) for x in items if x.get("timestamp_utc"))
        return {
            "available": True,
            "data_mode": "SNAPSHOT_ONLY_NOT_HISTORY",
            "count": len(items),
            "latest_utc": latest_ts.isoformat(),
            "age_sec": round(max(0.0, (now_dt - latest_ts).total_seconds()), 1),
            "mean_trade_imbalance": round(float(np.mean(imbs)), 4) if imbs else None,
            "fx_session_state": items[-1].get("fx_session_state") if items else None,
        }

    coll_state_path = intel_root / "orderbook_snapshots" / "collection_state.json"
    coll_meta: dict[str, Any] = {
        "batches_collected": 0,
        "time_span_hours": 0.0,
        "last_run_utc": None,
        "last_successful_collection_utc": None,
        "missing_intervals": 0,
        "consecutive_failures": 0,
        "rate_limit_hits": 0,
        "paused": False,
        "backoff_until_utc": None,
    }
    if coll_state_path.exists():
        try:
            loaded_meta = json.loads(coll_state_path.read_text(encoding="utf-8"))
            if isinstance(loaded_meta, dict):
                coll_meta = {**coll_meta, **loaded_meta}
        except Exception:
            pass
    coll_meta = dict(coll_meta)
    coll_meta["positioning_1h_min_rows"] = pos_min_rows
    coll_meta["estimated_days_to_train_window"] = round(max(0.0, (3000 - pos_min_rows) / 24.0), 1) if pos_min_rows > 0 else None

    # Explicit freshness state & provider health (never masks stale/unavailable feeds as live).
    last_ok_str = coll_meta.get("last_successful_collection_utc") or coll_meta.get("last_run_utc")
    last_ok_age_sec: float | None = None
    freshness_state = "UNAVAILABLE"
    if last_ok_str:
        try:
            last_ok_dt = pd.to_datetime(last_ok_str, utc=True)
            last_ok_age_sec = round(max(0.0, (now_dt - last_ok_dt).total_seconds()), 1)
            if last_ok_age_sec <= 600.0:
                freshness_state = "LIVE"
            elif last_ok_age_sec <= 1800.0:
                freshness_state = "CACHED"
            elif last_ok_age_sec <= 7200.0:
                freshness_state = "DELAYED"
            else:
                freshness_state = "STALE"
        except Exception:
            freshness_state = "UNAVAILABLE"

    def _prov_state(ok_cnt: int, age_s: float | None) -> str:
        if ok_cnt <= 0 or age_s is None:
            return "UNAVAILABLE"
        if age_s <= 600.0:
            return "LIVE"
        if age_s <= 1800.0:
            return "CACHED"
        if age_s <= 7200.0:
            return "DELAYED"
        return "STALE"

    c_snap_m = _snap_meta(crypto_snaps)
    c_tr_m = _trade_meta(crypto_tr)
    f_snap_m = _snap_meta(fx_snaps)
    f_tr_m = _trade_meta(fx_tr)
    fx_closed_now = _is_fx_market_closed(now_dt)
    fx_snap_state = _prov_state(int(f_snap_m.get("count", 0)), f_snap_m.get("age_sec"))
    fx_tr_state = _prov_state(int(f_tr_m.get("count", 0)), f_tr_m.get("age_sec"))
    if fx_closed_now and fx_snap_state == "LIVE":
        fx_snap_state = "MARKET_CLOSED"
    if fx_closed_now and fx_tr_state == "LIVE":
        fx_tr_state = "MARKET_CLOSED"
    provider_health = {
        "CRYPTO_L2": _prov_state(int(c_snap_m.get("count", 0)), c_snap_m.get("age_sec")),
        "CRYPTO_TRADES": _prov_state(int(c_tr_m.get("count", 0)), c_tr_m.get("age_sec")),
        "CRYPTO_POSITIONING": "CACHED" if pos_min_rows > 0 else "UNAVAILABLE",
        "FX_KRAKEN_L2": fx_snap_state,
        "FX_KRAKEN_TRADES": fx_tr_state,
        "QUOTEX_L2": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
    }
    coll_meta["freshness_state"] = freshness_state
    coll_meta["last_successful_age_sec"] = last_ok_age_sec
    coll_meta["provider_health"] = provider_health
    provider_reliability = get_provider_reliability_summary(intelligence_root=intelligence_root)

    return {
        "snapshot_is_continuous_history": False,
        "quotex_l2_status": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
        "freshness_state": freshness_state,
        "provider_health": provider_health,
        "provider_reliability": provider_reliability,
        "accumulation": coll_meta,
        "EXTERNAL_CRYPTO": {
            "historical_orderflow_bars": of_hist,
            "historical_positioning": pos_hist,
            "historical_continuous_l2_depth": "UNAVAILABLE_FREE_PUBLIC_API",
            "live_l2_snapshots": c_snap_m,
            "live_trade_observations": c_tr_m,
        },
        "EXTERNAL_FOREX": {
            "historical_orderflow_bars": "UNAVAILABLE_FREE_SPOT_FX",
            "historical_continuous_l2_depth": "UNAVAILABLE_FREE_SPOT_FX",
            "live_l2_and_tick_snapshots": f_snap_m,
            "live_trade_observations": f_tr_m,
        },
    }


def _parse_series_filename(path: Path) -> tuple[str, str, str, bool] | None:
    """Parse legitimate public CRYPTO/FX parquet filenames; strictly exclude QUOTEX & NSE."""
    name_up = path.name.upper()
    if "QUOTEX" in name_up or "_QX" in name_up or "NSE_" in name_up or "BSE_" in name_up:
        return None
    stem = path.stem
    is_orderflow = stem.endswith("_orderflow")
    core = stem[:-10] if is_orderflow else stem
    parts = core.split("_")
    if len(parts) != 3:
        return None
    prefix, sym, tf = parts[0].upper(), parts[1].upper(), parts[2].lower()
    if prefix not in ("CRYPTO", "FX") or tf not in _TF_SECONDS:
        return None
    return prefix, sym, tf, is_orderflow


def get_provider_reliability_summary(
    *,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Strictly read-only operational reliability, failover, gap & market-closed summary."""
    intel_root = get_intelligence_root(intelligence_root)
    raw_dir = _resolve_raw_dir_for_intelligence(intelligence_root, datasets_raw_dir)
    snap_dir = intel_root / "orderbook_snapshots"
    of_dir = intel_root / "orderflow"
    coll_state_path = snap_dir / "collection_state.json"
    failover_path = snap_dir / "provider_failover_events.jsonl"
    gap_log_path = snap_dir / "gap_recovery_log.json"
    manifest_path = intel_root / "public_acquisition_manifest.json"
    now_dt = datetime.now(UTC)
    fx_closed = _is_fx_market_closed(now_dt)

    coll_meta: dict[str, Any] = {}
    if coll_state_path.exists():
        try:
            loaded = json.loads(coll_state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                coll_meta = loaded
        except Exception:
            pass

    last_ok_str = coll_meta.get("last_successful_collection_utc") or coll_meta.get("last_run_utc")
    last_ok_age_s: float | None = None
    if last_ok_str:
        try:
            last_ok_age_s = round(max(0.0, (now_dt - pd.to_datetime(last_ok_str, utc=True).to_pydatetime()).total_seconds()), 1)
        except Exception:
            last_ok_age_s = None
    freshness_state = _classify_data_status(last_ok_age_s) if last_ok_age_s is not None else "UNAVAILABLE"

    # Read recent persisted failover events (strictly read-only).
    failover_events = _tail_jsonl(failover_path, max_lines=50)[-25:]
    failover_counts: dict[str, int] = {}
    last_errors: dict[str, str] = {}
    for ev in failover_events:
        prim = str(ev.get("primary_provider", "") or "")
        if prim:
            failover_counts[prim] = failover_counts.get(prim, 0) + 1
            if ev.get("last_error"):
                last_errors[prim] = str(ev["last_error"])

    # Read persisted gap recovery log summary.
    gap_recovery_status: dict[str, Any] = {
        "status": "NEVER_RUN",
        "last_run_utc": None,
        "last_recovered_bars": 0,
        "last_symbols_checked": 0,
        "last_gaps_remaining": 0,
        "attempts_total": 0,
        "log_path": str(gap_log_path),
        "log_exists": gap_log_path.exists(),
    }
    if gap_log_path.exists():
        try:
            gl = json.loads(gap_log_path.read_text(encoding="utf-8"))
            if isinstance(gl, dict):
                hist = gl.get("history") if isinstance(gl.get("history"), list) else []
                gap_recovery_status = {
                    "status": str(gl.get("status", "UNKNOWN")),
                    "last_run_utc": gl.get("last_run_utc") or gl.get("run_utc"),
                    "last_recovered_bars": int(gl.get("recovered_bars_total", 0) or 0),
                    "last_symbols_checked": int(gl.get("symbols_attempted", 0) or 0),
                    "last_gaps_remaining": int(gl.get("gaps_remaining_total", 0) or 0),
                    "attempts_total": len(hist) if hist else int(gl.get("attempts_total", 1) or 1),
                    "log_path": str(gap_log_path),
                    "log_exists": True,
                }
        except Exception:
            gap_recovery_status["status"] = "UNREADABLE"

    # Scan persisted CRYPTO/FX parquets read-only for missing intervals & staleness.
    missing_intervals_by_series: dict[str, dict[str, Any]] = {}
    instrument_buckets: dict[str, dict[str, Any]] = {}
    missing_intervals_total = 0
    missing_bars_total = 0
    market_closed_symbols: set[str] = set()
    latest_crypto_bar_age: float | None = None
    latest_fx_bar_age: float | None = None

    scan_paths: list[Path] = []
    if of_dir.exists():
        scan_paths.extend(sorted(of_dir.glob("CRYPTO_*_orderflow.parquet")))
    if raw_dir.exists():
        scan_paths.extend(sorted(raw_dir.glob("CRYPTO_*.parquet")))
        scan_paths.extend(sorted(raw_dir.glob("FX_*.parquet")))

    for p in scan_paths:
        parsed = _parse_series_filename(p)
        if parsed is None:
            continue
        prefix, sym, tf, is_of = parsed
        series_key = f"{prefix}_{sym}_{tf}_orderflow" if is_of else f"{prefix}_{sym}_{tf}"
        ac = "EXTERNAL_FOREX" if prefix == "FX" else "EXTERNAL_CRYPTO"
        canon_sym = f"{prefix}:{sym}"
        tf_sec = _TF_SECONDS[tf]
        if prefix == "FX" and fx_closed:
            market_closed_symbols.add(canon_sym)
        try:
            df_ts = pd.read_parquet(p, columns=["timestamp"])
            full_rows = int(len(df_ts))
            gap = detect_missing_intervals(df_ts.tail(500), tf, asset_class=ac, max_windows=5)
            end_s = gap.get("end_utc")
            age_s: float | None = None
            if end_s:
                age_s = round(max(0.0, (now_dt - pd.to_datetime(end_s, utc=True).to_pydatetime()).total_seconds()), 1)
                if prefix == "CRYPTO":
                    latest_crypto_bar_age = age_s if latest_crypto_bar_age is None else min(latest_crypto_bar_age, age_s)
                else:
                    latest_fx_bar_age = age_s if latest_fx_bar_age is None else min(latest_fx_bar_age, age_s)
            d_status = _classify_data_status(age_s, is_fx=(prefix == "FX"), market_closed=fx_closed, tf_sec=tf_sec)
            miss_cnt = int(gap.get("missing_interval_count", 0))
            miss_bars = int(gap.get("missing_bars_total", 0))
            missing_intervals_total += miss_cnt
            missing_bars_total += miss_bars
            missing_intervals_by_series[series_key] = {
                "data_class": ac,
                "symbol": canon_sym,
                "timeframe": tf,
                "total_rows": full_rows,
                "rows_checked": int(gap.get("valid_rows", 0)),
                "duplicates_dropped": int(gap.get("duplicates_dropped", 0)),
                "missing_interval_count": miss_cnt,
                "missing_bars_total": miss_bars,
                "weekend_closure_gaps_skipped": int(gap.get("weekend_closure_gaps_skipped", 0)),
                "end_utc": end_s,
                "age_sec": age_s,
                "data_status": d_status,
                "gap_windows": gap.get("gap_windows", []),
            }
            bucket = instrument_buckets.setdefault(
                canon_sym,
                {
                    "symbol": canon_sym,
                    "asset_class": ac,
                    "timeframes": set(),
                    "rows_by_tf": {},
                    "latest_timestamp_utc": None,
                    "statuses": [],
                    "missing_intervals": 0,
                    "missing_bars": 0,
                },
            )
            bucket["timeframes"].add(tf)
            # Avoid double-counting paired raw + orderflow files for the same (symbol, timeframe).
            bucket["rows_by_tf"][tf] = max(int(bucket["rows_by_tf"].get(tf, 0)), full_rows)
            if end_s and (bucket["latest_timestamp_utc"] is None or str(end_s) > str(bucket["latest_timestamp_utc"])):
                bucket["latest_timestamp_utc"] = str(end_s)
            bucket["statuses"].append(d_status)
            bucket["missing_intervals"] += miss_cnt
            bucket["missing_bars"] += miss_bars
        except Exception as exc:
            missing_intervals_by_series[series_key] = {
                "data_class": ac,
                "symbol": canon_sym,
                "timeframe": tf,
                "missing_interval_count": 0,
                "missing_bars_total": 0,
                "data_status": "UNAVAILABLE",
                "error": f"{type(exc).__name__}: {exc}",
            }
            bucket = instrument_buckets.setdefault(
                canon_sym,
                {
                    "symbol": canon_sym,
                    "asset_class": ac,
                    "timeframes": set(),
                    "rows_by_tf": {},
                    "latest_timestamp_utc": None,
                    "statuses": [],
                    "missing_intervals": 0,
                    "missing_bars": 0,
                },
            )
            bucket["timeframes"].add(tf)
            bucket["statuses"].append("UNAVAILABLE")

    # Check latest L2 snapshot timestamps per venue for accurate provider status.
    venue_latest_age: dict[str, tuple[str, float]] = {}
    for rec in _tail_jsonl(snap_dir / "live_l2_snapshots.jsonl", max_lines=160):
        if rec.get("status") == "UNAVAILABLE":
            continue
        ven = str(rec.get("venue", "") or "")
        ts_s = rec.get("timestamp_utc")
        if not ven or not ts_s:
            continue
        try:
            age_v = round(max(0.0, (now_dt - pd.to_datetime(ts_s, utc=True).to_pydatetime()).total_seconds()), 1)
            prev = venue_latest_age.get(ven)
            if prev is None or age_v < prev[1]:
                venue_latest_age[ven] = (str(ts_s), age_v)
        except Exception:
            continue

    # Manifest timestamp check for FRED macro status.
    fred_last_ok: str | None = None
    fred_age: float | None = None
    macro_manifest = intel_root / "macro" / "fred_macro_manifest.json"
    if macro_manifest.exists():
        try:
            mm = json.loads(macro_manifest.read_text(encoding="utf-8"))
            fred_last_ok = mm.get("updated_at_utc")
            if fred_last_ok:
                fred_age = round(max(0.0, (now_dt - pd.to_datetime(fred_last_ok, utc=True).to_pydatetime()).total_seconds()), 1)
        except Exception:
            pass

    acq_status = None
    if manifest_path.exists():
        try:
            am = json.loads(manifest_path.read_text(encoding="utf-8"))
            acq_status = am.get("completed_at_utc") or am.get("started_at_utc")
        except Exception:
            pass

    if freshness_state == "UNAVAILABLE":
        cand_ages = [a for a in (latest_crypto_bar_age, latest_fx_bar_age) if a is not None]
        if cand_ages:
            freshness_state = _classify_data_status(min(cand_ages), tf_sec=3600)

    def _ven_entry(
        prov_id: str,
        role: str,
        secondary: str | None,
        *,
        is_fx: bool = False,
        is_proxy: bool = False,
        fallback_age: float | None = None,
        fallback_ts: str | None = None,
        missing_intervals: int = 0,
        note: str | None = None,
    ) -> dict[str, Any]:
        ts_age = venue_latest_age.get(prov_id)
        last_ts = ts_age[0] if ts_age else fallback_ts
        age_val = ts_age[1] if ts_age else fallback_age
        status = _classify_data_status(
            age_val,
            is_fx=is_fx,
            market_closed=fx_closed if is_fx else False,
            is_proxy_or_ref=is_proxy,
        )
        fc = int(failover_counts.get(prov_id, 0))
        rl = int(coll_meta.get("rate_limit_hits", 0) or 0) if prov_id in ("BINANCE_VISION_SPOT", "BINANCE_VISION", "KRAKEN_FX", "KRAKEN_FX_DIRECT") else 0
        cf = int(coll_meta.get("consecutive_failures", 0) or 0) if prov_id in ("BINANCE_VISION_SPOT", "BINANCE_FAPI_DERIVATIVES", "KRAKEN_FX_DIRECT") else 0
        rel_score, rel_components = _compute_provider_reliability_score(
            data_status=status,
            age_sec=age_val,
            has_observed_data=(last_ts is not None or age_val is not None),
            failover_count=fc,
            rate_limit_hits=rl,
            missing_intervals=missing_intervals,
            consecutive_failures=cf,
        )
        return {
            "provider": prov_id,
            "role": role,
            "data_status": status,
            "reliability_score": rel_score,
            "reliability_score_components": rel_components,
            "secondary_failover": secondary,
            "last_ok_utc": last_ts,
            "age_sec": age_val,
            "failover_count": fc,
            "rate_limit_hits": rl,
            "missing_intervals": int(missing_intervals),
            "last_error": last_errors.get(prov_id),
            "note": note,
        }

    crypto_missing_intervals = sum(
        int(v.get("missing_interval_count", 0))
        for v in missing_intervals_by_series.values()
        if v.get("data_class") == "EXTERNAL_CRYPTO"
    )
    fx_missing_intervals = sum(
        int(v.get("missing_interval_count", 0))
        for v in missing_intervals_by_series.values()
        if v.get("data_class") == "EXTERNAL_FOREX"
    )

    bin_spot_ts, bin_spot_age = venue_latest_age.get("BINANCE_VISION", (None, latest_crypto_bar_age))
    kraken_fx_ts, kraken_fx_age = venue_latest_age.get("KRAKEN_FX", (None, latest_fx_bar_age))
    ecb_status = "MARKET_CLOSED" if fx_closed else ("DELAYED" if acq_status else "UNAVAILABLE")
    ecb_score, ecb_components = _compute_provider_reliability_score(
        data_status=ecb_status,
        age_sec=None,
        has_observed_data=(acq_status is not None),
    )
    providers = {
        "BINANCE_VISION_SPOT": _ven_entry(
            "BINANCE_VISION_SPOT",
            "PRIMARY",
            "KRAKEN_PUBLIC_OHLC",
            fallback_age=bin_spot_age,
            fallback_ts=bin_spot_ts or acq_status,
            missing_intervals=crypto_missing_intervals,
            note="Spot OHLCV + taker-buy orderflow (24/7).",
        ),
        "KRAKEN_PUBLIC_OHLC": _ven_entry(
            "KRAKEN_PUBLIC_OHLC",
            "SECONDARY",
            None,
            is_proxy=True,
            fallback_age=venue_latest_age.get("KRAKEN", (None, None))[1],
            fallback_ts=venue_latest_age.get("KRAKEN", (None, None))[0],
            note="OHLCV failover only; Binance taker-buy fields left NaN.",
        ),
        "BINANCE_FAPI_DERIVATIVES": _ven_entry(
            "BINANCE_FAPI_DERIVATIVES",
            "PRIMARY",
            None,
            note="Futures funding & OI/positioning REST window (<=30d).",
        ),
        "COINBASE_EXCHANGE": _ven_entry(
            "COINBASE_EXCHANGE",
            "SECONDARY",
            None,
            note="BTC-USD live L2 depth snapshot reference.",
        ),
        "KRAKEN_FX_DIRECT": _ven_entry(
            "KRAKEN_FX_DIRECT",
            "PRIMARY",
            "ECB_SDMX_OFFICIAL",
            is_fx=True,
            fallback_age=kraken_fx_age,
            fallback_ts=kraken_fx_ts or acq_status,
            missing_intervals=fx_missing_intervals,
            note="Interbank FX quotes/candles; CLOSED Fri 22:00 - Sun 21:00 UTC.",
        ),
        "ECB_SDMX_OFFICIAL": {
            "provider": "ECB_SDMX_OFFICIAL",
            "role": "SECONDARY",
            "data_status": ecb_status,
            "reliability_score": ecb_score,
            "reliability_score_components": ecb_components,
            "secondary_failover": None,
            "last_ok_utc": acq_status,
            "age_sec": None,
            "failover_count": 0,
            "rate_limit_hits": 0,
            "missing_intervals": 0,
            "last_error": None,
            "note": "Daily EUR reference fixing only (never labeled LIVE).",
        },
        "FRED_MACRO": _ven_entry(
            "FRED_MACRO",
            "REFERENCE",
            None,
            is_proxy=True,
            fallback_age=fred_age,
            fallback_ts=fred_last_ok,
            note="Publication-lagged macro panel.",
        ),
        "QUOTEX_L2": {
            "provider": "QUOTEX_L2",
            "role": "UNAVAILABLE",
            "data_status": "UNAVAILABLE",
            "reliability_score": 0.0,
            "reliability_score_components": {"base": 0.0, "freshness": 0.0, "gaps": 0.0, "failovers": 0.0, "rate_limits": 0.0, "failures": 0.0},
            "secondary_failover": None,
            "last_ok_utc": None,
            "age_sec": None,
            "failover_count": 0,
            "rate_limit_hits": 0,
            "missing_intervals": 0,
            "last_error": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
            "note": "Strictly quarantined; no unofficial Quotex API used.",
        },
    }

    # Aggregate reliability score across active non-quarantined primary/reference providers.
    scored_keys = ("BINANCE_VISION_SPOT", "BINANCE_FAPI_DERIVATIVES", "KRAKEN_FX_DIRECT", "FRED_MACRO")
    active_scores = [float(providers[k]["reliability_score"]) for k in scored_keys if k in providers]
    overall_reliability_score = round(sum(active_scores) / len(active_scores), 1) if active_scores else 0.0

    # Strictly read-only positioning dataset readiness check (target = 3000 1h rows).
    pos_series_1h_rows: dict[str, int] = {}
    if of_dir.exists():
        for p_pos in sorted(of_dir.glob("CRYPTO_*_1h_positioning.parquet")):
            try:
                d_pos = pd.read_parquet(p_pos, columns=["timestamp"])
                pos_series_1h_rows[p_pos.stem] = int(len(d_pos))
            except Exception:
                continue
    target_train_rows = 3000
    cur_1h_min = min(pos_series_1h_rows.values()) if pos_series_1h_rows else 0
    if cur_1h_min >= target_train_rows:
        pos_ready_status = "READY_FOR_TRAIN"
        est_days = 0.0
    elif cur_1h_min > 0:
        pos_ready_status = "ACCUMULATING"
        est_days = round((target_train_rows - cur_1h_min) / 24.0, 1)
    else:
        pos_ready_status = "UNAVAILABLE"
        est_days = None
    pos_progress_pct = round(min(100.0, float(cur_1h_min) / float(target_train_rows) * 100.0), 1) if cur_1h_min > 0 else 0.0
    positioning_readiness = {
        "current_1h_min_rows": int(cur_1h_min),
        "target_train_rows": int(target_train_rows),
        "progress_pct": pos_progress_pct,
        "estimated_days_to_train_window": est_days,
        "readiness_status": pos_ready_status,
        "series_1h_rows": pos_series_1h_rows,
    }

    _status_rank = {
        "LIVE": 0,
        "CACHED": 1,
        "DELAYED": 2,
        "MARKET_CLOSED": 3,
        "STALE": 4,
        "UNAVAILABLE": 5,
    }
    availability_by_instrument: dict[str, dict[str, Any]] = {}
    for sym_key in sorted(instrument_buckets.keys()):
        b = instrument_buckets[sym_key]
        statuses = b["statuses"] or ["UNAVAILABLE"]
        best_status = min(statuses, key=lambda s: _status_rank.get(str(s), 9))
        availability_by_instrument[sym_key] = {
            "symbol": b["symbol"],
            "asset_class": b["asset_class"],
            "timeframes": sorted(b["timeframes"]),
            "total_rows": int(sum(b["rows_by_tf"].values())),
            "latest_timestamp_utc": b["latest_timestamp_utc"],
            "data_status": best_status,
            "missing_intervals": int(b["missing_intervals"]),
            "missing_bars": int(b["missing_bars"]),
        }
    availability_by_instrument["QUOTEX"] = {
        "symbol": "QUOTEX",
        "asset_class": "QUOTEX_ISOLATED",
        "timeframes": [],
        "total_rows": 0,
        "latest_timestamp_utc": None,
        "data_status": "IMPORT_ONLY_ISOLATED",
        "missing_intervals": 0,
        "missing_bars": 0,
        "proxies_used": False,
        "l2_status": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
    }

    return {
        "freshness_state": freshness_state,
        "overall_reliability_score": overall_reliability_score,
        "reliability_score_providers": list(scored_keys),
        "providers_excluded_from_score": ["QUOTEX_L2"],
        "providers": providers,
        "positioning_readiness": positioning_readiness,
        "availability_by_instrument": availability_by_instrument,
        "failover_events": failover_events,
        "missing_intervals_by_series": missing_intervals_by_series,
        "missing_intervals_total": int(missing_intervals_total),
        "missing_bars_total": int(missing_bars_total),
        "gap_recovery_status": gap_recovery_status,
        "market_closed_symbols": sorted(market_closed_symbols),
        "fx_market_closed": fx_closed,
        "snapshot_is_continuous_history": False,
        "quotex_isolated": True,
        "quotex_l2_status": "UNAVAILABLE_NO_OFFICIAL_INTERFACE",
    }


def recover_missing_market_data_gaps(
    *,
    intelligence_root: Path | str | None = None,
    max_symbols: int = 6,
    lookback_bars: int = 200,
    datasets_raw_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Bounded single-flight incremental OHLCV gap recovery from legitimate public providers.

    Strictly preserves Quotex isolation (never touches QUOTEX/NSE files), never fabricates
    L2 snapshots (`snapshot_is_continuous_history=False`), deduplicates and merges atomically
    without overwriting richer existing rows with secondary NaNs, logs runs to
    `gap_recovery_log.json`, and degrades gracefully when offline or rate-limited.
    """
    intel_root = _ensure_dirs(intelligence_root)
    raw_dir = _resolve_raw_dir_for_intelligence(intelligence_root, datasets_raw_dir)
    snap_dir = intel_root / "orderbook_snapshots"
    of_dir = intel_root / "orderflow"
    lock_path = snap_dir / "gap_recovery.lock"
    log_path = snap_dir / "gap_recovery_log.json"
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    fx_closed = _is_fx_market_closed(now_dt)

    cap_symbols = max(1, min(int(max_symbols), 24))
    cap_lookback = max(10, min(int(lookback_bars), 2000))

    def _acquire_gap_lock() -> bool:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"pid": os.getpid(), "ts_utc": now_iso}).encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            return False

    if not _acquire_gap_lock():
        reclaimed = False
        try:
            meta = json.loads(lock_path.read_text(encoding="utf-8"))
            lk_pid = int(meta.get("pid", -1))
            lk_age = (now_dt - pd.to_datetime(meta.get("ts_utc"), utc=True).to_pydatetime()).total_seconds()
            if lk_age > 900.0 or not _pid_is_alive(lk_pid):
                lock_path.unlink(missing_ok=True)
                reclaimed = _acquire_gap_lock()
        except Exception:
            try:
                if (now_dt.timestamp() - lock_path.stat().st_mtime) > 900.0:
                    lock_path.unlink(missing_ok=True)
                    reclaimed = _acquire_gap_lock()
            except Exception:
                pass
        if not reclaimed:
            return {
                "status": "SKIPPED_ALREADY_RUNNING",
                "run_utc": now_iso,
                "max_symbols": cap_symbols,
                "lookback_bars": cap_lookback,
                "series_scanned": 0,
                "series_with_gaps": 0,
                "symbols_attempted": 0,
                "recovered_bars_total": 0,
                "gaps_remaining_total": 0,
                "failover_events_count": 0,
                "rate_limit_hits": 0,
                "unrecoverable_reason_counts": {},
                "excluded_isolated_series": [],
                "series_results": {},
                "snapshot_is_continuous_history": False,
                "quotex_isolated": True,
                "log_path": str(log_path),
            }

    try:
        candidates: list[dict[str, Any]] = []
        scan_paths: list[Path] = []
        excluded_isolated_series: list[str] = []
        if of_dir.exists():
            scan_paths.extend(sorted(of_dir.glob("CRYPTO_*_orderflow.parquet")))
        if raw_dir.exists():
            scan_paths.extend(sorted(raw_dir.glob("CRYPTO_*.parquet")))
            scan_paths.extend(sorted(raw_dir.glob("FX_*.parquet")))
            for iso_p in sorted(raw_dir.glob("*.parquet")):
                name_up = iso_p.name.upper()
                if any(tok in name_up for tok in ("QUOTEX", "_QX", "NSE_", "BSE_")):
                    excluded_isolated_series.append(iso_p.name)

        series_scanned = 0
        for p in scan_paths:
            parsed = _parse_series_filename(p)
            if parsed is None:
                name_up = p.name.upper()
                if any(tok in name_up for tok in ("QUOTEX", "_QX", "NSE_", "BSE_")) and p.name not in excluded_isolated_series:
                    excluded_isolated_series.append(p.name)
                continue
            prefix, sym, tf, is_of = parsed
            series_scanned += 1
            ac = "EXTERNAL_FOREX" if prefix == "FX" else "EXTERNAL_CRYPTO"
            try:
                df_ts = pd.read_parquet(p, columns=["timestamp"])
                gap = detect_missing_intervals(df_ts.tail(cap_lookback), tf, asset_class=ac, max_windows=10)
            except Exception:
                continue
            if int(gap.get("missing_interval_count", 0)) > 0:
                series_key = f"{prefix}_{sym}_{tf}_orderflow" if is_of else f"{prefix}_{sym}_{tf}"
                candidates.append({
                    "series_key": series_key,
                    "path": p,
                    "prefix": prefix,
                    "sym": sym,
                    "tf": tf,
                    "is_orderflow": is_of,
                    "asset_class": ac,
                    "gap": gap,
                })

        # Prioritize most recently updated series with smallest gaps first (bounded recovery).
        candidates.sort(key=lambda c: (int(c["gap"]["missing_bars_total"]), c["series_key"]))
        selected = candidates[:cap_symbols]

        series_results: dict[str, dict[str, Any]] = {}
        recovered_bars_total = 0
        gaps_remaining_total = 0
        failover_events_count = 0
        rate_limit_hits = 0
        any_success = False
        any_failure = False

        fx_mgr = None
        if any(c["prefix"] == "FX" for c in selected):
            try:
                from forex.providers.manager import ForexProviderManager
                fx_mgr = ForexProviderManager.get_instance()
            except Exception as exc:
                logger.warning("ForexProviderManager unavailable during gap recovery", error=str(exc))
                fx_mgr = None

        with _http_client() as client:
            for item in selected:
                skey = item["series_key"]
                path: Path = item["path"]
                prefix = item["prefix"]
                sym = item["sym"]
                tf = item["tf"]
                is_of = bool(item["is_orderflow"])
                ac = item["asset_class"]
                tf_sec = _TF_SECONDS[tf]
                tf_ms = tf_sec * 1000
                gap_before = item["gap"]
                windows = gap_before.get("gap_windows") or []
                if not windows:
                    continue

                try:
                    existing_df = pd.read_parquet(path)
                except Exception as exc:
                    any_failure = True
                    series_results[skey] = {
                        "status": "READ_ERROR",
                        "data_status": "UNAVAILABLE",
                        "error": f"{type(exc).__name__}: {exc}",
                        "recovered_bars": 0,
                        "gaps_before": int(gap_before["missing_interval_count"]),
                        "gaps_remaining": int(gap_before["missing_interval_count"]),
                    }
                    gaps_remaining_total += int(gap_before["missing_interval_count"])
                    continue

                prev_rows = int(len(existing_df))
                if prefix == "CRYPTO":
                    earliest_win = pd.to_datetime(windows[0]["expected_start_utc"], utc=True)
                    latest_win = pd.to_datetime(windows[-1]["expected_end_utc"], utc=True)
                    span_bars = max(1, int((latest_win - earliest_win).total_seconds() // tf_sec) + 1)
                    if span_bars > cap_lookback:
                        latest_win = earliest_win + timedelta(seconds=cap_lookback * tf_sec)
                    start_ms = int(earliest_win.timestamp() * 1000)
                    end_ms = int(latest_win.timestamp() * 1000)

                    backfill_df, fetch_meta = _fetch_crypto_klines_with_failover(
                        client,
                        sym,
                        tf,
                        start_ms,
                        end_ms,
                        max_attempts=2,
                        now_utc=now_dt,
                    )
                    if fetch_meta.get("failover_used"):
                        failover_events_count += 1
                        _record_failover_event(
                            {
                                "track": "GAP_RECOVERY_CRYPTO",
                                "symbol": f"CRYPTO:{sym}",
                                "timeframe": tf,
                                "primary_provider": fetch_meta.get("primary_provider"),
                                "provider_used": fetch_meta.get("provider_used"),
                                "attempts": fetch_meta.get("attempts"),
                                "last_error": fetch_meta.get("last_error"),
                                "error_class": fetch_meta.get("error_class"),
                                "rate_limited": fetch_meta.get("rate_limited"),
                                "data_status": fetch_meta.get("data_status"),
                            },
                            intelligence_root=intel_root,
                        )
                    if fetch_meta.get("rate_limited"):
                        rate_limit_hits += 1

                    if backfill_df.empty:
                        any_failure = True
                        status_lbl = "RATE_LIMITED" if fetch_meta.get("rate_limited") else ("FAILED_OFFLINE" if fetch_meta.get("last_error") else "NO_DATA_RETURNED")
                        rem_cnt = int(gap_before["missing_interval_count"])
                        gaps_remaining_total += rem_cnt
                        unrec_reason = _classify_unrecoverable_reason(
                            gaps_remaining=rem_cnt,
                            prefix=prefix,
                            timeframe=tf,
                            remaining_gap_windows=windows,
                            rate_limited=bool(fetch_meta.get("rate_limited", False)),
                            last_error=fetch_meta.get("last_error"),
                            error_class=fetch_meta.get("error_class"),
                        )
                        series_results[skey] = {
                            "status": status_lbl,
                            "data_status": "UNAVAILABLE",
                            "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                            "failover_used": bool(fetch_meta.get("failover_used", False)),
                            "attempts": int(fetch_meta.get("attempts", 0)),
                            "last_error": fetch_meta.get("last_error"),
                            "error_class": fetch_meta.get("error_class"),
                            "recovered_bars": 0,
                            "gaps_before": rem_cnt,
                            "gaps_remaining": rem_cnt,
                            "unrecoverable_reason": unrec_reason,
                        }
                        continue

                    if is_of:
                        backfill_df = backfill_df.copy()
                        backfill_df["canonical_symbol"] = f"CRYPTO:{sym}"
                        backfill_df["provenance"] = (
                            "BINANCE_VISION_GAP_RECOVERY"
                            if not fetch_meta.get("failover_used")
                            else "KRAKEN_PUBLIC_OHLC_GAP_RECOVERY_NO_ORDERFLOW"
                        )
                    else:
                        keep_cols = ["timestamp", "open", "high", "low", "close", "volume"]
                        backfill_df = backfill_df[keep_cols].copy()
                        backfill_df["timeframe"] = tf
                        backfill_df["is_closed"] = True

                    merged = _merge_preserving_existing_rows(existing_df, backfill_df)
                    merged_clean, _ = _validate_and_normalize_ohlcv(merged, tf, now_utc=now_dt)
                    if not merged_clean.empty:
                        _atomic_write_parquet(path, merged_clean)
                    final_df = merged_clean if not merged_clean.empty else merged
                    gap_after = detect_missing_intervals(final_df.tail(cap_lookback + len(backfill_df)), tf, asset_class=ac, max_windows=10)
                    rec_bars = max(0, int(len(final_df)) - prev_rows)
                    recovered_bars_total += rec_bars
                    rem = int(gap_after["missing_interval_count"])
                    gaps_remaining_total += rem
                    if rec_bars > 0:
                        any_success = True
                    else:
                        any_failure = True
                    unrec_reason = _classify_unrecoverable_reason(
                        gaps_remaining=rem,
                        prefix=prefix,
                        timeframe=tf,
                        remaining_gap_windows=gap_after.get("gap_windows") or [],
                        rate_limited=bool(fetch_meta.get("rate_limited", False)),
                        last_error=fetch_meta.get("last_error"),
                        error_class=fetch_meta.get("error_class"),
                    )
                    series_results[skey] = {
                        "status": "RECOVERED" if (rec_bars > 0 and rem == 0) else ("PARTIALLY_RECOVERED" if rec_bars > 0 else "NO_MISSING_SLOTS_FILLED"),
                        "data_status": str(fetch_meta.get("data_status", "DELAYED")),
                        "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 0)),
                        "last_error": fetch_meta.get("last_error"),
                        "recovered_bars": rec_bars,
                        "gaps_before": int(gap_before["missing_interval_count"]),
                        "gaps_remaining": rem,
                        "unrecoverable_reason": unrec_reason,
                    }
                else:
                    # EXTERNAL_FOREX gap recovery via existing ForexProviderManager adapters only.
                    if fx_mgr is None:
                        any_failure = True
                        rem_cnt = int(gap_before["missing_interval_count"])
                        gaps_remaining_total += rem_cnt
                        series_results[skey] = {
                            "status": "PROVIDER_UNAVAILABLE",
                            "data_status": "MARKET_CLOSED" if fx_closed else "UNAVAILABLE",
                            "provider_used": "NONE",
                            "failover_used": False,
                            "attempts": 0,
                            "last_error": "ForexProviderManager unavailable",
                            "recovered_bars": 0,
                            "gaps_before": rem_cnt,
                            "gaps_remaining": rem_cnt,
                            "unrecoverable_reason": "OFFLINE_OR_RATE_LIMITED",
                        }
                        continue

                    contracts, fetch_meta = _fetch_forex_candles_with_failover(
                        sym,
                        tf,
                        limit=min(720, cap_lookback),
                        manager=fx_mgr,
                        now_utc=now_dt,
                    )
                    if fetch_meta.get("failover_used"):
                        failover_events_count += 1
                        _record_failover_event(
                            {
                                "track": "GAP_RECOVERY_FOREX",
                                "symbol": f"FX:{sym}",
                                "timeframe": tf,
                                "primary_provider": fetch_meta.get("primary_provider"),
                                "provider_used": fetch_meta.get("provider_used"),
                                "attempts": fetch_meta.get("attempts"),
                                "last_error": fetch_meta.get("last_error"),
                                "error_class": fetch_meta.get("error_class"),
                                "rate_limited": fetch_meta.get("rate_limited"),
                                "data_status": fetch_meta.get("data_status"),
                            },
                            intelligence_root=intel_root,
                        )
                    if fetch_meta.get("rate_limited"):
                        rate_limit_hits += 1

                    new_rows = [
                        {
                            "timestamp": pd.to_datetime(c.timestamp_utc, utc=True),
                            "open": float(c.open),
                            "high": float(c.high),
                            "low": float(c.low),
                            "close": float(c.close),
                            "volume": float(c.volume) if getattr(c, "volume", None) is not None else np.nan,
                            "timeframe": tf,
                            "is_closed": bool(getattr(c, "is_closed", True)),
                        }
                        for c in contracts
                        if bool(getattr(c, "is_closed", True))
                    ]
                    new_fx, _ = _validate_and_normalize_ohlcv(pd.DataFrame(new_rows), tf, now_utc=now_dt)
                    new_fx, _ = _sanitize_forex_ohlcv(new_fx, tf, drop_yahoo_flat=True, weekday_only_daily=True)
                    if new_fx.empty:
                        any_failure = True
                        rem_cnt = int(gap_before["missing_interval_count"])
                        gaps_remaining_total += rem_cnt
                        unrec_reason = _classify_unrecoverable_reason(
                            gaps_remaining=rem_cnt,
                            prefix=prefix,
                            timeframe=tf,
                            remaining_gap_windows=windows,
                            rate_limited=bool(fetch_meta.get("rate_limited", False)),
                            last_error=fetch_meta.get("last_error"),
                            error_class=fetch_meta.get("error_class"),
                        )
                        series_results[skey] = {
                            "status": "FAILED_OFFLINE" if fetch_meta.get("last_error") else "NO_DATA_RETURNED",
                            "data_status": "MARKET_CLOSED" if fx_closed else "UNAVAILABLE",
                            "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                            "failover_used": bool(fetch_meta.get("failover_used", False)),
                            "attempts": int(fetch_meta.get("attempts", 0)),
                            "last_error": fetch_meta.get("last_error"),
                            "recovered_bars": 0,
                            "gaps_before": rem_cnt,
                            "gaps_remaining": rem_cnt,
                            "unrecoverable_reason": unrec_reason,
                        }
                        continue

                    # Price-continuity sanity check before merging FX backfill.
                    if not existing_df.empty and "close" in existing_df.columns:
                        ref_px = float(pd.to_numeric(existing_df["close"], errors="coerce").dropna().median())
                        new_px = float(new_fx["close"].median())
                        if ref_px > 0 and abs(new_px - ref_px) / ref_px > 0.35:
                            any_failure = True
                            rem_cnt = int(gap_before["missing_interval_count"])
                            gaps_remaining_total += rem_cnt
                            series_results[skey] = {
                                "status": "REJECTED_CONTINUITY_CHECK",
                                "data_status": str(fetch_meta.get("data_status", "UNAVAILABLE")),
                                "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                                "failover_used": bool(fetch_meta.get("failover_used", False)),
                                "attempts": int(fetch_meta.get("attempts", 0)),
                                "last_error": "Backfill median price diverges >35% from existing series",
                                "recovered_bars": 0,
                                "gaps_before": rem_cnt,
                                "gaps_remaining": rem_cnt,
                                "unrecoverable_reason": "PROVIDER_NO_DATA_FOR_WINDOW",
                            }
                            continue

                    # Strictly keep FX backfill bars inside detected gap windows (never create tail-jump gaps).
                    in_gap_mask = pd.Series(False, index=new_fx.index)
                    half_tf = timedelta(seconds=tf_sec * 0.5)
                    for win in windows:
                        try:
                            w_start = pd.to_datetime(win["expected_start_utc"], utc=True) - half_tf
                            w_end = pd.to_datetime(win["expected_end_utc"], utc=True) + half_tf
                            in_gap_mask |= (new_fx["timestamp"] >= w_start) & (new_fx["timestamp"] <= w_end)
                        except Exception:
                            continue
                    new_fx_in_gaps = new_fx[in_gap_mask].copy()
                    if new_fx_in_gaps.empty:
                        any_failure = True
                        rem_cnt = int(gap_before["missing_interval_count"])
                        gaps_remaining_total += rem_cnt
                        unrec_reason = _classify_unrecoverable_reason(
                            gaps_remaining=rem_cnt,
                            prefix=prefix,
                            timeframe=tf,
                            remaining_gap_windows=windows,
                            rate_limited=bool(fetch_meta.get("rate_limited", False)),
                            last_error=fetch_meta.get("last_error"),
                            error_class=fetch_meta.get("error_class"),
                        )
                        series_results[skey] = {
                            "status": "NO_MISSING_SLOTS_FILLED",
                            "data_status": str(fetch_meta.get("data_status", "MARKET_CLOSED" if fx_closed else "DELAYED")),
                            "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                            "failover_used": bool(fetch_meta.get("failover_used", False)),
                            "attempts": int(fetch_meta.get("attempts", 0)),
                            "last_error": fetch_meta.get("last_error"),
                            "recovered_bars": 0,
                            "gaps_before": rem_cnt,
                            "gaps_remaining": rem_cnt,
                            "unrecoverable_reason": unrec_reason,
                        }
                        continue

                    merged = _merge_preserving_existing_rows(existing_df, new_fx_in_gaps)
                    merged_clean, _ = _validate_and_normalize_ohlcv(merged, tf, now_utc=now_dt)
                    merged_clean, _ = _sanitize_forex_ohlcv(merged_clean, tf, drop_yahoo_flat=True, weekday_only_daily=True)
                    if not merged_clean.empty:
                        _atomic_write_parquet(path, merged_clean)
                    final_df = merged_clean if not merged_clean.empty else merged
                    gap_after = detect_missing_intervals(final_df.tail(cap_lookback + len(new_fx)), tf, asset_class=ac, max_windows=10)
                    rec_bars = max(0, int(len(final_df)) - prev_rows)
                    recovered_bars_total += rec_bars
                    rem = int(gap_after["missing_interval_count"])
                    gaps_remaining_total += rem
                    if rec_bars > 0:
                        any_success = True
                    else:
                        any_failure = True
                    unrec_reason = _classify_unrecoverable_reason(
                        gaps_remaining=rem,
                        prefix=prefix,
                        timeframe=tf,
                        remaining_gap_windows=gap_after.get("gap_windows") or [],
                        rate_limited=bool(fetch_meta.get("rate_limited", False)),
                        last_error=fetch_meta.get("last_error"),
                        error_class=fetch_meta.get("error_class"),
                    )
                    series_results[skey] = {
                        "status": "RECOVERED" if (rec_bars > 0 and rem == 0) else ("PARTIALLY_RECOVERED" if rec_bars > 0 else "NO_MISSING_SLOTS_FILLED"),
                        "data_status": str(fetch_meta.get("data_status", "MARKET_CLOSED" if fx_closed else "DELAYED")),
                        "provider_used": str(fetch_meta.get("provider_used", "NONE")),
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 0)),
                        "last_error": fetch_meta.get("last_error"),
                        "recovered_bars": rec_bars,
                        "gaps_before": int(gap_before["missing_interval_count"]),
                        "gaps_remaining": rem,
                        "unrecoverable_reason": unrec_reason,
                    }

        unrec_counts: dict[str, int] = {}
        for sr in series_results.values():
            ur = sr.get("unrecoverable_reason")
            if ur:
                unrec_counts[str(ur)] = unrec_counts.get(str(ur), 0) + 1

        if not selected:
            overall_status = "NO_GAPS"
        elif any_success and not any_failure:
            overall_status = "COMPLETED"
        elif any_success and any_failure:
            overall_status = "PARTIAL"
        else:
            overall_status = "OFFLINE_OR_FAILED"

        run_record = {
            "status": overall_status,
            "run_utc": now_iso,
            "last_run_utc": now_iso,
            "max_symbols": cap_symbols,
            "lookback_bars": cap_lookback,
            "series_scanned": series_scanned,
            "series_with_gaps": len(candidates),
            "symbols_attempted": len(selected),
            "recovered_bars_total": recovered_bars_total,
            "gaps_remaining_total": gaps_remaining_total,
            "failover_events_count": failover_events_count,
            "rate_limit_hits": rate_limit_hits,
            "unrecoverable_reason_counts": unrec_counts,
            "excluded_isolated_series": excluded_isolated_series,
            "series_results": series_results,
            "snapshot_is_continuous_history": False,
            "quotex_isolated": True,
        }

        prev_hist: list[dict[str, Any]] = []
        if log_path.exists():
            try:
                old_log = json.loads(log_path.read_text(encoding="utf-8"))
                if isinstance(old_log, dict) and isinstance(old_log.get("history"), list):
                    prev_hist = list(old_log["history"])
            except Exception:
                prev_hist = []
        compact_entry = {k: v for k, v in run_record.items() if k != "series_results"}
        compact_entry["series_keys"] = sorted(series_results.keys())
        prev_hist.append(compact_entry)
        persisted = {**run_record, "attempts_total": len(prev_hist), "history": prev_hist[-50:]}
        _atomic_write_json(log_path, persisted)

        run_record["log_path"] = str(log_path)
        return run_record
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except Exception:
            pass


def _default_collection_state() -> dict[str, Any]:
    return {
        "batches_collected": 0,
        "first_run_utc": None,
        "last_run_utc": None,
        "last_successful_collection_utc": None,
        "time_span_hours": 0.0,
        "missing_intervals": 0,
        "consecutive_failures": 0,
        "rate_limit_hits": 0,
        "paused": False,
        "backoff_until_utc": None,
    }


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # Never call os.kill(pid, 0) on Windows: signal 0 is CTRL_C_EVENT!
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                # ERROR_ACCESS_DENIED (5) means process exists but we lack query access.
                return ctypes.get_last_error() == 5
            try:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return int(exit_code.value) == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def set_microstructure_collector_paused(
    paused: bool,
    *,
    intelligence_root: Path | str | None = None,
) -> dict[str, Any]:
    """Persist collector pause/resume flag cleanly across application restarts."""
    intel_root = _ensure_dirs(intelligence_root)
    snap_dir = intel_root / "orderbook_snapshots"
    assert_isolated_storage_write(snap_dir)
    snap_dir.mkdir(parents=True, exist_ok=True)
    state_path = snap_dir / "collection_state.json"
    state = _default_collection_state()
    if state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = {**state, **loaded}
        except Exception:
            pass
    state["paused"] = bool(paused)
    state["pause_updated_utc"] = datetime.now(UTC).isoformat()
    _atomic_write_json(state_path, state)
    return state


def collect_scheduled_microstructure_tick(
    *,
    min_interval_sec: float = 300.0,
    include_positioning: bool = True,
    include_trades: bool = True,
    ignore_pause: bool = False,
    intelligence_root: Path | str | None = None,
) -> dict[str, Any]:
    """Single-flight cooldown/backoff-guarded collector with crash-safe lock recovery & pause persistence."""
    intel_root = _ensure_dirs(intelligence_root)
    snap_dir = intel_root / "orderbook_snapshots"
    assert_isolated_storage_write(snap_dir)
    snap_dir.mkdir(parents=True, exist_ok=True)
    lock_path = snap_dir / "microstructure_collector.lock"
    state_path = snap_dir / "collection_state.json"
    now_dt = datetime.now(UTC)

    state = _default_collection_state()
    if state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = {**state, **loaded}
        except Exception:
            pass

    if bool(state.get("paused", False)) and not ignore_pause:
        return {"status": "SKIPPED_PAUSED", "state": state}

    backoff_until_s = state.get("backoff_until_utc")
    if backoff_until_s:
        try:
            bo_dt = pd.to_datetime(backoff_until_s, utc=True)
            if now_dt < bo_dt:
                rem = round((bo_dt - now_dt).total_seconds(), 1)
                return {"status": "SKIPPED_BACKOFF", "remaining_sec": rem, "backoff_until_utc": backoff_until_s, "state": state}
        except Exception:
            pass

    elapsed_since_last: float | None = None
    if state.get("last_run_utc"):
        try:
            elapsed_since_last = (now_dt - pd.to_datetime(state["last_run_utc"], utc=True)).total_seconds()
            if elapsed_since_last < float(min_interval_sec):
                return {"status": "SKIPPED_COOLDOWN", "elapsed_sec": round(elapsed_since_last, 1), "min_interval_sec": min_interval_sec, "state": state}
        except Exception:
            pass

    # Crash-safe single-flight lock (reclaim stale locks from crashed/terminated processes).
    def _acquire_lock() -> bool:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"pid": os.getpid(), "ts_utc": now_dt.isoformat()}).encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            return False

    if not _acquire_lock():
        reclaimed = False
        try:
            meta = json.loads(lock_path.read_text(encoding="utf-8"))
            lk_pid = int(meta.get("pid", -1))
            lk_age = (now_dt - pd.to_datetime(meta.get("ts_utc"), utc=True)).total_seconds()
            if lk_age > 900.0 or not _pid_is_alive(lk_pid):
                lock_path.unlink(missing_ok=True)
                reclaimed = _acquire_lock()
        except Exception:
            try:
                if (now_dt.timestamp() - lock_path.stat().st_mtime) > 900.0:
                    lock_path.unlink(missing_ok=True)
                    reclaimed = _acquire_lock()
            except Exception:
                pass
        if not reclaimed:
            return {"status": "SKIPPED_ALREADY_RUNNING", "state": state}

    try:
        snaps = acquire_live_l2_orderbook_snapshots(intelligence_root=intel_root)
        trades = acquire_recent_trade_observations(intelligence_root=intel_root) if include_trades else []
        pos_res = acquire_crypto_derivatives_positioning_history(intelligence_root=intel_root) if include_positioning else {}

        snaps_ok = sum(1 for s in snaps if s.get("status") != "UNAVAILABLE")
        trades_ok = sum(1 for t in trades if t.get("status") != "UNAVAILABLE")
        pos_ok = sum(1 for v in pos_res.values() if isinstance(v, dict) and v.get("status") == "ACQUIRED")
        rate_hits = sum(1 for s in (snaps + trades) if s.get("rate_limited") or "429" in str(s.get("error", "")))
        batch_ok = (snaps_ok > 0) or (trades_ok > 0) or (pos_ok > 0)

        gap_inc = 0
        if elapsed_since_last is not None and elapsed_since_last > max(900.0, float(min_interval_sec) * 2.5):
            gap_inc = int(elapsed_since_last // max(300.0, float(min_interval_sec))) - 1

        consec_fail = 0 if batch_ok else int(state.get("consecutive_failures", 0)) + 1
        backoff_until_out: str | None = None
        if rate_hits > 0 or consec_fail > 0:
            exp_step = min(4, max(1, consec_fail + (1 if rate_hits > 0 else 0)))
            bo_sec = min(3600.0, max(60.0, float(min_interval_sec)) * (2 ** exp_step))
            backoff_until_out = (now_dt + pd.Timedelta(seconds=bo_sec)).isoformat()

        first_iso = state.get("first_run_utc") or now_dt.isoformat()
        span_h = round(max(0.0, (now_dt - pd.to_datetime(first_iso, utc=True)).total_seconds() / 3600.0), 3)
        pos_rows = {k: int(v.get("rows", 0)) for k, v in pos_res.items() if isinstance(v, dict) and v.get("status") == "ACQUIRED"}

        state = {
            **state,
            "batches_collected": int(state.get("batches_collected", 0)) + 1,
            "first_run_utc": first_iso,
            "last_run_utc": now_dt.isoformat(),
            "last_successful_collection_utc": now_dt.isoformat() if batch_ok else state.get("last_successful_collection_utc"),
            "time_span_hours": span_h,
            "expected_interval_sec": float(min_interval_sec),
            "missing_intervals": int(state.get("missing_intervals", 0)) + max(0, gap_inc),
            "consecutive_failures": consec_fail,
            "rate_limit_hits": int(state.get("rate_limit_hits", 0)) + int(rate_hits),
            "backoff_until_utc": backoff_until_out,
            "last_snapshots_ok": snaps_ok,
            "last_trades_ok": trades_ok,
            "last_positioning_ok": pos_ok,
            "positioning_rows_per_symbol": pos_rows,
            "data_mode": "ACCUMULATED_REAL_SNAPSHOTS_NOT_BACKFILLED",
        }
        _atomic_write_json(state_path, state)
        return {"status": "COLLECTED" if batch_ok else "COLLECTED_WITH_FAILURES", "state": state}
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except Exception:
            pass


# =============================================================================
# 2. MACROECONOMIC & GLOBAL CROSS-MARKET INTELLIGENCE (FRED + ECB)
# =============================================================================


def acquire_macro_universe(
    *,
    force_refresh: bool = False,
    max_age_hours: float = 18.0,
    intelligence_root: Path | str | None = None,
) -> dict[str, Any]:
    """Download & build strictly publication-lagged FRED macroeconomic & cross-market panel."""
    intel_root = _ensure_dirs(intelligence_root)
    macro_dir = intel_root / "macro"
    out_parquet = macro_dir / "fred_macro_causal_panel.parquet"
    meta_file = macro_dir / "fred_macro_manifest.json"
    if out_parquet.exists() and meta_file.exists() and not force_refresh:
        try:
            age_h = (datetime.now(UTC).timestamp() - out_parquet.stat().st_mtime) / 3600.0
            if age_h <= max(0.5, float(max_age_hours)):
                cached_meta = json.loads(meta_file.read_text(encoding="utf-8"))
                cached_meta["status"] = "CACHED_FRESH"
                return cached_meta
        except Exception:
            pass

    series_frames: list[pd.DataFrame] = []
    status_map: dict[str, Any] = {}

    with _http_client() as client:
        for sid, desc in FRED_DAILY_SERIES.items():
            time.sleep(0.20)
            try:
                resp = _get_with_retry(client, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", retries=2)
                df = pd.read_csv(io.StringIO(resp.text))
                df = df[df[sid].astype(str) != "."].dropna()
                df[sid] = pd.to_numeric(df[sid], errors="coerce")
                df = df.dropna().sort_values("observation_date").reset_index(drop=True)
                df["obs_dt"] = pd.to_datetime(df["observation_date"], utc=True)
                df = df[df["obs_dt"] >= pd.Timestamp("2021-01-01", tz=UTC)].reset_index(drop=True)
                avail_hour = 6 if sid == "NIKKEI225" else 21
                avail_min = 35 if sid == "NIKKEI225" else 30
                df["available_at_utc"] = df["obs_dt"] + pd.Timedelta(hours=avail_hour, minutes=avail_min)
                series_frames.append(df[["available_at_utc", sid]].rename(columns={sid: f"val_{sid}"}))
                status_map[sid] = {"status": "ACQUIRED", "desc": desc, "rows": int(len(df)), "max_date": str(df["observation_date"].iloc[-1])}
            except Exception as exc:
                status_map[sid] = {"status": "UNAVAILABLE", "desc": desc, "error": f"{type(exc).__name__}: {exc}"}

        for sid, (desc, lag_days) in FRED_MONTHLY_SERIES.items():
            time.sleep(0.20)
            try:
                resp = _get_with_retry(client, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", retries=2)
                df = pd.read_csv(io.StringIO(resp.text))
                df = df[df[sid].astype(str) != "."].dropna()
                df[sid] = pd.to_numeric(df[sid], errors="coerce")
                df = df.dropna().sort_values("observation_date").reset_index(drop=True)
                df["obs_dt"] = pd.to_datetime(df["observation_date"], utc=True)
                df[f"val_{sid}_chg12m"] = df[sid].pct_change(12) if sid == "CPIAUCSL" else df[sid].diff(1)
                df = df[df["obs_dt"] >= pd.Timestamp("2021-01-01", tz=UTC)].reset_index(drop=True)
                df["available_at_utc"] = df["obs_dt"] + pd.Timedelta(days=lag_days, hours=14)
                series_frames.append(df[["available_at_utc", sid, f"val_{sid}_chg12m"]].rename(columns={sid: f"val_{sid}"}))
                status_map[sid] = {"status": "ACQUIRED", "desc": desc, "rows": int(len(df)), "lag_days": lag_days}
            except Exception as exc:
                status_map[sid] = {"status": "UNAVAILABLE", "desc": desc, "error": f"{type(exc).__name__}: {exc}"}

    if not series_frames:
        if out_parquet.exists() and meta_file.exists():
            cached_meta = json.loads(meta_file.read_text(encoding="utf-8"))
            cached_meta["status"] = "STALE_CACHE_RETAINED_OFFLINE"
            cached_meta["refresh_attempt_errors"] = status_map
            return cached_meta
        return {"status": "UNAVAILABLE", "rows": 0, "series_status": status_map}

    # Unified monotonic event timeline via strictly backward-looking forward-fill of KNOWN released prints
    all_times = sorted(set().union(*[set(f["available_at_utc"].tolist()) for f in series_frames]))
    macro_panel = pd.DataFrame({"available_at_utc": pd.to_datetime(all_times, utc=True)})
    for f in series_frames:
        macro_panel = pd.merge_asof(
            macro_panel.sort_values("available_at_utc"),
            f.sort_values("available_at_utc"),
            on="available_at_utc",
            direction="backward",
        )
    macro_panel = macro_panel.sort_values("available_at_utc").ffill().reset_index(drop=True)

    # Derived causal macro indicators
    if "val_DGS10" in macro_panel.columns and "val_T10YIE" in macro_panel.columns:
        macro_panel["macro_real_rate_10y"] = macro_panel["val_DGS10"] - macro_panel["val_T10YIE"]
    if "val_T10Y2Y" in macro_panel.columns:
        macro_panel["macro_yield_curve_10_2"] = macro_panel["val_T10Y2Y"]
        macro_panel["macro_yield_curve_5chg"] = macro_panel["val_T10Y2Y"] - macro_panel["val_T10Y2Y"].shift(5)
    if "val_VIXCLS" in macro_panel.columns:
        v = macro_panel["val_VIXCLS"]
        macro_panel["macro_vix_level"] = v
        macro_panel["macro_vix_5chg"] = v - v.shift(5)
        v_mean = v.rolling(20, min_periods=10).mean()
        v_std = v.rolling(20, min_periods=10).std().replace(0.0, np.nan)
        macro_panel["macro_vix_z20"] = ((v - v_mean) / v_std).clip(-4.0, 4.0)
    if "val_DTWEXBGS" in macro_panel.columns:
        macro_panel["macro_dxy_ret1"] = np.log(macro_panel["val_DTWEXBGS"] / macro_panel["val_DTWEXBGS"].shift(1).replace(0.0, np.nan))
        macro_panel["macro_dxy_ret5"] = np.log(macro_panel["val_DTWEXBGS"] / macro_panel["val_DTWEXBGS"].shift(5).replace(0.0, np.nan))
    if "val_DCOILWTICO" in macro_panel.columns:
        macro_panel["macro_oil_ret1"] = np.log(macro_panel["val_DCOILWTICO"] / macro_panel["val_DCOILWTICO"].shift(1).replace(0.0, np.nan))
        macro_panel["macro_oil_ret5"] = np.log(macro_panel["val_DCOILWTICO"] / macro_panel["val_DCOILWTICO"].shift(5).replace(0.0, np.nan))
    if "val_NIKKEI225" in macro_panel.columns:
        macro_panel["macro_nikkei_ret1"] = np.log(macro_panel["val_NIKKEI225"] / macro_panel["val_NIKKEI225"].shift(1).replace(0.0, np.nan))
    if "val_DEXINUS" in macro_panel.columns:
        macro_panel["macro_usdinr_ret1"] = np.log(macro_panel["val_DEXINUS"] / macro_panel["val_DEXINUS"].shift(1).replace(0.0, np.nan))
        macro_panel["macro_usdinr_ret5"] = np.log(macro_panel["val_DEXINUS"] / macro_panel["val_DEXINUS"].shift(5).replace(0.0, np.nan))
    if "val_DFF" in macro_panel.columns:
        macro_panel["macro_dff_chg20"] = macro_panel["val_DFF"] - macro_panel["val_DFF"].shift(20)
        macro_panel["macro_is_rate_shift"] = (macro_panel["val_DFF"].diff().abs() >= 0.08).astype(float)

    _atomic_write_parquet(out_parquet, macro_panel)
    manifest = {
        "updated_at_utc": datetime.now(UTC).isoformat(),
        "status": "ACQUIRED",
        "parquet_path": str(out_parquet),
        "rows": int(len(macro_panel)),
        "columns": list(macro_panel.columns),
        "series_status": status_map,
        "sha256": _file_sha256(out_parquet)[:16],
    }
    _atomic_write_json(meta_file, manifest)
    return manifest


# =============================================================================
# 3. ECONOMIC CALENDAR & DETERMINISTIC MACRO RELEASE EVENTS
# =============================================================================


def acquire_economic_calendar_and_events(*, intelligence_root: Path | str | None = None) -> dict[str, Any]:
    """Acquire current economic calendar JSON + synthesize deterministic historical release flags."""
    intel_root = _ensure_dirs(intelligence_root)
    out_file = intel_root / "events" / "economic_calendar_snapshot.json"
    events: list[dict[str, Any]] = []
    status = "UNAVAILABLE"

    with _http_client() as client:
        try:
            resp = _get_with_retry(client, "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
            raw_cal = resp.json()
            for item in raw_cal:
                dt_raw = item.get("date")
                try:
                    dt_utc = pd.to_datetime(dt_raw, utc=True).isoformat() if dt_raw else None
                except Exception:
                    dt_utc = str(dt_raw)
                events.append({
                    "title": item.get("title", ""),
                    "country": item.get("country", ""),
                    "impact": item.get("impact", "Low"),
                    "timestamp_utc": dt_utc,
                    "forecast": item.get("forecast", ""),
                    "previous": item.get("previous", ""),
                })
            status = "LIVE_CALENDAR_ACQUIRED"
        except Exception as exc:
            status = f"UNAVAILABLE: {type(exc).__name__}: {exc}"

    payload = {
        "updated_at_utc": datetime.now(UTC).isoformat(),
        "status": status,
        "event_count": len(events),
        "high_impact_count": sum(1 for e in events if str(e.get("impact", "")).lower() == "high"),
        "events": events,
    }
    _atomic_write_json(out_file, payload)
    return payload


def compute_causal_macro_event_features(timestamps_utc: pd.Series, macro_panel: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly backward-looking / deterministic calendar event sensitivity features."""
    ts = pd.to_datetime(timestamps_utc, utc=True)
    # Deterministic First-Friday US Employment window (scheduled monthly 13:30 UTC - public schedule)
    day_of_month = ts.dt.day
    dow = ts.dt.dayofweek  # 0=Mon .. 4=Fri
    is_nfp_friday = ((dow == 4) & (day_of_month <= 7)).astype(float)
    # Turn-of-month institutional rebalancing window (last 2 / first 2 calendar days)
    is_turn_of_month = ((day_of_month <= 2) | (day_of_month >= 28)).astype(float)
    # Weekend/Monday FX/Equity gap hazard indicator
    is_monday_open = (dow == 0).astype(float)
    is_friday_close = (dow == 4).astype(float)

    # Hours elapsed since last observed Fed funds shift (>= 8 bps jump in causal macro_panel)
    hours_since_rate_shift = np.full(len(ts), 720.0, dtype=float)
    if "macro_is_rate_shift" in macro_panel.columns:
        shifts = macro_panel.loc[macro_panel["macro_is_rate_shift"] > 0.5, ["available_at_utc"]].sort_values("available_at_utc")
        if not shifts.empty:
            base = pd.DataFrame({"ts": ts, "_orig": np.arange(len(ts))}).sort_values("ts")
            m = pd.merge_asof(base, shifts.assign(last_shift=shifts["available_at_utc"]), left_on="ts", right_on="available_at_utc", direction="backward")
            hrs = ((m["ts"] - m["last_shift"]).dt.total_seconds() / 3600.0).fillna(720.0).clip(0.0, 2160.0)
            out_hrs = np.zeros(len(ts), dtype=float)
            out_hrs[m["_orig"].to_numpy()] = hrs.to_numpy()
            hours_since_rate_shift = out_hrs

    return pd.DataFrame({
        "evt_is_nfp_friday": is_nfp_friday.to_numpy(dtype=float),
        "evt_is_turn_of_month": is_turn_of_month.to_numpy(dtype=float),
        "evt_is_monday": is_monday_open.to_numpy(dtype=float),
        "evt_is_friday": is_friday_close.to_numpy(dtype=float),
        "evt_hours_since_rate_shift": np.log1p(hours_since_rate_shift),
    })


# =============================================================================
# 4. TIMESTAMP-AWARE NEWS & CENTRAL-BANK SENTIMENT PIPELINE
# =============================================================================


def _score_text_sentiment(text: str) -> tuple[float, float, float]:
    """Deterministic lexicon score returning (sentiment[-1,1], hawkish_score[0,1], urgency[0,1])."""
    words = {w.strip(".,!?;:\"'()[]{}").lower() for w in text.split()}
    bull = len(words & _BULLISH_RISK_ON_LEXICON)
    bear = len(words & _BEARISH_RISK_OFF_LEXICON)
    hawk = len(words & _HAWKISH_TERMS)
    dove = len(words & _DOVISH_TERMS)
    tot = bull + bear
    sent = ((bull - bear) / float(tot)) if tot > 0 else 0.0
    policy_hawk = ((hawk - dove) / float(hawk + dove)) if (hawk + dove) > 0 else 0.0
    urgency = min(1.0, (tot + hawk + dove) / 5.0)
    return round(sent, 4), round(policy_hawk, 4), round(urgency, 4)


def acquire_timestamped_news_sentiment(*, intelligence_root: Path | str | None = None) -> dict[str, Any]:
    """Fetch official RSS articles with strict UTC publication timestamps & causal sentiment."""
    intel_root = _ensure_dirs(intelligence_root)
    out_parquet = intel_root / "news" / "news_sentiment_ledger.parquet"
    meta_file = intel_root / "news" / "news_manifest.json"
    existing_df = pd.read_parquet(out_parquet) if out_parquet.exists() else pd.DataFrame()

    rows: list[dict[str, Any]] = []
    feed_status: dict[str, Any] = {}

    with _http_client() as client:
        for feed_name, (url, scope) in RSS_FEEDS.items():
            try:
                resp = _get_with_retry(client, url, retries=2)
                root = ET.fromstring(resp.text)
                items = root.findall(".//item")
                parsed_cnt = 0
                for it in items:
                    title = (it.findtext("title") or "").strip()
                    desc = (it.findtext("description") or "").strip()
                    pub_raw = (it.findtext("pubDate") or it.findtext("updated") or "").strip()
                    if not pub_raw or not title:
                        continue
                    try:
                        pub_dt = parsedate_to_datetime(pub_raw)
                        if pub_dt.tzinfo is None:
                            pub_dt = pub_dt.replace(tzinfo=UTC)
                        pub_utc = pub_dt.astimezone(UTC)
                    except Exception:
                        continue
                    sent, hawk, urg = _score_text_sentiment(f"{title} {desc[:300]}")
                    art_id = hashlib.sha256(f"{feed_name}|{pub_utc.isoformat()}|{title}".encode("utf-8")).hexdigest()[:16]
                    rows.append({
                        "article_id": art_id,
                        "published_at_utc": pub_utc,
                        "feed": feed_name,
                        "market_scope": scope,
                        "title": title[:220],
                        "sentiment": sent,
                        "hawkishness": hawk,
                        "urgency": urg,
                        "provenance": f"LIVE_RSS_{feed_name}",
                    })
                    parsed_cnt += 1
                feed_status[feed_name] = {"status": "ACQUIRED", "items": parsed_cnt}
            except Exception as exc:
                feed_status[feed_name] = {"status": "UNAVAILABLE", "error": f"{type(exc).__name__}: {exc}"}

    new_df = pd.DataFrame(rows)
    if not existing_df.empty and not new_df.empty:
        combined = pd.concat([existing_df, new_df], ignore_index=True).drop_duplicates("article_id", keep="last")
    elif not new_df.empty:
        combined = new_df
    else:
        combined = existing_df

    if not combined.empty:
        combined["published_at_utc"] = pd.to_datetime(combined["published_at_utc"], utc=True)
        combined = combined.sort_values("published_at_utc").reset_index(drop=True)
        _atomic_write_parquet(out_parquet, combined)

    manifest = {
        "updated_at_utc": datetime.now(UTC).isoformat(),
        "total_articles": int(len(combined)),
        "min_pub_utc": combined["published_at_utc"].min().isoformat() if not combined.empty else None,
        "max_pub_utc": combined["published_at_utc"].max().isoformat() if not combined.empty else None,
        "feeds": feed_status,
        "historical_gap_note": (
            "Public unauthenticated RSS feeds retain recent days/weeks of articles only; "
            "rows predating earliest verified published_at_utc explicitly receive 0 news exposure (no backfill)."
        ),
    }
    _atomic_write_json(meta_file, manifest)
    return manifest


def join_causal_news_features(bar_timestamps_utc: pd.Series, scopes: tuple[str, ...]) -> pd.DataFrame:
    """Attach strictly causal RSS sentiment computed strictly over (published_at_utc <= bar_close_utc).

    Important anti-leakage contract: whenever bar_timestamp falls outside live RSS archive
    coverage, news counts are honestly 0 and sentiment=0.0 (never fabricating retrospective news).
    """
    n = len(bar_timestamps_utc)
    out = pd.DataFrame({
        "news_24h_count": np.zeros(n, dtype=float),
        "news_24h_sentiment": np.zeros(n, dtype=float),
        "news_7d_hawkishness": np.zeros(n, dtype=float),
    })
    ledger_path = get_intelligence_root() / "news" / "news_sentiment_ledger.parquet"
    if not ledger_path.exists():
        return out
    news_df = pd.read_parquet(ledger_path)
    if news_df.empty:
        return out
    sub = news_df[news_df["market_scope"].isin(scopes)].sort_values("published_at_utc")
    if sub.empty:
        return out

    # Cumulative prefix sums allow O(log M) exact rolling window queries strictly <= t
    pub_ns = pd.to_datetime(sub["published_at_utc"], utc=True).to_numpy(dtype="datetime64[ns]").astype(np.int64)
    sent_csum = np.insert(np.cumsum(sub["sentiment"].to_numpy(dtype=float)), 0, 0.0)
    hawk_csum = np.insert(np.cumsum(sub["hawkishness"].to_numpy(dtype=float)), 0, 0.0)

    bar_ns = pd.to_datetime(bar_timestamps_utc, utc=True).to_numpy(dtype="datetime64[ns]").astype(np.int64)
    ns_24h = 24 * 3600 * 1_000_000_000
    ns_7d = 7 * ns_24h

    idx_hi = np.searchsorted(pub_ns, bar_ns, side="right")
    idx_24 = np.searchsorted(pub_ns, bar_ns - ns_24h, side="left")
    idx_7d = np.searchsorted(pub_ns, bar_ns - ns_7d, side="left")

    cnt_24 = np.maximum(0, idx_hi - idx_24)
    cnt_7d = np.maximum(0, idx_hi - idx_7d)
    sum_s24 = sent_csum[idx_hi] - sent_csum[idx_24]
    sum_h7d = hawk_csum[idx_hi] - hawk_csum[idx_7d]

    out["news_24h_count"] = np.log1p(cnt_24.astype(float))
    out["news_24h_sentiment"] = np.where(cnt_24 > 0, sum_s24 / np.maximum(1, cnt_24), 0.0)
    out["news_7d_hawkishness"] = np.where(cnt_7d > 0, sum_h7d / np.maximum(1, cnt_7d), 0.0)
    return out


# Compatibility aliases consumed by QuotexExternalContextEngine.refresh_external_sources
def capture_live_orderbook_snapshots(symbols: list[str] | tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    _ = symbols
    return acquire_live_l2_orderbook_snapshots()


def acquire_economic_calendar() -> dict[str, Any]:
    return acquire_economic_calendar_and_events()


def acquire_news_sentiment(*, force_refresh: bool = False) -> dict[str, Any]:
    _ = force_refresh
    return acquire_timestamped_news_sentiment()


# =============================================================================
# 5. AUTONOMOUS PUBLIC FOREX ACQUISITION & UNIFIED MANIFEST COORDINATOR
# =============================================================================


def _sanitize_forex_ohlcv(
    df: pd.DataFrame,
    timeframe: str,
    *,
    drop_yahoo_flat: bool = True,
    weekday_only_daily: bool = True,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Remove FX daily data defects (Yahoo open==close lookahead, Sat/Sun weekend bars, <20h collisions)."""
    if df is None or df.empty:
        return pd.DataFrame(), {"dropped_weekend": 0, "dropped_lookahead_flat": 0, "dropped_collision": 0}
    tf_clean = str(timeframe or "1h").strip().lower()
    work = df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
    work = work.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    dropped_weekend = 0
    dropped_lookahead_flat = 0
    dropped_collision = 0

    if tf_clean == "1d":
        if weekday_only_daily:
            wk_mask = work["timestamp"].dt.dayofweek < 5
            dropped_weekend = int((~wk_mask).sum())
            work = work[wk_mask].copy()
        if drop_yahoo_flat and not work.empty:
            rng = pd.to_numeric(work["high"], errors="coerce") - pd.to_numeric(work["low"], errors="coerce")
            body = (pd.to_numeric(work["close"], errors="coerce") - pd.to_numeric(work["open"], errors="coerce")).abs()
            bad_flat = (rng > 1e-12) & (body <= 1e-12)
            dropped_lookahead_flat = int(bad_flat.sum())
            work = work[~bad_flat].copy()
        if len(work) >= 2:
            # Prefer canonical 00:00 UTC bars when BST 23:00 UTC and 00:00 UTC collide (< 20h apart)
            work = work.sort_values("timestamp").reset_index(drop=True)
            keep_idx: list[int] = []
            for idx in range(len(work)):
                ts = work["timestamp"].iloc[idx]
                if not keep_idx:
                    keep_idx.append(idx)
                    continue
                prev_idx = keep_idx[-1]
                prev_ts = work["timestamp"].iloc[prev_idx]
                if (ts - prev_ts).total_seconds() < 20 * 3600:
                    # Prefer 00:00 UTC canonical bar over non-midnight bar; otherwise keep earlier/canonical
                    if ts.hour == 0 and prev_ts.hour != 0:
                        keep_idx[-1] = idx
                    dropped_collision += 1
                else:
                    keep_idx.append(idx)
            work = work.iloc[keep_idx].reset_index(drop=True)
    elif weekday_only_daily and not work.empty:
        # Remove closed interbank FX weekend sessions: Fri >=22:00 UTC, all Sat, Sun <21:00 UTC
        dw = work["timestamp"].dt.dayofweek
        hr = work["timestamp"].dt.hour
        open_fx = ~((dw == 5) | ((dw == 4) & (hr >= 22)) | ((dw == 6) & (hr < 21)))
        dropped_weekend = int((~open_fx).sum())
        work = work[open_fx].reset_index(drop=True)

    return work, {
        "dropped_weekend": dropped_weekend,
        "dropped_lookahead_flat": dropped_lookahead_flat,
        "dropped_collision": dropped_collision,
    }


def rebuild_clean_forex_daily_from_1h(
    symbols: tuple[str, ...] = DEFAULT_PUBLIC_FOREX_SYMBOLS,
    *,
    datasets_raw_dir: Path | str | None = None,
    min_hourly_bars_per_day: int = 12,
) -> dict[str, dict[str, Any]]:
    """Rebuild clean weekday-only FX 1d parquets deterministically from verified cached 1h bars."""
    raw_dir = get_datasets_raw_dir(datasets_raw_dir)
    assert_isolated_storage_write(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    now_dt = datetime.now(UTC)
    today_midnight = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    results: dict[str, dict[str, Any]] = {}

    for sym in symbols:
        clean_sym = sym.replace("FX:", "").replace("/", "").strip().upper()
        path_1h = raw_dir / f"FX_{clean_sym}_1h.parquet"
        path_1d = raw_dir / f"FX_{clean_sym}_1d.parquet"
        if not path_1h.exists():
            results[clean_sym] = {"status": "NO_1H_SOURCE", "rows": 0}
            continue
        df_1h = pd.read_parquet(path_1h)
        if df_1h.empty or "timestamp" not in df_1h.columns:
            results[clean_sym] = {"status": "EMPTY_1H_SOURCE", "rows": 0}
            continue
        df_1h = df_1h.copy()
        df_1h["timestamp"] = pd.to_datetime(df_1h["timestamp"], utc=True, errors="coerce")
        df_1h = df_1h.dropna(subset=["timestamp", "open", "high", "low", "close"]).sort_values("timestamp")
        df_1h, _ = _sanitize_forex_ohlcv(df_1h, "1h", drop_yahoo_flat=False, weekday_only_daily=True)
        flat_rate_1h = float((df_1h["open"] == df_1h["close"]).mean()) if len(df_1h) else 1.0
        if flat_rate_1h > 0.45:
            results[clean_sym] = {
                "status": "SKIPPED_THIN_FEED",
                "flat_rate_1h": round(flat_rate_1h, 4),
                "rows_1h": int(len(df_1h)),
            }
            continue

        df_1h["_day"] = df_1h["timestamp"].dt.floor("1d")
        df_1h = df_1h[(df_1h["_day"].dt.dayofweek < 5) & (df_1h["_day"] < today_midnight)].copy()
        grouped = df_1h.groupby("_day", sort=True)
        daily_rows: list[dict[str, Any]] = []
        for day_ts, grp in grouped:
            if len(grp) < int(min_hourly_bars_per_day):
                continue
            grp = grp.sort_values("timestamp")
            vol = float(grp["volume"].fillna(0.0).sum()) if "volume" in grp.columns else 0.0
            daily_rows.append(
                {
                    "timestamp": day_ts,
                    "open": float(grp["open"].iloc[0]),
                    "high": float(grp["high"].max()),
                    "low": float(grp["low"].min()),
                    "close": float(grp["close"].iloc[-1]),
                    "volume": vol,
                    "timeframe": "1d",
                    "is_closed": True,
                }
            )
        rebuilt_df = pd.DataFrame(daily_rows)
        clean_df, q_stats = _validate_and_normalize_ohlcv(rebuilt_df, "1d", now_utc=now_dt)
        clean_df, s_stats = _sanitize_forex_ohlcv(clean_df, "1d", drop_yahoo_flat=True, weekday_only_daily=True)
        if clean_df.empty:
            results[clean_sym] = {"status": "EMPTY_AFTER_CLEAN", "rows": 0}
            continue
        _atomic_write_parquet(path_1d, clean_df)
        flat_rate_1d = float((clean_df["open"] == clean_df["close"]).mean())
        results[clean_sym] = {
            "status": "REBUILT_CLEAN_1D",
            "rows": int(len(clean_df)),
            "start_utc": clean_df["timestamp"].min().isoformat(),
            "end_utc": clean_df["timestamp"].max().isoformat(),
            "flat_rate_1d": round(flat_rate_1d, 4),
            "dropped_weekend": s_stats["dropped_weekend"],
            "dropped_lookahead_flat": s_stats["dropped_lookahead_flat"],
            "dropped_collision": s_stats["dropped_collision"],
            "gap_count": int(q_stats.get("gap_count", 0)),
            "sha256": _file_sha256(path_1d)[:16],
        }
    return results


def acquire_public_forex_histories(
    symbols: tuple[str, ...] = DEFAULT_PUBLIC_FOREX_SYMBOLS,
    *,
    timeframes: tuple[str, ...] = ("1h", "1d", "15m"),
    limit: int = 720,
    incremental: bool = True,
    datasets_raw_dir: Path | str | None = None,
    intelligence_root: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Acquire historical FX OHLCV incrementally via ForexProviderManager (EXTERNAL_FOREX only)."""
    from forex.providers.manager import ForexProviderManager

    raw_dir = _resolve_raw_dir_for_intelligence(intelligence_root, datasets_raw_dir)
    assert_isolated_storage_write(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    mgr = ForexProviderManager.get_instance()
    now_dt = datetime.now(UTC)
    fx_closed = _is_fx_market_closed(now_dt)
    report: dict[str, dict[str, Any]] = {}

    for sym in symbols:
        clean_sym = sym.replace("FX:", "").replace("/", "").strip().upper()
        for tf in timeframes:
            tf_clean = str(tf).strip().lower()
            tf_sec = _TF_SECONDS.get(tf_clean, 3600)
            series_key = f"{clean_sym}_{tf_clean}"
            out_parquet = raw_dir / f"FX_{clean_sym}_{tf_clean}.parquet"

            cached = pd.DataFrame()
            if out_parquet.exists() and incremental:
                try:
                    cached = pd.read_parquet(out_parquet)
                    if not cached.empty:
                        cached["timestamp"] = pd.to_datetime(cached["timestamp"], utc=True, errors="coerce")
                        cached = cached.dropna(subset=["timestamp"]).sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)
                except Exception:
                    cached = pd.DataFrame()

            contracts, fetch_meta = _fetch_forex_candles_with_failover(
                clean_sym,
                tf_clean,
                limit=int(limit),
                manager=mgr,
                now_utc=now_dt,
            )
            if fetch_meta.get("failover_used"):
                _record_failover_event(
                    {
                        "track": "EXTERNAL_FOREX",
                        "symbol": f"FX:{clean_sym}",
                        "timeframe": tf_clean,
                        "primary_provider": fetch_meta.get("primary_provider"),
                        "provider_used": fetch_meta.get("provider_used"),
                        "attempts": fetch_meta.get("attempts"),
                        "last_error": fetch_meta.get("last_error"),
                        "error_class": fetch_meta.get("error_class"),
                        "rate_limited": fetch_meta.get("rate_limited"),
                        "data_status": fetch_meta.get("data_status"),
                    },
                    intelligence_root=intelligence_root,
                    allow_default_root=(datasets_raw_dir is None),
                )
            prov_used = str(fetch_meta.get("provider_used") or "NONE")
            new_rows = [
                {
                    "timestamp": pd.to_datetime(c.timestamp_utc, utc=True),
                    "open": float(c.open),
                    "high": float(c.high),
                    "low": float(c.low),
                    "close": float(c.close),
                    "volume": float(c.volume) if c.volume is not None else np.nan,
                    "timeframe": tf_clean,
                    "is_closed": bool(c.is_closed),
                }
                for c in contracts
                if bool(getattr(c, "is_closed", True))
            ]
            new_df = pd.DataFrame(new_rows)
            clean_new, q_stats = _validate_and_normalize_ohlcv(new_df, tf_clean, now_utc=now_dt)
            clean_new, _ = _sanitize_forex_ohlcv(clean_new, tf_clean, drop_yahoo_flat=True, weekday_only_daily=True)

            if clean_new.empty:
                if not cached.empty:
                    age_s = max(0.0, (now_dt - cached["timestamp"].max().to_pydatetime()).total_seconds())
                    c_status = _classify_data_status(age_s, is_fx=True, market_closed=fx_closed, is_cached=True, tf_sec=tf_sec)
                    report[series_key] = {
                        "status": "CACHED_ONLY",
                        "data_status": c_status,
                        "data_class": "EXTERNAL_FOREX",
                        "symbol": f"FX:{clean_sym}",
                        "timeframe": tf_clean,
                        "provider": prov_used if prov_used != "NONE" else "CACHED",
                        "provider_used": "CACHE",
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 1)),
                        "last_error": fetch_meta.get("last_error"),
                        "error_class": fetch_meta.get("error_class"),
                        "rows": int(len(cached)),
                        "new_bars_appended": 0,
                        "start_utc": cached["timestamp"].min().isoformat(),
                        "end_utc": cached["timestamp"].max().isoformat(),
                        "path": str(out_parquet),
                        "sha256": _file_sha256(out_parquet)[:16],
                    }
                else:
                    report[series_key] = {
                        "status": "UNAVAILABLE",
                        "data_status": "MARKET_CLOSED" if fx_closed else "UNAVAILABLE",
                        "data_class": "EXTERNAL_FOREX",
                        "symbol": f"FX:{clean_sym}",
                        "timeframe": tf_clean,
                        "provider": "NONE",
                        "provider_used": "NONE",
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 1)),
                        "last_error": fetch_meta.get("last_error"),
                        "error_class": fetch_meta.get("error_class"),
                        "rows": 0,
                        "new_bars_appended": 0,
                    }
                continue

            # Sanity-check continuity against prior cache tail to reject unit/orientation anomalies
            if not cached.empty:
                prev_tail = float(cached["close"].iloc[-1])
                new_first = float(clean_new["close"].iloc[0])
                jump_ratio = abs(new_first - prev_tail) / max(1e-9, prev_tail)
                if jump_ratio > 0.35:
                    age_s = max(0.0, (now_dt - cached["timestamp"].max().to_pydatetime()).total_seconds())
                    report[series_key] = {
                        "status": "REJECTED_CONTINUITY_CHECK",
                        "data_status": _classify_data_status(age_s, is_fx=True, market_closed=fx_closed, is_cached=True, tf_sec=tf_sec),
                        "data_class": "EXTERNAL_FOREX",
                        "symbol": f"FX:{clean_sym}",
                        "timeframe": tf_clean,
                        "provider": prov_used,
                        "provider_used": prov_used,
                        "failover_used": bool(fetch_meta.get("failover_used", False)),
                        "attempts": int(fetch_meta.get("attempts", 1)),
                        "last_error": f"Boundary price jump {jump_ratio:.2%} exceeds 35% sanity threshold",
                        "rows": int(len(cached)),
                        "new_bars_appended": 0,
                        "reason": f"Boundary price jump {jump_ratio:.2%} exceeds 35% sanity threshold",
                    }
                    continue
                prev_count = int(len(cached))
                if fetch_meta.get("failover_used"):
                    merged = _merge_preserving_existing_rows(cached, clean_new)
                else:
                    merged = pd.concat([cached, clean_new], ignore_index=True)
            else:
                prev_count = 0
                merged = clean_new

            final_df, final_q = _validate_and_normalize_ohlcv(merged, tf_clean, now_utc=now_dt)
            final_df, _ = _sanitize_forex_ohlcv(final_df, tf_clean, drop_yahoo_flat=True, weekday_only_daily=True)
            if final_df.empty:
                continue
            _atomic_write_parquet(out_parquet, final_df)
            appended = max(0, int(len(final_df)) - prev_count)
            gap_info = detect_missing_intervals(final_df, tf_clean, asset_class="EXTERNAL_FOREX")
            report[series_key] = {
                "status": "ACQUIRED_INCREMENTAL" if prev_count > 0 else "ACQUIRED",
                "data_status": str(fetch_meta.get("data_status", "MARKET_CLOSED" if fx_closed else "DELAYED")),
                "data_class": "EXTERNAL_FOREX",
                "symbol": f"FX:{clean_sym}",
                "timeframe": tf_clean,
                "provider": prov_used,
                "provider_used": prov_used,
                "failover_used": bool(fetch_meta.get("failover_used", False)),
                "attempts": int(fetch_meta.get("attempts", 1)),
                "last_error": fetch_meta.get("last_error"),
                "error_class": fetch_meta.get("error_class"),
                "rows": int(len(final_df)),
                "new_bars_appended": appended,
                "gap_count": int(final_q.get("gap_count", gap_info.get("missing_interval_count", 0))),
                "missing_bars_total": int(gap_info.get("missing_bars_total", 0)),
                "start_utc": final_df["timestamp"].min().isoformat(),
                "end_utc": final_df["timestamp"].max().isoformat(),
                "path": str(out_parquet),
                "sha256": _file_sha256(out_parquet)[:16],
            }

    return report


def acquire_public_market_universe(
    *,
    include_crypto: bool = True,
    include_forex: bool = True,
    include_macro: bool = True,
    include_calendar: bool = True,
    include_news: bool = True,
    include_l2: bool = False,
    incremental: bool = True,
    intelligence_root: Path | str | None = None,
    datasets_raw_dir: Path | str | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Crash-safe coordinator acquiring legitimate EXTERNAL_CRYPTO, EXTERNAL_FOREX & Macro context.

    Strictly separated from QUOTEX_OTC and QUOTEX_NON_OTC stores; writes only to
    isolated research intelligence & external raw parquet stores with SHA-256 manifests.
    """
    t0 = time.perf_counter()
    intel_root = _ensure_dirs(intelligence_root)
    raw_dir = get_datasets_raw_dir(datasets_raw_dir)
    assert_isolated_storage_write(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = intel_root / "public_acquisition_manifest.json"

    prev_manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            prev_manifest = {}

    was_interrupted = str(prev_manifest.get("status", "")) == "IN_PROGRESS"
    cleaned_tmp = 0
    for scan_dir in (intel_root, raw_dir):
        for tmp_p in scan_dir.rglob("*.tmp*"):
            try:
                tmp_p.unlink(missing_ok=True)
                cleaned_tmp += 1
            except Exception:
                pass

    rec_count = int(prev_manifest.get("interrupted_recovery_count", 0) or 0) + (1 if was_interrupted else 0)
    manifest: dict[str, Any] = {
        "schema_version": "JARVIS-PUBLIC-ACQ-v1.0",
        "status": "IN_PROGRESS",
        "started_at_utc": datetime.now(UTC).isoformat(),
        "intelligence_root": str(intel_root),
        "datasets_raw_dir": str(raw_dir),
        "interrupted_recovery_count": rec_count,
        "cleaned_stale_temps": cleaned_tmp,
        "quotex_isolated": True,
        "external_crypto": {},
        "external_forex": {},
        "macro": {},
        "calendar": {},
        "news": {},
        "l2_snapshots": 0,
        "errors": [],
    }
    _atomic_write_json(manifest_path, manifest)

    try:
        if include_crypto:
            if callable(cancel_check) and cancel_check():
                manifest["status"] = "CANCELLED"
                _atomic_write_json(manifest_path, manifest)
                return manifest
            if callable(progress_cb):
                progress_cb(15, "Acquiring EXTERNAL_CRYPTO spot/perp & funding (Binance Vision/FAPI)...")
            for tf in ("1h", "15m"):
                try:
                    c_rep = acquire_crypto_orderflow_and_funding(
                        timeframe=tf,
                        incremental=incremental,
                        intelligence_root=intel_root,
                        datasets_raw_dir=raw_dir,
                    )
                    manifest["external_crypto"][tf] = c_rep
                except Exception as exc:
                    manifest["errors"].append(f"EXTERNAL_CRYPTO[{tf}]: {type(exc).__name__}: {exc}")

        if include_forex:
            if callable(cancel_check) and cancel_check():
                manifest["status"] = "CANCELLED"
                _atomic_write_json(manifest_path, manifest)
                return manifest
            if callable(progress_cb):
                progress_cb(45, "Acquiring EXTERNAL_FOREX histories (Kraken FX Direct / ECB SDMX)...")
            try:
                manifest["external_forex"] = acquire_public_forex_histories(
                    timeframes=("1h", "1d", "15m"),
                    incremental=incremental,
                    datasets_raw_dir=raw_dir,
                    intelligence_root=intel_root,
                )
            except Exception as exc:
                manifest["errors"].append(f"EXTERNAL_FOREX: {type(exc).__name__}: {exc}")

        if include_macro:
            if callable(progress_cb):
                progress_cb(70, "Checking FRED macroeconomic & currency panel...")
            try:
                m_res = acquire_macro_universe(intelligence_root=intel_root)
                manifest["macro"] = {
                    "status": m_res.get("status", "UNKNOWN"),
                    "rows": int(m_res.get("rows", 0) or 0),
                    "updated_at_utc": m_res.get("updated_at_utc"),
                }
            except Exception as exc:
                manifest["errors"].append(f"MACRO: {type(exc).__name__}: {exc}")

        if include_calendar:
            try:
                cal_res = acquire_economic_calendar_and_events(intelligence_root=intel_root)
                manifest["calendar"] = {
                    "status": cal_res.get("status"),
                    "event_count": int(cal_res.get("event_count", 0) or 0),
                    "high_impact_count": int(cal_res.get("high_impact_count", 0) or 0),
                }
            except Exception as exc:
                manifest["errors"].append(f"CALENDAR: {type(exc).__name__}: {exc}")

        if include_news:
            try:
                news_res = acquire_timestamped_news_sentiment(intelligence_root=intel_root)
                manifest["news"] = {
                    "total_articles": int(news_res.get("total_articles", 0) or 0),
                    "max_pub_utc": news_res.get("max_pub_utc"),
                }
            except Exception as exc:
                manifest["errors"].append(f"NEWS: {type(exc).__name__}: {exc}")

        if include_l2:
            try:
                manifest["l2_snapshots"] = len(acquire_live_l2_orderbook_snapshots(intelligence_root=intel_root))
            except Exception as exc:
                manifest["errors"].append(f"L2: {type(exc).__name__}: {exc}")

        # Build composite external dataset watermarks per track
        crypto_sig = "|".join(
            f"{k}:{v.get('rows', 0)}:{v.get('sha256', '')}"
            for tf_m in sorted(manifest["external_crypto"].values(), key=lambda x: str(x)) if isinstance(tf_m, dict)
            for k, v in sorted(tf_m.items())
        )
        forex_sig = "|".join(
            f"{k}:{v.get('rows', 0)}:{v.get('sha256', '')}"
            for k, v in sorted(manifest["external_forex"].items())
        )
        manifest["watermarks"] = {
            "EXTERNAL_CRYPTO": hashlib.sha256(crypto_sig.encode("utf-8")).hexdigest()[:16],
            "EXTERNAL_FOREX": hashlib.sha256(forex_sig.encode("utf-8")).hexdigest()[:16],
        }
        manifest["completed_at_utc"] = datetime.now(UTC).isoformat()
        manifest["duration_s"] = round(time.perf_counter() - t0, 3)
        manifest["status"] = "COMPLETED_WITH_WARNINGS" if manifest["errors"] else "COMPLETED"
        _atomic_write_json(manifest_path, manifest)
        if callable(progress_cb):
            progress_cb(100, f"Public acquisition {manifest['status']} ({manifest['duration_s']:.1f}s).")
        return manifest
    except Exception as exc:
        manifest["status"] = "INTERRUPTED_ERROR"
        manifest["errors"].append(f"{type(exc).__name__}: {exc}")
        manifest["duration_s"] = round(time.perf_counter() - t0, 3)
        _atomic_write_json(manifest_path, manifest)
        raise
