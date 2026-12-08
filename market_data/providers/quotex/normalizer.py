"""Quotex Canonical Data Normalizer and Quality Validator.

Adheres to Directive Section 6:
- Normalizes provider timestamps to UTC.
- Enforces strict OHLC relationships.
- Detects out-of-order, duplicate, or missing interval candles.
- Rejects negative/zero prices and future timestamps beyond tolerance.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from core.events import Candle, DataSourceState
from core.instrument import AssetClass
from core.logging import get_logger
from data.canonical_market_data import CanonicalCandle, DataQualityFlag, MarketSessionPhase
from market_data.providers.quotex.exceptions import QuotexInvalidResponseError
from market_data.providers.quotex.models import QuotexCandle, QuotexDataStatus

logger = get_logger(__name__)


class QuotexNormalizer:
    """Institutional normalization and quality validation engine for Quotex data."""

    MAX_FUTURE_TOLERANCE_SECONDS = 60.0
    VALID_TIMEFRAMES: frozenset[str] = frozenset({"1m", "5m", "15m", "1h", "4h", "1d"})

    @classmethod
    def parse_timestamp_to_utc(cls, raw_ts: Any) -> tuple[datetime, str]:
        """Convert ISO string, UNIX epoch timestamp, or datetime into UTC datetime.
        
        Returns:
            (utc_datetime, raw_string_representation)
        """
        raw_str = str(raw_ts)
        if isinstance(raw_ts, datetime):
            if raw_ts.tzinfo is None:
                # Assume UTC if naive, but log warning
                dt = raw_ts.replace(tzinfo=UTC)
            else:
                dt = raw_ts.astimezone(UTC)
            return dt, raw_str

        if isinstance(raw_ts, (int, float)):
            # Epoch timestamp in seconds or milliseconds
            ts_val = float(raw_ts)
            if not math.isfinite(ts_val):
                raise ValueError(f"Non-finite timestamp value: {raw_ts}")
            if ts_val > 1e11:  # Milliseconds
                ts_val /= 1000.0
            return datetime.fromtimestamp(ts_val, tz=UTC), raw_str

        if isinstance(raw_ts, str):
            clean_str = raw_ts.strip()
            if not clean_str:
                raise ValueError("Empty timestamp string")
            # Try ISO format
            try:
                # Handle 'Z' suffix
                iso_str = f"{clean_str[:-1]}+00:00" if clean_str.endswith(("Z", "z")) else clean_str
                dt = datetime.fromisoformat(iso_str)
                if dt.tzinfo is None:
                    logger.debug("Quotex import timestamp lacked explicit timezone; assuming UTC", raw_ts=raw_str)
                    dt = dt.replace(tzinfo=UTC)
                else:
                    dt = dt.astimezone(UTC)
                return dt, raw_str
            except ValueError:
                pass

            # Try common datetime formats (without silent acceptance of trailing invalid timezone garbage)
            for fmt in (
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M:%S%z",
                "%Y-%m-%d %H:%M",
                "%Y/%m/%d %H:%M:%S",
                "%d-%m-%Y %H:%M:%S",
            ):
                try:
                    dt = datetime.strptime(clean_str, fmt)
                    if dt.tzinfo is None:
                        logger.debug("Quotex import timestamp lacked explicit timezone; assuming UTC", raw_ts=raw_str)
                        dt = dt.replace(tzinfo=UTC)
                    else:
                        dt = dt.astimezone(UTC)
                    return dt, raw_str
                except ValueError:
                    continue

        raise ValueError(f"Unparseable or invalid timezone timestamp format: {raw_ts}")

    @classmethod
    def validate_and_create_candle(
        cls,
        symbol: str,
        timeframe: str,
        raw_ts: Any,
        open_val: float,
        high_val: float,
        low_val: float,
        close_val: float,
        volume: float = 0.0,
        payout: float | None = None,
        data_status: QuotexDataStatus = QuotexDataStatus.CACHED,
        provenance_id: str = "quotex_import",
    ) -> QuotexCandle:
        """Validate all parameters and instantiate a QuotexCandle.
        
        Raises:
            QuotexInvalidResponseError or ValueError if validation fails.
        """
        tf_clean = str(timeframe or "").strip().lower()
        if tf_clean not in cls.VALID_TIMEFRAMES:
            raise QuotexInvalidResponseError(
                f"Unsupported timeframe '{timeframe}'. Allowed: {sorted(cls.VALID_TIMEFRAMES)}."
            )

        # Parse timestamp
        dt_utc, raw_ts_str = cls.parse_timestamp_to_utc(raw_ts)

        # Check future timestamp
        now_utc = datetime.now(UTC)
        if dt_utc > now_utc + timedelta(seconds=cls.MAX_FUTURE_TOLERANCE_SECONDS):
            raise QuotexInvalidResponseError(
                f"Candle timestamp {dt_utc.isoformat()} is in the future beyond {cls.MAX_FUTURE_TOLERANCE_SECONDS}s tolerance."
            )

        # Check numeric validity
        for name, val in [("open", open_val), ("high", high_val), ("low", low_val), ("close", close_val)]:
            if math.isnan(val) or math.isinf(val):
                raise QuotexInvalidResponseError(f"Candle price {name} is NaN or Inf.")
            if val <= 0.0:
                raise QuotexInvalidResponseError(f"Candle price {name} must be strictly positive: {val}.")

        if math.isnan(volume) or math.isinf(volume) or volume < 0.0:
            raise QuotexInvalidResponseError(f"Volume must be a finite non-negative number: {volume}.")

        # Check OHLC invariants
        if low_val > high_val:
            raise QuotexInvalidResponseError(f"Low ({low_val}) exceeds High ({high_val}).")
        if not (low_val <= open_val <= high_val):
            raise QuotexInvalidResponseError(f"Open ({open_val}) outside [Low: {low_val}, High: {high_val}].")
        if not (low_val <= close_val <= high_val):
            raise QuotexInvalidResponseError(f"Close ({close_val}) outside [Low: {low_val}, High: {high_val}].")

        return QuotexCandle(
            symbol=symbol,
            timeframe=timeframe,
            timestamp_utc=dt_utc,
            open=round(float(open_val), 6),
            high=round(float(high_val), 6),
            low=round(float(low_val), 6),
            close=round(float(close_val), 6),
            volume=round(float(volume), 2),
            payout=payout,
            data_status=data_status,
            source_provider="quotex_import",
            provenance_id=provenance_id,
            source_timestamp_raw=raw_ts_str,
        )

    @classmethod
    def validate_series_sequence(
        cls,
        candles: list[QuotexCandle],
        expected_interval_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Audit a candle series for sequence anomalies: out-of-order, duplicates, and gaps.
        
        Returns:
            Dictionary with audit metrics and lists of anomaly indices.
        """
        duplicates: list[tuple[int, str]] = []
        out_of_order: list[tuple[int, str, str]] = []
        gaps: list[tuple[int, str, str, float]] = []

        seen_timestamps: set[datetime] = set()
        prev_candle: QuotexCandle | None = None

        for idx, c in enumerate(candles):
            ts = c.timestamp_utc

            # Check duplicate
            if ts in seen_timestamps:
                duplicates.append((idx, ts.isoformat()))
            seen_timestamps.add(ts)

            # Check ordering
            if prev_candle is not None:
                if ts < prev_candle.timestamp_utc:
                    out_of_order.append((idx, prev_candle.timestamp_utc.isoformat(), ts.isoformat()))
                elif expected_interval_seconds is not None:
                    delta = (ts - prev_candle.timestamp_utc).total_seconds()
                    if delta > expected_interval_seconds * 1.5:
                        gaps.append((idx, prev_candle.timestamp_utc.isoformat(), ts.isoformat(), delta))

            prev_candle = c

        return {
            "total_candles": len(candles),
            "is_monotonic": len(out_of_order) == 0,
            "has_duplicates": len(duplicates) > 0,
            "duplicate_count": len(duplicates),
            "duplicates": duplicates,
            "out_of_order_count": len(out_of_order),
            "out_of_order": out_of_order,
            "gap_count": len(gaps),
            "gaps": gaps,
        }

    @classmethod
    def to_canonical_candle(cls, candle: QuotexCandle) -> CanonicalCandle:
        """Convert a QuotexCandle into a CanonicalCandle."""
        quality = (
            DataQualityFlag.CACHED
            if candle.data_status == QuotexDataStatus.CACHED
            else (
                DataQualityFlag.PRISTINE
                if candle.data_status == QuotexDataStatus.LIVE
                else DataQualityFlag.SUSPECT
            )
        )
        return CanonicalCandle(
            canonical_symbol=candle.symbol,
            symbol=candle.symbol.split(":")[-1],
            exchange="QUOTEX",
            asset_class=AssetClass.EQUITY if "_OTC" in candle.symbol and not any(fx in candle.symbol for fx in ("EUR", "USD", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD")) else AssetClass.BINARY_OPTION,
            timestamp_utc=candle.timestamp_utc,
            timeframe=candle.timeframe,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            volume=candle.volume,
            source_provider=candle.source_provider,
            session_phase=MarketSessionPhase.REGULAR,
            quality_flag=quality,
        )

    @classmethod
    def to_core_candle(cls, candle: QuotexCandle) -> Candle:
        """Convert a QuotexCandle into a core events.Candle with truthful non-live provenance."""
        src_prov = (candle.source_provider or "quotex_import").strip()
        prov_id = (getattr(candle, "provenance_id", "") or "").lower()
        is_import_source = (
            "import" in src_prov.lower()
            or "import" in prov_id
            or candle.data_status == QuotexDataStatus.CACHED
        )
        if is_import_source:
            mapped_state = DataSourceState.CACHED
        elif candle.data_status == QuotexDataStatus.DELAYED:
            mapped_state = DataSourceState.DELAYED
        elif candle.data_status == QuotexDataStatus.STALE:
            mapped_state = DataSourceState.STALE
        elif candle.data_status in (QuotexDataStatus.UNAVAILABLE, QuotexDataStatus.CLOSED):
            mapped_state = DataSourceState.UNAVAILABLE
        elif candle.data_status == QuotexDataStatus.INVALID:
            mapped_state = DataSourceState.INVALID
        else:
            # Quotex has no live verified platform API; never emit LIVE_VERIFIED.
            mapped_state = DataSourceState.CACHED

        return Candle(
            symbol=candle.symbol,
            timeframe=candle.timeframe,
            timestamp=candle.timestamp_utc,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            volume=candle.volume,
            is_closed=True,
            source_provider=src_prov,
            source_interval=candle.timeframe,
            retrieved_at=candle.retrieval_timestamp_utc,
            source_state=mapped_state,
        )
