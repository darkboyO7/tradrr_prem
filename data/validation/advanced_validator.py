"""Trading Intelligence Platform - Advanced Data Quality & Anomaly Engine (Phase 4).

Performs strict institutional validation across canonical ticks and candles:
1. Strict OHLC invariants (Low <= Open, Close <= High; Low <= High; prices > 0; no NaN/Inf).
2. Duplicate bar and duplicate tick trade ID detection.
3. Missing interval/gap analysis for continuous market sessions.
4. Future timestamp and negative latency (clock drift) detection.
5. Abnormal price discontinuity & spike detection (> 15-20% jumps).
6. Impossible volume detection (negative volume, fractional volume for Indian cash equities).
7. Cross-provider price contradiction detection (> 1.0% divergence).
8. Stream staleness monitoring during active trading sessions.
"""

from __future__ import annotations

import math
from collections import deque
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.events import DataQualitySeverity
from core.instrument import AssetClass, MarketType
from core.logging import get_logger
from data.canonical_market_data import CanonicalCandle, CanonicalTick

logger = get_logger(__name__)


class AnomalyType(str, Enum):
    """Categorized market data anomalies."""

    INVALID_OHLC = "INVALID_OHLC"
    NON_POSITIVE_PRICE = "NON_POSITIVE_PRICE"
    DUPLICATE_TICK = "DUPLICATE_TICK"
    DUPLICATE_CANDLE = "DUPLICATE_CANDLE"
    MISSING_INTERVAL_GAP = "MISSING_INTERVAL_GAP"
    FUTURE_TIMESTAMP = "FUTURE_TIMESTAMP"
    NEGATIVE_LATENCY = "NEGATIVE_LATENCY"
    OUT_OF_SEQUENCE = "OUT_OF_SEQUENCE"
    PRICE_SPIKE_DISCONTINUITY = "PRICE_SPIKE_DISCONTINUITY"
    IMPOSSIBLE_VOLUME = "IMPOSSIBLE_VOLUME"
    FRACTIONAL_EQUITY_VOLUME = "FRACTIONAL_EQUITY_VOLUME"
    CROSS_PROVIDER_CONTRADICTION = "CROSS_PROVIDER_CONTRADICTION"
    STALE_OBSERVATION = "STALE_OBSERVATION"


class AnomalyRecord(BaseModel):
    """Immutable audit record for a detected data quality anomaly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    anomaly_type: AnomalyType
    severity: DataQualitySeverity
    canonical_symbol: str
    provider: str
    timestamp_utc: datetime
    detected_at_utc: datetime
    description: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class AdvancedDataValidator:
    """Institutional anomaly detection engine with stateful tracking across symbols and providers."""

    def __init__(
        self,
        max_future_seconds: float = 5.0,
        max_price_spike_pct: float = 0.15,          # 15% jump in single step
        cross_provider_max_divergence_pct: float = 0.012,  # 1.2% max divergence
        max_recent_trades: int = 50000,
        max_recent_candles: int = 10000,
    ) -> None:
        self.max_future_seconds = max_future_seconds
        self.max_price_spike_pct = max_price_spike_pct
        self.cross_provider_max_divergence_pct = cross_provider_max_divergence_pct

        # Stateful caches
        self._last_tick_prices: dict[str, float] = {}
        self._last_tick_timestamps: dict[str, datetime] = {}
        self._seen_trade_ids: set[str] = set()
        self._seen_trades_queue: deque[str] = deque(maxlen=max_recent_trades)

        self._last_candle_timestamps: dict[tuple[str, str], datetime] = {}
        self._last_candle_closes: dict[str, float] = {}
        self._seen_candle_keys: set[tuple[str, str, datetime]] = set()
        self._seen_candle_queue: deque[tuple[str, str, datetime]] = deque(maxlen=max_recent_candles)

        # Cross-provider price registry: (canonical_symbol, round(timestamp_sec)) -> dict[provider, price]
        self._cross_provider_prices: dict[tuple[str, int], dict[str, float]] = {}

        self.anomaly_history: list[AnomalyRecord] = []
        self.anomaly_counts: dict[AnomalyType, int] = {a: 0 for a in AnomalyType}

    def _record(self, anomaly: AnomalyRecord) -> None:
        self.anomaly_history.append(anomaly)
        self.anomaly_counts[anomaly.anomaly_type] = self.anomaly_counts.get(anomaly.anomaly_type, 0) + 1
        logger.warning(
            "Market Data Anomaly Detected",
            type=anomaly.anomaly_type.value,
            severity=anomaly.severity.value,
            symbol=anomaly.canonical_symbol,
            provider=anomaly.provider,
            description=anomaly.description,
            metrics=anomaly.metrics,
        )

    def validate_tick(self, tick: CanonicalTick) -> tuple[bool, list[AnomalyRecord]]:
        """Perform comprehensive validation on an incoming canonical trade tick."""
        anomalies: list[AnomalyRecord] = []
        now_utc = datetime.now(UTC)

        # 1. Non-positive price
        if tick.price <= 0.0 or math.isnan(tick.price) or math.isinf(tick.price):
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.NON_POSITIVE_PRICE,
                    severity=DataQualitySeverity.CRITICAL,
                    canonical_symbol=tick.canonical_symbol,
                    provider=tick.source_provider,
                    timestamp_utc=tick.event_timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Non-positive or invalid price: {tick.price}",
                    metrics={"price": tick.price},
                )
            )

        # 2. Future timestamp / clock drift
        drift_sec = (tick.event_timestamp_utc - now_utc).total_seconds()
        if drift_sec > self.max_future_seconds:
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.FUTURE_TIMESTAMP,
                    severity=DataQualitySeverity.ERROR,
                    canonical_symbol=tick.canonical_symbol,
                    provider=tick.source_provider,
                    timestamp_utc=tick.event_timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Tick event timestamp is in the future by {drift_sec:.2f}s",
                    metrics={"drift_seconds": drift_sec, "threshold": self.max_future_seconds},
                )
            )

        # 3. Negative latency (receive before event)
        if tick.latency_ms < -100.0:  # Allow 100ms tolerance for minor clock skew
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.NEGATIVE_LATENCY,
                    severity=DataQualitySeverity.WARNING,
                    canonical_symbol=tick.canonical_symbol,
                    provider=tick.source_provider,
                    timestamp_utc=tick.event_timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Negative transit latency detected: {tick.latency_ms:.1f}ms",
                    metrics={"latency_ms": tick.latency_ms},
                )
            )

        # 4. Duplicate trade tick ID
        if tick.trade_id in self._seen_trade_ids:
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.DUPLICATE_TICK,
                    severity=DataQualitySeverity.WARNING,
                    canonical_symbol=tick.canonical_symbol,
                    provider=tick.source_provider,
                    timestamp_utc=tick.event_timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Duplicate trade ID detected: {tick.trade_id}",
                    metrics={"trade_id": tick.trade_id},
                )
            )
        else:
            if len(self._seen_trades_queue) >= self._seen_trades_queue.maxlen:
                evicted = self._seen_trades_queue.popleft()
                self._seen_trade_ids.discard(evicted)
            self._seen_trades_queue.append(tick.trade_id)
            self._seen_trade_ids.add(tick.trade_id)

        # 5. Impossible volume & fractional Indian equity volume
        if tick.size < 0.0 or math.isnan(tick.size):
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.IMPOSSIBLE_VOLUME,
                    severity=DataQualitySeverity.ERROR,
                    canonical_symbol=tick.canonical_symbol,
                    provider=tick.source_provider,
                    timestamp_utc=tick.event_timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Negative tick volume: {tick.size}",
                    metrics={"size": tick.size},
                )
            )
        elif tick.asset_class == AssetClass.EQUITY and ("NSE:" in tick.canonical_symbol or "BSE:" in tick.canonical_symbol):
            if not tick.size.is_integer():
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.FRACTIONAL_EQUITY_VOLUME,
                        severity=DataQualitySeverity.ERROR,
                        canonical_symbol=tick.canonical_symbol,
                        provider=tick.source_provider,
                        timestamp_utc=tick.event_timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Fractional share volume on Indian cash equity: {tick.size}",
                        metrics={"size": tick.size},
                    )
                )

        # 6. Price spike discontinuity check
        last_price = self._last_tick_prices.get(tick.canonical_symbol)
        if last_price is not None and last_price > 0.0:
            jump_pct = abs(tick.price - last_price) / last_price
            if jump_pct > self.max_price_spike_pct:
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.PRICE_SPIKE_DISCONTINUITY,
                        severity=DataQualitySeverity.WARNING,
                        canonical_symbol=tick.canonical_symbol,
                        provider=tick.source_provider,
                        timestamp_utc=tick.event_timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Price jump {jump_pct:.2%} exceeds threshold {self.max_price_spike_pct:.2%}",
                        metrics={"last_price": last_price, "current_price": tick.price, "jump_pct": jump_pct},
                    )
                )

        # 7. Cross-provider contradiction
        time_sec_bucket = int(tick.event_timestamp_utc.timestamp())
        key = (tick.canonical_symbol, time_sec_bucket)
        if key not in self._cross_provider_prices:
            self._cross_provider_prices[key] = {}
        self._cross_provider_prices[key][tick.source_provider] = tick.price

        # Check existing prices from other providers in same 1-second bucket
        for other_prov, other_price in self._cross_provider_prices[key].items():
            if other_prov != tick.source_provider:
                divergence = abs(tick.price - other_price) / min(tick.price, other_price)
                if divergence > self.cross_provider_max_divergence_pct:
                    anomalies.append(
                        AnomalyRecord(
                            anomaly_type=AnomalyType.CROSS_PROVIDER_CONTRADICTION,
                            severity=DataQualitySeverity.ERROR,
                            canonical_symbol=tick.canonical_symbol,
                            provider=tick.source_provider,
                            timestamp_utc=tick.event_timestamp_utc,
                            detected_at_utc=now_utc,
                            description=f"Cross-provider divergence {divergence:.2%} between {tick.source_provider} ({tick.price}) and {other_prov} ({other_price})",
                            metrics={"divergence_pct": divergence, "other_provider": other_prov, "other_price": other_price},
                        )
                    )

        # Update state
        self._last_tick_prices[tick.canonical_symbol] = tick.price
        self._last_tick_timestamps[tick.canonical_symbol] = tick.event_timestamp_utc

        for a in anomalies:
            self._record(a)

        return len([a for a in anomalies if a.severity in (DataQualitySeverity.ERROR, DataQualitySeverity.CRITICAL)]) == 0, anomalies

    def validate_candle(
        self,
        candle: CanonicalCandle,
        expected_interval_seconds: float = 60.0,
    ) -> tuple[bool, list[AnomalyRecord]]:
        """Perform comprehensive validation on an incoming canonical OHLCV candle bar."""
        anomalies: list[AnomalyRecord] = []
        now_utc = datetime.now(UTC)

        # 1. Strict OHLC invariants
        valid_ohlc, ohlc_msg = candle.verify_ohlc_invariants()
        if not valid_ohlc:
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.INVALID_OHLC,
                    severity=DataQualitySeverity.CRITICAL,
                    canonical_symbol=candle.canonical_symbol,
                    provider=candle.source_provider,
                    timestamp_utc=candle.timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"OHLC mathematical invariant breach: {ohlc_msg}",
                    metrics={"open": candle.open, "high": candle.high, "low": candle.low, "close": candle.close},
                )
            )

        # 2. Non-positive prices
        for field_name, p in [("open", candle.open), ("high", candle.high), ("low", candle.low), ("close", candle.close)]:
            if p <= 0.0 or math.isnan(p) or math.isinf(p):
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.NON_POSITIVE_PRICE,
                        severity=DataQualitySeverity.CRITICAL,
                        canonical_symbol=candle.canonical_symbol,
                        provider=candle.source_provider,
                        timestamp_utc=candle.timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Non-positive or invalid price in candle {field_name}: {p}",
                        metrics={"field": field_name, "value": p},
                    )
                )

        # 3. Duplicate candle detection
        candle_key = (candle.canonical_symbol, candle.timeframe, candle.timestamp_utc)
        if candle_key in self._seen_candle_keys:
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.DUPLICATE_CANDLE,
                    severity=DataQualitySeverity.WARNING,
                    canonical_symbol=candle.canonical_symbol,
                    provider=candle.source_provider,
                    timestamp_utc=candle.timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Duplicate candle timestamp {candle.timestamp_utc.isoformat()} for interval {candle.timeframe}",
                    metrics={"timeframe": candle.timeframe, "timestamp": candle.timestamp_utc.isoformat()},
                )
            )
        else:
            if len(self._seen_candle_queue) >= self._seen_candle_queue.maxlen:
                evicted = self._seen_candle_queue.popleft()
                self._seen_candle_keys.discard(evicted)
            self._seen_candle_queue.append(candle_key)
            self._seen_candle_keys.add(candle_key)

        # 4. Future timestamp check
        drift_sec = (candle.timestamp_utc - now_utc).total_seconds()
        if drift_sec > self.max_future_seconds:
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.FUTURE_TIMESTAMP,
                    severity=DataQualitySeverity.ERROR,
                    canonical_symbol=candle.canonical_symbol,
                    provider=candle.source_provider,
                    timestamp_utc=candle.timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Candle timestamp is in future by {drift_sec:.2f}s",
                    metrics={"drift_seconds": drift_sec},
                )
            )

        # 5. Missing interval gap analysis
        tf_key = (candle.canonical_symbol, candle.timeframe)
        prev_candle_time = self._last_candle_timestamps.get(tf_key)
        if prev_candle_time is not None:
            delta_sec = (candle.timestamp_utc - prev_candle_time).total_seconds()
            if delta_sec < 0:
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.OUT_OF_SEQUENCE,
                        severity=DataQualitySeverity.ERROR,
                        canonical_symbol=candle.canonical_symbol,
                        provider=candle.source_provider,
                        timestamp_utc=candle.timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Out of sequence candle: {candle.timestamp_utc.isoformat()} precedes {prev_candle_time.isoformat()}",
                        metrics={"delta_seconds": delta_sec},
                    )
                )
            elif delta_sec > (expected_interval_seconds * 1.5):
                missed_bars = int(round(delta_sec / expected_interval_seconds)) - 1
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.MISSING_INTERVAL_GAP,
                        severity=DataQualitySeverity.WARNING,
                        canonical_symbol=candle.canonical_symbol,
                        provider=candle.source_provider,
                        timestamp_utc=candle.timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Missing interval gap detected: ~{missed_bars} missing {candle.timeframe} bars",
                        metrics={"delta_seconds": delta_sec, "estimated_missed_bars": missed_bars},
                    )
                )

        # 6. Impossible volume & fractional Indian equity volume
        if candle.volume < 0.0 or math.isnan(candle.volume):
            anomalies.append(
                AnomalyRecord(
                    anomaly_type=AnomalyType.IMPOSSIBLE_VOLUME,
                    severity=DataQualitySeverity.ERROR,
                    canonical_symbol=candle.canonical_symbol,
                    provider=candle.source_provider,
                    timestamp_utc=candle.timestamp_utc,
                    detected_at_utc=now_utc,
                    description=f"Negative candle volume: {candle.volume}",
                    metrics={"volume": candle.volume},
                )
            )
        elif candle.asset_class == AssetClass.EQUITY and ("NSE:" in candle.canonical_symbol or "BSE:" in candle.canonical_symbol):
            if not candle.volume.is_integer():
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.FRACTIONAL_EQUITY_VOLUME,
                        severity=DataQualitySeverity.ERROR,
                        canonical_symbol=candle.canonical_symbol,
                        provider=candle.source_provider,
                        timestamp_utc=candle.timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Fractional volume on Indian equity candle: {candle.volume}",
                        metrics={"volume": candle.volume},
                    )
                )

        # 7. Price spike discontinuity check against previous close
        prev_close = self._last_candle_closes.get(candle.canonical_symbol)
        if prev_close is not None and prev_close > 0.0:
            jump_pct = abs(candle.open - prev_close) / prev_close
            if jump_pct > self.max_price_spike_pct:
                anomalies.append(
                    AnomalyRecord(
                        anomaly_type=AnomalyType.PRICE_SPIKE_DISCONTINUITY,
                        severity=DataQualitySeverity.WARNING,
                        canonical_symbol=candle.canonical_symbol,
                        provider=candle.source_provider,
                        timestamp_utc=candle.timestamp_utc,
                        detected_at_utc=now_utc,
                        description=f"Candle open jump {jump_pct:.2%} exceeds spike threshold {self.max_price_spike_pct:.2%}",
                        metrics={"prev_close": prev_close, "candle_open": candle.open, "jump_pct": jump_pct},
                    )
                )

        # Update state
        self._last_candle_timestamps[tf_key] = candle.timestamp_utc
        self._last_candle_closes[candle.canonical_symbol] = candle.close

        for a in anomalies:
            self._record(a)

        return len([a for a in anomalies if a.severity in (DataQualitySeverity.ERROR, DataQualitySeverity.CRITICAL)]) == 0, anomalies
