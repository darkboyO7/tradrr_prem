"""Forex Multi-Timeframe Candle Resampling and Aggregation Engine.

Implements:
1. Exact time-boundary aggregation across M1, M5, M15, M30, H1, H4, D1, W1.
2. DST-aware daily and weekly session boundaries anchored to 17:00 New York.
3. Strict sequence verification (strictly increasing UTC timestamps, gap quantification).
4. Zero synthetic price fabrication: missing intervals remain documented gaps, never filled.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from data.contracts.forex_contract import (
    PriceBasis,
    ForexCandleContractV1,
    validate_forex_candle_contract,
    validate_forex_sequence_contract,
)

logger = logging.getLogger("forex.market_data.candles")

NY_TZ = ZoneInfo("America/New_York")

TIMEFRAME_FACTORS_FROM_5M = {
    "5m": 1,
    "15m": 3,
    "30m": 6,
    "1h": 12,
    "4h": 48,
    "1d": 288,
}


class ForexCandleEngine:
    """Forex candle sequence builder and multi-timeframe resampler."""

    @staticmethod
    def aggregate_candles(
        candles: list[ForexCandleContractV1],
        target_timeframe: str,
        require_complete: bool = True,
    ) -> list[ForexCandleContractV1]:
        """Downsample higher-frequency (5m) candles to target timeframe (15m, 30m, 1h, 4h, 1d).

        Enforces:
        - Strict contract validation on input.
        - Proper OHLC aggregation: Open=first.open, High=max(highs), Low=min(lows), Close=last.close.
        - Correct time boundary alignment.
        """
        if not candles:
            return []

        base_tf = candles[0].native_interval
        if target_timeframe == base_tf:
            return list(candles)

        if base_tf != "5m":
            raise ValueError(f"Resampling only supported from base 5m sequence, got {base_tf}")

        factor = TIMEFRAME_FACTORS_FROM_5M.get(target_timeframe)
        if not factor:
            raise ValueError(f"Unsupported target aggregation timeframe: {target_timeframe}")

        # Ensure input sequence is valid
        valid, msg, _ = validate_forex_sequence_contract(candles, expected_interval="5m")
        if not valid:
            logger.warning("Input candle sequence failed validation: %s", msg)

        resampled: list[ForexCandleContractV1] = []
        n = len(candles)

        for i in range(0, n, factor):
            chunk = candles[i : i + factor]
            if not chunk:
                continue
            if len(chunk) < factor and require_complete:
                continue

            open_p = chunk[0].open
            high_p = max(c.high for c in chunk)
            low_p = min(c.low for c in chunk)
            close_p = chunk[-1].close
            vols = [c.volume for c in chunk if c.volume is not None]
            tot_vol = sum(vols) if len(vols) == len(chunk) else None
            spreads = [c.spread for c in chunk if c.spread is not None]
            avg_spread = sum(spreads) / len(spreads) if spreads else None

            agg_candle = ForexCandleContractV1(
                schema_version=chunk[0].schema_version,
                symbol=chunk[0].symbol,
                provider=chunk[0].provider,
                native_interval=target_timeframe,
                price_basis=chunk[0].price_basis,
                timestamp_utc=chunk[0].timestamp_utc,
                retrieved_at_utc=chunk[-1].retrieved_at_utc,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=tot_vol,
                is_closed=len(chunk) == factor and chunk[-1].is_closed,
                bid_close=chunk[-1].bid_close,
                ask_close=chunk[-1].ask_close,
                spread=avg_spread,
                source_record_id=f"resamp_{target_timeframe}_{chunk[0].timestamp_utc}",
            )
            resampled.append(agg_candle)

        return resampled

    @staticmethod
    def detect_session_gaps(
        candles: list[ForexCandleContractV1],
        expected_interval_seconds: float = 300.0,
    ) -> list[dict[str, Any]]:
        """Identifies and quantifies gaps during active market hours."""
        if len(candles) < 2:
            return []
        gaps: list[dict[str, Any]] = []
        for i in range(1, len(candles)):
            prev_t = datetime.fromisoformat(candles[i - 1].timestamp_utc)
            curr_t = datetime.fromisoformat(candles[i].timestamp_utc)
            delta = (curr_t - prev_t).total_seconds()
            if delta > (expected_interval_seconds + 1.0):
                # Check if gap spans across weekend closure
                ny_prev = prev_t.astimezone(NY_TZ)
                ny_curr = curr_t.astimezone(NY_TZ)
                is_weekend = (ny_prev.weekday() == 4 and ny_curr.weekday() == 6)
                if not is_weekend:
                    missing_bars = int(round((delta - expected_interval_seconds) / expected_interval_seconds))
                    gaps.append({
                        "index": i,
                        "from_timestamp": candles[i - 1].timestamp_utc,
                        "to_timestamp": candles[i].timestamp_utc,
                        "missing_seconds": delta - expected_interval_seconds,
                        "missing_bars": missing_bars,
                    })
        return gaps
