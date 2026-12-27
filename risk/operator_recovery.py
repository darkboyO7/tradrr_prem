"""Centralized Paper-Risk Halt Diagnostics and Explicit Operator Recovery Workflow.

Strictly preserves JARVIS risk governance and safety invariants:
- Diagnostics are strictly read-only and never mutate ledger or risk-state files.
- Recovery never enables live trading, never weakens RiskLimits, and never erases
  risk, equity, or limit history.
- Every recovery attempt (approved or rejected) appends an immutable JSONL audit record.
- All writes enforce ``core.storage_paths.assert_isolated_storage_write``.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import threading
from typing import Any

from core.config import settings
from core.storage_paths import assert_isolated_storage_write, resolve_paper_file
from risk.limits import RiskLimits

PAPER_RISK_STATE_FILENAME = "paper_risk_state.json"
PAPER_RISK_RECOVERY_AUDIT_FILENAME = "paper_risk_recovery_audit.jsonl"
PAPER_RISK_RECOVERY_CONFIRMATION_PHRASE = "ACKNOWLEDGE_PAPER_RISK_RECOVERY"
OPERATOR_CLEARED_STATUS = "OPERATOR_CLEARED_MONITOR"
MIN_RECOVERY_REASON_LENGTH = 8
RISK_EPSILON = 1e-4

_RECOVERY_LOCK = threading.Lock()


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _read_risk_limits_readonly() -> tuple[dict[str, Any], str | None]:
    try:
        limits = RiskLimits()
        return limits.model_dump(), None
    except Exception as exc:
        return {}, f"{type(exc).__name__}: {exc}"


def _read_safety_flags() -> tuple[bool, bool]:
    live_trading_enabled = bool(getattr(settings, "ENABLE_LIVE_TRADING", False))
    risk_tokens_enforced = getattr(settings, "ENFORCE_RISK_TOKENS", False) is True
    return live_trading_enabled, risk_tokens_enforced


def _count_audit_records(audit_path: Path) -> int:
    if not audit_path.exists() or not audit_path.is_file():
        return 0
    try:
        with audit_path.open("r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def _read_risk_state_readonly(rs_path: Path) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Read paper_risk_state.json strictly read-only.

    Returns ``(state_dict_or_none, available, error_message)``.
    """
    if not rs_path.exists():
        return None, False, None
    try:
        raw = json.loads(rs_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, False, f"Failed to read {rs_path.name}: {type(exc).__name__}: {exc}"
    if not isinstance(raw, dict):
        return None, False, f"Invalid risk state schema in {rs_path.name}: expected JSON object."
    return raw, True, None


def _normalize_currency_map_bool(raw: Any) -> dict[str, bool]:
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip().upper(): bool(v) for k, v in raw.items() if str(k).strip()}


def _normalize_currency_map_str(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip().upper(): str(v) for k, v in raw.items() if str(k).strip()}


def _normalize_currency_map_float(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        key = str(k).strip().upper()
        num = _safe_float(v)
        if key and num is not None:
            out[key] = num
    return out


def _detect_active_breaches(
    risk_by_currency: dict[str, float],
    limits_by_currency: dict[str, float],
) -> dict[str, dict[str, float]]:
    breaches: dict[str, dict[str, float]] = {}
    for curr in sorted(set(risk_by_currency) & set(limits_by_currency)):
        risk_val = risk_by_currency[curr]
        limit_val = limits_by_currency[curr]
        if risk_val > (limit_val + RISK_EPSILON):
            breaches[curr] = {
                "risk": risk_val,
                "limit": limit_val,
                "excess": round(risk_val - limit_val, 4),
            }
    return breaches


def _build_recovery_requirements(
    *,
    live_trading_enabled: bool,
    risk_tokens_enforced: bool,
    active_breaches: dict[str, dict[str, float]],
) -> list[str]:
    requirements = [
        "Provide a non-empty operator_name identifying the human authorizing recovery.",
        f"Provide an audit reason of at least {MIN_RECOVERY_REASON_LENGTH} non-whitespace characters.",
        f"Provide exact confirmation_phrase '{PAPER_RISK_RECOVERY_CONFIRMATION_PHRASE}'.",
        "Keep ENABLE_LIVE_TRADING=False (paper-risk recovery never enables live trading).",
        "Keep ENFORCE_RISK_TOKENS=True (cryptographic risk token enforcement remains mandatory).",
        "Keep current open risk within persisted limits for each currency requested (RiskLimits are never bypassed).",
        f"Every accepted or rejected attempt is recorded immutably in {PAPER_RISK_RECOVERY_AUDIT_FILENAME}.",
    ]
    if live_trading_enabled:
        requirements.append("BLOCKER: ENABLE_LIVE_TRADING is True; recovery is forbidden until it is False.")
    if not risk_tokens_enforced:
        requirements.append("BLOCKER: ENFORCE_RISK_TOKENS is not True; recovery is forbidden.")
    for curr, info in sorted(active_breaches.items()):
        requirements.append(
            f"BLOCKER: Reduce open risk for {curr} ({info['risk']:.2f} > limit {info['limit']:.2f}) before clearing halt."
        )
    return requirements


def _build_state_summary(state: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {
            "available": False,
            "updated_at": None,
            "halted_currencies": {},
            "status_by_currency": {},
            "is_portfolio_risk_exceeded": False,
        }
    return {
        "available": True,
        "updated_at": state.get("updated_at"),
        "risk_by_currency": _normalize_currency_map_float(state.get("risk_by_currency")),
        "equity_by_currency": _normalize_currency_map_float(state.get("equity_by_currency")),
        "limits_by_currency": _normalize_currency_map_float(state.get("limits_by_currency")),
        "status_by_currency": _normalize_currency_map_str(state.get("status_by_currency")),
        "halted_currencies": _normalize_currency_map_bool(state.get("halted_currencies")),
        "is_portfolio_risk_exceeded": bool(state.get("is_portfolio_risk_exceeded", False)),
    }


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.tmp")
    try:
        with temp_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, target_path)
    except Exception:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass
        raise


def _append_audit_record(audit_path: Path, record: dict[str, Any]) -> None:
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def get_paper_risk_halt_diagnostics(
    *,
    risk_state_path: Path | str | None = None,
) -> dict[str, Any]:
    """Return strictly read-only diagnostics for persisted paper-risk halt state."""
    rs_path = (
        Path(risk_state_path)
        if risk_state_path is not None
        else resolve_paper_file(PAPER_RISK_STATE_FILENAME)
    )
    audit_path = rs_path.parent / PAPER_RISK_RECOVERY_AUDIT_FILENAME

    limits_readonly, limits_error = _read_risk_limits_readonly()
    live_trading_enabled, risk_tokens_enforced = _read_safety_flags()
    audit_records_count = _count_audit_records(audit_path)

    raw_state, available, read_error = _read_risk_state_readonly(rs_path)

    if raw_state is None:
        is_halted = read_error is not None  # Fail closed if state file exists but is corrupt.
        halt_reasons = [read_error] if read_error else []
        recovery_requirements = _build_recovery_requirements(
            live_trading_enabled=live_trading_enabled,
            risk_tokens_enforced=risk_tokens_enforced,
            active_breaches={},
        )
        return {
            "available": available,
            "is_halted": is_halted,
            "is_portfolio_risk_exceeded": is_halted,
            "halted_currencies": {},
            "halted_currency_list": [],
            "status_by_currency": {},
            "risk_by_currency": {},
            "equity_by_currency": {},
            "limits_by_currency": {},
            "updated_at": None,
            "limits_readonly": limits_readonly,
            "limits_error": limits_error,
            "recovery_requirements": recovery_requirements,
            "live_trading_enabled": live_trading_enabled,
            "risk_tokens_enforced": risk_tokens_enforced,
            "audit_records_count": audit_records_count,
            "confirmation_phrase_required": PAPER_RISK_RECOVERY_CONFIRMATION_PHRASE,
            "active_breaches": {},
            "halt_reasons": halt_reasons,
            "last_operator_recovery": None,
            "risk_state_path": str(rs_path),
            "audit_path": str(audit_path),
            "error": read_error,
        }

    risk_by_currency = _normalize_currency_map_float(raw_state.get("risk_by_currency"))
    equity_by_currency = _normalize_currency_map_float(raw_state.get("equity_by_currency"))
    limits_by_currency = _normalize_currency_map_float(raw_state.get("limits_by_currency"))
    status_by_currency = _normalize_currency_map_str(raw_state.get("status_by_currency"))
    halted_currencies = _normalize_currency_map_bool(raw_state.get("halted_currencies"))
    is_portfolio_risk_exceeded = bool(raw_state.get("is_portfolio_risk_exceeded", False))

    halted_currency_list = sorted(curr for curr, is_h in halted_currencies.items() if is_h)
    active_breaches = _detect_active_breaches(risk_by_currency, limits_by_currency)

    status_halted = any(status.upper().endswith("HALTED") for status in status_by_currency.values())
    is_halted = bool(is_portfolio_risk_exceeded or halted_currency_list or status_halted or active_breaches)

    halt_reasons: list[str] = []
    for curr in sorted(set(halted_currency_list) | {k for k, v in status_by_currency.items() if v.upper().endswith("HALTED")}):
        status = status_by_currency.get(curr, "UNKNOWN")
        if curr in active_breaches:
            info = active_breaches[curr]
            halt_reasons.append(
                f"{curr}: {status} (open risk {info['risk']:.2f} exceeds limit {info['limit']:.2f})"
            )
        else:
            r_val = risk_by_currency.get(curr)
            l_val = limits_by_currency.get(curr)
            if r_val is not None and l_val is not None:
                halt_reasons.append(
                    f"{curr}: {status} (latched halt; current risk {r_val:.2f} <= limit {l_val:.2f})"
                )
            else:
                halt_reasons.append(f"{curr}: {status} (latched halt)")
    if is_portfolio_risk_exceeded and not halt_reasons:
        halt_reasons.append("Portfolio risk exceeded flag is set.")

    recovery_requirements = _build_recovery_requirements(
        live_trading_enabled=live_trading_enabled,
        risk_tokens_enforced=risk_tokens_enforced,
        active_breaches=active_breaches,
    )

    last_recovery = raw_state.get("last_operator_recovery")
    if not isinstance(last_recovery, dict):
        last_recovery = None

    return {
        "available": True,
        "is_halted": is_halted,
        "is_portfolio_risk_exceeded": is_portfolio_risk_exceeded,
        "halted_currencies": halted_currencies,
        "halted_currency_list": halted_currency_list,
        "status_by_currency": status_by_currency,
        "risk_by_currency": risk_by_currency,
        "equity_by_currency": equity_by_currency,
        "limits_by_currency": limits_by_currency,
        "updated_at": raw_state.get("updated_at"),
        "limits_readonly": limits_readonly,
        "limits_error": limits_error,
        "recovery_requirements": recovery_requirements,
        "live_trading_enabled": live_trading_enabled,
        "risk_tokens_enforced": risk_tokens_enforced,
        "audit_records_count": audit_records_count,
        "confirmation_phrase_required": PAPER_RISK_RECOVERY_CONFIRMATION_PHRASE,
        "active_breaches": active_breaches,
        "halt_reasons": halt_reasons,
        "last_operator_recovery": copy.deepcopy(last_recovery),
        "risk_state_path": str(rs_path),
        "audit_path": str(audit_path),
        "error": None,
    }


def _normalize_requested_currencies(currencies: list[str] | None) -> tuple[list[str] | None, str | None]:
    if currencies is None:
        return None, None
    if not isinstance(currencies, (list, tuple, set)):
        return None, "currencies must be a list of currency codes or None."
    out: list[str] = []
    seen: set[str] = set()
    for item in currencies:
        if not isinstance(item, str):
            return None, f"Invalid currency entry {item!r}: expected string."
        code = item.strip().upper()
        if not code:
            continue
        if code not in seen:
            seen.add(code)
            out.append(code)
    if not out:
        return None, "currencies list cannot be empty when explicitly specified."
    return out, None


def authorize_paper_risk_recovery(
    *,
    operator_name: str,
    confirmation_phrase: str,
    reason: str,
    currencies: list[str] | None = None,
    risk_state_path: Path | str | None = None,
    audit_path: Path | str | None = None,
) -> dict[str, Any]:
    """Explicitly authorize clearing latched paper-risk halts with full audit logging.

    Never enables live trading, never bypasses RiskLimits, and never clears risk,
    equity, or limits history. Logs an immutable audit entry even on rejection.
    """
    rs_path = (
        Path(risk_state_path)
        if risk_state_path is not None
        else resolve_paper_file(PAPER_RISK_STATE_FILENAME)
    )
    eff_audit_path = (
        Path(audit_path)
        if audit_path is not None
        else (rs_path.parent / PAPER_RISK_RECOVERY_AUDIT_FILENAME)
    )

    # Enforce storage isolation BEFORE any read/write side effects (including audit log).
    assert_isolated_storage_write(rs_path)
    assert_isolated_storage_write(eff_audit_path)

    now_utc = datetime.now(UTC).isoformat()
    op = operator_name.strip() if isinstance(operator_name, str) else ""
    rsn = reason.strip() if isinstance(reason, str) else ""
    phrase = confirmation_phrase if isinstance(confirmation_phrase, str) else ""
    live_trading_enabled, risk_tokens_enforced = _read_safety_flags()

    with _RECOVERY_LOCK:
        raw_state, available, read_error = _read_risk_state_readonly(rs_path)
        previous_state_record: dict[str, Any] = (
            _build_state_summary(raw_state)
            if raw_state is not None
            else {"available": False, "error": read_error or "STATE_FILE_NOT_FOUND"}
        )

        rejection_reasons: list[str] = []
        policy_rejected = False
        input_rejected = False
        risk_rejected = False
        state_rejected = False

        if live_trading_enabled:
            policy_rejected = True
            rejection_reasons.append("ENABLE_LIVE_TRADING is True; paper-risk recovery is forbidden.")
        if not risk_tokens_enforced:
            policy_rejected = True
            rejection_reasons.append("ENFORCE_RISK_TOKENS is not True; paper-risk recovery is forbidden.")

        if not op:
            input_rejected = True
            rejection_reasons.append("operator_name must be a non-empty string.")
        if len(rsn) < MIN_RECOVERY_REASON_LENGTH:
            input_rejected = True
            rejection_reasons.append(f"reason must be at least {MIN_RECOVERY_REASON_LENGTH} characters.")
        if phrase != PAPER_RISK_RECOVERY_CONFIRMATION_PHRASE:
            input_rejected = True
            rejection_reasons.append(
                f"confirmation_phrase must exactly match '{PAPER_RISK_RECOVERY_CONFIRMATION_PHRASE}'."
            )

        requested_currencies, curr_err = _normalize_requested_currencies(currencies)
        if curr_err is not None:
            input_rejected = True
            rejection_reasons.append(curr_err)

        currencies_to_clear: list[str] = []
        effective_requested: list[str] = list(requested_currencies) if requested_currencies is not None else []

        if not available or raw_state is None:
            state_rejected = True
            rejection_reasons.append(read_error or f"{rs_path.name} does not exist.")
        else:
            halted_map = _normalize_currency_map_bool(raw_state.get("halted_currencies"))
            status_map = _normalize_currency_map_str(raw_state.get("status_by_currency"))
            risk_map = _normalize_currency_map_float(raw_state.get("risk_by_currency"))
            limits_map = _normalize_currency_map_float(raw_state.get("limits_by_currency"))
            known_currencies = set(halted_map) | set(status_map) | set(risk_map) | set(limits_map)

            if requested_currencies is None:
                currently_halted = sorted(
                    c
                    for c in known_currencies
                    if halted_map.get(c, False) or status_map.get(c, "").upper().endswith("HALTED")
                )
                effective_requested = list(currently_halted)
                if not currently_halted:
                    state_rejected = True
                    rejection_reasons.append("No halted currencies found requiring recovery.")
                else:
                    currencies_to_clear = list(currently_halted)
            else:
                for curr in requested_currencies:
                    if curr not in known_currencies:
                        input_rejected = True
                        rejection_reasons.append(f"Unknown currency '{curr}' in {rs_path.name}.")
                    elif not (
                        halted_map.get(curr, False)
                        or status_map.get(curr, "").upper().endswith("HALTED")
                    ):
                        state_rejected = True
                        rejection_reasons.append(f"Currency '{curr}' is not currently halted.")
                    else:
                        currencies_to_clear.append(curr)

            active_breaches = _detect_active_breaches(risk_map, limits_map)
            for curr in currencies_to_clear:
                if curr in active_breaches:
                    risk_rejected = True
                    info = active_breaches[curr]
                    rejection_reasons.append(
                        f"Cannot clear '{curr}': open risk ({info['risk']:.2f}) exceeds limit ({info['limit']:.2f})."
                    )

        if rejection_reasons:
            if policy_rejected:
                result_status = "REJECTED_POLICY_BLOCKED"
            elif input_rejected:
                result_status = "REJECTED_INVALID_INPUT"
            elif risk_rejected:
                result_status = "REJECTED_RISK_STILL_EXCEEDED"
            elif state_rejected:
                result_status = "REJECTED_STATE_UNAVAILABLE" if not available else "REJECTED_NOT_HALTED"
            else:
                result_status = "REJECTED"

            audit_entry: dict[str, Any] = {
                "action": "AUTHORIZE_PAPER_RISK_RECOVERY",
                "timestamp_utc": now_utc,
                "operator_name": op,
                "reason": rsn,
                "currencies_requested": effective_requested,
                "previous_state": previous_state_record,
                "result_status": result_status,
                "rejection_reasons": list(rejection_reasons),
                "new_state_summary": copy.deepcopy(previous_state_record),
            }
            _append_audit_record(eff_audit_path, audit_entry)

            return {
                "ok": False,
                "result_status": result_status,
                "error": "; ".join(rejection_reasons),
                "rejection_reasons": rejection_reasons,
                "currencies_requested": effective_requested,
                "currencies_cleared": [],
                "risk_state_path": str(rs_path),
                "audit_path": str(eff_audit_path),
                "audit_entry": audit_entry,
                "live_trading_enabled": live_trading_enabled,
                "risk_tokens_enforced": risk_tokens_enforced,
                "state": previous_state_record,
            }

        assert raw_state is not None
        new_state: dict[str, Any] = copy.deepcopy(raw_state)

        updated_halted = _normalize_currency_map_bool(new_state.get("halted_currencies"))
        updated_status = _normalize_currency_map_str(new_state.get("status_by_currency"))
        preserved_risk = _normalize_currency_map_float(new_state.get("risk_by_currency"))
        preserved_limits = _normalize_currency_map_float(new_state.get("limits_by_currency"))

        for curr in currencies_to_clear:
            updated_halted[curr] = False
            updated_status[curr] = OPERATOR_CLEARED_STATUS

        new_state["halted_currencies"] = updated_halted
        new_state["status_by_currency"] = updated_status

        remaining_breaches = _detect_active_breaches(preserved_risk, preserved_limits)
        any_halted = any(bool(v) for v in updated_halted.values())
        any_status_halted = any(v.upper().endswith("HALTED") for v in updated_status.values())
        new_state["is_portfolio_risk_exceeded"] = bool(
            any_halted or any_status_halted or bool(remaining_breaches)
        )
        new_state["updated_at"] = now_utc
        new_state["last_operator_recovery"] = {
            "timestamp_utc": now_utc,
            "operator_name": op,
            "reason": rsn,
            "currencies_cleared": list(currencies_to_clear),
            "confirmation_phrase_verified": True,
            "audit_file": eff_audit_path.name,
        }

        _atomic_write_json(rs_path, new_state)

        new_state_summary = _build_state_summary(new_state)
        new_state_summary["currencies_cleared"] = list(currencies_to_clear)
        new_state_summary["live_trading_enabled"] = False
        new_state_summary["risk_tokens_enforced"] = True

        audit_entry = {
            "action": "AUTHORIZE_PAPER_RISK_RECOVERY",
            "timestamp_utc": now_utc,
            "operator_name": op,
            "reason": rsn,
            "currencies_requested": effective_requested,
            "previous_state": previous_state_record,
            "result_status": "APPROVED_CLEARED",
            "rejection_reasons": [],
            "new_state_summary": new_state_summary,
        }
        _append_audit_record(eff_audit_path, audit_entry)

        return {
            "ok": True,
            "result_status": "APPROVED_CLEARED",
            "error": None,
            "rejection_reasons": [],
            "currencies_requested": effective_requested,
            "currencies_cleared": list(currencies_to_clear),
            "risk_state_path": str(rs_path),
            "audit_path": str(eff_audit_path),
            "audit_entry": audit_entry,
            "live_trading_enabled": False,
            "risk_tokens_enforced": True,
            "state": new_state_summary,
        }
