"""Comprehensive Phase 1 verification tests for JARVIS -> DualMind Read-Only Bridge."""

from __future__ import annotations

import ast
import json
import logging
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from bridge.router import create_bridge_app
from bridge.schemas import (
    BRIDGE_SCHEMA_VERSION,
    BridgeForecastResponse,
    BridgeHealthResponse,
    BridgeMarketStateResponse,
    BridgeSignalEvaluateResponse,
    BridgeUniverseSearchResponse,
)
from bridge.security import (
    BRIDGE_READ_SCOPES,
    PRIVILEGED_BLOCKED_SCOPES,
    BridgeTokenManager,
    InMemorySecretBackend,
    SlidingWindowRateLimiter,
    WindowsCredentialSecretBackend,
    set_default_secret_backend,
)
from bridge.server import BridgeServerManager
from bridge.service import JarvisBridgeService
from core.config import Settings, settings
from core.events import Candle, DataSourceState, FeedState, NormalizedQuoteEvent
from core.instrument import MarketType
from core.logging import ColoredConsoleFormatter, StructuredJsonFormatter, clear_registered_secrets, redact_sensitive_data
from core.universe import UniverseService
from data.market_state import DataFreshnessStatus, MarketStateService
from desktop.main_window import TradingIntelligenceDesktopWindow
from desktop.service_controller import DesktopServiceController


def _seed_live_instrument(
    canonical_symbol: str,
    *,
    base_price: float = 4100.0,
    step: float = 1.5,
    spread_half: float = 0.5,
    provider: str = "TEST_LIVE_FEED",
    count: int = 40,
) -> None:
    UniverseService.sync_universe()
    inst = UniverseService.resolve_arbitrary_stock(canonical_symbol)
    canon = inst.canonical_symbol if inst else canonical_symbol
    svc = MarketStateService.get_instance()
    now = datetime.now(UTC)
    price = base_price
    for i in range(count):
        ts = now - timedelta(minutes=5 * (count - i))
        o = price + (i % 3) * (step * 0.6)
        c = o + step
        h = max(o, c) + abs(step) * 0.8
        lo = min(o, c) - abs(step) * 0.6
        svc.on_candle(
            Candle(
                symbol=canon,
                timeframe="5m",
                timestamp=ts,
                open=round(o, 5),
                high=round(h, 5),
                low=round(lo, 5),
                close=round(c, 5),
                volume=12000.0 + i * 150.0,
                source_provider=provider,
            ),
            canonical_override=canon,
        )
        price = c

    svc.on_quote(
        NormalizedQuoteEvent(
            provider=provider,
            symbol=canon,
            timestamp=now,
            received_at=now,
            exchange_timestamp=now,
            bid_price=round(price - spread_half, 5),
            ask_price=round(price + spread_half, 5),
        )
    )
    st = svc.get_state(canon, auto_fetch=False)
    assert st is not None
    with svc._lock:
        st.provider = provider
        st.session_open = True
        svc._synchronize_mtf_and_developing_day(st, st.rolling_candles_5m, base_tf="5m")


@pytest.fixture()
def bridge_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated bridge app harness with ephemeral registry, in-memory secrets, and saved settings."""
    registry_path = tmp_path / "bridge" / "token_registry.json"
    backend = InMemorySecretBackend()
    set_default_secret_backend(backend)
    token_mgr = BridgeTokenManager(registry_path=registry_path, secret_backend=backend)
    limiter = SlidingWindowRateLimiter()
    svc = JarvisBridgeService()

    monkeypatch.setattr(settings, "ENABLE_LOCAL_BRIDGE", True)
    monkeypatch.setattr(settings, "BRIDGE_HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "BRIDGE_PORT", 0)
    monkeypatch.setattr(settings, "BRIDGE_REQUIRE_AUTH", True)
    monkeypatch.setattr(settings, "BRIDGE_RATE_LIMIT_RPM", 60)
    monkeypatch.setattr(settings, "BRIDGE_REQUEST_TIMEOUT_SECONDS", 8.0)
    monkeypatch.setattr(settings, "BRIDGE_MAX_RESPONSE_BYTES", 1_048_576)
    monkeypatch.setattr(settings, "BRIDGE_ALLOWED_HOSTS", ["127.0.0.1", "localhost", "[::1]"])
    monkeypatch.setattr(settings, "BRIDGE_REGISTRY_PATH", registry_path)

    app = create_bridge_app(service=svc, token_manager=token_mgr, rate_limiter=limiter)
    client = TestClient(app, raise_server_exceptions=False)
    _rec, raw_token = token_mgr.issue_token(label="test-suite")
    yield {
        "app": app,
        "client": client,
        "token_mgr": token_mgr,
        "token": raw_token,
        "limiter": limiter,
        "service": svc,
        "backend": backend,
        "registry_path": registry_path,
    }
    clear_registered_secrets()


def test_settings_defaults_disabled_and_loopback_enforced() -> None:
    fresh = Settings()
    assert fresh.ENABLE_LOCAL_BRIDGE is False
    assert fresh.BRIDGE_HOST == "127.0.0.1"
    assert fresh.BRIDGE_REQUIRE_AUTH is True

    with pytest.raises(ValidationError):
        Settings(BRIDGE_HOST="0.0.0.0")
    with pytest.raises(ValidationError):
        Settings(BRIDGE_HOST="192.168.1.25")
    with pytest.raises(ValidationError):
        Settings(BRIDGE_HOST="example.com")
    with pytest.raises(ValueError, match="non-loopback"):
        BridgeServerManager(host="0.0.0.0", port=0)


def test_disabled_bridge_returns_503_and_bad_host_returns_403(bridge_harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client: TestClient = bridge_harness["client"]
    token: str = bridge_harness["token"]

    bad_host = client.get(
        "/api/v1/bridge/health",
        headers={"Authorization": f"Bearer {token}", "Host": "evil.attacker.com:8765"},
    )
    assert bad_host.status_code == 403
    assert bad_host.json()["error_code"] == "BRIDGE_HOST_FORBIDDEN"

    monkeypatch.setattr(settings, "ENABLE_LOCAL_BRIDGE", False)
    disabled_resp = client.get("/api/v1/bridge/health", headers={"Authorization": f"Bearer {token}"})
    assert disabled_resp.status_code == 503


def test_auth_lifecycle_metadata_registry_and_rotation(bridge_harness: dict[str, Any]) -> None:
    client: TestClient = bridge_harness["client"]
    token_mgr: BridgeTokenManager = bridge_harness["token_mgr"]
    token: str = bridge_harness["token"]
    registry_path: Path = bridge_harness["registry_path"]

    # Missing, malformed, unknown tokens -> 401
    assert client.get("/api/v1/bridge/health").status_code == 401
    assert client.get("/api/v1/bridge/health", headers={"Authorization": "Bearer not_prefixed_token"}).status_code == 401
    assert client.get("/api/v1/bridge/health", headers={"Authorization": "Bearer jvb_nonexistent_token_123456"}).status_code == 401

    # Valid token -> 200
    ok_resp = client.get("/api/v1/bridge/health", headers={"Authorization": f"Bearer {token}"})
    assert ok_resp.status_code == 200
    parsed = BridgeHealthResponse.model_validate(ok_resp.json())
    assert parsed.schema_version == BRIDGE_SCHEMA_VERSION
    assert parsed.read_only_mode is True
    assert parsed.safety.live_trading_enabled is False
    assert parsed.safety.paper_execution_via_bridge is False
    assert parsed.safety.ledger_mutation_blocked is True

    # Registry on disk contains hashes/metadata ONLY, zero jvb_ plaintext tokens
    reg_raw = registry_path.read_text(encoding="utf-8")
    assert "jvb_" not in reg_raw
    reg_doc = json.loads(reg_raw)
    assert len(reg_doc["tokens"]) == 1
    assert len(reg_doc["tokens"][0]["digest_sha256"]) == 64

    # Rotation immediately invalidates prior token
    _new_rec, new_token = token_mgr.rotate_token(label="test-suite")
    assert new_token != token
    assert client.get("/api/v1/bridge/health", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.get("/api/v1/bridge/health", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200

    # Explicit revoke disables new token too
    revoked = token_mgr.revoke_token(label="test-suite")
    assert revoked == 1
    assert client.get("/api/v1/bridge/health", headers={"Authorization": f"Bearer {new_token}"}).status_code == 401


def test_windows_credential_dpapi_fallback_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def _no_win32cred(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "win32cred":
            raise ImportError("forced DPAPI fallback")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _no_win32cred)
    backend = WindowsCredentialSecretBackend(dpapi_dir=tmp_path / "dpapi")
    secret = "jvb_dpapi_protected_test_token_987654321"
    backend.put_secret("tok_dpapi", secret)

    dpapi_file = tmp_path / "dpapi" / "tok_dpapi.dpapi"
    assert dpapi_file.exists()
    # Encrypted DPAPI blob never stores raw token bytes
    assert secret.encode("utf-8") not in dpapi_file.read_bytes()
    assert backend.get_secret("tok_dpapi") == secret

    backend.delete_secret("tok_dpapi")
    assert not dpapi_file.exists()
    assert backend.get_secret("tok_dpapi") is None


def test_scope_enforcement_and_privileged_scope_blocking(bridge_harness: dict[str, Any]) -> None:
    client: TestClient = bridge_harness["client"]
    token_mgr: BridgeTokenManager = bridge_harness["token_mgr"]

    for blocked_scope in sorted(PRIVILEGED_BLOCKED_SCOPES):
        with pytest.raises(ValueError, match="prohibited"):
            token_mgr.issue_token(label="bad", scopes=[blocked_scope])

    _rec_health, health_tok = token_mgr.issue_token(label="health-only", scopes=["bridge:health"])
    assert client.get("/api/v1/bridge/health", headers={"Authorization": f"Bearer {health_tok}"}).status_code == 200
    assert (
        client.get("/api/v1/bridge/universe/search?q=TCS", headers={"Authorization": f"Bearer {health_tok}"}).status_code
        == 403
    )
    assert (
        client.get("/api/v1/bridge/market-state/NSE:TCS", headers={"Authorization": f"Bearer {health_tok}"}).status_code
        == 403
    )
    assert (
        client.get(
            "/api/v1/bridge/signals/evaluate?symbol=NSE:TCS",
            headers={"Authorization": f"Bearer {health_tok}"},
        ).status_code
        == 403
    )

    _rec_mkt, mkt_tok = token_mgr.issue_token(label="mkt-only", scopes=["bridge:health", "market:read"])
    assert client.get("/api/v1/bridge/universe/search?q=TCS", headers={"Authorization": f"Bearer {mkt_tok}"}).status_code == 200
    assert (
        client.get(
            "/api/v1/bridge/signals/evaluate?symbol=NSE:TCS",
            headers={"Authorization": f"Bearer {mkt_tok}"},
        ).status_code
        == 403
    )


def test_read_only_http_methods_enforced_and_docs_disabled(bridge_harness: dict[str, Any]) -> None:
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        resp = client.request(method, "/api/v1/bridge/health", headers=headers)
        assert resp.status_code == 405
        assert resp.headers.get("allow") == "GET"
        assert resp.json()["error_code"] == "BRIDGE_METHOD_NOT_ALLOWED"

    assert client.get("/docs", headers=headers).status_code == 404
    assert client.get("/openapi.json", headers=headers).status_code == 404


def test_universe_search_market_state_signal_forecast_and_validation(bridge_harness: dict[str, Any]) -> None:
    _seed_live_instrument("NSE:TCS", base_price=4100.0, step=1.5, spread_half=0.5)
    _seed_live_instrument("CRYPTO:BTC-USD", base_price=82500.0, step=15.0, spread_half=2.0)
    _seed_live_instrument("FX:EUR/USD", base_price=1.084, step=0.0002, spread_half=0.0001)
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}

    # Universe search
    u_resp = client.get("/api/v1/bridge/universe/search?q=TCS&market=NSE&limit=5", headers=headers)
    assert u_resp.status_code == 200
    u_dto = BridgeUniverseSearchResponse.model_validate(u_resp.json())
    assert u_dto.total_returned >= 1
    assert any(hit.canonical_symbol == "NSE:TCS" for hit in u_dto.instruments)

    # Market state (24/7 Crypto verified LIVE + NSE:TCS structured bars & provenance)
    btc_resp = client.get("/api/v1/bridge/market-state/CRYPTO:BTC-USD?timeframe=5m&limit_candles=30", headers=headers)
    assert btc_resp.status_code == 200
    btc_dto = BridgeMarketStateResponse.model_validate(btc_resp.json())
    assert btc_dto.canonical_symbol == "CRYPTO:BTC-USD"
    assert btc_dto.last_price > 0
    assert btc_dto.candle_count == 30
    assert btc_dto.provenance.is_live_verified is True
    assert btc_dto.provenance.data_freshness_status == "LIVE"
    assert btc_dto.safety.read_only_mode is True

    m_resp = client.get("/api/v1/bridge/market-state/NSE:TCS?timeframe=5m&limit_candles=30", headers=headers)
    assert m_resp.status_code == 200
    m_dto = BridgeMarketStateResponse.model_validate(m_resp.json())
    assert m_dto.canonical_symbol == "NSE:TCS"
    assert m_dto.last_price > 0
    assert m_dto.candle_count == 30
    # Between 09:00-09:15 IST weekdays, MarketStateService classifies NSE as PRE-MARKET by exchange schedule
    assert m_dto.provenance.data_freshness_status in {"LIVE", "PRE-MARKET"}
    assert m_dto.safety.read_only_mode is True

    # URL-encoded FX slash routing (FX:EUR%2FUSD -> FX:EUR/USD -> canonical FX:EURUSD)
    fx_resp = client.get("/api/v1/bridge/market-state/FX:EUR%2FUSD?timeframe=5m&limit_candles=10", headers=headers)
    assert fx_resp.status_code == 200
    fx_dto = BridgeMarketStateResponse.model_validate(fx_resp.json())
    assert fx_dto.canonical_symbol == "FX:EURUSD"
    assert fx_dto.candle_count == 10

    # Signal evaluation
    s_resp = client.get("/api/v1/bridge/signals/evaluate?symbol=NSE:TCS&timeframe=5m&horizon=1h", headers=headers)
    assert s_resp.status_code == 200
    s_dto = BridgeSignalEvaluateResponse.model_validate(s_resp.json())
    assert s_dto.canonical_symbol == "NSE:TCS"
    assert abs((s_dto.buy_score_share + s_dto.sell_score_share + s_dto.no_trade_score_share) - 1.0) < 0.05
    assert s_dto.safety.ledger_mutation_blocked is True

    # Horizon forecast
    f_resp = client.get("/api/v1/bridge/forecast/NSE:TCS?horizon=1h&timeframe=5m", headers=headers)
    assert f_resp.status_code == 200
    f_dto = BridgeForecastResponse.model_validate(f_resp.json())
    assert f_dto.canonical_symbol == "NSE:TCS"
    assert abs((f_dto.prob_up + f_dto.prob_down + f_dto.prob_flat) - 1.0) < 0.05

    # Invalid inputs & unknown symbol
    assert client.get("/api/v1/bridge/market-state/..%2Fsecret", headers=headers).status_code == 400
    assert client.get("/api/v1/bridge/market-state/NSE:TCS?timeframe=99m", headers=headers).status_code == 400
    assert client.get("/api/v1/bridge/signals/evaluate?symbol=NSE:TCS&horizon=5y", headers=headers).status_code == 400
    assert client.get("/api/v1/bridge/market-state/NSE:UNKNOWN99999", headers=headers).status_code == 404


def test_quotex_otc_strict_quarantine_and_stale_recomputation(bridge_harness: dict[str, Any]) -> None:
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}

    # Quotex proprietary OTC & EURUSD_OTC must BOTH be quarantined strictly with zero proxy prices
    for qx_sym in ("QUOTEX:MSFT_OTC", "QUOTEX:EURUSD_OTC"):
        m = BridgeMarketStateResponse.model_validate(
            client.get(f"/api/v1/bridge/market-state/{qx_sym}", headers=headers).json()
        )
        assert m.provenance.quarantined is True
        assert m.provenance.is_live_verified is False
        assert m.last_price == 0.0
        assert m.connection_state == "QUARANTINED"

        s = BridgeSignalEvaluateResponse.model_validate(
            client.get(f"/api/v1/bridge/signals/evaluate?symbol={qx_sym}", headers=headers).json()
        )
        assert s.action == "NO_TRADE"
        assert s.confidence == 0.0
        assert s.provenance.quarantined is True
        assert s.provenance.is_live_verified is False

        f = BridgeForecastResponse.model_validate(
            client.get(f"/api/v1/bridge/forecast/{qx_sym}", headers=headers).json()
        )
        assert f.action == "NO_TRADE"
        assert f.provenance.quarantined is True
        assert f.entry_reference_price == 0.0

    # Stale cached quote recomputation
    svc = MarketStateService.get_instance()
    old_ts = datetime.now(UTC) - timedelta(hours=3)
    svc.on_quote(
        NormalizedQuoteEvent(
            provider="TEST_STALE_FEED",
            symbol="CRYPTO:BTC-USD",
            timestamp=old_ts,
            received_at=old_ts,
            exchange_timestamp=old_ts,
            bid_price=82495.0,
            ask_price=82505.0,
        )
    )
    stale_m = BridgeMarketStateResponse.model_validate(
        client.get("/api/v1/bridge/market-state/CRYPTO:BTC-USD", headers=headers).json()
    )
    assert stale_m.provenance.is_live_verified is False
    assert stale_m.provenance.source_state == "STALE"
    assert stale_m.provenance.feed_state == "STALE"
    assert stale_m.provenance.data_freshness_status == "CACHED"


def test_timeout_byte_cap_rate_limit_and_sanitized_500(
    bridge_harness: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}
    svc: JarvisBridgeService = bridge_harness["service"]

    # 1. Timeout -> 504
    monkeypatch.setattr(settings, "BRIDGE_REQUEST_TIMEOUT_SECONDS", 0.05)

    def _slow_health():
        time.sleep(0.25)
        return svc.__class__.get_health(svc)

    monkeypatch.setattr(svc, "get_health", _slow_health)
    t_resp = client.get("/api/v1/bridge/health", headers=headers)
    assert t_resp.status_code == 504
    assert t_resp.json()["error_code"] == "BRIDGE_TIMEOUT"
    monkeypatch.setattr(settings, "BRIDGE_REQUEST_TIMEOUT_SECONDS", 8.0)

    # 2. Internal exception with secret -> sanitized 500
    secret_leak = bridge_harness["token"]

    def _exploding_health():
        raise RuntimeError(f"Crash leaking secret Bearer {secret_leak} in traceback")

    monkeypatch.setattr(svc, "get_health", _exploding_health)
    err_resp = client.get("/api/v1/bridge/health", headers=headers)
    assert err_resp.status_code == 500
    assert secret_leak not in err_resp.text
    assert err_resp.json()["error_code"] == "BRIDGE_INTERNAL_ERROR"
    monkeypatch.undo()
    monkeypatch.setattr(settings, "ENABLE_LOCAL_BRIDGE", True)
    monkeypatch.setattr(settings, "BRIDGE_REQUIRE_AUTH", True)

    # 3. Byte cap -> 413
    monkeypatch.setattr(settings, "BRIDGE_MAX_RESPONSE_BYTES", 120)
    big_resp = client.get("/api/v1/bridge/health", headers=headers)
    assert big_resp.status_code == 413
    assert big_resp.json()["error_code"] == "BRIDGE_RESPONSE_TOO_LARGE"
    monkeypatch.setattr(settings, "BRIDGE_MAX_RESPONSE_BYTES", 1_048_576)

    # 4. Rate limiting -> 429
    monkeypatch.setattr(settings, "BRIDGE_RATE_LIMIT_RPM", 2)
    bridge_harness["limiter"].reset()
    assert client.get("/api/v1/bridge/health", headers=headers).status_code == 200
    assert client.get("/api/v1/bridge/health", headers=headers).status_code == 200
    rl_resp = client.get("/api/v1/bridge/health", headers=headers)
    assert rl_resp.status_code == 429
    assert int(rl_resp.headers.get("retry-after", "0")) >= 1


def test_ledger_non_mutation_and_concurrent_burst(
    bridge_harness: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import learning.controller as l_controller
    import learning.ledger as l_ledger
    import paper_trading.ledger as pt_ledger

    _seed_live_instrument("NSE:TCS", base_price=4100.0, step=1.5, spread_half=0.5)
    ledger_dir = tmp_path / "isolated_ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    pred_ledger = ledger_dir / "pending_predictions.jsonl"
    out_ledger = ledger_dir / "prediction_outcomes.jsonl"
    audit_ledger = ledger_dir / "learning_audit_ledger.jsonl"
    order_ledger = ledger_dir / "paper_order_ledger.jsonl"
    pos_ledger = ledger_dir / "paper_positions.jsonl"
    trade_out_ledger = ledger_dir / "paper_trade_outcomes.jsonl"

    monkeypatch.setattr(l_ledger, "PENDING_LEDGER_FILE_PATH", pred_ledger)
    monkeypatch.setattr(l_ledger, "LEDGER_FILE_PATH", out_ledger)
    monkeypatch.setattr(l_controller, "DEFAULT_AUDIT_LOG_FILE", audit_ledger)
    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_LEDGER_PATH", order_ledger)
    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_POSITIONS_PATH", pos_ledger)
    monkeypatch.setattr(pt_ledger, "DEFAULT_PAPER_OUTCOMES_PATH", trade_out_ledger)

    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}

    paths_to_hit = [
        "/api/v1/bridge/health",
        "/api/v1/bridge/universe/search?q=TCS&limit=5",
        "/api/v1/bridge/market-state/NSE:TCS?timeframe=5m&limit_candles=15",
        "/api/v1/bridge/signals/evaluate?symbol=NSE:TCS&timeframe=5m&horizon=1h",
        "/api/v1/bridge/forecast/NSE:TCS?horizon=1h&timeframe=5m",
    ] * 3

    def _call(url: str) -> tuple[int, str]:
        r = client.get(url, headers=headers)
        return r.status_code, url

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_call, paths_to_hit))

    assert all(code == 200 for code, _ in results)
    assert not pred_ledger.exists()
    assert not out_ledger.exists()
    assert not audit_ledger.exists()
    assert not order_ledger.exists()
    assert not pos_ledger.exists()
    assert not trade_out_ledger.exists()


def test_real_bridge_server_manager_tcp_loopback_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_default_secret_backend(InMemorySecretBackend())
    reg_path = tmp_path / "tcp_bridge" / "token_registry.json"
    monkeypatch.setattr(settings, "ENABLE_LOCAL_BRIDGE", True)
    monkeypatch.setattr(settings, "BRIDGE_REGISTRY_PATH", reg_path)
    monkeypatch.setattr(settings, "BRIDGE_PORT", 0)

    mgr = BridgeServerManager(host="127.0.0.1", port=0)
    _rec, raw_token = mgr.token_manager.issue_token(label="tcp-e2e")
    try:
        bound_port = mgr.start(timeout=5.0)
        assert bound_port > 0
        assert mgr.is_running is True

        resp = httpx.get(
            f"http://127.0.0.1:{bound_port}/api/v1/bridge/health",
            headers={"Authorization": f"Bearer {raw_token}"},
            timeout=3.0,
        )
        assert resp.status_code == 200
        dto = BridgeHealthResponse.model_validate(resp.json())
        assert dto.read_only_mode is True
        assert dto.safety.ledger_mutation_blocked is True

        # Docs remain disabled over real TCP too
        assert httpx.get(f"http://127.0.0.1:{bound_port}/docs", timeout=3.0).status_code == 404

        restarted_port = mgr.restart(timeout=5.0)
        assert restarted_port > 0
        resp2 = httpx.get(
            f"http://127.0.0.1:{restarted_port}/api/v1/bridge/health",
            headers={"Authorization": f"Bearer {raw_token}"},
            timeout=3.0,
        )
        assert resp2.status_code == 200
    finally:
        mgr.stop(timeout=5.0)
        assert mgr.is_running is False
        clear_registered_secrets()


def test_logging_redaction_strips_bridge_tokens() -> None:
    secret = "jvb_super_secret_bridge_token_value_12345"
    assert secret not in redact_sensitive_data(f"Header Authorization: Bearer {secret}")
    assert secret not in redact_sensitive_data({"token": secret, "nested": [f"raw {secret}"]})["nested"][0]

    json_fmt = StructuredJsonFormatter()
    rec = logging.LogRecord(
        name="bridge.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=f"Auth failure for {secret}",
        args=(),
        exc_info=None,
    )
    rec.extra_fields = {"bearer": secret}
    rendered_json = json_fmt.format(rec)
    assert secret not in rendered_json

    console_fmt = ColoredConsoleFormatter()
    rendered_console = console_fmt.format(rec)
    assert secret not in rendered_console


def test_desktop_settings_bridge_panel_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    set_default_secret_backend(InMemorySecretBackend())
    reg_path = tmp_path / "ui_bridge" / "token_registry.json"
    monkeypatch.setattr(settings, "ENABLE_LOCAL_BRIDGE", False)
    monkeypatch.setattr(settings, "BRIDGE_HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "BRIDGE_PORT", 0)
    monkeypatch.setattr(settings, "BRIDGE_REGISTRY_PATH", reg_path)

    controller = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(controller, auto_start_workers=False)
    try:
        # Initially stopped & disabled
        assert win.chk_bridge_enabled.isChecked() is False
        assert controller.get_bridge_status()["running"] is False

        # Enable via toggle -> issues default token & starts loopback bridge
        win.chk_bridge_enabled.setChecked(True)
        app.processEvents()
        st = controller.get_bridge_status()
        assert st["enabled"] is True
        assert st["running"] is True
        assert st["has_active_token"] is True
        assert "LISTENING" in win.lbl_bridge_status.text()
        assert "jvb_" not in win.lbl_bridge_token_meta.text()

        # Copy token to clipboard -> clipboard gets valid jvb_ secret, UI never shows plaintext
        win._on_bridge_copy_token()
        clip_text = app.clipboard().text()
        assert clip_text.startswith("jvb_")
        assert clip_text not in win.lbl_bridge_feedback.text()

        # Rotate token -> changes token cleanly
        win._on_bridge_generate_token()
        win._on_bridge_copy_token()
        clip_rotated = app.clipboard().text()
        assert clip_rotated.startswith("jvb_")
        assert clip_rotated != clip_text

        # Revoke token -> zero active tokens
        win._on_bridge_revoke_token()
        assert controller.get_bridge_status()["has_active_token"] is False

        # Disable via toggle -> stops loopback bridge
        win.chk_bridge_enabled.setChecked(False)
        app.processEvents()
        assert controller.get_bridge_status()["running"] is False
    finally:
        win._force_quit = True
        if hasattr(win, "tray_icon") and win.tray_icon:
            win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app.processEvents()
        clear_registered_secrets()


def test_stale_holiday_disconnected_and_unavailable_propagation(
    bridge_harness: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Bridge truthfully propagates holiday-stale, disconnected, and unavailable states without masking."""
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}
    UniverseService.sync_universe()
    svc = MarketStateService.get_instance()

    # 1. Simulate exact 2026-11-10 NSE holiday condition (Groww returning 2026-11-09 15:59:52 IST quote while session_open=True)
    holiday_quote_ts = datetime(2026, 11, 9, 10, 29, 52, tzinfo=UTC)
    price = 2460.0
    for i in range(40):
        c_ts = holiday_quote_ts - timedelta(minutes=5 * (40 - i))
        svc.on_candle(
            Candle(
                symbol="NSE:TCS",
                timeframe="5m",
                timestamp=c_ts,
                open=price,
                high=price + 3.0,
                low=price - 2.0,
                close=price + 0.5,
                volume=15000.0 + i * 50.0,
                source_provider="TEST_GROWW_HOLIDAY",
            ),
            canonical_override="NSE:TCS",
        )
        price += 0.3
    svc.on_quote(
        NormalizedQuoteEvent(
            provider="TEST_GROWW_HOLIDAY",
            symbol="NSE:TCS",
            timestamp=holiday_quote_ts,
            received_at=datetime.now(UTC),
            exchange_timestamp=holiday_quote_ts,
            bid_price=2475.0,
            ask_price=2475.8,
        )
    )
    st_tcs = svc.get_state("NSE:TCS", auto_fetch=False)
    assert st_tcs is not None
    with svc._lock:
        st_tcs.provider = "TEST_GROWW_HOLIDAY"
        st_tcs.session_open = True
        svc._synchronize_mtf_and_developing_day(st_tcs, st_tcs.rolling_candles_5m, base_tf="5m")

    m_tcs = BridgeMarketStateResponse.model_validate(
        client.get("/api/v1/bridge/market-state/NSE:TCS", headers=headers).json()
    )
    assert m_tcs.provenance.is_live_verified is False
    assert m_tcs.provenance.source_state == "STALE"
    assert m_tcs.provenance.feed_state == "STALE"
    assert m_tcs.provenance.data_freshness_status == "CACHED"
    assert m_tcs.provenance.data_age_seconds is not None and m_tcs.provenance.data_age_seconds > 36000.0
    assert m_tcs.provenance.provider_event_timestamp == holiday_quote_ts

    s_tcs = BridgeSignalEvaluateResponse.model_validate(
        client.get("/api/v1/bridge/signals/evaluate?symbol=NSE:TCS&timeframe=5m&horizon=1h", headers=headers).json()
    )
    assert s_tcs.action == "NO_TRADE"
    assert s_tcs.status == "DATA_STALE"
    assert s_tcs.provenance.is_live_verified is False
    assert s_tcs.provenance.source_state == "STALE"
    assert s_tcs.provenance.provider_event_timestamp == holiday_quote_ts
    assert s_tcs.data_quality.get("passed") is False
    assert len(s_tcs.rejection_reasons) >= 1

    f_tcs = BridgeForecastResponse.model_validate(
        client.get("/api/v1/bridge/forecast/NSE:TCS?horizon=1h&timeframe=5m", headers=headers).json()
    )
    assert f_tcs.action == "NO_TRADE"
    assert f_tcs.provenance.is_live_verified is False
    assert f_tcs.provenance.source_state == "STALE"

    # 2. Simulate DISCONNECTED feed state on FX:EURUSD
    _seed_live_instrument("FX:EURUSD", base_price=1.084, step=0.0002, spread_half=0.0001)
    st_fx = svc.get_state("FX:EURUSD", auto_fetch=False)
    assert st_fx is not None
    with svc._lock:
        st_fx.connection_state = "DISCONNECTED"
        st_fx.feed_state = FeedState.DISCONNECTED.value
        st_fx.is_stale = True
        st_fx.source_state = DataSourceState.STALE.value
    svc.get_state("FX:EURUSD", auto_fetch=False)

    m_fx = BridgeMarketStateResponse.model_validate(
        client.get("/api/v1/bridge/market-state/FX:EURUSD", headers=headers).json()
    )
    assert m_fx.provenance.is_live_verified is False
    assert m_fx.provenance.feed_state == "DISCONNECTED"
    assert m_fx.provenance.data_freshness_status == "DISCONNECTED"
    s_fx = BridgeSignalEvaluateResponse.model_validate(
        client.get("/api/v1/bridge/signals/evaluate?symbol=FX:EURUSD", headers=headers).json()
    )
    assert s_fx.action == "NO_TRADE"
    assert s_fx.provenance.is_live_verified is False

    # 3. Simulate UNAVAILABLE instrument data (valid universe symbol with no data from provider)
    monkeypatch.setattr(svc, "ensure_instrument_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "ENABLE_LIVE_MARKET_DATA_FETCH", False)
    m_unavail = BridgeMarketStateResponse.model_validate(
        client.get("/api/v1/bridge/market-state/NSE:INFY", headers=headers).json()
    )
    assert m_unavail.connection_state == "UNAVAILABLE"
    assert m_unavail.last_price == 0.0
    assert m_unavail.provenance.is_live_verified is False
    assert m_unavail.provenance.data_freshness_status == "UNAVAILABLE"

    # 4. Deterministically verify weekday 09:00-09:15 IST PRE_MARKET vs stale prior-day holiday close (NI12-TEST-01)
    # 2026-11-10 09:05:00 IST == 2026-11-10 03:35:00 UTC (weekday pre-market)
    premarket_now = datetime(2026, 11, 10, 3, 35, 0, tzinfo=UTC)
    fresh_pm_quote = premarket_now - timedelta(seconds=10)
    stale_holiday_status, _ = MarketStateService.classify_data_freshness(
        market=MarketType.NSE,
        provider="TEST_GROWW_HOLIDAY",
        event_timestamp=holiday_quote_ts,
        session_open=True,
        last_price=2475.0,
        bid_price=2475.0,
        ask_price=2475.8,
        connection_state="CONNECTED",
        stale_threshold_seconds=60.0,
        now=premarket_now,
    )
    assert stale_holiday_status == DataFreshnessStatus.CACHED

    fresh_pm_status, _ = MarketStateService.classify_data_freshness(
        market=MarketType.NSE,
        provider="GROWW_NSE",
        event_timestamp=fresh_pm_quote,
        session_open=False,
        last_price=2475.0,
        bid_price=2475.0,
        ask_price=2475.8,
        connection_state="CONNECTED",
        stale_threshold_seconds=60.0,
        now=premarket_now,
    )
    assert fresh_pm_status == DataFreshnessStatus.PRE_MARKET


def test_cross_listed_symbols_cleanly_extracted(bridge_harness: dict[str, Any]) -> None:
    """Verify Bridge universe search returns sibling cross-listed ticker symbols, not dict key names."""
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}
    u_resp = client.get("/api/v1/bridge/universe/search?q=TCS&market=NSE&limit=5", headers=headers)
    assert u_resp.status_code == 200
    u_dto = BridgeUniverseSearchResponse.model_validate(u_resp.json())
    tcs_hits = [h for h in u_dto.instruments if h.canonical_symbol == "NSE:TCS"]
    assert len(tcs_hits) == 1
    hit = tcs_hits[0]
    assert "BSE:TCS" in hit.cross_listed
    for forbidden_key in ("canonical_id", "isin", "company_name", "bse_scrip_code"):
        assert forbidden_key not in hit.cross_listed


def test_bridge_static_import_boundaries_and_zero_ledger_reads(
    bridge_harness: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove bridge/ never imports GUI or execution/learning mutators and never reads 1 GB ledgers."""
    bridge_dir = Path(__file__).resolve().parent.parent / "bridge"
    forbidden_prefixes = (
        "PySide6",
        "PyQt",
        "desktop",
        "execution",
        "paper_trading",
        "learning.ledger",
        "learning.workers",
        "learning.orchestrator",
        "learning.trainer",
    )
    for py_file in sorted(bridge_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"Forbidden import {alias.name!r} in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), (
                    f"Forbidden from-import {node.module!r} in {py_file.name}"
                )

    app = bridge_harness["app"]

    def _unwrap_routes(routes):
        leaf = []
        for r in routes:
            if hasattr(r, "original_router") and hasattr(r.original_router, "routes"):
                leaf.extend(_unwrap_routes(r.original_router.routes))
            elif hasattr(r, "routes"):
                leaf.extend(_unwrap_routes(r.routes))
            else:
                leaf.append(r)
        return leaf

    leaf_routes = _unwrap_routes(app.routes)
    bridge_route_paths: set[str] = set()
    for route in leaf_routes:
        methods = getattr(route, "methods", None)
        if methods:
            assert methods <= {"GET", "HEAD"}, f"Unexpected mutable HTTP methods {methods} on {route.path}"
            assert "POST" not in methods
            assert "PUT" not in methods
            assert "PATCH" not in methods
            assert "DELETE" not in methods
            bridge_route_paths.add(route.path)

    expected_paths = {
        "/api/v1/bridge/health",
        "/api/v1/bridge/universe/search",
        "/api/v1/bridge/market-state/{symbol:path}",
        "/api/v1/bridge/signals/evaluate",
        "/api/v1/bridge/forecast/{symbol:path}",
    }
    assert bridge_route_paths == expected_paths

    # Monitor file opens during bridge health call: must never touch large production ledgers
    opened_paths: list[str] = []
    orig_path_open = Path.open

    def spy_path_open(self, *args, **kwargs):
        opened_paths.append(str(self))
        return orig_path_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_path_open)
    client: TestClient = bridge_harness["client"]
    headers = {"Authorization": f"Bearer {bridge_harness['token']}"}
    assert client.get("/api/v1/bridge/health", headers=headers).status_code == 200
    for sensitive_name in (
        "pending_predictions.jsonl",
        "prediction_outcomes.jsonl",
        "forex_paper_ledger.jsonl",
        "paper_order_ledger.jsonl",
        "universe_sync_log.jsonl",
    ):
        assert not any(sensitive_name in p for p in opened_paths), f"Bridge opened {sensitive_name}"


def test_bridge_qt_boundary_responsiveness_and_socket_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove concurrent HTTP traffic never blocks Qt main thread, races UniverseService, or leaks sockets/threads."""
    app = QApplication.instance() or QApplication([])
    set_default_secret_backend(InMemorySecretBackend())
    reg_path = tmp_path / "qt_bridge" / "token_registry.json"
    monkeypatch.setattr(settings, "ENABLE_LOCAL_BRIDGE", True)
    monkeypatch.setattr(settings, "BRIDGE_HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "BRIDGE_PORT", 0)
    monkeypatch.setattr(settings, "BRIDGE_REGISTRY_PATH", reg_path)
    monkeypatch.setattr(settings, "BRIDGE_RATE_LIMIT_RPM", 300)

    _seed_live_instrument("NSE:TCS", base_price=4100.0, step=1.5, spread_half=0.5)
    _seed_live_instrument("CRYPTO:BTC-USD", base_price=82500.0, step=15.0, spread_half=2.0)

    controller = DesktopServiceController()
    win = TradingIntelligenceDesktopWindow(controller, auto_start_workers=False)
    # Drain one-shot UI initialization timers (e.g., ForexEcosystemWidget initial 200ms refresh)
    # before measuring Qt event-loop responsiveness under concurrent Bridge HTTP load.
    drain_until = time.monotonic() + 0.30
    while time.monotonic() < drain_until:
        app.processEvents()
        time.sleep(0.01)

    mgr = controller._bridge_manager
    assert mgr is not None
    _rec, raw_token = mgr.token_manager.issue_token(label="qt-boundary-test")
    headers = {"Authorization": f"Bearer {raw_token}"}

    tick_times: list[float] = []
    timer = QTimer()
    timer.setInterval(15)
    timer.timeout.connect(lambda: tick_times.append(time.monotonic()))

    try:
        bound_port = mgr.start(timeout=5.0)
        assert bound_port > 0
        assert mgr.is_running is True
        server_thread = mgr._thread
        assert server_thread is not None and server_thread.is_alive()

        urls = [
            f"http://127.0.0.1:{bound_port}/api/v1/bridge/health",
            f"http://127.0.0.1:{bound_port}/api/v1/bridge/universe/search?q=TCS&market=NSE&limit=5",
            f"http://127.0.0.1:{bound_port}/api/v1/bridge/market-state/CRYPTO:BTC-USD?timeframe=5m&limit_candles=20",
            f"http://127.0.0.1:{bound_port}/api/v1/bridge/signals/evaluate?symbol=NSE:TCS&timeframe=5m&horizon=1h",
            f"http://127.0.0.1:{bound_port}/api/v1/bridge/forecast/NSE:TCS?horizon=1h&timeframe=5m",
        ]

        def _hit(wave_idx_url: tuple[int, int, str]) -> int:
            wave, idx, u = wave_idx_url
            if wave > 0:
                time.sleep(0.04 * wave)
            if idx % 2 == 0:
                UniverseService.resolve_arbitrary_stock("BSE:INFY")
                UniverseService.search("RELIANCE", limit=5)
            with httpx.Client(timeout=5.0) as hc:
                r = hc.get(u, headers=headers)
                return r.status_code

        workload = [(wave, idx, u) for wave in range(5) for idx, u in enumerate(urls) for _ in range(4)]
        timer.start()
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_hit, item) for item in workload]
            while not all(f.done() for f in futures):
                app.processEvents()
                time.sleep(0.005)
            codes = [f.result() for f in futures]
        timer.stop()

        assert len(codes) == 100
        assert all(code == 200 for code in codes), f"Unexpected HTTP status codes: {codes}"
        assert len(tick_times) >= 5, f"Qt event loop starved; only {len(tick_times)} timer ticks recorded"
        max_gap_ms = max((tick_times[i] - tick_times[i - 1]) * 1000.0 for i in range(1, len(tick_times)))
        assert max_gap_ms < 250.0, f"Qt event loop stalled for {max_gap_ms:.1f}ms during bridge traffic"
    finally:
        timer.stop()
        win._force_quit = True
        if hasattr(win, "tray_icon") and win.tray_icon:
            win.tray_icon.hide()
        win.close()
        controller.stop_background_services()
        app.processEvents()
        clear_registered_secrets()

    # Verify thread exited & TCP port is truly released after controller shutdown
    assert mgr.is_running is False
    if "server_thread" in locals() and server_thread is not None:
        assert not server_thread.is_alive()
    if "bound_port" in locals():
        with pytest.raises(OSError):
            with socket.create_connection(("127.0.0.1", bound_port), timeout=0.5):
                pass


def test_isolation_covers_forex_paper_and_learning_stores(tmp_path: Path) -> None:
    """Verify conftest isolation redirects forex paper, learning, universe sync log, and paper prediction stores into tmp_path."""
    import core.universe as c_universe
    from forex.learning.lifecycle import ForexLearningLifecycle
    from forex.paper.execution import ORDERS_LEDGER_FILE, POSITIONS_FILE, ForexPaperTradingEngine
    from learning.shadow import SHADOW_REGISTRY_FILE, ShadowModelManager
    from paper_trading.evaluator import PaperTradingEvaluator
    from paper_trading.prediction_store import PaperTradingPredictionStore

    assert str(tmp_path.resolve()) in str(Path(c_universe.SYNC_LOG_PATH).resolve())
    assert str(tmp_path.resolve()) in str(ORDERS_LEDGER_FILE.resolve())
    assert str(tmp_path.resolve()) in str(POSITIONS_FILE.resolve())
    assert str(tmp_path.resolve()) in str(SHADOW_REGISTRY_FILE.resolve())

    from datetime import UTC, datetime
    from types import SimpleNamespace
    from risk.engine import RiskEngine

    fx_eng = ForexPaperTradingEngine.get_instance()
    orig_fetch = fx_eng._provider_mgr.fetch_live_quote
    fx_eng._provider_mgr.fetch_live_quote = lambda _sym: SimpleNamespace(
        mid=1.0850,
        bid=1.0849,
        ask=1.0851,
        spread_pips=2.0,
        timestamp_utc=datetime.now(UTC).isoformat(),
        is_live=True,
        is_delayed=False,
        is_cached=False,
    )
    try:
        risk_eng = RiskEngine(initial_capital=100000.0)
        ok_t, fx_tok, msg_t = risk_eng.issue_manual_approval_token(
            symbol="FX:EURUSD",
            action="BUY",
            quantity=1000.0,
            price=1.0850,
            stop_loss=1.0750,
            take_profit=1.1050,
        )
        assert ok_t and fx_tok is not None, msg_t
        ok, pos, msg = fx_eng.open_position("EURUSD", "BUY", lots=0.01, stop_loss=1.0750, take_profit=1.1050, risk_token=fx_tok)
        assert ok and pos is not None, msg
        ok_close, _pnl, msg_close = fx_eng.close_position(pos.position_id, exit_reason="TEST_ISOLATION_CLOSE")
        assert ok_close, msg_close
    finally:
        fx_eng._provider_mgr.fetch_live_quote = orig_fetch

    fx_lc = ForexLearningLifecycle.get_instance()
    assert fx_lc is not None

    pt_store = PaperTradingPredictionStore()
    assert str(tmp_path.resolve()) in str(pt_store.store_dir.resolve())

    pt_eval = PaperTradingEvaluator()
    assert str(tmp_path.resolve()) in str(pt_eval.store_dir.resolve())

    shadow_mgr = ShadowModelManager()
    assert str(tmp_path.resolve()) in str(shadow_mgr.registry_file.resolve())
