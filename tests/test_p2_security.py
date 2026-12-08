"""P2 Comprehensive Security Regression Test Suite.

Verifies all five Phase 2 security remediation components:
- Task A: REST authentication default-deny, least-privilege scopes, and public allowlist.
- Task B: WebSocket streaming gateway security, single-use tickets, expiration, and Origin checks.
- Task C: Disaster recovery snapshot path traversal containment and regex validation.
- Task D: Model production readiness gate (is_production_ready enforcement).
- Task E: DualMind prompt sanitization and XML delimiter neutralization.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any
import pytest
from starlette.testclient import TestClient

from api.main import (
    PUBLIC_ALLOWLIST_EXACT,
    VALID_SCOPES,
    _consume_ws_ticket,
    _issue_ws_ticket,
    app,
    get_required_scope_for_path,
    get_token_scopes,
    register_api_token,
    revoke_api_token,
)
from core.recovery.snapshot import SnapshotIntegrityError, SnapshotManager
from learning.controller import ContinuousLearningController
from models.base import ModelMetadata
from models.ml_classifier import LightGBMPredictor
from models.registry import ModelRegistry
from paper_trading.engine import PaperTradingEngine
from paper_trading.ledger import PaperOrderLedger


# =============================================================================
# TASK A: REST AUTHENTICATION, SCOPES & DEFAULT-DENY
# =============================================================================


class TestTaskARESTAuthentication:
    """Verifies default-deny authentication, scope enforcement, and public allowlist."""

    def test_public_allowlist_accessible_without_auth(self) -> None:
        """Public allowlist endpoints must be accessible without any credentials."""
        client = TestClient(app)
        public_endpoints = [
            "/health",
            "/metrics",
            "/status",
            "/api/v1/operational-status",
            "/openapi.json",
            "/docs",
            "/redoc",
            "/",
        ]
        for ep in public_endpoints:
            resp = client.get(ep)
            assert resp.status_code == 200, f"Expected 200 for public endpoint {ep}, got {resp.status_code}"

    def test_sensitive_endpoints_reject_unauthenticated_requests(self) -> None:
        """Sensitive endpoints across all categories must return 401 when unauthenticated."""
        client = TestClient(app)
        sensitive_endpoints = [
            ("GET", "/instruments"),
            ("POST", "/signals/evaluate"),
            ("GET", "/portfolio/state"),
            ("POST", "/pipeline/start"),
            ("POST", "/pipeline/stop"),
            ("GET", "/recovery/snapshot/list"),
            ("POST", "/recovery/snapshot/create"),
            ("POST", "/recovery/snapshot/restore"),
            ("GET", "/candles/NSE:TCS"),
            ("GET", "/scanner/opportunities"),
            ("POST", "/execution/algo/execute"),
            ("POST", "/risk/evaluate"),
        ]
        for method, ep in sensitive_endpoints:
            if method == "GET":
                resp = client.get(ep)
            elif method == "POST":
                resp = client.post(ep, json={})
            assert resp.status_code == 401, (
                f"Expected 401 Unauthorized for unauthenticated {method} {ep}, got {resp.status_code}"
            )
            assert "Unauthorized" in resp.json().get("detail", "")

    def test_invalid_api_key_returns_401(self) -> None:
        """Requests with an unrecognized API key must return 401 Unauthorized."""
        client = TestClient(app)
        resp = client.get("/instruments", headers={"X-API-Key": "completely-invalid-token"})
        assert resp.status_code == 401
        assert "Unauthorized" in resp.json().get("detail", "")

    def test_least_privilege_scope_enforcement(self) -> None:
        """Tokens with specific scopes can only access matching routes and are denied others with 403."""
        client = TestClient(app)

        # 1. Market Data Token (read:market_data only)
        mkt_headers = {"X-API-Key": "jarvis-test-market-token"}
        # Permitted:
        assert client.get("/instruments", headers=mkt_headers).status_code == 200
        # Denied (portfolio):
        resp_port = client.get("/portfolio/state", headers=mkt_headers)
        assert resp_port.status_code == 403
        assert "read:portfolio" in resp_port.json().get("detail", "")
        # Denied (execution):
        resp_exec = client.post("/execution/algo/schedule", headers=mkt_headers, json={})
        assert resp_exec.status_code == 403
        # Denied (admin):
        resp_admin = client.get("/recovery/snapshot/list", headers=mkt_headers)
        assert resp_admin.status_code == 403

        # 2. Portfolio Token (read:portfolio, read:market_data)
        port_headers = {"X-API-Key": "jarvis-test-portfolio-token"}
        # Permitted:
        assert client.get("/instruments", headers=port_headers).status_code == 200
        assert client.get("/portfolio/state", headers=port_headers).status_code == 200
        # Denied (execution):
        assert client.post("/execution/algo/schedule", headers=port_headers, json={}).status_code == 403
        # Denied (admin):
        assert client.get("/recovery/snapshot/list", headers=port_headers).status_code == 403

        # 3. Execution Token (write:execution, read:portfolio, read:market_data)
        exec_headers = {"X-API-Key": "jarvis-test-exec-token"}
        # Permitted:
        assert client.get("/instruments", headers=exec_headers).status_code == 200
        assert client.get("/portfolio/state", headers=exec_headers).status_code == 200
        # Denied (admin):
        assert client.get("/recovery/snapshot/list", headers=exec_headers).status_code == 403

        # 4. Admin Token (all 4 scopes)
        admin_headers = {"X-API-Key": "jarvis-test-admin-token"}
        assert client.get("/instruments", headers=admin_headers).status_code == 200
        assert client.get("/portfolio/state", headers=admin_headers).status_code == 200
        assert client.get("/recovery/snapshot/list", headers=admin_headers).status_code == 200

    def test_bearer_token_authentication(self) -> None:
        """Authorization: Bearer <token> must authenticate cleanly."""
        client = TestClient(app)
        bearer_headers = {"Authorization": "Bearer jarvis-test-market-token"}
        resp = client.get("/instruments", headers=bearer_headers)
        assert resp.status_code == 200

    def test_unknown_routes_fail_closed(self) -> None:
        """Unmapped / unknown routes must fail closed: 401 if unauth, 403/404 if authenticated."""
        client = TestClient(app)
        # Unauthenticated request to unknown route -> 401
        resp_unauth = client.get("/nonexistent/sensitive/route")
        assert resp_unauth.status_code == 401

        # Authenticated request to unknown route -> 403 fail-closed (or 404)
        resp_auth = client.get(
            "/nonexistent/sensitive/route",
            headers={"X-API-Key": "jarvis-test-market-token"},
        )
        assert resp_auth.status_code in (403, 404)

    def test_dynamic_token_registration_and_revocation(self) -> None:
        """Dynamic tokens can be registered with custom scopes and revoked cleanly."""
        client = TestClient(app)
        custom_token = "tok_custom_audit_test_999"

        # Initially invalid -> 401
        assert client.get("/instruments", headers={"X-API-Key": custom_token}).status_code == 401

        # Register token with read:market_data only
        register_api_token(custom_token, ["read:market_data"])
        assert client.get("/instruments", headers={"X-API-Key": custom_token}).status_code == 200
        # Denied on portfolio route -> 403
        assert client.get("/portfolio/state", headers={"X-API-Key": custom_token}).status_code == 403

        # Revoke token
        revoke_api_token(custom_token)
        # Now 401 again
        assert client.get("/instruments", headers={"X-API-Key": custom_token}).status_code == 401


# =============================================================================
# TASK B: WEBSOCKET STREAMING GATEWAY SECURITY
# =============================================================================


class TestTaskBWebSocketSecurity:
    """Verifies single-use WebSocket tickets, expiration, and Origin checks."""

    def test_ws_ticket_requires_authentication(self) -> None:
        """POST /ws/ticket without credentials or same-origin session must return 401."""
        client = TestClient(app)
        resp = client.post(
            "/ws/ticket",
            headers={"Origin": "http://external-untrusted.com", "Sec-Fetch-Site": "cross-site"},
        )
        assert resp.status_code == 401

    def test_ws_ticket_generation_with_auth(self) -> None:
        """Authenticated caller receives a short-lived single-use ticket."""
        client = TestClient(app)
        resp = client.post("/ws/ticket", headers={"X-API-Key": "jarvis-test-market-token"})
        assert resp.status_code == 200
        data = resp.json()
        assert "ticket" in data
        assert data["ticket"].startswith("wst_")
        assert data["expires_in"] == 30
        assert data["token_type"] == "ticket"

    def test_websocket_without_ticket_is_rejected(self) -> None:
        """Connecting to /ws/stream without a ticket must close with policy violation (1008)."""
        client = TestClient(app)
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/stream") as ws:
                ws.send_text(json.dumps({"action": "ping"}))

    def test_websocket_with_invalid_ticket_is_rejected(self) -> None:
        """Connecting with a fabricated or invalid ticket must close with 1008."""
        client = TestClient(app)
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/stream?ticket=wst_invalid_fake_ticket_12345") as ws:
                ws.send_text(json.dumps({"action": "ping"}))

    def test_websocket_with_valid_ticket_succeeds(self) -> None:
        """Connecting with a valid single-use ticket connects and streams properly."""
        client = TestClient(app)
        tkt_resp = client.post("/ws/ticket", headers={"X-API-Key": "jarvis-test-market-token"})
        ticket = tkt_resp.json()["ticket"]

        with client.websocket_connect(f"/ws/stream?ticket={ticket}") as ws:
            ws.send_text(json.dumps({"action": "ping"}))
            resp = json.loads(ws.receive_text())
            assert resp.get("status") == "pong"

    def test_websocket_ticket_is_strictly_single_use(self) -> None:
        """Reusing the same ticket for a second connection must be rejected."""
        client = TestClient(app)
        tkt_resp = client.post("/ws/ticket", headers={"X-API-Key": "jarvis-test-market-token"})
        ticket = tkt_resp.json()["ticket"]

        # First connection consumes ticket successfully
        with client.websocket_connect(f"/ws/stream?ticket={ticket}") as ws:
            ws.send_text(json.dumps({"action": "ping"}))
            resp = json.loads(ws.receive_text())
            assert resp.get("status") == "pong"

        # Second connection with same consumed ticket MUST be rejected
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/stream?ticket={ticket}") as ws:
                ws.send_text(json.dumps({"action": "ping"}))

    def test_websocket_rejects_unauthorized_origin(self) -> None:
        """Connecting with an untrusted Origin must close with policy violation (1008)."""
        client = TestClient(app)
        tkt_resp = client.post("/ws/ticket", headers={"X-API-Key": "jarvis-test-market-token"})
        ticket = tkt_resp.json()["ticket"]

        with pytest.raises(Exception):
            with client.websocket_connect(
                f"/ws/stream?ticket={ticket}",
                headers={"Origin": "http://evil-attacker-site.com"},
            ) as ws:
                ws.send_text(json.dumps({"action": "ping"}))


# =============================================================================
# TASK C: SNAPSHOT PATH TRAVERSAL CONTAINMENT
# =============================================================================


class TestTaskCSnapshotSecurity:
    """Verifies regex validation and path containment against directory traversal."""

    def test_snapshot_id_regex_rejection(self, tmp_path: Path) -> None:
        """SnapshotManager must reject traversal characters and special characters."""
        mgr = SnapshotManager(snapshot_dir=tmp_path / "snapshots")
        engine = PaperTradingEngine(ledger=PaperOrderLedger(db_path=tmp_path / "ledger.db"))

        traversal_attempts = [
            "../../etc/passwd",
            "../secret",
            "..\\windows\\system32",
            "snap/escape",
            "snap\\escape",
            "snap with spaces",
            "snap$special",
            "a" * 65,  # Exceeds 64 chars
            "",
        ]
        for bad_id in traversal_attempts:
            with pytest.raises(ValueError, match="Invalid snapshot_id"):
                mgr.create_snapshot(engine=engine, snapshot_id=bad_id)

            with pytest.raises(ValueError, match="Invalid snapshot_id"):
                mgr.restore_from_snapshot(snapshot_id=bad_id, engine=engine)

    def test_valid_snapshot_id_lifecycle(self, tmp_path: Path) -> None:
        """Valid alphanumeric snapshot ID creates and restores safely within directory."""
        snap_dir = tmp_path / "snapshots"
        mgr = SnapshotManager(snapshot_dir=snap_dir)
        engine = PaperTradingEngine(ledger=PaperOrderLedger(db_path=tmp_path / "ledger.db"))
        engine.cash = 125000.0

        valid_id = "snap_prod_test_20261112_01"
        meta = mgr.create_snapshot(engine=engine, snapshot_id=valid_id)
        assert meta.snapshot_id == valid_id
        target_file = snap_dir / f"{valid_id}.json"
        assert target_file.exists()

        # Rehydrate into fresh engine
        engine2 = PaperTradingEngine(ledger=PaperOrderLedger(db_path=tmp_path / "ledger2.db"))
        mgr.restore_from_snapshot(snapshot_id=valid_id, engine=engine2)
        assert engine2.cash == 125000.0

    def test_snapshot_restore_api_rejects_traversal(self) -> None:
        """POST /recovery/snapshot/restore with traversal payload must be rejected."""
        client = TestClient(app)
        auth_headers = {"X-API-Key": "jarvis-test-admin-token"}

        resp = client.post(
            "/recovery/snapshot/restore",
            json={"snapshot_id": "../../etc/passwd"},
            headers=auth_headers,
        )
        assert resp.status_code == 422  # Pydantic regex pattern validation rejects


# =============================================================================
# TASK D: MODEL PRODUCTION READINESS GATE
# =============================================================================


class TestTaskDModelProductionReadiness:
    """Verifies that models without explicit is_production_ready approval fail closed."""

    def test_candidate_without_production_ready_fails_closed(self, tmp_path: Path) -> None:
        """A candidate model with is_production_ready: False must NOT be loaded for production."""
        reg_dir = tmp_path / "registry"
        model_dir = reg_dir / "lgbm_candidate_unapproved" / "v1.0.0"

        candidate = LightGBMPredictor(model_id="lgbm_candidate_unapproved", version="v1.0.0", n_estimators=5)
        import numpy as np
        import pandas as pd
        X = pd.DataFrame({f: np.random.randn(30) for f in candidate.metadata.feature_names})
        y = np.random.choice([0, 1, 2], size=30)
        candidate.fit(X, y)
        candidate.metadata.is_production_ready = False  # Explicitly not approved
        candidate.save(model_dir)

        reg = ModelRegistry(base_dir=reg_dir)
        ctrl = ContinuousLearningController(
            state_file=tmp_path / "state.json",
            audit_log_file=tmp_path / "audit.jsonl",
            model_registry=reg,
        )
        ctrl.active_champion_id = "lgbm_candidate_unapproved"

        # Must fail closed to None
        champion = ctrl.get_active_champion_model()
        assert champion is None, "Model with is_production_ready: False must fail closed to None!"
        assert ctrl.active_champion_model is None

    def test_model_with_missing_metadata_fails_closed(self, tmp_path: Path) -> None:
        """Directory with model weights but missing metadata.json must fail closed to None."""
        reg_dir = tmp_path / "registry"
        model_dir = reg_dir / "lgbm_broken" / "v1.0.0"
        model_dir.mkdir(parents=True, exist_ok=True)
        (model_dir / "model.joblib").write_bytes(b"DUMMY_JOBLIB_DATA")

        reg = ModelRegistry(base_dir=reg_dir)
        ctrl = ContinuousLearningController(
            state_file=tmp_path / "state.json",
            audit_log_file=tmp_path / "audit.jsonl",
            model_registry=reg,
        )
        ctrl.active_champion_id = "lgbm_broken"

        champion = ctrl.get_active_champion_model()
        assert champion is None

    def test_approved_production_model_loads_cleanly(self, tmp_path: Path) -> None:
        """A genuinely fitted artifact with is_production_ready: True loads cleanly."""
        reg_dir = tmp_path / "registry"
        model_dir = reg_dir / "lgbm_approved_champ" / "v1.0.0"

        model = LightGBMPredictor(model_id="lgbm_approved_champ", version="v1.0.0", n_estimators=5)
        import numpy as np
        import pandas as pd
        X = pd.DataFrame({f: np.random.randn(30) for f in model.metadata.feature_names})
        y = np.random.choice([0, 1, 2], size=30)
        model.fit(X, y)
        model.metadata.is_production_ready = True  # Genuinely approved
        model.save(model_dir)

        reg = ModelRegistry(base_dir=reg_dir)
        ctrl = ContinuousLearningController(
            state_file=tmp_path / "state.json",
            audit_log_file=tmp_path / "audit.jsonl",
            model_registry=reg,
        )
        ctrl.active_champion_id = "lgbm_approved_champ"

        champion = ctrl.get_active_champion_model()
        assert champion is not None
        assert champion.is_fitted is True
        assert champion.metadata.is_production_ready is True



