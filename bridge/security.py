"""Security, loopback isolation, credential storage, scope auth, and rate limiting for JARVIS Bridge."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from fastapi import Depends, HTTPException, Request, status

from core.config import settings
from core.logging import get_logger, register_sensitive_secret

logger = get_logger(__name__)

BRIDGE_READ_SCOPES: frozenset[str] = frozenset(
    {"bridge:health", "market:read", "signals:read", "critique:request", "critique:evaluate"}
)
PRIVILEGED_BLOCKED_SCOPES: frozenset[str] = frozenset(
    {
        "trade:execute",
        "order:submit",
        "model:promote",
        "learning:mutate",
        "approval:grant",
        "admin:*",
    }
)
DEFAULT_TOKEN_LABEL = "dualmind-local-reader"


class BridgeAuthError(Exception):
    """Authentication or authorization error with explicit HTTP status code."""

    def __init__(self, status_code: int, error_code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail


class SecretStoreBackend(Protocol):
    """Abstract secret backend so OS credential storage can be swapped in tests."""

    def put_secret(self, key: str, value: str) -> None: ...

    def get_secret(self, key: str) -> str | None: ...

    def delete_secret(self, key: str) -> None: ...


class InMemorySecretBackend:
    """Thread-safe ephemeral in-memory secret store for isolated tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: dict[str, str] = {}

    def put_secret(self, key: str, value: str) -> None:
        with self._lock:
            self._secrets[key] = value

    def get_secret(self, key: str) -> str | None:
        with self._lock:
            return self._secrets.get(key)

    def delete_secret(self, key: str) -> None:
        with self._lock:
            self._secrets.pop(key, None)


class WindowsCredentialSecretBackend:
    """Windows Credential Manager + DPAPI fallback secret storage backend."""

    TARGET_PREFIX = "JARVIS_DualMind_Bridge_Secret"

    def __init__(self, dpapi_dir: Path | None = None) -> None:
        self._dpapi_dir = dpapi_dir or (settings.BASE_DIR / "data" / "bridge" / ".dpapi")
        self._lock = threading.RLock()

    def _target_name(self, key: str) -> str:
        safe_key = "".join(ch for ch in key if ch.isalnum() or ch in ("_", "-", "."))
        return f"{self.TARGET_PREFIX}/{safe_key}"

    def _dpapi_path(self, key: str) -> Path:
        safe_key = "".join(ch for ch in key if ch.isalnum() or ch in ("_", "-", "."))
        return self._dpapi_dir / f"{safe_key}.dpapi"

    def put_secret(self, key: str, value: str) -> None:
        with self._lock:
            try:
                import win32cred

                cred = {
                    "Type": win32cred.CRED_TYPE_GENERIC,
                    "TargetName": self._target_name(key),
                    "UserName": "jarvis_dualmind_bridge",
                    "CredentialBlob": value,
                    "Persist": win32cred.CRED_PERSIST_ENTERPRISE,
                }
                win32cred.CredWrite(cred, 0)
                return
            except Exception as cred_exc:
                logger.debug("win32cred write unavailable, attempting DPAPI store", error=str(cred_exc))

            import win32crypt

            self._dpapi_dir.mkdir(parents=True, exist_ok=True)
            blob = win32crypt.CryptProtectData(
                value.encode("utf-8"),
                self._target_name(key),
                None,
                None,
                None,
                0,
            )
            tmp_path = self._dpapi_path(key).with_suffix(".dpapi.tmp")
            tmp_path.write_bytes(blob)
            os.replace(tmp_path, self._dpapi_path(key))

    def get_secret(self, key: str) -> str | None:
        with self._lock:
            try:
                import win32cred

                loaded = win32cred.CredRead(self._target_name(key), win32cred.CRED_TYPE_GENERIC, 0)
                blob = loaded.get("CredentialBlob")
                if isinstance(blob, bytes):
                    return blob.decode("utf-16-le") if (len(blob) % 2 == 0 and b"\x00" in blob) else blob.decode("utf-8")
                if isinstance(blob, str):
                    return blob
            except Exception:
                pass

            dpapi_file = self._dpapi_path(key)
            if dpapi_file.exists():
                try:
                    import win32crypt

                    _, raw_bytes = win32crypt.CryptUnprotectData(dpapi_file.read_bytes(), None, None, None, 0)
                    return raw_bytes.decode("utf-8")
                except Exception:
                    return None
            return None

    def delete_secret(self, key: str) -> None:
        with self._lock:
            try:
                import win32cred

                win32cred.CredDelete(self._target_name(key), win32cred.CRED_TYPE_GENERIC, 0)
            except Exception:
                pass
            dpapi_file = self._dpapi_path(key)
            if dpapi_file.exists():
                try:
                    dpapi_file.unlink()
                except OSError:
                    pass


@dataclass(frozen=True)
class TokenRecord:
    """Metadata-only token record persisted in token_registry.json."""

    token_id: str
    label: str
    scopes: tuple[str, ...]
    digest_sha256: str
    created_at_utc: str
    revoked: bool = False
    revoked_at_utc: str | None = None
    active: bool = True

    def to_dict(self) -> dict:
        return {
            "token_id": self.token_id,
            "label": self.label,
            "scopes": list(self.scopes),
            "digest_sha256": self.digest_sha256,
            "created_at_utc": self.created_at_utc,
            "revoked": self.revoked,
            "revoked_at_utc": self.revoked_at_utc,
            "active": self.active,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "TokenRecord":
        return cls(
            token_id=str(data["token_id"]),
            label=str(data.get("label", DEFAULT_TOKEN_LABEL)),
            scopes=tuple(str(s) for s in data.get("scopes", [])),
            digest_sha256=str(data["digest_sha256"]),
            created_at_utc=str(data.get("created_at_utc", "")),
            revoked=bool(data.get("revoked", False)),
            revoked_at_utc=data.get("revoked_at_utc"),
            active=bool(data.get("active", not bool(data.get("revoked", False)))),
        )


@dataclass(frozen=True)
class TokenPrincipal:
    """Authenticated caller identity returned to request handlers."""

    token_id: str
    label: str
    scopes: tuple[str, ...]


def _digest_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _validate_scopes(scopes: list[str] | tuple[str, ...] | set[str]) -> tuple[str, ...]:
    cleaned = tuple(sorted({str(s).strip() for s in scopes if str(s).strip()}))
    if not cleaned:
        raise ValueError("Bridge token must specify at least one read-only scope")
    for sc in cleaned:
        if sc in PRIVILEGED_BLOCKED_SCOPES or sc not in BRIDGE_READ_SCOPES:
            raise ValueError(f"Scope {sc!r} is prohibited in Phase 1 read-only bridge")
    return cleaned


class BridgeTokenManager:
    """Manages local bridge bearer tokens, constant-time digest verification, rotation, and revocation."""

    def __init__(
        self,
        registry_path: Path | None = None,
        secret_backend: SecretStoreBackend | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.registry_path = Path(registry_path or settings.BRIDGE_REGISTRY_PATH)
        self.secret_backend: SecretStoreBackend = secret_backend or _get_default_secret_backend(self.registry_path.parent / ".dpapi")
        self._records: list[TokenRecord] = []
        self._load_registry()

    def _load_registry(self) -> None:
        with self._lock:
            self._records = []
            if not self.registry_path.exists():
                return
            try:
                payload = json.loads(self.registry_path.read_text(encoding="utf-8"))
                raw_tokens = payload.get("tokens", []) if isinstance(payload, dict) else []
                self._records = [TokenRecord.from_dict(item) for item in raw_tokens if isinstance(item, dict)]
                # Register any stored active secrets with log scrubber so they can never be logged
                for rec in self._records:
                    if rec.active and not rec.revoked:
                        sec = self.secret_backend.get_secret(rec.token_id)
                        if sec:
                            register_sensitive_secret(sec)
            except Exception as exc:
                logger.error("Failed loading bridge token registry metadata", error=str(exc))
                self._records = []

    def _save_registry(self) -> None:
        with self._lock:
            self.registry_path.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "schema_version": "1.0.0",
                "updated_at_utc": datetime.now(UTC).isoformat(),
                "tokens": [rec.to_dict() for rec in self._records],
            }
            tmp_path = self.registry_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.registry_path)

    def issue_token(
        self,
        label: str = DEFAULT_TOKEN_LABEL,
        scopes: tuple[str, ...] | list[str] | set[str] = tuple(sorted(BRIDGE_READ_SCOPES)),
    ) -> tuple[TokenRecord, str]:
        valid_scopes = _validate_scopes(scopes)
        with self._lock:
            token_id = f"tok_{secrets.token_hex(8)}"
            raw_token = f"jvb_{secrets.token_urlsafe(32)}"
            register_sensitive_secret(raw_token)
            self.secret_backend.put_secret(token_id, raw_token)
            rec = TokenRecord(
                token_id=token_id,
                label=label.strip() or DEFAULT_TOKEN_LABEL,
                scopes=valid_scopes,
                digest_sha256=_digest_token(raw_token),
                created_at_utc=datetime.now(UTC).isoformat(),
                revoked=False,
                revoked_at_utc=None,
                active=True,
            )
            self._records.append(rec)
            self._save_registry()
            logger.info("Issued Phase 1 bridge token metadata", token_id=token_id, label=rec.label, scopes=list(valid_scopes))
            return rec, raw_token

    def ensure_default_token(self, label: str = DEFAULT_TOKEN_LABEL) -> tuple[TokenRecord, str | None]:
        """Return active token metadata, issuing one only if none exists for label."""
        with self._lock:
            active = self.get_active_metadata(label=label)
            if active is not None:
                return active, self.secret_backend.get_secret(active.token_id)
            rec, raw = self.issue_token(label=label, scopes=tuple(sorted(BRIDGE_READ_SCOPES)))
            return rec, raw

    def rotate_token(
        self,
        label: str = DEFAULT_TOKEN_LABEL,
        scopes: tuple[str, ...] | list[str] | set[str] = tuple(sorted(BRIDGE_READ_SCOPES)),
    ) -> tuple[TokenRecord, str]:
        """Revoke any active tokens for `label` and issue a fresh token."""
        valid_scopes = _validate_scopes(scopes)
        with self._lock:
            now_iso = datetime.now(UTC).isoformat()
            updated: list[TokenRecord] = []
            for rec in self._records:
                if rec.label == label and rec.active and not rec.revoked:
                    self.secret_backend.delete_secret(rec.token_id)
                    updated.append(
                        TokenRecord(
                            token_id=rec.token_id,
                            label=rec.label,
                            scopes=rec.scopes,
                            digest_sha256=rec.digest_sha256,
                            created_at_utc=rec.created_at_utc,
                            revoked=True,
                            revoked_at_utc=now_iso,
                            active=False,
                        )
                    )
                else:
                    updated.append(rec)
            self._records = updated
            return self.issue_token(label=label, scopes=valid_scopes)

    def revoke_token(self, token_id: str | None = None, label: str | None = None) -> int:
        """Revoke matching active tokens (or all active tokens if both filters omitted)."""
        with self._lock:
            now_iso = datetime.now(UTC).isoformat()
            revoked_count = 0
            updated: list[TokenRecord] = []
            for rec in self._records:
                match = (
                    (token_id is not None and rec.token_id == token_id)
                    or (label is not None and rec.label == label)
                    or (token_id is None and label is None)
                )
                if match and (rec.active or not rec.revoked):
                    self.secret_backend.delete_secret(rec.token_id)
                    revoked_count += 1
                    updated.append(
                        TokenRecord(
                            token_id=rec.token_id,
                            label=rec.label,
                            scopes=rec.scopes,
                            digest_sha256=rec.digest_sha256,
                            created_at_utc=rec.created_at_utc,
                            revoked=True,
                            revoked_at_utc=now_iso,
                            active=False,
                        )
                    )
                else:
                    updated.append(rec)
            if revoked_count > 0:
                self._records = updated
                self._save_registry()
                logger.info("Revoked Phase 1 bridge token(s)", count=revoked_count)
            return revoked_count

    def get_active_metadata(self, label: str | None = None) -> TokenRecord | None:
        with self._lock:
            for rec in reversed(self._records):
                if rec.active and not rec.revoked:
                    if label is None or rec.label == label:
                        return rec
            return None

    def list_metadata(self) -> list[TokenRecord]:
        with self._lock:
            return list(self._records)

    def reveal_active_token(self, label: str = DEFAULT_TOKEN_LABEL) -> str | None:
        """Retrieve secret from OS credential store only upon explicit user action."""
        with self._lock:
            rec = self.get_active_metadata(label=label)
            if rec is None:
                return None
            sec = self.secret_backend.get_secret(rec.token_id)
            if sec:
                register_sensitive_secret(sec)
            return sec

    def authenticate(self, raw_token: str | None, required_scope: str) -> TokenPrincipal:
        if not raw_token or not isinstance(raw_token, str):
            raise BridgeAuthError(status.HTTP_401_UNAUTHORIZED, "BRIDGE_AUTH_MISSING", "Missing bearer token")

        register_sensitive_secret(raw_token)
        if not raw_token.startswith("jvb_"):
            raise BridgeAuthError(status.HTTP_401_UNAUTHORIZED, "BRIDGE_AUTH_INVALID", "Malformed or invalid bearer token")

        candidate_digest = _digest_token(raw_token)
        matched_record: TokenRecord | None = None
        with self._lock:
            records_snapshot = list(self._records)

        for rec in records_snapshot:
            if hmac.compare_digest(candidate_digest, rec.digest_sha256):
                matched_record = rec

        if matched_record is None:
            raise BridgeAuthError(status.HTTP_401_UNAUTHORIZED, "BRIDGE_AUTH_INVALID", "Invalid bearer token")
        if matched_record.revoked or not matched_record.active:
            raise BridgeAuthError(status.HTTP_401_UNAUTHORIZED, "BRIDGE_AUTH_REVOKED", "Bearer token has been revoked")

        if any(sc in PRIVILEGED_BLOCKED_SCOPES or sc not in BRIDGE_READ_SCOPES for sc in matched_record.scopes):
            raise BridgeAuthError(
                status.HTTP_403_FORBIDDEN,
                "BRIDGE_SCOPE_PROHIBITED",
                "Token contains non-read-only scope rejected in Phase 1",
            )

        if required_scope not in matched_record.scopes:
            raise BridgeAuthError(
                status.HTTP_403_FORBIDDEN,
                "BRIDGE_SCOPE_FORBIDDEN",
                f"Token lacks required read scope: {required_scope}",
            )

        return TokenPrincipal(
            token_id=matched_record.token_id,
            label=matched_record.label,
            scopes=matched_record.scopes,
        )


def _extract_hostname(host_value: str | None) -> str:
    if not host_value or not isinstance(host_value, str):
        return ""
    raw = host_value.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ""
    try:
        parsed = urllib.parse.urlsplit(f"http://{raw}")
        host = (parsed.hostname or "").strip().lower()
        return host
    except ValueError:
        return ""


def is_loopback_host(host: str | None) -> bool:
    """Strictly verify whether a host string resolves to local loopback only."""
    clean = _extract_hostname(host) if (host and (":" in host or "[" in host)) and not _is_bare_ipv6(host) else (host or "").strip().lower()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    if not clean:
        return False
    if clean == "localhost":
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def _is_bare_ipv6(host: str) -> bool:
    try:
        ipaddress.IPv6Address(host.strip("[]"))
        return True
    except ValueError:
        return False


def validate_host_header(host_header: str | None, allowed_hosts: list[str] | tuple[str, ...] | None = None) -> bool:
    """Verify HTTP Host header matches configured loopback host allowlist."""
    hostname = _extract_hostname(host_header)
    if not hostname:
        return False
    allowed = {
        h.strip().lower().strip("[]")
        for h in (allowed_hosts or settings.BRIDGE_ALLOWED_HOSTS)
        if str(h).strip()
    }
    if hostname in {"127.0.0.1", "localhost", "::1"}:
        return (hostname in allowed) or is_loopback_host(hostname) and hostname in allowed
    return False


class SlidingWindowRateLimiter:
    """Thread-safe per-caller sliding window rate limiter (requests per 60s)."""

    def __init__(self, limit_rpm: int | None = None, window_seconds: float = 60.0) -> None:
        self._lock = threading.RLock()
        self._limit_rpm = limit_rpm
        self._window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        limit = int(self._limit_rpm if self._limit_rpm is not None else settings.BRIDGE_RATE_LIMIT_RPM)
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            dq = self._buckets[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(dq[0] + self._window_seconds - now) + 1)
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded for local bridge",
                    headers={"Retry-After": str(retry_after)},
                )
            dq.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


_DEFAULT_BACKEND_LOCK = threading.RLock()
_DEFAULT_SECRET_BACKEND: SecretStoreBackend | None = None
_DEFAULT_TOKEN_MANAGER: BridgeTokenManager | None = None
_RATE_LIMITER = SlidingWindowRateLimiter()


def _get_default_secret_backend(dpapi_dir: Path | None = None) -> SecretStoreBackend:
    with _DEFAULT_BACKEND_LOCK:
        if _DEFAULT_SECRET_BACKEND is not None:
            return _DEFAULT_SECRET_BACKEND
        return WindowsCredentialSecretBackend(dpapi_dir=dpapi_dir)


def set_default_secret_backend(backend: SecretStoreBackend | None) -> None:
    """Override default OS credential store (used by test harness isolation)."""
    global _DEFAULT_SECRET_BACKEND, _DEFAULT_TOKEN_MANAGER
    with _DEFAULT_BACKEND_LOCK:
        _DEFAULT_SECRET_BACKEND = backend
        _DEFAULT_TOKEN_MANAGER = None


def get_bridge_token_manager() -> BridgeTokenManager:
    global _DEFAULT_TOKEN_MANAGER
    with _DEFAULT_BACKEND_LOCK:
        target_path = Path(settings.BRIDGE_REGISTRY_PATH)
        if _DEFAULT_TOKEN_MANAGER is None or _DEFAULT_TOKEN_MANAGER.registry_path != target_path:
            _DEFAULT_TOKEN_MANAGER = BridgeTokenManager(registry_path=target_path)
        return _DEFAULT_TOKEN_MANAGER


def reset_bridge_security_state() -> None:
    """Reset module-level token manager and rate limiter singletons cleanly."""
    global _DEFAULT_TOKEN_MANAGER
    with _DEFAULT_BACKEND_LOCK:
        _DEFAULT_TOKEN_MANAGER = None
    _RATE_LIMITER.reset()


def verify_loopback_request(request: Request) -> None:
    """Reject non-loopback client sockets or disallowed HTTP Host headers."""
    host_header = request.headers.get("host")
    client_host = request.client.host if request.client else ""
    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST")) or settings.is_testing
    is_testclient_default_host = (
        client_host == "testclient" and in_pytest and _extract_hostname(host_header) == "testserver"
    )

    if not is_testclient_default_host and not validate_host_header(host_header, settings.BRIDGE_ALLOWED_HOSTS):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden Host header for local bridge",
        )

    if client_host == "testclient" and in_pytest:
        return
    if not is_loopback_host(client_host):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Remote connections are strictly prohibited on local bridge",
        )


def require_bridge_scope(required_scope: str):
    """FastAPI dependency enforcing loopback, enabled toggle, bearer auth, scope, and rate limits."""

    def _dependency(request: Request) -> TokenPrincipal:
        verify_loopback_request(request)

        if not settings.ENABLE_LOCAL_BRIDGE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Local read-only bridge is disabled (ENABLE_LOCAL_BRIDGE=False)",
            )

        if not settings.BRIDGE_REQUIRE_AUTH:
            principal = TokenPrincipal(token_id="unauth-local", label="unauth", scopes=tuple(sorted(BRIDGE_READ_SCOPES)))
        else:
            auth_header = request.headers.get("authorization", "")
            scheme, _, token_val = auth_header.partition(" ")
            if scheme.lower() != "bearer" or not token_val.strip():
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Bearer token authentication required",
                )
            mgr: BridgeTokenManager = getattr(request.app.state, "bridge_token_manager", None) or get_bridge_token_manager()
            try:
                principal = mgr.authenticate(token_val.strip(), required_scope)
            except BridgeAuthError as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

        limiter: SlidingWindowRateLimiter = getattr(request.app.state, "bridge_rate_limiter", None) or _RATE_LIMITER
        limiter.check(principal.token_id)
        return principal

    return Depends(_dependency)
