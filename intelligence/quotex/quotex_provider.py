"""Quotex Unified Intelligence Data Provider & Causal Multi-Timeframe Adapter.

Guarantees:
1. Official documented Quotex live API check fails closed (`UNAVAILABLE`) with zero
   scraping, cookie theft, or reverse engineering.
2. Reads genuine CSV/JSON imported candles from the configured QuotexDataImporter.
3. Constructs higher timeframes (`5m`, `15m`, `30m`, `1h`) STRICTLY from completely closed
   lower-timeframe imported candles of the SAME Quotex instrument (never substituting
   external FX or Crypto prices and never using partial/future bars).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from market_data.providers.quotex.importer import QuotexDataImporter, _TIMEFRAME_SECONDS
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus
from market_data.providers.quotex.provider import QuotexMarketDataProvider
from intelligence.quotex.quotex_data_validator import (
    QuotexDataQualityReport,
    classify_series_provenance,
    validate_quotex_candles,
)
from intelligence.quotex.quotex_importer import QuotexImportEnvelope, import_quotex_dataset
from intelligence.quotex.quotex_instruments import QuotexInstrumentProfile, classify_quotex_instrument

QUOTEX_ANALYSIS_TIMEFRAMES: tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h")


class QuotexIntelligenceProvider:
    """Authoritative Quotex data access layer for market analysis, prediction & evolution."""

    def __init__(self, importer: QuotexDataImporter | None = None) -> None:
        if importer is not None:
            self.importer = importer
        else:
            self.importer = QuotexMarketDataProvider.get_instance().importer

    @classmethod
    def for_runtime(cls) -> QuotexIntelligenceProvider:
        """Return provider bound to the active runtime QuotexMarketDataProvider store."""
        return cls(importer=QuotexMarketDataProvider.get_instance().importer)

    @classmethod
    def for_isolated_dir(cls, storage_dir: Path | str) -> QuotexIntelligenceProvider:
        """Return provider isolated strictly to a dedicated research or test directory."""
        return cls(importer=QuotexDataImporter(storage_dir=storage_dir))

    @staticmethod
    def get_official_connectivity_status() -> dict[str, Any]:
        """Truthful status of official documented Quotex live-data connectivity."""
        base = QuotexMarketDataProvider.get_instance().get_authorized_live_mode_status()
        return {
            **base,
            "source_class": "QUOTEX_OFFICIAL",
            "freshness_state": "UNAVAILABLE",
            "supported_authorized_modes": ["USER_IMPORTED_CSV", "USER_IMPORTED_JSON"],
            "unauthorized_methods_blocked": [
                "reverse_engineered_websocket",
                "browser_automation",
                "cookie_extraction",
                "captcha_bypass",
                "unofficial_scraping",
                "external_fx_proxy_substitution",
            ],
        }

    def import_file(
        self,
        file_path: Path | str,
        symbol: str | None = None,
        timeframe: str | None = None,
        skip_invalid_rows: bool = True,
        attest_genuine_export: bool = False,
        source_timezone: str | None = None,
        source_evidence: str | None = None,
    ) -> QuotexImportEnvelope:
        return import_quotex_dataset(
            importer=self.importer,
            symbol=symbol,
            timeframe=timeframe,
            file_path=file_path,
            skip_invalid_rows=skip_invalid_rows,
            attest_genuine_export=attest_genuine_export,
            source_timezone=source_timezone,
            source_evidence=source_evidence,
        )

    def import_content(
        self,
        content: str,
        fmt: str,
        symbol: str,
        timeframe: str = "5m",
        filename: str = "<memory>",
        skip_invalid_rows: bool = True,
    ) -> QuotexImportEnvelope:
        return import_quotex_dataset(
            importer=self.importer,
            symbol=symbol,
            timeframe=timeframe,
            content=content,
            fmt=fmt,
            filename=filename,
            skip_invalid_rows=skip_invalid_rows,
        )

    @staticmethod
    def _candles_to_df(candles: list[QuotexCandle]) -> pd.DataFrame:
        if not candles:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "source_provider", "provenance_id"])
        rows = [
            {
                "timestamp": c.timestamp_utc,
                "open": float(c.open),
                "high": float(c.high),
                "low": float(c.low),
                "close": float(c.close),
                "volume": float(c.volume),
                "source_provider": c.source_provider,
                "provenance_id": c.provenance_id,
            }
            for c in candles
        ]
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        return df.sort_values("timestamp").drop_duplicates("timestamp", keep="last").reset_index(drop=True)

    @staticmethod
    def _causal_resample_candles(
        base_candles: list[QuotexCandle],
        base_tf: str,
        target_tf: str,
    ) -> list[QuotexCandle]:
        """Resample strictly lower-timeframe Quotex candles into fully CLOSED higher-timeframe bars."""
        base_sec = _TIMEFRAME_SECONDS.get(base_tf)
        tgt_sec = _TIMEFRAME_SECONDS.get(target_tf)
        if base_sec is None or tgt_sec is None or tgt_sec <= base_sec or (tgt_sec % base_sec) != 0:
            return []
        if not base_candles:
            return []

        df = QuotexIntelligenceProvider._candles_to_df(base_candles)
        if df.empty:
            return []
        expected_ratio = tgt_sec // base_sec
        max_base_close = df["timestamp"].max() + pd.Timedelta(seconds=base_sec)

        rule_map = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h", "1d": "1D"}
        rule = rule_map.get(target_tf)
        if not rule:
            return []

        idx_df = df.set_index("timestamp")
        agg = idx_df.resample(rule, label="left", closed="left").agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
        })
        counts = idx_df["close"].resample(rule, label="left", closed="left").count()
        agg["bar_count"] = counts
        agg = agg.dropna(subset=["open", "high", "low", "close"]).reset_index()

        # Critical anti-leakage guard: only keep bars whose closing timestamp is <= max_base_close
        # AND contain at least max(1, int(0.8 * expected_ratio)) constituent bars so tiny tail stubs aren't emitted as complete!
        min_req = max(1, int(0.8 * expected_ratio)) if expected_ratio > 1 else 1
        out: list[QuotexCandle] = []
        canon_sym = base_candles[0].symbol
        for _, r in agg.iterrows():
            ts_open = pd.to_datetime(r["timestamp"], utc=True).to_pydatetime()
            ts_close = ts_open + pd.Timedelta(seconds=tgt_sec)
            if ts_close > max_base_close or int(r["bar_count"]) < min_req:
                continue
            out.append(
                QuotexCandle(
                    symbol=canon_sym,
                    timeframe=target_tf,
                    timestamp_utc=ts_open,
                    open=round(float(r["open"]), 6),
                    high=round(float(r["high"]), 6),
                    low=round(float(r["low"]), 6),
                    close=round(float(r["close"]), 6),
                    volume=round(float(r["volume"]), 2),
                    payout=None,
                    data_status=QuotexDataStatus.CACHED,
                    source_provider="quotex_import_resampled",
                    provenance_id=f"resampled_from_{base_tf}",
                    source_timestamp_raw=ts_open.isoformat(),
                )
            )
        return out

    def get_candles_and_df(
        self,
        symbol: str,
        timeframe: str = "5m",
        *,
        limit: int | None = None,
        allow_causal_resample: bool = True,
        min_required_bars: int = 30,
        stale_after_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Fetch genuine Quotex candles + DataFrame + QualityReport + Provenance for one timeframe."""
        profile: QuotexInstrumentProfile = classify_quotex_instrument(symbol, allow_unregistered=False)
        tf_clean = str(timeframe or "5m").strip().lower()
        candles = self.importer.get_candles(profile.canonical_symbol, timeframe=tf_clean, limit=limit)
        derived_from: str | None = None
        source_candles = candles

        if not candles and allow_causal_resample:
            tgt_sec = _TIMEFRAME_SECONDS.get(tf_clean, 300)
            # Search strictly smaller imported timeframes in descending resolution order (nearest smaller first)
            candidates = sorted(
                [(sec, tf) for tf, sec in _TIMEFRAME_SECONDS.items() if sec < tgt_sec and (tgt_sec % sec) == 0],
                reverse=True,
            )
            for _sec, base_tf in candidates:
                base_bars = self.importer.get_candles(profile.canonical_symbol, timeframe=base_tf)
                if base_bars:
                    resampled = self._causal_resample_candles(base_bars, base_tf=base_tf, target_tf=tf_clean)
                    if resampled:
                        candles = resampled[-limit:] if (limit and limit > 0) else resampled
                        derived_from = base_tf
                        source_candles = base_bars
                        break

        hist = self.importer.get_import_history(symbol=profile.canonical_symbol, limit=250)
        p_info = classify_series_provenance(
            source_candles,
            canonical_symbol=profile.canonical_symbol,
            import_history=hist,
        )

        q_report: QuotexDataQualityReport = validate_quotex_candles(
            candles,
            canonical_symbol=profile.canonical_symbol,
            timeframe=tf_clean,
            source_class="USER_IMPORTED",
            freshness_state="HISTORICAL" if candles else "UNAVAILABLE",
            min_required_bars=min_required_bars,
            stale_after_seconds=stale_after_seconds,
            provenance_info=p_info,
            storage_dir=self.importer.storage_dir,
        )
        df = self._candles_to_df(candles)
        return {
            "profile": profile,
            "timeframe": tf_clean,
            "candles": candles,
            "df": df,
            "quality_report": q_report,
            "derived_from_timeframe": derived_from,
            "source_class": "USER_IMPORTED",
            "freshness_state": q_report.freshness_state,
            "provenance_tier": q_report.provenance_tier,
            "authenticity_tier": q_report.authenticity_tier,
            "is_genuine_market_data": q_report.is_genuine_market_data,
            "is_independently_verified": q_report.is_independently_verified,
            "is_user_attested": q_report.is_user_attested,
            "provenance_detail": q_report.provenance_detail,
            "is_live_verified": False,
        }

    def get_multi_timeframe_frames(
        self,
        symbol: str,
        timeframes: tuple[str, ...] = QUOTEX_ANALYSIS_TIMEFRAMES,
        *,
        min_required_bars: int = 30,
    ) -> dict[str, dict[str, Any]]:
        """Collect all genuinely available or causally resampled Quotex timeframes for symbol."""
        out: dict[str, dict[str, Any]] = {}
        for tf in timeframes:
            bundle = self.get_candles_and_df(
                symbol,
                timeframe=tf,
                allow_causal_resample=True,
                min_required_bars=min_required_bars,
            )
            out[tf] = bundle
        return out
