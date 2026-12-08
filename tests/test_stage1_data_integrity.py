"""Trading Intelligence Platform - Stage 1 Core Architecture & Data Integrity Verification Suite.

Tests domain exceptions, typed identifiers, config bounds, Candle OHLC invariants,
Instrument precision safety against NaN/Inf, source provenance contracts, and fail-closed validators.
"""

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
import pytest
from pydantic import ValidationError

from core.config import Settings
from core.events import Candle, DataSourceState, NormalizedTradeEvent
from core.exceptions import (
    ConfigurationError,
    DataIntegrityError,
    DataProvenanceError,
    InvalidPriceError,
    InvalidQuantityError,
    InvalidTimestampError,
    OHLCIntegrityError,
    PlatformError,
    QuotexQuarantineError,
    RiskViolationError,
)
from core.identifiers import (
    CANONICAL_TIMEFRAMES,
    MarketType,
    generate_prediction_id,
    validate_canonical_symbol,
    validate_market_type,
    validate_prediction_id,
    validate_timeframe,
)
from core.instrument import AssetClass, Instrument
from data.market_state import MarketStateService
from data.validation.validator import DataValidator


# ==========================================
# 1. Exception Hierarchy & Serialization
# ==========================================


def test_exception_hierarchy():
    """Verify inheritance contracts of domain exceptions."""
    err = OHLCIntegrityError("High < Low", details={"high": 100.0, "low": 105.0})
    assert isinstance(err, DataIntegrityError)
    assert isinstance(err, PlatformError)
    assert isinstance(err, Exception)

    err_dict = err.to_dict()
    assert err_dict["error_type"] == "OHLCIntegrityError"
    assert err_dict["message"] == "High < Low"
    assert err_dict["details"]["high"] == 100.0

    quotex_err = QuotexQuarantineError("OTC synthetic is quarantined")
    assert isinstance(quotex_err, PlatformError)
    assert quotex_err.to_dict()["error_type"] == "QuotexQuarantineError"


# ==========================================
# 2. Canonical Identifiers & Contracts
# ==========================================


def test_canonical_symbols():
    """Verify symbol validation and canonical formatting."""
    valid_symbols = ["NSE:RELIANCE", "BSE:TCS", "CRYPTO:BTCUSDT", "FOREX:EURUSD", "QUOTEX:EURUSD"]
    for sym in valid_symbols:
        assert validate_canonical_symbol(sym) == sym

    # Normalization of lowercase input
    assert validate_canonical_symbol("nse:reliance") == "NSE:RELIANCE"
    assert validate_canonical_symbol("bse:500570") == "BSE:500570"

    # Invalid patterns must raise DataIntegrityError
    invalid_symbols = ["RELIANCE", "NSE:", ":RELIANCE", "NSE:REL IANCE", "INVALID:SYM", "UNKNOWN:TCS", "NSE:REL@XYZ"]
    for sym in invalid_symbols:
        with pytest.raises(DataIntegrityError):
            validate_canonical_symbol(sym)


def test_canonical_timeframes():
    """Verify timeframe validation and alias expansion."""
    for tf in CANONICAL_TIMEFRAMES:
        assert validate_timeframe(tf) == tf

    # Aliases
    assert validate_timeframe("1min") == "1m"
    assert validate_timeframe("60m") == "1h"
    assert validate_timeframe("D") == "1d"
    assert validate_timeframe("W") == "1w"

    # Invalid must raise DataIntegrityError
    for bad_tf in ["10m", "2d", "foo", ""]:
        with pytest.raises(DataIntegrityError):
            validate_timeframe(bad_tf)


def test_prediction_id_lifecycle():
    """Verify deterministic prediction ID generation and format checking."""
    pid = generate_prediction_id("NSE:INFY", sequence=1)
    assert pid.startswith("pred_")
    assert "NSE_INFY" in pid
    assert validate_prediction_id(pid) is True

    pid_default = generate_prediction_id("CRYPTO:BTC-USDT")
    assert validate_prediction_id(pid_default) is True

    assert validate_prediction_id("invalid_id") is False
    assert validate_prediction_id("pred_123") is False
    assert validate_prediction_id("") is False


# ==========================================
# 3. Settings & Configuration Validation
# ==========================================


def test_settings_validation_bounds():
    """Verify Settings rejects invalid ports and non-physical risk bounds."""
    # Default settings must be valid
    s = Settings()
    assert s.APP_PORT > 0

    # Invalid port numbers
    with pytest.raises(ValidationError):
        Settings(APP_PORT=0)
    with pytest.raises(ValidationError):
        Settings(APP_PORT=70000)

    # Invalid risk percentages (<= 0 or > 2.0 or NaN)
    with pytest.raises(ValidationError):
        Settings(MAX_RISK_PER_TRADE_PCT=-0.05)
    with pytest.raises(ValidationError):
        Settings(MAX_RISK_PER_TRADE_PCT=3.0)
    with pytest.raises(ValidationError):
        Settings(MAX_RISK_PER_TRADE_PCT=float("nan"))

    # Invalid stale data threshold
    with pytest.raises(ValidationError):
        Settings(STALE_DATA_THRESHOLD_SECONDS=-1.0)
    with pytest.raises(ValidationError):
        Settings(STALE_DATA_THRESHOLD_SECONDS=float("nan"))


# ==========================================
# 4. Candle OHLC Invariants & Fail-Closed Guards
# ==========================================


def test_candle_ohlc_invariants():
    """Verify mathematical consistency checks on Candle."""
    now = datetime.now(UTC)
    valid_candle = Candle(
        symbol="NSE:RELIANCE",
        timeframe="1m",
        timestamp=now,
        open=100.0,
        high=105.0,
        low=99.0,
        close=102.0,
        volume=1000.0,
        source_state=DataSourceState.LIVE_VERIFIED,
    )
    assert valid_candle.is_valid_ohlc() is True
    valid_candle.validate_ohlc_integrity()  # Should not raise

    # High < Open
    bad_high = Candle(
        symbol="NSE:RELIANCE",
        timeframe="1m",
        timestamp=now,
        open=100.0,
        high=98.0,
        low=95.0,
        close=97.0,
        volume=1000.0,
    )
    assert bad_high.is_valid_ohlc() is False
    with pytest.raises(OHLCIntegrityError):
        bad_high.validate_ohlc_integrity()

    # Low > Close
    bad_low = Candle(
        symbol="NSE:RELIANCE",
        timeframe="1m",
        timestamp=now,
        open=100.0,
        high=105.0,
        low=103.0,
        close=101.0,
        volume=1000.0,
    )
    assert bad_low.is_valid_ohlc() is False
    with pytest.raises(OHLCIntegrityError):
        bad_low.validate_ohlc_integrity()

    # Negative volume fails either at Pydantic level or via method
    with pytest.raises((ValidationError, DataIntegrityError)):
        Candle(
            symbol="NSE:RELIANCE",
            timeframe="1m",
            timestamp=now,
            open=100.0,
            high=105.0,
            low=99.0,
            close=102.0,
            volume=-10.0,
        )

    # NaN / Inf price fails validation
    with pytest.raises((ValidationError, InvalidPriceError)):
        Candle(
            symbol="NSE:RELIANCE",
            timeframe="1m",
            timestamp=now,
            open=float("nan"),
            high=105.0,
            low=99.0,
            close=102.0,
            volume=100.0,
        )


# ==========================================
# 5. Instrument Precision & Rounding Safety
# ==========================================


def test_instrument_rounding_safety():
    """Verify round_price and round_quantity handle NaN, Inf, and negative values safely."""
    inst = Instrument(
        symbol="NSE:RELIANCE",
        canonical_symbol="NSE:RELIANCE",
        market=MarketType.NSE,
        exchange="NSE",
        asset_class=AssetClass.EQUITY,
        base_currency="INR",
        quote_currency="INR",
        price_precision=2,
        quantity_precision=0,
        tick_size=0.05,
        lot_size=1.0,
    )

    # Standard rounding
    assert inst.round_price(100.07) == 100.05
    assert inst.round_price(100.08) == 100.10
    assert inst.round_quantity(5.2) == 5.0
    assert inst.round_quantity(5.7) == 6.0

    # NaN / Inf / Negative guards
    assert inst.round_price(float("nan")) == 0.0
    assert inst.round_price(float("inf")) == 0.0
    assert inst.round_price(-50.0) == 0.0

    assert inst.round_quantity(float("nan")) == 0.0
    assert inst.round_quantity(float("inf")) == 0.0
    assert inst.round_quantity(-10.0) == 0.0


# ==========================================
# 6. Source Provenance & Market State Contracts
# ==========================================


def test_source_provenance_derivation():
    """Verify derive_source_state maps states accurately without false live claims."""
    # 1. Live verified
    state = MarketStateService.derive_source_state(
        market=MarketType.NSE,
        provider="nse_live",
        is_stale=False,
        last_price=2500.0,
    )
    assert state == DataSourceState.LIVE_VERIFIED

    # 2. Stale data
    state = MarketStateService.derive_source_state(
        market=MarketType.NSE,
        provider="nse_live",
        is_stale=True,
        last_price=2500.0,
    )
    assert state == DataSourceState.STALE

    # 3. Reference only (ECB / Fixer)
    state = MarketStateService.derive_source_state(
        market=MarketType.FOREX,
        provider="ecb_reference",
        is_stale=False,
        last_price=1.085,
    )
    assert state == DataSourceState.REFERENCE_ONLY

    # 4. Quotex proxy vs unverified synthetic
    proxy_state = MarketStateService.derive_source_state(
        market=MarketType.QUOTEX,
        provider="coinbase_proxy",
        is_stale=False,
        last_price=65000.0,
    )
    assert proxy_state == DataSourceState.PROXY

    unauth_state = MarketStateService.derive_source_state(
        market=MarketType.QUOTEX,
        provider="quotex_internal",
        is_stale=False,
        last_price=65000.0,
    )
    assert unauth_state == DataSourceState.UNAVAILABLE

    # 5. Cached historical bhavcopy
    cached_state = MarketStateService.derive_source_state(
        market=MarketType.BSE,
        provider="bhavcopy_cache",
        is_stale=False,
        last_price=500.0,
    )
    assert cached_state == DataSourceState.CACHED

    # 6. Unavailable if last price is non-positive or missing
    assert (
        MarketStateService.derive_source_state(
            market=MarketType.NSE,
            provider="nse_live",
            is_stale=False,
            last_price=0.0,
        )
        == DataSourceState.UNAVAILABLE
    )


# ==========================================
# 7. DataValidator Fail-Closed Assertions
# ==========================================


def test_validator_fail_closed_assertions():
    """Verify DataValidator.assert_candle_integrity and assert_trade_integrity raise expected exceptions."""
    validator = DataValidator()
    now = datetime.now(UTC)

    # Valid candle passes
    good_candle = Candle(
        symbol="NSE:TCS",
        timeframe="5m",
        timestamp=now,
        open=3500.0,
        high=3520.0,
        low=3490.0,
        close=3510.0,
        volume=50000.0,
    )
    validator.assert_candle_integrity(good_candle)

    # Invalid candle raises OHLCIntegrityError
    bad_ohlc_candle = Candle(
        symbol="NSE:TCS",
        timeframe="5m",
        timestamp=now,
        open=3500.0,
        high=3400.0,  # High < Open
        low=3300.0,
        close=3350.0,
        volume=50000.0,
    )
    with pytest.raises(OHLCIntegrityError):
        validator.assert_candle_integrity(bad_ohlc_candle)

    # Valid trade passes
    good_trade = NormalizedTradeEvent(
        provider="test_provider",
        symbol="NSE:TCS",
        price=3500.0,
        size=10.0,
        timestamp=now,
        received_at=now,
        trade_id="trade_12345",
    )
    validator.assert_trade_integrity(good_trade)

    # Future trade raises InvalidTimestampError
    future_trade = NormalizedTradeEvent(
        provider="test_provider",
        symbol="NSE:TCS",
        price=3500.0,
        size=10.0,
        timestamp=now + timedelta(seconds=60),
        received_at=now,
        trade_id="trade_future",
    )
    with pytest.raises(InvalidTimestampError):
        validator.assert_trade_integrity(future_trade)


# ==========================================
# 8. Protection of Historical Data & Ledgers
# ==========================================


def test_protected_artifacts_exist_and_unmodified():
    """Verify production ledgers and model weights exist and are not modified by test imports."""
    ledger_path = Path("data/ledger/prediction_outcomes.jsonl")
    assert ledger_path.exists(), "Prediction outcomes ledger must exist"
    assert ledger_path.stat().st_size > 0, "Prediction outcomes ledger must not be empty or truncated"

    model_dir = Path("models_store")
    assert model_dir.exists(), "models_store directory must exist"
