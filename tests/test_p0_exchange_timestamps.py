"""P0 Verification Tests: NSE and BSE Timestamp Handling and Freshness Integrity (P0-2).

Tests:
- Valid current exchange timestamp during open session -> LIVE_VERIFIED
- Older timestamp (> 60s) during open session -> STALE
- Missing timestamp -> STALE (fail-closed, never LIVE)
- Malformed timestamp -> cleanly logged, STALE (fail-closed, never LIVE)
- Timezone handling: IST to UTC offset correctly calculated
- Market closed session -> CACHED (never LIVE)
- Independent coverage for both NSEDataProvider and BSEDataProvider
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

from core.events import DataSourceState
from data.ingestion.nse import NSEDataProvider
from data.ingestion.bse import BSEDataProvider


@pytest.fixture
def nse_provider():
    return NSEDataProvider(stale_threshold_seconds=60.0)


@pytest.fixture
def bse_provider():
    return BSEDataProvider(stale_threshold_seconds=60.0)


# ---------------------------------------------------------------------------
# NSE Tests
# ---------------------------------------------------------------------------

def test_nse_timestamp_valid_live_verified(nse_provider):
    """When market is open and quote timestamp is fresh, source_state must be LIVE_VERIFIED."""
    # Market open time: 10:30 AM IST = 05:00 UTC (weekday)
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)
    # Trade timestamp 10 seconds ago in IST (10:29:50 AM)
    last_upd_str = "2026-11-11 10:29:50"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 2500.0,
            "OPN": 2490.0,
            "HP": 2510.0,
            "LP": 2485.0,
            "VOL": "1,000,000",
            "lastupd": last_upd_str,
        }
    }

    with patch("data.ingestion.nse._get_http_client") as mock_client_factory, \
         patch.object(nse_provider, "is_market_open", return_value=True):
        client_mock = MagicMock()
        # Make groww fail to test moneycontrol path
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = nse_provider.fetch_live_quote_sync("RELIANCE", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["price"] == 2500.0
        assert payload["source_state"] == DataSourceState.LIVE_VERIFIED.value
        assert payload["trade_age_seconds"] == 10.0
        assert payload["exchange_timestamp"] is not None


def test_nse_timestamp_stale_when_old(nse_provider):
    """When quote timestamp is older than threshold (>60s), source_state must be STALE."""
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)
    # 5 minutes ago in IST (10:25:00 AM)
    last_upd_str = "2026-11-11 10:25:00"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 2500.0,
            "lastupd": last_upd_str,
        }
    }

    with patch("data.ingestion.nse._get_http_client") as mock_client_factory, \
         patch.object(nse_provider, "is_market_open", return_value=True):
        client_mock = MagicMock()
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = nse_provider.fetch_live_quote_sync("RELIANCE", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["source_state"] == DataSourceState.STALE.value
        assert payload["trade_age_seconds"] == 300.0


def test_nse_timestamp_missing_fails_closed(nse_provider):
    """When quote timestamp is missing or empty, must fail closed to STALE, never LIVE."""
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 2500.0,
            "lastupd": "",  # Missing timestamp
        }
    }

    with patch("data.ingestion.nse._get_http_client") as mock_client_factory, \
         patch.object(nse_provider, "is_market_open", return_value=True):
        client_mock = MagicMock()
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = nse_provider.fetch_live_quote_sync("RELIANCE", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["source_state"] == DataSourceState.STALE.value
        assert payload["source_state"] != DataSourceState.LIVE_VERIFIED.value
        assert payload["exchange_timestamp"] is None


def test_nse_timestamp_malformed_fails_closed(nse_provider):
    """When quote timestamp is malformed, must log cleanly and classify as STALE, never LIVE."""
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 2500.0,
            "lastupd": "NOT_A_VALID_DATE_TIME",
        }
    }

    with patch("data.ingestion.nse._get_http_client") as mock_client_factory, \
         patch.object(nse_provider, "is_market_open", return_value=True):
        client_mock = MagicMock()
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = nse_provider.fetch_live_quote_sync("RELIANCE", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["source_state"] == DataSourceState.STALE.value
        assert payload["source_state"] != DataSourceState.LIVE_VERIFIED.value
        assert payload["exchange_timestamp"] is None


def test_nse_market_closed_is_cached(nse_provider):
    """When market session is closed, quote must be classified as CACHED, never LIVE."""
    now_dt = datetime(2026, 11, 11, 18, 0, 0, tzinfo=timezone.utc)  # Market closed
    last_upd_str = "2026-11-11 15:30:00"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 2500.0,
            "lastupd": last_upd_str,
        }
    }

    with patch("data.ingestion.nse._get_http_client") as mock_client_factory, \
         patch.object(nse_provider, "is_market_open", return_value=False):
        client_mock = MagicMock()
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = nse_provider.fetch_live_quote_sync("RELIANCE", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["source_state"] == DataSourceState.CACHED.value
        assert payload["source_state"] != DataSourceState.LIVE_VERIFIED.value


# ---------------------------------------------------------------------------
# BSE Tests
# ---------------------------------------------------------------------------

def test_bse_timestamp_valid_live_verified(bse_provider):
    """When market is open and BSE quote timestamp is fresh, source_state must be LIVE_VERIFIED."""
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)
    last_upd_str = "2026-11-11 10:29:45"  # 15s ago in IST

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 3500.0,
            "lastupd": last_upd_str,
        }
    }

    with patch("data.ingestion.bse._get_http_client") as mock_client_factory, \
         patch.object(bse_provider, "is_market_open", return_value=True):
        client_mock = MagicMock()
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = bse_provider.fetch_live_quote_sync("TCS", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["price"] == 3500.0
        assert payload["source_state"] == DataSourceState.LIVE_VERIFIED.value
        assert payload["trade_age_seconds"] == 15.0


def test_bse_timestamp_stale_when_old(bse_provider):
    """When BSE quote timestamp is older than threshold (>60s), source_state must be STALE."""
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)
    last_upd_str = "2026-11-11 10:00:00"  # 30 min ago

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "pricecurrent": 3500.0,
            "lastupd": last_upd_str,
        }
    }

    with patch("data.ingestion.bse._get_http_client") as mock_client_factory, \
         patch.object(bse_provider, "is_market_open", return_value=True):
        client_mock = MagicMock()
        client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
        mock_client_factory.return_value = client_mock

        ev = bse_provider.fetch_live_quote_sync("TCS", now_dt=now_dt)

        assert ev is not None
        payload = ev.raw_payload
        assert payload["source_state"] == DataSourceState.STALE.value


def test_bse_timestamp_missing_and_malformed_fails_closed(bse_provider):
    """When BSE quote has missing or malformed timestamp, fails closed to STALE."""
    now_dt = datetime(2026, 11, 11, 5, 0, 0, tzinfo=timezone.utc)

    for bad_ts in ("", "INVALID_TIMESTAMP", None):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": {
                "pricecurrent": 3500.0,
                "lastupd": bad_ts,
            }
        }

        with patch("data.ingestion.bse._get_http_client") as mock_client_factory, \
             patch.object(bse_provider, "is_market_open", return_value=True):
            client_mock = MagicMock()
            client_mock.get.side_effect = [MagicMock(status_code=404), mock_resp]
            mock_client_factory.return_value = client_mock

            ev = bse_provider.fetch_live_quote_sync("TCS", now_dt=now_dt)

            assert ev is not None
            payload = ev.raw_payload
            assert payload["source_state"] == DataSourceState.STALE.value
            assert payload["exchange_timestamp"] is None
