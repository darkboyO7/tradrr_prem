"""Trading Intelligence Platform - Standardized Market, Instrument & Prediction Identifiers.

Provides centralized validation, normalization, and generation of:
1. Canonical market symbols ({MARKET}:{TICKER})
2. Timeframe intervals (1m, 5m, 15m, 30m, 1h, 4h, 1d, 1w)
3. Prediction identifiers (pred_{timestamp_ms}_{sequence}_{symbol})
4. Market type classifications
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal

from core.exceptions import DataIntegrityError
from core.instrument import MarketType

# Canonical supported timeframes across the platform
CANONICAL_TIMEFRAMES: set[str] = {
    "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w",
}

# Standard timeframe aliases to canonical representation
TIMEFRAME_ALIASES: dict[str, str] = {
    "1min": "1m",
    "m1": "1m",
    "5min": "5m",
    "m5": "5m",
    "15min": "15m",
    "m15": "15m",
    "30min": "30m",
    "m30": "30m",
    "60m": "1h",
    "60min": "1h",
    "1hr": "1h",
    "h1": "1h",
    "4hr": "4h",
    "h4": "4h",
    "24h": "1d",
    "d": "1d",
    "d1": "1d",
    "daily": "1d",
    "1day": "1d",
    "w": "1w",
    "w1": "1w",
    "weekly": "1w",
    "1wk": "1w",
}

# Allowed market prefixes
ALLOWED_MARKET_NAMES: set[str] = {m.value for m in MarketType}

PREDICTION_ID_PATTERN = re.compile(r"^pred_\d{10,16}_[a-zA-Z0-9_\-]+$")


def validate_market_type(market: str | MarketType) -> MarketType:
    """Validate and return canonical MarketType enum instance."""
    if isinstance(market, MarketType):
        return market
    m_clean = str(market).strip().upper().replace("MARKETTYPE.", "")
    try:
        return MarketType[m_clean]
    except KeyError:
        raise DataIntegrityError(
            f"Unsupported market identifier '{market}'. Must be one of: {sorted(ALLOWED_MARKET_NAMES)}",
            details={"market": market, "allowed": sorted(ALLOWED_MARKET_NAMES)},
        )


def validate_canonical_symbol(symbol: str) -> str:
    """Validate and normalize a market symbol to canonical format '{MARKET}:{TICKER}'.
    
    Examples:
        'NSE:TCS' -> 'NSE:TCS'
        'tcs' (raw without market) -> raises DataIntegrityError requiring market prefix
        'bse:500570' -> 'BSE:500570'
    """
    sym = str(symbol).strip()
    if not sym:
        raise DataIntegrityError("Symbol cannot be empty", details={"symbol": symbol})

    if ":" not in sym:
        raise DataIntegrityError(
            f"Symbol '{symbol}' lacks required canonical market prefix. Expected format: '{{MARKET}}:{{TICKER}}' (e.g. 'NSE:TCS', 'BSE:500570', 'CRYPTO:BTC-USD').",
            details={"symbol": symbol},
        )

    parts = sym.split(":", 1)
    market_str, ticker = parts[0].strip().upper(), parts[1].strip().upper()

    if market_str not in ALLOWED_MARKET_NAMES:
        raise DataIntegrityError(
            f"Invalid market prefix '{market_str}' in symbol '{symbol}'. Allowed markets: {sorted(ALLOWED_MARKET_NAMES)}",
            details={"market": market_str, "allowed": sorted(ALLOWED_MARKET_NAMES)},
        )

    if not ticker:
        raise DataIntegrityError(f"Symbol ticker part cannot be empty in '{symbol}'", details={"symbol": symbol})

    if not re.match(r"^[A-Z0-9_\-\.]+$", ticker):
        raise DataIntegrityError(
            f"Symbol ticker '{ticker}' contains invalid characters in '{symbol}'. Must be alphanumeric with optional dashes, underscores or dots.",
            details={"symbol": symbol, "ticker": ticker},
        )

    return f"{market_str}:{ticker}"


def validate_timeframe(timeframe: str) -> str:
    """Normalize and validate a timeframe interval string."""
    tf_clean = str(timeframe).strip().lower()
    canonical = TIMEFRAME_ALIASES.get(tf_clean, tf_clean)

    if canonical not in CANONICAL_TIMEFRAMES:
        raise DataIntegrityError(
            f"Unsupported timeframe '{timeframe}'. Canonical supported intervals: {sorted(CANONICAL_TIMEFRAMES)}",
            details={"timeframe": timeframe, "allowed": sorted(CANONICAL_TIMEFRAMES)},
        )
    return canonical


def generate_prediction_id(
    symbol: str,
    sequence: int | None = None,
    timestamp: datetime | None = None,
) -> str:
    """Generate a collision-resistant, standardized prediction identifier.
    
    Format: pred_{timestamp_ms}_{sequence}_{symbol_sanitized}
    """
    ts = timestamp or datetime.now(UTC)
    ts_ms = int(ts.timestamp() * 1000)
    seq_part = f"{sequence:06d}" if sequence is not None else "000000"
    sym_clean = re.sub(r"[^a-zA-Z0-9]", "_", symbol.strip())
    return f"pred_{ts_ms}_{seq_part}_{sym_clean}"


def validate_prediction_id(prediction_id: str) -> bool:
    """Verify that a prediction ID conforms to standard platform format."""
    if not prediction_id or not isinstance(prediction_id, str):
        return False
    return bool(PREDICTION_ID_PATTERN.match(prediction_id))
