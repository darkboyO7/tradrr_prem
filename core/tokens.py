"""Cryptographic Risk Approval Tokens and Anti-Replay Verification (Phase 14.3).

Implements RiskApprovalToken with persistent/managed HMAC-SHA256 signing keys,
key-versioned rotation support, strict fail-closed runtime policy checks,
canonical instrument identity binding, and multi-process atomic SQLite replay
protection (BEGIN IMMEDIATE).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from core.instrument import AssetClass, MarketType
from core.config import settings
from core.logging import get_logger
from core.storage_paths import (
    assert_isolated_storage_write,
    resolve_replay_db_path,
    resolve_risk_secret_file,
)
from core.symbol_resolver import SymbolResolver

logger = get_logger(__name__)

_DEFAULT_REPLAY_DB = Path("data/paper_trading/token_replay.db")
_WEAK_SECRET_SUBSTRINGS = (
    "changeme",
    "change-me",
    "default",
    "placeholder",
    "insecure",
    "dummy",
    "example",
    "replace_me",
)
_EXPLICIT_MARKET_ALIASES = {
    "FOREX": "FX",
    "FX": "FX",
    "NSE": "NSE",
    "BSE": "BSE",
    "NFO": "NFO",
    "MCX": "MCX",
    "US": "US",
    "CRYPTO": "CRYPTO",
    "QUOTEX": "QUOTEX",
}
_MARKET_FAMILY = {
    "FX": "FOREX",
    "NSE": "NSE",
    "BSE": "BSE",
    "NFO": "NFO",
    "MCX": "MCX",
    "US": "US",
    "CRYPTO": "CRYPTO",
    "QUOTEX": "QUOTEX",
}


class RiskSecretError(RuntimeError):
    """Raised when HMAC risk signing/verification secrets are missing or insecure."""


class ReplayStoreUnavailableError(RuntimeError):
    """Raised when the persistent anti-replay SQLite store cannot be verified or written."""


def is_quarantined_symbol(symbol: str) -> tuple[bool, str]:
    """Fail-closed check blocking all Quotex, binary option, OTC, or proxy symbols."""
    raw = str(symbol or "").strip().upper()
    if not raw:
        return True, "Empty trading symbol."

    if raw.startswith(("QUOTEX:", "OTC:", "BINARY:")):
        return True, f"Symbol '{symbol}' carries quarantined venue prefix."

    if re.search(r"(?:^|[:/_(\s-])(QUOTEX|OTC|BINARY|QX)(?:$|[:/_)\s-])", raw):
        return True, f"Symbol '{symbol}' matches quarantined Quotex/OTC/Binary marker."

    for cand in (raw, raw.replace("/", "").replace("-", "")):
        inst = SymbolResolver.resolve(cand)
        if inst is None:
            continue
        canon_up = str(inst.canonical_symbol or "").upper()
        meta = inst.metadata if isinstance(inst.metadata, dict) else {}
        asset_type = str(meta.get("asset_type", "")).upper()
        avail = str(meta.get("trading_availability", "")).upper()
        if (
            inst.market == MarketType.QUOTEX
            or inst.asset_class == AssetClass.BINARY_OPTION
            or canon_up.startswith("QUOTEX:")
            or "OTC" in asset_type
            or "PROXY" in asset_type
            or "UNAVAILABLE" in avail
            or meta.get("quarantined") is True
            or meta.get("execution_allowed") is False
        ):
            return (
                True,
                f"Canonical instrument '{inst.canonical_symbol}' ({inst.market.value}/{inst.asset_class.value}) is quarantined.",
            )
    return False, ""


def assert_risk_token_policy_enforced() -> None:
    """Fail closed if runtime configuration attempts to disable token enforcement."""
    enforce_flag = getattr(settings, "ENFORCE_RISK_TOKENS", None)
    if enforce_flag is not True:
        logger.critical(
            "Security Policy Violation: ENFORCE_RISK_TOKENS has been tampered or disabled",
            observed_value=enforce_flag,
        )
        raise PermissionError(
            "Security policy violation: ENFORCE_RISK_TOKENS must be strictly True."
        )


def _decode_and_validate_secret(raw_value: str | bytes, label: str) -> bytes:
    """Decode a managed HMAC secret (hex or UTF-8) and reject weak/short keys."""
    if isinstance(raw_value, bytes):
        raw_bytes = raw_value.strip()
        try:
            as_text = raw_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            as_text = ""
    elif isinstance(raw_value, str):
        as_text = raw_value.strip()
        raw_bytes = as_text.encode("utf-8")
    else:
        raise RiskSecretError(f"Unsupported risk token secret type for {label}.")

    if not raw_bytes:
        raise RiskSecretError(f"Missing risk token HMAC secret ({label}).")

    lower_text = as_text.lower()
    if any(tok in lower_text for tok in _WEAK_SECRET_SUBSTRINGS):
        raise RiskSecretError(
            f"Weak or placeholder risk token HMAC secret rejected ({label})."
        )

    if as_text and re.fullmatch(r"[0-9a-fA-F]{64,}", as_text) and len(as_text) % 2 == 0:
        decoded = bytes.fromhex(as_text)
    else:
        decoded = raw_bytes

    if len(decoded) < 32:
        raise RiskSecretError(
            f"Risk token HMAC secret ({label}) must provide at least 32 bytes of key material."
        )
    if len(set(decoded)) < 4:
        raise RiskSecretError(
            f"Low-entropy repetitive risk token HMAC secret rejected ({label})."
        )
    return decoded


def _check_secret_file_permissions(secret_file: Path) -> None:
    """Reject missing, symlinked, directory, or overly permissive secret files."""
    if not secret_file.exists():
        raise RiskSecretError(
            f"Configured RISK_TOKEN_SECRET_FILE does not exist: {secret_file}"
        )
    if secret_file.is_symlink() or not secret_file.is_file():
        raise RiskSecretError(
            f"RISK_TOKEN_SECRET_FILE must be a regular non-symlink file: {secret_file}"
        )
    if os.name != "nt":
        mode = stat.S_IMODE(secret_file.stat().st_mode)
        if mode & 0o077:
            raise RiskSecretError(
                f"Insecure permissions ({oct(mode)}) on {secret_file}; require owner-only (0600)."
            )


def _parse_keyring_payload(payload_text: str, default_version: str, source_label: str) -> tuple[str, dict[str, bytes]]:
    """Parse either a raw secret line or JSON keyring into (active_version, version->bytes)."""
    stripped = payload_text.strip()
    if not stripped:
        raise RiskSecretError(f"Empty risk token secret configuration ({source_label}).")

    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise RiskSecretError(f"Invalid JSON keyring in {source_label}: {exc}") from exc
        if not isinstance(data, dict):
            raise RiskSecretError(f"JSON keyring in {source_label} must be an object.")

        if "keys" in data and isinstance(data["keys"], dict):
            active_ver = str(data.get("active_version") or default_version or "v1").strip()
            raw_keys = data["keys"]
        elif "secret" in data and isinstance(data["secret"], str):
            active_ver = str(data.get("key_version") or data.get("active_version") or default_version or "v1").strip()
            raw_keys = {active_ver: data["secret"]}
        else:
            raw_keys = data
            active_ver = str(default_version or "").strip() or next(iter(raw_keys.keys()), "v1")

        parsed: dict[str, bytes] = {}
        for ver, val in raw_keys.items():
            ver_str = str(ver).strip()
            if not ver_str:
                raise RiskSecretError(f"Blank key version inside keyring ({source_label}).")
            parsed[ver_str] = _decode_and_validate_secret(str(val), f"{source_label}[{ver_str}]")

        if active_ver not in parsed:
            raise RiskSecretError(
                f"Active key_version '{active_ver}' is missing from keyring ({source_label})."
            )
        return active_ver, parsed

    ver = str(default_version or "v1").strip()
    return ver, {ver: _decode_and_validate_secret(stripped, source_label)}


def write_managed_risk_secret_file(
    secret_file: Path | str,
    secret: str | bytes | None = None,
    key_version: str = "v1",
    keyring: dict[str, str | bytes] | None = None,
    active_version: str | None = None,
) -> dict[str, str]:
    """Explicitly provision a persistent HMAC key or rotation keyring file with safe permissions."""
    target = Path(secret_file)
    target.parent.mkdir(parents=True, exist_ok=True)

    normalized_ring: dict[str, str] = {}
    if keyring:
        for ver, val in keyring.items():
            raw = val.decode("utf-8") if isinstance(val, bytes) else str(val)
            _decode_and_validate_secret(raw, f"keyring[{ver}]")
            normalized_ring[str(ver)] = raw
        active_ver = str(active_version or key_version or next(iter(normalized_ring.keys())))
        if active_ver not in normalized_ring:
            raise RiskSecretError(f"Active version '{active_ver}' not found in keyring.")
    else:
        if secret is None:
            secret_text = secrets.token_hex(32)
        elif isinstance(secret, bytes):
            secret_text = secret.decode("utf-8")
        else:
            secret_text = str(secret)
        _decode_and_validate_secret(secret_text, str(target))
        active_ver = str(active_version or key_version or "v1")
        normalized_ring[active_ver] = secret_text

    payload = json.dumps({"active_version": active_ver, "keys": normalized_ring}, indent=2)
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    if os.name != "nt":
        os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, target)
    if os.name != "nt":
        os.chmod(target, 0o600)
    return normalized_ring


def get_risk_keyring() -> tuple[str, dict[str, bytes]]:
    """Return `(active_version, {key_version: secret_bytes})` failing closed if unconfigured."""
    default_version = str(getattr(settings, "RISK_TOKEN_KEY_VERSION", "v1") or "v1").strip()
    configured_key = getattr(settings, "RISK_TOKEN_SECRET_KEY", None)
    if configured_key is not None and str(configured_key).strip():
        return _parse_keyring_payload(
            str(configured_key),
            default_version=default_version,
            source_label="settings.RISK_TOKEN_SECRET_KEY",
        )

    env_key = os.environ.get("RISK_TOKEN_SECRET_KEY", "").strip()
    if env_key:
        return _parse_keyring_payload(
            env_key,
            default_version=default_version,
            source_label="env:RISK_TOKEN_SECRET_KEY",
        )

    secret_file = resolve_risk_secret_file(
        None,
        settings_path=getattr(settings, "RISK_TOKEN_SECRET_FILE", None),
    )
    if secret_file:
        _check_secret_file_permissions(secret_file)
        text = secret_file.read_text(encoding="utf-8")
        return _parse_keyring_payload(
            text,
            default_version=default_version,
            source_label=f"file:{secret_file}",
        )

    raise RiskSecretError(
        "No managed HMAC risk token secret configured. Configure RISK_TOKEN_SECRET_KEY or "
        "provision RISK_TOKEN_SECRET_FILE before signing or verifying orders."
    )


def get_active_risk_signing_key() -> tuple[str, bytes]:
    """Return `(active_key_version, secret_bytes)` for signing newly approved tokens."""
    active_ver, ring = get_risk_keyring()
    return active_ver, ring[active_ver]


def get_session_risk_secret() -> bytes:
    """Return the active persistent HMAC-SHA256 secret key (never ephemeral random)."""
    _, secret_bytes = get_active_risk_signing_key()
    return secret_bytes


def canonicalize_token_symbol(raw_symbol: str) -> tuple[str, str]:
    """Resolve a symbol without stripping exchange/market identity across venues.

    Returns `(canonical_symbol, market_family)`.
    Cross-venue conflicts (`NSE:INFY` vs `BSE:INFY`) and cross-market collisions
    (`FX:EURUSD` vs `QUOTEX:EURUSD`) preserve distinct identities.
    """
    cleaned = str(raw_symbol or "").strip().upper()
    if not cleaned:
        return "", ""

    inst = SymbolResolver.resolve(cleaned)
    if inst is not None:
        return inst.canonical_symbol.upper(), inst.market.value.upper()

    if ":" in cleaned:
        prefix, body = cleaned.split(":", 1)
        prefix = prefix.strip()
        body = body.strip()
        norm_prefix = _EXPLICIT_MARKET_ALIASES.get(prefix, prefix)
        if norm_prefix == "FX":
            body_clean = body.replace("/", "").replace("-", "")
            resolved = SymbolResolver.resolve(f"FX:{body_clean}")
            if resolved is not None:
                return resolved.canonical_symbol.upper(), resolved.market.value.upper()
            return f"FX:{body_clean}", "FOREX"
        if norm_prefix in {"NSE", "BSE", "NFO", "MCX"}:
            if norm_prefix == "NSE" and body.endswith(".BO"):
                return f"NSE:{body}", "CONFLICT"
            if norm_prefix == "BSE" and body.endswith(".NS"):
                return f"BSE:{body}", "CONFLICT"
            base = body[:-3] if body.endswith((".NS", ".BO")) else body
            resolved = SymbolResolver.resolve(f"{norm_prefix}:{base}")
            if resolved is not None:
                return resolved.canonical_symbol.upper(), resolved.market.value.upper()
            return f"{norm_prefix}:{base}", _MARKET_FAMILY.get(norm_prefix, norm_prefix)
        resolved = SymbolResolver.resolve(f"{norm_prefix}:{body}")
        if resolved is not None:
            return resolved.canonical_symbol.upper(), resolved.market.value.upper()
        return f"{norm_prefix}:{body}", _MARKET_FAMILY.get(norm_prefix, norm_prefix)

    if cleaned.endswith(".NS"):
        base = cleaned[:-3]
        resolved = SymbolResolver.resolve(f"NSE:{base}")
        if resolved is not None:
            return resolved.canonical_symbol.upper(), resolved.market.value.upper()
        return f"NSE:{base}", "NSE"

    if cleaned.endswith(".BO"):
        base = cleaned[:-3]
        resolved = SymbolResolver.resolve(f"BSE:{base}")
        if resolved is not None:
            return resolved.canonical_symbol.upper(), resolved.market.value.upper()
        return f"BSE:{base}", "BSE"

    fx_compact = cleaned.replace("/", "").replace("-", "")
    resolved_fx = SymbolResolver.resolve(fx_compact)
    if resolved_fx is not None:
        return resolved_fx.canonical_symbol.upper(), resolved_fx.market.value.upper()

    return f"UNRESOLVED:{cleaned}", "UNRESOLVED"


class TokenReplayCache:
    """Multi-process durable SQLite anti-replay store (Option A: BEGIN IMMEDIATE)."""

    _instance: TokenReplayCache | None = None
    _singleton_lock = threading.Lock()

    def __init__(self, persistence_path: Path | str | None = None):
        self._cache_lock = threading.RLock()
        self._consumed_nonces: dict[str, float] = {}

        configured_default = resolve_replay_db_path(
            None,
            settings_path=getattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", None),
        )
        self._used_default_path: bool = persistence_path is None
        self._default_setting_path: Path = configured_default
        chosen = (
            Path(persistence_path)
            if persistence_path is not None
            else configured_default
        )
        self.persistence_path: Path = chosen
        if chosen.suffix.lower() in {".jsonl", ".json"}:
            self.audit_jsonl_path: Path | None = chosen
            self.db_path: Path = chosen.with_suffix(".db")
        else:
            self.audit_jsonl_path = None
            self.db_path = chosen

        self._ensure_db_ready()
        self._ingest_audit_jsonl_if_present()

    def _connect(self) -> sqlite3.Connection:
        assert_isolated_storage_write(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _ensure_db_ready(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            conn = self._connect()
            check_rows = conn.execute("PRAGMA quick_check(1);").fetchall()
            if not check_rows or str(check_rows[0][0]).lower() != "ok":
                raise ReplayStoreUnavailableError(
                    f"SQLite replay store quick_check failed for {self.db_path}: {check_rows}"
                )
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=FULL;")
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS consumed_tokens (
                    token_id TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT NOT NULL,
                    PRIMARY KEY (token_id, nonce)
                );
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_consumed_token_id
                ON consumed_tokens (token_id);
                """
            )
            conn.execute("COMMIT;")
        except ReplayStoreUnavailableError:
            raise
        except sqlite3.Error as exc:
            if conn is not None:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
            raise ReplayStoreUnavailableError(
                f"Anti-replay SQLite store unavailable or corrupted ({self.db_path}): {exc}"
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    def _ingest_audit_jsonl_if_present(self) -> None:
        if self.audit_jsonl_path is None:
            return
        if not self.audit_jsonl_path.exists():
            self.audit_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            self.audit_jsonl_path.touch(exist_ok=True)
            return

        content = self.audit_jsonl_path.read_text(encoding="utf-8")
        if not content.strip():
            return

        conn: sqlite3.Connection | None = None
        try:
            conn = self._connect()
            conn.execute("BEGIN IMMEDIATE;")
            for line_no, raw_line in enumerate(content.splitlines(), start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ReplayStoreUnavailableError(
                        f"Corrupted anti-replay store line {line_no} in {self.audit_jsonl_path}: {exc}"
                    ) from exc
                if not isinstance(rec, dict) or not rec.get("key") or not rec.get("expires_at"):
                    raise ReplayStoreUnavailableError(
                        f"Malformed anti-replay record at line {line_no} in {self.audit_jsonl_path}."
                    )
                key_str = str(rec["key"])
                if ":" not in key_str:
                    raise ReplayStoreUnavailableError(
                        f"Invalid token key format at line {line_no} in {self.audit_jsonl_path}."
                    )
                token_id, nonce = key_str.split(":", 1)
                expires_ts = float(rec["expires_at"])
                exp_iso = datetime.fromtimestamp(expires_ts, tz=UTC).isoformat()
                now_iso = datetime.now(UTC).isoformat()
                conn.execute(
                    """
                    INSERT OR IGNORE INTO consumed_tokens (token_id, nonce, expires_at, consumed_at)
                    VALUES (?, ?, ?, ?);
                    """,
                    (token_id, nonce, exp_iso, now_iso),
                )
                self._consumed_nonces[key_str] = expires_ts
            conn.execute("COMMIT;")
        except ReplayStoreUnavailableError:
            if conn is not None:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
            raise
        except sqlite3.Error as exc:
            if conn is not None:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
            raise ReplayStoreUnavailableError(
                f"Failed migrating anti-replay store {self.audit_jsonl_path}: {exc}"
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    def _load_from_disk(self) -> None:
        """Reload/verify backing store health from SQLite and JSONL audit file."""
        self._ensure_db_ready()
        self._ingest_audit_jsonl_if_present()

    @classmethod
    def get_instance(cls, persistence_path: Path | str | None = None) -> TokenReplayCache:
        with cls._singleton_lock:
            default_cfg = resolve_replay_db_path(
                None,
                settings_path=getattr(settings, "RISK_TOKEN_REPLAY_DB_PATH", None),
            )
            if persistence_path is not None:
                configured = Path(persistence_path)
                desired_db = (
                    configured.with_suffix(".db")
                    if configured.suffix.lower() in {".jsonl", ".json"}
                    else configured
                )
                if cls._instance is None or cls._instance.db_path != desired_db:
                    cls._instance = cls(persistence_path=configured)
                return cls._instance

            desired_default_db = (
                default_cfg.with_suffix(".db")
                if default_cfg.suffix.lower() in {".jsonl", ".json"}
                else default_cfg
            )
            if cls._instance is None:
                cls._instance = cls(persistence_path=None)
            elif getattr(cls._instance, "_used_default_path", False) and (
                cls._instance.db_path != desired_default_db
                or getattr(cls._instance, "_default_setting_path", None) != default_cfg
            ):
                cls._instance = cls(persistence_path=None)
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._singleton_lock:
            cls._instance = None

    def clear(self) -> None:
        """Clear all consumed tokens (intended for isolated test harnesses only)."""
        with self._cache_lock:
            conn: sqlite3.Connection | None = None
            try:
                conn = self._connect()
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute("DELETE FROM consumed_tokens;")
                conn.execute("COMMIT;")
                self._consumed_nonces.clear()
                if self.audit_jsonl_path and self.audit_jsonl_path.exists():
                    self.audit_jsonl_path.write_text("", encoding="utf-8")
            except sqlite3.Error as exc:
                raise ReplayStoreUnavailableError(f"Failed clearing replay store: {exc}") from exc
            finally:
                if conn is not None:
                    conn.close()

    def is_consumed(self, token_id: str, nonce: str) -> bool:
        """Return True if token_id or `(token_id, nonce)` was already consumed in SQLite."""
        conn: sqlite3.Connection | None = None
        try:
            conn = self._connect()
            check_rows = conn.execute("PRAGMA quick_check(1);").fetchall()
            if not check_rows or str(check_rows[0][0]).lower() != "ok":
                raise ReplayStoreUnavailableError(
                    f"SQLite replay store corrupted during read: {self.db_path}"
                )
            row = conn.execute(
                "SELECT 1 FROM consumed_tokens WHERE token_id = ? OR (token_id = ? AND nonce = ?) LIMIT 1;",
                (token_id, token_id, nonce),
            ).fetchone()
            return row is not None
        except ReplayStoreUnavailableError:
            raise
        except sqlite3.Error as exc:
            raise ReplayStoreUnavailableError(
                f"Failed querying anti-replay SQLite store ({self.db_path}): {exc}"
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    def try_consume_atomic(self, token_id: str, nonce: str, expires_at: datetime) -> bool:
        """Atomically consume `(token_id, nonce)` inside SQLite BEGIN IMMEDIATE.

        Returns True iff this caller claimed the token; returns False on replay.
        Raises ReplayStoreUnavailableError on storage corruption or I/O failure.
        """
        exp_dt = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
        exp_iso = exp_dt.isoformat()
        now_iso = datetime.now(UTC).isoformat()
        key = f"{token_id}:{nonce}"

        with self._cache_lock:
            conn: sqlite3.Connection | None = None
            try:
                conn = self._connect()
                check_rows = conn.execute("PRAGMA quick_check(1);").fetchall()
                if not check_rows or str(check_rows[0][0]).lower() != "ok":
                    raise ReplayStoreUnavailableError(
                        f"SQLite replay store corrupted before atomic consume: {self.db_path}"
                    )
                conn.execute("BEGIN IMMEDIATE;")
                existing = conn.execute(
                    "SELECT 1 FROM consumed_tokens WHERE token_id = ? OR (token_id = ? AND nonce = ?) LIMIT 1;",
                    (token_id, token_id, nonce),
                ).fetchone()
                if existing is not None:
                    conn.execute("ROLLBACK;")
                    return False

                conn.execute(
                    """
                    INSERT INTO consumed_tokens (token_id, nonce, expires_at, consumed_at)
                    VALUES (?, ?, ?, ?);
                    """,
                    (token_id, nonce, exp_iso, now_iso),
                )
                conn.execute("COMMIT;")
            except sqlite3.IntegrityError:
                if conn is not None:
                    try:
                        conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
                return False
            except ReplayStoreUnavailableError:
                raise
            except sqlite3.Error as exc:
                if conn is not None:
                    try:
                        conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
                raise ReplayStoreUnavailableError(
                    f"Atomic anti-replay commit failed ({self.db_path}): {exc}"
                ) from exc
            finally:
                if conn is not None:
                    conn.close()

            self._consumed_nonces[key] = exp_dt.timestamp()
            if self.audit_jsonl_path is not None:
                self.audit_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.audit_jsonl_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"key": key, "expires_at": exp_dt.timestamp()}) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            return True

    def record_consumed(self, token_id: str, nonce: str, expires_at: datetime) -> None:
        """Persist consumed token idempotently into the authoritative SQLite store."""
        self.try_consume_atomic(token_id=token_id, nonce=nonce, expires_at=expires_at)

    def _cleanup_expired(self) -> None:
        """Purge entries older than 24 hours past expiry while preserving recent audit state."""
        cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
        with self._cache_lock:
            conn: sqlite3.Connection | None = None
            try:
                conn = self._connect()
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute("DELETE FROM consumed_tokens WHERE expires_at < ?;", (cutoff,))
                conn.execute("COMMIT;")
            except sqlite3.Error:
                if conn is not None:
                    try:
                        conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
            finally:
                if conn is not None:
                    conn.close()


# Explicit alias supporting both TokenReplayStore and TokenReplayCache callers
TokenReplayStore = TokenReplayCache


class RiskApprovalToken(BaseModel):
    """Cryptographically signed execution authorization issued strictly by RiskEngine."""

    token_id: str = Field(default_factory=lambda: f"tok_{uuid.uuid4().hex[:16]}")
    prediction_id: str = ""
    symbol: str
    action: str
    approved_quantity: float
    price_bound: float
    stop_loss: float
    take_profit: float
    quantity_unit: str = ""
    order_type: str = ""
    account_id: str = ""
    currency: str = ""
    risk_limits_version: str = "1.0"
    key_version: str = Field(
        default_factory=lambda: str(getattr(settings, "RISK_TOKEN_KEY_VERSION", "v1") or "v1")
    )
    issued_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC)
        + timedelta(seconds=float(getattr(settings, "RISK_TOKEN_TTL_SECONDS", 30.0) or 30.0))
    )
    nonce: str = Field(default_factory=lambda: uuid.uuid4().hex)
    signature: str = ""

    def compute_signature(self, secret: bytes | None = None) -> str:
        """Compute canonical HMAC-SHA256 signature binding all execution-critical fields."""
        if secret is not None:
            key = secret
        else:
            _, ring = get_risk_keyring()
            key = ring.get(self.key_version)
            if key is None:
                raise RiskSecretError(f"Unknown or retired key_version: {self.key_version}")

        issued_str = (
            self.issued_at.astimezone(UTC).isoformat()
            if self.issued_at.tzinfo
            else self.issued_at.replace(tzinfo=UTC).isoformat()
        )
        expires_str = (
            self.expires_at.astimezone(UTC).isoformat()
            if self.expires_at.tzinfo
            else self.expires_at.replace(tzinfo=UTC).isoformat()
        )
        payload = "|".join(
            [
                str(self.token_id),
                str(self.prediction_id),
                str(self.symbol).upper().strip(),
                str(self.action).upper().strip(),
                f"{float(self.approved_quantity):.6f}",
                f"{float(self.price_bound):.6f}",
                f"{float(self.stop_loss):.6f}",
                f"{float(self.take_profit):.6f}",
                str(self.quantity_unit).upper().strip(),
                str(self.order_type).upper().strip(),
                str(self.account_id).strip(),
                str(self.currency).upper().strip(),
                str(self.risk_limits_version),
                str(self.key_version),
                issued_str,
                expires_str,
                str(self.nonce),
            ]
        )
        return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def sign(self, secret: bytes | None = None) -> RiskApprovalToken:
        """Sign token using active managed HMAC key version and return self."""
        if secret is None:
            active_ver, active_key = get_active_risk_signing_key()
            self.key_version = active_ver
            self.signature = self.compute_signature(secret=active_key)
        else:
            self.signature = self.compute_signature(secret=secret)
        return self

    def is_signature_valid(self, secret: bytes | None = None) -> bool:
        """Constant-time verification against `token.key_version` or explicit secret."""
        if not self.signature:
            return False
        try:
            expected = self.compute_signature(secret=secret)
        except RiskSecretError:
            return False
        return hmac.compare_digest(self.signature, expected)

    def is_expired(self, current_time: datetime | None = None) -> bool:
        now = current_time or datetime.now(UTC)
        exp = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=UTC)
        iss = self.issued_at if self.issued_at.tzinfo else self.issued_at.replace(tzinfo=UTC)
        if exp <= iss:
            return True
        return now >= exp


def verify_risk_token_for_order(
    token: RiskApprovalToken | None,
    order_symbol: str,
    order_action: str,
    order_quantity: float,
    order_price: float,
    secret: bytes | None = None,
    consume: bool = True,
    order_quantity_unit: str | None = None,
    order_type: str | None = None,
    order_account_id: str | None = None,
    order_currency: str | None = None,
    replay_cache: TokenReplayCache | None = None,
    replay_db_path: Path | str | None = None,
) -> tuple[bool, str, str]:
    """Strictly verify a RiskApprovalToken before simulated order execution.

    Enforces runtime policy, HMAC signature + active keyring version, TTL expiry,
    canonical symbol identity without stripping exchange/market prefixes, action,
    quantity upper bound, price bound, and multi-process SQLite anti-replay.
    """
    try:
        assert_risk_token_policy_enforced()
    except PermissionError as exc:
        return False, "RISK_POLICY_DISABLED", str(exc)

    if token is None:
        return False, "NO_RISK_TOKEN", "Order rejected: Missing mandatory RiskApprovalToken."

    if not isinstance(token, RiskApprovalToken):
        return (
            False,
            "INVALID_TOKEN_TYPE",
            "Order rejected: Token is not a valid RiskApprovalToken instance.",
        )

    # 1. Fail closed if configured secret/keyring is missing or invalid
    if secret is None:
        try:
            _, ring = get_risk_keyring()
        except RiskSecretError as exc:
            logger.critical("Security Alert: Risk HMAC key unavailable", error=str(exc))
            return False, "RISK_SECRET_UNAVAILABLE", f"Order rejected: {exc}"
        if token.key_version not in ring:
            logger.critical(
                "Security Alert: RiskApprovalToken references unknown or retired key version",
                token_id=token.token_id,
                key_version=token.key_version,
            )
            return (
                False,
                "CRYPTO_REJECTION",
                f"Order rejected: RiskApprovalToken key version '{token.key_version}' is invalid or retired.",
            )

    # 2. Cryptographic Signature Verification
    if not token.is_signature_valid(secret=secret):
        logger.critical(
            "Security Alert: RiskApprovalToken signature verification failed (tampered token)",
            token_id=token.token_id,
            symbol=token.symbol,
        )
        return (
            False,
            "CRYPTO_REJECTION",
            "Order rejected: Invalid RiskApprovalToken cryptographic signature.",
        )

    # 3. Expiration Check
    if token.is_expired():
        logger.warning(
            "RiskApprovalToken expired",
            token_id=token.token_id,
            expires_at=token.expires_at.isoformat(),
        )
        return (
            False,
            "TOKEN_EXPIRED",
            f"Order rejected: RiskApprovalToken expired at {token.expires_at.isoformat()}.",
        )

    # 3b. Fast Anti-Replay Check before parameter matching (already-consumed tokens reject immediately)
    try:
        cache = replay_cache if replay_cache is not None else TokenReplayCache.get_instance(persistence_path=replay_db_path)
        if cache.is_consumed(token.token_id, token.nonce):
            logger.critical(
                "Security Alert: Replay attack detected for RiskApprovalToken",
                token_id=token.token_id,
                symbol=token.symbol,
            )
            return (
                False,
                "TOKEN_REPLAYED",
                "Order rejected: RiskApprovalToken has already been consumed (replay rejected).",
            )
    except ReplayStoreUnavailableError as exc:
        logger.critical("Security Alert: Anti-replay store unavailable", error=str(exc))
        return False, "REPLAY_STORE_UNAVAILABLE", f"Order rejected: {exc}"

    # 4. Canonical Parameter Binding Validations
    tok_canon, tok_mkt = canonicalize_token_symbol(token.symbol)
    ord_canon, ord_mkt = canonicalize_token_symbol(order_symbol)
    if (
        not tok_canon
        or not ord_canon
        or tok_mkt == "CONFLICT"
        or ord_mkt == "CONFLICT"
        or (tok_canon, tok_mkt) != (ord_canon, ord_mkt)
    ):
        return (
            False,
            "TOKEN_MISMATCH",
            f"Order symbol {order_symbol} ({ord_canon}) does not match token symbol {token.symbol} ({tok_canon}).",
        )

    ord_act = str(order_action).upper().strip()
    tok_act = str(token.action).upper().strip()
    if ord_act != tok_act:
        return (
            False,
            "TOKEN_MISMATCH",
            f"Order action {ord_act} does not match token action {tok_act}.",
        )

    try:
        qty_val = float(order_quantity)
    except (TypeError, ValueError):
        return False, "TOKEN_MISMATCH", f"Order quantity {order_quantity!r} is invalid."
    if not math.isfinite(qty_val) or qty_val <= 0:
        return (
            False,
            "TOKEN_MISMATCH",
            f"Order quantity ({order_quantity}) must be finite and strictly positive.",
        )
    if qty_val > float(token.approved_quantity) + 1e-6:
        return (
            False,
            "TOKEN_MISMATCH",
            f"Order quantity ({order_quantity}) exceeds risk-approved quantity ({token.approved_quantity}).",
        )

    if token.price_bound > 0:
        try:
            px_val = float(order_price)
        except (TypeError, ValueError):
            return False, "TOKEN_MISMATCH", f"Order price {order_price!r} is invalid."
        if not math.isfinite(px_val) or px_val <= 0:
            return False, "TOKEN_MISMATCH", f"Order price ({order_price}) must be positive."
        if ord_act == "BUY" and px_val > float(token.price_bound) * 1.0001:
            return (
                False,
                "PRICE_BOUND_EXCEEDED",
                f"BUY price {order_price} exceeds RiskApprovalToken ceiling {token.price_bound}.",
            )
        if ord_act == "SELL" and px_val < float(token.price_bound) * 0.9999:
            return (
                False,
                "PRICE_BOUND_EXCEEDED",
                f"SELL price {order_price} falls below RiskApprovalToken floor {token.price_bound}.",
            )

    # 4b. Context Binding Validations (quantity_unit, order_type, account_id, currency)
    tok_unit = str(getattr(token, "quantity_unit", "") or "").upper().strip()
    if tok_unit and order_quantity_unit is not None:
        ord_unit = str(order_quantity_unit).upper().strip()
        if ord_unit != tok_unit:
            return (
                False,
                "TOKEN_MISMATCH",
                f"Order quantity_unit '{ord_unit}' does not match token quantity_unit '{tok_unit}'.",
            )

    tok_otype = str(getattr(token, "order_type", "") or "").upper().strip()
    if tok_otype and tok_otype != "ANY" and order_type is not None:
        ord_otype = str(order_type).upper().strip()
        if ord_otype != tok_otype:
            return (
                False,
                "TOKEN_MISMATCH",
                f"Order type '{ord_otype}' does not match token order_type '{tok_otype}'.",
            )

    tok_acct = str(getattr(token, "account_id", "") or "").strip()
    if tok_acct and order_account_id is not None:
        ord_acct = str(order_account_id).strip()
        if ord_acct != tok_acct:
            return (
                False,
                "TOKEN_MISMATCH",
                f"Order account_id '{ord_acct}' does not match token account_id '{tok_acct}'.",
            )

    tok_curr = str(getattr(token, "currency", "") or "").upper().strip()
    if tok_curr and order_currency is not None:
        ord_curr = str(order_currency).upper().strip()
        if ord_curr != tok_curr:
            return (
                False,
                "TOKEN_MISMATCH",
                f"Order currency '{ord_curr}' does not match token currency '{tok_curr}'.",
            )

    # 5. Persistent Multi-Process Atomic Anti-Replay Check & Consume
    try:
        cache = replay_cache if replay_cache is not None else TokenReplayCache.get_instance(persistence_path=replay_db_path)
        if consume:
            claimed = cache.try_consume_atomic(token.token_id, token.nonce, token.expires_at)
            if not claimed:
                logger.critical(
                    "Security Alert: Replay attack detected for RiskApprovalToken",
                    token_id=token.token_id,
                    symbol=token.symbol,
                )
                return (
                    False,
                    "TOKEN_REPLAYED",
                    "Order rejected: RiskApprovalToken has already been consumed (replay rejected).",
                )
        else:
            if cache.is_consumed(token.token_id, token.nonce):
                logger.critical(
                    "Security Alert: Replay attack detected for RiskApprovalToken",
                    token_id=token.token_id,
                    symbol=token.symbol,
                )
                return (
                    False,
                    "TOKEN_REPLAYED",
                    "Order rejected: RiskApprovalToken has already been consumed (replay rejected).",
                )
    except ReplayStoreUnavailableError as exc:
        logger.critical("Security Alert: Anti-replay store unavailable", error=str(exc))
        return False, "REPLAY_STORE_UNAVAILABLE", f"Order rejected: {exc}"

    return True, "OK", "RiskApprovalToken validated successfully."
