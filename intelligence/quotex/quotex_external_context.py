"""Stage 12 — External Market Intelligence & Predictive Context Engine for JARVIS Quotex.

Reuses existing JARVIS external intelligence infrastructure without duplicating providers
or ledgers:
- Forex providers: `forex.providers.manager.ForexProviderManager` (Kraken FX Direct,
  ECB SDMX Official, TradingView Scanner, optional OANDA / AlphaVantage).
- Crypto & Macro/News/Calendar intelligence: `intelligence.data_sources` caches under
  `intelligence_root` (`orderflow/`, `orderbook_snapshots/`, `macro/`, `events/`, `news/`).

Non-negotiable Governance & Identity Boundaries:
1. Distinct identity separation between `QUOTEX_OTC`, `QUOTEX_NON_OTC`,
   `EXTERNAL_FOREX`, and `EXTERNAL_CRYPTO`.
2. External prices must NEVER substitute for missing Quotex candles or resolve Quotex
   predictions/outcomes, and must NEVER be labeled as Quotex prices (`is_live_verified=False`).
3. `QUOTEX_OTC` instruments are strictly isolated from underlying FX/Crypto proxy
   directional feeds (`otc_isolated_context_only=True`, `directional_bias_score=0.0`);
   they receive only macro volatility, session, and calendar-event caution tags.
4. Strict causality (`available_at_utc <= reference_cutoff_utc` and
   `published_at_utc <= reference_cutoff_utc`) across all snapshot & historical joins.
5. Honest freshness/staleness & offline provider health handling (`FRESH`, `PARTIAL_STALE`,
   `STALE`, `OFFLINE_NO_DATA`) without fabricating market observations.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import json
import math
import os
from pathlib import Path
import threading
from typing import Any

import numpy as np
import pandas as pd

from core.logging import get_logger
from core.storage_paths import assert_isolated_storage_write, get_research_dir, get_storage_root, resolve_default_research_root
from intelligence.quotex.quotex_instruments import (
    QuotexInstrumentProfile,
    QuotexOTCClassification,
    classify_quotex_instrument,
)

logger = get_logger("quotex_external_context")

DEFAULT_INTELLIGENCE_ROOT = resolve_default_research_root() / "intelligence"
DEFAULT_QUOTEX_RESEARCH_ROOT = resolve_default_research_root() / "quotex"

EXTERNAL_CONTEXT_SCHEMA_VERSION = "QUOTEX-EXT-CTX-v1.0"
DEFAULT_FX_QUOTE_STALE_SECONDS = 300.0
DEFAULT_CRYPTO_ORDERFLOW_STALE_SECONDS = 3600.0
DEFAULT_L2_STALE_SECONDS = 900.0
DEFAULT_MACRO_STALE_SECONDS = 7 * 86400.0
DEFAULT_NEWS_STALE_SECONDS = 7 * 86400.0
DEFAULT_CALENDAR_STALE_SECONDS = 14 * 86400.0

_FRED_PAIR_SERIES: dict[str, tuple[str, str, int]] = {
    # series_col: (base_ccy, quote_ccy, invert_for_base_in_usd_terms)
    # DEXUSEU = USD per 1 EUR -> +1 means EUR appreciates vs USD
    "val_DEXUSEU": ("EUR", "USD", 1),
    "val_DEXUSUK": ("GBP", "USD", 1),
    "val_DEXUSAL": ("AUD", "USD", 1),
    # DEXSZUS = CHF per 1 USD -> +1 means USD appreciates vs CHF (invert = -1 for CHF vs USD)
    "val_DEXSZUS": ("CHF", "USD", -1),
    "val_DEXCAUS": ("CAD", "USD", -1),
    "val_DEXINUS": ("INR", "USD", -1),
}


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
        return v if math.isfinite(v) else float(default)
    except (TypeError, ValueError):
        return float(default)


def _as_utc_ns(series: pd.Series, *, unit: str | None = None) -> pd.Series:
    """Normalize a datetime-like Series strictly to `datetime64[ns, UTC]` for uniform merge_asof/searchsorted."""
    dt = pd.to_datetime(series, unit=unit, utc=True, errors="coerce") if unit else pd.to_datetime(series, utc=True, errors="coerce")
    try:
        return dt.dt.as_unit("ns")
    except Exception:
        return dt.astype("datetime64[ns, UTC]")


def _clip(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _parse_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        dt = value.to_pydatetime()
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        try:
            ts = pd.to_datetime(text, utc=True, errors="coerce")
            if pd.isna(ts):
                return None
            return ts.to_pydatetime().astimezone(UTC)
        except Exception:
            return None


def _resolve_research_root(research_root: Path | str | None) -> Path:
    if research_root is not None and str(research_root).strip():
        return Path(research_root)
    st_root = get_storage_root()
    if st_root is not None:
        return st_root / "quotex_research"
    res_dir = get_research_dir()
    if res_dir is not None:
        return res_dir / "quotex"
    return DEFAULT_QUOTEX_RESEARCH_ROOT


def _resolve_intelligence_root(intelligence_root: Path | str | None) -> Path:
    if intelligence_root is not None and str(intelligence_root).strip():
        return Path(intelligence_root)
    env_dir = os.environ.get("JARVIS_EXTERNAL_INTELLIGENCE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    st_root = get_storage_root()
    if st_root is not None:
        candidate = st_root / "external_intelligence"
        if candidate.exists():
            return candidate
    if DEFAULT_INTELLIGENCE_ROOT.exists():
        return DEFAULT_INTELLIGENCE_ROOT
    return (st_root / "external_intelligence") if st_root is not None else DEFAULT_INTELLIGENCE_ROOT


def _atomic_write_json(path: Path, payload: Any) -> None:
    assert_isolated_storage_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    assert_isolated_storage_write(tmp)
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


@dataclass(frozen=True)
class QuotexExternalMappingDescriptor:
    """Formal identity & provider mapping between Quotex and external documented sources."""

    quotex_symbol: str
    identity_class: str  # QUOTEX_OTC | QUOTEX_NON_OTC | QUOTEX_UNREGISTERED
    analysis_track: str  # OTC | NON_OTC | ISOLATED_UNVERIFIED
    asset_type: str
    underlying_instrument: str | None
    external_identity_class: str  # EXTERNAL_FOREX | EXTERNAL_CRYPTO | NONE_PROPRIETARY
    base_currency: str | None
    quote_currency: str | None
    pair_orientation: str
    fx_spot_symbol: str | None
    binance_spot_symbol: str | None
    binance_perp_symbol: str | None
    coinbase_product_id: str | None
    kraken_pair: str | None
    ecb_pair: str | None
    fred_series: str | None
    news_scopes: tuple[str, ...]
    calendar_currencies: tuple[str, ...]
    otc_isolated_context_only: bool
    allow_proxy_price_substitution: bool
    allow_directional_proxy_signal: bool
    external_data_role: str
    is_executable: bool
    execution_quarantined: bool
    mapping_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def resolve_quotex_external_mapping(
    symbol_or_profile: str | QuotexInstrumentProfile,
    *,
    allow_unregistered: bool = False,
) -> QuotexExternalMappingDescriptor:
    """Map a Quotex instrument cleanly to documented external providers without coercion."""
    profile = (
        symbol_or_profile
        if isinstance(symbol_or_profile, QuotexInstrumentProfile)
        else classify_quotex_instrument(symbol_or_profile, allow_unregistered=allow_unregistered)
    )
    if getattr(profile, "is_executable", False) or not getattr(profile, "execution_quarantined", True):
        raise AssertionError(f"SAFETY VIOLATION: Quotex profile {profile.canonical_symbol} is not execution quarantined.")

    is_otc = bool(profile.is_otc or profile.otc_classification == QuotexOTCClassification.OTC)
    if not profile.is_registered:
        id_class = "QUOTEX_UNREGISTERED"
    elif is_otc:
        id_class = "QUOTEX_OTC"
    else:
        id_class = "QUOTEX_NON_OTC"

    underlying = profile.underlying_instrument
    asset_type = str(profile.asset_type or "")

    # Proprietary synthetic OTC stocks have NO legitimate underlying exchange equivalent for price/direction
    if asset_type == "PROPRIETARY_OTC" or not profile.is_registered:
        return QuotexExternalMappingDescriptor(
            quotex_symbol=profile.canonical_symbol,
            identity_class=id_class,
            analysis_track=profile.analysis_track,
            asset_type=asset_type,
            underlying_instrument=underlying,
            external_identity_class="NONE_PROPRIETARY",
            base_currency=None,
            quote_currency="USD" if asset_type == "PROPRIETARY_OTC" else None,
            pair_orientation="PROPRIETARY_SYNTHETIC_NO_UNDERLYING",
            fx_spot_symbol=None,
            binance_spot_symbol=None,
            binance_perp_symbol=None,
            coinbase_product_id=None,
            kraken_pair=None,
            ecb_pair=None,
            fred_series=None,
            news_scopes=("MACRO_USD",),
            calendar_currencies=("USD",),
            otc_isolated_context_only=True,
            allow_proxy_price_substitution=False,
            allow_directional_proxy_signal=False,
            external_data_role="MACRO_RISK_CAUTION_ONLY_NO_PROXY_DIRECTION",
            is_executable=False,
            execution_quarantined=True,
            mapping_confidence=float(profile.mapping_confidence),
        )

    if asset_type == "CRYPTO_PROXY" or (underlying and underlying.startswith("CRYPTO:")):
        raw_sym = str(underlying or profile.provider_symbol).replace("CRYPTO:", "").upper()
        base = "BTC" if "BTC" in raw_sym else ("ETH" if "ETH" in raw_sym else ("SOL" if "SOL" in raw_sym else raw_sym[:3]))
        quote = "USDT" if "USDT" in raw_sym else "USD"
        binance_sym = f"{base}USDT"
        kraken_map = {"BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD"}
        return QuotexExternalMappingDescriptor(
            quotex_symbol=profile.canonical_symbol,
            identity_class=id_class,
            analysis_track=profile.analysis_track,
            asset_type=asset_type,
            underlying_instrument=underlying,
            external_identity_class="EXTERNAL_CRYPTO",
            base_currency=base,
            quote_currency=quote,
            pair_orientation=f"{base}_OVER_{quote}",
            fx_spot_symbol=None,
            binance_spot_symbol=binance_sym,
            binance_perp_symbol=binance_sym,
            coinbase_product_id=f"{base}-USD",
            kraken_pair=kraken_map.get(base),
            ecb_pair=None,
            fred_series="VIXCLS",
            news_scopes=("CRYPTO", "MACRO_USD"),
            calendar_currencies=("USD",),
            otc_isolated_context_only=is_otc,
            allow_proxy_price_substitution=False,
            allow_directional_proxy_signal=not is_otc,
            external_data_role=(
                "MACRO_VOLATILITY_CONTEXT_ONLY"
                if is_otc
                else "CONTEXT_ONLY_NEVER_QUOTEX_PRICE"
            ),
            is_executable=False,
            execution_quarantined=True,
            mapping_confidence=float(profile.mapping_confidence),
        )

    # Forex (Spot Proxy or OTC Proxy)
    clean_fx = str(underlying or profile.provider_symbol).replace("FX:", "").replace("_OTC", "").upper()
    base = clean_fx[:3] if len(clean_fx) >= 6 else None
    quote = clean_fx[3:6] if len(clean_fx) >= 6 else None
    fred_direct_map = {
        "EURUSD": "val_DEXUSEU",
        "GBPUSD": "val_DEXUSUK",
        "AUDUSD": "val_DEXUSAL",
        "USDCHF": "val_DEXSZUS",
        "USDCAD": "val_DEXCAUS",
        "USDINR": "val_DEXINUS",
    }
    scopes = ["FOREX", "MACRO_USD"]
    if base == "EUR" or quote == "EUR":
        scopes.append("MACRO_EUR")
    cal_ccys = tuple(dict.fromkeys([c for c in (base, quote, "USD") if c]))

    return QuotexExternalMappingDescriptor(
        quotex_symbol=profile.canonical_symbol,
        identity_class=id_class,
        analysis_track=profile.analysis_track,
        asset_type=asset_type,
        underlying_instrument=underlying,
        external_identity_class="EXTERNAL_FOREX",
        base_currency=base,
        quote_currency=quote,
        pair_orientation=f"{base}_OVER_{quote}" if (base and quote) else "UNKNOWN_ORIENTATION",
        fx_spot_symbol=f"FX:{clean_fx}" if not is_otc else None,  # Do NOT bind FX spot symbol for directional substitution on OTC!
        binance_spot_symbol=None,
        binance_perp_symbol=None,
        coinbase_product_id=None,
        kraken_pair=clean_fx if not is_otc else None,
        ecb_pair=clean_fx if (not is_otc and ("EUR" in (base, quote))) else None,
        fred_series=fred_direct_map.get(clean_fx),
        news_scopes=tuple(scopes),
        calendar_currencies=cal_ccys,
        otc_isolated_context_only=is_otc,
        allow_proxy_price_substitution=False,
        allow_directional_proxy_signal=not is_otc,
        external_data_role=(
            "OTC_ISOLATED_MACRO_EVENT_CAUTION_ONLY"
            if is_otc
            else "CONTEXT_ONLY_NEVER_QUOTEX_PRICE"
        ),
        is_executable=False,
        execution_quarantined=True,
        mapping_confidence=float(profile.mapping_confidence),
    )


def list_all_external_mappings() -> list[dict[str, Any]]:
    """Return formal Stage 12 mappings across all registered Quotex instruments."""
    from intelligence.quotex.quotex_instruments import list_quotex_catalog_profiles

    return [resolve_quotex_external_mapping(p).to_dict() for p in list_quotex_catalog_profiles()]


class QuotexExternalContextEngine:
    """Point-in-time cross-market & macro/orderflow/news/calendar intelligence provider."""

    _lock = threading.RLock()

    def __init__(
        self,
        *,
        intelligence_root: Path | str | None = None,
        research_root: Path | str | None = None,
        fx_quote_stale_seconds: float = DEFAULT_FX_QUOTE_STALE_SECONDS,
        crypto_stale_seconds: float = DEFAULT_CRYPTO_ORDERFLOW_STALE_SECONDS,
        l2_stale_seconds: float = DEFAULT_L2_STALE_SECONDS,
        macro_stale_seconds: float = DEFAULT_MACRO_STALE_SECONDS,
        news_stale_seconds: float = DEFAULT_NEWS_STALE_SECONDS,
        calendar_stale_seconds: float = DEFAULT_CALENDAR_STALE_SECONDS,
    ) -> None:
        self.intelligence_root = _resolve_intelligence_root(intelligence_root)
        self.research_root = _resolve_research_root(research_root)
        self.context_state_dir = self.research_root / "external_context"
        self.fx_quote_stale_seconds = float(fx_quote_stale_seconds)
        self.crypto_stale_seconds = float(crypto_stale_seconds)
        self.l2_stale_seconds = float(l2_stale_seconds)
        self.macro_stale_seconds = float(macro_stale_seconds)
        self.news_stale_seconds = float(news_stale_seconds)
        self.calendar_stale_seconds = float(calendar_stale_seconds)
        self._fred_cache: pd.DataFrame | None = None
        self._fred_mtime: float | None = None
        self._news_cache: pd.DataFrame | None = None
        self._news_mtime: float | None = None

    # ------------------------------------------------------------------
    # Provider Health & Optional Asynchronous / Manual Refresh
    # ------------------------------------------------------------------

    def get_provider_capabilities_and_health(self) -> dict[str, Any]:
        """Inspect reused JARVIS external providers and local cache artifacts without hitting network."""
        from forex.providers.configurable_adapters import load_forex_credentials

        providers: list[dict[str, Any]] = []
        try:
            from forex.providers.manager import ForexProviderManager

            mgr = ForexProviderManager.get_instance()
            statuses = mgr.get_all_health_statuses()
            for pname, st in sorted(statuses.items()):
                state_str = getattr(st.state, "value", str(st.state)) if hasattr(st, "state") else str(st)
                providers.append({
                    "provider": str(pname),
                    "category": "EXTERNAL_FOREX",
                    "auth_type": "FREE_PUBLIC_API",
                    "state": state_str,
                    "error_count": int(getattr(st, "error_count", 0) or 0),
                    "last_error": getattr(st, "last_error", None),
                    "latency_ms": round(_safe_float(getattr(st, "latency_ms", 0.0)), 1),
                    "documented_capabilities": "Spot FX quotes / reference rates (non-Quotex context only)",
                })
        except Exception as exc:
            providers.append({
                "provider": "FOREX_PROVIDER_MANAGER",
                "category": "EXTERNAL_FOREX",
                "auth_type": "MIXED",
                "state": "UNAVAILABLE",
                "error_count": 1,
                "last_error": f"{type(exc).__name__}: {exc}",
                "latency_ms": 0.0,
                "documented_capabilities": "Forex provider inspection failed",
            })

        try:
            creds = load_forex_credentials()
            for cname, cfg in sorted(creds.items()):
                has_key = bool(cfg.get("api_key"))
                providers.append({
                    "provider": f"CONFIGURABLE_{cname.upper()}",
                    "category": "EXTERNAL_FOREX",
                    "auth_type": "API_KEY_ENV",
                    "state": "CREDENTIAL_CONFIGURED" if has_key else "UNCONFIGURED_NO_KEY",
                    "error_count": 0,
                    "last_error": None if has_key else "API key env var not set; using key-free providers/caches",
                    "latency_ms": 0.0,
                    "documented_capabilities": "Optional authenticated FX tier",
                })
        except Exception:
            pass

        # Documented cache & public REST endpoints reused from intelligence.data_sources
        macro_pq = self.intelligence_root / "macro" / "fred_macro_causal_panel.parquet"
        cal_json = self.intelligence_root / "events" / "economic_calendar_snapshot.json"
        news_pq = self.intelligence_root / "news" / "news_sentiment_ledger.parquet"
        l2_jsonl = self.intelligence_root / "orderbook_snapshots" / "live_l2_snapshots.jsonl"
        of_dir = self.intelligence_root / "orderflow"
        of_files = list(of_dir.glob("*.parquet")) if of_dir.exists() else []

        def _cache_row(name: str, category: str, path: Path, desc: str) -> dict[str, Any]:
            exists = path.exists()
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat() if exists else None
            return {
                "provider": name,
                "category": category,
                "auth_type": "FREE_PUBLIC_API_CACHED",
                "state": "CACHE_PRESENT" if exists else "CACHE_MISSING",
                "error_count": 0 if exists else 1,
                "last_error": None if exists else f"Missing {path.name}",
                "latency_ms": 0.0,
                "cache_updated_utc": mtime,
                "documented_capabilities": desc,
            }

        providers.extend([
            _cache_row("FRED_MACRO_PANEL", "EXTERNAL_MACRO", macro_pq, "Yields, DXY, VIX, Oil, NIKKEI & Major FX daily causal panel"),
            _cache_row("ECONOMIC_CALENDAR", "EXTERNAL_EVENTS", cal_json, "Scheduled macro calendar + deterministic UTC NFP/turn-of-month"),
            _cache_row("RSS_NEWS_SENTIMENT", "EXTERNAL_NEWS", news_pq, "Fed, ECB, FXStreet & CoinTelegraph causal RSS ledger"),
            _cache_row("CRYPTO_L2_DEPTH_AND_FAPI", "EXTERNAL_CRYPTO", l2_jsonl, "Binance Vision, Coinbase & Kraken L2 orderbook + FAPI OI/taker"),
            {
                "provider": "BINANCE_SPOT_AND_FAPI_ORDERFLOW",
                "category": "EXTERNAL_CRYPTO",
                "auth_type": "FREE_PUBLIC_API_CACHED",
                "state": "CACHE_PRESENT" if of_files else "CACHE_MISSING",
                "error_count": 0 if of_files else 1,
                "last_error": None if of_files else "No cached crypto orderflow parquets present",
                "latency_ms": 0.0,
                "cache_updated_utc": (
                    datetime.fromtimestamp(max(p.stat().st_mtime for p in of_files), tz=UTC).isoformat()
                    if of_files
                    else None
                ),
                "documented_capabilities": f"Spot/Perp klines + funding + taker flow ({len(of_files)} parquets)",
            },
        ])

        pub_man_path = self.intelligence_root / "public_acquisition_manifest.json"
        if pub_man_path.exists():
            try:
                pman = json.loads(pub_man_path.read_text(encoding="utf-8"))
                fx_cov = pman.get("external_forex") or {}
                cr_cov = pman.get("external_crypto") or {}
                cr_series = sum(len(v) for v in cr_cov.values() if isinstance(v, dict)) if isinstance(cr_cov, dict) else 0
                providers.append({
                    "provider": "PUBLIC_EXTERNAL_HISTORICAL_ACQ",
                    "category": "EXTERNAL_FX_AND_CRYPTO",
                    "auth_type": "FREE_PUBLIC_API_CACHED",
                    "state": "CACHE_PRESENT" if (fx_cov or cr_series) else "CACHE_MISSING",
                    "error_count": len(pman.get("errors") or []),
                    "last_error": "; ".join(pman.get("errors") or [])[:120] or None,
                    "latency_ms": 0.0,
                    "cache_updated_utc": pman.get("completed_at_utc"),
                    "documented_capabilities": (
                        f"EXTERNAL_FOREX series={len(fx_cov)}, EXTERNAL_CRYPTO series={cr_series} "
                        f"[{pman.get('status', 'UNKNOWN')}] (Isolated from Quotex OTC/Non-OTC)"
                    ),
                })
            except Exception:
                pass

        healthy = sum(1 for p in providers if p["state"] in ("HEALTHY", "CACHE_PRESENT", "CREDENTIAL_CONFIGURED"))
        unavailable = sum(1 for p in providers if p["state"] in ("UNAVAILABLE", "CACHE_MISSING", "FAILED", "OPEN"))
        return {
            "schema_version": EXTERNAL_CONTEXT_SCHEMA_VERSION,
            "intelligence_root": str(self.intelligence_root),
            "providers": providers,
            "total_providers": len(providers),
            "healthy_or_cached_count": healthy,
            "unavailable_or_missing_count": unavailable,
        }

    def refresh_external_sources(
        self,
        *,
        symbol: str | None = None,
        refresh_fx_quote: bool = True,
        refresh_crypto_l2: bool = False,
        refresh_macro_news_cal: bool = False,
        progress_cb: Any = None,
        cancel_check: Any = None,
    ) -> dict[str, Any]:
        """Explicit opt-in refresh against documented live public APIs; fails cleanly offline."""
        results: dict[str, Any] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "quotex_symbol": symbol,
            "steps": [],
            "provider_failures": [],
        }
        if callable(cancel_check) and cancel_check():
            results["cancelled"] = True
            return results

        mapping = resolve_quotex_external_mapping(symbol) if symbol else None
        if refresh_fx_quote:
            if callable(progress_cb):
                progress_cb(20, "Querying ForexProviderManager (Kraken / ECB)...")
            fx_sym = (mapping.fx_spot_symbol if (mapping and mapping.fx_spot_symbol) else "FX:EURUSD")
            try:
                from forex.providers.manager import ForexProviderManager

                mgr = ForexProviderManager.get_instance()
                q = mgr.get_live_quote(fx_sym)
                if q is not None:
                    results["steps"].append({
                        "source": "ForexProviderManager",
                        "symbol": fx_sym,
                        "status": "OK",
                        "provider": getattr(q, "provider", "UNKNOWN"),
                        "timestamp_utc": getattr(q, "timestamp_utc", None),
                        "bid": getattr(q, "bid", None),
                        "ask": getattr(q, "ask", None),
                    })
                else:
                    results["provider_failures"].append(f"ForexProviderManager returned no quote for {fx_sym}")
            except Exception as exc:
                results["provider_failures"].append(f"ForexProviderManager error: {type(exc).__name__}: {exc}")

        if callable(cancel_check) and cancel_check():
            results["cancelled"] = True
            return results

        if refresh_crypto_l2:
            if callable(progress_cb):
                progress_cb(55, "Refreshing Binance/Coinbase/Kraken L2 & FAPI snapshots...")
            try:
                from intelligence import data_sources as ds

                snaps = ds.capture_live_orderbook_snapshots(["BTCUSDT", "ETHUSDT", "SOLUSDT"])
                results["steps"].append({"source": "L2_SNAPSHOTS", "status": "OK", "captured": len(snaps)})
            except Exception as exc:
                results["provider_failures"].append(f"L2 refresh failed: {type(exc).__name__}: {exc}")

        if refresh_macro_news_cal:
            if callable(progress_cb):
                progress_cb(85, "Refreshing Economic Calendar & RSS News...")
            try:
                from intelligence import data_sources as ds

                cal = ds.acquire_economic_calendar()
                news = ds.acquire_news_sentiment(force_refresh=True)
                results["steps"].append({
                    "source": "CALENDAR_AND_NEWS",
                    "status": str(cal.get("status", "UNKNOWN")),
                    "news_articles": int(news.get("total_articles", 0)),
                })
            except Exception as exc:
                results["provider_failures"].append(f"Macro/News/Calendar refresh failed: {type(exc).__name__}: {exc}")

        if callable(progress_cb):
            progress_cb(100, "External intelligence refresh finished.")
        results["capabilities_after"] = self.get_provider_capabilities_and_health()
        return results

    # ------------------------------------------------------------------
    # Internal Causal File Readers (strict <= reference_cutoff_utc)
    # ------------------------------------------------------------------

    def _load_fred_df(self) -> pd.DataFrame | None:
        path = self.intelligence_root / "macro" / "fred_macro_causal_panel.parquet"
        if not path.exists():
            return None
        try:
            mtime = path.stat().st_mtime
            if self._fred_cache is not None and self._fred_mtime == mtime:
                return self._fred_cache
            df = pd.read_parquet(path)
            if df.empty or "available_at_utc" not in df.columns:
                return None
            df = df.copy()
            df["available_at_utc"] = _as_utc_ns(df["available_at_utc"])
            df = df.dropna(subset=["available_at_utc"]).sort_values("available_at_utc").reset_index(drop=True)
            self._fred_cache = df
            self._fred_mtime = mtime
            return df
        except Exception as exc:
            logger.warning("Failed to read FRED causal macro panel", error=str(exc))
            return None

    def _load_news_df(self) -> pd.DataFrame | None:
        path = self.intelligence_root / "news" / "news_sentiment_ledger.parquet"
        if not path.exists():
            return None
        try:
            mtime = path.stat().st_mtime
            if self._news_cache is not None and self._news_mtime == mtime:
                return self._news_cache
            df = pd.read_parquet(path)
            if df.empty or "published_at_utc" not in df.columns:
                return None
            df = df.copy()
            df["published_at_utc"] = _as_utc_ns(df["published_at_utc"])
            df = df.dropna(subset=["published_at_utc"]).sort_values("published_at_utc").reset_index(drop=True)
            self._news_cache = df
            self._news_mtime = mtime
            return df
        except Exception as exc:
            logger.warning("Failed to read news sentiment ledger", error=str(exc))
            return None

    def _read_causal_macro_and_fx_strength(
        self,
        *,
        cutoff_dt: datetime,
        mapping: QuotexExternalMappingDescriptor,
        use_live_fx_memory: bool = True,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "available": False,
            "available_at_utc": None,
            "age_seconds": None,
            "is_stale": True,
            "source": "FRED_MACRO_CAUSAL_PANEL",
            "vix_level": None,
            "vix_5chg": 0.0,
            "vix_z20": 0.0,
            "dxy_ret1": 0.0,
            "dxy_ret5": 0.0,
            "yield_curve_10_2": None,
            "real_rate_10y": None,
            "oil_ret5": 0.0,
            "nikkei_ret1": 0.0,
            "is_rate_shift": False,
            "volatility_regime": "UNKNOWN",
            "currency_strength": {},
            "pair_strength_spread": 0.0,
            "related_pair_direction": 0,
            "live_fx_quote": None,
            "failure_reason": None,
        }
        df = self._load_fred_df()
        if df is not None and not df.empty:
            sub = df[df["available_at_utc"] <= pd.Timestamp(cutoff_dt)]
            if not sub.empty:
                latest = sub.iloc[-1]
                avail_dt = _parse_utc(latest["available_at_utc"])
                age_sec = (cutoff_dt - avail_dt).total_seconds() if avail_dt is not None else float("inf")
                is_stale = age_sec > self.macro_stale_seconds
                vix_lv = _safe_float(latest.get("val_VIXCLS"), float("nan"))
                vix_5chg = _safe_float(latest.get("macro_vix_5chg"), 0.0)
                vix_z = _safe_float(latest.get("macro_vix_z20"), 0.0)
                dxy_r1 = _safe_float(latest.get("macro_dxy_ret1"), 0.0)
                dxy_r5 = _safe_float(latest.get("macro_dxy_ret5"), 0.0)
                yc = _safe_float(latest.get("macro_yield_curve_10_2"), float("nan"))
                rr10 = _safe_float(latest.get("macro_real_rate_10y"), float("nan"))

                vol_reg = "NORMAL_VOL"
                if math.isfinite(vix_lv):
                    if vix_lv >= 28.0 or vix_z >= 2.0:
                        vol_reg = "CRISIS_VOL_SHOCK"
                    elif vix_lv >= 20.0 or vix_z >= 1.2:
                        vol_reg = "ELEVATED_VOL"
                    elif vix_lv <= 14.0 and vix_z <= -0.5:
                        vol_reg = "LOW_VOL"

                # Causal Currency Strength vs USD (scaled roughly into -1..+1 via tanh(ret * 65))
                ccy_raw: dict[str, list[float]] = {"USD": [dxy_r5 * 0.7 + dxy_r1 * 0.3]}
                tail5 = sub.tail(6)
                for col, (base_c, quote_c, inv) in _FRED_PAIR_SERIES.items():
                    if col in sub.columns:
                        vals = pd.to_numeric(tail5[col], errors="coerce").dropna()
                        if len(vals) >= 2 and float(vals.iloc[0]) > 0.0 and float(vals.iloc[-1]) > 0.0:
                            r5 = math.log(float(vals.iloc[-1]) / float(vals.iloc[0])) * float(inv)
                            r1 = (
                                math.log(float(vals.iloc[-1]) / float(vals.iloc[-2])) * float(inv)
                                if float(vals.iloc[-2]) > 0.0
                                else r5
                            )
                            comp = 0.7 * r5 + 0.3 * r1
                            ccy_raw.setdefault(base_c, []).append(comp)
                            ccy_raw.setdefault(quote_c, []).append(-comp)

                ccy_strength: dict[str, float] = {
                    c: round(math.tanh(float(np.mean(vs)) * 80.0), 4)
                    for c, vs in ccy_raw.items()
                    if vs
                }

                # Pair strength spread in exact BASE_OVER_QUOTE orientation (only directional for NON_OTC FX!)
                pair_spread = 0.0
                if (
                    mapping.external_identity_class == "EXTERNAL_FOREX"
                    and mapping.allow_directional_proxy_signal
                    and mapping.base_currency
                    and mapping.quote_currency
                ):
                    b_str = ccy_strength.get(mapping.base_currency)
                    q_str = ccy_strength.get(mapping.quote_currency)
                    if b_str is not None and q_str is not None:
                        pair_spread = _clip((b_str - q_str) * 0.5, -1.0, 1.0)

                out.update({
                    "available": True,
                    "available_at_utc": avail_dt.isoformat() if avail_dt else None,
                    "age_seconds": round(max(0.0, age_sec), 1),
                    "is_stale": bool(is_stale),
                    "vix_level": round(vix_lv, 3) if math.isfinite(vix_lv) else None,
                    "vix_5chg": round(vix_5chg, 4),
                    "vix_z20": round(vix_z, 3),
                    "dxy_ret1": round(dxy_r1, 5),
                    "dxy_ret5": round(dxy_r5, 5),
                    "yield_curve_10_2": round(yc, 4) if math.isfinite(yc) else None,
                    "real_rate_10y": round(rr10, 4) if math.isfinite(rr10) else None,
                    "oil_ret5": round(_safe_float(latest.get("macro_oil_ret5"), 0.0), 5),
                    "nikkei_ret1": round(_safe_float(latest.get("macro_nikkei_ret1"), 0.0), 5),
                    "is_rate_shift": bool(_safe_float(latest.get("macro_is_rate_shift"), 0.0) > 0.5),
                    "volatility_regime": vol_reg,
                    "currency_strength": ccy_strength,
                    "pair_strength_spread": round(pair_spread, 4),
                    "related_pair_direction": (
                        1 if pair_spread >= 0.08 else (-1 if pair_spread <= -0.08 else 0)
                    ),
                })
                if is_stale:
                    out["failure_reason"] = f"FRED macro panel stale by {age_sec / 86400.0:.1f}d"
            else:
                out["failure_reason"] = "No FRED macro rows at or before reference_cutoff_utc"
        else:
            out["failure_reason"] = "FRED macro parquet unavailable"

        # Optional cached/in-memory live FX quote from ForexProviderManager (ONLY for Non-OTC & strict <= cutoff)
        if (
            use_live_fx_memory
            and mapping.external_identity_class == "EXTERNAL_FOREX"
            and mapping.allow_directional_proxy_signal
            and mapping.fx_spot_symbol
        ):
            try:
                from forex.providers.manager import ForexProviderManager

                mgr = ForexProviderManager.get_instance()
                cache_quote = None
                if hasattr(mgr, "_last_quotes") and isinstance(mgr._last_quotes, dict):
                    clean_key = mapping.fx_spot_symbol.replace("FX:", "")
                    cache_quote = mgr._last_quotes.get(mapping.fx_spot_symbol) or mgr._last_quotes.get(clean_key)
                if cache_quote is not None:
                    q_dt = _parse_utc(getattr(cache_quote, "timestamp_utc", None))
                    if q_dt is not None and q_dt <= cutoff_dt:
                        q_age = (cutoff_dt - q_dt).total_seconds()
                        out["live_fx_quote"] = {
                            "provider": str(getattr(cache_quote, "provider", "UNKNOWN")),
                            "symbol": mapping.fx_spot_symbol,
                            "timestamp_utc": q_dt.isoformat(),
                            "age_seconds": round(q_age, 1),
                            "is_stale": bool(q_age > self.fx_quote_stale_seconds),
                            "bid": getattr(cache_quote, "bid", None),
                            "ask": getattr(cache_quote, "ask", None),
                            "spread_pips": getattr(cache_quote, "spread_pips", None),
                            "identity_class": "EXTERNAL_FOREX",
                        }
            except Exception:
                pass
        return out

    def _read_causal_crypto_context(
        self,
        *,
        cutoff_dt: datetime,
        mapping: QuotexExternalMappingDescriptor,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "applicable": mapping.external_identity_class == "EXTERNAL_CRYPTO" and not mapping.otc_isolated_context_only,
            "available": False,
            "orderflow_available": False,
            "l2_available": False,
            "timestamp_utc": None,
            "age_seconds": None,
            "is_stale": True,
            "spot_perp_basis_bps": None,
            "spot_perp_divergence_flag": False,
            "funding_rate": None,
            "funding_extreme_flag": False,
            "spot_taker_imbalance": 0.0,
            "perp_taker_imbalance": 0.0,
            "l2_obi_top5": None,
            "l2_obi_top20": None,
            "l2_spread_bps": None,
            "l2_venue_disagreement": None,
            "fapi_oi_change_1h_pct": None,
            "fapi_taker_buy_sell_ratio": None,
            "directional_score": 0.0,
            "sources": [],
            "failure_reason": None,
        }
        if not out["applicable"] or not mapping.binance_spot_symbol:
            out["failure_reason"] = (
                "OTC isolated from external crypto proxy"
                if mapping.otc_isolated_context_only
                else "Not a Crypto Non-OTC instrument"
            )
            return out

        sym_code = mapping.binance_spot_symbol
        of_candidates = [
            self.intelligence_root / "orderflow" / f"CRYPTO_{sym_code}_15m_orderflow.parquet",
            self.intelligence_root / "orderflow" / f"CRYPTO_{sym_code}_1h_orderflow.parquet",
        ]
        of_path = next((p for p in of_candidates if p.exists()), None)
        cutoff_ts = pd.Timestamp(cutoff_dt)
        latest_of_dt: datetime | None = None
        if of_path is not None:
            try:
                of_df = pd.read_parquet(of_path)
                if not of_df.empty:
                    if "close_time_ms" in of_df.columns:
                        of_df = of_df.copy()
                        of_df["bar_close_utc"] = _as_utc_ns(of_df["close_time_ms"], unit="ms")
                    elif "timestamp" in of_df.columns:
                        of_df = of_df.copy()
                        of_df["bar_close_utc"] = _as_utc_ns(of_df["timestamp"])
                    else:
                        of_df = pd.DataFrame()
                    if not of_df.empty and "bar_close_utc" in of_df.columns:
                        sub = of_df[of_df["bar_close_utc"] <= cutoff_ts].sort_values("bar_close_utc")
                        if not sub.empty:
                            row = sub.iloc[-1]
                            latest_of_dt = _parse_utc(row["bar_close_utc"])
                            close_px = _safe_float(row.get("close"), 0.0)
                            perp_px = _safe_float(row.get("perp_close"), close_px)
                            vol = _safe_float(row.get("volume"), 0.0)
                            tbuy = _safe_float(row.get("taker_buy_base"), 0.0)
                            pvol = _safe_float(row.get("perp_volume"), 0.0)
                            ptbuy = _safe_float(row.get("perp_taker_buy_base"), 0.0)
                            fund = _safe_float(row.get("funding_rate"), float("nan"))

                            basis_bps = ((perp_px - close_px) / close_px) * 10000.0 if close_px > 0 and perp_px > 0 else 0.0
                            spot_imb = _clip((2.0 * (tbuy / vol) - 1.0), -1.0, 1.0) if vol > 1e-12 else 0.0
                            perp_imb = _clip((2.0 * (ptbuy / pvol) - 1.0), -1.0, 1.0) if pvol > 1e-12 else 0.0
                            age_of = (cutoff_dt - latest_of_dt).total_seconds() if latest_of_dt else float("inf")
                            is_of_stale = age_of > self.crypto_stale_seconds

                            fund_extreme = bool(math.isfinite(fund) and abs(fund) >= 0.0005)
                            basis_div = bool(abs(basis_bps) >= 25.0)
                            out.update({
                                "orderflow_available": True,
                                "available": True,
                                "timestamp_utc": latest_of_dt.isoformat() if latest_of_dt else None,
                                "age_seconds": round(max(0.0, age_of), 1),
                                "is_stale": bool(is_of_stale),
                                "spot_perp_basis_bps": round(basis_bps, 2),
                                "spot_perp_divergence_flag": basis_div,
                                "funding_rate": round(fund, 6) if math.isfinite(fund) else None,
                                "funding_extreme_flag": fund_extreme,
                                "spot_taker_imbalance": round(spot_imb, 4),
                                "perp_taker_imbalance": round(perp_imb, 4),
                            })
                            out["sources"].append(f"BINANCE_ORDERFLOW:{of_path.name}")
            except Exception as exc:
                out["failure_reason"] = f"Crypto orderflow read error: {type(exc).__name__}: {exc}"

        # Read causal L2 snapshots & FAPI derivatives
        l2_path = self.intelligence_root / "orderbook_snapshots" / "live_l2_snapshots.jsonl"
        canon_crypto = f"CRYPTO:{sym_code}"
        if l2_path.exists():
            try:
                l2_rows: list[dict[str, Any]] = []
                fapi_rows: list[dict[str, Any]] = []
                latest_l2_dt: datetime | None = None
                for line in l2_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line_s = line.strip()
                    if not line_s:
                        continue
                    try:
                        rec = json.loads(line_s)
                    except Exception:
                        continue
                    if str(rec.get("symbol", "")).upper() != canon_crypto:
                        continue
                    ts = _parse_utc(rec.get("timestamp_utc"))
                    if ts is None or ts > cutoff_dt:
                        continue
                    rec["_ts"] = ts
                    if "obi_top5" in rec:
                        l2_rows.append(rec)
                    if "sum_open_interest" in rec or "taker_buy_sell_ratio" in rec:
                        fapi_rows.append(rec)
                    if latest_l2_dt is None or ts > latest_l2_dt:
                        latest_l2_dt = ts

                if l2_rows:
                    max_l2_ts = max(r["_ts"] for r in l2_rows)
                    # Group latest sweep within 15 seconds of latest venue timestamp
                    recent_l2 = [r for r in l2_rows if (max_l2_ts - r["_ts"]).total_seconds() <= 30.0]
                    obi5 = [float(r["obi_top5"]) for r in recent_l2 if r.get("obi_top5") is not None]
                    obi20 = [float(r["obi_top20"]) for r in recent_l2 if r.get("obi_top20") is not None]
                    sprs = [float(r["spread_bps"]) for r in recent_l2 if r.get("spread_bps") is not None]
                    l2_age = (cutoff_dt - max_l2_ts).total_seconds()
                    is_l2_stale = l2_age > self.l2_stale_seconds
                    out["l2_available"] = True
                    out["available"] = True
                    out["l2_obi_top5"] = round(float(np.mean(obi5)), 4) if obi5 else None
                    out["l2_obi_top20"] = round(float(np.mean(obi20)), 4) if obi20 else None
                    out["l2_spread_bps"] = round(float(np.mean(sprs)), 3) if sprs else None
                    out["l2_venue_disagreement"] = round(float(np.std(obi5)), 4) if len(obi5) >= 2 else 0.0
                    out["l2_age_seconds"] = round(max(0.0, l2_age), 1)
                    out["l2_is_stale"] = bool(is_l2_stale)
                    out["sources"].append(f"L2_SNAPSHOTS:{len(recent_l2)}venues")
                    if out["timestamp_utc"] is None or (latest_of_dt is not None and max_l2_ts > latest_of_dt):
                        out["timestamp_utc"] = max_l2_ts.isoformat()
                        out["age_seconds"] = round(max(0.0, l2_age), 1)
                        out["is_stale"] = bool(is_l2_stale and (not out["orderflow_available"] or out["is_stale"]))

                if fapi_rows:
                    f_latest = max(fapi_rows, key=lambda r: r["_ts"])
                    out["fapi_oi_change_1h_pct"] = _safe_float(f_latest.get("oi_change_1h_pct"), 0.0)
                    out["fapi_taker_buy_sell_ratio"] = _safe_float(f_latest.get("taker_buy_sell_ratio"), 1.0)
                    out["sources"].append("BINANCE_FAPI_DERIVATIVES")
            except Exception as exc:
                out["failure_reason"] = f"L2 snapshot read error: {type(exc).__name__}: {exc}"

        # Compute fresh directional score ONLY from non-stale components!
        dir_terms: list[float] = []
        if out["orderflow_available"] and not bool(out.get("is_stale", True)):
            dir_terms.append(0.55 * float(out["spot_taker_imbalance"]) + 0.45 * float(out["perp_taker_imbalance"]))
            if out["funding_extreme_flag"] and out["funding_rate"] is not None:
                # Crowded funding squeeze contrarian caution
                dir_terms.append(-0.20 * (1.0 if float(out["funding_rate"]) > 0 else -1.0))
        if out["l2_available"] and not bool(out.get("l2_is_stale", True)) and out["l2_obi_top5"] is not None:
            dir_terms.append(0.65 * float(out["l2_obi_top5"]))
            if out.get("fapi_taker_buy_sell_ratio") is not None:
                r = float(out["fapi_taker_buy_sell_ratio"])
                dir_terms.append(_clip((r - 1.0) * 1.5, -0.5, 0.5))
        if dir_terms:
            out["directional_score"] = round(_clip(float(np.mean(dir_terms)), -1.0, 1.0), 4)
        elif not out["available"] and out["failure_reason"] is None:
            out["failure_reason"] = f"No crypto orderflow/L2 data present for {sym_code}"
        elif out["available"] and out["failure_reason"] is None and out["is_stale"]:
            out["failure_reason"] = f"Crypto external feeds are STALE (age={out.get('age_seconds')}s)"
        return out

    def _read_causal_macro_events(
        self,
        *,
        cutoff_dt: datetime,
        mapping: QuotexExternalMappingDescriptor,
    ) -> dict[str, Any]:
        cal_path = self.intelligence_root / "events" / "economic_calendar_snapshot.json"
        # Deterministic NFP First-Friday & Turn-of-Month (reusing data_sources rule)
        day_of_week = cutoff_dt.weekday()
        is_nfp_friday = (day_of_week == 4 and cutoff_dt.day <= 7 and 12 <= cutoff_dt.hour <= 15)
        is_turn_of_month = (cutoff_dt.day >= 28 or cutoff_dt.day <= 2)

        out: dict[str, Any] = {
            "calendar_available": False,
            "is_stale": True,
            "calendar_updated_utc": None,
            "is_nfp_friday_window": bool(is_nfp_friday),
            "is_turn_of_month": bool(is_turn_of_month),
            "high_impact_event_near": bool(is_nfp_friday),
            "event_risk_score": 0.65 if is_nfp_friday else 0.0,
            "macro_event_state": "ACTIVE_EVENT_RISK" if is_nfp_friday else "CALM",
            "nearest_event_title": "US NFP Release Window (Deterministic UTC)" if is_nfp_friday else None,
            "nearest_event_currency": "USD" if is_nfp_friday else None,
            "nearest_event_minutes_delta": 0.0 if is_nfp_friday else None,
            "nearby_events_count": 0,
            "failure_reason": None,
        }

        if not cal_path.exists():
            out["failure_reason"] = "economic_calendar_snapshot.json unavailable; using deterministic calendar rules only"
            return out

        try:
            payload = json.loads(cal_path.read_text(encoding="utf-8"))
            upd_dt = _parse_utc(payload.get("updated_at_utc"))
            cal_age = abs((cutoff_dt - upd_dt).total_seconds()) if upd_dt else float("inf")
            is_stale = cal_age > self.calendar_stale_seconds
            events = payload.get("events") if isinstance(payload.get("events"), list) else []

            rel_ccys = set(c.upper() for c in mapping.calendar_currencies)
            best_score = 0.65 if is_nfp_friday else 0.0
            best_ev: dict[str, Any] | None = None
            best_delta_min: float | None = None
            nearby_cnt = 0

            for ev in events:
                if not isinstance(ev, dict):
                    continue
                ev_ccy = str(ev.get("country", "")).upper().strip()
                if rel_ccys and ev_ccy not in rel_ccys:
                    continue
                ev_dt = _parse_utc(ev.get("timestamp_utc"))
                if ev_dt is None:
                    continue
                # Scheduled calendar times are published in advance; evaluate proximity window [-120m, +360m]
                delta_min = (ev_dt - cutoff_dt).total_seconds() / 60.0
                if -120.0 <= delta_min <= 360.0:
                    imp = str(ev.get("impact", "Low")).strip().lower()
                    base_w = 0.90 if imp == "high" else (0.50 if imp == "medium" else 0.15)
                    # Tight proximity peak inside [-45m, +60m]
                    prox = math.exp(-abs(delta_min) / (75.0 if imp == "high" else 45.0))
                    score = _clip(base_w * prox, 0.0, 1.0)
                    if imp in ("high", "medium"):
                        nearby_cnt += 1
                    if score > best_score:
                        best_score = score
                        best_ev = ev
                        best_delta_min = delta_min

            state = "CALM"
            if is_stale and best_ev is None and not is_nfp_friday:
                state = "CALENDAR_STALE"
            elif best_score >= 0.60:
                state = "ACTIVE_EVENT_RISK" if (best_delta_min is None or abs(best_delta_min) <= 45.0) else "PRE_EVENT_CAUTION"
            elif best_score >= 0.30:
                state = "PRE_EVENT_CAUTION"

            out.update({
                "calendar_available": True,
                "is_stale": bool(is_stale),
                "calendar_updated_utc": upd_dt.isoformat() if upd_dt else None,
                "high_impact_event_near": bool(best_score >= 0.55 or is_nfp_friday),
                "event_risk_score": round(best_score, 4),
                "macro_event_state": state,
                "nearby_events_count": int(nearby_cnt),
                "nearest_event_title": str(best_ev.get("title")) if best_ev else out["nearest_event_title"],
                "nearest_event_currency": str(best_ev.get("country")) if best_ev else out["nearest_event_currency"],
                "nearest_event_minutes_delta": round(best_delta_min, 1) if best_delta_min is not None else out["nearest_event_minutes_delta"],
                "failure_reason": f"Calendar snapshot age {cal_age / 86400.0:.1f}d (> {self.calendar_stale_seconds / 86400.0:.0f}d)" if is_stale else None,
            })
        except Exception as exc:
            out["failure_reason"] = f"Economic calendar parse error: {type(exc).__name__}: {exc}"
        return out

    def _read_causal_news_context(
        self,
        *,
        cutoff_dt: datetime,
        mapping: QuotexExternalMappingDescriptor,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "available": False,
            "is_stale": True,
            "latest_published_utc": None,
            "age_seconds": None,
            "news_24h_count": 0,
            "news_24h_sentiment": 0.0,
            "news_7d_hawkishness": 0.0,
            "news_uncertainty_score": 0.0,
            "news_state": "NO_NEWS_IN_CAUSAL_WINDOW",
            "failure_reason": None,
        }
        df = self._load_news_df()
        if df is None or df.empty:
            out["failure_reason"] = "News sentiment parquet unavailable"
            return out

        scopes = set(mapping.news_scopes)
        # Strictly causal: published_at_utc <= cutoff_dt (ZERO future news allowed!)
        cutoff_ts = pd.Timestamp(cutoff_dt)
        sub = df[(df["published_at_utc"] <= cutoff_ts) & (df["market_scope"].isin(scopes))]
        if sub.empty:
            out["failure_reason"] = "No published news matching scopes at or before reference_cutoff_utc"
            return out

        latest_pub = _parse_utc(sub["published_at_utc"].iloc[-1])
        age_sec = (cutoff_dt - latest_pub).total_seconds() if latest_pub else float("inf")
        is_stale = age_sec > self.news_stale_seconds

        w24 = sub[sub["published_at_utc"] >= (cutoff_ts - pd.Timedelta(hours=24))]
        w7d = sub[sub["published_at_utc"] >= (cutoff_ts - pd.Timedelta(days=7))]
        cnt24 = int(len(w24))
        sent24 = float(pd.to_numeric(w24["sentiment"], errors="coerce").mean()) if cnt24 > 0 else 0.0
        sent_std24 = float(pd.to_numeric(w24["sentiment"], errors="coerce").std(ddof=0)) if cnt24 >= 2 else 0.0
        hawk7 = float(pd.to_numeric(w7d["hawkishness"], errors="coerce").mean()) if len(w7d) > 0 else 0.0
        urg24 = float(pd.to_numeric(w24["urgency"], errors="coerce").max()) if (cnt24 > 0 and "urgency" in w24.columns) else 0.0

        unc_score = _clip(
            (0.35 if urg24 >= 0.75 else 0.0)
            + 0.45 * min(1.0, sent_std24)
            + 0.20 * min(1.0, abs(hawk7) * 0.6),
            0.0,
            1.0,
        )
        state = "NEWS_STALE" if is_stale else (
            "ELEVATED_NEWS_UNCERTAINTY" if unc_score >= 0.55 else ("ACTIVE_NEWS_CONTEXT" if cnt24 > 0 else "QUIET_NEWS_WINDOW")
        )
        out.update({
            "available": True,
            "is_stale": bool(is_stale),
            "latest_published_utc": latest_pub.isoformat() if latest_pub else None,
            "age_seconds": round(max(0.0, age_sec), 1),
            "news_24h_count": cnt24,
            "news_24h_sentiment": round(_safe_float(sent24, 0.0), 4),
            "news_7d_hawkishness": round(_safe_float(hawk7, 0.0), 4),
            "news_uncertainty_score": round(unc_score, 4),
            "news_state": state,
            "failure_reason": f"Latest news stale by {age_sec / 86400.0:.1f}d" if is_stale else None,
        })
        return out

    # ------------------------------------------------------------------
    # Unified Point-in-Time Context Synthesis
    # ------------------------------------------------------------------

    def get_predictive_context(
        self,
        symbol: str,
        *,
        reference_cutoff_utc: datetime | str | None = None,
        candle_direction: int | None = None,
        candle_momentum: float | None = None,
        persist_snapshot: bool = False,
    ) -> dict[str, Any]:
        """Build causal, provenance-tagged external market context for any Quotex instrument."""
        profile = classify_quotex_instrument(symbol, allow_unregistered=True)
        mapping = resolve_quotex_external_mapping(profile, allow_unregistered=True)
        cutoff_dt = _parse_utc(reference_cutoff_utc) or datetime.now(UTC)

        macro_ctx = self._read_causal_macro_and_fx_strength(cutoff_dt=cutoff_dt, mapping=mapping)
        crypto_ctx = self._read_causal_crypto_context(cutoff_dt=cutoff_dt, mapping=mapping)
        event_ctx = self._read_causal_macro_events(cutoff_dt=cutoff_dt, mapping=mapping)
        news_ctx = self._read_causal_news_context(cutoff_dt=cutoff_dt, mapping=mapping)

        stale_sources: list[str] = []
        provider_failures: list[str] = []
        fresh_sources: list[str] = []

        if macro_ctx["available"]:
            if macro_ctx["is_stale"]:
                stale_sources.append("FRED_MACRO")
            else:
                fresh_sources.append("FRED_MACRO")
        else:
            provider_failures.append(macro_ctx.get("failure_reason") or "FRED_MACRO unavailable")

        if crypto_ctx["applicable"]:
            if crypto_ctx["available"]:
                if crypto_ctx["is_stale"]:
                    stale_sources.append("EXTERNAL_CRYPTO_FEED")
                else:
                    fresh_sources.append("EXTERNAL_CRYPTO_FEED")
            else:
                provider_failures.append(crypto_ctx.get("failure_reason") or "External crypto feed unavailable")

        if event_ctx["calendar_available"]:
            if event_ctx["is_stale"]:
                stale_sources.append("ECONOMIC_CALENDAR")
            else:
                fresh_sources.append("ECONOMIC_CALENDAR")
        else:
            provider_failures.append(event_ctx.get("failure_reason") or "Economic calendar unavailable")

        if news_ctx["available"]:
            if news_ctx["is_stale"]:
                stale_sources.append("NEWS_SENTIMENT")
            else:
                fresh_sources.append("NEWS_SENTIMENT")
        else:
            provider_failures.append(news_ctx.get("failure_reason") or "News ledger unavailable")

        if fresh_sources and not stale_sources:
            overall_freshness = "FRESH"
        elif fresh_sources:
            overall_freshness = "PARTIAL_STALE"
        elif stale_sources:
            overall_freshness = "STALE"
        else:
            overall_freshness = "OFFLINE_NO_DATA"

        # Aggregate directional bias ONLY for eligible QUOTEX_NON_OTC & non-stale external sources!
        dir_components: list[float] = []
        supporting_notes: list[str] = []
        caution_notes: list[str] = []

        if mapping.otc_isolated_context_only:
            dir_score = 0.0
            caution_notes.append(
                f"OTC strict isolation active ({profile.canonical_symbol}): underlying FX/Crypto proxy direction blocked."
            )
        else:
            if mapping.external_identity_class == "EXTERNAL_FOREX":
                if macro_ctx["available"] and not macro_ctx["is_stale"]:
                    ps = float(macro_ctx.get("pair_strength_spread", 0.0))
                    if abs(ps) >= 0.05:
                        dir_components.append(ps)
                        supporting_notes.append(
                            f"External FX currency-strength spread ({mapping.base_currency}/{mapping.quote_currency}): {ps:+.3f}."
                        )
                live_q = macro_ctx.get("live_fx_quote")
                if isinstance(live_q, dict) and live_q.get("is_stale"):
                    stale_sources.append(f"FX_QUOTE:{live_q.get('provider')}")
                    caution_notes.append(
                        f"Cached live FX quote from {live_q.get('provider')} is stale ({live_q.get('age_seconds')}s)."
                    )
            elif mapping.external_identity_class == "EXTERNAL_CRYPTO":
                if crypto_ctx["available"] and not crypto_ctx["is_stale"]:
                    c_dir = float(crypto_ctx.get("directional_score", 0.0))
                    dir_components.append(c_dir)
                    supporting_notes.append(
                        f"External Crypto orderflow/L2 score={c_dir:+.3f}, basis={crypto_ctx.get('spot_perp_basis_bps')} bps."
                    )
                if crypto_ctx.get("funding_extreme_flag"):
                    caution_notes.append(
                        f"Extreme crypto perp funding rate ({crypto_ctx.get('funding_rate')}): squeeze/reversal hazard."
                    )
                if crypto_ctx.get("spot_perp_divergence_flag"):
                    caution_notes.append(
                        f"Spot/Perp basis divergence ({crypto_ctx.get('spot_perp_basis_bps')} bps) active."
                    )

            if news_ctx["available"] and not news_ctx["is_stale"] and news_ctx["news_24h_count"] > 0:
                n_sent = float(news_ctx["news_24h_sentiment"])
                if mapping.external_identity_class == "EXTERNAL_CRYPTO":
                    dir_components.append(0.30 * n_sent)
                elif mapping.base_currency == "USD":
                    dir_components.append(-0.20 * float(news_ctx["news_7d_hawkishness"]))
                elif mapping.quote_currency == "USD":
                    dir_components.append(0.20 * float(news_ctx["news_7d_hawkishness"]))

            dir_score = round(_clip(float(np.mean(dir_components)), -1.0, 1.0), 4) if dir_components else 0.0

        # Volatility & macro-event hazards apply to BOTH Non-OTC & OTC as protective caution tags
        vol_reg = str(macro_ctx.get("volatility_regime", "UNKNOWN"))
        ev_risk = float(event_ctx.get("event_risk_score", 0.0))
        news_unc = float(news_ctx.get("news_uncertainty_score", 0.0)) if not news_ctx["is_stale"] else 0.0
        if vol_reg in ("ELEVATED_VOL", "CRISIS_VOL_SHOCK"):
            caution_notes.append(
                f"External macro volatility elevated ({vol_reg}, VIX={macro_ctx.get('vix_level')})."
            )
        if event_ctx.get("high_impact_event_near"):
            caution_notes.append(
                f"Macro event proximity ({event_ctx.get('macro_event_state')}): "
                f"{event_ctx.get('nearest_event_title')} ({event_ctx.get('nearest_event_currency')}, "
                f"delta={event_ctx.get('nearest_event_minutes_delta')}m)."
            )
        if news_unc >= 0.55:
            caution_notes.append(f"Elevated causal news uncertainty (score={news_unc:.2f}).")
        if stale_sources:
            caution_notes.append(f"Stale external feeds ignored for directional bias: {', '.join(stale_sources)}.")

        # Candle vs External agreement / dissent check
        c_dir = 0
        if candle_direction is not None and candle_direction != 0:
            c_dir = 1 if int(candle_direction) > 0 else -1
        elif candle_momentum is not None and abs(float(candle_momentum)) >= 0.15:
            c_dir = 1 if float(candle_momentum) > 0 else -1

        if mapping.otc_isolated_context_only:
            agreement = "ISOLATED_OTC_NO_PROXY_COMPARISON"
        elif overall_freshness in ("STALE", "OFFLINE_NO_DATA") or abs(dir_score) < 0.08 or c_dir == 0:
            agreement = "NEUTRAL_OR_INSUFFICIENT"
        elif (c_dir > 0 and dir_score > 0.08) or (c_dir < 0 and dir_score < -0.08):
            agreement = "ALIGNED"
            supporting_notes.append(f"External context confirms candle bias ({dir_score:+.3f}).")
        else:
            agreement = "CONFLICTING"
            caution_notes.append(
                f"Cross-market divergence: Quotex candle bias ({c_dir:+d}) opposes external context ({dir_score:+.3f})."
            )

        # Uncertainty & Context-Recommended Action (strictly advisory, can NO_TRADE / HOLD)
        staleness_pen = 0.25 if overall_freshness == "PARTIAL_STALE" else (0.45 if overall_freshness in ("STALE", "OFFLINE_NO_DATA") else 0.0)
        vol_pen = 0.25 if vol_reg == "CRISIS_VOL_SHOCK" else (0.10 if vol_reg == "ELEVATED_VOL" else 0.0)
        ctx_uncertainty = _clip(0.18 + staleness_pen + vol_pen + 0.30 * ev_risk + 0.18 * news_unc, 0.0, 1.0)
        ctx_confidence = round(_clip(abs(dir_score) * (1.0 - 0.55 * ctx_uncertainty), 0.0, 0.90), 4)

        if ev_risk >= 0.70 or vol_reg == "CRISIS_VOL_SHOCK":
            rec_action = "NO_TRADE"
        elif mapping.otc_isolated_context_only or overall_freshness in ("STALE", "OFFLINE_NO_DATA"):
            rec_action = "HOLD"
        elif dir_score >= 0.14 and ctx_confidence >= 0.08:
            rec_action = "BUY"
        elif dir_score <= -0.14 and ctx_confidence >= 0.08:
            rec_action = "SELL"
        else:
            rec_action = "HOLD"

        payload = {
            "schema_version": EXTERNAL_CONTEXT_SCHEMA_VERSION,
            "reference_cutoff_utc": cutoff_dt.isoformat(),
            "identity": mapping.to_dict(),
            "overall_freshness": overall_freshness,
            "fresh_sources": fresh_sources,
            "stale_sources": stale_sources,
            "provider_failures": provider_failures,
            "provider_failure_count": len(provider_failures),
            "directional_bias_score": dir_score,
            "recommended_context_signal": rec_action,
            "context_confidence": ctx_confidence,
            "context_uncertainty": round(ctx_uncertainty, 4),
            "volatility_context": vol_reg,
            "candle_vs_external_agreement": agreement,
            "macro_and_currency_strength": macro_ctx,
            "crypto_orderflow_and_l2": crypto_ctx,
            "economic_events": event_ctx,
            "news_sentiment": news_ctx,
            "supporting_context_notes": supporting_notes,
            "caution_context_notes": caution_notes,
            "execution_quarantined": True,
            "is_executable": False,
        }
        if persist_snapshot:
            self._persist_context_snapshot(payload)
        return payload

    def _persist_context_snapshot(self, payload: dict[str, Any]) -> None:
        try:
            snap_file = self.context_state_dir / "external_context_snapshots.jsonl"
            assert_isolated_storage_write(snap_file)
            snap_file.parent.mkdir(parents=True, exist_ok=True)
            compact = {
                "reference_cutoff_utc": payload.get("reference_cutoff_utc"),
                "quotex_symbol": (payload.get("identity") or {}).get("quotex_symbol"),
                "identity_class": (payload.get("identity") or {}).get("identity_class"),
                "overall_freshness": payload.get("overall_freshness"),
                "directional_bias_score": payload.get("directional_bias_score"),
                "recommended_context_signal": payload.get("recommended_context_signal"),
                "candle_vs_external_agreement": payload.get("candle_vs_external_agreement"),
                "provider_failure_count": payload.get("provider_failure_count"),
            }
            with open(snap_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(compact) + "\n")
        except Exception as exc:
            logger.warning("Context snapshot persist failed", error=str(exc))

    # ------------------------------------------------------------------
    # Vectorized Strictly-Causal Attachment for Historical Panels / Discovery
    # ------------------------------------------------------------------

    def attach_causal_context_to_panel(
        self,
        df: pd.DataFrame,
        profile: QuotexInstrumentProfile,
    ) -> pd.DataFrame:
        """Attach causal macro/currency-strength/crypto-orderflow/event/news columns to a Quotex panel.

        Guarantees zero future look-ahead: every joined external value must satisfy
        `available_at_utc <= candle_timestamp_utc`. OTC panels receive zero proxy direction.
        """
        if df is None or df.empty:
            return df
        out = df.copy()
        ts_col = "timestamp_utc" if "timestamp_utc" in out.columns else ("timestamp" if "timestamp" in out.columns else None)
        if ts_col is None:
            return out
        out["_bar_ts_utc"] = _as_utc_ns(out[ts_col])
        valid_mask = out["_bar_ts_utc"].notna()

        # Default neutral zero columns (fixed schema safety)
        out["ctx_vix_level"] = 0.0
        out["ctx_dxy_ret5"] = 0.0
        out["ctx_event_nfp_flag"] = 0.0
        out["ctx_pair_strength_spread"] = 0.0
        out["ctx_crypto_spot_perp_basis_bps"] = 0.0
        out["ctx_crypto_funding_rate"] = 0.0
        out["ctx_crypto_taker_imb"] = 0.0
        out["ctx_news_24h_sentiment"] = 0.0
        out["ctx_news_7d_hawkishness"] = 0.0

        mapping = resolve_quotex_external_mapping(profile, allow_unregistered=True)
        if not valid_mask.any():
            out.drop(columns=["_bar_ts_utc"], inplace=True)
            return out

        bars_sorted = out.loc[valid_mask, ["_bar_ts_utc"]].reset_index().sort_values("_bar_ts_utc")
        # Deterministic NFP First-Friday event caution flag
        bt = bars_sorted["_bar_ts_utc"]
        nfp_mask = ((bt.dt.weekday == 4) & (bt.dt.day <= 7) & (bt.dt.hour.between(12, 15))).astype(float)
        out.loc[bars_sorted["index"], "ctx_event_nfp_flag"] = nfp_mask.to_numpy()

        # Strictly backward-asof FRED macro & currency strength join (`available_at_utc <= _bar_ts_utc`)
        fred = self._load_fred_df()
        if fred is not None and not fred.empty:
            fred_sub = fred.sort_values("available_at_utc").copy()
            # Precompute log returns for FRED cross pairs causally inside fred_sub
            ccy_cols: dict[str, pd.Series] = {}
            if "macro_dxy_ret5" in fred_sub.columns:
                ccy_cols["USD"] = pd.to_numeric(fred_sub["macro_dxy_ret5"], errors="coerce").fillna(0.0)
            for col, (b_c, q_c, inv) in _FRED_PAIR_SERIES.items():
                if col in fred_sub.columns:
                    s = pd.to_numeric(fred_sub[col], errors="coerce")
                    r5 = np.log(s / s.shift(5)).fillna(0.0) * float(inv)
                    if not mapping.otc_isolated_context_only and mapping.external_identity_class == "EXTERNAL_FOREX":
                        if b_c == mapping.base_currency and q_c == mapping.quote_currency:
                            ccy_cols["DIRECT_PAIR"] = r5
            fred_sub["_pair_spread"] = (
                np.tanh(ccy_cols["DIRECT_PAIR"] * 80.0)
                if "DIRECT_PAIR" in ccy_cols
                else 0.0
            )
            fred_keep = ["available_at_utc", "val_VIXCLS", "macro_dxy_ret5", "_pair_spread"]
            for c_req in fred_keep:
                if c_req not in fred_sub.columns:
                    fred_sub[c_req] = 0.0
            merged_m = pd.merge_asof(
                bars_sorted[["index", "_bar_ts_utc"]],
                fred_sub[fred_keep],
                left_on="_bar_ts_utc",
                right_on="available_at_utc",
                direction="backward",
            )
            out.loc[merged_m["index"], "ctx_vix_level"] = pd.to_numeric(merged_m["val_VIXCLS"], errors="coerce").fillna(0.0).to_numpy()
            out.loc[merged_m["index"], "ctx_dxy_ret5"] = pd.to_numeric(merged_m["macro_dxy_ret5"], errors="coerce").fillna(0.0).to_numpy()
            if not mapping.otc_isolated_context_only:
                out.loc[merged_m["index"], "ctx_pair_strength_spread"] = pd.to_numeric(merged_m["_pair_spread"], errors="coerce").fillna(0.0).to_numpy()

        # Strictly backward-asof Crypto orderflow & funding (Non-OTC crypto only!)
        if (
            not mapping.otc_isolated_context_only
            and mapping.external_identity_class == "EXTERNAL_CRYPTO"
            and mapping.binance_spot_symbol
        ):
            of_p = next(
                (
                    p
                    for p in (
                        self.intelligence_root / "orderflow" / f"CRYPTO_{mapping.binance_spot_symbol}_15m_orderflow.parquet",
                        self.intelligence_root / "orderflow" / f"CRYPTO_{mapping.binance_spot_symbol}_1h_orderflow.parquet",
                    )
                    if p.exists()
                ),
                None,
            )
            if of_p is not None:
                try:
                    of_df = pd.read_parquet(of_p)
                    if "close_time_ms" in of_df.columns:
                        of_df = of_df.copy()
                        of_df["bar_close_utc"] = _as_utc_ns(of_df["close_time_ms"], unit="ms")
                    elif "timestamp" in of_df.columns:
                        of_df = of_df.copy()
                        of_df["bar_close_utc"] = _as_utc_ns(of_df["timestamp"])
                    else:
                        of_df = pd.DataFrame()
                    if not of_df.empty and "bar_close_utc" in of_df.columns:
                        of_df = of_df.dropna(subset=["bar_close_utc"]).sort_values("bar_close_utc")
                        c_px = pd.to_numeric(of_df.get("close"), errors="coerce")
                        p_px = pd.to_numeric(of_df.get("perp_close"), errors="coerce")
                        vol = pd.to_numeric(of_df.get("volume"), errors="coerce").replace(0.0, np.nan)
                        tbuy = pd.to_numeric(of_df.get("taker_buy_base"), errors="coerce").fillna(0.0)
                        of_df["_basis_bps"] = np.where((c_px > 0) & (p_px > 0), ((p_px - c_px) / c_px) * 10000.0, 0.0)
                        of_df["_taker_imb"] = np.clip(2.0 * (tbuy / vol).fillna(0.5) - 1.0, -1.0, 1.0)
                        of_df["_funding"] = pd.to_numeric(of_df.get("funding_rate"), errors="coerce").fillna(0.0)
                        merged_c = pd.merge_asof(
                            bars_sorted[["index", "_bar_ts_utc"]],
                            of_df[["bar_close_utc", "_basis_bps", "_taker_imb", "_funding"]],
                            left_on="_bar_ts_utc",
                            right_on="bar_close_utc",
                            direction="backward",
                            tolerance=pd.Timedelta(seconds=self.crypto_stale_seconds),
                        )
                        out.loc[merged_c["index"], "ctx_crypto_spot_perp_basis_bps"] = pd.to_numeric(merged_c["_basis_bps"], errors="coerce").fillna(0.0).to_numpy()
                        out.loc[merged_c["index"], "ctx_crypto_taker_imb"] = pd.to_numeric(merged_c["_taker_imb"], errors="coerce").fillna(0.0).to_numpy()
                        out.loc[merged_c["index"], "ctx_crypto_funding_rate"] = pd.to_numeric(merged_c["_funding"], errors="coerce").fillna(0.0).to_numpy()
                except Exception as exc:
                    logger.warning("Crypto orderflow panel attach failed", error=str(exc))

        # Causal RSS news prefix sums strictly <= _bar_ts_utc
        news_df = self._load_news_df()
        if news_df is not None and not news_df.empty:
            scopes = set(mapping.news_scopes)
            sub_n = news_df[news_df["market_scope"].isin(scopes)].sort_values("published_at_utc")
            if not sub_n.empty:
                pub_ns = pd.to_datetime(sub_n["published_at_utc"], utc=True).to_numpy(dtype="datetime64[ns]").astype(np.int64)
                sent_cs = np.insert(np.cumsum(pd.to_numeric(sub_n["sentiment"], errors="coerce").fillna(0.0).to_numpy(dtype=float)), 0, 0.0)
                hawk_cs = np.insert(np.cumsum(pd.to_numeric(sub_n["hawkishness"], errors="coerce").fillna(0.0).to_numpy(dtype=float)), 0, 0.0)
                bar_ns = pd.to_datetime(bars_sorted["_bar_ts_utc"], utc=True).to_numpy(dtype="datetime64[ns]").astype(np.int64)
                ns_24h = 24 * 3600 * 1_000_000_000
                ns_7d = 7 * ns_24h
                idx_hi = np.searchsorted(pub_ns, bar_ns, side="right")
                idx_24 = np.searchsorted(pub_ns, bar_ns - ns_24h, side="left")
                idx_7d = np.searchsorted(pub_ns, bar_ns - ns_7d, side="left")
                c24 = np.maximum(0, idx_hi - idx_24)
                c7d = np.maximum(0, idx_hi - idx_7d)
                s24 = sent_cs[idx_hi] - sent_cs[idx_24]
                h7d = hawk_cs[idx_hi] - hawk_cs[idx_7d]
                if not mapping.otc_isolated_context_only:
                    out.loc[bars_sorted["index"], "ctx_news_24h_sentiment"] = np.where(c24 > 0, s24 / np.maximum(1, c24), 0.0)
                out.loc[bars_sorted["index"], "ctx_news_7d_hawkishness"] = np.where(c7d > 0, h7d / np.maximum(1, c7d), 0.0)

        out.drop(columns=["_bar_ts_utc"], inplace=True)
        return out

    # ------------------------------------------------------------------
    # Empirical Predictive Value Measurement (No Blind Assumption!)
    # ------------------------------------------------------------------

    def evaluate_context_incremental_value(
        self,
        *,
        outcome_evaluator: Any = None,
    ) -> dict[str, Any]:
        """Measure empirically whether external context actually correlates with resolved Quotex accuracy."""
        outcomes: list[dict[str, Any]] = []
        if outcome_evaluator is not None and hasattr(outcome_evaluator, "load_outcomes"):
            outcomes = [
                r for r in outcome_evaluator.load_outcomes(limit=5000)
                if bool(r.get("is_genuine_market_data", False)) and bool(r.get("is_directional", False))
            ]

        n_gen = len(outcomes)
        if n_gen < 20:
            return {
                "schema_version": EXTERNAL_CONTEXT_SCHEMA_VERSION,
                "status": "INSUFFICIENT_GENUINE_OUTCOMES",
                "genuine_directional_outcomes": n_gen,
                "minimum_required": 20,
                "external_context_useful": None,
                "honest_note": (
                    f"Only {n_gen} resolved genuine Quotex directional outcome(s) recorded (< 20 required). "
                    "External context cannot yet be proven to add statistically reliable OOS lift; keeping bounded advisory influence."
                ),
            }

        aligned_hits, aligned_n = 0, 0
        conflicted_hits, conflicted_n = 0, 0
        for row in outcomes:
            ag = str(row.get("candle_vs_external_agreement") or row.get("external_context_agreement") or "")
            if not ag:
                continue
            corr = bool(row.get("correct") is True)
            if ag == "ALIGNED":
                aligned_n += 1
                aligned_hits += int(corr)
            elif ag == "CONFLICTING":
                conflicted_n += 1
                conflicted_hits += int(corr)

        aligned_acc = round((aligned_hits / aligned_n) * 100.0, 2) if aligned_n > 0 else None
        conflicted_acc = round((conflicted_hits / conflicted_n) * 100.0, 2) if conflicted_n > 0 else None
        useful = bool(
            aligned_n >= 10
            and conflicted_n >= 5
            and aligned_acc is not None
            and conflicted_acc is not None
            and (aligned_acc - conflicted_acc) >= 3.0
        )
        return {
            "schema_version": EXTERNAL_CONTEXT_SCHEMA_VERSION,
            "status": "EVALUATED",
            "genuine_directional_outcomes": n_gen,
            "context_aligned_n": aligned_n,
            "context_aligned_accuracy_pct": aligned_acc,
            "context_conflicting_n": conflicted_n,
            "context_conflicting_accuracy_pct": conflicted_acc,
            "external_context_useful": useful,
        }
