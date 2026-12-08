"""P0 Verification Tests: FX Reference Rate Expiry, Validation, and Fail-Closed Behavior (P0-5).

Tests:
- Fresh rate converts successfully.
- Expired rate raises StaleExchangeRateError (fail-closed, never silently substitutes or invents rates).
- Missing currency pair raises UnsupportedCurrencyError.
- Rate validation rejects negative, zero, NaN, or infinite rates.
- Same-currency conversion returns 1.0 with zero age.
- Explicit registration preserves timestamp, source, and max-age.
"""

import math
import pytest
from datetime import datetime, timezone, timedelta

from paper_trading.currency import (
    ExchangeRate,
    ExchangeRateService,
    StaleExchangeRateError,
    MissingExchangeRateError,
    UnsupportedCurrencyError,
)


@pytest.fixture
def clean_fx_service():
    """Create a clean isolated instance of ExchangeRateService."""
    ExchangeRateService.reset_instance()
    svc = ExchangeRateService(ref_time=datetime.now(timezone.utc))
    yield svc
    ExchangeRateService.reset_instance()


def test_fresh_rate_conversion_success(clean_fx_service):
    """Verify that a fresh exchange rate converts correctly."""
    clean_fx_service.register_rate(
        base_currency="USD",
        quote_currency="INR",
        rate=84.50,
        timestamp=datetime.now(timezone.utc),
        source="TEST_FRESH_FEED",
        max_age_seconds=3600.0,
    )

    rate_obj = clean_fx_service.get_rate("USD", "INR")
    assert not rate_obj.is_stale
    assert rate_obj.rate == 84.50
    converted = rate_obj.convert(100.0)
    assert converted == 8450.0


def test_expired_rate_raises_stale_error_fail_closed(clean_fx_service):
    """Verify that an expired rate raises StaleExchangeRateError and does not invent rates."""
    # Rate timestamped 2 hours ago with max age of 1 hour (3600s)
    old_time = datetime.now(timezone.utc) - timedelta(hours=2)
    clean_fx_service.register_rate(
        base_currency="TESTA",
        quote_currency="TESTB",
        rate=1.30,
        timestamp=old_time,
        source="EXPIRED_FEED",
        max_age_seconds=3600.0,
    )

    # get_rate without allow_stale must fail closed
    with pytest.raises(StaleExchangeRateError) as exc_info:
        clean_fx_service.get_rate("TESTA", "TESTB")
    assert "stale" in str(exc_info.value).lower()

    # convert() on the object without allow_stale must also raise
    rate_obj = clean_fx_service.get_rate("TESTA", "TESTB", allow_stale=True)
    assert rate_obj.is_stale
    with pytest.raises(StaleExchangeRateError):
        rate_obj.convert(100.0)


def test_missing_currency_pair_raises_unsupported_currency_error(clean_fx_service):
    """Verify that querying a nonexistent currency pair raises UnsupportedCurrencyError."""
    with pytest.raises(UnsupportedCurrencyError):
        clean_fx_service.get_rate("XYZ", "ABC")

    # Also verify it inherits from MissingExchangeRateError for backwards compatibility
    with pytest.raises(MissingExchangeRateError):
        clean_fx_service.get_rate("XYZ", "ABC")


def test_rate_validation_rejects_invalid_numeric_values(clean_fx_service):
    """Verify that register_rate rejects negative, zero, NaN, and infinite rates."""
    invalid_rates = [-1.0, 0.0, float("nan"), float("inf"), float("-inf")]

    for bad_rate in invalid_rates:
        with pytest.raises(ValueError) as exc_info:
            clean_fx_service.register_rate("USD", "JPY", rate=bad_rate)
        assert "positive finite" in str(exc_info.value).lower()


def test_rate_validation_rejects_invalid_max_age(clean_fx_service):
    """Verify that register_rate rejects non-positive or non-finite max_age_seconds."""
    for bad_age in [-100.0, 0.0, float("nan"), float("inf")]:
        with pytest.raises(ValueError):
            clean_fx_service.register_rate("USD", "EUR", rate=1.1, max_age_seconds=bad_age)


def test_same_currency_conversion_identity(clean_fx_service):
    """Verify same-currency conversion returns rate 1.0 with zero age."""
    for curr in ("USD", "INR", "EUR", "GBP"):
        rate_obj = clean_fx_service.get_rate(curr, curr)
        assert rate_obj.rate == 1.0
        assert not rate_obj.is_stale
        assert rate_obj.source == "IDENTITY"
        assert rate_obj.convert(543.21) == 543.21


def test_rate_registration_preserves_provenance(clean_fx_service):
    """Verify that register_rate preserves explicit timestamp, source, and max-age."""
    ts = datetime(2026, 11, 11, 8, 30, 0, tzinfo=timezone.utc)
    er = clean_fx_service.register_rate(
        base_currency="usd",
        quote_currency="jpy",
        rate=152.35,
        timestamp=ts,
        source="BANK_OF_JAPAN_OFFICIAL",
        max_age_seconds=7200.0,
    )

    assert er.base_currency == "USD"
    assert er.quote_currency == "JPY"
    assert er.rate == 152.35
    assert er.timestamp == ts
    assert er.source == "BANK_OF_JAPAN_OFFICIAL"
    assert er.max_age_seconds == 7200.0
